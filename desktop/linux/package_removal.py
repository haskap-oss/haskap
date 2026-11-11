"""Remove only the dpkg-owned Haskap package through native authorization.

No privileged Python or downloaded helper is executed. pkexec receives the fixed
system dpkg executable and fixed package name; dpkg retains unrelated files.
"""
from __future__ import annotations

import hashlib
import os
import re
import stat
import subprocess
from pathlib import Path

PACKAGE = 'haskap-desktop'
QUERY = '/usr/bin/dpkg-query'
DPKG = '/usr/bin/dpkg'
PKEXEC = '/usr/bin/pkexec'


class PackageRemovalError(RuntimeError):
    pass


def _system_tool(path: str) -> None:
    target = Path(path)
    for candidate in (target, *target.parents):
        info = candidate.stat()
        if info.st_uid != 0 or info.st_mode & (stat.S_IWGRP | stat.S_IWOTH):
            raise PackageRemovalError('Unsafe system package-manager tool: ' + path)
    if not target.is_file() or not os.access(target, os.X_OK):
        raise PackageRemovalError('Missing system package-manager tool: ' + path)


def _query(args, run):
    result = run([QUERY, *args], capture_output=True, text=True,
                 check=False, timeout=30)
    if result.returncode:
        raise PackageRemovalError('Could not verify the exact installed Haskap package.')
    return result.stdout.strip()


def authorize(executable: Path, *, run=subprocess.run, tool_check=_system_tool) -> dict:
    if not executable.is_absolute() or executable.is_symlink():
        raise PackageRemovalError('The running package executable must be an absolute regular file.')
    for tool in (QUERY, DPKG, PKEXEC):
        tool_check(tool)
    identity = _query(['-W', '-f=${Package}\t${Version}\t${Status}', PACKAGE], run)
    fields = identity.split('\t')
    if (len(fields) != 3 or fields[0] != PACKAGE or fields[2] != 'install ok installed'
            or not re.fullmatch(r'[0-9][0-9A-Za-z.+:~\-]*', fields[1])):
        raise PackageRemovalError('The installed package identity is not Haskap.')
    owner = _query(['-S', str(executable)], run)
    if owner != PACKAGE + ': ' + str(executable):
        raise PackageRemovalError('The running executable is not owned exclusively by Haskap.')
    info = executable.stat()
    if not stat.S_ISREG(info.st_mode) or info.st_uid != 0 or info.st_mode & 0o022:
        raise PackageRemovalError('Unsafe installed Haskap executable ownership or mode.')
    digest = hashlib.sha256()
    with executable.open('rb') as stream:
        for chunk in iter(lambda: stream.read(1024 * 1024), b''):
            digest.update(chunk)
    return {'package': identity, 'executable': str(executable),
            'sha256': digest.hexdigest()}


def execute(executable: Path, snapshot: dict, *, run=subprocess.run,
            tool_check=_system_tool) -> None:
    if authorize(executable, run=run, tool_check=tool_check) != snapshot:
        raise PackageRemovalError('The installed Haskap package changed after confirmation.')
    result = run([PKEXEC, DPKG, '--remove', PACKAGE],
                 capture_output=True, text=True, check=False, timeout=180)
    if result.returncode:
        raise PackageRemovalError('Package removal was cancelled or failed; local data was retained.')
    result = run([QUERY, '-W', '-f=${Status}', PACKAGE],
                 capture_output=True, text=True, check=False, timeout=30)
    if result.returncode not in (0, 1) or (result.returncode == 0 and result.stdout.strip() not in (
            'deinstall ok config-files', 'unknown ok not-installed', 'deinstall ok not-installed')):
        raise PackageRemovalError('Haskap package removal is unconfirmed; local data was retained.')
    if executable.exists():
        raise PackageRemovalError('The Haskap executable remains; local data was retained.')