#!/usr/bin/env python3
"""Stage the canonical checkout and shared desktop adapter; never starts a backend.

With --runtime TAG (darwin-arm64 or darwin-x64) it also stages the Mac app's own Python:
python-build-standalone's relocatable CPython pinned in config/toolchains.yaml
(python_runtime), checked against its pinned sha256, with Haskap's requirements.lock
installed by the pinned uv (also checked by sha256) with --require-hashes, the OpenHands
SDK packages built offline from this checkout's pinned copy (system_upstream/openhands-sdk,
unchanged at its record's tree hash), and a RUNTIME-MANIFEST.json that
records the sha256 of every file. --verify DIR re-checks a staged or packaged runtime
against its manifest and the current pins. Only the Python standard library is used, so
any Python 3.10+ can run it; downloads go through macOS's curl (system trust store).
"""
from __future__ import annotations

import fnmatch
import hashlib
import json
import os
import platform
import shutil
import subprocess
import sys
import tarfile
import tempfile
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]
DEFAULT = Path(__file__).resolve().parent / 'staged' / 'Haskap'
RUNTIME_DEFAULT = Path(__file__).resolve().parent / 'staged' / 'runtime'
MANIFEST = 'RUNTIME-MANIFEST.json'
TAGS = ('darwin-arm64', 'darwin-x64')
WINDOWS_TAGS = ('win32-x64', 'win32-arm64')
TEXT_SUFFIXES = {'.sh', '.py', '.js', '.cjs', '.mjs', '.html', '.css', '.json',
                 '.yaml', '.yml', '.toml', '.md', '.txt', '.lock', '.svg', '.ps1',
                 '.tex', '.patch', '.diff', '.webmanifest', '.spec', '.j2'}
TEXT_NAMES = {'Dockerfile', 'LICENSE', '.dockerignore', '.gitignore', 'Makefile',
              '.upstream-sha'}


def source_bytes(path: Path) -> bytes:
    """Canonical LF text, including Windows checkouts made before .gitattributes."""
    data = path.read_bytes()
    if path.suffix in TEXT_SUFFIXES or path.name in TEXT_NAMES:
        return data.replace(b'\r\n', b'\n')
    return data
VENDORED = ('openhands-sdk', 'openhands-tools', 'openhands-workspace', 'openhands-agent-server')
# The pinned OpenHands SDK copy those packages are in (the repository keeps only its record).
SDK = 'system_upstream/openhands-sdk'


def _upstream():
    """harness/entries/upstream.py, loaded by its path (standard library only, no harness
    package import), for the pinned copies' tree hash."""
    import importlib.util
    spec = importlib.util.spec_from_file_location('haskap_upstream', ROOT / 'harness/entries/upstream.py')
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module
# What the bundled Python must import before the runtime is accepted (the launcher's check
# runs too, with this checkout as its source).
IMPORTS = ('ssl', 'sqlite3', 'lzma', 'yaml', 'pydantic', 'litellm', 'openhands.sdk', 'certifi',
           'resvg_py')


def verify_frontend(destination: Path, source: Path = ROOT) -> dict:
    """Fail packaging if Electron's interface differs from canonical Linux UI."""
    base = source / 'harness/ui'
    files = [base / 'index.html']
    for name in ('page', 'assets'):
        files.extend(p for p in sorted((base / name).rglob('*')) if p.is_file())
    digest = hashlib.sha256()
    for file in files:
        relative = file.relative_to(source)
        data = source_bytes(file)
        if (destination / relative).read_bytes() != data:
            raise ValueError('Desktop frontend differs from canonical Linux source: ' + str(relative))
        digest.update(relative.as_posix().encode() + b'\0' + hashlib.sha256(data).digest())
    return {'files': len(files), 'sha256': digest.hexdigest(), 'canonicalLinuxBytes': True}


# Source staging for every desktop package: tracked, nonignored files only, and the
# pinned upstream copies a release carries though git ignores them (the OpenHands SDK:
# harness.entries.upstream.BUNDLED), each only unchanged at its record's tree hash;
# credential-like files are refused, generated trees and the separately shipped
# developer implementations are excluded. (Previously scripts/build_macos_app.py,
# the retired Swift bundle builder.)
SKIP_PARTS = {'.git', '.venv', 'venv', 'node_modules', '__pycache__', '.pytest_cache',
              '.ruff_cache', '.mypy_cache', '.DS_Store', 'dist', 'outputs', 'haskap-data',
              '.dev-state', '.demo', '.scratch', '.ssh', '.aws', '.azure', '.kube', '.gnupg'}
SHIPPED_TESTS = {'tests/system/check_installation.py'}
PRIVATE = ('.env', '.env.*', '*.key', '*.pem', '*.p12', '*.pfx', '*id_rsa*', '*id_ed25519*',
           '.netrc', '.npmrc', '.pypirc', '.git-credentials', 'credentials.json', 'secrets.yaml')


def source_files(root: Path = ROOT) -> list[Path]:
    """Collect tracked and nonignored source only; refuse credential-like files."""
    names = subprocess.check_output(['git', '-C', str(root), 'ls-files', '-z', '--cached',
                                     '--others', '--exclude-standard']).decode().split('\0')
    # Not on Windows, whose file modes have no executable bit for the tree hash to check: a
    # Windows package's backend container fetches the copy at its first start (setup.sh),
    # which downloads its toolchains then anyway.
    if os.name != 'nt':
        names += _upstream().bundled_files(root)
    result = []
    for name in sorted(set(names)):
        if not name:
            continue
        relative = Path(name)
        # Developer implementations ship separately. Of the tests only the installation check
        # ships (Settings' check of this installation runs it, harness.runtime.system_checks);
        # the suite needs dev/tools, which never ships, so its files would only take space.
        if relative.parts and relative.parts[0] == 'dev':
            continue
        if relative.parts and relative.parts[0] == 'tests' and relative.as_posix() not in SHIPPED_TESTS:
            continue
        if relative.is_absolute() or '..' in relative.parts:
            raise ValueError('Source path leaves checkout: ' + name)
        if set(relative.parts) & SKIP_PARTS or relative.suffix in {'.pyc', '.pyo', '.zip', '.dmg', '.log'}:
            continue
        if relative.name not in {'.env.example', '.env.sample'} and any(fnmatch.fnmatch(relative.name, pattern) for pattern in PRIVATE):
            raise ValueError('Refusing credential-like source file: ' + name)
        source = root / relative
        if source.is_symlink():
            raise ValueError('Desktop source may not contain symlinks: ' + name)
        if source.is_file():
            result.append(relative)
    return result


# The Windows execution backend's source of truth is desktop/windows/backend;
# the package layout the backend expects is unchanged: scripts/desktop.py and
# desktop/{Dockerfile,entrypoint.py} (the container bakes entrypoint.py at
# /opt/haskap/desktop/entrypoint.py). The staged copy is what runs and builds,
# so the repository folder can follow the desktop/windows organization.
BACKEND_STAGING = (('desktop/windows/backend/desktop.py', 'scripts/desktop.py'),
                   ('desktop/windows/backend/Dockerfile', 'desktop/Dockerfile'),
                   ('desktop/windows/backend/entrypoint.py', 'desktop/entrypoint.py'))


def stage_source(destination: Path, root: Path = ROOT) -> int:
    """Stage the canonical checkout plus the backend files; record a revision digest."""
    files = source_files(root)
    for relative in files:
        target = destination / relative
        target.parent.mkdir(parents=True, exist_ok=True)
        target.write_bytes(source_bytes(root / relative))
        shutil.copymode(root / relative, target)
    for source_name, target_name in BACKEND_STAGING:
        source = root / source_name
        if not source.is_file():
            raise ValueError('Missing the Windows backend file: ' + source_name)
        target = destination / target_name
        target.parent.mkdir(parents=True, exist_ok=True)
        target.write_bytes(source_bytes(source))
        shutil.copymode(source, target)
    fingerprint = hashlib.sha256()
    for item in sorted(destination.rglob('*')):
        if item.is_file():
            fingerprint.update(item.relative_to(destination).as_posix().encode() + b'\0')
            fingerprint.update(hashlib.sha256(item.read_bytes()).digest())
    digest = fingerprint.hexdigest()
    (destination / 'desktop/package-revision.txt').write_bytes((digest + '\n').encode())
    dockerfile = destination / 'desktop/Dockerfile'
    dockerfile.write_bytes(dockerfile.read_bytes() + ('\nLABEL org.haskap.desktop.source="' + digest + '"\n').encode())
    return len(files)


# Returns: {"commit": the checkout's HEAD, "dirty": whether it has uncommitted changes} for
#   SOURCE-REVISION.json, so an installed app says which commit it was built from; {} when
#   ``root`` is not a git checkout or git is not there.
def _git_revision(root: Path = ROOT) -> dict:
    try:
        head = subprocess.run(['git', '-C', str(root), 'rev-parse', 'HEAD'], capture_output=True,
                              text=True, timeout=30, check=False)
        status = subprocess.run(['git', '-C', str(root), 'status', '--porcelain',
                                 '--untracked-files=no'], capture_output=True, text=True,
                                timeout=60, check=False)
    except (OSError, subprocess.TimeoutExpired):
        return {}
    commit = head.stdout.strip()
    if head.returncode != 0 or len(commit) != 40:
        return {}
    return {'commit': commit, 'dirty': bool(status.stdout.strip())}


def stage(destination: Path = DEFAULT) -> dict:
    destination = destination.resolve()
    if destination.exists():
        raise ValueError('Staging directory exists; remove only generated desktop/electron/staged before rebuilding.')
    destination.mkdir(parents=True)
    try:
        count = stage_source(destination)
        # stage_source packages the same current frontend/backend; no compiled host.
        fingerprint = hashlib.sha256()
        for source in sorted(destination.rglob('*')):
            if source.is_file():
                fingerprint.update(source.relative_to(destination).as_posix().encode() + b'\0')
                fingerprint.update(hashlib.sha256(source.read_bytes()).digest())
        manifest = {'digest': fingerprint.hexdigest(), 'sourceFiles': count,
                    'canonicalSource': 'current checkout', 'runtimeStarted': False,
                    'nativeLinux': True, 'macBackend': 'local Python process; no VM; agent isolation port pending',
                    'windowsBackend': 'existing local Docker Linux engine'}
        manifest['frontend'] = verify_frontend(destination)
        manifest.update(_git_revision())
        (destination / 'SOURCE-REVISION.json').write_text(json.dumps(manifest, indent=2) + '\n')
        return manifest
    except BaseException:
        shutil.rmtree(destination, ignore_errors=True)
        raise


# ------------------------------------------------------------------ the Mac Python runtime

def host_tag() -> str:
    """The platform tag of this Mac (the runtime is staged for the architecture it builds on)."""
    if platform.system() != 'Darwin':
        raise ValueError('The bundled Python runtime is staged on macOS only.')
    machine = platform.machine()
    tag = {'arm64': 'darwin-arm64', 'x86_64': 'darwin-x64'}.get(machine)
    if tag is None:
        raise ValueError('No pinned Python runtime for this Mac: ' + machine)
    return tag


def _scalar(text: str) -> str:
    value = text.split(' #', 1)[0].strip()
    if value[:1] in ('[', '{'):
        return ''  # a list or map: not a pin this reader takes
    if len(value) >= 2 and value[0] == value[-1] and value[0] in '"\'':
        value = value[1:-1]
    return value


def read_pin(section: str, tag: str, text: str | None = None) -> dict:
    """One declaration of config/toolchains.yaml resolved for a darwin tag, without PyYAML.

    Reads only scalar `key: value` lines at two indents (the declaration's own keys) and four
    (its `tag:` block's keys), as harness.runtime.toolchains.resolve gives them: the block's
    keys replace the base keys. A declaration with per-machine blocks but none for `tag` keeps
    no download keys (tests/installation/test_runtime_staging.py holds this to resolve()).
    """
    if text is None:
        text = (ROOT / 'config/toolchains.yaml').read_text(encoding='utf-8')
    base: dict[str, str] = {}
    own: dict[str, str] | None = None
    blocks = False
    here = block = None
    for line in text.splitlines():
        if not line.strip() or line.lstrip().startswith('#'):
            continue
        indent = len(line) - len(line.lstrip(' '))
        key, sep, rest = line.strip().partition(':')
        if not sep:
            continue
        if indent == 0:
            here = key == section
            block = None
            continue
        if not here:
            continue
        if indent == 2:
            block = None
            if key in ('aarch64', *TAGS, *WINDOWS_TAGS) and not _scalar(rest):
                blocks = True
                block = key
                if key == tag:
                    own = {}
            elif _scalar(rest):
                base[key] = _scalar(rest)
        elif indent == 4 and block == tag and own is not None and _scalar(rest):
            own[key] = _scalar(rest)
    if own is not None:
        base.update(own)
    elif blocks:
        for key in ('url', 'sha256', 'sha512', 'shasum', 'binary', 'binary_sha256', 'package'):
            base.pop(key, None)
        base['unavailable'] = f'config/toolchains.yaml pins no {tag} build of this'
    return base


def _sha256(path: Path) -> str:
    digest = hashlib.sha256()
    with open(path, 'rb') as handle:
        for block in iter(lambda: handle.read(1 << 20), b''):
            digest.update(block)
    return digest.hexdigest()


def fetch_verified(url: str, sha256: str, folder: Path) -> Path:
    """Download url with curl into folder and refuse it unless its sha256 is the pinned one."""
    if not (url.startswith('https://') and len(sha256) == 64):
        raise ValueError('Refused: no pinned https URL and sha256 for ' + url)
    name = url.rsplit('/', 1)[-1].replace('%2B', '+')
    target = folder / name
    # Windows 10+ ships curl.exe in System32 (Schannel, the system trust store).
    curl = (str(Path(os.environ.get('SystemRoot', r'C:\Windows')) / 'System32' / 'curl.exe')
            if os.name == 'nt' else '/usr/bin/curl')
    subprocess.run([curl, '--fail', '--silent', '--show-error', '--location',
                    '--proto', '=https', '--tlsv1.2', '--output', str(target), url], check=True,
                   timeout=900)
    got = _sha256(target)
    if got != sha256:
        target.unlink(missing_ok=True)
        raise ValueError(f'Refused: {name} has sha256 {got}, not the pinned {sha256}; nothing was staged.')
    return target


def _build_env(work: Path) -> dict:
    env = {'PATH': '/usr/bin:/bin:/usr/sbin:/sbin', 'HOME': str(work), 'LANG': 'C.UTF-8',
           'UV_CACHE_DIR': str(work / 'uv-cache'), 'UV_PYTHON_DOWNLOADS': 'never',
           'UV_NO_CONFIG': '1', 'PYTHONDONTWRITEBYTECODE': '1', 'TMPDIR': str(work)}
    for name in ('HTTPS_PROXY', 'https_proxy', 'NO_PROXY', 'no_proxy', 'SSL_CERT_FILE'):
        if os.environ.get(name):
            env[name] = os.environ[name]
    return env


def _files(runtime: Path) -> tuple[dict, dict]:
    files, links = {}, {}
    for item in sorted(runtime.rglob('*')):
        relative = item.relative_to(runtime).as_posix()
        if relative == MANIFEST:
            continue
        if item.is_symlink():
            links[relative] = os.readlink(item)
        elif item.is_file():
            files[relative] = _sha256(item)
    return files, links


def _tree_digest(files: dict, links: dict) -> str:
    digest = hashlib.sha256()
    for relative in sorted(files):
        digest.update(b'F\0' + relative.encode() + b'\0' + files[relative].encode() + b'\n')
    for relative in sorted(links):
        digest.update(b'L\0' + relative.encode() + b'\0' + links[relative].encode() + b'\n')
    return digest.hexdigest()


def stage_python(destination: Path = RUNTIME_DEFAULT, tag: str | None = None, source: Path = ROOT) -> dict:
    """Stage the pinned relocatable Python and Haskap's locked dependencies into destination."""
    tag = tag or host_tag()
    if tag not in TAGS:
        raise ValueError('Unknown runtime platform: ' + tag)
    destination = destination.resolve()
    if destination.exists():
        raise ValueError('Runtime staging directory exists; remove generated desktop/electron/staged first.')
    text = (source / 'config/toolchains.yaml').read_text(encoding='utf-8')
    python_pin, uv_pin = read_pin('python_runtime', tag, text), read_pin('uv', tag, text)
    for name, pin in (('python_runtime', python_pin), ('uv', uv_pin)):
        if pin.get('unavailable') or not (pin.get('url') and pin.get('sha256') and pin.get('binary')):
            raise ValueError(f'Refused: config/toolchains.yaml pins no {tag} {name}.')
    lock = source / 'requirements.lock'
    destination.mkdir(parents=True)
    try:
        with tempfile.TemporaryDirectory(prefix='haskap-runtime-') as temporary:
            work = Path(temporary)
            archive = fetch_verified(python_pin['url'], python_pin['sha256'], work)
            uv_archive = fetch_verified(uv_pin['url'], uv_pin['sha256'], work)
            with tarfile.open(archive) as tar:
                tar.extractall(destination, filter='data')
            with tarfile.open(uv_archive) as tar:
                tar.extractall(work / 'uv', filter='data')
            uv = work / 'uv' / uv_pin['binary']
            python = destination / python_pin['binary']
            if not python.is_file() or not uv.is_file():
                raise ValueError('Refused: the pinned archives do not hold the declared Python and uv.')
            bin_before = {p.name for p in (destination / 'python' / 'bin').iterdir()}
            env = _build_env(work)
            # As setup.sh does on Linux: every package against its hash in requirements.lock,
            # then the OpenHands SDK from this checkout's pinned copy, offline. --no-deps installs exactly the
            # locked set (the lock is resolved for Linux; a dependency's macOS-only extras, such
            # as screeninfo's Cython and PyObjC, are not in it and are not fetched unpinned),
            # as desktop/native-macos/runtime/bootstrap.py's `uv pip sync` does.
            common = ['--python', str(python), '--link-mode', 'copy', '--no-config',
                      '--break-system-packages']
            # uv reads these by name from the work folder (a checkout path with spaces, such
            # as one under "Application Support", is not split anywhere).
            shutil.copyfile(lock, work / 'requirements.lock')
            shutil.copyfile(source / 'config/lock-excludes.txt', work / 'lock-excludes.txt')
            sdk = _upstream()
            why = sdk.refusal(source / SDK, sdk.read_record(source / SDK)['commit'])
            if why:
                raise ValueError(f'Refused: {why} (scripts/upstream_restore.py --system openhands-sdk).')
            for name in VENDORED:
                shutil.copytree(source / SDK / name, work / 'vendored' / name,
                                ignore=shutil.ignore_patterns('__pycache__', '*.pyc', 'build',
                                                              '*.egg-info'))
            subprocess.run([str(uv), 'pip', 'install', '--quiet', *common, '--require-hashes',
                            '--no-deps', '-r', 'requirements.lock', '--excludes', 'lock-excludes.txt'],
                           check=True, env=env, cwd=work, timeout=3600)
            subprocess.run([str(uv), 'pip', 'install', '--quiet', *common, '--no-deps',
                            '--no-build-isolation', '--offline',
                            *(f'./vendored/{name}' for name in VENDORED)],
                           check=True, env=env, cwd=work, timeout=1800)
            # Console scripts uv wrote carry this build's absolute path; the app runs the
            # interpreter itself, so only the interpreter's own bin entries are kept.
            for item in (destination / 'python' / 'bin').iterdir():
                if item.name not in bin_before:
                    item.unlink()
            _prune_unused(destination / 'python' / 'lib')
            # The checks below run with -B so they leave no bytecode of their own behind.
            probe = subprocess.run([str(python), '-I', '-B', '-c',
                                    ('import importlib,json,sys\n'
                                    f'for m in {IMPORTS!r}: importlib.import_module(m)\n'
                                    'print(json.dumps(list(sys.version_info[:3])))')],
                                   env=env, cwd=work, capture_output=True, text=True, timeout=300, check=False)
            if probe.returncode != 0:
                detail = (probe.stderr.strip().splitlines() or ['no detail'])[-1]
                raise ValueError('Refused: the staged Python cannot import its packages: ' + detail)
            version = '.'.join(str(n) for n in json.loads(probe.stdout.strip().splitlines()[-1]))
            if version != python_pin.get('version'):
                raise ValueError(f'Refused: the staged Python is {version}, not the pinned {python_pin.get("version")}.')
            check = subprocess.run([str(python), '-I', '-B', str(source / 'desktop/native-macos/runtime/launcher.py'),
                                    '--check', '--source-root', str(source), '--data-root',
                                    str(work / 'data')], env=env, cwd=work, capture_output=True,
                                   text=True, timeout=300, check=False)
            report = json.loads((check.stdout.strip().splitlines() or ['{}'])[-1])
            if check.returncode != 0 or report.get('missing_packages') or not report.get('python_supported'):
                raise ValueError('Refused: the launcher check failed on the staged Python: '
                                 + json.dumps({k: report.get(k) for k in ('missing_packages', 'python_supported', 'source_valid')}))
            _compile_bytecode(python, destination / 'python' / 'lib', env=env, cwd=work)
        files, links = _files(destination)
        manifest = {
            'format': 1, 'platform': tag,
            'python': {'version': python_pin['version'], 'release': python_pin.get('release', ''),
                       'url': python_pin['url'], 'sha256': python_pin['sha256'],
                       'binary': python_pin['binary']},
            'uv': {'version': uv_pin.get('version', ''), 'url': uv_pin['url'], 'sha256': uv_pin['sha256']},
            'requirements_lock_sha256': _sha256(lock),
            'vendored': list(VENDORED),
            'files': files, 'symlinks': links, 'digest': _tree_digest(files, links),
        }
        (destination / MANIFEST).write_text(json.dumps(manifest, indent=1, sort_keys=True) + '\n')
        return {k: v for k, v in manifest.items() if k not in ('files', 'symlinks')} | {
            'fileCount': len(files), 'symlinkCount': len(links)}
    except BaseException:
        shutil.rmtree(destination, ignore_errors=True)
        raise


# Google API discovery documents for every Google service (~100 MB). Only browser-use's
# Gmail integration builds a client from them, so only Gmail's documents are kept.
DISCOVERY_KEEP = ('gmail.',)


def _prune_unused(lib: Path) -> int:
    """Remove package data the app never loads; returns the number of files removed."""
    removed = 0
    for documents in lib.glob('python3.*/site-packages/googleapiclient/discovery_cache/documents'):
        for item in documents.iterdir():
            if item.is_file() and item.suffix == '.json' and not item.name.startswith(DISCOVERY_KEEP):
                item.unlink()
                removed += 1
    return removed


SITECUSTOMIZE = (
    '# Haskap: the bundled runtime is sealed inside a signed app. Never write bytecode into it,\n'
    '# even from a child started with -I (which ignores PYTHONDONTWRITEBYTECODE).\n'
    'import sys\nsys.dont_write_bytecode = True\n'
)


def timestamp_bytecode(lib: Path) -> list[Path]:
    """Every .pyc whose header is timestamp-based (flags 0) rather than hash-based."""
    found = []
    for pyc in lib.rglob('*.pyc'):
        with pyc.open('rb') as handle:
            header = handle.read(8)
        if len(header) < 8 or int.from_bytes(header[4:8], 'little') == 0:
            found.append(pyc)
    return found


def _compile_bytecode(python: Path, lib: Path, *, env: dict, cwd: Path) -> None:
    """Compile all bytecode checked by source hash, not mtime, after every import check.

    Copying or downloading the app changes mtimes, so timestamp bytecode would be rewritten
    on first run and break the app's signature seal. Any cache written so far is removed and
    everything is compiled afresh (-f) by a compiler that itself writes nothing (-B). A
    sitecustomize.py turns bytecode writing off for every later start of this interpreter.
    """
    site = next(lib.glob('python3.*'), None)
    # Written first so it is compiled with everything else (an uncompiled one would get its
    # own cache written on the first start, before it can turn writing off).
    if site is not None and not (site / 'sitecustomize.py').exists():
        (site / 'sitecustomize.py').write_text(SITECUSTOMIZE)
    for cache in list(lib.rglob('__pycache__')):
        shutil.rmtree(cache, ignore_errors=True)
    # (-qq: a package's deliberately invalid test fixtures are skipped quietly.)
    subprocess.run([str(python), '-I', '-B', '-m', 'compileall', '-f', '-qq', '-j', '0',
                    '--invalidation-mode', 'unchecked-hash', str(lib)], env=env, cwd=cwd,
                   timeout=1800, check=False)
    stale = timestamp_bytecode(lib)
    if stale:
        raise ValueError(f'Refused: {len(stale)} bytecode files are timestamp-based, '
                         f'e.g. {stale[0].relative_to(lib)}.')


def verify_runtime(runtime: Path, source: Path | None = ROOT) -> dict:
    """Re-hash a staged or packaged runtime against its manifest (and the current pins).

    Every file must have its recorded sha256 and no file or link may be missing or added.
    With source, the manifest's Python archive digest and requirements.lock digest must also
    be the ones pinned in that checkout. Raises ValueError naming the first difference.
    """
    manifest = json.loads((runtime / MANIFEST).read_text())
    if manifest.get('format') != 1:
        raise ValueError('Unknown runtime manifest format')
    files, links = _files(runtime)
    for relative in sorted(set(manifest['files']) | set(files)):
        if manifest['files'].get(relative) != files.get(relative):
            raise ValueError('Bundled runtime file differs from its manifest: ' + relative)
    if links != manifest.get('symlinks', {}):
        raise ValueError('Bundled runtime links differ from the manifest')
    if _tree_digest(files, links) != manifest['digest']:
        raise ValueError('Bundled runtime digest differs from its manifest')
    if source is not None:
        pin = read_pin('python_runtime', manifest['platform'],
                       (source / 'config/toolchains.yaml').read_text(encoding='utf-8'))
        if pin.get('sha256') != manifest['python']['sha256'] or pin.get('url') != manifest['python']['url']:
            raise ValueError('Bundled Python is not the one config/toolchains.yaml pins for ' + manifest['platform'])
        # The Windows runtime carries the interpreter alone (no packages to lock).
        if (manifest['platform'] in TAGS
                and _sha256(source / 'requirements.lock') != manifest['requirements_lock_sha256']):
            raise ValueError('Bundled packages were installed from another requirements.lock')
    return {'platform': manifest['platform'], 'files': len(files), 'symlinks': len(links),
            'digest': manifest['digest'], 'python': manifest['python']['version']}


# ------------------------------------------------------------------ the Windows Python runtime

# What the Docker launcher (scripts/desktop.py) imports; the bundled interpreter must run them.
WINDOWS_IMPORTS = ('argparse', 'html', 'json', 'shlex', 'socket', 'ssl', 'tarfile', 'tempfile',
                   'urllib.request', 'webbrowser')


def _extract(archive: Path, destination: Path) -> None:
    with tarfile.open(archive) as tar:
        if hasattr(tarfile, 'data_filter'):
            tar.extractall(destination, filter='data')
            return
        root = destination.resolve()
        for member in tar.getmembers():
            target = (destination / member.name).resolve()
            if not (member.isfile() or member.isdir()) or root not in (target, *target.parents):
                raise ValueError('Refused: unexpected archive member ' + member.name)
        tar.extractall(destination)


def stage_windows_python(destination: Path = RUNTIME_DEFAULT, tag: str = 'win32-x64',
                         source: Path = ROOT, run_check: bool = True) -> dict:
    """Stage the pinned relocatable Python the Windows installer carries for its launcher.

    The Windows backend runs inside Docker, and its host-side launcher needs only the
    standard library, so this is python-build-standalone's interpreter with no packages:
    checked against its pinned sha256, extracted, run once (when this machine can run that
    architecture) and recorded file by file in RUNTIME-MANIFEST.json.
    """
    if tag not in WINDOWS_TAGS:
        raise ValueError('Unknown Windows runtime platform: ' + tag)
    destination = destination.resolve()
    if destination.exists():
        raise ValueError('Runtime staging directory exists; remove generated desktop/electron/staged first.')
    text = (source / 'config/toolchains.yaml').read_text(encoding='utf-8')
    pin = read_pin('python_runtime', tag, text)
    if pin.get('unavailable') or not pin.get('url') or not pin.get('binary'):
        raise ValueError('config/toolchains.yaml pins no Python runtime for ' + tag)
    destination.mkdir(parents=True)
    try:
        with tempfile.TemporaryDirectory(prefix='haskap-runtime-') as temporary:
            _extract(fetch_verified(pin['url'], pin['sha256'], Path(temporary)), destination)
        python = destination / pin['binary']
        if not python.is_file():
            raise ValueError(f'The pinned runtime has no {pin["binary"]}; nothing was staged.')
        if run_check:
            probe = ('import sys, ' + ', '.join(WINDOWS_IMPORTS) + '; '
                     'sys.exit(0 if sys.version_info[:2] == (3, 12) else 3)')
            subprocess.run([str(python), '-I', '-B', '-c', probe], check=True, timeout=120,
                           capture_output=True)
        # The NSIS inventory (desktop/windows/install_inventory.py) refuses empty folders and
        # any file added after packing, so the tree is left without either: no empty
        # directories here, and the app always runs this interpreter with -B.
        for folder in sorted((p for p in destination.rglob('*') if p.is_dir()),
                             key=lambda p: len(p.parts), reverse=True):
            if folder.name == '__pycache__' or not any(folder.iterdir()):
                shutil.rmtree(folder)
        files, links = _files(destination)
        manifest = {'format': 1, 'platform': tag,
                    'python': {'version': pin['version'], 'url': pin['url'], 'sha256': pin['sha256']},
                    'binary': pin['binary'], 'files': files, 'symlinks': links,
                    'digest': _tree_digest(files, links)}
        (destination / MANIFEST).write_text(json.dumps(manifest, indent=1) + '\n')
        return {'platform': tag, 'files': len(files), 'python': pin['version'],
                'executed': run_check, 'digest': manifest['digest']}
    except BaseException:
        shutil.rmtree(destination, ignore_errors=True)
        raise


def main(argv: list[str]) -> int:
    import argparse

    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('destination', nargs='?', type=Path, default=DEFAULT)
    parser.add_argument('--runtime', metavar='TAG', choices=TAGS,
                        help='also stage the pinned Python runtime for this Mac platform')
    parser.add_argument('--windows-runtime', metavar='TAG', choices=WINDOWS_TAGS,
                        help="also stage the pinned Python the Windows installer carries")
    parser.add_argument('--no-run-check', action='store_true',
                        help='do not execute the staged Windows interpreter (cross-architecture builds)')
    parser.add_argument('--runtime-destination', type=Path, default=RUNTIME_DEFAULT)
    parser.add_argument('--verify', type=Path, metavar='RUNTIME',
                        help='only verify a staged or packaged runtime folder')
    args = parser.parse_args(argv)
    if args.verify:
        print(json.dumps(verify_runtime(args.verify), indent=2))
        return 0
    result = {'source': stage(args.destination)}
    if args.runtime:
        result['runtime'] = stage_python(args.runtime_destination, args.runtime)
        result['runtimeVerified'] = verify_runtime(args.runtime_destination)
    elif args.windows_runtime:
        result['runtime'] = stage_windows_python(args.runtime_destination, args.windows_runtime,
                                                 run_check=not args.no_run_check)
        result['runtimeVerified'] = verify_runtime(args.runtime_destination)
    print(json.dumps(result, indent=2))
    return 0


if __name__ == '__main__':
    raise SystemExit(main(sys.argv[1:]))
