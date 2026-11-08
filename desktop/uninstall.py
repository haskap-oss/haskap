#!/usr/bin/env python3
"""Review or remove a stopped Haskap desktop installation; never run from the UI.

A plan is the default. --execute still requires interactive confirmation. Source
checkouts, custom data paths, shared prerequisites and Docker resources are retained.
"""
from __future__ import annotations

import argparse
import json
import os
import plistlib
import re
import shutil
import socket
import subprocess
import sys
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


def safe_path(path: Path, *, protected: tuple[Path, ...] = ()) -> Path:
    """Refuse links and ancestors of this script or the caller's working tree."""
    path = path.absolute()
    if path == Path(path.anchor):
        raise UninstallError("Refusing a filesystem root.")
    for part in (path, *path.parents):
        if part.is_symlink():
            raise UninstallError(f"Refusing a symlinked removal path: {part}")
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
        app = app or next((p for p in (Path('/Applications/Haskap.app'),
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
        if ('Haskap.app/Contents/MacOS/' in command
                or re.search(r'(?:^|/)(?:Haskap|haskap-desktop)(?:\s|$)', command)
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
    for path in plan.paths:
        safe_path(path)
        try:
            info = path.stat()
        except OSError as exc:
            raise UninstallError('A selected path changed after the plan was made. Review a new plan.') from exc
        if plan.identities.get(path) != (info.st_dev, info.st_ino):
            raise UninstallError('A selected path changed after the plan was made. Review a new plan.')
    if plan.vm is not None:
        result = run(['limactl', 'delete', '--force', 'haskap'], check=False, timeout=120,
                     env={**os.environ, 'LIMA_HOME': str(plan.vm.parent)})
        if result.returncode:
            raise UninstallError('Lima did not remove the VM. App and host data were retained.')
    for path in plan.paths:
        if path.is_dir():
            remove_tree(path)
        elif path.exists():
            unlink(path)
    return True


def main(argv=None) -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--mode', choices=('app', 'all'), required=True,
                        help='app preserves data; all also lists known local data for removal')
    parser.add_argument('--app', type=Path, help='Haskap.app or an explicitly selected Linux AppImage')
    parser.add_argument('--include-vm', action='store_true', help='also select a stopped, ownership-marked Mac VM; never selected by default')
    parser.add_argument('--execute', action='store_true', help='request removal after reviewing and confirming the plan')
    args = parser.parse_args(argv)
    try:
        plan = make_plan(mode=args.mode, app=args.app, include_vm=args.include_vm)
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
