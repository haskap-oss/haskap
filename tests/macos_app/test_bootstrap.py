"""Dependency-free checks of the macOS bootstrap's guest architecture and image handling."""
import importlib.util
import json
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]
LIMA = ROOT / 'desktop/macos/runtime/desktop'
spec = importlib.util.spec_from_file_location('haskap_macos_bootstrap', LIMA / 'macos_bootstrap.py')
bootstrap = importlib.util.module_from_spec(spec)
spec.loader.exec_module(bootstrap)

DIGEST = 'sha256:' + 'ab' * 32
OTHER = 'sha256:' + 'cd' * 32
BASE = 'base:\n  - template:_images/ubuntu-26.04\n'
SOURCE = ('vmType: vz\n' + BASE + 'portForwards:\n  - guestIP: "127.0.0.1"\n    guestPort: 8765\n'
          '    hostPort: 8765\n')


def image(arch, digest=DIGEST, host='cloud-images.ubuntu.com', scheme='https'):
    return {'location': f'{scheme}://{host}/releases/26.04/{arch}.img', 'arch': arch, 'digest': digest}


IMAGES = [image('x86_64', OTHER), image('aarch64', DIGEST)]


class GuestArchTests(unittest.TestCase):
    def test_both_machines_are_accepted(self):
        self.assertEqual(bootstrap.guest_arch('aarch64'), 'aarch64')
        self.assertEqual(bootstrap.guest_arch('x86_64'), 'x86_64')

    def test_other_spellings_are_refused(self):
        for value in ('arm64', 'x86-64', 'amd64', '', None, 5):
            with self.subTest(value=value), self.assertRaisesRegex(ValueError, 'aarch64'):
                bootstrap.guest_arch(value)


class SelectedImageTests(unittest.TestCase):
    def test_image_is_chosen_per_arch(self):
        self.assertEqual(bootstrap.selected_image(IMAGES, 'aarch64')['digest'], DIGEST)
        self.assertEqual(bootstrap.selected_image(IMAGES, 'x86_64')['digest'], OTHER)
        self.assertEqual(bootstrap.selected_image(IMAGES, 'aarch64')['arch'], 'aarch64')

    def test_missing_arch_is_refused(self):
        with self.assertRaisesRegex(ValueError, 'aarch64 image'):
            bootstrap.selected_image([image('x86_64')], 'aarch64')

    def test_unchecked_images_are_refused(self):
        for bad in (image('aarch64', scheme='http'), image('aarch64', host='example.com'),
                    image('aarch64', host='cloud-images.ubuntu.com.evil.example'),
                    image('aarch64', digest='sha256:' + 'AB' * 32), image('aarch64', digest='sha256:abc'),
                    image('aarch64', digest='sha512:' + 'ab' * 32), {'arch': 'aarch64', 'location': 'x'}):
            with self.subTest(bad=bad), self.assertRaises(ValueError):
                bootstrap.selected_image([bad], 'aarch64')

    def test_non_lists_and_bad_arch_are_refused(self):
        for images in (None, {}, 'x'):
            with self.assertRaises(ValueError):
                bootstrap.selected_image(images, 'aarch64')
        with self.assertRaises(ValueError):
            bootstrap.selected_image(IMAGES, 'arm64')

    def test_check_images_needs_exactly_the_one_image(self):
        bootstrap.check_images([image('aarch64')], 'aarch64')
        for images in (IMAGES, [], [image('x86_64')]):
            with self.subTest(images=images), self.assertRaises(ValueError):
                bootstrap.check_images(images, 'aarch64')


class RenderTemplateTests(unittest.TestCase):
    def test_arch_line_image_and_port_are_rendered(self):
        text = bootstrap.render_template(SOURCE, 9000, IMAGES, 'aarch64')
        self.assertIn('\narch: aarch64\n', text)
        self.assertNotIn('x86_64', text)
        self.assertNotIn('template:_images', text)
        self.assertIn('    guestPort: 9000\n', text)
        self.assertIn('    hostPort: 9000\n', text)
        self.assertNotIn('8765', text)
        self.assertIn(json.dumps(bootstrap.selected_image(IMAGES, 'aarch64')), text)

    def test_x86_64_gets_its_own_image(self):
        text = bootstrap.render_template(SOURCE, 8765, IMAGES, 'x86_64')
        self.assertIn('\narch: x86_64\n', text)
        self.assertIn(OTHER, text)
        self.assertNotIn(DIGEST, text)

    def test_template_with_its_own_arch_is_refused(self):
        with self.assertRaisesRegex(ValueError, 'architecture'):
            bootstrap.render_template(SOURCE + 'arch: x86_64\n', 8765, IMAGES, 'aarch64')

    def test_bad_arch_or_port_is_refused(self):
        with self.assertRaises(ValueError):
            bootstrap.render_template(SOURCE, 8765, IMAGES, 'arm64')
        with self.assertRaises(ValueError):
            bootstrap.render_template(SOURCE, 80, IMAGES, 'aarch64')

    def test_real_template_renders_for_both_arches(self):
        source = (LIMA / 'lima.yaml').read_text()
        self.assertIn('vmType: vz', source)
        for arch in ('aarch64', 'x86_64'):
            with self.subTest(arch=arch):
                text = bootstrap.render_template(source, 8765, IMAGES, arch)
                self.assertIn('vmType: vz', text)
                self.assertEqual([l for l in text.splitlines() if l.startswith('arch:')], [f'arch: {arch}'])
                self.assertNotIn('template:_images', text)
                self.assertNotIn('{arch}', text)


class CommandLineTests(unittest.TestCase):
    def run_cli(self, *args, stdin):
        return subprocess.run([sys.executable, str(LIMA / 'macos_bootstrap.py'), *args], input=stdin,
                              capture_output=True, text=True, check=False)

    def test_check_images_takes_the_arch(self):
        one = json.dumps([image('aarch64')])
        self.assertEqual(self.run_cli('check-images', 'aarch64', stdin=one).returncode, 0)
        self.assertEqual(self.run_cli('check-images', 'x86_64', stdin=one).returncode, 1)
        self.assertEqual(self.run_cli('check-images', stdin=one).returncode, 1)

    def test_render_template_takes_port_and_arch(self):
        with tempfile.TemporaryDirectory() as temporary:
            src, dst = Path(temporary) / 'in.yaml', Path(temporary) / 'out.yaml'
            src.write_text(SOURCE)
            done = self.run_cli('render-template', str(src), str(dst), '9001', 'aarch64', stdin=json.dumps(IMAGES))
            self.assertEqual(done.returncode, 0, done.stderr)
            self.assertIn('arch: aarch64', dst.read_text())
            self.assertIn('hostPort: 9001', dst.read_text())
            self.assertEqual(self.run_cli('render-template', str(src), str(dst), '9001', stdin='[]').returncode, 1)


if __name__ == '__main__':
    unittest.main()
