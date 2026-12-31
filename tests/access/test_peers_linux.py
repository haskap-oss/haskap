# tests/access/test_peers_linux.py
# Purpose: Who connected, from what the Linux kernel shows of it: a program of this computer is told apart from
#   one in a sandbox, whatever either sends.
from __future__ import annotations

import shutil
import socket
import subprocess
import sys

import pytest

from harness.access import peers

pytestmark = pytest.mark.skipif(sys.platform != "linux", reason="reads Linux's /proc")
CLIENT = ("import socket, sys; s = socket.create_connection((sys.argv[1], int(sys.argv[2]))); "
          "s.sendall(b'x'); s.recv(1)")
SANDBOX = ["bwrap", "--ro-bind", "/", "/", "--proc", "/proc", "--dev", "/dev", "--unshare-pid"]


# Returns: Who peers says connected when ``wrap`` runs a program that connects to ``address``.
def _who(wrap: list[str], address: str, family: int) -> peers.Caller:
    with socket.socket(family) as server:
        server.settimeout(20)
        server.bind((address, 0))
        server.listen()
        with subprocess.Popen([*wrap, sys.executable, "-c", CLIENT, address,
                               str(server.getsockname()[1])]) as client:
            conn, _ = server.accept()
            with conn:
                conn.recv(1)
                try:
                    return peers.caller(conn.getpeername(), conn.getsockname(), budget=15)
                finally:
                    conn.sendall(b"x")
                    client.wait(20)


@pytest.mark.parametrize(("address", "family"), [("127.0.0.1", socket.AF_INET), ("::1", socket.AF_INET6)])
def test_a_program_in_a_sandbox_is_told_from_one_outside(address, family):
    if family == socket.AF_INET6 and not socket.has_dualstack_ipv6():
        pytest.skip("no IPv6 here")
    assert _who([], address, family) == peers.SAME
    if not shutil.which("bwrap") or subprocess.run([*SANDBOX, "true"], check=False,
                                                            capture_output=True).returncode:
        pytest.skip("bubblewrap cannot start a sandbox here")
    inside = _who(SANDBOX, address, family)
    assert inside.sandboxed and inside.namespace.startswith("pidns:")


def test_a_caller_that_cannot_be_told_is_one_of_this_computer():
    for peer in (("",), ("", 1), ("127.0.0.1", 99999), ("no address", 5), (b"", 1), ("127.0.0.1", 1)):
        assert peers.caller(peer, ("127.0.0.1", 2)) == peers.SAME
