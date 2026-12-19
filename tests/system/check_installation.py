"""Bounded, offline installation tests. No models, account access, or repairs.

Kept in every desktop runtime, independently of the optional developer tools.
Run with the installed Python: python -I tests/system/check_installation.py.
"""
import importlib.util
import json
import sys
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(ROOT))


class InstallationChecks(unittest.TestCase):
    def test_python_version(self):
        self.assertGreaterEqual(sys.version_info[:2], (3, 12))

    def test_backend_dependencies(self):
        for name in ('pydantic', 'yaml', 'litellm', 'langgraph', 'langmem', 'pyagentspec',
                     'jwt', 'PIL', 'pypdf', 'resvg_py'):
            with self.subTest(package=name):
                self.assertIsNotNone(importlib.util.find_spec(name))

    def test_no_catalog_entry_in_haskaps_environment(self):
        # Each entry runs on its own locked packages in its own installation (the OpenHands
        # entry from catalog_upstream/openhands); Haskap's environment carries none of them.
        self.assertIsNone(importlib.util.find_spec('openhands'))

    def test_configuration(self):
        from harness.config import load_config
        self.assertIsNotNone(load_config(ROOT / 'config/pipeline.yaml'))

    def test_workspace_assets(self):
        for name in ('index.html', 'page/greetings.js', 'assets/haskap-oss.svg',
                     'assets/fonts/Geist-Variable.woff2'):
            with self.subTest(asset=name):
                self.assertTrue((ROOT / 'harness/ui' / name).is_file())
        # The seasonal and earlier logos are gone with their themes.
        for name in ('assets/logo-default.png', 'assets/logo-christmas.png',
                     'assets/logo-halloween.png', 'assets/haskap-symbol.png'):
            with self.subTest(gone=name):
                self.assertFalse((ROOT / 'harness/ui' / name).exists())

    def test_font_catalogue(self):
        catalog = json.loads((ROOT / 'harness/ui/assets/fonts/font-catalog.json').read_text(encoding="utf-8"))
        self.assertTrue(catalog)

    def test_confinement_capabilities(self):
        from harness.runtime import confine_check
        self.assertEqual(confine_check.problems('terminal'), [])

    def test_bubblewrap_available(self):
        from harness.runtime import sandbox
        ready, why = sandbox.available()
        self.assertTrue(ready, why)

    def test_test_runner_present(self):
        self.assertTrue((ROOT / 'scripts/run_tests.py').is_file())
        self.assertIsNotNone(importlib.util.find_spec('pytest'))


if __name__ == '__main__':
    unittest.main(verbosity=2)
