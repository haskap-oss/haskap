# harness/runtime/run_database_change.py
# Purpose: Takes a part of a SQLite database a run made to one of its own (the sessions of one project), gives sessions
#   in such a part other ids, and adds its rows to a database an agent may have open. As when one is read
#   (harness/runtime/run_database.py), a database is never opened where a run can swap it, and never by Haskap's own
#   process: what a run wrote in it (its triggers run at every change) can be built to never end, to use up the memory
#   or the disk, or to find a fault in SQLite. A process of its own does it (run_database_change_worker.py), in a jail
#   on Linux, whose time and memory end. The bounds are far above what a big database on a slow disk needs.
#   What rows are added to is shared with an agent at work, its log and shared memory too, as SQLite needs it: a run can
#   shorten those, and the system then ends only that process.
#   On Windows a database is opened where it is: the folders on the way are held, and cannot be replaced.
# Used by: adapters/_shared/own_sessions.py, adapters/goose_adapter/kept.py, adapters/opencode_adapter/own_runs.py;
#   harness/entries/brought_home.py; tests/runtime/test_run_database.py, tests/entries/test_kept_home_links.py.

from __future__ import annotations

import contextlib
import errno
import json
import os
import shutil
import sqlite3
import subprocess
import sys
import tempfile
import threading
import time
from collections.abc import Callable, Iterable, Iterator
from pathlib import Path

from harness import paths
from harness.runtime import anchored, run_database, run_database_change_worker
from harness.runtime.run_database import FOLDER, Damaged, Unreadable

# The program that does it.
WORKER = Path(run_database_change_worker.__file__).resolve()
# The names of what it works on in Haskap's own folder, and of what is added.
_OUT, _TO = "out.db", "read.db"
# For how many seconds one is copied and cut, or added to, all told.
SECONDS = 900.0
_TRIES = 5
# The worker's last words when it is done.
_DONE = ("done", run_database_change_worker.PARTLY)


# Raised when a row that was to be put in a database was changed there too.
class Clash(OSError):
    pass


# Copies the SQLite database ``source`` to ``to``, a file in a folder of Haskap's own, with only what is of the sessions
#   ``ids``: of each table ``columns`` names, the rows whose column there is one of them ("*": the column of that name
#   in every other table that has it). ``then``: what else is to be done to the copy (SQL statements; one about a table
#   it has not is left out).
# Returns: Those of ``names`` that what is left holds in one of the columns ``holds`` ({table: its column}).
# Errors: as harness.runtime.run_database.rows; there is no ``to`` then.
def only(source: Path, to: Path, columns: dict[str, str], ids: Iterable[str], then: Iterable[str] = (),
         holds: dict[str, str] | None = None, names: Iterable[str] = ()) -> list[str]:
    end, names = time.monotonic() + SECONDS, list(names)
    with _made_at(to) as out:
        _copied(source, out, end)
        got = _changed(to, {"do": "cut", "to": str(out), "columns": columns, "ids": [str(i) for i in ids],
                            "then": list(then), "holds": holds or {}, "names": names}, end, out.parent)
        held = set(got["held"])
        return [n for n in names if n in held]


# Copies the whole SQLite database ``source`` to ``to``, a file in a folder of Haskap's own: one file, with what its log holds.
# Errors: as ``only``.
def whole(source: Path, to: Path) -> None:
    with _made_at(to) as out:
        _copied(source, out, time.monotonic() + SECONDS)


def _copied(source: Path, out: Path, end: float) -> None:
    def copied(at: Path, wait: float) -> bool:
        for more in ("", "-journal", "-wal", "-shm"):
            out.with_name(out.name + more).unlink(missing_ok=True)
        _asked({"do": "copy", "from": str(at), "to": str(out), "wait": wait}, end, out.parent, at.parent,
               ro=run_database.held(at))
        return True

    run_database.reading(source, copied, end, 30)


# Gives the sessions in SQLite database ``db`` (one ``only`` made) whose id is among ``taken`` another one, in every
#   column ``columns`` ({table: its columns, the first its id}, "*": every other table) names one in.
# Errors: OSError when that cannot be done; ``db`` is of no use then.
def renamed(db: Path, taken: Iterable[str], columns: dict[str, tuple[str, ...]]) -> None:
    with _made_at(db, had=True) as out:
        _changed(db, {"do": "rename", "to": str(out), "taken": [str(i) for i in taken], "columns": columns},
                 time.monotonic() + SECONDS, out.parent)


# Yields where the program makes the database ``to`` (``had``: it is there, and is to be changed), and puts it there.
@contextlib.contextmanager
def _made_at(to: Path, had: bool = False) -> Iterator[Path]:
    if sys.platform == "win32":
        yield to
        return
    with run_database.room_of() as (room, r), anchored.parent_of(to.parent, to.name) as (d, name):
        if had:
            try:
                run_database.given(d, name, r, _OUT, time.monotonic() + SECONDS)
            except run_database.Never as exc:
                raise Unreadable(errno.EIO, f"{to.name} cannot be made: {exc}") from None
        yield room / _OUT
        run_database.plain(anchored.lstat_at(r, _OUT), _OUT)
        try:
            os.rename(_OUT, name, src_dir_fd=r, dst_dir_fd=d)
        except OSError as exc:
            if exc.errno != errno.EXDEV:
                raise
            anchored.put_file(room, _OUT, to.parent, to.name)


# Has the program do ``request`` to what is to be the database ``to``.
# Errors: Damaged, Unreadable.
def _changed(to: Path, request: dict, end: float, room: Path) -> dict:
    try:
        return _asked(request, end, room)
    except (sqlite3.Error, run_database.Never, Unreadable) as exc:
        why = getattr(exc, "strerror", None) or str(exc)
        raise (Damaged if isinstance(exc, (Damaged, run_database.Unsound)) else Unreadable)(
            errno.EIO, f"{to.name} cannot be made: {why}") from None


# Has the program do ``request``; it can write in the folders ``rw``, but not in the files ``ro``.
def _asked(request: dict, end: float, *rw: Path, ro: tuple[Path, ...] = ()) -> dict:
    return run_database.answer(WORKER, {**request, "file": _room_for(rw[0])}, end, SECONDS, rw=rw, ro=ro)


# Returns: How long, in bytes, one file may become in ``folder``: half of what is free there.
def _room_for(folder: Path) -> int:
    return shutil.disk_usage(folder).free // 2


# Adds to the SQLite database ``db`` every row of ``extra``, one of Haskap's own, but those it has: its own stay as
#   they are. ``anew``: the tables whose "id" is only a count, which goes on from its own. An agent may be at work in it.
# Errors: OSError when that cannot be done; ``db`` is then as it was.
def add(extra: Path, db: Path, anew: tuple[str, ...] = (), wait: float = 30) -> None:
    _changed_in_place(db, {"do": "add", "extra": str(extra), "anew": anew}, wait)


# Puts in the SQLite database ``db`` what was changed in ``there``, a copy of it made when it was ``was`` (None when it was
#   not there yet), both Haskap's own. ``columns``: as ``only`` has them, whose rows are put in session by session, each as it
#   is there; {} when none is of a session: row by row. What went on in both stays as it is here, and that of ``there`` is one
#   more session, with another id in the columns ``links`` (as ``renamed`` has them), when there are any. ``anew``: as ``add``.
#   An agent may be at work in it.
# Returns: Whether all of it is there now: False when a session went on in both and can have no other id, or a row of one has
#   a key that is taken.
# Errors: Clash when without ``columns`` a row was changed in both, or the two do not have the same tables; OSError when it cannot be done; ``db`` is then as it was.
def join(there: Path, was: Path | None, db: Path, columns: dict[str, str], anew: tuple[str, ...] = (),
         links: dict[str, tuple[str, ...]] | None = None, wait: float = 30) -> bool:
    return _changed_in_place(db, {"do": "join", "there": str(there), "was": str(was or ""), "columns": columns,
                                  "anew": anew, "links": links or {}}, wait) != run_database_change_worker.PARTLY


# Has the worker do ``what`` to the database ``db``, which an agent may have open. Returns: Its last word.
# Errors: as ``join``.
def _changed_in_place(db: Path, what: dict, wait: float) -> str:
    until, tries, why, base = time.monotonic() + wait, 0, "", paths.data_dir() / FOLDER
    while tries < _TRIES or time.monotonic() < until:
        tries += 1
        try:
            with anchored.parent_of(db.parent, db.name) as (d, name):
                run_database.there(d, name)
                if name + "-journal" in anchored.names_at(d):
                    # (A journal names a file SQLite deletes. These agents' databases have a log, and none.)
                    raise anchored.UnsafePath(errno.EINVAL, "a journal is beside it")
                if sys.platform == "win32":
                    why = _told(db, what, wait, lambda: True)
                else:
                    why = _told_beside(d, name, what, wait, base)
            if why in _DONE:
                if base.name != FOLDER:
                    with contextlib.suppress(OSError):
                        base.rmdir()
                return why
        except Clash:
            raise
        except run_database.Never as exc:
            why = str(exc)
            break
        except OSError as exc:
            why = exc.strerror or str(exc)
            if exc.errno == errno.EXDEV:
                # (Its home is on another disk, where the person put it: beside that home, where no run comes.)
                home = Path(anchored._of_home(db)[0])
                base = home.with_name(f".{home.name}-{FOLDER}")
        time.sleep(min(0.02 * tries, 0.2))
    raise OSError(errno.EIO, f"{db.name} cannot be written: {why}")


# Does so to the database ``name`` of the folder open as ``d``, by second names for it, its log and its shared memory.
# Returns: One of _DONE, or why it was not done.
def _told_beside(d: int, name: str, what: dict, wait: float, base: Path) -> str:
    # (The version its header names for writing: 2 with a log.)
    parts = ("", "-wal", "-shm") if anchored.read_at(d, name, 20)[18:19] == b"\2" else ("",)
    for more in parts[1:]:
        # (An agent that opens it from now on takes these: SQLite makes none where one is.)
        with contextlib.suppress(FileExistsError):
            os.close(anchored.create_at(d, name + more))
    with run_database.room_of(base) as (room, r):
        for more in parts:
            os.link(name + more, _TO + more, src_dir_fd=d, dst_dir_fd=r, follow_symlinks=False)
            run_database.plain(anchored.lstat_at(r, _TO + more), name + more)

        def same() -> bool:
            if len(parts) == 1 and f"{_TO}-wal" in anchored.names_at(r):
                # (An agent gave it a log since: what stands beside it here is none of the agent's.)
                return False
            for more in parts:
                try:
                    here, held = anchored.lstat_at(d, name + more), anchored.lstat_at(r, _TO + more)
                except FileNotFoundError:
                    # (The last that had it open took its log away.)
                    return False
                if (here.st_dev, here.st_ino) != (held.st_dev, held.st_ino):
                    return False
            return True

        return _told(room / _TO, what, wait, same)


# Has the program do it to the database ``at``. ``same``: whether what it has open and locked is still what an agent
#   would open; asked before anything is written, again once it is, and before a clash is taken for one.
# Returns: One of _DONE, or why it was not done.
# Errors: harness.runtime.run_database.Never when to try again does not help.
def _told(at: Path, what: dict, wait: float, same: Callable[[], bool]) -> str:
    size = sum(p.stat().st_size for p in (at, at.with_name(at.name + "-wal")) if p.exists())
    request = {**what, "to": str(at), "wait": wait, "cpu": int(2 * SECONDS),
               "file": size + _room_for(at.parent)}
    with tempfile.TemporaryFile() as err, run_database.started(
            WORKER, stdin=subprocess.PIPE, stdout=subprocess.PIPE, stderr=err, rw=(at.parent,),
            ro=tuple(Path(what[k]) for k in ("extra", "there", "was") if what.get(k))) as going:
        assert going.stdin is not None and going.stdout is not None
        late = threading.Event()

        # Tells it ``words`` and returns its next line; it is ended when that takes too long.
        def said(words: str) -> str:
            def over() -> None:
                late.set()
                run_database.ended(going)
            timer = threading.Timer(SECONDS, over)
            timer.start()
            try:
                if words:
                    going.stdin.write(words.encode() + b"\n")
                    going.stdin.flush()
                return going.stdout.readline(1000).decode("utf-8", "replace").strip()
            finally:
                timer.cancel()

        try:
            got = said(json.dumps(request))
            if got == "ready":
                if not same():
                    return run_database_change_worker.GONE
                # (Until it says that it writes, ending it changes nothing; to write takes as long as the disk needs.)
                got = said("go")
                if got == "writing":
                    got = said("")
            if got in ("looked", "written"):
                got = said("there" if same() else "gone")
            if got in _DONE:
                return got
            if got == run_database_change_worker.CLASH:
                raise Clash(errno.EAGAIN, f"{at.name}: {got}")
        except Clash:
            raise
        except OSError as exc:
            got = exc.strerror or str(exc)
        finally:
            with contextlib.suppress(OSError):
                going.stdin.close()
            if not run_database.waited(going, 0 if late.is_set() else wait):
                run_database.ended(going)
        if late.is_set():
            raise run_database.Never(f"it took longer than {SECONDS:g} seconds")
        if why := run_database.unjailed(err):
            raise run_database.Never(why)
        return got or "it was changed meanwhile"
