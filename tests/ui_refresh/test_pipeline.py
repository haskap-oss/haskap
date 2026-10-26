"""Exercise the shipped pipeline mapper and DOM behavior with Node."""
from pathlib import Path
import json
import shutil
import subprocess
import unittest

ROOT = Path(__file__).resolve().parents[2]


class PipelineTests(unittest.TestCase):
    @unittest.skipUnless(shutil.which('node'), 'Node is needed to exercise the actual pipeline module')
    def test_recorded_state_motion_preferences_and_safe_dom(self):
        result = subprocess.run([shutil.which('node'), str(ROOT / 'tests/ui_refresh/check_pipeline.js'), str(ROOT)],
                                text=True, capture_output=True, timeout=30)
        self.assertEqual(result.returncode, 0, result.stdout + result.stderr)
        self.assertGreaterEqual(json.loads(result.stdout)['pipeline_checks'], 14)
