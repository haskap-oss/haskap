# tests/access/test_peers_linux.py
# Purpose: Who connected, from what the Linux kernel shows of it: a program of this computer is told apart from
#   one in a sandbox, whatever either sends.
from __future__ import annotations

import contextlib
import shutil
import socket
import subprocess
import sys
import time

import pytest

from harness.access import peers

pytestmark = pytest.mark.skipif(sys.platform != "linux", reason="reads Linux's /proc")
CLIENT = ("import socket, sys; s = socket.create_connection((sys.argv[1], int(sys.argv[2]))); "
          "s.sendall(b'x'); s.recv(1)")
# What a program may do to hide that it is the one that connected: (after it sent its request, and before).
WAYS = {
    "closes": "s.close(); time.sleep(9)",
    "resets": "s.setsockopt(1, 13, struct.pack('ii', 1, 0)); s.close(); time.sleep(9)",
    "ends": "os._exit(0)",
    "is not to be looked into": "ctypes.CDLL(None).prctl(4, 0, 0, 0, 0); s.recv(1)",
    "leaves it in a message": "a, b = socket.socketpair(); socket.send_fds(b, [b'q'], [s.fileno()]); s.close(); time.sleep(9)",
    "ends its first thread": "threading.Thread(target=s.recv, args=(1,)).start(); ctypes.CDLL(None).syscall(syscall_exit, 0)",
    "has files of a thread": "t = threading.Thread(target=alone); t.start(); time.sleep(9)",
    "waits on a closed one": "threading.Thread(target=s.recv, args=(1,)).start(); time.sleep(0.2); os.close(s.fileno()); time.sleep(9)",
}
HIDES = """
import ctypes, os, platform, socket, struct, sys, threading, time
syscall_exit = 60 if platform.machine() == "x86_64" else 93
def alone():
    ctypes.CDLL(None).unshare(0x400)
    s = socket.create_connection((sys.argv[1], int(sys.argv[2])))
    s.sendall(b"x")
    s.recv(1)
if sys.argv[3] != "has files of a thread":
    s = socket.create_connection((sys.argv[1], int(sys.argv[2])))
    s.sendall(b"x")
"""
SANDBOX = ["bwrap", "--ro-bind", "/", "/", "--proc", "/proc", "--dev", "/dev", "--unshare-pid"]


# Returns: Whether bubblewrap starts a sandbox here.
def _sandboxes() -> bool:
    return bool(shutil.which("bwrap")) and not subprocess.run([*SANDBOX, "true"], check=False, capture_output=True).returncode


# Returns: Who peers says connected when ``wrap`` runs a program that connects to ``address``; ``way``: one of WAYS, if it
#   hides, and it is asked a moment later.
def _who(wrap: list[str], address: str, family: int, way: str = "") -> peers.Caller:
    program = [HIDES + WAYS[way], address] if way else [CLIENT, address]
    with socket.socket(family) as server:
        server.settimeout(20)
        server.bind((address, 0))
        server.listen()
        with subprocess.Popen([*wrap, sys.executable, "-c", *program, str(server.getsockname()[1]), way]) as client:
            conn, _ = server.accept()
            with conn:
                with contextlib.suppress(ConnectionError):
                    conn.recv(1)
                time.sleep(0.5 if way else 0)
                try:
                    return peers.of_connection(conn)
                finally:
                    client.kill() if way else conn.sendall(b"x")
                    client.wait(20)


@pytest.mark.parametrize(("address", "family"), [("127.0.0.1", socket.AF_INET), ("::1", socket.AF_INET6)])
def test_a_program_in_a_sandbox_is_told_from_one_outside(address, family):
    if family == socket.AF_INET6 and not socket.has_dualstack_ipv6():
        pytest.skip("no IPv6 here")
    assert _who([], address, family) == peers.SAME
    if not _sandboxes():
        pytest.skip("bubblewrap cannot start a sandbox here")
    inside = _who(SANDBOX, address, family)
    assert inside.sandboxed and inside.namespace.startswith("pidns:")


# A program in a sandbox that hides that it is the one who connected is not taken for one outside.
@pytest.mark.parametrize("way", WAYS)
def test_a_program_in_a_sandbox_cannot_hide_that_it_is_the_caller(way):
    if not _sandboxes():
        pytest.skip("bubblewrap cannot start a sandbox here")
    who = _who(SANDBOX, "127.0.0.1", socket.AF_INET, way)
    assert who.sandboxed and who.namespace.startswith("pidns:")


# A connection that stands and has no other end on this computer (from another one, or from Windows to the Linux in it) is no
#   sandbox's; one that is closed may have been.
def test_a_caller_that_is_gone_may_have_been_in_a_sandbox():
    for peer in (("",), ("127.0.0.1", 99999), (b"", 1)):
        assert peers.caller(peer, ("127.0.0.1", 2)) == peers.SAME
    assert peers.caller(("127.0.0.1", 1), ("127.0.0.1", 2)) == peers.GONE
