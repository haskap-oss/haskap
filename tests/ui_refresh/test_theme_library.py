"""Exercise the Appearance studio's Save-as-theme library with Node."""
import json
import shutil
import subprocess
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]


class ThemeLibraryTests(unittest.TestCase):
    @unittest.skipUnless(shutil.which('node'), 'Node is needed to exercise the actual appearance module')
    def test_themes_are_saved_restored_renamed_deleted_and_persist(self):
        result = subprocess.run([shutil.which('node'), str(ROOT / 'tests/ui_refresh/check_theme_library.js'), str(ROOT)],
                                text=True, capture_output=True, timeout=30, check=False)
        self.assertEqual(result.returncode, 0, result.stdout + result.stderr)
        self.assertGreaterEqual(json.loads(result.stdout)['theme_library_checks'], 9)