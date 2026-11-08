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
