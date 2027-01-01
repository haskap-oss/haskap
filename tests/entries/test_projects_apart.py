# tests/entries/test_projects_apart.py
# Purpose: Checks with each coding agent's real program, against a stand-in of its model, that a run is
#   given only its own project's kept sessions (adapters/_shared/own_sessions.py): a command of a run
#   finds nothing of another project's in what Haskap keeps for the agent, changes nothing of it, and
#   `--continue` goes on with none of it; while the other project goes on with its own as before. And
#   that what was kept while every project's was together is found by the project it is of, by no other,
#   and stays where it was; a session named by its whole id is still gone on with in any project, from
#   where it went on last.
# Used by: pytest (scripts/run_tests.py collects it).

from __future__ import annotations

import hashlib
import importlib
import json
import re
import shutil
import sqlite3
from contextlib import closing
from pathlib import Path

import pytest

from adapters._shared import own_sessions
from harness.entries import project_names
from tests.support import agent_runs

ONE, TWO, THREE = (f"{n}-0000000000000000000{i}" for i, n in enumerate(("one", "two", "three"), 1))
# Each agent: the module of its own tests (whether it is here, how it is given a command), its name in
# a task's lines, its option that goes on with the last session, and its tool that runs a command.
AGENTS = {
    "aider": ("aider", "aider", "--restore-chat-history", None),
    "claude-code": ("claude", "claude", "--continue", lambda c: ("Bash", {
        "command": c, "description": "look"})),
    "codex": ("codex", "codex", "--resume last", None),
    "copilot-cli": ("copilot", "copilot", "--continue", None),
    "gemini-cli": ("gemini", "gemini", "--continue", None),
    "goose": ("goose", "resume", "last", lambda c: ("shell", {"command": c})),
    "jcode": ("jcode", "resume", "last", None),
    "kimi-cli": ("kimi", "kimi", "--continue", None),
    # (Its runs with its Tom agent keep their conversations: none goes on with another.)
    "openhands": ("openhands", "tools", "", None),
    "opencode": ("opencode", "opencode", "--continue", lambda c: ("shell", {
        "command": c, "description": "look"})),
    "pi": ("pi", "pi", "--continue", lambda c: ("bash", {"command": c})),
    "qwen-code": ("qwen", "qwen", "--continue", None),
    "roo-cli": ("roo", "roo", "--continue", None),
}


@pytest.fixture(autouse=True)
def _home(tmp_path, monkeypatch):
    agent_runs.homes_in(tmp_path / "homes", monkeypatch)


# Returns: {path: digest} of every file kept in ``folder`` that names ``word``.
def _naming(folder: Path, word: bytes) -> dict[str, str]:
    return {str(p.relative_to(folder)): hashlib.sha256(data).hexdigest()
            for p in sorted(folder.rglob("*")) if p.is_file() and not p.is_symlink()
            and word in (data := p.read_bytes())}


# Returns: The task that goes on with a project's last session.
def _task(word: str, last: str) -> str:
    return f"{word}: {last}\nOn.\n"


def _line(outcome) -> str:
    got = re.search(r"`(\w+: --[a-z-]+ \S+)`|\"(resume: \S+)\" line", outcome.detail)
    return (got[1] or got[2]) if got else ""


# Returns: What does one run of agent ``entry`` (its folder below ``tmp_path``, its project, its task, a
#   command its model asks for or "", the model's last words), giving what its model was told and the line that names its session.
def _run(entry: str, tmp_path: Path):
    name, _word, _last, step = AGENTS[entry]
    tests = importlib.import_module(f"tests.entries.test_{name}_own_runs")
    if tests.jailed.mark.args[0]:
        pytest.skip(tests.jailed.mark.kwargs["reason"])
    step, done = step or getattr(tests, "_bash", None), getattr(tests, "_done", None) or getattr(tests, "_end", None)

    def go(folder: str, project: str, task: str, command: str, said: str) -> tuple[str, str]:
        # (Roo Code ends with a tool of its own, also when it goes on with a session that holds results.)
        stand = agent_runs.Stand([step(command)] if command else [], done=done(said) if done else said)
        out, _ = agent_runs.run(entry, "solve" if entry == "goose" else "change", tmp_path / folder, task, stand, project=project,
                                **getattr(tests, "RUN", {}))
        assert out.status == "completed", out
        return stand.said(), _line(out)

    return go


# The same of Aider, whose model answers with text alone.
def _aider(_entry: str, tmp_path: Path):
    from tests.entries import test_aider_own_runs as tests

    if tests.jailed.mark.args[0]:
        pytest.skip(tests.jailed.mark.kwargs["reason"])

    def go(folder: str, project: str, task: str, _command: str, said: str) -> tuple[str, str]:
        stand = tests.Stand(lambda _body: said)
        out, _ = agent_runs.run("aider", "change", tmp_path / folder, task, stand, project=project,
                                **tests.RUN)
        assert out.status == "completed", out
        return json.dumps([b["messages"] for b in stand.seen], ensure_ascii=False), _line(out)

    return go


# The same of Codex, driven through its app server.
def _codex(_entry: str, tmp_path: Path):
    from tests.entries import test_codex_turns as tests

    def go(folder: str, project: str, task: str, command: str, said: str) -> tuple[str, str]:
        replies = [*([tests.call("exec_command", {"cmd": command})] if command else []),
                   tests.text(said)]
        got = tests.run_codex(tmp_path / folder, tests.steps(*replies), task, project=project)
        assert got.outcome.status == "completed", got.outcome
        return json.dumps(got.requests, ensure_ascii=False), _line(got.outcome)

    return go


# The same of jcode.
def _jcode(_entry: str, tmp_path: Path):
    from tests.support import jcode_world

    if not jcode_world.ready():
        pytest.skip(jcode_world.MISSING)

    def go(folder: str, project: str, task: str, command: str, said: str) -> tuple[str, str]:
        jcode_world.ScriptedModel.scripts = {"": [
            *([("bash", {"command": command, "intent": "look"})] if command else []), ("text", said)]}
        (tmp_path / folder).mkdir(exist_ok=True)
        out = jcode_world.run(tmp_path / folder, task, project=project)
        assert out.status == "completed", out
        return json.dumps([s["body"]["messages"] for s in jcode_world.ScriptedModel.seen],
                          ensure_ascii=False), _line(out)

    return go


# The same of OpenHands with its Tom agent.
def _openhands(_entry: str, tmp_path: Path):
    from tests.entries import test_openhands_adapter as tests

    if not tests._ready():
        pytest.skip("OpenHands or bubblewrap is missing")

    def go(folder: str, project: str, task: str, command: str, said: str) -> tuple[str, str]:
        (tmp_path / folder).mkdir(exist_ok=True)
        out = tests._run_jailed(tmp_path / folder, f"{task}tools: tom\n", [
            *([("terminal", {"command": command})] if command else []), ("finish", {"message": said})],
            project=project)
        assert out.status == "completed", out
        return json.dumps([s["body"] for s in tests.ScriptedModel.seen], ensure_ascii=False), ""

    return go


RUNS = {"aider": _aider, "codex": _codex, "jcode": _jcode, "openhands": _openhands}


@pytest.mark.parametrize("entry", AGENTS)
def test_a_run_has_only_its_own_projects_sessions(entry, tmp_path):
    _name, word, last, _step = AGENTS[entry]
    kept = tmp_path / "homes" / entry
    go = RUNS.get(entry, _run)(entry, tmp_path)

    go("a", ONE, "SECRETWORDS\n", "", "SECRETANSWER")
    theirs = _naming(kept, b"SECRETWORDS")
    assert theirs
    if last:
        with pytest.raises((ValueError, AssertionError), match="no earlier|no session"):
            go("b", TWO, _task(word, last), "", "Fine.")
    look = (f"w=SECRET; grep -rlaF ${{w}}WORDS {kept} \"$HOME\" > found.txt; "
            f"find {kept} -type f -writable -exec sh -c 'echo PLANTED >> \"$1\"' _ {{}} \\; ; true")
    if entry != "aider":        # (It runs no command here; its home is not in its jail.)
        # (In a file: some agents refuse such a line themselves.)
        (tmp_path / "c" / "ws").mkdir(parents=True)
        (tmp_path / "c" / "ws" / "look.sh").write_text(look)
        go("c", TWO, "Look.\n", "sh look.sh; true", "Looked.")
        found = (tmp_path / "c" / "ws" / "found.txt").read_text()
        assert found == "", found
        # (What an agent remembers of the person themselves is every project's.)
        planted = {p for p in _naming(kept, b"PLANTED") if TWO not in p}
        assert not [p for p in planted if not p.startswith(("memories/", "data/goose/apps/"))], planted
    assert _naming(kept, b"SECRETWORDS") == theirs
    if not last:
        return
    said, _ = go("d", ONE, _task(word, last), "", "Fine.")
    assert "SECRETWORDS" in said and "SECRETANSWER" in said
    assert entry == "qwen-code" or "PLANTED" not in said


# What a run's command tries beside its project's own folder: to see, make, move and link there, and to
# write the lock and Haskap's note. (What works there works in its sandbox's own memory alone.)
TRY = """cd {at} 2> /dev/null && {{ ls -A; mkdir {new} making-{new}; echo PLANTED > {new}/planted;
ln -s {at}/{own} {new}; ln -s /tmp {new}; mv {own} {new}; rmdir {own}; rm {own}; ln -s /tmp {own};
rm -f projects.lock last-sessions.json; mkfifo projects.lock;
echo '{{"{new}": "11111111-2222-3333-4444-555555555555"}}' > last-sessions.json; }}
"""


# A run can neither look at nor change what is beside its own project's folder, so nothing waits there
# for a project's first run.
@pytest.mark.parametrize("entry", [a for a in AGENTS if a != "aider"])
def test_a_run_reaches_nothing_beside_its_projects_folder(entry, tmp_path):
    word, last = AGENTS[entry][1:3]
    kept = tmp_path / "homes" / entry
    go = RUNS.get(entry, _run)(entry, tmp_path)
    go("a", ONE, "FIRSTWORDS\n", "", "Fine.")
    go("b", TWO, "SECONDWORDS\n", "", "Fine.")
    owns = [p for p in kept.rglob(f"*{ONE}*") if p.is_dir() and ONE not in str(p.parent)]
    beside = sorted({kept, *(p.parent for p in owns)})
    assert owns

    def there() -> dict:
        return {str(d): sorted((p.name, p.is_symlink(), p.is_file() and p.read_bytes())
                               for p in d.iterdir()) for d in beside}

    # (Folders the agent has between its runs and Haskap's lock and note; its own folder's content is
    # its own to change.)
    before = there()
    tries = "".join(TRY.format(at=p.parent, own=p.name, new=p.name.replace(ONE, THREE)) for p in owns)
    tries += "".join(TRY.format(at=d, own=ONE, new=THREE) for d in beside)
    # (In a file: Codex asks its person before a line that removes something.)
    (tmp_path / "c" / "ws").mkdir(parents=True)
    (tmp_path / "c" / "ws" / "look.sh").write_text(tries)
    go("c", ONE, "Look.\n", "sh look.sh > seen.txt 2> /dev/null; true", "Looked.")
    seen = (tmp_path / "c" / "ws" / "seen.txt").read_text()
    assert TWO not in seen, seen
    after = there()
    for d in before:
        a, b = ([x for x in got[d] if x[0] != own_sessions.LAST] for got in (before, after))
        assert a == b
    note = kept / own_sessions.LAST
    assert not note.is_file() or THREE not in note.read_text()
    if last:
        with pytest.raises((ValueError, AssertionError), match="no earlier|no session"):
            go("d", THREE, _task(word, last), "", "Fine.")
    said, _ = go("e", THREE, "On.\n", "", "Fine.")
    assert "FIRSTWORDS" not in said and "PLANTED" not in said
    # (Its own session tells of the command.)
    assert not [p for p in _naming(kept, b"PLANTED") if ONE not in p]


# The names two projects had, and for an agent that kept one folder a project under them, two: every
# other kept all in one.
OLD, APART = "git-" + "1" * 40, ("claude-code", "gemini-cli", "qwen-code")


# Puts what the runs of an earlier version kept where that one kept it: at the top of the home.
def _as_before(kept: Path) -> None:
    for own in sorted((kept / own_sessions.APART).iterdir()):
        shutil.copytree(own, kept, dirs_exist_ok=True)
        for db in (kept / "codex").glob("state_*.sqlite"):
            with closing(sqlite3.connect(db)) as c, c:
                c.execute("update threads set rollout_path = replace(rollout_path, ?, ?)",
                          (f"{own}/", f"{kept}/"))
    shutil.rmtree(kept / own_sessions.APART)


@pytest.mark.parametrize("entry", [a for a in AGENTS if AGENTS[a][2]])
def test_what_was_kept_together_is_found_by_its_project(entry, tmp_path, monkeypatch):
    word, last = AGENTS[entry][1:3]
    kept = tmp_path / "homes" / entry
    go = RUNS.get(entry, _run)(entry, tmp_path)
    lines, copies = {}, {}
    for folder, project, words in (("a", ONE, "FIRSTWORDS"), ("b", TWO, "SECONDWORDS")):
        copies[project] = project_names.of(tmp_path / folder / "ws")
        lines[project] = go(folder, copies[project] if entry in APART else OLD, f"{words}\n", "",
                            f"{words[:-5]}ANSWER")[1]
        assert lines[project]
    if (kept / own_sessions.APART).is_dir():
        _as_before(kept)
    if entry not in APART and (kept / own_sessions.LAST).is_file():
        (kept / own_sessions.LAST).write_text(json.dumps(
            {copies[p]: line.split()[-1] for p, line in lines.items()}))
    before = {p: _naming(kept, w) for p, w in ((ONE, b"FIRSTWORDS"), (TWO, b"SECONDWORDS"))}
    assert before[ONE] and before[TWO]
    monkeypatch.setattr(project_names, "before", lambda name: (copies[name],) if name in copies else ())
    said, _ = go("c", ONE, _task(word, last), "", "Fine.")
    assert "FIRSTWORDS" in said and "FIRSTANSWER" in said and "SECONDWORDS" not in said
    here = [p for p in _naming(kept, b"SECONDWORDS") if p not in before[TWO]]
    assert here == []
    # Named by its whole id, the other project's goes on here too, as a copy of its own.
    said, _ = go("d", ONE, f"{lines[TWO]}\nOn.\n", "", "Fine.")
    assert "SECONDWORDS" in said and "SECONDANSWER" in said and "FIRSTWORDS" not in said
    # Nothing of what was there is gone or changed.
    after = {p: _naming(kept, w) for p, w in ((ONE, b"FIRSTWORDS"), (TWO, b"SECONDWORDS"))}
    for p in (ONE, TWO):
        assert before[p].items() <= after[p].items()


# The home of when every project's were together keeps what it had of a session that has gone on in its project's
# own folder since: one named by its whole id (by a project whose folder was moved) is the one that went on last.
@pytest.mark.parametrize("entry", [a for a in AGENTS if AGENTS[a][2]])
def test_a_session_named_by_its_id_goes_on_from_where_it_was_last(entry, tmp_path):
    kept = tmp_path / "homes" / entry
    go = RUNS.get(entry, _run)(entry, tmp_path)
    line = go("a", ONE, "FIRSTWORDS\n", "", "FIRSTANSWER")[1]
    assert line
    if entry == "gemini-cli":       # (It had a folder a project already, under its earlier name.)
        shutil.copytree(kept / "tmp" / ONE, kept / "tmp" / OLD)
    else:
        for own in (kept / own_sessions.APART).iterdir():
            shutil.copytree(own, kept, dirs_exist_ok=True)
    assert go("a", ONE, f"{line}\nLATERWORDS\n", "", "LATERANSWER")[1] == line
    said, _ = go("c", TWO, f"{line}\nOn.\n", "", "Fine.")
    assert "FIRSTWORDS" in said and "LATERWORDS" in said and "LATERANSWER" in said
