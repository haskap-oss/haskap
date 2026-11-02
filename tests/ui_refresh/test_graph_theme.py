"""The shared SVG graph keeps live theme references and non-colour state semantics."""
import json
import shutil
import subprocess
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]


class GraphThemeTests(unittest.TestCase):
    @unittest.skipUnless(shutil.which('node'), 'Node exercises the shipped graph stylesheet builder')
    def test_graph_uses_active_palette_without_losing_state_shapes(self):
        result = subprocess.run([shutil.which('node'),
                                 str(ROOT / 'tests/ui_refresh/check_graph_theme.js'), str(ROOT)],
                                text=True, capture_output=True, timeout=30, check=False)
        self.assertEqual(result.returncode, 0, result.stdout + result.stderr)
        self.assertGreaterEqual(json.loads(result.stdout)['graph_theme_checks'], 30)
