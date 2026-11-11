"""Exercise the Designer introduction and absence of suggestion chips with Node."""
import json
import shutil
import subprocess
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]


class DesignerIdeaTests(unittest.TestCase):
    @unittest.skipUnless(shutil.which('node'), 'Node is needed to exercise the actual page module')
    def test_designer_introduction_explains_the_conversation_without_suggestion_chips(self):
        result = subprocess.run([shutil.which('node'), str(ROOT / 'tests/ui_refresh/check_designer_ideas.js'), str(ROOT)],
                                text=True, capture_output=True, timeout=30, check=False)
        self.assertEqual(result.returncode, 0, result.stdout + result.stderr)
        self.assertGreaterEqual(json.loads(result.stdout)['designer_intro_checks'], 4)