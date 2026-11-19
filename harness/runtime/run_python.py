# harness/runtime/run_python.py
# Purpose: The run's own Python environments (one per run tree and per candidate): made, put on PATH, installed into, identified.
# Used by: harness.runtime.untrusted, harness.agents.roles, harness.agents.sdk_stages, harness.loop.engine,
#   harness.cli, and 14 other modules.
# Every run has its own Python environment, made by Haskap with the pinned uv
# (toolchains.uv) on Haskap's base interpreter, in a folder the supervisor makes
# (harness.cli._python_place) and binds into the run's sandbox,
# <data root>/run-envs/<tree id>/. It holds venv/ (python; pip and python -m pip are
# uv's pip; pytest), cache/ (UV_CACHE_DIR, shared by the tree's environments; installs
# copy, never link), browsers/ (PLAYWRIGHT_BROWSERS_PATH), scratch/ (each agent call's
# kept HOME and TMPDIR) and candidates/<candidate id>/venv/ (ensure_candidate).
# <tree id> is the run id, or for a resume the tree's first run, so a resume continues
# with what was installed. Each candidate gets a copy of the run's environment, so
# concurrent builders cannot change each other's packages; use(candidate id) selects
# it through a context variable. Agent terminals get the environment first on PATH,
# writable except for a reader such as a reviewer (terminal, agent_writable); checks
# get it on PATH and are not given it writable (for_checks). Haskap installs a tree's
# declared dependencies into it (install_declared).
# Agents control the folder's contents, so every write Haskap makes there runs
# confined through harness.runtime.untrusted (a planted link cannot carry it
# elsewhere). What Haskap reads there is data only: listings, pyvenv.cfg's version,
# and RECORD and .pth files opened without following links; nothing in it is run
# outside confinement. Every check records the identity (package digest) it ran on;
# evidence recorded on an earlier package set is reported as superseded. Haskap's own
# site-packages stay importable behind the environment's through a fallback .pth
# line. The folder is kept after the run, for a resume.

from __future__ import annotations

import contextlib
import contextvars
import hashlib
import os
import re
import shlex
import subprocess
import sys
import sysconfig
import threading
from dataclasses import dataclass
from pathlib import Path

# The run's place, handed by the supervisor to the sandboxed run
# (harness.cli._enter_sandbox).
ENV = "HASKAP_RUN_PYTHON"
# A package index for the run's installs instead of PyPI (a mirror, or a test
# stand-in): HASKAP_PYTHON_INDEX.
INDEX_NAME = "PYTHON_INDEX"
FALLBACK_PTH = "zz_haskap_fallback.pth"
# What a tree declares, in the order uv is given them.
REQUIREMENT_FILES = ("requirements.txt", "requirements-dev.txt", "requirements-test.txt",
                     "requirements_test.txt", "test-requirements.txt")
_TEST_EXTRAS = ("test", "tests", "testing", "dev")
_NAME = re.compile(r"^[A-Za-z0-9][A-Za-z0-9._-]{0,99}$")
_MAX_LISTED = 2000
INSTALL_SECONDS = 900
# Each candidate's own environment, in the run tree's folder.
CANDIDATES = "candidates"
# Which environment this task uses (``use``): (candidate id, its agents may
# change it), or None for the run's own.
_SCOPE: contextvars.ContextVar[tuple[str, bool] | None] = contextvars.ContextVar(
    "haskap_run_python_scope", default=None)
# A later workflow of a composed plan (``namespace``): its candidates'
# environments are its own, rebuilt from the trees it is handed on the run's
# own environment, never the earlier workflow's.
_NAMESPACE: contextvars.ContextVar[str] = contextvars.ContextVar(
    "haskap_run_python_namespace", default="")


# Where every run's environment folder is: <data root>/run-envs (paths.resolve("envs")).
def root() -> Path:
    from harness import paths

    return paths.resolve("envs")


# The folder of run tree tree_id's environment.
# Returns: root()/tree_id, or None when tree_id is empty, ".", "..", or does not match
#   _NAME (letters, digits, ".", "_", "-"; at most 100 characters), so it cannot
#   name a path outside root().
def place_for(tree_id: str) -> Path | None:
    if not tree_id or not _NAME.match(tree_id) or tree_id in (".", ".."):
        return None
    return root() / tree_id


# Makes the run tree's folder and its venv, cache, scratch and browsers folders (mode
# 0700). Called by the supervisor outside the sandbox, so the sandbox can bind it.
# Returns: The folder, or None for an invalid tree id or an OSError; the run then has
#   no environment of its own and records why (ensure).
def make_place(tree_id: str) -> Path | None:
    place = place_for(tree_id)
    if place is None:
        return None
    try:
        place.mkdir(parents=True, exist_ok=True, mode=0o700)
        for sub in ("venv", "cache", "scratch", "browsers"):
            (place / sub).mkdir(exist_ok=True, mode=0o700)
    except OSError:
        return None
    return place


# One environment's folder and the paths derived from it. Frozen; computing a path
# creates nothing. tree is set only for a candidate's environment.
@dataclass(frozen=True)
class RunPython:
    place: Path
    # A candidate's environment (``candidate``): the run tree's folder, which
    # holds the cache and browsers every environment of the tree shares; its
    # own place is ``<tree>/candidates/<candidate id>``. None for the run's
    # own environment, whose place is the tree's folder.
    tree: Path | None = None

    # The run tree's folder: tree for a candidate's environment, else place.
    @property
    def root(self) -> Path:
        return self.tree if self.tree is not None else self.place

    # The candidate whose environment this is (place's name); "" for the run's own.
    @property
    def scope(self) -> str:
        return "" if self.tree is None else self.place.name

    # "<tree id>" or "<tree id>/<candidate folder name>": which environment, stable across
    # a resume of the tree.
    @property
    def label(self) -> str:
        return self.root.name + (f"/{self.scope}" if self.scope else "")

    # The environment of candidate_id in this run tree, made or not.
    # Returns: A RunPython at <tree>/candidates/<candidate_id>, with ".<namespace>" appended
    #   inside a namespace(); None when candidate_id or the resulting name fails the same
    #   checks as place_for.
    def candidate(self, candidate_id: str) -> RunPython | None:
        if not candidate_id or not _NAME.match(candidate_id) or candidate_id in (".", ".."):
            return None
        ns = _NAMESPACE.get()
        name = f"{candidate_id}.{ns}" if ns else candidate_id
        if not _NAME.match(name):
            return None
        return RunPython(self.root / CANDIDATES / name, tree=self.root)

    # The virtual environment folder, place/venv.
    @property
    def venv(self) -> Path:
        return self.place / "venv"

    # uv's cache folder, shared by the tree: root/cache.
    @property
    def cache(self) -> Path:
        return self.root / "cache"

    # The Playwright browsers folder, shared by the tree: root/browsers.
    @property
    def browsers(self) -> Path:
        return self.root / "browsers"

    # The environment's bin folder.
    @property
    def bin(self) -> Path:
        return self.venv / "bin"

    # The environment's interpreter path, bin/python.
    @property
    def python(self) -> Path:
        return self.bin / "python"

    # Whether the environment is made: venv/pyvenv.cfg is a file and bin/python exists.
    def ready(self) -> bool:
        return (self.venv / "pyvenv.cfg").is_file() and self.python.exists()

    # What an agent's tools may change of it: the venv, the shared cache and, when it
    # exists, the shared browsers folder (scratch directories are each call's own).
    def writable(self) -> list[Path]:
        return [self.venv, self.cache, *([self.browsers] if self.browsers.is_dir() else [])]

    # The first venv/lib/python3*/site-packages folder in sorted order, or None.
    def site_packages(self) -> Path | None:
        found = sorted(self.venv.glob("lib/python3*/site-packages"))
        return found[0] if found else None


# The run's own environment (the one its candidates' are copied from).
# Returns: A RunPython for $HASKAP_RUN_PYTHON when it is set and ready(); else None.
def base() -> RunPython | None:
    value = os.environ.get(ENV, "").strip()
    if not value:
        return None
    rp = RunPython(Path(value))
    return rp if rp.ready() else None


# The environment this task's agents and checks use.
# Returns: Inside use(candidate id), that candidate's environment once it is ready, else
#   the run's own (base()); outside use(), base(). None when the run has none.
def current() -> RunPython | None:
    rp = base()
    held = _SCOPE.get()
    if rp is None or held is None:
        return rp
    own = rp.candidate(held[0])
    return own if own is not None and own.ready() else rp


# The candidate id this task's use() names; "" for the run's own.
def scope() -> str:
    held = _SCOPE.get()
    return held[0] if held is not None else ""


# Within it, this task and every task or thread started with its context (helpers,
# asyncio.to_thread) uses candidate_id's environment: agent terminals, checks, launch.
# Inputs: writable says whether its agents may change it (a builder and its helpers);
#   a reviewer reads it only. A falsy candidate_id selects the run's own.
# Side effects: Sets the _SCOPE context variable; restored on exit.
@contextlib.contextmanager
def use(candidate_id: str | None, *, writable: bool = False):
    token = _SCOPE.set((candidate_id, bool(writable)) if candidate_id else None)
    try:
        yield
    finally:
        _SCOPE.reset(token)


# Returns: This context's choice of environment ((use scope, namespace)), for a thread that
#   serves this task's tools (harness.subscription.tool_server), which carried() gives it.
def captured() -> tuple[tuple[str, bool] | None, str]:
    return _SCOPE.get(), _NAMESPACE.get()


# Sets an environment choice from captured() for the block; restored on exit.
@contextlib.contextmanager
def carried(choice: tuple[tuple[str, bool] | None, str]):
    scope_tok, ns_tok = _SCOPE.set(choice[0]), _NAMESPACE.set(choice[1])
    try:
        yield
    finally:
        _NAMESPACE.reset(ns_tok)
        _SCOPE.reset(scope_tok)


# Within it, a candidate's environment folder is "<candidate id>.<tag>": a later
# workflow of a composed plan (harness.loop.dep_handoff) makes its own environments
# and never uses an earlier workflow's.
# Side effects: Sets the _NAMESPACE context variable; restored on exit.
@contextlib.contextmanager
def namespace(tag: str):
    token = _NAMESPACE.set(str(tag or ""))
    try:
        yield
    finally:
        _NAMESPACE.reset(token)


# What an agent's tools may change of the environment this task uses (current()).
# Returns: [] without one; for a reader (use(..., writable=False)) only the browsers
#   folder when it exists, which every environment of the tree shares; otherwise
#   current().writable(). A builder whose candidate environment is not ready falls
#   back to the run's own, and so gets the run's own environment writable.
def agent_writable() -> list[Path]:
    rp = current()
    if rp is None:
        return []
    held = _SCOPE.get()
    if held is not None and not held[1]:
        return [rp.browsers] if rp.browsers.is_dir() else []
    return rp.writable()


# The folder the supervisor gave this run ($HASKAP_RUN_PYTHON), made or not.
# Returns: A RunPython when the variable names an existing directory; else None.
def given() -> RunPython | None:
    value = os.environ.get(ENV, "").strip()
    return RunPython(Path(value)) if value and Path(value).is_dir() else None


# ------------------------------------------------------------------ making it

# The pinned uv (toolchains.uv), or None when it is not installed.
def _uv() -> Path | None:
    from harness.runtime import toolchains

    return toolchains.uv()


# Haskap's own base interpreter (sys._base_executable, else sys.executable), never a
# venv's; every sandbox binds it read-only (sandbox.add_interpreter).
def _base_python() -> str:
    return str(getattr(sys, "_base_executable", "") or sys.executable)


_PIP = """#!/bin/sh
# pip for this run's environment: uv's pip, given the same arguments
# (harness/runtime/run_python.py). `uv pip install <package>` is the same.
VIRTUAL_ENV="$(cd "$(dirname "$0")/.." && pwd)"
export VIRTUAL_ENV
exec "${HASKAP_UV:-uv}" pip "$@"
"""

# `python -m pip` for this run's environment, which uv made without a pip of
# its own: uv's pip, as the `pip` script above. Without it `python3 -m pip`
# fails here, and the work it is for may move to another interpreter (the
# machine's python3, a different version without the run's packages).
# Written only where no pip is installed; installing pip replaces it.
_PIP_MODULE = """\"\"\"uv's pip, as `python -m pip` (harness/runtime/run_python.py).\"\"\"
"""
_PIP_MAIN = """import os
import shutil
import sys

# pip-only switches uv's pip does not take; they change nothing here.
_PIP_ONLY = {"--disable-pip-version-check", "--no-warn-script-location",
             "--no-python-version-warning", "--no-input"}
uv = os.environ.get("HASKAP_UV") or (UV if os.path.exists(UV) else "") or shutil.which("uv")
if not uv:
    sys.stderr.write("pip: this environment's pip is uv's pip, and uv is not available here\\n")
    sys.exit(1)
env = dict(os.environ, VIRTUAL_ENV=sys.prefix)
env.setdefault("UV_PYTHON_DOWNLOADS", "never")
os.execve(uv, [uv, "pip", *[a for a in sys.argv[1:] if a not in _PIP_ONLY]], env)
"""

_PYTEST = """#!/bin/sh
# pytest under this run's environment, so the suite imports what was
# installed in it (harness/runtime/run_python.py). Installing pytest here
# replaces this with pytest's own script.
exec "$(dirname "$0")/python" -m pytest "$@"
"""


# Haskap's own purelib and platlib folders that exist, for the fallback .pth line.
def _fallback_dirs() -> list[str]:
    out: list[str] = []
    for key in ("purelib", "platlib"):
        d = sysconfig.get_path(key)
        if d and d not in out and Path(d).is_dir():
            out.append(d)
    return out


# Makes the run's environment if it is not there yet (a resume finds the one its tree
# made) and records the outcome.
# Returns: The RunPython when it is ready; None when the run has no folder, uv is
#   missing and nothing was made, or setup failed.
# Errors: ConfinementRefused and ProtectionUnavailable through untrusted.run (from
#   _setup) propagate.
# Side effects: Runs _setup confined when uv is installed (also on an existing
#   environment, which writes only what is missing); records a run_python event
#   ("created", "continued" or "unavailable" with why; nothing when the run was given
#   no folder at all); snapshots the package list.
# Made confined because on a resume the folder is what the earlier run's agents left,
# and a link planted in it must not carry a write of Haskap's anywhere else.
def ensure(audit=None) -> RunPython | None:
    from harness.record import events

    rp = given()
    if rp is None:
        if os.environ.get(ENV):
            _record(audit, events.RunPython(outcome="unavailable",
                                            detail="its folder is not there"))
        return None
    was_ready = rp.ready()
    uv = _uv()
    if uv is None and not was_ready:
        _record(audit, events.RunPython(outcome="unavailable", place=str(rp.place),
                                        detail="uv is not installed: ./setup.sh installs it"))
        return None
    why = _setup(rp, uv) if uv is not None else ""
    if not rp.ready():
        _record(audit, events.RunPython(outcome="unavailable", place=str(rp.place),
                                        detail=why or "the environment could not be made"))
        return None
    _record(audit, events.RunPython(outcome="continued" if was_ready else "created",
                                    place=str(rp.place), python=_version(rp),
                                    uv=_uv_version(), environment=identity(rp)))
    _snapshot(rp)
    return rp


# ------------------------------------------------------------------ each candidate's own

_making: dict[str, threading.Lock] = {}


# Makes candidate_id's own environment if its tree has none yet (a resume finds the
# one its tree made) and records the outcome with its identity.
# Returns: The candidate's RunPython when ready; None when the run has no environment,
#   the id is invalid, or the copy could not be made (the candidate then uses the
#   run's own, and the record says so).
# Errors: ConfinementRefused and ProtectionUnavailable through untrusted.run (from
#   _seed) propagate.
# Side effects: Copies the run's environment as it is now (_seed, confined; no index is
#   asked), retrying once when the first copy fails; records a run_python event
#   ("created" with made_from, "continued" or "unavailable"); snapshots the package
#   list. Serialised per candidate folder by a lock.
def ensure_candidate(candidate_id: str, audit=None) -> RunPython | None:
    from harness.record import events

    rp0 = base()
    rp = rp0.candidate(candidate_id) if rp0 is not None else None
    if rp is None:
        return None
    with _lock:
        lock = _making.setdefault(str(rp.place), threading.Lock())
    with lock:
        was_ready = rp.ready()
        why = "" if was_ready else _seed(rp0, rp)
        if not rp.ready() and why:
            # Once more: the run's environment may have been changing under
            # the copy (an agent of the run installing at that moment).
            why = _seed(rp0, rp)
        if not rp.ready():
            _record(audit, events.RunPython(
                outcome="unavailable", place=str(rp.place), candidate_id=candidate_id,
                detail=(why or "it could not be made")
                + "; the candidate uses the run's own environment",
                environment=identity(rp0)))
            return None
        _record(audit, events.RunPython(
            outcome="continued" if was_ready else "created", place=str(rp.place),
            python=_version(rp), uv=_uv_version(), candidate_id=candidate_id,
            environment=identity(rp),
            made_from={} if was_ready else identity(rp0)))
        _snapshot(rp)
    return rp


# Run confined, writable only the candidate's folder: a copy of the run's
# environment, links kept as links (nothing is followed out of it), then the
# copy's own path where the original's was written in its scripts (`#!`
# lines, `activate`), so its `pytest` runs its own interpreter. Renamed into
# place only when whole: a copy cut short is never taken as made.
# argv: the run's venv, the candidate's folder
_SEED = r"""
import os, shutil, sys
src, dest = sys.argv[1:3]
part = os.path.join(dest, "venv.part")
if os.path.lexists(part):
    shutil.rmtree(part)
shutil.copytree(src, part, symlinks=True)
old, new = src.encode(), os.path.join(dest, "venv").encode()
bindir = os.path.join(part, "bin")
for name in sorted(os.listdir(bindir)):
    p = os.path.join(bindir, name)
    if os.path.islink(p) or not os.path.isfile(p):
        continue
    fd = os.open(p, os.O_RDONLY | os.O_NOFOLLOW)
    with os.fdopen(fd, "rb") as f:
        data = f.read(2_000_001)
    if len(data) > 2_000_000 or old not in data:
        continue
    fd = os.open(p, os.O_WRONLY | os.O_TRUNC | os.O_NOFOLLOW)
    with os.fdopen(fd, "wb") as f:
        f.write(data.replace(old, new))
os.rename(part, os.path.join(dest, "venv"))
"""


# Makes rp as a copy of rp0's venv by running _SEED confined (kind ENVIRONMENT, no
# network, writable only rp's folder, timeout INSTALL_SECONDS).
# Returns: "" on success, else why (OSError, timeout, a nonzero exit with the last
#   300 characters of its output, or rp's folder or its parent being a link).
# Errors: ConfinementRefused and ProtectionUnavailable through untrusted.run.
# Side effects: Creates rp's folder (outside confinement, before the link check);
#   the confined copy writes rp's venv.
def _seed(rp0: RunPython, rp: RunPython) -> str:
    from harness.runtime import untrusted

    try:
        rp.place.mkdir(parents=True, exist_ok=True, mode=0o700)
        if rp.place.is_symlink() or rp.place.parent.is_symlink():
            return "its folder is a link"
        proc = untrusted.run([_base_python(), "-I", "-S", "-c", _SEED, str(rp0.venv),
                              str(rp.place)],
                             kind=untrusted.ENVIRONMENT, cwd=rp.place, writable=[rp.place],
                             cwd_writable=False, timeout=INSTALL_SECONDS)
    except (OSError, subprocess.TimeoutExpired) as exc:
        return f"the candidate's environment could not be made: {exc}"
    if proc.returncode != 0:
        return ("the candidate's environment could not be made: "
                + (proc.stderr or proc.stdout or "").strip()[-300:])
    return ""


# Run confined, writable only the environment, the cache and the browsers folder:
# makes the environment unless it is there, then writes what is missing of `pip`,
# `pip3`, `pytest`, the fallback line and the `pip` module, never through a link.
# argv: uv, base python, venv, cache, fallback dirs...
_SETUP = r"""
import os, subprocess, sys
uv, python, venv, cache = sys.argv[1:5]
fallback = sys.argv[5:]
if not os.path.isfile(os.path.join(venv, "pyvenv.cfg")):
    p = subprocess.run([uv, "venv", "--quiet", "--no-project", "--allow-existing",
                        "--no-python-downloads", "--cache-dir", cache, "--python", python,
                        venv], capture_output=True, text=True)
    if p.returncode != 0:
        sys.stderr.write((p.stderr or p.stdout)[-300:])
        sys.exit(1)
def put(path, text, mode):
    if os.path.lexists(path):
        return
    fd = os.open(path, os.O_WRONLY | os.O_CREAT | os.O_EXCL | os.O_NOFOLLOW, mode)
    with os.fdopen(fd, "w") as f:
        f.write(text)
for name, text in (("pip", PIP), ("pip3", PIP), ("pytest", PYTEST)):
    put(os.path.join(venv, "bin", name), text, 0o755)
lib = os.path.join(venv, "lib")
for d in sorted(os.listdir(lib)) if os.path.isdir(lib) else []:
    site = os.path.join(lib, d, "site-packages")
    if d.startswith("python3") and os.path.isdir(site):
        put(os.path.join(site, PTH), "".join(x + "\n" for x in fallback), 0o644)
        pip = os.path.join(site, "pip")
        if not os.path.lexists(pip):
            os.mkdir(pip, 0o755)
        if os.path.isdir(pip) and not os.path.islink(pip):
            put(os.path.join(pip, "__init__.py"), PIP_MODULE, 0o644)
            put(os.path.join(pip, "__main__.py"), "UV = " + repr(uv) + "\n" + PIP_MAIN, 0o644)
"""


# Runs _SETUP (above) confined: kind ENVIRONMENT (no network), writable rp.writable(),
# timeout 120 s.
# Returns: "" on success, else why ("uv venv failed: ..." for any nonzero exit).
# Errors: ConfinementRefused and ProtectionUnavailable through untrusted.run.
def _setup(rp: RunPython, uv: Path) -> str:
    from harness.runtime import untrusted

    script = (f"PIP = {_PIP!r}\nPYTEST = {_PYTEST!r}\nPTH = {FALLBACK_PTH!r}\n"
              f"PIP_MODULE = {_PIP_MODULE!r}\nPIP_MAIN = {_PIP_MAIN!r}\n" + _SETUP)
    try:
        proc = untrusted.run([_base_python(), "-I", "-S", "-c", script, str(uv),
                              _base_python(), str(rp.venv), str(rp.cache), *_fallback_dirs()],
                             kind=untrusted.ENVIRONMENT, cwd=rp.place, writable=rp.writable(),
                             cwd_writable=False, timeout=120)
    except (OSError, subprocess.TimeoutExpired) as exc:
        return f"the environment could not be made: {exc}"
    if proc.returncode != 0:
        return "uv venv failed: " + (proc.stderr or proc.stdout or "").strip()[-300:]
    return ""


# The interpreter version from the first 20 lines of pyvenv.cfg ("version_info" or
# "version", at most 20 characters), or "" when it is missing or unreadable.
def _version(rp: RunPython) -> str:
    cfg = rp.venv / "pyvenv.cfg"
    with contextlib.suppress(OSError):
        for line in cfg.read_text().splitlines()[:20]:
            key, _, value = line.partition("=")
            if key.strip() in ("version_info", "version"):
                return value.strip()[:20]
    return ""


# The uv version config/toolchains.yaml declares (toolchains.declared), or "".
def _uv_version() -> str:
    from harness.runtime import toolchains

    return str((toolchains.declared().get("uv") or {}).get("version") or "")


# ------------------------------------------------------------------ environment


# base with the environment's variables added: VIRTUAL_ENV, UV_CACHE_DIR,
# UV_PYTHON_DOWNLOADS=never, UV_NO_PROGRESS, UV_LINK_MODE=copy, HASKAP_UV when uv is
# installed, PLAYWRIGHT_BROWSERS_PATH when the browsers folder exists; then the index
# settings applied (python_index.apply), which replace any index variables in base.
# Returns: A new dict.
def _uv_env(rp: RunPython, base: dict[str, str]) -> dict[str, str]:
    out = {**base, "VIRTUAL_ENV": str(rp.venv), "UV_CACHE_DIR": str(rp.cache),
           "UV_PYTHON_DOWNLOADS": "never", "UV_NO_PROGRESS": "1",
           # Copies, not links into the cache every environment of the tree
           # shares: a file changed in place in one environment is not
           # changed in another's (or in the cache) through a hard link.
           "UV_LINK_MODE": "copy"}
    uv = _uv()
    if uv is not None:
        # For `pip` and `python -m pip` (uv's pip), whatever PATH says.
        out["HASKAP_UV"] = str(uv)
    if rp.browsers.is_dir():
        # Not each call's own home: the agent that installs a browser and the
        # check that runs its tests see the same one.
        out["PLAYWRIGHT_BROWSERS_PATH"] = str(rp.browsers)
    # The indexes this instance names, for uv and pip alike, and no pip
    # configuration file (harness.runtime.python_index): never the host's.
    from harness.runtime import python_index

    return python_index.apply(out)


# What goes first on PATH: the environment's bin, then uv's folder when uv is installed.
def path_front(rp: RunPython) -> list[str]:
    out = [str(rp.bin)]
    uv = _uv()
    if uv is not None and str(uv.parent) not in out:
        out.append(str(uv.parent))
    return out


# An agent terminal's environment with the run's environment on it.
# Inputs: env already carries the terminal's PATH, or none (then this process's PATH,
#   else /usr/bin:/bin, is used).
# Returns: env unchanged when there is no current() environment; else a new dict with
#   path_front first on PATH (duplicates removed) and _uv_env's variables.
def terminal(env: dict[str, str]) -> dict[str, str]:
    rp = current()
    if rp is None:
        return env
    path = env.get("PATH") or os.environ.get("PATH", "/usr/bin:/bin")
    return _uv_env(rp, {**env, "PATH": os.pathsep.join(
        [*path_front(rp), *[p for p in path.split(os.pathsep) if p and p not in
                            path_front(rp)]])})


# A configured test command that uses the run's environment even when it names Haskap's
# absolute interpreter, which PATH alone cannot override. Only an initial sys.executable is
# replaced: another interpreter the person configured, and the rest of the shell command, stay
# exactly as written.
# Returns: command unchanged without a current() environment, when its first word is not
#   sys.executable, or when shell parsing fails.
def for_test_command(command: str) -> str:
    rp = current()
    if rp is None:
        return command
    try:
        words = shlex.split(command)
    except ValueError:
        return command
    if not words or words[0] != sys.executable:
        return command
    return command.replace(sys.executable, str(rp.python), 1)


# A check's environment (the target's suite, a re-run, a probe) with the run's
# environment on it.
# Returns: env unchanged when there is no current() environment; else a new dict with
#   path_front inserted first on PATH, or second when PATH already starts with
#   <cwd>/.venv/bin, and _uv_env's variables. Whether the check may write the
#   environment depends only on what its caller passes as writable.
def for_checks(env: dict[str, str], cwd: Path | str | None = None) -> dict[str, str]:
    rp = current()
    if rp is None:
        return env
    parts = [p for p in env.get("PATH", "").split(os.pathsep) if p]
    front = path_front(rp)
    parts = [p for p in parts if p not in front]
    at = 0
    if cwd is not None and parts and parts[0] == str(Path(cwd) / ".venv" / "bin"):
        at = 1
    return _uv_env(rp, {**env, "PATH": os.pathsep.join([*parts[:at], *front, *parts[at:]])})


# The kept scratch directory (HOME and TMPDIR) of the agent call with conversation key
# key, made if needed; a resume's call with the same key finds what it left there.
# Returns: given()/scratch/<first 32 characters of key>; None when the run has no folder,
#   key is not 8 to 64 lowercase hex characters, the directory cannot be made, or it
#   is a link.
def scratch_for(key: str) -> Path | None:
    rp = given()
    if rp is None or not re.fullmatch(r"[0-9a-f]{8,64}", key or ""):
        return None
    d = rp.place / "scratch" / key[:32]
    try:
        d.mkdir(parents=True, exist_ok=True, mode=0o700)
    except OSError:
        return None
    return d if d.is_dir() and not d.is_symlink() else None


# Stands in for a tempfile.TemporaryDirectory with a kept scratch directory: the same
# name attribute, and cleanup() removes nothing.
class _Kept:
    # Keeps path as name.
    def __init__(self, path: Path):
        self.name = str(path)

    # Does nothing: the kept directory stays for a resume.
    def cleanup(self) -> None:
        return None


# The scratch directory of an agent call (key: its conversation key's hex).
# Returns: A _Kept for scratch_for(key) when the run has a folder, else a fresh
#   tempfile.TemporaryDirectory (prefix haskap-tool-) the caller removes with cleanup().
def call_scratch(key: str):
    d = scratch_for(key)
    if d is None:
        import tempfile

        return tempfile.TemporaryDirectory(prefix="haskap-tool-")
    return _Kept(d)


# ------------------------------------------------------------------ what is in it

_seen: dict[str, dict[str, str]] = {}
_lock = threading.Lock()


# The environment's {name: version} from its *.dist-info folder names: a listing,
# nothing in it is read or run.
# Returns: Names lowercased with "_" as "-" (names failing _NAME skipped), versions at
#   most 40 characters; at most 2000 entries from the first 8000 folder entries; {}
#   without site-packages or on an OSError.
def packages(rp: RunPython) -> dict[str, str]:
    site = rp.site_packages()
    out: dict[str, str] = {}
    if site is None:
        return out
    try:
        names = sorted(os.listdir(site))[:_MAX_LISTED * 4]
    except OSError:
        return out
    for n in names:
        if not n.endswith(".dist-info"):
            continue
        name, _, version = n[: -len(".dist-info")].partition("-")
        if _NAME.match(name):
            out[name.lower().replace("_", "-")] = version[:40]
        if len(out) >= _MAX_LISTED:
            break
    return out


# Remembers rp's current package list, for note_changes. Side effects: Updates _seen.
def _snapshot(rp: RunPython) -> None:
    with _lock:
        _seen[str(rp.place)] = packages(rp)


# A file's bytes, at most cap, read without following a link.
# Returns: b"" when the file cannot be opened (including when it is a link).
def _small(path: Path, cap: int = 4_000_000) -> bytes:
    try:
        fd = os.open(path, os.O_RDONLY | os.O_NOFOLLOW)
    except OSError:
        return b""
    with os.fdopen(fd, "rb") as f:
        return f.read(cap)


# Which environment (default: current()) and which package set is in it now.
# Returns: {} without one; else {"env": label, "path": the venv folder, "python": its
#   version, "packages": the first 16 hex characters of a SHA-256 over the version,
#   every *.dist-info folder name with its RECORD's hash and every .pth file's name
#   and content hash, "count": the number of *.dist-info folders}.
# RECORD and .pth files are read without following links; nothing in it is run. Any
# install, reinstall or removal changes the digest; a file edited in place without an
# install does not.
def identity(rp: RunPython | None = None) -> dict:
    rp = rp if rp is not None else current()
    if rp is None:
        return {}
    site = rp.site_packages()
    h = hashlib.sha256((_version(rp) + "\0").encode())
    count = 0
    try:
        names = sorted(os.listdir(site))[:_MAX_LISTED * 4] if site is not None else []
    except OSError:
        names = []
    for n in names:
        if n.endswith(".dist-info"):
            count += 1
            h.update(b"D" + n.encode(errors="replace") + b"\0")
            h.update(hashlib.sha256(_small(site / n / "RECORD")).digest())
        elif n.endswith(".pth"):
            h.update(b"P" + n.encode(errors="replace") + b"\0")
            h.update(hashlib.sha256(_small(site / n, 200_000)).digest())
    return {"env": rp.label, "path": str(rp.venv), "python": _version(rp),
            "packages": h.hexdigest()[:16], "count": count}


# What was recorded as made on each environment (by its folder), with the
# package set it was made on: a check, a witness re-run, a launch. When the
# environment's package set is seen to have changed since, each is said once
# (``run_python_superseded``): from then on it is evidence of an earlier
# package set, not of the environment as it is.
_evidence: dict[str, list[dict]] = {}


# Remembers that the evidence described by what (check, ticket_id, round,
# candidate_id, ...) was made on the package set made_on (an identity), for superseded.
# Inputs: now, when given, is the environment's identity after the check: if it differs,
#   the change happened while the check ran and superseded is called at once.
# Side effects: Appends to _evidence; may record run_python_superseded on audit.
# Nothing is kept when made_on has no package digest.
def evidence_made(audit, made_on: dict, what: dict, *, now: dict | None = None,
                  by: str = "") -> None:
    if not made_on.get("packages"):
        return
    row = {**{k: v for k, v in what.items() if v not in (None, "")},
           "packages": made_on["packages"]}
    with _lock:
        _evidence.setdefault(str(made_on.get("path") or ""), []).append(row)
    if now is not None and now.get("packages") and now["packages"] != made_on["packages"]:
        superseded(audit, now, by=by or "while it ran")


# Records, once each, what was remembered for this environment (now's path) on a
# package set other than now's: evidence of an earlier package set.
# Returns: The rows reported (each marked said=True), or [] when audit is None, now has
#   no digest or nothing is stale.
# Side effects: Marks the rows as said; records one run_python_superseded event with at
#   most 200 of them (a recording error is ignored).
def superseded(audit, now: dict, *, by: str) -> list[dict]:
    if audit is None or not now.get("packages"):
        return []
    with _lock:
        rows = _evidence.get(str(now.get("path") or ""), [])
        stale = [r for r in rows if r["packages"] != now["packages"] and not r.get("said")]
        for r in stale:
            r["said"] = True
    if not stale:
        return []
    from harness.record import events

    _record(audit, events.RunPythonSuperseded(
        environment=now, by=by[:120],
        evidence=[{k: v for k, v in r.items() if k != "said"} for r in stale[:200]]))
    return stale


# Records the packages added, removed or changed in the current() environment since
# the last look, attributed to by (a call that just ended, or the harness before a
# check), and reports earlier evidence as superseded.
# Returns: The run_python_changed event as a dict; None when there is no environment,
#   audit is None, this is the first look, or nothing changed.
# Side effects: Calls superseded; updates the package snapshot; records the event (each
#   list at most 200 entries).
def note_changes(audit, *, by: str, stage: str | None = None) -> dict | None:
    rp = current()
    if rp is None or audit is None:
        return None
    from harness.record import events

    now = packages(rp)
    ident = identity(rp)
    superseded(audit, ident, by=by)
    with _lock:
        before = _seen.get(str(rp.place))
        _seen[str(rp.place)] = now
    if before is None or before == now:
        return None
    added = sorted(f"{n}=={v}" for n, v in now.items() if n not in before)
    removed = sorted(f"{n}=={v}" for n, v in before.items() if n not in now)
    changed = sorted(f"{n}=={before[n]}->{v}" for n, v in now.items()
                     if n in before and before[n] != v)
    ev = events.RunPythonChanged(by=by[:120], stage=stage or None, added=added[:200],
                                 removed=removed[:200], changed=changed[:200],
                                 environment=ident)
    _record(audit, ev)
    return ev.model_dump()


# ------------------------------------------------------------------ declared dependencies

_installed: dict[str, str] = {}


# What a tree declares, read as data (nothing in the tree is run): its requirements
# files (REQUIREMENT_FILES) and pyproject.toml's [project] dependencies with the test
# extras it has (test, tests, testing, dev). Files that are links are ignored.
# Returns: (manifests, uv arguments ("-r <file>", "--extra <name>"), the requested
#   package names sorted, at most 200). An unparsable pyproject.toml counts as having
#   none.
def declared(tree: Path) -> tuple[list[str], list[str], list[str]]:
    tree = Path(tree)
    manifests: list[str] = []
    args: list[str] = []
    names: list[str] = []
    for name in REQUIREMENT_FILES:
        p = tree / name
        if p.is_file() and not p.is_symlink():
            manifests.append(name)
            args += ["-r", name]
            names += _requirement_names(p)
    py = tree / "pyproject.toml"
    if py.is_file() and not py.is_symlink():
        import tomllib

        try:
            project = (tomllib.loads(py.read_text(errors="replace")[:500_000])
                       .get("project") or {})
        except (ValueError, OSError):
            project = {}
        deps = project.get("dependencies") if isinstance(project, dict) else None
        extras = project.get("optional-dependencies") if isinstance(project, dict) else None
        wanted = [e for e in _TEST_EXTRAS if isinstance(extras, dict) and e in extras]
        if (isinstance(deps, list) and deps) or wanted:
            manifests.append("pyproject.toml")
            args += ["-r", "pyproject.toml", *[a for e in wanted for a in ("--extra", e)]]
            for d in [*(deps or []), *[x for e in wanted for x in (extras.get(e) or [])]]:
                m = re.match(r"\s*([A-Za-z0-9][A-Za-z0-9._-]*)", str(d))
                if m:
                    names.append(m.group(1))
    return manifests, args, sorted(set(names))[:200]


# The package names a requirements file lists; comments, option lines (starting with
# "-") and unmatched lines are skipped. [] when it cannot be read.
def _requirement_names(p: Path) -> list[str]:
    out = []
    try:
        lines = p.read_text(errors="replace")[:200_000].splitlines()
    except OSError:
        return out
    for line in lines:
        line = line.split("#", 1)[0].strip()
        if not line or line.startswith("-"):
            continue
        m = re.match(r"([A-Za-z0-9][A-Za-z0-9._-]*)", line)
        if m:
            out.append(m.group(1))
    return out


# A SHA-256 hex digest over the manifests' names and contents (at most 2 MB each); an
# unreadable manifest contributes its name only.
def _digest(tree: Path, manifests: list[str]) -> str:
    h = hashlib.sha256()
    for name in manifests:
        h.update(name.encode() + b"\0")
        with contextlib.suppress(OSError):
            h.update((Path(tree) / name).read_bytes()[:2_000_000])
    return h.hexdigest()


# Returns the install-approval scope for the exact effective agent slot, or None.
def approval_for(config, agent: str, run_dir) -> dict | None:
    from harness.catalog import agent_settings
    from harness.workflow import composed

    rows = getattr(config, "effective_agent_settings", {}) or {}
    slot = agent if agent in rows else composed.slot_id(agent)
    if str((rows.get(slot) or {}).get("interrupts") or "") != agent_settings.APPROVE_ALL:
        return None
    return {"run_dir": str(run_dir), "agent": slot}


# Installs what tree declares into the current() environment, or its Python lockfile's
# exact pins (dep_set.lock_pins) instead when it has one, unless the same declarations
# were installed successfully in this process already.
# Inputs: tree_kind and candidate_id label the record; approval is the effective agent's optional
#   Approve everything scope, which durably pauses before the install (approval_for).
# Returns: None when there is no environment or nothing is declared; {"outcome":
#   "unchanged"} when already installed; otherwise {"outcome": "installed" or
#   "failed", "detail": the error, the last 600 characters of output, or ""}.
# Errors: ConfinementRefused, ProtectionUnavailable and ValueError through untrusted.run
#   propagate; a timeout or OSError becomes a "failed" outcome.
# Side effects: Runs uv pip install confined (kind INSTALLS: registries through the proxy;
#   writable the environment, its cache and the browsers folder plus a scratch
#   directory; the tree read-only), with the index settings as arguments; records
#   run_python_install and then note_changes. A failure does not stop the run.
# uv runs the environment's interpreter, which agents can change, so the install is
# treated as untrusted code.
def install_declared(tree: Path, audit=None, *, tree_kind: str, candidate_id: str = "",
                     approval: dict | None = None) -> dict | None:
    rp = current()
    if rp is None:
        return None
    from harness.record import events
    from harness.runtime import untrusted

    tree = Path(tree)
    manifests, args, names = declared(tree)
    # A Python lockfile's exact pins, installed instead of resolving the
    # manifests again: the same tree gives the same package set
    # (harness.runtime.dep_set).
    from harness.runtime import dep_set

    lock, pins = dep_set.lock_pins(tree)
    if lock:
        manifests = [*manifests, lock]
    if not manifests:
        return None
    digest = _digest(tree, manifests)
    if pins:
        # As arguments, never a file Haskap writes where agents can plant links.
        args = list(pins)
        names = sorted({*names, *(x.split("==", 1)[0] for x in pins)})[:200]
    with _lock:
        if _installed.get(str(rp.place)) == digest:
            return {"outcome": "unchanged"}
    if approval:
        from harness.record import interruptions

        key = digest + ":" + ",".join(manifests)
        interruptions.require_approval(
            Path(approval["run_dir"]), kind="install", key=key,
            agent=str(approval.get("agent") or "agent"),
            question="Approve installing this declared package set: " + ", ".join(names) + "?",
            details={"manifests": manifests, "packages": names, "sha256": digest,
                     "tree": tree_kind, "candidate_id": candidate_id})
    uv = _uv()
    if uv is None:
        out = {"outcome": "failed", "detail": "uv is not installed"}
    else:
        try:
            # The index, cache and network settings as arguments, not only
            # through the environment: an install of Haskap's never reaches
            # another index than the run's.
            from harness.runtime import python_index

            proc = untrusted.run(
                [str(uv), "pip", "install", "--python", str(rp.python), "--cache-dir",
                 str(rp.cache), "--no-python-downloads", "--link-mode", "copy",
                 *python_index.uv_args(), *args],
                kind=untrusted.INSTALLS, cwd=tree, writable=rp.writable(), cwd_writable=False,
                timeout=INSTALL_SECONDS)
            ok = proc.returncode == 0
            text = (proc.stderr or "") + (proc.stdout or "")
            out = {"outcome": "installed" if ok else "failed",
                   "detail": "" if ok else text.strip()[-600:]}
        except subprocess.TimeoutExpired:
            out = {"outcome": "failed",
                   "detail": f"the install did not finish within {INSTALL_SECONDS}s"}
        except OSError as exc:
            out = {"outcome": "failed", "detail": str(exc)[:300]}
    if out["outcome"] == "installed":
        with _lock:
            _installed[str(rp.place)] = digest
    _record(audit, events.RunPythonInstall(
        tree=tree_kind, candidate_id=candidate_id, manifests=manifests, requested=names,
        outcome=out["outcome"], detail=out.get("detail", ""), environment=identity(rp)))
    note_changes(audit, by="harness: declared dependencies")
    return out


# Records event on audit when there is one; a recording error is ignored.
def _record(audit, event) -> None:
    if audit is None:
        return
    with contextlib.suppress(Exception):
        audit.record(event)
