#!/usr/bin/env python3
# scripts/build_macos_app.py
# Purpose: Build the native macOS application from the canonical source without starting a VM.
# Used by: Desktop packaging CI and native app packaging tests.
"""Build Haskap's unsigned native macOS app and ZIP, without starting its VM.

Requires macOS Command Line Tools (Swift and WebKit SDK). Uses no remote
build dependency and never installs Lima, provisions Linux or calls a model.
"""
from __future__ import annotations

import argparse
import fnmatch
import hashlib
import json
import os
from pathlib import Path
import plistlib
import re
import shutil
import subprocess
import struct
import tempfile

ROOT = Path(__file__).resolve().parents[1]
SKIP_PARTS = {'.git', '.venv', 'venv', 'node_modules', '__pycache__', '.pytest_cache',
              '.ruff_cache', '.mypy_cache', '.DS_Store', 'dist', 'outputs', 'haskap-data',
              '.dev-state', '.demo', '.scratch', '.ssh', '.aws', '.azure', '.kube', '.gnupg'}
PRIVATE = ('.env', '.env.*', '*.key', '*.pem', '*.p12', '*.pfx', '*id_rsa*', '*id_ed25519*',
           '.netrc', '.npmrc', '.pypirc', '.git-credentials', 'credentials.json', 'secrets.yaml')


def source_files(root: Path = ROOT) -> list[Path]:
    """Collect tracked and nonignored source only; refuse credential-like files."""
    names = subprocess.check_output(['git', '-C', str(root), 'ls-files', '-z', '--cached',
                                     '--others', '--exclude-standard']).decode().split('\0')
    result = []
    for name in sorted(set(names)):
        if not name:
            continue
        relative = Path(name)
        # Developer implementations ship separately; tests and their isolated runner stay.
        if relative.parts and relative.parts[0] == 'dev':
            continue
        if relative.is_absolute() or '..' in relative.parts:
            raise ValueError('Source path leaves checkout: ' + name)
        if set(relative.parts) & SKIP_PARTS or relative.suffix in {'.pyc', '.pyo', '.zip', '.dmg', '.log'}:
            continue
        if relative.name not in {'.env.example', '.env.sample'} and any(fnmatch.fnmatch(relative.name, pattern) for pattern in PRIVATE):
            raise ValueError('Refusing credential-like source file: ' + name)
        source = root / relative
        if source.is_symlink():
            raise ValueError('App source may not contain symlinks: ' + name)
        if source.is_file():
            result.append(relative)
    return result


def stage_source(destination: Path, root: Path = ROOT) -> int:
    files = source_files(root)
    for relative in files:
        target = destination / relative
        target.parent.mkdir(parents=True, exist_ok=True)
        shutil.copyfile(root / relative, target)
        shutil.copymode(root / relative, target)
    # Host support came from the user's macOS distribution; the application
    # backend/frontend above always comes from the current canonical checkout.
    overlay = root / 'desktop/macos/runtime'
    for source in sorted(overlay.rglob('*')):
        if not source.is_file() or '__pycache__' in source.parts:
            continue
        target = destination / source.relative_to(overlay)
        target.parent.mkdir(parents=True, exist_ok=True)
        shutil.copyfile(source, target)
        shutil.copymode(source, target)
    (destination / 'setup-macos.sh').chmod(0o755)
    fingerprint = hashlib.sha256()
    for item in sorted(destination.rglob('*')):
        if item.is_file():
            fingerprint.update(item.relative_to(destination).as_posix().encode() + b'\0')
            fingerprint.update(hashlib.sha256(item.read_bytes()).digest())
    digest = fingerprint.hexdigest()
    (destination / 'desktop/package-revision.txt').write_text(digest + '\n')
    dockerfile = destination / 'desktop/Dockerfile'
    dockerfile.write_text(dockerfile.read_text() + '\nLABEL org.haskap.desktop.source="' + digest + '"\n')
    return len(files)


def run(args: list[str]) -> None:
    subprocess.run(args, check=True)


def build(out: Path, architectures: list[str]) -> Path:
    out = out.resolve(); out.mkdir(parents=True, exist_ok=True)
    final_app = out / 'Haskap.app'
    if final_app.exists():
        raise ValueError('Output already exists; select a new output directory: ' + str(final_app))
    staging = Path(tempfile.mkdtemp(prefix='haskap-app-stage-'))
    app = staging / 'Haskap.app'
    contents = app / 'Contents'; resources = contents / 'Resources'; binary = contents / 'MacOS'
    resources.mkdir(parents=True); binary.mkdir()
    try:
        count = stage_source(resources / 'Haskap')
        with tempfile.TemporaryDirectory(prefix='haskap-macos-') as temporary:
            scratch = Path(temporary)
            built = []
            cache = ROOT.parent / 'macos-native-cache'
            cache.mkdir(exist_ok=True)
            swift_source = resources / 'Haskap/desktop/macos/HaskapApp.swift'
            swift_hash = hashlib.sha256(swift_source.read_bytes()).hexdigest()[:16]
            for architecture in architectures:
                target = scratch / ('Haskap-' + architecture)
                cached = cache / ('Haskap-' + architecture + '-' + swift_hash)
                if cached.is_file():
                    shutil.copy2(cached, target)
                else:
                    run(['xcrun', 'swiftc', '-swift-version', '5', '-parse-as-library', '-O', '-target', architecture + '-apple-macosx12.0',
                         '-module-cache-path', str(cache / 'module-cache'), '-framework', 'AppKit', '-framework', 'WebKit',
                         str(swift_source), '-o', str(target)])
                    shutil.copy2(target, cached)
                built.append(target)
            if len(built) == 1:
                shutil.copy2(built[0], binary / 'Haskap')
            else:
                run(['xcrun', 'lipo', '-create', *map(str, built), '-output', str(binary / 'Haskap')])
            (binary / 'Haskap').chmod(0o755)
            # Modern ICNS accepts PNG records. Write its documented chunk
            # container directly; some headless hosts reject valid iconsets.
            records = []
            for size, tag in [(128, b'ic07'), (256, b'ic08'), (512, b'ic09'), (1024, b'ic10')]:
                png = scratch / ('icon-' + str(size) + '.png')
                run(['sips', '-z', str(size), str(size), str(ROOT / 'harness/ui/assets/icon-512.png'), '--out', str(png)])
                data = png.read_bytes()
                records.append(tag + struct.pack('>I', len(data) + 8) + data)
            payload = b''.join(records)
            (resources / 'Haskap.icns').write_bytes(b'icns' + struct.pack('>I', len(payload) + 8) + payload)
        package_version = re.search(r'^version\s*=\s*"([^"]+)"', (ROOT / 'pyproject.toml').read_text(), re.MULTILINE).group(1)
        version = re.match(r'\d+\.\d+\.\d+', package_version).group(0)
        info = {'CFBundleName': 'Haskap', 'CFBundleDisplayName': 'Haskap', 'CFBundleIdentifier': 'org.haskap.desktop',
                'CFBundleExecutable': 'Haskap', 'CFBundlePackageType': 'APPL', 'CFBundleIconFile': 'Haskap.icns',
                'CFBundleShortVersionString': version, 'CFBundleVersion': '1', 'LSMinimumSystemVersion': '12.0',
                'NSHighResolutionCapable': True,
                'NSAppTransportSecurity': {'NSAllowsLocalNetworking': True}}
        with (contents / 'Info.plist').open('wb') as target:
            plistlib.dump(info, target)
        # Ad-hoc signing permits local execution; this is not Developer ID
        # signing or notarization. No identity or signing credential is used.
        # This newly generated app must not inherit source-download Finder
        # metadata. The operation is scoped to this build product only.
        run(['xattr', '-cr', str(app)])
        run(['codesign', '--force', '--sign', '-', '--timestamp=none', str(app)])
        run(['codesign', '--verify', '--strict', str(app)])
        run(['ditto', '--norsrc', '--noextattr', str(app), str(final_app)])
        revision = subprocess.check_output(['git', '-C', str(ROOT), 'rev-parse', 'HEAD'], text=True).strip()
        manifest = {'app': 'Haskap.app', 'packageVersion': package_version, 'revision': revision, 'architectures': architectures, 'sourceFiles': count,
                    'developerIDSigned': False, 'notarized': False, 'runtimeProvisioned': False,
                    'buildIncludesWorkingTreeChanges': True}
        (out / 'BUILD-INFO.json').write_text(json.dumps(manifest, indent=2) + '\n')
        archive = out / 'Haskap-Mac.app.zip'
        run(['ditto', '-c', '-k', '--norsrc', '--noextattr', '--keepParent', str(app), str(archive)])
        digest = hashlib.sha256(archive.read_bytes()).hexdigest()
        (out / (archive.name + '.sha256')).write_text(digest + '  ' + archive.name + '\n')
        return archive
    except BaseException:
        shutil.rmtree(final_app, ignore_errors=True)
        raise
    finally:
        shutil.rmtree(staging, ignore_errors=True)


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--out', type=Path, required=True)
    parser.add_argument('--arch', action='append', choices=['arm64', 'x86_64'], help='Defaults to both Mac architectures.')
    args = parser.parse_args()
    print(build(args.out, args.arch or ['arm64', 'x86_64']))


if __name__ == '__main__':
    main()
