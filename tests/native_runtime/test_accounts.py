"""Native CLI account discovery/status must not import secrets or enable tools."""
from __future__ import annotations

import importlib.util
import json
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

import pytest

# Mac or Linux only: Windows has none of it.
pytestmark = pytest.mark.skipif(sys.platform == "win32",
                                reason="the native Mac app's account discovery (desktop/native-macos), with POSIX paths")

ROOT = Path(__file__).resolve().parents[2]
spec = importlib.util.spec_from_file_location("native_accounts", ROOT / "desktop/native-macos/runtime/accounts.py")
accounts = importlib.util.module_from_spec(spec)
spec.loader.exec_module(accounts)


class NativeAccountsTests(unittest.TestCase):
    def test_only_actual_subscription_signins_are_connected(self):
        signed_in = json.dumps({"loggedIn": True, "authMethod": "claude.ai", "email": "private@example.invalid"})
        result = accounts.parse_status("claude-code", 0, signed_in)
        self.assertTrue(result["connected"])
        self.assertTrue(result["nativeConversationOnly"])
        self.assertTrue(result["chatAvailable"])
        self.assertFalse(result["agentExecution"])
        self.assertNotIn("private@example.invalid", json.dumps(result))
        for value in ({"loggedIn": False, "authMethod": "none"},
                      {"loggedIn": True, "authMethod": "api_key"},
                      {"loggedIn": "true", "authMethod": "claude.ai"}):
            self.assertFalse(accounts.parse_status("claude-code", 0, json.dumps(value))["connected"])

    def test_codex_supports_stdout_or_stderr_status_without_exposing_them(self):
        for stdout, stderr in (("Logged in using ChatGPT\n", ""),
                               ("", "Warning: private path\nLogged in using ChatGPT\n")):
            result = accounts.parse_status("chatgpt", 0, stdout, stderr)
            self.assertTrue(result["connected"])
            self.assertFalse(result["chatAvailable"])
            self.assertNotIn("private path", json.dumps(result))
        self.assertFalse(accounts.parse_status("chatgpt", 0, "Logged in using an API key")["connected"])
        self.assertFalse(accounts.parse_status("chatgpt", 0, "not Logged in using ChatGPT")["connected"])

    def test_failed_malformed_and_oversize_statuses_are_not_connections(self):
        for code, stdout, stderr in ((1, '{"loggedIn":true,"authMethod":"claude.ai"}', "secret"),
                                     (0, "malformed", "secret"),
                                     (0, "x" * 65_537, "")):
            result = accounts.parse_status("claude-code", code, stdout, stderr)
            self.assertFalse(result["connected"])
            self.assertNotIn("secret", json.dumps(result))
        self.assertFalse(accounts.parse_status("arbitrary", 0, "Logged in using ChatGPT")["installed"])

    def test_discovery_ignores_project_path_and_uses_expected_cli(self):
        with tempfile.TemporaryDirectory() as temp:
            home = Path(temp)
            binary = home / ".local/bin/claude"
            binary.parent.mkdir(parents=True)
            binary.write_text("official fixture", encoding="utf-8")
            binary.chmod(0o700)
            self.assertEqual(accounts.executable("claude-code", home=home), binary)
            self.assertIsNone(accounts.executable("unexpected", home=home))

    def test_environment_keeps_owner_stores_without_api_keys_or_injection(self):
        env = accounts.account_environment(home=Path("/owner"), base={
            "HOME": "/other", "OPENAI_API_KEY": "secret", "ANTHROPIC_API_KEY": "secret",
            "CODEX_HOME": "/project", "CLAUDE_CONFIG_DIR": "/project", "NODE_OPTIONS": "--require /project",
            "PYTHONPATH": "/project", "PATH": "/project", "LANG": "en_US.UTF-8", "USER": "owner"})
        self.assertEqual(env["HOME"], "/owner")
        self.assertEqual(env["USER"], "owner")
        self.assertNotIn("secret", json.dumps(env))
        for key in ("OPENAI_API_KEY", "ANTHROPIC_API_KEY", "CODEX_HOME", "CLAUDE_CONFIG_DIR", "NODE_OPTIONS", "PYTHONPATH"):
            self.assertNotIn(key, env)
        self.assertNotIn("/project", env["PATH"])

    def test_status_executes_only_fixed_auth_command_in_private_empty_folder(self):
        seen = []
        def run(argv, **kwargs):
            seen.append(argv)
            self.assertEqual(argv, ["/fixture/claude", "auth", "status", "--json"])
            self.assertFalse(kwargs["shell"])
            self.assertEqual(kwargs["timeout"], 10)
            self.assertEqual(list(Path(kwargs["cwd"]).iterdir()), [])
            self.assertEqual(kwargs["stdin"], subprocess.DEVNULL)
            return subprocess.CompletedProcess(argv, 0, '{"loggedIn":true,"authMethod":"claude.ai"}', "")
        with patch.object(accounts, "executable", return_value=Path("/fixture/claude")), \
                patch.object(accounts.subprocess, "run", side_effect=run):
            self.assertTrue(accounts.account_status("claude-code")["connected"])
        self.assertEqual(len(seen), 1)

    def test_errors_do_not_expose_exception_text_and_connect_never_forges_records(self):
        with patch.object(accounts, "executable", return_value=Path("/fixture/claude")), \
                patch.object(accounts.subprocess, "run", side_effect=OSError("secret credential")):
            status = accounts.account_status("claude-code")
        self.assertFalse(status["connected"])
        self.assertNotIn("secret", json.dumps(status))
        with patch.object(accounts, "account_status", return_value=status):
            code, result = accounts.connect_account("claude-code")
        self.assertEqual(code, 409)
        self.assertFalse(result["ok"])
        self.assertTrue(result["needsSignIn"])
        code, _ = accounts.connect_account("shell")
        self.assertEqual(code, 400)

    def test_chatgpt_chat_only_after_the_verified_cli_check_passes(self):
        signed = "Logged in using ChatGPT\n"
        ready = accounts.parse_status("chatgpt", 0, signed, chat_refusal="")
        self.assertTrue(ready["chatAvailable"])
        self.assertIn("tools disabled", ready["reason"])
        refused = accounts.parse_status("chatgpt", 0, signed, chat_refusal="needs Codex CLI 0.160.1")
        self.assertFalse(refused["chatAvailable"])
        self.assertEqual(refused["reason"], "needs Codex CLI 0.160.1")
        # Signed out: the CLI check never makes chat available.
        self.assertFalse(accounts.parse_status("chatgpt", 1, "", chat_refusal="")["chatAvailable"])
        self.assertFalse(accounts.parse_status("chatgpt", 0, "Logged in using an API key",
                                               chat_refusal="")["chatAvailable"])

    def test_chatgpt_status_runs_only_login_status_then_version(self):
        seen = []
        def run(argv, **kwargs):
            seen.append(argv[1:])
            self.assertFalse(kwargs["shell"])
            self.assertEqual(list(Path(kwargs["cwd"]).iterdir()), [])
            out = "Logged in using ChatGPT\n" if argv[1:] == ["login", "status"] else "codex-cli 0.160.1\n"
            return subprocess.CompletedProcess(argv, 0, out, "")
        with patch.object(accounts, "executable", return_value=Path("/fixture/codex")), \
                patch.object(accounts.subprocess, "run", side_effect=run), \
                patch.object(accounts.Path, "exists", return_value=False):
            status = accounts.account_status("chatgpt")
        self.assertEqual(seen, [["login", "status"], ["--version"]])
        self.assertTrue(status["chatAvailable"])


if __name__ == "__main__":
    unittest.main()
