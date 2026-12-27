# tests/entries/test_roo_own_runs.py
# Purpose: Roo Code CLI's own runs (adapters/roo_cli_adapter/own_runs.py), the pinned program in
#   its real jail against a scripted stand-in of its model: its sessions are kept, and gone on with
#   in another working copy; the task's "roo:" lines; and its terminal on the run's page, where
#   every command is checked and none sees the run's grant.
# Used by: pytest (scripts/run_tests.py collects it). Skipped where bubblewrap cannot start a
#   sandbox here or Roo Code CLI (or, for its terminal, ttyd) is not installed.

from __future__ import annotations

import json
import shutil
import sys

import pytest

from adapters.roo_cli_adapter import own_runs, runner
from harness.entries import install, registry
from harness.runtime import toolchains
from tests.entries.test_run_entry import _bwrap_works
from tests.support import agent_runs, grant_probe

FOLDER = install.install_dir(registry.get("roo-cli"))
INSTALLED = (FOLDER / runner.ROO).is_file()
jailed = pytest.mark.skipif(not (sys.platform.startswith("linux") and _bwrap_works() and INSTALLED),
                            reason="Roo Code CLI is not installed here, or no sandbox")
RUN = {"via": agent_runs.OPENAI}


@pytest.fixture(autouse=True)
def _home(tmp_path, monkeypatch):
    agent_runs.homes_in(tmp_path / "homes", monkeypatch)


# Returns: The step that runs ``command``.
def _bash(command: str):
    return "execute_command", {"command": command, "cwd": None, "timeout": None}


# Returns: The step that ends the task with ``result`` (Roo Code takes no plain text as its end).
def _end(result: str = "Done."):
    return "attempt_completion", {"result": result}


# Returns: What request ``body`` holds after the last ``words``.
def _since(body: dict, words: str) -> str:
    return json.dumps(body["messages"]).rsplit(words, 1)[-1]


@jailed
def test_a_session_goes_on_in_another_copy(tmp_path):
    ws = tmp_path / "one" / "ws"
    ws.mkdir(parents=True)
    probe = f"{grant_probe.command()} > probe.txt"
    stand = agent_runs.Stand([_bash(probe), _bash("touch blocked.txt")], done=_end("FIRSTRUN"))
    out, checker = agent_runs.run("roo-cli", "change", tmp_path / "one", "FIRSTWORDS\n", stand, **RUN)
    assert out.status == "completed", out
    assert not (ws / "blocked.txt").exists() and checker.asked.count(probe) == 1
    assert grant_probe.found((ws / "probe.txt").read_text(encoding="utf-8")) == "none"
    sid = out.detail.split("roo: --session-id ")[1].split("`")[0]
    shutil.copytree(ws, tmp_path / "two" / "ws")
    shutil.rmtree(ws)

    def steps(body):
        return _end("SECONDRUN") if "HERE" in _since(body, "MOREWORDS") else \
            _bash("pwd > where.txt; echo HERE")

    where = tmp_path / "two" / "ws" / "where.txt"
    for line in ("--continue", f"--session-id {sid}"):
        stand = agent_runs.Stand(steps)
        out, _ = agent_runs.run("roo-cli", "change", tmp_path / "two", f"roo: {line}\nMOREWORDS\n",
                                stand, **RUN)
        assert out.status == "completed" and sid in out.detail, out
        assert [w for w in ("FIRSTWORDS", "FIRSTRUN", "MOREWORDS") if w not in stand.said()] == []
        assert where.read_text().strip() == str(tmp_path / "two" / "ws")
        where.unlink()
    with pytest.raises(ValueError, match="no session"):
        agent_runs.run("roo-cli", "change", tmp_path / "two",
                       "roo: --session-id 00000000-0000-0000-0000-000000000000\nMORE\n", stand, **RUN)


# Returns: The step that asks ``question``, with two answers it suggests.
def _asks(question: str):
    return "ask_followup_question", {"question": question, "follow_up": [
        {"text": "ANSWERONE", "mode": None}, {"text": "ANSWERTWO", "mode": None}]}


@jailed
def test_its_questions_go_to_the_person(tmp_path, monkeypatch):
    stand = agent_runs.Stand([_asks("Which colour?"), _asks("Which size?")], done=_end())
    out, checker = agent_runs.run("roo-cli", "change", tmp_path, "Go.\n", stand,
                                  answers=["ANSWERTWO", "My own words"], **RUN)
    assert out.status == "completed", out
    assert [q["question"] for q in checker.questions] == ["Which colour?", "Which size?"]
    assert [c["label"] for c in checker.questions[0]["choices"]] == ["ANSWERONE", "ANSWERTWO"]
    said = _since(stand.seen[-1], "Which colour?")
    assert "ANSWERTWO" in said and "My own words" in said
    # With no answer it takes the first one it suggests, as Roo Code does by itself.
    monkeypatch.setenv("HASKAP_ENTRY_QUESTION_MAX_S", "2")
    stand = agent_runs.Stand([_asks("Which colour?")], done=_end())
    out, _ = agent_runs.run("roo-cli", "change", tmp_path, "Go.\n", stand, **RUN)
    assert out.status == "completed", out
    results = [m for m in stand.seen[-1]["messages"] if m["role"] == "tool"]
    assert "ANSWERONE" in json.dumps(results)


@jailed
def test_its_options(tmp_path):
    stand = agent_runs.Stand(done=_end())
    out, _ = agent_runs.run("roo-cli", "change", tmp_path,
                            "roo: --mode ask -r high\nGo.\n", stand, **RUN)
    assert out.status == "completed", out
    assert "execute_command" not in json.dumps(stand.seen[-1]["tools"])
    stand = agent_runs.Stand(done=_end())
    out, _ = agent_runs.run("roo-cli", "change", tmp_path, "Go.\n", stand, **RUN)
    assert "execute_command" in json.dumps(stand.seen[-1]["tools"])


@jailed
@pytest.mark.skipif(toolchains.ttyd() is None, reason="the terminal's page (ttyd) is not fetched here")
def test_its_terminal(tmp_path):
    ws = tmp_path / "ws"
    ws.mkdir()
    # (A script: the terminal shows the whole command it asks about.)
    (ws / "probe.sh").write_text(f"echo typed > typed.txt; {grant_probe.command()} > probe.txt\n")
    stand = agent_runs.Stand([
        _bash("sh probe.sh"),
        _bash("touch blocked.txt")], done=_end("FIRSTANSWER"))
    with agent_runs.terminal("roo-cli", tmp_path, "roo: --require-approval\nWrite typed.txt.\n",
                             stand, **RUN) as (s, page, checker):
        s.expect("Press Y to approve", 90)
        assert not (ws / "typed.txt").exists(), "it did not ask"
        for _command in range(2):
            mark = len(s.drawn)
            s.type("y")
            s.rest(5)
        s.expect("Roo said:", 30, mark)
        _leave(s)
    assert page.outcome.status == "completed", page.outcome
    assert (ws / "typed.txt").read_text() == "typed\n" and not (ws / "blocked.txt").exists()
    assert "touch blocked.txt" in checker.asked
    assert grant_probe.found((ws / "probe.txt").read_text(encoding="utf-8")) == "none"
    assert "roo: --session-id " in page.outcome.detail
    # The next terminal goes on with it, and so does the next run.
    stand = agent_runs.Stand(done=_end())
    with agent_runs.terminal("roo-cli", tmp_path, "roo: --continue\n", stand, **RUN) as (
            s, page, checker):
        s.expect("Write typed.txt.", 60)
        s.rest(1.5)
        s.enter("SECONDWORDS")
        s.rest(5)
        _leave(s)
    assert "SECONDWORDS" in stand.said() and "Write typed.txt." in stand.said()
    stand = agent_runs.Stand(done=_end())
    out, _ = agent_runs.run("roo-cli", "change", tmp_path, "roo: --continue\nMore.\n", stand, **RUN)
    assert out.status == "completed" and "SECONDWORDS" in stand.said(), out


# Leaves the terminal ``s`` as its own help says: Ctrl+C twice.
def _leave(s) -> None:
    s.type(b"\x03")
    s.rest(0.5)
    s.type(b"\x03")
    assert s.ended(), agent_runs.letters(s.drawn)[-800:]


@pytest.mark.parametrize("line, terminal, why", [
    ("--model a/b", False, "chosen in Haskap"), ("--ephemeral", True, "keeps its tasks"),
    ("--require-approval", False, "only in its terminal"), ("--terminal-shell sh", True, "checks it"),
    ("--continue --session-id last", False, "not both"), ("--mark x", False, "does not know")])
def test_an_option_that_is_not_given_says_why(line, terminal, why):
    with pytest.raises(ValueError, match=why):
        own_runs.read(f"roo: {line}\nGo.\n", terminal)


# Every option of the pinned version is given, or refused with a reason.
@pytest.mark.skipif(not INSTALLED, reason="Roo Code CLI is not installed here")
def test_every_option_of_the_pinned_version_is_known():
    known = {*own_runs.VALUED, *own_runs.ALONE, *own_runs.REFUSED, "--help", "--version"}
    listed = agent_runs.options(str(FOLDER / runner.NODE), str(FOLDER / runner.ROO))
    assert listed and listed - known == set()
