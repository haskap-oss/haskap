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
#   that two folders hold the same: a copy or a fork of a project is another one. Only where a link is left at the
#   earlier place to that very folder does that say it. And the other way round: another folder at a project's place (a
#   fresh clone, a copy put back) is not that project until the person says so (``moved`` from there to there): it
#   begins with nothing, what the project had stays kept under its name, and so it does when they say that it is another
#   one (``apart``). Haskap tells folders apart by when they were made, where the disk says so.
# Used by: harness.host.cli (a run's project), harness.cli (``harness entries moved``), harness.ui.run_finish,
#   harness.runtime.root_move (home_made_anew),
#   harness.entries.run (what its adapter is told), harness.entries.schedules (now_in), harness.entries.pack_kept
#   (worked_on), harness.entries.setup (of_run, and whose a kept thing is), adapters/hermes_agent_adapter/kept.py (the
#   same), adapters/_shared/own_sessions.py, tests/entries/test_project_names.py, tests/entries/test_moved_projects.py.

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
# "then": what "moved" said of that place}}, "left": {a place: the names of projects that were there and are said to be in
# no folder now}, "seen": {folder: [[the name of a project that was in it, where that folder was, when it was
# made (0: not known), and when Haskap's own folder was made that it was in], ... the last one last]}, "open": {folder: the names of projects that began where
# another one was, when nobody has said yet whether they are that one}}. "place" is "" for a project that was in no other
# folder before. A folder of Haskap's own is noted by where it is in there
# (OURS and its path): it goes where Haskap's folder goes.
PLACES, OURS = "project-places.json", "haskap:"
# What the person says with (harness.cli) that a project was moved.
COMMAND = "harness entries moved"
# What an ``ident`` that says when the folder was made starts with.
BORN = "born:"
# In the name of a folder whose place is the one another project's name is made from (_spelled).
AGAIN = "\0again"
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


# Returns: The name of the person's project in ``folder``: as ``of``, unless it was at another place before, or another
#   project's folder is or was there.
# Errors: NoteUnread.
def named(folder: str | Path | None) -> str:
    if not folder:
        return NONE
    from harness.runtime import root_move

    doc, done = _places(), _Done()
    key = _key(folder)
    name = _now(doc, done, key, folder)
    if key not in {**doc["names"], **doc["seen"]} and key.startswith(OURS) and root_move.relocation_pairs() and name == _own(key, done, folder):
        # (Noted, so that it stays when the runs' records go.)
        with _locked() as where:
            doc = _places()
            if doc["names"].setdefault(key, name) == name:
                _note_places(where, doc)
    return name


# Returns: As ``named``, for a run that starts on ``folder`` now: when that folder was made is noted, so that another one at
#   its place is known to be another.
# Errors: NoteUnread.
def begins(folder: str | Path | None) -> str:
    if not folder:
        return NONE
    key, done = _key(folder), _Done()
    with _locked() as where:
        doc = _places()
        had, (name, new) = json.dumps(doc), _look(doc, done, key, folder)
        if new and _gone_from(doc, done, key, folder):
            doc["open"].setdefault(key, []).append(name)
        if any(n == name and k != key for k, n in doc["names"].items()):
            _only(doc, key, name)
        if linked := _linked(doc, done, key, folder):
            _move(doc, done, *linked, key, folder)
        _see(doc, key, name, folder)
        if json.dumps(doc) != had:
            _note_places(where, doc)
    return name


# Notes again when the folders of the projects in Haskap's own folder were made, which is another one than they were noted
#   in: on another disk each is made anew. Called at Haskap's first start there (harness.runtime.root_move), before one of
#   them can be replaced unseen: until then another folder in a project's place cannot be told from that project.
# Errors: NoteUnread; OSError.
def home_made_anew() -> None:
    if not os.path.lexists(_homes() / PLACES):
        return
    done = _Done()
    with _locked() as where:
        doc = _places()
        had = json.dumps(doc)
        for key, past in doc["seen"].items():
            at = _there(key) if key.startswith(OURS) and past else None
            if at is not None and next(reversed(past.values()))[2:] != [_top(key)]:
                _see(doc, key, _now(doc, done, key, at), at)
        if json.dumps(doc) != had:
            _note_places(where, doc)


# What is asked about project ``name``, which a run was given in ``folder`` where another project was before.
# Returns: "open" while it is in that folder and nobody has said yet whether it is that one; "same" when the person said so
#   (what it had is set aside) and the folder is still the one they said it of; else "".
# Errors: NoteUnread.
def asked(folder: str | Path, name: str) -> str:
    return _standing(_places(), _Done(), _key(folder), folder, name)


def _standing(doc: dict, done: _Done, key: str, folder: str | Path, name: str) -> str:
    if name in doc["open"].get(key, ()):
        how, now = "open", name
    elif doc["moved"].get(key, {}).get("had") == name:
        how, now = "same", doc["names"].get(key)
    else:
        return ""
    return how if os.path.isdir(folder) and _now(doc, done, key, folder) == now else ""


# Notes the person's answer to that (``asked``): ``same``, or a project of its own (also after they said that it was the
#   same). Returns: Whether that is how it is now: False, and nothing noted, when it is not what is asked (any more).
# Errors: NoteUnread.
def answer(folder: str | Path, name: str, same: bool) -> bool:
    key, done = _key(folder), _Done()
    with _locked() as where:
        doc = _places()
        how = _standing(doc, done, key, folder, name)
        if how == "same" and same:
            return True
        if not how:
            return not same and os.path.isdir(folder) and _now(doc, done, key, folder) == name
        if not same:
            _own_now(doc, done, key, folder)
        elif found := _gone_from(doc, done, key, folder):
            _move(doc, done, key, found[0], key, folder)
        else:
            return False
        _note_places(where, doc)
    return True


# What is asked of every run there is, looked up once and only when it is needed (_by_place).
class _Done:

    def __init__(self) -> None:
        self._all: list[tuple[str, _Ran, str]] | None = None
        self._names: dict[tuple, str] | None = None

    def __iter__(self) -> Iterator[tuple[str, _Ran, str]]:
        if self._all is None:
            self._all = _by_place(_runs())
        return iter(self._all)

    # Returns: The name run ``r`` has among them (_by_place).
    def name(self, r: _Ran) -> str:
        if self._names is None:
            self._names = {(one.started, one.repo, one.project): n for _k, one, n in self}
        return self._names.get((r.started, r.repo, r.project)) or _by_place([r])[0][2]


# Returns: The name of the project in ``folder`` (``key``) by ``doc`` (PLACES) and the runs ``done``.
def _now(doc: dict, done: _Done, key: str, folder: str | Path) -> str:
    return _look(doc, done, key, folder)[0]


# Returns: (that name, whether the folder is another one than that of the project that was last there, and none that was
#   there before). The very folder that a project was in there is that project's again, whatever was there since.
def _look(doc: dict, done: _Done, key: str, folder: str | Path) -> tuple[str, bool]:
    made, real, seen, said = _born(folder), os.path.realpath(folder), doc["seen"].get(key, {}), doc["names"].get(key)

    def its(past: dict[str, list]) -> str:
        last_first = (*([said] if said in past else []), *reversed(past))
        return next((n for n in last_first if made is not None and past[n][1] == made and not _elsewhere(doc, key, n)), "")

    # (Without looking at every run: what a run was given there last is in PLACES.)
    if name := its(seen):
        return name, False
    past = _past(doc, done, key)
    if name := its(past):
        return name, False
    if not past and said is None and (linked := _linked(doc, done, key, folder)):
        return linked[1], False
    if said is None or said in past:
        # (The last one there that is in no other folder.)
        away = {*(n for k, n in doc["names"].items() if k != key), *doc["left"].get(key, ())}
        said = next((n for n in reversed(past) if n not in away), said)
    if said is None:
        said = _own(key, done, folder)
        if said in doc["names"].values():
            said = _spelled(real, AGAIN)
    place, then, top = (*past.get(said, ("", None)), None)[:3]
    # (One that went with Haskap's folder may have been copied: then it is another folder and the same project.)
    same_disk = place == real if top is None else top == _top(key)
    return (_another(folder), True) if then and made and same_disk and then != made else (said, False)


# Returns: Whether the folder of project ``name`` is at another place than ``key``, as PLACES says: not where nothing is now,
#   or another folder than the one it was.
def _elsewhere(doc: dict, key: str, name: str) -> bool:
    for k in (k for k, n in doc["names"].items() if n == name and k != key):
        was, now = doc["seen"].get(k, {}).get(name, ["", 0])[1], _born(_path(k))
        if os.path.lexists(_path(k)) and (not was or now is None or was == now):
            return True
    return False


# Returns: What is known of the projects that were at the place ``key``, the last one last: as "seen" has it in PLACES, of
#   the earlier ones by their runs.
def _past(doc: dict, done: _Done, key: str) -> dict[str, list]:
    seen, out = doc["seen"].get(key, {}), {}
    for k, r, name in done:
        if k == key and name not in seen:
            had = out.pop(name, None)
            made = _made(r.ident)
            out[name] = [r.repo, made, None] if made is not None or had is None else had
    if not seen and (said := doc["names"].get(key)) in out:
        # (By a note of a version that did not say who was there: that one.)
        out[said] = out.pop(said)
    return {**out, **seen}


# Returns: When Haskap's own folder was made, for a place in it (``key``); None for any other, and where nothing says it.
def _top(key: str) -> int | None:
    from harness import paths

    return _born(paths.haskap_home()) if key.startswith(OURS) else None


# Returns: The name of the project in ``folder`` (``key``) when nothing else says one: as ``of``, and another one for a
#   folder that came to a place Haskap's folder was at.
def _own(key: str, done: _Done, folder: str | Path) -> str:
    from harness.runtime import root_move

    real = os.path.realpath(folder)
    if key.startswith(OURS):
        return root_move.relocation_pairs() and next((n for k, _r, n in done if k == key), "") or _spelled(real)
    return _spelled(real, AGAIN) if _under(real, [old for old, _new in root_move.relocation_pairs()]) else _spelled(real)


# Returns: (the earlier place, the name) of the project whose folder ``folder`` is (``key``, where no project was before), as
#   what is at its earlier place now is a link to it; None for none.
def _linked(doc: dict, done: _Done, key: str, folder: str | Path) -> tuple[str, str] | None:
    real, made = os.path.realpath(folder), _born(folder)
    if made is None or key in doc["names"] or key in doc["seen"] or any(k == key for k, _r, _n in done):
        return None
    for k, r, name in reversed(list(done)):
        if k and _made(r.ident) == made and not any(n == name and other != k for other, n in doc["names"].items()) \
                and os.path.realpath(_path(k)) == real != str(_path(k)):
            return k, name
    return None


# Returns: The name of the project in ``folder``, which is not the folder of the one that was there.
def _another(folder: str | Path) -> str:
    return _spelled(os.path.realpath(folder), f"\0{_born(folder)}")


# Notes in ``doc`` (PLACES) that project ``name`` is in ``folder`` (``key``).
def _see(doc: dict, key: str, name: str, folder: str | Path) -> None:
    if (made := _born(folder)) is not None:
        there = doc["seen"].setdefault(key, {})
        there.pop(name, None)
        there[name] = [os.path.realpath(folder), made, *([top] if (top := _top(key)) is not None else [])]


# Returns: When the folder with the ident ``ident`` (``ident``) was made, None where it does not say.
def _made(ident: str) -> int | None:
    made = ident.split(":")[1] if ident.startswith(BORN) else ""
    return int(made) if re.fullmatch(r"-?[0-9]+", made) else None


# Returns: What PLACES calls ``folder``, one that is there: by where it really is.
def _key(folder: str | Path) -> str:
    from harness import paths

    real = os.path.realpath(folder)
    top = "" if paths.layout() == "xdg" else os.path.realpath(paths.haskap_home())
    return OURS + real[len(top) + 1:] if top and _under(real, [top]) else real


# Returns: What PLACES calls the place ``place``, as a run's record or the person names it: no link that is there now is
#   followed, and one in a folder that was Haskap's is the one in its folder now. ``name``: the project's, by the record.
def _key_at(place: str, name: str = "") -> str:
    from harness import paths
    from harness.runtime import root_move

    at = os.path.abspath(place)
    if paths.layout() == "xdg":
        return at
    home = str(paths.haskap_home())
    earlier = [old for old, _new in root_move.relocation_pairs()]
    for top in (home, os.path.realpath(home), *(() if name and name == _spelled(at, AGAIN) else earlier)):
        if _under(at, [top]):
            return OURS + at[len(top) + 1:]
    return at


def _under(at: str, tops: Iterable[str]) -> bool:
    return any(at.startswith((top + "/", top + os.sep)) for top in tops)


# Returns: Where the place is that PLACES calls ``key``.
def _path(key: str) -> Path:
    from harness import paths

    return Path(os.path.realpath(paths.haskap_home()), key.removeprefix(OURS)) if key.startswith(OURS) else Path(key)


# Returns: The folder that is at the place ``key``; None for none, and for a link to one that is elsewhere.
def _there(key: str) -> Path | None:
    at = _path(key)
    return at if os.path.isdir(at) and os.path.realpath(at) == str(at) else None


# Returns: What PLACES says (nothing where there is none yet).
# Errors: NoteUnread when it is there and cannot be read: a run would be given another project's name, and the next note
#   made would lose what it says.
def _places() -> dict[str, dict]:
    file, parts = _homes() / PLACES, {"names": str, "moved": dict, "left": list, "seen": list, "open": list}
    try:
        doc = json.loads(file.read_bytes().decode("utf-8"))
        if isinstance(doc, dict) and {"names"} <= set(doc) <= set(parts):
            doc = {part: doc.get(part, {}) for part in parts}
            if all(isinstance(doc[part], dict) and all(isinstance(v, kind) for v in doc[part].values())
                   for part, kind in parts.items()) \
                    and all(map(_is_move, doc["moved"].values())) \
                    and all(isinstance(n, str) for part in ("left", "open") for names in doc[part].values() for n in names) \
                    and all(isinstance(x, list) and len(x) in (3, 4) and all(isinstance(n, str) for n in x[:2])
                            and all(type(n) is int for n in x[2:]) for seen in doc["seen"].values() for x in seen):
                # (By name, as it is used here.)
                return {**doc, "seen": {key: {name: rest for name, *rest in seen} for key, seen in doc["seen"].items()}}
    except FileNotFoundError:
        return {part: {} for part in parts}
    except (ValueError, RecursionError, OSError):
        pass
    raise NoteUnread("Haskap cannot read {file}. That file says which project is in which folder. No run on a project "
                     "starts without it, as it could be given another project's conversations. Put back a good copy of "
                     "the file, or delete it: projects you moved are new ones to Haskap then.", file=str(file)) from None


# Writes ``doc`` (_places) to where the notes are. (A JSON object would not keep who was last at a place.)
def _note_places(where: Path, doc: dict) -> None:
    seen = {key: [[name, *rest] for name, rest in past.items()] for key, past in doc["seen"].items()}
    _write(where / PLACES, {**doc, "seen": seen})


def _is_move(one) -> bool:
    while isinstance(one, dict) and isinstance(one.get("place"), str) and isinstance(one.get("had"), str):
        if one.get("then") is None:
            return True
        one = one["then"]
    return False


# Returns: ``runs``, the first first, each with what PLACES calls the folder it was started on ("" for none) and the name
#   its project had: what its record says; but in a folder of Haskap's own, where that is only the name of a place that
#   folder had before or has now, what the first run there had.
def _by_place(runs: Iterable[_Ran]) -> list[tuple[str, _Ran, str]]:
    from harness import paths
    from harness.runtime import root_move

    tops: list[str] = []
    if paths.layout() != "xdg":
        home = str(paths.haskap_home())
        tops = list(dict.fromkeys((home, os.path.realpath(home), *(old for old, _new in root_move.relocation_pairs()))))
    ours: dict[str, str] = {}
    out = []
    for r in sorted(runs, key=lambda r: r.started):
        key = _key_at(r.repo, r.project) if r.repo else ""
        name = r.project or _spelled(os.path.abspath(r.repo)) if r.repo else r.project or NONE
        if key.startswith(OURS):
            first = ours.setdefault(key, name)
            if name in {_spelled(os.path.join(top, key.removeprefix(OURS))) for top in tops}:
                name = first
        out.append((key, r, name))
    return out


# Returns: The projects that were at the place ``key`` and are nowhere else now, the one to take first (``folder``'s own, when
#   that was the folder one of them was in; then the one that was there last), without the one that is there now.
def _gone_from(doc: dict, done: _Done, key: str, folder: str | Path) -> list[str]:
    past, made, names, left = _past(doc, done, key), _born(folder), doc["names"], doc["left"].get(key, ())
    at = _there(key)
    now = _now(doc, done, key, at) if at is not None else ""
    used = {n for _k, _r, n in done}
    own = {n for n, known in past.items() if made is not None and known[1] == made}
    # (A name nobody ran under is no project: one made up for what comes there. One that is elsewhere by now is there,
    # but not when this is its very folder and nothing of it is at that place.)
    found = [n for n in dict.fromkeys((*reversed(past), names.get(key, ""), *reversed(left)))
             if n != now and (n in used or n in left) and not (
                 _elsewhere(doc, key, n) if n in own else any(n == other and k != key for k, other in names.items()))]
    return sorted(found, key=lambda n: n not in own)


# Notes that the project that was in folder ``earlier`` is in ``folder`` now, as the person says: what was kept for
#   it is found there from now on. A folder that comes to the earlier place later is another project. (What was
#   kept for ``folder`` itself until now stays, and is found again when the person says ``apart``.) The same folder
#   twice: what is there now, another folder than before, is that project all the same.
# Inputs: only: the name the project in ``folder`` has, when the person was asked about it ("": whichever it has).
# Errors: ValueError, in words for the person, when that cannot be (Changed: the project there is another one now);
#   NoteUnread.
def moved(earlier: str | Path, folder: str | Path, only: str = "") -> None:
    if not os.path.isdir(folder):
        raise ValueError(f"there is no folder {folder}")
    now, done = _key(folder), _Done()
    with _locked() as where:
        doc = _places()
        if only and _now(doc, done, now, folder) != only:
            raise Changed("another project is in that folder now")
        for was in dict.fromkeys((_key_at(str(earlier)), _key(earlier))):
            if was != now and was == doc["moved"].get(now, {}).get("place") and _there(was) is None \
                    and _now(doc, done, now, folder) == doc["names"].get(now):
                # (Said again, and it is so.)
                return
            found = _gone_from(doc, done, was, folder)
            if was == now and was not in doc["left"] and not _asked(doc, done, now, folder):
                found = []
            if found:
                _move(doc, done, was, found[0], now, folder)
                _note_places(where, doc)
                return
    if os.path.isdir(earlier):
        raise ValueError(f"{earlier} is still there, so its project was not moved")
    raise ValueError(f"no run of Haskap's has worked on a project in {earlier}")


# What the person was asked about a folder is not so any more: another project is in it.
class Changed(ValueError):
    pass


# Returns: A name no other project has, for what is or comes at ``key``.
def _made_up(key: str) -> str:
    return _spelled(key, "\0" + secrets.token_hex(16))


# Notes in ``doc`` (PLACES) that project ``name``, which was at the place ``was``, is in ``folder`` (``now``).
def _move(doc: dict, done: _Done, was: str, name: str, now: str, folder: str | Path) -> None:
    names, left, at = doc["names"], name in doc["left"].get(was, ()), _there(was)
    other = _now(doc, done, was, at) if at is not None and was != now else ""
    if was == now:
        had = _now(doc, done, now, folder)
        doc["moved"].pop(now, None)
    else:
        # (Said before to have another project: not any more.)
        _undone(doc, now, folder, done)
        had = names.get(now, "") or (_now(doc, done, now, folder) if now in doc["seen"] else "")
    _forget(doc, "left", name)
    # (Another folder is at its place, or was said to be there: there is no place to give it back to.)
    alone = left or was == now
    doc["moved"][now] = {"place": "" if alone else was, "had": had, "then": None if alone else doc["moved"].pop(was, None)}
    at_was = names.pop(was, None)
    _only(doc, now, name)
    if was != now and at_was is not None:
        names[was] = at_was
    _see(doc, now, name, folder)
    doc["open"].pop(now, None)
    _forget(doc, "open", name)
    if was != now and names.get(was) in (None, name):
        names.pop(was, None)
        names[was] = _made_up(was)
        if other and other != name:
            _only(doc, was, other)
        if at is not None and other:
            _see(doc, was, names[was], at)
    if was in doc["open"] and at is not None and not _gone_from(doc, done, was, at):
        doc["open"].pop(was)


# Notes in ``doc`` (PLACES) that project ``name`` is at the place ``key``, and at no other.
def _only(doc: dict, key: str, name: str) -> None:
    for k in [k for k, n in doc["names"].items() if n == name and k != key]:
        doc["names"][k] = _made_up(k)
        doc["moved"].pop(k, None)
    doc["names"][key] = name


# Takes ``name`` out of every list of ``part`` of ``doc`` (PLACES).
def _forget(doc: dict, part: str, name: str) -> None:
    doc[part] = {k: rest for k, all_ in doc[part].items() if (rest := [n for n in all_ if n != name])}


# Returns: Whether another folder than the one of the project that was there is at ``folder`` (``key``), and nobody said yet
#   whether it is that project all the same.
def _asked(doc: dict, done: _Done, key: str, folder: str | Path) -> bool:
    name, new = _look(doc, done, key, folder)
    return (new or name in doc["open"].get(key, ())) and bool(_gone_from(doc, done, key, folder))


# Notes that the project in ``folder`` is one of its own, not the one the person said it was (``moved``): that one is at
#   the place before again, unless another folder has come there: then ``moved`` with ``folder`` says where it is. Or
#   that what is in ``folder`` is not the project that was at that place before: that one is in no folder then.
# Returns: None when that had not been said and nobody would ask; else (that place, the name of what was kept there since
#   or ""), or ("", "") when another folder is there.
# Inputs: only: as for ``moved``.
# Errors: Changed; NoteUnread.
def apart(folder: str | Path, only: str = "") -> tuple[str, str] | None:
    key, done = _key(folder), _Done()
    with _locked() as where:
        doc = _places()
        if only and _now(doc, done, key, folder) != only:
            raise Changed("another project is in that folder now")
        out = _own_now(doc, done, key, folder)
        if out is not None:
            _note_places(where, doc)
    return out


# Notes in ``doc`` (PLACES) what ``apart`` says of ``folder`` (``key``). Returns: As that.
def _own_now(doc: dict, done: _Done, key: str, folder: str | Path) -> tuple[str, str] | None:
    # (What is asked now is answered first, whatever was said of the folder that was there.)
    if not (os.path.isdir(folder) and _asked(doc, done, key, folder)):
        return _undone(doc, key, folder, done)
    name = _now(doc, done, key, folder)
    doc["moved"].pop(key, None)
    doc["left"][key] = [*reversed(_gone_from(doc, done, key, folder))]
    doc["names"][key] = name
    doc["open"].pop(key, None)
    _see(doc, key, name, folder)
    return "", ""


# Takes back in ``doc`` (PLACES) that the folder ``key`` is the project of another place. Returns: As ``apart``.
def _undone(doc: dict, key: str, folder: str | Path, done: _Done) -> tuple[str, str] | None:
    said = doc["moved"].pop(key, None)
    if said is None:
        return None
    names, was = doc["names"], said["place"]
    name, out = names.pop(key, ""), ("", "")
    there = [r for k, r, n in done if k == was and n == name]
    if (made := _born(folder)) is None or (_past(doc, done, key).get(name) or ["", None])[1] == made:
        # (No run there since says that it is this folder's; nor was it the last one there.)
        rest = {n: known for n, known in doc["seen"].get(key, {}).items() if n != name}
        doc["seen"][key] = {name: [os.path.realpath(folder), 0], **rest}
    if was and _is_back(doc, was, name, there):
        since = names.get(was, "")
        names[was] = name
        # (It is the last one there, whatever ran there since.)
        before = _past(doc, done, was).get(name) or ["", None]
        doc["seen"].setdefault(was, {}).pop(name, None)
        doc["seen"][was][name] = [before[0] or str(_path(was)), before[1] or 0, *(x for x in before[2:] if x is not None)]
        if said["then"] is not None:
            doc["moved"][was] = said["then"]
        out = (str(_path(was)), since if any(n == since for _k, _r, n in done) else "")
    else:
        doc["left"][key] = [*doc["left"].get(key, ()), name]
    # (Its own name may be the one of a project that was there before and is elsewhere now.)
    if said["had"] and said["had"] not in names.values():
        names[key] = said["had"]
    elif _now(doc, done, key, folder) in (*names.values(), *(n for left in doc["left"].values() for n in left)):
        names[key] = _made_up(key)
    return out


# Returns: Whether what is at the place ``key`` is nothing (it may be on a drive that is not connected), or the folder that
#   was there when the runs ``there`` of project ``name`` worked on it, the last one last.
def _is_back(doc: dict, key: str, name: str, there: list[_Ran]) -> bool:
    place = _path(key)
    if not os.path.lexists(place):
        return True
    now = _born(place)
    # (The number of a drive, and on some the one of a folder, is another each time it is connected.)
    made = doc["seen"].get(key, {}).get(name, ["", 0])[1] or (_made(there[-1].ident) if there else None)
    if now is not None and made is not None:
        return made == now
    if now is None or not there:
        return False
    try:
        return now <= datetime.fromisoformat(there[-1].started).timestamp() * 1e9
    except ValueError:
        return False


# Returns: {a place the project in ``folder`` may have been at before: whether it was this very folder}, the last used
#   first: runs worked on a project there, by Haskap's records, it is not there now, and it was this folder or one of
#   the same name; ``folder`` itself when another folder was there. Only the person can say whether it is (``moved``).
# Errors: NoteUnread.
def gone(folder: str | Path) -> dict[str, bool]:
    doc, done = _places(), _Done()
    here, made, what, base = _key(folder), _born(folder), ident(folder), os.path.basename(os.path.realpath(folder))
    asked = _asked(doc, done, here, folder)
    out = {}
    for key in dict.fromkeys(k for k in (*(k for k, _r, _n in reversed(list(done))), *doc["names"], *doc["left"]) if k):
        if key == here and not asked:
            continue
        at = str(_path(key))
        for name in _gone_from(doc, done, key, folder)[:1]:
            if any(n == name and k != key for k, n in doc["names"].items()):
                # (Asked of the place where it was last.)
                continue
            was = [r.ident for k, r, n in done if k == key and n == name][-1:]
            same = made is not None and made in (*map(_made, was), doc["seen"].get(key, {}).get(name, ["", None])[1])
            # (One said to be in no folder now is asked of no more: the person knows that it is not this one.)
            if same or what in was and what or os.path.basename(at) == base and name not in doc["left"].get(key, ()):
                out[at] = same
    return out


# Returns: What the person is told of a place ``gone`` gives for ``folder``, as a saying.
def found(place: str, same: bool, folder: str | Path = "") -> dict:
    if folder and os.path.realpath(folder) == place:
        return saying("Haskap has earlier runs on a project in {place}, but the folder there now is another one. It may be a "
                      "fresh clone or a copy of that project, or another project.", place=place)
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
    return (place, now, found(place, same, now)) if place else None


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
        places = [at.get(n) for n in alike]
        # (Of several that were at one place, one after the other, the start of each one's digest too.)
        out |= {n: f"{out[n]} ({', '.join(x for x in (at.get(n), '' if at.get(n) and places.count(at[n]) == 1 else n.rpartition('-')[2][:6]) if x)})"
                for n in alike}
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
    return _path(next((k for k, v in _places()["names"].items() if v == name), None) or _key_at(repo, name))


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


def _ran_by(doc: dict, copies: tuple[str, ...] = ()) -> _Ran:
    old, repo = _of_before(doc), str(doc.get("repo") or "")
    return _Ran(started=str(doc.get("started") or ""), repo=repo, ident=str(doc.get("repo_ident") or ""),
                project="" if old and repo else str(doc.get("project") or ""), old=old, base=str(doc.get("base") or ""),
                copies=copies)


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
            out.append(_ran_by(doc, tuple(copies)))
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
    done = _Done()
    for record in root.glob(f"*/{run_files.HOST_DIR}/{cli.RUN_FILE}") if root.is_dir() else ():
        doc = run_files.read_json(record)
        name = of_record(doc, done) if isinstance(doc, dict) else None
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


# Returns: The name of the project the run with Haskap's own record ``doc`` (host/run.json) was on; ``done``: for who asks of
#   many.
def of_record(doc: dict, done: _Done | None = None) -> str:
    r = _ran_by(doc)
    # (By the first run there: this one's record may be older than that the project keeps its name.)
    return (done or _Done()).name(r) if r.repo and _key_at(r.repo, r.project).startswith(OURS) else _by_place([r])[0][2]


# Returns: The folder the project is in now that the run with Haskap's own record ``doc`` was on: where that run began, or
#   where it was moved to (``moved``); "" for a run on none, None when nothing is there, or another project.
# Errors: NoteUnread.
def now_in(doc: dict) -> Path | str | None:
    repo = str(doc.get("repo") or "")
    if not repo:
        return ""
    name, places = of_record(doc), _places()
    # (Where the person said that it is; else where it was last, or where the run began.)
    keys = [*(k for k, n in places["names"].items() if n == name), *(k for k, seen in places["seen"].items() if name in seen),
            _key_at(repo, name)]
    for key in dict.fromkeys(keys):
        at = Path(os.path.realpath(_path(key)))
        if at.is_dir() and named(at) == name:
            return at
    return None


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
