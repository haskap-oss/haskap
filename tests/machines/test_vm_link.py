# tests/machines/test_vm_link.py
# Purpose: The link to this PC's Linux VM on Windows (harness.machines.vm_link), both of its
#   sides run here (the guest's side as a child process standing in for the guest, its shell
#   this Python): the command's input and output and its exit status come through; a "local"
#   forward joins a socket here to one on the guest's side and a "reverse" forward the other
#   way; the guest's side can reach only the sockets this side listed (by number), never
#   another; a new connection's data never goes ahead of its OPEN frame; what the transport
#   prints before the link starts is skipped; the guest's sockets
#   are removed when the session ends.
# Used by: pytest (scripts/run_tests.py collects it).

from __future__ import annotations

import json
import os
import subprocess
import sys
import threading
import time
from pathlib import Path

import pytest

from harness.machines import vm_link

LINK = Path(vm_link.__file__).resolve()
ROOT = LINK.parents[2]


# Returns: The argv standing in for the transport: the guest's side of the link, in a child
#   Python whose shell is that Python itself (``prefix``: a line the transport prints first).
def _guest(prefix: str = "") -> list[str]:
    code = (f"import sys; sys.path.insert(0, {str(LINK.parent)!r}); "
            + (f"sys.stdout.buffer.write({prefix.encode()!r}); sys.stdout.flush(); "
               if prefix else "")
            + "import vm_link; vm_link.SHELL = [sys.executable, '-c']; "
              "sys.exit(vm_link.serve())")
    return [sys.executable, "-c", code]


# Runs one session: this side's client in a child process, ``spec`` its forwards and command.
def _client(spec: dict, prefix: str = "", stdin: bytes = b"") -> subprocess.Popen:
    return subprocess.Popen([sys.executable, str(LINK), "client", json.dumps(spec), "--",
                             *_guest(prefix)], stdin=subprocess.PIPE, stdout=subprocess.PIPE,
                            stderr=subprocess.PIPE)


# A Unix socket server answering each connection with what it read, upper-cased, once.
class _Echo:
    def __init__(self, path: Path) -> None:
        self.srv = vm_link.listen(str(path))
        self.path = path
        threading.Thread(target=self._loop, daemon=True).start()

    def _loop(self) -> None:
        while True:
            try:
                conn, _ = self.srv.accept()
            except OSError:
                return
            with conn:
                data = b""
                while not data.endswith(b"\n"):
                    got = conn.recv(100)
                    if not got:
                        break
                    data += got
                conn.sendall(data.upper())

    def close(self) -> None:
        vm_link._close(self.srv)


# A command for the guest's side: connects to ``path`` and prints what it answers to ``line``.
def _dial(path: str, line: str = "hello there\n") -> str:
    return (f"import sys; sys.path.insert(0, {str(LINK.parent)!r}); import vm_link; "
            f"s = vm_link.connect({path!r}); s.sendall({line.encode()!r}); "
            "print(s.makefile('rb').readline().decode().strip())")


def test_the_commands_input_output_and_status_come_through():
    # (Bytes as they are: the stand-in guest may be Windows' Python, whose text adds \r.)
    cmd = ("import sys; data = sys.stdin.buffer.read(); sys.stdout.buffer.write(data.upper()); "
           "sys.stdout.flush(); sys.exit(3)")
    p = _client({"command": cmd})
    out, err = p.communicate(b"from windows\n", timeout=60)
    assert out == b"FROM WINDOWS\n", err
    assert p.returncode == 3


def test_what_the_transport_prints_first_is_skipped():
    p = _client({"command": "print('ok')"}, prefix="welcome to the VM\r\n")
    out, err = p.communicate(timeout=60)
    assert out.strip() == b"ok", err
    assert p.returncode == 0


def test_a_local_forward_joins_a_socket_here_to_one_there(tmp_path):
    there = _Echo(tmp_path / "there.sock")
    here = tmp_path / "here.sock"
    # The command waits for this side to close its input (as the broker there does).
    p = _client({"local": [[str(here), str(tmp_path / "there.sock")]],
                 "command": "import sys; print('ready', flush=True); sys.stdin.read()"})
    try:
        assert p.stdout.readline().strip() == b"ready"
        for word in ("one", "two"):
            with vm_link.connect(str(here)) as s:
                s.settimeout(30)
                s.sendall(word.encode() + b"\n")
                assert s.makefile("rb").readline() == word.upper().encode() + b"\n"
    finally:
        p.stdin.close()
        p.wait(timeout=60)
        there.close()
    assert p.returncode == 0
    # This side's socket is removed when the session ends.
    assert not here.exists()


def test_a_reverse_forward_joins_a_socket_there_to_one_here(tmp_path):
    home = _Echo(tmp_path / "home.sock")
    guest = tmp_path / "guest" / "relay.sock"
    guest.parent.mkdir()
    try:
        p = _client({"reverse": [[str(guest), str(tmp_path / "home.sock")]],
                     "command": _dial(str(guest))})
        out, err = p.communicate(timeout=60)
    finally:
        home.close()
    assert out.strip() == b"HELLO THERE", err
    # The guest's side removes its socket when the session ends.
    assert not guest.exists()


def test_the_guest_reaches_only_the_sockets_this_side_listed(tmp_path):
    # The guest's side names a reverse forward by its number alone: one this side never listed,
    # or a path, is closed and nothing here is connected to.
    other = _Echo(tmp_path / "other.sock")
    listed = _Echo(tmp_path / "listed.sock")
    sent, added = [], []
    link = vm_link.Link(None, None, 1)
    link.send = lambda kind, ch, payload=b"": sent.append((kind, ch))
    link.add = lambda ch, sock: (added.append(ch), sock.close())
    reverse = [str(tmp_path / "listed.sock")]
    try:
        for ch, payload in ((2, {"listener": 1}), (4, {"listener": -1}),
                            (6, {"listener": True}), (8, {"connect": str(other.path)}),
                            (10, {"listener": str(other.path)})):
            vm_link.opened(link, ch, json.dumps(payload).encode(), reverse)
        vm_link.opened(link, 12, b"not json", reverse)
        assert added == [] and sent == [(vm_link.CLOSE, c) for c in (2, 4, 6, 8, 10, 12)]
        vm_link.opened(link, 14, json.dumps({"listener": 0}).encode(), reverse)
        assert added == [14]
    finally:
        other.close()
        listed.close()


# Keeps the frames a Link writes, as (kind, channel, payload).
class _Frames:
    def __init__(self) -> None:
        self.frames: list[tuple[int, int, bytes]] = []

    def write(self, frame: bytes) -> None:
        kind, ch, _n = vm_link._HEAD.unpack(frame[:vm_link._HEAD.size])
        self.frames.append((kind, ch, frame[vm_link._HEAD.size:]))

    def flush(self) -> None:
        pass


def test_a_connection_sends_nothing_before_its_open_frame(tmp_path):
    # What a new connection sends at once is carried only after its OPEN frame (the other side
    # drops data for a channel it has not been told of), however slowly the channel is set up.
    tx = _Frames()
    link = vm_link.Link(None, tx, 1)
    real_add = link.add

    def slow_add(*args, **kwargs):
        c = real_add(*args, **kwargs)
        time.sleep(0.3)
        return c

    link.add = slow_add
    srv = vm_link.listen(str(tmp_path / "here.sock"))
    threading.Thread(target=vm_link._accepting, args=(link, srv, b"{}"), daemon=True).start()
    try:
        with vm_link.connect(str(tmp_path / "here.sock")) as s:
            s.sendall(b"at once\n")
            deadline = time.monotonic() + 10
            while len(tx.frames) < 2 and time.monotonic() < deadline:
                time.sleep(0.05)
            assert [(k, ch) for k, ch, _p in tx.frames[:2]] == [(vm_link.OPEN, 1),
                                                                (vm_link.DATA, 1)]
            assert tx.frames[1][2] == b"at once\n"
    finally:
        link.gone.set()
        link.close_all()
        vm_link._close(srv)


def test_the_link_needs_its_magic_and_refuses_an_oversized_frame():
    r, w = os.pipe()
    with os.fdopen(w, "wb", buffering=0) as feed:
        feed.write(b"x" * 10 + vm_link.MAGIC + vm_link._HEAD.pack(vm_link.DATA, 0, 10 ** 9))
    with os.fdopen(r, "rb", buffering=0) as rx:
        assert vm_link._skip_to_magic(rx)
        assert vm_link.Link(rx, None, 1).recv() is None
    r, w = os.pipe()
    with os.fdopen(w, "wb", buffering=0) as feed:
        feed.write(b"no link here\n")
    with os.fdopen(r, "rb", buffering=0) as rx:
        assert not vm_link._skip_to_magic(rx)


@pytest.mark.skipif(sys.platform == "win32", reason="the guest's side on Linux")
def test_the_guests_sockets_are_this_accounts_alone(tmp_path):
    s = vm_link.listen(str(tmp_path / "x.sock"))
    try:
        assert (os.stat(tmp_path / "x.sock").st_mode & 0o777) == 0o600
    finally:
        s.close()
    (tmp_path / "file").write_text("x")
    with pytest.raises(OSError):
        vm_link.listen(str(tmp_path / "file"))
