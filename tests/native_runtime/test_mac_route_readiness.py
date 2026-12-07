"""The ChatGPT, Claude and GLM cards show the Mac's NOT READY reason, and stay runnable when ready.

These cards (``accounts.routes``) govern workflow runs, which need agent execution;
the Mac's text-only conversations (desktop/native-macos/runtime/accounts.py, chat.py)
never read them, so chat is not blocked. Two NOT READY sources are covered: the
provider readiness (``native_codex.readiness``, ``native_claude.readiness``,
``glm_macos.readiness``) while native workflows are on, and the launcher's startup
check that turned them off (``macos_sandbox.startup_refusal``). Linux is unchanged:
no readiness is consulted off the native Mac app.
"""
from __future__ import annotations

import importlib.util
import os
import sys
import unittest
from pathlib import Path
from unittest.mock import patch

ROOT = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(ROOT))

from harness import providers
from harness.providers import accounts, connections
from harness.runtime import macos_sandbox
from harness.subscription import (
    claude_code,
    claude_signin,
    glm_coding,
    glm_macos,
    native_claude,
    native_codex,
    policy,
    store,
)
from harness.ui import platform_text

LAUNCHER_REASON = ("Native agent runs are off on this Mac: the same-user isolation checks did "
                   "not all pass. Agent commands remain blocked; chat remains available.")


def _launcher():
    spec = importlib.util.spec_from_file_location(
        "native_launcher", ROOT / "desktop/native-macos/runtime/launcher.py")
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    return mod


def _never(*_a, **_k):
    raise AssertionError("readiness must not be consulted here")


class _Env(unittest.TestCase):
    def setUp(self):
        saved = {k: os.environ.get(k) for k in (macos_sandbox.WORKFLOWS_ENV,
                                                 macos_sandbox.STARTUP_REASON_ENV)}

        def restore():
            for k, v in saved.items():
                if v is None:
                    os.environ.pop(k, None)
                else:
                    os.environ[k] = v
        self.addCleanup(restore)
        os.environ.pop(macos_sandbox.STARTUP_REASON_ENV, None)

    def startup_not_ready(self):
        os.environ[macos_sandbox.WORKFLOWS_ENV] = "0"
        os.environ[macos_sandbox.STARTUP_REASON_ENV] = LAUNCHER_REASON

    def owner_off(self):
        os.environ[macos_sandbox.WORKFLOWS_ENV] = "0"
        os.environ.pop(macos_sandbox.STARTUP_REASON_ENV, None)


class ChatGPTCard(_Env):
    def route(self, *, mac=True, enabled=True, installed=True):
        a = providers.adapter("chatgpt")
        with patch.object(policy.Account, "load",
                          return_value=policy.Account(auth_state="ok", models=None)), \
                patch.object(store, "public", return_value={"auth_state": "ok"}), \
                patch.object(platform_text, "native_mac", return_value=mac), \
                patch.object(native_codex, "enabled", return_value=enabled), \
                patch.object(native_codex, "installed",
                             return_value={"version": "0.160.1"} if installed else None):
            return accounts._plan_route(a, {})

    def test_not_ready_shows_the_readiness_reason(self):
        why = native_codex.NOT_READY + ": the same-user controls failed."
        with patch.object(native_codex, "readiness", return_value=(False, why)):
            r = self.route()
        self.assertEqual(r.state, "unsupported")
        self.assertTrue(r.connected)
        self.assertIn("NOT READY", r.reason)
        self.assertIn("the same-user controls failed", r.reason)
        self.assertIn("ChatGPT conversations still work", r.reason)

    def test_ready_is_the_normal_route(self):
        with patch.object(native_codex, "readiness", return_value=(True, "")):
            self.assertEqual(self.route().state, "ready")
            self.assertEqual(self.route(installed=False).state, "not_installed")

    def test_startup_not_ready_shows_the_launcher_reason(self):
        self.startup_not_ready()
        with patch.object(native_codex, "readiness", side_effect=_never):
            r = self.route(enabled=False, installed=False)
        self.assertEqual(r.state, "unsupported")
        self.assertIn(native_codex.NOT_READY, r.reason)
        self.assertIn(LAUNCHER_REASON, r.reason)

    def test_owner_switch_off_keeps_the_not_enabled_text(self):
        self.owner_off()
        r = self.route(enabled=False, installed=False)
        self.assertEqual(r.state, "not_installed")
        self.assertIn("not enabled yet", r.reason)

    def test_linux_is_unchanged(self):
        self.startup_not_ready()      # a stray value never reaches a Linux card
        with patch.object(native_codex, "readiness", side_effect=_never):
            self.assertEqual(self.route(mac=False, enabled=False).state, "ready")


class ClaudeCard(_Env):
    def route(self, *, mac=True, enabled=True, installed=True):
        a = providers.adapter("claude-code")
        with patch.object(claude_signin, "account", return_value={"state": "ok"}), \
                patch.object(claude_code, "installed",
                             return_value={"version": "x"} if installed else None), \
                patch.object(platform_text, "native_mac", return_value=mac), \
                patch.object(native_claude, "enabled", return_value=enabled):
            return accounts._claude_code_route(a, {})

    def test_not_ready_shows_the_readiness_reason(self):
        why = native_claude.NOT_READY + ": the same-user controls failed."
        with patch.object(native_claude, "readiness", return_value=(False, why)):
            r = self.route()
        self.assertEqual(r.state, "unsupported")
        self.assertIn("NOT READY", r.reason)
        self.assertIn("the same-user controls failed", r.reason)
        self.assertIn("Claude conversations still work", r.reason)

    def test_ready_is_the_normal_route(self):
        with patch.object(native_claude, "readiness", return_value=(True, "")):
            self.assertEqual(self.route().state, "ready")

    def test_startup_not_ready_shows_the_launcher_reason(self):
        self.startup_not_ready()
        r = self.route(enabled=False, installed=False)
        self.assertEqual(r.state, "unsupported")
        self.assertIn(native_claude.NOT_READY, r.reason)
        self.assertIn(LAUNCHER_REASON, r.reason)
        signin = connections.mac_claude_signin()
        self.assertIn("NOT READY", signin)
        self.assertIn(LAUNCHER_REASON, signin)

    def test_owner_switch_off_keeps_the_not_enabled_text(self):
        self.owner_off()
        r = self.route(enabled=False, installed=False)
        self.assertEqual(r.state, "not_installed")
        self.assertIn("not enabled yet", r.reason)
        self.assertEqual(connections.mac_claude_signin(), connections.MAC_CLAUDE_SIGNIN)

    def test_linux_is_unchanged(self):
        self.startup_not_ready()
        with patch.object(native_claude, "readiness", side_effect=_never):
            self.assertEqual(self.route(mac=False, enabled=False).state, "ready")


class NativeClaudeReadiness(unittest.TestCase):
    def test_follows_the_same_gate_as_native_codex(self):
        with patch.object(native_claude.sys, "platform", "darwin"), \
                patch.object(native_claude, "enabled", return_value=True):
            with patch.object(macos_sandbox, "available", return_value=(False, "probe failed")):
                ok, why = native_claude.readiness()
                self.assertFalse(ok)
                self.assertIn("NOT READY", why)
                self.assertIn("probe failed", why)
            with patch.object(macos_sandbox, "available", side_effect=RuntimeError("boom")):
                self.assertFalse(native_claude.readiness()[0])
            with patch.object(macos_sandbox, "available", return_value=(True, "")):
                self.assertEqual(native_claude.readiness(), (True, ""))
        with patch.object(native_claude.sys, "platform", "linux"):
            self.assertFalse(native_claude.readiness()[0])

    # Whatever opened it (a run, a conversation with Haskap's agents, a re-hosted entry),
    # no Claude session's command is built while the Mac's sandbox is NOT READY.
    def test_no_session_command_is_built_while_not_ready(self):
        from harness.subscription import claude_code as cc

        with patch.object(native_claude, "readiness",
                          return_value=(False, native_claude.NOT_READY + ": probe failed.")), \
                patch.object(native_claude, "verified") as verified, \
                self.assertRaises(cc.Unavailable) as caught:
            native_claude.command(["-p"], profile=cc.CLAUDE)
        self.assertIn("NOT READY", str(caught.exception))
        verified.assert_not_called()


class GlmCard(_Env):
    def test_startup_not_ready_shows_the_launcher_reason(self):
        self.startup_not_ready()
        with patch.object(glm_macos.sys, "platform", "darwin"), \
                patch.object(glm_macos, "applies", return_value=False):
            ok, why = glm_macos.readiness()
        self.assertFalse(ok)
        self.assertIn(glm_macos.NOT_READY, why)
        self.assertIn(LAUNCHER_REASON, why)
        a = providers.adapter("glm-coding")
        with patch.object(glm_coding, "key", return_value=("k", None)), \
                patch.object(glm_coding, "account", return_value={}), \
                patch.object(platform_text, "native_mac", return_value=True), \
                patch.object(native_claude, "enabled", return_value=False), \
                patch.object(glm_macos, "readiness", return_value=(ok, why)):
            r = accounts._glm_coding_route(a, {}, None)
        self.assertEqual(r.state, "unsupported")
        self.assertIn(LAUNCHER_REASON, r.reason)

    def test_owner_switch_off_keeps_not_native(self):
        self.owner_off()
        with patch.object(glm_macos.sys, "platform", "darwin"), \
                patch.object(glm_macos, "applies", return_value=False):
            self.assertEqual(glm_macos.readiness(), (False, glm_macos.NOT_NATIVE))


class StartupReason(_Env):
    def test_only_a_failed_check_records_a_reason_and_it_enables_nothing(self):
        launcher = _launcher()
        self.assertEqual(launcher.STARTUP_REASON_ENV, macos_sandbox.STARTUP_REASON_ENV)
        env = {launcher.STARTUP_REASON_ENV: "inherited"}
        launcher.export_startup_reason({"agent_execution": True, "execution_reason": ""},
                                       False, env)
        self.assertNotIn(launcher.STARTUP_REASON_ENV, env)
        launcher.export_startup_reason({"agent_execution": False,
                                        "execution_reason": LAUNCHER_REASON}, True, env)
        self.assertNotIn(launcher.STARTUP_REASON_ENV, env)
        launcher.export_startup_reason({"agent_execution": False,
                                        "execution_reason": LAUNCHER_REASON}, False, env)
        self.assertEqual(env[launcher.STARTUP_REASON_ENV], LAUNCHER_REASON)
        # Read only while workflows are off; with them on it says nothing.
        os.environ[macos_sandbox.STARTUP_REASON_ENV] = LAUNCHER_REASON
        os.environ[macos_sandbox.WORKFLOWS_ENV] = "1"
        self.assertEqual(macos_sandbox.startup_refusal(), "")
        os.environ[macos_sandbox.WORKFLOWS_ENV] = "0"
        self.assertEqual(macos_sandbox.startup_refusal(), LAUNCHER_REASON)


if __name__ == "__main__":
    unittest.main()
