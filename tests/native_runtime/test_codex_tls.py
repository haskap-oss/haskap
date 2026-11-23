"""Native Codex checks certificates without the keychain daemons, and says so at readiness.

The pinned Codex 0.160.1 under its Seatbelt policy failed every request in about 100 ms
("Connection failed: error sending request"): its default TLS backend is
Security.framework, which needs com.apple.trustd and com.apple.SecurityServer, and the
policy grants neither (SecurityServer would hand out keychain items over IPC). The fix
gives Codex macOS's own CA bundle by name (``native_codex.TLS_ENVIRONMENT``), which moves
it to rustls with no new grant, and a readiness control (``native_codex.tls_control``)
does one handshake under the same policy so a broken connection is a plain NOT READY
reason. Linux tests cover the policy text, the environment, the control's parsing and its
real handshake code against a local server; the Mac tests run it for real.
"""

from __future__ import annotations

import importlib.util
import json
import os
import shutil
import socket
import ssl
import subprocess
import sys
import tempfile
import threading
import unittest
from pathlib import Path
from unittest.mock import patch

from harness.runtime import macos_seatbelt
from harness.subscription import codex_runtime as cr
from harness.subscription import native_codex as native

ROOT = Path(__file__).resolve().parents[2]
TRUST_SERVICES = ("com.apple.trustd", "com.apple.SecurityServer", "com.apple.ocspd",
                  "com.apple.securityd")


def _policy() -> str:
    with tempfile.TemporaryDirectory() as temp:
        home, work = Path(temp) / "home", Path(temp) / "work"
        # On Linux /private/etc/ssl does not exist; default_readable lists only what does.
        real_exists = os.path.exists
        with patch.object(macos_seatbelt.os.path, "exists",
                          side_effect=lambda p: p == "/private/etc/ssl" or real_exists(p)):
            return native.app_server_policy(home=home, workdir=work,
                                            binary=Path("/opt/homebrew/fixed-codex"))


class PolicyAndEnvironment(unittest.TestCase):
    def test_policy_grants_no_trust_or_keychain_daemon(self):
        policy = _policy()
        for service in TRUST_SERVICES:
            self.assertNotIn(service, policy)
        # The only Mach service stays the one the preferences need.
        lookups = [line for line in policy.splitlines() if "mach-lookup" in line]
        self.assertEqual(lookups, [
            '(allow mach-lookup (global-name "com.apple.system.opendirectoryd.libinfo"))'])
        self.assertIn('(deny file-read* file-write* (subpath "'
                      + str(Path.home().resolve() / "Library/Keychains") + '"))', policy)

    def test_the_ca_bundle_is_readable_under_the_policy(self):
        self.assertTrue(native.TLS_CA_FILE.startswith("/private/etc/ssl/"))
        self.assertIn('(allow file-read* (subpath "/private/etc/ssl"))', _policy())

    def test_tls_environment_names_the_bundle_and_drops_the_directory(self):
        env = native.tls_environment({"PATH": "/usr/bin", "SSL_CERT_FILE": "/elsewhere.pem",
                                      "SSL_CERT_DIR": "/etc/ssl/certs"})
        self.assertEqual(env["CODEX_CA_CERTIFICATE"], native.TLS_CA_FILE)
        self.assertEqual(env["SSL_CERT_FILE"], native.TLS_CA_FILE)
        self.assertNotIn("SSL_CERT_DIR", env)
        self.assertEqual(env["PATH"], "/usr/bin")

    def test_the_app_server_environment_carries_it_only_on_the_mac_path(self):
        with patch.dict(os.environ, {"SSL_CERT_DIR": "/etc/ssl/certs"}):
            with patch.object(native, "enabled", return_value=True):
                env = cr._base_env(Path("/tmp/h"), ACCESS_TOKEN="t")
            self.assertEqual(env["CODEX_CA_CERTIFICATE"], native.TLS_CA_FILE)
            self.assertEqual(env["SSL_CERT_FILE"], native.TLS_CA_FILE)
            self.assertNotIn("SSL_CERT_DIR", env)
            with patch.object(native, "enabled", return_value=False):
                env = cr._base_env(Path("/tmp/h"))
            self.assertNotIn("CODEX_CA_CERTIFICATE", env)
            self.assertEqual(env["SSL_CERT_DIR"], "/etc/ssl/certs")


class Control(unittest.TestCase):
    def setUp(self):
        native._tls_seen = None
        self.addCleanup(setattr, native, "_tls_seen", None)

    def test_reasons_are_plain_and_name_the_stage(self):
        self.assertEqual(native.tls_reason({"ok": True, "stage": "done"}), "")
        self.assertIn("did not finish", native.tls_reason(None))
        self.assertIn("certificate list", native.tls_reason({"ok": False, "stage": "ca",
                                                             "error": "FileNotFoundError"}))
        self.assertIn("could not be looked up", native.tls_reason({"ok": False, "stage": "dns"}))
        self.assertIn("could not be reached", native.tls_reason({"ok": False, "stage": "tcp"}))
        why = native.tls_reason({"ok": False, "stage": "tls", "error": "SSLCertVerificationError",
                                 "verify": "unable to get local issuer certificate"})
        self.assertEqual(why, "the secure connection to chatgpt.com failed inside Codex's "
                              "sandbox (unable to get local issuer certificate)")
        # "ok" without reaching the end is not a pass.
        self.assertTrue(native.tls_reason({"ok": True, "stage": "tls"}))

    def test_result_is_kept_and_the_flag_skips_it(self):
        calls = []

        def run(host, port):
            calls.append((host, port))
            return {"ok": False, "stage": "tls", "error": "SSLError"}

        with patch.object(native, "_run_tls_control", side_effect=run):
            first = native.tls_control()
            self.assertIn("secure connection", first)
            self.assertEqual(native.tls_control(), first)
            self.assertEqual(calls, [("chatgpt.com", 443)])
            native.tls_control(fresh=True)
            self.assertEqual(len(calls), 2)
            with patch.object(native, "TLS_CONTROL", False):
                self.assertEqual(native.tls_control(fresh=True), "")
            self.assertEqual(len(calls), 2)

    def test_readiness_says_a_broken_connection_plainly(self):
        from harness.runtime import macos_sandbox, macos_worker

        with (patch.object(native.sys, "platform", "darwin"),
              patch.object(native, "enabled", return_value=True),
              patch.object(macos_sandbox, "available", return_value=(True, "")),
              patch.object(macos_sandbox, "same_user_ready", return_value=True),
              patch.object(macos_worker, "routing_enabled", return_value=False)):
            with patch.object(native, "tls_control", return_value="chatgpt.com could not be "
                              "reached from inside Codex's sandbox"):
                ok, why = native.readiness()
            self.assertFalse(ok)
            self.assertTrue(why.startswith(native.NOT_READY + ": chatgpt.com could not"))
            self.assertTrue(why.endswith("."))
            with patch.object(native, "tls_control", return_value=""):
                self.assertEqual(native.readiness(), (True, ""))
            # Not consulted while the sandbox itself is NOT READY.
            with (patch.object(macos_sandbox, "available", return_value=(False, "x")),
                  patch.object(native, "tls_control", side_effect=AssertionError)):
                self.assertFalse(native.readiness()[0])

    def test_the_doctor_row_is_a_warning_not_a_blocker(self):
        spec = importlib.util.spec_from_file_location(
            "native_launcher_tls", ROOT / "desktop/native-macos/runtime/launcher.py")
        launcher = importlib.util.module_from_spec(spec)
        spec.loader.exec_module(launcher)
        with patch.object(native, "tls_control", return_value="it failed"):
            self.assertEqual(launcher.chatgpt_connection_check()[:3],
                             ("warn", "ChatGPT plan connection", "it failed"))
        with patch.object(native, "tls_control", return_value=""):
            self.assertEqual(launcher.chatgpt_connection_check()[0], "ok")


@unittest.skipUnless(shutil.which("openssl"), "openssl makes the local test certificate")
class ControlCode(unittest.TestCase):
    """TLS_CONTROL_CODE itself, against a local TLS server (no sandbox, no internet)."""

    def setUp(self):
        self.dir = Path(tempfile.mkdtemp())
        self.addCleanup(shutil.rmtree, self.dir, True)
        self.cert, self.key = self.dir / "cert.pem", self.dir / "key.pem"
        subprocess.run(["openssl", "req", "-x509", "-newkey", "rsa:2048", "-nodes", "-days", "1",
                        "-subj", "/CN=localhost", "-addext", "subjectAltName=DNS:localhost",
                        "-keyout", str(self.key), "-out", str(self.cert)],
                       check=True, capture_output=True)
        ctx = ssl.SSLContext(ssl.PROTOCOL_TLS_SERVER)
        ctx.load_cert_chain(self.cert, self.key)
        # No TLS 1.3 session tickets after the handshake: the client has gone by then.
        ctx.num_tickets = 0
        self.listener = socket.create_server(("127.0.0.1", 0))
        self.addCleanup(self.listener.close)
        self.port = self.listener.getsockname()[1]
        self.received = []

        def serve():
            # One connection per test (a missing bundle fails before connecting).
            try:
                conn, _ = self.listener.accept()
            except OSError:
                return
            try:
                with ctx.wrap_socket(conn, server_side=True) as tls:
                    tls.settimeout(5)
                    try:
                        self.received.append(tls.recv(4096))
                    except (ssl.SSLEOFError, ssl.SSLZeroReturnError):
                        # Closed after the handshake without a byte of data.
                        self.received.append(b"")
            except (OSError, ssl.SSLError) as exc:
                self.received.append(exc)  # never equal to b""

        self.server = threading.Thread(target=serve, daemon=True)
        self.server.start()

    def run_code(self, ca):
        p = subprocess.run([sys.executable, "-I", "-S", "-c", native.TLS_CONTROL_CODE,
                            "localhost", str(self.port), str(ca)],
                           capture_output=True, text=True, timeout=30, check=False)
        return json.loads(p.stdout.strip().splitlines()[-1])

    def test_a_verified_handshake_sends_nothing_after_it(self):
        got = self.run_code(self.cert)
        self.assertEqual((got["ok"], got["stage"]), (True, "done"))
        self.assertEqual(native.tls_reason(got, "localhost"), "")
        # The server read end-of-stream: no request, no header, no token.
        self.server.join(10)
        self.assertEqual(self.received[0], b"")

    def test_an_unknown_issuer_and_a_missing_bundle_fail_plainly(self):
        other = self.dir / "other.pem"
        subprocess.run(["openssl", "req", "-x509", "-newkey", "rsa:2048", "-nodes", "-days", "1",
                        "-subj", "/CN=other", "-keyout", str(self.dir / "k2.pem"),
                        "-out", str(other)], check=True, capture_output=True)
        got = self.run_code(other)
        self.assertEqual((got["ok"], got["stage"], got["error"]),
                         (False, "tls", "SSLCertVerificationError"))
        self.assertIn("secure connection to localhost failed", native.tls_reason(got, "localhost"))
        got = self.run_code(self.dir / "missing.pem")
        self.assertEqual((got["ok"], got["stage"]), (False, "ca"))


@unittest.skipUnless(sys.platform == "darwin", "Seatbelt and macOS's own CA bundle are Mac-only")
class OnTheMac(unittest.TestCase):
    def test_the_bundle_exists(self):
        self.assertTrue(Path(native.TLS_CA_FILE).is_file())

    def test_a_real_handshake_verifies_under_the_policy(self):
        if os.environ.get("HASKAP_OFFLINE") == "1":
            self.skipTest("needs the internet")
        native._tls_seen = None
        self.addCleanup(setattr, native, "_tls_seen", None)
        self.assertEqual(native.tls_control(fresh=True), "")

    def test_the_policy_refuses_the_keychain_daemon(self):
        # Secure Transport needs SecurityServer and trustd: refused by this policy.
        if os.environ.get("HASKAP_OFFLINE") == "1":
            self.skipTest("needs the internet")
        with tempfile.TemporaryDirectory() as temp:
            home, work = Path(temp) / "home", Path(temp) / "work"
            home.mkdir()
            work.mkdir()
            policy = native.app_server_policy(home=home, workdir=work)
            p = subprocess.run([macos_seatbelt.SANDBOX_EXEC, "-p", policy, "/usr/bin/curl", "-sS",
                                "-I", "-o", "/dev/null", "--max-time", "20",
                                "https://chatgpt.com/"],
                               env={"PATH": "/usr/bin:/bin", "HOME": str(home),
                                    "CURL_SSL_BACKEND": "secure-transport"},
                               cwd=work, capture_output=True, text=True, timeout=60, check=False)
            self.assertNotEqual(p.returncode, 0)


if __name__ == "__main__":
    unittest.main()
