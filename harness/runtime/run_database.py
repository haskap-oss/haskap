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
#   What a run made can also be built to never end, or to use up the memory or the disk. So the table that is read
#   must be a plain one (a view, a virtual table and a column that is worked out as it is read run what the run wrote
#   in them), only as many rows are fetched as are asked for, and a value's length, what is copied and the time it all
#   takes have an end, far above what a big database on a slow disk needs. Which of them it was is said.
#   On Windows it is opened where it is: the folders on the way are held, and cannot be replaced.
# Used by: adapters/goose_adapter/runner.py, adapters/opencode_adapter/own_runs.py; tests/runtime/test_run_database.py.

from __future__ import annotations

import contextlib
import errno
import os
import re
import secrets
import shutil
import sqlite3
import stat
import sys
import time
from collections.abc import Iterator
from pathlib import Path
from typing import BinaryIO, NamedTuple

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
# For how many seconds one is read, all told.
SECONDS = 120.0
# How long, in bytes, a value or row of it may be.
LONGEST = 100_000_000
# How much of one that can have no second name is copied, in bytes (and never more than half of what is free).
COPIED = 4 << 30


# The database is there, but could not be read: something keeps changing it, or it is damaged, or no plain file.
class Unreadable(OSError):
    pass


# It cannot be read, and trying again does not help.
class _Never(Exception):
    pass


# What one reading asks: ``most`` rows of ``query`` with ``values``, which reads the table ``of``; ``end``: when it is
#   given up (time.monotonic()).
class _Question(NamedTuple):
    of: str
    query: str
    values: tuple
    most: int
    end: float


# Returns: The first ``most`` rows ``query`` gives with ``values`` in the SQLite database ``db``; it reads the table
#   ``of``, and no other. ``wait``: for how many seconds it is tried again when it is locked or changes meanwhile.
# Errors: FileNotFoundError when there is none; sqlite3.OperationalError when it does not have what the query names
#   (a table, a column); Unreadable for all else.
def rows(db: Path, of: str, query: str, values: tuple = (), most: int = 1, wait: float = 5) -> list[tuple]:
    start, tries, why = time.monotonic(), 0, ""
    until, ask = start + wait, _Question(of, query, values, most, start + SECONDS)
    while tries < _TRIES or time.monotonic() < until:
        tries += 1
        try:
            left = max(until - time.monotonic(), 0.1)
            got = _in_place(db, ask, left) if sys.platform == "win32" else _once(db, ask, left)
            if got is not None:
                return got
            why = "it kept changing"
        except FileNotFoundError:
            raise
        except (_Never, anchored.UnsafePath) as exc:
            why = getattr(exc, "strerror", None) or str(exc)
            break
        except sqlite3.Error as exc:
            why, code = str(exc), getattr(exc, "sqlite_errorcode", 0)
            if code == sqlite3.SQLITE_ERROR:
                raise
            if code == sqlite3.SQLITE_INTERRUPT:
                why = _late()
                break
            if code == sqlite3.SQLITE_TOOBIG:
                why = f"a value in it is longer than {LONGEST // 1_000_000} MB"
                break
            if code == sqlite3.SQLITE_READONLY_ROLLBACK:
                # (Or a copy was made while the agent wrote: that is over in a moment.)
                why = "the agent was cut off while it wrote in it, and repairs it when it next starts"
                if tries >= _TRIES:
                    break
        except OSError as exc:
            why = exc.strerror or str(exc)
        time.sleep(min(0.02 * tries, 0.2))
    raise Unreadable(errno.EIO, f"{db.name} could not be read: {why}")


def _late() -> str:
    return f"it took longer than {SECONDS:g} seconds"


def _asked(at: Path, ask: _Question, wait: float) -> list[tuple]:
    with contextlib.closing(sqlite3.connect(f"{at.absolute().as_uri()}?mode=ro", uri=True, timeout=wait)) as con:
        con.setlimit(sqlite3.SQLITE_LIMIT_LENGTH, LONGEST)
        con.set_progress_handler(lambda: time.monotonic() > ask.end, 2000)
        con.execute("PRAGMA trusted_schema=OFF")
        _plain_table(con, ask)
        return con.execute(ask.query, ask.values).fetchmany(ask.most)


# Errors: _Never when what the question reads is no table that only holds what was written in it.
def _plain_table(con: sqlite3.Connection, ask: _Question) -> None:
    found = con.execute("SELECT type, substr(sql, 1, 13) FROM sqlite_master WHERE name = ? COLLATE NOCASE AND type IN "
                        "('table', 'view')", (ask.of,)).fetchone()
    if found is None:
        return
    # (SQLite writes these words so itself, whatever the statement was.)
    plain = found == ("table", "CREATE TABLE ")
    # (2: a column worked out as it is read.)
    if not plain or any(c[6] == 2 and re.search(rf"\b{re.escape(str(c[1]))}\b", ask.query, re.IGNORECASE)
                        for c in con.execute(f"PRAGMA table_xinfo({ask.of})")):
        raise _Never(f"{ask.of} in it is not a plain table")


def _in_place(db: Path, ask: _Question, wait: float) -> list[tuple]:
    with anchored.parent_of(db.parent, db.name) as (d, name):
        _there(d, name)
        return _asked(db, ask, wait)


# Returns: The rows; None when the database changed while they were read.
def _once(db: Path, ask: _Question, wait: float) -> list[tuple] | None:
    with anchored.parent_of(db.parent, db.name) as (d, name):
        was = _there(d, name)
        if abs(time.time() - was.st_mtime) < _TICK:
            return None
        with _room() as (room, r):
            for more in ("", *_BESIDE):
                with contextlib.suppress(FileNotFoundError):
                    _given(d, name + more, r, _NAME + more, ask.end)
            if not (room / _NAME).exists():
                return None
            head = _head(room)
            failed: sqlite3.Error | None = None
            got: list[tuple] = []
            try:
                got = _asked(room / _NAME, ask, wait)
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
# Errors: FileNotFoundError for none; anchored.UnsafePath when it is no plain file; _Never when it cannot be given.
def _given(d: int, name: str, r: int, to: str, end: float) -> None:
    try:
        os.link(name, to, src_dir_fd=d, dst_dir_fd=r, follow_symlinks=False)
    except FileNotFoundError:
        raise
    except (OSError, NotImplementedError) as exc:
        if getattr(exc, "errno", 0) == errno.EMLINK:
            raise _Never(f"{name} has too many links") from None
        # (Another file system, one without hard links, or a system that lets nobody link this file.)
        with os.fdopen(anchored._open_at(d, name), "rb") as src:
            _plain(os.fstat(src.fileno()), name)
            with os.fdopen(anchored.create_at(r, to), "wb") as dst:
                _copied(src, dst, name, end)
    # (Here no run can change it any more.)
    _plain(anchored.lstat_at(r, to), name)


# Copies the open file ``src``, called ``name``, to the open, empty file ``dst`` (harness.runtime.anchored.copy_open).
# Errors: _Never when that is more than may be copied, or takes longer than ``end``.
def _copied(src: BinaryIO, dst: BinaryIO, name: str, end: float) -> None:
    room = os.fstatvfs(dst.fileno())
    most = min(COPIED, room.f_bavail * room.f_frsize // 2)

    def told(read: int) -> None:
        if read > most:
            raise _Never(f"{name} is larger than the {most // 1_000_000} MB that can be copied")
        if time.monotonic() > end:
            raise _Never(_late())
    anchored.copy_open(src, dst, told)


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
