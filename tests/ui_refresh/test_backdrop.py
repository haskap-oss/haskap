"""Validate actual ambient preference and renderer lifecycle policy with Node."""
import json
from pathlib import Path
import shutil
import subprocess
import unittest
ROOT=Path(__file__).resolve().parents[2]
class BackdropTests(unittest.TestCase):
    @unittest.skipUnless(shutil.which('node'), 'Node is needed to exercise the actual backdrop module')
    def test_preferences_renderer_policy_and_cleanup(self):
        result=subprocess.run([shutil.which('node'),str(ROOT/'tests/ui_refresh/check_backdrop.js'),str(ROOT)],text=True,capture_output=True,timeout=30)
        self.assertEqual(result.returncode,0,result.stdout+result.stderr)
        self.assertGreaterEqual(json.loads(result.stdout)['backdrop_checks'],18)
