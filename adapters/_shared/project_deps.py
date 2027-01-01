# adapters/_shared/project_deps.py
# Purpose: The person's project's own Python dependencies, for an entry that imports or runs
#   the project's code (a test generator, a mutation tester, a crew project): what the project
#   declares (its requirements files, its pyproject.toml's dependencies and test extras, read
#   as data by harness.runtime.run_python.declared; its lockfile's exact pins instead when it
#   has one, harness.runtime.dep_set.lock_pins) installed for the entry's own Python into a
#   folder of the entry's home (harness.entries.homes), one per project and set of declarations,
#   so a later run on it with the same declarations reuses it; and the settings that make the
#   entry's Python (and every Python it starts) find them after its own packages.
# Used by: adapters/pynguin_adapter/runner.py, adapters/mutmut_adapter/runner.py,
#   adapters/crewai_adapter/runner.py, tests/entries/test_project_deps.py.
#
# The install: the pinned uv (`uv pip install --target`, for the entry's interpreter),
# confined as untrusted code (harness.runtime.untrusted, kind INSTALLS: Landlock and seccomp,
# the package registries only, through Haskap's allow-listing proxy; writable only the target,
# its cache and a scratch folder; the project read-only), its index the one named to Haskap
# (python_index). A package's build runs inside that confinement too, and can write what the
# install can: so the cache is its project's alone, as no project is given what another's build
# left. Nothing the project declares runs outside it. A failed install does not stop the run: the
# entry runs without them, and its outcome says why.

from __future__ import annotations

import hashlib
import os
import subprocess
from dataclasses import dataclass
from pathlib import Path

from adapters._shared.injail import plain_file
from harness.runtime import file_lock

INJAIL = Path(__file__).resolve().parent / "injail" / "project_site"
ENV = "HASKAP_PROJECT_DEPS"
FOLDER = "project-deps"
# In there: a folder for each project with its sets and their installs' cache. (What an earlier version had there was
#   every project's, and is not used.)
PROJECTS, CACHE = "projects", "cache"
# The sets kept in an entry's home (the newest first); older ones are removed.
KEEP = 3
INSTALL_SECONDS = 900
DONE = ".haskap-installed"


# The project's dependencies for one run: the folder they are in (None when the project
# declares none, or they could not be installed), what was installed, and a line for the
# person.
@dataclass(frozen=True)
class Deps:
    folder: Path | None
    packages: tuple[str, ...] = ()
    note: str = ""


# Returns: (uv's arguments for what ``project`` declares, the manifests read, the package
#   names) : its lockfile's exact pins when it has one, else its requirements files and
#   pyproject.toml (with its test extras). ([], [], []) when it declares nothing.
def declared(project: Path) -> tuple[list[str], list[str], list[str]]:
    from harness.runtime import dep_set, run_python

    manifests, args, names = run_python.declared(project)
    lock, pins = dep_set.lock_pins(project)
    if lock:
        manifests = [*manifests, lock]
    if pins:
        args = list(pins)
        names = sorted({*names, *(p.split("==", 1)[0] for p in pins)})
    return args, manifests, names


def _digest(project: Path, manifests: list[str], python: Path) -> str:
    h = hashlib.sha256(str(python).encode() + b"\0")
    for name in manifests:
        h.update(name.encode() + b"\0")
        try:
            h.update(plain_file.read_bytes(project / name, project, 2_000_000))
        except OSError:
            pass
    return h.hexdigest()


# Installs what ``project`` declares for ``python`` (the entry's own interpreter) into the
# entry's home, unless the same declarations are installed there already.
# Returns: Deps (folder None when nothing is declared or the install failed; its note says
#   which).
# Side effects: Runs uv confined (see the header); removes sets beyond KEEP.
def install(ctx, python: Path, project: Path) -> Deps:
    from harness.entries import homes, project_names
    from harness.runtime import anchored, python_index, run_python, untrusted

    project = Path(project)
    args, manifests, names = declared(project)
    if not args:
        return Deps(None, note="")
    root = homes.home(ctx.entry.id) / FOLDER
    whose = getattr(ctx, "project", "") or project_names.of(getattr(ctx, "workspace", "") or project)
    ours = anchored.folder(root, f"{PROJECTS}/{whose}")
    folder = ours / _digest(project, manifests, Path(python))[:16]
    if (folder / DONE).is_file():
        return Deps(folder, tuple(names), f"its project's dependencies ({len(names)}), "
                                          "installed before, are used")
    uv = run_python._uv()
    if uv is None:
        return Deps(None, tuple(names), "its project's dependencies were not installed: uv "
                                        "is not installed")
    file_lock.rmtree(folder, ignore_errors=True)
    target, cache = folder / "site", ours / CACHE
    target.mkdir(parents=True, exist_ok=True)
    cache.mkdir(parents=True, exist_ok=True)
    try:
        proc = untrusted.run(
            [str(uv), "pip", "install", "--python", str(python), "--target", str(target),
             # No uv.toml (/etc/uv, the person's, the project's [tool.uv]): one can hold
             # an index password, and the project's is the agent's to write.
             "--no-config",
             "--cache-dir", str(cache), "--no-python-downloads", "--link-mode", "copy",
             *python_index.uv_args(), *args],
            kind=untrusted.INSTALLS, cwd=project, writable=[folder, cache],
            cwd_writable=False, timeout=INSTALL_SECONDS)
        ok, text = proc.returncode == 0, (proc.stderr or "") + (proc.stdout or "")
    except subprocess.TimeoutExpired:
        ok, text = False, f"the install did not finish within {INSTALL_SECONDS} s"
    except (OSError, ValueError) as exc:
        ok, text = False, str(exc)
    if not ok:
        file_lock.rmtree(folder, ignore_errors=True)
        return Deps(None, tuple(names), "its project's dependencies were not installed: "
                                        + text.strip()[-400:])
    # (What it installed could write there: a link left in its place is not followed.)
    anchored.put_bytes(folder, DONE, (",".join(manifests) + "\n").encode())
    _prune(root, keep=folder)
    return Deps(folder, tuple(names), f"its project's dependencies ({len(names)}: "
                                      + ", ".join(names[:12]) + (", ..." if len(names) > 12
                                                                  else "") + ") were installed")


# Removes the sets beyond KEEP, the folder of a project that has none, and what an earlier version left.
def _prune(root: Path, keep: Path) -> None:
    def folders(at: Path) -> list[Path]:
        return [p for p in at.iterdir() if p.is_dir() and not p.is_symlink()]

    sets = sorted((s for p in folders(root / PROJECTS) for s in folders(p) if s.name != CACHE),
                  key=lambda p: p.stat().st_mtime, reverse=True)
    for old in [p for p in sets if p != keep][KEEP - 1:]:
        file_lock.rmtree(old, ignore_errors=True)
    for old in [*(p for p in folders(root / PROJECTS) if all(s.name == CACHE for s in folders(p))),
                *(p for p in folders(root) if p.name != PROJECTS)]:
        file_lock.rmtree(old, ignore_errors=True)


# Returns: The environment that makes the entry's Python, and every Python it starts, find the
#   installed dependencies after its own packages (its sitecustomize appends them to sys.path),
#   with ``pythonpath`` (its own PYTHONPATH, joined with os.pathsep) kept. {} without them.
def env(deps: Deps, pythonpath: str = "") -> dict[str, str]:
    if deps.folder is None:
        return {}
    return {ENV: str(deps.folder / "site"),
            "PYTHONPATH": os.pathsep.join(x for x in (pythonpath, str(INJAIL)) if x)}


# Returns: The folders the entry's jail reads for them (the installed set and the
#   sitecustomize), () without them.
def ro(deps: Deps) -> tuple[Path, ...]:
    return (deps.folder, INJAIL) if deps.folder is not None else ()
