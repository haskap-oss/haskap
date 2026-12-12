"""Uninstall execution authorization, using a disposable installation and registry fixture."""
import importlib.util
import shutil
import sys
import tempfile
import unittest
from pathlib import Path
from types import SimpleNamespace

WINDOWS = Path(__file__).resolve().parents[2] / 'desktop/windows'


def load(name):
    spec = importlib.util.spec_from_file_location(name, WINDOWS / (name + '.py'))
    module = importlib.util.module_from_spec(spec)
    sys.modules[name] = module
    spec.loader.exec_module(module)
    return module


inventory = load('install_inventory')
identity = load('uninstall_identity')


class AuthorizationTests(unittest.TestCase):
    def setUp(self):
        temporary = tempfile.TemporaryDirectory()
        self.addCleanup(temporary.cleanup)
        self.root = Path(temporary.name).resolve() / 'Haskap'
        (self.root / 'resources').mkdir(parents=True)
        (self.root / 'Haskap.exe').write_bytes(b'MZ fixture')
        (self.root / 'resources/app.asar').write_bytes(b'fixture archive')
        inventory.write_inventory(self.root)
        (self.root / inventory.UNINSTALLER).write_bytes(b'MZ fixed uninstaller')
        command = '"' + str(self.root / inventory.UNINSTALLER) + '" /currentuser'
        self.values = {'DisplayName': 'Haskap 0.7.0-alpha.1', 'DisplayVersion': '0.7.0-alpha.1',
                       'Publisher': 'Haskap contributors', 'DisplayIcon': str(self.root / 'Haskap.exe') + ',0',
                       'UninstallString': command, 'QuietUninstallString': command + ' /S'}

    def authorize(self):
        return identity.authorize(self.root, query=lambda: self.values.copy())

    def test_fixed_identity_and_inventory_authorize_a_snapshot(self):
        snapshot = self.authorize()
        identity.recheck(self.root, snapshot, query=lambda: self.values.copy())
        self.assertEqual(snapshot['registry'], self.values)

    def test_malformed_and_different_registry_values_refuse(self):
        for field in identity.FIELDS:
            original = self.values[field]
            for replacement in (None, '', original + ' /unexpected', '\n' + original):
                with self.subTest(field=field, replacement=replacement):
                    self.values[field] = replacement
                    with self.assertRaises(inventory.InventoryError):
                        self.authorize()
            self.values[field] = original

    def test_missing_registry_identity_refuses(self):
        with self.assertRaises(inventory.InventoryError):
            identity.authorize(self.root, query=dict)

    def test_uninstaller_replacement_is_detected_even_with_matching_payload(self):
        snapshot = self.authorize()
        (self.root / inventory.UNINSTALLER).write_bytes(b'MZ replacement')
        with self.assertRaisesRegex(inventory.InventoryError, 'changed after confirmation'):
            identity.recheck(self.root, snapshot, query=lambda: self.values.copy())

    def test_registry_change_after_confirmation_is_detected(self):
        snapshot = self.authorize()
        self.values['DisplayVersion'] = '0.3.0'
        self.values['DisplayName'] = 'Haskap 0.3.0'
        with self.assertRaisesRegex(inventory.InventoryError, 'changed after confirmation'):
            identity.recheck(self.root, snapshot, query=lambda: self.values.copy())

    def test_unrelated_file_and_missing_uninstaller_refuse(self):
        extra = self.root / 'personal.txt'
        extra.write_text('keep', encoding="utf-8")
        with self.assertRaises(inventory.InventoryError):
            self.authorize()

        self.assertEqual(extra.read_text(encoding="utf-8"), 'keep')
        extra.unlink()
        (self.root / inventory.UNINSTALLER).unlink()
        with self.assertRaises(inventory.InventoryError):
            self.authorize()

    def test_execution_failure_preserves_payload_and_does_not_claim_success(self):
        calls = []
        def fail(argv, **kwargs):
            calls.append((argv, kwargs))
            return SimpleNamespace(returncode=7)
        with self.assertRaisesRegex(inventory.InventoryError, 'uninstall failed'):
            identity.execute(self.root, self.authorize(), query=lambda: self.values.copy(), run=fail)
        self.assertEqual(calls[0][0], [str(self.root / inventory.UNINSTALLER), '/currentuser', '/S'])
        self.assertEqual(calls[0][1]['cwd'], self.root.parent)
        self.assertTrue((self.root / 'Haskap.exe').exists())

    def test_replacement_before_execution_runs_no_command(self):
        snapshot = self.authorize()
        (self.root / inventory.UNINSTALLER).write_bytes(b'MZ replacement')
        def must_not_run(*args, **kwargs):
            self.fail('An unauthorized executable was launched')
        with self.assertRaises(inventory.InventoryError):
            identity.execute(self.root, snapshot, query=lambda: self.values.copy(), run=must_not_run)

    def test_success_exit_without_removal_is_not_success(self):
        clock = iter((0, 2))
        with self.assertRaisesRegex(inventory.InventoryError, 'did not finish'):
            identity.execute(self.root, self.authorize(), query=lambda: self.values.copy(),
                             run=lambda *a, **kw: SimpleNamespace(returncode=0),
                             monotonic=lambda: next(clock), timeout=1)

    def test_success_requires_both_payload_and_registration_absence(self):
        snapshot = self.authorize()
        def remove(*args, **kwargs):
            shutil.rmtree(self.root)
            return SimpleNamespace(returncode=0)
        identity.execute(self.root, snapshot, query=lambda: self.values.copy(),
                         run=remove, absent=lambda: True)
        self.assertFalse(self.root.exists())

    def test_leftover_registration_is_not_reported_as_success(self):
        snapshot = self.authorize()
        clock = iter((0, 2))
        def remove(*args, **kwargs):
            shutil.rmtree(self.root)
            return SimpleNamespace(returncode=0)
        with self.assertRaisesRegex(inventory.InventoryError, 'registration remains'):
            identity.execute(self.root, snapshot, query=lambda: self.values.copy(),
                             run=remove, absent=lambda: False,
                             monotonic=lambda: next(clock), timeout=1)

    def test_delayed_registration_cleanup_is_awaited_after_payload_removal(self):
        snapshot = self.authorize()
        registration = iter((False, False, True))
        sleeps = []
        def remove(*args, **kwargs):
            shutil.rmtree(self.root)
            return SimpleNamespace(returncode=0)
        identity.execute(self.root, snapshot, query=lambda: self.values.copy(),
                         run=remove, absent=lambda: next(registration),
                         sleep=sleeps.append, monotonic=lambda: 0, timeout=1)
        self.assertEqual(sleeps, [0.2, 0.2])


if __name__ == '__main__':
    unittest.main()