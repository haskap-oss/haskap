"""Start Haskap starts an installed-but-stopped Docker Desktop, and explains a missing one.

A person who has just installed Docker Desktop (or rebooted) should not see a raw named-pipe
error; one who has not installed it should see what to install.
"""
import importlib.util
import os
import unittest
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import patch

ROOT = Path(__file__).resolve().parents[2]
BACKEND = ROOT / 'desktop/windows/backend'


def load_runtime():
    spec = importlib.util.spec_from_file_location('haskap_docker_desktop_start_test', BACKEND / 'desktop.py')
    runtime = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(runtime)
    return runtime


class EngineAfter:
    """`docker version` fails until it has been asked `ready_after` times."""

    def __init__(self, ready_after):
        self.ready_after, self.calls = ready_after, 0

    def __call__(self, args, **kwargs):
        assert args[0] == 'version'
        self.calls += 1
        return SimpleNamespace(returncode=0 if self.calls > self.ready_after else 1, stdout='', stderr='')


class DockerDesktopStart(unittest.TestCase):
    def setUp(self):
        self.runtime = load_runtime()
        self.backend = self.runtime.DockerBackend('docker')
        self.backend.env.pop('DOCKER_HOST', None)
        self.app = Path('Docker Desktop.exe')

    def ensure(self, engine, app, timeout=30):
        with patch.object(self.runtime, 'IS_WINDOWS', True), \
                patch.object(self.backend, 'execute', side_effect=engine), \
                patch.object(self.runtime, 'docker_desktop_paths', return_value=(app, None)), \
                patch.object(self.runtime.subprocess, 'Popen') as popen, \
                patch.object(self.runtime.time, 'sleep'):
            self.backend.ensure_engine(timeout=timeout, poll=1)
        return popen

    def test_running_engine_is_left_alone(self):
        popen = self.ensure(EngineAfter(0), self.app)
        popen.assert_not_called()

    def test_stopped_docker_desktop_is_started_and_awaited(self):
        engine = EngineAfter(3)
        popen = self.ensure(engine, self.app)
        popen.assert_called_once()
        self.assertEqual(popen.call_args.args[0], [str(self.app)])
        self.assertEqual(engine.calls, 4)

    def test_missing_docker_desktop_explains_the_install(self):
        with self.assertRaises(self.runtime.DesktopError) as caught:
            self.ensure(EngineAfter(99), None)
        self.assertIn(self.runtime.DOCKER_INSTALL_URL, str(caught.exception))

    def test_engine_that_never_starts_says_what_to_check(self):
        with patch.object(self.runtime.time, 'monotonic', side_effect=[0, 0, 1000]):
            with self.assertRaises(self.runtime.DesktopError) as caught:
                self.ensure(EngineAfter(99), self.app, timeout=10)
        self.assertIn('Engine running', str(caught.exception))

    def test_docker_host_override_is_never_touched(self):
        self.backend.env['DOCKER_HOST'] = 'npipe:////./pipe/docker_engine'
        engine = EngineAfter(99)
        popen = self.ensure(engine, self.app)
        popen.assert_not_called()
        self.assertEqual(engine.calls, 0)

    def test_other_systems_never_start_anything(self):
        engine = EngineAfter(99)
        with patch.object(self.runtime, 'IS_WINDOWS', False), \
                patch.object(self.backend, 'execute', side_effect=engine):
            self.backend.ensure_engine()
        self.assertEqual(engine.calls, 0)

    def test_desktop_cli_folder_joins_path_for_its_credential_helper(self):
        cli = Path('Docker') / 'resources' / 'bin' / 'docker.exe'
        with patch.object(self.runtime.shutil, 'which', return_value=None), \
                patch.object(self.runtime, 'docker_desktop_paths', return_value=(self.app, cli)):
            backend = self.runtime.DockerBackend('docker')
        self.assertEqual(backend.prefix, [str(cli)])
        self.assertEqual(backend.env['PATH'].split(os.pathsep)[0], str(cli.parent))


if __name__ == '__main__':
    unittest.main()
