"""Exercise the Designer conversation's own suggestion chips with Node."""
import json
import shutil
import subprocess
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]


class DesignerIdeaTests(unittest.TestCase):
    @unittest.skipUnless(shutil.which('node'), 'Node is needed to exercise the actual page module')
    def test_suggestions_prepare_a_draft_and_stay_out_of_change_conversations(self):
        result = subprocess.run([shutil.which('node'), str(ROOT / 'tests/ui_refresh/check_designer_ideas.js'), str(ROOT)],
                                text=True, capture_output=True, timeout=30, check=False)
        self.assertEqual(result.returncode, 0, result.stdout + result.stderr)
        self.assertGreaterEqual(json.loads(result.stdout)['designer_idea_checks'], 5)