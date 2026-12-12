"""Fixed-command, concurrency, privacy and route guard regressions; no real tests are spawned."""
import ast
import importlib.util
import sys
import types
import unittest
from pathlib import Path
from unittest.mock import patch
from urllib.parse import parse_qs, urlparse

ROOT = Path(__file__).resolve().parents[2]
spec = importlib.util.spec_from_file_location('system_checks_tested', ROOT / 'harness/runtime/system_checks.py')
checks = importlib.util.module_from_spec(spec)
spec.loader.exec_module(checks)


class CheckJobs(unittest.TestCase):
    def tearDown(self):
        checks._JOB.clear(); checks._JOB.update(state='idle'); checks._PROCESS = None

    def test_only_two_fixed_commands_are_allowed(self):
        self.assertEqual(checks.command('quick')[1:], ['-I', str(ROOT / 'tests/system/check_installation.py')])
        self.assertEqual(checks.command('full')[-4:], ['-n', '1', 'tests/', '-q'])
        for kind in ('; rm -rf /', '../../anything', '', None):
            with self.assertRaises(ValueError):
                checks.start(kind)
        self.assertEqual(checks.snapshot()['state'], 'idle')

    def test_only_one_job_runs_and_caller_cannot_mutate_state(self):
        with patch.object(checks.threading, 'Thread') as thread:
            code, job = checks.start('quick')
            self.assertEqual(code, 202)
            thread.return_value.start.assert_called_once()
            self.assertEqual(checks.start('quick')[0], 409)
            job['state'] = 'passed'
            self.assertEqual(checks.snapshot()['state'], 'running')

    def test_complete_suite_refused_without_developer_package(self):
        with patch.object(checks, 'snapshot', return_value={'suite_available': False}):
            code, result = checks.start('full')
        self.assertEqual(code, 409)
        self.assertIn('optional developer', result['error'])

    def test_worker_strips_live_mode_and_hides_raw_output(self):
        fake_env = types.ModuleType('harness.runtime.run_env')
        fake_env.subprocess_env = lambda **kw: {'HASKAP_LIVE_PROVIDER_TESTS':'1'}
        def popen(argv, **kw):
            self.assertEqual(kw['env']['HASKAP_SANDBOX_TESTS'], 'required')
            self.assertNotIn('HASKAP_LIVE_PROVIDER_TESTS', kw['env'])
            kw['stdout'].write(b'secret=never-expose\nFAILED tests/example.py::test_case[sk-secret-example] - ValueError: sk-secret-example\nRan 8 tests in 0.2s\n')
            return types.SimpleNamespace(wait=lambda **kw: 0)
        with patch.dict(sys.modules, {'harness.runtime.run_env':fake_env}), patch.object(checks.subprocess, 'Popen', side_effect=popen):
            checks._run('quick')
        self.assertEqual(checks._JOB['state'], 'passed')
        self.assertEqual(checks._JOB['details'], ['FAILED tests/example.py::test_case', 'Ran 8 tests in 0.2s'])

    def test_timeout_ends_the_owned_process_group_after_cleanup_grace(self):
        fake_env = types.ModuleType('harness.runtime.run_env')
        fake_env.subprocess_env = lambda **kw: {}
        calls = []
        proc = types.SimpleNamespace(pid=12345)
        def wait(**kw):
            calls.append(kw.get('timeout'))
            if len(calls) <= 2:
                raise checks.subprocess.TimeoutExpired('test', 0)
            return -9
        proc.wait = wait
        with patch.dict(sys.modules, {'harness.runtime.run_env':fake_env}), patch.object(checks.subprocess, 'Popen', return_value=proc) as spawn, patch.object(checks.os, 'killpg', create=True) as kill, patch.object(checks.sys, 'platform', 'linux'):
            checks._run('full')
        self.assertTrue(spawn.call_args.kwargs['start_new_session'])
        self.assertEqual(calls, [1800, 75, None])
        self.assertEqual(kill.call_args_list, [unittest.mock.call(12345, checks.signal.SIGTERM), unittest.mock.call(12345, getattr(checks.signal, 'SIGKILL', checks.signal.SIGTERM))])
        self.assertEqual(checks._JOB['state'], 'timed_out')

    def test_installation_check_requires_terminal_seccomp_capabilities(self):
        spec = importlib.util.spec_from_file_location('installation_checks_tested', ROOT / 'tests/system/check_installation.py')
        smoke = importlib.util.module_from_spec(spec); spec.loader.exec_module(smoke)
        fake_probe = types.ModuleType('harness.runtime.confine_check')
        fake_probe.problems = unittest.mock.Mock(return_value=['seccomp user notification unavailable'])
        import harness.runtime
        with patch.object(harness.runtime, 'confine_check', fake_probe, create=True), \
                patch.dict(sys.modules, {'harness.runtime.confine_check':fake_probe}), self.assertRaises(AssertionError):
            smoke.InstallationChecks('test_confinement_capabilities').test_confinement_capabilities()
        fake_probe.problems.assert_called_once_with('terminal')

    def test_backend_shutdown_cancels_only_its_owned_check(self):
        checks._JOB.update(state='running')
        checks._PROCESS = types.SimpleNamespace(pid=98765)
        with patch.object(checks.os, 'killpg', create=True) as kill, patch.object(checks.sys, 'platform', 'linux'):
            checks.cancel()
        kill.assert_called_once_with(98765, checks.signal.SIGTERM)
        self.assertTrue(checks._JOB['cancel_requested'])

    def test_queued_check_cannot_start_after_backend_shutdown(self):
        fake_env = types.ModuleType('harness.runtime.run_env')
        fake_env.subprocess_env = lambda **kw: {}
        checks._JOB.update(state='running', cancel_requested=True)
        with patch.dict(sys.modules, {'harness.runtime.run_env':fake_env}), patch.object(checks.subprocess, 'Popen') as spawn:
            checks._run('quick')
        spawn.assert_not_called()
        self.assertEqual(checks._JOB['state'], 'cancelled')


class RouteGuards(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        tree = ast.parse((ROOT / 'harness/ui/server.py').read_text(encoding="utf-8"))
        methods = [node for node in ast.walk(tree) if isinstance(node, ast.FunctionDef) and node.name in ('do_GET', '_do_post')]
        # (server.py's own: its person-facing words.)
        from harness.ui.words import tr, tr_n
        namespace = {'urlparse':urlparse, 'parse_qs':parse_qs, 'tr':tr, 'tr_n':tr_n}
        exec(compile(ast.Module(body=methods, type_ignores=[]), '<actual server routes>', 'exec'), namespace)
        cls.methods = namespace

    def request(self, method, path, *, locked=False, local=True, same_site=True):
        responses = []
        handler = types.SimpleNamespace(path=path, _host_is_loopback=lambda:True,
            _write_is_same_site=lambda:None if same_site else 'wrong origin',
            _access_post=lambda path:False, _access_get=lambda path, query:False,
            _locked=lambda:locked, _is_local=lambda:local,
            _json=lambda *args: responses.append(args), _body=lambda:{'kind':'not-allowed'})
        self.methods[method](handler)
        return responses

    def test_checks_require_authentication_and_local_origin(self):
        for method in ('do_GET', '_do_post'):
            self.assertEqual(self.request(method, '/api/system/checks', locked=True), [])
            self.assertEqual(self.request(method, '/api/system/checks', local=False)[0][0], 403)
        self.assertEqual(self.request('_do_post', '/api/system/checks', same_site=False)[0][0], 403)

    def test_helper_is_never_available_remotely_or_signed_out(self):
        self.assertEqual(self.request('_do_post', '/api/system/removal-helper', locked=True), [])
        self.assertEqual(self.request('_do_post', '/api/system/removal-helper', local=False)[0][0], 403)


if __name__ == '__main__':
    unittest.main()
