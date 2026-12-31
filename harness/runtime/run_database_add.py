# harness/runtime/run_database_add.py
# Purpose: Adds the rows of one SQLite database to another that an agent may have open, in a process of its own: a run
#   can shorten the shared memory they both use, for which the system ends whoever reads it.
# Used by: harness/runtime/run_database.py starts it with Haskap's Python alone (-I): so it imports nothing of Haskap.
#
# Its words are the database to add to, the one the rows are of, for how many seconds a lock is waited for, and the
# tables whose "id" is only a count. It says "ready" once it has the database to itself, reads "go" (anything else: it
# changes nothing), and says "done"; or the reason.

from __future__ import annotations

import sqlite3
import sys
from contextlib import closing
from pathlib import Path


def main(at: str, extra: str, wait: str, *anew: str) -> str:
    with closing(sqlite3.connect(f"{Path(at).absolute().as_uri()}?mode=rw", uri=True, timeout=float(wait),
                                 isolation_level=None)) as b:
        b.execute("PRAGMA trusted_schema=OFF")
        b.execute("ATTACH DATABASE ? AS extra", (f"{Path(extra).absolute().as_uri()}?mode=ro",))
        b.execute("BEGIN IMMEDIATE")
        here = set(_tables(b, "main"))
        print("ready", flush=True)
        if sys.stdin.readline().strip() != "go":
            b.execute("ROLLBACK")
            return "nothing was asked"
        for table in _tables(b, "extra"):
            known = _columns(b, table, "main") if table in here else []
            both = [c for c in _columns(b, table, "extra") if c in known and not (table in anew and c == "id")]
            if both:
                names = ", ".join(f'"{c}"' for c in both)
                b.execute(f'INSERT OR IGNORE INTO main."{table}" ({names}) SELECT {names} FROM extra."{table}"')
        b.execute("COMMIT")
    return "done"


def _tables(b: sqlite3.Connection, schema: str) -> list[str]:
    return [n for (n,) in b.execute(f"SELECT name FROM {schema}.sqlite_master WHERE type='table'")
            if '"' not in n and not n.startswith("sqlite_")]


def _columns(b: sqlite3.Connection, table: str, schema: str) -> list[str]:
    return [r[1] for r in b.execute(f'PRAGMA {schema}.table_info("{table}")') if '"' not in r[1]]


if __name__ == "__main__":
    try:
        print(main(*sys.argv[1:]), flush=True)
    except sqlite3.Error as exc:
        print(str(exc).replace("\n", " ") or "it failed", flush=True)
