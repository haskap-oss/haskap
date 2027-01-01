# harness/runtime/run_database_read.py
# Purpose: Reads a few rows of a SQLite database a run made, or copies its rows into a new one, in a process of its own:
#   whatever the database is built to do, it costs no more than the time, memory and disk this process may have, and
#   ends only this process. What it answers, and what it writes in the new database, is data alone.
# Used by: harness/runtime/run_database.py starts it with Haskap's Python alone (-I -S): so it imports nothing of Haskap;
#   harness/runtime/run_database_change_worker.py takes its limits and the form of its answers.
#   On Linux it is in a jail as well (harness/runtime/jail.py).
#
# It reads one JSON object: "at" (the database), "of" (the one table that is read), "query", "values", "most" (rows, null: all),
# "longest" (bytes of one value), "wait" (seconds for a lock), "cpu" (seconds of processor time). It answers one:
# {"rows": [[...]]}, a value of bytes as {"bytes": base64}; {"never": why}, when to try again does not help (with
# "unsound" when the table is not a plain one); or {"code": SQLite's error code, "why": its words}.
# With "into" (the new database) in the place of "of", "query", "values" and "most", it copies: "made" is the SQL that
# makes the new one's tables, "was" a database of the caller's own whose rows are left out where they are the same (or
# null), "short" the bytes of one value of a "table.column", "own" whether a change that was cut off is taken back in
# "at" itself, "writes" how many bytes it may write. It answers {"rows": [[a table, how many rows of it]...]}.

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
# The same where rows are copied: one of an agent's messages can hold a picture, or all that a program said.
COPY_HEAP, COPY_MEMORY = 512 << 20, 1024 << 20
# How long its answer may be, and any file it writes (SQLite's index of a log, in the folder the database is in).
ANSWER = 64 << 20


def main(ask: dict) -> dict:
    if "into" in ask:
        limited(int(ask["cpu"]), COPY_MEMORY, int(ask["writes"]))
        return _copied(ask)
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


# Lets ``con`` do nothing from now on but read the table ``of``, and parts of its values; what else it is asked to do is
#   added to ``denied``.
# Returns: Whether ``query`` may be asked: not when ``of`` is no table that only holds what was written in it.
def _guarded(con: sqlite3.Connection, of: str, query: str, denied: list[int]) -> bool:
    # (What SQLite itself has loaded: how a run spelled it in the schema does not matter.)
    kinds = [row[2] for row in con.execute(f'PRAGMA main.table_list("{of}")')]
    # (2: a column worked out as it is read.)
    if kinds and (kinds != ["table"] or any(
            c[6] == 2 and re.search(rf"\b{re.escape(str(c[1]))}\b", query, re.IGNORECASE)
            for c in con.execute(f'PRAGMA main.table_xinfo("{of}")'))):
        return False

    def allowed(action: int, table, column, _database, view) -> int:
        reads = action == sqlite3.SQLITE_READ and str(table).lower() == of.lower() and view is None
        part = action == sqlite3.SQLITE_FUNCTION and column == "substr"
        if reads or part or action == sqlite3.SQLITE_SELECT:
            return sqlite3.SQLITE_OK
        denied.append(action)
        return sqlite3.SQLITE_DENY

    con.set_authorizer(allowed)
    return True


# Copies the rows of ``ask["at"]`` into the new database ``ask["into"]`` (see the header): of each table both have, which
#   must be a plain one here, the columns both have, in the order of its key. A value of a kind the column is not for,
#   and one longer than "longest", is left out: the column is empty there, or as the new table has it by itself. Text
#   that is no UTF-8 is mended. A row without its key is none.
def _copied(ask: dict) -> dict:
    mode = "rw" if ask.get("own") else "ro"
    at = f"{Path(ask['at']).absolute().as_uri()}?mode={mode}"
    counts = []
    with closing(sqlite3.connect(at, uri=True, timeout=float(ask["wait"]))) as con, \
            closing(sqlite3.connect(ask["into"], isolation_level=None)) as new:
        new.execute("PRAGMA journal_mode=OFF").fetchall()
        new.execute("PRAGMA synchronous=OFF")
        new.executescript(ask["made"])
        con.execute(f"PRAGMA hard_heap_limit={COPY_HEAP}")
        con.execute("PRAGMA temp_store=MEMORY")
        con.execute("PRAGMA trusted_schema=OFF")
        con.text_factory = lambda raw: raw.decode("utf-8", "replace")
        if ask.get("was"):
            # (Nobody writes in it, and SQLite can make nothing beside it here.)
            con.execute("ATTACH DATABASE ? AS was", (f"{Path(ask['was']).absolute().as_uri()}?immutable=1",))
        tables = [name for name, in new.execute(
            "SELECT name FROM sqlite_master WHERE type = 'table' AND name NOT LIKE 'sqlite_%' ORDER BY rowid")]
        queries = {}
        for name in tables:
            kinds = [row[2] for row in con.execute(f"PRAGMA main.table_list({_quoted(name)})") if row[0] == "main"]
            if kinds:
                query = _rows_of(con, new, name, ask) if kinds == ["table"] else None
                if query is None:
                    return {"never": f"{name} in it is not a plain table"}
                queries[name] = query
        lowered = {name.lower() for name in tables}

        def allowed(action: int, table, column, _database, view) -> int:
            reads = action == sqlite3.SQLITE_READ and str(table).lower() in lowered and view is None
            function = action == sqlite3.SQLITE_FUNCTION and column in ("typeof", "octet_length", "length")
            return sqlite3.SQLITE_OK if reads or function or action == sqlite3.SQLITE_SELECT else sqlite3.SQLITE_DENY

        con.set_authorizer(allowed)
        new.execute("BEGIN")
        for name, (query, columns) in queries.items():
            before = new.total_changes
            new.executemany(f"INSERT OR IGNORE INTO {_quoted(name)} ({', '.join(map(_quoted, columns))}) "
                            f"VALUES ({', '.join('?' * len(columns))})", con.execute(query))
            counts.append([name, new.total_changes - before])
        new.execute("COMMIT")
    return {"rows": counts}


# The kinds of value a column is for, by the type it was made with, and what stands for one it lacks and must have.
_KINDS = {"TEXT": ("'text'", "''"), "INTEGER": ("'integer', 'real'", "0"), "REAL": ("'integer', 'real'", "0"),
          "BLOB": ("'blob', 'text'", "x''")}
# Beyond this, up or down, a number is none that a program counts or tells the time by.
_MOST = 9e15


# Returns: (the query of the rows of the plain table ``name`` of ``con`` that ``new`` is given, the columns it gives); None
#   where that one lacks a column of the key that says nothing by itself.
def _rows_of(con: sqlite3.Connection, new: sqlite3.Connection, name: str, ask: dict) -> tuple[str, list[str]] | None:
    # (2: a column worked out as it is read.)
    there = {str(c[1]).lower() for c in con.execute(f"PRAGMA main.table_xinfo({_quoted(name)})") if c[6] != 2}
    made = [c[1:6] for c in new.execute(f"PRAGMA table_info({_quoted(name)})")]
    columns = [c for c in made if c[0].lower() in there]
    keys = [c[0] for c in sorted((c for c in made if c[4]), key=lambda c: c[4])]
    if not columns or any(c[4] and c[3] is None and c[0].lower() not in there for c in made):
        return None
    # (octet_length tells how long a value is without reading it.)
    long = "octet_length({0})" if sqlite3.sqlite_version_info >= (3, 43) else "length(CAST({0} AS BLOB))"
    values, needed = [], []
    for column, kind, notnull, by_itself, key in columns:
        at, (kinds, empty) = f"x.{_quoted(column)}", _KINDS[kind.upper()]
        right = f"typeof({at}) IN ({kinds}) AND " + (
            f"{at} BETWEEN {-_MOST} AND {_MOST}" if "real" in kinds else f"{long.format(at)} <= {int(ask['short'].get(f'{name}.{column}', ask['longest']))}")
        values.append(f"CASE WHEN {right} THEN {at} " + ("" if notnull else f"WHEN {at} IS NULL THEN NULL ")
                      + f"ELSE {by_itself or (empty if notnull else 'NULL')} END")
        if key:
            needed.append(right)
    where, numbered = [f"({x})" for x in needed], any(c[4] and c[1].upper() == "INTEGER" for c in made)
    if ask.get("was") and keys and {k.lower() for k in keys} <= there and {c[0] for c in columns} <= {
            c[1] for c in con.execute(f"PRAGMA was.table_info({_quoted(name)})")}:
        same = " AND ".join([f"w.{_quoted(k)} = x.{_quoted(k)}" for k in keys] + [
            f"w.{_quoted(c[0])} IS x.{_quoted(c[0])}" for c in columns if c[0] not in keys])
        where.append(f"NOT EXISTS (SELECT 1 FROM was.{_quoted(name)} AS w WHERE {same})")
    for column, kind, notnull, by_itself, _key in made:
        if notnull and by_itself is None and column.lower() not in there:
            columns.append((column,))
            values.append(_KINDS[kind.upper()][1])
    query = f"SELECT {', '.join(values)} FROM main.{_quoted(name)} AS x NOT INDEXED"
    return (query + (f" WHERE {' AND '.join(where)}" if where else "")
            # (As they were written; of a key that is a number that is what the table is kept by.)
            + (f" ORDER BY x.{_quoted(keys[0])}" if len(keys) == 1 and numbered and keys[0].lower() in there else "")), [c[0] for c in columns]


def _quoted(name: str) -> str:
    return '"' + name.replace('"', '""') + '"'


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
        why = f"reading it takes more than {(COPY_HEAP if '\"into\"' in text else HEAP) >> 20} MB of memory"
    except sqlite3.Error as exc:
        code = getattr(exc, "sqlite_errorcode", 0)
        return json.dumps({"code": code, "why": str(exc)[:500]})
    return json.dumps({"never": why})


if __name__ == "__main__":
    sys.stdout.write(answered(sys.stdin.read()))
