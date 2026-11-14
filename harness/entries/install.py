# harness/entries/install.py
# Purpose: Installs a catalog entry exactly as pinned, never anything newer: its upstream
#   source checked unchanged (tree hash), then its dependencies from the adapter's
#   hash-locked lockfile into an environment of its own, or its pinned binary through the
#   existing toolchain installer. One table of methods (METHODS) instead of a hand-written
#   installer per tool.
# Used by: harness.cli (`harness entries install`), harness.entries.run (the installed
#   environment an entry runs from), tests/entries.
#
# An installation lives in toolchains.install_root()/entries/<id>/<commit12>-<lock12>/
# with a marker naming exactly what it holds; it is never updated in place. A different
# pin is a different folder. Nothing here runs an install script: pip installs wheels
# only (--only-binary :all:, --require-hashes, --no-deps), npm ci runs with
# --ignore-scripts.

from __future__ import annotations

import hashlib
import json
import shutil
import subprocess
import sys
import tempfile
from pathlib import Path

from harness.entries.registry import Entry
from harness.runtime import toolchains
from harness.runtime.run_env import subprocess_env
from harness.runtime.toolchain_install import INSTALLERS, InstallError, npm_ci

MARKER = ".haskap-entry.json"

# The pinned binaries an entry may run, by the toolchain installer's name, and how to find
# each installed copy (None: not installed).
BINARIES = {
    "codex": toolchains.codex,
    "kimi-code": toolchains.kimi_code,
    "claude-code": toolchains.claude_code,
}


def _refuse(message: str):
    raise InstallError(message)


# Returns: The sha256 of the entry's lockfile ("" for a binary entry).
def lock_sha256(entry: Entry) -> str:
    lock = entry.manifest.install.lockfile
    if not lock:
        return ""
    return hashlib.sha256((entry.adapter_dir / lock).read_bytes()).hexdigest()


# Returns: The folder this pin of ``entry`` installs into.
def install_dir(entry: Entry) -> Path:
    lock = lock_sha256(entry)
    name = entry.manifest.upstream.commit[:12] + (f"-{lock[:12]}" if lock else "")
    return toolchains.install_root() / "entries" / entry.id / name


# Returns: What the marker of an installation of ``entry`` must say.
def _marker(entry: Entry) -> dict:
    return {"id": entry.id, "commit": entry.manifest.upstream.commit,
            "method": entry.manifest.install.method, "lockfile_sha256": lock_sha256(entry)}


# Returns: The installation of ``entry`` as pinned (its folder), or None when it is not
#   installed or what is there was installed for another pin.
def installed(entry: Entry) -> Path | None:
    m = entry.manifest.install
    if m.method == "binary":
        found = BINARIES[m.toolchain]()
        return Path(found["home"]) if found else None
    dest = install_dir(entry)
    try:
        marker = json.loads((dest / MARKER).read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return None
    return dest if marker == _marker(entry) else None


# Returns: The prefix of the interpreter an installation's environment runs on (the
#   ``home`` its venv/pyvenv.cfg records, one level up, as recorded: the environment's
#   python links to that path, which may itself be a link); None for an installation
#   without a Python environment. Its jail must be able to read it: the environment's own
#   python is a link to it.
def interpreter_root(installed_dir: Path) -> Path | None:
    cfg = Path(installed_dir) / "venv" / "pyvenv.cfg"
    try:
        lines = cfg.read_text(encoding="utf-8").splitlines()
    except OSError:
        return None
    for line in lines:
        key, _, value = line.partition("=")
        if key.strip() == "home" and value.strip():
            return Path(value.strip()).parent
    return None


# Installs ``entry`` unless it is installed as pinned.
# Returns: A line for the person.
# Errors: InstallError when the upstream copy is not the pinned commit unchanged, the
#   method's tool is missing, or the installer fails; OSError and
#   subprocess.TimeoutExpired propagate.
# Side effects: Network access for the dependencies (PyPI or the npm registry), none for
#   the source, which is the checkout's own copy.
def install(entry: Entry, *, index_url: str = "") -> str:
    why = entry.source_refusal()
    if why:
        _refuse(f"refused: {why}")
    m = entry.manifest.install
    if m.method == "binary" and m.toolchain not in BINARIES:
        _refuse(f"refused: no pinned binary toolchain named {m.toolchain!r}")
    if installed(entry) is not None:
        return f"{entry.manifest.name} is installed as pinned"
    return METHODS[m.method](entry, index_url=index_url)


# Returns: The interpreter to build an entry's environment from for ``version`` ("3.12"):
#   Haskap's own, pinned Python when it is that version (no lookup, nothing downloaded),
#   else the version string for uv to resolve among the Pythons it already has.
def python_for(version: str) -> str:
    if version == f"{sys.version_info.major}.{sys.version_info.minor}":
        own = Path(sys.base_prefix) / "bin" / f"python{version}"
        if own.is_file():
            return str(own)
    return version


def _pip_venv(entry: Entry, *, index_url: str = "") -> str:
    m = entry.manifest.install
    uv = toolchains.uv()
    if uv is None:
        _refuse("refused: the pinned uv is not installed (./setup.sh installs it)")
    dest = install_dir(entry)
    dest.parent.mkdir(parents=True, exist_ok=True)
    lock = entry.adapter_dir / m.lockfile
    with tempfile.TemporaryDirectory(dir=dest.parent) as tmp:
        work = Path(tmp) / "env"
        # The person's HOME stays, so uv finds the Python versions it already manages
        # instead of downloading one; its cache and configuration do not apply.
        base = {"PATH": "/usr/bin:/bin", "HOME": str(Path.home()),
                "UV_CACHE_DIR": str(Path(tmp) / "uv-cache"),
                "UV_NO_CONFIG": "1", "UV_PYTHON_DOWNLOADS": "never"}

        def uv_run(*args: str) -> None:
            proc = subprocess.run([str(uv), *args],
                                  env=subprocess_env(base, harness_tools=False),
                                  capture_output=True, text=True, timeout=1800, check=False)
            if proc.returncode != 0:
                _refuse(f"refused: installing {entry.manifest.name} failed: "
                        + (proc.stderr.strip().splitlines() or ["no detail"])[-1][:300])

        uv_run("venv", "--quiet", "--python", python_for(m.python), str(work / "venv"))
        py = str(work / "venv" / "bin" / "python")
        index = ["--index-url", index_url] if index_url else []
        uv_run("pip", "install", "--quiet", "--python", py, "--require-hashes", "--no-deps",
               "--only-binary", ":all:", *index, "-r", str(lock))
        if m.source_use == "package":
            # Built from a copy: a build writes into the tree it builds (build/,
            # *.egg-info), and the upstream copy must stay byte for byte as imported.
            built = Path(tmp) / "source"
            shutil.copytree(entry.source_dir, built, symlinks=True)
            uv_run("pip", "install", "--quiet", "--python", py, "--no-deps",
                   "--no-build-isolation", "--no-index", str(built))
            if entry.source_refusal():
                _refuse(f"refused: installing changed {entry.source_dir}")
        (work / MARKER).write_text(json.dumps(_marker(entry), indent=2) + "\n")
        shutil.rmtree(dest, ignore_errors=True)
        work.rename(dest)
    return (f"{entry.manifest.name} installed at {dest} (every dependency checked against "
            "the lockfile's hashes)")


def _npm_ci(entry: Entry, *, index_url: str = "") -> str:
    m = entry.manifest.install
    node = toolchains.node()
    if node is None:
        _refuse(f"refused: {entry.manifest.name} runs on the pinned Node, which is not "
                "installed")
    dest = install_dir(entry)
    dest.parent.mkdir(parents=True, exist_ok=True)
    lock = entry.adapter_dir / m.lockfile
    with tempfile.TemporaryDirectory(dir=dest.parent) as tmp:
        work = Path(tmp) / "env"
        work.mkdir()
        shutil.copyfile(lock.with_name("package.json"), work / "package.json")
        shutil.copyfile(lock, work / "package-lock.json")
        proc = npm_ci(work, Path(node["bin"]), Path(tmp))
        if proc.returncode != 0:
            _refuse(f"refused: npm ci did not install {entry.manifest.name}: "
                    + (proc.stderr.strip().splitlines() or ["no detail"])[-1][:300])
        (work / MARKER).write_text(json.dumps(_marker(entry), indent=2) + "\n")
        shutil.rmtree(dest, ignore_errors=True)
        work.rename(dest)
    return (f"{entry.manifest.name} installed at {dest} (every package checked against the "
            "lockfile's integrity hashes)")


def _binary(entry: Entry, *, index_url: str = "") -> str:
    return INSTALLERS[entry.manifest.install.toolchain]()


METHODS = {"pip-venv": _pip_venv, "npm-ci": _npm_ci, "binary": _binary}
