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
#   A project keeps its name when its folder goes to another place: with Haskap's own folder, when that was
#   moved (harness.runtime.root_move), or when the person says so (``moved``). Nothing else says it, not even
#   that two folders hold the same: a copy or a fork of a project is another one.
# Used by: harness.host.cli (a run's project), harness.cli (``harness entries moved``), harness.ui.run_finish,
#   harness.entries.run (what its adapter is told), harness.entries.schedules (now_in), harness.entries.pack_kept
#   (worked_on), harness.entries.setup (of_run, and whose a kept thing is), adapters/hermes_agent_adapter/kept.py (the
#   same), adapters/_shared/own_sessions.py, tests/entries/test_project_names.py.

from __future__ import annotations

import contextlib
import hashlib
import json
import os
import re
import secrets
import shlex
from collections.abc import Iterable, Iterator
from concurrent.futures import ThreadPoolExecutor
from dataclasses import dataclass
from datetime import datetime
from pathlib import Path

from harness.platform import native
from harness.runtime import file_lock
from harness.ui.words import Said, saying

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
# Haskap's note of the folders whose name is not made from where they are: {"names": {folder: name}, "moved": {a folder the
# person said has the project of another place: {"place": that place, "had": the name noted for the folder until then,
# "then": what "moved" said of that place}}, "left": {a folder said to have none of it after all, while another one was
# at that place: the project's name}}. "place" is "" for one that had been in "left". A folder of Haskap's own is noted by
# where it is in there (OURS and its path): it goes where Haskap's folder goes.
PLACES, OURS = "project-places.json", "haskap:"
# What the person says with (harness.cli) that a project was moved.
COMMAND = "harness entries moved"
# What an ``ident`` that says when the folder was made starts with.
BORN = "born:"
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
    return _spelled(os.path.realpath(folder))


def _spelled(real: str, more: str = "") -> str:
    slug = re.sub(r"[^A-Za-z0-9_]+", "-", os.path.basename(real)).strip("-")[:30] or "project"
    return f"{slug}-{hashlib.sha256((real + more).encode('utf-8', 'surrogateescape')).hexdigest()[:20]}"


# Haskap's note of which project is in which folder (PLACES) is there and cannot be read.
class NoteUnread(Said, OSError):
    pass


# Returns: The name of the person's project in ``folder``: as ``of``, unless it was at another place before.
# Errors: NoteUnread.
def named(folder: str | Path | None) -> str:
    if not folder:
        return NONE
    from harness.runtime import root_move

    key = _key(folder)
    name = _places()["names"].get(key)
    if name is None and key.startswith(OURS) and root_move.relocation_pairs():
        # (Noted, so that it stays when the runs' records go.)
        name = _own(key, folder)
        with _locked() as where:
            doc = _places()
            name = doc["names"].setdefault(key, name)
            _write(where / PLACES, doc)
    return name or of(folder)


# Returns: The name of the project in ``folder`` (``key``) when PLACES says none: as ``of``; where Haskap's own folder was
#   moved, that of the first run there.
def _own(key: str, folder: str | Path) -> str:
    from harness.runtime import root_move

    if key.startswith(OURS) and root_move.relocation_pairs():
        return next((n for k, _r, n in _by_place(_runs()) if k == key), "") or of(folder)
    return of(folder)


# Returns: What PLACES calls ``folder``, one that is there or a run's record names.
def _key(folder: str | Path) -> str:
    from harness import paths
    from harness.runtime import root_move

    given = os.path.abspath(folder)
    home = str(paths.haskap_home())
    tops = [] if paths.layout() == "xdg" else [home, os.path.realpath(home), *(o for o, _n in root_move.relocation_pairs())]
    for at in (given, os.path.realpath(given)):
        for top in tops:
            if at.startswith((top + "/", top + os.sep)):
                return OURS + at[len(top) + 1:]
    return os.path.realpath(given)


# Returns: What PLACES says (nothing where there is none yet).
# Errors: NoteUnread when it is there and cannot be read: a run would be given another project's name, and the next note
#   made would lose what it says.
def _places() -> dict[str, dict]:
    file = _homes() / PLACES
    try:
        doc = json.loads(file.read_bytes().decode("utf-8"))
        if isinstance(doc, dict) and set(doc) == {"names", "moved", "left"} and all(
                isinstance(doc[part], dict) and all(isinstance(v, kind) for v in doc[part].values())
                for part, kind in (("names", str), ("moved", dict), ("left", str))) and all(map(_is_move, doc["moved"].values())):
            return doc
    except FileNotFoundError:
        return {"names": {}, "moved": {}, "left": {}}
    except (ValueError, RecursionError, OSError):
        pass
    raise NoteUnread("Haskap cannot read {file}. That file says which project is in which folder. No run on a project "
                     "starts without it, as it could be given another project's conversations. Put back a good copy of "
                     "the file, or delete it: projects you moved are new ones to Haskap then.", file=str(file)) from None


def _is_move(one) -> bool:
    while isinstance(one, dict) and isinstance(one.get("place"), str) and isinstance(one.get("had"), str):
        if one.get("then") is None:
            return True
        one = one["then"]
    return False


# Returns: ``runs``, the first first, each with what PLACES calls the folder it was started on ("" for none) and the name
#   its project had: what its record says, and in a folder of Haskap's own what the first run there had.
def _by_place(runs: Iterable[_Ran]) -> list[tuple[str, _Ran, str]]:
    ours: dict[str, str] = {}
    out = []
    for r in sorted(runs, key=lambda r: r.started):
        key = _key(r.repo) if r.repo else ""
        name = r.project or of(r.repo)
        out.append((key, r, ours.setdefault(key, name) if key.startswith(OURS) else name))
    return out


# Returns: {what PLACES calls a folder: the name of the project that is or was last there, and is nowhere else now}, the
#   last used first, by the runs ``done`` (_by_place).
def _left(done: list[tuple[str, _Ran, str]], places: dict[str, str]) -> dict[str, str]:
    had, out = {name for _k, _r, name in done}, {}
    for key, _r, name in reversed(done):
        if not key or key in out:
            continue
        if places.get(key) in had:
            out[key] = places[key]
        elif name not in places.values():
            out[key] = name
    # (Said to be there, with no run since.)
    return {**out, **{k: n for k, n in places.items() if n in had and k not in out}}


# Notes that the project that was in folder ``earlier`` is in ``folder`` now, as the person says: what was kept for
#   it is found there from now on. A folder that comes to the earlier place later is another project. (What was
#   kept for ``folder`` itself until now stays, and is found again when the person says ``apart``.)
# Errors: ValueError, in words for the person, when that cannot be; NoteUnread.
def moved(earlier: str | Path, folder: str | Path) -> None:
    was, now = _key(earlier), _key(folder)
    if not os.path.isdir(folder):
        raise ValueError(f"there is no folder {folder}")
    done = _by_place(_runs())
    with _locked() as where:
        doc = _places()
        names, left = doc["names"], doc["left"].pop(was, None)
        if os.path.isdir(earlier) and left is None:
            raise ValueError(f"{earlier} is still there, so its project was not moved")
        # (Said before to have another project: not any more.)
        _undone(doc, now, folder, done)
        name = left or _left(done, names).get(was)
        if name is None:
            raise ValueError(f"no run of Haskap's has worked on a project in {earlier}")
        if left is not None:
            # (What is there was said to be another project's folder: there is no place to give this one back to.)
            doc["moved"][now] = {"place": "", "had": names.get(now, ""), "then": None}
            names[now] = name
            _write(where / PLACES, doc)
            return
        doc["moved"][now] = {"place": was, "had": names.get(now, ""), "then": doc["moved"].pop(was, None)}
        doc["left"] = {k: n for k, n in doc["left"].items() if n != name}
        names[now] = name
        names[was] = _made_up(was)
        _write(where / PLACES, doc)


# Returns: A name no other project has, for what is or comes at ``key``.
def _made_up(key: str) -> str:
    return _spelled(key, "\0" + secrets.token_hex(16))


# Notes that the project in ``folder`` is one of its own, not the one the person said it was (``moved``): that one is at
#   the place before again, unless another folder has come there: then ``moved`` with ``folder`` says where it is.
# Returns: None when that had not been said; else (that place, the name of what was kept there since or ""), or ("", "")
#   when another folder is there.
# Errors: NoteUnread.
def apart(folder: str | Path) -> tuple[str, str] | None:
    key = _key(folder)
    done = _by_place(_runs())
    with _locked() as where:
        doc = _places()
        out = _undone(doc, key, folder, done)
        if out is not None:
            _write(where / PLACES, doc)
    return out


# Takes back in ``doc`` (PLACES) that the folder ``key`` is the project of another place. Returns: As ``apart``.
def _undone(doc: dict, key: str, folder: str | Path, done: list[tuple[str, _Ran, str]]) -> tuple[str, str] | None:
    said = doc["moved"].pop(key, None)
    if said is None:
        return None
    names, was = doc["names"], said["place"]
    name, out = names.pop(key, ""), ("", "")
    there = [r for k, r, n in done if k == was and n == name]
    at = str(_current(there[-1].repo)) if there else was
    if was and _is_back(at, there):
        since = names.get(was, "")
        names[was] = name
        if said["then"] is not None:
            doc["moved"][was] = said["then"]
        out = (at, since if any(n == since for _k, _r, n in done) else "")
    else:
        doc["left"][key] = name
    # (Its own name may be the one of a project that was there before and is elsewhere now.)
    if said["had"] and said["had"] not in names.values():
        names[key] = said["had"]
    elif _own(key, folder) in (*names.values(), *doc["left"].values()):
        names[key] = _made_up(key)
    return out


# Returns: Whether what is at ``place`` is nothing (it may be on a drive that is not connected), or the folder that was
#   there when the runs ``there`` worked on it, the last one last.
def _is_back(place: str, there: list[_Ran]) -> bool:
    if not os.path.lexists(place):
        return True
    now = _born(place)
    if now is None or not there:
        return False
    if there[-1].ident.startswith(BORN):
        # (The number of a drive, and on some the one of a folder, is another each time it is connected.)
        return there[-1].ident.split(":")[1] == str(now)
    try:
        return now <= datetime.fromisoformat(there[-1].started).timestamp() * 1e9
    except ValueError:
        return False


# Returns: {a place the project in ``folder`` may have been at before: whether it was this very folder}, the last used
#   first: runs worked on a project there, by Haskap's records, nothing is there now, and it was this folder or one of
#   the same name. Only the person can say whether it is (``moved``).
# Errors: NoteUnread.
def gone(folder: str | Path) -> dict[str, bool]:
    here, what, base = _key(folder), ident(folder), os.path.basename(os.path.realpath(folder))
    done = _by_place(_runs())
    was = {key: r for key, r, _name in done}
    out = {}
    for key in _left(done, _places()["names"]):
        at = str(_current(was[key].repo)) if key in was else key
        same = key in was and was[key].ident == what != ""
        if key != here and not os.path.lexists(at) and (os.path.basename(at) == base or same):
            out[at] = same and what.startswith(BORN)
    return out


# Returns: What the person is told of a place ``gone`` gives, as a saying.
def found(place: str, same: bool) -> dict:
    if same:
        return saying("Haskap has earlier runs on a project in {place}. Nothing is there now, or its drive is not connected. "
                      "This is the same folder, at another place.", place=place)
    return saying("Haskap has earlier runs on a project in {place}. Nothing is there now, or its drive is not connected. "
                  "Haskap cannot tell whether this is the same folder: it may be a copy, or another one with the same "
                  "name.", place=place)


# Returns: (the place the project ``name`` may have been at before, the folder it is in now by its last run, what the
#   person is told of it: ``found``), None when Haskap's records know none.
def was_at(name: str) -> tuple[str, str, dict] | None:
    now = next((r.repo for _k, r, n in reversed(_by_place(_runs())) if n == name and r.repo), "")
    place, same = next(iter(gone(now).items()), ("", False)) if now else ("", False)
    return (place, now, found(place, same)) if place else None


# Returns: The command that says so (``moved``).
def command(earlier: str, folder: str) -> str:
    return f"{COMMAND} {shlex.quote(earlier)} {shlex.quote(folder)}"


# Returns: What says that a folder is still the same one at another place ("" where nothing does): when it was made and its
#   number on its disk (BORN), which is given to another as soon as it is deleted. Where the disk does not say when, only
#   the disk's number and its own.
def ident(folder: str | Path | None) -> str:
    try:
        st = os.stat(folder) if folder else None
    except OSError:
        return ""
    if st is None or not st.st_ino:
        return ""
    made = _born(folder)
    return f"{st.st_dev}:{st.st_ino}" if made is None else f"{BORN}{made}:{st.st_ino}"


def _born(folder: str | Path) -> int | None:
    return native.part("paths").born(os.fspath(folder))


def _current(repo: str) -> Path:
    from harness import paths

    return paths.current_path(repo)


def _homes() -> Path:
    from harness import paths
    from harness.entries import homes

    return paths.data_dir() / homes.FOLDER


# Holds the notes to itself, across processes.
# Yields: The folder they are in.
@contextlib.contextmanager
def _locked() -> Iterator[Path]:
    where = _homes()
    file_lock.mkdir_private(where, parents=True, exist_ok=True)
    with open(where / LOCK, "a+b") as held:
        file_lock.flock(held.fileno(), file_lock.LOCK_EX)
        yield where


# Returns: The names project ``name`` had in earlier versions, the ones used last at the end. The first call
#   finds and notes them for every project folder those versions had a run on.
def before(name: str) -> tuple[str, ...]:
    note = _homes() / NOTE
    doc = _read(note)
    if doc is None or name in doc["unread"]:
        with _locked() as where:
            doc = _read(note)
            if doc is None:
                doc = _found(where, _earlier(note))
                _write(note, doc)
            elif name in doc["unread"]:
                # (Its repository could not be read then: once more, before anything of this run starts.)
                first = next((r.base for _k, r, n in _by_place(_runs()) if r.old and n == name), "")
                got = _by_commits(_folder(name, doc["unread"][name]), first)
                if got is not None:
                    del doc["unread"][name]
                    _given(doc["names"], {name: got})
                    _write(note, doc)
    return tuple(doc["names"].get(name, ()))


# Returns: {project: the names it had in earlier versions}, as they are noted; nothing is looked for.
def noted() -> dict[str, list[str]]:
    return (_read(_homes() / NOTE) or {"names": {}})["names"]


# Returns: The project in ``words``, a part of a path of what is kept, as an agent spells it ("" for none).
def spelled_in(words: str) -> str:
    return words if words == NONE or re.fullmatch(r".{1,30}-[0-9a-f]{20}", words) else ""


# Returns: {each of the projects ``names``: it as a person knows it}: its folder's name, and for several of one name where
#   each is, by what the person said (``moved``) or its last run (the start of its digest where neither says it).
def shown(names: Iterable[str]) -> dict[str, str]:
    try:
        moved_to = {n: k for k, n in _places()["names"].items() if not k.startswith(OURS)}
    except NoteUnread:
        moved_to = {}
    out = {n: "runs without a project" if n == NONE else os.path.basename(moved_to.get(n, "")) or n.rpartition("-")[0] or n
           for n in names}
    alike = {n for n, word in out.items() if list(out.values()).count(word) > 1}
    if alike:
        at = {n: str(_current(r.repo)) for _k, r, n in _by_place(_runs()) if n in alike and r.repo} | moved_to
        out |= {n: f"{out[n]} ({at.get(n) or n.rpartition('-')[2][:6]})" for n in alike}
    return out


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
    folders: dict[str, tuple[str, str]] = {}
    asked = {name for name, had in (known["names"] if known else {}).items() if any(n.startswith("git-") for n in had)}
    for _key_, r, name in _by_place(_runs()):
        if r.old and r.repo and name not in asked and name not in unread:
            folders.setdefault(name, (r.repo, r.base))
        # (A working copy that was no repository was itself the name: its path.)
        names.setdefault(name, []).extend(of(c) for c in r.copies)
    # (All of them now, and a few at once: this is the one time they are asked.)
    with ThreadPoolExecutor(AT_ONCE) as pool:
        got = list(pool.map(lambda item: _by_commits(_folder(item[0], item[1][0]), item[1][1]), folders.items()))
    found = dict(zip(folders, got, strict=True))
    unread.update({name: folders[name][0] for name, had in found.items() if had is None})
    for name, had in (known["names"] if known else {}).items():
        names[name] = [*names.get(name, ()), *had]
    _given(names, {name: had for name, had in found.items() if had is not None})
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


# Returns: Where the project ``name`` is now, which was at ``repo``.
def _folder(name: str, repo: str) -> Path:
    return next((Path(k) for k, v in _places()["names"].items() if v == name and not k.startswith(OURS)), None) \
        or _current(repo)


# Adds to ``names`` the names projects had by their repository's first commit, ``found`` ({project: _by_commits}). One
#   that only what the person's folder is now says is given when no other project has it: a run's changes may have
#   come to that folder since, and with them the first commit of another project.
def _given(names: dict[str, list[str]], found: dict[str, tuple[list[str], str]]) -> None:
    for name, (sure, _now) in found.items():
        names.setdefault(name, []).extend(sure)
    for name, (sure, now) in found.items():
        if now and not sure and not any(now in had for k, had in names.items() if k != name) \
                and not any(now == other for k, (_s, other) in found.items() if k != name):
            names.setdefault(name, []).append(now)


# Returns: (the name earlier versions gave the project in ``folder`` by its repository's first commit: of commit ``base``,
#   which its first run began at, as Haskap recorded it before any step ran; where that is not there, [] and that of
#   what is in the folder now, "" for none). None when it could not be read now.
def _by_commits(folder: Path, base: str) -> tuple[list[str], str] | None:
    first = _first_commit(folder, base) if re.fullmatch(r"[0-9a-f]{40,64}", base) else ""
    if first:
        return [f"git-{first}"], ""
    now = None if first is None else _first_commit(folder)
    return None if now is None else ([], f"git-{now}" if now else "")


# Returns: Whether a version that kept something under earlier names started the run whose record is ``doc``.
def _of_before(doc: dict) -> bool:
    return not isinstance(doc.get(RECORDED), int)


# Returns: The names of the projects earlier versions had a run on; with None in it when a run's record cannot
#   be read. (Deleting a conversation keeps its runs' folders and records.)
def _worked_on() -> set[str | None]:
    unread: list[None] = []
    done = _by_place(_runs(unread))
    return {*unread, *(name for _k, r, name in done if r.old)}


# One host run, by Haskap's own record of it: when it started, the project folder it was started on ("" for none), what
#   that folder was then (ident), its project's name ("" when an earlier version started it: ``old``, _of_before), the
#   commit it began at, and its folder with the working copies of its steps and members in it.
@dataclass(frozen=True)
class _Ran:

    started: str
    repo: str
    ident: str
    project: str
    old: bool
    base: str
    copies: tuple[str, ...]


# Returns: Every host run there is; for one whose record cannot be read None is added to ``unread``.
def _runs(unread: list[None] | None = None) -> list[_Ran]:
    from harness.host import cli, go_back, run_files
    from harness.runtime import root_move

    out = []
    root = cli.runs_root()
    for record in root.glob(f"*/{run_files.HOST_DIR}/{cli.RUN_FILE}") if root.is_dir() else ():
        doc = run_files.read_json(record)
        if isinstance(doc, dict):
            nodes = record.parent / "nodes"
            copies = [str(record.parent), str(record.parent / "workspace"),
                      *(str(n / "workspace") for n in (nodes.iterdir() if nodes.is_dir() else ())),
                      *map(str, go_back.beside(record.parent, "workspace"))]
            # (What it kept names the place Haskap's own folder was at then.)
            copies += [old + c[len(new):] for c in copies for old, new in root_move.relocation_pairs()
                       if c.startswith((new + "/", new + os.sep))]
            old = _of_before(doc)
            out.append(_Ran(started=str(doc.get("started") or ""), repo=str(doc.get("repo") or ""),
                            ident=str(doc.get("repo_ident") or ""), project="" if old else str(doc.get("project") or ""),
                            old=old, base=str(doc.get("base") or ""), copies=tuple(copies)))
        elif unread is not None:
            unread.append(None)
    return out


# Returns: The names of the projects that runs with entry ``entry_id`` were on, by Haskap's own records of its runs (the
#   workflow of each and its audit log, which no jail writes), NONE for no project; empty when no record names it,
#   with None in it when a run's record cannot be read. ``began``: only of the runs that say they started the entry, which
#   one that is still being made ready does not.
def worked_on(entry_id: str, began: bool = False) -> set[str | None]:
    from harness.host import cli, run_files

    out: set[str | None] = set()
    said, root = [json.dumps(entry_id).encode(), *([b'"adapter_started"'] if began else ())], cli.runs_root()
    firsts = _firsts()
    for record in root.glob(f"*/{run_files.HOST_DIR}/{cli.RUN_FILE}") if root.is_dir() else ():
        doc = run_files.read_json(record)
        name = of_record(doc, firsts) if isinstance(doc, dict) else None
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
    return of_record(doc)


# Returns: The name of the project the run with Haskap's own record ``doc`` (host/run.json) was on; ``firsts``: _firsts(),
#   for who asks of many.
def of_record(doc: dict, firsts: dict[str, str] | None = None) -> str:
    repo, said = str(doc.get("repo") or ""), str(doc.get("project") or "")
    if not repo or (said and not _of_before(doc)):
        return said or NONE
    return (_firsts() if firsts is None else firsts).get(_key(repo)) or said or of(repo)


# Returns: {what PLACES calls a folder of Haskap's own: the name of the project in it}, where Haskap's folder was moved.
def _firsts() -> dict[str, str]:
    from harness.runtime import root_move

    return {k: n for k, _r, n in _by_place(_runs()) if k.startswith(OURS)} if root_move.relocation_pairs() else {}


# Returns: The folder the project is in now that the run with Haskap's own record ``doc`` was on: where that run began, or
#   where the person said it was moved to (``moved``); "" for a run on none, None when nothing is there, or another
#   project.
# Errors: NoteUnread.
def now_in(doc: dict) -> Path | str | None:
    repo = str(doc.get("repo") or "")
    if not repo:
        return ""
    from harness import paths

    was = _current(repo)
    mine = {of_record(doc), _firsts().get(_key(repo))} - {None}
    key = next((k for k, n in _places()["names"].items() if n in mine), None)
    at = was if key is None else paths.haskap_home() / key.removeprefix(OURS) if key.startswith(OURS) else Path(key)
    return at if at.is_dir() and named(at) in mine else None


# Returns: Whether a line of file ``path`` has all of ``said`` in it; one that cannot be read may have.
def _has(path: Path, said: list[bytes]) -> bool:
    try:
        with open(path, "rb") as f:
            return any(all(x in line for x in said) for line in f)
    except FileNotFoundError:
        return False
    except OSError:
        return True


# Returns: The first commit of the person's project in ``folder`` as earlier versions named it by (of what led to
#   ``at``), "" when it has none, None when it could not be read now (a folder that is not there, git too slow).
def _first_commit(folder: Path, at: str = "HEAD") -> str | None:
    import subprocess

    from harness.runtime import host_git

    if not folder.is_dir():
        return None
    if not (folder / ".git").exists():
        return ""
    try:
        got = host_git.run_confined(folder, "-c", "safe.directory=*", "rev-list", "--max-parents=0",
                                    at, "--", timeout=SECONDS)
    except (OSError, RuntimeError, subprocess.TimeoutExpired):
        return None
    found = (got.stdout.split() or [""])[-1] if got.returncode == 0 else ""
    return found[:40]
