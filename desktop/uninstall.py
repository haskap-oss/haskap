#!/usr/bin/env python3
"""Review or remove a stopped Haskap desktop installation.

Run by the person in their own terminal, or by the desktop app host after its own
typed confirmation (--from-app). The backend UI process itself never runs it.
A plan is the default for terminal use. --execute still requires interactive
confirmation. Source checkouts, custom data paths, shared prerequisites and
Docker resources are retained.
"""
from __future__ import annotations

import argparse
import itertools
import json
import os
import plistlib
import re
import shlex
import shutil
import socket
import stat
import subprocess
import sys
import time
from dataclasses import dataclass, field
from pathlib import Path

APP_ID = "org.haskap.desktop"
VM_MARKER = ".haskap-desktop-managed.json"


class UninstallError(RuntimeError):
    pass


@dataclass
class Plan:
    mode: str
    platform: str
    home: Path
    paths: list[Path] = field(default_factory=list)
    warnings: list[str] = field(default_factory=list)
    instructions: list[str] = field(default_factory=list)
    vm: Path | None = None
    identities: dict[Path, tuple[int, int]] = field(default_factory=dict)
    # Windows only: the registered NSIS uninstaller the app-driven removal runs.
    uninstaller: Path | None = None


def safe_path(path: Path, *, protected: tuple[Path, ...] = ()) -> Path:
    """Refuse links and ancestors of this script or the caller's working tree."""
    path = path.absolute()
    if path == Path(path.anchor):
        raise UninstallError("Refusing a filesystem root.")
    for part in (path, *path.parents):
        if part.is_symlink():
            raise UninstallError(f"Refusing a symlinked removal path: {part}")
        try:
            attributes = getattr(part.lstat(), 'st_file_attributes', 0)
        except FileNotFoundError:
            continue
        if attributes & getattr(stat, 'FILE_ATTRIBUTE_REPARSE_POINT', 0x400):
            raise UninstallError(f"Refusing a reparse-point removal path: {part}")
    for keep in (*protected, Path.cwd(), Path(__file__).resolve().parent):
        keep = keep.absolute()
        if path == keep or path in keep.parents:
            raise UninstallError(f"Refusing to remove the current checkout or helper: {path}")
    return path


def _existing(plan: Plan, path: Path) -> None:
    if path.exists() or path.is_symlink():
        path = safe_path(path)
        plan.paths.append(path)
        info = path.stat()
        plan.identities[path] = (info.st_dev, info.st_ino)


def make_plan(*, mode: str, platform: str | None = None, home: Path | None = None,
              app: Path | None = None, include_vm: bool = False) -> Plan:
    if mode not in {"app", "all"}:
        raise UninstallError("Choose app or all mode.")
    platform = platform or sys.platform
    home = (home or Path.home()).absolute()
    plan = Plan(mode, platform, home)
    plan.warnings += ["Source clones, custom data folders and shared tools are retained.",
                      "Shared Docker containers, images and volumes are retained; they may contain Haskap data."]
    if include_vm and (platform != "darwin" or mode != "all"):
        raise UninstallError("--include-vm is available only with macOS --mode all.")
    if platform == "darwin":
        app = app or next((p for p in (Path('/Applications/Haskap OSS.app'),
                          home / 'Applications/Haskap OSS.app', Path('/Applications/Haskap.app'),
                          home / 'Applications/Haskap.app') if p.exists()), None)
        if app is not None and app.exists():
            safe_path(app)
            try:
                with (app / 'Contents/Info.plist').open('rb') as stream:
                    info = plistlib.load(stream)
            except (OSError, ValueError, plistlib.InvalidFileException) as exc:
                raise UninstallError('The selected app has no readable macOS bundle identity.') from exc
            if info.get('CFBundleIdentifier') != APP_ID:
                raise UninstallError('The selected app is not the Haskap desktop bundle.')
            _existing(plan, app)
        elif app is not None:
            raise UninstallError('The selected app does not exist.')
        support = home / 'Library/Application Support/Haskap'
        lima = support / 'lima'
        if mode == 'all':
            # Keep the VM and any earlier VM moved aside, even in all mode. Removing a
            # stopped owned VM is a separate explicit choice, never an incidental rmtree.
            if support.exists():
                safe_path(support)
                for child in sorted(support.iterdir()):
                    if child.name == 'lima' or child.name.startswith('haskap-x86-'):
                        continue
                    _existing(plan, child)
            for relative in ('Library/Application Support/haskap-desktop',
                             'Library/Caches/Haskap', 'Library/Caches/org.haskap.desktop',
                             'Library/WebKit/org.haskap.desktop',
                             'Library/HTTPStorages/org.haskap.desktop',
                             'Library/Preferences/org.haskap.desktop.plist',
                             'Library/Saved Application State/org.haskap.desktop.savedState'):
                _existing(plan, home / relative)
        if include_vm and (lima / 'haskap').exists():
            plan.vm = safe_path(lima / 'haskap')
        plan.warnings.append('A Linux VM left by an earlier Haskap build is retained unless an owned, verifiably stopped VM is explicitly selected and confirmed.')
    elif platform.startswith('linux'):
        if app is not None:
            app = safe_path(app)
            if not re.fullmatch(r'Haskap(?:-[A-Za-z0-9._-]+)?\.AppImage', app.name):
                raise UninstallError('Select a Haskap*.AppImage file, not a source folder or another application.')
            try:
                with app.open('rb') as stream:
                    header = stream.read(11)
            except OSError as exc:
                raise UninstallError('The selected AppImage cannot be read.') from exc
            if header[:4] != b'\x7fELF' or header[8:11] not in (b'AI\x01', b'AI\x02'):
                raise UninstallError('The selected file is not an AppImage.')
            _existing(plan, app)
        else:
            plan.instructions.append('For a .deb installation, remove Haskap through your system package manager. No privileged command is executed by this helper.')
        if mode == 'all':
            for relative in ('.config/Haskap', '.config/haskap-desktop', '.config/haskap',
                             '.local/share/haskap', '.local/state/haskap', '.cache/haskap'):
                _existing(plan, home / relative)
        plan.warnings.append('Custom XDG locations and user-created launchers are retained; inspect them separately.')
    elif platform == 'win32':
        plan.instructions.append('Open Windows Settings → Apps → Installed apps → Haskap → Uninstall. This uses the registered native uninstaller and preserves app data.')
        if mode == 'all':
            plan.instructions.append('After uninstalling, review Haskap and haskap-desktop folders under %APPDATA% and %LOCALAPPDATA%. Delete only the Haskap data you intend to erase. Docker data is separate and retained.')
        plan.warnings.append('Windows removal is guided: this helper does not guess an uninstaller command or remove folders while the native uninstaller may still need them.')
    else:
        raise UninstallError('This operating system is not supported.')
    return plan


def assert_stopped(plan: Plan, *, run=subprocess.run, connect=socket.create_connection) -> None:
    """Fail closed on process inspection errors; never stop an app or a VM."""
    if plan.platform == 'win32':
        return  # Guided removal only: no direct mutations on this platform.
    try:
        result = run(['ps', '-axo', 'pid=,command='], capture_output=True, text=True,
                     check=False, timeout=10)
    except (OSError, subprocess.TimeoutExpired) as exc:
        raise UninstallError('Could not check running processes; nothing was removed.') from exc
    if result.returncode:
        raise UninstallError('Could not check running processes; nothing was removed.')
    for line in result.stdout.splitlines():
        fields = line.strip().split(None, 1)
        if len(fields) != 2 or fields[0] == str(os.getpid()):
            continue
        command = fields[1]
        try:
            executable = shlex.split(command)[0]
        except (ValueError, IndexError):
            executable = command.split(None, 1)[0]
        if ('Haskap.app/Contents/MacOS/' in executable
                or 'Haskap OSS.app/Contents/MacOS/' in executable
                or Path(executable).name in {'Haskap', 'haskap-desktop'}
                # Match both installed entry points and `python -m harness.cli`.
                # Any active Haskap CLI command may own or mutate local data; do
                # not infer inactivity from its subcommand or the default port.
                or re.search(r'(?:^|[\s/])harness(?:\.cli|/cli\.py)?(?:\s|$)', command)
                or re.search(r'(?:desktop\.py|setup(?:-macos)?\.sh|desktop/entrypoint\.py)'
                             r'\s+(?:run|build|update)(?:\s|$)', command)):
            raise UninstallError('Haskap or its backend is running. Quit the app and stop its backend yourself, then retry.')
    try:
        connection = connect(('127.0.0.1', 8765), timeout=0.5)
    except ConnectionRefusedError:
        return
    except OSError as exc:
        # A timeout or unreachable loopback is not proof that the backend is stopped.
        raise UninstallError('Could not verify that the local backend is stopped.') from exc
    else:
        connection.close()
        raise UninstallError('A service is listening on Haskap’s default port 8765. Stop the backend and retry.')


def verify_vm(plan: Plan, *, run=subprocess.run) -> None:
    if plan.vm is None:
        return
    safe_path(plan.vm)
    try:
        marker = json.loads(safe_path(plan.vm / VM_MARKER).read_text())
    except (OSError, ValueError) as exc:
        raise UninstallError('The VM has no Haskap ownership marker. It is retained; review it with Lima separately.') from exc
    if marker != {'app_id': APP_ID, 'instance': 'haskap'}:
        raise UninstallError('The VM ownership marker does not identify Haskap; it is retained.')
    env = {**os.environ, 'LIMA_HOME': str(plan.vm.parent)}
    try:
        result = run(['limactl', 'list', '--json'], capture_output=True, text=True,
                     check=False, timeout=10, env=env)
        rows = [json.loads(line) for line in result.stdout.splitlines() if line.strip()]
    except (OSError, ValueError, subprocess.TimeoutExpired) as exc:
        raise UninstallError('Could not verify the VM state; it is retained.') from exc
    if not all(isinstance(row, dict) for row in rows):
        raise UninstallError('Lima returned an invalid VM listing; the VM is retained.')
    matching = [row for row in rows if row.get('name') == 'haskap']
    if (result.returncode or len(matching) != 1 or matching[0].get('status') != 'Stopped'
            or Path(matching[0].get('dir', '')).absolute() != plan.vm):
        raise UninstallError('The exact Haskap VM must be verifiably stopped before removal.')


def execute(plan: Plan, *, ask=input, run=subprocess.run,
            connect=socket.create_connection, remove_tree=shutil.rmtree, unlink=Path.unlink) -> bool:
    assert_stopped(plan, run=run, connect=connect)
    verify_vm(plan, run=run)
    if ask('Proceed with exactly the paths listed above? [y/N] ').strip().lower() != 'y':
        return False
    if plan.mode == 'all' and ask('Type DELETE HASKAP DATA to erase the listed local data: ').strip() != 'DELETE HASKAP DATA':
        return False
    if plan.vm is not None and ask('Type DELETE HASKAP VM to erase its Linux disk: ').strip() != 'DELETE HASKAP VM':
        return False
    # Recheck after the user has had time to answer; never race an intentionally started app.
    assert_stopped(plan, run=run, connect=connect)
    verify_vm(plan, run=run)
    _remove_paths(plan, run=run, remove_tree=remove_tree, unlink=unlink)
    return True


def _remove_paths(plan: Plan, *, run=subprocess.run, remove_tree=shutil.rmtree, unlink=Path.unlink) -> None:
    """Remove exactly the planned paths, after re-checking each identity."""
    if plan.uninstaller is not None:
        raise UninstallError('Automatic Windows removal is temporarily unavailable; nothing was removed.')
    if plan.vm is not None:
        result = run(['limactl', 'delete', '--force', 'haskap'], check=False, timeout=120,
                     env={**os.environ, 'LIMA_HOME': str(plan.vm.parent)})
        if result.returncode:
            raise UninstallError('Lima did not remove the VM. App and host data were retained.')
    for path in plan.paths:
        safe_path(path)
        try:
            info = path.stat()
        except OSError as exc:
            raise UninstallError('A selected path changed after the plan was made. Review a new plan.') from exc
        if plan.identities.get(path) != (info.st_dev, info.st_ino):
            raise UninstallError('A selected path changed after the plan was made. Review a new plan.')
    for path in plan.paths:
        if path.is_dir():
            remove_tree(path)
        elif path.exists():
            unlink(path)


# ------------------------------------------------------------------ driven by the desktop app
# The desktop app's confirmed removal (Settings > System > Remove Haskap): the host
# stops its backend, takes the typed confirmation in its own window, then runs this
# helper as a detached process from a private copy with --from-app. The spec file is
# written by the host; nothing in it comes from a page. The person's own terminal
# keeps the interactive mode above.

SPEC_KEYS = frozenset({'mode', 'app', 'home', 'include_vm', 'wait_pid', 'receipt', 'extra_paths_app'})


def win_uninstaller(*, query=None) -> Path | None:
    """Haskap's registered NSIS uninstaller, read from the standard Uninstall keys.

    ``query`` replaces the winreg lookup for tests and returns the recorded
    UninstallString (or None). The first Haskap entry wins; on this per-user
    installer that is the current user's.
    """
    if query is not None:
        text = (query() or '').strip()
        if not text:
            return None
        if text.startswith('"'):
            return Path(text[1:text.index('"', 1)])
        return Path(text.split(' /', 1)[0].strip())
    try:
        import winreg
    except ImportError:
        return None
    found = []
    roots = ((winreg.HKEY_CURRENT_USER, r'Software\Microsoft\Windows\CurrentVersion\Uninstall'),
             (winreg.HKEY_LOCAL_MACHINE, r'Software\Microsoft\Windows\CurrentVersion\Uninstall'),
             (winreg.HKEY_LOCAL_MACHINE, r'Software\WOW6432Node\Microsoft\Windows\CurrentVersion\Uninstall'))
    for root, subkey in roots:
        try:
            key = winreg.OpenKey(root, subkey)
        except OSError:
            continue
        with key:
            for index in itertools.count():
                try:
                    entry = winreg.OpenKey(key, winreg.EnumKey(key, index))
                except OSError:
                    break
                with entry:
                    try:
                        name = winreg.QueryValueEx(entry, 'DisplayName')[0]
                        command = winreg.QueryValueEx(entry, 'UninstallString')[0]
                    except OSError:
                        continue
                    if isinstance(name, str) and name.startswith('Haskap') and isinstance(command, str):
                        found.append(command)
    if not found:
        return None
    text = found[0].strip()
    if text.startswith('"'):
        return Path(text[1:text.index('"', 1)])
    return Path(text.split(' /', 1)[0].strip())


def assert_no_haskap_windows(*, run=subprocess.run) -> None:
    """On Windows the process list is the stopped check: refuse while Haskap runs."""
    result = run(['tasklist', '/fi', 'IMAGENAME eq Haskap.exe', '/fo', 'csv', '/nh'],
                 capture_output=True, text=True, check=False, timeout=15)
    if result.returncode != 0:
        raise UninstallError('Could not inspect Windows processes; nothing was removed.')
    if 'haskap.exe' in (result.stdout or '').lower():
        raise UninstallError('Haskap is still running. Close the app, then retry.')


def load_spec(path: Path) -> dict:
    """Read and type-check the host's removal request; refuse anything unexpected."""
    try:
        spec = json.loads(path.read_text(encoding='utf-8'))
    except (OSError, ValueError) as exc:
        raise UninstallError('The removal request could not be read.') from exc
    if not isinstance(spec, dict) or set(spec) - SPEC_KEYS:
        raise UninstallError('The removal request has unexpected content.')
    if spec.get('mode') not in ('app', 'all'):
        raise UninstallError('The removal request names no valid mode.')
    home = spec.get('home')
    if not isinstance(home, str) or not Path(home).is_absolute():
        raise UninstallError('The removal request names no absolute home folder.')
    for key in ('app', 'receipt'):
        value = spec.get(key)
        if value is not None and (not isinstance(value, str) or not Path(value).is_absolute()):
            raise UninstallError(f'The removal request has an invalid {key} path.')
    pid = spec.get('wait_pid')
    if pid is not None and (not isinstance(pid, int) or isinstance(pid, bool) or pid <= 0):
        raise UninstallError('The removal request has an invalid process id.')
    extras = spec.get('extra_paths_app') or []
    if not isinstance(extras, list) or any(not isinstance(p, str) or not Path(p).is_absolute() for p in extras):
        raise UninstallError('The removal request has invalid extra paths.')
    if not isinstance(spec.get('include_vm'), bool):
        raise UninstallError('The removal request has an invalid VM choice.')
    return spec


def windows_process_alive(pid: int, *, kernel=None, last_error=None) -> bool:
    """Read process state without os.kill: on Windows even signal zero terminates."""
    if kernel is None:
        import ctypes
        from ctypes import wintypes
        kernel = ctypes.WinDLL('kernel32', use_last_error=True)
        kernel.OpenProcess.argtypes = [wintypes.DWORD, wintypes.BOOL, wintypes.DWORD]
        kernel.OpenProcess.restype = wintypes.HANDLE
        kernel.WaitForSingleObject.argtypes = [wintypes.HANDLE, wintypes.DWORD]
        kernel.WaitForSingleObject.restype = wintypes.DWORD
        kernel.CloseHandle.argtypes = [wintypes.HANDLE]
        kernel.CloseHandle.restype = wintypes.BOOL
        last_error = ctypes.get_last_error
    handle = kernel.OpenProcess(0x00100000, False, pid)  # SYNCHRONIZE only
    if not handle:
        if last_error() == 87:  # ERROR_INVALID_PARAMETER: process no longer exists
            return False
        raise UninstallError('Could not inspect the app process; nothing was removed.')
    try:
        result = kernel.WaitForSingleObject(handle, 0)
        if result == 0:
            return False
        if result == 258:  # WAIT_TIMEOUT: process has not exited
            return True
        raise UninstallError('Could not inspect the app process; nothing was removed.')
    finally:
        kernel.CloseHandle(handle)


def wait_for_exit(pid: int, *, timeout: float = 30.0, sleep=time.sleep,
                  monotonic=time.monotonic, alive=None) -> None:
    """Wait until the app's own process has exited before checking anything."""
    if alive is None and sys.platform == 'win32':
        alive = windows_process_alive
    if alive is None:
        def alive(value: int) -> bool:
            try:
                os.kill(value, 0)
            except ProcessLookupError:
                return False
            except PermissionError:
                return True
            except OSError as exc:
                raise UninstallError('Could not check that the app has quit.') from exc
            return True
    deadline = monotonic() + timeout
    while alive(pid):
        if monotonic() >= deadline:
            raise UninstallError('The Haskap app did not quit in time; nothing was removed.')
        sleep(0.2)


def from_app_plan(spec: dict, *, platform: str | None = None, uninstaller_query=None) -> Plan:
    """The plan for a host-driven removal: the standard plan plus the app's own
    staged source copies (removed in app mode too; they are the app, not data)."""
    app = Path(spec['app']) if spec.get('app') else None
    plan = make_plan(mode=spec['mode'], platform=platform or sys.platform,
                     home=Path(spec['home']), app=app, include_vm=spec['include_vm'])
    if plan.platform == 'win32':
        raise UninstallError('Automatic Windows removal is temporarily unavailable; nothing was removed.')
    if plan.platform.startswith('linux') and app is None:
        raise UninstallError('Automatic package removal is unavailable; nothing was removed.')
    home = Path(spec['home']).resolve()
    staged_parents = ({home / 'Library/Application Support/Haskap',
                       home / 'Library/Application Support/haskap-desktop'}
                      if plan.platform == 'darwin' else
                      {home / '.config/Haskap', home / '.config/haskap-desktop'})
    for name in spec.get('extra_paths_app') or []:
        # Check the original path before resolving it: resolving first conceals
        # symlinks and can turn an apparently owned path into a different target.
        candidate = safe_path(Path(name))
        resolved = candidate.resolve()
        if not resolved.exists():
            continue
        # Defense in depth: only an existing folder inside the person's home that is
        # not the home itself; the host stages its own copies there.
        if resolved == home or home not in resolved.parents:
            raise UninstallError('An extra removal path is outside the home folder: ' + name)
        if (resolved.parent not in staged_parents
                or not re.fullmatch(r'native-[a-f0-9]{16}', resolved.name)
                or not resolved.is_dir()):
            raise UninstallError('An extra removal path is not a Haskap staged source copy: ' + name)
        try:
            revision = json.loads(safe_path(resolved / 'SOURCE-REVISION.json').read_text(encoding='utf-8'))
        except (OSError, ValueError) as exc:
            raise UninstallError('The staged source has no readable revision identity.') from exc
        digest = revision.get('digest') if isinstance(revision, dict) else None
        if (not isinstance(digest, str) or not re.fullmatch(r'[a-f0-9]{64}', digest)
                or resolved.name != 'native-' + digest[:16]
                or not safe_path(resolved / 'setup.sh').is_file()):
            raise UninstallError('The staged source revision does not identify this Haskap copy.')
        if resolved not in plan.paths:
            _existing(plan, resolved)
    receipt = safe_path(Path(spec.get('receipt') or home / 'haskap-removal-receipt.txt'))
    if receipt.parent != home or receipt.is_dir():
        raise UninstallError('The removal receipt must be a file directly in the home folder.')
    return plan


def _receipt_lines(plan: Plan, outcome: str) -> list[str]:
    lines = ['Haskap removal (confirmed in the Haskap app) - ' + outcome,
             'mode: ' + plan.mode]
    lines += ['remove: ' + str(path) for path in plan.paths]
    if plan.vm is not None:
        lines.append('vm selected: ' + str(plan.vm))
    if plan.uninstaller is not None:
        lines.append('uninstaller: ' + str(plan.uninstaller))
    lines += ['instruction: ' + text for text in plan.instructions]
    lines += ['retained/limits: ' + text for text in plan.warnings]
    lines.append('time: ' + time.strftime('%Y-%m-%d %H:%M:%S'))
    return lines


def write_receipt(receipt: Path, text: str) -> None:
    """Replace the receipt entry atomically without following links to other files."""
    safe_path(receipt)
    # A new private sibling is written first, then replaces the destination entry.
    # os.replace replaces a link itself instead of following its target.
    import tempfile
    fd, temporary = tempfile.mkstemp(prefix='.haskap-receipt-', dir=receipt.parent)
    try:
        with os.fdopen(fd, 'w', encoding='utf-8') as stream:
            stream.write(text)
        safe_path(receipt)
        os.replace(temporary, receipt)
    finally:
        Path(temporary).unlink(missing_ok=True)


def run_from_app(spec: dict, *, platform: str | None = None, run=subprocess.run,
                 connect=socket.create_connection,
                 remove_tree=shutil.rmtree, unlink=Path.unlink, sleep=time.sleep,
                 monotonic=time.monotonic, alive=None, uninstaller_query=None) -> str:
    """Execute the host-confirmed plan: wait for the app, verify stopped, remove.

    Returns the outcome line. The receipt is written before and after the removal,
    so an interrupted run still shows exactly what was planned.
    """
    plan = from_app_plan(spec, platform=platform, uninstaller_query=uninstaller_query)
    receipt = Path(spec.get('receipt') or (plan.home / 'haskap-removal-receipt.txt'))

    def write(outcome: str) -> None:
        write_receipt(receipt, '\n'.join(_receipt_lines(plan, outcome)) + '\n')

    write('planned')
    try:
        if spec.get('wait_pid'):
            wait_for_exit(spec['wait_pid'], sleep=sleep, monotonic=monotonic, alive=alive)
        assert_stopped(plan, run=run, connect=connect)
        if plan.platform == 'win32':
            assert_no_haskap_windows(run=run)
        verify_vm(plan, run=run)
        write('verified')
        _remove_paths(plan, run=run, remove_tree=remove_tree, unlink=unlink)
    except (UninstallError, OSError, subprocess.TimeoutExpired) as exc:
        write('stopped; removal may be incomplete: ' + str(exc))
        raise
    write('completed')
    return 'completed' if plan.paths or plan.vm or plan.uninstaller else 'nothing to remove'


def main(argv=None) -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--mode', choices=('app', 'all'),
                        help='app preserves data; all also lists known local data for removal (not used with --from-app)')
    parser.add_argument('--app', type=Path, help='Haskap.app or an explicitly selected Linux AppImage')
    parser.add_argument('--include-vm', action='store_true', help='also select a stopped, ownership-marked Mac VM; never selected by default')
    parser.add_argument('--execute', action='store_true', help='request removal after reviewing and confirming the plan')
    parser.add_argument('--check-only', action='store_true', help='validate an app request without stopping processes or removing files')
    parser.add_argument('--from-app', type=Path, metavar='SPEC',
                        help='run the desktop app host\'s already-confirmed removal request (written by the app; mode, paths and confirmations come from it)')
    args = parser.parse_args(argv)
    try:
        if args.from_app is not None:
            if args.mode is not None or args.execute or args.app is not None or args.include_vm:
                raise UninstallError('--from-app takes its mode and paths from the request; do not pass --mode, --app, --include-vm or --execute.')
            spec = load_spec(args.from_app)
            if args.check_only:
                from_app_plan(spec)
                print('Removal request validated. Nothing was removed.')
                return 0
            outcome = run_from_app(spec)
            print('Haskap removal ' + outcome + '. The receipt is beside your home folder\'s usual places: '
                  + str(Path(spec.get('receipt') or (Path(spec['home']) / 'haskap-removal-receipt.txt'))))
            return 0
        if args.check_only:
            raise UninstallError('--check-only requires --from-app.')
        plan = make_plan(mode=args.mode, app=args.app, include_vm=args.include_vm) if args.mode else None
        if plan is None:
            raise UninstallError('Choose a mode: --mode app or --mode all.')
        print('Haskap removal plan — ' + ('app only; data preserved' if args.mode == 'app' else 'app and listed local data'))
        for path in plan.paths:
            print('Remove:', path)
        if plan.vm:
            print('VM selected for verification:', plan.vm)
        for message in plan.instructions:
            print('Instruction:', message)
        for message in plan.warnings:
            print('Retained / limits:', message)
        if not plan.paths and plan.vm is None:
            print('No files selected for direct removal.')
            return 0
        if not args.execute:
            print('Plan only. Nothing removed. Add --execute to request interactive confirmation.')
            return 0
        if not sys.stdin.isatty():
            raise UninstallError('Removal requires an interactive terminal; nothing was removed.')
        print('Removal completed.' if execute(plan) else 'Cancelled. Nothing removed.')
        return 0
    except (UninstallError, OSError, subprocess.TimeoutExpired) as exc:
        print('Removal stopped: ' + str(exc), file=sys.stderr)
        return 1
    except (EOFError, KeyboardInterrupt):
        print('\nCancelled. Nothing else removed.', file=sys.stderr)
        return 1


if __name__ == '__main__':
    raise SystemExit(main())
