"""Actual Chrome CSS checks: every theme's palettes and custom ones, buttons in every state and the
agent-setting chips at every declared value."""
import json
import shutil
import subprocess
import tempfile
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]


class ControlStates(unittest.TestCase):
    @unittest.skipUnless(shutil.which('node'), 'Node drives the local Chrome style fixture')
    def test_actual_source_styles_keep_controls_and_tags_legible(self):
        from harness.catalog import agent_settings

        with tempfile.TemporaryDirectory() as tmp:
            declarations = Path(tmp) / 'declarations.json'
            declarations.write_text(json.dumps(agent_settings.declarations()))
            result = subprocess.run([shutil.which('node'), str(ROOT / 'tests/ui_refresh/check_control_states.js'), str(ROOT),
                                     str(declarations)], text=True, capture_output=True, timeout=120, check=False)
        self.assertEqual(result.returncode, 0, result.stdout + result.stderr)
        report = json.loads(result.stdout)
        if not report['browser']:
            self.skipTest(report['skipped'])
        self.assertGreaterEqual(report['palettes'], 17)
        self.assertGreaterEqual(report['contrast_and_state_checks'], 500)
        self.assertFalse(report['backend_started'])
