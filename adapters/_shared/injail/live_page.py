# adapters/_shared/injail/live_page.py
# Purpose: Shows the person the page a project serves for someone at work (Slidev's live editor,
#   Motion Canvas's editor, Marp's server) for as long as they work in it, inside the run's jail:
#   * it starts the project's own server on a port of its own (--inner, which Haskap's live preview
#     leaves out) and, once that listens, serves the project's usual port (--port) in front of it:
#     every request and WebSocket goes on to the project's server as it came, every answer comes
#     back as it was, but that a page opened in a tab of its own (never one in a frame) is given
#     one small script;
#   * that script (page_bar.js) puts a small bar at the page's edge. "Done" ends the work: the
#     project's server is stopped and this process ends with 0, so the run is complete and what
#     was changed in the working copy waits for the person's decision. "Edit files" (with --edit)
#     opens page_edit.html: the working copy's files that match, as text, beside the project's
#     page, for a project whose page shows files and has no editor for them;
#   * when the project's server ends by itself, its status is this one's; a stop ends it too.
#   What the bar asks for (paths under /__haskap/) is answered here and never reaches the
#   project's server. A file is read or written only inside the working copy, only when its name
#   matches --edit, never through a link, and never over one changed since it was read. A request
#   that changes something must carry the header X-Haskap, which a page of another address cannot
#   send without asking first (and it is never told yes).
# Used by: adapters/_shared/page.py. Standard library only, run with the system python and -I.
#
#   python3 -I live_page.py --port PORT --inner PORT --name NAME --words WORDS.json
#       [--open PATH] [--edit GLOB ...] -- PROGRAM [ARGS...]

import fnmatch
import hashlib
import json
import os
import signal
import socket
import subprocess
import sys
import threading
import time
import urllib.parse

HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, HERE)

import confine

OWN = "/__haskap/"
MAX_HEAD = 65536
# How long the project's server has to end by itself once it is told to, in seconds.
END = 10.0
# Folders whose files are never the person's own.
SKIP = ("node_modules", "__pycache__")


# Returns: (the request's or answer's first line, [(name, value)], what of the body came with it),
#   read from ``conn``; None when it ends before its head does.
def read_head(conn):
    raw = b""
    while b"\r\n\r\n" not in raw:
        got = conn.recv(65536) if len(raw) <= MAX_HEAD else b""
        if not got:
            return None
        raw += got
    head, _, rest = raw.partition(b"\r\n\r\n")
    lines = head.decode("latin-1").split("\r\n")
    pairs = [(k.strip(), v.strip()) for k, _, v in (ln.partition(":") for ln in lines[1:])]
    return lines[0], pairs, rest


# Returns: The value of header ``name`` among ``pairs`` ("" when it is not there).
def header(pairs, name):
    return next((v for k, v in pairs if k.lower() == name), "")


# Returns: ``pairs`` without the headers ``names``, and with ``more`` after them.
def with_headers(pairs, names, more=()):
    return [(k, v) for k, v in pairs if k.lower() not in names] + list(more)


# Returns: The bytes of a head: its first line and its headers.
def head_bytes(line, pairs):
    return ("\r\n".join([line, *(f"{k}: {v}" for k, v in pairs)]) + "\r\n\r\n").encode("latin-1")


# Sends all ``a`` says to ``b`` until it ends, then says so to both.
def pipe(a, b):
    try:
        while data := a.recv(65536):
            b.sendall(data)
    except OSError:
        pass
    for s in (a, b):
        try:
            s.shutdown(socket.SHUT_RDWR)
        except OSError:
            pass


# Returns: A connection to the loopback port ``port``, on IPv4 or IPv6.
# Errors: OSError when nothing listens there.
def connect(port):
    try:
        return socket.create_connection(("127.0.0.1", port), timeout=10)
    except OSError:
        return socket.create_connection(("::1", port), timeout=10)


# Returns: The whole body of an answer whose head is ``pairs`` and which began with ``rest``, read
#   from ``conn`` (its chunks joined).
# Errors: ValueError when it is not whole.
def whole_body(conn, pairs, rest):
    chunked = "chunked" in header(pairs, "transfer-encoding").lower()
    length = header(pairs, "content-length")
    data = bytearray(rest)
    out = bytearray()
    # Reads more of it into ``data``; False at its end.
    def more():
        got = conn.recv(65536)
        data.extend(got)
        return bool(got)

    if not chunked:
        while (not length or len(data) < int(length)) and more():
            pass
        if length and len(data) < int(length):
            raise ValueError("the answer ended early")
        return bytes(data[:int(length)] if length else data)
    while True:
        while b"\r\n" not in data:
            if not more():
                raise ValueError("the answer ended early")
        line, _, _ = bytes(data).partition(b"\r\n")
        size = int(line.split(b";")[0], 16)
        end = len(line) + 2 + size + 2
        while size and len(data) < end:
            if not more():
                raise ValueError("the answer ended early")
        if not size:
            return bytes(out)
        out += data[len(line) + 2:end - 2]
        del data[:end]


# Returns: Page ``html`` with the bar's ``script`` in it: in its head, else before all of it. By its
#   address, for a page that runs no script written in it; and written in it, for one whose service
#   worker answers that address (the first to run is the only one: page_bar.js).
def with_bar(html, script=b""):
    tag = f'<script src="{OWN}bar.js" defer></script>'.encode()
    if script:
        tag += b"<script>addEventListener('DOMContentLoaded',()=>{" \
            + script.replace(b"</", b"<\\/") + b"})</script>"
    low = html.lower()
    at = low.find(b"</head>")
    if at < 0:
        at = low.find(b"<body")
    if at < 0:
        return html + tag
    return html[:at] + tag + html[at:]


# The working copy's files the person may edit as text: those whose name matches a pattern.
class Files:

    def __init__(self, root, patterns):
        self.root = os.path.realpath(root)
        self.patterns = patterns

    # Returns: Whether relative path ``rel`` is one of them by its name (a hidden file only by a
    #   pattern that says so, one in a hidden folder never).
    def named(self, rel):
        *folders, name = rel.split("/")
        if any(p in ("", *SKIP) or p.startswith(".") or "\\" in p or "\0" in p for p in folders) \
                or name in ("", ".", "..") or "\\" in name or "\0" in name:
            return False
        return any(fnmatch.fnmatchcase(name.lower(), p) for p in self.patterns
                   if p.startswith(".") or not name.startswith("."))

    # Returns: Where ``rel`` is, when it is one of them and no part of its path is a link.
    # Errors: ValueError otherwise.
    def place(self, rel):
        at = os.path.join(self.root, *rel.split("/"))
        if not self.named(rel) or os.path.realpath(at) != at:
            raise ValueError("not a file of the working copy that can be edited here")
        return at

    # Returns: Each one's path, sorted.
    def listed(self):
        out = []
        for folder, dirs, names in os.walk(self.root):
            dirs[:] = sorted(d for d in dirs if d not in SKIP and not d.startswith("."))
            for n in names:
                p = os.path.join(folder, n)
                rel = os.path.relpath(p, self.root).replace(os.sep, "/")
                if self.named(rel) and os.path.isfile(p) and not os.path.islink(p):
                    out.append(rel)
        return sorted(out)

    # Returns: (the text of file ``rel``, the mark of what was read: its sha256).
    # Errors: OSError; ValueError when it is not text or not one of them.
    def read(self, rel):
        with open(self.place(rel), "rb") as f:
            raw = f.read()
        return raw.decode("utf-8"), hashlib.sha256(raw).hexdigest()

    # Writes ``text`` to file ``rel`` when it is still what ``mark`` was given for ("": it is
    #   not there yet). Returns: its new mark; None when it was changed since (nothing written).
    # Errors: OSError, ValueError as read.
    def write(self, rel, text, mark):
        at = self.place(rel)
        try:
            now = self.read(rel)[1]
        except FileNotFoundError:
            now = ""
        if now != mark:
            return None
        os.makedirs(os.path.dirname(at), exist_ok=True)
        raw = text.encode("utf-8")
        new = at + ".haskap-new"
        with open(new, "xb") as f:
            f.write(raw)
        if now:
            os.chmod(new, os.stat(at).st_mode & 0o7777)
        os.replace(new, at)
        return hashlib.sha256(raw).hexdigest()


# The page in front of the project's server.
class Page:

    def __init__(self, inner, name, words, opens="/", edit=None):
        self.inner, self.name, self.words, self.opens = inner, name, words, opens
        self.edit = edit
        self.done = threading.Event()

    # Sends ``body`` as a whole answer on ``conn``.
    def answer(self, conn, body, kind="application/json", status="200 OK"):
        if not isinstance(body, bytes):
            body = json.dumps(body).encode()
        conn.sendall(head_bytes(f"HTTP/1.1 {status}", [
            ("Content-Type", kind + "; charset=utf-8"), ("Content-Length", str(len(body))),
            ("Cache-Control", "no-store"), ("X-Content-Type-Options", "nosniff"),
            ("Connection", "close")]) + body)

    # Returns: The file ``name`` beside this one, with the page's words and settings in it.
    def own_file(self, name):
        with open(os.path.join(HERE, name), encoding="utf-8") as f:
            text = f.read()
        given = {"name": self.name, "opens": self.opens, "edit": self.edit is not None,
                 "words": self.words}
        if name == "page_bar.js":
            with open(os.path.join(HERE, "page_wait.css"), encoding="utf-8") as f:
                given["arcs"] = f.read()
        given = json.dumps(given).replace("<", "\\u003c")
        return text.replace('"HASKAP_GIVEN"', given).encode()

    # Answers a request for one of the bar's own addresses.
    def own(self, conn, method, url, pairs, rest):
        what = url.path[len(OWN):]
        if method == "GET" and what == "bar.js":
            return self.answer(conn, self.own_file("page_bar.js"), "text/javascript")
        if method == "GET" and what == "wait.css":
            return self.answer(conn, self.own_file("page_wait.css"), "text/css")
        if method == "GET" and what == "blank":
            # (The frame the bar asks from: page_bar.js.)
            return self.answer(conn, b"<!doctype html>", "text/html")
        if method == "GET" and what == "edit" and self.edit is not None:
            return self.answer(conn, self.own_file("page_edit.html"), "text/html")
        if method == "GET" and what == "files" and self.edit is not None:
            return self.answer(conn, {"files": self.edit.listed()})
        asked = dict(urllib.parse.parse_qsl(url.query))
        if method == "GET" and what == "file" and self.edit is not None:
            try:
                text, mark = self.edit.read(asked.get("path", ""))
            except (OSError, ValueError):
                return self.answer(conn, {"error": self.words["not_here"]}, status="404 Not Found")
            return self.answer(conn, {"text": text, "mark": mark})
        if method != "POST" or not header(pairs, "x-haskap"):
            return self.answer(conn, {"error": "not here"}, status="404 Not Found")
        if what == "done":
            self.answer(conn, {"ok": True})
            return self.done.set()
        if what == "file" and self.edit is not None:
            try:
                size = int(header(pairs, "content-length") or 0)
                body = bytearray(rest)
                while len(body) < size and (got := conn.recv(65536)):
                    body += got
                doc = json.loads(bytes(body))
                mark = self.edit.write(str(doc["path"]), str(doc["text"]), str(doc["mark"]))
            except (ValueError, KeyError, TypeError):
                return self.answer(conn, {"error": self.words["not_here"]},
                                   status="400 Bad Request")
            except OSError as exc:
                return self.answer(conn, {"error": f"{self.words['not_saved']} {exc.strerror}"},
                                   status="500 Internal Server Error")
            if mark is None:
                return self.answer(conn, {"changed": True}, status="409 Conflict")
            return self.answer(conn, {"mark": mark})
        return self.answer(conn, {"error": "not here"}, status="404 Not Found")

    # Serves one connection: one request, or one WebSocket.
    def serve(self, conn):
        up = None
        try:
            asked = read_head(conn)
            if asked is None:
                return
            line, pairs, rest = asked
            method, _, target = line.partition(" ")
            url = urllib.parse.urlsplit(target.rpartition(" ")[0])
            if url.path.startswith(OWN):
                return self.own(conn, method, url, pairs, rest)
            up = connect(self.inner)
            up.settimeout(None)
            upgrade = "upgrade" in header(pairs, "connection").lower()
            # (A page opened in a tab of its own is read whole here, so it is asked for plain. One
            # its service worker asks for in the tab's place says "empty", or nothing.)
            opened = method == "GET" and not upgrade and (
                header(pairs, "sec-fetch-dest") == "document"
                or header(pairs, "sec-fetch-dest") in ("", "empty")
                and "text/html" in header(pairs, "accept"))
            if not upgrade:
                pairs = with_headers(pairs, ("connection", "keep-alive",
                                             *(("accept-encoding",) if opened else ())),
                                     [("Connection", "close")])
            up.sendall(head_bytes(line, pairs) + rest)
            threading.Thread(target=self.rest_of, args=(conn, up, upgrade), daemon=True).start()
            if upgrade:
                return pipe(up, conn)
            answered = read_head(up)
            if answered is None:
                return
            line, pairs, rest = answered
            pairs = with_headers(pairs, ("connection", "keep-alive"), [("Connection", "close")])
            if opened and "text/html" in header(pairs, "content-type").lower() \
                    and not header(pairs, "content-encoding") and " 304" not in line:
                body = with_bar(whole_body(up, pairs, rest), self.own_file("page_bar.js"))
                pairs = with_headers(pairs, ("content-length", "transfer-encoding"),
                                     [("Content-Length", str(len(body)))])
                return conn.sendall(head_bytes(line, pairs) + body)
            conn.sendall(head_bytes(line, pairs) + rest)
            while data := up.recv(65536):
                conn.sendall(data)
        except (OSError, ValueError):
            pass
        finally:
            for s in (conn, up):
                if s is not None:
                    try:
                        s.shutdown(socket.SHUT_RDWR)
                    except OSError:
                        pass
                    s.close()

    # Sends the project's server what else the browser says on ``conn`` (a request's body, a
    #   WebSocket), and ends that connection when the browser has gone.
    def rest_of(self, conn, up, upgrade):
        try:
            while data := conn.recv(65536):
                up.sendall(data)
        except OSError:
            pass
        try:
            up.shutdown(socket.SHUT_RDWR if upgrade else socket.SHUT_RD)
        except OSError:
            pass

    # Listens on loopback port ``port`` and serves each connection in a thread of its own.
    def listen(self, port):
        srv = socket.socket(socket.AF_INET, socket.SOCK_STREAM)
        srv.setsockopt(socket.SOL_SOCKET, socket.SO_REUSEADDR, 1)
        srv.bind(("127.0.0.1", port))
        srv.listen(128)

        # Takes each connection as it comes.
        def take():
            while True:
                conn, _ = srv.accept()
                threading.Thread(target=self.serve, args=(conn,), daemon=True).start()

        threading.Thread(target=take, daemon=True).start()


# Ends process ``proc`` and what it started: told to, then, when it goes on, made to.
def end(proc):
    for sig, wait in ((signal.SIGTERM, END), (signal.SIGKILL, 5.0)):
        try:
            os.killpg(proc.pid, sig)
        except OSError:
            return
        try:
            proc.wait(wait)
            return
        except subprocess.TimeoutExpired:
            continue


# Returns: The options before "--" as {name: [values]}, and the program after it.
def options(argv):
    cut = argv.index("--")
    got = {}
    for k, v in zip(argv[:cut:2], argv[1:cut:2], strict=True):
        got.setdefault(k[2:], []).append(v)
    return got, argv[cut + 1:]


def main(argv):
    got, command = options(argv)
    port, inner, name = int(got["port"][0]), int(got["inner"][0]), got["name"][0]
    with open(got["words"][0], encoding="utf-8") as f:
        words = json.load(f)
    page = Page(inner, name, words, (got.get("open") or ["/"])[0],
                Files(os.getcwd(), got["edit"]) if got.get("edit") else None)
    confine.not_dumpable()
    print(f"Haskap: {name} starts its page", flush=True)
    # (Not one thread yet: the program is started before any is.)
    proc = subprocess.Popen(command, stdin=subprocess.DEVNULL, start_new_session=True,
                            env=confine.without_client_only(os.environ),
                            preexec_fn=confine.dumpable_again)  # noqa: PLW1509

    # A stop ends the project's server, and with it this process.
    def stop(_sig, _frame):
        end(proc)

    for s in (signal.SIGTERM, signal.SIGINT, signal.SIGHUP):
        signal.signal(s, stop)
    while proc.poll() is None:
        try:
            connect(inner).close()
            break
        except OSError:
            time.sleep(0.1)
    if proc.poll() is None:
        page.listen(port)
        print(f"Haskap: {name} opens its page", flush=True)
    while proc.poll() is None:
        if page.done.wait(0.3):
            print(f"Haskap: {name} is done", flush=True)
            # (The last of its own saving, asked for as the person left the page.)
            time.sleep(0.5)
            end(proc)
            return 0
    code = proc.returncode
    return 128 - code if code < 0 else code


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
