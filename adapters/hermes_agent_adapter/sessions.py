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
# The merge, table by table, of the run's database (attached as r) against its baseline (b):
#   * sessions, system_prompts, session_model_usage (each keyed by its own id, a session id or a
#     hash): a row the home lacks is inserted; a row the run changed (it differs from the
#     baseline's) is updated in the home's to the run's; a new session whose title the home
#     already gives another takes the next in its lineage ("title #2"), as Hermes names one;
#   * messages (keyed by an autoincrement id, which two runs started from the same baseline both
#     use): each message the run added (an id past the baseline's last) is inserted with a new
#     id the home assigns, in the run's order (its display order recomputed by Hermes's own
#     trigger, its search index by its own); a message the run changed is updated in place,
#     found by its message_uid.
#   Hermes's own triggers run as they do for its own writes. Nothing a run deleted is deleted
#   from the home (a merge never loses a row). Only the columns both databases have are copied.
#   A session the person forgot (forget: removed from the home's database with its messages
#   and model usage, under the same lock, and its id kept in FORGOTTEN beside the database) is
#   never merged back by a run that still holds it.
#   The rest of state.db (its gateway's runtime state) is the run's own and is not merged, nor kept from
#   the first run, whose copy is the home's first: a run writes in that file as it likes, and a later one
#   of any project obeys what is there (work its gateway still had to do, a loop, a trigger that writes
#   such a row). So the home's database, and each copy a run is given, holds the history's tables alone,
#   Hermes's own triggers on them that write nowhere else, and the numbers it keeps of its search index
#   (_only_history: also of a home an earlier version left, or one still open writes).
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
import json
import os
import re
import shutil
import sqlite3
import stat
import sys
import tempfile
from pathlib import Path

from adapters._shared import own_sessions
from harness.entries.homes import programs
from harness.runtime import anchored, file_lock

# Its session history's tables keyed by their own ids, merged by key.
KEYED = ("system_prompts", "sessions", "session_model_usage")
MESSAGES = "messages"
# Its search index of them, and the views it reads them by.
INDEX = re.compile(r"messages_fts(_trigram)?(_(data|idx|content|docsize|config))?")
VIEWS = ("messages_fts_src", "messages_fts_trigram_src")
# Where it keeps its own numbers, and each session's goal (its hermes_cli/goals.py); the numbers that are of
# the history: how far its index and its own repair of old rows are.
META, GOAL = "state_meta", "goal:"
NUMBER = re.compile(r"(fts|legacy_refusal_repair|message_uid_backfill)[a-z_]*|db_file_generation")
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
# The lock on that work, in the folder that holds it: a run could take the one beside the database away.
LOCK = ".history.lock"
# The finished history there, for as long as it takes to put it in the home (_put_back).
READY = "history.ready"


# Copies SQLite database ``src`` to ``dest`` whole (SQLite's backup: its write-ahead log
# included), replacing ``dest`` only once the copy is complete. What an earlier try of the run left
# of SQLite's own beside them goes first: a journal can name any file for SQLite to delete as it
# opens the database it is beside.
def copy_db(src: Path, dest: Path) -> None:
    tmp = dest.with_name(dest.name + ".copying")
    for at in (tmp, *(p.with_name(p.name + x) for p in (tmp, dest) for x in ("-journal", "-wal", "-shm"))):
        at.unlink(missing_ok=True)
    with contextlib.closing(sqlite3.connect(_ro(src), uri=True)) as a, \
            contextlib.closing(sqlite3.connect(tmp)) as b:
        a.backup(b)
    os.replace(tmp, dest)


# Returns: ``db``'s URI opening it read-only (its path escaped).
def _ro(db: Path) -> str:
    return Path(db).resolve().as_uri() + "?mode=ro"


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
#   stood beside it, in words).
# Errors: OSError, sqlite3.Error when it cannot be copied or opened.
@contextlib.contextmanager
def _taken(kept_db: Path):
    rooms = programs(kept_db.parent)
    file_lock.mkdir_private(rooms, parents=True, exist_ok=True)
    with _held(rooms / LOCK):
        if (rooms / READY).is_file():
            _into_place(rooms / READY, kept_db)    # (Haskap was stopped as it did.)
        with _copy(kept_db, rooms) as (own, left):
            yield own, left


@contextlib.contextmanager
def _copy(kept_db: Path, rooms: Path):
    home, left = kept_db.parent, []
    with tempfile.TemporaryDirectory(prefix=ROOM, dir=rooms, ignore_cleanup_errors=True) as room:
        for old in (r for r in rooms.glob(f"{ROOM}*") if r != Path(room)):
            shutil.rmtree(old, ignore_errors=True)    # (Of one that was cut off: one at a time is at work.)
        own = Path(room) / kept_db.name
        try:
            anchored.put_file(home, kept_db.name, room, own.name)
        except FileNotFoundError:
            pass
        except anchored.UnsafePath:
            left.append(f"{kept_db.name}, which is no file")
        for end in ("-journal", "-wal") if own.is_file() else ():
            name = kept_db.name + end
            try:
                anchored.put_file(home, name, room, name)
            except FileNotFoundError:
                continue
            except anchored.UnsafePath:
                left.append(f"{name}, which is no file")
                continue
            if end == "-journal" and _names_another(Path(room) / name):
                (Path(room) / name).unlink()
                left.append(f"{name}, which names another file for SQLite to delete")
        if own.is_file():
            with contextlib.closing(sqlite3.connect(own)) as con:
                # (All in the one file from here on.)
                con.execute("PRAGMA journal_mode=DELETE").fetchall()
        yield own, left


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
    with open(own, "rb+") as fh:
        os.fsync(fh.fileno())
    file_lock.replace(own, ready)
    file_lock.fsync_dir(ready.parent)
    _into_place(ready, kept_db)


# Returns: Whether the home of ``kept_db`` has a history, there or on its way there.
def _has_one(kept_db: Path) -> bool:
    return (kept_db.is_file() and not kept_db.is_symlink()) or (programs(kept_db.parent) / READY).is_file()


# Moves ``ready`` to the place of ``kept_db`` in one step, once nothing is left that stood beside that.
def _into_place(ready: Path, kept_db: Path) -> None:
    with anchored.own_way(kept_db.parent, kept_db.name) as (folder, name):
        for end in BESIDE:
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
    anchored.put_file(ready.parent, ready.name, kept_db.parent, kept_db.name)
    ready.unlink()


# Gives a run its copy of the home's session store: ``run_db`` to work on and ``base_db`` to
# merge against when it ends (both copies of ``kept_db`` taken under its lock); nothing when the
# home has none yet. Its earlier sessions work in ``workspace`` there (_as_history).
def start_copy(kept_db: Path, run_db: Path, base_db: Path, workspace: Path | None = None) -> None:
    if not _has_one(kept_db):
        return
    with _locked(kept_db), _taken(kept_db) as (own, _left):
        if not own.is_file():
            return
        copy_db(own, run_db)
    with contextlib.closing(sqlite3.connect(run_db, isolation_level=None)) as con:
        con.execute("BEGIN IMMEDIATE")
        _only_history(con)
        if workspace is not None:
            _as_history(con, workspace)
        con.execute("COMMIT")
    copy_db(run_db, base_db)


# Takes all but the history out of ``con``'s main database, in the caller's transaction (see the header).
# Errors: sqlite3.Error when that cannot be done: it is not used.
def _only_history(con) -> None:
    numbers, goals = _numbers(con), _goals(con, "main")
    made = con.execute("SELECT type, name, tbl_name, sql FROM main.sqlite_master").fetchall()
    for name in (name for kind, name, _t, _s in made if kind == "trigger"):
        con.execute(f"DROP TRIGGER main.{_quoted(name)}")
    for name in (name for kind, name, _t, _s in made if kind == "view" and name not in VIEWS):
        con.execute(f"DROP VIEW main.{_quoted(name)}")
    # (A virtual table takes its own tables with it: those first.)
    for _virtual, name in sorted((not str(sql or "").upper().startswith("CREATE VIRTUAL"), name)
                                 for kind, name, _t, sql in made if kind == "table"
                                 and not (_of_history(name) or name.startswith("sqlite_"))):
        con.execute(f"DROP TABLE IF EXISTS main.{_quoted(name)}")
    con.execute(f"CREATE TABLE main.{META} (key TEXT PRIMARY KEY, value TEXT)")
    con.executemany(f"INSERT INTO main.{META} (key, value) VALUES (?, ?)", [*numbers.items(), *goals.items()])
    for name, table, sql in ((n, t, s) for kind, n, t, s in made if kind == "trigger" and s and _of_history(t)):
        with contextlib.suppress(sqlite3.Error):
            con.execute(sql)
        if _has(con, "main", name, "trigger") and not _stays(con, table):
            con.execute(f"DROP TRIGGER main.{_quoted(name)}")


def _quoted(name: str) -> str:
    return '"' + name.replace('"', '""') + '"'


def _of_history(table: str) -> bool:
    return table in (*KEYED, MESSAGES, "schema_version") or bool(INDEX.fullmatch(table))


# Returns: Whether the triggers on ``table`` write in the history's own tables alone, by what SQLite says it would do
#   (it compiles each statement that starts them, and runs none).
def _stays(con, table: str) -> bool:
    beyond = []

    def would(action, on, _column, _schema, trigger):
        if trigger and action in (sqlite3.SQLITE_INSERT, sqlite3.SQLITE_UPDATE, sqlite3.SQLITE_DELETE) \
                and not _of_history(str(on).lower()):
            beyond.append(on)
        return sqlite3.SQLITE_OK

    into = f"main.{_quoted(table)}"
    con.set_authorizer(would)
    try:
        for statement in (f"INSERT INTO {into} DEFAULT VALUES", f"DELETE FROM {into}",
                          f"UPDATE {into} SET " + ", ".join(f"{q} = {q}" for q in map(_quoted, _columns(con, "main", table)))):
            con.execute(f"EXPLAIN {statement}").fetchall()
    except sqlite3.Error:
        return False    # (Of a table that is gone: Hermes makes both again as it opens the file.)
    finally:
        con.set_authorizer(None)
    return not beyond


# Returns: {name: value} of the numbers of the history (NUMBER) in ``con``'s main database.
def _numbers(con) -> dict[str, str]:
    if not _has(con, "main", META):
        return {}
    return {k: str(v) for k, v in con.execute(f"SELECT key, value FROM main.{META}")
            if isinstance(k, str) and NUMBER.fullmatch(k) and re.fullmatch(r"[A-Za-z0-9._-]{1,80}", str(v))}


# Returns: {its key: the goal, as it is kept (_goal)} of each session in database ``schema`` of ``con``.
def _goals(con, schema: str) -> dict[str, str]:
    if not (_has(con, schema, META) and _has(con, schema, "sessions")):
        return {}
    there = {f"{GOAL}{sid}" for (sid,) in con.execute(f"SELECT id FROM {schema}.sessions")}
    found = {k: _goal(v) for k, v in con.execute(f"SELECT key, value FROM {schema}.{META}")
             if isinstance(k, str) and k.startswith(GOAL) and k in there}
    return {k: v for k, v in found.items() if v}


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
    for command in (str(g.get("command") or "").strip() for g in gates if isinstance(g, dict)):
        line = f"Run this in the terminal, and it passes: {command}"
        if command and line not in asked:
            asked = [*asked, line]
    return json.dumps({**goal, "subgoals": asked, "gates": []})


# Makes each session an earlier run made on this computer plain history in ``con``: without the
# launch it was made with (its folder, its programs' paths, its settings, all of that run), which
# Hermes would otherwise hold it to, refusing to go on where that run's folder is gone. Hermes
# takes such history up with the settings of the run that goes on with it (its own
# gateway/session_local_migration.py), in ``workspace``. Sessions of its messaging platforms keep
# their routes.
def _as_history(con, workspace: Path) -> None:
    cols = _columns(con, "main", "sessions") if _has(con, "main", "sessions") else []
    if not {"source", "cwd"} <= set(cols):
        return
    made = "COALESCE(NULLIF(created_source, 'local'), 'cli')" if "created_source" in cols else "'cli'"
    clear = "".join(f", {c}=NULL" for c in ("session_key", "chat_id", "chat_type", "origin_json",
                                            "user_id") if c in cols)
    own = "source='local'" + (" OR session_key GLOB 'agent:*:local:*'" if "session_key" in cols
                              else "")
    con.execute(f"UPDATE sessions SET source=CASE source WHEN 'local' THEN {made} ELSE source END"
                f"{clear} WHERE {own}")
    con.execute("UPDATE sessions SET cwd=? WHERE cwd IS NOT NULL AND cwd != ''",
                (str(workspace),))


def _columns(con, schema: str, table: str) -> list[str]:
    return [r[1] for r in con.execute(f"PRAGMA {schema}.table_info({table})")]


def _key(con, table: str) -> list[str]:
    rows = sorted((r[5], r[1]) for r in con.execute(f"PRAGMA main.table_info({table})") if r[5])
    return [name for _n, name in rows]


def _has(con, schema: str, name: str, kind: str = "table") -> bool:
    return con.execute(f"SELECT 1 FROM {schema}.sqlite_master WHERE type=? AND name=?",
                       (kind, name)).fetchone() is not None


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
    with _locked(kept_db), _taken(kept_db) as (own, _left):
        con = sqlite3.connect(own, isolation_level=None)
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
            _put_back(own, kept_db)
            gone = forgotten(kept_db) | {session_id}
            note = Path(kept_db).parent / FORGOTTEN
            anchored.put_bytes(note.parent, note.name,
                               "".join(x + "\n" for x in sorted(gone)).encode())
    return had


# Takes session ``sid``, its messages, its model usage and its goal out of ``con``'s main database.
def _without(con, sid: str) -> None:
    for table, column, value in ((MESSAGES, "session_id", sid), ("session_model_usage", "session_id", sid),
                                 (META, "key", f"{GOAL}{sid}"), ("sessions", "id", sid)):
        if _has(con, "main", table):
            con.execute(f"DELETE FROM main.{table} WHERE {column} = ?", (value,))


# Merges what the run added and changed in ``run_db`` (against its baseline ``base_db``, absent
# for a run that started with no store) into the home's ``kept_db``; the history in the run's store
# becomes the home's when the home has none.
# Returns: {"sessions": rows the home gained, "messages": messages it gained}. ``said`` is given, in words, each thing
#   beside the home's database that was left out and taken away (_taken).
# Errors: ValueError for what the run left that is no history (it can write there): it is not opened.
def merge_back(run_db: Path, base_db: Path | None, kept_db: Path, said: list | None = None) -> dict:
    said = [] if said is None else said
    got = {"sessions": 0, "messages": 0}
    if not run_db.is_file():
        return got
    if not own_sessions.database(run_db):
        raise ValueError("the run left a link or a pipe in its place, or beside it")
    kept_db.parent.mkdir(parents=True, exist_ok=True)
    with _locked(kept_db), _taken(kept_db) as (own, left):
        if not own.is_file():
            # (The home has it only once nothing but the history is in it.)
            copy_db(run_db, own)
            with contextlib.closing(sqlite3.connect(own, isolation_level=None)) as con:
                con.execute("BEGIN IMMEDIATE")
                _only_history(con)
                con.execute("COMMIT")
                con.execute("PRAGMA journal_mode=DELETE").fetchall()
                got["sessions"] = con.execute("SELECT count(*) FROM sessions").fetchone()[0] \
                    if _has(con, "main", "sessions") else 0
            _put_back(own, kept_db)
            said.extend(left)
            return got
        base = base_db if base_db is not None and base_db.is_file() else None
        con = sqlite3.connect(own, uri=True, isolation_level=None)
        try:
            con.execute("PRAGMA foreign_keys=OFF")
            con.execute("ATTACH DATABASE ? AS r", (_ro(run_db),))
            if base is not None:
                con.execute("ATTACH DATABASE ? AS b", (_ro(base),))
            con.execute("BEGIN IMMEDIATE")
            _only_history(con)
            for table in KEYED:
                if _has(con, "main", table) and _has(con, "r", table):
                    n = _merge_keyed(con, table, base is not None)
                    if table == "sessions":
                        got["sessions"] = n
            if _has(con, "main", MESSAGES) and _has(con, "r", MESSAGES):
                got["messages"] = _merge_messages(con, base is not None)
            before = _goals(con, "b") if base is not None else {}
            con.executemany(f"INSERT OR REPLACE INTO main.{META} (key, value) VALUES (?, ?)",
                            [(k, v) for k, v in _goals(con, "r").items() if before.get(k) != v])
            # What the person forgot stays forgotten, whatever the run still held.
            for sid in forgotten(kept_db):
                _without(con, sid)
            con.execute("COMMIT")
        except BaseException:
            with contextlib.suppress(sqlite3.Error):
                con.execute("ROLLBACK")
            raise
        finally:
            con.close()
        _put_back(own, kept_db)
        said.extend(left)
    return got


# Merges table ``table`` (keyed by its own id) of the run's database into the home's: the rows
# the home lacks are inserted, those the run changed since its baseline (``has_base``) updated in
# place (never deleted and re-inserted, so nothing that refers to them is touched). A session
# whose title another session in the home already has takes the next in its lineage, as Hermes
# names one ("my session" -> "my session #2"), since its titles are unique.
# Returns: How many rows the home gained.
def _merge_keyed(con, table: str, has_base: bool) -> int:
    rcols = set(_columns(con, "r", table))
    cols = [c for c in _columns(con, "main", table) if c in rcols]
    key = [k for k in _key(con, table) if k in rcols]
    if not key:
        return 0
    names = ", ".join(cols)
    on = " AND ".join(f"m.{k} = x.{k}" for k in key)
    new = con.execute(f"SELECT {names} FROM r.{table} AS x WHERE NOT EXISTS "
                      f"(SELECT 1 FROM main.{table} AS m WHERE {on})").fetchall()
    changed = []
    if has_base and _has(con, "b", table) and set(cols) <= set(_columns(con, "b", table)):
        changed = con.execute(f"SELECT {names} FROM r.{table} "
                              f"EXCEPT SELECT {names} FROM b.{table}").fetchall()
    rest = [c for c in cols if c not in key]
    marks = ", ".join("?" for _ in cols)
    upsert = (f" ON CONFLICT ({', '.join(key)}) DO UPDATE SET "
              + ", ".join(f"{c} = excluded.{c}" for c in rest)) if rest else \
        f" ON CONFLICT ({', '.join(key)}) DO NOTHING"
    seen = set()
    for row in [*new, *changed]:
        ident = tuple(row[cols.index(k)] for k in key)
        if ident in seen:
            continue
        seen.add(ident)
        row = list(row)
        if table == "sessions" and "title" in cols and "id" in cols:
            row = _untaken_title(con, cols, row)
        con.execute(f"INSERT INTO main.{table} ({names}) VALUES ({marks}){upsert}", row)
    return len(new)


_NUMBERED = re.compile(r"^(.*?) #(\d+)$")


# Returns: Session ``row`` with its title, when another session in the home has it already, the
#   next in its lineage (Hermes's own next_title_in_lineage rule: the bare title counts as #1).
def _untaken_title(con, cols: list[str], row: list) -> list:
    t, i = cols.index("title"), cols.index("id")
    title = row[t]
    if title is None or con.execute("SELECT 1 FROM main.sessions WHERE title = ? AND id <> ?",
                                    (title, row[i])).fetchone() is None:
        return row
    m = _NUMBERED.match(title)
    stem = m.group(1) if m else title
    like = stem.replace("\\", "\\\\").replace("%", "\\%").replace("_", "\\_") + " #%"
    taken = [r[0] for r in con.execute(
        "SELECT title FROM main.sessions WHERE title = ? OR title LIKE ? ESCAPE '\\'",
        (stem, like))]
    numbers = [int(n.group(2)) for n in (_NUMBERED.match(x) for x in taken) if n]
    row[t] = f"{stem} #{max([1, *numbers]) + 1}"
    return row


# Inserts the messages the run added (with ids the home assigns) and updates those it changed.
# Returns: How many it inserted.
def _merge_messages(con, has_base: bool) -> int:
    rcols = set(_columns(con, "r", MESSAGES))
    cols = [c for c in _columns(con, "main", MESSAGES) if c in rcols]
    last = 0
    if has_base and _has(con, "b", MESSAGES):
        last = con.execute(f"SELECT coalesce(max(id), 0) FROM b.{MESSAGES}").fetchone()[0]
    added = [c for c in cols if c not in FRESH]
    names = ", ".join(added)
    rows = con.execute(f"SELECT {names} FROM r.{MESSAGES} WHERE id > ? ORDER BY id",
                       (last,)).fetchall()
    marks = ", ".join("?" for _ in added)
    for row in rows:
        con.execute(f"INSERT INTO main.{MESSAGES} ({names}) VALUES ({marks})", row)
    inserted = len(rows)
    if has_base and "message_uid" in cols and _has(con, "b", MESSAGES):
        bcols = set(_columns(con, "b", MESSAGES))
        same = [c for c in cols if c in bcols and c not in FRESH]
        changed = con.execute(
            f"SELECT {', '.join(same)} FROM r.{MESSAGES} WHERE id <= ? "
            f"EXCEPT SELECT {', '.join(same)} FROM b.{MESSAGES}", (last,)).fetchall()
        setters = ", ".join(f"{c} = ?" for c in same if c != "message_uid")
        uid_at = same.index("message_uid")
        for row in changed:
            values = [v for i, v in enumerate(row) if i != uid_at]
            con.execute(f"UPDATE main.{MESSAGES} SET {setters} WHERE message_uid = ?",
                        (*values, row[uid_at]))
    return inserted
