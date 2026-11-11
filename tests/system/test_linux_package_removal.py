"""Fixed package identity and native authorization; never recursive privileged removal."""
import importlib.util
import os
import tempfile
import unittest
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import patch

ROOT = Path(__file__).resolve().parents[2]
spec = importlib.util.spec_from_file_location('haskap_linux_package_test', ROOT / 'desktop/linux/package_removal.py')
package = importlib.util.module_from_spec(spec)
spec.loader.exec_module(package)


class LinuxPackageRemovalTests(unittest.TestCase):
    def setUp(self):
        temporary = tempfile.TemporaryDirectory()
        self.addCleanup(temporary.cleanup)
        self.executable = Path(temporary.name).resolve() / 'haskap-desktop'
        self.executable.write_bytes(b'packaged fixture')
        self.executable.chmod(0o755)
        original = Path.stat
        def stat(path, *args, **kwargs):
            info = original(path, *args, **kwargs)
            if path == self.executable:
                return os.stat_result((info.st_mode & ~0o022, info.st_ino, info.st_dev,
                                       info.st_nlink, 0, info.st_gid, info.st_size,
                                       info.st_atime, info.st_mtime, info.st_ctime))
            return info
        mocked = patch.object(Path, 'stat', stat)
        mocked.start()
        self.addCleanup(mocked.stop)
        self.calls = []
        self.owner = package.PACKAGE + ': ' + str(self.executable)
        self.identity = package.PACKAGE + '\t0.5.0-alpha.1\tinstall ok installed'
        self.exit_code = 0
        self.removed = True
        self.registered = False

    def run_command(self, argv, **kwargs):
        self.calls.append((argv, kwargs))
        if argv[1:2] == ['-S']:
            return SimpleNamespace(returncode=0, stdout=self.owner)
        if argv[0] == package.PKEXEC:
            if self.removed and not self.exit_code:
                self.executable.unlink()
            return SimpleNamespace(returncode=self.exit_code, stdout='')
        if argv[2:3] == ['-f=${Status}']:
            return SimpleNamespace(returncode=0 if self.registered else 1,
                                   stdout='install ok installed' if self.registered else '')
        return SimpleNamespace(returncode=0, stdout=self.identity)

    def authorize(self):
        return package.authorize(self.executable, run=self.run_command, tool_check=lambda p: None)

    def execute(self, snapshot):
        return package.execute(self.executable, snapshot, run=self.run_command, tool_check=lambda p: None)

    def test_exact_package_uses_only_fixed_native_authorization_argv(self):
        snapshot = self.authorize()
        self.execute(snapshot)
        executions = [argv for argv, _ in self.calls if argv[0] == package.PKEXEC]
        self.assertEqual(executions, [
            ['/usr/bin/pkexec', '/usr/bin/dpkg', '--remove', 'haskap-desktop']])
        self.assertFalse(self.executable.exists())
        self.assertTrue(all(call[1]['timeout'] <= 180 for call in self.calls))

    def test_other_package_ownership_is_refused(self):
        self.owner = 'unrelated: ' + str(self.executable)
        with self.assertRaises(package.PackageRemovalError):
            self.authorize()
        self.assertTrue(self.executable.exists())

    def test_identity_or_bytes_changed_after_confirmation_runs_no_pkexec(self):
        snapshot = self.authorize()
        self.executable.write_bytes(b'replaced')
        with self.assertRaisesRegex(package.PackageRemovalError, 'changed after confirmation'):
            self.execute(snapshot)
        self.assertFalse(any(argv[0] == package.PKEXEC for argv, _ in self.calls))

    def test_cancelled_authorization_preserves_payload(self):
        snapshot = self.authorize()
        self.exit_code = 126
        with self.assertRaisesRegex(package.PackageRemovalError, 'cancelled or failed'):
            self.execute(snapshot)
        self.assertTrue(self.executable.exists())

    def test_success_exit_without_payload_removal_is_not_success(self):
        snapshot = self.authorize()
        self.removed = False
        with self.assertRaisesRegex(package.PackageRemovalError, 'executable remains'):
            self.execute(snapshot)

    def test_remaining_package_registration_is_not_success(self):
        snapshot = self.authorize()
        self.registered = True
        with self.assertRaisesRegex(package.PackageRemovalError, 'unconfirmed'):
            self.execute(snapshot)

    def test_missing_authorization_tool_refuses_before_execution(self):
        def missing(path):
            raise package.PackageRemovalError('Missing authorization tool')
        with self.assertRaisesRegex(package.PackageRemovalError, 'Missing authorization'):
            package.authorize(self.executable, run=self.run_command, tool_check=missing)
        self.assertEqual(self.calls, [])


if __name__ == '__main__':
    unittest.main()