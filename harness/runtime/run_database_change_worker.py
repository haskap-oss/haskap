# harness/runtime/run_database_change_worker.py
# Purpose: Changes a SQLite database a run made, in a process of its own: whatever the database is built to do, it costs
#   no more than the time, memory and disk this process may have, and ends only this process.
# Used by: harness/runtime/run_database_change.py starts it with Haskap's Python alone (-I -S): so it imports nothing of
#   Haskap but the file beside it. On Linux it is in a jail as well (harness/runtime/jail.py).
#
# It reads one line, a JSON object: "do", "to" (the database that is made or changed), "cpu" (seconds of processor time),
# "file" (how long one file may become), and what that function below names. It answers with what the function returns,
# or as run_database_read.py. ``add`` and ``join`` are a talk instead: it says "ready" once it has the database to itself, reads
# "go" (anything else: it changes nothing), says "writing", from when on it is not to be ended, and "written", reads "there"
# (anything else: what it wrote is in a log that was taken away, as if it had changed nothing), and says "done"; or the reason.
# Before it says that there is a clash it says "looked", and reads the same.

from __future__ import annotations

import hashlib
import importlib.util
import os
import sqlite3
import sys
import uuid
from contextlib import closing, suppress
from pathlib import Path

# The memory SQLite may use, and this whole process, in bytes.
HEAP, MEMORY = 512 << 20, 1 << 30
# The last words of ``join`` but "done": that, and something is not in it; and nothing is, a row was changed in both.
PARTLY, CLASH = "partly", "a row was changed in both"
# That of both when what they wrote is in a log no agent reads any more.
GONE = "it was replaced meanwhile"
# How often it looks what sessions are in a database that others write in, before they wait for it.
TRIES = 4


def _beside(name: str):
    spec = importlib.util.spec_from_file_location(name, Path(__file__).with_name(f"{name}.py"))
    assert spec is not None and spec.loader is not None
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


def main(ask: dict) -> dict:
    return {"copy": copy, "cut": cut, "rename": rename}[ask["do"]](ask)


# Returns: The database ``at``, open; what it needs a file for meanwhile is beside the one that is made.
def _open(at: str, ask: dict, mode: str = "rwc") -> sqlite3.Connection:
    os.environ["SQLITE_TMPDIR"] = os.path.dirname(ask["to"])
    b = sqlite3.connect(f"{Path(at).absolute().as_uri()}?mode={mode}", uri=True, isolation_level=None,
                        timeout=float(ask.get("wait", 5)))
    # (The log of an agent's database may be one the agent was done with by now, and took away: SQLite would write that into the
    #   database again as it is closed. What is written here goes in by ``_settled``.)
    if mode != "rwc":
        b.setconfig(sqlite3.SQLITE_DBCONFIG_NO_CKPT_ON_CLOSE, True)
        b.execute("PRAGMA wal_autocheckpoint=0")
    b.execute(f"PRAGMA hard_heap_limit={HEAP}")
    b.execute("PRAGMA trusted_schema=OFF")
    return b


# Commits what was done in database "main"; once whoever started this says that it is in the log an agent reads, takes it from
#   there into the database itself, as far as no agent reads it now. (While this has it open, no other takes its log away.)
# Returns: Whether it is.
def _settled(b: sqlite3.Connection) -> bool:
    print("writing", flush=True)
    b.execute("COMMIT")
    print("written", flush=True)
    if sys.stdin.readline().strip() != "there":
        return False
    with suppress(sqlite3.Error):
        b.execute("PRAGMA main.wal_checkpoint(PASSIVE)").fetchall()
    return True


# Returns: That there is a clash, once it is known that it was seen in the log an agent reads.
def _clash() -> str:
    print("looked", flush=True)
    return CLASH if sys.stdin.readline().strip() == "there" else GONE


# Copies the database "from" to "to"; "wait": for how many seconds a lock is waited for.
def copy(ask: dict) -> dict:
    with closing(_open(ask["from"], ask, "ro")) as a, closing(_open(ask["to"], ask)) as b:
        # (Read first: a lock is waited for so long only here.)
        a.execute("BEGIN")
        a.execute("SELECT count(*) FROM sqlite_master").fetchone()
        a.backup(b)
    return {}


# Leaves in it only what is of the sessions "ids", by "columns"; then does "then".
# Returns: "held": which of "names" a column "holds" names has in it.
def cut(ask: dict) -> dict:
    columns, held = ask["columns"], []
    with closing(_open(ask["to"], ask)) as b:
        b.execute("BEGIN")
        b.execute("CREATE TEMP TABLE haskap_kept (id TEXT PRIMARY KEY)")
        b.executemany("INSERT OR IGNORE INTO haskap_kept VALUES (?)", [(i,) for i in ask["ids"]])
        for table in _tables(b, "main"):
            column = columns.get(table) or columns.get("*")
            if column in _columns(b, table, "main"):
                b.execute(f'DELETE FROM main."{table}" WHERE "{column}" IS NULL OR "{column}" '
                          "NOT IN (SELECT id FROM haskap_kept)")
        for sql in ask["then"]:
            try:
                b.execute(sql)
            except sqlite3.OperationalError as exc:
                if "no such table" not in str(exc):
                    raise
        b.execute("COMMIT")
        # (Nothing of the others is left in its free pages.)
        b.execute("VACUUM")
        left = set(ask["names"])
        for table, column in ask["holds"].items():
            if left and column in _columns(b, table, "main"):
                for (value,) in b.execute(f'SELECT "{column}" FROM main."{table}"'):
                    text = value.decode("utf-8", "replace") if isinstance(value, bytes) else str(value)
                    found = {n for n in left if n in text}
                    held += found
                    left -= found
    return {"held": held}


# Gives the sessions whose id is among "taken" another one, in every column "columns" names.
def rename(ask: dict) -> dict:
    columns, taken = ask["columns"], set(ask["taken"])
    with closing(_open(ask["to"], ask)) as b:
        b.execute("BEGIN")
        tables = _tables(b, "main")
        ids = {str(v) for t in tables if t in columns for (v,) in b.execute(f'SELECT "{columns[t][0]}" FROM main."{t}"')}
        for old in sorted(ids & taken):
            new = f"{old}-{uuid.uuid4().hex[:8]}"
            for t in tables:
                for c in columns.get(t, columns["*"]):
                    if c in _columns(b, t, "main"):
                        b.execute(f'UPDATE main."{t}" SET "{c}" = ? WHERE "{c}" = ?', (new, old))
        b.execute("COMMIT")
    return {}


# Adds to "to" every row of "extra" but those it has; "anew": the tables whose "id" is only a count; "wait" as ``copy``.
# Returns: Its last word.
def add(ask: dict) -> str:
    with closing(_open(ask["to"], ask, "rw")) as b:
        # (One without a log is written in only at the very end: until then it can be ended at any moment.)
        if b.execute("PRAGMA journal_mode").fetchone()[0] != "wal":
            b.execute("PRAGMA cache_spill=OFF")
        b.execute("ATTACH DATABASE ? AS extra", (f"{Path(ask['extra']).absolute().as_uri()}?mode=ro",))
        b.execute("BEGIN IMMEDIATE")
        here = set(_tables(b, "main"))
        print("ready", flush=True)
        if sys.stdin.readline().strip() != "go":
            b.execute("ROLLBACK")
            return "nothing was asked"
        for table in _tables(b, "extra"):
            known = _columns(b, table, "main") if table in here else []
            both = [c for c in _columns(b, table, "extra") if c in known and not (table in ask["anew"] and c == "id")]
            if both:
                names = ", ".join(f'"{c}"' for c in both)
                b.execute(f'INSERT OR IGNORE INTO main."{table}" ({names}) SELECT {names} FROM extra."{table}"')
        return "done" if _settled(b) else GONE


# Puts in "to" what was changed in "there", a copy of it made when it was "was" (None for one made anew), by "columns" as
#   ``cut``: each session that was changed in only one of them as it is there. One that went on in both stays as it is, and
#   that from there is one more, with an id of its own in the columns "links" ({table: its columns}), where there are any.
#   Of a table whose rows are of no session each row by itself. "anew", "wait" and the talk: as ``add``.
# Returns: Its last word. (CLASH also when the two do not have the same tables: a program of another version made one anew.)
def join(ask: dict) -> str:
    columns, anew, links = ask["columns"], ask["anew"], ask["links"]
    with closing(_open(ask["to"], ask, "rw")) as b:
        if b.execute("PRAGMA journal_mode").fetchone()[0] != "wal":
            b.execute("PRAGMA cache_spill=OFF")
        for name, at in (("there", ask["there"]), ("was", ask["was"])):
            b.execute(f"ATTACH DATABASE ? AS {name}", (f"{Path(at).absolute().as_uri()}?mode=ro" if at else ":memory:",))
        b.text_factory = lambda raw: raw.decode("utf-8", "surrogateescape")
        if _made(b, "main") != _made(b, "there"):
            return _clash()
        of = {t: c for t in _tables(b, "there") if (c := columns.get(t) or columns.get("*")) in _columns(b, t, "there")}
        had, new = (_sessions(b, schema, of, anew) for schema in ("was", "there"))
        for n in range(TRIES + 1):
            # (An agent at work waits only while it is written, not while it is read: that takes longer.)
            version = b.execute("PRAGMA main.data_version").fetchone()
            here = _sessions(b, "main", of, anew) if n < TRIES else None
            b.execute("BEGIN IMMEDIATE")
            if here is None:
                here = _sessions(b, "main", of, anew)
            elif b.execute("PRAGMA main.data_version").fetchone() != version:
                b.execute("ROLLBACK")
                continue
            break
        mine = [i for i, x in new.items() if had.get(i) != x != here.get(i)]
        both = {i for i in mine if here.get(i) != had.get(i)}
        gone = [i for i, x in had.items() if i not in new and here.get(i) == x]
        left = {i for i in both if not links or i is None}
        whole = not left
        print("ready", flush=True)
        if sys.stdin.readline().strip() != "go":
            b.execute("ROLLBACK")
            return "nothing was asked"
        b.execute("CREATE TEMP TABLE haskap_out (id UNIQUE)")
        b.executemany("INSERT INTO haskap_out VALUES (?)", [(i,) for i in (*gone, *(i for i in mine if i not in both))])
        b.execute("CREATE TEMP TABLE haskap_in (id UNIQUE, name UNIQUE)")
        b.executemany("INSERT INTO haskap_in VALUES (?, ?)", [
            (i, f"{i}-{uuid.uuid4().hex[:8]}" if i in both else i) for i in mine if i not in left])
        shadows = {r[1] for r in b.execute("PRAGMA main.table_list") if r[2] == "shadow"}
        # (First all that goes: a table's own triggers may make rows of another as its are put in.)
        for table, column in of.items():
            b.execute(f'DELETE FROM main."{table}" WHERE EXISTS (SELECT 1 FROM haskap_out o WHERE o.id IS main."{table}"."{column}")')
        for table in _tables(b, "there"):
            # (A word index changes what it keeps for itself as its rows are put in.)
            if table in shadows:
                continue
            if table not in of:
                if not _rows(b, table, table in anew) and not columns:
                    b.execute("ROLLBACK")
                    return _clash()
                continue
            names = [c for c in _columns(b, table, "there") if not (table in anew and c == "id")]
            named = links.get(table) or links.get("*") or ()
            values = [f'coalesce((SELECT i.name FROM haskap_in i WHERE i.id = t."{c}"), t."{c}")' if c in named else f't."{c}"'
                      for c in names]
            rows = f'FROM there."{table}" t WHERE EXISTS (SELECT 1 FROM haskap_in i WHERE i.id IS t."{of[table]}")'
            b.execute(f'INSERT OR IGNORE INTO main."{table}" ({", ".join(_quoted(names))}) SELECT {", ".join(values)} {rows}')
            # (A trigger of the table may have made one of them already, which is then left out.)
            there = b.execute(f'SELECT count(*) FROM main."{table}" m WHERE EXISTS (SELECT 1 FROM haskap_in i WHERE '
                              f'i.name IS m."{of[table]}")').fetchone()[0]
            whole = whole and there >= b.execute(f"SELECT count(*) {rows}").fetchone()[0]
        if not _settled(b):
            return GONE
    return "done" if whole else PARTLY


# Returns: {each session in database ``schema``: a digest of all its rows}, by the column of each table ``of`` has; None is
#   that of the rows that are of no session.
def _sessions(b: sqlite3.Connection, schema: str, of: dict[str, str], anew: list[str]) -> dict:
    out: dict = {}
    here = set(_tables(b, schema))
    for table, column in of.items():
        others = [set(_columns(b, table, s)) for s in ("main", "there", "was") if _columns(b, table, s)]
        names = sorted(set.intersection(*others) - ({"id"} if table in anew else set()))
        if table not in here or column not in names:
            continue
        for row in b.execute(f'SELECT "{column}", {", ".join(_quoted(names))} FROM {schema}."{table}"'):
            said = repr((table, row)).encode("utf-8", "surrogateescape")
            # (Of all in no order.)
            out[row[0]] = out.get(row[0], 0) + int.from_bytes(hashlib.blake2b(said, digest_size=16).digest())
    return out


# Returns: The tables of database ``schema``, each with the SQL that made it.
def _made(b: sqlite3.Connection, schema: str) -> list[tuple]:
    return sorted((n, str(sql)) for n, sql in b.execute(f"SELECT name, sql FROM {schema}.sqlite_master WHERE type='table'")
                  if not n.startswith("sqlite_"))


def _quoted(names: list[str]) -> list[str]:
    return [f'"{n}"' for n in names]


# Puts in table ``table`` of "main" the rows that are in "there" but not in "was", in the place of those with the same key
#   that are as they were, and takes out those that are gone from "there". ``anew``: its "id" is only a count, no key.
# Returns: False when one could not be put in: it was changed in both (the one in "main" then stays).
def _rows(b: sqlite3.Connection, table: str, anew: bool) -> bool:
    if any(r[1] == table and r[2] == "virtual" for r in b.execute("PRAGMA main.table_list")):
        return True
    had, both = _columns(b, table, "was"), [c for c in _columns(b, table, "main") if not (anew and c == "id")]
    if not both:
        return True
    names = ", ".join(_quoted(both))
    old = f'SELECT {names} FROM was."{table}"' if set(both) <= set(had) else f'SELECT {names} FROM main."{table}" WHERE 0'
    for made, of in (("new", f'SELECT {names} FROM there."{table}" EXCEPT {old} EXCEPT SELECT {names} FROM main."{table}"'),
                     ("same", f'SELECT {names} FROM main."{table}" INTERSECT {old}'),
                     ("gone", f'SELECT {names} FROM temp.haskap_same EXCEPT SELECT {names} FROM there."{table}"')):
        b.execute(f"DROP TABLE IF EXISTS temp.haskap_{made}")
        b.execute(f"CREATE TEMP TABLE haskap_{made} AS {of}")
    key = [] if anew else [r[1] for r in b.execute(f'PRAGMA main.table_info("{table}")') if r[5] and r[1] in both]
    # (Those gone are the rows that were changed, too: their new ones are put in after.)
    same = " AND ".join(f'g."{c}" IS main."{table}"."{c}"' for c in key or both)
    b.execute(f'DELETE FROM main."{table}" WHERE EXISTS (SELECT 1 FROM temp.haskap_gone g WHERE {same})')
    put = b.execute(f'INSERT OR IGNORE INTO main."{table}" ({names}) SELECT {names} FROM temp.haskap_new').rowcount
    return put == b.execute("SELECT count(*) FROM temp.haskap_new").fetchone()[0]


def _tables(b: sqlite3.Connection, schema: str) -> list[str]:
    return [n for (n,) in b.execute(f"SELECT name FROM {schema}.sqlite_master WHERE type='table'")
            if '"' not in n and not n.startswith("sqlite_")]


def _columns(b: sqlite3.Connection, table: str, schema: str) -> list[str]:
    return [r[1] for r in b.execute(f'PRAGMA {schema}.table_info("{table}")') if '"' not in r[1]]


if __name__ == "__main__":
    import json

    read = _beside("run_database_read")
    asked = json.loads(sys.stdin.readline())
    read.limited(int(asked["cpu"]), MEMORY, int(asked["file"]))
    if asked["do"] not in ("add", "join"):
        sys.stdout.write(read.answered(json.dumps(asked), main))
    else:
        try:
            print({"add": add, "join": join}[asked["do"]](asked), flush=True)
        except (sqlite3.Error, MemoryError) as exc:
            print(str(exc).replace("\n", " ")[:500] or "it takes more memory than it may use", flush=True)
