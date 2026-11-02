"""Desktop readiness state contracts, without claiming kernel/model validation.

Injected outcomes below test publication and failure handling only. Real native
negative-control tests remain the sole evidence for confinement readiness.
"""
from __future__ import annotations

import importlib.util
import os
import unittest
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import patch

ROOT = Path(__file__).resolve().parents[2]


def load(name):
    spec = importlib.util.spec_from_file_location("readiness_" + name,
        ROOT / "desktop/native-macos/runtime" / (name + ".py"))
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


launcher, routes = load("launcher"), load("routes")


class DesktopReadinessContracts(unittest.TestCase):
    def _meta(self, capabilities):
        class Base:
            def _json(self, status, body):
                self.response = status, body
        server = SimpleNamespace(RequestHandlerClass=Base)
        routes.attach(server, SimpleNamespace(), SimpleNamespace(), capabilities=capabilities)
        handler = server.RequestHandlerClass()
        handler.path = "/api/meta"
        handler._json(200, {"repo_chosen": True})
        self.assertTrue(handler.response[1]["repo_chosen"])
        return handler.response[1]["native_macos"]

    def _assert_closed(self, capabilities):
        self.assertIs(capabilities["agent_execution"], False)
        self.assertIs(capabilities["conversation_only"], True)
        self.assertIs(capabilities["confinement_verified"], False)

    def test_no_requested_workflows_does_not_run_a_probe_or_advertise_execution(self):
        from harness.runtime import macos_sandbox
        with patch.dict(os.environ, {"HASKAP_NATIVE_WORKFLOWS": "0"}), \
             patch.object(macos_sandbox, "available") as probe:
            result = launcher.workflow_capabilities()
        self._assert_closed(result)
        probe.assert_not_called()

    def test_without_a_flag_the_real_probe_decides_as_on_linux(self):
        from harness.runtime import macos_sandbox
        environ = {k: v for k, v in os.environ.items() if k != "HASKAP_NATIVE_WORKFLOWS"}
        with patch.dict(os.environ, environ, clear=True), \
             patch.object(launcher.sys, "platform", "darwin"), \
             patch.object(macos_sandbox, "available", return_value=(False, "refused")) as probe:
            self._assert_closed(launcher.workflow_capabilities())
        probe.assert_called_once()
        for value in ("yes", "true", ""):
            with patch.dict(os.environ, {"HASKAP_NATIVE_WORKFLOWS": value}), \
                 patch.object(macos_sandbox, "available", return_value=(True, "")) as probe:
                self._assert_closed(launcher.workflow_capabilities())
            probe.assert_not_called()

    def test_failed_probe_stays_closed_and_explains_that_execution_is_blocked(self):
        from harness.runtime import macos_sandbox
        with patch.dict(os.environ, {"HASKAP_NATIVE_WORKFLOWS": "1"}), \
             patch.object(macos_sandbox, "available", return_value=(False, "process isolation unavailable")):
            result = launcher.workflow_capabilities()
        self._assert_closed(result)
        self.assertIn("blocked", result["execution_reason"])

    def test_probe_exception_cannot_become_readiness_or_disclose_exception_data(self):
        from harness.runtime import macos_sandbox
        with patch.dict(os.environ, {"HASKAP_NATIVE_WORKFLOWS": "1"}), \
             patch.object(macos_sandbox, "available", side_effect=RuntimeError("private diagnostic fixture")):
            result = launcher.workflow_capabilities()
        self._assert_closed(result)
        self.assertNotIn("private diagnostic fixture", str(result))

    def test_report_and_handshake_capability_fields_describe_the_same_state(self):
        # This injected positive value checks serialization consistency only;
        # it is deliberately not a native sandbox readiness test.
        capability = {"agent_execution": True, "conversation_only": False,
                      "confinement_verified": True, "execution_reason": "verified fixture state",
                      "unsupported": ["browser", "open-terminal-network"]}
        with patch.object(launcher, "workflow_capabilities", return_value=capability), \
             patch.object(launcher.importlib.metadata, "version", return_value="test"):
            report = launcher.report(ROOT, Path("/private/tmp/readiness-contract-data"))
        self.assertEqual(report["native_capabilities"], capability)
        self.assertIs(report["agent_execution"], capability["agent_execution"])
        self.assertEqual(report["execution_reason"], capability["execution_reason"])

    def test_metadata_rejects_missing_inconsistent_and_truthy_capabilities(self):
        for capability in (None, {}, {"agent_execution": True},
            {"agent_execution": True, "confinement_verified": False, "conversation_only": False},
            {"agent_execution": True, "confinement_verified": True, "conversation_only": True},
            {"agent_execution": 1, "confinement_verified": True, "conversation_only": False},
            {"agent_execution": True, "confinement_verified": "yes", "conversation_only": False}):
            with self.subTest(capability=capability):
                self._assert_closed(self._meta(capability))

    def test_metadata_publishes_only_sanitized_verified_state(self):
        capability = {"agent_execution": True, "conversation_only": False,
                      "confinement_verified": True, "execution_reason": "verified fixture state",
                      "unsupported": ["browser", "open-terminal-network"],
                      "private_diagnostic": "do not publish"}
        result = self._meta(capability)
        self.assertIs(result["agent_execution"], True)
        self.assertIs(result["confinement_verified"], True)
        self.assertIs(result["conversation_only"], False)
        self.assertNotIn("private_diagnostic", result)
        self.assertNotIn("do not publish", str(result))


if __name__ == "__main__":
    unittest.main()
