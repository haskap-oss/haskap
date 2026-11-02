#!/usr/bin/env python3
# dev/build_package.py
# Purpose: Build a deterministic optional developer-tools overlay archive.
# Used by: Desktop packaging CI and developers; never starts Haskap.
"""Build the optional developer-tools ZIP beside, rather than inside, app installers."""
from __future__ import annotations

import argparse
import fnmatch
import hashlib
import json
import os
from pathlib import Path
import subprocess
import tomllib
import zipfile

ROOT = Path(__file__).resolve().parents[1]
PRIVATE = ('.env', '.env.*', '*.key', '*.pem', '*.p12', '*.pfx', '*id_rsa*', '*id_ed25519*',
           '.netrc', '.npmrc', '.pypirc', '.git-credentials', 'credentials.json', 'secrets.yaml')


def files(root: Path = ROOT) -> list[Path]:
    names = subprocess.check_output(['git', '-C', str(root), 'ls-files', '-z', '--cached',
                                     '--others', '--exclude-standard']).decode().split('\0')
    result = []
    for name in sorted(set(names)):
        if not name:
            continue
        relative = Path(name)
        if relative.is_absolute() or '..' in relative.parts:
            raise ValueError('Developer path leaves checkout: ' + name)
        if relative.parts[0] != 'dev':
            continue
        if set(relative.parts) & {'__pycache__', 'node_modules', '.venv', '.pytest_cache', 'results'}:
            continue
        if relative.suffix in {'.pyc', '.zip', '.log'}:
            continue
        if any(fnmatch.fnmatch(relative.name, pattern) for pattern in PRIVATE):
            raise ValueError('Developer package refuses credential-like files: ' + name)
        source = root / relative
        if source.is_symlink():
            raise ValueError('Developer package refuses symlinks: ' + name)
        if source.is_file():
            result.append(relative)
    return result


def build(out: Path, root: Path = ROOT) -> Path:
    version = tomllib.loads((root / 'pyproject.toml').read_text())['project']['version']
    revision = subprocess.check_output(['git', '-C', str(root), 'rev-parse', 'HEAD'], text=True).strip()
    selected = files(root)
    out.mkdir(parents=True, exist_ok=True)
    archive = out / ('Haskap-DeveloperTools-' + version + '.zip')
    entries = []
    with zipfile.ZipFile(archive, 'w', compression=zipfile.ZIP_DEFLATED, compresslevel=9) as package:
        for relative in selected:
            data = (root / relative).read_bytes()
            info = zipfile.ZipInfo(relative.as_posix(), (2026, 1, 1, 0, 0, 0))
            info.compress_type = zipfile.ZIP_DEFLATED
            info.create_system = 3
            mode = 0o755 if os.stat(root / relative).st_mode & 0o111 else 0o644
            info.external_attr = (0o100000 | mode) << 16
            package.writestr(info, data)
            entries.append({'path': relative.as_posix(), 'sha256': hashlib.sha256(data).hexdigest()})
    digest = hashlib.sha256(archive.read_bytes()).hexdigest()
    archive.with_suffix('.zip.sha256').write_text(digest + '  ' + archive.name + '\n')
    archive.with_suffix('.manifest.json').write_text(json.dumps({
        'version': version, 'sourceRevision': revision,
        'includesWorkingTreeChanges': bool(subprocess.check_output(
            ['git', '-C', str(root), 'status', '--porcelain', '--', 'dev'], text=True).strip()),
        'install': 'Copy dev/ into the matching Haskap source folder; app users can use the full source checkout.',
        'files': entries}, indent=2) + '\n')
    return archive


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--out', type=Path, required=True)
    args = parser.parse_args()
    print(build(args.out.resolve()))


if __name__ == '__main__':
    main()
