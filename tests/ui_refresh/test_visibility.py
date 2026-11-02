"""Polling stays idle offscreen and catches up without losing stream progress."""
import shutil
import subprocess
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]


class VisibilityTests(unittest.TestCase):
    @unittest.skipUnless(shutil.which('node'), 'Node is required')
    def test_production_polling_obeys_window_visibility(self):
        result = subprocess.run([shutil.which('node'), str(Path(__file__).with_name('check_visibility.js')), str(ROOT)], capture_output=True, text=True, timeout=15, check=False)
        self.assertEqual(result.returncode, 0, result.stdout + result.stderr)
        self.assertIn('"visibility_checks":6', result.stdout)
