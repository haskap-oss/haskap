"""Verify the locally bundled optional font catalog and licenses."""
import json
import shutil
import subprocess
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]


class FontCatalogTests(unittest.TestCase):
    @unittest.skipUnless(shutil.which("node"), "Node validates the shipped font catalog")
    def test_local_faces_licenses_hashes_and_catalog(self):
        result = subprocess.run([shutil.which("node"), str(ROOT / "tests/ui_refresh/check_font_catalog.js"), str(ROOT)],
                                text=True, capture_output=True, timeout=30, check=False)
        self.assertEqual(result.returncode, 0, result.stdout + result.stderr)
        evidence = json.loads(result.stdout)
        self.assertEqual(evidence["fontChoices"], 14)
        self.assertTrue(evidence["localOnly"])
        self.assertTrue(evidence["singleInjection"])
