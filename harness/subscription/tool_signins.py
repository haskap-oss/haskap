# harness/subscription/tool_signins.py
# Purpose: Keeps the sign-ins a person made in a Claude Code run to its tool servers, and what they gave its plugins
#   (signin_home.TOOLS_KEPT), for each project apart. Claude Code stores them in one file with the sign-in to Claude,
#   which every run on the plan is given to write in, as it renews that sign-in there. So that file holds them only while
#   a run is at work, those of its project alone, and Haskap has each project's in a file no run is given.
# Used by: harness/entries/run.py, harness/subscription/claude_signin.py; tests/subscriptions/test_tool_signins.py.
#
# While runs on two projects are at work at once, the one file holds both projects': each could read the other's. What
# is new in it then may be of either, and is kept for both.
#
# In FOLDER of Haskap's folder for Claude Code: <project>.json, its entries as Claude Code stores them; AT_WORK, a note
# of each run at work, locked by the process it is of for as long as it lasts: its project and which entries it was
# given; and LOCK, held while any of it is changed.

from __future__ import annotations

import contextlib
import json
import os
import secrets
from pathlib import Path

from harness.runtime import anchored, file_lock
from harness.subscription import claude_code, signin_home

FOLDER, AT_WORK, LOCK = "tool-sign-ins", "at-work", "lock"
# Where those go of which nobody can say whose they are (signin_home.ASIDE).
UNKNOWN = "tool-sign-ins.json"

# {one of signin_home.TOOLS_KEPT: {name: entry}}
Tools = dict[str, dict[str, dict]]


# Gives the runs on the plan ``project``'s entries for as long as a run on it goes on; what the run signed in to, or
#   out of, is the project's from then on. What cannot be done (no space, a renewal that does not end) keeps no run
#   from starting: it is made up for when the next one starts or ends.
@contextlib.contextmanager
def during(project: str):
    from harness.subscription import native_claude

    if native_claude.enabled():
        yield
        return
    note = None
    with contextlib.suppress(OSError):
        note = _changed(project)
    try:
        yield
    finally:
        with contextlib.suppress(OSError):
            _changed("", note)
        if note is not None:
            os.close(note)


# Forgets every project's: the person signed out of Claude, and Claude Code forgets them with its own sign-in.
def forget() -> None:
    folder = _folder()
    if folder.is_dir():
        with _locked(folder):
            for name in anchored.names_in(folder.parent, FOLDER):
                if name.endswith(".json"):
                    anchored.remove(folder, name)
            for file, doc, _alive in _notes(folder, None):
                _write(file, {**doc, "given": {}})


def _folder() -> Path:
    return claude_code.home() / FOLDER


# Takes over what the runs at work changed in the stored entries, then leaves there those of the runs that go on: with one
#   on ``starting`` when it is named, without the one whose note is open as ``ending``.
# Returns: The note of the run that starts, open and locked.
def _changed(starting: str, ending: int | None = None) -> int | None:
    home, folder = claude_code.home(), _folder()
    for d in (folder, folder / AT_WORK):
        file_lock.mkdir_private(d, parents=True, exist_ok=True)
    made = None
    with _locked(folder):
        # (An earlier Claude Code that ended in the middle of a renewal left its mark.)
        claude_code._settle_mark(claude_code.CLAUDE)
        note = folder / AT_WORK / f"{secrets.token_hex(8)}.json"
        if starting:
            made = os.open(note, os.O_RDWR | os.O_CREAT | os.O_EXCL | file_lock.BINARY, 0o600)
            file_lock.flock(made, file_lock.LOCK_EX)
            os.write(made, json.dumps({"project": starting, "given": {}}).encode())
        try:
            with signin_home.marked(home, claude_code.CLAUDE_MARK):
                stored = signin_home.tools(home)
                notes = [(f, d, alive and f != note) for f, d, alive in _notes(folder, ending) if f != note]
                if stored is not None:
                    _taken_over(folder, home, notes, stored, starting)
                    left = _left(folder, notes, starting, note)
                    if left != stored:
                        signin_home.set_tools(home, left)
                for file, _doc, alive in notes:
                    if not alive:
                        file.unlink(missing_ok=True)
        except FileExistsError:
            # (A renewal is under way: what it stores is not to be written over. What is there is of others.)
            if starting:
                seen = {k: list(v) for k, v in (signin_home.tools(home) or {}).items()}
                _write(note, {"project": starting, "given": {}, "seen": seen})
        except OSError:
            if made is not None:
                os.close(made)
            raise
    return made


# Puts the entries ``stored`` in the files of the projects they are of: those a run was given are its project's, a new
#   one that of each run at work since. One a run was given and is no longer there was taken away.
def _taken_over(folder: Path, home: Path, notes: list, stored: Tools, starting: str) -> None:
    kept = {doc["project"]: _read(folder, doc["project"]) for _f, doc, _a in notes}
    unknown: Tools = {}
    for kind, entries in stored.items():
        for name, entry in entries.items():
            holders = [doc for _f, doc, _a in notes if name in doc["given"].get(kind, ())]
            for doc in holders or [d for _f, d, _a in notes if name not in d.get("seen", {}).get(kind, ())]:
                kept[doc["project"]].setdefault(kind, {})[name] = entry
                if not holders:
                    doc["given"].setdefault(kind, []).append(name)
            if not any(name in kept[doc["project"]].get(kind, {}) for _f, doc, _a in notes):
                unknown.setdefault(kind, {})[name] = entry
    for _f, doc, _a in notes:
        for kind, names in doc["given"].items():
            for name in [n for n in names if n not in stored.get(kind, {})]:
                kept[doc["project"]].get(kind, {}).pop(name, None)
                names.remove(name)
    if unknown:
        _of_before(folder, home, unknown, starting)
    for project, tools in kept.items():
        _keep(folder, project, tools)
    for file, doc, alive in notes:
        if alive:
            _write(file, doc)


# Entries of when every project's were together (or an older Haskap that still runs): project ``starting``'s when Haskap's
#   own records show runs on no other, else kept aside for the person, who signs in again where they need it.
def _of_before(folder: Path, home: Path, found: Tools, starting: str) -> None:
    from harness.entries import project_names

    if starting and project_names.alone(starting, set()):
        mine = _read(folder, starting)
        _keep(folder, starting, {k: {**found.get(k, {}), **mine.get(k, {})} for k in {**found, **mine}})
        return
    aside = home / signin_home.ASIDE
    file_lock.mkdir_private(aside, exist_ok=True)
    had = _json(aside, UNKNOWN)
    _write(aside / UNKNOWN, {k: {**(had.get(k) or {}), **found.get(k, {})} for k in {**had, **found}})


# Returns: The entries of the runs that go on. Of two projects' entries of one name (a tool server with two accounts) the
#   one a run is at work with stays; ``starting`` has none of that name meanwhile. Notes in ``note`` what it is given.
def _left(folder: Path, notes: list, starting: str, note: Path) -> Tools:
    out: Tools = {}
    for _f, doc, alive in notes:
        if alive:
            tools = _read(folder, doc["project"])
            for kind, names in doc["given"].items():
                out.setdefault(kind, {}).update({n: tools[kind][n] for n in names if n in tools.get(kind, {})})
    if starting:
        given: dict[str, list[str]] = {}
        for kind, entries in _read(folder, starting).items():
            here = out.setdefault(kind, {})
            for name, entry in entries.items():
                if here.setdefault(name, entry) == entry:
                    given.setdefault(kind, []).append(name)
        _write(note, {"project": starting, "given": given})
    return {k: v for k, v in out.items() if v}


# Returns: (its file, what it says, whether its run goes on) of each run noted; not the one whose note is open as ``ending``.
def _notes(folder: Path, ending: int | None) -> list[tuple[Path, dict, bool]]:
    out = []
    mine = os.fstat(ending) if ending is not None else None
    for file in sorted((folder / AT_WORK).glob("*.json")) if (folder / AT_WORK).is_dir() else ():
        doc = _json(file.parent, file.name)
        ends = mine is not None and os.path.samestat(mine, file.stat())
        if isinstance(doc.get("project"), str) and isinstance(doc.get("given"), dict):
            out.append((file, doc, not ends and _held(file)))
        elif ends or not _held(file):
            file.unlink(missing_ok=True)
    return out


# Returns: Whether a process holds ``file`` locked.
def _held(file: Path) -> bool:
    fd = os.open(file, os.O_RDWR | file_lock.BINARY)
    try:
        file_lock.flock(fd, file_lock.LOCK_EX | file_lock.LOCK_NB)
    except BlockingIOError:
        return True
    finally:
        os.close(fd)
    return False


def _read(folder: Path, project: str) -> Tools:
    return {k: v for k, v in _json(folder, f"{project}.json").items() if isinstance(v, dict)}


def _keep(folder: Path, project: str, tools: Tools) -> None:
    tools = {k: v for k, v in tools.items() if v}
    if tools != _read(folder, project):
        if tools:
            anchored.put_bytes(folder, f"{project}.json", json.dumps(tools).encode(), mode=0o600)
        else:
            anchored.unlink(folder, f"{project}.json")


def _json(folder: Path, name: str) -> dict:
    try:
        doc = json.loads(anchored.read_bytes(folder, name) or b"{}")
    except (OSError, ValueError, RecursionError):
        return {}
    return doc if isinstance(doc, dict) else {}


# (In its place: whoever holds a note locked holds this very file.)
def _write(file: Path, doc: dict) -> None:
    fd = os.open(file, os.O_RDWR | os.O_CREAT | file_lock.BINARY, 0o600)
    with os.fdopen(fd, "r+b") as out:
        out.write(json.dumps(doc).encode())
        out.truncate()
        out.flush()


@contextlib.contextmanager
def _locked(folder: Path):
    fd = os.open(folder / LOCK, os.O_RDWR | os.O_CREAT | file_lock.BINARY, 0o600)
    try:
        file_lock.flock(fd, file_lock.LOCK_EX)
        yield
    finally:
        os.close(fd)
