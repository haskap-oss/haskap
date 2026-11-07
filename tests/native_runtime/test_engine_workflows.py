"""Durable Mac engine fixtures: simulated agents, real native Git and checks.

These checks do not use accounts, approve changes, or publish anything. They
exercise existing full loop-engine fixtures under the real native outer worker
and host-side confined execution broker, without any Linux VM.
"""

from __future__ import annotations

import importlib.util
import json
import os
import sys
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

from harness.runtime import macos_sandbox, sandbox

CASES = (
    "test_evidence_research_on_the_research_site",
    "test_long_horizon_on_notes_cli_with_fresh_sessions_and_a_constraint_kept",
    "test_quality_refinement_on_the_readme_rubric",
)


@unittest.skipUnless(sys.platform == "darwin", "native Mac engine execution")
class NativeEngineWorkflows(unittest.TestCase):
    def test_existing_loop_workflows_with_real_native_tools(self):
        from harness.runtime import macos_seatbelt

        _, problems = macos_seatbelt.probe()
        if problems:
            self.skipTest("native workflow acceptance unavailable: " + "; ".join(problems))
        # The fixtures run the engine with this interpreter: it needs the
        # project's environment (the OpenHands SDK and pytest), not a bare one.
        missing = [m for m in ("openhands", "pytest") if importlib.util.find_spec(m) is None]
        if missing:
            self.skipTest("run with the project's Python environment (missing: "
                          + ", ".join(missing) + ")")
        source = Path(__file__).resolve().parents[2]
        with tempfile.TemporaryDirectory(
            prefix="haskap-native-engine-", dir="/private/tmp"
        ) as folder:
            root = Path(folder)
            cases = root / "cases"
            cases.mkdir()
            output = root / "results.json"
            with patch.dict(
                os.environ,
                {
                    "HASKAP_HOME": str(root / "data"),
                    "HASKAP_LOCAL_ONLY": "1",
                    "HASKAP_NATIVE_WORKFLOWS": "1",
                    "LITELLM_LOCAL_MODEL_COST_MAP": "True",
                },
            ):
                binds = sandbox.Binds()
                sandbox.add_interpreter(binds)
                binds.add_ro(source)
                binds.add_rw(root)
                script = """
from pathlib import Path
import json, sys
from tests.loops import test_loop_workflows_run as fixture
root, output, names = Path(sys.argv[1]), Path(sys.argv[2]), json.loads(sys.argv[3])
results = []
for name in names:
    target = root / name
    target.mkdir()
    getattr(fixture, name)(target)
    results.append({'case':name, 'passed':True})
output.write_text(json.dumps({'simulated_models':True, 'real_native_tools':True, 'results':results}))
"""
                code = macos_sandbox.run_supervised(
                    [
                        sys.executable,
                        "-c",
                        script,
                        str(cases),
                        str(output),
                        json.dumps(CASES),
                    ],
                    binds,
                    cwd=source,
                )
            self.assertEqual(code, 0)
            result = json.loads(output.read_text())
            self.assertTrue(result["simulated_models"])
            self.assertTrue(result["real_native_tools"])
            self.assertEqual([case["case"] for case in result["results"]], list(CASES))
            self.assertTrue(all(case["passed"] for case in result["results"]))


if __name__ == "__main__":
    unittest.main()
