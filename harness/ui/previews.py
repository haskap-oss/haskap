# harness/ui/previews.py
# Purpose: An entry's live preview in the person's browser (manifest sandbox.preview): the
#   servers it starts on loopback inside its jail (a dev server, Impeccable's live-edit server
#   with its picker), listed from its bridge's ports.json (adapters/_shared/injail/
#   preview_bridge.py), and the one the person opens served on the same port of this computer,
#   so the page's own addresses (http://localhost:<port>/..., its hot reload, its live script's
#   calls back to its server) work as they would on the person's own machine. A signed-in
#   request makes a short-lived address for it; only a browser that opened that address (a
#   cookie for that port, set from it) is served; anything else is refused. Each preview ends
#   when its run's jail is gone or the person closes it. A run on a machine is served alike:
#   its preview folder here holds a stand-in for the bridge there (harness.entries.inbound
#   serve_machine_bridge), its socket's connections joined to the ones the bridge there keeps
#   open home through a tunnel, and its list of ports said from there.
# Used by: harness.ui.entries_routes (POST /api/run/<id>/preview), harness.ui.host_runs (the run
#   view's previews, and the ports it exposes to this computer: exposed_of),
#   tests/ui/test_previews.py.

from __future__ import annotations

import json
import re
import secrets
import socket
import sys
import threading
import time
import urllib.parse
from pathlib import Path

from harness.entries import terminal_words
from harness.runtime import file_lock
from harness.ui.words import tr

DIR = "haskap-preview"
QUERY = "__haskap_preview"
# How long a bridge's list of ports may be old before its run is taken to be gone.
FRESH_S = 10.0
MAX_HEAD = 65536
_PREVIEWS: dict[int, Preview] = {}
_LOCK = threading.Lock()


# Returns: The preview folders of the run in ``folder``: [(step folder name, preview folder)].
def _dirs(folder: Path) -> list[tuple[str, Path]]:
    out = []
    for d in sorted((Path(folder) / "host" / "nodes").glob(f"*/scratch/{DIR}")):
        out.append((d.parent.parent.name, d))
    return out


# Returns: The ports its bridge lists now in ``d`` (none when its list is old or missing).
def ports_in(d: Path, now: float | None = None) -> list[int]:
    try:
        doc = json.loads((d / "ports.json").read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return []
    if not isinstance(doc, dict) or (now or time.time()) - float(doc.get("at") or 0) > FRESH_S:
        return []
    if not (d / "bridge.sock").exists():
        return []
    return [int(p) for p in doc.get("ports") or [] if isinstance(p, int) and 1024 <= p <= 65535]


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
    from harness.entries.inbound import EXPOSED

    out = []
    for step, d in _dirs(folder):
        try:
            doc = json.loads((d / EXPOSED).read_text(encoding="utf-8"))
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

    def _reply(self, conn, status: str, headers: dict, body: bytes = b"") -> None:
        head = f"HTTP/1.1 {status}\r\n" + "".join(f"{k}: {v}\r\n" for k, v in headers.items())
        conn.sendall((head + f"Content-Length: {len(body)}\r\nConnection: close\r\n\r\n")
                     .encode() + body)
        conn.close()

    # Serves one connection: its request's head is read; the one-time address sets the cookie
    # and sends the browser on without it; with the cookie it is joined to the jail; else it
    # is refused.
    def _serve(self, conn) -> None:
        try:
            head = b""
            while b"\r\n\r\n" not in head and len(head) < MAX_HEAD:
                got = conn.recv(4096)
                if not got:
                    conn.close()
                    return
                head += got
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
            # (A terminal of the person's own, or a page with a key: over the run's own bridge, a
            # terminal's with the word that opens it.)
            up = terminal_words.bridge(self.where, self.port) or connect(self.where)
            up.sendall(f"{self.port}\n".encode()
                       + terminal_words.head_for(self.where, self.port, head))
        except OSError:
            conn.close()
            return
        conn.settimeout(None)
        threading.Thread(target=_pipe, args=(conn, up), daemon=True).start()
        _pipe(up, conn)


# Returns: A connection to the bridge in folder ``where``, reached through the folder's own
#   descriptor (/proc/self/fd/<n>/bridge.sock), since a run's folder can be longer than a
#   socket's address may be.
# Errors: OSError when it cannot be reached.
def connect(where: Path) -> socket.socket:
    import os

    if sys.platform == "win32":
        # Windows: Python names no AF_UNIX there (Winsock has it: winsock_unix).
        from harness.runtime import winsock_unix

        return winsock_unix.unix_connect(str(Path(where) / "bridge.sock"))
    s = socket.socket(socket.AF_UNIX, socket.SOCK_STREAM)
    try:
        if not os.path.isdir("/proc/self/fd"):
            # (No such descriptors: a computer that is not Linux, serving a run on a machine.)
            s.connect(str(Path(where) / "bridge.sock"))
            return s
        fd = os.open(where, os.O_PATH | os.O_DIRECTORY | file_lock.BINARY)
        try:
            s.connect(f"/proc/self/fd/{fd}/bridge.sock")
        finally:
            os.close(fd)
    except OSError:
        s.close()
        raise
    return s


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
        for s in (a, b):
            try:
                s.shutdown(socket.SHUT_RDWR)
            except OSError:
                pass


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
            _PREVIEWS[port] = live
    return 200, {"url": f"http://localhost:{port}/?{QUERY}={live.token}", "port": port}


# Closes the preview on ``port`` (nothing when none is open). Returns: whether one was.
def close_preview(port: int) -> bool:
    with _LOCK:
        live = _PREVIEWS.pop(port, None)
    if live is None:
        return False
    live.close()
    return True
