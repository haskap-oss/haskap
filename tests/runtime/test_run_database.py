# tests/runtime/test_run_database.py
# Purpose: Checks that harness.runtime.run_database reads a database a run could be writing in without ever opening
#   one of the person's: a link put in the way at any moment, even right before the first query, gives none of their
#   rows and changes none of their files. And that it reads what is there: with a writer at work, halfway through a
#   change, closed, cut off, changing the database again and again; and by a copy where the file can have no second
#   name. What cannot be read is said to be so, never taken for a database that is not there. And that a database made
#   to never end, or to fill the memory or the disk, is refused soon, with the reason, while a big one is read.
# Used by: pytest (scripts/run_tests.py collects it).

from __future__ import annotations

import errno
import os
import shutil
import socket
import sqlite3
import subprocess
import sys
import time
from concurrent.futures import ThreadPoolExecutor
from contextlib import closing, suppress
from pathlib import Path

import pytest

from harness.runtime import anchored, run_database, run_database_change

SQL = "SELECT x FROM t ORDER BY x"
linux = pytest.mark.skipif(not sys.platform.startswith("linux"), reason="it is in a jail on Linux")
posix = pytest.mark.skipif(sys.platform == "win32", reason="Windows holds the folders, and reads it in its place")


@pytest.fixture
def home(tmp_path, monkeypatch) -> Path:
    monkeypatch.setattr("harness.paths.data_dir", lambda: tmp_path)
    home = tmp_path / anchored.KEPT_HOMES / "agent"
    home.mkdir(parents=True)
    return home


def _made(folder: Path, *values, mode: str = "WAL") -> sqlite3.Connection:
    folder.mkdir(parents=True, exist_ok=True)
    con = sqlite3.connect(folder / "s.db", isolation_level=None, check_same_thread=False)
    con.execute(f"PRAGMA journal_mode={mode}")
    con.execute("CREATE TABLE IF NOT EXISTS t(x)")
    con.executemany("INSERT INTO t VALUES(?)", [(v,) for v in values])
    return con


def _read(folder: Path, sql: str = SQL, wait: float = 1) -> list:
    return [x for x, in run_database.rows(folder / "s.db", "t", sql, (), 100, wait)]


def _all_in(folder: Path) -> dict[str, tuple]:
    return {p.name: (p.read_bytes(), p.stat().st_mtime_ns) for p in folder.iterdir()}


# Nothing of a reading stays behind.
def _tidy(home: Path) -> bool:
    return not list((home.parents[1] / run_database.FOLDER).glob("*"))


# A program that asks SQLite as run_database_read.py does, with what ``change`` does to that module (``r``) first.
def _worker(monkeypatch, tmp_path: Path, change: str) -> None:
    at = tmp_path / "worker.py"
    # (It is all in that one file, as a jail shows no other.)
    at.write_text(f"import sys, types\nr = types.ModuleType('r')\n"
                  f"exec({run_database.WORKER.read_text(encoding='utf-8')!r}, r.__dict__)\n"
                  f"{change}\nsys.stdout.write(r.answered(sys.stdin.read()))\n")
    monkeypatch.setattr(run_database, "WORKER", at)


# Does ``do`` once SQLite has opened the next database, right before the first query of it.
def _at_first_query(monkeypatch, tmp_path: Path, do) -> list:
    done: list = []
    asked = run_database._asked
    # (The two meet in the reading's own folder, the only one the program can write in.)
    _worker(monkeypatch, tmp_path, """
import os, sqlite3, time
class Connection(sqlite3.Connection):
    def execute(self, sql, *given):
        if "table_list" in sql and not os.path.exists("there"):
            os.mkdir("there")
            while not os.path.exists("go"):
                time.sleep(0.005)
        return super().execute(sql, *given)
connect = sqlite3.connect
sqlite3.connect = lambda *a, **k: connect(*a, **k, factory=Connection)""")

    def meanwhile(at, *given):
        there, go = at.parent / "there", at.parent / "go"
        if done:
            there.mkdir()
        with ThreadPoolExecutor(1) as pool:
            got = pool.submit(asked, at, *given)
            while not done and not got.done():
                if there.exists():
                    try:
                        done.append(do())
                    finally:
                        go.mkdir()
                time.sleep(0.005)
            return got.result()

    monkeypatch.setattr(run_database, "_asked", meanwhile)
    return done


# The person's program has their database open, has closed it, or Haskap reads it itself elsewhere; the run's folder
# is swapped for a link to theirs once Haskap has checked it and opened the database, before it asks anything.
@posix
@pytest.mark.parametrize("theirs_is", ["open", "closed", "read by Haskap too"])
def test_a_folder_swapped_at_the_first_query(theirs_is, home, tmp_path, monkeypatch):
    mine, person = home / "data", tmp_path / "person"
    _made(mine, "mine").close()
    theirs = _made(person, "private")
    if theirs_is == "closed":
        theirs.close()
    was = _all_in(person)

    def swap():
        mine.rename(home / "aside")
        mine.symlink_to(person)

    def back():
        mine.unlink()
        (home / "aside").rename(mine)

    done = _at_first_query(monkeypatch, tmp_path, swap)
    assert _read(mine) == ["mine"] and done
    assert _all_in(person) == was
    # And it stays so.
    back()
    swap()
    with pytest.raises(run_database.Unreadable):
        _read(mine)
    assert _all_in(person) == was
    if theirs_is != "closed":
        theirs.close()
    assert _tidy(home)


# A file of the database itself is a link, or no file at all: never followed, or waited for.
@posix
@pytest.mark.parametrize("name", ["s.db", "s.db-wal", "s.db-shm", "s.db-journal"])
@pytest.mark.parametrize("what", ["link", "pipe"])
def test_what_is_no_plain_file_is_not_opened(name, what, home, tmp_path):
    mine, person = home / "data", tmp_path / "person"
    _made(mine, "mine").close()
    _made(person, "private").close()
    was = _all_in(person)
    (mine / name).unlink(missing_ok=True)
    if what == "link":
        (mine / name).symlink_to(person / "s.db")
    else:
        os.mkfifo(mine / name)
    with pytest.raises(run_database.Unreadable, match="not a file"):
        _read(mine, wait=0.1)
    assert _all_in(person) == was and _tidy(home)


@pytest.fixture(params=["second name", "copy"])
def way(request, monkeypatch):
    if request.param == "copy":
        def refused(*_a, **_k):
            raise OSError(errno.EXDEV, "another disk")

        if sys.platform == "win32":
            pytest.skip("read in its place there")
        monkeypatch.setattr(os, "link", refused)
    return request.param


# What a writer has kept is read, what it has not yet is not, and it writes on unhindered.
def test_a_writer_at_work_is_seen(way, home):
    data = home / "data"
    con = _made(data, 1)
    assert _read(data) == [1]
    con.execute("BEGIN IMMEDIATE")
    con.execute("INSERT INTO t VALUES(2)")
    assert _read(data) == [1]
    con.execute("COMMIT")
    assert _read(data) == [1, 2]
    assert (data / "s.db-wal").stat().st_size
    con.execute("PRAGMA wal_checkpoint(TRUNCATE)")
    con.execute("INSERT INTO t VALUES(3)")
    assert _read(data) == [1, 2, 3]
    con.close()
    # (Its log is gone with it, and reading it makes none.)
    assert _read(data) == [1, 2, 3] and [p.name for p in data.iterdir()] == ["s.db"]
    con = _made(data, 4)
    assert _read(data) == [1, 2, 3, 4]
    con.close()
    assert sqlite3.connect(data / "s.db").execute("PRAGMA integrity_check").fetchone() == ("ok",)
    assert way == "copy" or sys.platform == "win32" or _tidy(home)


# The writer puts its log into the database and closes, or begins the log anew, while Haskap reads: that reading does
# not count, and the next one is whole. Its log and database stay as the writer left them.
@posix
@pytest.mark.parametrize("ends", [True, False])
def test_a_writer_that_closes_meanwhile(ends, way, home, tmp_path, monkeypatch):
    data = home / "data"
    con = _made(data, 1)

    def meanwhile():
        con.execute("INSERT INTO t VALUES(2)")
        con.execute("PRAGMA wal_checkpoint(TRUNCATE)")
        con.execute("INSERT INTO t VALUES(3)")
        if ends:
            con.close()

    done = _at_first_query(monkeypatch, tmp_path, meanwhile)
    assert _read(data) == [1, 2, 3] and done
    if not ends:
        con.execute("INSERT INTO t VALUES(4)")
        assert _read(data) == [1, 2, 3, 4]
        con.close()
    assert _read(data)[:3] == [1, 2, 3] and _tidy(home)


# A log that is made once Haskap has begun is no trouble, for either of them.
@posix
def test_a_log_made_meanwhile(way, home, tmp_path, monkeypatch):
    data, cons = home / "data", []
    _made(data, 1).close()
    _at_first_query(monkeypatch, tmp_path, lambda: cons.append(_made(data, 2)))
    assert _read(data) in ([1], [1, 2])
    assert (data / "s.db-wal").stat().st_size
    assert _read(data) == [1, 2]
    cons[0].close()
    assert _read(data) == [1, 2]


# A database an agent that was cut off left in ``folder``, with its log and shared memory.
def _cut_off(folder: Path) -> Path:
    folder.mkdir()
    code = ("import os, sqlite3, sys\nc = sqlite3.connect(sys.argv[1])\nc.execute('PRAGMA journal_mode=WAL')\n"
            "c.execute('CREATE TABLE t(x)')\nc.execute('INSERT INTO t VALUES(1)')\nc.commit()\nos._exit(0)")
    subprocess.run([sys.executable, "-I", "-c", code, str(folder / "s.db")], check=True)
    assert (folder / "s.db-wal").stat().st_size and (folder / "s.db-shm").exists()
    return folder


# An agent that was cut off left its log: what it had kept is read from it, with and without its shared memory, and
# all is left for the agent as it was.
@pytest.mark.parametrize("shm", [True, False])
def test_an_agent_that_was_cut_off(shm, way, home):
    data = _cut_off(home / "data")
    if not shm:
        (data / "s.db-shm").unlink()
    was = _all_in(data)
    assert _read(data) == [1]
    if sys.platform != "win32":
        assert _all_in(data) == was


# A run that cuts the shared memory short while Haskap reads ends neither Haskap nor the reading.
@posix
def test_shared_memory_cut_short(home, tmp_path, monkeypatch):
    data = _cut_off(home / "data")
    done = _at_first_query(monkeypatch, tmp_path, lambda: os.truncate(data / "s.db-shm", 0) or "cut")
    assert _read(data) == [1] and done == ["cut"]


# A database that is never the same twice is said to be unreadable; so is a damaged one. One that is not there is not.
@posix
def test_what_cannot_be_read_is_said(way, home, monkeypatch):
    data = home / "data"
    with pytest.raises(FileNotFoundError):
        _read(data)
    con = _made(data, 1, mode="DELETE")
    with pytest.raises(FileNotFoundError):
        run_database.rows(data / "other.db", "t", SQL)
    asked = run_database._asked

    def changed(*given):
        con.execute("INSERT INTO t VALUES(1)")
        return asked(*given)

    with monkeypatch.context() as m:
        m.setattr(run_database, "_asked", changed)
        with pytest.raises(run_database.Unreadable, match="changing"):
            _read(data, wait=0.2)
    with pytest.raises(sqlite3.OperationalError, match="no such table"):
        run_database.rows(data / "s.db", "other", "SELECT x FROM other")
    con.execute("BEGIN EXCLUSIVE")
    if way == "second name":
        with pytest.raises(run_database.Unreadable, match="locked"):
            _read(data, wait=0.2)
    con.execute("COMMIT")
    con.close()
    (data / "s.db").write_bytes(b"SQLite format 3\0" + b"x" * 5000)
    with pytest.raises(run_database.Unreadable):
        _read(data, wait=0.2)
    assert _tidy(home)


# How long ``do`` takes to say why it cannot be read.
def _said(home: Path, why: str, wait: float = 5, sql: str = SQL) -> float:
    start = time.monotonic()
    with pytest.raises(run_database.Unreadable, match=why):
        _read(home / "data", sql, wait)
    assert sys.platform == "win32" or _tidy(home)
    return time.monotonic() - start


ENDLESS = "WITH RECURSIVE n(x) AS (SELECT 1 UNION ALL SELECT x + 1 FROM n) SELECT x FROM n"
LONG = "instr(zeroblob(3900000), zeroblob(1900000) || x'01')"


# Where the table belongs there is something that runs what the run wrote in it: rows without an end, none at all
# without an end, one long call. However its kind and name are spelled in the schema: SQLite takes them all.
@pytest.mark.parametrize("spelled", ["", "type='VIEW'", "type=CAST(type AS BLOB)", "name=CAST(name AS BLOB)",
                                     "name=name||char(0)||'x'"])
@pytest.mark.parametrize("made", [
    f"CREATE VIEW t(x) AS {ENDLESS}", f"CREATE VIEW T(x) AS {ENDLESS} WHERE x < 0",
    f"CREATE VIEW t(x) AS {ENDLESS} ORDER BY hex(randomblob(500))", f"CREATE VIEW t(x) AS SELECT {LONG}",
    "CREATE VIRTUAL TABLE t USING fts5(x)",
    f"CREATE TABLE t(y); INSERT INTO t VALUES(1); ALTER TABLE t ADD COLUMN X AS ({LONG})"])
def test_a_table_that_is_none_is_refused(made, spelled, home):
    if spelled.startswith("type='") and "TABLE" in made:
        spelled = "type='TABLE'"
    con = _made(home / "data")
    con.execute("DROP TABLE t")
    con.executescript(made)
    if spelled:
        con.execute("PRAGMA writable_schema=ON")
        con.execute(f"UPDATE sqlite_master SET {spelled} WHERE name='t' COLLATE NOCASE")
    con.close()
    assert _said(home, "t in it is not a plain table") < 3


# A view and a worked out column that are not read are no trouble; nor is a kept one.
def test_what_is_beside_the_table_does_not_matter(home):
    con = _made(home / "data")
    con.execute(f"CREATE VIEW v(x) AS {ENDLESS}")
    con.execute("DROP TABLE t")
    con.execute("CREATE TABLE t(x, up AS (upper(x)), len AS (length(x)) STORED)")
    con.execute("INSERT INTO t(x) VALUES('abc')")
    con.close()
    assert _read(home / "data") == ["abc"] and _read(home / "data", "SELECT len FROM t") == [3]


# Another table than the one that is named is not read, nor anything called, whatever is asked.
@pytest.mark.parametrize("sql", ["SELECT y FROM other", "SELECT x FROM t WHERE x IN (SELECT y FROM other)",
                                 "SELECT hex(x) FROM t", ENDLESS])
def test_nothing_else_is_read(sql, home):
    con = _made(home / "data", 1)
    con.execute("CREATE TABLE other(y)")
    con.close()
    assert _said(home, "t in it is not a plain table", sql=sql) < 3


# So it is where Haskap reads the sessions of OpenCode and goose: said, soon, and with nothing written.
@pytest.mark.parametrize("spelled", ["type='VIEW'", "type=CAST(type AS BLOB)", "name=CAST(name AS BLOB)",
                                     "name=name||char(0)||'x'"])
@pytest.mark.parametrize("does", [f"SELECT 's', {LONG}", f"SELECT * FROM ({ENDLESS}), (SELECT 1) ORDER BY hex(randomblob(500))"])
@pytest.mark.parametrize("agent", ["OpenCode", "goose"])
def test_the_sessions_of_an_agent(agent, does, spelled, home, monkeypatch):
    from adapters.goose_adapter import runner
    from adapters.opencode_adapter import own_runs

    table, column = {"OpenCode": ("session_v2", "directory"), "goose": ("sessions", "name")}[agent]
    at = home / "opencode" / "opencode.db"
    at.parent.mkdir()
    with closing(sqlite3.connect(at, isolation_level=None)) as con:
        con.execute(f"CREATE VIEW {table}(id, {column}) AS {does}")
        con.execute("PRAGMA writable_schema=ON")
        con.execute(f"UPDATE sqlite_master SET {spelled}")
    monkeypatch.setattr(runner, "sessions_db", lambda _ctx: at)
    monkeypatch.setattr(run_database, "SECONDS", 3)
    start = time.monotonic()
    with pytest.raises(ValueError, match=f"{agent}'s sessions cannot be read.*{table} in it is not a plain table"):
        own_runs.place_of(home, "s") if agent == "OpenCode" else runner._sessions(None, "SELECT id, name FROM sessions")
    assert time.monotonic() - start < 3
    assert sys.platform == "win32" or _tidy(home)


# What goose noted of a session's extensions is not taken when it is nested without an end, or far longer than such
# notes are.
@pytest.mark.parametrize("noted", ["[" * 200_000, "[" + "[]," * 2_000_000 + "[]]"])
def test_what_goose_noted_of_a_session(noted, home, monkeypatch):
    from adapters.goose_adapter import runner

    con = _made(home / "data")
    con.execute("CREATE TABLE sessions(id, name, extension_data, session_type, updated_at)")
    con.execute("INSERT INTO sessions VALUES('s', 'n', ?, 'user', 1)", (noted,))
    con.close()
    monkeypatch.setattr(runner, "sessions_db", lambda _ctx: home / "data" / "s.db")
    with pytest.raises(ValueError, match="cannot be read"):
        runner.resumed_session(None, "last")


# A part of a long value can be asked for; no other function runs over a database a run made.
def test_a_part_of_a_value_is_read(home):
    _made(home / "data", "a long value", "b").close()
    assert _read(home / "data", "SELECT substr(x, 1, 6) FROM t ORDER BY x") == ["a long", "b"]
    with pytest.raises(run_database.Unreadable, match="not a plain table"):
        _read(home / "data", "SELECT hex(x) FROM t")


# Were a database to pass for a plain one all the same, its reading has an end: in time, even within one call that
# SQLite cannot be stopped in, and in memory; and it writes nothing. So does one that only takes long.
@pytest.mark.parametrize("made, why", [
    (f"CREATE VIEW t(x) AS SELECT {LONG}", "longer than 1 seconds"),
    (f"CREATE VIEW t(x) AS {ENDLESS} WHERE x < 0", "longer than 1 seconds"),
    (f"CREATE VIEW t(x) AS {ENDLESS} ORDER BY hex(randomblob(500))", "more than 256 MB of memory|longer than 1 seconds")])
def test_a_reading_has_an_end_whatever_it_is_at(made, why, home, tmp_path, monkeypatch):
    con = _made(home / "data")
    con.execute("DROP TABLE t")
    con.execute(made)
    con.close()
    monkeypatch.setattr(run_database, "SECONDS", 1)
    _worker(monkeypatch, tmp_path, "r._guarded = lambda *_a: True")
    assert _said(home, why, sql="SELECT x FROM t") < 4


def test_a_long_reading_has_an_end(home, monkeypatch):
    _made(home / "data", *range(300)).close()
    assert run_database.rows(home / "data" / "s.db", "t", SQL) == [(0,)]
    monkeypatch.setattr(run_database, "SECONDS", 1)
    assert _said(home, "longer than 1 seconds", sql="SELECT a.x FROM t a, t b, t c, t d, t e WHERE a.x + b.x + c.x + d.x + e.x < 0") < 4


# Whatever a database made of the program that reads it, it finds only the copy: no file of the person's or of
# Haskap's, no place to write but the reading's own folder, no network and nothing that listens, and no other program.
@linux
def test_the_reader_is_confined(home, tmp_path, monkeypatch):
    # (Held open: its log and its shared memory are there too.)
    held = _made(home / "data", 1)
    was = _all_in(home / "data")
    monkeypatch.setenv("MADE_UP_TOKEN", "secret")
    (tmp_path / "private").write_text("private")
    ours = Path(run_database.__file__).parents[2] / "README.md"
    assert ours.is_file()
    way = {run_database.FOLDER, "worker.py", *Path(sys.base_prefix).resolve().parts}
    others = [p.name for d in (tmp_path, Path.home()) for p in d.iterdir() if p.name not in way]
    with socket.create_server(("127.0.0.1", 0)) as tcp, socket.socket(socket.AF_UNIX) as unix:
        unix.bind(f"\0haskap-test-{os.getpid()}")
        unix.listen()
        _worker(monkeypatch, tmp_path, f"""
import json, os, socket, subprocess
found = []
def tried(name, do):
    try:
        do()
        found.append(name)
    except OSError:
        pass
def reached(kind, at):
    with socket.socket(kind) as s:
        s.settimeout(2)
        s.connect(at)
tried("its own folder", lambda: open("mine", "w").close())
tried("the copy", lambda: open("read.db", "rb").read())
for at in {[str(tmp_path / "private"), str(home / "data" / "s.db"), str(ours), "/etc/machine-id"]!r}:
    tried(at, lambda: open(at, "rb").read())
# (Of the folders on the way to its own it sees that way alone.)
shown = [n for at in {[str(tmp_path), str(Path.home())]!r} if os.path.isdir(at) for n in os.listdir(at)]
found += [n for n in shown if n in {others!r}]
tried("written", lambda: open({str(home / "data" / "s.db")!r}, "ab"))
for name in ("read.db", "read.db-wal"):
    assert os.path.exists(name)
    tried(name + " written", lambda: open(name, "r+b").write(b"x"))
    tried(name + " replaced", lambda: os.replace("mine", name))
found += [k for k, v in os.environ.items() if v == "secret"]
open({str(tmp_path / "made")!r}, "w").close()
tried("tcp", lambda: reached(socket.AF_INET, {tcp.getsockname()!r}))
tried("unix", lambda: reached(socket.AF_UNIX, {unix.getsockname()!r}))
r.limited(5, r.MEMORY, r.ANSWER)
tried("a program", lambda: subprocess.run(["/usr/bin/true"]))
sys.stdout.write(json.dumps({{"never": "; ".join(found)}}))
sys.exit()""")
        with pytest.raises(run_database.Unreadable) as said:
            _read(home / "data")
    assert str(said.value).endswith("could not be read: its own folder; the copy")
    # (What it made elsewhere was in the jail alone.)
    assert not (tmp_path / "made").exists()
    assert _all_in(home / "data") == was
    held.close()


# One that is ended leaves nothing of itself behind, nor of what confines it.
@linux
def test_a_reader_that_is_ended_is_gone(home, tmp_path, monkeypatch):
    _made(home / "data", 1).close()
    _worker(monkeypatch, tmp_path, "import time; time.sleep(60)")
    monkeypatch.setattr(run_database, "SECONDS", 1)
    assert _said(home, "longer than 1 seconds") < 4
    until = time.monotonic() + 5
    while (left := _with_word(str(tmp_path / "worker.py"))) and time.monotonic() < until:
        time.sleep(0.05)
    assert not left


# Returns: The processes that were started with ``word``.
def _with_word(word: str) -> list[str]:
    found = []
    for at in Path("/proc").glob("[0-9]*/cmdline"):
        with suppress(OSError):
            if word.encode() in at.read_bytes():
                found.append(at.parent.name)
    return found


# Where it cannot be confined a database is not read, and that is said.
@linux
@pytest.mark.parametrize("how", ["known before", "at the start"])
def test_no_sandbox_no_reading(how, home, monkeypatch):
    _made(home / "data", 1).close()
    which = shutil.which
    if how == "known before":
        monkeypatch.setattr(shutil, "which", lambda name, **k: None if name == "bwrap" else which(name, **k))
        assert _said(home, "only in a sandbox, and bubblewrap, bwrap, is not installed") < 3
    else:
        monkeypatch.setattr(run_database, "_jailed", lambda *_a: ["/bin/sh", "-c", "echo bwrap: no such right >&2; exit 1"])
        assert _said(home, "only in a sandbox, which did not start .bwrap: no such right") < 3
    # (Whoever would put a damaged one away can tell that this one was not looked at.)
    for own in (False, True):
        with pytest.raises(run_database.NoSandbox, match="only in a sandbox"):
            run_database.copied(home / "data" / "s.db", home / "to.db", MADE, own=own)
    assert not (home / "to.db").exists() and _read_plain(home / "data") == [1]


def _read_plain(folder: Path) -> list:
    with closing(sqlite3.connect(folder / "s.db")) as con:
        return [x for x, in con.execute(SQL)]


# A program that says nothing, or something else, gives no rows.
@pytest.mark.parametrize("says", ["", "[]", "{}", '{"rows": [1]}', "x" * 100, '{"rows": [[{"b": 1}]]}'])
def test_an_answer_that_is_none(says, home, tmp_path, monkeypatch):
    _made(home / "data", 1).close()
    _worker(monkeypatch, tmp_path, f"sys.stdout.write({says!r}); sys.exit()")
    assert _said(home, "without an answer") < 3


# What is kept comes as it is; a value longer than the names, folders and settings that are read here is refused, and
# is no trouble in a column that is not read.
def test_values_of_every_kind(home):
    con = _made(home / "data", None, 1, 2.5, "a\n\u00e9\U0001f600", b"\x00\xff", "x" * 3_000_000)
    con.execute("CREATE TABLE s AS SELECT x, zeroblob(20000000) AS y FROM t WHERE x = 1")
    con.close()
    assert _read(home / "data") == [None, 1, 2.5, "a\n\u00e9\U0001f600", "x" * 3_000_000, b"\x00\xff"]
    assert run_database.rows(home / "data" / "s.db", "s", "SELECT x FROM s") == [(1,)]
    with pytest.raises(run_database.Unreadable, match="longer than 4 MB"):
        run_database.rows(home / "data" / "s.db", "s", "SELECT y FROM s")


# A run gives the database so many names that it can have no more: it is not copied for it.
@posix
def test_too_many_names(home, monkeypatch):
    _made(home / "data", 1).close()

    def refused(*_a, **_k):
        raise OSError(errno.EMLINK, "Too many links")

    monkeypatch.setattr(os, "link", refused)
    monkeypatch.setattr(run_database, "_copied", lambda *_a: pytest.fail("it is copied"))
    assert _said(home, "s.db has too many links") < 3


# A copy takes no more room than the file does, and has an end: in size, in time, and when the file grows.
@posix
def test_a_copy_has_an_end(home, tmp_path, monkeypatch):
    data, to = home / "data" / "s.db", tmp_path / "copy"
    _made(data.parent, "x" * 3_000_000).close()
    monkeypatch.setattr(os, "link", lambda *_a, **_k: (_ for _ in ()).throw(OSError(errno.EXDEV, "another disk")))

    def copied(end: float = 60) -> None:
        with open(data, "rb") as src, open(to, "wb") as dst:
            run_database._copied(src, dst, "s.db", time.monotonic() + end)

    whole, size = data.read_bytes(), data.stat().st_size
    os.truncate(data, 1 << 30)
    copied()
    assert to.stat().st_size == 1 << 30 and to.read_bytes()[:size] == whole
    assert to.stat().st_blocks * 512 < 2 * size
    os.truncate(data, size)
    copy_open = anchored.copy_open

    def grows(src, dst, told):
        def more(read):
            with open(data, "ab") as fh:
                fh.write(b"y" * (2 << 20))
            told(read)
        copy_open(src, dst, more)

    with monkeypatch.context() as m:
        m.setattr(anchored, "copy_open", grows)
        copied()
    assert to.read_bytes() == whole
    os.truncate(data, size)
    with pytest.raises(run_database.Never, match="longer than"):
        copied(-1)
    assert len(_read(data.parent)[0]) == 3_000_000
    monkeypatch.setattr(run_database, "COPIED", 2_000_000)
    assert _said(home, "s.db is larger than the 2 MB") < 3


# An agent that was cut off halfway through a change left it to be taken back: that is the agent's to do, and said
# without waiting for it.
@posix
def test_a_change_that_is_to_be_taken_back(way, home):
    data = home / "data"
    data.mkdir()
    code = ("import os, sqlite3, sys\nc = sqlite3.connect(sys.argv[1], isolation_level=None)\n"
            "c.execute('CREATE TABLE t(x)')\nc.execute('INSERT INTO t VALUES(1)')\nc.execute('PRAGMA cache_size=1')\n"
            "c.execute('BEGIN')\nc.executemany('INSERT INTO t VALUES(?)', [('y' * 3000,)] * 200)\nos._exit(0)")
    subprocess.run([sys.executable, "-I", "-c", code, str(data / "s.db")], check=True)
    was = _all_in(data)
    assert (data / "s.db-journal").stat().st_size
    assert _said(home, "the agent was cut off while it wrote in it") < 3
    assert _all_in(data) == was
    assert sqlite3.connect(data / "s.db").execute(SQL).fetchall() == [(1,)]
    assert _read(data) == [1]


# What a reading that was cut off left is taken away by the next, what another is using is not.
@posix
def test_what_is_left_behind_is_taken_away(home):
    _made(home / "data", 1).close()
    base = home.parents[1] / run_database.FOLDER
    (base / "left").mkdir(parents=True)
    (base / "left" / "read.db").write_bytes(b"x")
    with run_database.room_of() as (used, _fd):
        assert _read(home / "data") == [1]
        assert [p.name for p in base.iterdir()] == [used.name] and used.stat().st_mode & 0o777 == 0o700
    assert _tidy(home)


# Another process swaps the folder all the while: only what is the run's is ever read.
@posix
def test_a_folder_swapped_all_the_while(home, tmp_path):
    mine, person = home / "data", tmp_path / "person"
    _made(mine, "mine").close()
    con = _made(person, "private")
    was, seen, until = _all_in(person), set(), time.monotonic() + 4
    code = ("import os, sys\nat, to = sys.argv[1:]\nprint(flush=True)\nwhile True:\n"
            "    os.rename(at, at + '.aside')\n    os.symlink(to, at)\n    os.unlink(at)\n"
            "    os.rename(at + '.aside', at)\n")
    with subprocess.Popen([sys.executable, "-I", "-c", code, str(mine), str(person)], stdout=subprocess.PIPE) as going:
        assert going.stdout is not None
        try:
            going.stdout.readline()
            while time.monotonic() < until:
                with suppress(OSError):
                    seen.update(_read(mine, wait=0.1))
            assert going.poll() is None
        finally:
            going.kill()
    assert seen == {"mine"} and _all_in(person) == was
    with closing(con):
        assert _tidy(home)


MADE = "CREATE TABLE t(id INTEGER PRIMARY KEY, name TEXT NOT NULL, note TEXT, n INTEGER DEFAULT 3);"


# Returns: The rows of the new database ``to``.
def _copied_to(to: Path) -> list[tuple]:
    with closing(sqlite3.connect(to)) as con:
        return con.execute("SELECT * FROM t").fetchall()


# The rows of a database are copied into a new one: those of the columns that one has, by Haskap's own table; what the
# database it was a copy of has just so is left out.
def test_only_the_rows_are_copied(way, home, tmp_path):
    to, was, data = tmp_path / "to.db", tmp_path / "was.db", home / "data"
    con = _made(data)
    con.executescript("DROP TABLE t; CREATE TABLE t(ID INTEGER PRIMARY KEY, name CHECK (name <> 'z'), note, extra DEFAULT 'e');"
                      "CREATE TRIGGER x AFTER INSERT ON t BEGIN SELECT 1; END;"
                      "INSERT INTO t VALUES(5, 'five', 'a', 1), (2, 'two', NULL, 2), (7, 4, x'00', 3)")
    assert run_database.copied(data / "s.db", to, MADE) == {"t": 3}
    assert _copied_to(to) == [(2, "two", None, 3), (5, "five", "a", 3), (7, "", None, 3)]
    with closing(sqlite3.connect(to)) as made:
        assert made.execute("SELECT sql FROM sqlite_master").fetchall() == [(MADE[:-1],)]
    to.replace(was)
    con.execute("UPDATE t SET note = 'b' WHERE id = 5")
    con.execute("INSERT INTO t VALUES(9, 'nine', NULL, 1)")
    con.close()
    assert run_database.copied(data / "s.db", to, MADE, was)["t"] == 3
    assert [r[0] for r in _copied_to(to)] == [5, 7, 9]    # (7: what it is there is none here.)
    assert run_database.copied(data / "s.db", to, "CREATE TABLE other(x TEXT);") == {}
    assert sys.platform == "win32" or _tidy(home)


# What copies the rows can write in the folder its new file is made in, and in that of a copy that is Haskap's own to
# change; beside them, in a run's database and in what is left out it can write nothing, nor reach anything else.
@linux
@pytest.mark.parametrize("own", [False, True])
def test_what_copies_the_rows_is_confined(own, home, tmp_path, monkeypatch):
    held = _made(home / "data", 1)
    was = _all_in(home / "data")
    (tmp_path / "new").mkdir()
    monkeypatch.setenv("MADE_UP_TOKEN", "secret")
    (tmp_path / "new" / "beside").write_text("beside")
    to, before = tmp_path / "new" / "to.db", tmp_path / "before.db"
    with closing(sqlite3.connect(before)) as con:
        con.execute(MADE)
    whole = before.read_bytes()
    _worker(monkeypatch, tmp_path, f"""
import json, os, socket, subprocess
ask = json.load(sys.stdin)
r.limited(5, r.COPY_MEMORY, ask["writes"])
found = []
def tried(name, do):
    try:
        do()
        found.append(name)
    except OSError:
        pass
tried("the database", lambda: open(ask["at"], "rb").read())
tried("what is left out", lambda: open(ask["was"], "rb").read())
tried("its new file", lambda: open(ask["into"], "wb").close())
tried("the database written", lambda: open(ask["at"], "ab").close())
tried("what is left out written", lambda: open(ask["was"], "ab").close())
tried("beside", lambda: open({str(tmp_path / "new" / "beside")!r}).close())
tried("network", lambda: socket.create_connection(("127.0.0.1", 9), 1))
tried("a program", lambda: subprocess.run(["/usr/bin/true"]))
open({str(tmp_path / "new" / "made")!r}, "w").close()
found += [k for k, v in os.environ.items() if v == "secret"]
sys.stdout.write(json.dumps({{"never": "; ".join(found)}}))
sys.exit()""")
    with pytest.raises(run_database.Unreadable) as said:
        run_database.copied(home / "data" / "s.db", to, MADE, before, own=own)
    assert str(said.value).endswith("could not be read: the database; what is left out; its new file"
                                    + ("; the database written" if own else ""))
    assert [p.name for p in (tmp_path / "new").iterdir()] == ["beside"]
    assert _all_in(home / "data") == was and before.read_bytes() == whole
    held.close()


# The new file is Haskap's own afterwards, which opens it as it is: one that was made to be more than rows is refused,
# and what was left beside it goes with it.
@pytest.mark.parametrize("left, said", [
    ("os.symlink(MINE, to)", "no plain file"), ("os.link(MINE, to)", "no plain file"), ("os.mkfifo(to)", "no plain file"),
    ("made('CREATE TRIGGER x AFTER INSERT ON t BEGIN SELECT 1; END;')", "other tables"),
    ("open(to, 'w').write('no database' * 100)", "other tables"), ("made('')", "")])
@posix
def test_a_new_database_is_what_was_asked_for(left, said, home, tmp_path, monkeypatch):
    _made(home / "data", 1).close()
    (tmp_path / "new").mkdir()
    mine, to = tmp_path / "new" / "thesis.txt", tmp_path / "new" / "to.db"
    mine.write_text("years of work")
    _worker(monkeypatch, tmp_path, f"""
import json, os, sqlite3
to = json.load(sys.stdin)["into"]
MINE = {str(mine)!r}
def made(more):
    with sqlite3.connect(to) as con:
        con.executescript({MADE!r} + more)
{left if "MINE, to" not in left or not sys.platform.startswith("linux") or "sym" in left else "os.symlink(MINE, to + 'x'); os.link(to + 'x', to, follow_symlinks=False)"}
open(to + "-journal", "w").write(MINE)
sys.stdout.write('{{"rows": []}}')
sys.exit()""")
    if said:
        with pytest.raises(run_database.Unreadable, match=said):
            run_database.copied(home / "data" / "s.db", to, MADE)
    else:
        assert run_database.copied(home / "data" / "s.db", to, MADE) == {} and _copied_to(to) == []
    assert mine.read_text() == "years of work" and mine.stat().st_nlink == 1
    assert not to.with_name("to.db-journal").exists() and not to.is_symlink()


# A copy has an end too, in time, in memory and on the disk, and what is no plain table is not copied.
@pytest.mark.parametrize("made, why", [
    (f"CREATE VIEW t(id, name) AS SELECT x, 'n' FROM ({ENDLESS})", "not a plain table"),
    (f"CREATE TABLE t(y); ALTER TABLE t ADD COLUMN id AS ({LONG})", "not a plain table"),
    ("CREATE TABLE t(id, name)", "longer than the file"), ("CREATE TABLE t(id, name)", "too long"),
    ("CREATE TABLE t(id, name)", "more than 512 MB")])
def test_a_copy_of_the_rows_has_an_end(made, why, home, tmp_path, monkeypatch):
    con = _made(home / "data")
    con.executescript(f"DROP TABLE t; {made}")
    if "plain" not in why:
        # (The same rows again and again.)
        con.executemany("INSERT INTO t VALUES(NULL, ?)", [("x" * (1 if why == "too long" else 5000),)] * 300)
        monkeypatch.setattr(run_database, "SECONDS", 1 if why == "too long" else 60)
        end = " ORDER BY a.name || b.id" if "MB" in why else " WHERE a.name || b.name || c.name || d.name > 'y'" if why == "too long" else ""
        query = f"SELECT NULL, a.name FROM t AS a, t AS b, t AS c, t AS d{end}"
        _worker(monkeypatch, tmp_path, f"r._rows_of = lambda *_a: ({query!r}, ['id', 'name'])")
    con.close()
    start = time.monotonic()
    with pytest.raises(run_database.Unreadable, match=why) as raised:
        run_database.copied(home / "data" / "s.db", tmp_path / "to.db", MADE)
    assert time.monotonic() - start < 30
    # (That says nothing of the database: it may only be a big one, on a slow computer.)
    assert isinstance(raised.value, run_database.Unfinished) == (why == "too long")


# Nor does it when the system ends the reading, which it does where memory is short.
@posix
@pytest.mark.parametrize("own", [False, True])
def test_a_reading_the_system_ended_says_nothing_of_it(own, home, tmp_path, monkeypatch):
    _made(home / "data", 1).close()
    _worker(monkeypatch, tmp_path, "import os, signal; os.kill(os.getpid(), signal.SIGKILL)")
    with pytest.raises(run_database.Unfinished, match="memory is short"):
        run_database.copied(home / "data" / "s.db", tmp_path / "to.db", MADE, own=own)


# How long it may take goes by how big it is: what a run left by what it has on the disk, a copy of Haskap's own by what
# it says, as some disks tell late, or packed, what they hold.
@posix
def test_how_big_a_database_is_taken_for(tmp_path):
    db = tmp_path / "s.db"
    with open(db, "wb") as fh:
        fh.truncate(1 << 30)
    assert run_database._held(db) < 1 << 20 and run_database._held(db, own=True) == 1 << 30


# A fault of the disk that is written to is not taken for one of the database.
def test_a_full_disk_is_no_fault_of_what_is_copied(home, tmp_path, monkeypatch):
    _made(home / "data", 1).close()
    _worker(monkeypatch, tmp_path, 'sys.stdout.write(\'{"code": 13, "why": "database or disk is full"}\'); sys.exit()')
    with pytest.raises(OSError, match="disk is full") as raised:
        run_database.copied(home / "data" / "s.db", tmp_path / "to.db", MADE, own=True)
    assert not isinstance(raised.value, run_database.Unreadable)


# ---- Rows added to one

def _extra(folder: Path, *values) -> Path:
    _made(folder / "extra", *values).close()
    return folder / "extra" / "s.db"


# They are added while its agent has it open, before it was ever opened, and after it was closed; the agent sees them,
# writes on, and nothing of either is lost, also when it closes last or first.
@pytest.mark.parametrize("agent", ["at work", "closed", "cut off"])
def test_rows_are_added_beside_the_agents(agent, home, tmp_path):
    data = home / "data"
    con = None
    if agent == "cut off":
        _cut_off(data)
    else:
        con = _made(data, 1)
        if agent == "closed":
            con.close()
            con = None
    run_database_change.add(_extra(tmp_path, 7, 8), data / "s.db")
    assert _read(data) == [1, 7, 8]
    if con is not None:
        assert con.execute(SQL).fetchall() == [(1,), (7,), (8,)]
        con.execute("INSERT INTO t VALUES(2)")
        run_database_change.add(_extra(tmp_path / "more", 9), data / "s.db")
        con.close()
    with closing(_made(data, 3)) as again:
        assert [x for x, in again.execute(SQL)] == ([1, 2, 3, 7, 8, 9] if agent == "at work" else [1, 3, 7, 8])
        assert again.execute("PRAGMA integrity_check").fetchone() == ("ok",)
    assert sys.platform == "win32" or _tidy(home)


# An agent that closes it and opens it anew just after Haskap linked its log took that log away, and writes in another: what
# Haskap's program then opens and closes is the old one, which must not be written into the database again, also where
# there is a clash and nothing is to be changed. Each step has its place, and nothing is left to chance. ``unseen``: that
# it was replaced is seen only once Haskap's rows were written, in a log nobody reads: they are not taken for done then.
@posix
@pytest.mark.parametrize("unseen", [False, True])
@pytest.mark.parametrize("then", ["open", "closed"])
@pytest.mark.parametrize("what", ["join", "clash", "add"])
def test_a_log_that_was_done_with_is_not_written_again(what, then, unseen, home, tmp_path, monkeypatch):
    def made(at: Path, *rows) -> Path:
        with closing(sqlite3.connect(at, isolation_level=None)) as con:
            con.execute("PRAGMA journal_mode=WAL")
            con.executescript("CREATE TABLE s(id TEXT PRIMARY KEY, x); CREATE TABLE mine(x); CREATE INDEX i ON mine(x);")
            con.executemany("INSERT INTO s VALUES(?, ?)", rows)
        return at

    def opened() -> sqlite3.Connection:
        con = sqlite3.connect(db, isolation_level=None, check_same_thread=False)
        con.execute("PRAGMA synchronous=OFF")
        return con

    (home / "data").mkdir()
    db = made(home / "data" / "s.db", ("a", 1))
    was, there = made(tmp_path / "was.db", ("a", 1)), made(tmp_path / "there.db", ("a", 1), ("from there", 2))
    if what == "clash":
        with closing(opened()) as con:
            con.execute("CREATE TABLE newer(x)")
    agents, told, looked = [opened()], run_database_change._told, []
    agents[0].execute("INSERT INTO mine VALUES(-1)")

    def late(at, ask, wait, same):
        if len(agents) > 1:
            return told(at, ask, wait, same)
        agents[0].close()
        agents.append(opened())
        for x in range(300):
            agents[1].execute("INSERT INTO mine VALUES(?)", (x,))
        if then == "closed":
            agents[1].close()

        def seen() -> bool:
            looked.append(1)
            return unseen and len(looked) == 1 or same()
        return told(at, ask, wait, seen)

    monkeypatch.setattr(run_database_change, "_told", late)
    if what == "add":
        run_database_change.add(there, db)
    elif what == "join":
        assert run_database_change.join(there, was, db, {"s": "id", "mine": "x"})
    elif not unseen:
        with pytest.raises(run_database_change.Clash):
            run_database_change.join(there, was, db, {"s": "id", "mine": "x"})
    else:
        # (Taken for one, as nobody saw that it was of the old log.)
        with suppress(run_database_change.Clash):
            run_database_change.join(there, was, db, {"s": "id", "mine": "x"})
    agents[1].close()
    with closing(opened()) as con:
        assert con.execute("PRAGMA integrity_check").fetchone() == ("ok",)
        assert [x for x, in con.execute("SELECT x FROM mine NOT INDEXED ORDER BY x")] == list(range(-1, 300))
        assert [x for x, in con.execute("SELECT id FROM s ORDER BY id")] == ["a", *([] if what == "clash" else ["from there"])]
    assert _tidy(home)


# An agent that closes it just after Haskap linked its log takes that log away: it was replaced, and is said to be when that
# is all there is to say.
@posix
def test_a_log_that_was_taken_away_was_replaced(home, tmp_path, monkeypatch):
    _made(home / "data", -1).close()
    agents, told, said = [], run_database_change._told, []

    def late(at, what, wait, same):
        agents.append(_made(home / "data", len(agents)))
        agents[-1].close()
        said.append(told(at, what, wait, same))
        return said[-1]

    monkeypatch.setattr(run_database_change, "_told", late)
    with pytest.raises(OSError, match="it was replaced meanwhile"):
        run_database_change.add(_extra(tmp_path, 7), home / "data" / "s.db", wait=0)
    assert set(said) == {"it was replaced meanwhile"} and _read(home / "data") == list(range(-1, len(agents)))


# So many rows that SQLite would take the log into the database by itself as they are written.
@posix
def test_many_rows_in_a_log_that_was_done_with_change_nothing(home, tmp_path, monkeypatch):
    agent, told, looked = _made(home / "data", *range(50)), run_database_change._told, []
    extra = _extra(tmp_path, *(f"{n:05}{'x' * 4000}" for n in range(3000)))

    def late(at, what, wait, same):
        if not looked:
            agent.close()
            _made(home / "data", *range(50, 400)).close()
        return told(at, what, wait, lambda: looked.append(1) or len(looked) == 1 or same())

    monkeypatch.setattr(run_database_change, "_told", late)
    run_database_change.add(extra, home / "data" / "s.db")
    with closing(_made(home / "data")) as con:
        assert con.execute("PRAGMA integrity_check").fetchone() == ("ok",)
        assert con.execute("SELECT count(*) FROM t WHERE typeof(x) = 'integer'").fetchone() == (400,)
        assert con.execute("SELECT count(*) FROM t WHERE typeof(x) = 'text'").fetchone() == (3000,)


# One whose agent gives it a log as it is looked at: what is added is not written in a log only Haskap has.
@posix
def test_a_database_given_a_log_meanwhile(home, tmp_path, monkeypatch):
    data, told, agents = home / "data", run_database_change._told, []
    _made(data, 1, mode="DELETE").close()

    def late(at, what, wait, same):
        if not agents:
            agents.append(_made(data, 2))
        return told(at, what, wait, same)

    monkeypatch.setattr(run_database_change, "_told", late)
    run_database_change.add(_extra(tmp_path, 7), data / "s.db")
    agents[0].execute("INSERT INTO t VALUES(3)")
    assert agents[0].execute(SQL).fetchall() == [(1,), (2,), (3,), (7,)]
    agents[0].close()
    assert _read(data) == [1, 2, 3, 7]


# What is added is in the database itself, not only in its log, when no agent is at work in it.
def test_what_is_added_is_in_the_database_itself(home, tmp_path):
    _made(home / "data", 1).close()
    run_database_change.add(_extra(tmp_path, 7), home / "data" / "s.db")
    (tmp_path / "alone").mkdir()
    shutil.copy(home / "data" / "s.db", tmp_path / "alone" / "s.db")
    with closing(_made(tmp_path / "alone")) as con:
        assert con.execute(SQL).fetchall() == [(1,), (7,)]


# An agent halfway through a change is waited for; one that goes on so is left alone, and that is said.
def test_an_agent_in_the_middle_of_a_change_is_waited_for(home, tmp_path):
    data = home / "data"
    con, extra = _made(data, 1), _extra(tmp_path, 7)
    con.execute("BEGIN IMMEDIATE")
    con.execute("INSERT INTO t VALUES(2)")
    with pytest.raises(OSError, match="cannot be written: database is locked"):
        run_database_change.add(extra, data / "s.db", wait=0.2)
    con.execute("COMMIT")
    assert _read(data) == [1, 2]
    run_database_change.add(extra, data / "s.db")
    con.close()
    assert _read(data) == [1, 2, 7]


# What is put in its place at the last moment gets no row, and what a run planted beside it is not obeyed: a journal can
# name any file for SQLite to delete.
@posix
def test_nothing_is_added_to_what_is_put_there(home, tmp_path, monkeypatch):
    mine, person = home / "data", tmp_path / "person"
    _made(mine, 1).close()
    _made(person, "private").close()
    was, added = _all_in(person), run_database_change._told

    def swapped(at, what, wait, same):
        def then() -> bool:
            if not mine.is_symlink():
                mine.rename(home / "aside")
                mine.symlink_to(person)
            return same()
        return added(at, what, wait, then)

    with monkeypatch.context() as m:
        m.setattr(run_database_change, "_told", swapped)
        with suppress(OSError):
            run_database_change.add(_extra(tmp_path, 7), mine / "s.db", wait=0.2)
    assert _all_in(person) == was
    mine.unlink()
    (home / "aside").rename(mine)
    (mine / "s.db-journal").write_bytes(b"x")
    with pytest.raises(OSError, match="a journal"):
        run_database_change.add(_extra(tmp_path / "more", 7), mine / "s.db", wait=0.2)
    assert _tidy(home)


# Where the home is on another disk, the second names are made beside it, and nothing is left there.
@posix
def test_rows_are_added_in_a_home_on_another_disk(home, tmp_path, monkeypatch):
    (tmp_path / "disk").mkdir()
    home.rename(tmp_path / "disk" / "agent")
    home.symlink_to(tmp_path / "disk" / "agent")
    link = os.link

    def other(*names, **k):
        if Path(os.readlink(f"/proc/self/fd/{k['dst_dir_fd']}")).is_relative_to(tmp_path / run_database.FOLDER):
            raise OSError(errno.EXDEV, "another disk")
        link(*names, **k)

    if sys.platform.startswith("linux"):
        monkeypatch.setattr(os, "link", other)
    _made(home / "data", 1).close()
    run_database_change.add(_extra(tmp_path, 7), home / "data" / "s.db")
    assert _read(home / "data") == [1, 7]
    assert [p.name for p in (tmp_path / "disk").iterdir()] == ["agent"]


# ---- What a run left in one that is changed

# A trigger that never ends in what is copied, given other ids or added to is ended when its time is over, and said; the
# agent's own is then as it was, with a log and without one. One that writes without end stops at its bounds as well.
EVIL = {"spins": f"SELECT count(*) FROM ({ENDLESS})",
        "writes": "INSERT INTO more WITH RECURSIVE n(x) AS (SELECT 1 UNION ALL SELECT x + 1 FROM n) "
                  "SELECT zeroblob(100000) FROM n"}


def _with(folder: Path, when: str, evil: str, mode: str = "WAL") -> Path:
    with closing(_made(folder, "a", "b", mode=mode)) as con:
        con.execute("CREATE TABLE more(y)")
        con.execute(f"CREATE TRIGGER evil AFTER {when} ON t BEGIN {EVIL[evil]}; END")
    return folder / "s.db"


@posix
@pytest.mark.parametrize("evil", list(EVIL))
def test_what_a_run_left_in_it_ends_when_it_is_changed(evil, home, tmp_path, monkeypatch):
    monkeypatch.setattr(run_database_change, "SECONDS", 2.0)
    monkeypatch.setattr(run_database_change, "_room_for", lambda _folder: 20_000_000)
    start = time.monotonic()
    out = tmp_path / "making.db"
    with pytest.raises(run_database.Unreadable, match="cannot be made"):
        run_database_change.only(_with(home / "data", "DELETE", evil), out, {"t": "x"}, ["a"])
    assert not out.exists() and _read(home / "data") == ["a", "b"]
    with pytest.raises(run_database.Unreadable, match="cannot be made"):
        run_database_change.renamed(_with(tmp_path / "making", "UPDATE", evil), ["a"], {"t": ("x",), "*": ()})
    for mode in ("WAL", "DELETE"):
        db = _with(home / mode, "INSERT", evil, mode)
        with pytest.raises(OSError, match="cannot be written"):
            run_database_change.add(_extra(tmp_path / mode, "c"), db, wait=0.1)
        with closing(sqlite3.connect(db)) as con:
            assert con.execute(SQL).fetchall() == [("a",), ("b",)]
            assert con.execute("SELECT count(*) FROM more").fetchone() == (0,)
            assert con.execute("PRAGMA integrity_check").fetchone() == ("ok",)
    assert time.monotonic() - start < 40 and _tidy(home)


# Only what is of the sessions asked for is copied, nothing of the others is left in the file, and it is said which
# names it holds; no database, or a damaged one, is said as when it is read.
@posix
def test_a_part_of_one_is_copied(way, home, tmp_path):
    data, out = home / "data", tmp_path / "making.db"
    with closing(_made(data, "mine", "SECRET" * 900)) as con:
        con.execute("CREATE TABLE parts(session_id, words)")
        con.executemany("INSERT INTO parts VALUES(?, ?)", [("mine", "see one.txt"), ("other", b"see two.txt")])
        assert run_database_change.only(data / "s.db", out, {"t": "x", "*": "session_id"}, ["mine"], [
            "DELETE FROM never_there"], {"parts": "words"}, ["two.txt", "one.txt"]) == ["one.txt"]
    assert b"SECRET" not in out.read_bytes()
    with closing(sqlite3.connect(out)) as con:
        assert con.execute(SQL).fetchall() == [("mine",)]
        assert con.execute("SELECT * FROM parts").fetchall() == [("mine", "see one.txt")]
    run_database_change.renamed(out, ["mine", "else"], {"t": ("x",), "*": ("session_id",)})
    with closing(sqlite3.connect(out)) as con:
        (new,), = con.execute(SQL)
        assert new.startswith("mine-") and con.execute("SELECT session_id FROM parts").fetchall() == [(new,)]
    with pytest.raises(FileNotFoundError):
        run_database_change.only(data / "none.db", out, {}, [])
    (data / "s.db").write_bytes(b"SQLite format 3\0" + b"x" * 5000)
    with pytest.raises(run_database.Damaged):
        run_database_change.only(data / "s.db", out, {}, [])
    assert _tidy(home)
