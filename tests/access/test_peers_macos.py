"""Real-kernel checks of harness.access.peers on macOS (libproc, sandbox_check, LOCAL_PEERPID)."""
import json
import os
import socket
import subprocess
import sys
import tempfile
import time
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(ROOT))

from harness.access import peers  # noqa: E402

MAC = sys.platform == "darwin"
SANDBOX = "/usr/bin/sandbox-exec"
# Holds one connection to the given port, prints its own port, then waits (and,
# if told, starts a grandchild that holds a second one).
CLIENT = r"""
import socket, sys, time, subprocess
s = socket.create_connection(("127.0.0.1", int(sys.argv[1])))
print(s.getsockname()[1], flush=True)
if len(sys.argv) > 2:
    g = subprocess.Popen([sys.executable, "-I", "-S", "-c", sys.argv[2], sys.argv[1]], stdout=subprocess.PIPE, text=True)
    print(g.stdout.readline().strip(), g.pid, flush=True)
time.sleep(30)
"""
GRAND = r"""
import socket, sys, time
s = socket.create_connection(("127.0.0.1", int(sys.argv[1])))
print(s.getsockname()[1], flush=True)
time.sleep(30)
"""
POLICY = ('(version 1)(deny default)(allow process-exec process-fork)(allow file-read*)'
          '(allow network-outbound (remote tcp "localhost:%d"))(allow signal (target self))')


@unittest.skipUnless(MAC, "macOS only")
class MacPeers(unittest.TestCase):
    def setUp(self):
        self.srv = socket.socket()
        self.srv.bind(("127.0.0.1", 0))
        self.srv.listen(8)
        self.port = self.srv.getsockname()[1]
        self.kids = []
        self.addCleanup(self.srv.close)
        self.addCleanup(lambda: [k.kill() or k.wait() for k in self.kids])

    def start(self, argv):
        p = subprocess.Popen(argv, stdout=subprocess.PIPE, text=True)
        self.kids.append(p)
        port = int(p.stdout.readline().split()[0])
        conn, peer = self.srv.accept()
        self.addCleanup(conn.close)
        self.assertEqual(peer[1], port)
        return p, conn

    def test_own_process_is_found_and_is_same(self):
        c = socket.create_connection(("127.0.0.1", self.port))
        self.addCleanup(c.close)
        conn, peer = self.srv.accept()
        self.addCleanup(conn.close)
        self.assertEqual(peers.mac_holder(peer, conn.getsockname(), deadline=time.monotonic() + 5),
                         os.getpid())
        self.assertEqual(peers.of_connection(conn), peers.SAME)

    def test_other_unconfined_process_is_found_and_is_same(self):
        p, conn = self.start([sys.executable, "-I", "-S", "-c", CLIENT, str(self.port)])
        self.assertEqual(peers.mac_holder(conn.getpeername(), conn.getsockname(),
                                          deadline=time.monotonic() + 5), p.pid)
        self.assertEqual(peers.of_connection(conn), peers.SAME)

    @unittest.skipUnless(os.path.exists(SANDBOX), "needs sandbox-exec")
    def test_seatbelt_process_is_confined_and_named_by_its_outermost_sandbox(self):
        p, conn = self.start([SANDBOX, "-p", POLICY % self.port, sys.executable, "-I", "-S",
                              "-c", CLIENT, str(self.port), GRAND])
        who = peers.of_connection(conn)
        self.assertEqual(who, peers.Caller(f"seatbelt:{p.pid}", True))
        # Its child holds a second connection; it is named by the same sandbox.
        conn2, peer2 = self.srv.accept()
        self.addCleanup(conn2.close)
        self.assertEqual(peers.of_connection(conn2), who)

    @unittest.skipUnless(os.path.exists(SANDBOX), "needs sandbox-exec")
    def test_two_sandboxes_get_different_names(self):
        a, ca = self.start([SANDBOX, "-p", POLICY % self.port, sys.executable, "-I", "-S", "-c", CLIENT, str(self.port)])
        b, cb = self.start([SANDBOX, "-p", POLICY % self.port, sys.executable, "-I", "-S", "-c", CLIENT, str(self.port)])
        self.assertNotEqual(peers.of_connection(ca).namespace, peers.of_connection(cb).namespace)

    def test_gone_process_and_unknown_connection_are_same(self):
        self.assertFalse(peers.mac_confined(2 ** 22 - 7))
        self.assertEqual(peers.caller(("127.0.0.1", 1), ("127.0.0.1", 2)), peers.SAME)

    def test_unix_peer_pid_from_the_kernel(self):
        d = tempfile.mkdtemp(dir="/tmp")
        path = os.path.join(d, "s")
        srv = socket.socket(socket.AF_UNIX)
        srv.bind(path)
        srv.listen(1)
        self.addCleanup(srv.close)
        code = ("import socket,sys,time;s=socket.socket(socket.AF_UNIX);s.connect(sys.argv[1]);"
                "print(1,flush=True);time.sleep(30)")
        p = subprocess.Popen([sys.executable, "-I", "-S", "-c", code, path], stdout=subprocess.PIPE, text=True)
        self.kids.append(p)
        p.stdout.readline()
        conn, _ = srv.accept()
        self.addCleanup(conn.close)
        self.assertEqual(peers.unix_peer_pid(conn), p.pid)
        self.assertEqual(peers.of_connection(conn), peers.SAME)

    @unittest.skipUnless(os.path.exists(SANDBOX), "needs sandbox-exec")
    def test_unix_peer_in_seatbelt_is_confined(self):
        d = tempfile.mkdtemp(dir="/tmp")
        path = os.path.join(d, "s")
        srv = socket.socket(socket.AF_UNIX)
        srv.bind(path)
        srv.listen(1)
        self.addCleanup(srv.close)
        policy = ('(version 1)(deny default)(allow process-exec process-fork)(allow file-read*)'
                  f'(allow network-outbound (literal "{os.path.realpath(path)}"))')
        code = ("import socket,sys,time;s=socket.socket(socket.AF_UNIX);s.connect(sys.argv[1]);"
                "print(1,flush=True);time.sleep(30)")
        p = subprocess.Popen([SANDBOX, "-p", policy, sys.executable, "-I", "-S", "-c", code, path],
                             stdout=subprocess.PIPE, text=True)
        self.kids.append(p)
        p.stdout.readline()
        conn, _ = srv.accept()
        self.addCleanup(conn.close)
        self.assertEqual(peers.of_connection(conn), peers.Caller(f"seatbelt:{p.pid}", True))


if __name__ == "__main__":
    unittest.main()
