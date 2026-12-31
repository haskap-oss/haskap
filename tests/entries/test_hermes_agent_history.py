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
import os
import shutil
import sqlite3
import sys
import threading
from pathlib import Path

import pytest

from adapters.hermes_agent_adapter import runner, sessions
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
    ends = threading.Thread(target=sessions.merge_back, args=(run, None, kept, said), daemon=True)
    ends.start()
    ends.join(20)
    assert not ends.is_alive() and "new" in hermes._sessions_in(kept) and beside(kept) == ["state.db"]
    assert len(said) == (0 if name.endswith("lock") else 1)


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
