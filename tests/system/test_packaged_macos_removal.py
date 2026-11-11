"""Disposable real-bundle removal drills, opt-in on a native macOS runner.

The supplied app is only ever copied, never removed or modified. The helper runs
against copies and synthetic data under TemporaryDirectory, not the real home.
"""
import json
import os
import shutil
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]
APP = os.environ.get('HASKAP_PACKAGED_APP')


@unittest.skipUnless(sys.platform == 'darwin' and APP,
                     'Requires macOS and HASKAP_PACKAGED_APP')
class PackagedMacRemovalTests(unittest.TestCase):
    def test_real_bundle_app_only_and_all_preserve_unrelated_files(self):
        source = Path(APP).resolve()
        self.assertTrue((source / 'Contents/Info.plist').is_file())
        for mode in ('app', 'all'):
            with self.subTest(mode=mode), tempfile.TemporaryDirectory(prefix='haskap-mac-removal-') as folder:
                home = Path(folder).resolve()
                app = home / 'Applications/Haskap.app'
                shutil.copytree(source, app, symlinks=True)
                data = home / 'Library/Application Support/Haskap/conversations'
                data.mkdir(parents=True)
                (data / 'synthetic.txt').write_text('synthetic data only', encoding='utf-8')
                unrelated = home / 'Documents/keep.txt'
                unrelated.parent.mkdir()
                unrelated.write_text('unrelated sentinel', encoding='utf-8')
                receipt = home / 'haskap-removal-receipt.txt'
                spec = home / 'request.json'
                spec.write_text(json.dumps({
                    'mode': mode, 'app': str(app), 'home': str(home),
                    'include_vm': False, 'extra_paths_app': [],
                    'receipt': str(receipt),
                }), encoding='utf-8')
                command = [sys.executable, '-I', str(ROOT / 'desktop/uninstall.py'),
                           '--from-app', str(spec)]
                preflight = subprocess.run(command + ['--check-only'],
                                           capture_output=True, text=True, timeout=60, check=False)
                self.assertEqual(preflight.returncode, 0, preflight.stdout + preflight.stderr)
                self.assertTrue(app.exists(), 'Preflight must not mutate the app')
                removed = subprocess.run(command, capture_output=True, text=True, timeout=180, check=False)
                self.assertEqual(removed.returncode, 0, removed.stdout + removed.stderr)
                self.assertFalse(app.exists())
                self.assertEqual(data.exists(), mode == 'app')
                self.assertEqual(unrelated.read_text(encoding='utf-8'), 'unrelated sentinel')
                self.assertIn(' - completed', receipt.read_text(encoding='utf-8'))
                self.assertTrue(source.exists(), 'The supplied package must survive')


if __name__ == '__main__':
    unittest.main()