"""The Docker backend image is pinned by digest and built at the engine's own architecture.

Used by the Windows Docker backend (and Linux's Docker opt-in), on x86-64 and ARM64.
"""
import importlib.util
import json
import os
import re
import unittest
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import patch

ROOT = Path(__file__).resolve().parents[2]
BACKEND = ROOT / 'desktop/windows/backend'
DIGEST = re.compile(r'sha256:[0-9a-f]{64}')


def load_runtime():
    spec = importlib.util.spec_from_file_location('haskap_backend_image_arch_test', BACKEND / 'desktop.py')
    runtime = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(runtime)
    return runtime


class FakeEngine:
    """Records Docker arguments; answers info and image inspect like a local engine."""

    def __init__(self, machine, image_platform=None):
        self.machine, self.image_platform, self.calls = machine, image_platform, []

    def __call__(self, args, **kwargs):
        self.calls.append(list(args))
        if args[0] == 'context':
            return SimpleNamespace(returncode=0, stdout='"unix:///var/run/docker.sock"\n', stderr='')
        if args[0] == 'info':
            return SimpleNamespace(returncode=0, stdout=json.dumps({'OSType': 'linux', 'Architecture': self.machine}), stderr='')
        if args[:2] == ['image', 'inspect']:
            if self.image_platform is None:
                return SimpleNamespace(returncode=1, stdout='', stderr='No such image')
            return SimpleNamespace(returncode=0, stdout=self.image_platform + '\n', stderr='')
        return SimpleNamespace(returncode=0, stdout='', stderr='')


class BaseImagePinTests(unittest.TestCase):
    def test_base_image_is_a_digest_pinned_multi_arch_index(self):
        text = (BACKEND / 'Dockerfile').read_text(encoding="utf-8")
        bases = [line for line in text.splitlines() if line.startswith('FROM ')]
        # The native programs' build stage and the image itself, from the same pinned base.
        self.assertEqual(len(bases), 2)
        self.assertRegex(bases[0], r'^FROM ubuntu:26\.04@sha256:[0-9a-f]{64} AS native$')
        self.assertRegex(bases[1], r'^FROM ubuntu:26\.04@sha256:[0-9a-f]{64}$')
        self.assertEqual(bases[0].split()[1], bases[1].split()[1])
        # Per-architecture manifests recorded beside the index, with the check source.
        for platform in ('linux/amd64', 'linux/arm64'):
            line = next(l for l in text.splitlines() if l.lstrip('# ').startswith(platform))
            self.assertRegex(line, DIGEST)
        self.assertIn('checked:', text)
        self.assertIn('docker-library/repo-info', text)
        self.assertNotIn('--platform=', bases[0], 'the platform is chosen per engine at build time')

    def test_the_image_carries_the_native_programs_built_in_it(self):
        text = (BACKEND / 'Dockerfile').read_text(encoding="utf-8")
        image = text.split('\nFROM ')[-1]
        # Built from the context's source (never a binary the context brings), with the locked
        # crates, and only the two binaries copied to where Haskap looks first.
        self.assertIn('cargo build --release --locked --target-dir /build/exec_guard', text)
        self.assertIn('cargo build --release --locked --target-dir /build/helpers', text)
        self.assertIn('COPY adapters/_shared/injail /src/adapters/_shared/injail', text)
        self.assertIn('COPY --from=native --chown=haskap:haskap /out/ /opt/haskap/native/bin/', image)
        self.assertNotIn('cargo', image.replace('--from=native', ''))


class EngineArchitectureTests(unittest.TestCase):
    def backend(self, runtime, engine):
        backend = runtime.DockerBackend('docker')
        backend.env.pop('DOCKER_HOST', None)
        backend.execute = engine
        return backend

    def test_build_targets_the_engine_architecture(self):
        runtime = load_runtime()
        for machine, platform in (('x86_64', 'linux/amd64'), ('amd64', 'linux/amd64'),
                                  ('aarch64', 'linux/arm64'), ('arm64', 'linux/arm64')):
            with self.subTest(machine=machine):
                engine = FakeEngine(machine)
                backend = self.backend(runtime, engine)
                backend.check_daemon()
                with patch.object(runtime, 'build_context', lambda root, destination: destination.write_bytes(b'')):
                    backend.build()
                build = next(c for c in engine.calls if c[0] == 'build')
                self.assertEqual(build[1:3], ['--platform', platform])

    def test_build_refuses_without_a_checked_engine(self):
        runtime = load_runtime()
        backend = self.backend(runtime, FakeEngine('aarch64'))
        with self.assertRaisesRegex(runtime.DesktopError, 'architecture'):
            backend.build()

    def test_other_engine_architectures_are_still_refused(self):
        runtime = load_runtime()
        for machine in ('armv7l', 'riscv64', 's390x', ''):
            with self.subTest(machine=machine):
                backend = self.backend(runtime, FakeEngine(machine))
                with self.assertRaisesRegex(runtime.DesktopError, 'x86-64 or ARM64'):
                    backend.check_daemon()


    def test_image_for_another_architecture_is_refused_without_changes(self):
        runtime = load_runtime()
        engine = FakeEngine('aarch64', image_platform='linux/amd64')
        backend = self.backend(runtime, engine)
        backend.check_daemon()
        with self.assertRaisesRegex(runtime.DesktopError, 'Rebuild Backend'):
            runtime.verify_image_architecture(backend)
        self.assertFalse([c for c in engine.calls if c[0] in {'build', 'run', 'stop', 'rm', 'start'}])

    def test_matching_or_missing_image_passes(self):
        runtime = load_runtime()
        for image in ('linux/arm64', None):
            with self.subTest(image=image):
                backend = self.backend(runtime, FakeEngine('arm64', image_platform=image))
                backend.check_daemon()
                runtime.verify_image_architecture(backend)

    def test_run_checks_the_image_architecture_before_starting(self):
        runtime = load_runtime()
        engine = FakeEngine('aarch64', image_platform='linux/amd64')
        environment = {k: v for k, v in os.environ.items() if k != 'DOCKER_HOST'}
        with patch.object(runtime.DockerBackend, 'execute', lambda self, args, **kwargs: engine(args, **kwargs)), \
                patch.dict('os.environ', environment, clear=True), \
                patch.object(runtime, 'ROOT', ROOT):
            self.assertEqual(runtime.main(['run', '--backend', 'docker', '--no-browser']), 1)
        self.assertFalse([c for c in engine.calls if c[0] in {'build', 'run', 'start'}])

    def test_run_refuses_a_root_that_is_not_the_haskap_package(self):
        runtime = load_runtime()
        engine = FakeEngine('aarch64')
        environment = {k: v for k, v in os.environ.items() if k != 'DOCKER_HOST'}
        with patch.object(runtime.DockerBackend, 'execute', lambda self, args, **kwargs: engine(args, **kwargs)), \
                patch.dict('os.environ', environment, clear=True):
            # main() reports the refusal and exits 1; nothing is started or built.
            self.assertEqual(runtime.main(['run', '--backend', 'docker', '--no-browser']), 1)
        self.assertFalse([c for c in engine.calls if c[0] in {'build', 'run', 'start'}])

    def test_retired_engine_kinds_are_refused(self):
        runtime = load_runtime()
        for kind in ('lima', 'vz', 'qemu'):
            with self.subTest(kind=kind), \
                    self.assertRaisesRegex(runtime.DesktopError, 'Unknown backend'):
                runtime.DockerBackend(kind)


if __name__ == '__main__':
    unittest.main()
