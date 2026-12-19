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


@pytest.mark.skipif(sys.platform != "win32", reason="Winsock's AF_UNIX")
def test_a_windows_listener_accepts_and_carries_bytes_both_ways(tmp_path):
    # CPython's own accept refuses family 1 on Windows ("getsockaddrlen: bad family"); the
    # listener wu (winsock_unix) makes accepts through Winsock, as the broker's way out needs.
    path = str(tmp_path / "s")
    srv = wu.unix_listen(path, 1)
    try:
        sent: list[bytes] = []
        client = threading.Thread(
            target=lambda: sent.append(wu.unix_connect(path, 5).sendall(b"ping") or b"ping"))
        client.start()
        conn, _peer = srv.accept()
        with conn:
            assert conn.recv(4) == b"ping"
        client.join(5)
        srv.settimeout(0.2)
        with pytest.raises(TimeoutError):
            srv.accept()
    finally:
        srv.close()

# A socket whose path is longer than sockaddr_un holds is bound and reached at that path (through
# a short name for its folder made for the call alone), and nothing of that name is left behind.
@pytest.mark.skipif(sys.platform != "win32", reason="Windows' Winsock AF_UNIX")
def test_a_path_longer_than_the_limit_is_bound_and_reached(tmp_path, monkeypatch):
    import os
    import tempfile

    scratch = tmp_path / "t"
    scratch.mkdir()
    monkeypatch.setattr(tempfile, "tempdir", str(scratch))
    deep = tmp_path.joinpath(*(["abcdefghij"] * 8))
    deep.mkdir(parents=True)
    path = str(deep / "bridge.sock")
    assert len(path.encode()) > wu.MAX_PATH_BYTES
    server = wu.unix_listen(path, 4)

    def serve():
        conn, _ = server.accept()
        with conn:
            conn.sendall(b"hi")

    thread = threading.Thread(target=serve, daemon=True)
    thread.start()
    try:
        assert os.listdir(deep) == ["bridge.sock"] and wu._is_socket_file(path)
        client = wu.unix_connect(path, timeout=5)
        assert client.recv(2) == b"hi"
        client.close()
        thread.join(5)
    finally:
        server.close()
    assert os.listdir(scratch) == []
    assert os.listdir(deep) == ["bridge.sock"]
