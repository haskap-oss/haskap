# tests/desktop_tools/test_developer_package.py
# Purpose: Check optional developer packaging without starting a backend or contacting a provider.
# Used by: unittest and the isolated source test suite.
"""Dependency-free developer overlay packaging regression checks."""
import hashlib
import importlib.util
import json
import subprocess
import tempfile
import unittest
import zipfile
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]
spec = importlib.util.spec_from_file_location('developer_package_builder', ROOT / 'dev/build_package.py')
builder = importlib.util.module_from_spec(spec)
spec.loader.exec_module(builder)


class DeveloperPackageTests(unittest.TestCase):
    def fixture(self, root):
        subprocess.run(['git', 'init', '-q', str(root)], check=True)
        subprocess.run(['git', '-C', str(root), '-c', 'user.name=Fixture', '-c', 'user.email=fixture@example.invalid',
                        'commit', '-q', '--allow-empty', '-m', 'Fixture'], check=True)
        (root / 'pyproject.toml').write_text('[project]\nversion="1.2.3"\n', encoding="utf-8")
        (root / 'dev/tools').mkdir(parents=True)
        # Bytes, so Windows writes no CRLF: the archive holds the file as it is.
        (root / 'dev/tools/preview.py').write_bytes(b'print("fixture")\n')
        (root / 'tests').mkdir()
        (root / 'tests/test_core.py').write_text('fixture', encoding="utf-8")

    def test_archive_is_deterministic_optional_overlay_with_checksum(self):
        with tempfile.TemporaryDirectory() as temporary:
            root = Path(temporary) / 'source'; root.mkdir(); self.fixture(root)
            first = builder.build(Path(temporary) / 'first', root)
            second = builder.build(Path(temporary) / 'second', root)
            self.assertEqual(first.read_bytes(), second.read_bytes())
            with zipfile.ZipFile(first) as package:
                self.assertEqual(package.namelist(), ['dev/tools/preview.py'])
                self.assertEqual(package.read('dev/tools/preview.py'), b'print("fixture")\n')
            checksum = first.with_suffix('.zip.sha256').read_text(encoding="utf-8").split()[0]
            self.assertEqual(checksum, hashlib.sha256(first.read_bytes()).hexdigest())
            manifest = json.loads(first.with_suffix('.manifest.json').read_text(encoding="utf-8"))
            self.assertEqual(manifest['version'], '1.2.3')
            self.assertEqual(manifest['files'][0]['path'], 'dev/tools/preview.py')

    def test_credentials_and_symlinks_are_refused(self):
        with tempfile.TemporaryDirectory() as temporary:
            root = Path(temporary); self.fixture(root)
            secret = root / 'dev/private.key'; secret.write_text('not a real credential', encoding="utf-8")
            with self.assertRaisesRegex(ValueError, 'credential'):
                builder.files(root)
            secret.unlink()
            (root / 'dev/alias.py').symlink_to('tools/preview.py')
            with self.assertRaisesRegex(ValueError, 'symlink'):
                builder.files(root)


if __name__ == '__main__':
    unittest.main()
