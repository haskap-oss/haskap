# harness/runtime/browser_gate.py
# Purpose: The single way out of the jail of the browser Haskap runs for an entry (the
#   browser relay, harness.runtime.browser_relay): an HTTP proxy on a Unix socket, bound into
#   the browser's jail behind the same in-jail forwarder as every entry's, that the pinned
#   browser is told to use for every request (--proxy-server, loopback not bypassed). It lets
#   a request through only to a public address, by the same rules as Haskap's fetch
#   (harness.research.fetch.address_refusal: loopback, private, link-local, shared, multicast,
#   reserved, unspecified and cloud metadata addresses refused, also inside IPv6 forms), on
#   ports 80 and 443 only; every address the name resolves to is checked, and the connection
#   goes to a checked address, never to the name, so a second DNS answer cannot move it. A
#   CONNECT is tunnelled untouched (the browser's TLS session is its own, its certificates
#   checked against the real ones); a plain http:// request is sent on with its request line
#   made relative, one request per connection. Everything else is refused with 403 and
#   noted (``seen``). In a local-only process (the test suite) the rule is inverted, as the
#   fetch's is: only loopback names and addresses, on any port.
# Used by: harness.runtime.browser_relay (one gate per browser it starts), tests/entries.
#
# The browser's jail has a network namespace of its own with nothing in it but the forwarder
# to this socket, so a request the browser makes without its proxy reaches nothing. On macOS
# the gate listens on a loopback TCP port instead (``loopback``), the one network endpoint the
# browser's Seatbelt policy allows (no DNS, no other address or port). The gate
# is held (``held``, zai_gate.Gate's) while its entry is paused: new connections wait unsent.

from __future__ import annotations

import contextlib
import ipaddress
import socket
import threading
from urllib.parse import urlsplit

from harness.subscription import zai_gate
from harness.subscription.zai_gate import CONNECT_TIMEOUT, MAX_HEADER

PORTS = frozenset({80, 443})
_FORBIDDEN = b"HTTP/1.1 403 Forbidden\r\nContent-Length: 0\r\nConnection: close\r\n\r\n"
_BAD_GATEWAY = b"HTTP/1.1 502 Bad Gateway\r\nContent-Length: 0\r\nConnection: close\r\n\r\n"
# Headers a plain request loses on its way on (they are the proxy's, or would keep the
# connection open for a second request to another host).
_HOP = frozenset({b"proxy-connection", b"proxy-authorization", b"connection", b"keep-alive"})


# Returns: (the addresses ``host`` may be reached at on ``port``, as (family, sockaddr)
#   pairs in resolution order, "") or ((), why it may not): only public addresses, every one
#   the name resolves to (one refused address refuses the name), the port 80 or 443; under
#   ``local`` only loopback names and addresses, on any port.
def vetted(host: str, port: int, *, local: bool) -> tuple[tuple, str]:
    from harness.providers.search import fetch as research_fetch

    host = host.strip("[]").lower().rstrip(".")
    if not host:
        return (), "no host was named"
    try:
        ascii_host = host.encode("idna").decode("ascii")
    except UnicodeError:
        return (), f"the host {host!r} cannot be read"
    if local:
        if not _loopback(ascii_host):
            return (), f"{ascii_host} is not a loopback stand-in: {research_fetch.LOCAL_ONLY_REFUSAL}"
    elif port not in PORTS:
        return (), f"port {port} is not one a page is read on (80 or 443)"
    try:
        infos = socket.getaddrinfo(ascii_host, port, type=socket.SOCK_STREAM)
    except (OSError, UnicodeError):
        return (), f"{ascii_host} could not be resolved"
    found = [(fam, addr) for fam, _t, _p, _c, addr in infos
             if fam in (socket.AF_INET, socket.AF_INET6)]
    if not found:
        return (), f"{ascii_host} resolved to no IP address"
    for _fam, addr in found:
        if local:
            if not _loopback(str(addr[0]).split("%", 1)[0]):
                return (), f"{ascii_host} resolves to {addr[0]}: {research_fetch.LOCAL_ONLY_REFUSAL}"
        elif why := research_fetch.address_refusal(str(addr[0])):
            return (), f"{ascii_host} resolves to {why}; only public addresses are reached"
    return tuple(found), ""


# Returns: Whether ``host`` is "localhost" or a loopback address literal.
def _loopback(host: str) -> bool:
    if host.lower() == "localhost":
        return True
    try:
        return ipaddress.ip_address(host).is_loopback
    except ValueError:
        return False


# The way out of one browser's jail (see the module header). ``local`` applies the
# local-only rule (default: harness.paths.local_only()); ``parent`` is where its socket's
# folder is made. Serves from construction until ``close`` (zai_gate.Gate's socket, record,
# hold and stop).
class BrowserGate(zai_gate.Gate):

    # ``loopback``: listen on 127.0.0.1 (macOS, where the browser's Seatbelt policy allows
    #   it only this one loopback endpoint: harness.runtime.browser_relay).
    def __init__(self, *, local: bool | None = None, parent=None,
                 loopback: bool = False) -> None:
        if local is None:
            from harness.paths import local_only

            local = local_only()
        self.local = bool(local)
        super().__init__((), parent=parent, loopback=loopback)

    # Serves one client: reads its request head, then tunnels an allowed CONNECT, sends an
    # allowed plain request on, or refuses with 403. Socket errors close the client.
    def _one(self, conn: socket.socket) -> None:
        try:
            conn.settimeout(CONNECT_TIMEOUT)
            buf = b""
            while b"\r\n\r\n" not in buf:
                chunk = conn.recv(4096)
                if not chunk or len(buf) > MAX_HEADER:
                    return conn.close()
                buf += chunk
            head, _, rest = buf.partition(b"\r\n\r\n")
            self._wait_while_held()
            line = head.split(b"\r\n", 1)[0].decode("latin-1")
            parts = line.split(" ")
            if len(parts) != 3:
                self._note(line[:120], False, "not a proxy request")
                conn.sendall(_FORBIDDEN)
                return conn.close()
            method, target, _version = parts
            if method.upper() == "CONNECT":
                host, _, port = target.rpartition(":")
                return self._open(conn, host, port, rest, None)
            try:
                u = urlsplit(target)
            except ValueError:
                u = None
            if u is None or u.scheme != "http" or not u.hostname:
                self._note(target[:200], False, "only http:// requests and CONNECT are sent on")
                conn.sendall(_FORBIDDEN)
                return conn.close()
            path = (u.path or "/") + (f"?{u.query}" if u.query else "")
            first = _relative(head, method, path) + b"\r\n\r\n" + rest
            return self._open(conn, u.hostname, str(u.port or 80), b"", first)
        except OSError:
            with contextlib.suppress(OSError):
                conn.close()

    # Connects ``host``:``port`` when the rules allow it, then tunnels (``first`` None: a
    # CONNECT, answered 200, ``rest`` sent on) or sends ``first`` (a plain request) and pipes
    # its answer back; refuses with 403 (nothing sent) or 502 (unreachable), noted either way.
    def _open(self, conn: socket.socket, host: str, port: str, rest: bytes,
              first: bytes | None) -> None:
        shown = f"{host.strip('[]').lower()}:{port}"
        try:
            n = int(port)
        except ValueError:
            n = -1
        addresses, why = vetted(host, n, local=self.local) if n > 0 else ((), "no port")
        if why:
            self._note(shown, False, why)
            conn.sendall(_FORBIDDEN)
            return conn.close()
        up, error = None, None
        for family, sockaddr in addresses:
            try:
                up = socket.socket(family, socket.SOCK_STREAM)
                up.settimeout(CONNECT_TIMEOUT)
                up.connect(sockaddr)
                break
            except OSError as exc:
                error = exc
                with contextlib.suppress(OSError):
                    up.close()
                up = None
        if up is None:
            self._note(shown, False, f"unreachable: {type(error).__name__}")
            conn.sendall(_BAD_GATEWAY)
            return conn.close()
        self._note(shown, True)
        handed = False
        try:
            conn.settimeout(None)
            up.settimeout(None)
            if first is None:
                conn.sendall(b"HTTP/1.1 200 Connection established\r\n\r\n")
                if rest:
                    up.sendall(rest)
            else:
                up.sendall(first)
            threading.Thread(target=zai_gate._pipe, args=(conn, up), daemon=True).start()
            handed = True
            zai_gate._pipe(up, conn)
        finally:
            if not handed:
                with contextlib.suppress(OSError):
                    up.close()


# Returns: A plain proxy request's head with its request line made relative (``path``) and
#   the proxy's and keep-alive headers taken out, asking the server to close after it.
def _relative(head: bytes, method: str, path: str) -> bytes:
    lines = head.split(b"\r\n")
    version = lines[0].rsplit(b" ", 1)[-1]
    out = [f"{method} {path} ".encode("latin-1") + version]
    for ln in lines[1:]:
        name = ln.split(b":", 1)[0].strip().lower()
        if name not in _HOP:
            out.append(ln)
    out.append(b"Connection: close")
    return b"\r\n".join(out)
