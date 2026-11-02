"""Dependency-free packaging checks; no macOS VM or installer is started."""
import importlib.util
import subprocess
import tempfile
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]
spec = importlib.util.spec_from_file_location('haskap_macos_builder', ROOT / 'scripts/build_macos_app.py')
builder = importlib.util.module_from_spec(spec)
spec.loader.exec_module(builder)


class SourceSafetyTests(unittest.TestCase):
    def repository(self, root, names):
        subprocess.run(['git', 'init', '-q', str(root)], check=True)
        for name in names:
            target = root / name
            target.parent.mkdir(parents=True, exist_ok=True)
            target.write_text('fixture')

    def test_generated_and_private_trees_are_excluded(self):
        with tempfile.TemporaryDirectory() as temporary:
            root = Path(temporary)
            self.repository(root, ['harness/ui/index.html', '.env.example', 'node_modules/cache.js',
                                   'haskap-data/private.json', '__pycache__/cache.pyc',
                                   'dev/tools/ui_preview.py', 'tests/core/test_example.py',
                                   'scripts/run_tests.py', 'scripts/test_timings_seed.json'])
            self.assertEqual(set(builder.source_files(root)), {Path('.env.example'), Path('harness/ui/index.html'),
                Path('tests/core/test_example.py'), Path('scripts/run_tests.py'), Path('scripts/test_timings_seed.json')})

    def test_credentials_are_refused(self):
        with tempfile.TemporaryDirectory() as temporary:
            root = Path(temporary)
            self.repository(root, ['api.key'])
            with self.assertRaisesRegex(ValueError, 'credential'):
                builder.source_files(root)

    def test_symlinks_are_refused(self):
        with tempfile.TemporaryDirectory() as temporary:
            root = Path(temporary)
            self.repository(root, ['real.py'])
            (root / 'alias.py').symlink_to('real.py')
            with self.assertRaisesRegex(ValueError, 'symlink'):
                builder.source_files(root)

    def test_snapshot_preserves_canonical_server_and_adds_runtime(self):
        with tempfile.TemporaryDirectory() as temporary:
            destination = Path(temporary) / 'source'
            builder.stage_source(destination)
            self.assertEqual((ROOT / 'harness/ui/server.py').read_bytes(), (destination / 'harness/ui/server.py').read_bytes())
            self.assertEqual((ROOT / 'harness/ui/index.html').read_bytes(), (destination / 'harness/ui/index.html').read_bytes())
            self.assertTrue((destination / 'setup-macos.sh').is_file())
            self.assertTrue((destination / 'desktop/lima.yaml').is_file())
            self.assertFalse((destination / '.git').exists())
            self.assertFalse((destination / 'dev').exists())
            self.assertTrue((destination / 'tests').is_dir())
            self.assertTrue((destination / 'scripts/run_tests.py').is_file())
            entry = (destination / 'desktop/entrypoint.py').read_text()
            self.assertIn('HASKAP_DESKTOP_CONTAINER', entry)
            self.assertIn('original_server', entry)
            self.assertNotIn('"--desktop-container"', entry)


if __name__ == '__main__':
    unittest.main()

class ImageRevisionTests(unittest.TestCase):
    def load_runtime(self):
        spec = importlib.util.spec_from_file_location('haskap_mac_runtime_test', ROOT / 'desktop/macos/runtime/scripts/desktop.py')
        runtime = importlib.util.module_from_spec(spec)
        spec.loader.exec_module(runtime)
        return runtime

    def test_stale_image_is_refused_without_stopping_or_building(self):
        from types import SimpleNamespace
        from unittest.mock import patch
        runtime = self.load_runtime()
        calls = []
        backend = SimpleNamespace(image_exists=lambda: True,
            execute=lambda arguments, **kwargs: (calls.append(arguments) or SimpleNamespace(returncode=0, stdout='old-source')))
        with tempfile.TemporaryDirectory() as temporary:
            root = Path(temporary); (root / 'desktop').mkdir()
            (root / 'desktop/package-revision.txt').write_text('new-source\n')
            with patch.object(runtime, 'ROOT', root), self.assertRaisesRegex(runtime.DesktopError, 'Finish any active runs'):
                runtime.verify_packaged_image(backend)
        self.assertEqual(len(calls), 1)
        self.assertEqual(calls[0][:2], ['image', 'inspect'])

    def test_matching_image_is_reused(self):
        from types import SimpleNamespace
        from unittest.mock import patch
        runtime = self.load_runtime()
        backend = SimpleNamespace(image_exists=lambda: True,
            execute=lambda arguments, **kwargs: SimpleNamespace(returncode=0, stdout='same-source\n'))
        with tempfile.TemporaryDirectory() as temporary:
            root = Path(temporary); (root / 'desktop').mkdir()
            (root / 'desktop/package-revision.txt').write_text('same-source\n')
            with patch.object(runtime, 'ROOT', root):
                runtime.verify_packaged_image(backend)
