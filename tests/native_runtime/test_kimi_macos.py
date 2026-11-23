"""Kimi Code on a Mac: the Kimi Code CLI in Seatbelt with the Kimi gate as its only way out.

Policy text: the server's inherited-listener rules end the policy and are refused for
anything but a plain confined child; ``verify_profile`` accepts the gate plus that
listener and nothing more. Kernel (real sandbox-exec on this Mac): Seatbelt's port
filter does not keep a listener on loopback (why the server binds nothing), the
inherited 127.0.0.1 listener works through the real supervisor while every bind is
refused, the supervisor refuses a wildcard or mismatched listener, the Kimi probe
passes, and its controls catch a policy without the bind deny. Gate: Kimi's hosts on
443 only. Launch: ``kimi_server.jail_argv`` on a Mac builds the checked Seatbelt
policies for ``kimi web``, ``kimi acp`` and the hook, and refuses while not ready. Card:
unsupported with the readiness reason while not ready, otherwise the normal states.
With the pinned CLI installed (``HASKAP_TOOLCHAINS``), ``kimi web`` itself starts through
``kimi_server.ensure`` in a scratch home and holds only its loopback listener; nothing
signs in and nothing is sent to Kimi.
"""
from __future__ import annotations

import json
import os
import shutil
import socket
import subprocess
import sys
import tempfile
import time
import unittest
from pathlib import Path
from unittest.mock import patch

ROOT = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(ROOT))
_FRESH = "harness.subscription.kimi_server" not in sys.modules

from harness.runtime import macos_net, macos_seatbelt
from harness.subscription import kimi_macos
from harness.subscription import kimi_server as ks

MAC = sys.platform == "darwin" and os.path.isfile(macos_seatbelt.SANDBOX_EXEC)


def tearDownModule():
    if _FRESH:
        import atexit

        atexit.unregister(ks._stop_own_at_exit)
    with kimi_macos._gate_lock:
        for g in kimi_macos._gate:
            g.close()
        kimi_macos._gate.clear()


def _base(extra: str) -> str:
    return ("(version 1)\n(deny default)\n(allow process-exec process-fork)\n"
            f"(allow sysctl-read)\n(allow file-read*)\n{extra}")


# Run inside a policy: binds 0.0.0.0:PORT (SO_REUSEADDR) and listens; prints whether it could.
WILDCARD = r"""import socket,sys
s=socket.socket();s.setsockopt(socket.SOL_SOCKET,socket.SO_REUSEADDR,1)
try:s.bind(('0.0.0.0',int(sys.argv[1])));s.listen(1);print('bound')
except PermissionError:print('refused')"""


class PolicyText(unittest.TestCase):
    def test_inherited_listener_rules_end_the_policy(self):
        policy = macos_seatbelt.profile([tempfile.gettempdir()], net="registries",
                                        proxy="http://127.0.0.1:4000", inherited_listener=5123)
        self.assertEqual(policy.splitlines()[-2:], [
            '(allow network-inbound (local tcp "localhost:5123"))', "(deny network-bind)"])
        for line in macos_seatbelt.PROCESS_INFO_RULES:
            self.assertIn(line, policy.splitlines())

    def test_inherited_listener_is_refused_beside_other_grants(self):
        w = [tempfile.gettempdir()]
        for kw in ({"trusted_outer": True}, {"chrome": True},
                   {"trusted_outer": True, "listeners": ["127.0.0.1:4001"]}):
            with self.assertRaises(ValueError):
                macos_seatbelt.profile(w, inherited_listener=5123, **kw)
        with self.assertRaises(ValueError):
            macos_seatbelt.inherited_listener_rules(0)
        with self.assertRaises(ValueError):
            macos_seatbelt.command(["/bin/true"], w, inherited_listener=(1, 5123))

    def test_command_names_the_descriptor_for_the_supervisor(self):
        argv = macos_seatbelt.command(["/bin/true"], [tempfile.gettempdir()],
                                      inherited_listener=(7, 5123), carry=["KIMI_CODE_HOME"])
        self.assertEqual(argv[6], "child:KIMI_CODE_HOME|listen=7")
        plain = macos_seatbelt.command(["/bin/true"], [tempfile.gettempdir()])
        self.assertEqual(plain[6], "child")
        self.assertNotIn("network-inbound", plain[7])

    def test_verify_profile_allows_only_the_gate_and_the_listener(self):
        gate = macos_net.KimiGate()
        self.addCleanup(gate.close)
        good = macos_seatbelt.profile([tempfile.gettempdir()], inherited_listener=5123,
                                      **macos_net.seatbelt_args(gate))
        self.assertEqual(macos_net.verify_profile(good, gate, listener_port=5123), [])
        # An inbound grant nobody asked for, a different port, no bind deny, a bind grant.
        self.assertTrue(macos_net.verify_profile(good, gate))
        self.assertTrue(macos_net.verify_profile(good, gate, listener_port=5124))
        self.assertTrue(macos_net.verify_profile(good.rsplit("\n", 1)[0], gate,
                                                 listener_port=5123))
        self.assertTrue(macos_net.verify_profile(
            good + '\n(allow network-bind (local tcp "localhost:5123"))', gate,
            listener_port=5123))
        # No network at all (the rotate-token step and the hook check).
        none = macos_seatbelt.profile([tempfile.gettempdir()], sockets=["/tmp/x.sock"])
        self.assertEqual(macos_net.verify_profile(none, None), [])
        self.assertTrue(macos_net.verify_profile(good, None, listener_port=5123))


class KimiGateHosts(unittest.TestCase):
    def test_hosts_are_the_pinned_clis_sign_in_and_api_hosts(self):
        self.assertEqual(macos_net.KIMI_HOSTS,
                         ("auth.kimi.com", "api.kimi.com", "auth.kimi.ai", "api.kimi.ai"))
        with self.assertRaises(ValueError):
            macos_net.KimiGate(("api.kimi.com", "cdn.kimi.com"))
        with self.assertRaises(ValueError):
            macos_net.KimiGate(())

    def test_gate_tunnels_kimi_on_443_and_refuses_the_rest(self):
        echo = kimi_macos._echo()
        self.addCleanup(echo.close)
        gate = macos_net.KimiGate(resolve=lambda h, p: ("127.0.0.1", echo.getsockname()[1]))
        self.addCleanup(gate.close)

        def ask(target):
            s = socket.create_connection(("127.0.0.1", gate.port), timeout=5)
            try:
                s.sendall(f"CONNECT {target} HTTP/1.1\r\nHost: {target}\r\n\r\n".encode())
                return s.recv(200).split(b"\r\n", 1)[0].decode()
            finally:
                s.close()

        self.assertIn(" 200 ", ask("auth.kimi.ai:443"))
        for target in ("example.com:443", "cdn.kimi.com:443", "telemetry-logs.kimi.com:443",
                       "api.kimi.com:80", "code-rc.kimi.com:443"):
            self.assertIn(" 403 ", ask(target), target)
        self.assertEqual(gate.reached(), ["auth.kimi.ai:443"])


@unittest.skipUnless(MAC, "macOS sandbox-exec")
class Kernel(unittest.TestCase):
    def run_in(self, policy, code, *args, pass_fds=()):
        return subprocess.run([macos_seatbelt.SANDBOX_EXEC, "-p", policy, sys.executable, "-I",
                               "-S", "-c", code, *map(str, args)], capture_output=True,
                              text=True, timeout=20, pass_fds=pass_fds,
                              env={"PATH": "/usr/bin:/bin"}, check=False)

    def test_a_port_grant_does_not_keep_a_listener_on_loopback(self):
        # Why the server binds nothing: Seatbelt's local filter matches the port only.
        with socket.socket() as s:
            s.bind(("127.0.0.1", 0))
            port = s.getsockname()[1]
        out = self.run_in(_base(f'(allow network-bind network-inbound (local tcp "localhost:{port}"))'),
                          WILDCARD, port)
        self.assertEqual(out.stdout.strip(), "bound")

    def test_without_the_bind_deny_the_inbound_grant_alone_binds_the_wildcard(self):
        # And why the policy denies every bind beside the inbound grant.
        with socket.socket() as held:
            held.bind(("127.0.0.1", 0))
            held.listen(1)
            port = held.getsockname()[1]
            inbound = f'(allow network-inbound (local tcp "localhost:{port}"))'
            self.assertEqual(self.run_in(_base(inbound), WILDCARD, port).stdout.strip(), "bound")
            self.assertEqual(self.run_in(_base(inbound + "\n(deny network-bind)"), WILDCARD,
                                         port).stdout.strip(), "refused")

    def test_the_kimi_probe_passes_on_this_mac(self):
        summary, problems = kimi_macos.probe()
        self.assertEqual(problems, [])
        self.assertIn("loopback listener made by Haskap", summary)
        self.assertEqual(kimi_macos.LAST_CONTROLS, {**macos_seatbelt.EXPECTED_CONTROLS,
                                                    **kimi_macos.EXPECTED_CONTROLS})

    def test_the_probes_controls_catch_a_policy_without_the_bind_deny(self):
        echo = kimi_macos._echo()
        self.addCleanup(echo.close)
        gate = macos_net.KimiGate(resolve=lambda h, p: ("127.0.0.1", echo.getsockname()[1]))
        self.addCleanup(gate.close)
        with socket.socket() as lst:
            lst.bind(("127.0.0.1", 0))
            lst.listen(4)
            port = lst.getsockname()[1]
            policy = macos_seatbelt.profile([tempfile.gettempdir()], inherited_listener=port,
                                            **macos_net.seatbelt_args(gate))
            weak = policy.rsplit("\n", 1)[0]  # the inbound grant without "(deny network-bind)"
            self.assertTrue(macos_net.verify_profile(weak, gate, listener_port=port))
            client = socket.create_connection(("127.0.0.1", port))
            self.addCleanup(client.close)
            out = self.run_in(weak, kimi_macos.CONTROL_CODE, lst.fileno(), port, gate.port,
                              echo.getsockname()[1], pass_fds=(lst.fileno(),))
            got = json.loads(out.stdout)
            self.assertTrue(got["bind_wildcard_same_port"])
            self.assertNotEqual({k: got.get(k) for k in got},
                                {k: kimi_macos.EXPECTED_CONTROLS[k] for k in got})

    def supervised(self, sock, port, code):
        argv = macos_seatbelt.command([sys.executable, "-I", "-S", "-c", code],
                                      [tempfile.gettempdir()],
                                      inherited_listener=(sock.fileno(), port))
        return subprocess.Popen(argv, pass_fds=(sock.fileno(),), stdout=subprocess.PIPE,
                                text=True, env={"PATH": "/usr/bin:/bin"})

    def test_the_supervisor_hands_over_a_loopback_listener_and_nothing_binds(self):
        code = ("import socket,os\ns=socket.socket(fileno=int({fd}));s.listen(4)\n"
                "c,_=s.accept();c.sendall(b'ok');c.close()\n"
                "t=socket.socket()\ntry:t.bind(('0.0.0.0',0));print('bound')\n"
                "except PermissionError:print('refused')")
        lst = socket.socket()
        lst.bind(("127.0.0.1", 0))
        lst.listen(4)
        lst.set_inheritable(True)
        port = lst.getsockname()[1]
        proc = self.supervised(lst, port, code.replace("{fd}", str(lst.fileno())))
        lst.close()
        client = socket.create_connection(("127.0.0.1", port), timeout=10)
        client.settimeout(10)
        self.assertEqual(client.recv(2), b"ok")
        client.close()
        out, _ = proc.communicate(timeout=20)
        self.assertEqual((proc.returncode, out.strip()), (0, "refused"))

    def test_the_supervisor_refuses_a_wildcard_or_mismatched_listener(self):
        for host, shift in (("0.0.0.0", 0), ("127.0.0.1", 1)):
            lst = socket.socket()
            lst.bind((host, 0))
            lst.listen(1)
            lst.set_inheritable(True)
            port = lst.getsockname()[1]
            argv = macos_seatbelt.command(["/usr/bin/true"], [tempfile.gettempdir()],
                                          inherited_listener=(lst.fileno(), port + shift))
            proc = subprocess.run(argv, pass_fds=(lst.fileno(),), timeout=20,
                                  env={"PATH": "/usr/bin:/bin"}, check=False)
            lst.close()
            self.assertEqual(proc.returncode, 126, host)


class Launch(unittest.TestCase):
    def setUp(self):
        self.root = Path(tempfile.mkdtemp(prefix="haskap-kimi-mac-")).resolve()
        self.addCleanup(shutil.rmtree, self.root, True)
        env = patch.dict(os.environ, {
            "HASKAP_HOME": str(self.root / "home"), "HASKAP_LAYOUT": "xdg",
            "XDG_CONFIG_HOME": str(self.root / "config"), "XDG_DATA_HOME": str(self.root / "data"),
            "XDG_CACHE_HOME": str(self.root / "cache"), "XDG_STATE_HOME": str(self.root / "state")})
        env.start()
        self.addCleanup(env.stop)

    def policy(self, argv):
        return argv[argv.index("--") - 1]

    @unittest.skipUnless(sys.platform == "darwin", "macOS")
    def test_jail_argv_is_refused_while_not_ready(self):
        with patch.object(kimi_macos, "readiness", return_value=(False, "NOT READY: why")), \
                self.assertRaises(ks.ServerError) as err:
            ks.jail_argv(["/usr/bin/true"], ro=[], home=self.root, workdir=self.root)
        self.assertEqual(err.exception.code, "unavailable")
        self.assertIn("NOT READY", str(err.exception))

    @unittest.skipUnless(sys.platform == "darwin", "macOS")
    def test_jail_argv_builds_the_checked_policies(self):
        ks._dirs()
        # The gate is given only outside local-only mode, which the test session sets.
        with patch.object(kimi_macos, "readiness", return_value=(True, "")), \
                patch.object(kimi_macos, "_local_only", return_value=False):
            lst = kimi_macos.listener()
            self.addCleanup(lst.close)
            port = lst.getsockname()[1]
            web = ks.jail_argv(["/usr/bin/true"], ro=[], home=self.root, workdir=self.root,
                               listener=(lst.fileno(), port))
            acp = ks.jail_argv(["/usr/bin/true"], ro=[], home=self.root, workdir=self.root,
                               sockets=[self.root / "tools.sock"])
            hook = ks.jail_argv(["/usr/bin/true"], ro=[], home=self.root, workdir=self.root,
                                network=False)
            env = ks._env(self.root)
        gate = kimi_macos.gate()
        want = f'(allow network-outbound (remote tcp "localhost:{gate.port}"))'
        self.assertTrue(web[6].endswith(f"|listen={lst.fileno()}"))
        self.assertIn("KIMI_CODE_HOME", web[6])
        self.assertEqual(macos_net.verify_profile(self.policy(web), gate, listener_port=port), [])
        self.assertIn(want, self.policy(acp).splitlines())
        self.assertNotIn("network-inbound", self.policy(acp))
        self.assertEqual(macos_net.verify_profile(self.policy(acp), gate), [])
        self.assertEqual(macos_net.verify_profile(self.policy(hook), None), [])
        for argv in (web, acp, hook):
            for line in macos_seatbelt.PROCESS_INFO_RULES:
                self.assertIn(line, self.policy(argv).splitlines())
        self.assertEqual(env["HTTPS_PROXY"], gate.url)
        self.assertEqual(env["TMPDIR"], str(kimi_macos.tmp_dir()))

    def test_with_preload_puts_the_listener_preload_before_the_entry(self):
        self.assertEqual(kimi_macos.with_preload(["node", "main.mjs", "web"]),
                         ["node", "--import=" + kimi_macos.PRELOAD.as_uri(), "main.mjs", "web"])
        self.assertTrue(kimi_macos.PRELOAD.is_file())


class Card(unittest.TestCase):
    def route(self, ready, installed=True):
        from harness import providers
        from harness.providers import accounts
        from harness.subscription import kimi_signin
        from harness.ui import platform_text

        a = providers.adapter("kimi-code")
        with patch.object(kimi_signin, "account", return_value={"state": "ok", "models": []}), \
                patch.object(platform_text, "native_mac", return_value=True), \
                patch.object(kimi_macos, "readiness", return_value=ready), \
                patch.object(ks, "installed", return_value={"version": "2.1.1"} if installed
                             else None):
            return accounts._kimi_code_route(a, {}, None)

    def test_not_ready_is_unsupported_with_the_readiness_reason(self):
        r = self.route((False, ("The Mac's native workflow sandbox is NOT READY, so Kimi Code "
                               "is not started: x.")))
        self.assertEqual(r.state, "unsupported")
        self.assertIn("NOT READY", r.reason)

    def test_ready_is_offered(self):
        self.assertNotEqual(self.route((True, "")).state, "unsupported")
        self.assertEqual(self.route((True, ""), installed=False).state, "not_installed")

    def test_readiness_is_off_outside_the_native_mac_runtime(self):
        with patch.dict(os.environ, {"HASKAP_NATIVE_WORKFLOWS": "0"}):
            ok, why = kimi_macos.readiness()
        self.assertFalse(ok)
        self.assertTrue(why)


@unittest.skipUnless(MAC, "macOS sandbox-exec")
class PinnedCliServer(unittest.TestCase):
    """``kimi web`` from the pinned CLI, started by kimi_server.ensure under the Mac policy."""

    def setUp(self):
        from harness.runtime import toolchains

        if toolchains.kimi_code() is None:
            self.skipTest("the pinned Kimi Code CLI is not installed (HASKAP_TOOLCHAINS)")
        self.root = Path(tempfile.mkdtemp(prefix="haskap-kimi-cli-")).resolve()
        self.addCleanup(shutil.rmtree, self.root, True)
        env = patch.dict(os.environ, {
            "HASKAP_HOME": str(self.root / "home"), "HASKAP_LAYOUT": "xdg",
            "XDG_CONFIG_HOME": str(self.root / "config"), "XDG_DATA_HOME": str(self.root / "data"),
            "XDG_CACHE_HOME": str(self.root / "cache"), "XDG_STATE_HOME": str(self.root / "state"),
            "HASKAP_NATIVE_DESKTOP": "1", "HASKAP_NATIVE_WORKFLOWS": "1"})
        env.start()
        self.addCleanup(env.stop)
        ok, why = kimi_macos.readiness()
        if not ok:
            self.skipTest(why)

    def test_kimi_web_serves_only_on_its_loopback_listener(self):
        from harness.runtime import macos_sockets

        rec = ks.ensure()
        self.addCleanup(ks.stop)
        self.assertEqual(rec["cli_version"], "2.1.1")
        socks = [s for p in ks.tree(rec["pid"]) for s in macos_sockets.tcp_sockets(p)]
        self.assertEqual([(s["state"], str(s["local"][0]), s["local"][1]) for s in socks],
                         [(macos_sockets.TCPS_LISTEN, "127.0.0.1", rec["port"])])
        self.assertEqual(ks.request("GET", "/api/v1/auth").get("managed_provider"), None)
        # The token goes only to the server Haskap started.
        other = socket.socket()
        other.bind(("127.0.0.1", 0))
        other.listen(1)
        self.addCleanup(other.close)
        client = socket.create_connection(other.getsockname())
        self.addCleanup(client.close)
        self.assertTrue(ks._owned_by(client, rec["pid"]))
        self.assertEqual(kimi_macos.gate().reached(), [])
        self.assertTrue(ks.stop())
        deadline = time.monotonic() + 10
        while ks._alive(rec) and time.monotonic() < deadline:
            time.sleep(0.1)
        self.assertFalse(ks._alive(rec))


if __name__ == "__main__":
    unittest.main()
