# harness/entries/pack_kept.py
# Purpose: What a skill pack's scripts keep for a later run (manifest pack.keeps), apart for each project where an
#   adapter says so (its kept_by_project.py: BY_PROJECT, those folders): what a run on one project writes there, no run
#   on another reads. Each project has a folder of its own in the home Haskap keeps for the pack (FOLDER/<the
#   project's name>), and only it is given to the project's runs. The first time, the adapter copies to it what was
#   kept while every project's was together (``first``), which stays where it is, given to no run any more. Before each
#   run the adapter looks at it (``before``), with nothing of the run started yet, and once it ended (``after``).
#   A custom entry goes by the same rules for the same folders, as it may be made of that pack's scripts; with an
#   account of the person's among its own, every other folder it keeps is apart for each project too, but for those its
#   manifest says are every project's (sandbox.shared_home).
# Used by: harness.entries.run (before, after), harness.machines.vm_guest (before), harness.entries.broker (folder,
#   apart), harness.entries.project_homes (the rest of a custom entry's home),
#   adapters/claude_seo_adapter/kept_by_project.py, tests/entries/test_claude_seo_kept.py.

from __future__ import annotations

import contextlib
import importlib
import json
import os
import re
import stat
import threading
import time
from functools import lru_cache
from pathlib import Path, PurePosixPath
from types import SimpleNamespace

from harness.entries import homes, project_names, registry
from harness.runtime import anchored, file_lock

# The folder of the home with one folder a project; the start of the name of one still being made (no project's name
# starts with a dash); and the lock they are made and looked at under. (As adapters/_shared/own_sessions.py has them.)
FOLDER, MAKING, LOCK = "by-project", "-making-", "projects.lock"
# Haskap's own note in a project's folder, beside what its runs are given: what was copied to it of the folders no
# adapter has rules for.
NOTE = "haskap-kept.json"
NAME = re.compile(r"[A-Za-z0-9_][A-Za-z0-9_-]{0,63}")
# How much is copied the first time: files, folders within folders, the bytes of one file and of all.
FILES, DEEP, ONE, ALL = 5000, 16, 64 << 20, 256 << 20


# Returns: The rules of the adapters under ``root`` that keep a folder by project.
@lru_cache(maxsize=4)
def _all_rules(root: Path) -> tuple:
    return tuple(importlib.import_module(f"adapters.{p.parent.name}.kept_by_project")
                 for p in sorted((root / "adapters").glob("*/kept_by_project.py")))


# Returns: (the rules that hold for what pack ``entry`` keeps, those of its folders each project has its own of).
def _of(entry) -> tuple[list, tuple[str, ...]]:
    def parts(rel: str) -> tuple[str, ...]:
        return tuple(x.casefold() for x in PurePosixPath(rel).parts)

    m = entry.manifest
    keeps = tuple(getattr(m.pack, "keeps", ()) or ()) if m.pack is not None else ()
    rules, places = [], []
    for one in _all_rules(registry.root()) if keeps else ():
        tops = [parts(x) for x in one.BY_PROJECT]
        if mine := [k for k in keeps if any(parts(k)[:len(t)] == t for t in tops)]:
            rules.append(one)
            places += mine
    every = bool(getattr(entry, "custom", False) and getattr(m, "accounts", ()))
    shared = [parts(x) for x in getattr(m.sandbox, "shared_home", ())] if every else ()
    return rules, tuple(k for k in keeps if k in places
                        or every and not any(parts(k)[:len(t)] == t for t in shared))


# Returns: The folders pack ``entry`` keeps (manifest pack.keeps) that each project has its own of.
def apart(entry) -> tuple[str, ...]:
    return _of(entry)[1]


# Returns: The folder of the pack's home that holds what is project ``project``'s alone ("" for the runs on no
#   project), made; the first time with what its adapter copies to it. A copy that was cut off is begun again.
# Errors: ValueError for what is no project's name; OSError.
def folder(entry, project: str) -> Path:
    home, name = homes.home(entry.id), project or project_names.NONE
    if not NAME.fullmatch(name):
        raise ValueError(f"{name!r} is not a project's name")
    mine = home / FOLDER / name
    if mine.is_dir() and not mine.is_symlink():
        return mine
    home.mkdir(mode=0o700, parents=True, exist_ok=True)
    with alone(home):
        if not mine.is_dir() or mine.is_symlink():
            anchored.folder(home, FOLDER, mode=0o700)
            for old in (f"{FOLDER}/{name}", f"{FOLDER}/{MAKING}{name}"):
                anchored.remove(home, old)
            making = anchored.folder(home, f"{FOLDER}/{MAKING}{name}", mode=0o700)
            rules, places = _of(entry)
            for one in rules:
                one.first(home, making)
            theirs = {p for one in rules for p in one.BY_PROJECT}
            got = [copied(home, k, making, k) for k in places
                   if not any(PurePosixPath(k).is_relative_to(t) for t in theirs)]
            noted(making, [x for left, _n in got for x in left], sum(n for _x, n in got))
            file_lock.replace(making, mine)
    return mine


# Looks at what the next run on ``project`` is given, before anything of it starts. ``run_dir``: the run's folder,
#   where the person can be asked on its page (None for a run without one).
# Returns: What the person is told of it once the run ended, a sentence each.
# Errors: as ``folder``'s.
def before(entry, project: str, run_dir: Path | None) -> list[str]:
    if not apart(entry):
        return []
    mine, given, said = folder(entry, project), _given(entry), []
    with alone(homes.home(entry.id)):
        for one in _of(entry)[0]:
            said += one.before(mine, run_dir, entry, given)
        said += told(entry, mine)
    return said


# Looks at what ``project`` keeps once a run on it, the one in ``run_dir``, ended. Returns: as before.
def after(entry, project: str, run_dir: Path | None) -> list[str]:
    rules, _places = _of(entry)
    if not rules:
        return []
    mine = folder(entry, project)
    with alone(homes.home(entry.id)):
        return [x for one in rules for x in one.after(mine, run_dir, entry)]


# Notes in folder ``mine`` what its first copy left out (``left``) and how much it copied.
def noted(mine: Path, left: list[str], copied: int) -> None:
    anchored.put_bytes(mine, NOTE, json.dumps({"left": len(left), "copied": copied}).encode(), mode=0o600)


# Returns: What the person is told, once, of the first copy to project folder ``mine`` of pack or entry ``entry``: that
#   runs on any project may have written what was copied, and how much was left out.
def told(entry, mine: Path) -> list[str]:
    try:
        note = json.loads(anchored.read_bytes(mine, NOTE) or b"{}")
        had, left = int(note.get("copied") or 0), int(note.get("left") or 0)
    except (OSError, ValueError, AttributeError, TypeError):
        return []
    if had or left:
        anchored.put_bytes(mine, NOTE, b"{}", mode=0o600)
    name, where = entry.manifest.name, homes.home(entry.id)
    out = []
    if had:
        out.append(f"Each project now has its own of what {name} keeps. What it had kept for every project until now was "
                   f"copied to this one, and a run on any project may have written it. If {name} ever worked on a "
                   f"project you do not trust, look at it in {where} before you go on.")
    if left:
        out.append(f"Of what {name} had kept for every project, {left} files or folders were not copied to this project "
                   f"(a link, or too large). They are still in {where}.")
    return out


# Returns: {variable: value} of the person's accounts that a run of pack ``entry`` is given.
def _given(entry) -> dict[str, str]:
    from harness.entries import accounts

    not_its = getattr(entry.manifest.pack, "accounts_apart", ()) or ()
    m = SimpleNamespace(accounts=[a for a in entry.manifest.accounts if a not in not_its], pack=None)
    return {**accounts.env_for(m), **accounts.files_for(m)}


# Holds what the projects have in home ``home`` to itself, across processes.
@contextlib.contextmanager
def alone(home: Path):
    held = anchored.lock_file(home, LOCK)
    try:
        file_lock.flock(held, file_lock.LOCK_EX)
        yield
    finally:
        os.close(held)


# Returns: The names in folder ``rel`` of ``root``, [] for none there, or a link.
def names(root: Path, rel: str) -> list[str]:
    try:
        with anchored.parent_of(root, f"{rel}/x") as (d, _):
            return anchored.names_at(d)
    except (OSError, ValueError):
        return []


# Copies folder ``rel`` of ``home`` ("" for all of it), one that any run could write in, to folder ``to`` in ``root``:
#   ordinary files alone, each opened with no link followed on the way to it, whatever is put in its place meanwhile,
#   and no more than the limits above. ``whole`` (for the home a run has to itself: harness.entries.project_homes): a
#   link is copied as the text it is, and a program stays one that can be started. ``skip``: places left where they are.
# Returns: (what was left out, by its place in the home; how many files and links were copied).
def copied(home: Path, rel: str, root: Path, to: str, *, whole: bool = False, skip=()) -> tuple[list[str], int]:
    left, had = [], [0, 0]
    without = {tuple(x.casefold() for x in PurePosixPath(s).parts) for s in skip}

    def one(d: int, name: str, st: os.stat_result, at: str, out: str) -> bool:
        if had[0] >= FILES:
            return False
        if whole and os.name == "posix" and stat.S_ISLNK(st.st_mode):
            text = os.readlink(name, dir_fd=d)
            with anchored.parent_of(root, out, create=True) as (there, mine):
                anchored.symlink_at(there, mine, text)
        elif stat.S_ISREG(st.st_mode):
            most = min(ONE, ALL - had[1])
            data = anchored.read_bytes(home, at, most + 1)
            if data is None or len(data) > most:
                return False
            anchored.put_bytes(root, out, data, mode=0o700 if whole and st.st_mode & 0o100 else 0o600)
            had[1] += len(data)
        else:
            return False
        had[0] += 1
        return True

    def tree(place: str, out: str, deep: int) -> None:
        start = f"{place}/" if place else ""
        try:
            with anchored.parent_of(home, f"{start}x") as (d, _):
                for name, st in sorted((n, anchored.lstat_at(d, n)) for n in anchored.names_at(d)):
                    at = f"{start}{name}"
                    if tuple(x.casefold() for x in PurePosixPath(at).parts) in without:
                        continue
                    if stat.S_ISDIR(st.st_mode) and deep < DEEP:
                        tree(at, f"{out}/{name}", deep + 1)
                        continue
                    done = False
                    with contextlib.suppress(OSError, ValueError):
                        done = one(d, name, st, at, f"{out}/{name}")
                    if not done:
                        left.append(at)
        except FileNotFoundError:
            return
        except (OSError, ValueError):
            left.append(place or ".")

    tree(rel, to, 0)
    return left, had[0]


# Asks the person ``question`` on the page of the run in ``run_dir``, which goes on meanwhile, with ``choices``
#   ([(label, detail)]), for pack ``entry_id``; the answer is waited for as long as an entry's question is, and
#   ``answered`` called with the choice's place in the list, under the lock of the projects.
# Returns: The question's id.
def ask(run_dir: Path, entry_id: str, question: str, choices: list, answered) -> str:
    from harness.entries import ask_person

    q = ask_person.ask(run_dir, question, [{"label": a, "detail": b} for a, b in choices],
                       other=False, entry_id=entry_id, step="setup")

    def wait() -> None:
        deadline, got = time.monotonic() + ask_person.question_max_s(), None
        while got is None and time.monotonic() < deadline:
            got = ask_person.take(run_dir, q["id"])
            if got is None:
                time.sleep(1)
        if got is not None:
            with alone(homes.home(entry_id)):
                answered(got.get("choice"))
        ask_person.finish(run_dir, q["id"], "answered" if got else "unanswered", got=got,
                          why="" if got else "no answer came in time")

    threading.Thread(target=wait, name=f"haskap-ask-kept-{entry_id}", daemon=True).start()
    return q["id"]


# Returns: The answer to question ``qid``, asked at ``asked`` (Unix time) of the run in ``run_dir``, a choice's place in
#   the list: None while it waits, -1 when nobody can answer it any more (it is on the run's page while that goes on).
def answer(run_dir: str, qid: str, asked: float) -> int | None:
    from harness.entries import ask_person
    from harness.host import runs

    run = Path(run_dir)
    try:
        done = {d.get("id"): d for d in ask_person.ended(run)}
        got = ask_person.take(run, qid) or done.get(qid) or {}
        going = (runs.describe(run) or {}).get("state") == "running"
    except (OSError, ValueError):
        return -1
    if isinstance(got.get("choice"), int):
        return got["choice"]
    return None if going and qid not in done and time.time() < asked + ask_person.question_max_s() else -1
