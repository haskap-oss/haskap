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
#   harness.entries.pack_kept (worked_on), harness.entries.setup (of_run, and whose a kept thing is),
#   adapters/hermes_agent_adapter/kept.py (the same),
#   adapters/_shared/own_sessions.py, tests/entries/test_project_names.py.

from __future__ import annotations

import hashlib
import json
import os
import re
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path

from harness.runtime import file_lock

# The name of the runs that work on no project folder: what they keep is one place, as a folder is.
NONE = "no-project"
# Haskap's note of the names projects had before ({"names": {name: [earlier names]}, "unread": {name:
#   the folder whose repository could not be read then}, "form": FORM}), and the lock it is made under.
NOTE, LOCK = "earlier-names.json", "earlier-names.lock"
# The names of a project's runs and of their working copies are noted since form 3, for every run there was
# then: a session kept with every project's together is the project's by the folder it names.
FORM = 3
# What a run's record (host/run.json) says since every adapter keeps what it keeps under the project's name ("project_form":
# FORM). Versions before that wrote "project" there too for a while, and still kept under the repository's first commit.
RECORDED = "project_form"
# How long git may take to say a repository's first commit, and how many repositories are asked at once.
SECONDS, AT_ONCE = 30, 4


# The name of the project a run that works on nothing is given the kept things of (a scheduled job that project's run
#   set: harness.entries.schedules). Only Haskap's own code makes one: what a page sends is plain text.
class KeptFor(str):
    __slots__ = ()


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
                doc = _found(where, _earlier(note))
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


# Returns: {project: the names it had in earlier versions}, as they are noted; nothing is looked for.
def noted() -> dict[str, list[str]]:
    return (_read(_homes() / NOTE) or {"names": {}})["names"]


# Returns: The project in ``words``, a part of a path of what is kept, as an agent spells it ("" for none).
def spelled_in(words: str) -> str:
    return words if words == NONE or re.fullmatch(r".{1,30}-[0-9a-f]{20}", words) else ""


# Returns: The project of the name ``name`` as a person knows it: its folder's name.
def shown(name: str) -> str:
    return "runs without a project" if name == NONE else name.rpartition("-")[0] or name


# Returns: Whether what earlier versions kept of every project together can only be project ``name``'s: by
#   Haskap's own record every run they had was on it (one that cannot be read says no), and ``kept``, the
#   names of projects found there, are its own and no other's. False when they had no run, or that cannot
#   be told.
def alone(name: str, kept: set[str]) -> bool:
    before(name)
    doc = _read(_homes() / NOTE)
    if doc is None or set(doc["unread"]) - {name} or _worked_on() != {name}:
        return False
    had = {k: {k, *v} for k, v in doc["names"].items()}
    return kept <= had.pop(name, {name}) and not any(kept & v for v in had.values())


def _write(note: Path, doc: dict) -> None:
    from harness.host import run_files

    run_files.write_json(note, doc)


def _read(note: Path) -> dict | None:
    try:
        doc = json.loads(note.read_text(encoding="utf-8"))
        if doc.get("form") != FORM:
            return None
        return {"form": FORM, "names": {str(k): [str(x) for x in v] for k, v in doc["names"].items()},
                "unread": {str(k): str(v) for k, v in doc["unread"].items()}}
    except (OSError, ValueError, KeyError, TypeError, AttributeError):
        return None


# Returns: The note of an earlier form in ``note``, None for none. (What it says of a project's repository is
#   kept: one it has a commit of is not asked again, as a run's changes may have come to it since.)
def _earlier(note: Path) -> dict | None:
    try:
        doc = json.loads(note.read_text(encoding="utf-8"))
        return {"names": dict(doc["names"]), "unread": dict(doc["unread"])}
    except (OSError, ValueError, KeyError, TypeError, AttributeError):
        return None


# Returns: What NOTE holds, found now (with what an earlier note ``known`` says of the repositories).
#   Nothing is looked for when no entry has kept anything yet.
def _found(where: Path, known: dict | None = None) -> dict:
    names: dict[str, list[str]] = {}
    unread: dict[str, str] = dict(known["unread"]) if known else {}
    if not any(p.is_dir() and any(p.iterdir()) for p in where.iterdir()):
        return {"form": FORM, "names": names, "unread": unread}
    folders: dict[str, str] = {}
    asked = {name for name, had in (known["names"] if known else {}).items() if any(n.startswith("git-") for n in had)}
    for _started, repo, copies, old in sorted(_runs(), key=lambda r: r[0]):
        name = of(repo)
        if old and repo and name not in asked and name not in unread:
            folders.setdefault(name, repo)
        # (A working copy that was no repository was itself the name: its path.)
        names.setdefault(name, []).extend(of(c) for c in copies)
    # (All of them now, and a few at once: this is the one time they are asked.)
    with ThreadPoolExecutor(AT_ONCE) as pool:
        firsts = list(pool.map(lambda folder: _first_commit(Path(folder)), folders.values()))
    for (name, folder), first in zip(folders.items(), firsts, strict=True):
        if first is None:
            unread[name] = folder
        elif first:
            names.setdefault(name, []).append(f"git-{first}")
    for name, had in (known["names"] if known else {}).items():
        names[name] = [*names.get(name, ()), *had]
    # Clones of one repository were one project by those names: each has what was kept of the others too,
    # its own over it.
    shared: dict[str, list[str]] = {}
    for had in names.values():
        for n in had:
            if n.startswith("git-"):
                shared.setdefault(n, []).extend(x for x in had if not x.startswith("git-"))
    names = {k: [*(x for n in had if n.startswith("git-") for x in shared[n] if x not in had), *had]
             for k, had in names.items()}
    return {"form": FORM, "names": {k: list(dict.fromkeys(v)) for k, v in names.items() if v},
            "unread": unread}


# Returns: Whether a version that kept something under earlier names started the run whose record is ``doc``.
def _of_before(doc: dict) -> bool:
    return not isinstance(doc.get(RECORDED), int)


# Returns: The names of the projects earlier versions had a run on; with None in it when a run's record cannot
#   be read. (Deleting a conversation keeps its runs' folders and records.)
def _worked_on() -> set[str | None]:
    from harness.host import cli, run_files

    out: set[str | None] = set()
    root = cli.runs_root()
    for record in root.glob(f"*/{run_files.HOST_DIR}/{cli.RUN_FILE}") if root.is_dir() else ():
        doc = run_files.read_json(record)
        if not isinstance(doc, dict):
            out.add(None)
        elif _of_before(doc):
            out.add(of(str(doc.get("repo") or "")))
    return out


# Returns: Every host run there is: when it started, the project folder it was started on ("" for none), its
#   folder and the working copies of its steps and members in it, by Haskap's own record of it, and whether
#   an earlier version started it (_of_before).
def _runs() -> list[tuple[str, str, list[str], bool]]:
    from harness.host import cli, go_back, run_files

    out = []
    root = cli.runs_root()
    for record in root.glob(f"*/{run_files.HOST_DIR}/{cli.RUN_FILE}") if root.is_dir() else ():
        doc = run_files.read_json(record)
        if isinstance(doc, dict):
            nodes = record.parent / "nodes"
            out.append((str(doc.get("started") or ""), str(doc.get("repo") or ""),
                        [str(record.parent), str(record.parent / "workspace"),
                         *(str(n / "workspace") for n in (nodes.iterdir() if nodes.is_dir() else ())),
                         *map(str, go_back.beside(record.parent, "workspace"))],
                        _of_before(doc)))
    return out


# Returns: The names of the projects that runs with entry ``entry_id`` were on, by Haskap's own records of its runs (the
#   workflow of each and its audit log, which no jail writes), NONE for no project; empty when no record names it,
#   with None in it when a run's record cannot be read. ``began``: only of the runs that say they started the entry, which
#   one that is still being made ready does not.
def worked_on(entry_id: str, began: bool = False) -> set[str | None]:
    from harness.host import cli, run_files

    out: set[str | None] = set()
    said, root = [json.dumps(entry_id).encode(), *([b'"adapter_started"'] if began else ())], cli.runs_root()
    for record in root.glob(f"*/{run_files.HOST_DIR}/{cli.RUN_FILE}") if root.is_dir() else ():
        doc = run_files.read_json(record)
        name = str(doc.get("project") or "") or of(doc.get("repo")) if isinstance(doc, dict) else None
        if name not in out and any(
                _has(p, said) for p in (record.parents[1] / "audit.jsonl",
                                        *(() if began else (record.parent / "workflow.json",)))):
            out.add(name)
    return out


# Returns: The name of the project run ``run_id`` with entry ``entry_id`` was on, by Haskap's own record of it: NONE for no
#   project, and for a run there is no record of or that was none of the entry's.
def of_run(run_id: str, entry_id: str) -> str:
    from harness.host import cli, run_files

    if not run_id or run_id != Path(run_id).name:
        return NONE
    host = Path(cli.runs_root()) / run_id / run_files.HOST_DIR
    doc, flow = run_files.read_json(host / cli.RUN_FILE), run_files.read_json(host / "workflow.json")
    nodes = flow.get("nodes") if isinstance(flow, dict) else None
    if not isinstance(doc, dict) or not any(isinstance(n, dict) and n.get("entry") == entry_id for n in nodes or ()):
        return NONE
    return str(doc.get("project") or "") or of(doc.get("repo"))


# Returns: Whether a line of file ``path`` has all of ``said`` in it; one that cannot be read may have.
def _has(path: Path, said: list[bytes]) -> bool:
    try:
        with open(path, "rb") as f:
            return any(all(x in line for x in said) for line in f)
    except FileNotFoundError:
        return False
    except OSError:
        return True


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
