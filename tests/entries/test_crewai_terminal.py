# tests/entries/test_crewai_terminal.py
# Purpose: What of crewAI is not a kickoff of one crew or flow, on the real, pinned crewAI in its
#   jail against a scripted model: a standalone agent (one answer, and a chat on the run's page), a
#   conversational flow, one of several flows, crewAI's own command line for a "command:" line, and
#   its terminal: a crew run on its own screen, a chat with it, its other screens, a new project it
#   creates; a project's file given with the task; and that a CrewAI AMP command is refused in words.
# Used by: pytest (scripts/run_tests.py collects it). The jailed runs are skipped where the entry is
#   not installed or bubblewrap cannot start a sandbox; the terminal's where ttyd is not.

from __future__ import annotations

import json
import sys

import pytest

from harness.runtime import toolchains
from tests.entries.test_crewai_adapter import FLOW, FLOW_FILES, json_crew
from tests.support import crewai_world as cw

jailed = pytest.mark.skipif(not cw.ready(), reason="crewAI is not installed here, or no sandbox")
screen = pytest.mark.skipif(
    not cw.ready() or not sys.platform.startswith("linux") or toolchains.ttyd() is None,
    reason="crewAI or ttyd is not installed here, or no sandbox")

AGENT = {"pyproject.toml": '[project]\nname = "ag"\nversion = "0.1"\n[tool.crewai]\n'
         'type = "agent"\ndefinition = "agent.json"\n',
         "agent.json": json.dumps({"role": "Gardener", "goal": "g", "backstory": "b",
                                    "llm": "openai/gpt-4o"})}
CHAT_FLOW = '''
from crewai.flow import Flow
from crewai.flow.conversational import ConversationConfig


@ConversationConfig(llm="openai/gpt-4o", system_prompt="You talk about berries.")
class Talk(Flow):
    pass


def kickoff():
    Talk().chat()
'''


# A model that says how many of the person's messages it has seen.
def counting(body, n):
    said = [m for m in body["messages"] if m["role"] == "user"]
    return cw.say(f"ANSWER{len(said)}")


@jailed
def test_a_standalone_agent_answers_and_talks_on(tmp_path, monkeypatch):
    r = cw.run(tmp_path, monkeypatch, "run", "When to prune?", counting, files=AGENT)
    assert r.outcome.status == "completed", (r.outcome, r.record)
    assert r.record["kind"] == "agent"
    assert "ANSWER" in (r.out / "result.md").read_text(encoding="utf-8")
    assert {b["model"] for b in r.chats} == {"gpt-4.1-mini"}
    assert "When to prune?" in cw.text_of(r.chats[0]) and "Gardener" in cw.text_of(r.chats[0])
    with cw.person(tmp_path, "And to pick?", "End the chat") as asked:
        r = cw.run(tmp_path, monkeypatch, "run", "chat: on\nWhen to prune?", counting, files=AGENT)
    assert r.outcome.status == "completed", (r.outcome, r.record)
    text = (r.out / "result.md").read_text(encoding="utf-8")
    assert text.count("**You:**") == 2 and "**You:** And to pick?" in text, text
    assert len(asked) == 2 and "ANSWER" in asked[0], asked
    # The second turn was given the first.
    assert "When to prune?" in cw.text_of(r.chats[-1])


@jailed
def test_a_conversational_flow_takes_the_task_as_its_message(tmp_path, monkeypatch):
    files = {**FLOW_FILES, "src/fl/main.py": CHAT_FLOW}
    r = cw.run(tmp_path, monkeypatch, "run", "When to prune?", counting, files=files)
    assert r.outcome.status == "completed", (r.outcome, r.record)
    assert "ANSWER" in (r.out / "result.md").read_text(encoding="utf-8")
    assert any("You talk about berries." in cw.text_of(b) for b in r.chats)


@jailed
def test_one_of_several_flows_and_its_own_command_line(tmp_path, monkeypatch):
    files = {**FLOW_FILES, "src/fl/main.py": FLOW + (
        "\nclass Other(Flow):\n    @start()\n    def a(self): return 'the other flow'\n")}
    r = cw.run(tmp_path, monkeypatch, "run", "flow: Other\nx", counting, files=files)
    assert r.outcome.status == "completed" and not r.chats, (r.outcome, r.record)
    assert (r.out / "result.md").read_text(encoding="utf-8") == "the other flow\n"
    r = cw.run(tmp_path, monkeypatch, "run", "command: checkpoint list", counting,
               files=json_crew())
    assert r.outcome.status == "completed", (r.outcome, r.record)
    assert "checkpoint" in (r.out / "result.md").read_text(encoding="utf-8").lower()
    r = cw.run(tmp_path, monkeypatch, "run", "command: tool publish x", counting,
               files=json_crew())
    assert r.outcome.status == "failed" and "CrewAI AMP" in r.outcome.detail, r.outcome


# A file of the project given with the task reaches the model: a text's words, a picture itself
# or the tool that reads it.
@jailed
def test_a_file_is_given_with_the_task(tmp_path, monkeypatch):
    files = {**AGENT, "notes/plan.txt": "PRUNEINMARCH"}

    def script(body, n):
        tools = [t["function"]["name"] for t in body.get("tools") or ()]
        if "PRUNEINMARCH" not in cw.text_of(body) and tools:
            return cw.call((tools[0], {"file_name": "plan"}))
        return cw.say("It says when.")

    r = cw.run(tmp_path, monkeypatch, "run", "files: notes/plan.txt\nWhen to prune?", script,
               files=files)
    assert r.outcome.status == "completed", (r.outcome, r.record)
    assert "PRUNEINMARCH" in cw.text_of(r.chats[-1]), r.chats[-1]
    with pytest.raises(ValueError, match="there is no file '../x.txt'"):
        cw.run(tmp_path, monkeypatch, "run", "files: ../x.txt\nWhy?", script, files=files)


# Its terminal: `run` opens crewAI's own run screen, `chat` talks with the crew, `create` makes a
# project that is kept, and its AMP commands say why not.
@screen
def test_its_terminal_runs_its_own_screens(tmp_path, monkeypatch):
    from adapters._shared import terminal
    from harness.entries import homes
    from tests.support import preview_run
    from tests.support.terminal_talk import talk

    monkeypatch.setattr(homes, "home", lambda entry_id: tmp_path / "home" / entry_id)

    def script(body, n):
        text = cw.text_of(body)
        if "CrewAI platform" in text or "description" in text and "15 words" in text:
            return cw.say("CHATANSWER")
        return cw.say("CREWANSWER")

    srv, seen = cw.serve(script)
    srv.shutdown()
    files = {"pyproject.toml": '[project]\nname = "mine"\nversion = "0.1"\n[tool.crewai]\n'
             'type = "crew"\ndefinition = "crew.jsonc"\n', **json_crew(chat_llm="openai/gpt-4o")}
    for rel, text in files.items():
        p = tmp_path / "ws" / rel
        p.parent.mkdir(parents=True, exist_ok=True)
        p.write_text(text, encoding="utf-8")
    with preview_run.serving("crewai", "terminal", tmp_path, "command: version\n", terminal.PORT,
                             model=srv.RequestHandlerClass) as page:
        assert terminal.PORT in page.ports
        drawn = talk(page, terminal.PORT, (
            (b"1.15.45", b""), (b"crewai> ", b"login\r"),
            (b"CrewAI AMP", b""), (b"crewai> ", b"checkpoint list\r"), (b"crewai> ", b"run\r"),
            (b"current_year", b"2026\r"), (b"topic", b"berries\r"), (b"CREWANSWER", b"q"),
            (b"crewai> ", b"create crew berry --classic --skip-provider\r"),
            (b"Run it now?", b"n\r"),
            (b"crewai> ", b"chat\r"), (b"CHATANSWER", b""), (b"(type your", b"hello there\r\r"),
            (b"CHATANSWER", b""), (b"(type your", b"\x03"), (b"crewai> ", b"exit\r")))
        assert b"crewai> " in drawn
        page.run.join(60)
        assert not page.run.is_alive()
    assert page.outcome.status == "completed", page.outcome
    record = json.loads(next(tmp_path.rglob("run.json")).read_text(encoding="utf-8"))
    assert record["kind"] == "terminal" and "run" in record["commands"], record
    assert any("berry" in m for m in record["made"]), record
    assert "terminal was closed" in page.outcome.detail, page.outcome
    assert all("hx-" in s["auth"] for s in seen)
