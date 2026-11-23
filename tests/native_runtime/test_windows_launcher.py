"""Native Windows launcher: the capability decision follows windows_sandbox only."""
from __future__ import annotations

import importlib.util
import sys
import types
import unittest
from pathlib import Path
from unittest.mock import patch

ROOT = Path(__file__).resolve().parents[2]
spec = importlib.util.spec_from_file_location(
    "windows_launcher", ROOT / "desktop/native-windows/runtime/launcher.py")
launcher = importlib.util.module_from_spec(spec)
spec.loader.exec_module(launcher)


def fake_sandbox(result=None, error=None):
    def available():
        if error:
            raise error
        return result
    runtime = types.ModuleType("harness.runtime")
    module = types.ModuleType("harness.runtime.windows_sandbox")
    module.available = available
    runtime.windows_sandbox = module
    return {"harness": types.ModuleType("harness"), "harness.runtime": runtime,
            "harness.runtime.windows_sandbox": module}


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


if __name__ == "__main__":
    unittest.main()
