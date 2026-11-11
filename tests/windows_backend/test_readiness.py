"""Readiness fails closed and a timeout does not claim installation success."""
import importlib.util
import io
import unittest
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import Mock, patch

ROOT = Path(__file__).resolve().parents[2]


def load_runtime():
    spec = importlib.util.spec_from_file_location(
        'haskap_backend_readiness_test', ROOT / 'desktop/windows/backend/desktop.py')
    runtime = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(runtime)
    return runtime


class ReadinessTests(unittest.TestCase):
    def test_timeout_reports_actual_limit_and_reconnect_without_mutation(self):
        runtime = load_runtime()
        backend = Mock()
        with patch.object(runtime.time, 'monotonic', side_effect=[0, 3]), \
                self.assertRaises(runtime.DesktopError) as raised:
            runtime.wait_ready(backend, 18780, timeout=2)
        message = str(raised.exception)
        self.assertIn('within 2 seconds', message)
        self.assertIn('Setup may still be running', message)
        self.assertIn('Start / Reconnect', message)
        self.assertIn('data were left in place', message)
        self.assertNotIn('is still installing', message)
        backend.assert_not_called()
        self.assertEqual(backend.mock_calls, [])
        self.assertEqual(runtime.START_TIMEOUT, 1800)

    def test_only_explicit_healthy_response_passes_and_proxy_is_disabled(self):
        for body, status, ready in [(b'{"ok":true}', 200, True),
                                    (b'{"ok":false}', 200, False),
                                    (b'{"ok":1}', 200, False),
                                    (b'[]', 200, False),
                                    (b'not json', 200, False),
                                    (b'{"ok":true}', 503, False)]:
            with self.subTest(body=body, status=status):
                runtime = load_runtime()
                backend = SimpleNamespace(
                    inspect_container=Mock(return_value={'State': {'Running': True}}),
                    execute=Mock())
                response = io.BytesIO(body)
                response.status = status
                opener = SimpleNamespace(open=Mock(return_value=response))
                ticks = [0, 0, 0, 0] if ready else [0, 0, 0, 2]
                with patch.object(runtime.urllib.request, 'ProxyHandler') as proxy, \
                        patch.object(runtime.urllib.request, 'build_opener', return_value=opener), \
                        patch.object(runtime.time, 'monotonic', side_effect=ticks), \
                        patch.object(runtime.time, 'sleep'):
                    if ready:
                        runtime.wait_ready(backend, 18780, timeout=1)
                    else:
                        with self.assertRaises(runtime.DesktopError):
                            runtime.wait_ready(backend, 18780, timeout=1)
                proxy.assert_called_once_with({})
                opener.open.assert_called_once_with('http://127.0.0.1:18780/healthz', timeout=1)
                backend.inspect_container.assert_called_once_with(timeout=1)
                backend.execute.assert_not_called()

    def test_stopped_container_reports_logs_without_restart_or_removal(self):
        runtime = load_runtime()
        backend = SimpleNamespace(inspect_container=Mock(return_value={'State': {'Running': False}}),
                                  execute=Mock())
        with patch.object(runtime.time, 'monotonic', return_value=0), \
                self.assertRaisesRegex(runtime.DesktopError, 'stopped during setup'):
            runtime.wait_ready(backend, 18780, timeout=1)
        backend.execute.assert_called_once_with(
            ['logs', '--tail', '45', runtime.CONTAINER], check=False, timeout=1)

    def test_inspection_uses_remaining_budget_and_late_health_is_not_probed(self):
        runtime = load_runtime()
        backend = SimpleNamespace(
            inspect_container=Mock(return_value={'State': {'Running': True}}), execute=Mock())
        with patch.object(runtime.time, 'monotonic', side_effect=[0, 0.75, 1]), \
                patch.object(runtime.urllib.request, 'build_opener') as opener, \
                self.assertRaisesRegex(runtime.DesktopError, 'within 1 seconds'):
            runtime.wait_ready(backend, 18780, timeout=1)
        backend.inspect_container.assert_called_once_with(timeout=0.25)
        opener.return_value.open.assert_not_called()
        backend.execute.assert_not_called()

    def test_healthy_response_after_deadline_is_refused(self):
        runtime = load_runtime()
        backend = SimpleNamespace(
            inspect_container=Mock(return_value={'State': {'Running': True}}), execute=Mock())
        response = io.BytesIO(b'{"ok":true}')
        response.status = 200
        opener = SimpleNamespace(open=Mock(return_value=response))
        with patch.object(runtime.time, 'monotonic', side_effect=[0, 0, 0.75, 1, 1]), \
                patch.object(runtime.urllib.request, 'build_opener', return_value=opener), \
                self.assertRaisesRegex(runtime.DesktopError, 'within 1 seconds'):
            runtime.wait_ready(backend, 18780, timeout=1)
        opener.open.assert_called_once_with('http://127.0.0.1:18780/healthz', timeout=0.25)
        backend.execute.assert_not_called()

    def test_inspection_timeout_at_deadline_reports_setup_timeout(self):
        runtime = load_runtime()
        backend = SimpleNamespace(inspect_container=Mock(side_effect=runtime.DesktopError('engine timeout')),
                                  execute=Mock())
        with patch.object(runtime.time, 'monotonic', side_effect=[0, 0.5, 1]), \
                self.assertRaisesRegex(runtime.DesktopError, 'data were left in place'):
            runtime.wait_ready(backend, 18780, timeout=1)
        backend.inspect_container.assert_called_once_with(timeout=0.5)
        backend.execute.assert_not_called()

    def test_engine_error_before_deadline_is_not_hidden(self):
        runtime = load_runtime()
        backend = SimpleNamespace(inspect_container=Mock(side_effect=runtime.DesktopError('engine unavailable')),
                                  execute=Mock())
        with patch.object(runtime.time, 'monotonic', return_value=0), \
                self.assertRaisesRegex(runtime.DesktopError, 'engine unavailable'):
            runtime.wait_ready(backend, 18780, timeout=1)
        backend.execute.assert_not_called()

    def test_failed_logs_do_not_hide_stopped_container(self):
        runtime = load_runtime()
        backend = SimpleNamespace(inspect_container=Mock(return_value={'State': {'Running': False}}),
                                  execute=Mock(side_effect=runtime.DesktopError('log timeout')))
        with patch.object(runtime.time, 'monotonic', return_value=0), \
                self.assertRaisesRegex(runtime.DesktopError, 'stopped during setup'):
            runtime.wait_ready(backend, 18780, timeout=1)
        backend.execute.assert_called_once_with(
            ['logs', '--tail', '45', runtime.CONTAINER], check=False, timeout=1)

    def test_sleep_never_exceeds_remaining_budget(self):
        runtime = load_runtime()
        backend = SimpleNamespace(
            inspect_container=Mock(return_value={'State': {'Running': True}}), execute=Mock())
        opener = SimpleNamespace(open=Mock(side_effect=OSError('not listening')))
        with patch.object(runtime.time, 'monotonic', side_effect=[0, 0, 0.5, 0.75, 1]), \
                patch.object(runtime.urllib.request, 'build_opener', return_value=opener), \
                patch.object(runtime.time, 'sleep') as sleep, \
                self.assertRaisesRegex(runtime.DesktopError, 'within 1 seconds'):
            runtime.wait_ready(backend, 18780, timeout=1)
        sleep.assert_called_once_with(0.25)

    def test_inspection_forwards_deadline_budget_to_docker(self):
        runtime = load_runtime()
        backend = runtime.DockerBackend()
        missing = SimpleNamespace(returncode=1, stderr='No such container')
        with patch.object(backend, 'execute', return_value=missing) as execute:
            self.assertIsNone(backend.inspect_container(timeout=0.25))
        execute.assert_called_once_with(
            ['container', 'inspect', runtime.CONTAINER], capture=True, check=False, timeout=0.25)


if __name__ == '__main__':
    unittest.main()