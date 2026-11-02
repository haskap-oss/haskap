"""Mac account additions must preserve every existing connector."""
import shutil
import subprocess
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]


class ProviderCompletenessTests(unittest.TestCase):
    @unittest.skipUnless(shutil.which('node'), 'needs Node')
    def test_existing_provider_inventory_and_platform_wording(self):
        result = subprocess.run([shutil.which('node'), str(Path(__file__).with_name('check_provider_completeness.js')), str(ROOT)],
                                capture_output=True, text=True, timeout=10, check=False)
        self.assertEqual(result.returncode, 0, result.stdout + result.stderr)
        self.assertIn('"provider_completeness_checks":4', result.stdout)
