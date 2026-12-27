# harness/providers/search/fetch.py
# Purpose: Fetches one page for an agent's research, from vetted public addresses only.
# Used by: harness.entries.search_service, harness.haskap_agents.research,
#   harness.runtime.browser_gate, harness.runtime.terminal_net.

# Fetches one page that an agent names, from the harness process. This is the one place
# an agent can cause a request from inside the harness (which holds the GitHub token and
# provider keys and can reach the machine's network), so a request is held to what anyone
# on the internet could read:
# http and https only; a URL with a user name or password is refused; requests carry no
# cookie and no Authorization header.
# Every address the host resolves to must be public: loopback, private, link-local,
# shared (CGNAT), multicast, reserved, unspecified and cloud metadata addresses are
# refused, also in IPv6 forms that embed an IPv4 address (IPv4-mapped, IPv4-compatible,
# 6to4, NAT64). One refused address refuses the request.
# The connection goes to a vetted address, never to the name, so a second DNS answer
# cannot move it; the Host header, TLS SNI and the certificate check use the name.
# Redirects are followed here, at most MAX_REDIRECTS, each hop vetted like the first.
# The body is capped in bytes, the connect in seconds and the whole fetch in seconds
# (a watchdog shuts the socket at the deadline); a body cut at the cap is marked
# truncated. Only HTML, text of any kind (also JSON, XML, YAML and scripts) and PDF are read.
# In a local-only process (harness.paths.local_only: the demo and the test suite) the
# rule is inverted: only loopback names and addresses are fetched, and any other name is
# refused before it is resolved.

from __future__ import annotations

import hashlib
import io
import ipaddress
import re
import socket
import ssl
import threading
import time
import zlib
from contextlib import contextmanager
from dataclasses import asdict, dataclass
from datetime import UTC, datetime
from html.parser import HTMLParser
from http import client as http_client
from urllib.parse import quote, urljoin, urlsplit, urlunsplit

from harness.paths import local_only as _local_only_process
from harness.providers import wire

MAX_BYTES = 2_000_000
# Pages of a fetched PDF read in the harness process: an untrusted PDF within the
# byte cap can still carry many pages, so text extraction is bounded here too. The
# rest are named in a gap, not read (no OCR).
MAX_PDF_PAGES = 50
TOTAL_SECONDS = 30.0
CONNECT_SECONDS = 10.0
MAX_REDIRECTS = 5
USER_AGENT = f"{wire.user_agent()} (research fetch)"
LOCAL_ONLY_REFUSAL = "this instance only reaches local stand-ins"

_REDIRECTS = (301, 302, 303, 307, 308)
_ACCEPT = ("text/html, application/xhtml+xml, text/plain, application/json, "
           "application/pdf;q=0.9, text/*;q=0.9, application/xml;q=0.9")
# Text served under a type of its own, beside text/* and any +json, +xml or +yaml.
_TEXTS = frozenset({
    "application/json", "application/ld+json", "application/x-ndjson", "application/jsonl",
    "application/xml", "application/yaml", "application/x-yaml", "application/toml",
    "application/javascript", "application/x-javascript", "application/ecmascript",
    "application/typescript", "application/x-sh", "application/x-shellscript", "application/sql",
    "application/graphql", "application/x-tex", "application/x-latex", "application/x-httpd-php"})
_CHUNK = 64 * 1024

# The addresses cloud providers serve instance credentials from. Both are in
# ranges refused anyway (link-local, unique local); named so a refusal says
# what it protected.
_METADATA = frozenset(ipaddress.ip_address(a) for a in ("169.254.169.254", "fd00:ec2::254"))
_CGNAT = ipaddress.ip_network("100.64.0.0/10")
_NAT64 = ipaddress.ip_network("64:ff9b::/96")


# Raised for a fetch that produced no page; reason is what the agent is told and the
# record keeps, url the URL that was asked for.
class FetchError(Exception):
    # Stores the URL and the reason; the message is "<url>: <reason>".
    def __init__(self, url: str, reason: str) -> None:
        super().__init__(f"{url}: {reason}")
        self.url, self.reason = url, reason


# Raised when a rule refuses the fetch: nothing was sent to the refused address (for a
# refused content type or encoding, the body was not read).
class FetchRefused(FetchError):
    pass


# Raised when a permitted fetch did not work: resolution failed, no answer, a time limit,
# or a TLS failure.
class FetchFailed(FetchError):
    pass


# The byte, time and redirect limits of one fetch.
@dataclass(frozen=True)
class Limits:
    max_bytes: int = MAX_BYTES
    total_seconds: float = TOTAL_SECONDS
    connect_seconds: float = CONNECT_SECONDS
    max_redirects: int = MAX_REDIRECTS


# One fetched page as read. sha256 and byte_count are of the body as received (the kept
# bytes when truncated); text is what could be read and gaps says what could not.
@dataclass(frozen=True)
class FetchResult:
    requested_url: str
    final_url: str
    status: int
    content_type: str
    byte_count: int
    sha256: str
    title: str
    fetched_at: str
    truncated: bool
    text: str
    gaps: tuple[str, ...] = ()
    redirects: tuple[str, ...] = ()     # every URL redirected to, in order
    address: str = ""                   # the vetted address the page came from
    # An HTML page's markup as received (decoded with its charset; at most max_bytes) and
    # the final answer's headers, for a reader that needs the page as served (an SEO
    # check's tags, links and headers); "" and () for any other page.
    html: str = ""
    headers: tuple[tuple[str, str], ...] = ()

    # Returns everything but the text and markup, as a dict, for the record of the fetch.
    def record(self) -> dict:
        out = asdict(self)
        out.pop("text")
        out.pop("html")
        out.pop("headers")
        out["gaps"], out["redirects"] = list(self.gaps), list(self.redirects)
        return out


# ------------------------------------------------------------------ addresses

# Returns why an IP address is not public, in words, or "" when it is global.
def _kind(ip: ipaddress.IPv4Address | ipaddress.IPv6Address) -> str:
    if ip in _METADATA:
        return "a cloud metadata address"
    if ip.is_unspecified:
        return "the unspecified address"
    if ip.is_loopback:
        return "a loopback address"
    if ip.is_link_local:
        return "a link-local address"
    if ip.is_multicast:
        return "a multicast address"
    if ip.version == 4 and ip in _CGNAT:
        return "a shared (CGNAT) address"
    if ip.is_reserved:
        return "a reserved address"
    if ip.is_private:
        return "a private address"
    if not ip.is_global:
        return "not a public address"
    return ""


# Returns the IPv4 address an IPv6 address embeds and the form (IPv4-mapped, 6to4, NAT64,
# IPv4-compatible), or (None, "").
def _embedded_v4(ip: ipaddress.IPv6Address) -> tuple[ipaddress.IPv4Address | None, str]:
    if ip.ipv4_mapped is not None:
        return ip.ipv4_mapped, "IPv4-mapped"
    if ip.sixtofour is not None:
        return ip.sixtofour, "6to4"
    if ip in _NAT64:
        return ipaddress.IPv4Address(int(ip) & 0xFFFFFFFF), "NAT64"
    if int(ip) >> 32 == 0 and int(ip) > 1:
        return ipaddress.IPv4Address(int(ip)), "IPv4-compatible"
    return None, ""


# Returns why research may not connect to an address (also for a text that is not an IP
# address), or "" when it is public. An IPv6 address that embeds a non-public IPv4
# address is refused; a NAT64 address of a public IPv4 address is allowed.
def address_refusal(address: str) -> str:
    try:
        ip = ipaddress.ip_address(address.split("%", 1)[0])
    except ValueError:
        return f"{address!r}, which is not an IP address"
    if isinstance(ip, ipaddress.IPv6Address):
        v4, form = _embedded_v4(ip)
        if v4 is not None:
            why = _kind(v4)
            if why:
                return f"{address}, the {form} form of {v4}, {why}"
            if form == "NAT64":
                # A public IPv4 site as an IPv6-only network reaches it.
                return ""
    why = _kind(ip)
    return f"{address}, {why}" if why else ""


# Whether host is "localhost" or a loopback address literal.
def _loopback_name(host: str) -> bool:
    if host.lower() == "localhost":
        return True
    try:
        return ipaddress.ip_address(host).is_loopback
    except ValueError:
        return False


# ------------------------------------------------------------------ one hop

# One vetted hop: the URL, scheme, ASCII host, port, request path, and every vetted
# address (family, sockaddr) in resolution order.
@dataclass(frozen=True)
class _Target:
    url: str
    scheme: str
    host: str               # ASCII (IDNA) host name or address literal
    port: int
    path: str               # path and query, as sent
    addresses: tuple        # (family, sockaddr) of every vetted address, in order

    # Returns the Host header value: the name (bracketed for IPv6) with a non-default port.
    @property
    def host_header(self) -> str:
        host = f"[{self.host}]" if ":" in self.host else self.host
        default = 443 if self.scheme == "https" else 80
        return host if self.port == default else f"{host}:{self.port}"


# Returns the path and query as sent, percent-encoded where needed ("/" for an empty
# path).
def _request_path(path: str, query: str) -> str:
    keep = "/%:@!$&'()*+,;=-._~"
    out = quote(path or "/", safe=keep)
    return out + ("?" + quote(query, safe=keep + "?") if query else "")


# Checks one hop and resolves it.
# Inputs: local applies the local-only rule; requested is the URL first asked for (named
#   in errors); hop prefixes a refusal ("" for the first hop, else "a redirect to ...").
# Returns: a _Target whose addresses all passed the address rule.
# Errors: FetchRefused for an unreadable URL, a scheme other than http(s), credentials in
#   the URL, no host, an unreadable host or port, a non-loopback name or address under
#   local-only, or any non-public resolved address; FetchFailed when the name cannot be
#   resolved or resolves to no IP address.
# Side effects: a DNS lookup.
def _vet(url: str, *, local: bool, requested: str, hop: str) -> _Target:
    # Returns a FetchRefused for the requested URL with the hop's prefix.
    def refuse(why: str) -> FetchRefused:
        return FetchRefused(requested, f"{hop}{why}" if hop else why)

    try:
        parts = urlsplit(url)
    except ValueError:
        raise refuse("the URL cannot be read") from None
    scheme = parts.scheme.lower()
    if scheme not in ("http", "https"):
        named = f"{scheme}:" if scheme else "a URL with no scheme"
        raise refuse(f"only http and https are fetched, not {named}")
    if parts.username is not None or parts.password is not None:
        raise refuse("a URL with a user name or password is not fetched: research "
                     "requests never carry credentials")
    host = parts.hostname or ""
    if not host:
        raise refuse("the URL names no host")
    try:
        port = parts.port or (443 if scheme == "https" else 80)
        ascii_host = host.encode("idna").decode("ascii")
    except (ValueError, UnicodeError):
        raise refuse("the URL's host or port cannot be read") from None
    if local and not _loopback_name(ascii_host):
        raise refuse(f"{ascii_host} is not a loopback stand-in: {LOCAL_ONLY_REFUSAL}")
    try:
        infos = socket.getaddrinfo(ascii_host, port, type=socket.SOCK_STREAM)
    except (OSError, UnicodeError):
        raise FetchFailed(requested, f"{hop}{ascii_host} could not be resolved") from None
    found = [(fam, addr) for fam, _t, _p, _c, addr in infos
             if fam in (socket.AF_INET, socket.AF_INET6)]
    if not found:
        raise FetchFailed(requested, f"{hop}{ascii_host} resolved to no IP address")
    for _fam, addr in found:
        if local:
            if not _loopback_name(str(addr[0]).split("%", 1)[0]):
                raise refuse(f"{ascii_host} resolves to {addr[0]}: {LOCAL_ONLY_REFUSAL}")
        elif why := address_refusal(str(addr[0])):
            raise refuse(f"{ascii_host} resolves to {why}; only public addresses "
                         "are fetched")
    return _Target(url, scheme, ascii_host, port, _request_path(parts.path, parts.query),
                   tuple((fam, tuple(addr)) for fam, addr in found))


# Connects to the target's vetted addresses in order until one answers; for https, wraps
# it in TLS for the name (SNI and certificate checked against it with the given context).
# Returns: (the socket, the address it reached).
# Errors: TimeoutError at the deadline; the last OSError when no address connects;
#   ssl errors from the TLS handshake.
def _open_socket(target: _Target, deadline: float, connect_seconds: float,
                 tls: ssl.SSLContext) -> tuple[socket.socket, str]:
    error: OSError = OSError("no address to connect to")
    for family, sockaddr in target.addresses:
        left = deadline - time.monotonic()
        if left <= 0:
            raise TimeoutError("the time limit was reached")
        sock = None
        try:
            sock = socket.socket(family, socket.SOCK_STREAM)
            sock.settimeout(min(connect_seconds, left))
            sock.connect(sockaddr)
        except OSError as exc:
            if sock is not None:
                sock.close()
            error = exc
            continue
        try:
            if target.scheme == "https":
                sock = tls.wrap_socket(sock, server_hostname=target.host)
        except BaseException:
            sock.close()
            raise
        return sock, str(sockaddr[0])
    raise error


# http.client connection over a socket already open to the vetted address.
class _Pinned(http_client.HTTPConnection):
    # Keeps the open socket; the host and port are used for the request only.
    def __init__(self, target: _Target, sock: socket.socket, timeout: float) -> None:
        super().__init__(target.host, target.port, timeout=timeout)
        self._pinned = sock

    # Uses the socket already open to the vetted address instead of connecting by name.
    def connect(self) -> None:
        self.sock = self._pinned


# Shuts a socket down at the deadline, whatever it is waiting for, and remembers that it
# did (fired), so an end of file after that is not taken as the end of the body.
class _Watchdog:
    # Starts a daemon timer that fires after seconds.
    def __init__(self, sock: socket.socket, seconds: float) -> None:
        self.fired = False
        self._timer = threading.Timer(max(0.0, seconds), self._fire, (sock,))
        self._timer.daemon = True
        self._timer.start()

    # Marks the deadline reached and shuts the socket down.
    def _fire(self, sock: socket.socket) -> None:
        self.fired = True
        try:
            sock.shutdown(socket.SHUT_RDWR)
        except OSError:
            pass

    # Stops the timer.
    def cancel(self) -> None:
        self._timer.cancel()


# Context manager that sends one GET to a vetted address and yields (the response, the
# watchdog that ends the exchange by deadline, the address reached). The request sends
# only Host, User-Agent, Accept, Accept-Encoding identity and Connection close.
# Errors: FetchFailed for a TLS failure, an unreachable address, a time limit, or a bad
#   answer.
# Side effects: network connection; the socket is closed on exit.
@contextmanager
def _exchange(target: _Target, *, requested: str, deadline: float, limits: Limits,
              tls: ssl.SSLContext):
    try:
        sock, address = _open_socket(target, deadline, limits.connect_seconds, tls)
    except ssl.SSLError as exc:
        raise FetchFailed(requested, f"TLS with {target.host} failed: "
                                     f"{exc.reason or exc}") from None
    except OSError as exc:
        if time.monotonic() >= deadline:
            raise FetchFailed(requested, "the time limit was reached") from None
        raise FetchFailed(requested, f"{target.host} could not be reached "
                                     f"({type(exc).__name__})") from None
    left = max(0.01, deadline - time.monotonic())
    sock.settimeout(left)
    watchdog = _Watchdog(sock, left)
    conn = _Pinned(target, sock, timeout=left)
    try:
        conn.request("GET", target.path, headers={
            "Host": target.host_header, "User-Agent": USER_AGENT, "Accept": _ACCEPT,
            "Accept-Encoding": "identity", "Connection": "close"})
        yield conn.getresponse(), watchdog, address
    except (OSError, http_client.HTTPException) as exc:
        if watchdog.fired or time.monotonic() >= deadline:
            raise FetchFailed(requested, "the time limit was reached") from None
        raise FetchFailed(requested, f"{target.host} did not answer properly "
                                     f"({type(exc).__name__})") from None
    finally:
        watchdog.cancel()
        conn.close()
        sock.close()


# Reads the body in chunks, at most max_bytes of it.
# Returns: (the body, whether it was cut at max_bytes).
# Errors: TimeoutError once the watchdog fired; read errors propagate.
def _read(resp: http_client.HTTPResponse, max_bytes: int,
          watchdog: _Watchdog) -> tuple[bytes, bool]:
    chunks, total = [], 0
    while True:
        chunk = resp.read1(_CHUNK)
        if watchdog.fired:
            raise TimeoutError("the time limit was reached")
        if not chunk:
            return b"".join(chunks), False
        room = max_bytes - total
        if len(chunk) > room:
            chunks.append(chunk[:room])
            return b"".join(chunks), True
        chunks.append(chunk)
        total += len(chunk)


# ------------------------------------------------------------------ the fetch

# Fetches a URL and reads it.
# Inputs: limits default to Limits(); local_only to the process's setting
#   (harness.paths.local_only); tls to the system's trusted certificates with hostname
#   checking (a test passes a context that trusts its stand-in).
# Returns: the FetchResult of the final answer after following up to max_redirects
#   redirects.
# Errors: FetchRefused (also for more than max_redirects redirects) or FetchFailed,
#   through _vet, _exchange and _result.
# Side effects: DNS lookups and network requests.
def fetch(url: str, *, limits: Limits | None = None, local_only: bool | None = None,
          tls: ssl.SSLContext | None = None) -> FetchResult:
    url = url.strip()
    limits = limits or Limits()
    local = _local_only_process() if local_only is None else local_only
    tls = tls or ssl.create_default_context()
    deadline = time.monotonic() + limits.total_seconds
    current, redirects, hop = url, [], ""
    for _ in range(limits.max_redirects + 1):
        target = _vet(current, local=local, requested=url, hop=hop)
        with _exchange(target, requested=url, deadline=deadline, limits=limits,
                       tls=tls) as (resp, watchdog, address):
            location = resp.getheader("Location") if resp.status in _REDIRECTS else None
            if not location:
                return _result(url, target, address, resp, watchdog, redirects, limits)
        current = urljoin(current, location.strip())
        redirects.append(current)
        hop = f"a redirect to {current} was refused: "
    raise FetchRefused(url, f"it redirected more than {limits.max_redirects} times")


# Reads the final answer into a FetchResult.
# Errors: FetchRefused for a content type or content encoding that is not read;
#   FetchFailed when the body cannot be read in time.
def _result(url: str, target: _Target, address: str, resp: http_client.HTTPResponse,
            watchdog: _Watchdog, redirects: list[str], limits: Limits) -> FetchResult:
    headers = resp.headers
    ctype = headers.get_content_type() if headers.get("Content-Type") else ""
    kind = _reader_for(ctype)
    if kind is None:
        raise FetchRefused(url, f"{ctype or 'a response with no content type'} is not "
                                "read: only HTML, text and PDF are")
    coding = (headers.get("Content-Encoding") or "identity").strip().lower()
    if coding not in ("identity", "gzip", "x-gzip", "deflate"):
        raise FetchRefused(url, f"the body is encoded as {coding!r}, which is not decoded")
    try:
        raw, truncated = _read(resp, limits.max_bytes, watchdog)
    except (OSError, http_client.HTTPException) as exc:
        why = ("the time limit was reached" if watchdog.fired
               else f"the body could not be read ({type(exc).__name__})")
        raise FetchFailed(url, why) from None
    gaps: list[str] = []
    body = raw
    if coding != "identity":
        body, cut = _decoded(raw, coding, limits.max_bytes, gaps)
        truncated = truncated or cut
    if truncated:
        gaps.append(f"the body was cut at the {limits.max_bytes}-byte limit")
    text, title = kind(body, headers.get_content_charset(), truncated, gaps)
    html = ""
    if ctype in ("text/html", "application/xhtml+xml"):
        try:
            html = body.decode(_charset(body, headers.get_content_charset()) or "utf-8",
                               errors="replace")
        except LookupError:
            html = body.decode("utf-8", errors="replace")
    return FetchResult(
        requested_url=url, final_url=target.url, status=resp.status, content_type=ctype,
        byte_count=len(raw), sha256=hashlib.sha256(raw).hexdigest(), title=title,
        fetched_at=datetime.now(UTC).isoformat(timespec="seconds"), truncated=truncated,
        text=text, gaps=tuple(gaps), redirects=tuple(redirects),
        address=address, html=html,
        headers=tuple((str(k), str(v)) for k, v in headers.items())[:100])


# Inflates a gzip or deflate body (sent although identity was asked for) no further than
# cap bytes, so a small compressed bomb stays small.
# Returns: (the inflated bytes, whether it was cut at cap); (b"", False) with a gap when
#   it cannot be decoded.
def _decoded(raw: bytes, coding: str, cap: int, gaps: list[str]) -> tuple[bytes, bool]:
    wbits = 16 + zlib.MAX_WBITS if "gzip" in coding else zlib.MAX_WBITS
    for bits in (wbits, -zlib.MAX_WBITS):
        try:
            inflater = zlib.decompressobj(bits)
            out = inflater.decompress(raw, cap)
            return out, bool(inflater.unconsumed_tail)
        except zlib.error:
            continue
    gaps.append(f"the {coding} body could not be decoded")
    return b"", False


# ------------------------------------------------------------------ reading

# Returns the reader for a content type (_html, _plain for text of any other kind, _pdf),
# or None for any other.
def _reader_for(ctype: str):
    if ctype in ("text/html", "application/xhtml+xml"):
        return _html
    if ctype.startswith("text/") or ctype in _TEXTS or ctype.endswith(("+json", "+xml", "+yaml")):
        return _plain
    if ctype == "application/pdf":
        return _pdf
    return None


# Returns the body as text in charset (UTF-8 when none is declared, or when it is unknown,
# which is noted in gaps), undecodable bytes replaced.
def _decode(body: bytes, charset: str | None, gaps: list[str]) -> str:
    try:
        return body.decode(charset or "utf-8", errors="replace")
    except LookupError:
        gaps.append(f"the declared charset {charset!r} is unknown; read as UTF-8")
        return body.decode("utf-8", errors="replace")


# Returns (the decoded body, no title) for text that is no page.
def _plain(body: bytes, charset: str | None, truncated: bool,
           gaps: list[str]) -> tuple[str, str]:
    return _decode(body, charset, gaps), ""


_META_CHARSET = re.compile(rb"""<meta[^>]+charset\s*=\s*["']?([A-Za-z0-9_.:-]+)""",
                           re.IGNORECASE)


# Returns the charset of an HTML body: the header's, else a <meta> tag's in the first 4096
# bytes, else None.
def _charset(body: bytes, charset: str | None) -> str | None:
    m = None if charset else _META_CHARSET.search(body[:4096])
    return m.group(1).decode("ascii").lower() if m else charset


# Returns (the readable text, the title) of an HTML body.
def _html(body: bytes, charset: str | None, truncated: bool,
          gaps: list[str]) -> tuple[str, str]:
    parser = _Readable()
    parser.feed(_decode(body, _charset(body, charset), gaps))
    parser.close()
    return parser.text(), parser.title()


# HTML parser that keeps the text a person would read: no script, style, noscript or
# template content, paragraphs apart, list items and rows on their own lines,
# preformatted text as it was, and the first title kept apart.
class _Readable(HTMLParser):
    _DROP = frozenset({"script", "style", "noscript", "template"})
    _PARAGRAPH = frozenset({
        "address", "article", "aside", "blockquote", "caption", "dl", "figcaption",
        "figure", "footer", "form", "h1", "h2", "h3", "h4", "h5", "h6", "header", "hr",
        "main", "nav", "ol", "p", "pre", "section", "table", "ul"})
    _LINE = frozenset({"br", "dd", "div", "dt", "li", "tr"})
    # Breaks are marked while parsing and settled at the end, so a list
    # item's end and the next one's start make one line break, not two.
    _P, _L = "\x00P", "\x00L"
    # The parts a line's text begins after.
    _FRESH = frozenset({_P, _L, "- ", *("#" * n + " " for n in range(1, 7))})

    # Starts empty parts and title, with character references converted.
    def __init__(self) -> None:
        super().__init__(convert_charrefs=True)
        self._parts: list[str] = []
        self._title: list[str] = []
        self._drop = 0
        self._pre = 0
        self._in_title = False
        self._titled = False

    # Appends a paragraph or line break marker for a block or line tag.
    def _break(self, tag: str) -> None:
        if tag in self._PARAGRAPH:
            self._parts.append(self._P)
        elif tag in self._LINE:
            self._parts.append(self._L)

    # Tracks dropped and title tags; marks breaks, cell spacing, preformatted depth and list
    # bullets.
    def handle_starttag(self, tag, attrs):
        if tag in self._DROP:
            self._drop += 1
        elif tag == "title" and not self._titled:
            self._in_title = True
        elif not self._drop:
            self._break(tag)
            if tag in ("td", "th") and self._parts and self._parts[-1] not in (
                    self._P, self._L):
                self._parts.append(" ")
            elif tag == "pre":
                self._pre += 1
            elif tag == "li":
                self._parts.append("- ")

    # Closes dropped, title and preformatted tags and marks breaks.
    def handle_endtag(self, tag):
        if tag in self._DROP:
            self._drop = max(0, self._drop - 1)
        elif tag == "title" and self._in_title:
            self._in_title, self._titled = False, True
        elif not self._drop:
            if tag == "pre":
                self._pre = max(0, self._pre - 1)
            if tag != "br":
                self._break(tag)

    # Collects text (title text separately), collapsing whitespace outside preformatted text.
    def handle_data(self, data):
        if self._drop:
            return
        data = data.replace("\x00", "")
        if self._in_title:
            self._title.append(data)
            return
        if not self._pre:
            data = re.sub(r"\s+", " ", data)
            if not self._parts or self._parts[-1] in self._FRESH:
                data = data.lstrip()
        if data:
            self._parts.append(data)

    # Returns the readable text, with paragraph and line break markers settled.
    def text(self) -> str:
        out = re.sub(r"[ \t]*\x00[PL](?:[ \t]*\x00[PL])*",
                     lambda m: "\n\n" if self._P in m.group() else "\n",
                     "".join(self._parts))
        out = re.sub(r"[ \t]+\n", "\n", out)
        return re.sub(r"\n{3,}", "\n\n", out).strip()

    # Returns the page's first title, whitespace collapsed.
    def title(self) -> str:
        return re.sub(r"\s+", " ", "".join(self._title)).strip()


# The longest address a link keeps: a page past it could not be asked for either
# (harness.entries.search_service._fetch); it is data in the shape of an address.
MAX_LINK = 2000


# The same text with what its markup says, as Markdown: each link's address (whole, whatever the
# page wrote), headings, code, bold and italic. A link with no words (an icon) is left out; one
# within the page, or to no page (a script, a mail address's is kept), is its words alone.
class _Marked(_Readable):
    _HEADINGS = frozenset({"h1", "h2", "h3", "h4", "h5", "h6"})
    _MARKS = frozenset("#" * n + " " for n in range(1, 7))
    _AROUND = {"strong": "**", "b": "**", "em": "*", "i": "*", "code": "`"}  # noqa: RUF012 - read only

    # Starts it for a page at ``base``.
    def __init__(self, base: str) -> None:
        super().__init__()
        self._base = base
        self._open: list[tuple[str, int, str]] = []      # (tag, where it begins, its address)

    # As the plain text's; notes where a link or marked words begin.
    def handle_starttag(self, tag, attrs):
        if tag == "base" and (href := dict(attrs).get("href")):
            self._base = self._join(href) or self._base
        if tag == "a":
            # (One that was never closed ends where the next begins.)
            self._end("a")
        super().handle_starttag(tag, attrs)
        if self._drop or self._in_title:
            return
        if tag in self._HEADINGS:
            self._parts.append("#" * int(tag[1]) + " ")
        elif tag == "pre":
            self._parts.append("```\n")
        elif tag == "img" and any(t == "a" for t, _at, _to in self._open):
            # (A picture that is a link says what it is by its other words.)
            self._parts.append(" ".join(str(dict(attrs).get("alt") or "").replace("\x00", "").split()))
        elif not self._pre and (tag == "a" or tag in self._AROUND):
            self._open.append((tag, len(self._parts), str(dict(attrs).get("href") or "")))

    # As the plain text's; puts the marks around what the tag held.
    def handle_endtag(self, tag):
        if not self._drop and not self._in_title:
            if tag == "a" or tag in self._AROUND:
                self._end(tag)
            elif tag == "pre" and self._pre:
                self._parts.append("\n```")
            elif tag in self._HEADINGS and self._parts and self._parts[-1] in self._MARKS:
                # (An empty heading.)
                self._parts.pop()
        super().handle_endtag(tag)

    # Ends a link that was never closed too.
    def close(self) -> None:
        super().close()
        self._end("a")

    # Puts the marks of the last open ``tag`` around the words since.
    def _end(self, tag: str) -> None:
        at = next((n for n in range(len(self._open) - 1, -1, -1) if self._open[n][0] == tag), None)
        if at is None:
            return
        _tag, start, href = self._open[at]
        # (Tags closed out of order: those within it mark nothing.)
        del self._open[at:]
        parts = self._parts[start:]
        broken = any(p in (self._P, self._L) for p in parts)
        whole = "".join(parts)
        if tag == "a":
            words = " ".join("".join(" " if p in self._FRESH else p for p in parts).split())
            to = self._join(href) if href.strip()[:1] not in ("", "#") else ""
            if not to or (not words and not broken):
                return
            # (Around several blocks, as a card is: one line, in their place.)
            new = f"[{words}]({to})" if words else ""
        else:
            if broken or not whole.strip():
                return
            mark = self._AROUND[tag]
            words, new = whole.strip(), f"{mark}{whole.strip()}{mark}"
        lead = " " if whole[:1].isspace() else ""
        trail = " " if whole[-1:].isspace() else ""
        self._parts[start:] = [x for x in (lead, new, trail) if x]

    # Returns: ``href`` as a whole address, "" for one that leads to no page.
    def _join(self, href: str) -> str:
        try:
            to = urljoin(self._base, "".join(href.split()))
            scheme = urlsplit(to).scheme
        except ValueError:
            return ""
        if scheme not in ("http", "https", "mailto") or len(to) > MAX_LINK:
            return ""
        return to.replace("(", "%28").replace(")", "%29")


# Returns: A fetched page's text with its links' addresses, headings and code as Markdown; its plain
#   text for anything but an HTML page. The saved text, which quotations are checked against, is the
#   plain one.
def markdown(page: FetchResult) -> str:
    if not page.html:
        return page.text
    parser = _Marked(page.final_url)
    parser.feed(page.html)
    parser.close()
    return parser.text()


# Returns (the text layer of a PDF page by page, its metadata title), read with pypdf.
# A PDF that cannot be read, a page whose text cannot be extracted and pages without a
# text layer are named in gaps (no OCR).
def _pdf(body: bytes, charset: str | None, truncated: bool,
         gaps: list[str]) -> tuple[str, str]:
    try:
        from pypdf import PdfReader

        reader = PdfReader(io.BytesIO(body))
        if reader.is_encrypted:
            reader.decrypt("")
        pages = list(reader.pages)
        meta = reader.metadata
        title = str(meta.title or "") if meta is not None else ""
    except Exception as exc:  # noqa: BLE001 - any malformed PDF is a gap, not a crash
        cut = ", which was cut at the size limit" if truncated else ""
        gaps.append(f"the PDF could not be read{cut} ({type(exc).__name__})")
        return "", ""
    texts, blank = [], []
    if len(pages) > MAX_PDF_PAGES:
        gaps.append(f"the PDF has {len(pages)} pages; only the first {MAX_PDF_PAGES} "
                    "were read (no OCR)")
    for number, page in enumerate(pages[:MAX_PDF_PAGES], 1):
        try:
            text = page.extract_text() or ""
        except Exception as exc:  # noqa: BLE001 - one bad page does not lose the rest
            gaps.append(f"page {number}'s text could not be extracted ({type(exc).__name__})")
            continue
        if text.strip():
            texts.append(text.strip())
        else:
            blank.append(str(number))
    if blank:
        gaps.append("no text layer on page" + ("s " if len(blank) > 1 else " ")
                    + ", ".join(blank) + " (scanned or drawn; not read)")
    return "\n\n".join(texts), title.strip()


# Returns url without its fragment: the page a fetch reads.
def page_url(url: str) -> str:
    try:
        parts = urlsplit(url.strip())
    except ValueError:
        return url.strip()
    return urlunsplit((parts.scheme, parts.netloc, parts.path, parts.query, ""))
