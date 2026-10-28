"""Uninstaller contract checks against temporary files and fake process/VM state only."""
from __future__ import annotations

import importlib.util
import json
import plistlib
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path
from unittest.mock import Mock

SOURCE = Path(__file__).resolve().parents[2] / 'desktop/uninstall.py'
spec = importlib.util.spec_from_file_location('haskap_uninstall', SOURCE)
u = importlib.util.module_from_spec(spec)
sys.modules[spec.name] = u
spec.loader.exec_module(u)


class UninstallTests(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.addCleanup(self.temp.cleanup)
        self.home = Path(self.temp.name).resolve()
        self.app = self.home / 'Applications/Haskap.app'
        info = self.app / 'Contents/Info.plist'
        info.parent.mkdir(parents=True)
        info.write_bytes(plistlib.dumps({'CFBundleIdentifier': u.APP_ID}))
        self.support = self.home / 'Library/Application Support/Haskap'
        self.vm = self.support / 'lima/haskap'
        self.vm.mkdir(parents=True)
        (self.vm / 'disk').write_text('saved work')
        self.data = self.support / 'workspace-preferences.json'
        self.data.write_text('{}')
        self.run = Mock(return_value=subprocess.CompletedProcess([], 0, '', ''))
        self.connect = Mock(side_effect=ConnectionRefusedError)

    def plan(self, mode='app', **kwargs):
        return u.make_plan(mode=mode, platform='darwin', home=self.home,
                           app=self.app, **kwargs)

    def execute(self, plan, *answers):
        replies = iter(answers)
        return u.execute(plan, ask=lambda _: next(replies), run=self.run,
                         connect=self.connect)

    def test_app_only_preserves_data_and_vm(self):
        plan = self.plan()
        self.assertEqual(plan.paths, [self.app])
        self.assertIsNone(plan.vm)
        self.assertTrue(self.execute(plan, 'y'))
        self.assertFalse(self.app.exists())
        self.assertTrue(self.data.exists())
        self.assertTrue(self.vm.exists())

    def test_all_requires_typed_confirmation_and_keeps_vm_by_default(self):
        plan = self.plan('all')
        self.assertIn(self.data, plan.paths)
        self.assertFalse(self.execute(plan, 'y', 'no'))
        self.assertTrue(self.app.exists())
        self.assertTrue(self.data.exists())
        self.assertTrue(self.execute(plan, 'y', 'DELETE HASKAP DATA'))
        self.assertFalse(self.app.exists())
        self.assertFalse(self.data.exists())
        self.assertTrue(self.vm.exists())

    def test_confirmation_defaults_to_cancel(self):
        self.assertFalse(self.execute(self.plan(), ''))
        self.assertTrue(self.app.exists())

    def test_replaced_path_after_plan_is_refused(self):
        plan = self.plan('all')
        self.data.rename(self.support / 'saved-preferences.json')
        self.data.write_text('replacement')
        with self.assertRaisesRegex(u.UninstallError, 'path changed'):
            self.execute(plan, 'y', 'DELETE HASKAP DATA')
        self.assertTrue(self.app.exists())
        self.assertEqual(self.data.read_text(), 'replacement')

    def test_wrong_bundle_identity_and_symlinks_are_refused(self):
        info = self.app / 'Contents/Info.plist'
        info.write_bytes(plistlib.dumps({'CFBundleIdentifier': 'someone.else'}))
        with self.assertRaisesRegex(u.UninstallError, 'not the Haskap'):
            self.plan()
        alias = self.home / 'alias.app'
        alias.symlink_to(self.app)
        with self.assertRaisesRegex(u.UninstallError, 'symlink'):
            u.make_plan(mode='app', platform='darwin', home=self.home, app=alias)

    def test_current_checkout_or_helper_cannot_be_removed(self):
        with self.assertRaisesRegex(u.UninstallError, 'current checkout'):
            u.safe_path(SOURCE.parent)
        with self.assertRaisesRegex(u.UninstallError, 'current checkout'):
            u.safe_path(Path.cwd())

    def test_app_process_prevents_any_removal(self):
        self.run.return_value.stdout = '42 /Applications/Haskap.app/Contents/MacOS/Haskap\n'
        with self.assertRaisesRegex(u.UninstallError, 'is running'):
            self.execute(self.plan(), 'y')
        self.assertTrue(self.app.exists())

    def test_cli_and_packaged_backend_prevent_purge_on_a_nondefault_port(self):
        local_data = self.home / '.local/share/haskap'
        local_data.mkdir(parents=True)
        saved = local_data / 'conversation.json'
        saved.write_text('keep my work')
        plan = u.make_plan(mode='all', platform='linux', home=self.home)
        commands = (
            'python -m harness.cli ui --port 9000',
            'python -m harness.cli setup run --port 9000',
            'python -m harness ui --port 9000',
            '/opt/haskap/.venv/bin/harness ui --port 9000',
            '/opt/haskap/.venv/bin/harness setup run --port 9000',
            'python /opt/haskap/harness/cli.py ui --port 9000',
            'python /opt/haskap/desktop/entrypoint.py run --port 9000',
            'bash /opt/haskap/setup.sh run --port 9000',
        )
        for command in commands:
            with self.subTest(command=command):
                self.run.return_value.stdout = '42 ' + command + '\n'
                self.connect.reset_mock()
                with self.assertRaisesRegex(u.UninstallError, 'is running'):
                    self.execute(plan, 'y', 'DELETE HASKAP DATA')
                # The process check must protect custom-port backends even though
                # the default-port probe would return ConnectionRefusedError.
                self.connect.assert_not_called()
                self.assertEqual(saved.read_text(), 'keep my work')

    def test_live_backend_port_prevents_any_removal(self):
        self.connect.side_effect = None
        self.connect.return_value = Mock()
        with self.assertRaisesRegex(u.UninstallError, '8765'):
            self.execute(self.plan(), 'y')
        self.assertTrue(self.app.exists())

    def test_process_check_failure_is_closed(self):
        self.run.side_effect = OSError('no ps')
        with self.assertRaisesRegex(u.UninstallError, 'Could not check'):
            self.execute(self.plan(), 'y')
        self.assertTrue(self.app.exists())

    def test_existing_unmarked_vm_is_never_removed(self):
        plan = self.plan('all', include_vm=True)
        with self.assertRaisesRegex(u.UninstallError, 'ownership marker'):
            self.execute(plan, 'y', 'DELETE HASKAP DATA', 'DELETE HASKAP VM')
        self.assertTrue(self.vm.exists())
        self.assertTrue(self.app.exists())
        self.assertFalse(any(call.args[0][:2] == ['limactl', 'delete']
                             for call in self.run.call_args_list))

    def test_marked_vm_still_needs_stopped_state_and_separate_confirmation(self):
        (self.vm / u.VM_MARKER).write_text(json.dumps({'app_id': u.APP_ID, 'instance': 'haskap'}))
        def fake_run(command, **kwargs):
            if command[:2] == ['limactl', 'list']:
                return subprocess.CompletedProcess(command, 0, json.dumps({
                    'name': 'haskap', 'dir': str(self.vm), 'status': 'Stopped'}), '')
            return subprocess.CompletedProcess(command, 0, '', '')
        self.run.side_effect = fake_run
        self.assertFalse(self.execute(self.plan('all', include_vm=True),
                                      'y', 'DELETE HASKAP DATA', 'no'))
        self.assertTrue(self.app.exists())
        self.assertFalse(any(call.args[0][:2] == ['limactl', 'delete']
                             for call in self.run.call_args_list))
        self.run.reset_mock()
        self.assertTrue(self.execute(self.plan('all', include_vm=True),
                                     'y', 'DELETE HASKAP DATA', 'DELETE HASKAP VM'))
        deletion = [call for call in self.run.call_args_list
                    if call.args[0][:2] == ['limactl', 'delete']]
        self.assertEqual(len(deletion), 1)
        self.assertEqual(deletion[0].kwargs['env']['LIMA_HOME'], str(self.vm.parent))

    def test_running_vm_is_retained(self):
        (self.vm / u.VM_MARKER).write_text(json.dumps({'app_id': u.APP_ID, 'instance': 'haskap'}))
        self.run.return_value.stdout = json.dumps({
            'name': 'haskap', 'dir': str(self.vm), 'status': 'Running'})
        with self.assertRaisesRegex(u.UninstallError, 'verifiably stopped'):
            u.verify_vm(self.plan('all', include_vm=True), run=self.run)

    def test_linux_requires_explicit_real_appimage_and_keeps_source(self):
        app = self.home / 'Haskap-0.2.0-linux-x64.AppImage'
        app.write_bytes(b'\x7fELF\0\0\0\0AI\x02')
        plan = u.make_plan(mode='app', platform='linux', home=self.home, app=app)
        self.assertEqual(plan.paths, [app])
        app.write_text('not an AppImage')
        with self.assertRaisesRegex(u.UninstallError, 'not an AppImage'):
            u.make_plan(mode='app', platform='linux', home=self.home, app=app)
        guided = u.make_plan(mode='app', platform='linux', home=self.home)
        self.assertEqual(guided.paths, [])
        self.assertIn('package manager', guided.instructions[0])

    def test_windows_uses_native_uninstaller_guidance_only(self):
        plan = u.make_plan(mode='all', platform='win32', home=self.home)
        self.assertEqual(plan.paths, [])
        self.assertIn('Installed apps', plan.instructions[0])
        self.assertIn('Docker data', plan.instructions[1])
        with self.assertRaises(u.UninstallError):
            u.make_plan(mode='all', platform='win32', home=self.home, include_vm=True)


if __name__ == '__main__':
    unittest.main()
