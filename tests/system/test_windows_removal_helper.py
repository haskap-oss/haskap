"""Bundled Windows coordinator: native uninstall must finish before data removal."""
import importlib.util
import json
import shutil
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

ROOT = Path(__file__).resolve().parents[2]


class WindowsRemovalHelperTests(unittest.TestCase):
    def setUp(self):
        folder = tempfile.TemporaryDirectory()
        self.addCleanup(folder.cleanup)
        self.home = Path(folder.name).resolve()
        helper = self.home / 'helper'
        helper.mkdir()
        for name in ('removal_helper.py', 'install_inventory.py', 'uninstall_identity.py'):
            shutil.copyfile(ROOT / 'desktop/windows' / name, helper / name)
        shutil.copyfile(ROOT / 'desktop/uninstall.py', helper / 'removal_safety.py')
        spec = importlib.util.spec_from_file_location('haskap_windows_helper_test', helper / 'removal_helper.py')
        self.module = importlib.util.module_from_spec(spec)
        spec.loader.exec_module(self.module)
        self.spec_path = self.home / 'request.json'
        self.receipt = self.home / 'receipt.txt'
        self.app = self.home / 'Programs/Haskap'
        self.app.mkdir(parents=True)
        self.data = self.home / 'AppData/Roaming/Haskap'
        self.data.mkdir(parents=True)
        (self.data / 'conversations.txt').write_text('keep unless all mode', encoding='utf-8')
        self.spec = {'mode': 'app', 'app': str(self.app), 'home': str(self.home),
                     'receipt': str(self.receipt), 'include_vm': False,
                     'extra_paths_app': [], 'wait_pid': 1234}
        self.snapshot = {'files': {'Haskap.exe': (1, 2, 3, 4)}, 'registry': {'fixed': 'identity'}}
        self.events = []
        self.home_patch = patch.object(Path, 'home', return_value=self.home)
        self.home_patch.start()
        self.addCleanup(self.home_patch.stop)
        self.env_patch = patch.dict('os.environ', {'APPDATA': str(self.home / 'AppData/Roaming'),
                                                  'LOCALAPPDATA': str(self.home / 'AppData/Local')})
        self.env_patch.start()
        self.addCleanup(self.env_patch.stop)

    def preflight(self, mode='app'):
        self.spec['mode'] = mode
        self.spec_path.write_text(json.dumps(self.spec), encoding='utf-8')
        with patch.object(self.module.identity, 'authorize', return_value=self.snapshot):
            self.module.process_request(self.spec_path, check_only=True)

    def execute(self, *, fail=False, changed=False):
        def uninstall(*args, **kwargs):
            self.events.append('uninstall')
            self.assertTrue(self.data.exists(), 'Data must survive until native completion')
            if fail:
                raise self.module.inventory.InventoryError('Native uninstall failed')
            shutil.rmtree(self.app)
        def remove(plan):
            self.events.append('data')
            self.assertFalse(self.app.exists(), 'Never remove data before native completion')
            original_remove(plan)
        original_remove = self.module.safety._remove_paths
        snapshot = {'changed': True} if changed else self.snapshot
        with patch.object(self.module.identity, 'authorize', return_value=snapshot), \
             patch.object(self.module.identity, 'recheck'), \
             patch.object(self.module.identity, 'execute', side_effect=uninstall), \
             patch.object(self.module.safety, 'wait_for_exit', side_effect=lambda pid: self.events.append('wait')), \
             patch.object(self.module.safety, 'assert_no_haskap_windows', side_effect=lambda: self.events.append('stopped')), \
             patch.object(self.module.safety, '_remove_paths', side_effect=remove):
            self.module.process_request(self.spec_path)

    def test_preflight_pins_snapshot_without_receipt_or_mutation(self):
        self.preflight()
        self.assertTrue(self.app.exists())
        self.assertTrue(self.data.exists())
        self.assertFalse(self.receipt.exists())
        snapshot = json.loads((self.home / 'authorization.json').read_text(encoding='utf-8'))
        self.assertEqual(snapshot['installation']['files']['Haskap.exe'], [1, 2, 3, 4])

    def test_app_only_preserves_data_and_records_completion(self):
        self.preflight()
        self.execute()
        self.assertTrue(self.data.exists())
        self.assertEqual(self.events, ['wait', 'stopped', 'uninstall', 'data'])
        self.assertIn(' - completed', self.receipt.read_text(encoding='utf-8'))

    def test_all_removes_only_known_data_after_native_completion(self):
        sibling = self.data.parent / 'Unrelated'
        sibling.mkdir()
        self.preflight('all')
        self.execute()
        self.assertFalse(self.data.exists())
        self.assertTrue(sibling.exists())
        self.assertIn(' - completed', self.receipt.read_text(encoding='utf-8'))

    def test_native_failure_preserves_all_data_and_records_failure(self):
        self.preflight('all')
        with self.assertRaises(self.module.inventory.InventoryError):
            self.execute(fail=True)
        self.assertTrue(self.app.exists())
        self.assertTrue(self.data.exists())
        self.assertNotIn('data', self.events)
        self.assertIn('stopped; removal may be incomplete', self.receipt.read_text(encoding='utf-8'))

    def test_changed_installation_runs_nothing_and_records_failure(self):
        self.preflight('all')
        with self.assertRaisesRegex(self.module.safety.UninstallError, 'changed after confirmation'):
            self.execute(changed=True)
        self.assertEqual(self.events, [])
        self.assertTrue(self.data.exists())
        self.assertNotIn(' - completed', self.receipt.read_text(encoding='utf-8'))

    def test_new_data_created_after_confirmation_is_not_selected(self):
        self.preflight('all')
        new_data = self.home / 'AppData/Roaming/haskap-desktop'
        new_data.mkdir()
        with self.assertRaisesRegex(self.module.safety.UninstallError, 'changed after confirmation'):
            self.execute()
        self.assertEqual(self.events, [])
        self.assertTrue(new_data.exists())

    def test_extra_paths_vm_and_wrong_home_are_refused(self):
        for values in ({'extra_paths_app': [str(self.data)]}, {'include_vm': True},
                       {'home': str(self.home / 'other')}, {'app': None}):
            with self.subTest(values=values), self.assertRaises(self.module.safety.UninstallError):
                self.module.plan_request({**self.spec, **values})

    def test_data_symlink_and_overlap_are_refused(self):
        shutil.rmtree(self.data)
        try:
            self.data.symlink_to(self.app, target_is_directory=True)
        except OSError:
            self.skipTest('Directory symlinks require permission')
        with self.assertRaises(self.module.safety.UninstallError):
            self.module.plan_request({**self.spec, 'mode': 'all'})


if __name__ == '__main__':
    unittest.main()