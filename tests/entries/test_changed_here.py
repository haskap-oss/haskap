# tests/entries/test_changed_here.py
# Purpose: What changes in a run's project here while the run works on a copy of it on another machine, or in this computer's
#   Linux VM, by whatever did it: it is there when that copy comes back, and so is what the run did. Where both changed the
#   same, what is here stays and what came back is beside it, and the person is told.
# Used by: pytest

import contextlib
import os
import re
import shutil
import sqlite3
from contextlib import closing
from pathlib import Path
from types import SimpleNamespace

import pytest

from harness.entries import intercept, remote
from harness.runtime import file_lock
from tests.entries.test_links_turned import Place

HEAD = "SQLite format 3\0"


@pytest.fixture(params=["project", "vm", "incus"])
def place(tmp_path, monkeypatch, request):
    spool = tmp_path / "spool"
    spool.mkdir()
    monkeypatch.setattr(remote, "spool_dir", lambda: str(spool))
    yield Place(tmp_path, request.param)
    # (Nothing of a run stays in Haskap's folder but what the person is told of.)
    assert not [p.name for p in spool.iterdir() if not p.name.startswith(("hx-kept-", "hx-sent-"))]


def _put(top: Path, files: dict[str, str | None]) -> None:
    for name, text in files.items():
        p = top / name
        if text is None or os.path.lexists(p) and (text == "/") != p.is_dir():
            with contextlib.suppress(FileNotFoundError):
                shutil.rmtree(p) if p.is_dir() and not p.is_symlink() else p.unlink()
        elif p.is_symlink():
            p.unlink()
        if text == "/":
            p.mkdir(parents=True)
        elif text is not None and text.startswith("-> "):
            p.unlink(missing_ok=True)
            os.symlink(text[3:], p)
        elif text is not None:
            p.parent.mkdir(parents=True, exist_ok=True)
            p.write_text(text)


# Returns: The files here but those each test has, and those kept beside them.
def _now(place: Place) -> tuple[dict[str, str], dict[str, str]]:
    def files(top: Path) -> dict[str, str]:
        out = {}
        for p in top.rglob("*"):
            rel = p.relative_to(top).as_posix()
            if p.is_symlink():
                out[rel] = f"-> {os.readlink(p)}"
            elif p.is_file():
                out[rel] = p.read_text(errors="replace")
        return out

    here = files(place.here)
    assert here.pop("data").startswith("-> ")
    kept = {k: v for d in (place.tmp / "spool").glob("hx-kept-*") for k, v in files(d).items()}
    return here, kept


# What a run does, what happens here meanwhile, what is here then (beside "d/f" and the two others), and what is kept beside.
CASES = {
    "each its own": ({"work": "theirs"}, {"reports/r": "here", "a": "here too"}, {"work": "theirs", "reports/r": "here", "a": "here too"},
                     {}),
    "in one new folder": ({"reports/x": "theirs"}, {"reports/r": "here"}, {"reports/x": "theirs", "reports/r": "here"}, {}),
    "gone here": ({"work": "theirs"}, {"a": None, "b": None}, {"a": None, "b": None, "work": "theirs"}, {}),
    "gone here, what is called like its log not": ({"work": "theirs"}, {"l.db": None, "t": None},
                                                   {"l.db": None, "l.db-wal": "l", "t": None, "t-journal": "t", "work": "theirs"}, {}),
    "what is called like a log gone here": ({"work": "theirs"}, {"l.db-wal": None, "t-journal": None},
                                            {"l.db-wal": None, "t-journal": None, "work": "theirs"}, {}),
    "gone there, what is called like its log not": ({"l.db": None, "t": None}, {"a": "here"}, {"l.db": None, "t": None, "a": "here"}, {}),
    "what is called like a log gone there": ({"l.db-wal": None, "t-journal": None}, {"a": "here"},
                                             {"l.db-wal": None, "t-journal": None, "a": "here"}, {}),
    "gone here, changed there": ({"a": "theirs"}, {"a": None}, {"a": "theirs"}, {}),
    "changed here, gone there": ({"a": None, "b": None}, {"a": "here"}, {"a": "here", "b": None}, {}),
    "its folder gone there": ({"d": None}, {"d/new": "here"}, {"d/f": None, "d/new": "here"}, {}),
    "its folder gone here": ({"d/new": "theirs"}, {"d": None}, {"d/f": None, "d/new": "theirs"}, {}),
    "the same on both": ({"a": "one"}, {"a": "one"}, {"a": "one"}, {}),
    "both": ({"a": "theirs", "n": "theirs"}, {"a": "here", "n": "here"}, {"a": "here", "n": "here"}, {"a": "theirs", "n": "theirs"}),
    "a folder there": ({"a": None, "a/x": "theirs"}, {"a": "here"}, {"a": "here"}, {"a/x": "theirs"}),
    "a folder here": ({"a": "theirs"}, {"a": None, "a/x": "here"}, {"a": None, "a/x": "here"}, {"a": "theirs"}),
    "a file for a folder there": ({"d": None, "e": "x"}, {}, {"d/f": None, "e": "x"}, {}),
    "a file for a folder with something new here": ({"d": "theirs"}, {"d/new": "here"}, {"d/new": "here"}, {"d": "theirs"}),
    "a file for a folder here": ({"work": "theirs"}, {"d": "here"}, {"d/f": None, "d": "here", "work": "theirs"}, {}),
    "a link here": ({"work": "theirs"}, {"l": "-> a", "a": "-> b"}, {"l": "-> a", "a": "-> b", "work": "theirs"}, {}),
    "a link there": ({"a": "-> b"}, {"a": "here"}, {"a": "here"}, {}),
    "a database here": ({"work": "theirs"}, {"k.db": HEAD + "here", "k.db-wal": "here"},
                        {"k.db": HEAD + "here", "k.db-wal": "here", "work": "theirs"}, {}),
    "a database on both": ({"k.db": HEAD + "theirs", "k.db-wal": "theirs"}, {"k.db-wal": "here"}, {"k.db-wal": "here"},
                           {"k.db": HEAD + "theirs", "k.db-wal": "theirs", "k.db-shm": "k"}),
    "a database there": ({"k.db": HEAD + "theirs", "k.db-wal": "theirs", "l.db": None, "l.db-wal": None}, {"a": "here"},
                         {"k.db": HEAD + "theirs", "k.db-wal": "theirs", "l.db": None, "l.db-wal": None, "a": "here"}, {}),
    "a log there alone": ({"k.db-wal": "theirs"}, {"k.db": HEAD + "here"}, {"k.db": HEAD + "here"},
                          {"k.db": HEAD, "k.db-wal": "theirs", "k.db-shm": "k"}),
}


@pytest.mark.parametrize("case", CASES)
def test_what_changed_here_while_a_run_was_away_is_there(place, case):
    theirs, mine, then, beside = CASES[case]
    _put(place.here, {"a": "a", "b": "b", "k.db": HEAD, "l.db": HEAD, "l.db-wal": "l", "k.db-shm": "k", "t": "t", "t-journal": "t"})
    was = _now(place)[0]
    said = place.run(lambda there: _put(there, theirs), lambda here: _put(here, mine))
    want = {**was, **then}
    assert _now(place) == ({k: v for k, v in want.items() if v is not None}, beside), said
    said = re.sub(r"What these links of the project lead to was not sent.*?: data\.", "", said).strip()
    left_out = case == "a link there"
    assert ("Something here changed these of" in said and "They stay as" not in said) == bool(beside) and ("they are links and something here" in said) == left_out
    for which, one in (("gone here, changed there", "They are here again, as the run left them"),
                       ("changed here, gone there", "They stay as they are here")):
        assert (one in said) == (case == which), said
    assert bool(said) == bool(beside or left_out or case in ("gone here, changed there", "changed here, gone there")), said
    # (And the next run has both.)
    place.run(lambda there: _put(there, {"a": "last", "d": "last"}))
    assert {"a": "last", "d": "last"}.items() <= _now(place)[0].items()


# A real database that a program here writes in, while the run only reads it.
def test_a_database_written_here_meanwhile_keeps_its_rows(place):
    with closing(sqlite3.connect(place.here / "k.db")) as db:
        db.execute("pragma journal_mode=wal")
        db.execute("create table t (x)")
        db.commit()
    with contextlib.ExitStack() as held:

        def meanwhile(here):
            db = held.enter_context(closing(sqlite3.connect(here / "k.db")))
            db.execute("insert into t values (7)")
            db.commit()
        place.run(lambda there: (there / "work").write_text("theirs"), meanwhile)
        with closing(sqlite3.connect(place.here / "k.db")) as db:
            assert db.execute("select x from t").fetchall() == [(7,)]
    assert (place.here / "work").read_text() == "theirs"


# An account's key is not in what was sent: the file it is in did not change for that, and has it after the run.
def test_a_file_with_a_key_is_no_change(tmp_path):
    here, got, key = tmp_path / "here", tmp_path / "got", b"a-very-secret-key"
    keys = intercept.KeyPlan(withheld={key.decode(): "PLACEHOLDER-OF-KEY"})
    here.mkdir()
    for name in ("conf", "other"):
        (here / name).write_bytes(b"key=" + key)
    noted = remote.note(here, tmp_path / "noted")
    with remote._without_keys(here, keys) as sent:
        noted = remote.sent_as(noted, here, sent)
        shutil.copytree(sent, got)
    assert noted.digest == remote.tree_digest(got) and key not in noted.was.read_bytes()
    (here / "other").write_bytes(b"changed, key=" + key)
    (got / "conf").write_bytes(b"new, key=PLACEHOLDER-OF-KEY")
    mine = remote.meanwhile(noted, here, got)
    assert mine[0] == ["other"] and not (got / "other").exists()
    remote._unscrub(got, here, keys)
    assert remote.mirror(got, here, mine=mine) == []
    assert (here / "other").read_bytes() == b"changed, key=" + key and (here / "conf").read_bytes() == b"new, key=" + key


# One that is gone here has its key nowhere any more: what the run made of it comes back, and that is said.
@pytest.mark.parametrize("project", [True, False])
def test_a_file_with_a_key_that_is_gone_here(tmp_path, monkeypatch, project):
    here, got, spool = tmp_path / "here", tmp_path / "got", tmp_path / "spool"
    spool.mkdir()
    monkeypatch.setattr(remote, "spool_dir", lambda: str(spool))
    keys = intercept.KeyPlan(withheld={"a-very-secret-key": "PLACEHOLDER-OF-KEY"})
    _put(here, {"conf": "key=a-very-secret-key", "other": "other"})
    noted = remote.note(here, tmp_path / "noted")
    with remote._without_keys(here, keys, project) as sent:
        noted = remote.sent_as(noted, here, sent)
        shutil.copytree(sent, got)
    _put(got, {"conf": "new, key=PLACEHOLDER-OF-KEY", "other": "new"})
    _put(here, {"conf": None, "other": None})
    mine = remote.meanwhile(noted, here, got)
    remote._unscrub(got, here, keys, project)
    again, keyless = remote.mirror(got, here, mine=mine)
    assert (here / "conf").read_text() == "new, key=PLACEHOLDER-OF-KEY" and (here / "other").read_text() == "new"
    assert again.endswith("as the run left them: other.") and "Put the key in again" in keyless and keyless.endswith(": conf.")


# What is written here while the copy without the keys is made, or is on its way, before the run has begun: it stays too.
@pytest.mark.parametrize("how", ["project", "vm"])
def test_what_is_written_while_it_is_sent_is_there(tmp_path, monkeypatch, how):
    key, top, without = b"a-very-secret-key", tmp_path / "run", remote._without_keys
    (spool := tmp_path / "spool").mkdir()
    top.mkdir()
    monkeypatch.setattr(remote, "spool_dir", lambda: str(spool))
    keys = intercept.KeyPlan(withheld={key.decode(): "PLACEHOLDER-OF-KEY"})
    place = Place(tmp_path, how)
    (place.here / "conf").write_bytes(b"key=" + key)
    _put(place.here, {"before": "old", "after": "old", "gone": "old", "both": "old", "work": "old"})

    @contextlib.contextmanager
    def slow(src, keys, *of):
        _put(place.here, {"before": "here"})
        with without(src, keys, *of) as sent:
            _put(place.here, {"after": "here", "gone": None, "both": "here", "new": "here"})
            yield sent
    monkeypatch.setattr(remote, "_without_keys", slow)
    if how == "vm":
        place.vm.keys = keys
        place.vm.push([place.here])
        there = Path(place.vm.there(place.here))
    else:
        m = remote.Machine(remote.LocalTransport(), root=str(tmp_path / "root"))
        launch = SimpleNamespace(keys=keys, entry_name="Echo", daemon=None, engine=None, stack=None, risk=None, tunnels=(),
                                 shared=(), writable=(place.here,),
                                 spec=SimpleNamespace(chdir="/", mounts=(("--bind", str(place.here), "/w"),)))
        plan = remote._map_mounts(m, launch, str(top))
        there = Path(plan.back[0][0])
    assert key not in (there / "conf").read_bytes() and (there / "before").read_text() == "here"
    _put(there, {"work": "theirs", "both": "theirs"})
    if how == "vm":
        assert place.vm.finish() == ""
        said = " ".join(place.vm.told)
    else:
        left = m.fetch([str(there)], top)
        said = "\n".join(remote._put_back(top / "0", place.here, None, (), left.get(0, []), launch, plan.noted[0]))
        plan.old.cleanup()
    here, kept = _now(place)
    assert here == {"d/f": "f", "conf": f"key={key.decode()}", "before": "here", "after": "here", "both": "here", "new": "here",
                    "work": "theirs"}
    assert kept == {"both": "theirs"} and "both" in said


# A place the run could not change is none of this, and nothing is read again where nothing changed here.
def test_what_the_run_could_not_change_and_what_nobody_did(tmp_path, monkeypatch):
    here, got = tmp_path / "here", tmp_path / "got"
    (here / "conf").mkdir(parents=True)
    (here / "a").write_text("a")
    noted = remote.note(here, tmp_path / "noted")
    shutil.copytree(here, got)
    with monkeypatch.context() as m:
        m.setattr(remote, "_PLACES", SimpleNamespace(look=remote._PLACES.look))
        assert remote.meanwhile(noted, here, got)[0] == ()
    (here / "conf" / "x").write_text("here")
    assert remote.meanwhile(noted, here, got, ("conf",))[0] == [] and remote.meanwhile(noted, here, got)[0] == ["conf/x"]


# What is written here at the last moment, when what changed was looked for already: the same holds for it.
def test_what_is_written_while_the_copy_is_put_back_is_there(place, monkeypatch):
    (place.here / "old" / "in").mkdir(parents=True)
    _put(place.here, {"a": "a", "b": "b", "c": "c", "old/f": "f", "old/in/f": "f", "k.db": HEAD})
    mirror, wrote = remote.mirror, []

    def late(got, here, *more, **kw):
        if here == place.here and not wrote:
            wrote.append(_put(here, {"a": "here", "b": "here", "new/r": "here", "old/in/r": "here", "k.db-wal": "here"}))
        return mirror(got, here, *more, **kw)
    monkeypatch.setattr(remote, "mirror", late)
    said = place.run(lambda there: _put(there, {"a": "theirs", "b": None, "c": "theirs", "old": None, "k.db": HEAD + "theirs"}))
    here, kept = _now(place)
    assert wrote and here == {"d/f": "f", "a": "here", "b": "here", "c": "theirs", "new/r": "here", "old/in/r": "here", "k.db": HEAD,
                              "k.db-wal": "here"}
    assert kept == {"a": "theirs", "k.db": HEAD + "theirs"} and "Something here changed these of" in said


# Written here in the very moment between the two: what was here has gone, and what came back is not there yet.
def test_what_is_written_in_the_place_of_what_just_went(place, monkeypatch):
    _put(place.here, {"x/f": "f", "z": "z"})
    gone, wrote = file_lock.rmtree_at, []

    def rmtree_at(name, fd):
        gone(name, fd)
        if os.fspath(name) == "x" and not wrote and (place.here.samefile(f"/proc/self/fd/{fd}")):
            wrote.append(_put(place.here, {"x": "here"}))
    monkeypatch.setattr(file_lock, "rmtree_at", rmtree_at)
    said = place.run(lambda there: _put(there, {"x": None, "a": "theirs", "z": "theirs"}) or _put(there, {"x": "theirs"}))
    here, kept = _now(place)
    assert wrote and {k: here.get(k) for k in "axz"} == {"a": "theirs", "x": "here", "z": "theirs"}
    assert kept == {"x": "theirs"} and "Something here changed these of" in said
