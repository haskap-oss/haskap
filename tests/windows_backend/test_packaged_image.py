"""The packaged image is refused when it was built from older source; never silently."""
import importlib.util
import tempfile
import unittest
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import patch

ROOT = Path(__file__).resolve().parents[2]
BACKEND = ROOT / 'desktop/windows/backend'


def load_runtime():
    spec = importlib.util.spec_from_file_location('haskap_backend_revision_test', BACKEND / 'desktop.py')
    runtime = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(runtime)
    return runtime


class ImageRevisionTests(unittest.TestCase):
    def test_backend_installs_build_tools_used_by_pinned_writing_builds(self):
        dockerfile = (BACKEND / 'Dockerfile').read_text()
        packages = dockerfile.split('apt-get install -y --no-install-recommends', 1)[1].split('&&', 1)[0]
        self.assertIn('patch', packages.replace('\\', ' ').split())
        self.assertIn('cmake', packages.replace('\\', ' ').split())
        self.assertIn('ghostscript', packages.replace('\\', ' ').split())
        writing = (ROOT / 'harness/writing/install.py').read_text()
        self.assertIn('"patch"', writing)

    def test_stop_commands_have_a_deadline_and_never_delete_the_data_volume(self):
        runtime = load_runtime()
        calls = []
        backend = SimpleNamespace(check_daemon=dict,
            inspect_container=lambda: {'State': {'Running': True}},
            execute=lambda args, **kwargs: calls.append((args, kwargs)))
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            (root / 'pyproject.toml').write_text('')
            (root / 'harness').mkdir()
            with patch.object(runtime, 'ROOT', root), patch.object(runtime, 'DockerBackend', return_value=backend), patch.object(runtime, '_running', return_value=True):
                self.assertEqual(runtime.main(['stop']), 0)
        self.assertEqual([call[0] for call in calls],
                         [['stop', '--time', '30', runtime.CONTAINER], ['rm', runtime.CONTAINER]])
        self.assertTrue(all(call[1]['timeout'] == 60 for call in calls))

    def test_stale_image_is_refused_without_stopping_or_building(self):
        runtime = load_runtime()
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
        runtime = load_runtime()
        backend = SimpleNamespace(image_exists=lambda: True,
            execute=lambda arguments, **kwargs: SimpleNamespace(returncode=0, stdout='same-source\n'))
        with tempfile.TemporaryDirectory() as temporary:
            root = Path(temporary); (root / 'desktop').mkdir()
            (root / 'desktop/package-revision.txt').write_text('same-source\n')
            with patch.object(runtime, 'ROOT', root):
                runtime.verify_packaged_image(backend)


if __name__ == '__main__':
    unittest.main()
