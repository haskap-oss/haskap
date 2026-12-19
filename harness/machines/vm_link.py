# harness/machines/vm_link.py
# Purpose: One byte stream to this PC's Linux VM on Windows (harness.machines.windows_vm: the
#   standard input and output of `wsl.exe` running a command in Haskap's own WSL distribution,
#   or of the SSH client logged in to the QEMU guest) carrying what an SSH session carries for
#   the Mac's VM (harness.machines.vm_session): one command's standard input and output, and
#   Unix-socket forwards both ways, each connection a channel of its own:
#   * "local": a Unix socket here (Winsock's AF_UNIX) whose connections are joined to a Unix
#     socket in the guest (Haskap's broker there);
#   * "reverse": a Unix socket the guest's side listens on (0600, in a folder Haskap made 0700)
#     whose connections are joined to a Unix socket here (the run's model relay, its command
#     check, its questions to the person). The guest names a reverse forward only by its
#     number, so it can reach only the sockets this side listed, never another of this PC's.
#   Both sides are this file, standard library only (the guest's side runs on the guest's
#   python3 with -I; on Windows harness.runtime.winsock_unix is loaded from its own file). The
#   guest's side writes MAGIC first, and this side skips anything before it (a line the
#   transport itself printed).
# Used by: harness.machines.windows_vm (link_argv: the command a session's process runs),
#   tests/machines/test_vm_link.py, tests/machines/test_real_windows_vm.py.
#
# Usage: vm_link.py client SPEC -- TRANSPORT_ARGV...   (this PC; SPEC is JSON:
#          {"local": [[here, there]...], "reverse": [[there, here]...], "command": "..."})
#        vm_link.py serve                              (the guest; told the rest by the client)

from __future__ import annotations

import contextlib
import json
import os
import queue
import socket
import struct
import subprocess
import sys
import threading

MAGIC = b"HXLINK1\n"
# Frames: kind (1 byte), channel (4), length (4), then the payload.
_HEAD = struct.Struct(">BII")
HELLO, OPEN, DATA, EOF, CLOSE, EXIT = 1, 2, 3, 4, 5, 6
# Channel 0 is the command's standard input and output.
STDIO = 0
CHUNK = 65536
# How many frames may wait for one channel's socket before the whole stream waits for it.
QUEUED = 64
# How far into the stream MAGIC may come (what the transport printed before it).
MAGIC_WITHIN = 65536
# What the guest's side runs the command with.
SHELL = ["/bin/sh", "-c"]


# Returns: The module of Unix sockets on this computer: socket.AF_UNIX itself, or on Windows
#   harness.runtime.winsock_unix loaded from its file beside this package (it imports nothing
#   of Haskap).
def _unix():
    if sys.platform != "win32":
        return None
    import importlib.util

    path = os.path.join(os.path.dirname(os.path.dirname(os.path.abspath(__file__))),
                        "runtime", "winsock_unix.py")
    spec = importlib.util.spec_from_file_location("_hx_winsock_unix", path)
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    return mod


_WIN = _unix()


# Returns: A socket listening at Unix socket ``path`` (a stale socket file there replaced),
#   readable and writable by this account alone.
# Errors: OSError when something other than a socket is at ``path``.
def listen(path: str) -> socket.socket:
    if _WIN is not None:
        return _WIN.unix_listen(path)
    if os.path.lexists(path):
        import stat

        if not stat.S_ISSOCK(os.lstat(path).st_mode):
            raise OSError(17, f"{path} exists and is not a socket; not replacing it")
        os.unlink(path)
    s = socket.socket(socket.AF_UNIX, socket.SOCK_STREAM)
    old = os.umask(0o177)
    try:
        s.bind(path)
    finally:
        os.umask(old)
    os.chmod(path, 0o600)
    s.listen(64)
    return s


# Returns: A socket connected to Unix socket ``path``.
# Errors: OSError when nothing listens there.
def connect(path: str) -> socket.socket:
    if _WIN is not None:
        s = _WIN.unix_connect(path, timeout=10)
        s.settimeout(None)
        return s
    s = socket.socket(socket.AF_UNIX, socket.SOCK_STREAM)
    try:
        s.settimeout(10)
        s.connect(path)
        s.settimeout(None)
    except OSError:
        s.close()
        raise
    return s


# Closes ``s`` so a thread blocked reading it wakes (shut down first: on Windows closing alone
# leaves a blocked recv waiting).
def _close(s: socket.socket) -> None:
    for step in (lambda: s.shutdown(socket.SHUT_RDWR), s.close):
        try:
            step()
        except OSError:
            pass


# One connection carried as a channel: what arrives for it is written to its socket by a thread
# of its own (so one slow socket holds only its own frames, up to QUEUED of them), and what its
# socket sends is read by another and sent as frames, once ``reading`` is called (so a channel
# this side opens sends nothing before its OPEN frame).
class _Channel:

    def __init__(self, link: Link, ch: int, sock: socket.socket) -> None:
        self.link, self.ch, self.sock = link, ch, sock
        self.out: queue.Queue = queue.Queue(QUEUED)
        self.closed = False
        threading.Thread(target=self._write, daemon=True).start()

    # Starts sending what the socket sends.
    def reading(self) -> None:
        threading.Thread(target=self._read, daemon=True).start()

    # Sends what the socket sends, then EOF (its end) or CLOSE (an error).
    def _read(self) -> None:
        try:
            while True:
                data = self.sock.recv(CHUNK)
                if not data:
                    self.link.send(EOF, self.ch)
                    return
                self.link.send(DATA, self.ch, data)
        except OSError:
            if not self.closed:
                self.link.send(CLOSE, self.ch)
                self.link.drop(self.ch)

    # Writes what arrived for it: bytes, None for the other side's end (its writing shut),
    # False for closed.
    def _write(self) -> None:
        while True:
            item = self.out.get()
            if item is False:
                return
            try:
                if item is None:
                    self.sock.shutdown(socket.SHUT_WR)
                else:
                    self.sock.sendall(item)
            except OSError:
                self.link.send(CLOSE, self.ch)
                self.link.drop(self.ch)
                return

    def put(self, item) -> None:
        if not self.closed:
            self.out.put(item)

    def close(self) -> None:
        if not self.closed:
            self.closed = True
            _close(self.sock)
            try:
                self.out.put_nowait(False)
            except queue.Full:
                pass


# The stream's two ends: frames read from ``rx`` (a binary file) and written to ``tx`` (one
# writer at a time); ``first`` is the parity of the channels this side opens (1 here, 2 in the
# guest), so the two sides never pick the same number.
class Link:

    def __init__(self, rx, tx, first: int) -> None:
        self.rx, self.tx = rx, tx
        self.lock = threading.Lock()
        self.chans: dict[int, _Channel] = {}
        self.next = first
        self.gone = threading.Event()

    def send(self, kind: int, ch: int, payload: bytes = b"") -> None:
        frame = _HEAD.pack(kind, ch, len(payload)) + payload
        with self.lock:
            try:
                self.tx.write(frame)
                self.tx.flush()
            except (OSError, ValueError):
                self.gone.set()

    # Returns: A new channel number of this side's.
    def new(self) -> int:
        with self.lock:
            ch, self.next = self.next, self.next + 2
        return ch

    # Carries ``sock`` as channel ``ch``; what it sends is sent from now on unless ``reading``
    # is False (the caller then starts it). Returns: The channel.
    def add(self, ch: int, sock: socket.socket, reading: bool = True) -> _Channel:
        c = self.chans[ch] = _Channel(self, ch, sock)
        if reading:
            c.reading()
        return c

    def drop(self, ch: int) -> None:
        c = self.chans.pop(ch, None)
        if c is not None:
            c.close()

    # Returns: The next frame (kind, channel, payload), or None at the stream's end.
    def recv(self):
        head = _read_exact(self.rx, _HEAD.size)
        if head is None:
            return None
        kind, ch, n = _HEAD.unpack(head)
        if n > 4 * CHUNK:
            return None
        payload = _read_exact(self.rx, n) if n else b""
        return None if payload is None else (kind, ch, payload)

    # Handles a frame for a connection's channel (DATA, EOF, CLOSE).
    # Returns: Whether it was one.
    def carry(self, kind: int, ch: int, payload: bytes) -> bool:
        c = self.chans.get(ch)
        if kind == DATA:
            if c is not None:
                c.put(payload)
        elif kind == EOF:
            if c is not None:
                c.put(None)
        elif kind == CLOSE:
            self.drop(ch)
        else:
            return False
        return True

    def close_all(self) -> None:
        for ch in list(self.chans):
            self.drop(ch)


# Returns: ``n`` bytes read from ``f``, or None when it ends first.
def _read_exact(f, n: int):
    buf = b""
    while len(buf) < n:
        try:
            got = f.read(n - len(buf))
        except (OSError, ValueError):
            return None
        if not got:
            return None
        buf += got
    return buf


# Reads ``f`` up to and including MAGIC. Returns: Whether it came within MAGIC_WITHIN bytes.
def _skip_to_magic(f) -> bool:
    seen = b""
    while len(seen) < MAGIC_WITHIN:
        b = _read_exact(f, 1)
        if b is None:
            return False
        seen += b
        if seen.endswith(MAGIC):
            return True
    return False


# Accepts connections on ``srv`` and opens each as a channel, ``hello`` (the OPEN frame's
# payload) telling the other side where it goes. What a connection sends is carried only after
# its OPEN frame, or the other side would drop it as for no channel.
def _accepting(link: Link, srv: socket.socket, hello: bytes) -> None:
    while not link.gone.is_set():
        try:
            conn, _ = srv.accept()
        except OSError:
            return
        ch = link.new()
        c = link.add(ch, conn, reading=False)
        link.send(OPEN, ch, hello)
        c.reading()


# ---------------------------------------------------------------- this PC's side


# Joins channel ``ch``, which the guest's side opened (``payload``: {"listener": its number}),
# to the socket here of that reverse forward (``reverse``: this side's list); closed when the
# number is not one of them or nothing listens there. The guest never names a path here.
def opened(link: Link, ch: int, payload: bytes, reverse: list[str]) -> None:
    try:
        i = json.loads(payload)["listener"]
        if not isinstance(i, int) or isinstance(i, bool) or not 0 <= i < len(reverse):
            raise ValueError(i)
        link.add(ch, connect(reverse[i]))
    except (OSError, ValueError, KeyError, TypeError):
        link.send(CLOSE, ch)


# Runs the session: ``transport`` (argv) started with its standard input and output as the
# stream, told ``spec`` (its reverse forwards' guest paths and the command); this process's
# standard input goes to the command and the command's output comes out here; each "local"
# forward listened for here. Returns: The command's exit status (255 when the stream ended
# without one).
def client(spec: dict, transport: list[str]) -> int:
    proc = subprocess.Popen(transport, stdin=subprocess.PIPE, stdout=subprocess.PIPE,
                            bufsize=0)
    if not _skip_to_magic(proc.stdout):
        proc.kill()
        print("the Linux VM's link did not start", file=sys.stderr)
        return 255
    link = Link(proc.stdout, proc.stdin, 1)
    reverse = [str(here) for _there, here in spec.get("reverse") or ()]
    link.send(HELLO, STDIO, json.dumps({
        "listen": [str(there) for there, _here in spec.get("reverse") or ()],
        "command": spec.get("command") or ""}).encode())
    servers = []
    for here, there in spec.get("local") or ():
        srv = listen(str(here))
        servers.append((srv, str(here)))
        threading.Thread(target=_accepting, daemon=True,
                         args=(link, srv, json.dumps({"connect": str(there)}).encode())).start()
    out = sys.stdout.buffer

    def stdin_pump() -> None:
        src = sys.stdin.buffer
        while True:
            try:
                data = src.read1(CHUNK) if hasattr(src, "read1") else src.read(CHUNK)
            except (OSError, ValueError):
                data = b""
            if not data:
                link.send(EOF, STDIO)
                return
            link.send(DATA, STDIO, data)

    threading.Thread(target=stdin_pump, daemon=True).start()
    status = 255
    try:
        while True:
            frame = link.recv()
            if frame is None:
                break
            kind, ch, payload = frame
            if ch == STDIO and kind == DATA:
                out.write(payload)
                out.flush()
            elif kind == EXIT:
                status = int(payload or b"255")
                break
            elif kind == OPEN:
                opened(link, ch, payload, reverse)
            else:
                link.carry(kind, ch, payload)
    finally:
        link.gone.set()
        link.close_all()
        for srv, path in servers:
            _close(srv)
            try:
                os.unlink(path)
            except OSError:
                pass
        try:
            proc.stdin.close()
        except OSError:
            pass
        try:
            proc.wait(timeout=10)
        except subprocess.TimeoutExpired:
            proc.kill()
    return status


# ---------------------------------------------------------------- the guest's side


# Serves the session on this process's standard input and output: told by HELLO the reverse
# forwards to listen for and the command to run (``/bin/sh -c``), listens for them first, runs
# the command, carries every channel, and ends (its sockets removed) when the command has ended
# and its output is sent, or when the stream ends.
def serve() -> int:
    rx, tx = sys.stdin.buffer, sys.stdout.buffer
    tx.write(MAGIC)
    tx.flush()
    link = Link(rx, tx, 2)
    first = link.recv()
    if first is None or first[0] != HELLO:
        return 2
    hello = json.loads(first[2])
    servers = []
    for i, path in enumerate(hello.get("listen") or ()):
        srv = listen(str(path))
        servers.append((srv, str(path)))
        threading.Thread(target=_accepting, daemon=True,
                         args=(link, srv, json.dumps({"listener": i}).encode())).start()
    proc = subprocess.Popen([*SHELL, hello.get("command") or "true"],
                            stdin=subprocess.PIPE, stdout=subprocess.PIPE, bufsize=0)

    def output() -> None:
        while True:
            data = proc.stdout.read(CHUNK)
            if not data:
                break
            link.send(DATA, STDIO, data)
        link.send(EXIT, STDIO, str(proc.wait()).encode())
        link.gone.set()

    done = threading.Thread(target=output, daemon=True)
    done.start()

    def frames() -> None:
        while True:
            frame = link.recv()
            if frame is None:
                break
            kind, ch, payload = frame
            if ch == STDIO and kind == DATA:
                try:
                    proc.stdin.write(payload)
                    proc.stdin.flush()
                except (OSError, ValueError):
                    pass
            elif ch == STDIO and kind == EOF:
                try:
                    proc.stdin.close()
                except OSError:
                    pass
            elif kind == OPEN:
                try:
                    link.add(ch, connect(str(json.loads(payload)["connect"])))
                except (OSError, ValueError, KeyError, TypeError):
                    link.send(CLOSE, ch)
            else:
                link.carry(kind, ch, payload)
        # The stream ended (this PC's side is gone): the command is stopped.
        link.gone.set()
        if proc.poll() is None:
            proc.terminate()

    threading.Thread(target=frames, daemon=True).start()
    link.gone.wait()
    done.join(timeout=30)
    link.close_all()
    for srv, path in servers:
        _close(srv)
        try:
            os.unlink(path)
        except OSError:
            pass
    return 0


def main(argv: list[str]) -> int:
    if argv[:1] == ["serve"]:
        return serve()
    if argv[:1] == ["client"] and len(argv) >= 4 and argv[2] == "--":
        return client(json.loads(argv[1]), argv[3:])
    print("usage: vm_link.py client SPEC -- TRANSPORT... | serve", file=sys.stderr)
    return 2


if __name__ == "__main__":
    code = main(sys.argv[1:])
    # (Ended at once: the client's thread reading its standard input may still be blocked in
    # it, which Python's own exit would wait on and fail at.)
    with contextlib.suppress(Exception):
        sys.stdout.flush()
        sys.stderr.flush()
    os._exit(code)
