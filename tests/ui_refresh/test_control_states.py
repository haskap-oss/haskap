"""Actual Chrome CSS checks: current/custom palettes, search tags and control states."""
import json
import shutil
import subprocess
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]


class ControlStates(unittest.TestCase):
    @unittest.skipUnless(shutil.which('node'), 'Node drives the local Chrome style fixture')
    def test_actual_source_styles_keep_controls_and_tags_legible(self):
        result = subprocess.run([shutil.which('node'), str(ROOT / 'tests/ui_refresh/check_control_states.js'), str(ROOT)],
                                text=True, capture_output=True, timeout=60, check=False)
        self.assertEqual(result.returncode, 0, result.stdout + result.stderr)
        report = json.loads(result.stdout)
        if not report['browser']:
            self.skipTest(report['skipped'])
        self.assertGreaterEqual(report['palettes'], 17)
        self.assertGreaterEqual(report['contrast_and_state_checks'], 500)
        self.assertFalse(report['backend_started'])
