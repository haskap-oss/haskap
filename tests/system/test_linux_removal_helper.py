"""Package removal coordinator preserves local data on cancellation or change."""
import importlib.util
import json
import shutil
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

ROOT = Path(__file__).resolve().parents[2]


class LinuxRemovalHelperTests(unittest.TestCase):
    def setUp(self):
        temporary = tempfile.TemporaryDirectory()
        self.addCleanup(temporary.cleanup)
        self.home = Path(temporary.name).resolve()
        helper = self.home / 'helper'
        helper.mkdir()
        for name in ('removal_helper.py', 'package_removal.py'):
            shutil.copyfile(ROOT / 'desktop/linux' / name, helper / name)
        shutil.copyfile(ROOT / 'desktop/uninstall.py', helper / 'removal_safety.py')
        spec = importlib.util.spec_from_file_location('haskap_linux_helper_test', helper / 'removal_helper.py')
        self.module = importlib.util.module_from_spec(spec)
        spec.loader.exec_module(self.module)
        self.app = self.home / 'opt/Haskap/haskap-desktop'
        self.app.parent.mkdir(parents=True)
        self.app.write_text('fixture', encoding='utf-8')
        self.data = self.home / '.local/share/haskap'
        self.data.mkdir(parents=True)
        (self.data / 'synthetic.txt').write_text('synthetic', encoding='utf-8')
        self.receipt = self.home / 'receipt.txt'
        self.spec_path = self.home / 'request.json'
        self.spec = {'mode': 'app', 'app': str(self.app), 'home': str(self.home),
                     'receipt': str(self.receipt), 'include_vm': False, 'extra_paths_app': []}
        home_patch = patch.object(Path, 'home', return_value=self.home)
        home_patch.start()
        self.addCleanup(home_patch.stop)
        self.snapshot = {'package': 'fixed Haskap package', 'sha256': 'fixed'}

    def preflight(self, mode):
        self.spec['mode'] = mode
        self.spec_path.write_text(json.dumps(self.spec), encoding='utf-8')
        with patch.object(self.module.package, 'authorize', return_value=self.snapshot):
            self.module.process_request(self.spec_path, check_only=True)
        self.assertTrue(self.app.exists())
        self.assertFalse(self.receipt.exists())

    def execute(self, *, cancel=False):
        def remove(*args):
            self.assertTrue(self.data.exists())
            if cancel:
                raise self.module.package.PackageRemovalError('cancelled')
            self.app.unlink()
        with patch.object(self.module.package, 'authorize', return_value=self.snapshot), \
             patch.object(self.module.package, 'execute', side_effect=remove), \
             patch.object(self.module.safety, 'assert_stopped'):
            self.module.process_request(self.spec_path)

    def test_app_only_keeps_data_and_records_completion(self):
        self.preflight('app')
        self.execute()
        self.assertFalse(self.app.exists())
        self.assertTrue(self.data.exists())
        self.assertIn(' - completed', self.receipt.read_text(encoding='utf-8'))

    def test_all_preserves_unrelated_sentinel(self):
        sentinel = self.data.parent / 'unrelated.txt'
        sentinel.write_text('keep', encoding='utf-8')
        self.preflight('all')
        self.execute()
        self.assertFalse(self.data.exists())
        self.assertEqual(sentinel.read_text(encoding='utf-8'), 'keep')

    def test_cancelled_native_prompt_preserves_all_data_and_failure_receipt(self):
        self.preflight('all')
        with self.assertRaises(self.module.package.PackageRemovalError):
            self.execute(cancel=True)
        self.assertTrue(self.app.exists())
        self.assertTrue(self.data.exists())
        self.assertIn('stopped; removal may be incomplete', self.receipt.read_text(encoding='utf-8'))

    def test_extra_path_cannot_select_unrelated_directory(self):
        with self.assertRaises(self.module.safety.UninstallError):
            self.module.plan_request({**self.spec, 'extra_paths_app': [str(self.data)]})

    def test_new_data_after_preflight_refuses_without_package_execution(self):
        self.preflight('all')
        new_data = self.home / '.cache/haskap'
        new_data.mkdir(parents=True)
        with patch.object(self.module.package, 'execute') as execution, \
             self.assertRaisesRegex(self.module.safety.UninstallError, 'changed after confirmation'):
            self.execute()
        execution.assert_not_called()
        self.assertTrue(new_data.exists())


if __name__ == '__main__':
    unittest.main()