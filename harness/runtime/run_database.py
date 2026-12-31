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
#   What a run made can also be built to never end, to use up the memory or the disk, or to end whoever reads it. So a
#   process of its own reads it (harness/runtime/run_database_read.py), which has a little memory, can write next to
#   nothing, and is ended when its time is over; it takes some hundredths of a second. The table that is read must be
#   a plain one (a view, a virtual table and a column worked out as it is read run what the run wrote in them), and
#   only as many rows are fetched as are asked for. The bounds are far above what a big database on a slow disk needs,
#   and which of them it was is said.
#   Where Haskap goes on with such a database as one of its own (a history it keeps for the next run), only the rows are
#   taken: copied into a new one whose tables Haskap makes (copied).
#   On Windows it is opened where it is: the folders on the way are held, and cannot be replaced.
# Used by: adapters/goose_adapter/runner.py, adapters/hermes_agent_adapter/sessions.py, kept.py,
#   adapters/opencode_adapter/own_runs.py; tests/runtime/test_run_database.py.

from __future__ import annotations

import base64
import contextlib
import errno
import json
import os
import secrets
import shutil
import sqlite3
import stat
import subprocess
import sys
import tempfile
import time
from collections.abc import Iterator
from pathlib import Path
from typing import BinaryIO, NamedTuple

from harness import paths
from harness.runtime import anchored, file_lock, run_database_read
from harness.runtime.run_env import subprocess_env

# The program that asks SQLite.
WORKER = Path(run_database_read.__file__).resolve()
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
SECONDS = 60.0
# How long, in bytes, a value of it may be: what is read here are names, folders and lists of settings.
LONGEST = 4_000_000
# How long, in bytes, a value may be that is copied into a new one.
LONGEST_COPIED = 100_000_000
# How many bytes of a database are read and written again in a second by a slow computer, at the least, and for how
# many seconds the longest is copied.
SLOWEST, MOST_SECONDS = 2_000_000, 1800
# How much of one that can have no second name is copied, in bytes (and never more than half of what is free).
COPIED = 4 << 30


# The database is there, but could not be read: something keeps changing it, or it is damaged, or no plain file.
class Unreadable(OSError):
    pass


# It cannot be read, and trying again does not help.
class _Never(Exception):
    pass


# A change to it was cut off, and is still to be taken back.
class _CutOff(Exception):
    pass


# What one reading asks: ``most`` rows of ``query`` with ``values``, which reads the table ``of``; ``end``: when it is
#   given up (time.monotonic()). With ``into``, what copied is asked in the worker's words, instead.
class _Question(NamedTuple):
    of: str
    query: str
    values: tuple
    most: int
    end: float
    into: dict | None = None
    longest: int = LONGEST


# Returns: The first ``most`` rows ``query`` gives with ``values`` in the SQLite database ``db``; it reads the table
#   ``of``, and no other. ``wait``: for how many seconds it is tried again when it is locked or changes meanwhile;
#   ``longest``: how long, in bytes, a value it reads may be (its answer gives no more than a part of it: substr).
# Errors: FileNotFoundError when there is none; sqlite3.OperationalError when it does not have what the query names
#   (a table, a column); Unreadable for all else.
def rows(db: Path, of: str, query: str, values: tuple = (), most: int = 1, wait: float = 5,
         longest: int = LONGEST) -> list[tuple]:
    return _tried(db, _Question(of, query, values, most, time.monotonic() + SECONDS, longest=longest), wait)


# Makes the new database ``to`` in a folder no run can reach by ``made`` (the SQL of its tables, Haskap's own) and copies
#   into it what the database ``db`` holds in the plain tables and columns of those names: values of the kind each column
#   is for, and no longer than LONGEST_COPIED, or than ``short`` ("table.column": bytes) says, and nothing else of it (run_database_read._copied). ``was``: a database of
#   Haskap's own, whose rows are left out where ``db`` has them unchanged. ``own``: ``db`` is a copy that is Haskap's own
#   to change, beside which stands what a write that was cut off left: that is taken in, or back, first.
# Returns: {table: how many rows were copied}, of those ``db`` has.
# Errors: FileNotFoundError when there is no ``db``; Unreadable when it cannot be read; other OSError for a fault that is
#   none of its (a full disk).
def copied(db: Path, to: Path, made: str, was: Path | None = None, own: bool = False, wait: float = 5,
           short: dict[str, int] | None = None) -> dict[str, int]:
    size = _held(db)
    given = {"into": str(to), "made": made, "was": str(was) if was else "", "own": own, "longest": LONGEST_COPIED, "short": short or {},
             "writes": 2 * size + (64 << 20)}
    ask = _Question("", "", (), 0, time.monotonic() + allowed_for(size), given)
    try:
        return dict(_asked(db, ask, wait) if own else _tried(db, ask, wait))
    except sqlite3.OperationalError as exc:
        raise Unreadable(errno.EIO, str(exc)) from None
    except _Never as exc:
        raise Unreadable(errno.EIO, f"{db.name} could not be read: {exc}") from None


# Returns: For how many seconds a database of ``size`` bytes is worked on, before it is given up.
def allowed_for(size: int) -> float:
    return min(SECONDS + size / SLOWEST, MOST_SECONDS)


# Returns: How many bytes the database ``db`` and its log have on the disk (a file can say it is far longer).
def _held(db: Path) -> int:
    size = 0
    for name in (db, db.with_name(db.name + "-wal")):
        with contextlib.suppress(FileNotFoundError):
            st = os.lstat(name)
            size += min(st.st_size, getattr(st, "st_blocks", st.st_size) * 512)
    return size


# Returns: What ``ask`` asks of the database ``db`` (rows, copied).
def _tried(db: Path, ask: _Question, wait: float) -> list[tuple]:
    start, tries, why = time.monotonic(), 0, ""
    until = start + wait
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
        except _CutOff as exc:
            # (Or a copy was made while the agent wrote: that is over in a moment.)
            why = str(exc)
            if tries >= _TRIES:
                break
        except OSError as exc:
            why = exc.strerror or str(exc)
        time.sleep(min(0.02 * tries, 0.2))
    raise Unreadable(errno.EIO, f"{db.name} could not be read: {why}")


# Has run_database_read.py ask it of the database ``at``. ``wait``: for how long, in seconds, a lock is waited for.
# Returns: The rows.
# Errors: sqlite3.OperationalError when the database does not have what the query names; _Never; Unreadable.
def _asked(at: Path, ask: _Question, wait: float) -> list[tuple]:
    left = max(ask.end - time.monotonic(), 0.01)
    request = {"at": str(at), "longest": ask.longest, "wait": wait, "cpu": int(left) + 2, **(
        ask.into or {"of": ask.of, "query": ask.query, "values": ask.values, "most": ask.most})}
    if ask.into:
        Path(ask.into["into"]).unlink(missing_ok=True)
    with tempfile.TemporaryFile() as out:
        try:
            subprocess.run([sys.executable, "-I", "-S", str(WORKER)], input=json.dumps(request).encode(), stdout=out,
                           stderr=subprocess.DEVNULL, timeout=left, check=False, env=subprocess_env(),
                           creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0))
        except subprocess.TimeoutExpired:
            raise _Never("it takes too long" if ask.into else f"it took longer than {SECONDS:g} seconds") from None
        out.seek(0)
        said = out.read(run_database_read.ANSWER + 1)
    try:
        got = json.loads(said)
        if "rows" in got:
            return [tuple(base64.b64decode(v["bytes"]) if isinstance(v, dict) else v for v in row) for row in got["rows"]]
        code, why = got.get("code"), str(got.get("never") or got["why"])
    except (ValueError, KeyError, TypeError, AttributeError):
        raise _Never("its reading ended without an answer") from None
    if code == sqlite3.SQLITE_ERROR:
        raise sqlite3.OperationalError(why)
    if code == sqlite3.SQLITE_TOOBIG:
        raise _Never(f"a value in it is longer than {(LONGEST_COPIED if ask.into else ask.longest) // 1_000_000} MB")
    if code == sqlite3.SQLITE_READONLY_ROLLBACK:
        raise _CutOff("the agent was cut off while it wrote in it, and repairs it when it next starts")
    if code is None:
        raise _Never(why)
    if ask.into:
        # (What it writes is Haskap's own: a fault there says nothing of what is read, but that it has no end.)
        if ask.into["writes"] - _held(Path(ask.into["into"])) < 1 << 20:
            raise _Never("what is in it is longer than the file it is in")
        if code & 0xff in (sqlite3.SQLITE_FULL, sqlite3.SQLITE_IOERR, sqlite3.SQLITE_CANTOPEN, sqlite3.SQLITE_PERM):
            raise OSError(errno.ENOSPC if code & 0xff == sqlite3.SQLITE_FULL else errno.EIO, why)
    raise Unreadable(errno.EIO, why)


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
            failed: Exception | None = None
            got: list[tuple] = []
            try:
                got = _asked(room / _NAME, ask, wait)
            except (sqlite3.Error, Unreadable, _CutOff) as exc:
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
            raise _Never(f"it took longer than {SECONDS:g} seconds")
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
