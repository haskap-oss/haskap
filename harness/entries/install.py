# harness/entries/install.py
# Purpose: Installs a catalog entry exactly as pinned, never anything newer: its upstream
#   source checked unchanged (tree hash), then its dependencies from the adapter's
#   hash-locked lockfile into an environment of its own, its pinned binary through the
#   existing toolchain installer, or the project's own published build (a release: each
#   download checked against its pinned sha256 before it is unpacked). One table of methods
#   (METHODS) instead of a hand-written installer per tool. Uninstalls one too (uninstall:
#   its own folder under toolchains/entries/<id>/ only, never its pinned source).
# Used by: harness.cli (`harness entries install`), harness.entries.run (the installed
#   environment an entry runs from), harness.entries.install_queue (the Catalog's Install
#   and Uninstall), tests/entries.
#
# An installation lives in toolchains.install_root()/entries/<id>/<commit12>-<lock12>/
# with a marker naming exactly what it holds; it is never updated in place. A different
# pin is a different folder. Nothing here runs an install script: pip installs wheels
# only (--only-binary :all:, --require-hashes, --no-deps), npm ci runs with
# --ignore-scripts, and a release is only downloaded, checked and unpacked, never run.
# Pinned data files (a model's weights, fonts, a rule set) are fetched the same way for
# every method: by URL from a pinned revision, checked against their sha256 (and size)
# before they are placed, and part of the pin (lock_sha256), so a changed one is another
# installation; a wheel carrying a build as an archive member (``member``) has that archive
# unpacked, by the same rules as a tar download. Each download is asked of its original
# first; only when the original cannot serve the pinned file is it asked of Haskap's mirror,
# when one is set (harness.runtime.mirror), and checked against the same sha256 and size.
# The marker records which served each (``fetched_from``), and where the source came from
# when it was fetched.
#
# What an installation is doing can be followed (reporting): the phase it is in and, for a
# download, its bytes so far and its size. The Catalog's Install (harness.entries.
# install_queue) shows it on the entry's card; the installation itself is the same.

from __future__ import annotations

import errno
import fnmatch
import hashlib
import http.client
import json
import os
import platform
import re
import shlex
import shutil
import subprocess
import sys
import tarfile
import tempfile
import threading
import urllib.error
import urllib.parse
import urllib.request
import zipfile
from contextlib import contextmanager
from pathlib import Path, PurePosixPath

from harness.entries.registry import Entry
from harness.entries.upstream import move_dir
from harness.runtime import file_lock, mirror, toolchains
from harness.runtime.language import kept as said_kept
from harness.runtime.run_env import subprocess_env
from harness.runtime.toolchain_install import INSTALLERS, InstallError, npm_ci, npm_run
from harness.ui.words import N_, saying

MARKER = ".haskap-entry.json"
# The folder of an installation holding its other Python environments (install.environments).
ENVS = "envs"
# The marker's record of where this installation's source and downloads were fetched from:
# {"source": "upstream" | "mirror", "downloads": {sha256: "upstream" | "mirror" | "store"}}.
FETCHED = "fetched_from"

# The pinned binaries an entry may run, by the toolchain installer's name, and how to find
# each installed copy (None: not installed).
BINARIES = {
    "codex": toolchains.codex,
    "kimi-code": toolchains.kimi_code,
    "claude-code": toolchains.claude_code,
    # GitHub Copilot CLI: the Copilot plan's own program (harness.subscription.copilot_cli),
    # also a catalog entry (copilot-cli) run in a run's jail on its own provider settings.
    "copilot": toolchains.copilot,
}
# Each binary's entry in config/toolchains.yaml.
_DECLARED = {"codex": "codex", "kimi-code": "kimi_code", "claude-code": "claude_code",
             "copilot": "copilot"}


# Returns: The installed copy of pinned binary ``toolchain`` ({"home", "binary", "version"}), or
#   None. In the native Mac app with its workflows on, Codex is the publisher-verified native
#   Codex (harness.subscription.native_codex), the one Haskap's own ChatGPT workflows run there;
#   everywhere else the toolchain's own (BINARIES).
def binary_found(toolchain: str) -> dict | None:
    if toolchain == "codex":
        from harness.subscription import native_codex

        if native_codex.enabled():
            return native_codex.installed()
    return BINARIES[toolchain]()


# Returns: Why ``entry`` is not installed as pinned, in the words a run's refusal gives.
def not_installed(entry: Entry) -> str:
    m = entry.manifest.install
    if m.method == "binary" and m.toolchain == "codex":
        from harness.subscription import native_codex

        if native_codex.enabled():
            return (f"{entry.manifest.name} runs on this Mac as the verified native Codex "
                    f"{native_codex.VERSION}, which is not installed: choose Install for it "
                    "in Settings > System > Tools on this Mac")
    return f"{entry.manifest.name} is not installed as pinned"


# Returns: The version config/toolchains.yaml pins for binary ``toolchain``, or "".
def declared_version(toolchain: str) -> str:
    return str((toolchains.declared().get(_DECLARED.get(toolchain, "")) or {})
               .get("version") or "")


def _refuse(message: str):
    raise InstallError(message)


# The progress function of the installation running in this thread (reporting), if any.
_REPORT = threading.local()


# Within it, the installations this thread runs tell ``fn(phase, done, total)`` what they are
#   doing: phase in words ("" while a download goes on in the phase already said), and for a
#   download its bytes so far and its size (0 when not known).
@contextmanager
def reporting(fn):
    was = getattr(_REPORT, "fn", None)
    _REPORT.fn = fn
    try:
        yield
    finally:
        _REPORT.fn = was


# Tells this thread's progress function (reporting) what the installation is doing; a failing
#   one never stops the installation.
def _say(phase: str = "", done: int = 0, total: int = 0) -> None:
    fn = getattr(_REPORT, "fn", None)
    if fn is not None:
        try:
            fn(phase, done, total)
        except Exception:  # noqa: BLE001, S110 - progress is shown, never needed
            pass


# The phase each method's installation starts in, in words.
# (Marked for translators: the Catalog's card says them in the person's language,
# harness.entries.install_queue.)
_PHASES = {"pip-venv": N_("Installing its Python packages"),
           "npm-ci": N_("Installing its Node packages"), "release": N_("Downloading it"),
           "binary": N_("Installing it"), "none": N_("Checking it")}


# Returns: ``pinned`` with the address of each file that its content already pins (a "url"
#   beside its "sha256" or, for a gated Hub file, its git object id) left out, recursively:
#   a file moved to another address with the same bytes is the same installation.
def _by_content(pinned):
    if isinstance(pinned, dict):
        keyed = "url" in pinned and ("sha256" in pinned or "oid" in pinned)
        return {k: _by_content(v) for k, v in pinned.items() if not (keyed and k == "url")}
    if isinstance(pinned, list | tuple):
        return [_by_content(v) for v in pinned]
    return pinned


# Returns: The sha256 of what pins the entry's installation beyond its commit: its
#   lockfile (with its pinned data files, when it has any), or for a release its downloads
#   and program as the manifest names them (every platform, so the folder is named the same
#   on every computer), each download by its content, not its address (_by_content); "" for a
#   binary entry.
def lock_sha256(entry: Entry) -> str:
    m = entry.manifest.install
    if m.method == "release":
        # Defaults left out, so a field added later with its default moves no pin.
        pinned = m.model_dump(include={"release", "program", "data", "extra", "builds"},
                              exclude_defaults=True)
        if m.builds:
            # What its builds run with: the pinned tools they name, by their sha256.
            from harness.entries import source_build

            pinned["build_tools"] = source_build.tools_pin(entry)
        if m.lockfile:
            # A release with a Python environment of its own: its lockfile pins it too.
            pinned["lockfile_sha256"] = hashlib.sha256(
                (entry.adapter_dir / m.lockfile).read_bytes()).hexdigest()
            pinned["python"] = m.python
        if m.node_lockfile and entry.source_dir is not None:
            # Its Node packages: the project's own lock in its pinned source.
            pinned["node_lockfile_sha256"] = hashlib.sha256(
                (entry.source_dir / m.node_lockfile).read_bytes()).hexdigest()
        if m.node_packages:
            pinned["node_packages_sha256"] = _node_packages_sha256(entry)
        if m.environments or m.source_builds:
            pinned["environments"] = _environments_pin(entry)
        return hashlib.sha256(json.dumps(_by_content(pinned), sort_keys=True).encode()).hexdigest()
    if not m.lockfile:
        return ""
    lock = hashlib.sha256((entry.adapter_dir / m.lockfile).read_bytes()).hexdigest()
    interpreter = _pinned_interpreter(m.python)
    if not m.data and not m.build and not interpreter and not m.extra and not m.record_source \
            and not m.node_packages and not m.environments and not m.source_builds \
            and not m.optional_packages and not m.node_builds:
        # (Unchanged for an environment without data files, a build or a pinned interpreter,
        # so no existing pin moves.)
        return lock
    pinned: dict = {"lockfile_sha256": lock}
    if interpreter:
        # The pinned Python it is built from (config/toolchains.yaml), by version and release,
        # the same on every computer.
        pinned["interpreter"] = interpreter
    if m.data:
        pinned["data"] = [d.model_dump(exclude_defaults=True) for d in m.data]
    if m.extra:
        # Its per-platform data files, every platform's (the folder is named the same on every
        # computer).
        pinned["extra"] = {p: [d.model_dump(exclude_defaults=True) for d in ds]
                           for p, ds in sorted(m.extra.items())}
    if m.record_source:
        # Its environment records the upstream folder as its install of the project.
        pinned["record_source"] = True
    if m.optional_packages:
        # Its platform's optional packages are part of it (npm ci without --omit=optional).
        pinned["optional_packages"] = True
    if m.node_packages:
        # Its Node packages: the adapter's lock (and package.json) pin them.
        pinned["node_packages_sha256"] = _node_packages_sha256(entry)
    if m.environments or m.source_builds:
        # Its other Python environments: each one's lockfiles, Python and source builds.
        pinned["environments"] = _environments_pin(entry)
    if m.build:
        # The build scripts selected change what the installation holds, so they pin it too
        # (the scripts' own code is in the pinned source commit).
        pinned["build"] = list(m.build)
    if m.node_builds:
        # Its web frontends: what each builds from (the source commit pins the folder), its
        # lockfile and its scripts.
        pinned["node_builds"] = [
            {**b.model_dump(), "lockfile_sha256": hashlib.sha256(
                (entry.adapter_dir / b.lockfile).read_bytes()).hexdigest(),
             "package_sha256": hashlib.sha256((entry.adapter_dir / b.lockfile).with_name(
                 "package.json").read_bytes()).hexdigest()} for b in m.node_builds]
    return hashlib.sha256(json.dumps(_by_content(pinned), sort_keys=True).encode()).hexdigest()


# Returns: What pins ``entry``'s other Python environments (install.environments), by name:
#   each file's sha256, its Python (and the pinned interpreter it is built from), and for one
#   with source builds the pinned build tools and the CMake toolchain file they are given.
def _environments_pin(entry: Entry) -> dict:
    m = entry.manifest.install
    out: dict = {}
    for name, env in sorted(m.environments.items()):
        version = env.python or m.python
        one: dict = {"python": version, "interpreter": _pinned_interpreter(version)}
        if env.layered:
            one["layered"] = True
        if env.gpu:
            one["gpu"] = env.gpu
        if env.with_data:
            one["with_data"] = env.with_data
        if env.preload:
            one["preload"] = list(env.preload)
        if env.build_path:
            # Its folders' contents are the release's downloads, pinned with them.
            one["build_path"] = list(env.build_path)
        for what in ("lockfile", "builds", "build_requirements"):
            rel = getattr(env, what)
            if rel:
                one[what] = hashlib.sha256((entry.adapter_dir / rel).read_bytes()).hexdigest()
        if env.builds:
            from harness.entries import py_source_build

            decl = toolchains.declared()
            one["build_tools"] = {t: (decl.get(t) or {}).get("sha256", "")
                                  for t in py_source_build.TOOLS}
            if py_source_build.uses_node(entry.adapter_dir / env.builds):
                # A web client built with the pinned Node (a builds line's --npm).
                one["build_tools"]["node"] = (decl.get("node") or {}).get("sha256", "")
            one["cmake_toolchain"] = hashlib.sha256(
                py_source_build.CMAKE_TOOLCHAIN.read_bytes()).hexdigest()
        if env.cuda:
            # Its CUDA build toolchain's packages (config/cuda-toolchains.yaml), by sha256.
            from harness.entries import cuda_toolchain

            try:
                one["cuda_toolchain"] = {env.cuda: cuda_toolchain.pin(env.cuda)}
            except cuda_toolchain.ToolchainError as exc:
                _refuse(f"refused: {exc}")
        out[name] = one
    if m.source_builds:
        # Its main environment's own source builds.
        from harness.entries import py_source_build

        decl = toolchains.declared()
        out["(main)"] = {
            "builds": hashlib.sha256((entry.adapter_dir / m.source_builds).read_bytes()
                                     ).hexdigest(),
            "build_requirements": hashlib.sha256(
                (entry.adapter_dir / m.source_build_requirements).read_bytes()).hexdigest()
            if m.source_build_requirements else "",
            "build_tools": {t: (decl.get(t) or {}).get("sha256", "") for t in py_source_build.TOOLS},
            "cmake_toolchain": hashlib.sha256(py_source_build.CMAKE_TOOLCHAIN.read_bytes()
                                              ).hexdigest()}
    return out


# Returns: This computer's platform as a release names it (manifest.PLATFORMS):
#   "linux-x64", "darwin-arm64", ...
# Returns: Whether the other Python environment ``env`` (install.environments) is installed on
#   this computer's platform (its ``platforms``, or every platform when it names none).
def for_here(env) -> bool:
    return not env.platforms or platform_key() in env.platforms


def platform_key() -> str:
    arch = platform.machine().lower()
    arch = {"x86_64": "x64", "amd64": "x64", "aarch64": "arm64"}.get(arch, arch)
    return f"{platform.system().lower()}-{arch}"


# Returns: The program of a release installation ``installed_dir`` of ``entry``.
def program(entry: Entry, installed_dir: Path) -> Path:
    i = entry.manifest.install
    return Path(installed_dir) / i.programs.get(platform_key(), i.program)


# Returns: The folder this pin of ``entry`` installs into.
def install_dir(entry: Entry) -> Path:
    lock = lock_sha256(entry)
    # A vendor terms source (no commit) is named by its terms' date.
    up = entry.manifest.upstream
    name = (up.commit[:12] or f"terms{up.tag.replace('-', '')}") + (
        f"-{lock[:12]}" if lock else "")
    return toolchains.install_root() / "entries" / entry.id / name


# Returns: What the marker of an installation of ``entry`` must say.
def _marker(entry: Entry) -> dict:
    out = {"id": entry.id, "commit": entry.manifest.upstream.commit,
           "method": entry.manifest.install.method, "lockfile_sha256": lock_sha256(entry)}
    if entry.manifest.install.method == "release":
        out["platform"] = platform_key()
        out["downloads"] = [d.sha256 for d in _downloads(entry)]
    elif _data_of(entry):
        out["data"] = [d.sha256 for d in _data_of(entry)]
    return out


# Returns: A pip-venv or npm-ci entry's data files for this computer: its data, then its
#   install.extra for this platform.
def _data_of(entry: Entry) -> list:
    m = entry.manifest.install
    return [*m.data, *m.extra.get(platform_key(), ())]


# Writes the marker of ``entry``'s new installation ``work``: what it holds (_marker) and,
# when anything was downloaded, where each download came from (``fetched``: sha256 to
# "upstream", "mirror" or "store").
# Errors: InstallError when a link stands where the marker goes (what is unpacked or built
#   never makes the marker land outside ``work``).
def _write_marker(entry: Entry, work: Path, fetched: dict[str, str]) -> None:
    marker = _marker(entry)
    if fetched:
        marker[FETCHED] = {"downloads": dict(fetched)}
    _marker_write(work, json.dumps(marker, indent=2) + "\n")


# Adds to the marker of the installation ``dest`` just made where its source was fetched
# from (``source``: "upstream" or "mirror"). Nothing else in the marker changes; a marker
# that is a link is neither read nor written.
def _note_source(dest: Path, source: str) -> None:
    path = Path(dest) / MARKER
    try:
        if path.is_symlink():
            return
        marker = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return
    marker.setdefault(FETCHED, {})["source"] = source
    _marker_write(Path(dest), json.dumps(marker, indent=2) + "\n")


# Writes ``text`` as the marker of installation folder ``folder``, never through a link (the
# marker itself or the folder).
# Errors: InstallError when either is a link.
def _marker_write(folder: Path, text: str) -> None:
    path = folder / MARKER
    if folder.is_symlink() or path.is_symlink():
        _refuse(f"refused: {path} is a link, which the installation never writes through")
    with _open_new(path) as out:
        out.write(text.encode())


# Puts ``entry``'s new installation ``work`` in place at ``dest`` (its install_dir), holding
# the entry's lock (_entry_lock), so two processes installing it never remove and rename over
# each other. When ``dest`` already holds it as pinned (another process installed it while
# this one was working), that one is kept and ``work`` is left to its temporary folder.
def _replace(entry: Entry, work: Path, dest: Path) -> None:
    with _entry_lock(entry):
        if own_installed(entry) == dest:
            return
        file_lock.rmtree(dest, ignore_errors=True)
        move_dir(work, dest)


# Holds ``entry``'s installation lock: an flock on .lock-<id> in the entries folder, beside
# its own folder (which an uninstall renames aside), released when the block ends.
@contextmanager
def _entry_lock(entry: Entry):
    lock = install_dir(entry).parent.parent / f".lock-{entry.id}"
    lock.parent.mkdir(parents=True, exist_ok=True)
    fd = os.open(lock, os.O_RDWR | os.O_CREAT | file_lock.NOFOLLOW, 0o600)
    try:
        file_lock.flock(fd, file_lock.LOCK_EX)
        yield
    finally:
        os.close(fd)


# A staging folder (tmp*) in ``parent`` (the entry's own folder), held by an flock on its .live
# file while an install works in it, removed when the block ends. The staging folders earlier
# installs of this entry left (killed by SIGKILL or a restart, never cleaned) are removed
# first, under the entry's lock: only a folder whose .live lock is free (its owner is gone), or
# a folder with no .live that is over an hour old. Another entry's folders are never touched.
# Returns: The staging folder's path (a str).
@contextmanager
def _staging(entry: Entry, parent: Path):
    import time

    parent.mkdir(parents=True, exist_ok=True)
    with _entry_lock(entry):
        for d in parent.glob("tmp*"):
            if d.is_symlink() or not d.is_dir():
                continue
            try:
                fd = os.open(d / ".live", os.O_RDWR | file_lock.NOFOLLOW)
            except FileNotFoundError:
                try:
                    stale = time.time() - d.stat().st_mtime > 3600
                except OSError:
                    stale = False
                if stale:
                    file_lock.rmtree(d, ignore_errors=True)
                continue
            except OSError:
                continue
            try:
                file_lock.flock(fd, file_lock.LOCK_EX | file_lock.LOCK_NB)
            except OSError:
                continue    # its install is still working
            else:
                file_lock.rmtree(d, ignore_errors=True)
            finally:
                os.close(fd)
        tmp = tempfile.mkdtemp(dir=parent)
        live = os.open(Path(tmp) / ".live", os.O_RDWR | os.O_CREAT | file_lock.NOFOLLOW, 0o600)
        file_lock.flock(live, file_lock.LOCK_EX)
    try:
        yield tmp
    finally:
        file_lock.rmtree(tmp, ignore_errors=True)
        os.close(live)


# Returns: The installation of ``entry`` as pinned (its folder), or None when it is not
#   installed or what is there was installed for another pin.
#   Not installed either while a vendor program it needs (pack.requires) is not.
def installed(entry: Entry) -> Path | None:
    found = own_installed(entry)
    return found if found is None or not missing_requirements(entry) else None


# Returns: The vendor programs ``entry`` needs (manifest pack.requires), as entries.
# Errors: ValueError when one is not named in adapters/index.yaml.
def requirements(entry: Entry) -> tuple[Entry, ...]:
    from harness.entries import registry

    pack = getattr(entry.manifest, "pack", None)
    if pack is None or not getattr(pack, "requires", None):
        return ()
    base = Path(entry.adapter_dir).resolve().parents[1]
    from harness.paths import harness_root

    return registry.requirements_of(entry, None if base == harness_root().resolve() else base)


# Returns: Those of ``requirements(entry)`` not installed as pinned.
def missing_requirements(entry: Entry) -> tuple[Entry, ...]:
    return tuple(r for r in requirements(entry) if own_installed(r) is None)


# Returns: As ``installed``, of ``entry`` itself, whatever vendor program it needs.
def own_installed(entry: Entry) -> Path | None:
    m = entry.manifest.install
    if m.method == "none":
        # A skill pack: nothing to install; it is its pinned source (checked unchanged when
        # it is installed or run), on its host's installation. Where the checkout keeps only
        # its pin record (its source not fetched yet), it is not installed.
        from harness.entries import upstream

        if entry.source_dir is not None and upstream.missing_source(entry.source_dir):
            return None
        return entry.source_dir
    if m.method == "binary":
        found = binary_found(m.toolchain)
        return Path(found["home"]) if found else None
    if m.method == "release" and platform_key() not in m.release:
        return None
    dest = install_dir(entry)
    try:
        marker = json.loads((dest / MARKER).read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return None
    if m.method == "release" and not program(entry, dest).is_file():
        return None
    if m.method != "release" and not _data_present(entry, dest):
        return None
    # Where each download came from (``fetched_from``) is a record, not part of the pin.
    pinned = {k: v for k, v in marker.items() if k != FETCHED} if isinstance(marker, dict) \
        else marker
    return dest if pinned == _marker(entry) else None


# Returns: Whether every pinned data file of an environment's installation ``dest`` that is
#   kept as a file is there with its pinned size (checked against its sha256 when it was
#   installed; this only catches one removed or cut since, cheaply, for a listing).
def _data_present(entry: Entry, dest: Path) -> bool:
    for d in _data_of(entry):
        if d.unpack != "file":
            continue
        f = dest / d.to
        if not f.is_file() or f.is_symlink() or (d.size and f.stat().st_size != d.size):
            return False
    return True


# Returns: The prefix of the interpreter an installation's environment runs on (the
#   ``home`` its venv/pyvenv.cfg records, one level up, as recorded: the environment's
#   python links to that path, which may itself be a link); None for an installation
#   without a Python environment. Its jail must be able to read it: the environment's own
#   python is a link to it.
def interpreter_root(installed_dir: Path) -> Path | None:
    return _venv_home(Path(installed_dir) / "venv")


# Returns: The prefix of the interpreter the environment ``venv`` runs on (the ``home`` its
#   pyvenv.cfg records, one level up, as recorded), or None when it records none.
def _venv_home(venv: Path) -> Path | None:
    try:
        lines = (Path(venv) / "pyvenv.cfg").read_text(encoding="utf-8").splitlines()
    except OSError:
        return None
    for line in lines:
        key, _, value = line.partition("=")
        if key.strip() == "home" and value.strip():
            return Path(value.strip()).parent
    return None


# Returns: The prefixes of the interpreters an installation's environments run on: its main
#   environment's (interpreter_root) and each of its other environments' (envs/<name>/,
#   install.environments), each once, in that order.
def interpreter_roots(installed_dir: Path) -> list[Path]:
    found = [interpreter_root(installed_dir),
             *(_venv_home(cfg.parent)
               for cfg in sorted((Path(installed_dir) / ENVS).glob("*/pyvenv.cfg")))]
    out: list[Path] = []
    for root in found:
        if root is not None and root not in out:
            out.append(root)
    return out


# Installs ``entry`` unless it is installed as pinned.
# Returns: A line for the person.
# Errors: InstallError when the upstream copy is not the pinned commit unchanged, the
#   method's tool is missing, or the installer fails; OSError and
#   subprocess.TimeoutExpired propagate.
# Side effects: Network access for the dependencies (PyPI or the npm registry, or
#   ``index_url``), a release's downloads (from ``index_url`` at the same path when given:
#   a mirror or a test's stand-in) and an environment's pinned data files (from
#   ``data_url`` at the same path when given), none for the source, which is the
#   checkout's own copy.
# Returns: A line for the person about Haskap's embedding model: installed now, already here,
#   or not installable on this computer (then only OpenAI's own embedding models answer).
def _embedding_model() -> str:
    from harness.tool_search import install as ts_install
    from harness.tool_search import runtime as ts_runtime

    if ts_runtime.find() is not None:
        return ""
    pre = ts_runtime.preflight()
    if pre["state"] == "unavailable":
        return ("\nHaskap's embedding model cannot run here (" + str(pre["detail"]).rstrip(".")
                + "), so its embeddings need an OpenAI API key")
    _say(N_("Installing Haskap's embedding model"))
    try:
        return "\n" + ts_install.install_tool_search()
    except (ts_install.InstallError, OSError) as exc:
        return f"\nHaskap's embedding model was not installed ({str(exc)[:200]})"


# Returns: what git said last when ``exc`` is its failure (" (git: ...)"), else "".
def _git_said(exc: BaseException) -> str:
    said = (getattr(exc, "stderr", "") or "").strip().splitlines()
    return f" (git: {said[-1][:300]})" if said else ""


def install(entry: Entry, *, index_url: str = "", data_url: str = "") -> str:
    from harness.entries import upstream

    source_from = ""
    if entry.source_dir is not None and upstream.missing_source(entry.source_dir):
        # The repository keeps only the entry's pin record: its source is fetched at the
        # pinned commit first, and kept only when its tree hash is the record's.
        _say(N_("Fetching its pinned source"))
        try:
            source_from = upstream.restore_from(entry.source_dir)[1]
        except (ValueError, subprocess.CalledProcessError) as exc:
            _refuse(f"refused: {entry.manifest.name}'s pinned source could not be restored: "
                    f"{exc}{_git_said(exc)}")
    why = entry.source_refusal()
    if why:
        _refuse(f"refused: {why}")
    # A licence the person must accept first (install.accept): refused until they accept
    # exactly its pinned text in its Setup (harness.entries.licence_accept).
    from harness.entries import licence_accept

    try:
        licence_accept.require(entry)
    except licence_accept.NotAccepted as exc:
        _refuse(f"refused: {exc}")
    _restore_skills_source(entry)
    m = entry.manifest.install
    if m.method == "binary" and m.toolchain not in BINARIES:
        _refuse(f"refused: no pinned binary toolchain named {m.toolchain!r}")
    data = {"data_url": data_url} if m.method in ("pip-venv", "npm-ci") else {}
    why = mac_refusal(entry)
    if why:
        _refuse(f"refused: {why}")
    # The vendor programs it needs (pack.requires) first, each as it installs itself; one
    # already here as pinned is kept as it is, never downloaded again.
    for need in missing_requirements(entry):
        install(need, index_url=index_url, data_url=data_url)
    if installed(entry) is not None:
        done = f"{entry.manifest.name} is installed as pinned"
    else:
        _say(_PHASES.get(m.method, N_("Installing it")))
        done = METHODS[m.method](entry, index_url=index_url, **data)
        if source_from and m.method in ("pip-venv", "npm-ci", "release"):
            _note_source(install_dir(entry), source_from)
        # Each of its files another installation holds byte for byte is kept on disk once
        # (harness.entries.shared_files: a clone, or on Linux a hard link where nothing can
        # write either); never a reason for the install to fail.
        if m.method in REMOVABLE and own_installed(entry) == install_dir(entry):
            from harness.entries import shared_files

            shared_files.after_install(install_dir(entry))
    # Its GPU environments (PyEnvironment.gpu) where this computer has an NVIDIA GPU, now or
    # when it is installed again once one is there; never on a computer without one.
    if gpu_environments(entry) and own_installed(entry) is not None and nvidia_here():
        for name in gpu_environments(entry):
            if not _with_data_here(entry, name):
                done += (f"\nits {name} environment is installed once its "
                         f"{entry.manifest.install.environments[name].with_data} is here")
                continue
            if gpu_environment_ready(entry, install_dir(entry), name) is None:
                install_gpu_environment(entry, install_dir(entry), name, index_url,
                                        data_url)
                done += f"\nits {name} environment installed for this computer's NVIDIA GPU"
    elif gpu_environments(entry):
        done += (f"\nits GPU environments ({', '.join(gpu_environments(entry))}) are not "
                 "installed: this computer has no NVIDIA GPU (installed when it has one)")
    # Its environments for an optional data set (PyEnvironment.with_data) whose set is here
    # now; the others when it comes (the first run after it is fetched).
    for name in (later_environments(entry) if own_installed(entry) is not None else ()):
        if not _with_data_here(entry, name):
            done += (f"\nits {name} environment is installed once its "
                     f"{entry.manifest.install.environments[name].with_data} is here")
        elif gpu_environment_ready(entry, install_dir(entry), name) is None:
            install_gpu_environment(entry, install_dir(entry), name, index_url, data_url)
            done += f"\nits {name} environment installed"
    if source_from == "mirror":
        done += (f"\n{entry.manifest.name}'s pinned source came from Haskap's mirror (its "
                 "repository could not serve it), checked against its tree hash")
    # Haskap's own embedding model, for an entry that makes embeddings (network.embeddings):
    # it answers them on every connection but an OpenAI key's own models
    # (harness.runtime.embeddings). The one tool search pins, installed once.
    if getattr(entry.manifest.network, "embeddings", False):
        done += _embedding_model()
    # What its sandbox needs that can be installed (harness.entries.needs): its pinned
    # container image, the pinned Xvfb for a display; nothing for most entries.
    from harness.entries import needs
    from harness.runtime.container import ImageError
    from harness.runtime.display import DisplayError

    wants = set(entry.manifest.sandbox.needs)
    if wants & {"container", "container-engine", "service-stack"}:
        _say(N_("Fetching its container image"))
    elif "display" in wants:
        _say(N_("Setting up its display"))
    try:
        return "\n".join([done, *needs.install_for(entry)])
    except (ImageError, DisplayError) as exc:
        _refuse(f"refused: {exc}")
        raise


# Fetches the pinned source of the entry whose skills ``entry`` gives (pack.skills_from) when it
# is not here, kept only when its tree hash is its record's.
# Errors: InstallError when it is not listed or cannot be restored as pinned.
def _restore_skills_source(entry: Entry) -> None:
    from harness.entries import registry, upstream

    pack = entry.manifest.pack
    if pack is None or not pack.skills_from:
        return
    other = registry.get(pack.skills_from)
    if other is None or other.source_dir is None:
        _refuse(f"refused: {entry.manifest.name}'s skills are in {pack.skills_from}'s source, "
                "which is not listed")
    if upstream.missing_source(other.source_dir):
        _say(N_("Fetching its skills' pinned source"))
        try:
            upstream.restore_from(other.source_dir)
        except (ValueError, subprocess.CalledProcessError) as exc:
            _refuse(f"refused: {other.manifest.name}'s pinned source could not be restored: "
                    f"{exc}{_git_said(exc)}")
    why = other.source_refusal()
    if why:
        _refuse(f"refused: {why}")


# Returns: "<version>+<release>" of the Python config/toolchains.yaml pins for catalog entries
#   of Python ``version`` (entry_python_<major>_<minor>), or "" when none is pinned.
def _pinned_interpreter(version: str) -> str:
    if not version:
        return ""
    decl = toolchains.entry_python_decl(version)
    return f"{decl['version']}+{decl.get('release', '')}" if decl.get("version") else ""


# Returns: The folder of the virtual environment ``where``'s programs: bin, on Windows Scripts.
def venv_bin(where: Path) -> Path:
    return Path(where) / ("Scripts" if sys.platform == "win32" else "bin")


# Returns: The virtual environment ``where``'s interpreter (bin/python, Scripts\python.exe).
def venv_python(where: Path) -> Path:
    return venv_bin(where) / ("python.exe" if sys.platform == "win32" else "python")


# Returns: The interpreter to build an entry's environment from for ``version`` ("3.12"):
#   Haskap's own, pinned Python when it is that version (no lookup, nothing downloaded); the
#   Python config/toolchains.yaml pins for entries of that version (entry_python_*), installed
#   first when it is not (every download checked against its sha256), so the entry installs on
#   every computer whatever Python it has; else the version string for uv to resolve among the
#   Pythons it already has.
# Errors: InstallError (harness.runtime.toolchain_install) when the pinned one cannot be
#   installed.
def python_for(version: str) -> str:
    if version == f"{sys.version_info.major}.{sys.version_info.minor}":
        own = Path(sys.base_prefix) / ("python.exe" if sys.platform == "win32"
                                       else f"bin/python{version}")
        if own.is_file():
            return str(own)
    if _pinned_interpreter(version):
        from harness.runtime import toolchain_install

        return str(toolchain_install.install_entry_python(version))
    return version


# Returns: toolchains.uv(); on Windows, where no setup.sh installs it, the pinned uv is installed
#   first when it is missing (checked by its sha256: toolchain_install.install_uv).
def _pinned_uv() -> Path | None:
    uv = toolchains.uv()
    if uv is None and sys.platform == "win32":
        from harness.runtime.toolchain_install import install_uv

        install_uv()
        uv = toolchains.uv()
    return uv


# Installs a pip-venv entry: its environment (_venv_into), then its pinned data files
# (_fetch_data), into a new folder renamed into place once marked.
def _pip_venv(entry: Entry, *, index_url: str = "", data_url: str = "") -> str:
    uv = _pinned_uv()
    if uv is None:
        _refuse("refused: the pinned uv is not installed (./setup.sh installs it)")
    dest = install_dir(entry)
    dest.parent.mkdir(parents=True, exist_ok=True)
    with _staging(entry, dest.parent) as tmp:
        work = Path(tmp) / "env"
        _venv_into(entry, uv, work, Path(tmp), index_url)
        _environments_into(entry, uv, work, Path(tmp), index_url, data_url)
        fetched: dict[str, str] = {}
        _fetch_data(entry, work, Path(tmp), data_url, fetched)
        if entry.manifest.install.node_packages:
            _say(N_("Installing its Node packages"))
            _adapter_node_packages(entry, work, Path(tmp))
        if entry.manifest.install.node_builds:
            _say(N_("Building its web pages"))
            _node_builds(entry, work, Path(tmp))
        _settle_for_mac(entry, work)
        _write_marker(entry, work, fetched)
        _replace(entry, work, dest)
    return (f"{entry.manifest.name} installed at {dest} (every dependency checked against "
            "the lockfile's hashes" + (", every data file against its sha256"
                                       if entry.manifest.install.data else "") + ")")


# What uv needs from this computer to reach the network as other downloads here do: the
# proxy and CA settings in the environment, and the system's certificate store (UV_SYSTEM_CERTS),
# so a TLS-inspecting proxy the system trusts is trusted by uv too. Every wheel is still checked
# against its lockfile hash. No credential or other variable passes.
# Returns: The variables to add to uv's environment.
def _uv_network_env() -> dict[str, str]:
    env = {"UV_SYSTEM_CERTS": "1"}
    for name in ("SSL_CERT_FILE", "SSL_CERT_DIR", "HTTPS_PROXY", "https_proxy", "HTTP_PROXY",
                 "http_proxy", "NO_PROXY", "no_proxy"):
        if os.environ.get(name):
            env[name] = os.environ[name]
    return env


# Builds ``entry``'s Python environment at ``work``/venv with the pinned ``uv``: its
# lockfile's wheels only, each checked against its hash, then (source_use "package") the
# upstream source built from a copy. ``tmp`` holds uv's cache and that copy.
# Errors: InstallError when uv fails or the build changed the upstream copy.
def _venv_into(entry: Entry, uv, work: Path, tmp: Path, index_url: str = "") -> None:
    m = entry.manifest.install
    lock = entry.adapter_dir / m.lockfile
    # The person's HOME stays, so uv finds the Python versions it already manages
    # instead of downloading one; its cache and configuration do not apply.
    base = {"PATH": "/usr/bin:/bin", "HOME": str(Path.home()),
            "UV_CACHE_DIR": str(tmp / "uv-cache"),
            "UV_NO_CONFIG": "1", "UV_PYTHON_DOWNLOADS": "never", **_uv_network_env()}

    def uv_run(*args: str) -> None:
        proc = subprocess.run([str(uv), *args],
                              env=subprocess_env(base, harness_tools=False),
                              capture_output=True, text=True, encoding="utf-8", errors="replace", timeout=1800, check=False)
        if proc.returncode != 0:
            _refuse(f"refused: installing {entry.manifest.name} failed: "
                    + (proc.stderr.strip().splitlines() or ["no detail"])[-1][:300])

    # Relocatable: it is built in a temporary folder and renamed into place, so its console
    # scripts (an entry's own commands, such as text-to-cad's `cad`) must not name the
    # temporary folder's python.
    uv_run("venv", "--quiet", "--relocatable", "--python", python_for(m.python),
           str(work / "venv"))
    py = str(venv_python(work / "venv"))
    index = ["--index-url", index_url] if index_url else []
    uv_run("pip", "install", "--quiet", "--python", py, "--require-hashes", "--no-deps",
           "--only-binary", ":all:", *index, "-r", str(lock))
    if m.source_use == "package":
        # Built from a copy: a build writes into the tree it builds (build/,
        # *.egg-info), and the upstream copy must stay byte for byte as imported.
        built = tmp / "source"
        shutil.copytree(entry.source_dir, built, symlinks=True)
        uv_run("pip", "install", "--quiet", "--python", py, "--no-deps",
               "--no-build-isolation", "--no-index", str(built))
        if entry.source_refusal():
            _refuse(f"refused: installing changed {entry.source_dir}")
    elif m.source_use == "path" and m.record_source:
        _record_source(entry, work / "venv")


# Builds ``entry``'s other Python environments (install.environments) at ``work``/envs/<name>
# with the pinned ``uv``: each from its lockfile's wheels only, each checked against its hash;
# then, for one with ``builds``, each source archive fetched (from ``downloads_url`` at the
# same path when given, as a release's downloads are) and checked against its sha256, built
# into a wheel in a jail with no network on the pinned Zig, CMake and Ninja
# (harness.entries.py_source_build) in a copy of the environment that also holds its build
# requirements, and installed into the environment with no index. ``tmp`` holds the copies.
# Errors: InstallError when uv fails, a download is not as pinned or a build fails.
def _environments_into(entry: Entry, uv, work: Path, tmp: Path, index_url: str = "",
                       downloads_url: str = "", gpu: str = "") -> None:
    m = entry.manifest.install
    if not m.environments and not m.source_builds:
        return
    from harness.entries import py_source_build

    base = {"PATH": "/usr/bin:/bin", "HOME": str(Path.home()),
            "UV_CACHE_DIR": str(tmp / "uv-cache"),
            "UV_NO_CONFIG": "1", "UV_PYTHON_DOWNLOADS": "never", **_uv_network_env()}
    index = ["--index-url", index_url] if index_url else []

    def uv_run(name: str, *args: str) -> None:
        proc = subprocess.run([str(uv), *args],
                              env=subprocess_env(base, harness_tools=False),
                              capture_output=True, text=True, encoding="utf-8", errors="replace", timeout=3600, check=False)
        if proc.returncode != 0:
            _refuse(f"refused: installing {entry.manifest.name}'s {name} environment failed: "
                    + (proc.stderr.strip().splitlines() or ["no detail"])[-1][:300])

    def venv(name: str, where: Path, python: str, *locks: Path, layered: bool = False) -> None:
        uv_run(name, "venv", "--quiet", "--relocatable", "--python", python, str(where))
        if layered:
            _layer_over(where, work / "venv")
        for lock in locks:
            uv_run(name, "pip", "install", "--quiet", "--python", str(venv_python(where)),
                   "--require-hashes", "--no-deps", "--only-binary", ":all:", *index,
                   "-r", str(lock))

    # Its main environment's own source builds (install.source_builds) first, into the main
    # environment already made; then each other environment, made here.
    # With ``gpu`` (the name of one GPU environment, env.gpu): that one alone, into the
    # installation ``work`` already made, at a partial folder beside where it goes (the same
    # depth, so a layer's path to the main environment holds once it is renamed:
    # install_gpu_environment; one for an optional data set, with_data, the same way).
    # Otherwise every environment but those.
    jobs: list[tuple[str, object, Path]] = []
    if m.source_builds and not gpu:
        from harness.entries.manifest import PyEnvironment

        jobs.append(("main", PyEnvironment(lockfile=m.lockfile, builds=m.source_builds,
                                           build_requirements=m.source_build_requirements),
                     work / "venv"))
    if gpu:
        jobs.append((gpu, m.environments[gpu], work / ENVS / f".{gpu}.partial"))
    else:
        jobs += [(name, env, work / ENVS / name) for name, env in sorted(m.environments.items())
                 if for_here(env) and not env.gpu and not env.with_data]
    for n, (name, env, dest) in enumerate(jobs):
        python = python_for(env.python or m.python)
        if dest != work / "venv":
            _say(said_kept(saying("Installing its {name} environment", name=name)), n, len(jobs))
            dest.parent.mkdir(parents=True, exist_ok=True)
            venv(name, dest, python, entry.adapter_dir / env.lockfile, layered=env.layered)
            if env.preload:
                _preload_in(dest, env.preload, work)
            if env.layered and not env.gpu:
                # And the main environment finds the layer's packages after its own, so the
                # main `python3` imports a plugin the layer holds (never a GPU layer's: the
                # main environment stays the CPU one).
                _layer_over(work / "venv", dest, f"_haskap_layer_{name}.pth")
        if not env.builds:
            if dest != work / "venv":
                _future_safe_scripts(dest)
            continue
        try:
            archives = py_source_build.read_builds(entry.adapter_dir / env.builds)
        except py_source_build.BuildError as exc:
            _refuse(f"refused: {exc}")
        sources = tmp / f"sources-{name}"
        sources.mkdir()
        for a in archives:
            for x in (a, *a.extras):
                _fetch(x.url, x.sha256, sources / x.filename, downloads_url)
        # The build's own copy of the environment, with its build requirements beside: what
        # it builds is installed into both, so a later archive may build on an earlier one,
        # and the environment kept holds no build tool.
        builder = tmp / f"build-{name}"
        locks = [entry.adapter_dir / env.lockfile]
        if env.build_requirements:
            locks.append(entry.adapter_dir / env.build_requirements)
        venv(name, builder, python, *locks, layered=env.layered)
        # The interpreter the copy runs on, read-only in the jail where its python links to.
        interpreter = _venv_home(builder)
        # The installation's own programs it builds with (env.build_path: a pinned JDK's,
        # a pinned GNU Make), already placed with the release's downloads.
        build_path = tuple(work / folder for folder in env.build_path)
        missing = [str(h.relative_to(work)) for h in build_path if not h.is_dir()]
        if missing:
            _refuse(f"refused: {entry.manifest.name}'s {name} environment builds with "
                    f"{', '.join(missing)}, which its installation does not hold")
        # Its CUDA build toolchain (env.cuda: GCC and nvcc, harness.entries.cuda_toolchain),
        # laid out once for every entry that uses it, before its builds.
        cuda = None
        if env.cuda:
            from harness.entries import cuda_toolchain

            try:
                cuda = cuda_toolchain.prepare(env.cuda, say=_say, downloads_url=downloads_url)
            except cuda_toolchain.ToolchainError as exc:
                _refuse(f"refused: {entry.manifest.name}'s {name} environment's CUDA "
                        f"{env.cuda} build toolchain: {exc}")
        try:
            wheels = py_source_build.build_into(
                builder, archives, sources, uv=Path(uv), interpreter=interpreter, tmp=tmp,
                say=_say, readable=(work / "venv",) if env.layered else (),
                install=work, build_path=build_path, cuda=cuda)
        except (py_source_build.BuildError, OSError, subprocess.TimeoutExpired) as exc:
            _refuse(f"refused: {entry.manifest.name}'s {name} environment: {exc}")
        uv_run(name, "pip", "install", "--quiet", "--python", str(venv_python(dest)),
               "--no-deps", "--no-index", "--offline", *map(str, wheels))
        _future_safe_scripts(dest)


# Makes environment ``env`` a layer over ``main``: a .pth file (``pth``) in its site-packages
# naming the main one's site-packages by a path relative to it (Python joins a relative .pth
# line to the folder the file is in), so the main one's packages are found after its own
# wherever the installation is moved. Called both ways for a layered environment.
def _layer_over(env: Path, main: Path, pth: str = "_haskap_main_environment.pth") -> None:
    sites = sorted(env.glob("lib/python3*/site-packages"))
    mains = sorted(main.glob("lib/python3*/site-packages"))
    if len(sites) != 1 or len(mains) != 1 or sites[0].parent.name != mains[0].parent.name:
        _refuse(f"refused: a layered environment needs the main one's Python ({main})")
    (sites[0] / pth).write_text(
        os.path.relpath(mains[0], sites[0]) + "\n", encoding="utf-8")


# The marker of a GPU environment (PyEnvironment.gpu) in its folder, written last: its pin.
GPU_MARK = ".haskap-gpu-environment"


# Returns: Whether this computer has an NVIDIA GPU this user may use: its driver's control
#   node and a GPU's node among the GPU device nodes a jail is given (harness.runtime.gpu).
def nvidia_here() -> bool:
    if not sys.platform.startswith("linux"):
        return False
    from harness.runtime import gpu

    names = {n.name for n in gpu.devices().nodes}
    return "nvidiactl" in names and any(re.fullmatch(r"nvidia[0-9]+", n) for n in names)


# Returns: The names of ``entry``'s GPU environments (install.environments with ``gpu``) for
#   this computer's platform, in order.
def gpu_environments(entry: Entry) -> list[str]:
    return [name for name, env in sorted(entry.manifest.install.environments.items())
            if env.gpu and for_here(env)]


# Returns: What GPU environment ``name`` of ``entry`` is pinned as (its marker's text).
def _gpu_pin(entry: Entry, name: str) -> str:
    one = _environments_pin(entry)[name]
    return hashlib.sha256(json.dumps(one, sort_keys=True).encode()).hexdigest() + "\n"


# Returns: The folder of GPU environment ``name`` in installation ``installed_dir`` when it is
#   there whole and as pinned (its marker), else None.
def gpu_environment_ready(entry: Entry, installed_dir: Path, name: str) -> Path | None:
    where = Path(installed_dir) / ENVS / name
    mark = where / GPU_MARK
    try:
        if mark.is_symlink() or mark.read_text(encoding="utf-8") != _gpu_pin(entry, name):
            return None
    except (OSError, KeyError):
        return None
    return where


# Installs GPU environment ``name`` of ``entry`` into its installation ``installed_dir`` (its
# lockfile's wheels by hash, its builds in the build sandbox, as any environment), holding the
# entry's lock: built at envs/.<name>.partial, marked, then renamed into envs/<name>, so a
# run never finds half of one. One already there as pinned is kept.
# Returns: Its folder.
# Errors: InstallError when uv or a build fails, or the pinned uv is not installed.
def install_gpu_environment(entry: Entry, installed_dir: Path, name: str,
                            index_url: str = "", downloads_url: str = "") -> Path:
    installed_dir = Path(installed_dir)
    with _entry_lock(entry):
        ready = gpu_environment_ready(entry, installed_dir, name)
        if ready is not None:
            return ready
        uv = _pinned_uv()
        if uv is None:
            _refuse("refused: the pinned uv is not installed (./setup.sh installs it)")
        partial = installed_dir / ENVS / f".{name}.partial"
        file_lock.rmtree(partial, ignore_errors=True)
        dest = installed_dir / ENVS / name
        env = entry.manifest.install.environments[name]
        _say(said_kept(saying("Installing its {name} environment (for this computer's NVIDIA "
                              "GPU)", name=name) if env.gpu else
                       saying("Installing its {name} environment (for its {data}, now it is "
                              "here)", name=name, data=env.with_data)))
        with tempfile.TemporaryDirectory(prefix=f"haskap-gpu-{entry.id}-",
                                         dir=str(installed_dir.parent)) as tmp:
            try:
                _environments_into(entry, uv, installed_dir, Path(tmp), index_url,
                                   downloads_url, gpu=name)
                with _open_new(partial / GPU_MARK) as out:
                    out.write(_gpu_pin(entry, name).encode())
                file_lock.rmtree(dest, ignore_errors=True)
                partial.rename(dest)
            finally:
                file_lock.rmtree(partial, ignore_errors=True)
        # Its files another installation holds, kept once (as a new installation's are).
        from harness.entries import shared_files

        shared_files.after_install(dest)
        return dest


# Returns: The folder of GPU environment ``name`` of ``entry`` for a run on this computer that
#   is given its NVIDIA GPU: there as pinned, or installed now (``install_missing``: the first
#   run given the GPU installs it, once); None when this computer has no NVIDIA GPU, the
#   environment is not for its platform, or (``install_missing`` False) it is not installed.
# Errors: InstallError when it must be installed and cannot be.
def gpu_environment(entry: Entry, installed_dir: Path, name: str,
                    install_missing: bool = True) -> Path | None:
    if name not in gpu_environments(entry) or not nvidia_here() \
            or not _with_data_here(entry, name):
        return None
    ready = gpu_environment_ready(entry, installed_dir, name)
    if ready is not None or not install_missing:
        return ready
    return install_gpu_environment(entry, installed_dir, name)


# Returns: Whether environment ``name`` of ``entry`` may be installed as far as its optional data
#   set goes (PyEnvironment.with_data): it names none, or that set is here.
def _with_data_here(entry: Entry, name: str) -> bool:
    need = entry.manifest.install.environments[name].with_data
    return not need or optional_ready(entry, need) is not None


# Returns: The names of ``entry``'s environments installed only once an optional data set of it
#   is here (PyEnvironment.with_data) and on any computer (no ``gpu``), for this computer's
#   platform, in order.
def later_environments(entry: Entry) -> list[str]:
    return [name for name, env in sorted(entry.manifest.install.environments.items())
            if env.with_data and not env.gpu and for_here(env)]


# Returns: The folder of environment ``name`` of ``entry`` that waits for an optional data set
#   (later_environments) in installation ``installed_dir``: there as pinned, or installed now
#   (``install_missing``: the first run after the set is fetched installs it, once, as a GPU
#   environment is installed); None while the set is not here, or (``install_missing`` False)
#   it is not installed.
# Errors: InstallError when it must be installed and cannot be.
def later_environment(entry: Entry, installed_dir: Path, name: str,
                      install_missing: bool = True) -> Path | None:
    if name not in later_environments(entry) or not _with_data_here(entry, name):
        return None
    ready = gpu_environment_ready(entry, installed_dir, name)
    if ready is not None or not install_missing:
        return ready
    return install_gpu_environment(entry, installed_dir, name)


# The first lines of a script uv installs into a relocatable environment: a shell command that
# runs the environment's python on the script, written as a Python string so the rest is the
# script itself.
UV_TRAMPOLINE = "#!/bin/sh\n'''exec' "
# The line a script's own text follows in a launcher _future_safe_scripts writes.
SCRIPT_MARK = "\n# haskap: the script itself\n"


# Rewrites each script of environment ``env``'s bin/ that uv's relocatable launcher breaks: one
# whose own text has a docstring and then `from __future__ import ...`, which Python refuses
# once the launcher's string comes first (MAGeCK's `mageck`). Its launcher becomes a shell line
# that runs the environment's python on the script's own text (after SCRIPT_MARK, unchanged)
# as __main__, with the script's path as its argv[0] and __file__. Every other script is left.
def _future_safe_scripts(env: Path) -> None:
    for f in sorted((env / "bin").iterdir()):
        if not f.is_file() or f.is_symlink():
            continue
        try:
            text = f.read_text(encoding="utf-8")
        except (UnicodeDecodeError, OSError):
            continue
        head, sep, body = text.partition("\n' '''\n")
        if not text.startswith(UV_TRAMPOLINE) or not sep or "\n" in head[len(UV_TRAMPOLINE):]:
            continue
        try:
            compile(text, str(f), "exec")
            continue
        except SyntaxError as exc:
            if "__future__" not in str(exc.msg):
                continue
        loader = ("import sys; p = sys.argv[1]; s = open(p, encoding=\"utf-8\").read()"
                  f".split({SCRIPT_MARK!r}, 1)[1]; sys.argv = sys.argv[1:]; "
                  "exec(compile(s, p, \"exec\"), {\"__name__\": \"__main__\", "
                  "\"__file__\": p, \"__package__\": None, \"__spec__\": None})")
        f.write_text("#!/bin/sh\nexec \"$(dirname -- \"$(realpath -- \"$0\")\")/python\" -c "
                     + shlex.quote(loader) + " \"$0\" \"$@\"" + SCRIPT_MARK + body,
                     encoding="utf-8")


# The .pth file of an environment's preloaded libraries (PyEnvironment.preload); its one line: Python
# runs a .pth line that starts with "import" as it starts (site.addpackage), with ``sitedir``
# the folder the file is in.
PRELOAD_PTH = "_haskap_preload.pth"


# Writes environment ``env``'s preload .pth: each of ``libs`` ("{prefix}/..." under the
# interpreter's own folder, "{site}/..." under its site-packages, "{install}/..." under
# installation ``installed``, the one it is installed into in place) loaded by its full path with
# ctypes as its Python starts, so a package that later loads it by name finds it loaded.
def _preload_in(env: Path, libs: tuple[str, ...], installed: Path | None = None) -> None:
    sites = sorted(env.glob("lib/python3*/site-packages"))
    if len(sites) != 1:
        _refuse(f"refused: {env} has no single site-packages to preload its libraries from")
    parts = []
    for lib in libs:
        where, _, rest = lib.partition("/")
        if where == "{install}":
            # The installation's own folder, where it stays (an environment installed in place
            # later: PyEnvironment.preload), by its full path.
            if installed is None:
                _refuse(f"refused: {lib} names the installation, which is not given")
            full = str(Path(installed).resolve() / rest)
            parts.append(f"ctypes.CDLL({full!r}, mode=ctypes.RTLD_GLOBAL)")
            continue
        base = "sys.base_prefix" if where == "{prefix}" else "sitedir"
        parts.append(f"ctypes.CDLL(os.path.join({base}, {rest!r}), mode=ctypes.RTLD_GLOBAL)")
    (sites[0] / PRELOAD_PTH).write_text(
        "import ctypes, os, sys; " + "; ".join(parts) + "\n", encoding="utf-8")


# Records ``entry``'s upstream folder as environment ``venv``'s install of the project (its
# pyproject's name and version): a dist-info with METADATA, INSTALLER, RECORD and a
# direct_url.json naming the folder as an editable install, as `uv sync` writes for a checkout.
# Nothing of the folder is read beyond its pyproject.toml.
# Errors: InstallError when its pyproject names no project.
def _record_source(entry: Entry, venv: Path) -> None:
    import tomllib

    try:
        project = tomllib.loads((entry.source_dir / "pyproject.toml").read_text(
            encoding="utf-8")).get("project") or {}
    except (OSError, ValueError):
        project = {}
    name, version = str(project.get("name") or ""), str(project.get("version") or "")
    if not name or not version:
        _refuse(f"refused: {entry.source_dir}/pyproject.toml names no project to record")
    sites = sorted((venv / "lib").glob("python3*/site-packages"))
    if not sites:
        _refuse("refused: its environment has no site-packages to record its source in")
    dist = sites[0] / f"{re.sub(r'[-_.]+', '_', name)}-{version}.dist-info"
    dist.mkdir()
    files = {"METADATA": f"Metadata-Version: 2.1\nName: {name}\nVersion: {version}\n",
             "INSTALLER": "haskap\n",
             "direct_url.json": json.dumps({"url": entry.source_dir.resolve().as_uri(),
                                            "dir_info": {"editable": True}}) + "\n"}
    for rel, text in files.items():
        (dist / rel).write_text(text, encoding="utf-8")
    (dist / "RECORD").write_text("".join(f"{dist.name}/{rel},,\n" for rel in
                                         (*files, "RECORD")), encoding="utf-8")


# Installs an npm-ci entry: npm ci (scripts never run) from its lockfile, then its pinned
# data files (_fetch_data), into a new folder renamed into place once marked.
def _npm_ci(entry: Entry, *, index_url: str = "", data_url: str = "") -> str:
    m = entry.manifest.install
    node = toolchains.node()
    if node is None:
        _refuse(f"refused: {entry.manifest.name} runs on the pinned Node, which is not "
                "installed")
    dest = install_dir(entry)
    dest.parent.mkdir(parents=True, exist_ok=True)
    lock = entry.adapter_dir / m.lockfile
    with _staging(entry, dest.parent) as tmp:
        work = Path(tmp) / "env"
        fetched: dict[str, str] = {}
        if m.build:
            # Its data files (the pinned Node it builds and runs on among them) are placed
            # first, so the build runs on them.
            _npm_build_into(entry, work, Path(tmp), Path(node["bin"]), data_url, fetched)
        else:
            work.mkdir()
            shutil.copyfile(lock.with_name("package.json"), work / "package.json")
            shutil.copyfile(lock, work / "package-lock.json")
            proc = npm_ci(work, Path(node["bin"]), Path(tmp), optional=m.optional_packages)
            if proc.returncode != 0:
                _refuse(f"refused: npm ci did not install {entry.manifest.name}: "
                        + (proc.stderr.strip().splitlines() or ["no detail"])[-1][:300])
            _fetch_data(entry, work, Path(tmp), data_url, fetched)
        _settle_for_mac(entry, work)
        _write_marker(entry, work, fetched)
        _replace(entry, work, dest)
    built = (f", then built by {', '.join('npm run ' + s for s in m.build)}"
             if m.build else "")
    return (f"{entry.manifest.name} installed at {dest} (every package checked against the "
            "lockfile's integrity hashes" + (", every data file against its sha256"
                                             if m.data else "") + built + ")")


# Where an npm-ci build entry's own pinned Node lands in its installation (an install.data
# download unpacked ``to: node``, as other entries pin theirs), and so what it runs.
PINNED_NODE = Path("node") / toolchains.NODE_PROGRAM


# Builds an npm-ci entry whose runtime is compiled from its source (install.build): a copy
# of its pinned source (checked unchanged first) becomes the installation, its pinned data
# files placed in it (_fetch_data), its packages installed by npm ci (no install scripts;
# this platform's optional native builds, each checked against the lock) from the adapter's
# hash-locked lockfile, then each `npm run <script>` run offline to write the project's own
# build (e.g. dist/) into that copy. When its data pins a Node at PINNED_NODE (it must be
# install.node's version), npm ci and the build run on that Node, with Haskap's pinned npm:
# a project whose engines refuse the toolchain's Node is built on the one it requires, the
# same one it then runs on. Upstream stays byte for byte: only the copy is built.
# Errors: InstallError when the source is not the pinned commit unchanged, the pinned Node
#   is not install.node's version, npm ci fails, or a build step fails.
def _npm_build_into(entry: Entry, work: Path, tmp: Path, toolchain_bin: Path,
                    data_url: str = "", fetched: dict[str, str] | None = None) -> None:
    m = entry.manifest.install
    if entry.source_dir is None or entry.source_refusal():
        _refuse(f"refused: {entry.manifest.name}'s pinned source is not as imported "
                "(scripts/upstream_restore.py fetches it)")
    # The upstream record is not copied, so the build's output in the copy is never mistaken
    # for a change to the pinned tree (the record pins catalog_upstream/, not this copy).
    shutil.copytree(entry.source_dir, work, symlinks=True,
                    ignore=shutil.ignore_patterns(".haskap-upstream.json"))
    # The adapter's hash-locked lockfile is the pin; the source's own copy is overwritten
    # with it so npm ci installs exactly the pinned dependency tree.
    lock = entry.adapter_dir / m.lockfile
    shutil.copyfile(lock.with_name("package.json"), work / "package.json")
    shutil.copyfile(lock, work / "package-lock.json")
    _fetch_data(entry, work, tmp, data_url, fetched)
    node_bin = _build_node_bin(entry, work, tmp, toolchain_bin)
    _say(N_("Installing its Node packages"))
    proc = npm_ci(work, node_bin, tmp, optional=True)
    if proc.returncode != 0:
        _refuse(f"refused: npm ci did not install {entry.manifest.name}: "
                + (proc.stderr.strip().splitlines() or ["no detail"])[-1][:300])
    _say(N_("Building it"))
    for script in m.build:
        proc = npm_run(work, node_bin, tmp, script)
        if proc.returncode != 0:
            _refuse(f"refused: building {entry.manifest.name} (npm run {script}) failed: "
                    + (proc.stderr.strip().splitlines() or ["no detail"])[-1][:300])


# Returns: The folder of programs (node, npm) an npm-ci build runs with: the toolchain's,
#   or, when ``work`` holds its own pinned Node (PINNED_NODE), a folder in ``tmp`` with that
#   Node as ``node`` and the toolchain's pinned npm as ``npm`` (npm finds node on PATH).
# Errors: InstallError when the pinned Node is not install.node's version.
def _build_node_bin(entry: Entry, work: Path, tmp: Path, toolchain_bin: Path) -> Path:
    pinned = work / PINNED_NODE
    if not pinned.is_file():
        return toolchain_bin
    want = f"v{entry.manifest.install.node}"
    got = subprocess.run([str(pinned), "--version"], capture_output=True, text=True, encoding="utf-8", errors="replace",
                         env=subprocess_env({"PATH": "/usr/bin:/bin"}, harness_tools=False),
                         timeout=60, check=False).stdout.strip()
    if got != want:
        _refuse(f"refused: {entry.manifest.name}'s pinned Node is {got or 'unreadable'}, "
                f"not {want}")
    bin_dir = tmp / "build-node-bin"
    bin_dir.mkdir(parents=True, exist_ok=True)
    (bin_dir / "node").symlink_to(pinned)
    (bin_dir / "npm").symlink_to((toolchain_bin / "npm").resolve())
    return bin_dir


def _binary(entry: Entry, *, index_url: str = "") -> str:
    return INSTALLERS[entry.manifest.install.toolchain]()


# The largest download a release may have (a vulnerability database snapshot is the
# largest pinned today, a few hundred MB).
MAX_DOWNLOAD = 2 << 30
# A download whose exact size is pinned may be as large as that size (model weights),
# up to this ceiling; it is streamed to disk, never held in memory.
MAX_PINNED_DOWNLOAD = 32 << 30


# Returns: What a release installation of ``entry`` downloads on this computer: the
#   program's build for this platform, that platform's extras, then its pinned data files.
def _downloads(entry: Entry) -> list:
    m = entry.manifest.install
    own = m.release.get(platform_key())
    return (([own] if own is not None else []) + list(m.extra.get(platform_key(), ()))
            + list(m.data))


# The User-Agent of the installer's downloads.
USER_AGENT = "Haskap-installer"


# Downloads ``url`` to ``dest``; with ``index_url``, from that mirror instead, at the same
# path (query dropped): https://host/a/b.tar.gz from <index_url>/a/b.tar.gz. Only when that
# cannot give the pinned file (gone, a 404, another file) and Haskap's mirror is set
# (harness.runtime.mirror) is the mirror's copy of ``sha256`` fetched instead, with the same
# checks, so it can never be anything but the pinned file. Bytes that arrive before a download
# stops are kept in the data store (incoming/<sha256>.part) and the next try continues them,
# even when ``dest`` was a temporary file that has since been removed.
# Returns: Which served it: "upstream" or "mirror".
# Errors: InstallError when it cannot be fetched, is larger than MAX_DOWNLOAD (or than its
#   pinned size, up to MAX_PINNED_DOWNLOAD, when its size is pinned), is not
#   ``size_pin`` bytes (when pinned), or its sha256 is not ``sha256``; nothing is unpacked
#   then. With a mirror set, the message names both refusals. A download that stops early
#   keeps what arrived and says so.
def _fetch(url: str, sha256: str, dest: Path, index_url: str, size_pin: int = 0) -> str:
    if index_url:
        url = index_url.rstrip("/") + "/" + urllib.parse.urlsplit(url).path.lstrip("/")
    cache = _incoming(sha256)
    try:
        _fetch_one(url, sha256, cache, size_pin)
        which = "upstream"
    except InstallError as first:
        alt = mirror.file_url(sha256)
        if not alt:
            raise
        try:
            _fetch_one(alt, sha256, cache, size_pin)
        except InstallError as second:
            _refuse(f"{first}; and Haskap's mirror could not serve it either: "
                    f"{str(second).removeprefix('refused: ')}")
        which = "mirror"
    _give(cache, dest)
    return which


# Returns: Where a pinned download is kept while it arrives: the data store's
#   incoming/<sha256>, which outlives the temporary folder an installation is built in.
# Errors: InstallError when ``sha256`` is not 64 hex digits or that path is a link.
def _incoming(sha256: str) -> Path:
    if not re.fullmatch(r"[0-9a-f]{64}", sha256):
        _refuse(f"refused: a download pin is not a sha256 ({sha256!r})")
    folder = data_store() / "incoming"
    if folder.is_symlink():
        _refuse("refused: the download folder would be saved through a link")
    folder.mkdir(parents=True, exist_ok=True)
    dest = folder / sha256
    if dest.is_symlink():
        _refuse(f"refused: {sha256} would be saved through a link")
    return dest


# Moves the checked file ``cache`` to ``dest`` (a hard link when the disk allows it, so a
# large file is not copied). ``cache`` is removed; a later download of the same pin starts
# again, or continues from incoming/<sha256>.part when the last one stopped early.
# Errors: InstallError when ``dest`` is a link.
def _give(cache: Path, dest: Path) -> None:
    try:
        same = cache.samefile(dest)
    except OSError:
        same = cache.resolve() == dest.resolve()
    if same:
        return
    if dest.is_symlink():
        _refuse(f"refused: {dest.name} would be saved through a link")
    dest.parent.mkdir(parents=True, exist_ok=True)
    if dest.exists():
        dest.unlink()
    try:
        os.link(cache, dest)
    except OSError:
        shutil.copyfile(cache, dest)
    cache.unlink()


# Downloads ``url`` to ``dest`` and checks it as ``_fetch`` describes (no mirror).
# A download that stops early is kept beside dest (``name.part``) and the next try continues
# it with a Range request. The whole file is still checked against ``sha256`` and ``size_pin``;
# a file that does not match is deleted, and a server that ignores Range is read from the start.
# A server that has nothing past the bytes already kept (416) is accepted when those bytes are
# the pinned file. A connection that closes before the length it promised keeps the bytes.
# Errors: InstallError as ``_fetch``.
def _fetch_one(url: str, sha256: str, dest: Path, size_pin: int = 0) -> None:
    part = dest.with_name(dest.name + ".part")
    part.with_name(part.name + ".whole").unlink(missing_ok=True)
    if dest.is_symlink() or part.is_symlink():
        _refuse(f"refused: {url} would be saved through a link")
    if dest.is_file() and not part.exists():
        size, digest = _hash_file(dest)
        if (not size_pin or size == size_pin) and digest == sha256:
            return
        if size_pin and size >= size_pin:
            dest.unlink()
        else:
            dest.replace(part)
    complete = True
    hasher, size = hashlib.sha256(), 0
    # A body that closes early is continued. A 200 where a range was asked is the whole
    # file: the part is dropped and that answer is kept. A range the server rejects is
    # dropped and the file is read from the start. Three tries cover one of each.
    for attempt in (1, 2, 3):
        hasher, size = _resume_hash(part, size_pin)
        if size_pin and size == size_pin:
            break
        headers = {"User-Agent": USER_AGENT}
        if size:
            headers["Range"] = f"bytes={size}-"
        request = urllib.request.Request(url, headers=headers)
        try:
            resp = urllib.request.urlopen(request, timeout=300)
        except urllib.error.HTTPError as exc:
            exc.close()
            if (exc.code == 416 and size and hasher.hexdigest() == sha256
                    and (not size_pin or size == size_pin)):
                break
            if exc.code == 416 and size and attempt < 3 and part.exists():
                part.unlink()
                continue
            _refuse(f"refused: {url} could not be downloaded: {exc}")
        except (OSError, ValueError) as exc:
            _refuse(f"refused: {url} could not be downloaded: {exc}")
        try:
            code = int(getattr(resp, "status", 200) or 200)
            ranged = bool(size) and code == 206 and _range_start(
                resp.headers.get("Content-Range")) == size
            if size and not ranged:
                # Not a continuation. A 200 is the whole file. Read it aside so a short answer
                # does not replace bytes already kept; when it is complete, drop the part.
                # Any other status is tried once more from the start, then refused.
                if code == 200:
                    whole = part.with_name(part.name + ".whole")
                    try:
                        hasher, size, complete = _read_body(
                            resp, whole, hashlib.sha256(), 0, size_pin, url, code)
                    except InstallError:
                        whole.unlink(missing_ok=True)
                        raise
                    if complete:
                        part.unlink(missing_ok=True)
                        whole.replace(part)
                        hasher, size = _resume_hash(part, size_pin)
                        break
                    whole.unlink(missing_ok=True)
                    if attempt < 3:
                        continue
                    break
                if attempt < 3 and part.exists():
                    part.unlink()
                    continue
                _refuse(f"refused: {url} could not be downloaded: it answered {code}")
            hasher, size, complete = _read_body(resp, part, hasher, size, size_pin, url, code)
            if complete or attempt == 3:
                break
        except InstallError:
            raise
        except http.client.IncompleteRead:
            kept = part.stat().st_size if part.is_file() else size
            _refuse(f"refused: {url} stopped at {kept} bytes; "
                    "what arrived is kept for the next try")
        except (OSError, ValueError) as exc:
            _refuse(f"refused: {url} could not be downloaded: {exc}")
        finally:
            resp.close()
    if not complete:
        _refuse(f"refused: {url} stopped at {size} bytes; what arrived is kept for the next try")
    if size_pin and size != size_pin:
        part.unlink(missing_ok=True)
        _refuse(f"refused: {url} is {size} bytes, not the pinned {size_pin}")
    if hasher.hexdigest() != sha256:
        part.unlink(missing_ok=True)
        _refuse(f"refused: {url} has sha256 {hasher.hexdigest()}, not the pinned {sha256}")
    part.replace(dest)


def _hash_file(path: Path) -> tuple[int, str]:
    hasher, size = _resume_hash(path, 0)
    return size, hasher.hexdigest()


# Returns: (hasher of the bytes already in ``part``, how many there are). A part larger than
#   its pin is removed. A missing part is an empty hash.
def _resume_hash(part: Path, size_pin: int) -> tuple[hashlib._Hash, int]:
    hasher, size = hashlib.sha256(), 0
    if not part.is_file():
        return hasher, 0
    if size_pin and part.stat().st_size > size_pin:
        part.unlink()
        return hasher, 0
    with part.open("rb") as fh:
        for chunk in iter(lambda: fh.read(1 << 20), b""):
            size += len(chunk)
            hasher.update(chunk)
    return hasher, size


def _range_start(header: str | None) -> int | None:
    match = re.match(r"bytes (\d+)-", header or "")
    return int(match.group(1)) if match else None


# Reads ``resp`` onto the end of ``part`` (or from the start when ``size`` is 0), hashing as
#   it goes, and returns (hasher, size, whether the promised length arrived). A missing
#   Content-Length counts as finished (the close ended it). A file past its pin or the download
#   ceiling is removed.
def _read_body(resp, part: Path, hasher, size: int, size_pin: int, url: str,
               code: int) -> tuple[hashlib._Hash, int, bool]:
    raw = resp.headers.get("Content-Length")
    try:
        expected = int(raw) if raw is not None and str(raw).strip() != "" else None
    except (TypeError, ValueError):
        expected = None
    extra = expected or 0
    total = size_pin or (size + extra if code == 206 else extra)
    got = 0
    with part.open("ab" if size else "wb") as out:
        for chunk in iter(lambda: resp.read(1 << 20), b""):
            size += len(chunk)
            got += len(chunk)
            _say("", size, total)
            if size_pin and size > size_pin:
                part.unlink(missing_ok=True)
                _refuse(f"refused: {url} is larger than its pinned {size_pin} bytes")
            if size > (size_pin or MAX_DOWNLOAD) or size > MAX_PINNED_DOWNLOAD:
                part.unlink(missing_ok=True)
                _refuse(f"refused: {url} is larger than "
                        f"{(size_pin or MAX_DOWNLOAD) >> 20} MB")
            hasher.update(chunk)
            out.write(chunk)
    return hasher, size, expected is None or got >= expected


# Places the checked download ``got`` as pinned download ``d`` says, in installation
# ``work``: kept as a file at its path, or unpacked into its folder (a zip by _unzip, a tar
# through _tar_filter: no link or path leading out, no special file).
# Errors: InstallError when an archive is refused or cannot be unpacked.
def _place(d, got: Path, work: Path) -> None:
    target = work / d.to
    if d.unpack == "file":
        target.parent.mkdir(parents=True, exist_ok=True)
        shutil.copyfile(got, target)
        target.chmod(0o644)
    elif d.unpack == "gz":
        target.parent.mkdir(parents=True, exist_ok=True)
        _gunzip(got, target, Path(d.url).name)
    elif d.unpack == "zip" and d.member:
        target.mkdir(parents=True, exist_ok=True)
        _untar_member(got, d, target)
    elif d.unpack == "zip":
        target.mkdir(parents=True, exist_ok=True)
        _unzip(got, target, d.strip, d.only, d.skip)
    elif d.unpack == "deb":
        target.mkdir(parents=True, exist_ok=True)
        try:
            with _deb_data(got) as tar:
                _extract_tar(tar, target, d.strip, d.only, d.skip, Path(d.url))
        except (tarfile.TarError, OSError) as exc:
            _refuse(f"refused: {Path(d.url).name} could not be unpacked: {exc}")
    elif getattr(d, "debs", False):
        target.mkdir(parents=True, exist_ok=True)
        _untar_debs(got, d, target)
    else:
        target.mkdir(parents=True, exist_ok=True)
        try:
            with tarfile.open(got, {"tar.xz": "r:xz", "tar.bz2": "r:bz2"}.get(d.unpack, "r:gz")) \
                    as tar:
                _extract_tar(tar, target, d.strip, d.only, d.skip, Path(d.url))
        except (tarfile.TarError, OSError) as exc:
            _refuse(f"refused: {Path(d.url).name} could not be unpacked: {exc}")


# Unpacks the archive held at member ``d.member`` of the checked zip ``got`` (a wheel's
#   build) into ``target``, as a tar download is (_tar_filter, with ``d.strip`` and
#   ``d.only`` naming its own members). The member is read to a temporary file beside
#   ``target``, removed afterwards.
# Errors: InstallError when the zip holds no such plain file or it cannot be unpacked.
def _untar_member(got: Path, d, target: Path) -> None:
    name = Path(d.url).name
    with tempfile.TemporaryDirectory(dir=target.parent) as tmp:
        inner = Path(tmp) / "member"
        try:
            with zipfile.ZipFile(got) as z:
                info = z.getinfo(d.member)
                if info.is_dir() or (info.external_attr >> 16) & 0o170000 not in (0, 0o100000):
                    _refuse(f"refused: {name}'s {d.member} is not a plain file")
                with z.open(info) as src, inner.open("wb") as out:
                    shutil.copyfileobj(src, out)
        except (KeyError, zipfile.BadZipFile, OSError) as exc:
            _refuse(f"refused: {name} holds no {d.member} that can be read: {exc}")
        try:
            with tarfile.open(inner, "r:xz" if d.member.endswith(".xz") else "r:gz") as tar:
                if d.only and not any(_wanted(m.name, d.only) for m in tar.getmembers()):
                    _refuse(f"refused: {name}'s {d.member} holds none of {', '.join(d.only)}")
                _extract_tar(tar, target, d.strip, d.only, d.skip, Path(d.url))
        except (tarfile.TarError, OSError) as exc:
            _refuse(f"refused: {name}'s {d.member} could not be unpacked: {exc}")


# Unpacks each Debian package in the checked tar archive ``got`` (download ``d`` with ``debs``)
#   into ``target``, as a "deb" download is: only its data archive, through _tar_filter with
#   ``d.strip`` and ``d.only`` naming the packages' own paths. Each package is read from the
#   archive into a temporary file beside ``target``, removed afterwards.
# Errors: InstallError when the archive holds no package or one cannot be unpacked.
def _untar_debs(got: Path, d, target: Path) -> None:
    name = Path(d.url).name
    done = 0
    with tempfile.TemporaryDirectory(dir=target.parent) as tmp:
        try:
            with tarfile.open(got, "r:xz" if d.unpack == "tar.xz" else "r:gz") as outer:
                for member in outer:
                    if not member.isfile() or not member.name.endswith(".deb"):
                        continue
                    inner = Path(tmp) / "package.deb"
                    with outer.extractfile(member) as src, inner.open("wb") as out:
                        shutil.copyfileobj(src, out)
                    with _deb_data(inner) as tar:
                        _extract_tar(tar, target, d.strip, d.only, d.skip, Path(d.url))
                    inner.unlink()
                    done += 1
        except (tarfile.TarError, OSError) as exc:
            _refuse(f"refused: {name} could not be unpacked: {exc}")
    if not done:
        _refuse(f"refused: {name} holds no Debian package")


# The largest data archive of a Debian package unpacked (decompressed, for zstd).
MAX_DEB_DATA = 512 << 20
# The largest file a "gz" download is decompressed to.
MAX_GZ = 1 << 30


# Writes the checked gzip file ``got`` decompressed to ``target`` (owner-writable, not
#   executable), at most MAX_GZ bytes.
# Errors: InstallError when it is not gzip data or would be larger.
def _gunzip(got: Path, target: Path, name: str) -> None:
    import gzip

    written = 0
    try:
        with gzip.open(got, "rb") as src, target.open("wb") as out:
            for chunk in iter(lambda: src.read(1 << 20), b""):
                written += len(chunk)
                if written > MAX_GZ:
                    _refuse(f"refused: {name} decompresses to more than {MAX_GZ} bytes")
                out.write(chunk)
    except (OSError, EOFError) as exc:
        _refuse(f"refused: {name} could not be decompressed: {exc}")
    target.chmod(0o644)


# Returns: The data archive (data.tar.gz, .xz or .zst) of the checked Debian package
#   ``deb``, opened for reading. A .deb is an ar archive; only its data member is read,
#   never its control files or maintainer scripts. A zstd member needs the zstandard
#   module (one of Haskap's own locked dependencies).
# Errors: InstallError when it is not a Debian package, has no data archive, or its data
#   archive is compressed in a way that cannot be read here.
def _deb_data(deb: Path) -> tarfile.TarFile:
    import io

    raw = deb.read_bytes()
    if not raw.startswith(b"!<arch>\n"):
        _refuse(f"refused: {deb.name} is not a Debian package")
    pos = 8
    while pos + 60 <= len(raw):
        header = raw[pos:pos + 60]
        name = header[:16].decode("ascii", "replace").strip().rstrip("/")
        try:
            size = int(header[48:58].decode("ascii").strip())
        except ValueError:
            _refuse(f"refused: {deb.name} has a damaged member header")
        body = raw[pos + 60:pos + 60 + size]
        if name in ("data.tar.gz", "data.tar.xz"):
            return tarfile.open(fileobj=io.BytesIO(body),
                                mode="r:gz" if name.endswith(".gz") else "r:xz")
        if name == "data.tar.zst":
            try:
                import zstandard
            except ImportError:
                _refuse(f"refused: {deb.name}'s data is zstd-compressed, and the zstandard "
                        "module is not installed")
            plain = zstandard.ZstdDecompressor().decompress(
                body, max_output_size=MAX_DEB_DATA)
            return tarfile.open(fileobj=io.BytesIO(plain), mode="r:")
        pos += 60 + size + (size % 2)
    _refuse(f"refused: {deb.name} holds no data archive")
    raise AssertionError  # unreachable: _refuse raises


# Returns: The folder of pinned data files shared by every installation, each named by its
#   sha256 (content-addressed), so a file two entries pin (Kokoro's weights) is downloaded
#   and stored once.
def data_store() -> Path:
    return toolchains.install_root() / "entries" / ".data"


OPTIONAL_MARK = ".haskap-optional"


# Returns: The folder optional data set ``name`` of ``entry`` (install.optional_data) is laid out
#   in: the data store's optional/<entry>-<name>-<digest of its pins>/.
def optional_dir(entry: Entry, name: str) -> Path:
    d = entry.manifest.install.optional_data[name]
    digest = hashlib.sha256(json.dumps([f.model_dump() for f in d.files],
                                       sort_keys=True).encode()).hexdigest()[:12]
    return data_store() / "optional" / f"{entry.id}-{name}-{digest}"


# Returns: The folder of ``entry``'s optional data set ``name`` when it is here whole (its
#   marker written last, each file of its pinned size, each archive's folder there), else None.
def optional_ready(entry: Entry, name: str) -> Path | None:
    if name not in entry.manifest.install.optional_data:
        return None
    where = optional_dir(entry, name)
    if not (where / OPTIONAL_MARK).is_file():
        return None
    for f in entry.manifest.install.optional_data[name].files:
        p = where / f.to
        if f.unpack != "file":
            if not p.is_dir() or p.is_symlink():
                return None
            continue
        if not p.is_file() or p.is_symlink() or (f.size and p.stat().st_size != f.size):
            return None
    return where


# Fetches ``entry``'s optional data set ``name`` into the data store (each file checked
# against its sha256 and size, _stored; a gated set's with the person's account, against its
# pinned git object ids: _gated_sha256s, _stored_gated) and lays it out under its files' own names (hard links
# to the store's read-only copies, a copy that may be run for one of its programs; an archive
# unpacked into its folder by _place), its marker written last. Returns: its folder.
# Errors: InstallError for a set it does not have, or a file that cannot be fetched or is not
#   the pinned one (nothing is marked then).
def fetch_optional(entry: Entry, name: str, data_url: str = "") -> Path:
    sets = entry.manifest.install.optional_data
    if name not in sets:
        _refuse(f"refused: {entry.manifest.name} has no optional data named {name!r}")
    ready = optional_ready(entry, name)
    if ready is not None:
        return ready
    where = optional_dir(entry, name)
    file_lock.rmtree(where, ignore_errors=True)
    where.mkdir(parents=True, exist_ok=True)
    d = sets[name]
    gated = _gated_sha256s(entry, d) if d.account else {}
    data_store().mkdir(parents=True, exist_ok=True)
    with tempfile.TemporaryDirectory(prefix="haskap-optional-",
                                     dir=str(data_store())) as tmp:
        for f in sets[name].files:
            kept = _stored_gated(d, f, gated, Path(tmp)) if d.account \
                else _stored(f, Path(tmp), data_url)
            if f.unpack != "file":
                _place(f, kept, where)
                continue
            target = where / f.to
            target.parent.mkdir(parents=True, exist_ok=True)
            if f.to in sets[name].programs:
                # A program its tools run by its path: a copy that may be run, read-only.
                shutil.copyfile(kept, target)
                target.chmod(0o555)
                continue
            try:
                os.link(kept, target)
            except OSError:
                shutil.copyfile(kept, target)
                target.chmod(0o444)
    if d.account:
        # What each gated file was found to be, checked against its pin: kept with the set.
        (where / GATED_RECORD).write_text(json.dumps(
            {"hub": d.hub, "sha256": {f.to: gated.get(f.to) or _sha256_of(where / f.to)
                                      for f in d.files}}, indent=1, sort_keys=True) + "\n",
            encoding="utf-8")
    (where / OPTIONAL_MARK).write_text(sets[name].why + "\n", encoding="utf-8")
    return where


# The record, in a gated set's folder, of each of its files' sha256 as fetched and checked.
GATED_RECORD = ".haskap-hub-sha256.json"


# Returns: The token of account ``account_id`` (its first field: the Hugging Face account's
#   HF_TOKEN), or "" when it is not connected.
def _account_token(account_id: str) -> str:
    from types import SimpleNamespace

    from harness.entries import accounts

    a = accounts.ACCOUNTS.get(account_id)
    if a is None or not a.fields:
        return ""
    return accounts.env_for(SimpleNamespace(accounts=(account_id,))).get(a.fields[0].env, "")


# Returns: {path: sha256} of the Git LFS files of gated set ``d`` (HubFile), as the Hub's API
#   gives them to the person's account (``d.account``'s token) at the pinned commit, each
#   checked against its pin: the git blob sha1 of the LFS pointer naming that sha256 and size
#   must be the file's pinned object id.
# Errors: InstallError when the account is not connected, the Hub refuses it (its licence not
#   accepted on Hugging Face), or a sha256 is not the one pinned.
def _gated_sha256s(entry: Entry, d) -> dict[str, str]:
    token = _account_token(d.account)
    if not token:
        _refuse(f"refused: {d.why.split(',')[0]} is fetched with your {d.account} account, "
                "which is not connected")
    repo, _, commit = d.hub.partition("@")
    url = f"https://huggingface.co/api/models/{repo}/tree/{commit}?recursive=true"
    listed: list = []
    while url:
        req = urllib.request.Request(url)
        req.add_unredirected_header("Authorization", f"Bearer {token}")
        try:
            with urllib.request.urlopen(req, timeout=60) as r:
                listed += json.load(r)
                link = r.headers.get("Link", "")
        except (OSError, ValueError) as exc:
            _refuse(f"refused: Hugging Face did not list {repo} for your account ({exc}); "
                    "accept its licence on its page with that account first")
        url = next((part.split(";")[0].strip("<> ") for part in link.split(",")
                    if 'rel="next"' in part), "")
        # (Its next page only from huggingface.co itself: the token goes with it.)
        nxt = urllib.parse.urlsplit(url)
        if url and (nxt.scheme, nxt.netloc) != ("https", "huggingface.co"):
            _refuse(f"refused: Hugging Face's listing of {repo} goes on at {url}, not on "
                    "huggingface.co, which is not given your token")
    lfs = {f.get("path"): (f.get("lfs") or {}).get("oid", "") for f in listed
           if isinstance(f, dict) and f.get("lfs")}
    out: dict[str, str] = {}
    for f in d.files:
        if not f.lfs:
            continue
        sha = lfs.get(f.to, "")
        if not re.fullmatch(r"[0-9a-f]{64}", sha):
            _refuse(f"refused: Hugging Face gave your account no sha256 for {repo}'s {f.to} "
                    "(accept its licence on its page with that account first)")
        pointer = (f"version https://git-lfs.github.com/spec/v1\noid sha256:{sha}\n"
                   f"size {f.size}\n").encode()
        if _git_blob_sha1(pointer) != f.oid:
            _refuse(f"refused: {repo}'s {f.to} is not the pinned file (its sha256 {sha} does not "
                    "match the pinned git object)")
        out[f.to] = sha
    return out


# Returns: The git blob sha1 of ``data`` (git's object id for a file of that content).
def _git_blob_sha1(data: bytes) -> str:
    return hashlib.sha1(b"blob %d\0" % len(data) + data, usedforsecurity=False).hexdigest()


# Returns: The data store's file holding gated Hub file ``f`` of set ``d``: taken from the store
#   when there (an LFS file by its checked sha256), else fetched with the account's token into
#   ``tmp`` (the token sent to huggingface.co only, never along a redirect), checked (its size;
#   an LFS file its sha256 from ``gated``, a plain one its pinned git blob sha1) and renamed into
#   the store read-only under its sha256.
# Errors: InstallError when it cannot be fetched or is not the pinned file.
def _stored_gated(d, f, gated: dict[str, str], tmp: Path) -> Path:
    store = data_store()
    sha = gated.get(f.to, "")
    if sha:
        kept = store / sha
        if kept.is_file() and not kept.is_symlink() and kept.stat().st_size == f.size \
                and _sha256_of(kept) == sha:
            return kept
    got = tmp / f"gated-{f.oid}"
    req = urllib.request.Request(f.url)
    req.add_unredirected_header("Authorization", f"Bearer {_account_token(d.account)}")
    try:
        with urllib.request.urlopen(req, timeout=120) as r, got.open("wb") as out:
            shutil.copyfileobj(r, out, 1 << 20)
    except OSError as exc:
        _refuse(f"refused: {f.url} could not be fetched with your {d.account} account: {exc}")
    if got.stat().st_size != f.size:
        _refuse(f"refused: {f.url} is {got.stat().st_size} bytes, not the pinned {f.size}")
    if f.lfs:
        if _sha256_of(got) != sha:
            _refuse(f"refused: {f.url} is not the file whose sha256 is {sha}")
    else:
        if _git_blob_sha1(got.read_bytes()) != f.oid:
            _refuse(f"refused: {f.url} is not the pinned file (git object {f.oid})")
        sha = _sha256_of(got)
    got.chmod(0o444)
    kept = store / sha
    got.replace(kept)
    return kept


# Returns: The file of the data store holding pinned download ``d``: taken from the store
#   when a file there has its pinned size and sha256 (checked again each time), else fetched
#   (from ``data_url`` at the same path when given) into ``tmp``, checked, and renamed into
#   the store read-only. ``fetched`` (when given) records where it came from: "store", or
#   what _fetch returns.
# Errors: InstallError when it cannot be fetched or is not the pinned file.
def _stored(d, tmp: Path, data_url: str, fetched: dict[str, str] | None = None) -> Path:
    store = data_store()
    store.mkdir(parents=True, exist_ok=True)
    kept = store / d.sha256
    if kept.is_file() and not kept.is_symlink() \
            and (not d.size or kept.stat().st_size == d.size) and _sha256_of(kept) == d.sha256:
        if fetched is not None:
            fetched[d.sha256] = "store"
        return kept
    got = tmp / f"data-{d.sha256}"
    source = _fetch(d.url, d.sha256, got, data_url, d.size)
    if fetched is not None:
        fetched[d.sha256] = source
    got.chmod(0o444)
    got.replace(kept)
    return kept


# Returns: The sha256 of the file at ``path`` (hex).
def _sha256_of(path: Path) -> str:
    h = hashlib.sha256()
    with path.open("rb") as f:
        for chunk in iter(lambda: f.read(1 << 20), b""):
            h.update(chunk)
    return h.hexdigest()


# Fetches an environment's (pip-venv, npm-ci) pinned data files into its new installation
# ``work`` before it is marked: each taken from the shared data store or downloaded into it
# (_stored: checked against its pinned sha256 and size), then placed: a plain file as a
# hard link to the store's read-only copy (a copy where a link cannot be made), an archive
# unpacked (_place). An installation is never changed afterwards, so a shared file is never
# written through it.
# Errors: InstallError on the first that cannot be fetched, is not the pinned file, or
#   cannot be placed; the installation is then never marked or moved into place.
# ``fetched`` (when given) records where each came from (_stored).
def _fetch_data(entry: Entry, work: Path, tmp: Path, data_url: str = "",
                fetched: dict[str, str] | None = None) -> None:
    if _data_of(entry):
        _say(N_("Downloading its data files"))
    for d in _data_of(entry):
        kept = _stored(d, tmp, data_url, fetched)
        if d.unpack != "file":
            _place(d, kept, work)
            continue
        target = work / d.to
        target.parent.mkdir(parents=True, exist_ok=True)
        try:
            os.link(kept, target)
        except OSError:
            shutil.copyfile(kept, target)
            target.chmod(0o444)


# Unpacks the checked zip ``archive`` into ``dest``, its first ``strip`` folders left out:
#   only regular files and folders, each inside ``dest`` (no absolute path, no ".."),
#   owner-writable, executable as recorded, and relative symbolic links that lead to a place
#   inside what is unpacked (a macOS app's framework Versions/Current, as a Mac app's zip
#   carries it), made last. Nothing is placed where its folder, links followed, is not inside
#   ``dest``, and no file is written through a link.
#   With ``only``, just those members (and what is inside them) are unpacked.
# Errors: InstallError naming the first member that is refused (nothing is written then).
def _unzip(archive: Path, dest: Path, strip: int = 0, only: tuple[str, ...] = (),
           skip: tuple[str, ...] = ()) -> None:
    dest.mkdir(parents=True, exist_ok=True)
    real = dest.resolve()
    with zipfile.ZipFile(archive) as z:
        members = [i for i in z.infolist() if _wanted(i.filename, only, skip)]
        if only and not members:
            _refuse(f"refused: {archive.name} holds none of {', '.join(only)}")
        links: list[tuple[tuple[str, ...], str]] = []
        for info in members:
            p = Path(info.filename)
            kind = (info.external_attr >> 16) & 0o170000
            if kind == 0o120000 and not (p.is_absolute() or ".." in p.parts):
                parts = PurePosixPath(info.filename).parts[strip:]
                target = z.read(info).decode("utf-8", "replace")
                # How deep under what is unpacked it leads, step by step: never above it.
                depth, out_of = len(parts) - 1, not parts
                for step in target.split("/"):
                    depth += -1 if step == ".." else 0 if step in ("", ".") else 1
                    out_of = out_of or depth < 0
                if not target or target.startswith("/") or out_of:
                    _refuse(f"refused: {archive.name} holds {info.filename!r}, a link that "
                            "leads out of it")
                if parts:
                    links.append((parts, target))
                continue
            if p.is_absolute() or ".." in p.parts or kind not in (0, 0o100000, 0o040000):
                _refuse(f"refused: {archive.name} holds {info.filename!r}, which is not a plain "
                        "file inside it")
        for info in members:
            if (info.external_attr >> 16) & 0o170000 == 0o120000:
                continue
            parts = PurePosixPath(info.filename).parts[strip:]
            if not parts:
                continue
            out = dest.joinpath(*parts)
            if info.is_dir():
                _within(real, out, archive, parts)
                out.mkdir(parents=True, exist_ok=True)
                continue
            _within(real, out.parent, archive, parts)
            out.parent.mkdir(parents=True, exist_ok=True)
            with z.open(info) as src, _open_new(out) as dst:
                shutil.copyfileobj(src, dst)
                file_lock.fchmod(dst.fileno(), 0o755 if (info.external_attr >> 16) & 0o111 else 0o644)
        for parts, target in links:
            out = dest.joinpath(*parts)
            _within(real, out.parent, archive, parts)
            out.parent.mkdir(parents=True, exist_ok=True)
            _within(real, out.parent, archive, parts)
            if out.is_symlink() or out.exists():
                _refuse(f"refused: {archive.name} holds {'/'.join(parts)!r} twice")
            # Where it leads from the folder it is really made in (an earlier link followed).
            if not _inside(real, Path(os.path.realpath(out.parent)) / target):
                _refuse(f"refused: {archive.name} holds {'/'.join(parts)!r}, a link that "
                        "leads out of it")
            os.symlink(target, out)
        # Each link, once all are made, still leads inside (a later one never turns it out).
        for parts, _target in links:
            if not _inside(real, dest.joinpath(*parts)):
                _refuse(f"refused: {archive.name} holds {'/'.join(parts)!r}, a link that "
                        "leads out of it")


# Returns: Whether ``path``, every link on its way followed, is ``root`` (a real path) or
#   inside it.
def _inside(root: Path, path) -> bool:
    found = os.path.realpath(path)
    return found == str(root) or found.startswith(str(root) + os.sep)


# Refuses member ``parts`` of ``archive`` when ``path`` (where it goes, or its folder), links
# followed, is not inside ``root``: an earlier member's link never carries a later one out.
# Errors: InstallError.
def _within(root: Path, path: Path, archive: Path, parts) -> None:
    if not _inside(root, path):
        _refuse(f"refused: {archive.name} holds {'/'.join(parts)!r}, which a link in it "
                "carries out of it")


# Returns: File ``path`` opened for writing (created, or emptied), never through a link at
#   ``path`` itself.
# Errors: OSError (ELOOP when ``path`` is a link).
def _open_new(path: Path):
    return os.fdopen(os.open(path, os.O_WRONLY | os.O_CREAT | os.O_TRUNC | file_lock.NOFOLLOW,
                             0o644), "wb")


# Sets the mode of file ``path`` in installation folder ``work`` to ``mode``, never through a
# link: neither ``path`` itself nor a folder on its way that leads out of ``work``.
# Errors: InstallError when one would be followed out; OSError when ``path`` is a link.
def _chmod_inside(work: Path, path: Path, mode: int) -> None:
    if not _inside(work.resolve(), path.parent):
        _refuse(f"refused: {path.relative_to(work)} is reached through a link that leads out of "
                "its installation")
    fd = os.open(path, os.O_RDONLY | file_lock.NOFOLLOW | getattr(os, "O_NONBLOCK", 0))
    try:
        file_lock.fchmod(fd, mode)
    finally:
        os.close(fd)


# Returns: Whether archive member ``name`` is unpacked: it is one of ``only`` or inside one (any
#   member when ``only`` is empty) and matches none of the ``skip`` patterns.
def _wanted(name: str, only: tuple[str, ...], skip: tuple[str, ...] = ()) -> bool:
    if skip and any(fnmatch.fnmatchcase(name.rstrip("/"), pattern) for pattern in skip):
        return False
    if not only:
        return True
    parts = PurePosixPath(name).parts
    return any(parts[:len(PurePosixPath(o).parts)] == PurePosixPath(o).parts for o in only)


# Unpacks the open ``tar`` (downloaded as ``archive``) into ``dest``, its first ``strip``
#   folders left out (with ``only``, just those members; without ``skip``'s): through tarfile's
#   "data" filter (_tar_filter); on Windows by _untar_plain, which needs no filter.
# Errors: InstallError for a member that would land outside ``dest`` or is no plain file.
def _extract_tar(tar, dest: Path, strip: int, only: tuple[str, ...], skip: tuple[str, ...],
                 archive: Path) -> None:
    if sys.platform == "win32":
        _untar_plain(tar, dest, strip, only, skip, archive)
    else:
        tar.extractall(dest, filter=_tar_filter(strip, only, skip))


# The names Windows gives its devices: a file so named (with any extension) is the device.
_WINDOWS_DEVICES = frozenset({"CON", "PRN", "AUX", "NUL", "CONIN$", "CONOUT$",
                              *(f"COM{i}" for i in range(10)), *(f"LPT{i}" for i in range(10))})


# Windows: unpacks ``tar`` as _extract_tar says, writing only folders and plain files, so it
#   needs no extraction filter (the Python 3.12 Windows installers end at 3.12.10, whose filter
#   has the bypasses _tar_filter names, all through links). Each name is checked first: no
#   absolute path, drive, "..", backslash, colon (a stream), trailing dot or space, or device
#   name. No link is made (Windows lets only an administrator or Developer Mode make one): a
#   hard link is a copy of the member it names, written earlier inside; a symbolic link one of
#   what it leads to inside the archive, once all else is written; any other kind is refused.
# Errors: InstallError.
def _untar_plain(tar, dest: Path, strip: int, only: tuple[str, ...], skip: tuple[str, ...],
                 archive: Path) -> None:
    dest.mkdir(parents=True, exist_ok=True)
    real = dest.resolve()

    def checked(name: str) -> tuple[str, ...]:
        parts = PurePosixPath(name).parts
        bad = (name.startswith("/") or "\\" in name or ".." in parts
               or any(":" in s or s != s.rstrip(" .") or s.split(".")[0].upper() in _WINDOWS_DEVICES
                      for s in parts))
        if bad:
            _refuse(f"refused: {archive.name} holds {name!r}, which is not a plain file inside it")
        return parts[strip:]

    written: dict[tuple[str, ...], Path] = {}
    links: list[tuple[tuple[str, ...], tuple[str, ...]]] = []
    for member in tar:
        if not _wanted(member.name, only, skip):
            continue
        parts = checked(member.name)
        if not parts:
            continue
        out = dest.joinpath(*parts)
        _within(real, out.parent, archive, parts)
        if member.isdir():
            out.mkdir(parents=True, exist_ok=True)
        elif member.isreg():
            out.parent.mkdir(parents=True, exist_ok=True)
            src = tar.extractfile(member)
            with src, _open_new(out) as dst:
                shutil.copyfileobj(src, dst)
                file_lock.fchmod(dst.fileno(), 0o755 if member.mode & 0o111 else 0o644)
            written[parts] = out
        elif member.islnk():
            to = checked(member.linkname)
            if to not in written:
                _refuse(f"refused: {archive.name} holds {member.name!r}, a link to what it "
                        "does not hold before it")
            out.parent.mkdir(parents=True, exist_ok=True)
            shutil.copyfile(written[to], out)
            written[parts] = out
        elif member.issym():
            # Where it leads, from its own folder, step by step: never above what is unpacked.
            at = list(parts[:-1])
            for step in member.linkname.split("/"):
                if step == "..":
                    if not at:
                        _refuse(f"refused: {archive.name} holds {member.name!r}, a link that "
                                "leads out of it")
                    at.pop()
                elif step not in ("", "."):
                    at.append(step)
            if member.linkname.startswith("/") or not at:
                _refuse(f"refused: {archive.name} holds {member.name!r}, a link that leads out "
                        "of it")
            links.append((parts, tuple(at)))
        else:
            _refuse(f"refused: {archive.name} holds {member.name!r}, which is not a plain file "
                    "inside it")
    # Each link as a copy of what it leads to (a link to a link followed, at most as many times
    # as there are links); one that leads to nothing here is left out, as a dangling link is.
    for _ in range(len(links)):
        left = []
        for parts, to in links:
            src = dest.joinpath(*to)
            if to in written or (src.is_dir() and _inside(real, src)):
                out = dest.joinpath(*parts)
                _within(real, out.parent, archive, parts)
                out.parent.mkdir(parents=True, exist_ok=True)
                if src.is_dir():
                    shutil.copytree(src, out, dirs_exist_ok=True)
                else:
                    shutil.copyfile(src, out)
                    written[parts] = out
            else:
                left.append((parts, to))
        if len(left) == len(links):
            break
        links = left


# Returns: The extraction filter for a tar unpacked with its first ``strip`` folders left
#   out (and, with ``only``, just those members): tarfile's "data" filter (no absolute
#   path, nothing leading out by a path or a link, no special file), applied again after a
#   member is renamed, so a link is checked where it lands.
# Errors: InstallError when this Python lacks os.path.ALLOW_MISSING: its tarfile data filter has
#   bypasses (CVE-2025-4517, CVE-2025-4138, CVE-2025-4330) that the fixed patch releases close.
def _tar_filter(strip: int, only: tuple[str, ...] = (), skip: tuple[str, ...] = ()):
    if not hasattr(os.path, "ALLOW_MISSING"):
        _refuse("refused: this Python's tarfile data filter has known bypasses (CVE-2025-4517, "
                "CVE-2025-4138, CVE-2025-4330); update Python to its latest patch release and "
                "run this again")

    def keep(member: tarfile.TarInfo, dest: str) -> tarfile.TarInfo | None:
        if not _wanted(member.name, only, skip):
            return None
        member = tarfile.data_filter(member, dest)
        if not strip:
            return member
        parts = PurePosixPath(member.name).parts
        if len(parts) <= strip:
            return None
        renamed = {"name": "/".join(parts[strip:])}
        if member.islnk():
            renamed["linkname"] = "/".join(PurePosixPath(member.linkname).parts[strip:])
        return tarfile.data_filter(member.replace(**renamed, deep=False), dest)
    return keep


# Installs a release: every download for this platform fetched, checked against its pinned
# sha256 and only then unpacked into a new folder (tar archives through tarfile's "data"
# filter, which refuses links and paths leading out and special files), the program (and
# each pack tool it gives its host) made executable, the marker written, the folder renamed
# into place. Nothing is run.
def _release(entry: Entry, *, index_url: str = "") -> str:
    m = entry.manifest.install
    here = platform_key()
    if here not in m.release:
        _refuse(f"refused: {entry.manifest.name} {entry.manifest.upstream.tag} is not "
                f"published for this computer ({here}; pinned for "
                f"{', '.join(sorted(m.release))})")
    dest = install_dir(entry)
    dest.parent.mkdir(parents=True, exist_ok=True)
    with tempfile.TemporaryDirectory(dir=dest.parent) as tmp:
        work, fetched = Path(tmp) / "env", Path(tmp) / "downloads"
        work.mkdir()
        fetched.mkdir()
        sources: dict[str, str] = {}
        for n, d in enumerate(_downloads(entry)):
            got = fetched / str(n)
            sources[d.sha256] = _fetch(d.url, d.sha256, got, index_url, d.size)
            _place(d, got, work)
        # What it builds from its pinned source here (install.builds), each in a sandbox of
        # its own with no network, on pinned tools only (harness.entries.source_build).
        for b in m.builds.get(here, ()):
            from harness.entries import source_build

            _say(said_kept(saying("Building {name} from its source", name=b.name)))
            source_build.build(entry, b, work, dest, Path(tmp))
        prog = program(entry, work)
        if not prog.is_file() or prog.is_symlink():
            _refuse(f"refused: {entry.manifest.name}'s download holds no "
                    f"{prog.relative_to(work)}")
        _chmod_inside(work, prog, 0o755)
        # Each program it gives its host as a pack tool too: a helper published as a bare
        # program (VHS's ttyd) is kept as a plain file, which could not be run.
        for tool in _pack_tools(entry, work, here):
            tool.chmod(tool.stat().st_mode | 0o555)
        if m.node_lockfile:
            _say(N_("Installing its Node packages"))
            _node_packages(entry, work / "node", Path(tmp))
        if m.node_packages:
            _say(N_("Installing its Node packages"))
            _adapter_node_packages(entry, work, Path(tmp))
        if m.lockfile:
            # Its own Python environment beside the downloads (its python links to the
            # interpreter it was made from; the broker lets the jail read that).
            _say(N_("Installing its Python packages"))
            uv = _pinned_uv()
            if uv is None:
                _refuse("refused: the pinned uv is not installed (./setup.sh installs it)")
            # Its wheels come from the package index (``index_url`` is the downloads'
            # mirror here, not an index).
            _venv_into(entry, uv, work, Path(tmp))
            _environments_into(entry, uv, work, Path(tmp), "", index_url)
        _settle_for_mac(entry, work, programs=[prog, *_pack_tools(entry, work, here)])
        _write_marker(entry, work, sources)
        _replace(entry, work, dest)
    return (f"{entry.manifest.name} {entry.manifest.upstream.tag} installed at {dest} "
            "(every download checked against its pinned sha256)")


# Returns: Each program ``entry`` (a release installation being made at ``work``) gives its
#   host as a pack tool on platform ``here`` that is a plain file there (not a link).
def _pack_tools(entry: Entry, work: Path, here: str) -> list[Path]:
    pack = entry.manifest.pack
    out = []
    for rel in ([*pack.tools.values(), *pack.platform_tools.get(here, {}).values()]
                if pack is not None else ()):
        tool = work / rel
        if tool.is_file() and not tool.is_symlink():
            out.append(tool)
    return out


# Installs a release's Node packages (install.node_lockfile) into ``dest``: the project's own
# package.json and package-lock.json, from its pinned source (checked unchanged first),
# installed by npm ci on the pinned Node (npm_ci: integrity hashes checked, no install
# scripts).
# Errors: InstallError when the pinned Node is missing, the source changed, or npm ci fails.
def _node_packages(entry: Entry, dest: Path, tmp: Path) -> None:
    m = entry.manifest.install
    node = toolchains.node()
    if node is None:
        _refuse(f"refused: {entry.manifest.name}'s Node packages install on the pinned Node, "
                "which is not installed")
    if entry.source_dir is None or entry.source_refusal():
        _refuse(f"refused: {entry.manifest.name}'s pinned source is not as imported")
    lock = entry.source_dir / m.node_lockfile
    dest.mkdir(parents=True, exist_ok=True)
    shutil.copyfile(lock.with_name("package.json"), dest / "package.json")
    shutil.copyfile(lock, dest / "package-lock.json")
    # Its native builds (a bundler's, a compositor's) are this platform's optional packages.
    proc = npm_ci(dest, Path(node["bin"]), tmp, optional=True)
    if proc.returncode != 0:
        _refuse(f"refused: npm ci did not install {entry.manifest.name}'s Node packages: "
                + (proc.stderr.strip().splitlines() or ["no detail"])[-1][:300])


# Returns: The sha256 of ``entry``'s Node packages' pin (install.node_packages): its lock and
#   the package.json beside it, in the adapter folder.
def _node_packages_sha256(entry: Entry) -> str:
    lock = entry.adapter_dir / entry.manifest.install.node_packages
    h = hashlib.sha256()
    for f in (lock.with_name("package.json"), lock):
        h.update(hashlib.sha256(f.read_bytes()).digest())
    return h.hexdigest()


# Where an installation keeps the Node packages of its adapter's lock (install.node_packages),
# and the link in its own Node's prefix that leads there (Node's global folder, $PREFIX/lib/node).
NODE_PACKAGES = "node-packages"
NODE_GLOBAL = Path("node") / "lib" / "node"


# Installs ``entry``'s Node packages (install.node_packages) into ``work``/node-packages: the
# adapter's package.json and package-lock.json, installed by npm ci on the pinned Node
# (integrity hashes checked, no install scripts, this platform's optional packages). Where
# ``work`` holds its own Node (node/bin/node, one of its downloads), node/lib/node is made a
# link to the packages, so its scripts' require() finds them wherever the script is.
# Errors: InstallError when the pinned Node is missing or npm ci fails.
def _adapter_node_packages(entry: Entry, work: Path, tmp: Path) -> None:
    node = toolchains.node()
    if node is None:
        _refuse(f"refused: {entry.manifest.name}'s Node packages install on the pinned Node, "
                "which is not installed")
    lock = entry.adapter_dir / entry.manifest.install.node_packages
    dest = work / NODE_PACKAGES
    dest.mkdir(parents=True, exist_ok=True)
    shutil.copyfile(lock.with_name("package.json"), dest / "package.json")
    shutil.copyfile(lock, dest / "package-lock.json")
    proc = npm_ci(dest, Path(node["bin"]), tmp, optional=True)
    if proc.returncode != 0:
        _refuse(f"refused: npm ci did not install {entry.manifest.name}'s Node packages: "
                + (proc.stderr.strip().splitlines() or ["no detail"])[-1][:300])
    link = work / NODE_GLOBAL
    if (work / PINNED_NODE).is_file() and not link.exists():
        link.parent.mkdir(parents=True, exist_ok=True)
        link.symlink_to(Path("..", "..", NODE_PACKAGES, "node_modules"))


# Builds ``entry``'s web frontends (install.node_builds) into ``work``: each folder of its
# pinned source (checked unchanged first) copied to its ``to``, the adapter's package.json and
# package-lock.json over its own, its packages installed by npm ci on the pinned Node
# (integrity hashes checked, no install scripts, this platform's optional packages), each
# build script run offline, what it must make checked, and its node_modules removed.
# Upstream stays byte for byte: only the copy is built.
# Errors: InstallError when its source changed, the pinned Node is missing, or npm ci or a
#   build fails or makes less than it names.
def _node_builds(entry: Entry, work: Path, tmp: Path) -> None:
    node = toolchains.node()
    if node is None:
        _refuse(f"refused: {entry.manifest.name}'s web pages build on the pinned Node, which "
                "is not installed")
    if entry.source_dir is None or entry.source_refusal():
        _refuse(f"refused: {entry.manifest.name}'s pinned source is not as imported "
                "(scripts/upstream_restore.py fetches it)")
    for b in entry.manifest.install.node_builds:
        src = (entry.source_dir / b.source).resolve()
        if not src.is_dir() or not src.is_relative_to(entry.source_dir.resolve()):
            _refuse(f"refused: {entry.manifest.name}'s source has no folder {b.source}")
        dest = work / b.to
        shutil.copytree(src, dest, symlinks=True,
                        ignore=shutil.ignore_patterns("node_modules", "dist"))
        lock = entry.adapter_dir / b.lockfile
        shutil.copyfile(lock.with_name("package.json"), dest / "package.json")
        shutil.copyfile(lock, dest / "package-lock.json")
        proc = npm_ci(dest, Path(node["bin"]), tmp, optional=True)
        if proc.returncode != 0:
            _refuse(f"refused: npm ci did not install {b.source}'s packages: "
                    + (proc.stderr.strip().splitlines() or ["no detail"])[-1][:300])
        for script in b.run:
            proc = npm_run(dest, Path(node["bin"]), tmp, script)
            if proc.returncode != 0:
                _refuse(f"refused: building {b.source} (npm run {script}) failed: "
                        + (proc.stderr.strip().splitlines() or ["no detail"])[-1][:300])
        missing = [m for m in b.makes if not (dest / m).exists()]
        if missing:
            _refuse(f"refused: building {b.source} did not make {missing}")
        file_lock.rmtree(dest / "node_modules", ignore_errors=True)


# ------------------------------------------------------------------ macOS

# On a Mac (an installation for a darwin-* platform_key) three things differ, and nothing else:
# * a build from source is refused before anything is downloaded (mac_refusal): its only
#   sandbox is bubblewrap's (harness.entries.source_build, py_source_build), and a build is
#   never run outside one;
# * what is installed loses macOS's quarantine mark, should the process that wrote it have
#   been given one (_clear_quarantine): every file in it was checked against its pin (a sha256,
#   a lockfile's hashes), which is what the mark would otherwise ask Gatekeeper to judge;
# * a release's program and pack tools are checked before it is marked installed
#   (_check_mac_program): a Linux (ELF) program, or a Mac one built for another processor (with
#   no Rosetta to run it), or, on Apple silicon, one that is not code-signed (macOS kills an
#   unsigned arm64 program as it starts), is refused with the reason, so the entry never
#   shows as installed when macOS would not run it.
# On Linux none of this runs (_on_mac is False): its installations are as before.

# Returns: Whether this installation is for a Mac (platform_key darwin-*).
def _on_mac() -> bool:
    return platform_key().startswith("darwin-")


# Returns: Why ``entry`` cannot be installed on this Mac ("" when it can, and always "" off a
#   Mac): what it builds from its pinned source here (install.builds for this platform, or an
#   environment's ``builds`` that are not wheels), each named.
def mac_refusal(entry: Entry) -> str:
    if not _on_mac():
        return ""
    m = entry.manifest.install
    named = [b.name for b in m.builds.get(platform_key(), ())]
    if m.method in ("pip-venv", "release"):
        from harness.entries import py_source_build

        files = [m.source_builds] if m.source_builds else []
        files += [env.builds for _, env in sorted(m.environments.items())
                  if env.builds and for_here(env)]
        for f in files:
            try:
                archives = py_source_build.read_builds(entry.adapter_dir / f)
            except (OSError, py_source_build.BuildError):
                continue                  # refused with its reason where it is read
            named += [a.filename for a in archives if not a.is_wheel]
    if not named:
        return ""
    return (f"{entry.manifest.name} builds {', '.join(named)} from source as it installs, and "
            "on macOS Haskap has no sandbox to run a build in (on Linux it runs in "
            "bubblewrap's), so it is not built here unconfined; it needs a prebuilt macOS "
            "download pinned instead. Nothing was downloaded")


# Makes ``entry``'s new installation ``work`` ready on a Mac, before it is marked (nothing off
# a Mac): its quarantine mark cleared, and a release's ``programs`` checked (_check_mac_program).
# Errors: InstallError when a program is one macOS would not run.
def _settle_for_mac(entry: Entry, work: Path, programs=()) -> None:
    if not _on_mac():
        return
    _clear_quarantine(work)
    for prog in programs:
        _check_mac_program(entry, prog, work)


# macOS's extended attribute marking a file as downloaded, for Gatekeeper.
QUARANTINE = "com.apple.quarantine"


# Removes the quarantine mark (QUARANTINE) from ``root`` and everything in it, never through a
# link (XATTR_NOFOLLOW). Only on macOS itself; elsewhere there is no such mark.
def _clear_quarantine(root: Path) -> None:
    if sys.platform != "darwin":
        return
    import ctypes
    import ctypes.util

    libc = ctypes.CDLL(ctypes.util.find_library("c") or "libc.dylib", use_errno=True)
    remove = libc.removexattr
    remove.argtypes = (ctypes.c_char_p, ctypes.c_char_p, ctypes.c_int)
    name, nofollow = QUARANTINE.encode(), 0x0001
    for folder, dirs, files in os.walk(root):
        for n in (*dirs, *files, None):
            path = os.path.join(folder, n) if n is not None else folder
            remove(os.fsencode(path), name, nofollow)   # ENOATTR when unmarked: nothing to do


# Mach-O CPU types (mach/machine.h) by this computer's platform_key processor.
_CPU = {"arm64": 0x0100000C, "x64": 0x01000007}


# Returns: The processors the program file ``head`` (its first bytes) is built for, by
#   platform_key's names ({"arm64"}, {"x64", "arm64"} for a universal one, set() for another
#   processor); None when it is not a Mach-O program (a script, or a file of another kind).
def mach_o_processors(head: bytes) -> set[str] | None:
    import struct

    names = {v: k for k, v in _CPU.items()}
    if len(head) < 8:
        return None
    magic_le = struct.unpack("<I", head[:4])[0]
    if magic_le in (0xFEEDFACE, 0xFEEDFACF):
        cpu = struct.unpack("<I", head[4:8])[0]
        return {names[cpu]} if cpu in names else set()
    magic_be = struct.unpack(">I", head[:4])[0]
    if magic_be in (0xCAFEBABE, 0xCAFEBABF):
        count = struct.unpack(">I", head[4:8])[0]
        # A Java class file starts the same way; its "count" is its version (45 and up).
        if not 0 < count < 20:
            return None
        size = 20 if magic_be == 0xCAFEBABE else 32
        out = set()
        for i in range(count):
            at = 8 + i * size
            if len(head) < at + 4:
                break
            cpu = struct.unpack(">I", head[at:at + 4])[0]
            if cpu in names:
                out.add(names[cpu])
        return out
    return None


# Returns: Whether Rosetta (which runs Intel programs on Apple silicon) is installed.
def _rosetta() -> bool:
    return Path("/Library/Apple/usr/share/rosetta/rosetta").exists()


# Returns: Why codesign refuses program ``prog``'s signature ("" when it verifies, or when
#   codesign cannot be run here: only macOS has it).
def _codesign_problem(prog: Path) -> str:
    if sys.platform != "darwin" or not Path("/usr/bin/codesign").is_file():
        return ""
    try:
        proc = subprocess.run(["/usr/bin/codesign", "--verify", str(prog)], capture_output=True,
                              text=True, encoding="utf-8", errors="replace", timeout=120, check=False,
                              env=subprocess_env({"PATH": "/usr/bin:/bin"}, harness_tools=False))
    except (OSError, subprocess.TimeoutExpired):
        return ""
    if proc.returncode == 0:
        return ""
    return (proc.stderr.strip().splitlines() or ["its signature does not verify"])[-1][:200]


# Checks that macOS will run ``prog`` (a program of the release installation ``work`` of
# ``entry``): not a Linux (ELF) program; a Mach-O one built for this processor (an Intel-only one
# on Apple silicon only where Rosetta is installed); on Apple silicon, code-signed (an ad hoc
# linker signature is enough). A script or another kind of file is left alone. Never run.
# Errors: InstallError saying which and why.
def _check_mac_program(entry: Entry, prog: Path, work: Path) -> None:
    try:
        with prog.open("rb") as f:
            head = f.read(4096)
    except OSError:
        return
    rel = prog.relative_to(work)
    here = platform_key().split("-", 1)[1]
    if head[:4] == b"\x7fELF":
        _refuse(f"refused: {entry.manifest.name}'s {rel} is a Linux program (ELF), which macOS "
                f"cannot run; its {platform_key()} download is not a macOS build")
    procs = mach_o_processors(head)
    if procs is None:
        return
    if here not in procs and not (here == "arm64" and "x64" in procs and _rosetta()):
        built = ", ".join(sorted(procs)) or "another processor"
        _refuse(f"refused: {entry.manifest.name}'s {rel} is built for {built}, not this "
                f"Mac's {here}" + (" (and Rosetta, which runs Intel programs here, is not "
                                   "installed)" if here == "arm64" and "x64" in procs
                                   else ""))
    if here == "arm64":
        why = _codesign_problem(prog)
        if why:
            _refuse(f"refused: {entry.manifest.name}'s {rel} is not validly code-signed, and "
                    f"macOS on Apple silicon will not run it ({why})")


METHODS = {"pip-venv": _pip_venv, "npm-ci": _npm_ci, "binary": _binary, "release": _release,
           "none": lambda entry, index_url="": f"{entry.manifest.name} needs no install"}


# ------------------------------------------------------------------ uninstalling

# The methods whose installation is a folder of the entry's own under toolchains/entries/<id>/,
# which Uninstall removes. A binary's is Haskap's own pinned toolchain (its agents run it too)
# and a skill pack's is its pinned source: neither is ever removed.
REMOVABLE = ("pip-venv", "npm-ci", "release")


# Returns: Whether ``entry``'s installation is one Uninstall can remove (its method keeps it in
#   a folder of its own); whether it is installed now is installed()'s question.
def removable(entry: Entry) -> bool:
    return entry.manifest.install.method in REMOVABLE


# Removes ``path`` and everything in it; a folder unpacked without write permission (a tar's
# 0555 folder) is made writable first. Links are removed, never followed.
def _remove_tree(path: Path) -> None:
    import stat

    def again(func, p, _exc):
        for d in {os.path.dirname(p), p}:
            if os.path.isdir(d) and not os.path.islink(d):
                os.chmod(d, stat.S_IMODE(os.lstat(d).st_mode) | stat.S_IRWXU)
        func(p)

    shutil.rmtree(path, onexc=again)


# Uninstalls ``entry`` (Uninstall on its card): removes its installations, every pin of it, and
# the model cache it keeps between runs beside them (harness.entries.entry_cache), from its
# folder under toolchains/entries/ (install_dir's parent, named by its id), then each
# of its pinned data files the shared data store beside it keeps that no installation links
# any more and no other listed entry pins, and each file the store of shared files keeps
# that nothing else names any more (harness.entries.shared_files.prune). The folder is first
# renamed aside, so a half-removed installation is never taken for one. Never its pinned source (catalog_upstream/,
# nonfree_upstream/), its container images, any run's records, or anything outside that
# folder and its own data files. Whether a run uses it is the caller's question
# (harness.entries.install_queue.uninstall).
# Returns: The folder removed, or None when nothing of it was installed.
# Errors: InstallError when its method keeps no folder of its own (a binary, a skill pack), or
#   its folder is not where an entry's installations are kept (a link, another name, holding
#   or inside its pinned source); OSError when it could not be removed.
#   A vendor program it needs (pack.requires) goes with it, unless another installed entry
#   needs it too (requirements_freed); the person's account and accepted licence stay.
def uninstall(entry: Entry) -> Path | None:
    freed = requirements_freed(entry)
    removed = _uninstall_one(entry)
    for need in freed:
        removed = _uninstall_one(need) or removed
    return removed


# Returns: The vendor programs ``entry`` needs that uninstalling it removes: those here that no
#   other installed entry needs.
def requirements_freed(entry: Entry) -> tuple[Entry, ...]:
    from harness.entries import registry

    mine = requirements(entry)
    if not mine:
        return ()
    kept = {r.id for e in registry.entries().values()
            if e.id != entry.id and e.manifest.pack is not None and e.manifest.pack.requires
            and own_installed(e) is not None for r in requirements(e)}
    return tuple(r for r in mine if r.id not in kept and install_dir(r).parent.exists())


def _uninstall_one(entry: Entry) -> Path | None:
    name = entry.manifest.name
    if not removable(entry):
        _refuse(f"refused: {name} keeps no installation of its own to remove")
    folder = install_dir(entry).parent
    if folder.name != entry.id or folder.parent.name != "entries" or folder.is_symlink():
        _refuse(f"refused: {folder} is not where {name}'s installation is kept")
    # Held under the entry's lock (as _replace holds it), so no install is replacing the folder.
    with _entry_lock(entry):
        if not folder.exists():
            _prune_data(entry, folder.parent)
            return None
        if not folder.is_dir():
            _refuse(f"refused: {folder} is not a folder")
        real = folder.resolve()
        if entry.source_dir is not None:
            src = Path(entry.source_dir).resolve()
            if src == real or real in src.parents or src in real.parents:
                _refuse(f"refused: {folder} holds {name}'s pinned source, which is never removed")
        aside = folder.with_name(f".removing-{entry.id}-{os.urandom(4).hex()}")
        try:
            folder.rename(aside)
        except OSError as exc:
            # A folder that cannot be renamed in place (overlayfs, as in a container image,
            # answers EXDEV) is removed where it is.
            if exc.errno != errno.EXDEV:
                raise
            aside = folder
        _remove_tree(aside)
        _prune_data(entry, folder.parent)
    # And the store's names for files no other installation names any more
    # (harness.entries.shared_files).
    from harness.entries import shared_files

    shared_files.after_uninstall()
    return folder


# Removes from the data store in ``entries_root`` (its .data folder) each of ``entry``'s pinned
# data files that no installation links any more (one link: the store's own) and that no other
# listed entry pins. Kept when the catalog cannot be read.
def _prune_data(entry: Entry, entries_root: Path) -> None:
    from harness.entries import registry

    def every(m) -> set[str]:
        return {d.sha256 for d in (*m.data, *(x for ds in m.extra.values() for x in ds))}

    mine = every(entry.manifest.install)
    if not mine:
        return
    try:
        others = registry.entries()
    except ValueError:
        return
    pinned = {sha for i, e in others.items() if i != entry.id
              for sha in every(e.manifest.install)}
    store = Path(entries_root) / ".data"
    for sha in sorted(mine - pinned):
        kept = store / sha
        try:
            st = kept.lstat()
        except OSError:
            pass
        else:
            if kept.is_file() and not kept.is_symlink() and st.st_nlink == 1:
                kept.unlink()
        # A download of it that stopped early, kept so a later install can continue.
        for leftover in (store / "incoming" / sha, store / "incoming" / f"{sha}.part"):
            try:
                if leftover.is_file() and not leftover.is_symlink():
                    leftover.unlink()
            except OSError:
                pass
