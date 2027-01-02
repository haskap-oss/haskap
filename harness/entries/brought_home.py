# harness/entries/brought_home.py
# Purpose: What an entry keeps between its runs (harness.entries.homes), sent to another machine for a run there and put
#   back here after it. Other runs, here or on a third machine, keep things in the same home meanwhile, so the home is not
#   made what came back: only what the run there changed is put in it, told by what was sent compared with what came back,
#   never by dates. What came here meanwhile stays:
#   * what the run there made, changed or took away is that here too, where nothing else changed it here;
#   * a file of lines that grew on both sides (a session, a list of them) gets the lines of both;
#   * a JSON file changed on both sides gets each change of both (own_sessions.merged), of one value the one here;
#   * a database (a SQLite file, and LaunchPlan.kept_databases says what is in it) gets the sessions or rows that the run
#     there changed, whoever has it open here (harness.runtime.run_database_change, in a jail); a session that went on on
#     both sides is there twice, where the agent's can have another id;
#   * of anything else changed on both sides, the one here stays and the one from there is kept in FROM, which the run's
#     outcome says. What the run there deleted and another changed here stays.
#   All that came back is there, and was judged (harness.entries.remote, Machine.fetch), before the first file is put in
#   place, each whole or not at all, through no link that a run here could have put in the way (harness.runtime.anchored).
# Used by: harness.entries.remote, harness.machines.placement; tests/entries/test_brought_home.py, test_one_name_here.py.

from __future__ import annotations

import contextlib
import ctypes
import errno
import hashlib
import itertools
import json
import os
import re
import shutil
import sqlite3
import stat
import sys
import tarfile
import tempfile
import time
import unicodedata
from collections.abc import Callable, Iterable, Iterator
from dataclasses import dataclass, field
from pathlib import Path, PurePosixPath
from typing import IO

from adapters._shared import own_sessions
from harness.entries.contract import KeptDatabase
from harness.entries.pack_kept import LOCK, Part
from harness.entries.remote_agent import SKIP
from harness.platform import native
from harness.runtime import (
    anchored,
    file_lock,
    plain_copy,
    run_database,
    run_database_change,
)
from harness.runtime.text_words import named

_PLACES = native.part("places")
# The folder of a home for what could not be put in place, one folder a run.
FROM = "from-machines"
# How often a home that runs here keep changing is packed before a copy of it is sent, and how long after the first time
# the second is, in seconds (then twice as long, ...).
TRIES, PAUSE = 4, 0.3
# The longest JSON file that is put together of both sides, in bytes.
MAX_JSON = 8 << 20
# The most that is added to a file of lines, which is done at once, and the longest file of which a pack joins the parts, in bytes.
MAX_MORE = 64 << 20
# What SQLite keeps beside a database: what was not yet written in it, and its memory of that, which is sent empty (_PLACES.seen)
# and never for a change.
LOGS, SHARED = ("-wal", "-journal"), "-shm"
# What a database is called while it is made ready beside its place (_Back._replaced).
READY = re.compile(r"\.haskap-[0-9a-f]{16}-db")
# The ends of the names of a database and of all that is its own beside it: it goes nowhere without these, nor they without it.
WHOLE = ("", *LOGS, SHARED)
# One thing of a home: what it is ("folder", "link", "file", "program": a file that may be run), how long, and its digest
# (of a link, what it leads to).
Thing = tuple[str, int, str]
# What is no thing that is sent: a pipe, or something on the way that is no folder.
OTHER: Thing = ("other", 0, "")
# How what a file leads to begins that was left out of what came back since this computer takes its name for that of another
# one in it (harness.entries.remote.unpack): nothing that a link can lead to. After it: a number, by which it is in TWINS, a
# folder beside the copies, until it is where the person finds it (a database and what is beside it have one: "3", "3-wal");
# "/"; and that other one's name, of a database's log the database's. Of a link: no number, and what it leads to.
SAME, TWINS = "\0", "twins"


# What was sent of a place in a home: a folder of it, or one file.
@dataclass
class Sent:

    # The home, where it truly is, and the place's name in it ("" for all of it).
    home: Path
    at: str
    # What was sent, and what was here then (the same but for the account keys taken out), by its name in the home.
    was: dict[str, Thing]
    own: dict[str, Thing]
    # What is known of the databases in it, by their names in the home.
    databases: dict[str, KeptDatabase]
    # The entry's home, whose lock is held when things are put back, and where what was sent of the databases and JSON
    # files is, by their names in the home, until the run is over.
    lock: Path
    old: Path
    # What stayed here, by its names in the home; and whose home it is, as a person reads it.
    stayed: frozenset[str] = frozenset()
    name: str = ""
    # {its name in the home: how}, of each file of which only a part was sent.
    parts: dict[str, Part] = field(default_factory=dict)


# Returns: Whether ``thing`` is a file.
def is_file(thing: Thing | None) -> bool:
    return thing is not None and thing[0] in ("file", "program")


# Returns: The home of ``homes`` that ``place`` is in, None for none.
def home_of(place: Path, homes: Iterable[Path]) -> Path | None:
    return next((h for h in homes if place == h or h in place.parents), None)


def _joined(at: str, rel: str) -> str:
    return "/".join(p for p in (at, "" if rel == "." else rel) if p)


# Returns: The database that file ``rel`` is, or is kept beside.
def base_of(rel: str) -> str:
    return next((rel.removesuffix(end) for end in (*LOGS, SHARED) if rel.endswith(end)), rel)


# Takes away of folder ``rel`` of ``home`` what was made ready for a database there by a Haskap that was killed before it was
#   in its place. ``held``: the home's lock is held, so that it is nobody's at work now.
def _swept(home: Path, rel: str, lock: Path, held: bool = False) -> None:
    with contextlib.suppress(OSError):
        left = [n for n in anchored.names_in(home, rel) if READY.fullmatch(n)]
        if not left:
            return
        fd = None if held else anchored.lock_file(lock, LOCK)
        try:
            if fd is not None:
                file_lock.flock(fd, file_lock.LOCK_EX | file_lock.LOCK_NB)
            for name in left:
                anchored.unlink(home, _joined(rel, name))
        finally:
            if fd is not None:
                os.close(fd)


# ---- To the machine

# Returns: (those of ``names``, of files and folders below ``real``, that ``stays`` says stay here, and each other name of
#   such a file (a hard link); {another one of them: the part of it that is sent}). Only a plain file goes in part: a link,
#   a pipe or a folder a run put in its place stays.
def _left(real: Path, names: list[str], stays: Callable[[str], bool | Part]) -> tuple[frozenset[str], dict[str, Part]]:
    said = {r: how is True or not stat.S_ISREG((real / r).lstat().st_mode) or how for r in names if (how := stays(r)) is not False}
    linked = {r: (st.st_dev, st.st_ino) for r in names if stat.S_ISREG((st := (real / r).lstat()).st_mode) and st.st_nlink > 1}
    secret = {linked[r] for r in said if r in linked}
    left = {r for r, how in said.items() if how is True} | {r for r, file in linked.items() if file in secret}
    return frozenset(left), {r: how for r, how in said.items() if r not in left}


# Yields: ``it``, a place as it may be sent, with ``instead`` ({a file in it: the part that is sent}): itself without any, else a
#   copy. ``spool``: where that is meanwhile. (Each is made outside that copy and then put in it as a new file: what a run
#   has there by then, a link to a file of the person's, is never written through.)
@contextlib.contextmanager
def _with(it: Path, instead: dict[str, Part], spool: str | None) -> Iterator[Path]:
    if not instead:
        yield it
        return
    with file_lock.temporary_folder(prefix="hx-some-", dir=spool) as room:
        copy, made = Path(room) / "t", [(rel, part, Path(room) / f"part{n}") for n, (rel, part) in enumerate(instead.items())]
        plain_copy.copy_tree(it, copy, leave_out=[os.fsdecode(n) for n in SKIP])
        for rel, part, new in made:
            part.write(copy / rel, new)
            new.chmod(0o600)
        for rel, _part, new in made:
            anchored.put_file(room, new.name, copy, rel)
        yield copy


# Sends ``place`` of home ``home``. ``pack`` writes a tree to an open file, as an archive, the files it is told empty, and
#   without those it is told to leave out; ``go`` sends that, with the tree's digest. ``without_keys`` gives a place as it
#   may be sent, without account keys (a context manager). ``lock``: the entry's home, whose lock is held when things are put back. ``old``: a folder of Haskap's for as
#   long as the run; ``spool``: where a large file may be meanwhile. ``stays``: whether a file (its name in the home, where
#   it is) stays here, a key or a sign-in that is kept in one, or the part of it that is sent. ``name``: whose home it is.
# Returns: What was sent: the place as it was at one moment, its databases too, whatever runs here write in it meanwhile.
# Errors: OSError, tarfile.TarError when it cannot be read; those of ``go`` and ``without_keys``.
def send(home: Path, place: Path, databases: Iterable[KeptDatabase],
         pack: Callable[[Path, IO[bytes], frozenset[str], frozenset[str]], None],
         go: Callable[[IO[bytes], str], None], without_keys: Callable, lock: Path, old: Path, spool: str | None,
         stays: Callable[[str, Path], bool | Part] = lambda _rel, _at: False, name: str = "") -> Sent:
    at = "" if place == home else place.relative_to(home).as_posix()
    which = {Path(s.db).relative_to(home).as_posix(): s for s in databases if home_of(Path(s.db), [place])}
    for rel in {db.rpartition("/")[0] for db in which}:
        _swept(home, rel, lock)
    for n in range(TRIES + 1):
        last = n == TRIES
        with file_lock.temporary_folder(prefix="hx-home-", dir=spool) as room, tempfile.TemporaryFile(dir=spool) as fh:
            try:
                mark, own, real = _PLACES.mark(place), _PLACES.seen(place)[1], place
                if last:
                    # (Runs here never rest: a copy, each file as it is when its turn comes, and each database whole.)
                    real = Path(room) / "t"
                    dbs = _copied(place, real)
                    here, own = own, _PLACES.seen(real)[1]
                    for one in [db + end for db in dbs for end in ("", *LOGS)]:
                        own.pop(one, None)
                        if one in here:
                            own[one] = here[one]
                left, instead = _left(real, [r for r in own if r != "." and os.path.lexists(real / r)], lambda r: stays(_joined(at, r), real / r))  # noqa: B023 - used at once
                # (The keys are taken out of the parts too.)
                with _with(real, instead, spool) as some, without_keys(some) as it:
                    digest, was = _PLACES.seen(it, list(left))
                    pack(it, fh, frozenset(r for r, v in was.items() if r.endswith(SHARED) and v[1] == 0), left)
                settled = last or _PLACES.mark(place) == mark
            except (OSError, tarfile.TarError):
                if last:
                    raise
                settled = False
            if settled:
                sent = Sent(home, at, {_joined(at, r): v for r, v in was.items()},
                            {_joined(at, r): v for r, v in own.items()}, which, lock, old,
                            frozenset(_joined(at, r) for r in left), name, {_joined(at, r): p for r, p in instead.items()})
                _put_by(fh, sent)
                fh.seek(0)
                go(fh, digest)
                return sent
        time.sleep(PAUSE * 2 ** n)
    raise AssertionError("the last time is always sent")


# Copies ``place`` to ``to``, each database whole, with what is in its log. Returns: Those databases, by their names in it.
# Errors: OSError.
def _copied(place: Path, to: Path) -> list[str]:
    if not place.is_dir():
        plain_copy.copy_file(place.parent, place.name, to)
        return []
    plain_copy.copy_tree(place, to, leave_out=[os.fsdecode(n) for n in SKIP])
    out = []
    for log in sorted(p for p in to.rglob("*-wal") if p.is_file() and not p.is_symlink()):
        db = log.with_name(base_of(log.name))
        rel = db.relative_to(to).as_posix()
        # (One that is no sound database goes as its files are. One that never rests for a moment is not sent torn.)
        with contextlib.suppress(run_database.Damaged, FileNotFoundError):
            run_database_change.whole(place / rel, db)
            out.append(rel)
            for end in (*LOGS, SHARED):
                db.with_name(db.name + end).unlink(missing_ok=True)
    return out


# Keeps in ``sent.old`` what the archive ``fh`` has of those databases, of JSON files (but those an account key was taken
#   out of) and of those of which only a part was sent, by their names in the home.
def _put_by(fh: IO[bytes], sent: Sent) -> None:
    fh.seek(0)
    with tarfile.open(fileobj=fh, mode="r:") as tar:
        for m in tar:
            name = _joined(sent.at, m.name.partition("/")[2])
            is_json = name.endswith(".json") and m.size <= MAX_JSON and sent.was.get(name) == sent.own.get(name)
            if m.isreg() and (is_json or name in sent.parts or base_of(name) in sent.databases):
                to = sent.old / name
                to.parent.mkdir(parents=True, exist_ok=True)
                with tar.extractfile(m) or contextlib.nullcontext() as src, open(to, "wb") as out:
                    shutil.copyfileobj(src, out)


# ---- And back

# Returns: (what the run there made or changed of ``sent``, what it took away), by the names in the home; ``got`` is what
#   came back, without what is in its places ``covered``, which it could not change, and without the links ``left`` out of
#   it (harness.entries.remote.unpack), which it did not take away. What the system here takes for a thing that was sent, "A"
#   for "a", is called as that in ``got`` after this. Errors: OSError.
def changed(got: Path, sent: Sent, covered: Iterable[str] = (), left: Iterable[tuple[str, str]] = ()
            ) -> tuple[list[str], list[str]]:
    home = Names(sent.home)
    out = [_joined(sent.at, rel) for rel, _ in left]
    shut = [*(_joined(sent.at, c) for c in covered), *out, *(r for r in map(home.of, out) if r is not None)]

    def compared() -> tuple[list[str], list[str]]:
        now = {_joined(sent.at, r): v for r, v in _PLACES.seen(got)[1].items()}
        return [r for r, v in now.items() if v != sent.was.get(r)], [r for r in sent.was if r not in now and not _is_in(r, shut)]

    made, gone = compared()
    if gone and any(r not in sent.was for r in made) and _called_as_here(got, sent, gone, home):
        return compared()
    return made, gone


# Calls what is in ``got`` as it was ``sent``, where that is ``gone`` and the system, in ``got`` or in the home, takes what came
#   under another name for it. Returns: Whether there was any. Errors: OSError.
def _called_as_here(got: Path, sent: Sent, gone: list[str], home: Names) -> bool:
    came, start, any_ = Names(got), f"{sent.at}/" if sent.at else "", False
    for r in sorted(r for r in gone if r != sent.at):
        rel = r.removeprefix(start)
        if (db := base_of(rel)) != rel and (is_file(sent.was[r]) and is_file(sent.was.get(start + db))
                                            or came.of(db) == db and is_file(_thing(got, db))):
            # (A database's log is called so with it, never by itself, and nothing else becomes one by its name.)
            continue
        other = came.of(rel) or next((n for n in came.alike(rel) if home.of(start + n) == r), None)
        if other is not None and other != rel and start + other not in sent.was:
            came.rename(other, rel)
            any_ = True
            for end in WHOLE[1:]:
                if came.of(other + end) == other + end and start + other + end not in sent.was and came.of(rel + end) is None:
                    came.rename(other + end, rel + end)
    return any_


# Returns: ``name`` as some systems take it, for which "A" is "a", and an accent written another way or a letter that is not
#   seen is no other one. (What the system here does is asked of it: Names.)
def folded(name: str) -> str:
    if name.isascii():
        return name.lower()
    name = unicodedata.normalize("NFD", unicodedata.normalize("NFD", name).casefold())
    return "".join(c for c in name if unicodedata.category(c) != "Cf" and not "\ufe00" <= c <= "\ufe0f")


# What things in folder ``root`` are called there, where the system may take other names for theirs. A folder is known as it
# was when it was first asked for.
class Names:

    def __init__(self, root: Path) -> None:
        self.root = root
        self._known: dict[str, str | None] = {"": ""}
        self._in: dict[str, tuple[set[str], dict[str, list[str]]]] = {}

    # Returns: What ``rel`` is called; None when nothing is there, or no folder is on the way to it.
    def of(self, rel: str) -> str | None:
        if rel not in self._known:
            self._known[rel] = self._of(*os.path.split(rel)) if os.path.lexists(self.root / rel) else None
        return self._known[rel]

    def _of(self, above: str, name: str) -> str | None:
        if (at := self.of(above)) is None:
            return None
        with contextlib.suppress(OSError):
            folder = self.root / at
            if at and not stat.S_ISDIR(os.lstat(folder).st_mode):
                return None
            names, alike = self._listed(at)
            if name in names:
                return _joined(at, name)
            is_ = os.lstat(folder / name)
            for n in alike.get(folded(name)) or sorted(names):
                with contextlib.suppress(FileNotFoundError):
                    if os.path.samestat(os.lstat(folder / n), is_):
                        return _joined(at, n)
        return None

    # Returns: The names in folder ``at``, also by what some systems take them for. Errors: OSError.
    def _listed(self, at: str) -> tuple[set[str], dict[str, list[str]]]:
        if at not in self._in:
            alike: dict[str, list[str]] = {}
            for n in (names := os.listdir(self.root / at)):
                alike.setdefault(folded(n), []).append(n)
            self._in[at] = set(names), alike
        return self._in[at]

    # Returns: Whether another one has the name of ``rel`` there, or one that is no folder that of a folder on the way to it.
    def is_taken(self, rel: str) -> bool:
        at = rel
        while at and (called := self.of(at)) is None:
            at = os.path.dirname(at)
        return bool(at) and called != at and (at == rel or not stat.S_ISDIR(os.lstat(self.root / called).st_mode))

    # Returns: What is there that some systems take for ``rel``.
    def alike(self, rel: str) -> list[str]:
        above, name = os.path.split(rel)
        with contextlib.suppress(OSError):
            if (at := self.of(above)) is not None and (not at or stat.S_ISDIR(os.lstat(self.root / at).st_mode)):
                return [_joined(at, n) for n in self._listed(at)[1].get(folded(name), ())]
        return []

    # Calls ``rel`` ``new``, another name in the same folder. Errors: OSError.
    def rename(self, rel: str, new: str) -> None:
        (above, name), last = os.path.split(rel), os.path.basename(new)
        # (By a third name: a system that takes the two for one may leave it as it is.)
        spare = self.root / above / os.urandom(8).hex()
        os.rename(self.root / rel, spare)
        os.rename(spare, self.root / above / last)
        names, alike = self._listed(above)
        names.discard(name)
        names.add(last)
        alike[folded(name)] = [n for n in alike[folded(name)] if n != name]
        alike.setdefault(folded(last), []).append(last)
        self._known[_joined(above, last)] = _joined(above, last)


# Gives the files of the person's their own places in copy ``got``, where the system here takes two for one and another that
#   came has it: that one is left out instead. ``left``: what was left out (harness.entries.remote.unpack), and the folders on
#   the way to that are called as here after this; ``here``: the place it is to be put back on, as it was ``sent`` (None: as it
#   is).
# Returns: What is left out now. Errors: OSError.
def mine_first(got: Path, here: Path, left: list[tuple[str, str]], sent: Sent | None) -> list[tuple[str, str]]:
    names, came, out = Names(here), Names(got), []

    def is_here(rel: str) -> bool:
        return names.of(rel) == rel if sent is None else _joined(sent.at, rel) in sent.was

    same: dict[str, list[tuple[str, str, str]]] = {}
    def was_file(rel: str) -> bool:
        return is_here(rel) and is_file(_thing(here, rel) if sent is None else sent.was[_joined(sent.at, rel)])

    for theirs, to in left:
        rel = theirs
        for n in range(1, rel.count("/") + 1):
            parts = rel.split("/")
            if (folder := names.of("/".join(parts[:n]))) is not None:
                rel = "/".join([folder, *parts[n:]])
                if (other := came.of(folder)) not in (None, folder):
                    came.rename(other, folder)
        if kind_of(to) == "same":
            same.setdefault(number_of(to), []).append((theirs, rel, to))
        else:
            out.append((rel, to))
    for number, its in same.items():
        out += _mine(got, came, is_here, was_file, number, its)
    return out


# Has what was left out of copy ``got`` by ``number`` (``its``: its names, what it is called here, what it leads to), a file or
#   a database and what is beside it, change places with what has its name there, where it ``is_here`` (``was_file``: as a file)
#   and the other is not.
# Returns: What is left out now. Errors: OSError.
def _mine(got: Path, came: Names, is_here: Callable[[str], bool], was_file: Callable[[str], bool], number: str,
          its: list[tuple[str, str, str]]) -> list[tuple[str, str]]:
    twins, all_ = got.parent / TWINS, [(rel, to) for _, rel, to in its]
    others = [to.partition("/")[2] for _, _, to in its]
    if not any(is_here(theirs) for theirs, _, _ in its):
        return all_

    def stays(theirs: str, other: str) -> bool:
        return other != theirs and (was_file if end_of(other) != end_of(theirs) else is_here)(other)

    if any(stays(theirs, other) for (theirs, _, _), other in zip(its, others, strict=True)):
        out = []
        for (theirs, rel, to), other in zip(its, others, strict=True):
            # (A log under another name than its database's: where both are here, a system that takes the two for one made it so.)
            if end_of(theirs) and not end_of(other) and was_file(theirs) and was_file(other) and not os.path.lexists(got / rel):
                os.rename(twins / f"{number}{end_of(rel)}", got / rel)
            else:
                out.append((rel, to))
        return out

    def called(theirs: str, rel: str) -> str:
        return _joined(os.path.dirname(theirs), os.path.basename(came.of(rel) or ""))

    left, above = {}, os.path.dirname(its[0][1])
    for (theirs, rel, _), other in zip(its, others, strict=True):
        # (What has the name of its database, what has its own, and what would be beside it then but was not.)
        logs = [] if end_of(rel) else [n for n in (rel + end for end in WHOLE[1:])
                                       if is_file(_thing(got, n)) and not was_file(called(theirs, n))]
        for name, one in ((base_of(rel), other), *((n, called(theirs, n)) for n in (rel, *logs))):
            at = came.of(name)
            if at is None or end_of(one) != end_of(name):
                continue
            above = os.path.dirname(at)
            for end in [""] if end_of(at) or not is_file(_thing(got, at)) else WHOLE:
                if os.path.lexists(got / (at + end)) and (not end or is_file(_thing(got, at + end))):
                    os.rename(got / (at + end), twins / f"{number}x{end_of(one + end)}")
                    left[one + end] = f"{SAME}{number}x{end_of(one + end)}/{base_of(rel)}"
    if not left:
        return all_
    for _, rel, _ in its:
        os.rename(twins / f"{number}{end_of(rel)}", got / above / os.path.basename(rel))
    return list(left.items())


# Puts what the run there ``made`` and took away (``gone``; changed) of ``sent`` in its home, ``got`` as it came back but for
#   the links ``left`` out of it (harness.entries.remote.unpack). A link that was sent and leads out of its place stays here as
#   it is, whatever came back in its stead. A link by which one that is here already would lead out is left out.
# Returns: What the person should know of it, a sentence each.
# Errors: OSError when the disk is full or broken: what came back is in ``got`` still, what was put in place is whole.
def put_back(got: Path, sent: Sent, made: list[str], gone: list[str], name: str, left: Iterable[tuple[str, str]] = ()
             ) -> list[str]:
    name = sent.name or name
    # (What the run there made in the place of what stayed here is no change of that.)
    made = [r for r in made if r not in sent.stayed and sent.stayed.isdisjoint(p.as_posix() for p in PurePosixPath(r).parents)]
    gone = [r for r in gone if r not in sent.parts]
    said = [(kind_of(to), _joined(sent.at, rel), to) for rel, to in left
            if sent.was.get(_joined(sent.at, rel)) != ("link", 0, leads_to(to))]
    back = _Back(got, sent, f"{FROM}/{time.strftime('%Y-%m-%d-%H%M%S')}-{os.urandom(3).hex()}")
    if made or gone:
        own = _own_links(sent)
        held = anchored.lock_file(sent.lock, LOCK)
        try:
            file_lock.flock(held, file_lock.LOCK_EX)
            links = _foreseen(got, sent, made, gone, own)
            # (Nothing that came goes into a link that is left out, and what is in its place here stays.)
            out = [_joined(sent.at, rel) for _, rel, _ in links.left]
            said += [(kind, _joined(sent.at, rel), to) for kind, rel, to in links.left]
            made, gone = ([r for r in all_ if not _is_in(r, out)] for all_ in (made, gone))
            own += [_joined(sent.at, rel) for rel in links.stays]
            kept = {r: _is_in(r, own) for r in (*made, *gone)}
            # (What is new, and here under the name of another, or has that of a link left out for it: that stays, and this is
            # kept beside.)
            names, links_ = Names(sent.home), [_joined(sent.at, rel) for rel, to in left if leads_to(to)]
            twins = {r for r in made if not kept[r] and (r not in sent.was and names.is_taken(r) or _is_in(r, links_))}
            # (What is beside a database that came goes with it.)
            twins = {r for r in twins if not (end_of(r) and is_file(_thing(*back._there(base_of(r)))))}
            for rel in sorted(twins):
                back.twin(rel)
            twins |= {rel + end for rel in twins if is_file(_thing(*back._there(rel))) for end in WHOLE[1:]}
            made = [r for r in made if r not in twins]
            try:
                back.all([r for r in made if not kept[r]], [r for r in gone if not kept[r]])
            finally:
                if links.came or links.before:
                    said += [(kind, _joined(sent.at, rel), to) for kind, rel, to in _PLACES.righted(
                        sent.home, sent.at, links.before, links.came, os.name == "nt")]
            beside, back.beside = back.beside, []
            for rel in (r for r in made if kept[r]):
                is_link = (_thing(*back._there(rel)) or OTHER)[0] == "link"
                if is_link:
                    said.append(("changed", rel, ""))
                else:
                    back._apart(rel)
            said += [*back.left, *back.twins, *(("apart", rel, "") for rel in back.beside),
                     *(("gone", rel, "") for rel in gone if kept[rel])]
        finally:
            os.close(held)
    else:
        beside = []
    said += keep_twins(got, [(_joined(sent.at, rel), to) for rel, to in left], sent.home, back.apart)
    apart = sent.home / back.apart
    out = told(f"{name}'s own folder", dict.fromkeys(said), apart)
    if beside:
        out.append(f"While this run was on the machine, another run changed {some(beside)} of what {name} keeps too. What is here "
                   f"stays as it is; what came from the machine is in {apart}.")
    return out


# What is known of the links of a place before what a run changed is put in it, by their names in the place (places.rs,
# foreseen).
@dataclass
class _Links:

    # Those in the place now, and those that came.
    before: list[tuple[str, str]] = field(default_factory=list)
    came: list[tuple[str, str]] = field(default_factory=list)
    # Those that came and are left out, as told takes them.
    left: list[tuple[str, str, str]] = field(default_factory=list)
    # Those that are here and stay, as others would lead out without them.
    stays: list[str] = field(default_factory=list)


# Returns: That for the place of ``sent``, where ``got`` came back with what was ``made`` in it and without what is ``gone``;
#   ``own``: the links sent that lead out of it. Nothing, when no link was made, changed or taken away.
def _foreseen(got: Path, sent: Sent, made: list[str], gone: list[str], own: list[str]) -> _Links:
    if os.path.islink(got) or not got.is_dir():
        return _Links()
    start = f"{sent.at}/" if sent.at else ""

    def in_place(names: Iterable[str]) -> list[str]:
        return [r.removeprefix(start) for r in names if r != sent.at]

    had, leads_out = _links_of(sent), set(own)
    seen = _PLACES.foreseen(sent.home, sent.at, got, in_place(made), in_place(gone), had,
                            [(rel, to) for rel, to in had if start + rel in leads_out], os.name == "nt")
    return _Links(*seen) if seen else _Links()


# Returns: The links of ``sent`` as they were here: (the name in the place, what it leads to).
def _links_of(sent: Sent) -> list[tuple[str, str]]:
    start = f"{sent.at}/" if sent.at else ""
    return [(rel.removeprefix(start), is_[2]) for rel, is_ in sent.own.items() if is_[0] == "link" and rel != sent.at]


# Returns: Those of them that lead out of the place, by their names in the home.
def _own_links(sent: Sent) -> list[str]:
    return [_joined(sent.at, rel) for rel in _PLACES.leading_out(_links_of(sent), os.name == "nt")]


# Returns: Whether ``rel`` is one of ``places`` or in one.
def _is_in(rel: str, places: Iterable[str]) -> bool:
    return any(rel == p or rel.startswith(p + "/") for p in places)


# Returns: ``names`` for a sentence, the first few of them.
def some(names: Iterable[str]) -> str:
    names = [named(n) for n in dict.fromkeys(names)]
    if len(names) > 6:
        return ", ".join(names[:5]) + f" and {len(names) - 5} more"
    return " and ".join(p for p in (", ".join(names[:-1]), *names[-1:]) if p)


# Returns: What told calls what was left out of a copy, by what it leads to (harness.entries.remote.unpack).
def kind_of(to: str) -> str:
    return "twin" if to.startswith(f"{SAME}/") else "same" if to.startswith(SAME) else "link" if to else "other"


# Returns: What a link that was left out of a copy leads to, of what it is there; "" for what is no link.
def leads_to(to: str) -> str:
    return to.removeprefix(f"{SAME}/") if kind_of(to) in ("twin", "link") else ""


# Returns: Where ``rel`` can be put in folder ``at`` of ``root``, as a name in ``root``: by its name there, or in a folder "2",
#   "3" ... of it where that or a folder on the way to it is taken, also by one that the system takes for it, or where it
#   would be beside a database, or the log of one, that is not its own.
def free_in(root: Path, at: str, rel: str) -> str:
    def is_folder(way: str) -> bool:
        return not os.path.lexists(root / way) or stat.S_ISDIR(os.lstat(root / way).st_mode)

    for n in itertools.count(1):
        name = f"{at}/{rel}" if n == 1 else f"{at}/{n}/{rel}"
        ways = [p.as_posix() for p in PurePosixPath(name).parents if p.is_relative_to(at)]
        its = (os.path.lexists(root / f"{one}{end}") for one in {name, base_of(name)} for end in WHOLE)
        if all(map(is_folder, ways)) and not any(its):
            return name
    raise AssertionError("one of them is free")


# Returns: What a file left out for its name (SAME) is called in TWINS, of what it leads to.
def twin_of(to: str) -> str:
    return to.removeprefix(SAME).partition("/")[0]


# Returns: Its number, which a database and what is beside it have in common.
def number_of(to: str) -> str:
    return twin_of(to).partition("-")[0]


# Returns: What the name of what is beside a database has after that one's; "" of any other file.
def end_of(rel: str) -> str:
    return rel[len(base_of(rel)):]


# Puts the files left out of copy ``got`` for their names (SAME), of those ``left`` out of it, in folder ``at`` of ``root``,
#   each by its name (free_in).
# Returns: What told says of the links in one that is a folder (mine_first): they are left out. Errors: OSError.
def keep_twins(got: Path, left: Iterable[tuple[str, str]], root: Path, at: str) -> list[tuple[str, str, str]]:
    said, places = [], {}
    for rel, to in left:
        if kind_of(to) != "same":
            continue
        number = twin_of(to)
        twin = got.parent / TWINS / number
        # (A database and what is beside it go to one folder.)
        if (its := number_of(to)) not in places:
            places[its] = base_of(free_in(root, at, rel))
        name = places[its] + number.removeprefix(its)
        if not twin.is_dir():
            anchored.put_file(twin.parent, number, root, name)
            continue
        anchored.folder(root, name)
        for p in sorted(twin.rglob("*")):
            inside = p.relative_to(twin).as_posix()
            if p.is_symlink():
                said.append(("twin", f"{rel}/{inside}", ""))
            elif p.is_dir():
                anchored.folder(root, f"{name}/{inside}")
            else:
                anchored.put_file(twin, inside, root, f"{name}/{inside}")
    return said


# Returns: What is ``said`` of what came back to the place that the person knows as ``at``, a sentence for each kind: (what it
#   is, its name there, what it leads to); ``apart``: where what could not be put in place is.
def told(at: str, said: Iterable[tuple[str, str, str]], apart: Path) -> list[str]:
    by: dict[str, list[str]] = {}
    for kind, rel, _ in said:
        by.setdefault(kind, []).append(rel)
    stays = f"lead out of {at}, or others would without them, were there before and stay as they were"
    what = {
        "link": f"Left out of what came back from the machine, since they are links that lead out of {at}: {{names}}.",
        "way": f"Left out of what came back from the machine, since links that are here already would lead out of {at} by them: "
               "{names}.",
        "out": f"These links lead out of {at} now, since the run on the machine changed what was on their way: {{names}}.",
        "gone": f"These links {stays}, though the run took them away on the machine: {{names}}.",
        "changed": f"These links {stays}, though the run made them lead elsewhere on the machine: {{names}}.",
        "apart": f"Links that {stays}. The run on the machine put something in their place, which is in {apart} now: {{names}}. "
                 "You can delete that folder when you do not need it.",
        "same": f"This computer takes their names for the names of others that came back to {at}, \"A\" for \"a\", so these are "
                f"in {apart} instead: {{names}}. You can delete that folder when you do not need it.",
        "twin": f"Left out of what came back from the machine to {at}, since they are links whose names this computer takes for "
                "the names of others that came back, \"A\" for \"a\": {names}.",
        "taken": f"Another program here made something of their names in {at} at the moment they were put there. That stays, and "
                 f"what came back from the machine is in {apart}: {{names}}. You can delete that folder when you do not need it.",
        "both": f"Something here changed these of {at} while the run was on the machine, and the run changed them there too. What "
                f"is here stays; what came back from the machine is in {apart}: {{names}}. You can delete that folder when you "
                "do not need it.",
        "kept": f"Something here changed these of {at} while the run was on the machine, and the run took them away or gave them "
                "other names there. They stay as they are here: {names}.",
        "again": f"Something here took these of {at} away or gave them other names while the run was on the machine, and the run "
                 "changed them there. They are here again, as the run left them: {names}.",
        "keyless": f"Something here took these of {at} away or gave them other names while the run was on the machine, and the run "
                   "changed them there. They are here again, as the run left them, but for an account's key that was in them: it was "
                   "not sent to the machine, and a placeholder can stand in its place. Put the key in again before you use them: "
                   "{names}.",
        "split": f"By their names these of {at} can be a database and its log, which go together only as one side left them. "
                 "Something here changed them while the run was on the machine, and so did the run there. What is here stays; what "
                 f"came back from the machine is in {apart}: {{names}}. You can delete that folder when you do not need it.",
        "commits": f"Something here made commits with Git in {at} while the run was on the machine, and the run made some there. What "
                   "is here stays; the run's are in your repository too, and can be merged by these names: {names}.",
        "index": f"Something here used Git in {at} while the run was on the machine, and the run made commits there. What is staged "
                 "could not be read, so Git still has staged what was there before the run's commits, and the next commit would "
                 "undo them. Run \"git reset\" first, which changes no file of yours, where these are: {names}.",
        "unstaged": f"What something here staged with Git in {at} while the run was on the machine is not staged any more for these "
                    "files, which the run changed there too: {names}.",
        "ours": f"Left out of what came back from the machine to {at}, since they are links and something here changed what has "
                "their names meanwhile: {names}.",
        "late": f"Left out of what came back from the machine, since they are links and another program here made something of "
                f"their names in {at} at that moment: {{names}}.",
        "written": f"These files of {at} stay, though the run took them away on the machine, since what is beside them under their "
                   "names and may be a log of theirs changed here meanwhile: {names}.",
        "log": f"These files of {at} stay, though the run took them away on the machine, since the files they may be the logs of "
               "by their names changed here meanwhile: {names}.",
        "other": f"Left out of what came back from the machine to {at}, since they are no files, folders or links: {{names}}."}
    return [words.format(names=some(by[kind])) for kind, words in what.items() if kind in by]


# Errors: ``exc`` when it is that the disk takes nothing more, which is no fault of what a run left.
def _ours(exc: OSError) -> None:
    if exc.errno in (errno.ENOSPC, errno.EDQUOT, errno.EROFS):
        raise exc


# Returns: What is at ``rel`` in folder ``root`` now, a link as itself; None for nothing.
def _thing(root: Path, rel: str) -> Thing | None:
    try:
        with anchored.parent_of(root, rel) as (d, name):
            st = anchored.lstat_at(d, name)
            if stat.S_ISDIR(st.st_mode):
                return "folder", 0, ""
            if stat.S_ISLNK(st.st_mode):
                return "link", 0, os.readlink(name, dir_fd=d)
            if stat.S_ISREG(st.st_mode):
                with anchored.opened(root, rel) as fh:
                    digest = hashlib.file_digest(fh, "sha256").hexdigest()
                runs = st.st_mode & 0o111 and os.name != "nt"
                return "program" if runs else "file", st.st_size, digest
    except FileNotFoundError:
        return None
    except OSError as exc:
        _ours(exc)
    return OTHER


# Returns: Whether a program has database ``db`` of ``home``, one with a log, open: each holds a lock on a byte of what
#   SQLite keeps beside it. (Haskap itself never opens one where it is, so looking takes no lock from it.)
def _is_open(home: Path, db: str) -> bool:
    there = _thing(home, db + SHARED)
    if there is None or os.name == "nt":
        return there is not None
    import fcntl

    with anchored.parent_of(home, db + SHARED) as (d, name):
        fd = os.open(name, os.O_RDWR | os.O_NOFOLLOW | os.O_NONBLOCK | os.O_CLOEXEC, dir_fd=d)
    try:
        fcntl.lockf(fd, fcntl.LOCK_EX | fcntl.LOCK_NB, 1, 128)
        return False
    except OSError:
        return True
    finally:
        os.close(fd)


# Where SQLite locks a database's own file: some of these bytes for each program that reads it or has it open with a log, all
#   of them for one that changes it.
_LOCKED_AT, _LOCKED = 0x40000000, 512


# Holds database ``db`` of ``home``, ``was`` when it was looked at, while it is replaced or taken away: nobody can read it or
#   write in it meanwhile. Yields: Whether that could be: nobody has it open, and it is as it was. Once it is gone from its
#   name, a program that had opened it there just before finds no database in it and says so, where it would write in a file
#   without a name.
@contextlib.contextmanager
def _held(home: Path, db: str, was: Thing) -> Iterator[bool]:
    if _is_open(home, db):
        yield False
        return
    fd = None
    if os.name != "nt" and was[0] in ("file", "program"):
        with anchored.parent_of(home, db) as (d, name), contextlib.suppress(PermissionError):
            # (One that cannot be written is written by nobody else either.)
            fd = os.open(name, os.O_RDWR | os.O_NOFOLLOW | os.O_NONBLOCK | os.O_CLOEXEC, dir_fd=d)
    if fd is None:
        yield True
        return
    import fcntl

    try:
        try:
            fcntl.lockf(fd, fcntl.LOCK_EX | fcntl.LOCK_NB, _LOCKED, _LOCKED_AT)
        except OSError:
            yield False
            return
        # (Read here: the lock goes as soon as any other descriptor of it is closed.)
        digest, size = hashlib.sha256(), 0
        while data := os.pread(fd, 1 << 20, size):
            digest.update(data)
            size += len(data)
        yield (size, digest.hexdigest()) == was[1:]
        if os.fstat(fd).st_nlink == 0:
            os.pwrite(fd, bytes(16), 0)
    finally:
        os.close(fd)


@dataclass
class _Back:

    got: Path
    sent: Sent
    # The folder of the home for what cannot be put in place, and what is in it.
    apart: str
    beside: list[str] = field(default_factory=list)
    # Links that may not be in it either: from there they would lead out of the home; as told takes them.
    left: list[tuple[str, str, str]] = field(default_factory=list)
    # What was kept in it for its name, as told takes it.
    twins: list[tuple[str, str, str]] = field(default_factory=list)
    # The files that were kept in it with all that may be one database with them by its name.
    whole: set[str] = field(default_factory=set)
    _names: Names | None = None

    @property
    def home(self) -> Path:
        return self.sent.home

    # Returns: What the thing at ``rel`` in the home is called there: another one may be there that the system takes for it.
    def _called(self, rel: str) -> str | None:
        if self._names is None or self._names.of(rel) is None:
            self._names = Names(self.home)
        return self._names.of(rel)

    # Returns: Whether ``rel`` was no file when it was sent.
    def _is_new(self, rel: str) -> bool:
        return not is_file(self.sent.was.get(rel))

    # Returns: Whether another thing has the name of ``rel`` here.
    def _is_another(self, rel: str) -> bool:
        return self._called(rel) not in (None, rel)

    # Keeps ``rel``, whose name another one has here, in the folder for that; of a folder, what is in it is looked at by itself.
    def twin(self, rel: str) -> None:
        if (is_ := _thing(*self._there(rel))) is None or is_[0] == "folder":
            return
        beside, self.beside = self.beside, []
        self._apart(rel)
        self.twins += [("same", name, "") for name in self.beside]
        self.beside = beside

    # Returns: Where ``rel`` of the home is in what came back: (a folder, a name in it).
    def _there(self, rel: str) -> tuple[Path, str]:
        if rel == self.sent.at:
            return self.got.parent, self.got.name
        return self.got, rel.removeprefix(self.sent.at + "/") if self.sent.at else rel

    def all(self, made: list[str], gone: list[str]) -> None:
        dbs = self._databases(made, gone)
        for db in sorted(dbs):
            if any(db + end in names for end in ("", *LOGS) for names in (made, gone)):
                self._tried(db, self._database)
        rest = [r for r in made if base_of(r) not in dbs]
        # (A file where a folder was: once what was in that is gone.)
        late = [r for r in sorted(rest) if not self._tried(r, self._part if r in self.sent.parts else self._file)]
        for rel in sorted((r for r in gone if base_of(r) not in dbs), reverse=True):
            with contextlib.suppress(FileNotFoundError, anchored.UnsafePath):
                self._gone(rel)
        for rel in late:
            self._tried(rel, lambda r: self._file(r, last=True))

    # Returns: The databases among what was made, changed and taken away.
    def _databases(self, made: list[str], gone: list[str]) -> set[str]:
        out, there = set(), {*made, *self.sent.was}
        for rel in (*made, *gone):
            db = base_of(rel)
            if db in self.sent.databases or db != rel and db in there and self._is_database(db):
                out.add(db)
            elif self._is_database(rel):
                out.add(rel)
        return out

    # Returns: Whether ``rel``, as it came back or as it is here, is a database by its first bytes. (Its name says nothing:
    #   "trade" and "trade-journal" may be two files of their own. An empty one or one that is encrypted does not say so: it is
    #   taken for any other file, which goes nowhere without what may be its log, nor that without it: _is_parted.)
    def _is_database(self, rel: str) -> bool:
        for root, at in (self._there(rel), (self.home, rel)):
            with contextlib.suppress(OSError), anchored.opened(root, at) as fh:
                if fh.read(16) == b"SQLite format 3\0":
                    return True
        return False

    # Returns: Whether what may be one database with file ``rel`` by its name is neither here as it was sent nor as it came back: if
    #   it is one, what is in the log is lost without the file as it is, and the file is broken by a log that is not its own.
    def _is_parted(self, rel: str) -> bool:
        db = base_of(rel)
        for name in (db + end for end in LOGS if db + end != rel):
            if is_file(it := _thing(self.home, name)) and it not in (self.sent.own.get(name), _thing(*self._there(name))):
                return True
        if rel == db:
            return False
        # (A log goes beside the file it came with, which was put there before it, and beside no other.)
        here, came = _thing(self.home, db), _thing(*self._there(db))
        if is_file(came):
            return here != came and (here is None or is_file(here))
        return is_file(here) and here != self.sent.own.get(db)

    # Has ``do`` put ``rel`` in place, or keeps it beside. Returns: What ``do`` gave; True when it could not.
    def _tried(self, rel: str, do: Callable[[str], bool]) -> bool:
        try:
            return do(rel)
        except (OSError, ValueError, sqlite3.Error) as exc:
            if isinstance(exc, OSError):
                _ours(exc)
            self._apart(rel)
            return True

    # Keeps file or link ``rel`` as it came back (a database with its log) in the folder for that.
    def _apart(self, rel: str) -> None:
        to = free_in(self.home, self.apart, rel)
        for end in WHOLE:
            name = rel + end
            root, at = self._there(name)
            if end == SHARED and ((thing := _thing(root, at)) is None or not thing[1] or self._is_database(rel)):
                # (What SQLite shares of a database it makes anew.)
                continue
            if (thing := _thing(root, at)) is not None and thing[0] in ("file", "program"):
                anchored.put_file(root, at, self.home, to + end)
                if name == rel:
                    self.beside.append(rel)
            elif thing is not None and thing[0] == "link" \
                    and _PLACES.leading_out([(to + end, thing[2])], os.name == "nt"):
                self.left.append(("link", name, thing[2]))
            elif thing is not None and thing[0] == "link":
                with anchored.own_way(self.home, to + end) as (d, last):
                    anchored.symlink_at(d, last, thing[2])
                self.beside.append(name)

    # Keeps file ``rel`` as it came back in the folder for that, with all that came of what may be one database with it by its
    #   name, each once.
    def _with_its_own(self, rel: str) -> None:
        db = base_of(rel)
        if rel != db and db not in self.whole and (
                not is_file(_thing(*self._there(db))) or rel.endswith(SHARED) and not self._is_parted(rel)):
            self._apart(rel)
            return
        if db not in self.whole:
            beside, self.beside = self.beside, []
            self._apart(db)
            self.beside = [*beside, db] if rel == db else beside
            self.whole.add(db)
        if rel != db:
            self.left += [("split", db, ""), ("split", rel, "")]

    # Puts ``rel``, no database, in its place.
    # Returns: False when something is in the way that may be gone in a moment (not when this is the ``last`` time).
    def _file(self, rel: str, last: bool = False) -> bool:
        root, at = self._there(rel)
        new, here, had = _thing(root, at), _thing(self.home, rel), self.sent.own.get(rel)
        if new is None or here == new:
            return True
        # (Also what is of no database that came, but would be beside one here.)
        if here is not None and self._is_another(rel) or end_of(rel) and self._is_new(rel) and not is_file(
                _thing(*self._there(base_of(rel)))) and is_file(_thing(self.home, base_of(rel))):
            if not last:
                # (That one may be gone in a moment.)
                return False
            self.twin(rel)
            return True
        free = here in (None, had) and not (is_file(new) and self._is_parted(rel))
        if had is not None and here is not None and had[0] == here[0] == new[0] and new[0] in ("file", "program") \
                and self._lines(rel, had, here, new):
            # (Also where nothing else changed it: a run here may have it open to go on with.)
            return True
        if here == ("folder", 0, "") and not last:
            return False
        if not free and new[0] != "folder":
            return here is not None and self._both(rel, had, here, new) or self._with_its_own(rel) is None
        if here is None and is_file(had) and had != self.sent.was.get(rel) and is_file(new):
            # (A key was taken out of it, and is put in again only from the file that is here.)
            self.left.append(("keyless", rel, ""))
        # (A link on the way that another run made here is no way for it.)
        with contextlib.suppress(FileNotFoundError), anchored.parent_of(self.home, rel):
            pass
        # (What another run has put there since it was looked at, or in the folder that is there, is never taken away: then
        # this cannot be put there, and is kept beside.)
        if here is not None and (new[0] == "link" or "folder" in (here[0], new[0])):
            self._gone(rel)
        if new[0] == "folder":
            if free:
                anchored.folder(self.home, rel)
        elif new[0] == "link":
            with anchored.own_way(self.home, rel) as (d, name):
                anchored.symlink_at(d, name, new[2])
        else:
            anchored.put_file(root, at, self.home, rel)
        return True

    # Has the pack put what the run there did of ``rel``, of which it had only a part, in the one here, or keeps it beside.
    def _part(self, rel: str) -> bool:
        joined, (root, at), here = self.sent.parts[rel].joined, self._there(rel), _thing(self.home, rel)
        if here is not None and here[0] not in ("file", "program"):
            joined = None
        was, there = anchored.read_bytes(self.sent.old, rel), anchored.read_bytes(root, at, MAX_MORE + 1)
        if joined is None or was is None or there is None or len(there) > MAX_MORE or not joined(self.home / rel, was, there):
            self._apart(rel)
        return True

    # Puts file ``rel``, changed on both sides, together of both. Returns: Whether that could be done.
    def _both(self, rel: str, had: Thing | None, here: Thing, new: Thing) -> bool:
        if here[0] not in ("file", "program") or new[0] not in ("file", "program"):
            return False
        return self._json(rel) if rel.endswith(".json") else self._lines(rel, had, here, new)

    # Gives file of lines ``rel`` those that the run there added at its end. Returns: False when that is not what it did.
    def _lines(self, rel: str, had: Thing | None, here: Thing, new: Thing) -> bool:
        size = had[1] if had is not None and had[0] in ("file", "program") else 0
        if had is None and not rel.endswith(".jsonl") or had is not None and min(here[1], new[1]) < size \
                or new[1] - size > MAX_MORE:
            return False
        root, at = self._there(rel)
        with anchored.opened(root, at) as there, anchored.opened(self.home, rel) as mine:
            if size and not (_begins(there, size) == _begins(mine, size) == had[2] and _ends(there, size)):
                return False
            there.seek(size)
            more = there.read()
            # (A line that is being written here at this moment is waited for.)
            for _ in range(20):
                if whole := _ends(mine, os.fstat(mine.fileno()).st_size):
                    break
                time.sleep(0.1)
        if not whole or b"\0" in more:
            return False
        anchored.append(self.home, rel, more if more.endswith(b"\n") or not more else more + b"\n")
        return True

    def _json(self, rel: str) -> bool:
        root, at = self._there(rel)
        was, mine = anchored.read_bytes(self.sent.old, rel), anchored.read_bytes(root, at, MAX_JSON + 1) or b""
        if was is None and rel in self.sent.was or len(mine) > MAX_JSON:
            return False

        def put(now: bytes) -> bytes:
            if len(now) > MAX_JSON:
                raise ValueError("too long")
            there, here = json.loads(mine), json.loads(now)
            if not isinstance(here, dict | list) or type(here) is not type(there):
                raise ValueError("no two of a kind")
            out = own_sessions.merged(json.loads(was) if was else None, here, there)
            return json.dumps(out, ensure_ascii=False, indent=2 if b"\n" in now.strip() else None).encode("utf-8", "surrogatepass")

        try:
            anchored.rewrite(self.home, rel, put, mode=0o600)
        except (ValueError, RecursionError):
            return False
        return True

    # Takes ``rel`` away where it is as it was when it was sent; a folder only when nothing is in it.
    def _gone(self, rel: str) -> None:
        here = _thing(self.home, rel)
        if here is None or here != self.sent.own.get(rel) or self._called(rel) != rel:
            return
        if is_file(here) and self._is_parted(rel):
            self.left.append(("written" if rel == base_of(rel) else "log", rel, ""))
            return
        if here[0] != "folder":
            anchored.unlink(self.home, rel)
            return
        try:
            anchored.rmdir(self.home, rel)
        except OSError as exc:
            _ours(exc)

    # Puts database ``db`` in its place, or what the run there did of it in the one here.
    def _database(self, db: str) -> bool:
        root, at = self._there(db)
        new = [_thing(root, at + end) for end in ("", *LOGS)]
        here = [_thing(self.home, db + end) for end in ("", *LOGS)]
        free = here == [self.sent.own.get(db + end) for end in ("", *LOGS)]
        how, part = self.sent.databases.get(db), self.sent.parts.get(db)
        if how is None and part is not None and part.columns is not None:
            # (An agent's pack keeps it: the agent says nothing of it.)
            how = KeptDatabase(self.home / db, part.columns)
        if new[0] is None:
            if part is not None:
                return True
            # (One that somebody has open here stays: what they write then would be in a file without a name.)
            if free and here[0] is not None:
                with _held(self.home, db, here[0]) as held:
                    if held and self._logs(db) == here[1:]:
                        self._alone(db)
                        anchored.unlink(self.home, db)
            # (What the run there left of it is like any other file where it is gone, and else kept beside.)
            is_gone = _thing(self.home, db) is None
            for end, it in zip(LOGS, new[1:], strict=True):
                if it is not None and it != self.sent.was.get(db + end):
                    self._file(db + end) if is_gone else self._apart(db + end)
            return True
        if here == new:
            return True
        if self._is_new(db) and any(self._is_another(db + end) for end in WHOLE):
            self.twin(db)
            return True
        # (One that somebody has open here is not replaced: what they write then would be in a file without a name.)
        if part is None and (here[0] is None or free) and self._replaced(root, at, any(new[1:]), db, here):
            return True
        if how is None:
            self._apart(db)
            return True
        with file_lock.temporary_folder(prefix="hx-home-", dir=self.sent.old) as room:
            there, was = Path(room) / "there.db", None
            run_database_change.whole(root / at, there)
            if (self.sent.old / db).is_file():
                was = Path(room) / "was.db"
                run_database_change.whole(self.sent.old / db, was)
            if not run_database_change.join(there, was, self.home / db, how.columns, how.counted, how.links) and not how.files:
                self._apart(db)
        return True

    # Puts ``at`` in ``root``, a database (``logged``: with its log beside it), in the place of ``db``, which ``here`` was with
    #   its logs. Returns: False, and nothing is changed, when somebody has it open or it is another by now.
    def _replaced(self, root: Path, at: str, logged: bool, db: str, here: list[Thing | None]) -> bool:
        with file_lock.temporary_folder(prefix="hx-home-", dir=self.sent.old) as room:
            if logged:
                run_database_change.whole(root / at, Path(room) / "whole")
                root, at = Path(room), "whole"
            above = db.rpartition("/")[0]
            _swept(self.home, above, self.sent.lock, held=True)
            ready = _joined(above, f".haskap-{os.urandom(8).hex()}-db")
            anchored.put_file(root, at, self.home, ready)
            try:
                with contextlib.nullcontext(True) if here[0] is None else _held(self.home, db, here[0]) as held, \
                        anchored.parent_of(self.home, db) as (d, name):
                    if not held or self._logs(db) != here[1:]:
                        return False
                    new = ready.rpartition("/")[2]
                    if here[0] is None:
                        # (One that was made here a moment ago stays; a log without its database is of no use to it.)
                        if any(here[1:]):
                            self._alone(db)
                        try:
                            os.link(new, name, src_dir_fd=d, dst_dir_fd=d, follow_symlinks=False)
                            return True
                        except (OSError, NotImplementedError):
                            # (A disk that gives no file a second name says so in many ways. A full one fails below too.)
                            return _only_there(d, new, name)
                    self._alone(db)
                    os.replace(new, name, src_dir_fd=d, dst_dir_fd=d)
            except FileExistsError:
                return False
            finally:
                # (Not there any more, unless a folder is in its place.)
                anchored.unlink(self.home, ready)
        return True

    def _logs(self, db: str) -> list[Thing | None]:
        return [_thing(self.home, db + end) for end in LOGS]

    # Takes away what SQLite kept beside database ``db`` here.
    def _alone(self, db: str) -> None:
        for end in (SHARED, *LOGS):
            anchored.unlink(self.home, db + end)


# Renames ``new`` to ``name`` in the folder open as ``d``, where nothing is of that name. Returns: False when something is.
# Errors: OSError.
def _only_there(d: int, new: str, name: str) -> bool:
    call, flag = {"linux": ("renameat2", 1), "darwin": ("renameatx_np", 4)}.get(sys.platform, ("", 0))
    try:
        rename = getattr(ctypes.CDLL(None, use_errno=True), call) if call else None
    except (AttributeError, OSError):
        rename = None
    if rename is not None:
        if rename(d, os.fsencode(new), d, os.fsencode(name), ctypes.c_uint(flag)) == 0:
            return True
        if ctypes.get_errno() == errno.EEXIST:
            return False
    # (This system, or its disk, cannot do both in one step.)
    if name in anchored.names_at(d):
        return False
    os.replace(new, name, src_dir_fd=d, dst_dir_fd=d)
    return True


# Returns: The digest of the first ``size`` bytes of ``file``.
def _begins(file: IO[bytes], size: int) -> str:
    digest = hashlib.sha256()
    file.seek(0)
    while size and (data := file.read(min(size, 1 << 20))):
        digest.update(data)
        size -= len(data)
    return digest.hexdigest()


# Returns: Whether the first ``size`` bytes of ``file`` are whole lines.
def _ends(file: IO[bytes], size: int) -> bool:
    file.seek(max(size - 1, 0))
    return not size or file.read(1) == b"\n"
