"""Native Codex workflow runs start only behind a ready native workflow sandbox.

The Codex app-server is the trusted model client: it holds the OAuth token and
runs under its own Seatbelt policy (native_codex.command).

NotReady: no command is built and no session starts while the native workflow
sandbox is NOT READY, with the readiness reason, and nothing falls back to
same-user execution.
"""

from __future__ import annotations

import os
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

from harness.runtime import macos_seatbelt, macos_worker
from harness.subscription import codex_runtime as cr
from harness.subscription import native_codex as native

DARWIN = sys.platform == "darwin" and Path(macos_seatbelt.SANDBOX_EXEC).exists()
SECRET = "codex-oauth-test-value-not-for-argv"
HELPER_ABSENT = "the native worker identity helper is not installed"


class NotReady(unittest.TestCase):
    def not_ready(self):
        from harness.runtime import macos_sandbox

        return (
            patch.object(native, "enabled", return_value=True),
            patch.object(native.sys, "platform", "darwin"),
            patch.object(macos_sandbox, "available",
                         return_value=(False, HELPER_ABSENT)),
        )

    def test_readiness_carries_the_sandbox_reason(self):
        from harness.runtime import macos_sandbox

        a, b, c = self.not_ready()
        with a, b, c:
            ok, why = native.readiness()
        self.assertFalse(ok)
        self.assertTrue(why.startswith(native.NOT_READY), why)
        self.assertIn(HELPER_ABSENT, why)
        with (patch.object(native, "enabled", return_value=True),
              patch.object(native.sys, "platform", "darwin"),
              patch.object(macos_sandbox, "available", return_value=(True, "")),
              patch.object(macos_sandbox, "same_user_ready", return_value=False),
              patch.object(macos_worker, "routing_enabled", return_value=False)):
            ok, why = native.readiness()
            self.assertFalse(ok)
            self.assertIn("leased worker slots", why)
        # A same-user boundary that passes every control needs no helper.
        with (patch.object(native, "enabled", return_value=True),
              patch.object(native.sys, "platform", "darwin"),
              patch.object(macos_sandbox, "available", return_value=(True, "")),
              patch.object(macos_sandbox, "same_user_ready", return_value=True),
              patch.object(macos_worker, "routing_enabled", return_value=False),
              patch.object(native, "tls_control", return_value="")):
            self.assertEqual(native.readiness(), (True, ""))
        with (patch.object(native, "enabled", return_value=True),
              patch.object(native.sys, "platform", "darwin"),
              patch.object(macos_sandbox, "available", side_effect=RuntimeError("probe")),):
            ok, why = native.readiness()
            self.assertFalse(ok)
            self.assertIn("readiness check failed (RuntimeError)", why)
        with (patch.object(native, "enabled", return_value=True),
              patch.object(native.sys, "platform", "darwin"),
              patch.object(macos_sandbox, "available", return_value=(True, "")),
              patch.object(macos_worker, "routing_enabled", return_value=True),
              patch.object(native, "tls_control", return_value="")):
            self.assertEqual(native.readiness(), (True, ""))

    def test_no_command_is_built_when_not_ready(self):
        a, b, c = self.not_ready()
        with (a, b, c,
              patch.object(native, "installed") as installed,
              patch.object(macos_seatbelt, "profile") as profile,
              patch.object(macos_seatbelt, "command") as same_user,
              patch.object(subprocess, "Popen") as popen,
              self.assertRaises(cr.RuntimeUnavailable) as caught):
            native.command(["/opt/homebrew/codex", "app-server", "--listen", "stdio://"],
                           home=Path("/private/tmp/h"), workdir=Path("/private/tmp/w"),
                           binary_dir=Path("/opt/homebrew"))
        self.assertIn(HELPER_ABSENT, str(caught.exception))
        installed.assert_not_called()
        profile.assert_not_called()
        same_user.assert_not_called()
        popen.assert_not_called()

    def test_a_session_refuses_before_writing_or_starting_anything(self):
        from harness.subscription import launcher as spawner

        with tempfile.TemporaryDirectory() as temp:
            home = Path(temp) / "runtime"
            server = cr.AppServer(token=SECRET, base_url="http://127.0.0.1:9/v1", home=home,
                                  workdir=Path(temp) / "work",
                                  tools_socket=Path(temp) / "haskap-tools-abcdef.sock")
            a, b, c = self.not_ready()
            with (a, b, c,
                  patch.object(cr, "model_catalog") as catalog,
                  patch.object(macos_seatbelt, "command") as same_user,
                  patch.object(spawner, "spawn") as spawn,
                  self.assertRaises(cr.RuntimeUnavailable) as caught):
                server.start()
            self.assertIn(HELPER_ABSENT, str(caught.exception))
            self.assertFalse(home.exists())
            catalog.assert_not_called()
            same_user.assert_not_called()
            spawn.assert_not_called()
            self.assertIsNone(server.proc)

    @unittest.skipUnless(DARWIN and macos_worker.installation_problems()
                         == [macos_worker.REASON_NOT_INSTALLED],
                         "needs macOS without the optional worker identity helper installed")
    def test_this_mac_without_the_helper_follows_the_real_gate(self):
        from harness.runtime import macos_sandbox

        with (patch.object(native, "enabled", return_value=True),
              patch.dict(os.environ, {"HASKAP_NATIVE_WORKFLOWS": "1"})):
            ok, why = native.readiness()
            same_user = macos_sandbox.same_user_ready()
        # No helper: ready exactly when the same-user boundary passes every
        # control (it does on macOS 27); otherwise refused with no install.
        self.assertEqual(ok, same_user, why)
        if not ok:
            self.assertTrue(why.startswith(native.NOT_READY), why)
            self.assertNotIn("sudo", why)


if __name__ == "__main__":
    unittest.main()
