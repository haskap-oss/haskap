# harness/runtime/run_database_read.py
# Purpose: Reads a few rows of a SQLite database a run made, in a process of its own: whatever the database is built to
#   do, it costs no more than the time, memory and disk this process may have, and ends only this process. What it
#   answers is data alone.
# Used by: harness/runtime/run_database.py starts it with Haskap's Python alone (-I -S): so it imports nothing of Haskap;
#   harness/runtime/run_database_change_worker.py takes its limits and the form of its answers.
#   On Linux it is in a jail as well (harness/runtime/jail.py).
#
# It reads one JSON object: "at" (the database), "of" (the one table that is read), "query", "values", "most" (rows, null: all),
# "longest" (bytes of one value), "wait" (seconds for a lock), "cpu" (seconds of processor time). It answers one:
# {"rows": [[...]]}, a value of bytes as {"bytes": base64}; {"never": why}, when to try again does not help (with
# "unsound" when the table is not a plain one); or {"code": SQLite's error code, "why": its words}.

from __future__ import annotations

import base64
import json
import re
import sqlite3
import sys
from contextlib import closing
from pathlib import Path

# The memory SQLite may use, and this whole process, in bytes; nothing it keeps for a while goes to the disk.
HEAP, MEMORY = 256 << 20, 768 << 20
# How long its answer may be, and any file it writes (SQLite's index of a log, in the folder the database is in).
ANSWER = 64 << 20


def main(ask: dict) -> dict:
    limited(int(ask["cpu"]), MEMORY, ANSWER)
    at = f"{Path(ask['at']).absolute().as_uri()}?mode=ro"
    with closing(sqlite3.connect(at, uri=True, timeout=float(ask["wait"]))) as con:
        con.execute(f"PRAGMA hard_heap_limit={HEAP}")
        con.execute("PRAGMA temp_store=MEMORY")
        con.execute("PRAGMA trusted_schema=OFF")
        con.setlimit(sqlite3.SQLITE_LIMIT_LENGTH, int(ask["longest"]))
        denied: list[int] = []
        not_plain = {"never": f"{ask['of']} in it is not a plain table", "unsound": True}
        if not _guarded(con, str(ask["of"]), str(ask["query"]), denied):
            return not_plain
        try:
            asked = con.execute(ask["query"], ask["values"])
            found = asked.fetchall() if ask["most"] is None else asked.fetchmany(int(ask["most"]))
        except sqlite3.Error:
            if denied:
                return not_plain
            raise
        return {"rows": [[{"bytes": base64.b64encode(v).decode()} if isinstance(v, bytes) else v for v in row]
                         for row in found]}


# Lets ``con`` do nothing from now on but read the table ``of``; what else it is asked to do is added to ``denied``.
# Returns: Whether ``query`` may be asked: not when ``of`` is no table that only holds what was written in it.
def _guarded(con: sqlite3.Connection, of: str, query: str, denied: list[int]) -> bool:
    # (What SQLite itself has loaded: how a run spelled it in the schema does not matter.)
    kinds = [row[2] for row in con.execute(f'PRAGMA main.table_list("{of}")')]
    # (2: a column worked out as it is read.)
    if kinds and (kinds != ["table"] or any(
            c[6] == 2 and re.search(rf"\b{re.escape(str(c[1]))}\b", query, re.IGNORECASE)
            for c in con.execute(f'PRAGMA main.table_xinfo("{of}")'))):
        return False

    def allowed(action: int, table, _column, _database, view) -> int:
        reads = action == sqlite3.SQLITE_READ and str(table).lower() == of.lower() and view is None
        if reads or action == sqlite3.SQLITE_SELECT:
            return sqlite3.SQLITE_OK
        denied.append(action)
        return sqlite3.SQLITE_DENY

    con.set_authorizer(allowed)
    return True


# Lowers what this process may use: seconds ``cpu`` of processor time, bytes of ``memory`` and of any one ``file``. (A
#   limit the system does not know is left out: SQLite's own holds everywhere, and Haskap ends this process when its
#   time is over.)
def limited(cpu: int, memory: int, file: int) -> None:
    if sys.platform == "win32":
        return
    import resource

    for which, most in ((resource.RLIMIT_AS, memory), (resource.RLIMIT_FSIZE, file), (resource.RLIMIT_CPU, cpu),
                        (resource.RLIMIT_CORE, 0), (resource.RLIMIT_NPROC, 0)):
        hard = resource.getrlimit(which)[1]
        most = most if hard == resource.RLIM_INFINITY else min(most, hard)
        try:
            resource.setrlimit(which, (most, most))
        except (ValueError, OSError):
            pass


# Returns: The answer of ``do`` to the request ``text``, as JSON.
def answered(text: str, do=main) -> str:
    try:
        said = json.dumps(do(json.loads(text)))
        if len(said) <= ANSWER:
            return said
        why = f"what was asked of it is longer than {ANSWER >> 20} MB"
    except MemoryError:
        why = f"reading it takes more than {HEAP >> 20} MB of memory"
    except sqlite3.Error as exc:
        code = getattr(exc, "sqlite_errorcode", 0)
        return json.dumps({"code": code, "why": str(exc)[:500]})
    return json.dumps({"never": why})


if __name__ == "__main__":
    sys.stdout.write(answered(sys.stdin.read()))
