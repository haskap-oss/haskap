"""Native API runtime entry points: real prerequisites, no VM or safety bypass."""
from __future__ import annotations

import contextlib
import importlib.util
import io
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
                                reason="the native Mac app's launcher (desktop/native-macos), with POSIX paths")

ROOT = Path(__file__).resolve().parents[2]


def module(name):
    spec = importlib.util.spec_from_file_location(name, ROOT / "desktop/native-macos/runtime" / (name + ".py"))
    result = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(result)
    return result


launcher = module("launcher")
bootstrap = module("bootstrap")


class NativeLauncherTests(unittest.TestCase):
    def test_port_in_use_falls_back_to_a_free_port(self):
        import socket
        holder = socket.socket(socket.AF_INET, socket.SOCK_STREAM)
        holder.bind(("127.0.0.1", 0))
        holder.listen(1)
        try:
            busy = holder.getsockname()[1]
            with contextlib.redirect_stderr(io.StringIO()) as err:
                self.assertEqual(launcher.available_port(busy), 0)
            self.assertIn(str(busy), err.getvalue())
        finally:
            holder.close()
        self.assertEqual(launcher.available_port(busy), busy)
        self.assertEqual(launcher.available_port(0), 0)

    def test_default_source_is_canonical_checkout(self):
        self.assertEqual(launcher.default_source(), ROOT)

    def test_report_never_claims_agents_or_a_vm(self):
        # The verdict is the probe's; here a refusing one (this Mac's real
        # verdict is covered by test_process_visibility).
        refused = {"agent_execution": False, "conversation_only": True,
                   "confinement_verified": False, "execution_reason": launcher.EXECUTION_REASON,
                   "unsupported": ["browser", "open-terminal-network"]}
        with patch.object(launcher.importlib.metadata, "version", return_value="1"), \
             patch.object(launcher, "workflow_capabilities", return_value=refused):
            result = launcher.report(ROOT, Path("/tmp/native-store"))
        self.assertTrue(result["source_valid"])
        self.assertFalse(result["agent_execution"])
        self.assertFalse(result["virtual_machine"])
        self.assertIn("remain blocked", result["execution_reason"])
        self.assertNotIn("setup_grant", result)

    def test_check_does_not_create_data_or_issue_grant(self):
        with tempfile.TemporaryDirectory() as temp:
            data = Path(temp) / "not-created"
            proc = subprocess.run([sys.executable, str(Path(launcher.__file__)), "--check",
                                   "--data-root", str(data)], capture_output=True, text=True, check=False)
            result = json.loads(proc.stdout)
            self.assertFalse(data.exists())
            self.assertNotIn("setup_grant", result)
            self.assertEqual(proc.returncode, 0 if result["ok"] else 2)

    def test_serve_starts_under_isolated_python_without_cwd_or_pythonpath(self):
        # `python -I` drops the script folder, cwd and PYTHONPATH from sys.path;
        # the launcher must still find its own accounts/chat/routes modules.
        with tempfile.TemporaryDirectory() as temp:
            data, neutral = Path(temp) / "data", Path(temp) / "cwd"
            neutral.mkdir()
            env = {"HOME": temp, "PATH": "/usr/bin:/bin"}
            probe = subprocess.run([sys.executable, "-I", str(Path(launcher.__file__)), "--check",
                                    "--source-root", str(ROOT), "--data-root", str(data)],
                                   capture_output=True, text=True, check=False, env=env, cwd=neutral)
            try:
                ready = json.loads(probe.stdout)["ok"]
            except ValueError:
                ready = False
            if not ready:
                self.skipTest("this Python lacks the runtime packages --serve needs")
            proc = subprocess.Popen([sys.executable, "-I", str(Path(launcher.__file__)), "--serve",
                                     "--source-root", str(ROOT), "--data-root", str(data), "--port", "0"],
                                    stdout=subprocess.PIPE, stderr=subprocess.DEVNULL, text=True,
                                    env=env, cwd=neutral)
            try:
                line = proc.stdout.readline()
            finally:
                proc.terminate()
                try:
                    proc.wait(timeout=15)
                except subprocess.TimeoutExpired:
                    proc.kill()
                    proc.wait()
            self.assertTrue(line, "no startup line from --serve under -I")
            result = json.loads(line)
            self.assertNotIn("error_type", result, result)
            self.assertTrue(result["ok"])

    def test_native_environment_separates_vm_stores_without_marking_sandboxed(self):
        original = {"HASKAP_HOME": "/old", "HASKAP_LAYOUT": "xdg", "HASKAP_DATA_HOME": "/old/data",
                    "HASKAP_SANDBOX": "1", "HASKAP_SUBSCRIPTIONS": "/old/keys", "PATH": "/bin"}
        result = launcher.native_environment(Path("/native"), original)
        self.assertEqual(result["HASKAP_HOME"], "/native")
        self.assertEqual(result["HASKAP_NATIVE_DESKTOP"], "1")
        self.assertEqual(result["PATH"], "/bin")
        for key in ("HASKAP_LAYOUT", "HASKAP_DATA_HOME", "HASKAP_SANDBOX", "HASKAP_SUBSCRIPTIONS"):
            self.assertNotIn(key, result)
        self.assertEqual(original["HASKAP_HOME"], "/old")

    def test_invalid_source_fails_before_writing_or_importing_engine(self):
        with tempfile.TemporaryDirectory() as temp:
            data = Path(temp) / "data"
            proc = subprocess.run([sys.executable, str(Path(launcher.__file__)), "--serve",
                                   "--source-root", temp, "--data-root", str(data)],
                                  capture_output=True, text=True, check=False)
            self.assertEqual(proc.returncode, 2)
            self.assertFalse(json.loads(proc.stdout)["source_valid"])
            self.assertFalse(data.exists())

    def test_bootstrap_installs_only_pinned_python_packages_and_local_source(self):
        calls = bootstrap.commands("/usr/bin/uv", ROOT, Path("/tmp/native-venv"), "3.12")
        self.assertIn("--require-hashes", calls[1])
        self.assertIn("--no-deps", calls[2])
        self.assertIn("--no-build-isolation", calls[2])
        text = " ".join(part for call in calls for part in call)
        for forbidden in ("limactl", "docker run", "setup.sh", "sandbox-exec", "--system"):
            self.assertNotIn(forbidden, text)

    def test_existing_non_native_environment_is_refused(self):
        # argparse reports the refusal on stderr; capture it so a passing run
        # does not print a scary "error:" line into the CI log.
        with tempfile.TemporaryDirectory() as temp, patch.object(bootstrap.shutil, "which", return_value="/usr/bin/uv"), \
                patch.object(bootstrap.subprocess, "run") as run, \
                contextlib.redirect_stderr(io.StringIO()) as err:
            with self.assertRaises(SystemExit):
                bootstrap.main(["--install", "--environment", temp])
            run.assert_not_called()
        self.assertIn("refusing an existing environment without a Haskap Native marker", err.getvalue())


if __name__ == "__main__":
    unittest.main()
