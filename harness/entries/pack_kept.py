# harness/entries/pack_kept.py
# Purpose: What a skill pack's scripts keep for a later run (manifest pack.keeps), apart for each project where the
#   pack's adapter says so (its kept_by_project.py: BY_PROJECT, those of its folders): what a run on one project
#   writes there, no run on another reads. Each project has a folder of its own in the home Haskap keeps for the pack
#   (FOLDER/<the project's name>), and only it is given to the project's runs. The first time, the adapter copies to
#   it what was kept while every project's was together (``first``), which stays where it is, given to no run any
#   more. Before each run the adapter looks at it (``before``), with nothing of the run started yet.
# Used by: harness.entries.run and harness.machines.vm_guest (before), harness.entries.broker (folder),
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
from pathlib import Path

from harness.entries import homes, project_names
from harness.runtime import anchored, file_lock

# The folder of the home with one folder a project; the start of the name of one still being made (no project's name
# starts with a dash); and the lock they are made and looked at under. (As adapters/_shared/own_sessions.py has them.)
FOLDER, MAKING, LOCK = "by-project", "-making-", "projects.lock"
# Haskap's own note in a project's folder, beside what its runs are given.
NOTE = "haskap-kept.json"
_NAME = re.compile(r"[A-Za-z0-9_][A-Za-z0-9_-]{0,63}")
# How much is copied the first time: files, folders within folders, the bytes of one file and of all.
FILES, DEEP, ONE, ALL = 5000, 16, 64 << 20, 256 << 20


# Returns: What pack ``entry``'s adapter says of what it keeps by project (its kept_by_project.py), or None.
def rules(entry):
    if getattr(entry, "custom", False) or not (Path(entry.adapter_dir) / "kept_by_project.py").is_file():
        return None
    return importlib.import_module(f"adapters.{Path(entry.adapter_dir).name}.kept_by_project")


# Returns: The folder of the pack's home that holds what is project ``project``'s alone ("" for the runs on no
#   project), made; the first time with what its adapter copies to it. A copy that was cut off is begun again.
# Errors: ValueError for what is no project's name; OSError.
def folder(entry, project: str) -> Path:
    home, name = homes.home(entry.id), project or project_names.NONE
    if not _NAME.fullmatch(name):
        raise ValueError(f"{name!r} is not a project's name")
    mine = home / FOLDER / name
    if mine.is_dir() and not mine.is_symlink():
        return mine
    home.mkdir(mode=0o700, parents=True, exist_ok=True)
    with _alone(home):
        if not mine.is_dir() or mine.is_symlink():
            anchored.folder(home, FOLDER, mode=0o700)
            for old in (f"{FOLDER}/{name}", f"{FOLDER}/{MAKING}{name}"):
                anchored.remove(home, old)
            making = anchored.folder(home, f"{FOLDER}/{MAKING}{name}", mode=0o700)
            note(making, rules(entry).first(home, making))
            file_lock.replace(making, mine)
    return mine


# Looks at what the next run on ``project`` is given, before anything of it starts. ``run_dir``: the run's folder,
#   where the person can be asked on its page (None for a run without one).
# Returns: What the person is told of it once the run ended, a sentence each.
# Errors: as ``folder``'s.
def before(entry, project: str, run_dir: Path | None) -> list[str]:
    mine = folder(entry, project)
    with _alone(homes.home(entry.id)):
        return rules(entry).before(mine, run_dir, entry.id)


# Holds what the projects have in home ``home`` to itself, across processes.
@contextlib.contextmanager
def _alone(home: Path):
    held = anchored.lock_file(home, LOCK)
    try:
        file_lock.flock(held, file_lock.LOCK_EX)
        yield
    finally:
        os.close(held)


# Writes ``doc`` as Haskap's note in the project's folder ``mine``, or returns the one there. Returns: It.
def note(mine: Path, doc: dict | None = None) -> dict:
    if doc is not None:
        anchored.put_bytes(mine, NOTE, json.dumps(doc, indent=1).encode(), mode=0o600)
        return doc
    try:
        got = json.loads(anchored.read_bytes(mine, NOTE) or b"{}")
    except (OSError, ValueError, RecursionError):
        got = {}
    return got if isinstance(got, dict) else {}


# Copies folder ``rel`` of ``home``, one that any run could write in, to folder ``to`` in ``root``: ordinary files
#   alone, each opened with no link followed on the way to it, whatever is put in its place meanwhile, and no more than
#   the limits above.
# Returns: What was left out, by its place in the home.
def copied(home: Path, rel: str, root: Path, to: str) -> list[str]:
    left, had = [], [0, 0]

    def tree(place: str, out: str, deep: int) -> None:
        try:
            with anchored.parent_of(home, f"{place}/x") as (d, _):
                found = sorted((n, anchored.lstat_at(d, n)) for n in anchored.names_at(d))
        except FileNotFoundError:
            return
        except (OSError, ValueError):
            left.append(place)
            return
        for name, st in found:
            at = f"{place}/{name}"
            if stat.S_ISDIR(st.st_mode) and deep < DEEP:
                tree(at, f"{out}/{name}", deep + 1)
                continue
            data = None
            if stat.S_ISREG(st.st_mode) and had[0] < FILES:
                with contextlib.suppress(OSError, ValueError):
                    data = anchored.read_bytes(home, at, min(ONE, ALL - had[1]) + 1)
            if data is None or len(data) > min(ONE, ALL - had[1]):
                left.append(at)
                continue
            had[0], had[1] = had[0] + 1, had[1] + len(data)
            anchored.put_bytes(root, f"{out}/{name}", data, mode=0o600)

    tree(rel, to, 0)
    return left


# Asks the person ``question`` on the page of the run in ``run_dir``, which goes on meanwhile, with ``choices``
#   ([(label, detail)]), for pack ``entry_id``; the answer is waited for as long as an entry's question is, and
#   ``answered`` called with the choice's place in the list, under the lock of the projects.
# Returns: The question's id.
def ask(run_dir: Path, entry_id: str, question: str, choices: list, answered) -> str:
    from harness.entries import ask_person

    q = ask_person.ask(run_dir, question[:ask_person.MAX_QUESTION], [{"label": a, "detail": b} for a, b in choices],
                       other=False, entry_id=entry_id, step="setup")

    def wait() -> None:
        deadline, got = time.monotonic() + ask_person.question_max_s(), None
        while got is None and time.monotonic() < deadline:
            got = ask_person.take(run_dir, q["id"])
            if got is None:
                time.sleep(1)
        if got is not None:
            with _alone(homes.home(entry_id)):
                answered(got.get("choice"))
        ask_person.finish(run_dir, q["id"], "answered" if got else "unanswered", got=got,
                          why="" if got else "no answer came in time")

    threading.Thread(target=wait, name=f"haskap-ask-kept-{entry_id}", daemon=True).start()
    return q["id"]


# Returns: The answer to question ``qid``, asked at ``asked`` (Unix time) of the run in ``run_dir``, a choice's place in
#   the list: None while it waits, -1 when it is not waited for any more.
def answer(run_dir: str, qid: str, asked: float) -> int | None:
    from harness.entries import ask_person

    run = Path(run_dir)
    try:
        done = {d.get("id"): d for d in ask_person.ended(run)}
        got = ask_person.take(run, qid) or done.get(qid) or {}
    except (OSError, ValueError):
        return -1
    if isinstance(got.get("choice"), int):
        return got["choice"]
    return None if qid not in done and time.time() < asked + ask_person.question_max_s() and run.is_dir() else -1
