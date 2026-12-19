"""Disposable payload fixtures only: no real installation is removed or run."""
from __future__ import annotations

import importlib.util
import json
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path

SOURCE = Path(__file__).resolve().parents[2] / 'desktop/windows/install_inventory.py'
SPEC = importlib.util.spec_from_file_location('windows_install_inventory', SOURCE)
inventory = importlib.util.module_from_spec(SPEC)
SPEC.loader.exec_module(inventory)


class WindowsInventoryTests(unittest.TestCase):
    def setUp(self):
        temporary = tempfile.TemporaryDirectory()
        self.addCleanup(temporary.cleanup)
        self.root = Path(temporary.name).resolve() / 'Haskap'
        (self.root / 'resources').mkdir(parents=True)
        (self.root / 'Haskap.exe').write_bytes(b'MZ-app')
        (self.root / 'resources/app.asar').write_bytes(b'archive')
        inventory.write_inventory(self.root)
        self.uninstaller = self.root / inventory.UNINSTALLER
        self.uninstaller.write_bytes(b'MZ-uninstaller')

    def test_valid_payload_returns_file_identities(self):
        identities = inventory.verify_inventory(self.root)
        self.assertEqual(set(identities), {'Haskap.exe', 'resources/app.asar',
                                         inventory.MANIFEST, inventory.UNINSTALLER})

    def test_unrelated_file_is_preserved_and_refused(self):
        sentinel = self.root / 'personal.txt'
        sentinel.write_text('keep me', encoding="utf-8")
        with self.assertRaisesRegex(inventory.InventoryError, 'unrelated'):
            inventory.verify_inventory(self.root)
        self.assertEqual(sentinel.read_text(encoding="utf-8"), 'keep me')

    def test_modified_or_missing_app_is_refused(self):
        (self.root / 'Haskap.exe').write_bytes(b'MZ-modified')
        with self.assertRaisesRegex(inventory.InventoryError, 'changed'):
            inventory.verify_inventory(self.root)
        (self.root / 'Haskap.exe').unlink()
        with self.assertRaisesRegex(inventory.InventoryError, 'missing'):
            inventory.verify_inventory(self.root)

    def test_missing_or_invalid_uninstaller_is_refused(self):
        self.uninstaller.write_bytes(b'not an executable')
        with self.assertRaisesRegex(inventory.InventoryError, 'executable'):
            inventory.verify_inventory(self.root)
        self.uninstaller.unlink()
        with self.assertRaises(inventory.InventoryError):
            inventory.verify_inventory(self.root)

    def test_symlink_directory_never_traverses_unrelated_data(self):
        outside = self.root.parent / 'personal'
        outside.mkdir()
        sentinel = outside / 'keep.txt'
        sentinel.write_text('keep', encoding="utf-8")
        (self.root / 'linked').symlink_to(outside, target_is_directory=True)
        with self.assertRaisesRegex(inventory.InventoryError, 'Links'):
            inventory.verify_inventory(self.root)
        self.assertEqual(sentinel.read_text(encoding="utf-8"), 'keep')

    def test_linked_parent_is_refused(self):
        alias = self.root.parent / 'alias'
        alias.symlink_to(self.root, target_is_directory=True)
        with self.assertRaisesRegex(inventory.InventoryError, 'Links'):
            inventory.verify_inventory(alias)

    def test_malformed_manifest_and_identity_are_refused(self):
        path = self.root / inventory.MANIFEST
        original = json.loads(path.read_text(encoding="utf-8"))
        malformed = [[], {}, {**original, 'app_id': 'unrelated.app'},
                     {**original, 'schema': True},
                     {**original, 'files': {'../personal': 'a' * 64}},
                     {**original, 'files': {'C:/personal': 'a' * 64}},
                     {**original, 'files': {inventory.UNINSTALLER: 'a' * 64}}]
        for document in malformed:
            with self.subTest(document=document):
                path.write_text(json.dumps(document), encoding="utf-8")
                with self.assertRaises(inventory.InventoryError):
                    inventory.verify_inventory(self.root)

    def test_inventory_is_not_overwritten(self):
        with self.assertRaisesRegex(inventory.InventoryError, 'fresh'):
            inventory.write_inventory(self.root)

    def test_refresh_records_final_signed_bytes(self):
        self.uninstaller.unlink()
        (self.root / 'Haskap.exe').write_bytes(b'MZ-signed')
        inventory.write_inventory(self.root, refresh=True)
        self.uninstaller.write_bytes(b'MZ-uninstaller')
        inventory.verify_inventory(self.root)

    def test_unrelated_empty_directory_is_refused(self):
        (self.root / 'personal-empty-folder').mkdir()
        with self.assertRaisesRegex(inventory.InventoryError, 'empty directory'):
            inventory.verify_inventory(self.root)

    @unittest.skipUnless(sys.platform == 'win32', 'NTFS junction requires Windows')
    def test_real_windows_junction_is_refused(self):
        outside = self.root.parent / 'personal'
        outside.mkdir()
        sentinel = outside / 'keep.txt'
        sentinel.write_text('keep', encoding="utf-8")
        junction = self.root / 'junction'
        subprocess.run(['cmd.exe', '/d', '/c', 'mklink', '/J', str(junction), str(outside)],
                       check=True, capture_output=True, timeout=10)
        try:
            with self.assertRaisesRegex(inventory.InventoryError, 'reparse'):
                inventory.verify_inventory(self.root)
            self.assertEqual(sentinel.read_text(encoding="utf-8"), 'keep')
        finally:
            junction.rmdir()


if __name__ == '__main__':
    unittest.main()