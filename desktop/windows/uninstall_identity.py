"""Authorize only the installed per-user Haskap NSIS entry, never a registry command.

The caller supplies the running installation directory. Inventory validation is
necessary but not a signature. Pinning this snapshot detects replacement between
confirmation and execution; it is not protection against a compromised same-user
account. This module does not delete anything or launch executables.
"""
from __future__ import annotations

import hashlib
import re
import subprocess
import time
from pathlib import Path

from install_inventory import UNINSTALLER, InventoryError, verify_inventory

REGISTRY_KEY = r'Software\Microsoft\Windows\CurrentVersion\Uninstall\f1e6d938-a74e-53ad-a8f4-ac6fec903bef'
FIELDS = ('DisplayName', 'DisplayVersion', 'Publisher', 'DisplayIcon',
          'UninstallString', 'QuietUninstallString')


def registry_identity() -> dict[str, str]:
    """Read one fixed current-user entry. Similar names and machine entries do not count."""
    import winreg
    try:
        with winreg.OpenKey(winreg.HKEY_CURRENT_USER, REGISTRY_KEY, 0, winreg.KEY_READ) as key:
            values = {}
            for field in FIELDS:
                value, kind = winreg.QueryValueEx(key, field)
                if kind != winreg.REG_SZ or not isinstance(value, str):
                    raise InventoryError('Invalid registered Haskap installation identity.')
                values[field] = value
            return values
    except OSError as exc:
        raise InventoryError('The exact per-user Haskap installation is not registered.') from exc


def registry_absent() -> bool:
    import winreg
    try:
        with winreg.OpenKey(winreg.HKEY_CURRENT_USER, REGISTRY_KEY):
            return False
    except FileNotFoundError:
        return True
    except OSError as exc:
        raise InventoryError('Could not verify uninstall registry cleanup; local data was retained.') from exc


def _sha256(path: Path) -> str:
    digest = hashlib.sha256()
    with path.open('rb') as stream:
        for chunk in iter(lambda: stream.read(1024 * 1024), b''):
            digest.update(chunk)
    return digest.hexdigest()


def authorize(root: Path, *, query=registry_identity) -> dict:
    """Verify fixed registry values against the actual payload, without parsing commands."""
    if not root.is_absolute():
        raise InventoryError('The running installation path must be absolute.')
    files = verify_inventory(root)
    identity = query()
    if (not isinstance(identity, dict) or set(identity) != set(FIELDS)
            or any(not isinstance(value, str) or any(ord(c) < 32 for c in value)
                   for value in identity.values())):
        raise InventoryError('Malformed registered Haskap installation identity.')
    version = identity['DisplayVersion']
    if not re.fullmatch(r'\d+\.\d+\.\d+(?:-[0-9A-Za-z.-]+)?', version):
        raise InventoryError('Invalid registered Haskap version.')
    uninstaller = root / UNINSTALLER
    expected = {
        'DisplayName': 'Haskap ' + version,
        'DisplayVersion': version,
        'Publisher': 'Haskap contributors',
        'DisplayIcon': str(root / 'Haskap.exe') + ',0',
        'UninstallString': '"' + str(uninstaller) + '" /currentuser',
        'QuietUninstallString': '"' + str(uninstaller) + '" /currentuser /S',
    }
    if identity != expected:
        raise InventoryError('Registered Haskap paths or installation identity do not match the running app.')
    return {'registry': identity, 'files': files, 'uninstaller_sha256': _sha256(uninstaller)}


def recheck(root: Path, snapshot: dict, *, query=registry_identity) -> None:
    if authorize(root, query=query) != snapshot:
        raise InventoryError('The installation changed after confirmation; nothing may be removed.')


def execute(root: Path, snapshot: dict, *, query=registry_identity,
            run=subprocess.run, sleep=time.sleep, monotonic=time.monotonic,
            timeout=120, absent=registry_absent) -> None:
    """Run the fixed native uninstaller only after a fresh full identity check.

    NSIS copies itself to a temporary executable, so exit status alone is not
    completion. Require the installation directory and exact registry key to go
    away. No data folder is selected or erased by this function.
    """
    recheck(root, snapshot, query=query)
    result = run([str(root / UNINSTALLER), '/currentuser', '/S'],
                 cwd=root.parent, check=False, timeout=timeout)
    if result.returncode:
        raise InventoryError('Windows uninstall failed; local data was retained.')
    deadline = monotonic() + timeout
    while True:
        payload_present = root.exists()
        if not payload_present and absent():
            return
        if monotonic() >= deadline:
            if payload_present:
                raise InventoryError('Windows uninstall did not finish; local data was retained.')
            raise InventoryError('Windows uninstall registration remains; local data was retained.')
        sleep(0.2)