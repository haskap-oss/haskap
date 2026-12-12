"""The GLM Coding Plan's Claude Code on a Mac: Seatbelt with the Z.ai gate as its only way out.

A real sandbox-exec child started through ClaudeRuntime's own turn command
(``_glm_start`` then ``_command``, the path run_turn uses) reaches the Z.ai host
through the gate and nothing else. The "official CLI" here is a stand-in script in
its own directory (the verified-binary check is patched to name it); the gate's
upstream is a local listener, so nothing contacts Z.ai and no real key is used.
Refusals: readiness NOT READY, and any verify_profile problem. The gate is closed
when the session ends. The Linux path (zai_gate.Gate over a Unix socket and
claude_code.jail_argv) is unchanged.
"""
from __future__ import annotations

import json
import os
import shutil
import socket
import subprocess
import sys
import tempfile
import threading
import unittest
from pathlib import Path
from unittest.mock import patch

ROOT = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(ROOT))

from harness.runtime import macos_net, macos_seatbelt
from harness.subscription import claude_code as cc
from harness.subscription import claude_runtime as cr
from harness.subscription import glm_macos, native_claude

FAKE_KEY = "test-not-a-real-key"
ENDPOINT = "https://api.z.ai/api/anthropic"

PROBE = r"""
import json, os, socket, sys
a = json.loads(os.environ["HASKAP_PROBE"])
out = {"token": os.environ.get("ANTHROPIC_AUTH_TOKEN"),
       "base_url": os.environ.get("ANTHROPIC_BASE_URL"),
       "proxy": os.environ.get("HTTPS_PROXY"),
       "config_dir": os.environ.get("CLAUDE_CONFIG_DIR"),
       "tmp": os.environ.get("CLAUDE_CODE_TMPDIR"),
       "argv_has_key": any(a_ and "test-not-a-real-key" in a_ for a_ in sys.argv)}
def tcp(addr, fam=socket.AF_INET):
    s = socket.socket(fam); s.settimeout(3)
    try:
        s.connect(addr); return "connected"
    except OSError as e:
        return type(e).__name__
    finally:
        s.close()
def connect(host, port):
    u = os.environ["HTTPS_PROXY"].rsplit(":", 1)
    s = socket.create_connection(("127.0.0.1", int(u[1])), timeout=5)
    s.sendall(f"CONNECT {host}:{port} HTTP/1.1\r\nHost: {host}:{port}\r\n\r\n".encode())
    line = s.recv(200).split(b"\r\n", 1)[0].decode()
    if " 200 " in line:
        s.sendall(b"ping"); line += " | " + s.recv(20).decode()
    s.close(); return line
def write(path):
    try:
        with open(path, "w") as fh: fh.write("x")
        return "written"
    except OSError as e:
        return type(e).__name__
def read(path):
    try:
        return open(path).read()
    except OSError as e:
        return type(e).__name__
out["other_loopback"] = tcp(("127.0.0.1", a["other"]))
out["other_localhost6"] = tcp(("::1", a["other"]), socket.AF_INET6)
out["internet_direct"] = tcp(("1.1.1.1", 443))
try:
    socket.getaddrinfo("example.com", 443); out["dns"] = "resolved"
except OSError:
    out["dns"] = "refused"
out["allowed"] = connect("api.z.ai", 443)
out["other_host"] = connect("example.com", 443)
out["other_port"] = connect("api.z.ai", 8443)
out["write_own"] = write(a["own"])
out["write_outside"] = write(a["outside"])
out["read_secret"] = read(a["secret"])
print(json.dumps(out))
"""


def _server(handler):
    s = socket.socket()
    s.bind(("127.0.0.1", 0))
    s.listen(8)

    def run():
        while True:
            try:
                c, _ = s.accept()
            except OSError:
                return
            threading.Thread(target=handler, args=(c,), daemon=True).start()
    threading.Thread(target=run, daemon=True).start()
    return s


def _echo(c):
    try:
        c.sendall(b"pong:" + c.recv(10))
    finally:
        c.close()


def _flags():
    return cr.flags(model="glm-5", instructions="x", mcp={}, session="s-1", resume=False,
                    output_schema=None, max_requests=None)


class _Base(unittest.TestCase):
    def setUp(self):
        self.tmp = Path(tempfile.mkdtemp(prefix="haskap-glm-mac-")).resolve()
        self.addCleanup(shutil.rmtree, self.tmp, True)
        # Scratch data folders: the turn command reads the catalogue, which reads the
        # connections' own model lists from Haskap's state (client_models).
        env = patch.dict(os.environ, {
            "HASKAP_HOME": str(self.tmp / "data-home"), "HASKAP_LAYOUT": "xdg",
            "XDG_CONFIG_HOME": str(self.tmp / "config"), "XDG_DATA_HOME": str(self.tmp / "data"),
            "XDG_CACHE_HOME": str(self.tmp / "cache"), "XDG_STATE_HOME": str(self.tmp / "state")})
        env.start()
        self.addCleanup(env.stop)
        home = self.tmp / "glm"
        self.profile = cc.Profile(route="glm-coding", home_fn=lambda: home, endpoint=ENDPOINT,
                                  allowed_hosts=("api.z.ai",), confined_network=True)
        self.cli = self.tmp / "cli"
        self.cli.mkdir()
        (self.cli / "probe.py").write_text(PROBE, encoding="utf-8")
        script = self.cli / "claude"
        script.write_text(f'#!/bin/sh\nexec "{os.path.realpath(sys.executable)}" -I -S '
                          f'"{self.cli / "probe.py"}" "$@"\n', encoding="utf-8")
        script.chmod(0o755)
        self.found = {"binary": script, "home": self.cli, "version": native_claude.SUPPORTED_VERSION}
        self.upstream = _server(_echo)
        self.addCleanup(self.upstream.close)
        self.gates = []

    def make_gate(self, profile):
        g = macos_net.ZaiGate(profile.allowed_hosts,
                              resolve=lambda h, p: ("127.0.0.1", self.upstream.getsockname()[1]),
                              admit=lambda: True)
        self.gates.append(g)
        self.addCleanup(g.close)
        return g

    def runtime(self):
        rt = cr.ClaudeRuntime(instructions="x", profile=self.profile, credential=FAKE_KEY)
        self.addCleanup(rt.close)
        return rt

    def mac(self, ready=(True, "")):
        stack = [patch.object(glm_macos, "applies", return_value=True),
                 patch.object(glm_macos, "readiness", return_value=ready),
                 patch.object(glm_macos, "gate", side_effect=self.make_gate),
                 patch.object(native_claude, "verified", return_value=self.found)]
        for p in stack:
            p.start()
            self.addCleanup(p.stop)


@unittest.skipUnless(sys.platform == "darwin" and Path(macos_seatbelt.SANDBOX_EXEC).exists(),
                     "needs macOS sandbox-exec")
class MacGlmSession(_Base):
    def test_real_seatbelt_child_reaches_only_zai_through_the_gate(self):
        self.mac()
        rt = self.runtime()
        rt._glm_start()
        self.assertTrue(rt.mac_glm)
        self.assertIsNone(rt.net)
        cc.prepare(self.profile)
        glm_macos.prepare(self.profile)
        jailed, env = rt._command(_flags())
        # Started through macos_seatbelt's supervisor with the policy checked.
        self.assertEqual(jailed[3], str(macos_seatbelt.HERE))
        policy = jailed[jailed.index("--") - 1]
        self.assertEqual(macos_net.verify_profile(policy, rt.gate), [])
        self.assertNotIn(FAKE_KEY, " ".join(jailed))
        other = _server(_echo)
        self.addCleanup(other.close)
        secret = self.tmp / "secret"
        secret.write_text("private", encoding="utf-8")
        env["HASKAP_PROBE"] = json.dumps({
            "other": other.getsockname()[1], "own": str(cc.work_dir(self.profile) / "f"),
            "outside": str(self.tmp / "outside"), "secret": str(secret)})
        # The probe's config is carried like the CLI's own variables.
        jailed = glm_macos.command(_flags(), profile=self.profile, the_gate=rt.gate, env=env)
        done = subprocess.run(jailed, env=env, cwd=str(cc.work_dir(self.profile)),
                              stdin=subprocess.DEVNULL, capture_output=True, text=True, timeout=60, check=False)
        self.assertEqual(done.returncode, 0, done.stderr)
        out = json.loads(done.stdout)
        self.assertEqual(out["token"], FAKE_KEY)
        self.assertEqual(out["base_url"], ENDPOINT)
        self.assertEqual(out["proxy"], rt.gate.url)
        self.assertEqual(out["config_dir"], str(cc.config_dir(self.profile)))
        self.assertEqual(out["tmp"], str(glm_macos.tmp_dir(self.profile)))
        self.assertFalse(out["argv_has_key"])
        for name in ("other_loopback", "other_localhost6", "internet_direct"):
            self.assertIn(out[name], ("PermissionError", "OSError"), (name, out[name]))
        self.assertEqual(out["dns"], "refused")
        self.assertIn(" 200 ", out["allowed"])
        self.assertTrue(out["allowed"].endswith("pong:ping"), out["allowed"])
        self.assertIn("403", out["other_host"])
        self.assertIn("403", out["other_port"])
        self.assertEqual(out["write_own"], "written")
        self.assertEqual(out["write_outside"], "PermissionError")
        self.assertEqual(out["read_secret"], "PermissionError")
        self.assertFalse((self.tmp / "outside").exists())
        self.assertEqual(rt.gate.reached(), ["api.z.ai:443"])
        self.assertEqual(rt.gate.refused(), ["example.com:443", "api.z.ai:8443"])

    def test_gate_is_closed_when_the_session_ends(self):
        self.mac()
        rt = self.runtime()
        rt._glm_start()
        gate = rt.gate
        port = gate.port
        socket.create_connection(("127.0.0.1", port), timeout=2).close()
        rt.close()
        self.assertIsNone(rt.gate)
        self.assertTrue(gate._stop)
        with self.assertRaises(OSError):
            socket.create_connection(("127.0.0.1", port), timeout=2).close()

    def test_purge_closes_the_gate_too(self):
        self.mac()
        rt = self.runtime()
        rt._glm_start()
        gate = rt.gate
        rt.purge()
        self.assertIsNone(rt.gate)
        self.assertTrue(gate._stop)

    def test_any_verify_profile_problem_refuses_the_start(self):
        self.mac()
        rt = self.runtime()
        with patch.object(macos_net, "verify_profile", return_value=["extra network grant: x"]), \
                self.assertRaises(cr.RuntimeUnavailable) as caught:
            rt._glm_start()
        self.assertIn("extra network grant", str(caught.exception))
        self.assertIsNone(rt.gate)
        self.assertFalse(rt.mac_glm)
        self.assertTrue(self.gates[-1]._stop)

    def test_a_real_extra_network_grant_is_refused(self):
        self.mac()
        rt = self.runtime()
        real = glm_macos._grants

        def wider(*a, **k):
            writable, kwargs = real(*a, **k)
            return writable, {**kwargs, "indexes": ["127.0.0.1:9"]}
        with patch.object(glm_macos, "_grants", side_effect=wider):
            with self.assertRaises(cr.RuntimeUnavailable) as caught:
                rt._glm_start()
            self.assertIn("extra network grant", str(caught.exception))
            # And at turn time, on a session started before the policy changed.
        with patch.object(glm_macos, "_grants", side_effect=real):
            rt._glm_start()
        with patch.object(glm_macos, "_grants", side_effect=wider), \
                self.assertRaises(cc.Unavailable):
            rt._command(_flags())

    def test_not_ready_stays_refused_and_starts_no_gate(self):
        self.mac(ready=(False, glm_macos.NOT_READY + ": macOS lets any process of the same "
                        "user read other processes' arguments."))
        rt = self.runtime()
        with self.assertRaises(cr.RuntimeUnavailable) as caught:
            rt._glm_start()
        self.assertIn("NOT READY", str(caught.exception))
        self.assertEqual(self.gates, [])
        self.assertIsNone(rt.gate)

    # A launch checks readiness itself, as the session's start does, whatever opened it.
    def test_no_launch_is_built_while_not_ready(self):
        self.mac()
        rt = self.runtime()
        rt._glm_start()
        with patch.object(glm_macos, "readiness",
                          return_value=(False, glm_macos.NOT_READY + ": probe failed.")), \
                patch.object(macos_seatbelt, "command") as built, \
                self.assertRaises(cc.Unavailable) as caught:
            glm_macos.command(_flags(), profile=self.profile, the_gate=rt.gate)
        self.assertIn("NOT READY", str(caught.exception))
        built.assert_not_called()

    def test_builtin_tools_and_foreign_servers_are_refused_as_for_native_claude(self):
        self.mac()
        rt = self.runtime()
        rt._glm_start()
        args = _flags()
        args[args.index("--tools") + 1] = "Bash"
        with self.assertRaises(cc.Unavailable):
            glm_macos.command(args, profile=self.profile, the_gate=rt.gate)
        bad = cr.flags(model="glm-5", instructions="x", mcp={"foreign": {}}, session="s",
                       resume=False, output_schema=None, max_requests=None)
        with self.assertRaises(cc.Unavailable):
            glm_macos.command(bad, profile=self.profile, the_gate=rt.gate)
        with self.assertRaises(cc.Unavailable):
            glm_macos.command(_flags(), profile=cc.CLAUDE, the_gate=rt.gate)


class Readiness(unittest.TestCase):
    def test_readiness_follows_the_native_workflow_sandbox(self):
        from harness.runtime import macos_sandbox

        with patch.object(glm_macos.sys, "platform", "darwin"), \
                patch.object(glm_macos, "applies", return_value=True), \
                patch.object(glm_macos.os.path, "isfile", return_value=True):
            with patch.object(macos_sandbox, "available", return_value=(False, "helper missing")):
                ok, why = glm_macos.readiness()
                self.assertFalse(ok)
                self.assertIn("NOT READY", why)
                self.assertIn("helper missing", why)
            with patch.object(macos_sandbox, "available", side_effect=RuntimeError("boom")):
                self.assertFalse(glm_macos.readiness()[0])
            with patch.object(macos_sandbox, "available", return_value=(True, "")):
                self.assertEqual(glm_macos.readiness(), (True, ""))
        with patch.object(glm_macos.sys, "platform", "darwin"), \
                patch.object(glm_macos, "applies", return_value=False):
            self.assertEqual(glm_macos.readiness(), (False, glm_macos.NOT_NATIVE))
        with patch.object(glm_macos.sys, "platform", "linux"):
            self.assertFalse(glm_macos.readiness()[0])

    def test_route_is_runnable_exactly_when_ready(self):
        from harness import providers
        from harness.providers import accounts
        from harness.subscription import glm_coding

        a = providers.adapter("glm-coding")
        with patch.object(glm_coding, "key", return_value=("k", None)), \
                patch.object(glm_coding, "account", return_value={}), \
                patch.object(native_claude, "enabled", return_value=True):
            with patch.object(glm_macos, "readiness",
                              return_value=(False, glm_macos.NOT_READY + ": helper missing.")):
                r = accounts._glm_coding_route(a, {}, None)
                self.assertEqual(r.state, "unsupported")
                self.assertIn("NOT READY", r.reason)
                self.assertIn("key is kept", r.reason)
            with patch.object(glm_macos, "readiness", return_value=(True, "")):
                with patch.object(cc, "installed", return_value=None):
                    r = accounts._glm_coding_route(a, {}, None)
                    self.assertEqual(r.state, "not_installed")
                with patch.object(cc, "installed", return_value={"version": "x"}):
                    r = accounts._glm_coding_route(a, {}, None)
                    self.assertEqual(r.state, "ready")


class LinuxPathUnchanged(_Base):
    def test_linux_glm_uses_the_unix_socket_gate_and_bubblewrap(self):
        from harness.subscription import zai_gate

        rt = self.runtime()
        with patch.object(glm_macos, "applies", return_value=False), \
                patch.object(cc, "standin", return_value=None):
            rt._glm_start()
        self.assertFalse(rt.mac_glm)
        self.assertIs(type(rt.gate), zai_gate.Gate)
        self.assertEqual(rt.net, {"socket": rt.gate.path, "ca": None})
        seen = {}

        def jail(argv, **kw):
            seen.update(kw)
            return ["bwrap", "--", *argv]
        with patch.object(cc, "jail_argv", side_effect=jail), \
                patch.object(glm_macos, "command", side_effect=AssertionError("mac path")):
            jailed, env = rt._command(_flags())
        self.assertEqual(jailed[0], "bwrap")
        self.assertEqual(seen["net"], rt.net)
        self.assertEqual(seen["profile"], self.profile)
        self.assertEqual(env["HTTPS_PROXY"], f"http://127.0.0.1:{cc.STANDIN_PORT}")
        self.assertNotIn("CLAUDE_CODE_TMPDIR", env)
        self.assertNotIn("ALL_PROXY", env)
        self.assertEqual(env["ANTHROPIC_AUTH_TOKEN"], FAKE_KEY)
        gate = rt.gate
        rt.close()
        self.assertIsNone(rt.gate)
        self.assertTrue(gate._stop)


class CarriedEnvironment(unittest.TestCase):
    def test_only_valid_non_proxy_names_are_carried(self):
        self.assertEqual(macos_seatbelt.carried_names(["B", "A", "A"]), ["A", "B"])
        for bad in ("HTTPS_PROXY", "NO_PROXY", "ALL_PROXY", "lower", "A=B", "A,B", ""):
            with self.assertRaises(ValueError):
                macos_seatbelt.carried_names([bad])
        argv = macos_seatbelt.command(["/usr/bin/true"], [], carry=["ANTHROPIC_BASE_URL"])
        self.assertEqual(argv[6], "child:ANTHROPIC_BASE_URL")
        self.assertEqual(macos_seatbelt.command(["/usr/bin/true"], [])[6], "child")

    @unittest.skipUnless(sys.platform == "darwin" and Path(macos_seatbelt.SANDBOX_EXEC).exists(),
                         "needs macOS sandbox-exec")
    def test_a_child_gets_carried_names_only(self):
        code = "import os,json;print(json.dumps({k:os.environ.get(k) for k in ('KEEP','DROP')}))"
        argv = macos_seatbelt.command([os.path.realpath(sys.executable), "-I", "-S", "-c", code],
                                      [], carry=["KEEP"])
        done = subprocess.run(argv, env={"PATH": "/usr/bin:/bin", "KEEP": "1", "DROP": "2"},
                              capture_output=True, text=True, timeout=30, check=False)
        self.assertEqual(done.returncode, 0, done.stderr)
        self.assertEqual(json.loads(done.stdout), {"KEEP": "1", "DROP": None})


if __name__ == "__main__":
    unittest.main()
