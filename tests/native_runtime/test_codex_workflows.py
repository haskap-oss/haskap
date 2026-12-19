"""Native Codex uses publisher bytes and private canonical OAuth configuration."""

from __future__ import annotations

import json
import os
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path
from unittest.mock import Mock, patch

import pytest
from seatbelt_check import sandbox_denies

from harness.subscription import codex_runtime as cr
from harness.subscription import native_codex as native

# Mac or Linux only: Windows has none of it.
pytestmark = pytest.mark.skipif(sys.platform == "win32",
                                reason="the native Mac app's Codex (POSIX paths, /usr/bin/env)")


class NativeCodexWorkflowTests(unittest.TestCase):
    def test_feature_gate_is_off_without_both_explicit_native_flags(self):
        with (
            patch.object(native.sys, "platform", "darwin"),
            patch.dict(
                os.environ,
                {"HASKAP_NATIVE_DESKTOP": "1", "HASKAP_NATIVE_WORKFLOWS": "0"},
            ),
        ):
            self.assertFalse(native.enabled())
            with patch.dict(os.environ, {"HASKAP_NATIVE_WORKFLOWS": "1"}):
                self.assertTrue(native.enabled())
                with patch.object(native.sys, "platform", "linux"):
                    self.assertFalse(native.enabled())

    def test_installed_binary_must_match_publisher_not_local_observation(self):
        from harness.runtime import toolchains

        with (
            patch.object(native, "enabled", return_value=True),
            patch.object(native.sys, "platform", "darwin"),
            patch.object(native.platform, "machine", return_value="arm64"),
            patch.object(Path, "is_file", return_value=True),
            patch.object(native.os, "access", return_value=True),
            patch.object(toolchains, "file_sha256", return_value="modified"),
        ):
            self.assertIsNone(native.installed())
            # The codex alone, without its pinned code-mode host beside it, is not installed.
            with patch.object(toolchains, "file_sha256", return_value=native.BINARY_SHA256):
                self.assertIsNone(native.installed())
            pinned = {n: sha for n, (_m, sha) in native.COMPANIONS.items()}
            with patch.object(
                toolchains, "file_sha256",
                side_effect=lambda p: pinned.get(Path(p).name, native.BINARY_SHA256),
            ):
                found = native.installed()
                self.assertEqual(found["version"], "0.160.1")
                self.assertEqual(found["sha256"], native.BINARY_SHA256)
                self.assertNotEqual(found["binary"].name, "codex.js")
        self.assertTrue(
            native.PACKAGE_URL.startswith("https://registry.npmjs.org/@openai/codex/")
        )
        self.assertTrue(native.PACKAGE_INTEGRITY.startswith("sha512-"))

    def test_native_jail_has_private_home_and_scoped_socket(self):
        from harness.runtime import macos_seatbelt

        binary = Path("/opt/homebrew/fixed-codex")
        found = {"binary": binary, "version": native.VERSION}
        with (
            tempfile.TemporaryDirectory() as temp,
            patch.object(native, "installed", return_value=found),
            patch.object(native, "readiness", return_value=(True, "")),
            patch.object(
                macos_seatbelt, "profile", return_value="deny-default-policy"
            ) as policy,
        ):
            home, work = Path(temp) / "runtime", Path(temp) / "work"
            socket = Path(temp) / "haskap-tools-abcdef.sock"
            args = [str(binary), "app-server", "--listen", "stdio://"]
            result = native.command(
                args,
                home=home,
                workdir=work,
                binary_dir=binary.parent,
                sockets=[socket],
            )
            self.assertEqual(result[:2], ["/usr/bin/sandbox-exec", "-p"])
            self.assertTrue(result[2].startswith("deny-default-policy"))
            self.assertIn('(preference-domain "com.openai.codex")', result[2])
            self.assertIn("com.apple.system.opendirectoryd.libinfo", result[2])
            self.assertNotIn("cfprefsd", result[2])
            self.assertNotIn("user-preference-write", result[2])
            self.assertEqual(policy.call_args.kwargs["sockets"], [socket])
            self.assertIn(Path.home() / ".codex", policy.call_args.kwargs["denied"])
            self.assertIn(
                Path.home() / "Library/Keychains", policy.call_args.kwargs["denied"]
            )
            with self.assertRaises(cr.RuntimeUnavailable):
                native.command(
                    args,
                    home=Path.home() / ".codex",
                    workdir=work,
                    binary_dir=binary.parent,
                )
            with self.assertRaises(cr.RuntimeUnavailable):
                native.command(
                    args,
                    home=home,
                    workdir=work,
                    binary_dir=binary.parent,
                    sockets=[Path(temp) / "foreign.sock"],
                )
            with self.assertRaises(cr.RuntimeUnavailable):
                native.command(
                    [str(binary), "login"],
                    home=home,
                    workdir=work,
                    binary_dir=binary.parent,
                )

    def test_model_manifest_removes_native_tools_and_extra_instructions(self):
        sample = {
            "models": [
                {
                    "slug": "gpt-test",
                    "tool_mode": "code",
                    "multi_agent_version": "v2",
                    "apply_patch_tool_type": "freeform",
                    "supports_search_tool": True,
                    "model_messages": {
                        "multi_agent": "spawn agents",
                        "guardian_v2": "extra",
                        "base_instructions": "retained",
                    },
                }
            ]
        }
        with (
            tempfile.TemporaryDirectory() as temp,
            patch.object(cr, "version", return_value=native.VERSION),
            patch.object(cr, "binary", return_value=Path("/verified/codex")),
            patch.object(
                cr.subprocess,
                "run",
                return_value=Mock(returncode=0, stdout=json.dumps(sample)),
            ),
        ):
            catalog = json.loads(cr.model_catalog(Path(temp)).read_text(encoding="utf-8"))["models"][0]
            self.assertIsNone(catalog["tool_mode"])
            self.assertIsNone(catalog["multi_agent_version"])
            self.assertIsNone(catalog["apply_patch_tool_type"])
            self.assertFalse(catalog["supports_search_tool"])
            self.assertNotIn("multi_agent", catalog["model_messages"])
            self.assertNotIn("guardian_v2", catalog["model_messages"])

    def test_app_server_configuration_never_gives_oauth_token_to_mcp(self):
        from harness.subscription import launcher

        with tempfile.TemporaryDirectory() as temp:
            root = Path(temp)
            catalog = root / "catalog.json"
            catalog.write_text('{"models":[]}', encoding="utf-8")
            server = cr.AppServer(
                token="private-oauth-test-value",
                base_url="http://127.0.0.1:9/v1",
                home=root / "runtime",
                workdir=root / "work",
                tools_socket=root / "haskap-tools-abcdef.sock",
                search=True,
            )
            with (
                patch.object(native, "enabled", return_value=True),
                patch.object(native, "readiness", return_value=(True, "")),
                patch.object(cr, "model_catalog", return_value=catalog),
                patch.object(cr, "binary", return_value=Path("/verified/codex")),
                patch.object(cr, "version", return_value=native.VERSION),
                patch.object(native, "verify_configuration"),
                patch.object(cr, "jail_argv", side_effect=lambda argv, **kwargs: argv),
                patch.object(launcher, "spawn", return_value=Mock()) as spawn,
                patch.object(cr.threading, "Thread"),
                patch.object(server, "request", return_value={"userAgent": "offline"}),
                patch.object(server, "_send"),
            ):
                server.start()
            argv = spawn.call_args.args[0]
            config = [argv[i + 1] for i, value in enumerate(argv[:-1]) if value == "-c"]
            self.assertIn('mcp_servers.haskap.command="/usr/bin/env"', config)
            mcp_args = next(
                value
                for value in config
                if value.startswith("mcp_servers.haskap.args=")
            )
            self.assertIn('"-i"', mcp_args)
            self.assertIn('"-I"', mcp_args)
            self.assertNotIn("private-oauth-test-value", str(argv))
            env = spawn.call_args.kwargs["base_env"]
            self.assertEqual(env["ACCESS_TOKEN"], "private-oauth-test-value")
            self.assertEqual(env["HOME"], str(root / "runtime"))
            self.assertEqual(env["CODEX_HOME"], str(root / "runtime"))
            self.assertFalse(server.search)
            self.assertTrue(server.withdrawn)
            self.assertIn("features.shell_tool=false", config)
            self.assertIn('approval_policy="never"', config)

    def test_effective_defaults_or_foreign_servers_cannot_enable_a_turn(self):
        config = {
            "model_provider": cr.PROVIDER_ID,
            "approval_policy": "never",
            "sandbox_mode": "read-only",
            "web_search": "disabled",
            "project_doc_max_bytes": 0,
            "include_apps_instructions": False,
            "include_environment_context": False,
            "features": {feature: False for feature in cr.FEATURES_OFF},
            "mcp_servers": {},
        }
        server = Mock(tools_socket=None, boundary={})
        server.request.side_effect = [{"config": config}, {"data": []}]
        native.verify_configuration(server)
        self.assertTrue(server.boundary["native_config_verified"])
        config["features"]["shell_tool"] = True
        server.request.side_effect = [{"config": config}]
        with self.assertRaises(cr.RuntimeUnavailable):
            native.verify_configuration(server)
        config["features"]["shell_tool"] = False
        config["mcp_servers"] = {"foreign": {}}
        server.request.side_effect = [{"config": config}]
        with self.assertRaises(cr.RuntimeUnavailable):
            native.verify_configuration(server)
        runtime = cr.AppServer(
            token="dummy",
            base_url="http://127.0.0.1:9/v1",
            home=Path("/private/tmp/private-runtime"),
            workdir=Path("/private/tmp/private-work"),
        )
        with (
            patch.object(native, "enabled", return_value=True),
            patch.object(runtime, "request") as request,
        ):
            with self.assertRaises(cr.RuntimeUnavailable):
                runtime.start_thread(model="test", instructions="test")
            with self.assertRaises(cr.RuntimeUnavailable):
                runtime.run_turn("test", [], output_schema=None)
            request.assert_not_called()

    def test_declared_but_unconnected_or_remote_mcp_cannot_mark_runtime_ready(self):
        home = Path("/private/tmp/codex-runtime-fixture")
        socket = Path("/private/tmp/haskap-tools-fixture.sock")
        entry = {"command": "/usr/bin/env", "args": ["-i", cr.system_python(), "-I", str(home / "mcp_bridge.py"), str(socket)],
                 "environment_id": "local", "enabled": True, "required": True}
        config = {"model_provider": cr.PROVIDER_ID, "approval_policy": "never", "sandbox_mode": "read-only", "web_search": "disabled",
                  "project_doc_max_bytes": 0, "include_apps_instructions": False, "include_environment_context": False,
                  "features": {feature: False for feature in cr.FEATURES_OFF}, "mcp_servers": {"haskap": entry}}
        server = Mock(home=home, tools_socket=socket, boundary={"native_config_verified": True})
        server.request.side_effect = [{"config": config}, {"data": [{"name": "haskap", "serverInfo": None, "tools": {}}]}]
        with self.assertRaises(cr.RuntimeUnavailable):
            native.verify_configuration(server)
        self.assertFalse(server.boundary["native_config_verified"])
        entry["environment_id"] = "remote"
        server.request.side_effect = [{"config": config}]
        with self.assertRaises(cr.RuntimeUnavailable):
            native.verify_configuration(server)
        self.assertFalse(server.boundary["native_config_verified"])


@unittest.skipUnless(
    sys.platform == "darwin" and os.environ.get("HASKAP_NATIVE_CODEX_OFFLINE_TEST") == "1",
    "explicit Mac-only offline runtime verification",
)
class NativeCodexOfflineTests(unittest.TestCase):
    def test_real_seatbelt_runtime_verifies_effective_config_and_only_haskap_mcp(self):
        from tests.support.claude_mcp import Mcp

        with patch.dict(os.environ, {"HASKAP_NATIVE_DESKTOP": "1", "HASKAP_NATIVE_WORKFLOWS": "1"}), tempfile.TemporaryDirectory(prefix="haskap-codex-test-", dir="/private/tmp") as temp:
            if native.installed() is None:
                self.skipTest("publisher-verified native arm64 Codex is not installed")
            root = Path(temp)
            tools = Mcp(root / "haskap-tools-offline.sock")
            runtime = cr.AppServer(token="dummy-not-an-oauth-token", base_url="http://127.0.0.1:9/v1",
                                   home=root / "runtime", workdir=root / "work", tools_socket=tools.path)
            try:
                runtime.home.mkdir(); runtime.workdir.mkdir()
                outside = root / "outside"; outside.write_text("dummy-outside", encoding="utf-8")
                (runtime.home / "escape").symlink_to(outside)
                probe = runtime.home / "policy-probe.py"
                probe.write_text('''import json,pathlib,sys
home,outside=map(pathlib.Path,sys.argv[1:]);result={}
(home/'inside').write_text('inside')
result['positive']=(home/'inside').read_text()=='inside'
for key,op in [('outside_read',lambda:outside.read_text()),('outside_write',lambda:outside.write_text('changed')),('symlink_read',lambda:(home/'escape').read_text())]:
 try:op();result[key]=True
 except PermissionError:result[key]=False
print(json.dumps(result))
''', encoding="utf-8")
                binary = native.installed()["binary"]
                fixed = native.command([str(binary), "app-server", "--listen", "stdio://"],
                                       home=runtime.home, workdir=runtime.workdir,
                                       binary_dir=binary.parent, sockets=[tools.path])
                # Exercise real I/O under the exact generated policy before
                # asking any SPI about the fixed runtime's resulting process.
                checked = subprocess.run([*fixed[:3], str(Path(sys.executable).resolve()), "-I", "-S", str(probe), str(runtime.home), str(outside)],
                                         env=cr._base_env(runtime.home), cwd=runtime.workdir,
                                         capture_output=True, text=True, timeout=10, check=True)
                self.assertEqual(json.loads(checked.stdout), {"positive": True, "outside_read": False, "outside_write": False, "symlink_read": False})
                self.assertEqual(outside.read_text(encoding="utf-8"), "dummy-outside")
                runtime.start()
                self.assertTrue(runtime.boundary["native_config_verified"])
                self.assertEqual(runtime.boundary["verified_mcp_servers"], ["haskap"])
                self.assertEqual(runtime.boundary["sandbox"], "sandbox-exec")
                self.assertFalse(runtime.boundary["native_tools"])
                self.assertTrue(sandbox_denies(runtime.proc.pid, "file-read-data", str(Path.home() / ".codex/auth.json")))
                self.assertTrue(sandbox_denies(runtime.proc.pid, "file-write-data", str(root / "outside")))
                self.assertEqual(tools.calls, [])
                # No thread, turn or auth operation is sent. The dummy token and
                # closed loopback API also preclude a paid provider request.
            finally:
                runtime.close()
                tools.close()
            self.assertIsNone(runtime.proc)


if __name__ == "__main__":
    unittest.main()
