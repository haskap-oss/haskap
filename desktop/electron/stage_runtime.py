#!/usr/bin/env python3
"""Stage the canonical checkout and shared desktop adapter; never starts a backend.

With --runtime TAG (darwin-arm64 or darwin-x64) it also stages the Mac app's own Python, and
with --windows-runtime TAG (win32-x64 or win32-arm64) the Windows installer's:
python-build-standalone's relocatable CPython pinned in config/toolchains.yaml
(python_runtime), checked against its pinned sha256, with Haskap's requirements.lock
installed by the pinned uv (also checked by sha256) with --require-hashes, and a
RUNTIME-MANIFEST.json that records the sha256 of every file. --verify DIR re-checks a staged
or packaged runtime against its manifest and the current pins. Only the Python standard library is used, so
any Python 3.10+ can run it; downloads go through the system's curl (its trust store).
Used by: desktop/electron/build.cjs (every package), desktop/native-macos/runtime/bootstrap.py
(the pin reader and verified download), tests/installation/test_runtime_staging.py.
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
import zipfile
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
# What the bundled Python must import before the runtime is accepted (the launcher's check
# runs too, with this checkout as its source).
IMPORTS = ('ssl', 'sqlite3', 'lzma', 'yaml', 'pydantic', 'litellm', 'certifi', 'resvg_py')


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


# Source staging for every desktop package: tracked, nonignored files only;
# credential-like files are refused, generated trees and the separately shipped
# developer implementations are excluded. (Previously scripts/build_macos_app.py,
# the retired Swift bundle builder.)
SKIP_PARTS = {'.git', '.venv', 'venv', 'node_modules', '__pycache__', '.pytest_cache',
              '.ruff_cache', '.mypy_cache', '.DS_Store', 'dist', 'outputs', 'haskap-data',
              '.dev-state', '.demo', '.scratch', '.ssh', '.aws', '.azure', '.kube', '.gnupg'}
SHIPPED_TESTS = {'tests/system/check_installation.py'}
# Of scripts/ only these ship: Settings' installation check runs run_tests.py
# (harness.runtime.system_checks, with its timings seed), and install refusals name
# upstream_restore.py as the way to fetch a pinned source. The rest are maintainer
# tools (mirror, sizes, snapshots, live probes) nothing in the app invokes.
SHIPPED_SCRIPTS = {'scripts/run_tests.py', 'scripts/test_timings_seed.json',
                   'scripts/upstream_restore.py'}
# Files the app never reads, left out of every package (about 3.4 MB of the 78 MB
# staged): the translated and test-suite docs (the help agent reads English docs/
# only, harness.haskap_agents.helper LEFT_OUT); an extraction's build inputs (the
# runtime reads only its *.agentspec.json and fidelity-report.json,
# harness.host.extracted); the README's logo PNG (icons render from the SVG,
# harness.ui.brand); Electron's own tests and lockfile (packaging runs from the
# checkout, the staged copy is never npm-installed); adapters' *.in compile inputs
# (installs use the hashed *.lock beside them); and repository furniture
# (.github/, TO-DO, agent instructions, the suite's conftest).
NOT_SHIPPED = {'assets/haskap-oss.png', 'desktop/electron/package-lock.json',
               'TO-DO.md', 'conftest.py', 'AGENTS.md', 'CLAUDE.md'}


def _not_shipped(relative: Path) -> bool:
    """Whether ``relative`` is tracked source the staged app never reads (above)."""
    posix = relative.as_posix()
    parts = relative.parts
    if posix in NOT_SHIPPED or parts[0] == '.github':
        return True
    if parts[:2] in (('docs', 'i18n'), ('docs', 'testing')):
        return True
    if parts[:3] == ('desktop', 'electron', 'test'):
        return True
    if parts[0] == 'scripts':
        return posix not in SHIPPED_SCRIPTS
    if parts[0] == 'adapters' and relative.suffix == '.in':
        return True
    if len(parts) > 3 and parts[0] == 'adapters' and parts[2] == 'extraction':
        return not (relative.name.endswith('.agentspec.json')
                    or relative.name == 'fidelity-report.json')
    return False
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
        # Developer implementations ship separately. Of the tests only the installation check
        # ships (Settings' check of this installation runs it, harness.runtime.system_checks);
        # the suite needs dev/tools, which never ships, so its files would only take space.
        if relative.parts and relative.parts[0] == 'dev':
            continue
        if relative.parts and relative.parts[0] == 'tests' and relative.as_posix() not in SHIPPED_TESTS:
            continue
        # The development lock (ruff, the KeyGate tests' clients) is for developing
        # Haskap; the packages install from requirements.lock alone.
        if _not_shipped(relative) or relative.as_posix() == 'requirements-dev.lock':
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
                    'windowsBackend': 'local Python process in AppContainer sandboxes; no Docker, WSL or VM'}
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


# Returns: The plain environment uv and the staged interpreter run in while staging: system
#   folders only on PATH, home, temp and uv's cache inside the work folder, no uv config and no
#   Python downloads, plus the proxy and certificate variables a download may need. On Windows
#   also SystemRoot (Winsock and Python's random need it) and the profile folders, all in work.
def _build_env(work: Path) -> dict:
    env = {'PATH': '/usr/bin:/bin:/usr/sbin:/sbin', 'HOME': str(work), 'LANG': 'C.UTF-8',
           'UV_CACHE_DIR': str(work / 'uv-cache'), 'UV_PYTHON_DOWNLOADS': 'never',
           'UV_NO_CONFIG': '1', 'PYTHONDONTWRITEBYTECODE': '1', 'TMPDIR': str(work)}
    if os.name == 'nt':
        system = os.environ.get('SystemRoot', r'C:\Windows')
        env.update({'SystemRoot': system, 'PATH': system + r'\System32;' + system,
                    'TEMP': str(work), 'TMP': str(work), 'USERPROFILE': str(work),
                    'APPDATA': str(work), 'LOCALAPPDATA': str(work)})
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
            # As setup.sh does on Linux: every package against its hash in requirements.lock.
            # --no-deps installs exactly the locked set (the lock is resolved for Linux; a
            # dependency's macOS-only requirements are not in it and are not fetched unpinned),
            # as desktop/native-macos/runtime/bootstrap.py's `uv pip sync` does.
            common = ['--python', str(python), '--link-mode', 'copy', '--no-config',
                      '--break-system-packages']
            # uv reads the lock by name from the work folder (a checkout path with spaces, such
            # as one under "Application Support", is not split anywhere).
            shutil.copyfile(lock, work / 'requirements.lock')
            subprocess.run([str(uv), 'pip', 'install', '--quiet', *common, '--require-hashes',
                            '--no-deps', '-r', 'requirements.lock'],
                           check=True, env=env, cwd=work, timeout=3600)
            # Console scripts uv wrote carry this build's absolute path; the app runs the
            # interpreter itself, so only the interpreter's own bin entries are kept.
            for item in (destination / 'python' / 'bin').iterdir():
                if item.name not in bin_before:
                    item.unlink()
            _check_staged(python, python_pin.get('version'),
                          source / 'desktop/native-macos/runtime/launcher.py', source, env, work)
            _compile_bytecode(python, destination / 'python' / 'lib', env=env, cwd=work)
        files, links = _files(destination)
        manifest = {
            'format': 1, 'platform': tag,
            'python': {'version': python_pin['version'], 'release': python_pin.get('release', ''),
                       'url': python_pin['url'], 'sha256': python_pin['sha256'],
                       'binary': python_pin['binary']},
            'uv': {'version': uv_pin.get('version', ''), 'url': uv_pin['url'], 'sha256': uv_pin['sha256']},
            'requirements_lock_sha256': _sha256(lock),
            'files': files, 'symlinks': links, 'digest': _tree_digest(files, links),
        }
        (destination / MANIFEST).write_text(json.dumps(manifest, indent=1, sort_keys=True) + '\n')
        return {k: v for k, v in manifest.items() if k not in ('files', 'symlinks')} | {
            'fileCount': len(files), 'symlinkCount': len(links)}
    except BaseException:
        shutil.rmtree(destination, ignore_errors=True)
        raise


# Runs the staged interpreter once before it is accepted: it imports IMPORTS, is the pinned
# version, and the platform's local API launcher (--check, read-only, with this checkout as its
# source) finds every package it needs.
# Errors: ValueError naming what failed; nothing is accepted after one.
def _check_staged(python: Path, version_pinned: str | None, launcher: Path, source: Path,
                  env: dict, work: Path) -> None:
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
    if version != version_pinned:
        raise ValueError(f'Refused: the staged Python is {version}, not the pinned {version_pinned}.')
    check = subprocess.run([str(python), '-I', '-B', str(launcher), '--check', '--source-root',
                            str(source), '--data-root', str(work / 'data')], env=env, cwd=work,
                           capture_output=True, text=True, timeout=300, check=False)
    report = json.loads((check.stdout.strip().splitlines() or ['{}'])[-1])
    if check.returncode != 0 or report.get('missing_packages') or not report.get('python_supported'):
        raise ValueError('Refused: the launcher check failed on the staged Python: '
                         + json.dumps({k: report.get(k) for k in ('missing_packages', 'python_supported', 'source_valid')}))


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


def _compile_bytecode(python: Path, lib: Path, *, env: dict, cwd: Path,
                      site: Path | None = None) -> None:
    """Compile all bytecode checked by source hash, not mtime, after every import check.

    Copying or downloading the app changes mtimes, so timestamp bytecode would be rewritten
    on first run and break the app's signature seal (on Windows, the installer's removal
    inventory, which refuses any file added after packing). Any cache written so far is
    removed and everything is compiled afresh (-f) by a compiler that itself writes nothing
    (-B). A sitecustomize.py in site, the standard library's folder (lib/python3.12 on a Mac,
    Lib itself on Windows), turns bytecode writing off for every later start of this interpreter.
    """
    site = site or next(lib.glob('python3.*'), None)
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
        pin = read_pin('python_runtime', WINDOWS_PINS.get(manifest['platform'], manifest['platform']),
                       (source / 'config/toolchains.yaml').read_text(encoding='utf-8'))
        if pin.get('sha256') != manifest['python']['sha256'] or pin.get('url') != manifest['python']['url']:
            raise ValueError('Bundled Python is not the one config/toolchains.yaml pins for ' + manifest['platform'])
        if _sha256(source / 'requirements.lock') != manifest['requirements_lock_sha256']:
            raise ValueError('Bundled packages were installed from another requirements.lock')
    return {'platform': manifest['platform'], 'files': len(files), 'symlinks': len(links),
            'digest': manifest['digest'], 'python': manifest['python']['version']}


# ------------------------------------------------------------------ the Windows Python runtime

# The python_runtime pin each Windows installer carries. cryptography, fastuuid, litellm and
# tiktoken (all in requirements.lock) publish no wheel for Windows on Arm, so the ARM64
# installer carries the x64 interpreter and the x64 wheels, which Windows 11 on Arm runs through
# its own x64 emulation; the app's sandbox check at every start still decides whether agents run.
WINDOWS_PINS = {'win32-x64': 'win32-x64', 'win32-arm64': 'win32-x64'}
# The build computer's machine name (platform.machine()) to its tag: uv runs on it.
WINDOWS_HOSTS = {'AMD64': 'win32-x64', 'ARM64': 'win32-arm64'}


# Returns: The tag of this Windows PC, whose pinned uv installs the packages.
# Errors: ValueError off Windows or on a machine with no pinned uv.
def windows_host_tag() -> str:
    if os.name != 'nt':
        raise ValueError('The Windows Python runtime is staged on Windows only (it runs the staged interpreter).')
    tag = WINDOWS_HOSTS.get(platform.machine().upper())
    if tag is None:
        raise ValueError('No pinned uv for this Windows PC: ' + platform.machine())
    return tag


# Unpacks a pinned tar archive into destination, refusing links and paths that leave it.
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


# Unpacks the pinned uv's zip (Windows' uv ships as one) into destination, refusing any member
# whose path would leave it.
def _unzip(archive: Path, destination: Path) -> None:
    root = destination.resolve()
    with zipfile.ZipFile(archive) as bundle:
        for name in bundle.namelist():
            target = (destination / name).resolve()
            if root not in (target, *target.parents):
                raise ValueError('Refused: unexpected archive member ' + name)
        bundle.extractall(destination)


def stage_windows_python(destination: Path = RUNTIME_DEFAULT, tag: str = 'win32-x64',
                         source: Path = ROOT) -> dict:
    """Stage the pinned Python and locked packages the Windows installer carries.

    Haskap's native Windows backend (desktop/native-windows/runtime/launcher.py) runs on it, as
    the Mac app's local API runs on its own, so nobody installs Python, Docker, WSL or a VM:
    python-build-standalone's interpreter checked against its pinned sha256, requirements.lock
    installed into it by the pinned uv with --require-hashes and wheels only (nothing is built),
    run once to import its packages and pass the launcher's check, its bytecode compiled checked
    by hash, and every file recorded in RUNTIME-MANIFEST.json. Staged on a Windows PC, x64 or
    Arm (the x64 interpreter runs on both).
    """
    if tag not in WINDOWS_TAGS:
        raise ValueError('Unknown Windows runtime platform: ' + tag)
    destination = destination.resolve()
    if destination.exists():
        raise ValueError('Runtime staging directory exists; remove generated desktop/electron/staged first.')
    host = windows_host_tag()
    text = (source / 'config/toolchains.yaml').read_text(encoding='utf-8')
    python_pin, uv_pin = read_pin('python_runtime', WINDOWS_PINS[tag], text), read_pin('uv', host, text)
    for name, pin in (('python_runtime', python_pin), ('uv', uv_pin)):
        if pin.get('unavailable') or not (pin.get('url') and pin.get('sha256') and pin.get('binary')):
            raise ValueError(f'Refused: config/toolchains.yaml pins no {name} for {tag}.')
    lock = source / 'requirements.lock'
    destination.mkdir(parents=True)
    try:
        with tempfile.TemporaryDirectory(prefix='haskap-runtime-') as temporary:
            work = Path(temporary)
            _extract(fetch_verified(python_pin['url'], python_pin['sha256'], work), destination)
            _unzip(fetch_verified(uv_pin['url'], uv_pin['sha256'], work), work / 'uv')
            uv = work / 'uv' / uv_pin['binary']
            python = destination / python_pin['binary']
            if not python.is_file() or not uv.is_file():
                raise ValueError('Refused: the pinned archives do not hold the declared Python and uv.')
            scripts = python.parent / 'Scripts'
            scripts_before = {p.name for p in scripts.iterdir()} if scripts.is_dir() else None
            env = _build_env(work)
            shutil.copyfile(lock, work / 'requirements.lock')
            # As setup.ps1 installs it: exactly the locked set, each against its hash. Wheels
            # only: a package that would have to be built from source is refused, not compiled.
            subprocess.run([str(uv), 'pip', 'install', '--quiet', '--python', str(python),
                            '--link-mode', 'copy', '--no-config', '--break-system-packages',
                            '--require-hashes', '--no-deps', '--only-binary', ':all:',
                            '-r', 'requirements.lock'], check=True, env=env, cwd=work, timeout=3600)
            # Console scripts uv wrote carry this build's absolute path; the app runs the
            # interpreter itself, so only what the interpreter shipped in Scripts is kept.
            if scripts.is_dir():
                if scripts_before is None:
                    shutil.rmtree(scripts)
                else:
                    for item in scripts.iterdir():
                        if item.name not in scripts_before:
                            item.unlink()
            # The launcher's check without the sandbox probe: staging never makes AppContainers.
            _check_staged(python, python_pin.get('version'),
                          source / 'desktop/native-windows/runtime/launcher.py', source,
                          {**env, 'HASKAP_NATIVE_WORKFLOWS': '0'}, work)
            lib = python.parent / 'Lib'
            _compile_bytecode(python, lib, env=env, cwd=work, site=lib)
        # The NSIS inventory (desktop/windows/install_inventory.py) refuses empty folders and
        # any file added after packing, so the tree has no empty folder, and the app always
        # runs this interpreter with -B over the bytecode compiled above.
        for folder in sorted((p for p in destination.rglob('*') if p.is_dir()),
                             key=lambda p: len(p.parts), reverse=True):
            if not any(folder.iterdir()):
                folder.rmdir()
        files, links = _files(destination)
        manifest = {
            'format': 1, 'platform': tag,
            'python': {'version': python_pin['version'], 'release': python_pin.get('release', ''),
                       'url': python_pin['url'], 'sha256': python_pin['sha256'],
                       'binary': python_pin['binary']},
            'uv': {'version': uv_pin.get('version', ''), 'url': uv_pin['url'], 'sha256': uv_pin['sha256']},
            'requirements_lock_sha256': _sha256(lock),
            'files': files, 'symlinks': links, 'digest': _tree_digest(files, links),
        }
        (destination / MANIFEST).write_text(json.dumps(manifest, indent=1, sort_keys=True) + '\n')
        return {k: v for k, v in manifest.items() if k not in ('files', 'symlinks')} | {
            'fileCount': len(files), 'symlinkCount': len(links)}
    except BaseException:
        shutil.rmtree(destination, ignore_errors=True)
        raise


# Stages the source and, when asked, one platform's Python runtime, then prints the result
# as JSON; --verify only re-checks a staged or packaged runtime.
def main(argv: list[str]) -> int:
    import argparse

    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('destination', nargs='?', type=Path, default=DEFAULT)
    parser.add_argument('--runtime', metavar='TAG', choices=TAGS,
                        help='also stage the pinned Python runtime for this Mac platform')
    parser.add_argument('--windows-runtime', metavar='TAG', choices=WINDOWS_TAGS,
                        help="also stage the pinned Python and packages the Windows installer carries")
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
        result['runtime'] = stage_windows_python(args.runtime_destination, args.windows_runtime)
        result['runtimeVerified'] = verify_runtime(args.runtime_destination)
    print(json.dumps(result, indent=2))
    return 0


if __name__ == '__main__':
    raise SystemExit(main(sys.argv[1:]))
