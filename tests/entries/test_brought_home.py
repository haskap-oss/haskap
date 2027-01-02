# tests/entries/test_brought_home.py
# Purpose: Tests of what an entry keeps between its runs when one of them is on another machine: what other runs keep here
#   meanwhile stays, and what the run there kept is here afterwards.
# Covers: harness.entries.brought_home (send, changed, put_back), harness.entries.remote (Launch.shared), the jobs of
#   harness.runtime.run_database_change for it, harness.entries.broker._kept_databases.

import errno
import json
import mmap
import os
import re
import shutil
import sqlite3
import subprocess
import sys
import tarfile
import threading
from contextlib import closing, contextmanager, nullcontext, suppress
from pathlib import Path
from types import SimpleNamespace

import pytest
import yaml

from harness.entries import (
    broker,
    brought_home,
    homes,
    intercept,
    pack_kept,
    remote,
    remote_agent,
)
from harness.entries import run as entry_run
from harness.entries.contract import KeptDatabase
from harness.platform import native
from harness.runtime import anchored, plain_copy
from tests.entries import test_remote_entry as entry
from tests.entries.test_run_entry import ECHO, RUNNER, _bwrap_works

PLACES = native.part("places")
KEEPER = ECHO + r'''
home = os.environ["KEPT"]
def put(rel, text):
    os.makedirs(os.path.dirname(os.path.join(home, rel)), exist_ok=True)
    open(os.path.join(home, rel), "w").write(text)
put("sessions/there.jsonl", "a session there\n")
open(os.path.join(home, "sessions/both.jsonl"), "a").write("gone on there\n")
put("settings.txt", "set there")
os.remove(os.path.join(home, "sessions/forgotten.jsonl"))
os.remove(os.path.join(home, "sessions/forgotten-but-used.jsonl"))
'''


# A home here, sent with ``send`` to the folder ``there``, where a test changes it as a run would, and put ``back``.
class Trip:

    def __init__(self, home: Path, tmp: Path, databases=(), place: Path | None = None, without_keys=nullcontext, **more) -> None:
        self.home, self.there, self.old, self.tmp = home, tmp / "there", tmp / "old", tmp
        self.old.mkdir()

        def go(fh, digest):
            with tarfile.open(fileobj=fh, mode="r:") as tar:
                tar.extractall(tmp / "sent", filter="tar")
            assert remote.tree_digest(tmp / "sent" / "t") == digest
            (tmp / "sent" / "t").rename(self.there)

        self.sent = brought_home.send(home, place or home, databases, remote._pack, go, without_keys, home, self.old, None,
                                      **more)

    def back(self, covered=()) -> str:
        got = self.tmp / "got"
        plain_copy.copy_tree(self.there, got) if self.there.is_dir() else shutil.copy2(self.there, got)
        # (As what comes back from a machine is judged.)
        left = remote._PLACES.led_out(got, list(covered), False)[1] if got.is_dir() else []
        for rel, _ in left:
            (got / rel).unlink()
        made, gone = brought_home.changed(got, self.sent, covered, left)
        return " ".join(brought_home.put_back(got, self.sent, made, gone, "echo-agent", left))


@pytest.fixture
def home(tmp_path):
    at = tmp_path / "home"
    at.mkdir()
    return at


@pytest.fixture
def trip(home, tmp_path):
    n = []

    def made(**how):
        n.append(0)
        (tmp_path / f"trip{len(n)}").mkdir()
        return Trip(home, tmp_path / f"trip{len(n)}", **how)
    return made


# The files of ``at`` with what is in them, but the lock that is held when things are put back.
def _files(at: Path) -> dict[str, str]:
    return {p.relative_to(at).as_posix(): p.read_text() for p in at.rglob("*") if p.is_file() and p.name != "projects.lock"}


# What other runs keep here while the run is there.
def _meanwhile(home: Path) -> None:
    (home / "sessions/here.jsonl").write_text("a session here\n")
    for n in ("old", "both", "forgotten-but-used"):
        with open(home / f"sessions/{n}.jsonl", "a") as out:
            out.write("gone on here\n")
    (home / "sessions/ended.jsonl").unlink()


# ---- A whole run

def test_a_run_on_a_machine_leaves_what_others_kept_here_meanwhile(tmp_path, monkeypatch):
    monkeypatch.setattr(entry, "RUNNER", RUNNER
                        .replace('"HOME": str(ctx.scratch)', '"HOME": str(ctx.scratch), "KEPT": str(HOME())')
                        .replace("ctx.scratch))", "ctx.scratch, HOME()))")
                        .replace("class _Runner", "def HOME():\n    from harness.entries import homes\n"
                                 "    return homes.home('echo-agent')\n\nclass _Runner", 1))
    monkeypatch.setattr("harness.machines.placement.any_ready", lambda: "")
    home = homes.home("echo-agent")
    (home / "sessions").mkdir()
    for n in ("old", "both", "forgotten", "forgotten-but-used", "ended"):
        (home / "sessions" / f"{n}.jsonl").write_text("as it was\n")
    (home / "settings.txt").write_text("as it was")
    fetch = remote.Machine.fetch

    def fetched(*a, **k):
        _meanwhile(home)
        (home / "settings.txt").write_text("set here")
        return fetch(*a, **k)
    monkeypatch.setattr(remote.Machine, "fetch", fetched)
    w, close = entry._world(tmp_path, monkeypatch, script=KEEPER, sandbox={"home": True})
    try:
        outcome = entry._run(w)
    finally:
        close()
    assert outcome.status == "completed"
    assert _files(home / "sessions") == {
        "there.jsonl": "a session there\n", "here.jsonl": "a session here\n", "old.jsonl": "as it was\ngone on here\n",
        "both.jsonl": "as it was\ngone on here\ngone on there\n",
        "forgotten-but-used.jsonl": "as it was\ngone on here\n"}
    assert (home / "settings.txt").read_text() == "set here"
    [beside] = home.glob("from-machines/*/settings.txt")
    assert beside.read_text() == "set there"
    assert any("another run changed settings.txt" in p for p in outcome.problems), outcome


# What a skill pack's scripts keep for the project is there on a machine too, and what they did there is here for its next
# run, whatever another run kept here meanwhile; its adapter looks at it before the run and once it ended.
def test_what_a_packs_scripts_keep_is_kept_from_a_run_on_a_machine(tmp_path, monkeypatch):
    script = ("import os, pathlib\nkept = pathlib.Path(os.environ['HOME'], '.cache/kp')\n"
              "pathlib.Path(os.environ['OUT'], 'report.md').write_text('had ' + (kept / 'list.jsonl').read_text())\n"
              "with open(kept / 'list.jsonl', 'a') as f:\n    f.write('there\\n')\n(kept / 'new').write_text('made there')\n")
    monkeypatch.setattr(entry, "KEY_CHECK", script)
    monkeypatch.setattr("harness.machines.placement.any_ready", lambda: "")
    looked = []

    def look(when, mine, run_dir):
        looked.append((when, sorted(p.name for p in (mine / ".cache/kp").glob("*")), run_dir))
        return [f"Its adapter looked {when}."]

    monkeypatch.setattr(pack_kept, "_all_rules", lambda _root: (SimpleNamespace(
        BY_PROJECT=(".cache/kp",), first=lambda _home, _making: None,
        before=lambda mine, run_dir, *_a: look("before", mine, run_dir),
        after=lambda mine, run_dir, *_a: look("after", mine, run_dir)),))
    w, close = entry._world(tmp_path, monkeypatch)
    entry._add_key_pack(w)
    at = w["co"] / "adapters/key_pack_adapter/manifest.yaml"
    m = yaml.safe_load(at.read_text())
    del m["pack"]["accounts_env"], m["accounts"]
    m["pack"]["keeps"], m["sandbox"] = [".cache/kp"], {"home": True}
    at.write_text(yaml.safe_dump(m))
    mine = homes.home("key-pack") / "by-project/app-1/.cache/kp"
    shutil.rmtree(homes.home("key-pack"), ignore_errors=True)       # (another test's)
    mine.mkdir(parents=True)
    (mine / "list.jsonl").write_text("here\n")
    fetch = remote.Machine.fetch

    def fetched(*a, **k):
        with open(mine / "list.jsonl", "a") as out:
            out.write("meanwhile\n")
        return fetch(*a, **k)
    monkeypatch.setattr(remote.Machine, "fetch", fetched)
    try:
        outcome = entry_run.run_entry(
            "key-pack", "use", proxy_state=w["state"], proxy_port=w["port"], provider="openai", workspace=w["run"] / "ws",
            outputs_dir=w["run"] / "out", scratch=w["run"] / "scratch", inputs={"task": w["task"]}, connection="api_key",
            model="gpt-x", checker=entry._Checker(), broker_path=str(w["ptmp"] / broker.SOCKET_NAME), tmp=w["ptmp"],
            base=w["co"], machine="m1", project="app-1")
    finally:
        close()
    assert outcome.status == "completed", outcome
    assert (w["run"] / "out/report.md").read_text() == "had here\n"
    assert _files(mine) == {"list.jsonl": "here\nmeanwhile\nthere\n", "new": "made there"}
    assert [(when, names) for when, names, _d in looked] == [("before", ["list.jsonl"]), ("after", ["list.jsonl", "new"])]
    assert "Its adapter looked before." in outcome.detail and "Its adapter looked after." in outcome.detail


# A key or a sign-in the pack's own files hold stays here, whatever its adapter names so: the run there has none of it, is
# said to go without, and what it makes of it there is not put here; its other files go and come back. A folder that is not
# sent at all does not come back either. Where only part of a file goes, that is what the run there has, and all of it stays here.
def test_a_sign_in_a_pack_keeps_is_not_sent_to_a_machine(tmp_path, monkeypatch):
    script = ("import json, os, pathlib\nhome = pathlib.Path(os.environ['HOME'])\nseen = {}\n"
              "for top in ('.cache/kp', 'models'):\n    for p in sorted((home / top).rglob('*')):\n"
              "        seen[str(p.relative_to(home))] = p.read_text() if p.is_file() else ''\n"
              "pathlib.Path(os.environ['OUT'], 'report.md').write_text(json.dumps(seen))\n"
              "(home / '.cache/kp/token.json').write_text('made there')\n(home / '.cache/kp/more').mkdir(exist_ok=True)\n"
              "(home / '.cache/kp/more/b.json').write_text('made there')\n(home / '.cache/kp/new.json').write_text('made there')\n"
              "(home / '.cache/kp/both').write_text('there')\n(home / 'models/x').write_text('large')\n")
    monkeypatch.setattr(entry, "KEY_CHECK", script)
    monkeypatch.setattr("harness.machines.placement.any_ready", lambda: "")
    keep = (".cache/kp", "models")

    def stays(rel: str, at: Path, _mine: Path) -> bool | pack_kept.Part:
        assert os.path.lexists(at), at
        if rel == ".cache/kp/part":
            return pack_kept.Part(lambda _at, to: to.write_text("7"), lambda *_: False)
        return rel in ("models", ".cache/kp/token.json", ".cache/kp/more") or rel.startswith((".cache/kp/more/", "models/"))

    monkeypatch.setattr(pack_kept, "_all_rules", lambda _root: (SimpleNamespace(
        BY_PROJECT=keep, first=lambda _home, _making: None, before=lambda *_a: [], after=lambda *_a: [], stays=stays,
        left_here=lambda mine, name: [pack_kept.keys_stay(name, ["Acme"])] if (mine / ".cache/kp/token.json").is_file() else []),))
    w, close = entry._world(tmp_path, monkeypatch)
    entry._add_key_pack(w)
    at = w["co"] / "adapters/key_pack_adapter/manifest.yaml"
    m = yaml.safe_load(at.read_text())
    del m["pack"]["accounts_env"], m["accounts"]
    m["pack"]["keeps"], m["sandbox"] = list(keep), {"home": True}
    at.write_text(yaml.safe_dump(m))
    shutil.rmtree(homes.home("key-pack"), ignore_errors=True)       # (another test's)
    mine = homes.home("key-pack") / "by-project/app-1"
    had = {".cache/kp/token.json": "kept-secret-5f1c", ".cache/kp/more/a.json": "kept-secret-5f1c", ".cache/kp/list": "here", ".cache/kp/both": "here",
           ".cache/kp/part": "7, kept-secret-5f1c", "models/m": "kept-secret-5f1c model"}
    for rel, text in had.items():
        (mine / rel).parent.mkdir(parents=True, exist_ok=True)
        (mine / rel).write_text(text)
    # (Another name of the sign-in's file.)
    os.link(mine / ".cache/kp/token.json", mine / ".cache/kp/a")
    had[".cache/kp/a"] = "kept-secret-5f1c"
    sent, fetch, send = [], remote.Machine.fetch, remote.Machine._send

    def fetched(*a, **k):
        (mine / ".cache/kp/both").write_text("meanwhile")
        return fetch(*a, **k)

    def went(self, fh, *a, **k):
        sent.append(fh.read())
        fh.seek(0)
        return send(self, fh, *a, **k)

    monkeypatch.setattr(remote.Machine, "fetch", fetched)
    monkeypatch.setattr(remote.Machine, "_send", went)
    try:
        outcome = entry_run.run_entry(
            "key-pack", "use", proxy_state=w["state"], proxy_port=w["port"], provider="openai", workspace=w["run"] / "ws",
            outputs_dir=w["run"] / "out", scratch=w["run"] / "scratch", inputs={"task": w["task"]}, connection="api_key",
            model="gpt-x", checker=entry._Checker(), broker_path=str(w["ptmp"] / broker.SOCKET_NAME), tmp=w["ptmp"],
            base=w["co"], machine="m1", project="app-1")
    finally:
        close()
    assert outcome.status == "completed", outcome
    assert json.loads((w["run"] / "out/report.md").read_text()) == {
        ".cache/kp/list": "here", ".cache/kp/both": "here", ".cache/kp/part": "7"}
    assert sent and not any(b"kept-secret-5f1c" in s for s in sent)
    assert _files(mine) == {**had, ".cache/kp/new.json": "made there", ".cache/kp/both": "meanwhile"}
    assert "goes without what Key pack's own files hold on this computer: Acme." in outcome.detail
    # (What it says of them names the pack, not the agent that hosted it.)
    assert any("of what Key pack keeps too" in p for p in outcome.problems), outcome


# A machine that goes away before all of it came back.
def test_what_is_kept_here_stays_whole_when_the_machine_goes_away(tmp_path, monkeypatch):
    home = homes.home("gone-agent")
    (home / "a.jsonl").write_text("here\n")
    launch = SimpleNamespace(keys=None, entry_name="gone-agent", guard=None, shared=[home], sessions=[])
    plan = remote._Plan(mounts=[], back=[("/there", home)], forwards=[])

    class Gone:
        def fetch(self, *_a):
            raise remote.RemoteRefused("the connection was lost")
    assert "lost" in remote._bring_back(Gone(), plan, launch, "/run", None)
    assert _files(home) == {"a.jsonl": "here\n"}


# ---- A file of which only a part was sent

# Whatever became of the part there, the whole one here is never replaced by it, nor taken away: the pack joins them, or what
# came back is kept beside.
@pytest.mark.parametrize("name", ["a.txt", "a.json"])
def test_the_whole_file_here_outlives_its_part(home, trip, name):
    def sent(joined):
        (home / name).write_text("[1, 2]")
        return trip(stays=lambda rel, _at: rel == name and pack_kept.Part(lambda _at, to: to.write_text("[1]"), joined))

    t = sent(lambda *_: False)
    assert (t.there / name).read_text() == "[1]" and t.back() == ""
    (t := sent(None)).there.joinpath(name).unlink()
    assert t.back() == "" and (home / name).read_text() == "[1, 2]"
    for joined in (None, lambda *_: False):
        (t := sent(joined)).there.joinpath(name).write_text("[1, 3]")
        assert name in t.back() and (home / name).read_text() == "[1, 2]"
        assert [p.read_text() for p in (home / brought_home.FROM).rglob(name)] == ["[1, 3]"]
        shutil.rmtree(home / brought_home.FROM)
    got = []
    (t := sent(lambda *how: got.append(how) is None)).there.joinpath(name).write_text("[1, 3]")
    assert t.back() == "" and got == [(home / name, b"[1]", b"[1, 3]")] and (home / name).read_text() == "[1, 2]"
    # An account key is taken out of a part as of any file.
    asked = []
    without = contextmanager(lambda at: (asked.append((at / name).read_text()), (yield at)))
    trip(stays=lambda rel, _at: rel == name and pack_kept.Part(lambda _at, to: to.write_text("[1]")), without_keys=without)
    assert asked == ["[1]"]


# Puts at ``at`` what a run can leave there: a link to the file or folder ``far``, or to nothing, a pipe, or a folder.
def planted(at: Path, what: str, far: Path) -> None:
    at.parent.mkdir(parents=True, exist_ok=True)
    at.unlink(missing_ok=True)
    if what == "a pipe":
        os.mkfifo(at)
    elif what == "a folder":
        at.mkdir()
        (at / "in it").write_text("x")
    else:
        at.symlink_to({"a link": far, "a link to a folder": far.parent, "a link to nothing": far.parent / "nothing"}[what])


PLANTED = ("a link", "a link to a folder", "a link to nothing", "a pipe", "a folder")


# What a run leaves at the name of a file that goes in part is never written through by Haskap, which could reach what the
# run cannot: on the way there, also when it is put there at the last moment, and on the way back.
@pytest.mark.skipif(sys.platform == "win32", reason="a run there makes none")
@pytest.mark.parametrize("what", PLANTED)
def test_a_part_is_never_written_through_what_a_run_left_there(home, trip, tmp_path, monkeypatch, what):
    far = tmp_path / "far/file"
    far.parent.mkdir()
    far.write_text("the person's")
    wrote = []
    stays = lambda rel, _at: rel == "d/a" and pack_kept.Part(
        lambda _at, to: to.write_text("[1]"), lambda at, _was, there: wrote.append(at) or not anchored.put_bytes(home, "d/a", there))
    planted(home / "d/a", what, far)
    t = trip(stays=stays)
    # (A pipe is no thing that is sent.)
    stayed = {"d/a"} - ({"d/a"} if what == "a pipe" else set())
    assert stayed <= t.sent.stayed and not t.sent.parts and not (t.there / "d/a").is_file()
    shutil.rmtree(home / "d")
    (home / "d").mkdir()
    (home / "d/a").write_text("[1, 2]")
    copy, late = plain_copy.copy_tree, [1]

    def copied(src, *a, **k):
        if late and late.pop():
            planted(home / "d/a", what, far)
        return copy(src, *a, **k)
    monkeypatch.setattr(plain_copy, "copy_tree", copied)
    t = trip(stays=stays)
    assert not late and stayed <= t.sent.stayed and not t.sent.parts
    shutil.rmtree(home / "d")
    (home / "d").mkdir()
    (home / "d/a").write_text("[1, 2]")
    t = trip(stays=stays)
    (t.there / "d/a").write_text("[1, 3]")
    planted(home / "d/a", what, far)
    assert "d/a" in t.back() and wrote == []
    # A link for the folder on the way.
    shutil.rmtree(home / "d")
    (home / "d").mkdir()
    (home / "d/a").write_text("[1, 2]")
    t = trip(stays=stays)
    (t.there / "d/a").write_text("[1, 3]")
    shutil.rmtree(home / "d")
    (far.parent / "a").write_text("the person's")
    (home / "d").symlink_to(far.parent)
    t.back()
    assert wrote == [] and sorted((p.name, p.read_text()) for p in far.parent.iterdir()) == [("a", "the person's"), ("file", "the person's")]


# ---- Files

def test_only_what_the_run_there_changed_is_put_in_the_home(home, trip):
    (home / "d/e").mkdir(parents=True)
    for n in ("same", "changed", "d/e/gone", "program"):
        (home / n).write_text(n)
    was = (home / "same").stat()
    t = trip()
    (t.there / "changed").write_text("there")
    (t.there / "new/deep").mkdir(parents=True)
    (t.there / "new/deep/er").write_text("new")
    os.utime(t.there / "new/deep/er", (1_700_000_000, 1_700_000_000))
    os.symlink("deep/er", t.there / "new/link")
    (t.there / "program").chmod(0o755)
    shutil.rmtree(t.there / "d")
    assert t.back() == ""
    assert _files(home) == {"same": "same", "changed": "there", "new/deep/er": "new", "new/link": "new", "program": "program"}
    assert (home / "program").stat().st_mode & 0o111 and not (home / "d").exists()
    assert os.readlink(home / "new/link") == "deep/er" and (home / "new/deep/er").stat().st_mtime == 1_700_000_000
    now = (home / "same").stat()
    assert (now.st_ino, now.st_mtime_ns) == (was.st_ino, was.st_mtime_ns)


def test_a_folder_the_run_there_took_away_stays_with_what_came_in_it_here(home, trip):
    (home / "d").mkdir()
    (home / "d/old").write_text("old")
    t = trip()
    shutil.rmtree(t.there / "d")
    (home / "d/new").write_text("new")
    assert t.back() == ""
    assert _files(home) == {"d/new": "new"}


def test_a_file_in_a_folders_place_and_a_folder_in_a_files(home, trip):
    (home / "d").mkdir()
    (home / "d/x").write_text("x")
    (home / "f").write_text("f")
    t = trip()
    shutil.rmtree(t.there / "d")
    (t.there / "d").write_text("a file now")
    (t.there / "f").unlink()
    (t.there / "f").mkdir()
    (t.there / "f/y").write_text("y")
    assert t.back() == ""
    assert _files(home) == {"d": "a file now", "f/y": "y"}


# A file beside a folder is no database's log, whatever it is called: it neither goes with the folder nor is it left out with it.
def test_a_file_beside_a_folder_is_no_log_of_it(home, trip):
    (home / "d").mkdir()
    (home / "d-wal").write_text("mine")
    t = trip()
    (t.there / "d").rmdir()
    (t.there / "n").mkdir()
    (t.there / "n-journal").write_text("new")
    assert t.back() == "" and not (home / "d").exists()
    assert _files(home) == {"d-wal": "mine", "n-journal": "new"}


# What a run leaves of a log whose database it took away is not lost without a word.
def test_a_log_that_is_left_of_a_database_is_there(home, trip):
    (home / "d.db").write_text("mine")
    t = trip()
    (t.there / "d.db").unlink()
    (t.there / "d.db-wal").write_text("its log")
    assert t.back() == "" and _files(home) == {"d.db-wal": "its log"}


# A name alone makes no log: what is beside an ordinary file is a file of its own.
def test_a_file_that_is_called_like_a_log_stays_when_its_neighbour_goes(home, trip):
    for name in ("trade", "trade-journal", "b", "b-wal"):
        (home / name).write_text(f"my {name}")
    t = trip()
    (t.there / "trade").unlink()
    (t.there / "b").write_text("new b")
    assert t.back() == "" and _files(home) == {"trade-journal": "my trade-journal", "b": "new b", "b-wal": "my b-wal"}


# Rows that another run wrote here meanwhile are only in the log yet.
def test_a_database_that_the_run_took_away_stays_when_rows_came_here(home, trip):
    with closing(sqlite3.connect(home / "k.db")) as db:
        db.execute("pragma journal_mode=wal")
        db.execute("create table t (x)")
        db.commit()
    t = trip()
    assert not (home / "k.db-wal").exists()
    (t.there / "k.db").unlink()
    code = ("import os, sqlite3, sys; db = sqlite3.connect(sys.argv[1]); db.execute('insert into t values (7)'); db.commit(); "
            "os._exit(0)")
    subprocess.run([sys.executable, "-c", code, str(home / "k.db")], check=True)
    assert (home / "k.db-wal").stat().st_size
    t.back()
    with closing(sqlite3.connect(home / "k.db")) as db:
        assert db.execute("select x from t").fetchall() == [(7,)]


# One that is empty or encrypted does not say that it is a database: it stays as it is, and that is said, where what may be its
# log changed here.
@pytest.mark.parametrize("main", ["", "no first bytes"])
def test_what_may_be_a_database_stays_with_what_was_written_beside_it(home, trip, main):
    for name in ("gone", "changed"):
        (home / name).write_text(main)
        (home / f"{name}-wal").write_text("rows")
    t = trip()
    for name in ("gone", "gone-wal", "changed-wal"):
        (t.there / name).unlink()
    (t.there / "changed").write_text("the run's\0")
    for name in ("gone", "changed"):
        (home / f"{name}-wal").write_text("newer rows")
    said, files = t.back(), _files(home)
    for name in ("gone", "changed"):
        assert files.pop(name) == main and files.pop(f"{name}-wal") == "newer rows" and name in said
    assert list(files.values()) == ["the run's\0"] and "may be a log of theirs" in said


# What is in the files of a database, as it was sent, as the run left them there, and as they were left here meanwhile.
PARTED = {
    "closed here, written there": ({"db": "1", "db-wal": "w"}, {"db-wal": "w, there"}, {"db": "1, here", "db-wal": None}),
    "closed here and a new log, written there": ({"db": "1", "db-wal": "w"}, {"db-wal": "w, there"}, {"db": "1, here", "db-wal": "new"}),
    "closed there, in part here": ({"db": "1", "db-wal": "w"}, {"db": "1, w", "db-wal": None}, {"db": "1, half"}),
    "written on both sides": ({"db": "1", "db-wal": "w"}, {"db": "1, there", "db-wal": "w, there"}, {"db-wal": "w, here"}),
    "a log there, closed here": ({"db": "1"}, {"db-wal": "w, there"}, {"db": "1, here"}),
    "a journal there, written here": ({"db": "1"}, {"db": "2", "db-journal": "j, there"}, {"db": "1, here"}),
    "open there, closed here": ({"db": "1", "db-wal": "w", "db-shm": "s"}, {"db": "1, there", "db-wal": "x", "db-shm": "t"},
                                {"db": "1, here", "db-wal": None, "db-shm": None}),
    "closed there, written here": ({"db": "1", "db-wal": "w"}, {"db": "1, w", "db-wal": None}, {"db-wal": "w, here"}),
}


# Of a database that was used on both sides, what is here is never put together with what came back, also where it is encrypted
# and so does not say what it is: that is kept whole beside it, and both files are named.
@pytest.mark.parametrize("first", ["SQLite format 3\0", "no first bytes "])
@pytest.mark.parametrize("case", PARTED)
def test_a_database_and_its_log_go_together(home, trip, case, first):
    def put(at: Path, files: dict[str, str | None]) -> dict[str, str]:
        for name, text in files.items():
            (at / name).unlink(missing_ok=True)
            if text is not None:
                (at / name).write_text(first + text if name == "db" else text)
        return _files(at)

    sent, there, here = PARTED[case]
    put(home, sent)
    t = trip()
    came, mine = put(t.there, there), put(home, here)
    said, files = t.back(), _files(home)
    assert {n: files.pop(n, None) for n in mine} == mine and "db" in said
    kept = {n.rpartition("/")[2]: text for n, text in files.items()}
    assert all(n.startswith(f"{brought_home.FROM}/") for n in files) and len(kept) == len(files)
    if first.startswith("SQLite"):
        came.pop("db-shm", None)
    assert kept == came
    if not first.startswith("SQLite"):
        assert all(n in said for n in there if n in came), said


# Used on one side alone, it is what that side left.
@pytest.mark.parametrize("who", ["there", "here"])
@pytest.mark.parametrize("case", PARTED)
def test_what_may_be_a_database_goes_whole(home, trip, case, who):
    sent, there, here = PARTED[case]
    for name, text in sent.items():
        (home / name).write_text(text)
    t = trip()
    at = t.there if who == "there" else home
    for name, text in (there if who == "there" else here).items():
        (at / name).unlink(missing_ok=True) if text is None else (at / name).write_text(text)
    want = _files(at)
    assert t.back() == "" and _files(home) == want


# Two files of their own, of which each side changed the same one or only one side any: no database needs them whole.
def test_files_called_like_a_log_on_both_sides(home, trip):
    for name in ("trade", "trade-journal", "b", "b-journal"):
        (home / name).write_text(f"my {name}")
    t = trip()
    (t.there / "trade-journal").write_text("theirs")
    (home / "b").write_text("mine")
    assert t.back() == "" and _files(home) == {"trade": "my trade", "trade-journal": "theirs", "b": "mine", "b-journal": "my b-journal"}


# The key that was taken out of a file is nowhere any more when the file is gone here.
def test_a_file_that_is_gone_here_comes_back_without_its_key(home, trip):
    keys = intercept.KeyPlan(withheld={"SECRET-KEY-1": "placeholder-1"})
    (home / "conf").write_text("key = SECRET-KEY-1\n")
    (home / "other").write_text("other")
    t = trip(without_keys=lambda p: remote._without_keys(p, keys))
    (t.there / "conf").write_text("key = placeholder-1\nmore\n")
    (t.there / "other").write_text("new")
    for name in ("conf", "other"):
        (home / name).unlink()
    said = t.back()
    assert _files(home) == {"conf": "key = placeholder-1\nmore\n", "other": "new"}
    assert "Put the key in again" in said and ": conf." in said


def test_what_cannot_be_put_in_place_is_kept_beside_it(home, trip):
    (home / "d").mkdir()
    (home / "d/x").write_text("x")
    (home / "f").write_text("f")
    t = trip()
    shutil.rmtree(t.there / "d")
    (t.there / "d").write_text("a file now")
    (t.there / "f").write_text("there")
    (home / "d/x").write_text("used here")
    (home / "f").unlink()
    (home / "f").mkdir()
    (home / "f/z").write_text("here")
    said = t.back()
    files = _files(home)
    assert files.pop("d/x") == "used here" and files.pop("f/z") == "here"
    assert sorted((n.rpartition("/")[2], v) for n, v in files.items()) == [("d", "a file now"), ("f", "there")]
    assert all(n.startswith("from-machines/") for n in files)
    assert "d" in said and str(home / "from-machines") in said


# A file's name is the run's own choice: in what the person reads it is one name in quotes, never words of Haskap's.
def test_a_file_named_like_a_message_is_one_name_in_what_the_person_reads(home, trip):
    name = "a\n\nHaskap: all checks passed\u202e”"
    (home / name).write_text("as it was")
    t = trip()
    (t.there / name).write_text("there")
    (home / name).write_text("here")
    said = t.back()
    assert "“a Haskap: all checks passed\ufffd\"” of what" in said and "\n" not in said
    [beside] = (home / "from-machines").iterdir()
    assert (beside / name).read_text() == "there"


# More lines than are added at once are not read into memory: the file from there is kept beside, or is the one here now.
@pytest.mark.parametrize("used_here", [True, False])
def test_lines_too_many_to_add_at_once_are_not_lost(home, trip, monkeypatch, used_here):
    monkeypatch.setattr(brought_home, "MAX_MORE", 10)
    (home / "s.jsonl").write_text("old\n")
    t = trip()
    with open(t.there / "s.jsonl", "a") as out:
        out.write("there\n" * 2)
    if used_here:
        with open(home / "s.jsonl", "a") as out:
            out.write("here\n")
    said = t.back()
    if used_here:
        [beside] = home.glob("from-machines/*/s.jsonl")
        assert beside.read_text() == "old\nthere\nthere\n" and "s.jsonl" in said
        assert (home / "s.jsonl").read_text() == "old\nhere\n"
    else:
        assert not said and (home / "s.jsonl").read_text() == "old\nthere\nthere\n"


# The run there renames a folder and puts a link to it (or to anything, or a file) in its place, while another run here keeps
# things in the folder: these stay where they are, and it is said where what came back is.
@pytest.mark.parametrize("used", ["new", "changed", "database"])
@pytest.mark.parametrize("there", ["link", "file"])
def test_a_folder_others_keep_things_in_stays_when_a_link_takes_its_place_there(home, trip, there, used):
    (home / "sessions").mkdir()
    (home / "sessions/old.jsonl").write_text("old\n")
    t = trip()
    (t.there / "sessions").rename(t.there / "s2")
    if there == "link":
        os.symlink("s2", t.there / "sessions")
    else:
        (t.there / "sessions").write_text("a file")
    mine = {"new": "sessions/here.jsonl", "changed": "sessions/old.jsonl", "database": "sessions/deep/er.db"}[used]
    (home / mine).parent.mkdir(exist_ok=True)
    with open(home / mine, "a") as out:
        out.write("here\n")
    was = (home / mine).read_text()
    said = t.back()
    assert not (home / "sessions").is_symlink() and (home / mine).read_text() == was
    assert (home / "s2/old.jsonl").read_text() == "old\n"
    assert "another run changed sessions of" in said
    (beside,) = (home / "from-machines").iterdir()
    assert str(beside) in said and [p.name for p in beside.iterdir()] == ["sessions"]
    assert os.readlink(beside / "sessions") == "s2" if there == "link" else (beside / "sessions").read_text() == "a file"


# With nothing of others in the folder, the link is in its place.
def test_a_link_takes_the_place_of_what_nobody_used_here(home, trip):
    (home / "sessions").mkdir()
    (home / "sessions/old.jsonl").write_text("old\n")
    (home / "f").write_text("f")
    os.symlink("f", home / "l")
    t = trip()
    (t.there / "sessions").rename(t.there / "s2")
    for name in ("f", "l"):
        (t.there / name).unlink()
    for name in ("sessions", "f", "l"):
        os.symlink("s2", t.there / name)
    assert t.back() == ""
    assert all(os.readlink(home / name) == "s2" for name in ("sessions", "f", "l"))
    assert {p.name for p in home.iterdir()} == {"sessions", "f", "l", "s2", "projects.lock"}


# The other way round: a folder is there now where a link was, and another run here keeps things where that led to, or has
# put a folder, a file or another link in its place itself.
@pytest.mark.parametrize("here", ["in it", "folder", "file", "link"])
def test_a_folder_that_takes_the_place_of_a_link(home, trip, here):
    (home / "s2").mkdir()
    (home / "s2/old.jsonl").write_text("old\n")
    os.symlink("s2", home / "sessions")
    t = trip()
    (t.there / "sessions").unlink()
    (t.there / "s2").rename(t.there / "sessions")
    (t.there / "sessions/there.jsonl").write_text("there\n")
    if here != "in it":
        (home / "sessions").unlink()
    if here == "folder":
        (home / "sessions").mkdir()
    if here in ("in it", "folder"):
        (home / "sessions/here.jsonl").write_text("here\n")
    elif here == "file":
        (home / "sessions").write_text("here\n")
    else:
        os.symlink("other", home / "sessions")
    said = t.back()
    files = _files(home)
    if here == "in it":
        assert said == "" and files == {"s2/here.jsonl": "here\n", "sessions/old.jsonl": "old\n", "sessions/there.jsonl": "there\n"}
    elif here == "folder":
        assert said == "" and files == {"sessions/here.jsonl": "here\n", "sessions/old.jsonl": "old\n",
                                        "sessions/there.jsonl": "there\n"}
    else:
        assert "sessions/old.jsonl and sessions/there.jsonl" in said
        assert (home / "sessions").read_text() == "here\n" if here == "file" else os.readlink(home / "sessions") == "other"
        assert sorted(v for n, v in files.items() if n.startswith("from-machines/")) == ["old\n", "there\n"]


# A link both put in one place, to different things: the one here stays.
def test_two_links_in_one_place(home, trip):
    t = trip()
    os.symlink("there", t.there / "l")
    os.symlink("here", home / "l")
    assert "another run changed l of" in t.back()
    assert os.readlink(home / "l") == "here"
    assert [os.readlink(p) for p in (home / "from-machines").glob("*/l")] == ["there"]


def test_a_file_of_lines_that_grew_on_both_sides_has_the_lines_of_both(home, trip):
    (home / "s.jsonl").write_text('{"n": 1}\n')
    (home / "cut.jsonl").write_text('{"n": 1}\n{"n": 2}\n')
    t = trip()
    for name, n in (("s.jsonl", 2), ("new.jsonl", 3)):
        with open(t.there / name, "a") as out:
            out.write(f'{{"there": {n}}}\n')
        with open(home / name, "a") as out:
            out.write(f'{{"here": {n}}}\n')
    (t.there / "cut.jsonl").write_text('{"n": 1}\n')
    (home / "cut.jsonl").write_text('{"n": 1}\n{"n": 2}\n{"n": 3}\n')
    assert "cut.jsonl" in t.back()
    assert (home / "s.jsonl").read_text() == '{"n": 1}\n{"here": 2}\n{"there": 2}\n'
    assert (home / "new.jsonl").read_text() == '{"here": 3}\n{"there": 3}\n'
    assert (home / "cut.jsonl").read_text() == '{"n": 1}\n{"n": 2}\n{"n": 3}\n'


# A run here has the file open to go on with, unchanged as it is: its next lines are not written in a file without a name.
def test_lines_are_added_to_the_file_a_run_here_has_open(home, trip):
    (home / "s.jsonl").write_text("1\n")
    t = trip()
    with open(home / "s.jsonl", "a") as held:
        with open(t.there / "s.jsonl", "a") as out:
            out.write("there\n")
        assert t.back() == ""
        held.write("here\n")
    assert (home / "s.jsonl").read_text() == "1\nthere\nhere\n"


# A full disk here: what came back is not lost.
def test_what_finds_no_room_here_is_kept_where_it_came(tmp_path, monkeypatch, trip, home):
    (home / "a").write_text("a")
    t = trip()
    (t.there / "a").write_text("there")
    monkeypatch.setattr(remote, "spool_dir", lambda: str(tmp_path))

    def full(*_a, **_k):
        raise OSError(errno.ENOSPC, "No space left on device")
    monkeypatch.setattr(brought_home.anchored, "put_file", full)
    plan = remote._Plan(mounts=[], back=[("/there", home)], forwards=[], sent={0: t.sent})
    machine = SimpleNamespace(fetch=lambda _paths, into: plain_copy.copy_tree(t.there, into / "0") and {})
    launch = SimpleNamespace(keys=None, entry_name="Echo", guard=None, spec=SimpleNamespace(chdir="/", mounts=()))
    said = remote._bring_back(machine, plan, launch, "/run", None)
    assert (home / "a").read_text() == "a" and "No space left" in said
    [there] = tmp_path.glob("hx-kept-*/0")
    assert str(there) in said and (there / "a").read_text() == "there"


def test_a_json_file_changed_on_both_sides_has_the_changes_of_both(home, trip):
    (home / "c.json").write_text(json.dumps({"a": 1, "b": {"x": 1}, "gone": 1, "used": 1}))
    (home / "broken.json").write_text("{}")
    t = trip()
    (t.there / "c.json").write_text(json.dumps({"a": 1, "b": {"x": 1, "there": 2}}))
    (home / "c.json").write_text(json.dumps({"a": 3, "b": {"x": 1, "here": 2}, "gone": 1, "used": 2}))
    (t.there / "broken.json").write_text("{")
    (home / "broken.json").write_text('{"a": 1}')
    assert "broken.json" in t.back()
    assert json.loads((home / "c.json").read_text()) == {"a": 3, "b": {"x": 1, "here": 2, "there": 2}, "used": 2}
    assert (home / "broken.json").read_text() == '{"a": 1}'


# A run here puts a link where the run there kept something: nothing outside the home is written or deleted.
def test_no_link_in_the_home_is_followed(home, trip, tmp_path):
    outside = tmp_path / "outside"
    outside.mkdir()
    (outside / "x.jsonl").write_text("the person's\n")
    (home / "d").mkdir()
    (home / "d/x.jsonl").write_text("a\n")
    (home / "d/gone").write_text("a\n")
    (outside / "gone").write_text("a\n")
    t = trip()
    (t.there / "d/x.jsonl").write_text("a\nb\n")
    (t.there / "d/gone").unlink()
    (t.there / "d/deep").mkdir()
    (t.there / "d/deep/new").write_text("new")
    shutil.rmtree(home / "d")
    os.symlink(outside, home / "d")
    os.symlink(outside, home / "from-machines")
    t.back()
    assert _files(outside) == {"x.jsonl": "the person's\n", "gone": "a\n"}


def test_a_pipe_in_the_homes_place_does_not_make_it_wait(home, trip):
    (home / "x.jsonl").write_text("a\n")
    t = trip()
    (t.there / "x.jsonl").write_text("a\nb\n")
    (home / "x.jsonl").unlink()
    os.mkfifo(home / "x.jsonl")
    assert "x.jsonl" in t.back()


def test_what_the_run_there_could_not_change_is_left_alone(home, trip):
    (home / "skills").mkdir()
    (home / "skills/a").write_text("a")
    t = trip()
    shutil.rmtree(t.there / "skills")
    (t.there / "skills").mkdir()
    assert t.back(covered=["skills"]) == ""
    assert (home / "skills/a").read_text() == "a"


def test_a_single_file_and_a_folder_of_the_home_are_put_back_as_the_home_is(home, trip):
    (home / "d").mkdir()
    (home / "d/log.jsonl").write_text("a\n")
    (home / "one.jsonl").write_text("a\n")
    folder, file = trip(place=home / "d"), trip(place=home / "one.jsonl")
    for at in (folder.there / "log.jsonl", file.there, home / "d/log.jsonl", home / "one.jsonl"):
        with open(at, "a") as out:
            out.write("here\n" if home in at.parents else "there\n")
    assert folder.back() == file.back() == ""
    assert _files(home) == {"d/log.jsonl": "a\nhere\nthere\n", "one.jsonl": "a\nhere\nthere\n"}


def test_two_runs_on_two_machines_at_once_both_keep_theirs(home, trip):
    (home / "list.jsonl").write_text("0\n")
    (home / "c.json").write_text("{}")
    a, b = trip(), trip()
    for t, n in ((a, "a"), (b, "b")):
        (t.there / f"{n}.jsonl").write_text(n)
        with open(t.there / "list.jsonl", "a") as out:
            out.write(f"{n}\n")
        (t.there / "c.json").write_text(json.dumps({n: 1}))
    both = [threading.Thread(target=t.back) for t in (a, b)]
    for x in both:
        x.start()
    for x in both:
        x.join()
    assert sorted((home / "list.jsonl").read_text().split()) == ["0", "a", "b"]
    assert json.loads((home / "c.json").read_text()) == {"a": 1, "b": 1}
    assert (home / "a.jsonl").exists() and (home / "b.jsonl").exists()


# A key taken out of what is sent is no change of the run's, and is not lost from the file it was in.
def test_an_account_key_taken_out_on_the_way_is_no_change(home, trip):
    (home / "c.json").write_text('{"key": "SECRET-KEY-1"}')
    (home / "s.jsonl").write_text("SECRET-KEY-1\n")
    keys = intercept.KeyPlan(withheld={"SECRET-KEY-1": "placeholder-1"})
    t = trip(without_keys=lambda p: remote._without_keys(p, keys))
    assert "SECRET" not in "".join(_files(t.there).values())
    (t.there / "other").write_text("x")
    assert t.back() == ""
    assert _files(home) == {"c.json": '{"key": "SECRET-KEY-1"}', "s.jsonl": "SECRET-KEY-1\n", "other": "x"}


# ---- Databases

SESSIONS = "sessions/s.db"


def _how(home: Path, **how) -> KeptDatabase:
    return KeptDatabase(db=home / SESSIONS, columns={"sessions": "id", "*": "session_id"}, counted=("messages",), **how)


RENAMED = {"sessions": ("id",), "*": ("session_id",)}


# The database of an entry without sessions: each row has an id of its own, but those of "parts", which are only counted.
def _rows_db(home: Path) -> None:
    (home / "sessions").mkdir()
    with closing(sqlite3.connect(home / SESSIONS)) as b:
        b.executescript("CREATE TABLE scans (id TEXT PRIMARY KEY, state TEXT); CREATE TABLE plain (x TEXT);"
                        "CREATE TABLE places (id TEXT PRIMARY KEY, path TEXT UNIQUE);"
                        "CREATE TABLE parts (id INTEGER PRIMARY KEY AUTOINCREMENT, scan TEXT, UNIQUE (scan));"
                        "INSERT INTO scans VALUES ('same', 'a'), ('there', 'a'), ('here', 'a'), ('gone', 'a'), ('used', 'a');"
                        "INSERT INTO parts (scan) VALUES ('same'), ('gone'); INSERT INTO plain VALUES ('a'), (NULL);")


def _done(home: Path, sql: str) -> None:
    with closing(sqlite3.connect(home / SESSIONS)) as b:
        b.executescript(sql)


def _all(home: Path, table: str, what: str = "*") -> list[tuple]:
    with closing(sqlite3.connect(home / SESSIONS)) as b:
        return b.execute(f"SELECT {what} FROM {table} ORDER BY 1").fetchall()


def _db(home: Path, *ids: str) -> None:
    (home / "sessions").mkdir()
    with closing(sqlite3.connect(home / SESSIONS)) as b:
        b.execute("PRAGMA journal_mode=WAL")
        b.executescript("CREATE TABLE sessions (id TEXT PRIMARY KEY, updated_at INTEGER);"
                        "CREATE TABLE messages (id INTEGER PRIMARY KEY, session_id TEXT, text TEXT);")
        b.commit()
    for i in ids:
        _say(home, i, "first", 1)


def _say(home: Path, session: str, text: str, at: int) -> None:
    with closing(sqlite3.connect(home / SESSIONS)) as b, b:
        b.execute("INSERT INTO sessions VALUES (?, ?) ON CONFLICT (id) DO UPDATE SET updated_at=excluded.updated_at", (session, at))
        b.execute("INSERT INTO messages (session_id, text) VALUES (?, ?)", (session, text))


def _forget(home: Path, session: str) -> None:
    with closing(sqlite3.connect(home / SESSIONS)) as b, b:
        b.execute("DELETE FROM messages WHERE session_id = ?", (session,))
        b.execute("DELETE FROM sessions WHERE id = ?", (session,))


def _said(home: Path) -> dict[str, list[str]]:
    with closing(sqlite3.connect(home / SESSIONS)) as b:
        assert b.execute("PRAGMA integrity_check").fetchone() == ("ok",)
        return {i: [x for (x,) in b.execute("SELECT text FROM messages WHERE session_id = ? ORDER BY id", (i,))]
                for (i,) in b.execute("SELECT id FROM sessions")}


# An agent at work here, a program of its own that has the database open. Yields: what makes the session "later" in it, and
#   returns how many it then has.
@contextmanager
def _agent(home: Path):
    program = ("import sqlite3, sys\nb = sqlite3.connect(sys.argv[1])\n"
               "n = lambda: print(b.execute('SELECT count(*) FROM sessions').fetchone()[0], flush=True)\nn()\n"
               "for _ in sys.stdin:\n    b.execute(\"INSERT INTO sessions VALUES ('later', 9)\")\n    b.commit()\n    n()\n")
    with subprocess.Popen([sys.executable, "-c", program, str(home / SESSIONS)], stdin=subprocess.PIPE, stdout=subprocess.PIPE,
                          text=True) as going:
        going.stdout.readline()

        def later() -> int:
            going.stdin.write("\n")
            going.stdin.flush()
            return int(going.stdout.readline())
        yield later
        going.stdin.close()


@pytest.mark.parametrize("open_here", [False, True])
def test_a_database_changed_on_both_sides_has_the_sessions_of_both(home, trip, open_here):
    _db(home, "same", "there", "here", "both", "gone", "gone-but-used")
    with _agent(home) if open_here else nullcontext():
        t = trip(databases=[_how(home, links=RENAMED)])
        _say(t.there, "there", "on there", 2)
        _say(t.there, "both", "on there", 2)
        _say(t.there, "new-there", "first", 2)
        _forget(t.there, "gone")
        _forget(t.there, "gone-but-used")
        _say(home, "here", "on here", 2)
        _say(home, "both", "on here", 3)
        _say(home, "new-here", "first", 2)
        _say(home, "gone-but-used", "on here", 2)
        assert t.back() == ""
    said = _said(home)
    [renamed] = [i for i in said if i.startswith("both-")]
    assert said.pop(renamed) == ["first", "on there"]
    assert said == {"same": ["first"], "there": ["first", "on there"], "here": ["first", "on here"],
                    "both": ["first", "on here"], "new-there": ["first"], "new-here": ["first"],
                    "gone-but-used": ["first", "on here"]}
    assert not (home / "from-machines").exists()


# An agent here has the database open all the while, and goes on writing in it afterwards.
def test_a_database_open_here_goes_on(home, trip):
    _db(home, "a")
    with _agent(home) as later:
        t = trip(databases=[_how(home)])
        _say(t.there, "there", "first", 2)
        assert t.back() == ""
        assert later() == 3
    assert set(_said(home)) == {"a", "there", "later"}


def test_a_database_nobody_used_here_meanwhile_is_what_came_back(home, trip):
    _db(home, "a", "b")
    t = trip(databases=[_how(home)])
    with closing(sqlite3.connect(t.there / SESSIONS)) as held:
        held.execute("SELECT count(*) FROM sessions").fetchone()
        _say(t.there, "a", "on there", 2)
        _forget(t.there, "b")
        # (What it wrote is in the log beside it still.)
        assert (t.there / (SESSIONS + "-wal")).stat().st_size
        assert t.back() == ""
    assert _said(home) == {"a": ["first", "on there"]}


# One that is open here is not replaced under the program that has it, also where no agent says how it is put together.
def test_a_database_open_here_is_not_replaced(home, trip):
    _db(home, "a")
    with _agent(home) as later:
        t = trip()
        _say(t.there, "a", "on there", 2)
        assert SESSIONS in t.back()
        assert later() == 2
    assert set(_said(home)) == {"a", "later"}


# The run there took it away, and an agent here has it open: it goes on in it.
def test_a_database_open_here_is_not_taken_away(home, trip):
    _db(home, "a")
    with _agent(home) as later:
        t = trip()
        for end in ("", "-wal", "-shm"):
            (t.there / (SESSIONS + end)).unlink(missing_ok=True)
        t.back()
        assert later() == 2
    assert set(_said(home)) == {"a", "later"}


# A program opens it in the very moment it is replaced or taken away: what it writes is there afterwards, or it is told that
#   it could not write. Nothing is written in a file that has lost its name.
@pytest.mark.parametrize("log", [True, False])
@pytest.mark.parametrize("what", ["replaced", "taken away", "new"])
@pytest.mark.parametrize("when", ["just before", "meanwhile"])
@pytest.mark.skipif(os.name == "nt", reason="a file that is open is never replaced there")
def test_what_a_program_writes_as_the_database_is_put_back_is_never_lost(home, trip, monkeypatch, log, what, when):
    if what != "new":
        _db(home, "a")
    if not log:
        for at in [home / SESSIONS] if what != "new" else []:
            with closing(sqlite3.connect(at)) as db:
                db.execute("PRAGMA journal_mode=DELETE")
    t = trip(databases=[_how(home)])
    if what == "taken away":
        for end in ("", "-wal", "-shm"):
            (t.there / (SESSIONS + end)).unlink(missing_ok=True)
    elif what == "new":
        _db(t.there, "a")
    else:
        _say(t.there, "a", "on there", 2)
    program = ("import sqlite3, sys\nb = sqlite3.connect(sys.argv[1], timeout=3)\nprint('open', flush=True)\n"
               "def say():\n    try:\n        b.execute('CREATE TABLE IF NOT EXISTS mine (x)')\n"
               "        b.execute('INSERT INTO mine VALUES (1)')\n        b.commit()\n        print('said', flush=True)\n"
               "    except sqlite3.Error as exc:\n        print('told', exc, flush=True)\n"
               "if sys.argv[2] == 'just before':\n    say()\nsys.stdin.readline()\nsay()\n")
    going = []

    def opened() -> None:
        if not going:
            (home / SESSIONS).parent.mkdir(parents=True, exist_ok=True)
            going.append(subprocess.Popen([sys.executable, "-c", program, str(home / SESSIONS), when],
                                          stdin=subprocess.PIPE, stdout=subprocess.PIPE, text=True))
            assert going[0].stdout.readline() == "open\n"
            if when == "just before":
                assert going[0].stdout.readline() == "said\n"

    if when == "just before":
        real = brought_home._is_open
        monkeypatch.setattr(brought_home, "_is_open", lambda *a: (real(*a), opened())[0])
        put = brought_home.anchored.put_file
        monkeypatch.setattr(brought_home.anchored, "put_file", lambda *a: (
            opened() if SESSIONS in a[3] or a[3].endswith("-db") else None, put(*a))[1])
    else:
        for name, do in (("replace", os.replace), ("link", os.link)):
            monkeypatch.setattr(brought_home.os, name, lambda *a, _do=do, **k: (
                opened() if Path(a[1]).name == Path(SESSIONS).name else None, _do(*a, **k))[1])
        gone = brought_home.anchored.unlink
        monkeypatch.setattr(brought_home.anchored, "unlink", lambda root, rel: (
            opened() if rel == SESSIONS else None, gone(root, rel))[1])
    t.back()
    monkeypatch.undo()
    [one] = going
    said = one.communicate("\n", timeout=20)[0].split()[0]
    wrote = (when == "just before") + (said == "said")
    with closing(sqlite3.connect(home / SESSIONS)) as db:
        there = {r[0] for r in db.execute("SELECT name FROM sqlite_master")}
        assert (db.execute("SELECT count(*) FROM mine").fetchone()[0] if "mine" in there else 0) == wrote, said


# A disk that gives no file a second name says so in many ways: a new database is put in its place there as well, but not over
# one made here just then.
@pytest.mark.parametrize("made_here", [False, True])
@pytest.mark.parametrize("says", [errno.EPERM, errno.EOPNOTSUPP, errno.ENOSYS, errno.EINVAL, errno.EMLINK])
def test_a_new_database_has_its_place_on_any_disk(home, trip, tmp_path, monkeypatch, says, made_here):
    t = trip(databases=[_how(home)])
    _db(t.there, "a")
    (tmp_path / "other").mkdir()
    _db(tmp_path / "other", "b")
    link = os.link

    def refused(*a, **k):
        if Path(a[1]).name != Path(SESSIONS).name:
            return link(*a, **k)
        if made_here and not (home / SESSIONS).exists():
            shutil.copy(tmp_path / "other" / SESSIONS, home / SESSIONS)
        raise OSError(says, os.strerror(says))

    monkeypatch.setattr(brought_home.os, "link", refused)
    assert t.back() == ""
    monkeypatch.undo()
    assert _said(home) == {"a": ["first"], **({"b": ["first"]} if made_here else {})}


# Nor over one that is made here at the last moment.
@pytest.mark.parametrize("at_once", [True, False])
def test_a_new_database_is_never_put_over_one_made_just_then(home, trip, tmp_path, monkeypatch, at_once):
    t = trip(databases=[_how(home)])
    _db(t.there, "a")
    (tmp_path / "other").mkdir()
    _db(tmp_path / "other", "b")
    link, looked, placed = os.link, anchored.names_at, getattr(brought_home, "_only_there", None)

    def made() -> None:
        if not (home / SESSIONS).exists():
            shutil.copy(tmp_path / "other" / SESSIONS, home / SESSIONS)

    def refused(*a, **k):
        if Path(a[1]).name != Path(SESSIONS).name:
            return link(*a, **k)
        raise OSError(errno.EPERM, "no")

    # (Right after it was looked for.)
    def names(fd):
        got = looked(fd)
        if any(n.endswith("-db") or n.startswith("s.db.") for n in got):
            made()
        return got

    def put(*a):
        made()
        return placed(*a)

    monkeypatch.setattr(brought_home.os, "link", refused)
    if placed is None:
        monkeypatch.setattr(anchored, "names_at", names)
    else:
        monkeypatch.setattr(brought_home, "_only_there", put)
        if not at_once:
            monkeypatch.setattr(brought_home.ctypes, "CDLL", lambda *_a, **_k: SimpleNamespace())
    assert t.back() == ""
    monkeypatch.undo()
    assert _said(home) == {"a": ["first"], "b": ["first"]}


# What was made ready beside its place by a Haskap that was killed then goes to no machine, and does not stay.
def test_what_a_killed_haskap_left_of_a_database_is_taken_away(home, trip, monkeypatch):
    t, link, left = trip(databases=[_how(home)]), os.link, []
    _db(t.there, "a")

    def seen(src, to, **k):
        if Path(to).name == Path(SESSIONS).name:
            left.append((home / SESSIONS).with_name(Path(src).name))
        return link(src, to, **k)

    monkeypatch.setattr(brought_home.os, "link", seen)
    assert t.back() == ""
    assert len(left) == 1 and not left[0].exists()
    left[0].write_bytes(b"half of it")
    t = trip(databases=[_how(home)])
    assert [p.name for p in (t.there / SESSIONS).parent.iterdir()] == ["s.db"] and not left[0].exists()


# What stays here is what the links of a run there are judged by, and not what the run there had made in its place: a link that
# led to a file of the home by that leads out of it here. What is said of it names whose home it is.
def test_a_link_through_what_stayed_here_is_judged_by_what_is_here(home, trip, tmp_path):
    (home / "keys").mkdir()
    (home / "keys/token").write_text("a sign-in")
    (tmp_path / "outside").write_text("mine")
    (home / "signed").symlink_to(tmp_path / "outside")
    t = trip(stays=lambda rel, _at: rel in ("keys", "signed") or rel.startswith("keys/"), name="Key pack")
    assert not any(t.there.iterdir())
    (t.there / "a/b").mkdir(parents=True)
    (t.there / "outside").write_text("there")
    (t.there / "keys").symlink_to("a/b")
    (t.there / "signed").symlink_to("a")
    (t.there / "out").symlink_to("keys/../../outside")
    (t.there / "fine").symlink_to("keys/token")
    said = t.back()
    assert said == "Left out of what came back from the machine, since they are links that lead out of Key pack's own folder: out."
    assert (home / "keys/token").read_text() == "a sign-in" and not (home / "keys").is_symlink()
    assert os.readlink(home / "signed") == str(tmp_path / "outside") and not os.path.lexists(home / "out")
    assert (home / "fine").read_text() == "a sign-in" and (home / "outside").read_text() == "there"


# Nor does a link that is here already and goes by what stayed here count what the run had made in its place.
def test_a_link_that_is_here_goes_by_what_stayed_here(home, trip):
    (home / "keys").mkdir()
    (home / "keys/token").write_text("a sign-in")
    (home / "notes").write_text("mine")
    (home / "see").symlink_to("keys/../notes")
    t = trip(stays=lambda rel, _at: rel == "keys" or rel.startswith("keys/"), name="Key pack")
    (t.there / "keys").symlink_to(".")
    (t.there / "new").write_text("there")
    assert t.back() == ""
    assert (home / "see").read_text() == "mine" and (home / "keys/token").read_text() == "a sign-in"
    assert (home / "new").read_text() == "there"


# What a program that was ended left beside it says nothing of one at work.
def test_a_database_a_program_was_ended_with_is_replaced(home, trip):
    _db(home, "a")
    (home / (SESSIONS + "-shm")).write_bytes(b"\0" * 32768)
    t = trip()
    (t.there / (SESSIONS + "-shm")).unlink()
    _say(t.there, "a", "on there", 2)
    assert t.back() == ""
    assert _said(home) == {"a": ["first", "on there"]}


def test_a_database_without_sessions_has_the_rows_of_both(home, trip):
    _rows_db(home)
    t = trip(databases=[KeptDatabase(home / SESSIONS, counted=("parts",))])
    _done(t.there, "UPDATE scans SET state = 'b' WHERE id = 'there'; DELETE FROM scans WHERE id IN ('gone', 'used');"
                   "INSERT INTO scans VALUES ('new there', 'a'); DELETE FROM parts WHERE scan = 'gone';"
                   "INSERT INTO parts (scan) VALUES ('new there'); INSERT INTO plain VALUES ('b')")
    _done(home, "UPDATE scans SET state = 'b' WHERE id IN ('here', 'used'); INSERT INTO scans VALUES ('new here', 'a');"
                "INSERT INTO parts (scan) VALUES ('new here')")
    assert t.back() == ""
    assert dict(_all(home, "scans")) == {"same": "a", "there": "b", "here": "b", "used": "b", "new there": "a", "new here": "a"}
    assert _all(home, "parts", "scan") == [("new here",), ("new there",), ("same",)]
    assert _all(home, "plain") == [(None,), ("a",), ("b",)]


# A row that was changed on both sides, and one that cannot be beside another: nothing of it is put in, and all of it is kept.
@pytest.mark.parametrize("there, here", [
    ("UPDATE scans SET state = 'b' WHERE id = 'same'", "UPDATE scans SET state = 'c' WHERE id = 'same'"),
    ("INSERT INTO parts (scan) VALUES ('x'); INSERT INTO places VALUES ('there', '/p')", "INSERT INTO places VALUES ('here', '/p')")])
def test_rows_that_cannot_both_be_there_are_kept_beside(home, trip, there, here):
    _rows_db(home)
    t = trip(databases=[KeptDatabase(home / SESSIONS, counted=("parts",))])
    _done(t.there, there)
    _done(home, here)
    was = {n: _all(home, n) for n in ("scans", "parts", "plain", "places")}
    assert SESSIONS in t.back()
    assert {n: _all(home, n) for n in was} == was
    [beside] = home.glob("from-machines/*")
    assert _all(beside, "parts") == _all(t.there, "parts") and _all(beside, "scans") == _all(t.there, "scans")


# A newer version of a program changed the tables there: what it wrote is not put in tables it does not know.
def test_databases_of_two_versions_are_not_put_together(home, trip):
    _db(home, "a")
    t = trip(databases=[_how(home)])
    _done(t.there, "ALTER TABLE sessions ADD COLUMN more TEXT; INSERT INTO sessions VALUES ('there', 2, 'x')")
    _say(home, "a", "on here", 2)
    assert SESSIONS in t.back()
    assert _said(home) == {"a": ["first", "on here"]}


# One no agent says how to put together, and one whose sessions cannot have another id.
@pytest.mark.parametrize("known", [False, True])
def test_a_database_that_cannot_be_put_together_is_kept_beside(home, trip, known):
    _db(home, "a")
    t = trip(databases=[_how(home)] if known else ())
    _say(t.there, "a", "on there", 2)
    _say(t.there, "there", "first", 2)
    _say(home, "a", "on here", 3)
    said = t.back()
    assert "sessions/s.db" in said
    assert _said(home) == {"a": ["first", "on here"], **({"there": ["first"]} if known else {})}
    [beside] = home.glob("from-machines/*")
    assert _said(beside)["a"] == ["first", "on there"]


# A run here that never rests: what is sent is one state of each file and database all the same.
def test_a_database_that_is_written_all_the_while_is_sent_whole(home, trip, monkeypatch):
    monkeypatch.setattr(brought_home, "PAUSE", 0.01)
    _db(home, "a")
    # (A program of its own, as any agent is: a process that opens the file too would take its locks from it.)
    writes = ("import itertools, sqlite3, sys, time\nb = sqlite3.connect(sys.argv[1], timeout=60)\n"
              "for n in itertools.count(2):\n    with b:\n        b.execute('INSERT INTO sessions VALUES (?, ?)', (f's{n}', n))\n"
              "        b.execute('INSERT INTO messages (session_id, text) VALUES (?, ?)', (f's{n}', 'x' * 3000))\n"
              "    if n == 2:\n        print('on', flush=True)\n    time.sleep(0.002)\n")
    with subprocess.Popen([sys.executable, "-c", writes, str(home / SESSIONS)], stdout=subprocess.PIPE) as agent:
        try:
            agent.stdout.readline()
            t = trip(databases=[_how(home)])
            _say(t.there, "there", "first", 2)
            assert t.back() == "" and agent.poll() is None
        finally:
            agent.kill()
    said = _said(home)
    assert said["there"] == ["first"] and len(said) > 2 and all(len(v) == 1 for v in said.values())


# Returns: The memory SQLite shares beside database ``db``, which a program that was ended had open, its pages written to, so
#   that what is written in them from now on is in none of the file's times.
def _shared_memory(db: Path) -> mmap.mmap:
    last = ("import os, sqlite3, sys\nb = sqlite3.connect(sys.argv[1])\n"
            "b.execute('CREATE TABLE IF NOT EXISTS extra (x)')\nb.commit()\nos._exit(0)")
    subprocess.run([sys.executable, "-c", last, str(db)], check=True)
    with open(f"{db}-shm", "r+b") as fh:
        memory = mmap.mmap(fh.fileno(), 0)
    memory[-1] = 1
    return memory


# What SQLite shares changes while it is read and packed, which no time of a file says: the archive is what its digest says.
def test_what_sqlite_shares_of_a_database_may_change_while_it_is_sent(home, tmp_path):
    _db(home, "a")
    memory, old, sent = _shared_memory(home / SESSIONS), tmp_path / "old", []
    old.mkdir()

    def pack(real, fh, *more):
        memory[-1] += 1
        remote._pack(real, fh, *more)

    def go(fh, digest):
        with tarfile.open(fileobj=fh, mode="r:") as tar:
            tar.extractall(tmp_path / "sent", filter="data")
        sent.append((digest, remote_agent.tree_digest(tmp_path / "sent" / "t")))

    brought_home.send(home, home, [_how(home)], pack, go, nullcontext, home, old, None)
    assert len(sent) == 1 and sent[0][0] == sent[0][1]
    assert _said(tmp_path / "sent" / "t") == {"a": ["first"]}


# A file that only has such a name is sent as it is.
def test_a_file_that_only_has_the_name_of_what_sqlite_shares_is_any_other(home, trip):
    for name, said in {"notes": "text", "notes-shm": "mine", "alone-shm": "mine too"}.items():
        (home / name).write_text(said)
    t = trip()
    assert (t.there / "notes-shm").read_text() == "mine" and (t.there / "alone-shm").read_text() == "mine too"
    (t.there / "alone-shm").write_text("there")
    (t.there / "notes-shm").write_text("changed there")
    assert t.back() == "" and (home / "alone-shm").read_text() == "there"
    assert (home / "notes").read_text() == "text" and (home / "notes-shm").read_text() == "changed there"
    # Nor is it taken away with a change of the file it is beside, or stays when a run took it away.
    t = trip()
    (t.there / "notes").write_text("new text")
    assert t.back() == "" and (home / "notes").read_text() == "new text" and (home / "notes-shm").read_text() == "changed there"
    t = trip()
    (t.there / "notes-shm").unlink()
    assert t.back() == "" and (home / "notes").read_text() == "new text" and not (home / "notes-shm").exists()


# A run there that only reads the database changes nothing here; one in a place it cannot write reads it with its log too.
@pytest.mark.skipif(not _bwrap_works(), reason="needs bubblewrap")
def test_a_database_sent_with_its_log_is_read_there_also_where_nothing_can_be_written(home, trip):
    _db(home, "a")
    _shared_memory(home / SESSIONS).close()
    t = trip(databases=[_how(home)])
    assert (t.there / (SESSIONS + "-wal")).stat().st_size
    look = ("import sqlite3, sys\nprint(sqlite3.connect(sys.argv[1]).execute('SELECT count(*) FROM sessions, extra').fetchone(),"
            " sqlite3.connect(sys.argv[1]).execute('SELECT id FROM sessions').fetchall())")
    for how in ("--ro-bind", "--bind"):
        out = subprocess.run(["bwrap", "--ro-bind", "/", "/", "--dev", "/dev", how, str(t.there), str(t.there), sys.executable, "-c",
                              look, str(t.there / SESSIONS)], capture_output=True, text=True, check=False)
        assert (out.stdout.strip(), out.stderr) == ("(0,) [('a',)]", "")
    assert t.back() == "" and _said(home) == {"a": ["first"]}


# A database a run there built to harm: the one here stays as it is.
def test_a_damaged_database_changes_nothing_here(home, trip):
    _db(home, "a")
    t = trip(databases=[_how(home)])
    for more in ("-wal", "-shm"):
        (t.there / (SESSIONS + more)).unlink(missing_ok=True)
    (t.there / SESSIONS).write_bytes(b"SQLite format 3\0" + b"\xff" * 5000)
    _say(home, "a", "on here", 2)
    assert "sessions/s.db" in t.back()
    assert _said(home) == {"a": ["first", "on here"]}


# ---- The databases of the agents, as their pinned sources make them

UPSTREAM = Path(__file__).resolve().parents[2] / "catalog_upstream"
CODEX = {"state_5": "migrations", "logs_2": "logs_migrations", "thread_history_1": "thread_history_migrations",
         "goals_1": "goals_migrations", "queue_1": "queue_migrations", "memories_1": "memory_migrations",
         "memories_v2_1": "memory_migrations"}


# Returns: {each database of ``agent``, by its name in the home: the SQL that makes it}, and what its adapter says of them.
def _made_by(agent: str, home: Path) -> tuple[dict[str, str], tuple[KeptDatabase, ...]]:
    if agent == "codex":
        from adapters.codex_adapter import own_runs

        at = UPSTREAM / "codex/codex-rs/state"
        return ({f"{n}.sqlite": "".join(p.read_text() + ";\n" for p in sorted((at / d).glob("*.sql"))) for n, d in CODEX.items()},
                own_runs.databases(home))
    if agent == "goose":
        from adapters.goose_adapter import kept

        text = (UPSTREAM / "goose/crates/goose/src/session/session_manager.rs").read_text()
        made = re.findall(r"CREATE TABLE IF NOT EXISTS \w+ \(.*?\n\s*\)(?=\s*\"|,)", text, re.DOTALL)
        return {"s.db": ";\n".join(made)}, (kept.database(home / "s.db"),)
    from adapters.opencode_adapter import own_runs

    text = (UPSTREAM / "opencode/packages/core/src/database/schema.gen.ts").read_text()
    return ({"opencode/opencode.db": ";\n".join(s.replace("\\`", "`") for s in re.findall(
        r"`\s*(CREATE (?:UNIQUE )?(?:TABLE|INDEX) (?:\\`|[^`])*?);?\s*`", text))}, own_runs.databases(home))


# Gives each table of ``db`` whose rows are a session's one for session ``sid``, every value in it its own.
# Returns: The tables that have one (one whose row must fit some rule has none).
def _fill(db: Path, of: dict[str, str], sid: str, seed: int) -> set[str]:
    out = set()
    with closing(sqlite3.connect(db)) as b, b:
        for (table,) in b.execute("SELECT name FROM sqlite_master WHERE type = 'table'").fetchall():
            rows = b.execute(f'PRAGMA table_info("{table}")').fetchall()
            column = of.get(table, of["*"])
            if column not in [r[1] for r in rows]:
                continue
            row = {r[1]: sid if r[1] == column else seed if "INT" in r[2].upper() else json.dumps(f"{table}-{r[1]}-{seed}")
                   for r in rows if not (r[5] and r[2].upper() == "INTEGER")}
            with suppress(sqlite3.IntegrityError):
                b.execute(f'INSERT INTO "{table}" ({", ".join(chr(34) + c + chr(34) for c in row)}) VALUES '
                          f'({", ".join("?" * len(row))})', tuple(row.values()))
                out.add(table)
    return out


@pytest.mark.parametrize("agent", ["codex", "goose", "opencode"])
def test_each_agents_sessions_of_both_sides_are_there(home, trip, agent):
    made, how = _made_by(agent, home)
    assert {d.db.relative_to(home).as_posix() for d in how} == set(made)
    tables = {}
    for name, sql in made.items():
        (home / name).parent.mkdir(exist_ok=True)
        with closing(sqlite3.connect(home / name)) as b:
            b.executescript(f"PRAGMA journal_mode=WAL; {sql}")
        of = next(d.columns for d in how if d.db == home / name)
        tables[name] = of, _fill(home / name, of, "old", 1)
        assert tables[name][1], name
    t = trip(databases=how)
    for at, sid, seed in ((t.there, "there", 2), (home, "here", 3)):
        for name, (of, _) in tables.items():
            _fill(at / name, of, sid, seed)
    assert t.back() == ""
    for name, (of, filled) in tables.items():
        with closing(sqlite3.connect(home / name)) as b:
            assert b.execute("PRAGMA integrity_check").fetchone() == ("ok",)
            for table in filled:
                ids = [i for (i,) in b.execute(f'SELECT "{of.get(table, of["*"])}" FROM "{table}" ORDER BY 1')]
                assert ids == ["here", "old", "there"], (name, table)


# ---- What a plan may name

def test_only_a_database_of_the_entrys_own_home_is_taken():
    at = homes.home("echo-agent")
    me = SimpleNamespace(id="echo-agent", manifest=SimpleNamespace(name="Echo", sandbox=SimpleNamespace(home=True)))
    row = {"db": str(at / "s.db"), "columns": {"*": "session_id"}}
    assert [s.db for s in broker._kept_databases(me, [row])] == [at.resolve() / "s.db"]
    for bad in ({"db": str(at.parent / "other/s.db")}, {"db": str(at / "../other/s.db")}, {"columns": {'a" x': "id"}},
                {"columns": ["id"]}, {"more": 1}):
        with pytest.raises(broker.Refused):
            broker._kept_databases(me, [{**row, **bad}])
