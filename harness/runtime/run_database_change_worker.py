# harness/runtime/run_database_change_worker.py
# Purpose: Changes a SQLite database a run made, in a process of its own: whatever the database is built to do, it costs
#   no more than the time, memory and disk this process may have, and ends only this process.
# Used by: harness/runtime/run_database_change.py starts it with Haskap's Python alone (-I -S): so it imports nothing of
#   Haskap but the file beside it. On Linux it is in a jail as well (harness/runtime/jail.py).
#
# It reads one line, a JSON object: "do", "to" (the database that is made or changed), "cpu" (seconds of processor time),
# "file" (how long one file may become), and what that function below names. It answers with what the function returns,
# or as run_database_read.py. Adding rows is a talk instead: it says "ready" once it has the database to itself, reads
# "go" (anything else: it changes nothing), says "writing", from when on it is not to be ended, and "done"; or the reason.

from __future__ import annotations

import importlib.util
import os
import sqlite3
import sys
import uuid
from contextlib import closing
from pathlib import Path

# The memory SQLite may use, and this whole process, in bytes.
HEAP, MEMORY = 512 << 20, 1 << 30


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
    b.execute(f"PRAGMA hard_heap_limit={HEAP}")
    b.execute("PRAGMA trusted_schema=OFF")
    return b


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
        print("writing", flush=True)
        b.execute("COMMIT")
    return "done"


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
    if asked["do"] != "add":
        sys.stdout.write(read.answered(json.dumps(asked), main))
    else:
        try:
            print(add(asked), flush=True)
        except (sqlite3.Error, MemoryError) as exc:
            print(str(exc).replace("\n", " ")[:500] or "it takes more memory than it may use", flush=True)
