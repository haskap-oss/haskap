# harness/runtime/run_database.py
# Purpose: Reads a SQLite database a run could be writing in at this moment, or could swap for a link to one of the
#   person's (the sessions an agent keeps in its home). SQLite opens a database, and the files beside it, by name,
#   and those beside it only when the first query comes: whatever is checked before, a run can put a link in the way
#   after it. So it is never opened where it is. The folder it is in is held with no link followed
#   (harness.runtime.anchored); from there the file itself and its log get a second name (a hard link: nothing is
#   copied, however big it is) in a new folder of Haskap's own that no run can reach, and SQLite opens those. Where a
#   file can have no second name (its home is on another disk), it is copied there instead.
#   The shared memory beside a database (-shm) is never taken over: SQLite makes its own from the log. A run could
#   shorten one that Haskap reads, and the system would end Haskap's whole process for it. So the locks a
#   writing agent holds are not seen either, and what was read counts only when the database did not change
#   meanwhile and its log was not begun anew; else it is read again. (What is added to the log meanwhile is no
#   change: it comes after the point the reading goes by.)
#   Rows are added to one the same way (``add``), by a process of its own (run_database_add.py), which shares the log
#   and the shared memory with an agent at work, as SQLite needs it, and which alone ends when a run shortens them.
#   On Windows a database is opened where it is: the folders on the way are held, and cannot be replaced.
# Used by: adapters/_shared/own_sessions.py, adapters/goose_adapter/runner.py, adapters/opencode_adapter/own_runs.py;
#   tests/runtime/test_run_database.py.

from __future__ import annotations

import contextlib
import errno
import os
import secrets
import shutil
import sqlite3
import stat
import subprocess
import sys
import time
from collections.abc import Callable, Iterator
from pathlib import Path
from typing import Any

from harness import paths
from harness.runtime import anchored, file_lock

# The folder in Haskap's data that holds each reading's own folder for as long as it takes.
FOLDER = "session-reads"
# The name a database has there, and what follows it in the names of the files beside it.
_NAME = "read.db"
_BESIDE = ("-wal", "-journal")
# What begins a log anew changes this many of its first bytes (its salts are in them).
_LOG_HEAD = 32
# How old, in seconds, the last change of a database must be for a later one to show in its time.
_TICK = 0.02
# The least number of times a database that changes meanwhile is read.
_TRIES = 5


# The database is there, but could not be read: something keeps changing it, or it is damaged, or no plain file.
class Unreadable(OSError):
    pass


# It is no sound database, or a link or no file stands there, however often it is read.
class Damaged(Unreadable):
    pass


# Returns: All rows ``query`` gives with ``values`` in the SQLite database ``db``. ``wait``: for how many seconds it is
#   tried again when it is locked or changes meanwhile.
# Errors: FileNotFoundError when there is none; sqlite3.OperationalError when it does not have what the query names
#   (a table, a column); Unreadable for all else.
def rows(db: Path, query: str, values: tuple = (), wait: float = 5) -> list[tuple]:
    return reading(db, lambda con: con.execute(query, values).fetchall(), wait)


# Returns: What ``do``, given the SQLite database ``db`` open to be read, returns. It may be called more than once: only
#   what the last call did is of a database that stayed as it was. ``wait`` and errors: as ``rows``; besides, any
#   OSError ``do`` raises counts as a reading that failed.
def reading(db: Path, do: Callable[[sqlite3.Connection], Any], wait: float = 5) -> Any:
    until, tries, why, damaged = time.monotonic() + wait, 0, "", False
    while tries < _TRIES or time.monotonic() < until:
        tries += 1
        try:
            left = max(until - time.monotonic(), 0.1)
            whole, got = _in_place(db, do, left) if sys.platform == "win32" else _once(db, do, left)
            if whole:
                return got
            why, damaged = "it kept changing", False
        except FileNotFoundError:
            raise
        except sqlite3.Error as exc:
            if getattr(exc, "sqlite_errorcode", 0) == sqlite3.SQLITE_ERROR:
                raise
            why, damaged = str(exc), type(exc) is sqlite3.DatabaseError
            if damaged and tries >= _TRIES:
                break
        except OSError as exc:
            why, damaged = exc.strerror or str(exc), isinstance(exc, anchored.UnsafePath)
        time.sleep(min(0.02 * tries, 0.2))
    raise (Damaged if damaged else Unreadable)(errno.EIO, f"{db.name} could not be read: {why}")


def _asked(at: Path, do: Callable[[sqlite3.Connection], Any], wait: float) -> Any:
    with contextlib.closing(sqlite3.connect(f"{at.absolute().as_uri()}?mode=ro", uri=True, timeout=wait)) as con:
        con.execute("PRAGMA trusted_schema=OFF")
        return do(con)


def _in_place(db: Path, do: Callable[[sqlite3.Connection], Any], wait: float) -> tuple[bool, Any]:
    with anchored.parent_of(db.parent, db.name) as (d, name):
        _there(d, name)
        return True, _asked(db, do, wait)


# Returns: (whether the database stayed as it was meanwhile, what ``do`` gave).
def _once(db: Path, do: Callable[[sqlite3.Connection], Any], wait: float) -> tuple[bool, Any]:
    with anchored.parent_of(db.parent, db.name) as (d, name):
        was = _there(d, name)
        if abs(time.time() - was.st_mtime) < _TICK:
            return False, None
        with _room() as (room, r):
            for more in ("", *_BESIDE):
                with contextlib.suppress(FileNotFoundError):
                    _given(d, name + more, r, _NAME + more)
            if not (room / _NAME).exists():
                return False, None
            head = _head(room)
            failed: sqlite3.Error | None = None
            got = None
            try:
                got = _asked(room / _NAME, do, wait)
            except sqlite3.Error as exc:
                failed = exc
            same = _head(room) == head
        try:
            now = _there(d, name)
        except FileNotFoundError:
            return False, None
        if not same or _mark(now) != _mark(was):
            return False, None
        if failed is not None:
            raise failed
        return True, got


# Adds to the SQLite database ``db`` every row of ``extra``, one of Haskap's own, but those it has: its own stay as
#   they are. ``anew``: the tables whose "id" is only a count, which goes on from its own. An agent may be at work in it.
# Errors: OSError when that cannot be done; ``db`` is then as it was.
def add(extra: Path, db: Path, anew: tuple[str, ...] = (), wait: float = 30) -> None:
    until, tries, why, base = time.monotonic() + wait, 0, "", paths.data_dir() / FOLDER
    while tries < _TRIES or time.monotonic() < until:
        tries += 1
        try:
            with anchored.parent_of(db.parent, db.name) as (d, name):
                _there(d, name)
                if name + "-journal" in anchored.names_at(d):
                    # (A journal names a file SQLite deletes. These agents' databases have a log, and none.)
                    raise anchored.UnsafePath(errno.EINVAL, "a journal is beside it")
                if sys.platform == "win32":
                    why = _added(db, extra, anew, wait, lambda: True)
                else:
                    why = _added_beside(d, name, extra, anew, wait, base)
            if not why:
                if base.name != FOLDER:
                    with contextlib.suppress(OSError):
                        base.rmdir()
                return
        except OSError as exc:
            why = exc.strerror or str(exc)
            if exc.errno == errno.EXDEV:
                # (Its home is on another disk, where the person put it: beside that home, where no run comes.)
                home = Path(anchored._of_home(db)[0])
                base = home.with_name(f".{home.name}-{FOLDER}")
        time.sleep(min(0.02 * tries, 0.2))
    raise OSError(errno.EIO, f"{db.name} cannot be written: {why}")


# Does so to the database ``name`` of the folder open as ``d``, by second names for it, its log and its shared memory.
# Returns: "", or why it was not done.
def _added_beside(d: int, name: str, extra: Path, anew: tuple[str, ...], wait: float, base: Path) -> str:
    # (The version its header names for writing: 2 with a log.)
    parts = ("", "-wal", "-shm") if anchored.read_at(d, name, 20)[18:19] == b"\2" else ("",)
    for more in parts[1:]:
        # (An agent that opens it from now on takes these: SQLite makes none where one is.)
        with contextlib.suppress(FileExistsError):
            os.close(anchored.create_at(d, name + more))
    with _room(base) as (room, r):
        for more in parts:
            os.link(name + more, _NAME + more, src_dir_fd=d, dst_dir_fd=r, follow_symlinks=False)
            _plain(anchored.lstat_at(r, _NAME + more), name + more)

        def same() -> bool:
            for more in parts:
                here, held = anchored.lstat_at(d, name + more), anchored.lstat_at(r, _NAME + more)
                if (here.st_dev, here.st_ino) != (held.st_dev, held.st_ino):
                    return False
            return True

        return _added(room / _NAME, extra, anew, wait, same)


# Has run_database_add.py do it to the database ``at``. ``same``: whether what it has open and locked is still what an
#   agent would open; asked before anything is written.
# Returns: "", or why it was not done.
def _added(at: Path, extra: Path, anew: tuple[str, ...], wait: float, same: Callable[[], bool]) -> str:
    argv = [sys.executable, "-I", str(Path(__file__).with_name("run_database_add.py")), str(at), str(extra), str(wait),
            *anew]
    with subprocess.Popen(argv, stdin=subprocess.PIPE, stdout=subprocess.PIPE, stderr=subprocess.DEVNULL,
                          text=True, encoding="utf-8") as going:
        assert going.stdin is not None and going.stdout is not None
        try:
            said = going.stdout.readline().strip()
            if said != "ready":
                return said or "it was changed meanwhile"
            if not same():
                return "it was replaced meanwhile"
            going.stdin.write("go\n")
            going.stdin.flush()
            said = going.stdout.readline().strip()
            return "" if said == "done" else said or "it was changed meanwhile"
        except OSError as exc:
            return exc.strerror or str(exc)
        finally:
            with contextlib.suppress(OSError):
                going.stdin.close()
            if going.poll() is None:
                try:
                    going.wait(wait)
                except subprocess.TimeoutExpired:
                    going.kill()


def _mark(st: os.stat_result) -> tuple[int, ...]:
    return st.st_dev, st.st_ino, st.st_size, st.st_mtime_ns


# Returns: The first bytes of the log in the reading's own folder ``room``, b"" for none.
def _head(room: Path) -> bytes:
    try:
        with open(room / f"{_NAME}-wal", "rb") as fh:
            return fh.read(_LOG_HEAD)
    except FileNotFoundError:
        return b""


# Returns: What the database ``name`` in the folder open as ``d`` is. It is not opened: closing a file takes the locks
#   this process has on it with it.
# Errors: FileNotFoundError for none; anchored.UnsafePath when it, or a file SQLite reads beside it, is no plain file.
def _there(d: int, name: str) -> os.stat_result:
    found = anchored.lstat_at(d, name)
    _plain(found, name)
    for more in (*_BESIDE, "-shm"):
        with contextlib.suppress(FileNotFoundError):
            _plain(anchored.lstat_at(d, name + more), name + more)
    return found


def _plain(st: os.stat_result, name: str) -> None:
    if not stat.S_ISREG(st.st_mode):
        raise anchored.UnsafePath(errno.ELOOP, f"{name} is not a file")


# Gives the file ``name`` of the folder open as ``d`` the name ``to`` in the folder of Haskap's own open as ``r``: the
#   file itself, or a copy where it can have no second name.
# Errors: FileNotFoundError for none; anchored.UnsafePath when it is no plain file.
def _given(d: int, name: str, r: int, to: str) -> None:
    try:
        os.link(name, to, src_dir_fd=d, dst_dir_fd=r, follow_symlinks=False)
    except FileNotFoundError:
        raise
    except (OSError, NotImplementedError):
        # (Another file system, one without hard links, or a system that lets nobody link this file.)
        with os.fdopen(anchored._open_at(d, name), "rb") as src:
            _plain(os.fstat(src.fileno()), name)
            with os.fdopen(anchored.create_at(r, to), "wb") as dst:
                shutil.copyfileobj(src, dst, 1 << 20)
    # (Here no run can change it any more.)
    _plain(anchored.lstat_at(r, to), name)


# Yields (path, descriptor) of a new folder of Haskap's own (in ``base``), locked for as long as it is used and taken away
#   afterwards; those of readings that were cut off are taken away first.
@contextlib.contextmanager
def _room(base: Path | None = None) -> Iterator[tuple[Path, int]]:
    base = base or paths.data_dir() / FOLDER
    file_lock.mkdir_private(base, parents=True, exist_ok=True)
    for left in base.iterdir():
        with contextlib.suppress(OSError):
            fd = _locked(left)
            shutil.rmtree(left, ignore_errors=True)
            os.close(fd)
    while True:
        room = base / secrets.token_hex(8)
        file_lock.mkdir_private(room)
        # (Another reading that tidies up could take the new folder for one left behind.)
        with contextlib.suppress(FileNotFoundError, BlockingIOError):
            fd = _locked(room)
            break
    try:
        yield room, fd
    finally:
        shutil.rmtree(room, ignore_errors=True)
        os.close(fd)


# Returns: The folder ``room``, open and locked: for as long as it is, nobody else takes it away.
# Errors: BlockingIOError when somebody has it; FileNotFoundError when it is gone.
def _locked(room: Path) -> int:
    import fcntl

    fd = anchored.open_anchor(room)
    try:
        fcntl.flock(fd, fcntl.LOCK_EX | fcntl.LOCK_NB)
        os.lstat(room)
    except OSError:
        os.close(fd)
        raise
    return fd
