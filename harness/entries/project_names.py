# harness/entries/project_names.py
# Purpose: The name a project has in what Haskap keeps for its catalog entries between runs (the
#   sessions of the coding agents: adapters/_shared/own_sessions.py). It is made from where the
#   person's own project folder really is, as Haskap itself recorded it when the run started
#   (host/run.json), and never from the working copy or its git: everything in there is a run's
#   to write, so a name read from it would let a run pass as another project. Two folders are two
#   projects, also when one is a clone of the other.
#   Earlier versions named a project by its repository's first commit, and one without a
#   repository by each run's own working copy. Which project folder had which of those names is
#   found once, for the folders its runs had worked on by then, and noted beside the entries' homes, where no
#   jail writes (``before``): what was kept under them is found under the project's name, and a
#   folder that comes later is given none of it.
# Used by: harness.host.cli (a run's project), harness.entries.run (what its adapter is told),
#   adapters/_shared/own_sessions.py, tests/entries/test_project_names.py.

from __future__ import annotations

import hashlib
import json
import os
import re
from pathlib import Path

from harness.runtime import file_lock

# The name of the runs that work on no project folder: what they keep is one place, as a folder is.
NONE = "no-project"
# Haskap's note of the names projects had before ({"names": {name: [earlier names]}, "unread": {name:
#   the folder whose repository could not be read then}}), and the lock it is made under.
NOTE, LOCK = "earlier-names.json", "earlier-names.lock"
# How long git may take to say a repository's first commit.
SECONDS = 30


# Returns: The name of the project in ``folder`` ("" or None: no project): its folder's name and a
#   digest of where it really is; letters, digits, "-" and "_", at most 51.
def of(folder: str | Path | None) -> str:
    if not folder:
        return NONE
    real = os.path.realpath(folder)
    slug = re.sub(r"[^A-Za-z0-9_]+", "-", os.path.basename(real)).strip("-")[:30] or "project"
    return f"{slug}-{hashlib.sha256(real.encode('utf-8', 'surrogateescape')).hexdigest()[:20]}"


def _homes() -> Path:
    from harness import paths
    from harness.entries import homes

    return paths.data_dir() / homes.FOLDER


# Returns: The names project ``name`` had in earlier versions, the ones used last at the end. The first call
#   finds and notes them for every project folder those versions had a run on.
def before(name: str) -> tuple[str, ...]:
    where = _homes()
    file_lock.mkdir_private(where, parents=True, exist_ok=True)
    note = where / NOTE
    doc = _read(note)
    if doc is None or name in doc["unread"]:
        with open(where / LOCK, "a+b") as held:
            file_lock.flock(held.fileno(), file_lock.LOCK_EX)
            doc = _read(note)
            if doc is None:
                doc = _found(where)
                _write(note, doc)
            elif name in doc["unread"]:
                # (Its repository could not be read then: once more, before anything of this run starts.)
                first = _first_commit(Path(doc["unread"][name]))
                if first is not None:
                    del doc["unread"][name]
                    if first:
                        doc["names"].setdefault(name, []).append(f"git-{first}")
                    _write(note, doc)
    return tuple(doc["names"].get(name, ()))


def _write(note: Path, doc: dict) -> None:
    from harness.host import run_files

    run_files.write_json(note, doc)


def _read(note: Path) -> dict | None:
    try:
        doc = json.loads(note.read_text(encoding="utf-8"))
        return {"names": {str(k): [str(x) for x in v] for k, v in doc["names"].items()},
                "unread": {str(k): str(v) for k, v in doc["unread"].items()}}
    except (OSError, ValueError, KeyError, TypeError, AttributeError):
        return None


# Returns: What NOTE holds, found now. Nothing is looked for when no entry has kept anything yet.
def _found(where: Path) -> dict:
    names: dict[str, list[str]] = {}
    unread: dict[str, str] = {}
    if not any(p.is_dir() and any(p.iterdir()) for p in where.iterdir()):
        return {"names": names, "unread": unread}
    folders: dict[str, str] = {}
    for _started, repo, copies in sorted(_runs(), key=lambda r: r[0]):
        name = of(repo)
        folders.setdefault(name, repo)
        # (A working copy that was no repository was itself the name: its path.)
        names.setdefault(name, []).extend(of(c) for c in copies)
    for name, folder in folders.items():
        if folder:
            first = _first_commit(Path(folder))
            if first is None:
                unread[name] = folder
            elif first:
                names.setdefault(name, []).append(f"git-{first}")
    return {"names": {k: list(dict.fromkeys(v)) for k, v in names.items() if v}, "unread": unread}


# Returns: Every host run an earlier version started (its record names no "project"): when it started, the project folder it was started on ("" for
#   none) and the working copies of its steps, by Haskap's own record of it.
def _runs() -> list[tuple[str, str, list[str]]]:
    from harness.host import cli, run_files

    out = []
    root = cli.runs_root()
    for record in root.glob(f"*/{run_files.HOST_DIR}/{cli.RUN_FILE}") if root.is_dir() else ():
        doc = run_files.read_json(record)
        if isinstance(doc, dict) and "project" not in doc:
            nodes = record.parent / "nodes"
            out.append((str(doc.get("started") or ""), str(doc.get("repo") or ""),
                        [str(record.parent / "workspace"),
                         *(str(n / "workspace") for n in (nodes.iterdir() if nodes.is_dir() else ()))]))
    return out


# Returns: The first commit of the person's project in ``folder`` as earlier versions named it by, ""
#   when it has none, None when it could not be read now (a folder that is not there, git too slow).
def _first_commit(folder: Path) -> str | None:
    import subprocess

    from harness.runtime import host_git

    if not folder.is_dir():
        return None
    if not (folder / ".git").exists():
        return ""
    try:
        got = host_git.run_confined(folder, "-c", "safe.directory=*", "rev-list", "--max-parents=0",
                                    "HEAD", timeout=SECONDS)
    except (OSError, RuntimeError, subprocess.TimeoutExpired):
        return None
    found = (got.stdout.split() or [""])[-1] if got.returncode == 0 else ""
    return found[:40]
