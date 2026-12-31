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
import sqlite3
import subprocess
import sys
import time
from contextlib import closing, suppress
from pathlib import Path

import pytest

from harness.runtime import anchored, run_database

SQL = "SELECT x FROM t ORDER BY x"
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


# Does ``do`` right before the first query of the next connection.
def _at_first_query(monkeypatch, do) -> list:
    done: list = []

    class Connection(sqlite3.Connection):
        def execute(self, sql, *given):
            if "sqlite_master" in sql and not done:
                done.append(do())
            return super().execute(sql, *given)

    connect = sqlite3.connect
    monkeypatch.setattr(sqlite3, "connect", lambda *a, **k: connect(*a, **{**k, "factory": Connection}))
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

    done = _at_first_query(monkeypatch, swap)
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
def test_a_writer_that_closes_meanwhile(ends, way, home, monkeypatch):
    data = home / "data"
    con = _made(data, 1)

    def meanwhile():
        con.execute("INSERT INTO t VALUES(2)")
        con.execute("PRAGMA wal_checkpoint(TRUNCATE)")
        con.execute("INSERT INTO t VALUES(3)")
        if ends:
            con.close()

    done = _at_first_query(monkeypatch, meanwhile)
    assert _read(data) == [1, 2, 3] and done
    if not ends:
        con.execute("INSERT INTO t VALUES(4)")
        assert _read(data) == [1, 2, 3, 4]
        con.close()
    assert _read(data)[:3] == [1, 2, 3] and _tidy(home)


# A log that is made once Haskap has begun is no trouble, for either of them.
@posix
def test_a_log_made_meanwhile(way, home, monkeypatch):
    data, cons = home / "data", []
    _made(data, 1).close()
    _at_first_query(monkeypatch, lambda: cons.append(_made(data, 2)))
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


# A run that cuts the shared memory short while Haskap reads does not end Haskap.
@posix
def test_shared_memory_cut_short(home):
    data = _cut_off(home / "data")
    code = ("import sqlite3, sys, os\nfrom pathlib import Path\nfrom harness.runtime import run_database\n"
            "class C(sqlite3.Connection):\n    def execute(self, sql, *a):\n        got = super().execute(sql, *a)\n"
            "        os.truncate(sys.argv[1] + '-shm', 0)\n        return got\n"
            "do = sqlite3.connect\nsqlite3.connect = lambda *a, **k: do(*a, **{**k, 'factory': C})\n"
            "print(run_database.rows(Path(sys.argv[1]), 't', 'SELECT x FROM t'))")
    got = subprocess.run([sys.executable, "-c", code, str(data / "s.db")], capture_output=True, text=True, check=False,
                         env={**os.environ, "PYTHONPATH": str(Path(run_database.__file__).parents[2]),
                              "HASKAP_HOME": str(home.parents[1] / "h")})
    assert (got.returncode, got.stdout) == (0, "[(1,)]\n"), got.stderr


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


# Where the table belongs there is something that runs what the run wrote in it: rows without an end, none at all
# without an end, one long call.
@pytest.mark.parametrize("made", [
    f"CREATE VIEW t(x) AS {ENDLESS}", f"CREATE VIEW T(x) AS {ENDLESS} WHERE x < 0",
    "CREATE VIRTUAL TABLE t USING fts5(x)",
    ("CREATE TABLE t(y); INSERT INTO t VALUES(1); "
     "ALTER TABLE t ADD COLUMN X AS (instr(zeroblob(40000000), zeroblob(20000000) || x'01'))")])
def test_a_table_that_is_none_is_refused(made, home):
    con = _made(home / "data")
    con.execute("DROP TABLE t")
    con.executescript(made)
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


# Only as many rows as are asked for are fetched, and a reading has an end, whatever it is at.
def test_a_reading_has_an_end(home, monkeypatch):
    _made(home / "data", 1, 2, 3).close()
    assert run_database.rows(home / "data" / "s.db", "t", ENDLESS) == [(1,)]
    monkeypatch.setattr(run_database, "SECONDS", 0.5)
    assert _said(home, "longer than 0.5 seconds", sql=ENDLESS + " WHERE x < 0") < 3


# A value as long as a big session is read, one longer than the bound is not.
def test_a_long_value(home, monkeypatch):
    _made(home / "data", b"x" * 20_000_000).close()
    assert len(_read(home / "data")[0]) == 20_000_000
    monkeypatch.setattr(run_database, "LONGEST", 10_000_000)
    assert _said(home, "longer than 10 MB") < 3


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
    _made(data.parent, b"x" * 3_000_000).close()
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
    with pytest.raises(run_database._Never, match="longer than"):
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
    with run_database._room() as (used, _fd):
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
