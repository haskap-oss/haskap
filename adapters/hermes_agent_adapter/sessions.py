# adapters/hermes_agent_adapter/sessions.py
# Purpose: Hermes Agent's session history (its state.db: its sessions, their messages, their
#   system prompts and model usage, which its session search reads) kept across runs in the home
#   Haskap holds for it, without one run ever losing another's: it refuses to open its database
#   through a link, so each run works on a copy (taken at its start, with a second copy kept as
#   the run's baseline), and when it ends what it added or changed is merged back into the
#   home's database, not copied over it. Runs may overlap (parallel runs are a feature): the
#   merge holds an exclusive lock on the home's database for its few statements, inside one
#   transaction, and never waits for another run to finish.
#
# What a run left is never the home's history, nor opened to be written in: a run writes in that file as it likes, and it
#   can be built to keep whoever opens it busy for ever, to refuse what the next one writes, or to have work done by a
#   later run of any project (a trigger, a gateway's work still to do, a loop). The home's is always a file Haskap made
#   of Hermes' own tables, indexes, triggers and search index (history_schema.py), with rows alone copied into it: those
#   of its tables and columns, each value of the kind and length it is for, by a small process that is ended when it
#   takes too long (harness/runtime/run_database.py). NOTE beside the home says which file that is: any other (an
#   earlier version's, or one an older Haskap, still open, wrote in) is copied into a new one before it is used (_copy).
#   One that is not copied to its end, for want of time or memory, may be as good as any: it stays where it is and is
#   tried again at the next start, and what runs leave meanwhile waits beside the home (_caught_up).
#   What a run left is merged in a time that goes with how much it is, and each thing done with it takes as much longer
#   as there is more of it: no number of titles, of messages shown as one or of things asked for makes it more. So a large
#   history on a slow computer has its time, and what is cut off twice, the second time after twice as long, is not large
#   but built to take long: it is put aside, and holds up no other (_time_for, _caught_up).
#
# The merge, table by table, of the rows (attached as r) in which the run's database differs from its baseline:
#   * sessions, system_prompts, session_model_usage (each keyed by its own id, a session id or a
#     hash): a row the home lacks is inserted; one it has is updated to the run's; a session whose title
#     the home already gives another takes the next in its lineage ("title #2"), as Hermes names one;
#   * messages (keyed by an autoincrement id, which two runs started from the same baseline both
#     use): each message the run added (an id past the baseline's last) is inserted with a new
#     id the home assigns, in the run's order (its display order recomputed by Hermes's own
#     trigger, its search index by its own); a message the run changed is updated in place,
#     found by its message_uid.
#   Hermes's own triggers run as they do for its own writes. Nothing a run deleted is deleted
#   from the home (a merge never loses a row).
#   A session the person forgot (forget: removed from the home's database with its messages
#   and model usage, under the same lock, and its id kept in FORGOTTEN beside the database) is
#   never merged back by a run that still holds it.
#   The rest of state.db (its gateway's runtime state) is the run's own and is not merged.
#   * A session's goal (/goal) is kept with it, so that a run that takes the session up goes on with it.
#     The commands it is checked by (/goal gate) are not run by themselves there, as Hermes would, in its
#     own process: each is one more thing its goal asks for, which its agent runs in its terminal, where
#     Haskap checks it (_goal).
#   Haskap never opens the home's database where it is: some versions gave each run the whole home to write, and what
#   stands beside a database tells SQLite what to do as it opens it (a journal can name any file for it to delete).
#   It works on a copy in a folder no run was ever given, and puts that back in one step (_taken, _put_back).
# Used by: adapters/hermes_agent_adapter/runner.py (prepare: start_copy; interpret:
#   merge_back), adapters/hermes_agent_adapter/kept.py (forget),
#   tests/entries/test_hermes_agent_adapter.py, tests/entries/test_entry_kept.py.

from __future__ import annotations

import contextlib
import errno
import hashlib
import json
import os
import re
import shutil
import sqlite3
import stat
import sys
import time
from pathlib import Path

from adapters._shared import own_sessions
from adapters.hermes_agent_adapter import history_schema
from adapters.hermes_agent_adapter.added import ASIDE
from harness.entries.homes import READY, WAITING, programs
from harness.runtime import anchored, file_lock, run_database

# Its session history's tables keyed by their own ids, merged by key.
KEYED = ("system_prompts", "sessions", "session_model_usage")
MESSAGES = "messages"
# Where it keeps its own numbers, and each session's goal (its hermes_cli/goals.py); the number of the history that is
# kept beside those a new one has (history_schema.NUMBERS): how far its repair of old rows is.
META, GOAL = "state_meta", "goal:"
NUMBER = re.compile(r"legacy_refusal_repair[a-z_]*")
# How long, in bytes, what Haskap itself looks at may be: far above what Hermes writes there.
SHORT = {"sessions.id": 1000, "sessions.title": 10_000, "messages.message_uid": 1000, f"{META}.key": 2000,
         f"{META}.value": 4_000_000,
         # (Read again for each of the session's messages, by the triggers of the search index.)
         **{f"sessions.{c}": 100_000 for c in ("source", "created_source", "user_id", "session_key", "chat_id", "chat_type",
                                               "thread_id", "display_name", "origin_json", "model")}}
# A session's settings longer than this are not there as its messages are worked on (_settings_aside).
SETTINGS = 1000
# What a message without a name is named in the home's first history.
NAMED = "printf('0%031x', id)"
# What of a goal is kept. (Not what it waited for in the run that ended: a process, its helpers.)
GOAL_FIELDS = ("goal", "status", "turns_used", "max_turns", "created_at", "last_turn_at", "last_verdict", "last_reason",
               "paused_reason", "consecutive_parse_failures", "consecutive_transport_failures", "subgoals",
               "waiting_until", "waiting_reason", "waiting_since", "contract")
# The sessions the person forgot (one id a line), beside the home's database.
FORGOTTEN = "forgotten-sessions.txt"
# Columns of a message the home assigns afresh (its id; its display order, which Hermes's
# trigger derives from the id).
FRESH = ("id", "display_order")
# The files SQLite makes beside a database, by the end of their names: one of them a journal, whose last bytes are
# NAMES when it names another file, which SQLite may then delete.
BESIDE = ("-journal", "-wal", "-shm")
NAMES = bytes.fromhex("d9d505f920a163d7")
# What the folder begins with that Haskap works on the home's database in (_taken).
ROOM = "history-"
# What the folder begins with that the rows of a run that ended are read into, and after how many seconds one is left
# behind by a Haskap that was stopped.
READING, LEFT_BEHIND = "reading-", 7200
# The lock on that work, in the folder that holds it: a run could take the one beside the database away.
LOCK = ".history.lock"
# How it is said that something was taken away.
LEFT = "Haskap took away what an earlier run left beside its session history: {}."
# The end of the name it has in a home on another disk until it is there whole.
COPYING = ".copying"
# The key in the home's META of each run merged into it (MERGED and its name), whose value is the last of its messages
# that was: a run that goes on after it was merged is merged again. The most of them that are kept.
MERGED, MOST_MERGED = "haskap.merged:", 500
# The key there, in what is READY, whose value says which history of the home it was made from: [its _mark, the id of
# one of its sessions].
MADE_FROM = "haskap.made-from"
# The key there, in the rows of a run that wait (WAITING), whose value is what _merged is given with them: [the run's name,
# the id of the last message it began with (null for none)].
OF_RUN = "haskap.of-run"
# The key in the home's META (one of those that begin with MERGED) whose value names what of WAITING was added last.
ADDED = f"{MERGED}waited"
# How many times longer than the copying of a run's rows, just before on this computer as busy as it is, their merging may
# take (most of it goes to the search index: about ten times is usual, fifty on a busy disk).
LONGER = 200
# The end of the name, beside what waits, of the note how often it was begun to be added, and how often that came to an end
# (by itself, not with Haskap); and how often it may be cut off, or end with Haskap.
TRIED, TRIES = ".tried", 2
# In the folder beside the home: the VERSION of the history Haskap put there last, and its _mark.
NOTE = "history.note"
# What is there is no session history of Hermes Agent.
class NotHistory(ValueError):
    pass


# What a run left was not merged in the time it had.
class CutOff(run_database.Unfinished):
    pass


# Returns: Database ``db`` of Haskap's own, opened to work on (the caller begins and ends each transaction). What it holds
#   are rows Haskap checked: how long they take tells nothing of them (most of it goes to the search index, on a slow
#   computer many minutes), and MOST_SECONDS is there only for a fault nobody thought of. ``seconds``: how long what is
#   done with what a run left may take.
def _open(db: Path, seconds: float | None = None) -> sqlite3.Connection:
    until = time.monotonic() + (run_database.MOST_SECONDS if seconds is None else seconds)
    con = sqlite3.connect(db, uri=True, isolation_level=None)
    con.set_progress_handler(lambda: time.monotonic() > until, 100_000)
    return con


# Returns: For how many seconds ``rows``, those a run left, which took ``copying`` seconds to copy, are merged, the
#   ``nth`` time that is tried.
def _time_for(rows: Path, copying: float, nth: int = 1) -> float:
    return min(nth * max(run_database.allowed_for(rows.stat().st_size), LONGER * copying), run_database.MOST_SECONDS)


# Says of what is cut off in here, for its time is over, that it was (CutOff).
@contextlib.contextmanager
def _in_time():
    try:
        yield
    except sqlite3.OperationalError as exc:
        if getattr(exc, "sqlite_errorcode", 0) != sqlite3.SQLITE_INTERRUPT:
            raise
        raise CutOff(errno.EIO, "adding them takes too long") from None


# Copies the database ``src``, one of Haskap's own that nothing has open, to ``dest`` in one step. What an earlier try of
#   the run left of SQLite's own beside it goes first: a journal can name any file for SQLite to delete as it opens the
#   database it is beside. ``moved``: ``src`` need not stay, and is moved where that can be done.
def copy_db(src: Path, dest: Path, moved: bool = False) -> None:
    tmp = dest.with_name(dest.name + COPYING)
    for at in (tmp, *(p.with_name(p.name + x) for p in (tmp, dest) for x in BESIDE)):
        at.unlink(missing_ok=True)
    if moved:
        # (To another disk nothing can be moved: it is copied.)
        with contextlib.suppress(OSError):
            os.replace(src, dest)
            return
    shutil.copyfile(src, tmp)
    os.replace(tmp, dest)


@contextlib.contextmanager
def _locked(db: Path):
    lock = db.with_name(db.name + ".merge-lock")
    # (Runs of an earlier Haskap could write in this folder: a link one left in the place of the
    # history or of SQLite's own files beside it is taken away, never followed.)
    for at in (db, *(db.with_name(db.name + x) for x in BESIDE)):
        if at.is_symlink():
            at.unlink(missing_ok=True)
    with _held(lock):
        yield


@contextlib.contextmanager
def _held(lock: Path):
    fd = anchored.lock_file(lock.parent, lock.name)
    try:
        file_lock.flock(fd, file_lock.LOCK_EX)
        try:
            yield
        finally:
            file_lock.flock(fd, file_lock.LOCK_UN)
    finally:
        os.close(fd)


# Copies ``kept_db`` to a folder that no run of any version was given (beside the programs of its home), with what a
#   write that was cut off left beside it, which SQLite takes in there: nothing of the history is lost. (Called under
#   its lock.)
# Returns: A context manager yielding (the copy, which is not there when the home has none; what was left out of what
#   stood beside it, in words; whether the copy was made anew, and is to be put back for that alone).
# Errors: run_database.NoSandbox, Unfinished when that says nothing of it, which stays as it is; other OSError,
#   sqlite3.Error when it cannot be copied or opened.
@contextlib.contextmanager
def _taken(kept_db: Path):
    rooms = programs(kept_db.parent)
    file_lock.mkdir_private(rooms, parents=True, exist_ok=True)
    with _held(rooms / LOCK):
        before = _gone_on(kept_db, rooms) if (rooms / READY).is_file() else []
        before += _caught_up(kept_db, rooms)
        with _copy(kept_db, rooms) as (own, left, anew):
            left[:0] = before
            yield own, left, anew


# Goes on with putting what is READY in the home of ``kept_db``, at which Haskap was stopped. An older Haskap, which
#   does not know of it, may have been at the home since: what it merged there is joined to it, and what it deleted
#   there stays deleted.
# Returns: What is to be said of it (_copy).
def _gone_on(kept_db: Path, rooms: Path) -> list[str]:
    ready, now = rooms / READY, _mark(kept_db)
    if not _is_ours(rooms, _mark(ready)):
        # (An earlier version made it, of what a run left.)
        with _room(rooms) as room:
            shutil.copyfile(ready, room / READY)
            try:
                _made_anew(room / READY)
            except (run_database.NoSandbox, run_database.Unfinished):
                raise
            except (NotHistory, run_database.Unreadable):
                file_lock.replace(ready, anchored.folder(rooms, ASIDE) / f"{READY} {time.time_ns()}")
                return []
            _noted(rooms, room / READY)
            file_lock.replace(room / READY, ready)
    with contextlib.closing(_open(ready)) as con:
        found = con.execute(f"SELECT value FROM {META} WHERE key = ?", (MADE_FROM,)).fetchone()
    was, one = json.loads(found[0]) if found else ("", "")
    if now == "" != was:
        ready.unlink()
    elif now in (was, None):
        _into_place(ready, kept_db)
    else:
        with _copy(kept_db, rooms) as (own, left, _anew):
            if not own.is_file():
                _into_place(ready, kept_db)
            elif _begun_anew(own, one, kept_db):
                ready.unlink()
            else:
                both = own.with_name("both.db")
                shutil.copyfile(ready, both)
                _join(both, own, kept_db)
                _put_back(both, kept_db)
            return left
    return []


# Returns: Whether the history ``own`` of the home of ``kept_db`` is another than the one session ``one`` was in: all was
#   deleted there and it began again. (No Haskap takes a session out but the one the person forgets.)
def _begun_anew(own: Path, one: str, kept_db: Path) -> bool:
    with contextlib.closing(_open(own)) as con:
        return bool(one) and one not in forgotten(kept_db) and not con.execute(
            "SELECT 1 FROM sessions WHERE id = ?", (one,)).fetchone()


# Returns: What tells the file ``kept_db`` from what it is once something was written in it; "" where none is, None
#   where what is there is no file that can be read.
def _mark(kept_db: Path) -> str | None:
    try:
        with anchored.opened(kept_db.parent, kept_db.name) as fh:
            return hashlib.file_digest(fh, "sha256").hexdigest()
    except FileNotFoundError:
        return ""
    except OSError:
        return None


# Returns: Whether the history whose _mark is ``mark`` is the one Haskap put in the home last, or was about to, made of
#   Hermes' own tables as this version knows them.
def _is_ours(rooms: Path, mark: str | None) -> bool:
    try:
        return bool(mark) and (rooms / NOTE).read_text(encoding="utf-8") == f"{history_schema.VERSION} {mark}"
    except (OSError, ValueError):
        return False


# Notes that the history ``own`` is the one that is put in the home next.
def _noted(rooms: Path, own: Path) -> None:
    anchored.put_bytes(rooms, NOTE, f"{history_schema.VERSION} {_mark(own)}".encode())


# Adds to the history ``both`` each session, message and goal that the history ``other`` of the home of ``kept_db`` has
#   and it lacks. (Both are Haskap's own copies.)
def _join(both: Path, other: Path, kept_db: Path) -> None:
    with contextlib.closing(_open(both)) as con:
        con.execute("PRAGMA foreign_keys=OFF")
        con.execute("ATTACH DATABASE ? AS r", (str(other),))
        con.execute("BEGIN IMMEDIATE")
        for table in KEYED:
            _merge_keyed(con, table, False)
        cols, known = ", ".join(c for c in _columns(con, MESSAGES) if c not in FRESH), "session_id, message_uid"
        con.execute(f"INSERT INTO main.{MESSAGES} ({cols}) SELECT {cols} FROM r.{MESSAGES} "
                    f"WHERE id IN (SELECT min(id) FROM r.{MESSAGES} WHERE ({known}) IN "
                    f"(SELECT {known} FROM r.{MESSAGES} EXCEPT SELECT {known} FROM main.{MESSAGES}) GROUP BY {known}) "
                    "ORDER BY id")
        con.executemany(f"INSERT OR IGNORE INTO main.{META} (key, value) VALUES (?, ?)", _goals(con))
        for sid in forgotten(kept_db):
            _without(con, sid)
        con.execute(f"INSERT OR REPLACE INTO main.{META} (key, value) SELECT key, value FROM r.{META} WHERE key = ?",
                    (MADE_FROM,))
        con.execute("COMMIT")


# Makes a folder in ``rooms`` to work in, for as long as it is used; those of one that was cut off are taken away. (One at
#   a time is at work.)
@contextlib.contextmanager
def _room(rooms: Path):
    with file_lock.temporary_folder(prefix=ROOM, dir=rooms, ignore_cleanup_errors=True) as room:
        for old in (r for r in rooms.glob(f"{ROOM}*") if r != Path(room)):
            file_lock.rmtree(old, ignore_errors=True)
        yield Path(room)


@contextlib.contextmanager
def _copy(kept_db: Path, rooms: Path):
    home, left, anew = kept_db.parent, [], False
    with _room(rooms) as room:
        own = room / kept_db.name
        try:
            _fetch(home, kept_db.name, room)
        except FileNotFoundError:
            pass
        except (anchored.UnsafePath, PermissionError) as exc:
            _put_aside(kept_db, left, exc.strerror)
        for end in ("-journal", "-wal") if own.is_file() else ():
            name = kept_db.name + end
            try:
                _fetch(home, name, room)
            except FileNotFoundError:
                continue
            except (anchored.UnsafePath, PermissionError):
                left.append(LEFT.format(f"{name}, which is no file that can be read"))
                continue
            if end == "-journal" and _names_another(room / name):
                (room / name).unlink()
                left.append(LEFT.format(f"{name}, which names another file for SQLite to delete"))
        if own.is_file():
            mark = _mark(own)
            anew = not _is_ours(rooms, mark) or any(own.with_name(own.name + end).exists() for end in BESIDE)
            try:
                if anew:
                    _made_anew(own)
                with contextlib.closing(_open(own)) as con:
                    one = con.execute("SELECT id FROM sessions WHERE typeof(id) = 'text' LIMIT 1").fetchone()
                    con.execute(f"INSERT OR REPLACE INTO {META} (key, value) VALUES (?, ?)",
                                (MADE_FROM, json.dumps([mark, *(one or [""])])))
            except (run_database.NoSandbox, run_database.Unfinished):
                raise    # (Nothing is known of it: it stays where it is.)
            except (NotHistory, run_database.Unreadable) as exc:
                # (Any other fault, a full disk say, is none of the file's.)
                _put_aside(kept_db, left, getattr(exc, "strerror", None) or str(exc))
                for f in room.iterdir():
                    f.unlink()
        yield own, left, anew


# Copies file ``name`` of ``home`` to the folder ``room``.
# Errors: FileNotFoundError for none; anchored.UnsafePath for what is no file; other OSError.
def _fetch(home: Path, name: str, room: Path) -> None:
    with anchored.parent_of(home, name) as (folder, last):
        if not stat.S_ISREG(anchored.lstat_at(folder, last).st_mode):
            raise anchored.UnsafePath(errno.EINVAL, f"{name} is no file")
    anchored.put_file(home, name, room, name)


# Puts in the place of ``db``, a copy that is Haskap's own of a history that may be built to do anything, a new one with
#   its rows (see the header), and takes what stands beside it in first.
# Errors: NotHistory, run_database.Unreadable when it is none or has no end; run_database.NoSandbox, Unfinished when
#   that says nothing of it; other OSError, sqlite3.Error. (``db`` is gone then.)
def _made_anew(db: Path) -> None:
    rows, new = (db.with_name(name) for name in ("rows.db", "new.db"))
    # (In a folder of its own, the only one that what reads it can write in, but for the new file's.)
    with file_lock.temporary_folder(prefix="was-", dir=db.parent, ignore_cleanup_errors=True) as was:
        for name in (db.name, *(db.name + end for end in BESIDE)):
            with contextlib.suppress(FileNotFoundError):
                os.replace(db.with_name(name), Path(was) / name)
        _rows_of(Path(was) / db.name, rows, own=True)
    try:
        _filled(new, rows, True)
    except sqlite3.OperationalError as exc:
        if getattr(exc, "sqlite_errorcode", 0) != sqlite3.SQLITE_INTERRUPT:
            raise
        raise run_database.Unfinished(errno.EIO, "it takes too long to copy") from None
    rows.unlink(missing_ok=True)
    os.replace(new, db)


# Copies the rows of the history ``db`` to the new database ``rows`` (harness.runtime.run_database.copied).
# Errors: NotHistory when it has no table of sessions.
# Returns: How many seconds that took.
def _rows_of(db: Path, rows: Path, was: Path | None = None, own: bool = False) -> float:
    began = time.monotonic()
    if "sessions" not in run_database.copied(db, rows, history_schema.TABLES, was, own, short=SHORT):
        raise NotHistory("its table of sessions is none of Hermes Agent's")
    return time.monotonic() - began


# Makes the new history ``new`` of the rows in ``rows``, a file of Haskap's own too. ``home``: they are those of the home's
#   history, whose notes of the runs merged into it (MERGED) are kept. ``seconds``: as _open.
def _filled(new: Path, rows: Path, home: bool, seconds: float | None = None) -> None:
    with contextlib.closing(_open(new, seconds)) as con:
        # (Nobody else sees it before it is whole, and on the disk: _put_back.)
        con.execute("PRAGMA journal_mode=OFF").fetchall()
        con.execute("PRAGMA synchronous=OFF")
        con.executescript(history_schema.TABLES)
        con.execute("ATTACH DATABASE ? AS r", (str(rows),))
        search = _has_search(con)
        con.execute("BEGIN")
        _titled(con)
        con.execute("INSERT INTO main.schema_version SELECT min(version) FROM r.schema_version HAVING count(*) > 0")
        for table in (*KEYED, MESSAGES):
            con.execute(f"INSERT INTO main.{table} SELECT * FROM r.{table}")
        # (By its id: made again of the same rows, it is the same.)
        con.execute(f"UPDATE main.{MESSAGES} SET message_uid = {NAMED} WHERE message_uid IS NULL")
        kept = [(k, v) for k, v in con.execute(f"SELECT key, value FROM r.{META} ORDER BY rowid") if k and v and (
            (NUMBER.fullmatch(k) and re.fullmatch(r"[A-Za-z0-9._-]{1,80}", v)) or (home and k.startswith(MERGED)))]
        numbers = {k: v for k, v in history_schema.NUMBERS.items() if search or not k.startswith("fts")}
        con.executemany(f"INSERT OR REPLACE INTO main.{META} (key, value) VALUES (?, ?)",
                        [*kept, *numbers.items(), *_goals(con)])
        con.execute("COMMIT")
        con.executescript(f"BEGIN; {history_schema.INDEXES} {history_schema.TRIGGERS} "
                          f"{history_schema.SEARCH if search else ''} COMMIT;")
        with _settings_aside(con, "true"):
            for index in history_schema.WORDS if search else ():
                con.execute(f"INSERT INTO main.{index} ({index}) VALUES ('rebuild')")


# Returns: Whether SQLite here has what Hermes' search index is made of. (Without, Hermes makes it in each run's copy.)
def _has_search(con) -> bool:
    try:
        con.executescript("CREATE VIRTUAL TABLE temp.words USING fts5(x, tokenize='trigram'); DROP TABLE temp.words;")
    except sqlite3.Error:
        return False
    return True


# Moves ``kept_db``, which is no history that can be read, and what stands beside it to where what is put aside is
#   kept, and says so, and ``why``, in ``left``. (Called under its lock.)
def _put_aside(kept_db: Path, left: list[str], why: str) -> None:
    rooms, n = programs(kept_db.parent), 1
    while os.path.lexists(rooms / ASIDE / f"history {n}"):
        n += 1
    to, where = anchored.folder(rooms, f"{ASIDE}/history {n}"), ""
    with anchored.own_way(kept_db.parent, kept_db.name) as (folder, name):
        for one in (name, *(name + end for end in BESIDE)):
            with contextlib.suppress(FileNotFoundError):
                try:
                    if sys.platform == "win32":
                        os.rename(kept_db.with_name(one), to / one)
                    else:
                        os.rename(one, to / one, src_dir_fd=folder)
                    where = where or str(to / one)
                except OSError as exc:
                    if exc.errno != errno.EXDEV:
                        raise
                    # (The home is on another disk: it stays there, by another name.)
                    other = kept_db.with_name(f"{one}.set-aside-{time.time_ns()}")
                    os.rename(kept_db.with_name(one), other)
                    where = where or str(other)
    left.append(f"Its earlier session history could not be read, and is kept in {where} ({why}).")


# Returns: Whether SQLite would take the end of ``journal`` for the name of a file. (Haskap's own never has one: it
#   writes in one database at a time.)
def _names_another(journal: Path) -> bool:
    with open(journal, "rb") as fh:
        fh.seek(max(0, journal.stat().st_size - len(NAMES)))
        return fh.read() == NAMES


# Puts the finished copy ``own`` in the place of ``kept_db``, and takes away what stood beside that. (Called under its
#   lock.) Wherever Haskap is stopped, the home has what it had, whole, or the finished copy is READY and is put there
#   by the next to ask (_taken).
def _put_back(own: Path, kept_db: Path) -> None:
    ready = programs(kept_db.parent) / READY
    _noted(ready.parent, own)
    with open(own, "rb+") as fh:
        os.fsync(fh.fileno())
    file_lock.replace(own, ready)
    file_lock.fsync_dir(ready.parent)
    _into_place(ready, kept_db)


# Keeps ``rows``, those of run ``run`` that ended (``last``: _merged), until they can be added to the home's history.
#   ``cut``: whether that was tried, and took too long.
def _wait(rows: Path, rooms: Path, run: str, last: int | None, cut: bool) -> None:
    with contextlib.closing(_open(rows)) as con:
        con.execute(f"INSERT OR REPLACE INTO {META} (key, value) VALUES (?, ?)", (OF_RUN, json.dumps([run, last])))
    with open(rows, "rb+") as fh:
        os.fsync(fh.fileno())
    to = anchored.folder(rooms, WAITING) / f"{time.time_ns()}.db"
    if cut:
        to.with_suffix(TRIED).write_text("1 1", encoding="utf-8")
    file_lock.replace(rows, to)


# Returns: How often it was begun to add ``rows``, which wait, and not done; and how often of these Haskap ended meanwhile.
def _tried(rows: Path) -> tuple[int, int]:
    try:
        begun, *ended = map(int, rows.with_suffix(TRIED).read_text(encoding="utf-8").split())
    except (OSError, ValueError):
        return 0, 0
    # (An earlier version noted only the first.)
    return begun, begun - ended[0] if ended else 0


# Returns: What waits beside the home to be added to its history, the oldest first.
def _waiting(rooms: Path) -> list[Path]:
    return sorted((rooms / WAITING).glob("*.db"))


# Adds to the home's history what waits for it (_wait), before anything else is done with it. (Wherever it is stopped:
#   what was added already is not added again, by ADDED.) What cannot be added, or was cut off TRIES times, is put aside,
#   and so is what Haskap ended over TRIES times: each start would wait for it, longer each time, and the person end it
#   again. None keeps the next from being added.
# Returns: What is to be said of it (_copy).
def _caught_up(kept_db: Path, rooms: Path) -> list[str]:
    if not (waiting := _waiting(rooms)):
        return []
    done, added = [], []
    with _copy(kept_db, rooms) as (own, left, _anew):
        fresh = own.with_name("rows.db")
        if own.is_file():
            with contextlib.closing(_open(own)) as con:
                found = con.execute(f"SELECT value FROM {META} WHERE key = ?", (ADDED,)).fetchone()
            # (An earlier version's history can say anything there.)
            with contextlib.suppress(TypeError, ValueError, RecursionError):
                added = [str(name) for name in json.loads(found[0])] if found else []
        for rows in waiting:
            if rows.name in added:
                done.append(rows)
                continue
            (begun, stopped), why = _tried(rows), ""
            first, nth = not own.is_file(), begun + 1
            try:
                if stopped >= TRIES:
                    raise NotHistory(f"Haskap was ended {stopped} times as it added them")
                # (A copy of its own, in the tables of this version: another one may have left them.)
                copying = _rows_of(rows, fresh)
                with contextlib.closing(_open(fresh)) as con:
                    run, last = json.loads(con.execute(f"SELECT value FROM {META} WHERE key = ?", (OF_RUN,)).fetchone()[0])
                # (Noted first: a person who waits too long for it may end Haskap.)
                rows.with_suffix(TRIED).write_text(f"{nth} {begun - stopped}", encoding="utf-8")
                seconds = _time_for(fresh, copying, nth)
                with _in_time():
                    if first:
                        _begun(own, fresh, run, seconds)
                    else:
                        _merged(own, fresh, last, kept_db, run, seconds)
            except run_database.NoSandbox:
                raise
            except run_database.Unfinished as exc:
                why, never = exc.strerror, isinstance(exc, CutOff) and nth >= TRIES
            except (run_database.Unreadable, sqlite3.IntegrityError, sqlite3.DataError, TypeError, ValueError, ArithmeticError,
                    RecursionError) as exc:
                why, never = getattr(exc, "strerror", None) or str(exc), True
            if why:
                if first:
                    own.unlink(missing_ok=True)
                if never:
                    aside = anchored.folder(rooms, ASIDE) / f"run {rows.name}"
                    file_lock.replace(rows, aside)
                    rows.with_suffix(TRIED).unlink(missing_ok=True)
                    left.append("The sessions of an earlier run could not be added to its session history, and are kept in "
                                f"{aside} ({why}).")
                else:
                    if _tried(rows)[0] == nth:
                        rows.with_suffix(TRIED).write_text(f"{nth} {nth - stopped}", encoding="utf-8")
                    left.append(f"Sessions of an earlier run still wait to be added to its session history: {why}.")
                continue
            done.append(rows)
        if done:
            with contextlib.closing(_open(own)) as con:
                con.execute(f"INSERT OR REPLACE INTO {META} (key, value) VALUES (?, ?)",
                            (ADDED, json.dumps([rows.name for rows in done])))
            _put_back(own, kept_db)
    for rows in done:
        rows.unlink()
        rows.with_suffix(TRIED).unlink(missing_ok=True)
    return left


# Returns: Whether the home of ``kept_db`` has a history, there or on its way there.
def _has_one(kept_db: Path) -> bool:
    rooms = programs(kept_db.parent)
    return (os.path.lexists(kept_db) and not kept_db.is_symlink()) or (rooms / READY).is_file() or bool(_waiting(rooms))


# Moves ``ready`` to the place of ``kept_db`` in one step, once nothing is left that stood beside that.
def _into_place(ready: Path, kept_db: Path) -> None:
    with anchored.own_way(kept_db.parent, kept_db.name) as (folder, name):
        for end in (*BESIDE, COPYING):
            with contextlib.suppress(FileNotFoundError):
                anchored.remove_at(folder, name + end)
        with contextlib.suppress(FileNotFoundError):
            if not stat.S_ISREG(anchored.lstat_at(folder, name).st_mode):
                anchored.remove_at(folder, name)
        try:
            if sys.platform == "win32":
                file_lock.replace(ready, kept_db)    # (The folder is held: nothing takes its place meanwhile.)
            else:
                os.rename(ready, name, dst_dir_fd=folder)
            return
        except OSError as exc:
            if exc.errno != errno.EXDEV:
                raise
        # (The home is on another disk than the folder beside it.)
        with open(ready, "rb") as src, os.fdopen(anchored.create_at(folder, name + COPYING), "wb") as dst:
            shutil.copyfileobj(src, dst, 1 << 20)
            dst.flush()
            os.fsync(dst.fileno())
        if sys.platform == "win32":
            file_lock.replace(kept_db.with_name(name + COPYING), kept_db)
        else:
            os.rename(name + COPYING, name, src_dir_fd=folder, dst_dir_fd=folder)
    ready.unlink()


# Gives a run its copy of the home's session store: ``run_db`` to work on and ``base_db`` to
# merge against when it ends (both copies of ``kept_db`` taken under its lock); nothing when the
# home has none yet. Its earlier sessions work in ``workspace`` there (_as_history).
# Returns: "", or, a line each, what was taken away beside the home's history, and where that was put because it could
#   not be read, or that it is kept and is tried again (the run begins with none).
# Errors: run_database.NoSandbox when it was not looked at, for want of a sandbox: it stays as it is, and the run is not
#   to begin without it; other OSError, sqlite3.Error for a fault that is none of its.
def start_copy(kept_db: Path, run_db: Path, base_db: Path, workspace: Path | None = None) -> str:
    base_db.unlink(missing_ok=True)
    if not _has_one(kept_db):
        return ""
    rooms = programs(kept_db.parent)
    file_lock.mkdir_private(rooms, parents=True, exist_ok=True)
    # (Opened there alone: an earlier start of the run could write where both are to be.)
    with file_lock.temporary_folder(prefix=READING, dir=rooms, ignore_cleanup_errors=True) as room:
        given = Path(room) / "given.db"
        try:
            with _locked(kept_db), _taken(kept_db) as (own, left, anew):
                if not own.is_file():
                    return "\n".join(left)
                copy_db(own, given, moved=not anew)
                if anew:
                    _put_back(own, kept_db)
        except run_database.Unfinished as exc:
            return (f"Its earlier session history stays as it is in {kept_db}, but this run began without it: {exc.strerror}. "
                    "The next run tries again, and the sessions of this one are added to it then.")
        with contextlib.closing(_open(given)) as con:
            con.execute("BEGIN IMMEDIATE")
            con.execute(f"DELETE FROM main.{META} WHERE key LIKE 'haskap.%'")
            if workspace is not None:
                _as_history(con, workspace)
            con.execute("COMMIT")
        # (What it is merged against first: without that, all in its copy would be taken for what the run added.)
        copy_db(given, base_db)
        copy_db(given, run_db, moved=True)
    return "\n".join(left)


# Returns: The id of the last message of run ``run``, in its own database, that was merged before; 0 for none, and when
#   what it has now is not what was merged (it began again from the home's).
def _last_merged(con, run: str) -> int:
    noted = con.execute(f"SELECT value FROM main.{META} WHERE key = ?", (MERGED + run,)).fetchone()
    try:
        last, uid = json.loads(noted[0] if noted else "null")
        # (One without a name was given it in the home's first history: _filled.)
        found = con.execute(f"SELECT message_uid, {NAMED} FROM r.{MESSAGES} WHERE id = ?", (last,)).fetchone()
        return int(last) if found and (found[0] == uid or found == (None, uid)) else 0
    except (TypeError, ValueError, ArithmeticError, RecursionError, sqlite3.Error):
        return 0


# Notes in ``con``'s main database which message of run ``run`` (its database ``schema``) was the last merged, and keeps no
#   more such notes than MOST_MERGED.
def _note_merged(con, run: str, schema: str) -> None:
    found = con.execute(f"SELECT id, message_uid FROM {schema}.{MESSAGES} ORDER BY id DESC LIMIT 1").fetchone() \
        if run else None
    if found:
        con.execute(f"DELETE FROM main.{META} WHERE key = ?", (MERGED + run,))
        con.execute(f"INSERT INTO main.{META} (key, value) VALUES (?, ?)", (MERGED + run, json.dumps(found)))
        con.execute(f"DELETE FROM main.{META} WHERE key IN (SELECT key FROM main.{META} WHERE key LIKE ? "
                    "ORDER BY rowid DESC LIMIT -1 OFFSET ?)", (MERGED + "%", MOST_MERGED))


# Returns: [(its key, the goal as it is kept (_goal))] of the rows in r, of each session the main database has.
def _goals(con) -> list[tuple[str, str]]:
    found = con.execute(f"SELECT key, value FROM r.{META} WHERE substr(key, 1, {len(GOAL)}) = '{GOAL}' "
                        f"AND substr(key, {len(GOAL) + 1}) IN (SELECT id FROM main.sessions)")
    return [(k, goal) for k, v in found if (goal := _goal(v))]


# Returns: Goal ``raw`` (its JSON, as a run left it) as it is kept: without a command that is run by itself, each being
#   one more thing the goal asks for; "" for what is none.
def _goal(raw) -> str:
    try:
        was = json.loads(raw)
    except (TypeError, ValueError, RecursionError):
        return ""
    if not isinstance(was, dict) or not isinstance(was.get("goal"), str) or not was["goal"].strip():
        return ""
    goal = {k: was[k] for k in GOAL_FIELDS if k in was}
    asked, gates = (was[k] if isinstance(was.get(k), list) else [] for k in ("subgoals", "gates"))
    lines = dict.fromkeys(f"Run this in the terminal, and it passes: {command}" for g in gates if isinstance(g, dict)
                          and (command := str(g.get("command") or "").strip()))
    known = {x for x in asked if isinstance(x, str)}
    try:
        return json.dumps({**goal, "subgoals": [*asked, *(x for x in lines if x not in known)], "gates": []})
    except RecursionError:
        return ""


# Makes each session an earlier run made on this computer plain history in ``con``: without the
# launch it was made with (its folder, its programs' paths, its settings, all of that run), which
# Hermes would otherwise hold it to, refusing to go on where that run's folder is gone. Hermes
# takes such history up with the settings of the run that goes on with it (its own
# gateway/session_local_migration.py), in ``workspace``. Sessions of its messaging platforms keep
# their routes.
def _as_history(con, workspace: Path) -> None:
    con.execute("UPDATE sessions SET source = CASE source WHEN 'local' THEN COALESCE(NULLIF(created_source, 'local'), 'cli') "
                "ELSE source END, session_key = NULL, chat_id = NULL, chat_type = NULL, origin_json = NULL, user_id = NULL "
                "WHERE source = 'local' OR session_key GLOB 'agent:*:local:*'")
    con.execute("UPDATE sessions SET cwd=? WHERE cwd IS NOT NULL AND cwd != ''", (str(workspace),))


def _columns(con, table: str) -> list[str]:
    return [r[1] for r in con.execute(f"PRAGMA main.table_info({table})")]


def _key(con, table: str) -> list[str]:
    rows = sorted((r[5], r[1]) for r in con.execute(f"PRAGMA main.table_info({table})") if r[5])
    return [name for _n, name in rows]


# Returns: The ids of the sessions the person forgot, kept beside ``kept_db``.
def forgotten(kept_db: Path) -> set[str]:
    # (Some versions gave a run the whole home to write: a link or a pipe there is no list, and waits for nothing.)
    text = own_sessions.text(Path(kept_db).parent, FORGOTTEN)
    return {x.strip() for x in text.splitlines() if x.strip()}


# Forgets session ``session_id``: its row, its messages, its model usage and its goal leave the home's
# database (under its merge lock), and its id is kept so no run's merge brings it back.
# Returns: Whether the home had it.
def forget(kept_db: Path, session_id: str) -> bool:
    session_id = str(session_id or "")
    if not session_id or not _has_one(Path(kept_db)):
        return False
    with _locked(kept_db), _taken(kept_db) as (own, _left, _anew):
        if not own.is_file():
            return False
        con = _open(own)
        try:
            con.execute("BEGIN IMMEDIATE")
            had = con.execute("SELECT 1 FROM sessions WHERE id = ?",
                              (session_id,)).fetchone() is not None
            _without(con, session_id)
            con.execute("COMMIT")
        except BaseException:
            with contextlib.suppress(sqlite3.Error):
                con.execute("ROLLBACK")
            raise
        finally:
            con.close()
        if had:
            # (First, so that no run that still has it brings it back, wherever this is stopped.)
            gone = forgotten(kept_db) | {session_id}
            note = Path(kept_db).parent / FORGOTTEN
            anchored.put_bytes(note.parent, note.name,
                               "".join(x + "\n" for x in sorted(gone)).encode())
            _put_back(own, kept_db)
    return had


# Takes session ``sid``, its messages, its model usage and its goal out of ``con``'s main database.
def _without(con, sid: str) -> None:
    # (It goes, and these first: a trigger reads them for each of its messages.)
    con.execute("UPDATE main.sessions SET model_config = iif(" + _HELPER + ", '{\"_delegate_from\": 1}', NULL) WHERE id = ?", (sid,))
    # (Of messages that are shown as one, a trigger would look at all for each that goes.)
    con.execute(f"UPDATE main.{MESSAGES} SET display_identity = NULL WHERE session_id = ?", (sid,))
    for table, column, value in ((MESSAGES, "session_id", sid), ("session_model_usage", "session_id", sid),
                                 (META, "key", f"{GOAL}{sid}"), ("sessions", "id", sid)):
        con.execute(f"DELETE FROM main.{table} WHERE {column} = ?", (value,))


# Merges what the run added and changed in ``run_db`` (against its baseline ``base_db``, absent
# for a run that started with no store) into the home's ``kept_db``; the history in the run's store
# becomes the home's when the home has none.
# Returns: {"sessions": rows the home gained, "messages": messages it gained}. ``said`` is given, a sentence each, what
#   was taken away or put aside there (_taken). ``run`` names the run: one that was merged and went on has only what is
#   new merged again.
#   Where the home's history cannot be worked on now, they wait beside it, and that is said (_wait).
# Errors: ValueError for what the run left that is no history (it can write there, and where what it began with lies, too);
#   run_database.Unreadable, which says why, for one that cannot be read, or has no end; other OSError, sqlite3.Error for
#   a fault of the home's (a full disk).
def merge_back(run_db: Path, base_db: Path | None, kept_db: Path, said: list | None = None, run: str = "") -> dict:
    said = [] if said is None else said
    if not run_db.is_file():
        return {"sessions": 0, "messages": 0}
    if not own_sessions.database(run_db):
        raise ValueError("the run left a link or a pipe in its place, or beside it")
    kept_db.parent.mkdir(parents=True, exist_ok=True)
    rooms = programs(kept_db.parent)
    file_lock.mkdir_private(rooms, parents=True, exist_ok=True)
    base = base_db if base_db is not None and os.path.lexists(base_db) and _has_one(kept_db) else None
    run = run or f"once-{time.time_ns()}"
    # (Read before the lock is taken: however long that takes, no other run waits for it.)
    for old in rooms.glob(f"{READING}*"):
        with contextlib.suppress(OSError):
            if time.time() - old.stat().st_mtime > LEFT_BEHIND:
                file_lock.rmtree(old, ignore_errors=True)
    with file_lock.temporary_folder(prefix=READING, dir=rooms, ignore_cleanup_errors=True) as room:
        rows = Path(room) / "rows.db"
        base = None if base is None else _apart(base, Path(room) / "base.db")
        last = None if base is None else _last_in(base)
        copying, left = _rows_of(run_db, rows, base), []
        try:
            with _locked(kept_db), _taken(kept_db) as (own, left, _anew):
                if own.is_file():
                    with _in_time():
                        got = _merged(own, rows, last, kept_db, run, _time_for(rows, copying))
                else:
                    if base is not None:    # (It went meanwhile: what the run began with is not left out then.)
                        copying = _rows_of(run_db, rows)
                        last = None
                    with _in_time():
                        got = _begun(own, rows, run, _time_for(rows, copying))
                _put_back(own, kept_db)
        except (OSError, sqlite3.Error) as exc:
            _wait(rows, rooms, run, last, isinstance(exc, CutOff))
            said.append("The sessions of this run are kept, and the next run adds them to its session history, which could "
                        f"not be worked on now: {getattr(exc, 'strerror', None) or exc}.")
            said.extend(left)
            if not isinstance(exc, (run_database.NoSandbox, run_database.Unfinished)):
                raise
            return {"sessions": 0, "messages": 0}
        said.extend(left)
    return got


# Gives ``base``, what a run began with, the name ``to`` in a folder that no run can reach. It was where its run can write:
#   what stands beside it, a journal say that names a file of the person's for SQLite to delete, is none of Haskap's and
#   stays behind.
# Returns: ``to``.  Errors: ValueError when it is no plain file; run_database.Unreadable when it cannot be copied.
def _apart(base: Path, to: Path) -> Path:
    if base.is_symlink() or not base.is_file():
        raise ValueError("the run left something else in the place of what it began with")
    if sys.platform == "win32":
        shutil.copyfile(base, to, follow_symlinks=False)
        return to
    room = os.open(to.parent, os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW)
    try:
        with anchored.parent_of(base.parent, base.name) as (d, name):
            run_database.given(d, name, room, to.name, time.monotonic() + run_database.MOST_SECONDS)
    except run_database.Never as exc:
        raise run_database.Unreadable(errno.EIO, f"what the run began with could not be read: {exc}") from None
    finally:
        os.close(room)
    return to


# Returns: The id of the last message in ``base``, what a run began with, read as the run's own history is, by a process
#   that reaches nothing else.
def _last_in(base: Path) -> int:
    found = run_database.rows(base, MESSAGES, f"SELECT id FROM {MESSAGES} ORDER BY id DESC")
    if found and not isinstance(found[0][0], int):
        raise NotHistory("what the run began with is no history of Hermes Agent's")
    return found[0][0] if found else 0


# Makes the home's first history, ``own``, of ``rows``, those of run ``run``.
# Returns: What merge_back does.
def _begun(own: Path, rows: Path, run: str, seconds: float) -> dict:
    _filled(own, rows, False, seconds)
    with contextlib.closing(_open(own)) as con:
        _note_merged(con, run, "main")
        return {"sessions": con.execute("SELECT count(*) FROM sessions").fetchone()[0], "messages": 0}


# Merges ``rows``, those of a run, into ``own``, the copy of the home's history. ``last``: the id of the last message the
#   run began with, whose unchanged rows are not among them; None when all are. ``seconds``: as _open.
# Returns: What merge_back does.
def _merged(own: Path, rows: Path, last: int | None, kept_db: Path, run: str, seconds: float) -> dict:
    con = _open(own, seconds)
    try:
        con.execute("PRAGMA foreign_keys=OFF")
        con.execute("ATTACH DATABASE ? AS r", (str(rows),))
        con.execute("BEGIN IMMEDIATE")
        gained = {table: _merge_keyed(con, table, last is not None) for table in KEYED}
        # (The home's messages that change are each in a session the run has.)
        with _settings_aside(con, "id IN (SELECT id FROM r.sessions UNION SELECT session_id FROM r.messages)"):
            got = {"sessions": gained["sessions"], "messages": _merge_messages(con, last or 0, _last_merged(con, run))}
        _note_merged(con, run, "r")
        con.executemany(f"INSERT OR REPLACE INTO main.{META} (key, value) VALUES (?, ?)", _goals(con))
        # What the person forgot stays forgotten, whatever the run still held.
        for sid in forgotten(kept_db):
            _without(con, sid)
        con.execute("COMMIT")
    finally:
        con.close()    # (What was not committed is taken back.)
    return got


# Whether a session is a helper's by its settings, as the triggers of Hermes' search index tell it.
_HELPER = ("json_extract((CASE WHEN json_valid(model_config) THEN model_config ELSE json_object() END), '$._delegate_from') "
           "IS NOT NULL")


# While in here the long settings (SETTINGS) of the main database's sessions that ``which`` selects are short ones that say
#   the same of what the triggers of Hermes' search index ask: they read them again for each message, which are many.
@contextlib.contextmanager
def _settings_aside(con, which: str):
    con.execute("CREATE TEMP TABLE settings (id TEXT PRIMARY KEY, model_config)")
    con.execute(f"INSERT INTO temp.settings SELECT id, model_config FROM main.sessions WHERE {which} "
                f"AND length(model_config) > {SETTINGS}")
    con.execute(f"UPDATE main.sessions SET model_config = iif({_HELPER}, '{{\"_delegate_from\": 1}}', NULL) "
                "WHERE id IN (SELECT id FROM temp.settings)")
    yield
    con.execute("UPDATE main.sessions SET model_config = s.model_config FROM temp.settings AS s WHERE s.id = sessions.id")
    con.execute("DROP TABLE temp.settings")


# Merges table ``table`` (keyed by its own id) of the run's rows into the home's: those it lacks are inserted, those it
# has updated in place when ``changed`` (never deleted and re-inserted, so nothing that refers to them is touched).
# Returns: How many rows the home gained.
def _merge_keyed(con, table: str, changed: bool) -> int:
    if table == "sessions":
        _titled(con)
    cols, key = _columns(con, table), _key(con, table)
    names, rest = ", ".join(cols), [c for c in cols if c not in key]
    before = con.execute(f"SELECT count(*) FROM main.{table}").fetchone()[0]
    then = "UPDATE SET " + ", ".join(f"{c} = excluded.{c}" for c in rest) if changed else "NOTHING"
    con.execute(f"INSERT INTO main.{table} ({names}) SELECT {names} FROM r.{table} WHERE true "
                f"ON CONFLICT ({', '.join(key)}) DO {then}")
    return con.execute(f"SELECT count(*) FROM main.{table}").fetchone()[0] - before


# Returns: (the title ``title`` is the next of, its number: "my session #2" gives "my session", 2); (None, 0) where it is none.
def _numbered(title: str | None) -> tuple[str | None, int]:
    stem, mark, number = (title or "").rpartition(" #")
    return (stem, int(number)) if mark and len(number) <= 15 and number.isdecimal() else (None, 0)


# Returns: The title that ``title`` is of the lineage of.
def _stem(title: str) -> str:
    stem = _numbered(title)[0]
    return title if stem is None else stem


# Gives each session in r whose title another has already, in the home or before it in r, the next in its lineage
#   ("my session" -> "my session #2"), since titles are unique (Hermes's own next_title_in_lineage rule: the bare title
#   counts as #1). One the home gave such a title before, as the run was merged the first time, keeps it.
def _titled(con) -> None:
    con.execute("CREATE INDEX IF NOT EXISTS r.titles ON sessions (title)")
    same = con.execute("SELECT x.id, x.title, (SELECT title FROM main.sessions AS h WHERE h.id = x.id) FROM r.sessions AS x "
                       "WHERE title IS NOT NULL AND ("
                       "EXISTS (SELECT 1 FROM main.sessions AS m WHERE m.title = x.title AND m.id <> x.id) OR "
                       "EXISTS (SELECT 1 FROM r.sessions AS y WHERE y.title = x.title AND y.rowid < x.rowid))").fetchall()
    last = {_stem(title): 1 for _sid, title, _had in same}
    # (Each title is looked at once, however many begin alike.)
    for schema in ("main", "r") if last else ():
        for title, in con.execute(f"SELECT title FROM {schema}.sessions WHERE title IS NOT NULL"):
            stem, number = _numbered(title)
            if number > last.get(stem, number):
                last[stem] = number
    for sid, title, had in same:
        stem = _stem(title)
        if _numbered(had)[0] == stem:
            con.execute("UPDATE r.sessions SET title = ? WHERE id = ?", (had, sid))
            continue
        while True:
            last[stem] += 1
            one = f"{stem} #{last[stem]}"
            if not any(con.execute(f"SELECT 1 FROM {schema}.sessions WHERE title = ?", (one,)).fetchone()
                       for schema in ("main", "r")):
                break
        con.execute("UPDATE r.sessions SET title = ? WHERE id = ?", (one, sid))


# Inserts the messages the run added, those after id ``last`` (with ids the home assigns), but for those up to id
#   ``before``, which an earlier merge of it did, and updates those it changed.
# Returns: How many it inserted.
def _merge_messages(con, last: int, before: int) -> int:
    cols = [c for c in _columns(con, MESSAGES) if c not in FRESH]
    names = ", ".join(cols)
    inserted = con.execute(f"INSERT INTO main.{MESSAGES} ({names}) SELECT {names} FROM r.{MESSAGES} WHERE id > ? ORDER BY id",
                           (max(last, before),)).rowcount
    # (Which of the home's each is, in one reading of the sessions they are in.)
    con.execute("CREATE TEMP TABLE same (uid TEXT PRIMARY KEY, id INTEGER)")
    con.execute(f"INSERT OR IGNORE INTO temp.same SELECT message_uid, id FROM main.{MESSAGES} WHERE session_id IN "
                f"(SELECT session_id FROM r.{MESSAGES} WHERE id <= ?)", (max(last, before),))
    rest = [c for c in cols if c != "message_uid"]
    changed = f"FROM r.{MESSAGES} AS x JOIN temp.same AS s ON s.uid = x.message_uid WHERE x.id <= {max(last, before)}"
    with _once_each(con, changed):
        for home, *values in con.execute(f"SELECT s.id, {', '.join('x.' + c for c in rest)} {changed} ORDER BY x.id"):
            con.execute(f"UPDATE main.{MESSAGES} SET {', '.join(f'{c} = ?' for c in rest)} WHERE id = ?", (*values, home))
    return inserted


# What Hermes' own triggers do for each message that is changed with what belongs to it, done once after the home's messages
#   that ``changed`` selects (x: what each becomes; s: its id there) were changed in here: its session has another
#   revision; and where one is seen now that was not, or no more, those that are shown as one with it are in the place of
#   the first that is seen. (For each message those would write its session's whole row, or look at all of these.)
@contextlib.contextmanager
def _once_each(con, changed: str):
    each = {name: con.execute("SELECT sql FROM main.sqlite_master WHERE type = 'trigger' AND name = ?", (name,)).fetchone()[0]
            for name in ("messages_transcript_revision_update", "messages_display_revision_update",
                         "messages_display_visibility_update")}
    for name in each:
        con.execute(f"DROP TRIGGER main.{name}")
    con.execute("CREATE TEMP TABLE shown (sid TEXT, one BLOB, first INTEGER, PRIMARY KEY (sid, one)) WITHOUT ROWID")
    for of in ("m", "x"):
        con.execute(f"INSERT OR IGNORE INTO temp.shown (sid, one) SELECT {of}.session_id, {of}.display_identity "
                    f"{changed.replace(' WHERE ', f' JOIN main.{MESSAGES} AS m ON m.id = s.id WHERE ')} "
                    f"AND {of}.display_identity IS NOT NULL "
                    "AND (m.active = 1 OR m.compacted = 1) <> (x.active = 1 OR x.compacted = 1)")
    yield
    con.execute("UPDATE main.sessions SET transcript_revision = transcript_revision + 1 WHERE id IN "
                f"(SELECT x.session_id {changed})")
    seen = "(active = 1 OR compacted = 1)"
    con.execute(f"INSERT OR REPLACE INTO temp.shown SELECT session_id, display_identity, min(id) FROM main.{MESSAGES} "
                f"WHERE {seen} AND (session_id, display_identity) IN (SELECT sid, one FROM temp.shown) GROUP BY 1, 2")
    con.execute(f"UPDATE main.{MESSAGES} SET display_order = s.first FROM temp.shown AS s WHERE s.sid = session_id "
                f"AND s.one = display_identity AND s.first IS NOT NULL AND {seen}")
    for sql in each.values():
        con.execute(sql)
