# tests/entries/test_runs_at_once.py
# Purpose: What two runs of one coding agent that go on at the same time leave each other of what Haskap
#   keeps for it (its adapter's own_runs.py; adapters/_shared/own_sessions.py: going, others, rewritten):
#   each its own chat and sessions, none taken for the other's, nothing that either wrote lost. The
#   adapters' functions alone: no agent runs. (What is the person's in every project:
#   test_own_sessions.py; that a project sees no other's sessions: test_projects_apart.py.)
# Used by: pytest (scripts/run_tests.py collects it).

from __future__ import annotations

import json
import os
import shutil
import subprocess
import sys
import time
from pathlib import Path

import pytest

from adapters._shared import own_sessions, passed_on
from adapters.aider_adapter import own_runs as aider
from adapters.copilot_cli_adapter import own_runs as copilot
from adapters.gemini_cli_adapter import own_runs as gemini
from adapters.kimi_cli_adapter import own_runs as kimi
from adapters.qwen_code_adapter import own_runs as qwen
from adapters.roo_cli_adapter import own_runs as roo
from harness.runtime import anchored
from tests.support import agent_runs

S1, S2, S3 = (f"0000000{i}-1111-2222-3333-444444444444" for i in (1, 2, 3))


@pytest.fixture
def place(tmp_path, monkeypatch):
    agent_runs.homes_in(tmp_path / "homes", monkeypatch)
    made = []

    # Returns: The place of a run of ``entry`` in working copy ``name`` of one project.
    def of(entry: str, name: str) -> own_sessions.Place:
        (tmp_path / name).mkdir(exist_ok=True)
        made.append(own_sessions.Place(entry, tmp_path / name, "project-one"))
        return made[-1]

    yield of
    for at in made:
        own_sessions.over(at)


def test_the_runs_going_on_are_known(place, tmp_path):
    one, two, three = (place("aider", n) for n in ("one", "two", "three"))
    assert own_sessions.others(one) == {}
    own_sessions.going(one)
    own_sessions.going(two, S2)
    assert {f: sid for f, (_since, sid) in own_sessions.others(three).items()} == {
        str(one.workspace): "", str(two.workspace): S2}
    assert [*own_sessions.others(one)] == [str(two.workspace)]
    (tmp_path / "log").write_text("")
    os.utime(tmp_path / "log", (1, 1))
    # (It wrote nothing in ONE's folder since it started; TWO goes on with S2, whatever that one says.)
    for sid, folder, when, used in ((S1, one, 1, False), (S1, one, 2**32, True), (S1, three, 2**32, False),
                                    (S2, three, 1, True)):
        os.utime(tmp_path / "log", (when, when))
        assert own_sessions.used(own_sessions.others(three), sid, f"in {folder.workspace}/x",
                                 tmp_path / "log") is used
    own_sessions.over(two)
    own_sessions.over(two)
    # A run whose process was cut off counts no longer.
    code = ("import os, sys; from pathlib import Path; from adapters._shared import own_sessions as o\n"
            "class P(o.Place):\n    home = Path(sys.argv[1])\n"
            "o.going(P('aider', Path(sys.argv[2]), 'x')); os.write(1, b'.'); sys.stdin.read(); os._exit(1)")
    with subprocess.Popen([sys.executable, "-c", code, str(one.home), str(three.workspace)],
                          cwd=Path(__file__).parents[2], stdin=subprocess.PIPE, stdout=subprocess.PIPE) as other:
        assert other.stdout.read(1) == b"."
        assert [*own_sessions.others(one)] == [str(three.workspace)]
        other.stdin.close()
    assert own_sessions.others(one) == {}
    assert len(list((one.home / own_sessions.GOING).iterdir())) == 1
    assert own_sessions.names(f"in {tmp_path}/one/x", {f"{tmp_path}/one"})
    assert own_sessions.names(f"in {tmp_path}/one.", {f"{tmp_path}/one"})
    assert not any(own_sessions.names(f"in {tmp_path}/{n}", {f"{tmp_path}/one"}) for n in ("one-more", "one.b"))


# What a program adds to a file while it is put anew is in it, after what was there.
def test_nothing_added_while_a_file_is_put_anew_is_lost(tmp_path):
    file = tmp_path / "log"
    file.write_text("a /old\n")

    def change(text: str) -> str:
        with open(file, "a") as f:
            f.write("b\n")
        return text.replace("/old", "/new")

    own_sessions.rewritten(tmp_path, "log", change)
    assert file.read_text() == "a /new\nb\n"
    inode = file.stat().st_ino
    own_sessions.rewritten(tmp_path, "log", str)
    assert file.stat().st_ino == inode                      # (Nothing to change: not written.)
    (tmp_path / "link").symlink_to(file)
    own_sessions.rewritten(tmp_path, "link", lambda _t: "x")
    own_sessions.rewritten(tmp_path, "missing", lambda _t: "x")
    assert file.read_text() == "a /new\nb\n" and not (tmp_path / "missing").exists()
    with pytest.raises(anchored.UnsafePath):
        anchored.rewrite(tmp_path, "link", lambda _b: b"x")


# ---- Aider

# Two runs go on with the project's last chat: the words of both are kept.
def test_two_runs_that_go_on_with_one_chat_both_keep_theirs(place, tmp_path):
    # Returns: (the run's place, its chat's file, its record).
    def start(name: str, found: dict):
        at, history, record = place("aider", name), tmp_path / f"{name}.md", tmp_path / f"{name}.json"
        aider.resumed(at, found, history, record)
        return at, history, record

    def ended(run) -> str:
        return aider.ended(*run)[0]

    first = start("zero", {})
    first[1].write_text("START\n")
    sid = ended(first)
    runs = [start(n, {aider.RESTORE: ""}) for n in ("one", "two", "three")]
    for run, words in zip(runs, ("ONE", "TWO", ""), strict=True):
        run[1].write_text(run[1].read_text() + words)
    assert ended(runs[0]) == sid
    other = ended(runs[1])
    # (One that said nothing more leaves the chat as the other kept it.)
    assert ended(runs[2]) == sid
    kept = {p.stem: p.read_text() for p in aider.sessions(first[0]).iterdir()}
    assert kept == {sid: "START\nONE", other: "START\nTWO"}
    # Alone, a run goes on in the same chat.
    last = start("four", {aider.SESSION: other})
    last[1].write_text(last[1].read_text() + "FOUR")
    assert ended(last) == other
    assert (aider.sessions(first[0]) / f"{other}.md").read_text() == "START\nTWOFOUR"


# ---- Gemini CLI

# Returns: Its user folder in a run at ``at`` that starts now.
def _gemini(at: own_sessions.Place, notes: str = "Notes.\nMore notes.") -> Path:
    folder = at.workspace.with_name(at.workspace.name + "-gemini")
    folder.mkdir()
    gemini.linked(at, folder)
    gemini.remembered(at, folder, notes)
    gemini.started(folder / "record", S1)
    own_sessions.going(at)
    return folder


# Has ``file`` written in now, by the run it is of.
def _touch(file: Path) -> None:
    later = time.time_ns() + 10**9
    os.utime(file, ns=(later, later))


def test_what_two_runs_remember_is_kept(place):
    at = place("gemini-cli", "zero")
    known = at.home / gemini.MEMORY
    known.write_text("# Me\n- likes tea\n- lives in Lima\n")
    places = [place("gemini-cli", n) for n in ("one", "two", "three", "four", "five")]
    one, two, three, four, five = (_gemini(p) for p in places)
    # (Nothing; a line beside another; one taken away; one after the notes, where the file ends; the notes only.)
    change = {two: ("- likes tea\n", "- likes tea\n- likes jazz\n"), three: ("- lives in Lima\n", ""),
              four: ("More notes.", "More notes.\n- likes maps\n"), five: ("More notes.", "Less.")}
    for folder, (old, new) in change.items():
        text = (folder / "GEMINI.md").read_text()
        assert old in text
        (folder / "GEMINI.md").write_text(text.replace(old, new))
    for at, folder in reversed([*zip(places, (one, two, three, four, five), strict=True)]):
        gemini.ended(at, folder / "record", folder)
    assert known.read_text() == "# Me\n- likes tea\n- likes jazz\n- likes maps\n"
    # Alone, exactly as the run left it.
    six = place("gemini-cli", "six")
    folder = _gemini(six)
    (folder / "GEMINI.md").write_text("Anew.\n\n\n- x" + gemini.NOTES + "Notes.\nMore notes.")
    gemini.ended(six, folder / "record", folder)
    assert known.read_text() == "Anew.\n\n\n- x"


# What a run was given is kept where it cannot write, so it cannot say that the person's lines were its own; a run that
# replaced all it was given, the project's notes too, loses none of what it noted.
def test_what_gemini_was_given_is_not_the_runs_to_say(place):
    at = place("gemini-cli", "one")
    known = at.home / gemini.MEMORY
    known.write_text("likes tea\nlives in Lima\n")
    folder = _gemini(at)
    assert not [p for p in folder.rglob("*") if "given" in p.name]
    (folder / "GEMINI.md").write_text("likes tea\nlikes coffee\n")
    other = place("gemini-cli", "two")
    known.write_text(known.read_text() + "from another run\n")
    gemini.ended(at, folder / "record", folder)
    assert known.read_text() == "likes tea\nlikes coffee\nfrom another run\n"
    # (Taken over once; and what a run that was cut off was given goes once its folder has gone.)
    gemini.ended(at, folder / "record", folder)
    assert known.read_text().count("coffee") == 1 and list((at.home / gemini.GIVEN).iterdir()) == []
    _gemini(other)
    shutil.rmtree(other.workspace)
    gemini.remembered(at, folder, "")
    assert len(list((at.home / gemini.GIVEN).iterdir())) == 1


# However a run fills the file, its end is quick, and what is remembered stays.
def test_geminis_memory_of_any_size(place, monkeypatch):
    at = place("gemini-cli", "one")
    known, was = at.home / gemini.MEMORY, "".join("a\n" if i % 2 else "b\n" for i in range(32_000))
    known.write_text(was)
    folder = _gemini(at)
    (folder / "GEMINI.md").write_text("".join("b\n" if i % 3 else "c\n" for i in range(32_000)))
    began = time.process_time()
    gemini.ended(at, folder / "record", folder)
    assert time.process_time() - began < 5
    assert set(known.read_text().splitlines()) == {"b", "c"}
    monkeypatch.setattr(own_sessions, "PIECES", 100)
    known.write_text("likes tea\n")
    for much in (lambda f: f.write_text("x\n" * 101), lambda f: os.truncate(f, 1 << 36),
                 lambda f: (f.unlink(), f.symlink_to(known))):
        gemini.remembered(at, folder, "")
        much(folder / "GEMINI.md")
        gemini.ended(at, folder / "record", folder)
        assert known.read_text() == "likes tea\n"
        assert "was not taken over from this run" in passed_on.said(at)


# A session of a run that is going on is left as it is; once it is over, a next run's names its own folder.
def test_gemini_leaves_a_running_session_alone(place):
    one, two, three, four = (place("gemini-cli", n) for n in ("one", "two", "three", "four"))
    _gemini(one)
    chats = gemini.kept(one, "tmp") / gemini.name_of(one.name) / "chats"
    chats.mkdir()

    def session(sid: str, at) -> Path:
        file = chats / f"session-{sid}.jsonl"
        file.write_text(json.dumps({"sessionId": sid, "directories": [str(at.workspace)]}) + "\n")
        return file

    old, live = session(S1, one), session(S2, one)
    own_sessions.over(one)
    _gemini(two)
    assert str(two.workspace) in old.read_text() and str(two.workspace) in live.read_text()
    _touch(live)
    was = live.stat().st_ino, live.read_bytes()
    _gemini(three)
    assert (live.stat().st_ino, live.read_bytes()) == was and str(three.workspace) in old.read_text()
    own_sessions.over(two)
    own_sessions.over(three)
    _gemini(four)
    assert all(json.loads(p.read_text())["directories"] == [str(four.workspace)] for p in (old, live))
    # The person names one of a run that is going on: it is brought here all the same.
    five = place("gemini-cli", "five")
    _touch(live)
    _gemini(five)
    assert str(four.workspace) in live.read_text()
    given, _ = gemini.read(f"gemini: --resume {S2}\nGo.\n", False)
    assert gemini.resumed(five, given)[1] == S2
    assert str(five.workspace) in live.read_text()


# ---- Kimi CLI

# Returns: The context of a new session ``sid`` of the run at ``at``.
def _kimi(at: own_sessions.Place, sid: str) -> Path:
    file = kimi.sessions(at) / sid / kimi.CONTEXT
    file.parent.mkdir()
    file.write_text(json.dumps({"role": "_system_prompt", "content": f"Work in {at.workspace}."}) + "\n"
                    + json.dumps({"role": "user", "content": f"Look at {at.workspace}/a"}) + "\n")
    return file


def test_kimi_leaves_another_runs_session_alone(place, tmp_path):
    one, two, three, four = (place("kimi-cli", n) for n in ("one", "two", "three", "four"))
    for at in (one, two):
        (tmp_path / f"{at.workspace.name}-share").mkdir()
        kimi.linked(at, tmp_path / f"{at.workspace.name}-share")
        own_sessions.going(at)
    first, more, second = _kimi(one, S1), _kimi(one, S3), _kimi(two, S2)
    kimi.ended(one, S1)
    own_sessions.over(one)
    # (Its page may start several.)
    assert {own_sessions.text(p.parent, kimi.FOLDER) for p in (first, more)} == {str(one.workspace)}
    kimi.ended(two, S2)
    assert own_sessions.text(second.parent, kimi.FOLDER) == str(two.workspace)
    # TWO goes on: a page opened now takes the others' sessions as its own, and leaves TWO's.
    _touch(second)
    was = second.stat().st_ino
    kimi.all_moved(three)
    assert second.stat().st_ino == was
    assert f"Work in {three.workspace}." in first.read_text() and f"{one.workspace}/a" in first.read_text()
    own_sessions.over(two)
    kimi.all_moved(four)
    assert f"Work in {four.workspace}." in second.read_text()


# ---- GitHub Copilot CLI

def _copilot(at: own_sessions.Place, sid: str) -> Path:
    folder = copilot.sessions(at) / sid
    folder.mkdir()
    (folder / "workspace.yaml").write_text(f"id: {sid}\ncwd: {at.workspace}\n")
    (folder / "events.jsonl").write_text(json.dumps({"cwd": str(at.workspace)}) + "\n")
    return folder


def test_copilot_leaves_another_runs_session_alone(place, tmp_path):
    one, two, three, four = (place("copilot-cli", n) for n in ("one", "two", "three", "four"))
    for at, sid in ((one, S1), (two, "")):
        (tmp_path / f"{at.workspace.name}-home").mkdir()
        copilot.linked(at, tmp_path / f"{at.workspace.name}-home")
        copilot.started(tmp_path / f"{at.workspace.name}.json", sid)
        os.utime(tmp_path / f"{at.workspace.name}.json", (1, 1))
        own_sessions.going(at, sid)
    first, second = _copilot(one, S1), _copilot(two, S2)
    os.utime(second / "events.jsonl", (10**9, 10**9))
    assert copilot.ended(two, tmp_path / "two.json") == S2          # (Not ONE's, written later.)
    assert not (first / "haskap-folder.txt").exists()
    assert copilot.ended(one, tmp_path / "one.json") == S1
    assert own_sessions.text(first, "haskap-folder.txt").strip() == str(one.workspace)
    own_sessions.over(one)
    # TWO goes on, or was cut off before its session was noted.
    (second / "haskap-folder.txt").unlink()
    _touch(second / "events.jsonl")
    given, _ = copilot.read("copilot: --resume\n", True)
    copilot.resumed(three, given, True)
    assert str(three.workspace) in (first / "events.jsonl").read_text()
    assert str(two.workspace) in (second / "events.jsonl").read_text()
    own_sessions.over(two)
    given, _ = copilot.read("copilot: --resume\n", True)
    copilot.resumed(four, given, True)
    assert all(str(four.workspace) in (f / n).read_text() for f in (first, second)
               for n in ("events.jsonl", "workspace.yaml"))


# ---- Qwen Code

def test_qwen_leaves_a_running_session_alone(place, tmp_path):
    one, two, three = (place("qwen-code", n) for n in ("one", "two", "three"))
    qwen.linked(one, tmp_path / "one-qwen")
    chats = qwen.project(one) / "chats"
    live, old = chats / f"{S1}.jsonl", chats / f"{S2}.jsonl"
    live.write_text(json.dumps({"cwd": str(one.workspace), "message": "a"}, separators=(",", ":")) + "\n")
    old.write_text(json.dumps({"cwd": "/gone/copy", "message": f"in {one.workspace}"}, separators=(",", ":")) + "\n")
    own_sessions.going(one)
    _touch(live)
    was = live.stat().st_ino
    qwen.all_moved(two)
    assert live.stat().st_ino == was and json.loads(old.read_text())["cwd"] == str(two.workspace)
    given, _ = qwen.read("qwen: --resume\n", True)
    qwen.resumed(two, given, True)
    assert live.stat().st_ino == was
    own_sessions.over(one)
    qwen.all_moved(three)
    assert {json.loads(p.read_text())["cwd"] for p in (live, old)} == {str(three.workspace)}


# ---- Roo Code CLI

# What a run is writing beside the tasks stays while it goes on; what one that was cut off left does not.
def test_roo_leaves_what_a_run_is_writing(place):
    one, two = place("roo-cli", "one"), place("roo-cli", "two")
    folder = roo.tasks(one)
    own_sessions.going(one)
    (folder / "_index.json").write_text("{}")
    (folder / "_index.json.lock").mkdir()
    writing = {"_index.json.lock", "._index.json.new_1767000000000_ab12.tmp", "._index.json.bak_1767000000000_ab12.tmp"}
    for name in (*writing, "other"):
        if name != "_index.json.lock":
            (folder / name).write_text("{}")
    assert {p.name for p in roo.tasks(two).iterdir()} == {"_index.json", *writing}
    own_sessions.over(one)
    assert {p.name for p in roo.tasks(two).iterdir()} == {"_index.json"}
