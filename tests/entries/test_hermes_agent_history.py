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
import hashlib
import os
import shutil
import sqlite3
import sys
import threading
from pathlib import Path

import pytest

from adapters.hermes_agent_adapter import history_schema, runner, sessions
from harness.entries import homes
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
    assert [p.name for p in homes.programs(kept.parent).iterdir()] == [sessions.LOCK]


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
    only = sessions._only_history

    def meanwhile(con):
        only(con)
        if not other.ident:
            kept.unlink()
            kept.symlink_to(mine)
            kept.with_name("state.db-journal").write_bytes(b"\0" * 512 + naming(run, mine))
            for name in ("state.db-wal", "state.db.merge-lock"):
                kept.with_name(name).unlink(missing_ok=True)
                kept.with_name(name).symlink_to(mine)
            other.start()

    monkeypatch.setattr(sessions, "_only_history", meanwhile)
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
    assert [p.name for p in homes.programs(kept.parent).iterdir()] == [sessions.LOCK]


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
            CREATE VIEW messages_fts_src AS SELECT ({ENDLESS}) AS content, 1 AS id;
            CREATE VIRTUAL TABLE session_model_usage USING fts5(session_id, content='messages_fts_src', content_rowid='id');
            CREATE VIRTUAL TABLE state_meta USING fts5(key, value, content='messages_fts_src', content_rowid='id');""")
    if first:
        kept.unlink()
    raised = ends(lambda: sessions.merge_back(run, None, kept))
    assert raised[0] and (not raised[1] or (first and "none of Hermes" in str(raised[1][0]))), raised
    later = tmp_path / "later.db"
    hermes._add_session(later, "later", ["one more"], ddl=True)
    assert ends(lambda: sessions.merge_back(later, None, kept)) == (True, [])
    assert ends(lambda: sessions.start_copy(kept, tmp_path / "copy.db", tmp_path / "base.db")) == (True, [])
    assert {"later"} <= set(hermes._sessions_in(tmp_path / "copy.db"))
    assert ends(lambda: sessions.forget(kept, "later")) == (True, [])


# A first history whose tables refuse what other runs write is not taken over.
def test_tables_that_are_none_of_its_own_are_not_taken_over(three):
    kept, run, _mine = three
    kept.unlink()
    with contextlib.closing(sqlite3.connect(run)) as con:
        con.executescript("ALTER TABLE messages RENAME TO was; "
                          "CREATE TABLE messages (id INTEGER PRIMARY KEY, session_id TEXT, CHECK/**/(session_id = 'new'))")
    with pytest.raises(ValueError, match="none of Hermes Agent's"):
        sessions.merge_back(run, None, kept)
    assert not kept.exists()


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
            con.executescript("DROP TABLE system_prompts; CREATE TABLE system_prompts (hash TEXT CHECK (hash = 'x'))")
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
    assert sessions.start_copy(kept, tmp_path / "copy.db", tmp_path / "base.db") == ""
    assert hermes._sessions_in(tmp_path / "copy.db") == {"old": "a question"}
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
        m.setattr(sessions, "_as_history_alone", full)
        with pytest.raises(sqlite3.OperationalError):
            sessions.start_copy(kept, tmp_path / "copy.db", tmp_path / "base.db")
    assert hermes._sessions_in(kept) == {"old": "a question"}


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
    # (Every trigger, index and view Hermes makes for its history is in the list of what is kept.)
    with contextlib.closing(sqlite3.connect(tmp_path / "one" / "scratch" / "hermes-home" / "state.db")) as con:
        made = con.execute("SELECT name, tbl_name, sql FROM sqlite_master WHERE sql IS NOT NULL").fetchall()
    unknown = {name: hashlib.sha256(sql.encode()).hexdigest()[:32] for name, table, sql in made
               if sessions._of_history(table) and table not in (name, "sqlite_sequence") and not history_schema.own(name, sql)}
    unknown |= {name: "" for name, _t, sql in made if name.startswith("messages_fts") and not history_schema.own(name, sql)}
    assert len(made) > 40 and not unknown, unknown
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
