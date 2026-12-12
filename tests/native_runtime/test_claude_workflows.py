"""Native subscription port keeps credentials outside the role's tool bridge."""

from __future__ import annotations

import json
import os
import sys
import unittest
from pathlib import Path
from unittest.mock import patch

import pytest

from harness.subscription import claude_code as cc
from harness.subscription import native_claude as native

# Mac or Linux only: Windows has none of it.
pytestmark = pytest.mark.skipif(sys.platform == "win32",
                                reason="the native Mac app's Claude Code (POSIX paths, /usr/bin/env)")


class NativeClaudeWorkflowTests(unittest.TestCase):
    # The Mac's sandbox as ready, so each command is judged by its own checks
    # (readiness itself: test_mac_route_readiness).
    def setUp(self):
        ready = patch.object(native, "readiness", return_value=(True, ""))
        ready.start()
        self.addCleanup(ready.stop)

    def test_native_selection_needs_both_platform_and_trusted_launch_flag(self):
        with patch.dict(
            os.environ, {"HASKAP_NATIVE_DESKTOP": "1", "HASKAP_NATIVE_WORKFLOWS": "1"}
        ):
            with patch.object(native.sys, "platform", "linux"):
                self.assertFalse(native.enabled())
            with patch.object(native.sys, "platform", "darwin"):
                self.assertTrue(native.enabled())
                with patch.dict(os.environ, {"HASKAP_NATIVE_WORKFLOWS": "0"}):
                    self.assertFalse(native.enabled())
                with patch.dict(os.environ, {"HASKAP_NATIVE_DESKTOP": "0"}):
                    self.assertFalse(native.enabled())

    def test_environment_does_not_copy_credentials_or_configuration(self):
        with patch.dict(
            os.environ,
            {
                "ANTHROPIC_API_KEY": "secret",
                "CLAUDE_CONFIG_DIR": "/repo",
                "NODE_OPTIONS": "--require /repo/attack",
                "USER": "owner",
            },
        ):
            env = native.environment(
                ANTHROPIC_AUTH_TOKEN="secret",
                HOME="/repo",
                CLAUDE_CODE_MAX_OUTPUT_TOKENS="4096",
            )
        self.assertEqual(env["HOME"], str(Path.home()))
        self.assertEqual(env["USER"], "owner")
        self.assertEqual(env["CLAUDE_CODE_MAX_OUTPUT_TOKENS"], "4096")
        for name in (
            "ANTHROPIC_API_KEY",
            "ANTHROPIC_AUTH_TOKEN",
            "CLAUDE_CONFIG_DIR",
            "NODE_OPTIONS",
        ):
            self.assertNotIn(name, env)
        self.assertEqual(env["ENABLE_CLAUDEAI_MCP_SERVERS"], "false")

    def _args(self, server=None):
        return [
            "-p",
            "--tools",
            "",
            "--setting-sources",
            "",
            "--settings",
            '{"disableAllHooks":true}',
            "--allowedTools",
            "mcp__haskap__*",
            "--disable-slash-commands",
            "--no-chrome",
            "--strict-mcp-config",
            "--mcp-config",
            json.dumps({"mcpServers": server or {}}),
        ]

    def test_only_scoped_fixed_mcp_bridge_is_accepted(self):
        socket = Path("/private/tmp/haskap-tools-abcdef.sock")
        server = {
            "haskap": {
                "type": "stdio",
                "command": "/usr/bin/env",
                "args": [
                    "-i",
                    cc.system_python(),
                    "-I",
                    "/private/tmp/native-account/mcp_bridge.py",
                    str(socket),
                ],
            }
        }
        found = {
            "binary": Path("/official/claude"),
            "version": native.SUPPORTED_VERSION,
        }
        with (
            patch.object(native, "installed", return_value=found),
            patch.object(native, "binary_refusal", return_value=""),
            patch.object(cc, "home", return_value=Path("/private/tmp/native-account")),
        ):
            argv = native.command(
                self._args(server), profile=cc.CLAUDE, sockets=[socket]
            )
            self.assertEqual(argv[0], "/official/claude")
            self.assertEqual(
                argv[-3:], ["--restricted", "--permission-prompts", "none"]
            )
            self.assertNotIn(
                "--safe-mode", argv
            )  # It also suppresses the explicit MCP.
            server["haskap"]["args"][0] = "inherited-environment"
            with self.assertRaises(cc.Unavailable):
                native.command(self._args(server), profile=cc.CLAUDE, sockets=[socket])

    def test_builtins_foreign_mcp_and_glm_fail_closed(self):
        with (
            patch.object(
                native, "installed", return_value={"binary": Path("/official/claude")}
            ),
            patch.object(native, "binary_refusal", return_value=""),
        ):
            args = self._args()
            args[args.index("--tools") + 1] = "Bash"
            with self.assertRaises(cc.Unavailable):
                native.command(args, profile=cc.CLAUDE)
            with self.assertRaises(cc.Unavailable):
                native.command(self._args({"foreign": {}}), profile=cc.CLAUDE)
            with self.assertRaises(cc.Unavailable):
                native.command(self._args(), profile=cc.GLM_CODING)
            with self.assertRaises(cc.Unavailable):
                native.command(["arbitrary-command"], profile=cc.CLAUDE)

    def test_official_signin_is_observed_without_linux_pins(self):
        with (
            patch.object(native, "enabled", return_value=True),
            patch.object(native, "binary_refusal", return_value=""),
            patch.object(
                native,
                "installed",
                return_value={
                    "binary": Path("/official/claude"),
                    "version": native.SUPPORTED_VERSION,
                    "native_macos": True,
                },
            ),
        ):
            self.assertTrue(cc.installed()["native_macos"])
            self.assertEqual(cc.pinned_version(), native.SUPPORTED_VERSION)
            self.assertEqual(cc.binary_refusal(cc.installed()), "")
            self.assertEqual(cc.config_dir(), Path.home() / ".claude")

    def test_native_hash_checks_use_publisher_darwin_bytes(self):
        from harness.runtime import toolchains

        with (
            patch.object(native.platform, "machine", return_value="arm64"),
            patch.object(
                toolchains, "file_sha256", return_value=native.PUBLISHED_SHA256["arm64"]
            ),
        ):
            self.assertEqual(
                native.binary_refusal({"binary": Path("/official/claude")}), ""
            )
        with patch.object(toolchains, "file_sha256", return_value="modified"):
            self.assertIn(
                "no workflow request was sent",
                native.binary_refusal({"binary": Path("/official/claude")}),
            )

    def test_native_disconnect_does_not_logout_shared_cli(self):
        from harness.subscription import claude_signin

        with (
            patch.object(native, "enabled", return_value=True),
            patch.object(claude_signin, "cancel"),
            patch.object(claude_signin, "_save_account") as save,
            patch.object(cc, "run") as run,
        ):
            result = claude_signin.disconnect()
            self.assertTrue(result["removed"])
            save.assert_called_once_with(None)
            run.assert_not_called()


if __name__ == "__main__":
    unittest.main()
