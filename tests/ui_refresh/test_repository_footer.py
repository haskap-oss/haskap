"""Exercise the actual selected-directory/GitHub footer renderers."""
import json
import shutil
import subprocess
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]


class RepositoryFooterTests(unittest.TestCase):
    @unittest.skipUnless(shutil.which('node'), 'Node exercises actual frontend functions')
    def test_local_directory_connection_is_not_misreported_as_missing_github(self):
        result = subprocess.run([shutil.which('node'), str(Path(__file__).with_name('check_repository_footer.js')), str(ROOT)],
                                capture_output=True, text=True, timeout=10, check=False)
        self.assertEqual(result.returncode, 0, result.stdout + result.stderr)
        evidence = json.loads(result.stdout)
        self.assertEqual(evidence['repository_footer_checks'], 9)
        self.assertEqual(evidence['network_calls'], 0)
