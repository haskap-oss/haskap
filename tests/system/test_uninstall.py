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
        self.data.write_text('{}')
        # The app's own staged source copy inside its user-data folder.
        self.staged = self.support / 'native-abc123'
        self.staged.mkdir()
        (self.staged / 'setup.sh').write_text('#!/bin/sh\n')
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

    def test_a_deb_installation_removes_only_the_staged_copies_and_keeps_the_instruction(self):
        plan = u.from_app_plan(self.spec(app=None, extra_paths_app=[str(self.staged)]),
                               platform='linux')
        self.assertEqual(plan.paths, [self.staged])
        self.assertTrue(any('package manager' in text for text in plan.instructions))

    def test_run_removes_after_the_app_exits_and_writes_the_receipt(self):
        outcome = u.run_from_app(self.spec(wait_pid=4242), platform='darwin', run=self.run,
                                 connect=self.connect, alive=lambda pid: False)
        self.assertEqual(outcome, 'completed')
        self.assertFalse(self.app.exists())
        self.assertFalse(self.staged.exists())
        self.assertTrue(self.data.exists())
        receipt = (self.home / 'receipt.txt').read_text()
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

    def test_load_spec_refuses_unexpected_or_mistyped_content(self):
        good = self.spec()
        with tempfile.TemporaryDirectory() as folder:
            path = Path(folder) / 'spec.json'
            for bad in [{**good, 'surprise': 1}, {**good, 'mode': 'everything'},
                        {**good, 'home': 'relative'}, {**good, 'wait_pid': 0},
                        {**good, 'wait_pid': True}, {**good, 'app': 'relative'},
                        {**good, 'extra_paths_app': ['relative']},
                        {**good, 'include_vm': 'yes'}, {'mode': 'app'}]:
                path.write_text(json.dumps(bad))
                with self.assertRaises(u.UninstallError):
                    u.load_spec(path)
            path.write_text('not json')
            with self.assertRaises(u.UninstallError):
                u.load_spec(path)
            path.write_text(json.dumps(good))
            self.assertEqual(u.load_spec(path)['mode'], 'app')

    def test_the_cli_rejects_mixing_from_app_with_manual_choices(self):
        with tempfile.TemporaryDirectory() as folder:
            path = Path(folder) / 'spec.json'
            path.write_text(json.dumps(self.spec()))
            self.assertEqual(u.main(['--from-app', str(path), '--mode', 'app']), 1)
            self.assertEqual(u.main(['--from-app', str(path), '--execute']), 1)

    def test_win_uninstaller_parses_the_registered_string(self):
        quoted = '"C:\\Users\\me\\AppData\\Local\\Programs\\Haskap\\Uninstall Haskap.exe" /currentuser'
        self.assertEqual(u.win_uninstaller(query=lambda: quoted),
                         Path('C:\\Users\\me\\AppData\\Local\\Programs\\Haskap\\Uninstall Haskap.exe'))
        bare = r'C:\Programs\Haskap\Uninstall Haskap.exe /currentuser /S'
        self.assertEqual(u.win_uninstaller(query=lambda: bare),
                         Path(r'C:\Programs\Haskap\Uninstall Haskap.exe'))
        self.assertIsNone(u.win_uninstaller(query=lambda: ''))
        self.assertIsNone(u.win_uninstaller(query=lambda: None))

    def test_windows_from_app_plan_uses_the_registered_uninstaller(self):
        program = self.home / 'AppData/Local/Programs/Haskap'
        uninstaller = program / 'Uninstall Haskap.exe'
        uninstaller.parent.mkdir(parents=True)
        uninstaller.write_bytes(b'nsis')
        data = self.home / 'AppData/Roaming/Haskap'
        data.mkdir(parents=True)
        local_data = self.home / 'AppData/Local/Haskap'
        local_data.mkdir(parents=True)
        spec = self.spec(app=None, extra_paths_app=[])
        spec['app'] = None
        plan = u.from_app_plan(spec, platform='win32',
                               uninstaller_query=lambda: f'"{uninstaller}" /currentuser')
        self.assertEqual(plan.uninstaller, uninstaller)
        self.assertEqual(plan.paths, [], 'app mode keeps data on Windows; the uninstaller owns the app')
        self.assertIn('registered uninstaller', plan.instructions[0])
        allplan = u.from_app_plan(self.spec(mode='all', app=None, extra_paths_app=[]),
                                  platform='win32',
                                  uninstaller_query=lambda: f'"{uninstaller}" /currentuser')
        self.assertIn(data, allplan.paths)
        self.assertIn(self.home / 'AppData/Local/Haskap', allplan.paths)
        missing = u.from_app_plan(spec, platform='win32', uninstaller_query=lambda: '')
        self.assertIsNone(missing.uninstaller)
        self.assertIn('No registered Haskap uninstaller', missing.instructions[0])

    def test_windows_removal_runs_the_uninstaller_in_place_then_clears_the_folder(self):
        program = self.home / 'AppData/Local/Programs/Haskap'
        uninstaller = program / 'Uninstall Haskap.exe'
        uninstaller.parent.mkdir(parents=True)
        uninstaller.write_bytes(b'nsis')
        (program / 'Haskap.exe').write_bytes(b'app')
        spec = self.spec(mode='app', app=None, extra_paths_app=[])
        spec['app'] = None
        ran, removed = [], []

        def fake_run(argv, **kwargs):
            if argv and argv[0].endswith('Uninstall Haskap.exe'):
                ran.append(argv)
            return subprocess.CompletedProcess(argv, 0, '', '')

        outcome = u.run_from_app(spec, platform='win32', run=fake_run,
                                 connect=self.connect, alive=lambda pid: False,
                                 remove_tree=lambda path: removed.append(path),
                                 uninstaller_query=lambda: f'"{uninstaller}" /currentuser')
        self.assertEqual(outcome, 'completed')
        self.assertEqual(ran, [[str(uninstaller), '/currentuser', '/S', '_?=' + str(program)]])
        self.assertEqual(removed, [program], 'the folder the uninstaller cannot self-delete is cleared')

    def test_windows_refuses_while_haskap_still_runs(self):
        running = subprocess.CompletedProcess([], 0, '"Haskap.exe","8072","Console"', '')
        stopped = subprocess.CompletedProcess([], 0, 'INFO: No tasks', '')
        with self.assertRaisesRegex(u.UninstallError, 'still running'):
            u.assert_no_haskap_windows(run=lambda argv, **kw: running)
        u.assert_no_haskap_windows(run=lambda argv, **kw: stopped)


if __name__ == '__main__':
    unittest.main()
