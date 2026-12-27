# adapters/_shared/injail/terminal_program.py
# Purpose: Runs a project's own interactive terminal program (goose session, jcode's screen) in
#   a real terminal of the jail that the person sees and types in from their browser:
#   * this process opens the terminal, starts the program in it and keeps it running while no
#     browser is connected, so a page that is closed or reloaded ends nothing: the page opened
#     next is shown what was on the terminal last and goes on. Two pages show the same terminal,
#     which takes the size of the one used last;
#   * the page is the pinned ttyd's, asked of it once before the program starts; this process
#     serves it on the jail's loopback, where Haskap's live preview finds it, and answers the
#     connection that page then opens as ttyd does (its WebSocket messages, protocol "tty");
#   * when the program ends, its status is this one's. When it failed, the last of what it showed
#     is written to the run's output. A stop closes the terminal, as closing a window does.
#   Only the person's own page is shown the terminal and types in it. Every program in the jail can
#   open the page's port, so a connection must bring a word that Haskap's preview adds outside the
#   jail (harness/entries/terminal_words.py). Each word is good once, and this process knows only what
#   the next one gives when it is hashed. The word goes from the preview's bridge to this process
#   and nowhere else (ttyd itself would hand it on in a program's environment, which others can
#   read), and this process is closed to the other programs of the jail. The program cannot push
#   keys into its own terminal either (TIOCSTI, which older kernels allow).
# Used by: adapters/_shared/terminal.py (Linux only: a pseudo-terminal). Standard library only,
#   run with the system python and -I.
#
#   python3 -I terminal_program.py --ttyd TTYD --port PORT --title TITLE --word WORD
#       -- PROGRAM [ARGS...]                               (WORD: what the first one hashes to)

import base64
import collections
import ctypes
import fcntl
import hashlib
import json
import os
import platform
import pty
import re
import selectors
import signal
import socket
import struct
import subprocess
import sys
import tempfile
import termios
import time

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))

import confine

# How much of what the terminal showed is kept for a page that is opened later, in bytes.
KEPT = 1 << 18
# What a page may have waiting unsent before it is closed (its browser is gone), in bytes.
WAITING = 1 << 23
# The longest head of a request, and the longest message a page may send (a large paste), in bytes.
HEAD, SENT = 1 << 16, 1 << 26
# The terminal's size until a page says its own.
SIZE = (30, 100)
# How large the page draws one character, in pixels (width, height): a program that draws
#   pictures fits them to it.
CHARACTER = (7, 15)
# The header a connection's word comes in, and how many words may have come to nothing between two
#   that did not (terminal_words.WORDS: all a run has).
HEADER, SKIPPED = "x-haskap-terminal", 20000
# How long a connection may take to say what it asks for, in seconds, and how many may be waiting.
SAYING, UNSAID = 5.0, 64
# How often a page is asked whether it is still there, in seconds (ttyd's own).
PING = 5.0
# How long ttyd may take to give its page, in seconds.
SERVING = 10.0
# How long the pages have to take the last of the output, in seconds.
LAST = 1.0
# What a WebSocket's answer is made with (RFC 6455).
_WS = b"258EAFA5-E914-47DA-95CA-C5AB0DC85B11"


# Returns: The word that comes before ``word`` (harness/entries/terminal_words.py has the same).
def hashed(word):
    return hashlib.sha256(word.encode()).hexdigest()[:28]


# Sets the size of terminal ``fd`` to ``rows`` and ``cols``.
def set_size(fd, rows, cols):
    fcntl.ioctl(fd, termios.TIOCSWINSZ, struct.pack(
        "HHHH", rows, cols, min(cols * CHARACTER[0], 0xffff), min(rows * CHARACTER[1], 0xffff)))


# Returns: ttyd's own page, from the pinned program ``ttyd``, which runs only until it has given it.
# Errors: OSError when it gives none.
def page_of(ttyd):
    with tempfile.TemporaryDirectory(prefix="hxt-") as folder:
        # (ttyd takes a name that ends so for a socket's, any other for a network's. The socket is
        # named from its folder on both sides: a run's folder may be longer than the 107 bytes a
        # socket's name can have.)
        here = os.open(folder, os.O_PATH | os.O_DIRECTORY)
        at = f"/proc/self/fd/{here}/t.sock"
        proc = subprocess.Popen(
            [ttyd, "--interface", "t.sock", "/bin/true"], stdin=subprocess.DEVNULL, cwd=folder,
            env=confine.without_client_only(os.environ), stdout=subprocess.DEVNULL,
            stderr=subprocess.DEVNULL, preexec_fn=confine.dumpable_again)  # noqa: PLW1509
        try:
            end = time.monotonic() + SERVING
            while True:
                with socket.socket(socket.AF_UNIX, socket.SOCK_STREAM) as s:
                    s.settimeout(SERVING)
                    try:
                        s.connect(at)
                    except OSError:
                        if proc.poll() is not None or time.monotonic() > end:
                            raise
                        time.sleep(0.02)
                        continue
                    s.sendall(b"GET / HTTP/1.1\r\nHost: localhost\r\nConnection: close\r\n\r\n")
                    got = b""
                    while data := s.recv(1 << 16):
                        got += data
                break
        finally:
            proc.kill()
            proc.wait()
            os.close(here)
    head, _, body = got.partition(b"\r\n\r\n")
    if b" 200 " not in head.split(b"\r\n", 1)[0] + b" " or not body:
        raise OSError("ttyd gave no page")
    return body


# Keeps the calling process, and all it starts, from pushing keys into a terminal as if they had been
#   typed (ioctl TIOCSTI, and TIOCLINUX's paste): a seccomp filter that refuses the two.
def no_pushed_keys():
    ioctls = {"x86_64": (0xC000003E, (16, 0x40000000 | 514)), "aarch64": (0xC00000B7, (29,))}
    # (The 32-bit programs each can run: ioctl is 54 on both.)
    small = {"x86_64": 0x40000003, "aarch64": 0x40000028}
    at = platform.machine()
    if at not in ioctls:
        return
    ld, jeq, ret, allow, refuse = 0x20, 0x15, 0x06, 0x7FFF0000, 0x00050001
    arch, numbers = ioctls[at]
    # Each step: (what, how far when equal, how far when not, value); a call's number is at 0 of what
    # a filter reads, its architecture at 4, its second argument at 24.
    prog = [(ld, 0, 0, 4), (jeq, 0, 2 + len(numbers), arch), (ld, 0, 0, 0)]
    prog += [(jeq, len(numbers) - i + 3, 0, n) for i, n in enumerate(numbers)]
    prog += [(ret, 0, 0, allow),
             (jeq, 0, 6, small[at]), (ld, 0, 0, 0), (jeq, 0, 4, 54),
             (ld, 0, 0, 24), (jeq, 1, 0, termios.TIOCSTI), (jeq, 0, 1, 0x541C),
             (ret, 0, 0, refuse), (ret, 0, 0, allow)]
    raw = b"".join(struct.pack("=HBBI", w, t, f, k) for w, t, f, k in prog)
    steps = ctypes.create_string_buffer(raw, len(raw))
    whole = ctypes.create_string_buffer(struct.pack("@HP", len(prog), ctypes.addressof(steps)))
    libc = ctypes.CDLL(None, use_errno=True)
    # PR_SET_NO_NEW_PRIVS, then PR_SET_SECCOMP with SECCOMP_MODE_FILTER.
    if libc.prctl(38, 1, 0, 0, 0) or libc.prctl(22, 2, whole, 0, 0):
        raise OSError(ctypes.get_errno(), "seccomp")


# Returns: One WebSocket message holding ``data``, as a server sends it.
def framed(data, opcode=2):
    n = len(data)
    size = (bytes([n]) if n < 126 else b"\x7e" + struct.pack(">H", n) if n < 1 << 16
            else b"\x7f" + struct.pack(">Q", n))
    return bytes([0x80 | opcode]) + size + data


# Returns: The first frame in ``buf`` (what it is, whether it is a message's last, its bytes), which it
#   takes off it; None when it is not all there.
# Errors: ValueError for one a browser does not send.
def frame_of(buf):
    if len(buf) < 2:
        return None
    n, at = buf[1] & 0x7F, 2
    if not buf[1] & 0x80 or buf[0] & 0x70:
        raise ValueError("not a browser's frame")
    if n > 125:
        at = 4 if n == 126 else 10
        if len(buf) < at:
            return None
        n = int.from_bytes(buf[2:at], "big")
    if n > SENT:
        raise ValueError("too long")
    if len(buf) < at + 4 + n:
        return None
    mask, data = bytes(buf[at:at + 4]), bytes(buf[at + 4:at + 4 + n])
    opcode, last = buf[0] & 0x0F, bool(buf[0] & 0x80)
    del buf[:at + 4 + n]
    key = int.from_bytes((mask * (n // 4 + 1))[:n], "big")
    return opcode, last, (int.from_bytes(data, "big") ^ key).to_bytes(n, "big")


# One connection to the page's port: a request until its word is accepted, a page of the terminal then.
class Page:
    def __init__(self):
        self.read, self.out, self.said = bytearray(), bytearray(), bytearray()
        # open: it is a page of the terminal. over: it is closed once what waits is sent.
        self.open = self.over = self.sized = False
        # What the terminal showed while the page asked it to wait (its browser draws slower).
        self.paused, self.held = False, bytearray()
        self.end = time.monotonic() + SAYING
        self.asked = time.monotonic()


# The kept terminal: its program, what it showed last, and the pages joined to it.
class Terminal:

    # Serves ``html`` and its pages on ``port``; the first one's word hashes to ``word``. ``start``
    #   starts its program.
    def __init__(self, port, html, title, word):
        self.html, self.title, self.word = html, title, word
        self.shown = collections.deque()
        self.kept = 0
        self.pages = {}
        self.srv = socket.create_server(("127.0.0.1", port))
        self.srv.setblocking(False)

    # Starts ``command`` in it, with ``env``.
    def start(self, command, env):
        self.master, slave = pty.openpty()
        set_size(self.master, *SIZE)
        # In the new process: the terminal is its own, and it can be read by the exec check.
        def ready():
            os.setsid()
            fcntl.ioctl(0, termios.TIOCSCTTY, 0)
            confine.dumpable_again()
            no_pushed_keys()

        self.proc = subprocess.Popen(command, stdin=slave, stdout=slave, stderr=slave, env=env,
                                     preexec_fn=ready)  # noqa: PLW1509 (it has no threads)
        os.close(slave)
        self.ready = selectors.DefaultSelector()
        self.ready.register(self.master, selectors.EVENT_READ, "terminal")
        self.ready.register(self.srv, selectors.EVENT_READ, "new")

    # Keeps ``data``, which the program showed, and gives it to every page.
    def show(self, data):
        self.shown.append(data)
        self.kept += len(data)
        while self.kept > KEPT and len(self.shown) > 1:
            self.kept -= len(self.shown.popleft())
        for conn, page in list(self.pages.items()):
            if page.paused:
                page.held += data
                if len(page.held) > WAITING:
                    self.drop(conn)
            elif page.open:
                self.give(conn, framed(b"0" + data))

    # Sends ``conn`` ``data`` as fast as it takes it; closes one that no longer does.
    def give(self, conn, data=b""):
        page = self.pages[conn]
        page.out += data
        try:
            while page.out:
                del page.out[:conn.send(page.out)]
        except BlockingIOError:
            pass
        except OSError:
            return self.drop(conn)
        if len(page.out) > WAITING or (page.over and not page.out):
            return self.drop(conn)
        self.ready.modify(conn, selectors.EVENT_READ
                          | (selectors.EVENT_WRITE if page.out else 0), "page")

    # Takes ``conn`` away.
    def drop(self, conn):
        if self.pages.pop(conn, None) is not None:
            self.ready.unregister(conn)
            conn.close()

    # Takes a connection that opened. (Of too many that say nothing, the oldest goes.)
    def join(self):
        try:
            conn, _ = self.srv.accept()
        except OSError:
            return
        waiting = [c for c, p in self.pages.items() if not p.open]
        if len(waiting) >= UNSAID:
            self.drop(waiting[0])
        conn.setblocking(False)
        self.pages[conn] = Page()
        self.ready.register(conn, selectors.EVENT_READ, "page")

    # Returns: Whether ``word`` is good. It is then used up, and so are those before it.
    def good(self, word):
        at = word
        for _ in range(SKIPPED):
            at = hashed(at)
            if at == self.word:
                self.word = word
                return True
        return False

    # Answers the request ``conn`` makes with ``head``: the page, or the connection the page opens,
    #   which with a good word is shown what the terminal showed last.
    def answer(self, conn, head):
        page = self.pages[conn]
        first, *lines = head.decode("latin-1").split("\r\n")
        asked = (first.split(" ") + [""])[1].partition("?")[0] if " " in first else ""
        fields = {k.strip().lower(): v.strip() for k, _, v in (x.partition(":") for x in lines)}
        if fields.get("upgrade", "").lower() == "websocket" and fields.get("sec-websocket-key"):
            if self.good(fields.get(HEADER, "")):
                accept = base64.b64encode(hashlib.sha1(
                    fields["sec-websocket-key"].encode() + _WS).digest()).decode()
                page.open = True
                # (What ttyd says first: the window's title, and how its page behaves; pictures
                # a program draws are shown, in Sixel's or iTerm2's way.)
                return self.give(conn, (
                    "HTTP/1.1 101 Switching Protocols\r\nUpgrade: websocket\r\n"
                    f"Connection: Upgrade\r\nSec-WebSocket-Accept: {accept}\r\n"
                    "Sec-WebSocket-Protocol: tty\r\n\r\n").encode()
                    + framed(b"1" + self.title.encode())
                    + framed(b"2" + json.dumps({
                        "titleFixed": self.title, "disableLeaveAlert": True,
                        "enableSixel": True}).encode())
                    + framed(b"0" + b"".join(self.shown)))
            status, kind, body = "403 Forbidden", "text/plain", b"only its own page may open it\n"
        elif not first.startswith(("GET ", "HEAD ")):
            status, kind, body = "405 Method Not Allowed", "text/plain", b""
        elif asked.endswith("/token"):
            status, kind, body = "200 OK", "application/json", b'{"token": ""}'
        elif asked.endswith(("/", "/index.html")):
            status, kind, body = "200 OK", "text/html", self.html
        else:
            status, kind, body = "404 Not Found", "text/plain", b""
        page.over = True
        self.give(conn, (f"HTTP/1.1 {status}\r\nContent-Type: {kind}; charset=utf-8\r\n"
                         f"Content-Length: {len(body)}\r\nConnection: close\r\n\r\n").encode()
                  + (b"" if first.startswith("HEAD ") else body))

    # Reads what ``conn`` sent: its request until it is a page, that page's messages then.
    def hear(self, conn):
        try:
            data = conn.recv(65536)
        except BlockingIOError:
            return
        except OSError:
            data = b""
        if not data:
            return self.drop(conn)
        page = self.pages[conn]
        if page.over:
            return
        page.read += data
        if not page.open:
            at = page.read.find(b"\r\n\r\n")
            if at < 0:
                return self.drop(conn) if len(page.read) > HEAD else None
            head = bytes(page.read[:at])
            del page.read[:at + 4]
            self.answer(conn, head)
        while conn in self.pages and page.open and not page.over:
            try:
                got = frame_of(page.read)
            except ValueError:
                return self.drop(conn)
            if got is None:
                return
            opcode, last, data = got
            if opcode == 8:
                page.over = True
                self.give(conn, framed(data[:2], 8))
            elif opcode == 9:
                self.give(conn, framed(data, 10))
            elif opcode < 3:
                page.said += data
                if len(page.said) > SENT:
                    return self.drop(conn)
                if last:
                    said, page.said = bytes(page.said), bytearray()
                    self.take(conn, page, said)

    # Does what a page's message ``said`` is for, as ttyd does: "0" keys, "1" its size, "2" and "3"
    #   to wait and to go on, and "{" the size it begins with.
    def take(self, conn, page, said):
        kind, body = said[:1], said[1:]
        if kind == b"0":
            while body:
                body = body[os.write(self.master, body):]
        elif kind in (b"1", b"{"):
            try:
                size = json.loads(body if kind == b"1" else said)
                rows, cols = (min(int(size[k]), 0xffff) for k in ("rows", "columns"))
            except (ValueError, KeyError, TypeError):
                return
            if rows > 0 and cols > 0:
                # (Twice with a different one between for a page that just opened, so a program
                # that draws the whole screen draws it again.)
                if not page.sized:
                    page.sized = True
                    set_size(self.master, rows, max(1, cols - 1))
                    time.sleep(0.05)
                set_size(self.master, rows, cols)
        elif kind == b"2":
            page.paused = True
        elif kind == b"3":
            page.paused, held, page.held = False, bytes(page.held), bytearray()
            if held:
                self.give(conn, framed(b"0" + held))

    # Serves the terminal and its pages until the program has ended and all it showed is read.
    def run(self):
        ended = False
        while True:
            for key, now in self.ready.select(0.2):
                if key.data == "terminal":
                    try:
                        data = os.read(self.master, 65536)
                    except OSError:
                        data = b""
                    if data:
                        self.show(data)
                    else:
                        ended = True
                        self.ready.unregister(self.master)
                elif key.data == "new":
                    self.join()
                elif key.fileobj in self.pages:
                    if now & selectors.EVENT_WRITE:
                        self.give(key.fileobj)
                    if key.fileobj in self.pages and now & selectors.EVENT_READ:
                        self.hear(key.fileobj)
            at = time.monotonic()
            for conn, page in list(self.pages.items()):
                if not page.open and at > page.end:
                    self.drop(conn)
                elif page.open and at > page.asked + PING:
                    page.asked = at
                    self.give(conn, framed(b"", 9))
            # (The terminal says it has ended once nothing holds it; a program left behind
            # by the one that ended does not keep the run.)
            if ended or (self.proc.poll() is not None and not self.waiting()):
                break
        self.srv.close()
        for conn, page in list(self.pages.items()):
            page.over = True
            self.give(conn, (framed(b"0" + bytes(page.held)) if page.held else b"")
                      + (framed(struct.pack(">H", 1000), 8) if page.open else b""))
        end = time.monotonic() + LAST
        while time.monotonic() < end and self.pages:
            for conn in list(self.pages):
                self.give(conn)
            time.sleep(0.05)
        return self.proc.wait()

    # Returns: Whether the terminal has something unread now.
    def waiting(self):
        import select

        return bool(select.select([self.master], [], [], 0)[0])

    # Returns: The last of what the terminal showed, as plain text.
    def text(self):
        raw = b"".join(self.shown).decode("utf-8", "replace")
        plain = re.sub(r"\x1b\][^\x07\x1b]*(\x07|\x1b\\)|\x1b[\[(][0-9;?<>=]*[ -/]*[@-~]|\x1b.",
                       "", raw)
        return re.sub(r"[^\n\t -~\u00a0-\uffff]", "", plain)[-4000:]


def main(argv):
    cut = argv.index("--")
    got = dict(zip(argv[:cut:2], argv[1:cut:2], strict=True))
    command = argv[cut + 1:]
    confine.not_dumpable()
    env = {**os.environ, "TERM": "xterm-256color", "COLORTERM": "truecolor"}
    env.pop("NO_COLOR", None)
    # (The port is this process's before the program can start anything of its own.)
    terminal = Terminal(int(got["--port"]), page_of(got["--ttyd"]), got["--title"], got["--word"])
    terminal.start(command, env)

    # A stop closes the terminal: its program is told as it is when a window closes.
    def stop(_sig, _frame):
        for s in (signal.SIGHUP, signal.SIGTERM):
            if terminal.proc.poll() is None:
                terminal.proc.send_signal(s)

    for s in (signal.SIGTERM, signal.SIGINT, signal.SIGHUP):
        signal.signal(s, stop)
    code = terminal.run()
    if code:
        sys.stdout.write(terminal.text().strip() + "\n")
    return 128 - code if code < 0 else code


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
