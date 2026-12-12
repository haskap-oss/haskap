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
from unittest.mock import Mock, patch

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
        (self.vm / 'disk').write_text('saved work', encoding="utf-8")
        self.data = self.support / 'workspace-preferences.json'
        self.data.write_text('{}', encoding="utf-8")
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

    def test_oss_bundle_is_discovered_and_preserves_existing_data(self):
        renamed = self.app.with_name('Haskap OSS.app')
        self.app.rename(renamed)
        plan = u.make_plan(mode='app', platform='darwin', home=self.home)
        self.assertEqual(plan.paths, [renamed])
        self.assertTrue(self.execute(plan, 'y'))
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
        self.data.write_text('replacement', encoding="utf-8")
        with self.assertRaisesRegex(u.UninstallError, 'path changed'):
            self.execute(plan, 'y', 'DELETE HASKAP DATA')
        self.assertTrue(self.app.exists())
        self.assertEqual(self.data.read_text(encoding="utf-8"), 'replacement')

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
        saved.write_text('keep my work', encoding="utf-8")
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
                self.assertEqual(saved.read_text(encoding="utf-8"), 'keep my work')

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

    def test_checkout_path_in_an_unrelated_process_is_not_an_app_process(self):
        self.run.return_value.stdout = '123 git -C /home/me/Haskap diff --stat\n'
        u.assert_stopped(self.plan(), run=self.run, connect=self.connect)
        self.run.return_value.stdout = '123 "/Applications/Haskap.app/Contents/MacOS/Haskap"\n'
        with self.assertRaisesRegex(u.UninstallError, 'running'):
            u.assert_stopped(self.plan(), run=self.run, connect=self.connect)

    def test_existing_unmarked_vm_is_never_removed(self):
        plan = self.plan('all', include_vm=True)
        with self.assertRaisesRegex(u.UninstallError, 'ownership marker'):
            self.execute(plan, 'y', 'DELETE HASKAP DATA', 'DELETE HASKAP VM')
        self.assertTrue(self.vm.exists())
        self.assertTrue(self.app.exists())
        self.assertFalse(any(call.args[0][:2] == ['limactl', 'delete']
                             for call in self.run.call_args_list))

    def test_marked_vm_still_needs_stopped_state_and_separate_confirmation(self):
        (self.vm / u.VM_MARKER).write_text(json.dumps({'app_id': u.APP_ID, 'instance': 'haskap'}), encoding="utf-8")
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
        (self.vm / u.VM_MARKER).write_text(json.dumps({'app_id': u.APP_ID, 'instance': 'haskap'}), encoding="utf-8")
        self.run.return_value.stdout = json.dumps({
            'name': 'haskap', 'dir': str(self.vm), 'status': 'Running'})
        with self.assertRaisesRegex(u.UninstallError, 'verifiably stopped'):
            u.verify_vm(self.plan('all', include_vm=True), run=self.run)

    def test_linux_requires_explicit_real_appimage_and_keeps_source(self):
        app = self.home / 'Haskap-0.2.0-linux-x64.AppImage'
        app.write_bytes(b'\x7fELF\0\0\0\0AI\x02')
        plan = u.make_plan(mode='app', platform='linux', home=self.home, app=app)
        self.assertEqual(plan.paths, [app])
        app.write_text('not an AppImage', encoding="utf-8")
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


class FromAppTests(unittest.TestCase):
    """The desktop app host's --from-app contract: spec validation, the app's staged
    copies, the app-exit wait, the receipt, and execution without a terminal."""

    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.addCleanup(self.temp.cleanup)
        self.home = Path(self.temp.name).resolve()
        self.app = self.home / 'Applications/Haskap.app'
        info = self.app / 'Contents/Info.plist'
        info.parent.mkdir(parents=True)
        info.write_bytes(plistlib.dumps({'CFBundleIdentifier': u.APP_ID}))
        self.support = self.home / 'Library/Application Support/Haskap'
        self.support.mkdir(parents=True, exist_ok=True)
        self.data = self.support / 'workspace-preferences.json'
        self.data.write_text('{}', encoding="utf-8")
        # The app's own staged source copy inside its user-data folder.
        self.staged = self.support / ('native-' + 'a' * 16)
        self.staged.mkdir()
        (self.staged / 'setup.sh').write_text('#!/bin/sh\n', encoding="utf-8")
        (self.staged / 'SOURCE-REVISION.json').write_text(json.dumps({'digest': 'a' * 64}), encoding="utf-8")
        self.run = Mock(return_value=subprocess.CompletedProcess([], 0, '', ''))
        self.connect = Mock(side_effect=ConnectionRefusedError)

    def spec(self, **overrides):
        base = {'mode': 'app', 'app': str(self.app), 'home': str(self.home),
                'include_vm': False, 'wait_pid': None,
                'receipt': str(self.home / 'receipt.txt'),
                'extra_paths_app': [str(self.staged)]}
        base.update(overrides)
        return base

    def test_the_plan_carries_the_app_and_its_staged_copies_but_not_data(self):
        plan = u.from_app_plan(self.spec(), platform='darwin')
        self.assertIn(self.app, plan.paths)
        self.assertIn(self.staged, plan.paths)
        self.assertNotIn(self.data, plan.paths)
        allplan = u.from_app_plan(self.spec(mode='all'), platform='darwin')
        self.assertIn(self.data, allplan.paths)
        self.assertIn(self.staged, allplan.paths)

    def test_extra_paths_outside_the_home_are_refused(self):
        with tempfile.TemporaryDirectory() as outside:
            evil = Path(outside) / 'elsewhere'
            evil.mkdir()
            with self.assertRaisesRegex(u.UninstallError, 'outside the home'):
                u.from_app_plan(self.spec(extra_paths_app=[str(evil)]), platform='darwin')
            with self.assertRaisesRegex(u.UninstallError, 'outside the home'):
                u.from_app_plan(self.spec(extra_paths_app=[str(self.home)]), platform='darwin')

    def test_extra_path_symlink_to_home_data_is_refused(self):
        target = self.home / 'personal-data'
        target.mkdir()
        sentinel = target / 'keep.txt'
        sentinel.write_text('important', encoding="utf-8")
        link = self.home / 'native-link'
        link.symlink_to(target, target_is_directory=True)
        with self.assertRaisesRegex(u.UninstallError, 'symlink'):
            u.from_app_plan(self.spec(extra_paths_app=[str(link)]), platform='darwin')
        self.assertEqual(sentinel.read_text(encoding="utf-8"), 'important')

    def test_unrelated_paths_inside_home_are_refused(self):
        personal = self.home / 'Documents'
        personal.mkdir()
        with self.assertRaisesRegex(u.UninstallError, 'not a Haskap staged'):
            u.from_app_plan(self.spec(extra_paths_app=[str(personal)]), platform='darwin')
        self.assertTrue(personal.exists())

    def test_staged_copy_revision_must_match_its_directory(self):
        (self.staged / 'SOURCE-REVISION.json').write_text(json.dumps({'digest': 'b' * 64}), encoding="utf-8")
        with self.assertRaisesRegex(u.UninstallError, 'revision does not identify'):
            u.from_app_plan(self.spec(), platform='darwin')
        self.assertTrue(self.app.exists())

    def test_receipt_symlink_cannot_overwrite_unrelated_data(self):
        target = self.home / 'personal-notes.txt'
        target.write_text('keep me', encoding="utf-8")
        receipt = self.home / 'receipt.txt'
        receipt.symlink_to(target)
        with self.assertRaisesRegex(u.UninstallError, 'symlink'):
            u.run_from_app(self.spec(), platform='darwin', run=self.run, connect=self.connect)
        self.assertEqual(target.read_text(encoding="utf-8"), 'keep me')
        self.assertTrue(self.app.exists())

    def test_preflight_refuses_receipt_inside_selected_app_or_data(self):
        for receipt in (self.staged / 'receipt.txt', self.support / 'receipt.txt', self.home):
            with self.subTest(receipt=receipt), self.assertRaises(u.UninstallError):
                u.from_app_plan(self.spec(receipt=str(receipt)), platform='darwin')
        self.assertTrue(self.app.exists())

    def test_a_deb_installation_refuses_before_removing_anything(self):
        with self.assertRaisesRegex(u.UninstallError, 'nothing was removed'):
            u.from_app_plan(self.spec(app=None, extra_paths_app=[str(self.staged)]),
                            platform='linux')
        self.assertTrue(self.staged.exists())
        self.assertTrue(self.data.exists())

    def test_run_removes_after_the_app_exits_and_writes_the_receipt(self):
        outcome = u.run_from_app(self.spec(wait_pid=4242), platform='darwin', run=self.run,
                                 connect=self.connect, alive=lambda pid: False)
        self.assertEqual(outcome, 'completed')
        self.assertFalse(self.app.exists())
        self.assertFalse(self.staged.exists())
        self.assertTrue(self.data.exists())
        receipt = (self.home / 'receipt.txt').read_text(encoding="utf-8")
        self.assertIn('confirmed in the Haskap app) - completed', receipt)
        self.assertIn('remove: ' + str(self.app), receipt)
        self.assertIn('mode: app', receipt)

    def test_run_refuses_while_the_app_is_still_alive(self):
        clock = iter([0.0, 1.0, 2.0, 31.0, 32.0])
        with self.assertRaisesRegex(u.UninstallError, 'did not quit'):
            u.run_from_app(self.spec(wait_pid=4242), platform='darwin', run=self.run,
                           connect=self.connect, alive=lambda pid: True,
                           monotonic=lambda: next(clock), sleep=lambda _: None)
        self.assertTrue(self.app.exists(), 'nothing was removed')
        self.assertIn('stopped; removal may be incomplete',
                      (self.home / 'receipt.txt').read_text(encoding="utf-8"))

    def test_failed_removal_receipt_does_not_claim_completion(self):
        def fail(_path):
            raise PermissionError('fixture access denied')
        with self.assertRaises(PermissionError):
            u.run_from_app(self.spec(), platform='darwin', run=self.run,
                           connect=self.connect, remove_tree=fail)
        receipt = (self.home / 'receipt.txt').read_text(encoding="utf-8")
        self.assertIn('stopped; removal may be incomplete', receipt)
        self.assertIn('fixture access denied', receipt)
        self.assertNotIn(' - completed', receipt)
        self.assertTrue(self.app.exists())
        self.assertTrue(self.data.exists())

    def test_load_spec_refuses_unexpected_or_mistyped_content(self):
        good = self.spec()
        with tempfile.TemporaryDirectory() as folder:
            path = Path(folder) / 'spec.json'
            for bad in [{**good, 'surprise': 1}, {**good, 'mode': 'everything'},
                        {**good, 'home': 'relative'}, {**good, 'wait_pid': 0},
                        {**good, 'wait_pid': True}, {**good, 'app': 'relative'},
                        {**good, 'extra_paths_app': ['relative']},
                        {**good, 'include_vm': 'yes'}, {'mode': 'app'}]:
                path.write_text(json.dumps(bad), encoding="utf-8")
                with self.assertRaises(u.UninstallError):
                    u.load_spec(path)
            path.write_text('not json', encoding="utf-8")
            with self.assertRaises(u.UninstallError):
                u.load_spec(path)
            path.write_text(json.dumps(good), encoding="utf-8")
            self.assertEqual(u.load_spec(path)['mode'], 'app')

    def test_the_cli_rejects_mixing_from_app_with_manual_choices(self):
        with tempfile.TemporaryDirectory() as folder:
            path = Path(folder) / 'spec.json'
            path.write_text(json.dumps(self.spec()), encoding="utf-8")
            self.assertEqual(u.main(['--from-app', str(path), '--mode', 'app']), 1)
            self.assertEqual(u.main(['--from-app', str(path), '--execute']), 1)

    def test_cli_preflight_validates_without_running_or_removing(self):
        with tempfile.TemporaryDirectory() as folder:
            path = Path(folder) / 'spec.json'
            path.write_text(json.dumps(self.spec()), encoding="utf-8")
            with (patch.object(u, 'run_from_app', side_effect=AssertionError('must not execute')),
                  patch.object(u.sys, 'platform', 'darwin')):
                self.assertEqual(u.main(['--from-app', str(path), '--check-only']), 0)
            self.assertTrue(self.app.exists())
            self.assertTrue(self.data.exists())
            self.assertFalse((self.home / 'receipt.txt').exists())

    def test_cli_preflight_refuses_invalid_request_without_running(self):
        with tempfile.TemporaryDirectory() as folder:
            path = Path(folder) / 'spec.json'
            path.write_text(json.dumps(self.spec(app=str(self.home / 'wrong.app'))), encoding="utf-8")
            with (patch.object(u, 'run_from_app', side_effect=AssertionError('must not execute')),
                  patch.object(u.sys, 'platform', 'linux')):
                self.assertEqual(u.main(['--from-app', str(path), '--check-only']), 1)
            self.assertTrue(self.app.exists())
            self.assertTrue(self.data.exists())

    def test_win_uninstaller_parses_the_registered_string(self):
        quoted = '"C:\\Users\\me\\AppData\\Local\\Programs\\Haskap\\Uninstall Haskap.exe" /currentuser'
        self.assertEqual(u.win_uninstaller(query=lambda: quoted),
                         Path('C:\\Users\\me\\AppData\\Local\\Programs\\Haskap\\Uninstall Haskap.exe'))
        bare = r'C:\Programs\Haskap\Uninstall Haskap.exe /currentuser /S'
        self.assertEqual(u.win_uninstaller(query=lambda: bare),
                         Path(r'C:\Programs\Haskap\Uninstall Haskap.exe'))
        self.assertIsNone(u.win_uninstaller(query=lambda: ''))
        self.assertIsNone(u.win_uninstaller(query=lambda: None))

    def test_windows_automatic_removal_fails_closed(self):
        spec = self.spec(app=None, extra_paths_app=[])
        with self.assertRaisesRegex(u.UninstallError, 'temporarily unavailable'):
            u.from_app_plan(spec, platform='win32')
        self.assertTrue(self.app.exists())
        self.assertTrue(self.data.exists())

    def test_windows_refuses_while_haskap_still_runs(self):
        running = subprocess.CompletedProcess([], 0, '"Haskap.exe","8072","Console"', '')
        stopped = subprocess.CompletedProcess([], 0, 'INFO: No tasks', '')
        with self.assertRaisesRegex(u.UninstallError, 'still running'):
            u.assert_no_haskap_windows(run=lambda argv, **kw: running)
        u.assert_no_haskap_windows(run=lambda argv, **kw: stopped)

    def test_windows_wait_uses_read_only_process_handle(self):
        kernel = Mock()
        kernel.OpenProcess.return_value = 123
        for result, expected in ((258, True), (0, False)):
            kernel.WaitForSingleObject.return_value = result
            self.assertEqual(u.windows_process_alive(4242, kernel=kernel), expected)
        kernel.OpenProcess.assert_called_with(0x00100000, False, 4242)
        self.assertEqual(kernel.CloseHandle.call_count, 2)
        kernel.WaitForSingleObject.return_value = 0xffffffff
        with self.assertRaises(u.UninstallError):
            u.windows_process_alive(4242, kernel=kernel)
        self.assertEqual(kernel.CloseHandle.call_count, 3)

    def test_windows_wait_fails_closed_on_access_denied(self):
        kernel = Mock()
        kernel.OpenProcess.return_value = 0
        self.assertFalse(u.windows_process_alive(4242, kernel=kernel, last_error=lambda: 87))
        with self.assertRaises(u.UninstallError):
            u.windows_process_alive(4242, kernel=kernel, last_error=lambda: 5)

    def test_windows_process_inspection_failure_refuses_removal(self):
        failed = subprocess.CompletedProcess([], 1, '', 'Access denied')
        with self.assertRaisesRegex(u.UninstallError, 'Could not inspect'):
            u.assert_no_haskap_windows(run=lambda argv, **kw: failed)
        running = subprocess.CompletedProcess([], 0, '"HASKAP.EXE","8072"', '')
        with self.assertRaisesRegex(u.UninstallError, 'still running'):
            u.assert_no_haskap_windows(run=lambda argv, **kw: running)

    def test_windows_junction_attributes_are_refused_even_without_symlink_flag(self):
        original = Path.lstat
        target = self.home / 'junction'
        target.mkdir()
        def lstat(path, *args, **kwargs):
            if path == target:
                return Mock(st_mode=0o40755, st_file_attributes=0x400)
            return original(path, *args, **kwargs)
        with (patch.object(Path, 'lstat', lstat),
              self.assertRaisesRegex(u.UninstallError, 'reparse-point')):
            u.safe_path(target / 'child')
        self.assertTrue(self.data.exists())


if __name__ == '__main__':
    unittest.main()
