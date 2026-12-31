# harness/ui/previews.py
# Purpose: An entry's live preview in the person's browser (manifest sandbox.preview): the
#   servers it starts on loopback inside its jail (a dev server, Impeccable's live-edit server
#   with its picker), listed from its bridge's ports.json (adapters/_shared/injail/
#   preview_bridge.py), and the one the person opens served on the same port of this computer,
#   so the page's own addresses (http://localhost:<port>/..., its hot reload, its live script's
#   calls back to its server) work as they would on the person's own machine. A signed-in
#   request makes a short-lived address for it; only a browser that opened that address (a
#   cookie for that port, set from it) is served; anything else is refused. Each preview ends
#   when its run's jail is gone or the person closes it. Browsers send a cookie to every port of a
#   computer, so what a page of another run asks of a preview, and what any other page asks of the
#   person's own terminal (harness.entries.terminal_words), is refused by the page it says it is
#   from (Origin; for a picture, a script or a frame, Referer), or by its saying only that it is from
#   another port (Sec-Fetch-Site), and no jail is given a preview's cookie. A run on a machine is served alike:
#   its preview folder here holds a stand-in for the bridge there (harness.entries.inbound
#   serve_machine_bridge), its socket's connections joined to the ones the bridge there keeps
#   open home through a tunnel, and its list of ports said from there.
# Used by: harness.ui.entries_routes (POST /api/run/<id>/preview), harness.ui.host_runs (the run
#   view's previews, and the ports it exposes to this computer: exposed_of),
#   tests/ui/test_previews.py.

from __future__ import annotations

import contextlib
import json
import re
import secrets
import socket
import threading
import time
import urllib.parse
from pathlib import Path

from harness.entries import terminal_words
from harness.runtime import anchored
from harness.ui.words import tr

DIR = "haskap-preview"
QUERY = "__haskap_preview"
# How long a bridge's list of ports may be old before its run is taken to be gone.
FRESH_S = 10.0
MAX_HEAD = 65536
# The longest list of ports a bridge writes (every port there is), in bytes.
MAX_LIST = 1 << 19
_PREVIEWS: dict[int, Preview] = {}
# Whose page each port of this computer showed last: its preview folder. (A page stays open in the
# browser when its run is over.)
_SHOWED: dict[int, Path] = {}
_LOOPBACK = ("localhost", "127.0.0.1", "::1")
_LOCK = threading.Lock()


# Returns: A request's head ``head`` without the cookies that open previews: a page's server has no use for
#   them, and another run's is among them.
def _without_ours(head: bytes) -> bytes:
    def kept(m) -> bytes:
        rest = [c for c in m.group(2).split(b";") if not c.strip().startswith(b"haskap_preview_")]
        return m.group(1) + b";".join(rest).lstrip() + b"\r\n" if rest else b""

    top, end, body = head.partition(b"\r\n\r\n")
    return re.sub(rb"(?im)^(cookie:[ \t]*)([^\r\n]*)\r\n", kept, top + b"\r\n")[:-2] + end + body


# Returns: What the header fields called ``name`` of a request's head ``head`` say, in order.
def _said(head: bytes, name: bytes) -> list[bytes]:
    fields = (line.partition(b":") for line in head.partition(b"\r\n\r\n")[0].split(b"\r\n")[1:])
    return [value.strip() for key, _, value in fields if key.strip().lower() == name]


# Returns: The port of this computer that each of ``pages`` (addresses) is on, 0 for one of elsewhere; one that names
#   no page ("null") is left out.
# Errors: ValueError when one cannot be read.
def _ports_of(pages: list[bytes]) -> list[int]:
    named = [url for url in (urllib.parse.urlsplit(p.decode("latin-1")) for p in pages) if url.hostname]
    return [(url.port or 80) if url.hostname in _LOOPBACK else 0 for url in named]


# Returns: How long the body after a request's head ``head`` is, in bytes; None for one sent in chunks.
# Errors: ValueError when the head does not say it in one way: the page's server could take the end of the
#   body for a request of its own.
def _length(head: bytes) -> int | None:
    lengths, coded = _said(head, b"content-length"), _said(head, b"transfer-encoding")
    if not coded:
        if len(lengths) > 1 or not all(re.fullmatch(rb"[0-9]{1,18}", n) for n in lengths):
            raise ValueError("the length of the request is not clear")
        return int(lengths[0]) if lengths else 0
    if lengths or [c.lower() for c in coded] != [b"chunked"]:
        raise ValueError("the length of the request is not clear")
    return None


# Returns: Head ``head`` telling the page's server to close the connection once it has answered.
def _once(head: bytes) -> bytes:
    line, *fields = head[:-4].split(b"\r\n")
    kept = [f for f in fields if f.partition(b":")[0].strip().lower() not in (b"connection", b"keep-alive")]
    return b"\r\n".join([line, *kept, b"Connection: close"]) + b"\r\n\r\n"


# Returns: The preview folders of the run in ``folder``: [(step folder name, preview folder)].
def _dirs(folder: Path) -> list[tuple[str, Path]]:
    out = []
    for d in sorted((Path(folder) / "host" / "nodes").glob(f"*/scratch/{DIR}")):
        out.append((d.parent.parent.name, d))
    return out


# Returns: The ports its bridge lists now in ``d`` (none when its list is old or missing). The jail can write there:
#   a pipe in the list's place, or a link to what has no end, would hold the run's page.
def ports_in(d: Path, now: float | None = None) -> list[int]:
    try:
        doc = json.loads(anchored.read_bytes(d.parent, f"{d.name}/ports.json", MAX_LIST) or b"{}")
        ports, at = list(doc["ports"]), float(doc["at"])
    except (OSError, ValueError, TypeError, LookupError, RecursionError):
        return []
    if (now or time.time()) - at > FRESH_S or not (d / "bridge.sock").exists():
        return []
    return sorted({int(p) for p in ports if isinstance(p, int) and 1024 <= p <= 65535})


# Returns: The run's live previews now, as its page shows them: [{"step", "port", "open"
#   (Haskap serves it now), "url" (its address once open, without its one-time part)}].
def of_run(folder: Path) -> list[dict]:
    out = []
    for step, d in _dirs(folder):
        for port in ports_in(d):
            with _LOCK:
                live = _PREVIEWS.get(port)
                is_open = live is not None and live.where == d and live.alive()
            out.append({"step": step, "port": port, "open": is_open,
                        "url": f"http://localhost:{port}/"})
    return out


# Returns: The ports the run in ``folder`` exposes to this computer now (an entry point's
#   LaunchPlan.exposed_port: ZAP's proxy for the person's own browser, harness.entries.inbound
#   serve_exposed), while it is served (its file said again within FRESH_S): [{"step", "what"
#   (what listens), "address" (host:port on this computer), "port" (that port), "inside" (its
#   port in the jail)}].
def exposed_of(folder: Path, now: float | None = None) -> list[dict]:
    from harness.entries.inbound import exposed_file

    out = []
    for step, d in _dirs(folder):
        try:
            doc = json.loads(exposed_file(d).read_text(encoding="utf-8"))
        except (OSError, ValueError):
            continue
        # (Said again every few seconds while it is served: an old one is a run gone.)
        if not isinstance(doc, dict) or \
                (now or time.time()) - float(doc.get("at") or 0) > FRESH_S:
            continue
        host, port = str(doc.get("host") or ""), doc.get("port")
        if host not in ("127.0.0.1", "::1") or not isinstance(port, int) or \
                isinstance(port, bool) or not 1 <= port <= 65535:
            continue
        out.append({"step": step, "what": str(doc.get("what") or "")[:200],
                    "address": f"{host}:{port}" if ":" not in host else f"[{host}]:{port}",
                    "port": port, "inside": int(doc.get("inside") or 0)})
    return out


# One preview served on this computer's ``port``: its connections joined, through the bridge in
# ``where``, to the same port in the jail, for a browser holding its cookie.
class Preview:
    def __init__(self, where: Path, port: int):
        self.where, self.port = where, port
        self.token = secrets.token_urlsafe(24)
        self.cookie = f"haskap_preview_{port}"
        self._srv = socket.socket(socket.AF_INET, socket.SOCK_STREAM)
        self._srv.setsockopt(socket.SOL_SOCKET, socket.SO_REUSEADDR, 1)
        self._srv.bind(("127.0.0.1", port))
        self._srv.listen(64)
        self._stop = False
        threading.Thread(target=self._accept, daemon=True).start()

    def alive(self) -> bool:
        return not self._stop and (self.where / "bridge.sock").exists()

    def close(self) -> None:
        self._stop = True
        try:
            self._srv.close()
        except OSError:
            pass

    def _accept(self) -> None:
        self._srv.settimeout(1.0)
        while not self._stop:
            if not (self.where / "bridge.sock").exists():
                break
            try:
                conn, _ = self._srv.accept()
            except TimeoutError:
                continue
            except OSError:
                break
            conn.settimeout(30)
            threading.Thread(target=self._serve, args=(conn,), daemon=True).start()
        self.close()

    # Returns: Whether the page that made the request with head ``head`` may ask this one anything. The page's own may;
    #   another run's never, nor for a page that is kept for the person alone (a terminal's) any other that says its
    #   Origin, or that shows a preview.
    def _may_ask(self, head: bytes) -> bool:
        origins = _said(head, b"origin")
        try:
            named, pages = _ports_of(origins), _ports_of(_said(head, b"referer"))
        except ValueError:
            return False
        with _LOCK:
            showed = {port: _SHOWED.get(port) for port in (*named, *pages) if port != self.port}
        if any(run not in (None, self.where) for run in showed.values()):
            return False
        # (A browser says no Origin with a picture, a script, a style, a frame or a link, and "null" with the form of a
        # page that keeps back which it is.)
        others = [port for port in named or pages if port != self.port and (named or showed[port])]
        if others and terminal_words.is_kept(self.where, self.port):
            return False
        if named or any(port == self.port or showed[port] for port in pages):
            return True
        by = _said(head, b"sec-fetch-site")
        if by and all(site in (b"same-origin", b"none") for site in by):
            return True
        if origins or pages or not by:
            return not origins
        # By a page that keeps back which: only a page opened by itself, as Haskap's own page, which says no Referer,
        # opens a preview. (One that another run's page opens so, with its Referer kept back, cannot be told from it.
        # That page can read nothing of it.)
        return head.startswith(b"GET ") and _said(head, b"sec-fetch-mode") == [b"navigate"] \
            and _said(head, b"sec-fetch-dest") == [b"document"]

    def _reply(self, conn, status: str, headers: dict, body: bytes = b"") -> None:
        head = f"HTTP/1.1 {status}\r\n" + "".join(f"{k}: {v}\r\n" for k, v in headers.items())
        conn.sendall((head + f"Content-Length: {len(body)}\r\nConnection: close\r\n\r\n")
                     .encode() + body)
        conn.close()

    # Serves one connection: its request's head is read; the one-time address sets the cookie
    # and sends the browser on without it; with the cookie it is joined to the jail; else it
    # is refused. It is for that one request: a next one, which nothing here would look at, is
    # not passed on, and the browser asks it anew.
    def _serve(self, conn) -> None:
        try:
            head = b""
            while b"\r\n\r\n" not in head and len(head) < MAX_HEAD:
                got = conn.recv(4096)
                if not got:
                    conn.close()
                    return
                head += got
            head, end, more = head.partition(b"\r\n\r\n")
            if not end or len(head) > MAX_HEAD:
                return self._reply(conn, "431 Request Header Fields Too Large",
                                   {"Content-Type": "text/plain"}, b"This request is too long.\n")
            head += end
            line = head.split(b"\r\n", 1)[0].decode("latin-1")
            parts = line.split(" ")
            target = parts[1] if len(parts) >= 2 else "/"
            url = urllib.parse.urlsplit(target)
            query = urllib.parse.parse_qsl(url.query, keep_blank_values=True)
            given = dict(query).get(QUERY)
            if given is not None:
                if not secrets.compare_digest(given, self.token):
                    return self._reply(conn, "403 Forbidden", {"Content-Type": "text/plain"},
                                       b"Open this preview from its run in Haskap.\n")
                # (With its own server's key, for a page that has one: terminal_words.opening.)
                key = terminal_words.opening(self.where, self.port)
                rest = urllib.parse.urlencode([
                    *((k, v) for k, v in query if k != QUERY and k not in key), *key.items()])
                where = url.path + (f"?{rest}" if rest else "")
                return self._reply(conn, "302 Found", {
                    "Location": where or "/", "Cache-Control": "no-store",
                    "Set-Cookie": f"{self.cookie}={self.token}; Path=/; HttpOnly; "
                                  "SameSite=Strict"})
            cookies = {}
            for m in re.finditer(rb"(?im)^cookie:\s*(.+)$", head.split(b"\r\n\r\n", 1)[0]):
                for c in m.group(1).decode("latin-1").split(";"):
                    k, _, v = c.strip().partition("=")
                    cookies[k] = v
            if not secrets.compare_digest(cookies.get(self.cookie, ""), self.token):
                return self._reply(conn, "403 Forbidden", {"Content-Type": "text/plain"},
                                   b"Open this preview from its run in Haskap.\n")
            if not self._may_ask(head):
                return self._reply(conn, "403 Forbidden", {"Content-Type": "text/plain"},
                                   b"Another page asked for this one.\n")
            try:
                length = _length(head)
            except ValueError:
                return self._reply(conn, "400 Bad Request", {"Content-Type": "text/plain"},
                                   b"How long this request is cannot be told.\n")
            upgrades = bool(_said(head, b"upgrade"))
            head = _without_ours(head) if upgrades else _once(_without_ours(head))
            # (A terminal of the person's own, or a page with a key: over the run's own bridge, a
            # terminal's with the word that opens it.)
            up = terminal_words.bridge(self.where, self.port) or connect(self.where)
            up.sendall(f"{self.port}\n".encode()
                       + terminal_words.head_for(self.where, self.port, head))
        except OSError:
            conn.close()
            return
        except (ValueError, TypeError):
            # (An address or a cookie that cannot be read. The browser would wait for an answer.)
            with contextlib.suppress(OSError):
                self._reply(conn, "403 Forbidden", {"Content-Type": "text/plain"},
                            b"Open this preview from its run in Haskap.\n")
            conn.close()
            return
        conn.settimeout(None)
        opened = threading.Event()
        threading.Thread(target=_ask, args=(conn, up, more, length, opened), daemon=True).start()
        if upgrades:
            _answer(up, conn, opened)
        _pipe(up, conn)


# Returns: A connection to the bridge in folder ``where`` (harness.entries.terminal_words).
connect = terminal_words.reach


def _pipe(a, b) -> None:
    try:
        while True:
            data = a.recv(65536)
            if not data:
                break
            b.sendall(data)
    except OSError:
        pass
    finally:
        _end(a, b)


# Passes the body of the one request on ``conn`` to ``up``: ``more``, what came with its head, and the rest of its
# ``length`` bytes (None: sent in chunks). Nothing after it is passed on, and both are closed at a next request,
# but for one the page's server opened another way of talking for (``opened``: a WebSocket).
def _ask(conn, up, more: bytes, length: int | None, opened: threading.Event) -> None:
    # Returns: The next ``n`` bytes of the body, or its next line (None), passed on.
    def on(n: int | None) -> bytes:
        nonlocal more
        out = b""
        while n != 0 and not (n is None and out.endswith(b"\n")):
            if not more:
                more = conn.recv(65536)
                if not more:
                    raise OSError("the browser went")
            cut = more.find(b"\n") + 1 or len(more) if n is None else min(n, len(more))
            piece, more = more[:cut], more[cut:]
            up.sendall(piece)
            if n is None:
                out += piece
                if len(out) > MAX_HEAD:
                    raise ValueError("a line that has no end")
            else:
                n -= len(piece)
        return out

    try:
        if length is not None:
            on(length)
        else:
            while size := int(re.fullmatch(rb"([0-9A-Fa-f]{1,15})[ \t]*(;[^\r\n]*)?\r\n", on(None))[1], 16):
                on(size)
                if on(None) != b"\r\n":
                    raise ValueError("a chunk that is longer than it says")
            while on(None) != b"\r\n":
                pass
        while True:
            # (Read also when nothing is to come: it tells when the browser goes.)
            more = more or conn.recv(65536)
            if more and not opened.is_set() and more.strip(b"\r\n"):
                break
            if not more:
                break
            if opened.is_set():
                up.sendall(more)
            more = b""
    except (OSError, ValueError, TypeError):
        pass
    finally:
        _end(conn, up)


# Passes the head of what ``up`` answers to a request for another way of talking on to ``conn``, and sets
# ``opened`` when it says yes (101): before the browser is told, so nothing it says then is missed.
def _answer(up, conn, opened: threading.Event) -> None:
    head = b""
    try:
        while b"\r\n" not in head and len(head) < MAX_HEAD:
            got = up.recv(65536)
            if not got:
                break
            head += got
        if re.match(rb"HTTP/1\.1 101(?![0-9])", head):
            opened.set()
        conn.sendall(head)
    except OSError:
        _end(conn, up)


def _end(*sockets) -> None:
    for s in sockets:
        with contextlib.suppress(OSError):
            s.shutdown(socket.SHUT_RDWR)


# Opens the preview of port ``port`` of the run in ``folder`` (its step ``step``), or gives its
#   address again when it is open.
# Returns: (status, {"url": the short-lived address}) or (status, {"error"}).
def open_preview(folder: Path, step: str, port: int) -> tuple[int, dict]:
    found = dict(_dirs(folder)).get(step)
    if found is None or port not in ports_in(found):
        return 404, {"error": tr("Nothing is listening on port {port} in that step now.",
                                 port=port)}
    with _LOCK:
        live = _PREVIEWS.get(port)
        if live is not None and not (live.where == found and live.alive()):
            live.close()
            live = None
        if live is None:
            try:
                live = Preview(found, port)
            except OSError:
                return 409, {"error": tr("Port {port} is in use on this computer, so its "
                                         "preview cannot open there: stop what uses it and try "
                                         "again.", port=port)}
            _PREVIEWS[port], _SHOWED[port] = live, found
    return 200, {"url": f"http://localhost:{port}/?{QUERY}={live.token}", "port": port}


# Closes the preview on ``port`` (nothing when none is open). Returns: whether one was.
def close_preview(port: int) -> bool:
    with _LOCK:
        live = _PREVIEWS.pop(port, None)
    if live is None:
        return False
    live.close()
    return True
