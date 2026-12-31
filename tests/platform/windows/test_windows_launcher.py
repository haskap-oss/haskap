"""Native Windows launcher: the capability decision follows windows_sandbox only, and its
--claude-signin runs the pinned Claude Code's own sign-in in the local API's Claude folder."""
from __future__ import annotations

import contextlib
import importlib.util
import io
import os
import sys
import tempfile
import types
import unittest
from pathlib import Path
from unittest.mock import patch

ROOT = Path(__file__).resolve().parents[3]
spec = importlib.util.spec_from_file_location(
    "windows_launcher", ROOT / "desktop/windows/runtime/launcher.py")
launcher = importlib.util.module_from_spec(spec)
spec.loader.exec_module(launcher)


def fake_sandbox(result=None, error=None):
    def available():
        if error:
            raise error
        return result
    platform = types.ModuleType("harness.platform")
    windows = types.ModuleType("harness.platform.windows")
    module = types.ModuleType("harness.platform.windows.windows_sandbox")
    module.available = available
    windows.windows_sandbox = module
    platform.windows = windows
    return {"harness": types.ModuleType("harness"), "harness.platform": platform,
            "harness.platform.windows": windows,
            "harness.platform.windows.windows_sandbox": module}


class WindowsCapabilityTests(unittest.TestCase):
    def decide(self, modules, env=None, platform="win32"):
        with patch.object(sys, "platform", platform), \
                patch.dict(sys.modules, modules), \
                patch.dict(launcher.os.environ, env or {}, clear=False):
            return launcher.workflow_capabilities()

    def test_ready_enables_catalog_entries(self):
        caps = self.decide(fake_sandbox((True, "")), {"HASKAP_NATIVE_WORKFLOWS": "1"})
        self.assertTrue(caps["agent_execution"] and caps["catalog_entries"])
        self.assertTrue(caps["confinement_verified"] and not caps["conversation_only"])

    def test_not_ready_probe_error_owner_off_and_other_os_stay_disabled(self):
        for modules, env, platform in (
                (fake_sandbox((False, "no AppContainer")), {}, "win32"),
                (fake_sandbox(error=OSError("C:\\private")), {}, "win32"),
                (fake_sandbox((True, "")), {"HASKAP_NATIVE_WORKFLOWS": "0"}, "win32"),
                (fake_sandbox((True, "")), {}, "linux")):
            caps = self.decide(modules, env, platform)
            self.assertFalse(caps["agent_execution"] or caps["catalog_entries"])
            self.assertTrue(caps["conversation_only"])
            self.assertNotIn("private", caps["execution_reason"])

    def test_report_follows_capabilities_and_environment_is_distinct(self):
        caps = self.decide(fake_sandbox((False, "x")))
        out = launcher.report(ROOT, Path("D"), capabilities=caps)
        self.assertEqual((out["runtime"], out["virtual_machine"], out["agent_execution"]),
                         ("native-process", False, False))
        env = launcher.native_environment(Path("D"), {"HASKAP_LAYOUT": "x"})
        self.assertNotIn("HASKAP_LAYOUT", env)
        self.assertEqual(env["HASKAP_HOME"], "D")


def fake_claude_code(config: Path, found=None, refusal="", homes=None):
    """harness.runtime.root_move and harness.subscription.claude_code stand-ins (sys.modules)."""
    root_move = types.ModuleType("harness.runtime.root_move")
    root_move.ensure_home = lambda: (homes.append(os.environ["HASKAP_HOME"])
                                     if homes is not None else None)
    cc = types.ModuleType("harness.subscription.claude_code")
    cc.installed = lambda: found
    cc.binary_refusal = lambda f: refusal
    cc.terminal_dir = lambda: (config.mkdir(parents=True, exist_ok=True), config)[1]
    runtime, subscription = (types.ModuleType("harness.runtime"),
                             types.ModuleType("harness.subscription"))
    runtime.root_move, subscription.claude_code = root_move, cc
    return {"harness": types.ModuleType("harness"), "harness.runtime": runtime,
            "harness.runtime.root_move": root_move, "harness.subscription": subscription,
            "harness.subscription.claude_code": cc}


class WindowsClaudeSignInTests(unittest.TestCase):
    def setUp(self):
        self.tmp = Path(tempfile.mkdtemp(prefix="haskap-signin-"))
        self.addCleanup(lambda: __import__("shutil").rmtree(self.tmp, ignore_errors=True))
        self.config = self.tmp / "data" / "subscriptions" / "claude-code" / "config"

    def run_main(self, modules, *, tty=True, start_env=None):
        runs, err = [], io.StringIO()

        def run(argv, env, cwd, check):
            runs.append((argv, env, check))
            self.assertEqual(cwd, env["CLAUDE_CONFIG_DIR"])
            return types.SimpleNamespace(returncode=7)
        with patch.dict(sys.modules, modules), patch.dict(os.environ, {}, clear=False), \
                patch.object(launcher, "_START_ENV", start_env or {"PATH": "C:/Windows"}), \
                patch.object(launcher.subprocess, "run", run), \
                patch.object(sys.stdin, "isatty", lambda: tty, create=True), \
                contextlib.redirect_stderr(err):
            code = launcher.main(["--claude-signin", "--source-root", str(ROOT),
                                  "--data-root", str(self.tmp / "data")])
        return code, runs, err.getvalue()

    def test_runs_the_pinned_claude_codes_sign_in_in_the_local_apis_folder(self):
        homes = []
        binary = self.tmp / "toolchains" / "claude.exe"
        modules = fake_claude_code(self.config, {"binary": binary, "version": "2.1.332"},
                                   homes=homes)
        code, runs, err = self.run_main(modules, start_env={
            "PATH": "C:/Windows", "ANTHROPIC_API_KEY": "k", "ANTHROPIC_AUTH_TOKEN": "t",
            "CLAUDE_CODE_OAUTH_TOKEN": "o", "HASKAP_LAYOUT": "docker"})
        self.assertEqual((code, err), (7, ""))   # Claude Code's own exit code
        self.assertEqual(homes, [str((self.tmp / "data").resolve())])
        [(argv, env, check)] = runs
        self.assertEqual(argv, [str(binary), "auth", "login", "--claudeai"])
        self.assertFalse(check)
        self.assertEqual(env["CLAUDE_CONFIG_DIR"], str(self.config))
        self.assertTrue(self.config.is_dir())
        # The --serve environment: the same HASKAP_HOME, no Docker layout, no API keys.
        self.assertEqual(env["HASKAP_HOME"], str((self.tmp / "data").resolve()))
        self.assertEqual(env["HASKAP_NATIVE_DESKTOP"], "1")
        for name in ("ANTHROPIC_API_KEY", "ANTHROPIC_AUTH_TOKEN", "CLAUDE_CODE_OAUTH_TOKEN",
                     "HASKAP_LAYOUT"):
            self.assertNotIn(name, env)

    def test_refuses_without_a_console_an_install_or_the_published_build(self):
        binary = {"binary": self.tmp / "claude.exe"}
        for modules, tty, said in (
                (fake_claude_code(self.config, binary), False, "needs a console"),
                (fake_claude_code(self.config, None), True, "Settings > System > Tools"),
                (fake_claude_code(self.config, binary, refusal="not the published build"), True,
                 "not the published build")):
            code, runs, err = self.run_main(modules, tty=tty)
            self.assertEqual((code, runs), (1, []))
            self.assertTrue(err.startswith("Haskap Claude sign-in: ") and said in err, err)
            self.assertFalse(self.config.exists())

    def test_the_real_harness_says_claude_code_is_not_installed_in_an_empty_data_folder(self):
        code, runs, err = self.run_main({})
        self.assertEqual((code, runs), (1, []))
        self.assertIn("pinned Claude Code is not installed yet", err)
        self.assertFalse(self.config.exists())


class WindowsStopLinuxVmTests(unittest.TestCase):
    """The app runs --stop-linux-vm once the local API ended: Haskap's own stop as it quits, on
    this data folder's VM, with nothing served."""

    def test_it_stops_this_data_folders_vm(self):
        stopped = []
        vm = types.ModuleType("harness.machines.windows_vm")
        vm.stop_on_quit = lambda: stopped.append(os.environ["HASKAP_HOME"])
        from harness import machines
        with tempfile.TemporaryDirectory() as data, patch.dict(os.environ), \
                patch.dict(sys.modules, {vm.__name__: vm}), \
                patch.object(machines, "windows_vm", vm, create=True):
            code = launcher.main(["--stop-linux-vm", "--source-root", str(ROOT),
                                  "--data-root", data])
            self.assertEqual((code, stopped), (0, [str(Path(data).resolve())]))


class WindowsInstallMissingTests(unittest.TestCase):
    """As it starts, the app installs only what Haskap itself needs and lacks (its own git,
    BusyBox), with setup's own installer; a failure is logged and never stops the backend."""

    def run_with(self, components, outcomes=None):
        tried = []
        install = types.ModuleType("harness.install")
        install.components = components if callable(components) else (lambda: components)

        def install_component(cid):
            tried.append(cid)
            result = (outcomes or {}).get(cid, (True, f"{cid} installed"))
            if isinstance(result, Exception):
                raise result
            return result
        install.install_component = install_component
        harness = types.ModuleType("harness")
        harness.install = install
        log = io.StringIO()
        with patch.dict(sys.modules, {"harness": harness, "harness.install": install}):
            ids = launcher.install_missing(log=log)
        return ids, tried, log.getvalue()

    @staticmethod
    def part(cid, state="missing", installable=True):
        return types.SimpleNamespace(id=cid, name=cid, feature="for a test", state=state,
                                     installable=installable)

    def test_installs_only_its_own_git_and_busybox_when_missing(self):
        found = [self.part("git"), self.part("busybox"), self.part("codex"),
                 self.part("chrome"), self.part("node", installable=False)]
        ids, tried, log = self.run_with(found)
        self.assertEqual(ids, ["git", "busybox"])
        self.assertEqual(tried, ["git", "busybox"])
        self.assertIn("git installed", log)
        ids, tried, _ = self.run_with([self.part("git", "ready"), self.part("busybox", "ready")])
        self.assertEqual((ids, tried), ([], []))
        # Where setup cannot install git (no MinGit pinned for this PC), nothing is tried.
        ids, tried, _ = self.run_with([self.part("git", installable=False)])
        self.assertEqual((ids, tried), ([], []))

    def test_a_failure_is_logged_and_never_stops_the_backend(self):
        ids, tried, log = self.run_with(
            [self.part("git"), self.part("busybox")],
            {"git": (False, "git: refused: not the pinned file"), "busybox": OSError("C:\\x")})
        self.assertEqual(tried, ["git", "busybox"])
        self.assertIn("!! git: refused: not the pinned file", log)
        self.assertIn("busybox: the install stopped (OSError)", log)
        self.assertNotIn("C:\\x", log)

        def broken():
            raise RuntimeError("no toolchains")
        ids, tried, log = self.run_with(broken)
        self.assertEqual((ids, tried), ([], []))
        self.assertIn("Checking what is installed failed (RuntimeError)", log)


if __name__ == "__main__":
    unittest.main()
