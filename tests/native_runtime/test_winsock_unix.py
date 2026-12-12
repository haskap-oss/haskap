# tests/native_runtime/test_winsock_unix.py
# Purpose: Tests for harness.runtime.winsock_unix: a real Unix-socket round trip through the
#   cross-platform wrappers, the sockaddr_un layout, and the refusal of over-long paths.
# Used by: pytest.
from __future__ import annotations

import ctypes
import socket
import sys
import threading

import pytest

from harness.runtime import winsock_unix as wu


def test_sockaddr_layout():
    assert ctypes.sizeof(wu.SockaddrUn) == 110
    assert wu.SockaddrUn.sun_family.offset == 0
    assert wu.SockaddrUn.sun_path.offset == 2
    addr = wu._sockaddr("C:\\tmp\\h\u00e9.sock")
    assert addr.sun_family == 1
    assert addr.sun_path == "C:\\tmp\\h\u00e9.sock".encode()


def test_path_limit_refused_with_named_limit():
    wu._sockaddr("a" * 107)
    with pytest.raises(OSError, match="at most 107 bytes"):
        wu._sockaddr("a" * 108)
    with pytest.raises(ValueError):
        wu._sockaddr("")


def test_available_on_this_platform():
    assert isinstance(wu.available(), bool)
    if sys.platform != "win32":
        assert wu.available()


@pytest.mark.skipif(sys.platform == "win32", reason="posix wrappers")
def test_round_trip(tmp_path):
    path = str(tmp_path / "s.sock")
    server = wu.unix_listen(path)
    got = []

    def serve():
        conn, _ = server.accept()
        with conn:
            reader = conn.makefile("rb")
            got.append(reader.readline())
            conn.sendall(b"pong\n")
            got.append(conn.recv(4))

    thread = threading.Thread(target=serve)
    thread.start()
    client = wu.unix_connect(path, timeout=5)
    client.sendall(b"ping\n")
    assert client.makefile("rb").readline() == b"pong\n"
    client.sendall(b"tail")
    client.close()
    thread.join(5)
    server.close()
    assert got == [b"ping\n", b"tail"]
    assert client.family == socket.AF_UNIX


@pytest.mark.skipif(sys.platform == "win32", reason="posix wrappers")
def test_stale_socket_replaced_but_regular_file_kept(tmp_path):
    path = str(tmp_path / "s.sock")
    wu.unix_listen(path).close()
    wu.unix_listen(path).close()
    regular = tmp_path / "f"
    regular.write_text("keep", encoding="utf-8")
    with pytest.raises(OSError, match="not a socket file"):
        wu.unix_listen(str(regular))
    assert regular.read_text(encoding="utf-8") == "keep"


@pytest.mark.skipif(sys.platform == "win32", reason="posix wrappers")
def test_windows_entry_points_refuse_off_windows(tmp_path):
    with pytest.raises(NotImplementedError):
        wu.listen(str(tmp_path / "x"))
    with pytest.raises(NotImplementedError):
        wu.connect(str(tmp_path / "x"))
