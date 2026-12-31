"""The Mac Electron package must ship the actual Linux UI, including customization."""
import importlib.util
import shutil
import tempfile
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parents[3]
spec = importlib.util.spec_from_file_location('electron_staging', ROOT / 'desktop/electron/stage_runtime.py')
staging = importlib.util.module_from_spec(spec)
spec.loader.exec_module(staging)


class FrontendParityTests(unittest.TestCase):
    def test_frontend_bytes_match_and_any_customization_change_is_refused(self):
        with tempfile.TemporaryDirectory() as temp:
            source = Path(temp) / 'source'
            destination = Path(temp) / 'staged'
            for name, text in [('index.html', '<main>Canonical</main>'),
                               ('start.js', 'the theme first'),
                               ('page/appearance_studio.js', 'themes;fonts;effects;layout;'),
                               ('assets/font.woff2', 'font bytes')]:
                file = source / 'harness/ui' / name
                file.parent.mkdir(parents=True, exist_ok=True)
                file.write_text(text, encoding="utf-8")
            shutil.copytree(source, destination)
            result = staging.verify_frontend(destination, source)
            self.assertEqual(result['files'], 4)
            self.assertTrue(result['canonicalLinuxBytes'])
            self.assertEqual(len(result['sha256']), 64)
            (destination / 'harness/ui/page/appearance_studio.js').write_text('simplified variant', encoding="utf-8")
            with self.assertRaisesRegex(ValueError, 'differs from canonical Linux'):
                staging.verify_frontend(destination, source)
