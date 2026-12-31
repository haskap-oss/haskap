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
#   The rest of state.db (its gateway's runtime state) is the run's own and is not merged.
# Used by: adapters/hermes_agent_adapter/runner.py (prepare: start_copy; interpret:
#   merge_back), adapters/hermes_agent_adapter/kept.py (forget),
#   tests/entries/test_hermes_agent_adapter.py, tests/entries/test_entry_kept.py.

from __future__ import annotations

import contextlib
import os
import re
import sqlite3
from pathlib import Path

from adapters._shared import own_sessions
from harness.runtime import anchored, file_lock

# Its session history's tables keyed by their own ids, merged by key.
KEYED = ("system_prompts", "sessions", "session_model_usage")
MESSAGES = "messages"
# The sessions the person forgot (one id a line), beside the home's database.
FORGOTTEN = "forgotten-sessions.txt"
# Columns of a message the home assigns afresh (its id; its display order, which Hermes's
# trigger derives from the id).
FRESH = ("id", "display_order")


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
    # history, of SQLite's own files beside it or of the lock is taken away, never followed.)
    for at in (db, lock, *(db.with_name(db.name + x) for x in ("-wal", "-shm", "-journal"))):
        if at.is_symlink():
            at.unlink(missing_ok=True)
    with open(lock, "a") as fh:
        file_lock.flock(fh.fileno(), file_lock.LOCK_EX)
        try:
            yield
        finally:
            file_lock.flock(fh.fileno(), file_lock.LOCK_UN)


# Gives a run its copy of the home's session store: ``run_db`` to work on and ``base_db`` to
# merge against when it ends (both copies of ``kept_db`` taken under its lock); nothing when the
# home has none yet. Its earlier sessions work in ``workspace`` there (_as_history).
def start_copy(kept_db: Path, run_db: Path, base_db: Path, workspace: Path | None = None) -> None:
    if not kept_db.is_file() or kept_db.is_symlink():
        return
    with _locked(kept_db):
        copy_db(kept_db, run_db)
    if workspace is not None:
        with contextlib.closing(sqlite3.connect(run_db)) as con:
            _as_history(con, workspace)
            con.commit()
    copy_db(run_db, base_db)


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
    if _has(con, "main", "state_meta"):
        con.execute("DELETE FROM state_meta WHERE key GLOB 'gateway.local_*'")
    if _has(con, "main", "gateway_routing"):
        con.execute("DELETE FROM gateway_routing WHERE session_key GLOB 'agent:*:local:*'")


def _columns(con, schema: str, table: str) -> list[str]:
    return [r[1] for r in con.execute(f"PRAGMA {schema}.table_info({table})")]


def _key(con, table: str) -> list[str]:
    rows = sorted((r[5], r[1]) for r in con.execute(f"PRAGMA main.table_info({table})") if r[5])
    return [name for _n, name in rows]


def _has(con, schema: str, table: str) -> bool:
    return con.execute(f"SELECT 1 FROM {schema}.sqlite_master WHERE type='table' AND name=?",
                       (table,)).fetchone() is not None


# Returns: The ids of the sessions the person forgot, kept beside ``kept_db``.
def forgotten(kept_db: Path) -> set[str]:
    try:
        text = (Path(kept_db).parent / FORGOTTEN).read_text(encoding="utf-8")
    except OSError:
        return set()
    return {x.strip() for x in text.splitlines() if x.strip()}


# Forgets session ``session_id``: its row, its messages and its model usage leave the home's
# database (under its merge lock), and its id is kept so no run's merge brings it back.
# Returns: Whether the home had it.
def forget(kept_db: Path, session_id: str) -> bool:
    session_id = str(session_id or "")
    if not session_id or not Path(kept_db).is_file() or Path(kept_db).is_symlink():
        return False
    with _locked(kept_db):
        con = sqlite3.connect(Path(kept_db).resolve().as_uri(), uri=True, timeout=120,
                              isolation_level=None)
        try:
            con.execute("BEGIN IMMEDIATE")
            had = con.execute("SELECT 1 FROM sessions WHERE id = ?",
                              (session_id,)).fetchone() is not None
            for table in (MESSAGES, "session_model_usage"):
                if _has(con, "main", table):
                    con.execute(f"DELETE FROM main.{table} WHERE session_id = ?", (session_id,))
            con.execute("DELETE FROM main.sessions WHERE id = ?", (session_id,))
            con.execute("COMMIT")
        except BaseException:
            with contextlib.suppress(sqlite3.Error):
                con.execute("ROLLBACK")
            raise
        finally:
            con.close()
        if had:
            gone = forgotten(kept_db) | {session_id}
            note = Path(kept_db).parent / FORGOTTEN
            anchored.put_bytes(note.parent, note.name,
                               "".join(x + "\n" for x in sorted(gone)).encode())
    return had


# Merges what the run added and changed in ``run_db`` (against its baseline ``base_db``, absent
# for a run that started with no store) into the home's ``kept_db``; the run's store becomes the
# home's when the home has none.
# Returns: {"sessions": rows the home gained, "messages": messages it gained}.
# Errors: ValueError for what the run left that is no history (it can write there): it is not opened.
def merge_back(run_db: Path, base_db: Path | None, kept_db: Path) -> dict:
    got = {"sessions": 0, "messages": 0}
    if not run_db.is_file():
        return got
    if not own_sessions.database(run_db):
        raise ValueError("the run left a link or a pipe in its place, or beside it")
    kept_db.parent.mkdir(parents=True, exist_ok=True)
    with _locked(kept_db):
        if not kept_db.is_file():
            copy_db(run_db, kept_db)
            with contextlib.closing(sqlite3.connect(kept_db)) as con:
                got["sessions"] = con.execute("SELECT count(*) FROM sessions").fetchone()[0] \
                    if _has(con, "main", "sessions") else 0
            return got
        base = base_db if base_db is not None and base_db.is_file() else None
        con = sqlite3.connect(kept_db.resolve().as_uri(), uri=True, timeout=120,
                              isolation_level=None)
        try:
            con.execute("PRAGMA foreign_keys=OFF")
            con.execute("ATTACH DATABASE ? AS r", (_ro(run_db),))
            if base is not None:
                con.execute("ATTACH DATABASE ? AS b", (_ro(base),))
            con.execute("BEGIN IMMEDIATE")
            for table in KEYED:
                if _has(con, "main", table) and _has(con, "r", table):
                    n = _merge_keyed(con, table, base is not None)
                    if table == "sessions":
                        got["sessions"] = n
            if _has(con, "main", MESSAGES) and _has(con, "r", MESSAGES):
                got["messages"] = _merge_messages(con, base is not None)
            # What the person forgot stays forgotten, whatever the run still held.
            for sid in forgotten(kept_db):
                for table in (MESSAGES, "session_model_usage"):
                    if _has(con, "main", table):
                        con.execute(f"DELETE FROM main.{table} WHERE session_id = ?", (sid,))
                if _has(con, "main", "sessions"):
                    con.execute("DELETE FROM main.sessions WHERE id = ?", (sid,))
            con.execute("COMMIT")
        except BaseException:
            with contextlib.suppress(sqlite3.Error):
                con.execute("ROLLBACK")
            raise
        finally:
            con.close()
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
