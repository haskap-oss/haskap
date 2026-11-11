"""Windows Git settings must not create CRLF shell scripts in Linux containers."""
import importlib.util
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

SOURCE = Path(__file__).resolve().parents[2] / 'desktop/electron/stage_runtime.py'
spec = importlib.util.spec_from_file_location('haskap_stage_newlines', SOURCE)
stage = importlib.util.module_from_spec(spec)
spec.loader.exec_module(stage)


class SourceNewlineTests(unittest.TestCase):
    def test_windows_source_is_staged_as_lf_but_binary_is_unchanged(self):
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory) / 'source'
            root.mkdir()
            (root / 'setup.sh').write_bytes(b'#!/bin/bash\r\nset -euo pipefail\r\n')
            binary = b'\x89PNG\r\n\x1a\n'
            (root / 'icon.png').write_bytes(binary)
            for source, _ in stage.BACKEND_STAGING:
                path = root / source
                path.parent.mkdir(parents=True, exist_ok=True)
                path.write_bytes(b'# source\r\n')
            output = Path(directory) / 'output'
            with patch.object(stage, 'source_files', return_value=[Path('setup.sh'), Path('icon.png')]):
                stage.stage_source(output, root)
            self.assertEqual((output / 'setup.sh').read_bytes(), b'#!/bin/bash\nset -euo pipefail\n')
            self.assertEqual((output / 'icon.png').read_bytes(), binary)
            for _, target in stage.BACKEND_STAGING:
                self.assertNotIn(b'\r\n', (output / target).read_bytes())
            self.assertNotIn(b'\r\n', (output / 'desktop/package-revision.txt').read_bytes())


if __name__ == '__main__':
    unittest.main()