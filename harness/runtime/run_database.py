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
#   On Windows it is opened where it is: the folders on the way are held, and cannot be replaced.
# Used by: adapters/goose_adapter/runner.py, adapters/opencode_adapter/own_runs.py; tests/runtime/test_run_database.py.

from __future__ import annotations

import contextlib
import errno
import os
import secrets
import shutil
import sqlite3
import stat
import sys
import time
from collections.abc import Iterator
from pathlib import Path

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


# Returns: All rows ``query`` gives with ``values`` in the SQLite database ``db``. ``wait``: for how many seconds it is
#   tried again when it is locked or changes meanwhile.
# Errors: FileNotFoundError when there is none; sqlite3.OperationalError when it does not have what the query names
#   (a table, a column); Unreadable for all else.
def rows(db: Path, query: str, values: tuple = (), wait: float = 5) -> list[tuple]:
    until, tries, why = time.monotonic() + wait, 0, ""
    while tries < _TRIES or time.monotonic() < until:
        tries += 1
        try:
            left = max(until - time.monotonic(), 0.1)
            got = _in_place(db, query, values, left) if sys.platform == "win32" else _once(db, query, values, left)
            if got is not None:
                return got
            why = "it kept changing"
        except FileNotFoundError:
            raise
        except sqlite3.Error as exc:
            if getattr(exc, "sqlite_errorcode", 0) == sqlite3.SQLITE_ERROR:
                raise
            why = str(exc)
        except OSError as exc:
            why = exc.strerror or str(exc)
        time.sleep(min(0.02 * tries, 0.2))
    raise Unreadable(errno.EIO, f"{db.name} could not be read: {why}")


def _asked(at: Path, query: str, values: tuple, wait: float) -> list[tuple]:
    with contextlib.closing(sqlite3.connect(f"{at.absolute().as_uri()}?mode=ro", uri=True, timeout=wait)) as con:
        con.execute("PRAGMA trusted_schema=OFF")
        return con.execute(query, values).fetchall()


def _in_place(db: Path, query: str, values: tuple, wait: float) -> list[tuple]:
    with anchored.parent_of(db.parent, db.name) as (d, name):
        _there(d, name)
        return _asked(db, query, values, wait)


# Returns: The rows; None when the database changed while they were read.
def _once(db: Path, query: str, values: tuple, wait: float) -> list[tuple] | None:
    with anchored.parent_of(db.parent, db.name) as (d, name):
        was = _there(d, name)
        if abs(time.time() - was.st_mtime) < _TICK:
            return None
        with _room() as (room, r):
            for more in ("", *_BESIDE):
                with contextlib.suppress(FileNotFoundError):
                    _given(d, name + more, r, _NAME + more)
            if not (room / _NAME).exists():
                return None
            head = _head(room)
            failed: sqlite3.Error | None = None
            got: list[tuple] = []
            try:
                got = _asked(room / _NAME, query, values, wait)
            except sqlite3.Error as exc:
                failed = exc
            same = _head(room) == head
        try:
            now = _there(d, name)
        except FileNotFoundError:
            return None
        if not same or _mark(now) != _mark(was):
            return None
        if failed is not None:
            raise failed
        return got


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


# Yields (path, descriptor) of a new folder of Haskap's own, locked for as long as it is used and taken away
#   afterwards; those of readings that were cut off are taken away first.
@contextlib.contextmanager
def _room() -> Iterator[tuple[Path, int]]:
    base = paths.data_dir() / FOLDER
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
