# harness/runtime/run_python.py
# Purpose: The run's own Python environments (one per run tree and per candidate): made, put on PATH, installed into, identified.
# Used by: adapters._shared.project_deps, harness.checks.remeasure, harness.runtime.dep_set,
#   harness.runtime.sandbox, harness.runtime.testing, harness.runtime.untrusted.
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

import contextvars
import os
import re
import shlex
import sys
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


# ------------------------------------------------------------------ each candidate's own

_making: dict[str, threading.Lock] = {}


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


# ------------------------------------------------------------------ what is in it

_seen: dict[str, dict[str, str]] = {}
_lock = threading.Lock()


# What was recorded as made on each environment (by its folder), with the
# package set it was made on: a check, a witness re-run, a launch. When the
# environment's package set is seen to have changed since, each is said once
# (``run_python_superseded``): from then on it is evidence of an earlier
# package set, not of the environment as it is.
_evidence: dict[str, list[dict]] = {}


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


