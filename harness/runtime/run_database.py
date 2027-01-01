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
#   nothing, and is ended when its time is over; on Linux it is in a jail too. It takes some hundredths of a second.
#   The table that is read must be a plain one (a view, a virtual table and a column worked out as it is read run what
#   the run wrote in them), and only as many rows are fetched as are asked for. The bounds are far above what a big
#   database on a slow disk needs, and which of them it was is said.
#   Where Haskap goes on with such a database as one of its own (a history it keeps for the next run), only the rows are
#   taken: copied into a new one whose tables Haskap makes (copied), by the same process, which can write in the folder
#   that file is made in, in the one of a copy that is Haskap's own to change, and in no other.
#   On Windows it is opened where it is: the folders on the way are held, and cannot be replaced.
#   What takes rows out of one, or adds rows to one, works the same way: harness/runtime/run_database_change.py.
# Used by: harness/runtime/run_database_change.py; adapters/_shared/own_sessions.py, adapters/goose_adapter/runner.py,
#   adapters/hermes_agent_adapter/sessions.py, kept.py,
#   adapters/opencode_adapter/own_runs.py; tests/runtime/test_run_database.py.

from __future__ import annotations

import base64
import contextlib
import errno
import json
import os
import secrets
import select
import shutil
import signal
import sqlite3
import stat
import subprocess
import sys
import tempfile
import time
from collections.abc import Callable, Iterator
from pathlib import Path
from typing import Any, BinaryIO, NamedTuple

from harness import paths
from harness.runtime import anchored, confine, file_lock, run_database_read
from harness.runtime.run_env import subprocess_env

# The program that asks SQLite.
WORKER = Path(run_database_read.__file__).resolve()
# The folder in Haskap's data that holds each reading's own folder for as long as it takes.
FOLDER = "session-reads"
# What the folder begins with that a new database is made in, beside the place it gets.
MAKING = "making-"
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


# The database was not looked at: Haskap reads it only in a sandbox, and has none here. (That says nothing of the
#   database: it is not to be taken for one that is damaged.)
class NoSandbox(Unreadable):
    pass


# Nor is this: it was not read to its end, for want of time or of memory.
class Unfinished(Unreadable):
    pass


# It is no sound database, or a link or no file stands there: there is nothing in it to read, now or later.
class Damaged(Unreadable):
    pass


# It cannot be read, and trying again does not help. ``kind``: what is then said of it.
class Never(Exception):
    kind: type[Unreadable] = Unreadable


# It is not made as a database is that only holds what was written in it.
class Unsound(Never):
    kind = Damaged


# The reader's sandbox did not start.
class _NoSandbox(Never):
    kind = NoSandbox


# It was ended before it was done.
class _Unfinished(Never):
    kind = Unfinished


# A change to it was cut off, and is still to be taken back.
class _CutOff(Exception):
    pass


# What one reading asks: ``most`` rows of ``query`` with ``values``, which reads the table ``of``, each value no longer
#   than ``longest`` bytes; ``end``: when it is given up (time.monotonic()).
class _Question(NamedTuple):
    of: str
    query: str
    values: tuple
    most: int | None
    end: float
    longest: int


# Returns: The first ``most`` rows (all for None) ``query`` gives with ``values`` in the SQLite database ``db``; it reads
#   the table ``of``, and no other. ``wait``: for how many seconds it is tried again when it is locked or changes
#   meanwhile; ``longest``: how long, in bytes, a value it reads may be (its answer gives no more than a part of it:
#   substr).
# Errors: FileNotFoundError when there is none; sqlite3.OperationalError when it does not have what the query names
#   (a table, a column); Damaged when it is no sound database; Unreadable for all else.
def rows(db: Path, of: str, query: str, values: tuple = (), most: int | None = 1, wait: float = 5,
         longest: int = LONGEST) -> list[tuple]:
    ask = _Question(of, query, values, most, time.monotonic() + SECONDS, longest)
    return reading(db, lambda at, left: _asked(at, ask, left), ask.end, wait)


# Makes the new database ``to`` in a folder no run can reach by ``made`` (the SQL of its tables, Haskap's own) and copies
#   into it what the database ``db`` holds in the plain tables and columns of those names: values of the kind each column
#   is for, and no longer than LONGEST_COPIED, or than ``short`` ("table.column": bytes) says, and nothing else of it (run_database_read._copied). ``was``: a database of
#   Haskap's own, whose rows are left out where ``db`` has them unchanged. ``own``: ``db`` is a copy that is Haskap's own
#   to change, beside which stands what a write that was cut off left: that is taken in, or back, first.
# Returns: {table: how many rows were copied}, of those ``db`` has.
# Errors: FileNotFoundError when there is no ``db``; Unreadable when it cannot be read (NoSandbox, Unfinished: that says nothing of it);
#   other OSError for a fault that is none of its (a full disk).
def copied(db: Path, to: Path, made: str, was: Path | None = None, own: bool = False, wait: float = 5,
           short: dict[str, int] | None = None) -> dict[str, int]:
    size = _held(db, own)
    request = {"made": made, "was": str(was) if was else "", "own": own, "longest": LONGEST_COPIED, "short": short or {},
               "writes": 2 * size + (64 << 20)}
    seconds = allowed_for(size)
    end = time.monotonic() + seconds
    try:
        if own:
            return _copied_to(db, to, request, end, seconds, wait)
        return reading(db, lambda at, left: _copied_to(at, to, request, end, seconds, left), end, wait)
    except sqlite3.OperationalError as exc:
        raise Unreadable(errno.EIO, str(exc)) from None
    except Never as exc:
        raise exc.kind(errno.EIO, f"{db.name} could not be read: {exc}") from None


# Returns: For how many seconds a database of ``size`` bytes is worked on, before it is given up.
def allowed_for(size: int) -> float:
    return min(SECONDS + size / SLOWEST, MOST_SECONDS)


# Returns: How many bytes the database ``db`` and its log have on the disk: a run can make a file that says it is far
#   longer. Of ``own``, a copy Haskap wrote whole, what it says: some disks count what they hold late, or packed.
def _held(db: Path, own: bool = False) -> int:
    size = 0
    for name in (db, db.with_name(db.name + "-wal")):
        with contextlib.suppress(FileNotFoundError):
            st = os.lstat(name)
            size += st.st_size if own else min(st.st_size, getattr(st, "st_blocks", st.st_size) * 512)
    return size


# Returns: What ``do`` gave (never None), given a name of the SQLite database ``db`` that no run can reach and for how
#   many seconds a lock is waited for. It may be called more than once: only what the last call did is of a database
#   that stayed as it was. ``end``: when all of it is given up (time.monotonic()); ``wait`` and errors: as ``rows``.
def reading(db: Path, do: Callable[[Path, float], Any], end: float, wait: float = 5) -> Any:
    until, tries, why, kind = time.monotonic() + wait, 0, "", Unreadable
    while tries < _TRIES or time.monotonic() < until:
        tries += 1
        try:
            left = max(until - time.monotonic(), 0.1)
            got = _in_place(db, do, left) if sys.platform == "win32" else _once(db, do, left, end)
            if got is not None:
                return got
            why, kind = "it kept changing", Unreadable
        except FileNotFoundError:
            raise
        except (Never, anchored.UnsafePath) as exc:
            why = getattr(exc, "strerror", None) or str(exc)
            kind = getattr(exc, "kind", Damaged)
            break
        except (_CutOff, Damaged) as exc:
            # (Or a copy was made while the agent wrote: that is over in a moment.)
            why = getattr(exc, "strerror", None) or str(exc)
            kind = Damaged if isinstance(exc, Damaged) else Unreadable
            if tries >= _TRIES:
                break
        except OSError as exc:
            why, kind = exc.strerror or str(exc), Unreadable
        time.sleep(min(0.02 * tries, 0.2))
    raise kind(errno.EIO, f"{db.name} could not be read: {why}")


# Has run_database_read.py ask it of the database ``at``. ``wait``: for how long, in seconds, a lock is waited for.
# Returns: The rows.
# Errors: as ``answer``.
def _asked(at: Path, ask: _Question, wait: float) -> list[tuple]:
    got = answer(WORKER, {"at": str(at), "of": ask.of, "query": ask.query, "values": ask.values, "most": ask.most,
                          "longest": ask.longest, "wait": wait}, ask.end, SECONDS, rw=(at.parent,), ro=held(at))
    try:
        return [tuple(base64.b64decode(v["bytes"]) if isinstance(v, dict) else v for v in row) for row in got["rows"]]
    except (ValueError, KeyError, TypeError):
        raise Never("its reading ended without an answer") from None


# Has run_database_read.py copy the rows of the database ``at`` into the new one ``to``, as ``request`` says. It makes that
#   file in a folder of its own beside the place it gets, and reaches no other there.
# Returns: {table: how many rows of it}.
# Errors: as ``answer``; another OSError for a fault of the disk.
def _copied_to(at: Path, to: Path, request: dict, end: float, seconds: float, wait: float) -> dict[str, int]:
    with tempfile.TemporaryDirectory(prefix=MAKING, dir=to.parent, ignore_cleanup_errors=True) as made_in:
        made = Path(made_in) / _NAME
        # (One that is Haskap's own to change is worked on where it is: SQLite writes beside it.)
        rw = (Path(made_in), *((at.parent,) if request["own"] else ()))
        ro = (*(() if request["own"] else held(at)), *((Path(request["was"]),) if request["was"] else ()))
        got = answer(WORKER, {**request, "at": str(at), "into": str(made), "wait": wait}, end, seconds, rw=rw, ro=ro)
        try:
            counts = {str(table): int(n) for table, n in got["rows"]}
        except (ValueError, KeyError, TypeError):
            raise Never("its reading ended without an answer") from None
        _taken_over(made, to, request["made"])
        return counts


# Gives the new database the reader made at ``made`` its place at ``to``. It is Haskap's own from now on, which opens it
#   as it is, so what a reader could have made instead is refused: a link to another file, or tables other than those of
#   the SQL ``sql``, which would have SQLite do more than hold rows. (What stands beside it stays behind.)
# Errors: Never for such.
def _taken_over(made: Path, to: Path, sql: str) -> None:
    st = os.lstat(made)
    if not stat.S_ISREG(st.st_mode) or st.st_nlink != 1:
        raise Never("its reading left no plain file")
    to.unlink(missing_ok=True)
    os.replace(made, to)
    asked = "SELECT type, name, tbl_name, sql FROM sqlite_master"
    with contextlib.closing(sqlite3.connect(":memory:")) as own:
        own.executescript(sql)
        with contextlib.closing(sqlite3.connect(f"{to.absolute().as_uri()}?mode=ro", uri=True)) as con:
            con.execute("PRAGMA trusted_schema=OFF")
            try:
                same = con.execute(asked).fetchall() == own.execute(asked).fetchall()
            except sqlite3.DatabaseError:
                same = False
            if not same:
                raise Never("its reading left other tables than were asked for")


# Returns: The database ``at`` and what is beside it: a run's own files by a second name, in which a program that only
#   reads them can write nothing.
def held(at: Path) -> tuple[Path, ...]:
    return tuple(p for p in (at.with_name(at.name + more) for more in ("", *_BESIDE)) if p.exists())


# Has the program ``worker`` do what ``request`` says, until ``end`` (time.monotonic(); ``seconds`` all told). In its
#   jail it can write in the folders ``rw``, but not in the files ``ro``, which it is shown too.
# Returns: Its answer.
# Errors: sqlite3.OperationalError when the database does not have what is asked of it; Never; _CutOff; Damaged;
#   Unreadable.
def answer(worker: Path, request: dict, end: float, seconds: float, *, rw: tuple[Path, ...],
           ro: tuple[Path, ...] = ()) -> dict:
    left = max(end - time.monotonic(), 0.01)
    with tempfile.TemporaryFile() as asked, tempfile.TemporaryFile() as out, tempfile.TemporaryFile() as err:
        asked.write(json.dumps({**request, "cpu": int(left) + 2}).encode() + b"\n")
        asked.seek(0)
        with started(worker, stdin=asked, stdout=out, stderr=err, rw=rw, ro=ro) as going:
            try:
                in_time = waited(going, left)
            finally:
                ended(going)
        if not in_time:
            raise _Unfinished("it takes too long" if "into" in request else f"it took longer than {seconds:g} seconds")
        if going.returncode in (-9, 128 + 9):
            raise _Unfinished("the system ended it, as it does when memory is short")
        if why := unjailed(err):
            raise _NoSandbox(why)
        out.seek(0)
        said = out.read(run_database_read.ANSWER + 1)
    try:
        got = json.loads(said)
        if not {"code", "never"} & got.keys():
            return got
        code, why = got.get("code"), str(got.get("never") or got["why"])
    except (ValueError, KeyError, TypeError, AttributeError):
        raise Never("its reading ended without an answer") from None
    if code is None:
        raise (Unsound if got.get("unsound") else Never)(why)
    if code == sqlite3.SQLITE_ERROR:
        raise sqlite3.OperationalError(why)
    if code == sqlite3.SQLITE_TOOBIG:
        raise Never(f"a value in it is longer than {request.get('longest', LONGEST) // 1_000_000} MB")
    if code == sqlite3.SQLITE_READONLY_ROLLBACK:
        raise _CutOff("the agent was cut off while it wrote in it, and repairs it when it next starts")
    if "into" in request:
        # (What it writes is Haskap's own: a fault there says nothing of what is read, but that it has no end.)
        if request["writes"] - _held(Path(request["into"]), True) < 1 << 20:
            raise Never("what is in it is longer than the file it is in")
        if code & 0xFF in (sqlite3.SQLITE_FULL, sqlite3.SQLITE_IOERR, sqlite3.SQLITE_CANTOPEN, sqlite3.SQLITE_PERM):
            raise OSError(errno.ENOSPC if code & 0xFF == sqlite3.SQLITE_FULL else errno.EIO, why)
    if code & 0xFF in (sqlite3.SQLITE_CORRUPT, sqlite3.SQLITE_NOTADB):
        raise Damaged(errno.EIO, why)
    raise Unreadable(errno.EIO, why)


# Returns: The program ``worker`` of Haskap's own, started with Haskap's Python alone; in a jail on Linux.
# Errors: Never where there can be no jail.
def started(worker: Path, *, rw: tuple[Path, ...], ro: tuple[Path, ...] = (), **streams) -> subprocess.Popen:
    argv = _jailed(worker, rw, ro) if sys.platform.startswith("linux") else [
        sys.executable, *confine.PYTHON_FLAGS, str(worker)]
    # (Of Haskap's variables it has none: one could hold a secret.)
    env = subprocess_env({"PATH": "/usr/bin:/bin"}, harness_tools=False)
    return subprocess.Popen(argv, env=env, start_new_session=True,
                            creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0), **streams)


# Returns: That its jail did not start, by what a program wrote to ``err``, or "".
def unjailed(err: BinaryIO) -> str:
    err.seek(0)
    why = err.read(300).decode("utf-8", "replace").strip()
    return f"Haskap reads it only in a sandbox, which did not start ({why})" if why.startswith("bwrap: ") else ""


# Returns: What starts ``worker`` in a jail as an entry's is (harness/runtime/jail.py): a database that finds a fault in
#   SQLite finds nothing else. It is shown the system's own programs and libraries, Haskap's Python, itself (and the
#   reader, whose parts it may use) and the folders of Haskap's own ``rw``, the only ones it can write in (not in the
#   files ``ro``, there or elsewhere), and has no network. (Not Landlock, which confines Haskap's checks: a jail is what the entry whose database it is
#   runs in, so it is there on every Linux that runs one.)
# Errors: Never where there can be no jail: the database is not read then.
def _jailed(worker: Path, rw: tuple[Path, ...], ro: tuple[Path, ...]) -> list[str]:
    from harness.runtime import jail

    python, root = os.path.realpath(sys.executable), os.path.realpath(sys.base_prefix)
    shown = [*([] if root == "/usr" else [root]), worker, Path(run_database_read.__file__).resolve()]
    mounts = [("--unshare-net",), *map(jail.ro, dict.fromkeys(shown)), *map(jail.rw, rw), *map(jail.ro, ro)]
    return jail.argv(jail.JailSpec(chdir=rw[0], mounts=tuple(mounts)), [python, *confine.PYTHON_FLAGS, str(worker)],
                     missing=_NoSandbox("Haskap reads it only in a sandbox, and bubblewrap, bwrap, is not installed"))


# Returns: Whether the reader ``going`` ended within ``seconds``. (Linux says so at once; Popen.wait looks for it now and
#   then, which would be half of the time of a reading.)
def waited(going: subprocess.Popen, seconds: float) -> bool:
    if sys.platform.startswith("linux"):
        with contextlib.suppress(OSError):
            pin = os.pidfd_open(going.pid)
            try:
                ended = select.poll()
                ended.register(pin, select.POLLIN)
                return bool(ended.poll(seconds * 1000))
            finally:
                os.close(pin)
    try:
        going.wait(seconds)
    except subprocess.TimeoutExpired:
        return False
    return True


# Ends the reader ``going``, and with it its jail.
def ended(going: subprocess.Popen) -> None:
    if going.poll() is not None:
        return
    if sys.platform != "win32":
        with contextlib.suppress(ProcessLookupError, PermissionError):
            os.killpg(going.pid, signal.SIGKILL)
    going.kill()


def _in_place(db: Path, do: Callable[[Path, float], Any], wait: float) -> Any:
    with anchored.parent_of(db.parent, db.name) as (d, name):
        there(d, name)
        return do(db, wait)


# Returns: What ``do`` gave; None when the database changed meanwhile.
def _once(db: Path, do: Callable[[Path, float], Any], wait: float, end: float) -> Any:
    with anchored.parent_of(db.parent, db.name) as (d, name):
        was = there(d, name)
        if abs(time.time() - was.st_mtime) < _TICK:
            return None
        with room_of() as (room, r):
            for more in ("", *_BESIDE):
                with contextlib.suppress(FileNotFoundError):
                    given(d, name + more, r, _NAME + more, end)
            if not (room / _NAME).exists():
                return None
            head = _head(room)
            failed: Exception | None = None
            got = None
            try:
                got = do(room / _NAME, wait)
            except (sqlite3.Error, Unreadable, _CutOff) as exc:
                failed = exc
            same = _head(room) == head
        try:
            now = there(d, name)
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
def there(d: int, name: str) -> os.stat_result:
    found = anchored.lstat_at(d, name)
    plain(found, name)
    for more in (*_BESIDE, "-shm"):
        with contextlib.suppress(FileNotFoundError):
            plain(anchored.lstat_at(d, name + more), name + more)
    return found


def plain(st: os.stat_result, name: str) -> None:
    if not stat.S_ISREG(st.st_mode):
        raise anchored.UnsafePath(errno.ELOOP, f"{name} is not a file")


# Gives the file ``name`` of the folder open as ``d`` the name ``to`` in the folder of Haskap's own open as ``r``: the
#   file itself, or a copy where it can have no second name.
# Errors: FileNotFoundError for none; anchored.UnsafePath when it is no plain file; Never when it cannot be given.
def given(d: int, name: str, r: int, to: str, end: float) -> None:
    try:
        os.link(name, to, src_dir_fd=d, dst_dir_fd=r, follow_symlinks=False)
    except FileNotFoundError:
        raise
    except (OSError, NotImplementedError) as exc:
        if getattr(exc, "errno", 0) == errno.EMLINK:
            raise Never(f"{name} has too many links") from None
        # (Another file system, one without hard links, or a system that lets nobody link this file.)
        with os.fdopen(anchored._open_at(d, name), "rb") as src:
            plain(os.fstat(src.fileno()), name)
            with os.fdopen(anchored.create_at(r, to), "wb") as dst:
                _copied(src, dst, name, end)
    # (Here no run can change it any more.)
    plain(anchored.lstat_at(r, to), name)


# Copies the open file ``src``, called ``name``, to the open, empty file ``dst`` (harness.runtime.anchored.copy_open).
# Errors: Never when that is more than may be copied, or takes longer than ``end``.
def _copied(src: BinaryIO, dst: BinaryIO, name: str, end: float) -> None:
    room = os.fstatvfs(dst.fileno())
    most = min(COPIED, room.f_bavail * room.f_frsize // 2)

    def told(read: int) -> None:
        if read > most:
            raise Never(f"{name} is larger than the {most // 1_000_000} MB that can be copied")
        if time.monotonic() > end:
            raise _Unfinished(f"it took longer than {SECONDS:g} seconds")
    anchored.copy_open(src, dst, told)


# Yields (path, descriptor) of a new folder of Haskap's own (in ``base``), locked for as long as it is used and taken away
#   afterwards; those of readings that were cut off are taken away first.
@contextlib.contextmanager
def room_of(base: Path | None = None) -> Iterator[tuple[Path, int]]:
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
