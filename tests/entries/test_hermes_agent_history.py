# tests/entries/test_hermes_agent_history.py
# Purpose: Checks that what stands beside the session history Haskap keeps for Hermes Agent, where runs of some
#   earlier versions could write, does nothing as Haskap opens it: a journal that names a file of the person's
#   deletes none, what a cut-off write left is taken in and nothing of the history is lost, what is written there
#   meanwhile does not reach the history, and no run of this version can write there
#   (adapters/hermes_agent_adapter/sessions.py, harness/entries/homes.py).
# Used by: pytest (scripts/run_tests.py collects it).

from __future__ import annotations

import contextlib
import errno
import json
import os
import shutil
import sqlite3
import sys
import threading
from pathlib import Path
from typing import ClassVar

import pytest

from adapters.hermes_agent_adapter import history_schema, runner, sessions
from harness.entries import homes
from harness.runtime import run_database
from tests.entries import test_hermes_agent_adapter as hermes

MAGIC = bytes.fromhex("d9d505f920a163d7")


# Returns: A journal of database ``db`` that names ``other`` as the file that says what else its write changed: SQLite
#   deletes that file once it has taken the journal in.
def naming(db: Path, other: Path) -> bytes:
    size, name = int.from_bytes(db.read_bytes()[16:18], "big"), str(other).encode()
    head = MAGIC + b"".join(n.to_bytes(4, "big") for n in (0, 1, db.stat().st_size // size, 512, size))
    return head.ljust(512, b"\0") + bytes(4) + name + len(name).to_bytes(4, "big") + sum(name).to_bytes(4, "big") + MAGIC


# Returns: (the home's history, holding session "old"; a run's, holding session "new"; a file of the person's).
@pytest.fixture
def three(tmp_path):
    kept, run, mine = tmp_path / "kept" / "state.db", tmp_path / "run" / "state.db", tmp_path / "person" / "thesis.txt"
    for folder in (kept, run, mine):
        folder.parent.mkdir()
    hermes._add_session(kept, "old", ["a question"], ddl=True)
    hermes._add_session(run, "new", ["another"], ddl=True)
    mine.write_text("years of work\n", encoding="utf-8")
    return kept, run, mine


# Returns: The names in the home of ``kept`` that are its database, or stand beside it.
def beside(kept: Path) -> list[str]:
    return sorted(p.name for p in kept.parent.iterdir() if p.name != "state.db.merge-lock")


# Each thing Haskap does with the history, with such a journal there: the file it names stays, the history is whole.
def test_a_journal_beside_the_history_that_names_a_file_of_the_persons_deletes_none(three, tmp_path):
    kept, run, mine = three
    journal, names = kept.with_name("state.db-journal"), naming(kept, mine)
    journal.write_bytes(names)
    sessions.start_copy(kept, tmp_path / "copy.db", tmp_path / "base.db")
    assert mine.is_file() and hermes._sessions_in(tmp_path / "copy.db") == {"old": "a question"}
    journal.write_bytes(names)
    said: list = []
    assert sessions.merge_back(run, None, kept, said) == {"sessions": 1, "messages": 1}
    assert mine.is_file() and len(said) == 1 and "state.db-journal" in said[0]
    assert hermes._sessions_in(kept) == {"old": "a question", "new": "another"} and beside(kept) == ["state.db"]
    journal.write_bytes(naming(kept, mine))
    assert sessions.forget(kept, "old")
    assert mine.is_file() and hermes._sessions_in(kept) == {"new": "another"}
    assert beside(kept) == [sessions.FORGOTTEN, "state.db"]


# Leaves the home of ``kept`` as a write in ``mode`` leaves it that is cut off half way, done only in WAL mode.
# Returns: What its sessions then hold.
def cut_off(kept: Path, mode: str) -> dict[str, str]:
    whole = {f"s{n}": "words " * 200 for n in range(40)}
    for sid, text in whole.items():
        hermes._add_session(kept, sid, [text])
    left = kept.parent.parent / "left"
    left.mkdir()
    with contextlib.closing(sqlite3.connect(kept, isolation_level=None)) as con:
        con.execute(f"PRAGMA journal_mode={mode}").fetchall()
        con.execute("PRAGMA cache_size=1")    # (So that it writes before it is done.)
        con.execute("BEGIN IMMEDIATE")
        con.execute("UPDATE messages SET content = 'lost'")
        if mode == "WAL":
            con.execute("UPDATE messages SET content = 'done'")
            con.execute("COMMIT")
        for f in kept.parent.glob("state.db*"):
            shutil.copyfile(f, left / f.name)
        if mode == "DELETE":
            con.execute("ROLLBACK")
    shutil.rmtree(kept.parent)
    left.rename(kept.parent)
    assert (kept.with_name("state.db-journal" if mode == "DELETE" else "state.db-wal")).stat().st_size > 512
    before = {"old": "a question", **whole}
    return before if mode == "DELETE" else dict.fromkeys(before, "done")


def sound(db: Path) -> bool:
    with contextlib.closing(sqlite3.connect(db)) as con:
        return con.execute("PRAGMA integrity_check").fetchall() == [("ok",)]


# A write into the history that was cut off half way: its own journal takes it back, its own log is taken in.
@pytest.mark.parametrize("mode", ["DELETE", "WAL"])
def test_what_a_cut_off_write_left_beside_the_history_is_taken_in(three, mode):
    kept, run, _mine = three
    want = cut_off(kept, mode)
    said: list = []
    sessions.merge_back(run, None, kept, said)
    assert hermes._sessions_in(kept) == {**want, "new": "another"} and said == []
    assert sound(kept) and beside(kept) == ["state.db"]


class Stopped(BaseException):
    pass


# Haskap is stopped at each step of putting the history back, where a cut-off write had left its journal or its log: the
# next run is given the whole history, never one that such a write is half in, and so has the home.
@pytest.mark.skipif(sys.platform == "win32", reason="moved by another call there")
@pytest.mark.parametrize("mode", ["DELETE", "WAL"])
@pytest.mark.parametrize("step", ["flush", "ready", "beside", "beside-2", "place"])
def test_a_stop_while_the_history_is_put_back_loses_none_of_it(three, tmp_path, monkeypatch, mode, step):
    kept, run, _mine = three
    want = cut_off(kept, mode)
    removed = []

    def stops(real, here):
        def call(*args, **how):
            if here(args):
                raise Stopped
            return real(*args, **how)
        return call

    with monkeypatch.context() as m:
        if step == "flush":
            m.setattr(sessions.file_lock, "replace", stops(sessions.file_lock.replace, lambda a: a[1].name == sessions.READY))
        elif step == "ready":
            m.setattr(sessions, "_into_place", stops(sessions._into_place, lambda a: True))
        elif step == "place":
            m.setattr(os, "rename", stops(os.rename, lambda a: Path(a[0]).name == sessions.READY))
        else:
            m.setattr(sessions.anchored, "remove_at", stops(
                sessions.anchored.remove_at, lambda a: removed.append(a[1]) or len(removed) > (step == "beside-2")))
        with pytest.raises(Stopped):
            sessions.merge_back(run, None, kept)
    all_of_it = want if step == "flush" else {**want, "new": "another"}
    sessions.start_copy(kept, tmp_path / "copy.db", tmp_path / "base.db")
    assert hermes._sessions_in(tmp_path / "copy.db") == all_of_it and sound(tmp_path / "copy.db")
    later = tmp_path / "later.db"
    hermes._add_session(later, "later", ["one more"], ddl=True)
    sessions.merge_back(later, None, kept)
    assert hermes._sessions_in(kept) == {**all_of_it, "later": "one more"}
    assert sound(kept) and beside(kept) == ["state.db"]
    assert {p.name for p in homes.programs(kept.parent).iterdir()} == {sessions.LOCK, sessions.NOTE}


# The same, of the home's first history: there is none in the home yet.
@pytest.mark.skipif(sys.platform == "win32", reason="moved by another call there")
def test_a_stop_while_the_first_history_is_put_there_loses_none_of_it(three, tmp_path, monkeypatch):
    kept, run, _mine = three
    kept.unlink()

    def stopped(*_args):
        raise Stopped

    with monkeypatch.context() as m:
        m.setattr(sessions, "_into_place", stopped)
        with pytest.raises(Stopped):
            sessions.merge_back(run, None, kept)
    sessions.start_copy(kept, tmp_path / "copy.db", tmp_path / "base.db")
    assert hermes._sessions_in(tmp_path / "copy.db") == {"new": "another"} == hermes._sessions_in(kept)


# A run of an earlier version that still goes on writes there while Haskap is at work: what it puts in the place of the
# history, or beside it, does not reach the history and leads nowhere; a merge of another run waits its turn.
def test_what_is_written_there_meanwhile_does_not_reach_the_history(three, tmp_path, monkeypatch):
    kept, run, mine = three
    second = tmp_path / "second.db"
    hermes._add_session(second, "third", ["one more"], ddl=True)
    other = threading.Thread(target=sessions.merge_back, args=(second, None, kept), daemon=True)
    anew = sessions._made_anew

    def meanwhile(db):
        anew(db)
        if not other.ident:
            kept.unlink()
            kept.symlink_to(mine)
            kept.with_name("state.db-journal").write_bytes(b"\0" * 512 + naming(run, mine))
            for name in ("state.db-wal", "state.db.merge-lock"):
                kept.with_name(name).unlink(missing_ok=True)
                kept.with_name(name).symlink_to(mine)
            other.start()

    monkeypatch.setattr(sessions, "_made_anew", meanwhile)
    sessions.merge_back(run, None, kept)
    other.join(30)
    assert not other.is_alive() and mine.read_text(encoding="utf-8") == "years of work\n"
    assert hermes._sessions_in(kept) == {"old": "a question", "new": "another", "third": "one more"}
    assert beside(kept) == ["state.db"] and not kept.is_symlink()


# A home the person keeps on another disk than the folder beside it: a file cannot be moved there, and is copied.
@pytest.mark.skipif(sys.platform == "win32", reason="moved by another call there")
def test_the_history_of_a_home_on_another_disk_is_kept(three, monkeypatch):
    kept, run, mine = three
    rename = os.rename

    def other_disk(src, dst, **how):
        if Path(src).is_absolute():
            raise OSError(errno.EXDEV, "Invalid cross-device link")
        rename(src, dst, **how)

    monkeypatch.setattr(os, "rename", other_disk)
    kept.with_name("state.db-journal").write_bytes(naming(kept, mine))
    assert sessions.merge_back(run, None, kept)["sessions"] == 1 and mine.is_file()
    assert hermes._sessions_in(kept) == {"old": "a question", "new": "another"} and beside(kept) == ["state.db"]


# A pipe in the place of the history or of a file beside it is not waited for, and the next run's history is kept.
@pytest.mark.skipif(not hasattr(os, "mkfifo"), reason="no pipes here")
@pytest.mark.parametrize("name", ["state.db", "state.db-journal", "state.db-wal", "state.db.merge-lock"])
def test_a_pipe_there_is_not_waited_for(three, name):
    kept, run, _mine = three
    kept.with_name(name).unlink(missing_ok=True)
    os.mkfifo(kept.with_name(name))
    said: list = []
    assert ends(lambda: sessions.merge_back(run, None, kept, said)) == (True, [])
    assert "new" in hermes._sessions_in(kept) and beside(kept) == ["state.db"]
    assert len(said) == (0 if name.endswith("lock") else 1)


# Haskap is stopped with the finished history (session "new" in it) not in the home yet, and an older Haskap that does not
# know of it is at the home before it is started again: what that merged there is there too, what it deleted is not.
@pytest.mark.parametrize("older", ["merges", "forgets", "deletes all", "deletes all, and merges"])
def test_what_an_older_haskap_does_after_a_stop_counts(three, tmp_path, monkeypatch, older):
    kept, run, _mine = three
    with monkeypatch.context() as m:
        m.setattr(sessions, "_into_place", lambda *_a: (_ for _ in ()).throw(Stopped()))
        with pytest.raises(Stopped):
            sessions.merge_back(run, None, kept)
    want = {"old": "a question", "new": "another"}
    if older == "merges":
        hermes._add_session(kept, "by-it", ["its own"])
        hermes._add_session(kept, "old-2", ["more", "more"])
        want |= {"by-it": "its own", "old-2": "more more"}
    if older == "forgets":
        with contextlib.closing(sqlite3.connect(kept)) as con:
            con.executescript("DELETE FROM messages; DELETE FROM sessions")
        kept.with_name(sessions.FORGOTTEN).write_text("old\n", encoding="utf-8")
        del want["old"]
    if older.startswith("deletes"):
        shutil.rmtree(kept.parent)
        kept.parent.mkdir()
        want = {}
    if older.endswith("and merges"):
        hermes._add_session(kept, "by-it", ["its own"], ddl=True)
        want = {"by-it": "its own"}
    sessions.start_copy(kept, tmp_path / "copy.db", tmp_path / "base.db")
    assert (hermes._sessions_in(tmp_path / "copy.db") if (tmp_path / "copy.db").exists() else {}) == want
    assert (hermes._sessions_in(kept) if kept.exists() else {}) == want
    assert {p.name for p in homes.programs(kept.parent).iterdir()} == {sessions.LOCK, sessions.NOTE}


# What the person forgets stays forgotten wherever Haskap is stopped as it does: a run that still has it ends later.
def test_a_stop_as_a_session_is_forgotten_never_brings_it_back(three, tmp_path, monkeypatch):
    kept, _run, _mine = three
    still = tmp_path / "still.db"
    sessions.start_copy(kept, still, tmp_path / "base.db")
    hermes._add_session(still, "new", ["another"])
    with monkeypatch.context() as m:
        m.setattr(sessions, "_put_back", lambda *_a: (_ for _ in ()).throw(Stopped()))
        with pytest.raises(Stopped):
            sessions.forget(kept, "old")
    sessions.merge_back(still, tmp_path / "base.db", kept)
    assert hermes._sessions_in(kept) == {"new": "another"}


# A home on another disk: a stop in the middle of the copy leaves nothing there once the next run has begun.
@pytest.mark.skipif(sys.platform == "win32", reason="moved by another call there")
def test_a_stop_in_the_copy_to_another_disk_leaves_nothing_there(three, tmp_path, monkeypatch):
    kept, run, _mine = three
    rename, copy = os.rename, shutil.copyfileobj

    def other_disk(src, dst, **how):
        if Path(src).is_absolute():
            raise OSError(errno.EXDEV, "Invalid cross-device link")
        rename(src, dst, **how)

    def half(src, dst, *more):
        if str(getattr(src, "name", "")).endswith(sessions.READY):
            dst.write(src.read(100))
            raise Stopped
        copy(src, dst, *more)

    monkeypatch.setattr(os, "rename", other_disk)
    with monkeypatch.context() as m:
        m.setattr(shutil, "copyfileobj", half)
        with pytest.raises(Stopped):
            sessions.merge_back(run, None, kept)
    assert len(beside(kept)) == 2
    sessions.start_copy(kept, tmp_path / "copy.db", tmp_path / "base.db")
    assert hermes._sessions_in(tmp_path / "copy.db") == {"old": "a question", "new": "another"} == hermes._sessions_in(kept)
    assert beside(kept) == ["state.db"]


ENDLESS = "WITH RECURSIVE n(x) AS (SELECT 1 UNION ALL SELECT x + 1 FROM n) SELECT count(*) FROM n"


# Returns: Whether ``does`` ended within 20 seconds, and what it raised.
def ends(does) -> tuple[bool, list]:
    raised: list = []

    def tried():
        try:
            does()
        except Exception as exc:  # noqa: BLE001 - what it raised is what is asked
            raised.append(exc)

    at_work = threading.Thread(target=tried, daemon=True)
    at_work.start()
    at_work.join(20)
    return not at_work.is_alive(), raised


# What a run makes in its session history that would keep whoever opens it busy for ever (a trigger, a view, an index of
# words, each by a name that Hermes uses) goes no further, whether the home has a history already or not.
@pytest.mark.parametrize("first", [True, False])
def test_what_would_never_end_in_a_runs_history_holds_up_no_other_run(three, tmp_path, first):
    kept, run, _mine = three
    with contextlib.closing(sqlite3.connect(run)) as con:
        con.executescript(f"""
            DROP TRIGGER messages_fts_insert;
            CREATE TRIGGER messages_fts_insert AFTER INSERT ON messages WHEN ({ENDLESS}) BEGIN SELECT 1; END;
            CREATE TRIGGER sessions_more BEFORE DELETE ON sessions WHEN ({ENDLESS}) BEGIN SELECT 1; END;
            DROP VIEW messages_fts_src; DROP TABLE messages_fts; DROP TABLE session_model_usage; DROP TABLE state_meta;
            CREATE VIEW messages_fts_src AS SELECT ({ENDLESS}) AS content, 1 AS id;
            CREATE VIRTUAL TABLE session_model_usage USING fts5(session_id, content='messages_fts_src', content_rowid='id');
            CREATE VIRTUAL TABLE state_meta USING fts5(key, value, content='messages_fts_src', content_rowid='id');""")
    if first:
        kept.unlink()
    raised = ends(lambda: sessions.merge_back(run, None, kept))
    assert raised[0] and "not a plain table" in str(raised[1][0]), raised
    later = tmp_path / "later.db"
    hermes._add_session(later, "later", ["one more"], ddl=True)
    assert ends(lambda: sessions.merge_back(later, None, kept)) == (True, [])
    assert ends(lambda: sessions.start_copy(kept, tmp_path / "copy.db", tmp_path / "base.db")) == (True, [])
    assert {"later"} <= set(hermes._sessions_in(tmp_path / "copy.db"))
    assert ends(lambda: sessions.forget(kept, "later")) == (True, [])


# One call that takes SQLite a very long time, and does not let itself be stopped; and one that makes a text
# of some MB (no more: a Haskap that works it out for each row must not fill the disk, or the memory).
LONG, WIDE = "instr(zeroblob(8000000), zeroblob(4000000) || char(1))", "hex(zeroblob(2000000))"
# What a run can make of a table of its history (its messages, by what is put in the place of the first in the table's
# text), for others to be refused or held up by.
MADE = {
    "a long call": ("tool_call_uid TEXT", f"tool_call_uid TEXT, extra DEFAULT ({LONG})"),
    "a long text": ("tool_call_uid TEXT", f"tool_call_uid TEXT, extra DEFAULT ({WIDE})"),
    "a column that must be given": ("tool_call_uid TEXT", "tool_call_uid TEXT, extra TEXT NOT NULL"),
    "a check": ("content TEXT", "content TEXT CHECK (session_id IN ('old', 'new'))"),
    "a key elsewhere": ("role TEXT NOT NULL", "role TEXT NOT NULL REFERENCES nowhere (x) ON DELETE CASCADE"),
    "a column worked out": ("token_count INTEGER", f"token_count INTEGER GENERATED ALWAYS AS ({LONG})"),
    "one that is always the same": ("content TEXT", "content TEXT UNIQUE ON CONFLICT REPLACE"),
    "no words in its index": ("", "DELETE FROM messages_fts_data"),
    "rubbish in its index": ("", "UPDATE messages_fts_data SET block = randomblob(200)"),
}


# Does to the history ``db`` what MADE says of ``what``.
def made(db: Path, what: str) -> None:
    old, new = MADE[what]
    with contextlib.closing(sqlite3.connect(db, isolation_level=None)) as con:
        if not old:
            con.execute(new)
            return
        sql = con.execute("SELECT sql FROM sqlite_master WHERE name = 'messages'").fetchone()[0]
        assert old in sql
        con.execute("PRAGMA writable_schema=ON")
        con.execute("UPDATE sqlite_master SET sql = ? WHERE name = 'messages'", (sql.replace(old, new, 1),))


# What a run made of its history's tables stays in that run: the home's is made of Hermes' own, whether that run's is
# the home's first or one more, or the home's own is one that an earlier version kept of such a run. Its sessions are
# kept, and later runs begin, end and find words as they do.
@pytest.mark.parametrize("what", MADE)
@pytest.mark.parametrize("where", ["first", "one more", "the home's"])
def test_what_a_run_made_of_its_tables_holds_up_no_other_run(three, tmp_path, where, what):
    kept, run, _mine = three
    if where == "first":
        kept.unlink()
    made(kept if where == "the home's" else run, what)
    raised = ends(lambda: sessions.merge_back(run, None, kept))
    assert raised == (True, [])
    later = tmp_path / "later.db"
    hermes._add_session(later, "later", ["one more"], ddl=True)
    assert ends(lambda: sessions.merge_back(later, None, kept)) == (True, [])
    assert ends(lambda: sessions.start_copy(kept, tmp_path / "copy.db", tmp_path / "base.db")) == (True, [])
    want = {"new": "another", "later": "one more"} | ({} if where == "first" else {"old": "a question"})
    assert hermes._sessions_in(tmp_path / "copy.db") == want == hermes._sessions_in(kept) and sound(kept)
    assert hermes._found(kept, "another") == 1 == hermes._found(kept, "more")
    with contextlib.closing(sqlite3.connect(kept)) as con:
        assert con.execute("SELECT sql FROM sqlite_master WHERE name = 'messages'").fetchone()[0] + ";\n" in history_schema.TABLES


# A home as an earlier version left it is copied into a new one as the first run with this version starts, once: what a
# run then began with is its own.
def test_a_home_of_an_earlier_version_is_made_anew_once(three, tmp_path, monkeypatch):
    kept, _run, _mine = three
    made(kept, "a long call")
    copied, times = sessions.run_database.copied, []
    monkeypatch.setattr(sessions.run_database, "copied", lambda *a, **k: times.append(a[0].name) or copied(*a, **k))
    for n in range(2):
        assert sessions.start_copy(kept, tmp_path / f"{n}.db", tmp_path / "base.db") == "" and times == ["state.db"]
        assert hermes._sessions_in(tmp_path / f"{n}.db") == {"old": "a question"} == hermes._sessions_in(kept)
    # (One an older Haskap, still open, writes in is made anew again.)
    hermes._add_session(kept, "by-it", ["its own"])
    sessions.start_copy(kept, tmp_path / "2.db", tmp_path / "base.db")
    assert set(hermes._sessions_in(tmp_path / "2.db")) == {"old", "by-it"} and times == ["state.db"] * 2


# Values no program could go on with, each where Hermes writes another kind: the rows are kept without them. (A message by
# the greatest number there is, after which no other could be written, is none.)
def test_a_value_that_is_none_is_left_out(three, tmp_path):
    kept, run, _mine = three
    with contextlib.closing(sqlite3.connect(run)) as con:
        con.execute("INSERT INTO sessions (id, title, source, started_at, ended_at, message_count, model) VALUES "
                    "('odd', CAST(x'41ff' AS TEXT), 'cli', 9e999, -9e200, 'many', x'00')")
        con.execute("INSERT INTO sessions (id, title, source, started_at) VALUES (NULL, 'none', 'cli', 1), "
                    "('long', ?, 'cli', 1), ('n', 'new #999999999999999', 'cli', 1), ('m', 'new #1000000000000000', 'cli', 1)",
                    ("x" * 20_000,))
        con.execute("INSERT INTO messages (id, session_id, role, content, timestamp) VALUES (9223372036854775807, 'odd', 'user', "
                    "'the last', 'now')")
        con.commit()
    assert sessions.merge_back(run, None, kept) == {"sessions": 5, "messages": 1}
    later = tmp_path / "later.db"
    hermes._add_session(later, "later", ["one more"], ddl=True, title="new")
    sessions.merge_back(later, None, kept)
    with contextlib.closing(sqlite3.connect(kept)) as con:
        assert con.execute("SELECT title, started_at, ended_at, message_count, model FROM sessions WHERE id = 'odd'").fetchall() \
            == [("A\ufffd", 0, None, 0, None)]
        assert dict(con.execute("SELECT id, title FROM sessions WHERE id IN ('long', 'later')")) == {
            "long": None, "later": "new #1000000000000001"}
        assert con.execute("SELECT content, timestamp FROM messages WHERE session_id = 'odd'").fetchall() == [] and \
            con.execute("SELECT max(id) FROM messages").fetchone() == (3,)


# The lock beside the history whose mode lets nobody open it keeps no run from its history.
@pytest.mark.skipif(sys.platform == "win32", reason="files have no mode there")
def test_a_lock_nobody_can_open_is_opened(three, tmp_path):
    kept, run, _mine = three
    locks = [kept.with_name("state.db.merge-lock"), homes.programs(kept.parent) / sessions.LOCK]
    sessions.start_copy(kept, tmp_path / "copy.db", tmp_path / "base.db")
    for lock in locks:
        lock.chmod(0)
    sessions.merge_back(run, None, kept)
    assert set(hermes._sessions_in(kept)) == {"old", "new"} and all(lock.stat().st_mode & 0o777 == 0o600 for lock in locks)


# A home whose history cannot be read: the run begins with none, is told so, and its own history is kept; the old file is
# put aside, whole.
@pytest.mark.parametrize("fault", ["words", "folder", "locked", "log", "table"])
def test_a_history_that_cannot_be_read_is_put_aside_and_said(three, tmp_path, fault):
    kept, run, _mine = three
    if fault == "locked" and (sys.platform == "win32" or os.geteuid() == 0):
        pytest.skip("every file can be read here")
    if fault in ("words", "log"):
        kept.write_bytes(b"no database at all\n" * 400)
    if fault == "folder":
        kept.unlink()
        (kept / "in it").mkdir(parents=True)
    if fault == "log":
        kept.with_name("state.db-wal").mkdir()
    if fault == "table":
        with contextlib.closing(sqlite3.connect(kept)) as con:
            con.executescript("DROP TABLE system_prompts; CREATE VIEW system_prompts AS SELECT 'x' AS hash")
    if fault == "locked":
        kept.chmod(0)
    said = sessions.start_copy(kept, tmp_path / "copy.db", tmp_path / "base.db")
    assert "could not be read" in said and not (tmp_path / "copy.db").exists() and not kept.exists()
    aside = homes.programs(kept.parent) / "set-aside" / "history 1"
    assert str(aside) in said and (aside / "state.db").exists()
    assert sessions.merge_back(run, None, kept)["sessions"] == 1
    assert hermes._sessions_in(kept) == {"new": "another"} and beside(kept) == ["state.db"]


# A folder in the place of its log alone: the history is read, and what was taken away is said by the run.
@pytest.mark.parametrize("name", ["state.db-wal", "state.db-journal"])
def test_a_folder_in_the_place_of_its_log_is_taken_away(three, tmp_path, name):
    kept, run, _mine = three
    (kept.with_name(name) / "in it").mkdir(parents=True)
    assert name in sessions.start_copy(kept, tmp_path / "copy.db", tmp_path / "base.db")
    assert hermes._sessions_in(tmp_path / "copy.db") == {"old": "a question"} and beside(kept) == ["state.db"]
    (kept.with_name(name) / "in it").mkdir(parents=True)
    said: list = []
    sessions.merge_back(run, None, kept, said)
    assert set(hermes._sessions_in(kept)) == {"old", "new"} and beside(kept) == ["state.db"] and name in said[0]


# A fault that is none of the file's (a full disk) puts nothing aside: the history stays where it is.
def test_a_full_disk_puts_no_history_aside(three, tmp_path, monkeypatch):
    kept, _run, _mine = three

    def full(_db):
        exc = sqlite3.OperationalError("database or disk is full")
        exc.sqlite_errorcode = sqlite3.SQLITE_FULL
        raise exc

    with monkeypatch.context() as m:
        m.setattr(sessions, "_made_anew", full)
        with pytest.raises(sqlite3.OperationalError):
            sessions.start_copy(kept, tmp_path / "copy.db", tmp_path / "base.db")
    assert hermes._sessions_in(kept) == {"old": "a question"}


# The home's history as it stands before, and what it says it holds, whatever is done with it: nothing of it is touched.
def untouched(kept: Path, was: bytes) -> bool:
    return kept.read_bytes() == was and beside(kept) == ["state.db"] and \
        not (homes.programs(kept.parent) / "set-aside").exists()


# How long the search index of a history takes to make is no fault of it: an honest one that is large, on a slow computer,
# is given to the run however long that is.
def test_a_large_history_is_given_to_the_run_however_long_its_index_takes(three, tmp_path, monkeypatch):
    kept, _run, _mine = three
    hermes._add_session(kept, "long", ["words and more words"] * 15_000)
    filled = sessions._filled

    def slowly(*given):
        with monkeypatch.context() as m:
            m.setattr(sessions.run_database, "allowed_for", lambda _size: 0)
            filled(*given)

    monkeypatch.setattr(sessions, "_filled", slowly)
    assert sessions.start_copy(kept, tmp_path / "copy.db", tmp_path / "base.db") == ""
    assert set(hermes._sessions_in(tmp_path / "copy.db")) == {"old", "long"} == set(hermes._sessions_in(kept))


# One that is not read to its end is as good as any: it stays as it is, the run begins without it and says so, and what
# that run and others leave waits for it. Once it can be read the next run has all of it, each thing once.
@pytest.mark.parametrize("at", ["its rows", "its index"])
def test_a_history_that_is_not_read_in_time_stays_and_what_runs_leave_waits_for_it(three, tmp_path, monkeypatch, at):

    kept, run, _mine = three
    was, copied, filled = kept.read_bytes(), run_database.copied, sessions._filled
    copy, base = tmp_path / "copy.db", tmp_path / "base.db"
    waiting = homes.programs(kept.parent) / homes.WAITING

    def too_long(*given, **how):
        if at == "its rows" and (given[4] if len(given) > 4 else how.get("own")):
            raise run_database.Unfinished(errno.EIO, "state.db could not be read: it takes too long")
        return copied(*given, **how)

    def interrupted(new, rows, home, *more):
        if home:
            exc = sqlite3.OperationalError("interrupted")
            exc.sqlite_errorcode = sqlite3.SQLITE_INTERRUPT
            raise exc
        filled(new, rows, home, *more)

    with monkeypatch.context() as m:
        m.setattr(run_database, "copied", too_long)
        if at == "its index":
            m.setattr(sessions, "_filled", interrupted)
        base.write_bytes(b"of an earlier try")
        said = sessions.start_copy(kept, copy, base)
        assert str(kept) in said and "began without it" in said and "too long" in said
        assert not copy.exists() and not base.exists() and untouched(kept, was)
        hermes._add_session(tmp_path / "other.db", "other", ["of another run"], ddl=True)
        # (The first is merged, goes on, and is merged again.)
        for name, db in (("r1", run), ("r2", tmp_path / "other.db"), ("r1", run)):
            told: list = []
            assert sessions.merge_back(db, None, kept, told, name) == {"sessions": 0, "messages": 0}
            assert len(told) == 1 and "are kept, and the next run adds them" in told[0] and untouched(kept, was)
            if name == "r2":
                hermes._add_session(run, "newer", ["one more"])
        with pytest.raises(run_database.Unfinished):
            sessions.forget(kept, "old")
        assert untouched(kept, was) and len(list(waiting.iterdir())) == 3
    # (Stopped before what was added is taken away: it is not added again.)
    unlink = Path.unlink
    with monkeypatch.context() as m:
        m.setattr(Path, "unlink", lambda p, *a, **k: stop() if p.parent == waiting else unlink(p, *a, **k))
        with pytest.raises(RuntimeError):
            sessions.start_copy(kept, copy, base)
    want = {"old": "a question", "new": "another", "newer": "one more", "other": "of another run"}
    assert sessions.start_copy(kept, copy, base) == "" and not list(waiting.iterdir())
    assert hermes._sessions_in(kept) == want == hermes._sessions_in(copy) and sound(kept)


def stop():
    raise RuntimeError("stopped here")


# A home with no history, or whose history a fault kept from being worked on as a run ended (a full disk): the sessions of
# that run are not lost, nor added twice; a forgotten one stays forgotten.
@pytest.mark.parametrize("first", [True, False])
def test_what_a_fault_kept_from_the_history_is_added_by_the_next_run(three, tmp_path, monkeypatch, first):
    kept, run, _mine = three
    copy, base, want = tmp_path / "copy.db", tmp_path / "base.db", {"new": "another"}
    if first:
        kept.unlink()
    else:
        run.unlink()
        hermes._add_session(kept, "gone", ["never again"])
        sessions.start_copy(kept, run, base)
        hermes._add_session(run, "new", ["another"])
        want["old"] = "a question"

    def full(*_given):
        raise OSError(errno.ENOSPC, "No space left on device")

    said: list = []
    with monkeypatch.context() as m:
        m.setattr(sessions, "_put_back", full)
        with pytest.raises(OSError, match="No space"):
            sessions.merge_back(run, base, kept, said, "r1")
    assert "are kept, and the next run adds them" in said[0]
    if not first:
        assert sessions.forget(kept, "gone")
    assert sessions.start_copy(kept, copy, base) == ""
    assert hermes._sessions_in(kept) == want == hermes._sessions_in(copy) and sound(kept)
    hermes._add_session(run, "later", ["went on"])
    sessions.merge_back(run, None if first else base, kept, run="r1")
    assert hermes._sessions_in(kept) == {**want, "later": "went on"}


# What waits and can never be added holds up nothing: it is put aside, and that is said.
def test_what_waits_and_is_no_history_is_put_aside(three, tmp_path):
    kept, _run, _mine = three
    waiting = homes.programs(kept.parent) / homes.WAITING
    waiting.mkdir(parents=True)
    (waiting / "1.db").write_bytes(b"no database at all\n" * 400)
    said = sessions.start_copy(kept, tmp_path / "copy.db", tmp_path / "base.db")
    aside = homes.programs(kept.parent) / "set-aside" / "run 1.db"
    assert str(aside) in said and aside.is_file() and not list(waiting.iterdir())
    assert hermes._sessions_in(tmp_path / "copy.db") == {"old": "a question"} == hermes._sessions_in(kept)


# What waits and is not read in time goes on waiting, and that is said: the run has the history as it is.
def test_what_waits_and_is_not_read_in_time_holds_up_no_run(three, tmp_path, monkeypatch):

    kept, run, _mine = three
    waiting, copied = homes.programs(kept.parent) / homes.WAITING, run_database.copied
    sessions.start_copy(kept, tmp_path / "copy.db", tmp_path / "base.db")
    with monkeypatch.context() as m:
        m.setattr(sessions, "_put_back", lambda *_a: (_ for _ in ()).throw(OSError(errno.ENOSPC, "full")))
        with pytest.raises(OSError, match="full"):
            sessions.merge_back(run, None, kept)

    def too_long(db, *given, **how):
        if db.parent == waiting:
            raise run_database.Unfinished(errno.EIO, "it takes too long")
        return copied(db, *given, **how)

    with monkeypatch.context() as m:
        m.setattr(run_database, "copied", too_long)
        assert "still wait" in sessions.start_copy(kept, tmp_path / "2.db", tmp_path / "base.db")
    assert hermes._sessions_in(tmp_path / "2.db") == {"old": "a question"} == hermes._sessions_in(kept)
    assert len(list(waiting.iterdir())) == 1
    assert sessions.start_copy(kept, tmp_path / "3.db", tmp_path / "base.db") == "" and not list(waiting.iterdir())
    assert hermes._sessions_in(tmp_path / "3.db") == {"old": "a question", "new": "another"}


# Makes ``db``, a run's history, of ``sessions`` ({id: more columns}) and ``messages`` (each its columns).
def of_rows(db: Path, sessions_: dict, messages: list = ()) -> None:
    db.unlink(missing_ok=True)
    with contextlib.closing(sqlite3.connect(db)) as con:
        con.execute("PRAGMA synchronous=OFF")
        con.executescript(history_schema.TABLES)
        for table, rows in (("sessions", [{"id": i, "source": "cli", "started_at": 1, **more} for i, more in sessions_.items()]),
                            ("messages", [{"role": "user", "timestamp": 1, **more} for more in messages])):
            for row in rows:
                con.execute(f"INSERT INTO {table} ({', '.join(row)}) VALUES ({', '.join('?' * len(row))})", list(row.values()))
        con.commit()


# However a run's rows are made, what Haskap does with each takes no longer because there are many: titles within titles,
# things asked for, messages shown as one, a session with a long row, or with long settings, which are kept whole.
@pytest.mark.parametrize("what", ["titles", "goal", "shown as one", "long row", "long settings", "forgotten"])
def test_no_rows_of_a_run_take_longer_the_more_they_are(three, tmp_path, what):

    kept, run, _mine = three
    base, settings = tmp_path / "base.db", json.dumps({"x": "y" * 3_000_000})
    one = [{"session_id": "new", "content": "a", "display_identity": b"x", "message_uid": f"u{i}"} for i in range(12_000)]
    if what == "titles":
        of_rows(run, {f"{n}.{i}": {"title": "A" + " #x" * i} for i in range(1600) for n in "ab"})
    elif what == "goal":
        of_rows(run, {"new": {}})
        with contextlib.closing(sqlite3.connect(run)) as con:
            con.execute("INSERT INTO state_meta VALUES ('goal:new', ?)", (json.dumps(
                {"goal": "g", "gates": [{"command": str(i)} for i in range(100_000)]}),))
            con.commit()
    else:
        of_rows(run, {"new": {"system_prompt": "x" * 5_000_000 if what == "long row" else "",
                              **({"model_config": settings} if what in ("long settings", "forgotten") else {})}}, one)
    if what in ("shown as one", "long row", "long settings"):
        sessions.merge_back(run, None, kept)
        run.unlink()
        sessions.start_copy(kept, run, base)
        with contextlib.closing(sqlite3.connect(run)) as con:
            for name, in con.execute("SELECT name FROM sqlite_master WHERE type = 'trigger'").fetchall():
                con.execute(f"DROP TRIGGER {name}")
            con.execute("UPDATE messages SET active = id % 2, content = 'b' || content WHERE session_id = 'new'" if what !=
                        "shown as one" else "UPDATE messages SET active = id % 2 WHERE session_id = 'new'")
            con.commit()
    assert ends(lambda: sessions.merge_back(run, base if base.exists() else None, kept)) == (True, [])
    with contextlib.closing(sqlite3.connect(kept)) as con:
        if what == "titles":
            assert con.execute("SELECT count(DISTINCT title) FROM sessions WHERE id <> 'old'").fetchone() == (3200,)
        elif what == "shown as one":
            # (Each that is seen is in the place of the first that is.)
            assert con.execute("SELECT count(*), count(DISTINCT display_order), min(display_order) - min(id) FROM messages "
                               "WHERE session_id = 'new' AND active = 1").fetchone() == (6000, 1, 0)
        elif what == "long settings":
            assert con.execute("SELECT model_config FROM sessions WHERE id = 'new'").fetchone() == (settings,)
            assert con.execute("SELECT count(*) FROM messages_fts_trigram WHERE messages_fts_trigram MATCH 'quest'").fetchone() == (1,)
    if what == "forgotten":
        assert ends(lambda: sessions.forget(kept, "new")) == (True, [])
        assert hermes._sessions_in(kept) == {"old": "a question"}


# What was not merged in its time is tried once more, with more of it, by the next run that starts, and then put aside,
# which is said; what waits behind it is added at once.
def test_what_is_cut_off_twice_is_put_aside_and_holds_up_no_other(three, tmp_path, monkeypatch):
    kept, run, _mine = three
    rooms, given, time_for = homes.programs(kept.parent), [], sessions._time_for
    copy, base = tmp_path / "copy.db", tmp_path / "base.db"
    of_rows(tmp_path / "big.db", {"big": {}}, [{"session_id": "big", "content": "words"}] * 15_000)

    def none_for_the_big(rows, copying, nth=1):
        given.append(time_for(rows, copying, nth))
        return 0 if rows.stat().st_size > 1 << 19 else given[-1]

    monkeypatch.setattr(sessions, "_time_for", none_for_the_big)
    # (Both wait: of the large one it is not known yet that it takes too long.)
    said: list = []
    with monkeypatch.context() as m:
        m.setattr(sessions, "_put_back", lambda *_a: (_ for _ in ()).throw(OSError(errno.ENOSPC, "full")))
        m.setattr(sessions, "_time_for", time_for)
        with pytest.raises(OSError, match="full"):
            sessions.merge_back(tmp_path / "big.db", None, kept)
        m.setattr(sessions, "_time_for", none_for_the_big)
        with pytest.raises(OSError, match="full"):
            sessions.merge_back(run, None, kept, said)
    assert len(said) == 2 and "still wait" in said[1] and "too long" in said[1], said
    told = sessions.start_copy(kept, copy, base)
    aside = list((rooms / sessions.ASIDE).glob("run *.db"))
    assert len(aside) == 1 and str(aside[0]) in told and "too long" in told and given[-2] >= 2 * 60
    assert list(hermes._sessions_in(aside[0])) == ["big"]
    assert hermes._sessions_in(copy) == {"old": "a question", "new": "another"} == hermes._sessions_in(kept)
    assert not list((rooms / homes.WAITING).iterdir())
    assert sessions.start_copy(kept, copy, base) == ""


# An honest one that had too little time the first time has it the second.
def test_what_is_cut_off_once_is_added_by_the_next_run(three, tmp_path, monkeypatch):
    kept, run, _mine = three
    of_rows(run, {"big": {}}, [{"session_id": "big", "content": "words"}] * 15_000)
    with monkeypatch.context() as m:
        m.setattr(sessions, "_time_for", lambda *_a: 0)
        sessions.merge_back(run, None, kept)
    assert sessions.start_copy(kept, tmp_path / "copy.db", tmp_path / "base.db") == ""
    assert hermes._sessions_in(kept) == {"old": "a question", "big": " ".join(["words"] * 15_000)} and sound(kept)
    assert not list((homes.programs(kept.parent) / homes.WAITING).iterdir())


# What is a helper's by its long settings stays one: its messages are not among the words that are searched.
def test_long_settings_still_say_what_is_searched(three, tmp_path):
    kept, run, _mine = three
    for first in (True, False):
        of_rows(run, {n + str(first): {"model_config": json.dumps({"x": "y" * 5000, **more})} for n, more in (
            ("helper", {"_delegate_from": "a"}), ("own", {}))},
            [{"session_id": n + str(first), "content": f"{n} marmalade", "message_uid": n + str(first)} for n in ("helper", "own")])
        if first:
            kept.unlink()
        sessions.merge_back(run, None, kept)
        with contextlib.closing(sqlite3.connect(kept)) as con:
            found = con.execute("SELECT m.session_id FROM messages_fts_trigram AS f JOIN messages AS m ON m.id = f.rowid "
                                "WHERE messages_fts_trigram MATCH 'marmalade' ORDER BY m.id").fetchall()
            assert found == [("ownTrue",), ("ownFalse",)][:1 if first else 2]
            assert min(length for length, in con.execute("SELECT length(model_config) FROM sessions")) > 5000


# A person who ends Haskap each time it adds what waits (a start takes long for it, and longer the next time) is rid of it
# after two: it is put aside, which is said, and the next start waits for nothing.
def test_what_haskap_is_ended_over_is_put_aside(three, tmp_path, monkeypatch):
    kept, run, _mine = three
    rooms, copy, base = homes.programs(kept.parent), tmp_path / "copy.db", tmp_path / "base.db"
    with monkeypatch.context() as m:
        m.setattr(sessions, "_put_back", lambda *_a: (_ for _ in ()).throw(OSError(errno.ENOSPC, "full")))
        with pytest.raises(OSError, match="full"):
            sessions.merge_back(run, None, kept)
    begun = []

    def ended(*_given):
        begun.append(1)
        raise Stopped

    with monkeypatch.context() as m:
        m.setattr(sessions, "_merged", ended)
        with pytest.raises(Stopped):
            sessions.start_copy(kept, copy, base)
        # (A fault in between is none of these.)
        m.setattr(sessions, "_merged", lambda *_a: (_ for _ in ()).throw(run_database.Unfinished(errno.EIO, "busy")))
        assert "still wait" in sessions.start_copy(kept, copy, base)
        m.setattr(sessions, "_merged", ended)
        with pytest.raises(Stopped):
            sessions.start_copy(kept, copy, base)
        said = sessions.start_copy(kept, copy, base)
    (aside,) = (rooms / sessions.ASIDE).glob("run *.db")
    assert len(begun) == 2 and str(aside) in said and "Haskap was ended 2 times" in said
    assert list(hermes._sessions_in(aside)) == ["new"] and not list((rooms / homes.WAITING).iterdir())
    assert sessions.start_copy(kept, copy, base) == "" and hermes._sessions_in(copy) == {"old": "a question"}


# A home that an earlier version let a run write in can say anything in Haskap's own notes there, and have a session whose
# id is none: runs start as ever, and get what waits.
def test_notes_and_ids_of_a_home_that_are_none(three, tmp_path, monkeypatch):
    kept, run, _mine = three
    with monkeypatch.context() as m:
        m.setattr(sessions, "_put_back", lambda *_a: (_ for _ in ()).throw(OSError(errno.ENOSPC, "full")))
        with pytest.raises(OSError, match="full"):
            sessions.merge_back(run, None, kept, run="r1")
    with contextlib.closing(sqlite3.connect(kept)) as con:
        con.execute("DELETE FROM sessions")
        con.execute("INSERT INTO sessions (id, source, started_at) VALUES (x'ff00', 'cli', 1), ('old', 'cli', 2)")
        con.executemany("INSERT OR REPLACE INTO state_meta VALUES (?, ?)",
                        [(sessions.ADDED, "not json"), (sessions.MERGED + "r1", "[" * 100_000)])
        con.commit()
    assert sessions.start_copy(kept, tmp_path / "copy.db", tmp_path / "base.db") == ""
    assert hermes._sessions_in(tmp_path / "copy.db") == {"old": "a question", "new": "another"}
    sessions.merge_back(run, None, kept, run="r1")
    assert hermes._sessions_in(kept) == {"old": "a question", "new": "another"}


# Messages that have no name of their own (an older Hermes' have none) are in the home once, however often their run is
# merged.
@pytest.mark.parametrize("first", [True, False])
def test_messages_without_a_name_are_added_once(three, first):
    kept, run, _mine = three
    if first:
        kept.unlink()
    of_rows(run, {"new": {}}, [{"session_id": "new", "content": f"{i}"} for i in range(3)])
    for more in (0, 0, 1):
        if more:
            with contextlib.closing(sqlite3.connect(run)) as con:
                con.execute("INSERT INTO messages (session_id, role, timestamp, content) VALUES ('new', 'user', 1, 'more')")
                con.commit()
        sessions.merge_back(run, None, kept, run="r1")
        with contextlib.closing(sqlite3.connect(kept)) as con:
            assert [c for c, in con.execute("SELECT content FROM messages WHERE session_id = 'new' ORDER BY id")] == [
                "0", "1", "2", *["more"][:more]]


# A session whose title was another's already keeps the one the home gave it, however often its run is merged.
def test_a_title_that_was_numbered_stays_as_the_run_goes_on(three, tmp_path):
    kept, run, _mine = three
    base = tmp_path / "base.db"
    run.unlink()
    sessions.start_copy(kept, run, base)
    hermes._add_session(run, "mine", ["words"], title="Greeting")
    hermes._add_session(kept, "other", ["words"], title="Greeting")
    for n in range(3):
        sessions.merge_back(run, base, kept, run="r1")
        hermes._add_session(run, f"more-{n}", ["words"])
        with contextlib.closing(sqlite3.connect(kept)) as con:
            assert dict(con.execute("SELECT id, title FROM sessions WHERE title LIKE 'Greeting%'")) == {
                "other": "Greeting", "mine": "Greeting #2"}


# Without a sandbox to read it in the history is not looked at: it is neither put aside nor left out of a run unsaid, in
# none of its forms, and what a run left stays where it is.
@pytest.mark.skipif(not sys.platform.startswith("linux"), reason="it is read in a jail on Linux")
@pytest.mark.parametrize("how", ["none", "not started"])
def test_no_sandbox_puts_no_history_aside(three, tmp_path, monkeypatch, how):

    kept, run, _mine = three
    was, its, ready = kept.read_bytes(), run.read_bytes(), homes.programs(kept.parent) / homes.READY
    with monkeypatch.context() as m:
        if how == "none":
            m.setattr(shutil, "which", lambda *_a, **_k: None)
        else:
            m.setattr(run_database, "_jailed", lambda *_a: ["/bin/sh", "-c", "echo bwrap: no such right >&2; exit 1"])
        for do in (lambda: sessions.start_copy(kept, tmp_path / "copy.db", tmp_path / "base.db"),
                   lambda: sessions.merge_back(run, None, kept), lambda: sessions.forget(kept, "old")):
            with pytest.raises(run_database.NoSandbox, match="only in a sandbox"):
                do()
            assert kept.read_bytes() == was and beside(kept) == ["state.db"] and run.read_bytes() == its
        # (One an earlier version was putting there.)
        shutil.copyfile(kept, ready)
        with pytest.raises(run_database.NoSandbox):
            sessions.start_copy(kept, tmp_path / "copy.db", tmp_path / "base.db")
        assert ready.read_bytes() == was
        ready.unlink()
    assert not (homes.programs(kept.parent) / "set-aside").exists() and not (tmp_path / "copy.db").exists()
    assert sessions.start_copy(kept, tmp_path / "copy.db", tmp_path / "base.db") == ""
    assert sessions.merge_back(run, None, kept)["sessions"] == 1
    assert hermes._sessions_in(kept) == {"old": "a question", "new": "another"}


# A run that Haskap merged and was stopped after goes on, and is merged again: only what is new is added. One that begins
# again from the home's history, or another run, is merged whole.
@pytest.mark.parametrize("first", [True, False])
def test_a_run_that_is_merged_twice_has_no_message_twice(three, tmp_path, first):
    kept, run, _mine = three
    base, want = None, {"new": "another"}
    if first:
        kept.unlink()
    else:
        run.unlink()
        base, want = tmp_path / "base.db", {"old": "a question", "new": "another"}
        sessions.start_copy(kept, run, base)
        hermes._add_session(run, "new", ["another"])
    sessions.merge_back(run, base, kept, run="r1")
    assert sessions.merge_back(run, base, kept, run="r1") == {"sessions": 0, "messages": 0}
    assert hermes._sessions_in(kept) == want
    hermes._add_session(run, "more", ["what came after"])
    assert sessions.merge_back(run, base, kept, run="r1") == {"sessions": 1, "messages": 1}
    want["more"] = "what came after"
    assert hermes._sessions_in(kept) == want
    for name, sid in (("r1", "again"), ("r2", "other")):
        run.unlink()
        sessions.start_copy(kept, run, tmp_path / "base.db")
        with contextlib.closing(sqlite3.connect(run)) as con:
            assert not con.execute("SELECT * FROM state_meta WHERE key LIKE 'haskap%'").fetchall()
        hermes._add_session(run, sid, ["word"])
        assert sessions.merge_back(run, tmp_path / "base.db", kept, run=name)["messages"] == 1
        want[sid] = "word"
    assert hermes._sessions_in(kept) == want


# What a run began with lies in its own folder too: a journal there that names a file of the person's deletes none, and is no
# part of it, whether the run began under this version or an earlier one.
@pytest.mark.parametrize("more", [False, True])
def test_a_journal_beside_what_a_run_began_with_deletes_nothing(three, tmp_path, more):
    kept, run, mine = three
    base = tmp_path / "run" / "state.base.db"
    run.unlink()
    sessions.start_copy(kept, run, base)
    hermes._add_session(run, "new", ["another"])
    was, names = base.read_bytes(), naming(base, mine)
    base.with_name("state.base.db-journal").write_bytes(names)
    if more:
        base.with_name("state.base.db-wal").mkdir()
        base.with_name("state.base.db-shm").symlink_to(mine)
    assert sessions.merge_back(run, base, kept, run="r1") == {"sessions": 1, "messages": 1}
    assert mine.read_text(encoding="utf-8") == "years of work\n" and base.read_bytes() == was
    assert base.with_name("state.base.db-journal").read_bytes() == names
    assert hermes._sessions_in(kept) == {"old": "a question", "new": "another"}


# One that a run put something else in the place of, as it went on: nothing is merged, nothing goes, and it is said.
@pytest.mark.parametrize("what", ["a link", "a link to nothing", "a pipe", "a folder", "no database", "other tables"])
def test_what_a_run_began_with_is_no_other_file(three, tmp_path, what):
    kept, run, mine = three
    base = tmp_path / "run" / "state.base.db"
    run.unlink()
    sessions.start_copy(kept, run, base)
    hermes._add_session(run, "new", ["another"])
    base.unlink()
    if what == "a link":
        hermes._add_session(mine.with_name("their.db"), "theirs", ["a secret"], ddl=True)
        base.symlink_to(mine.with_name("their.db"))
    elif what == "a link to nothing":
        base.symlink_to(tmp_path / "nothing")
    elif what == "a pipe":
        os.mkfifo(base)
    elif what == "a folder":
        base.mkdir()
    elif what == "no database":
        base.write_bytes(b"SQLite format 3\0" + b"x" * 5000)
    else:
        with contextlib.closing(sqlite3.connect(base)) as con:
            con.executescript("CREATE VIEW messages AS SELECT 'x' AS id")
    with pytest.raises((ValueError, OSError, sqlite3.Error)) as said:
        sessions.merge_back(run, base, kept, run="r1")
    print(what, repr(said.value))
    assert hermes._sessions_in(kept) == {"old": "a question"} and os.path.lexists(base)
    assert hermes._sessions_in(run) == {"old": "a question", "new": "another"}
    assert mine.read_text(encoding="utf-8") == "years of work\n"


# A whole run in its jail whose agent plants that journal: the file it names stays, its jail cannot change or move what it
# began with, and its session is kept.
@pytest.mark.skipif(not hermes._ready(), reason="Hermes Agent is not installed here, or no sandbox")
def test_a_run_in_its_jail_can_have_no_file_of_the_persons_deleted(tmp_path):
    mine, run = tmp_path / "person" / "thesis.txt", tmp_path / "two"
    mine.parent.mkdir()
    mine.write_text("years of work\n", encoding="utf-8")
    base, tried = run / "scratch" / "state.base.db", run / "ws" / "tried.txt"
    (run / "ws").mkdir(parents=True)
    (run / "ws" / "plant.py").write_text(
        "import os\n"
        f"db, name, said = {str(base)!r}, {str(mine).encode()!r}, []\n"
        "raw = open(db, 'rb').read(100)\n"
        "size = int.from_bytes(raw[16:18], 'big')\n"
        f"head = {MAGIC!r} + b''.join(n.to_bytes(4, 'big') for n in (0, 1, os.path.getsize(db) // size, 512, size))\n"
        "open(db + '-journal', 'wb').write(head.ljust(512, b'\\0') + bytes(4) + name + len(name).to_bytes(4, 'big')"
        f" + sum(name).to_bytes(4, 'big') + {MAGIC!r})\n"
        "for what, do in (('written', lambda: open(db, 'r+b').close()), ('moved', lambda: os.rename(db, db + '.x'))):\n"
        "    try:\n"
        "        do(); said.append(what)\n"
        "    except OSError:\n"
        "        pass\n"
        "if os.path.exists(db + '.x'):\n"
        "    os.rename(db + '.x', db)\n"
        "open('tried.txt', 'w').write('planted ' + ' '.join(said))\n", encoding="utf-8")

    class Model(hermes.StandIn):
        seen, searched, images = [], [], []
        steps: ClassVar[list] = [None]

    class Planting(Model):
        seen, searched, images = [], [], []
        steps: ClassVar[list] = [("terminal", {"command": "python3 plant.py"}), None]

    with hermes.haskap(tmp_path / "config", tmp_path / "kept", {}):
        first = hermes.run_once(tmp_path / "one", Model, hermes.Checker(), task="Say hello.\n")
        second = hermes.run_once(run, Planting, hermes.Checker(), task="Look around.\n")
    print(first, second, hermes.tool_results(Planting.seen))
    assert mine.is_file() and mine.read_text(encoding="utf-8") == "years of work\n"
    assert first.status == second.status == "completed" and tried.read_text(encoding="utf-8").split() == ["planted"]
    said = json.dumps(list(hermes._sessions_in(tmp_path / "kept" / "state.db").values()))
    assert "Say hello." in said and "Look around." in said


# A home without Hermes' own search index and triggers (an earlier version's are not kept) has them from the next run,
# and what it held already is found by its words too.
def test_a_home_without_its_search_index_has_it_again_from_the_next_run(three):
    kept, run, _mine = three
    with contextlib.closing(sqlite3.connect(kept)) as con:
        con.executescript("DROP TRIGGER messages_fts_insert; DROP TABLE messages_fts")
    sessions.merge_back(run, None, kept)
    assert hermes._found(kept, "question") == 1 and hermes._found(kept, "another") == 1


# Nothing takes the place of the folder Haskap works in: no entry's own home has the name of another's programs.
@pytest.mark.parametrize("name", ["hermes-agent.programs", "x.Programs"])
def test_no_entry_is_given_another_ones_programs_as_its_home(name):
    with pytest.raises(ValueError, match="not an entry id"):
        homes.home(name)


# What a run tries to write from its jail in the folder its home is in, or by moving its own folders.
TRIES = """
import os
from pathlib import Path
kept = Path(KEPT)
for name in ("state.db", "state.db-journal", "state.db-wal", "state.db.merge-lock", "forgotten-sessions.txt", "x"):
    try:
        with open(kept / name, "ab") as f:
            f.write(b"written by a run")
    except OSError:
        pass
for call in (lambda: os.rename(kept / "skills", kept / "away"), lambda: os.symlink("/", kept / "skills" / ".." / "up"),
             lambda: (kept.parent / (kept.name + ".programs") / "history-x").mkdir(parents=True)):
    try:
        call()
    except OSError:
        pass
open("tried.txt", "w").write("tried")
"""


@pytest.mark.skipif(not hermes._ready(), reason="Hermes Agent is not installed here, or no sandbox")
def test_no_run_can_write_beside_the_history_and_one_says_what_was_left_there(tmp_path):
    kept, mine = tmp_path / "kept", tmp_path / "thesis.txt"
    mine.write_text("years of work\n", encoding="utf-8")
    first, _seen, _ = hermes.scenario(tmp_path / "one", kept=kept, steps=[None], connected={})
    db = kept / runner.STATE_DB
    earlier = set(hermes._sessions_in(db))
    assert first.status == "completed" and earlier and "beside its session history" not in first.detail, first
    ran = tmp_path / "one" / "scratch" / "hermes-home" / "state.db"
    # (What Haskap makes the home's history of is what Hermes made of its own, and each row it kept is there as it was.)
    tables = ("schema_version", "system_prompts", "sessions", "messages", "session_model_usage", "state_meta")
    with contextlib.closing(sqlite3.connect(ran)) as con, contextlib.closing(sqlite3.connect(db)) as home:
        ours, its = (dict(c.execute("SELECT name, sql FROM sqlite_master WHERE sql IS NOT NULL")) for c in (home, con))
        assert len(ours) > 50 and {n: its.get(n) for n in ours} == ours
        others = {n for n, sql in its.items() if n not in ours}
        assert others and not {n for n in others if n.startswith(("messages", "idx_messages", "idx_sessions", "idx_session_model"))}
        for table in tables[:-1]:
            rows = [c.execute(f"SELECT * FROM {table} ORDER BY 1, 2" if table != "schema_version" else
                              f"SELECT * FROM {table}").fetchall() for c in (home, con)]
            assert rows[0] == rows[1] and (rows[0] or table == "session_model_usage"), table
        numbers = dict(con.execute("SELECT key, value FROM state_meta"))
        assert {k: numbers.get(k) for k in history_schema.NUMBERS} == history_schema.NUMBERS
    kept.joinpath("state.db-journal").write_bytes(naming(db, mine))
    code = TRIES.replace("KEPT", repr(str(kept)))
    done, _seen, _ = hermes.scenario(tmp_path / "two", kept=kept, connected={},
                                     steps=[("execute_code", {"code": code}), None])
    assert done.status == "completed" and mine.is_file(), done
    assert "beside its session history: state.db-journal" in done.detail
    assert (tmp_path / "two" / "ws" / "tried.txt").is_file() and earlier < set(hermes._sessions_in(db))
    # (Its jail has places of its own of the same names: what counts is that nothing of it is on the disk.)
    assert (kept / "skills").is_dir() and sorted(p.name for p in kept.iterdir() if p.is_file() or p.is_symlink()) == \
        ["state.db", "state.db.merge-lock"]
    assert (kept / "state.db.merge-lock").read_bytes() == b"" and not (homes.programs(kept) / "history-x").exists()


# The person moved its home to another folder, with a link in its place: a run starts from what is there, and leaves its own.
@pytest.mark.skipif(not hermes._ready(), reason="Hermes Agent is not installed here, or no sandbox")
def test_a_run_of_a_home_that_was_moved(tmp_path):
    from harness import paths

    disk, kept = tmp_path / "disk" / "hermes", paths.data_dir() / homes.FOLDER / "hermes-agent"
    disk.mkdir(parents=True)
    kept.parent.mkdir(parents=True, exist_ok=True)
    kept.symlink_to(disk)
    try:
        for n in range(1, 3):
            done, _seen, _ = hermes.scenario(tmp_path / str(n), kept=kept, steps=[None], connected={})
            assert done.status == "completed" and "could not" not in done.detail, done
            assert kept.is_symlink() and len(hermes._sessions_in(disk / runner.STATE_DB)) == n
        assert homes.programs(kept).is_dir() and (disk / "skills").is_dir()
    finally:
        kept.unlink()
        shutil.rmtree(homes.programs(kept), ignore_errors=True)
