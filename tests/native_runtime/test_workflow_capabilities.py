"""Mac Start refuses capabilities the runtime cannot enforce, before execution."""

from __future__ import annotations

import os
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

from harness.runtime.search_settings import Settings
from harness.workflow import v4


class NativeCapabilityTests(unittest.TestCase):
    def setUp(self):
        temporary = tempfile.TemporaryDirectory(prefix="haskap-native-capabilities-")
        self.addCleanup(temporary.cleanup)
        root = Path(temporary.name)
        environment = patch.dict(
            os.environ,
            {
                "HASKAP_HOME": str(root / "home"),
                "HASKAP_LAYOUT": "xdg",
                "XDG_CONFIG_HOME": str(root / "config"),
                "XDG_DATA_HOME": str(root / "data"),
                "XDG_CACHE_HOME": str(root / "cache"),
                "XDG_STATE_HOME": str(root / "state"),
            },
        )
        environment.start()
        self.addCleanup(environment.stop)

    def _check(self, profile="builder", caps=(), *, settings=None, platform="darwin"):
        params = {"agents": {"builder-a": {"profile": profile, "chain": []}}}
        with (
            patch.object(v4.sys, "platform", platform),
            patch(
                "harness.catalog.protocols.capabilities_of",
                return_value=frozenset(caps),
            ),
        ):
            return v4.native_execution_problems(params, settings=settings or Settings())

    def test_core_build_review_commands_and_web_search_stay_available(self):
        self.assertEqual(
            self._check(
                caps={
                    "read_files",
                    "edit_files",
                    "run_commands",
                    "run_tests",
                    "web_access",
                }
            ),
            [],
        )

    def test_browser_and_running_app_capabilities_are_refused(self):
        for cap in ("browser", "attack_app"):
            with self.subTest(capability=cap):
                found = self._check(caps={cap})
                self.assertEqual(len(found), 1)
                self.assertEqual(found[0].code, "native_capability_unavailable")
                self.assertIn("cannot start", found[0].message)

    def test_custom_network_capability_is_not_silently_downgraded(self):
        found = self._check(caps={"run_commands", "network_commands"})
        self.assertEqual(len(found), 1)
        self.assertIn("Turn that capability off explicitly", found[0].message)

    def test_builtin_saved_network_permission_is_refused(self):
        found = self._check(
            caps={"run_commands"}, settings=Settings(network={"builder": True})
        )
        self.assertEqual(len(found), 1)
        self.assertIn("Network in commands", found[0].message)

    def test_linux_capabilities_are_unchanged(self):
        self.assertEqual(
            self._check(
                caps={"browser", "attack_app", "network_commands"}, platform="linux"
            ),
            [],
        )

    def test_start_availability_includes_native_capability_check(self):
        params = {"agents": {"builder-a": {"profile": "builder", "chain": []}}}
        with (
            patch.object(v4.sys, "platform", "darwin"),
            patch(
                "harness.workflow.agents.availability", return_value={"problems": []}
            ),
            patch("harness.runtime.search_settings.current", return_value=Settings()),
            patch(
                "harness.catalog.protocols.capabilities_of",
                return_value={"network_commands"},
            ),
        ):
            found = v4.availability_problems({"parameters": params}, rts={})
        self.assertEqual(len(found), 1)
        self.assertEqual(found[0].path, "parameters.agents.builder-a.profile")


if __name__ == "__main__":
    unittest.main()
