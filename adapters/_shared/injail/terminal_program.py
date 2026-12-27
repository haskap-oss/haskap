# adapters/_shared/injail/terminal_program.py
# Purpose: Runs a project's own interactive terminal program (goose session, jcode's screen) in
#   a real terminal of the jail that the person sees and types in from their browser:
#   * this process opens the terminal, starts the program in it and keeps it running while no
#     browser is connected, so a page that is closed or reloaded ends nothing: the page opened
#     next is shown what was on the terminal last and goes on. Two pages show the same terminal,
#     which takes the size of the one used last;
#   * the pinned ttyd serves the page on the jail's loopback, where Haskap's live preview finds
#     it; for each page it starts this file with --attach, which joins that page to the terminal;
#   * when the program ends, ttyd ends and the program's status is this one's. When it failed,
#     the last of what it showed is written to the run's output. A stop closes the terminal, as
#     closing a window does.
#   The page's own programs (ttyd, --attach) are started without the run's grant
#   (HASKAP_CLIENT_ONLY), and this process is closed to the other programs of the jail.
# Used by: adapters/_shared/terminal.py (Linux only: a pseudo-terminal). Standard library only,
#   run with the system python and -I.
#
#   python3 -I terminal_program.py --ttyd TTYD --port PORT --title TITLE -- PROGRAM [ARGS...]
#   python3 -I terminal_program.py --attach NAME            (started by ttyd, for each page)

import collections
import fcntl
import os
import pty
import re
import secrets
import selectors
import signal
import socket
import struct
import subprocess
import sys
import termios
import time

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))

import confine

# How much of what the terminal showed is kept for a page that is opened later, in bytes.
KEPT = 1 << 18
# What a page may have waiting unsent before it is closed (its browser is gone), in bytes.
WAITING = 1 << 23
# The terminal's size until a page says its own.
SIZE = (30, 100)
# How large the page draws one character, in pixels (width, height): a program that draws
#   pictures fits them to it.
CHARACTER = (7, 15)
# How long the pages have to take the last of the output, in seconds.
LAST = 1.0


# Sets the size of terminal ``fd`` to ``rows`` and ``cols``.
def set_size(fd, rows, cols):
    fcntl.ioctl(fd, termios.TIOCSWINSZ, struct.pack(
        "HHHH", rows, cols, min(cols * CHARACTER[0], 0xffff), min(rows * CHARACTER[1], 0xffff)))


# Returns: The size of terminal ``fd``: (rows, columns).
def size_of(fd):
    return struct.unpack("HHHH", fcntl.ioctl(fd, termios.TIOCGWINSZ, bytes(8)))[:2]


# Returns: What a page sends as ``kind`` ("d": keys; "s": its size): its kind, length, bytes.
def message(kind, data):
    return kind.encode() + struct.pack(">I", len(data)) + data


# Joins the page whose terminal is this process's own to the kept one named ``name``, until
#   either ends.
def attach(name):
    import tty

    conn = socket.socket(socket.AF_UNIX, socket.SOCK_STREAM)
    conn.connect("\0" + name)
    was = termios.tcgetattr(0)
    tty.setraw(0)

    def resized(_sig=None, _frame=None):
        conn.sendall(message("s", struct.pack(">HH", *size_of(0))))

    signal.signal(signal.SIGWINCH, resized)
    resized()
    ready = selectors.DefaultSelector()
    ready.register(0, selectors.EVENT_READ)
    ready.register(conn, selectors.EVENT_READ)
    try:
        while True:
            for key, _ in ready.select():
                if key.fileobj == 0:
                    data = os.read(0, 65536)
                    if not data:
                        return 0
                    # (Its size is not said in the middle of its keys.)
                    signal.pthread_sigmask(signal.SIG_BLOCK, {signal.SIGWINCH})
                    conn.sendall(message("d", data))
                    signal.pthread_sigmask(signal.SIG_UNBLOCK, {signal.SIGWINCH})
                else:
                    data = conn.recv(65536)
                    if not data:
                        return 0
                    while data:
                        data = data[os.write(1, data):]
    except OSError:
        return 0
    finally:
        termios.tcsetattr(0, termios.TCSADRAIN, was)


# The kept terminal: its program, what it showed last, and the pages joined to it.
class Terminal:

    def __init__(self, command, env, name):
        self.master, slave = pty.openpty()
        set_size(self.master, *SIZE)
        # In the new process: the terminal is its own, and it can be read by the exec check.
        def ready():
            os.setsid()
            fcntl.ioctl(0, termios.TIOCSCTTY, 0)
            confine.dumpable_again()

        self.proc = subprocess.Popen(command, stdin=slave, stdout=slave, stderr=slave, env=env,
                                     preexec_fn=ready)  # noqa: PLW1509 (it has no threads)
        os.close(slave)
        self.shown = collections.deque()
        self.kept = 0
        self.pages = {}
        self.srv = socket.socket(socket.AF_UNIX, socket.SOCK_STREAM)
        self.srv.bind("\0" + name)
        self.srv.listen(16)
        self.ready = selectors.DefaultSelector()
        self.ready.register(self.master, selectors.EVENT_READ, "terminal")
        self.ready.register(self.srv, selectors.EVENT_READ, "page")

    # Keeps ``data``, which the program showed, and gives it to every page.
    def show(self, data):
        self.shown.append(data)
        self.kept += len(data)
        while self.kept > KEPT and len(self.shown) > 1:
            self.kept -= len(self.shown.popleft())
        for conn in list(self.pages):
            self.give(conn, data)

    # Sends page ``conn`` ``data`` as fast as it takes it; closes one that no longer does.
    def give(self, conn, data=b""):
        page = self.pages[conn]
        page["out"] += data
        try:
            while page["out"]:
                del page["out"][:conn.send(page["out"])]
        except BlockingIOError:
            pass
        except OSError:
            return self.drop(conn)
        if len(page["out"]) > WAITING:
            return self.drop(conn)
        self.ready.modify(conn, selectors.EVENT_READ
                          | (selectors.EVENT_WRITE if page["out"] else 0), "keys")

    # Takes page ``conn`` away.
    def drop(self, conn):
        self.pages.pop(conn, None)
        self.ready.unregister(conn)
        conn.close()

    # Joins a page that opened: it is shown what the terminal showed last.
    def join(self):
        conn, _ = self.srv.accept()
        conn.setblocking(False)
        self.pages[conn] = {"in": bytearray(), "out": bytearray(), "sized": False}
        self.ready.register(conn, selectors.EVENT_READ, "keys")
        self.give(conn, b"".join(self.shown))

    # Reads what page ``conn`` sent: its keys go to the terminal; its size becomes the
    #   terminal's, twice with a different one between for a page that just opened, so a
    #   program that draws the whole screen draws it again.
    def keys(self, conn):
        try:
            data = conn.recv(65536)
        except BlockingIOError:
            return
        except OSError:
            data = b""
        if not data:
            return self.drop(conn)
        page = self.pages[conn]
        page["in"] += data
        while len(page["in"]) >= 5:
            n = struct.unpack(">I", page["in"][1:5])[0]
            if len(page["in"]) < 5 + n:
                return
            kind, body = page["in"][:1], bytes(page["in"][5:5 + n])
            del page["in"][:5 + n]
            if kind == b"d":
                while body:
                    body = body[os.write(self.master, body):]
            elif kind == b"s" and n == 4:
                rows, cols = struct.unpack(">HH", body)
                if rows and cols:
                    if not page["sized"]:
                        page["sized"] = True
                        set_size(self.master, rows, max(1, cols - 1))
                        time.sleep(0.05)
                    set_size(self.master, rows, cols)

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
                elif key.data == "page":
                    self.join()
                elif key.fileobj in self.pages:
                    if now & selectors.EVENT_WRITE:
                        self.give(key.fileobj)
                    if key.fileobj in self.pages and now & selectors.EVENT_READ:
                        self.keys(key.fileobj)
            # (The terminal says it has ended once nothing holds it; a program left behind
            # by the one that ended does not keep the run.)
            if ended or (self.proc.poll() is not None and not self.waiting()):
                break
        end = time.monotonic() + LAST
        while time.monotonic() < end and any(p["out"] for p in self.pages.values()):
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
    if argv[:1] == ["--attach"]:
        return attach(argv[1])
    cut = argv.index("--")
    got = dict(zip(argv[:cut:2], argv[1:cut:2], strict=True))
    command = argv[cut + 1:]
    confine.not_dumpable()
    name = "haskap-terminal-" + secrets.token_hex(8)
    env = {**os.environ, "TERM": "xterm-256color", "COLORTERM": "truecolor"}
    env.pop("NO_COLOR", None)
    terminal = Terminal(command, env, name)
    page = subprocess.Popen(
        [got["--ttyd"], "--interface", "127.0.0.1", "--port", got["--port"], "--writable",
         "--client-option", "titleFixed=" + got["--title"],
         "--client-option", "disableLeaveAlert=true",
         # (Pictures a program draws in it, in Sixel's or iTerm2's way.)
         "--client-option", "enableSixel=true",
         "/usr/bin/python3", "-I", os.path.abspath(__file__), "--attach", name],
        env=confine.without_client_only(os.environ), stdin=subprocess.DEVNULL,
        stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL, preexec_fn=confine.dumpable_again)  # noqa: PLW1509

    # A stop closes the terminal: its program is told as it is when a window closes.
    def stop(_sig, _frame):
        for s in (signal.SIGHUP, signal.SIGTERM):
            if terminal.proc.poll() is None:
                terminal.proc.send_signal(s)

    for s in (signal.SIGTERM, signal.SIGINT, signal.SIGHUP):
        signal.signal(s, stop)
    code = terminal.run()
    page.terminate()
    page.wait()
    if code:
        sys.stdout.write(terminal.text().strip() + "\n")
    return 128 - code if code < 0 else code


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
