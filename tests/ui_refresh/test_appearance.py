"""Exercise real appearance validation, persistence and DOM ordering."""
import json
import shutil
import subprocess
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]


class AppearanceTests(unittest.TestCase):
    @unittest.skipUnless(shutil.which("node"), "Node exercises the real appearance module")
    def test_local_preferences_and_actual_layout_changes(self):
        result = subprocess.run([shutil.which("node"), str(ROOT / "tests/ui_refresh/check_appearance.js"), str(ROOT)],
                                text=True, capture_output=True, timeout=30, check=False)
        self.assertEqual(result.returncode, 0, result.stdout + result.stderr)
        evidence = json.loads(result.stdout)
        self.assertGreaterEqual(evidence["appearance_checks"], 9)
        self.assertEqual(evidence["network_calls"], 0)
