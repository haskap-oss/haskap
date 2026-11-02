"""Exercise the real Mac conversation frontend without live model requests."""
import json
import shutil
import subprocess
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]


class NativeMacFrontendTests(unittest.TestCase):
    @unittest.skipUnless(shutil.which("node"), "Node exercises the real UI module")
    def test_native_account_and_conversation_behaviour(self):
        result = subprocess.run([shutil.which("node"), str(Path(__file__).with_name("check_native_macos.js")), str(ROOT)],
                                capture_output=True, text=True, timeout=15, check=False)
        self.assertEqual(result.returncode, 0, result.stdout + result.stderr)
        evidence = json.loads(result.stdout)
        self.assertGreaterEqual(evidence["native_macos_checks"], 11)
        self.assertEqual(evidence["live_model_calls"], 0)
