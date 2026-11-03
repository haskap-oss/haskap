"""Kimi Code's process and socket checks on macOS, from libproc instead of /proc.

Real processes and real loopback sockets on this Mac: ``kimi_server.listening_ports``,
``_owned_by`` (the check before the server token is sent), ``tree``, ``_start_time``
and ``_state_of`` answer as the Linux /proc versions do. The Kimi Code card is
refused in the native Mac app with the readiness reason while Kimi's Mac sandbox is
not ready (tests/native_runtime/test_kimi_macos.py covers the rest).
"""
from __future__ import annotations

import os
import socket
import subprocess
import sys
import time
import unittest
from pathlib import Path
from unittest.mock import patch

ROOT = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(ROOT))
_FRESH = "harness.subscription.kimi_server" not in sys.modules

from harness.runtime import macos_sockets  # noqa: E402
from harness.subscription import kimi_server as ks  # noqa: E402


def tearDownModule():
    # This module started no Kimi server; when it was the one to import the server
    # module, its exit hook (which reads the server record from the person's data
    # folder) has nothing to stop.
    if _FRESH:
        import atexit

        atexit.unregister(ks._stop_own_at_exit)

LISTENER = r"""
import socket, sys, time
s = socket.socket(); s.bind(("127.0.0.1", 0)); s.listen()
print(s.getsockname()[1], flush=True)
accept = sys.argv[1] == "accept"
held = []
while True:
    if accept:
        held.append(s.accept()[0])
    else:
        time.sleep(1)
"""


def _listener(accept: bool) -> tuple[subprocess.Popen, int]:
    # A shell parent so the listener is a child in the tree, as the CLI is.
    proc = subprocess.Popen(["/bin/sh", "-c", f'"{sys.executable}" -I -c "$0" "$1"; :',
                             LISTENER, "accept" if accept else "hold"],
                            stdout=subprocess.PIPE, text=True)
    port = int(proc.stdout.readline())
    return proc, port


@unittest.skipUnless(sys.platform == "darwin", "macOS libproc tables")
class MacSockets(unittest.TestCase):
    def setUp(self):
        self.procs = []

    def tearDown(self):
        for p in self.procs:
            for kid in ks.tree(p.pid) - {p.pid}:
                try:
                    os.kill(kid, 9)
                except OSError:
                    pass
            p.kill()
            p.wait()
            p.stdout.close()

    def start(self, accept=True):
        proc, port = _listener(accept)
        self.procs.append(proc)
        return proc, port

    def test_listening_ports_are_those_of_the_tree(self):
        proc, port = self.start()
        self.assertGreater(len(ks.tree(proc.pid)), 1, "the listener is the shell's child")
        self.assertIn(port, ks.listening_ports(proc.pid))
        other, other_port = self.start()
        self.assertNotIn(other_port, ks.listening_ports(proc.pid))

    def test_token_goes_only_to_the_started_tree(self):
        proc, port = self.start()
        other, _ = self.start()
        with socket.create_connection(("127.0.0.1", port)) as c:
            self.assertEqual(ks._owned_by(c, proc.pid), "")
            why = ks._owned_by(c, other.pid)
            self.assertIn("Another program answered", why)

    def test_an_unaccepted_connection_is_not_taken_for_ours(self):
        proc, port = self.start(accept=False)
        with socket.create_connection(("127.0.0.1", port)) as c:
            with patch.object(macos_sockets.time, "monotonic",
                              side_effect=[0.0] + [10.0] * 50):
                why = ks._owned_by(c, proc.pid)
        self.assertIn("could not tell", why)

    def test_identity_reads(self):
        proc, _ = self.start()
        start = ks._start_time(proc.pid)
        self.assertTrue(start.isdigit())
        self.assertEqual(ks._start_time(proc.pid), start)
        self.assertNotIn(ks._state_of(proc.pid), ("", "Z", "X"))
        self.assertTrue(ks._alive({"pid": proc.pid, "start_time": start}))
        self.assertFalse(ks._alive({"pid": proc.pid, "start_time": start + "1"}))
        kids = ks.tree(proc.pid) - {proc.pid}
        for k in kids:
            os.kill(k, 9)
        proc.kill()
        proc.wait()
        deadline = time.monotonic() + 5
        while any(ks._state_of(k) not in ("", "Z") for k in kids) and time.monotonic() < deadline:
            time.sleep(0.05)
        self.assertEqual(ks._state_of(proc.pid), "")
        self.assertEqual(ks._start_time(proc.pid), "")

    def test_ipv6_listener_is_seen(self):
        s = socket.socket(socket.AF_INET6)
        try:
            s.bind(("::1", 0))
        except OSError:
            self.skipTest("no IPv6 loopback")
        s.listen()
        try:
            self.assertIn(s.getsockname()[1], macos_sockets.listening_ports([os.getpid()]))
        finally:
            s.close()


class MacKimiCardFollowsReadiness(unittest.TestCase):
    def test_signed_in_kimi_is_refused_with_the_readiness_reason_when_not_ready(self):
        from harness import providers
        from harness.providers import accounts
        from harness.subscription import kimi_macos, kimi_signin
        from harness.ui import platform_text

        a = providers.adapter("kimi-code")
        with patch.object(kimi_signin, "account", return_value={"state": "ok", "models": []}), \
                patch.object(platform_text, "native_mac", return_value=True), \
                patch.object(kimi_macos, "readiness",
                             return_value=(False, kimi_macos.NOT_READY + ": x.")):
            r = accounts._kimi_code_route(a, {}, None)
        self.assertEqual(r.state, "unsupported")
        self.assertIn("NOT READY", r.reason)
        self.assertIn("Kimi Code is not started", r.reason)


if __name__ == "__main__":
    unittest.main()
