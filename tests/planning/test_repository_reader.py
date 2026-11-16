# tests/planning/test_repository_reader.py
# Purpose: Checks the Task Planner's repository reading: code search and git history among its read-only tools, and the repository reader it sends through Haskap's delegation to read in a conversation of its own, counted in the conversation's requests and spending and bounded per call and per turn.
# Used by: pytest (scripts/run_tests.py collects it).
#
# Every turn goes through the real spec.metered_run, spec.advance, the SDK and the egress proxy
# to the Kimi Platform stand-in (tests/support/kimi_standin.py), whose script answers the Task
# Planner and the reader apart by the reader's instructions. The repository is a git repository
# made in the test's own folder; the developer tools run confined as in a run. No live request
# is made.

from __future__ import annotations

import asyncio
import json
import subprocess
from pathlib import Path

import pytest

from harness.agents import repository_reader
from harness.agents import spec as spec_mod
from harness.agents.schemas import SpecOut
from harness.decide import spec_session
from harness.models import Role

ROOT = Path(__file__).resolve().parents[2]
CONFIG = ROOT / "config/pipeline.yaml"
QUESTION = "Where is the request timeout set, and when did it change?"
FINDING = "app.py:2 sets TIMEOUT = 30 (commit 'Raise the timeout')"


# A git repository with app.py (two commits) and a conversation on the Kimi Platform with an
# allowance; the configuration with its runs folder.
@pytest.fixture
def w(tmp_path, config):
    repo = tmp_path / "repo"
    repo.mkdir()
    env = {"GIT_AUTHOR_NAME": "t", "GIT_AUTHOR_EMAIL": "t@example.invalid",
           "GIT_COMMITTER_NAME": "t", "GIT_COMMITTER_EMAIL": "t@example.invalid",
           "HOME": str(tmp_path), "PATH": "/usr/bin:/bin"}

    def git(*a):
        subprocess.run(["git", *a], cwd=repo, env=env, check=True, capture_output=True)

    git("init", "-q", "-b", "main")
    (repo / "app.py").write_text("import os\nTIMEOUT = 5\n")
    git("add", ".")
    git("commit", "-q", "-m", "First")
    (repo / "app.py").write_text("import os\nTIMEOUT = 30\n")
    git("commit", "-q", "-am", "Raise the timeout")
    tickets = tmp_path / "tickets"
    s = spec_session.Session(session_id=spec_session.new_session_id(),
                             objective="Make the request timeout configurable",
                             planner={"model": "kimi/kimi-k3", "route": "kimi",
                                      "chain": [{"route": "kimi", "model": "kimi/kimi-k3"}],
                                      "allowance_usd": 0.5, "paid_backups_approved_usd": 0.5})
    spec_session.append(s, "human", s.objective)
    spec_session.save(s, tickets)
    cfg = config.model_copy(update={"repo_path": repo, "runs_root": tmp_path / "runs"})
    return type("W", (), {"tickets": tickets, "s": s, "config": cfg, "runs": tmp_path / "runs",
                          "repo": repo})


# Returns: The tool results the request carries (role "tool" messages), in order.
def _results(body: dict) -> list[str]:
    return [json.dumps(m.get("content")) for m in body.get("messages") or [] if m.get("role") == "tool"]


# Returns: Whether the request is the repository reader's (its instructions are in it).
def _reader(body: dict) -> bool:
    return "REPOSITORY READER" in json.dumps((body.get("messages") or [])[:2])


# Takes one Task Planner turn through metered_run with the Kimi stand-in answering by script
# (script(body, sent) -> reply; sent: the requests so far).
# Returns: (the session after the turn, every request sent, the stand-in's server).
def _turn(w, monkeypatch, script):
    from harness.runtime import credentials
    from harness.runtime import proxy as proxy_mod
    from harness.subscription import request_limit
    from tests.support import kimi_standin
    from tests.support.planner_world import connected

    request_limit.reset()
    connected(monkeypatch, "kimi")
    srv = kimi_standin.start()
    sent: list[dict] = []

    # Answers each request by the test's script.
    def answer(body):
        sent.append(body)
        return script(body, sent)

    srv.script = answer
    try:
        monkeypatch.setitem(proxy_mod.UPSTREAM, "kimi", srv.base + "/v1")
        monkeypatch.setitem(credentials._SECRETS, "KIMI_API_KEY", kimi_standin.PLATFORM_KEY)
        s = spec_session.load(w.tickets, w.s.session_id)

        # Advances the session by one planner turn under the metered run.
        async def drive(tracer, ledger):
            return await spec_mod.advance(session=s, config=w.config, config_path=CONFIG,
                                          tickets_root=w.tickets, tracer=tracer, ledger=ledger)

        asyncio.run(spec_mod.metered_run(session=s, run_id="run-read", config=w.config,
                                         config_path=CONFIG, tickets_root=w.tickets, drive=drive))
    finally:
        srv.shutdown()
        request_limit.reset()
    return spec_session.load(w.tickets, w.s.session_id), sent


# Returns: The Task Planner's question for the person, as its finish call.
def _ask() -> dict:
    return {"tool_call": ("finish", {"message": "asked", "ready": False,
                                     "reply": "Which default should the timeout keep?"})}


# Returns: The names of the tools a request offered.
def _tools(body: dict) -> set[str]:
    return {t["function"]["name"] for t in body.get("tools") or []}


# The Task Planner is built with code search and git history beside its file viewer, and with
# no terminal, no test runner and no file editor that writes (its document reader, for
# attached files, reads only); Designer's agent has none of them.
def test_the_planner_holds_code_search_and_git_history_read_only(monkeypatch):
    from pydantic import BaseModel

    from harness.agents.roles import build_agent
    from harness.catalog import enforcement
    from harness.config import ModelSpec
    from harness.subscription.plan_role import _placeholder_llm

    class Out(BaseModel):
        answer: str

    spec = ModelSpec(model="kimi/kimi-k3", api_key_env="KIMI_API_KEY")
    names = {t.name for t in build_agent(role=Role.SPEC, spec=spec, response_schema=SpecOut,
                                         usage_id="t", llm=_placeholder_llm()).tools}
    assert {"HaskapCodeSearchTool", "HaskapGitHistoryTool", "HaskapFileEditorTool"} <= names
    assert not names & {"TerminalTool", "HaskapTestRunTool"}
    assert {"code_search", "git_history"} <= enforcement.EXECUTORS["conversation.spec"].tools
    designer = {t.name for t in build_agent(role=Role.SYNTHESIZER, spec=spec, response_schema=Out,
                                            usage_id="t", llm=_placeholder_llm()).tools}
    assert not designer & {"HaskapCodeSearchTool", "HaskapGitHistoryTool"}


# A turn: the planner searches the code itself, then sends the reader with a question; the
# reader, in its own conversation (the planner's messages are not in it), searches and reads the
# history with its own tools (no terminal, no editor that writes, no web, no delegate) and answers
# with findings and a file:line reference, which reach the planner's next request; every request
# is counted in the conversation's ledger and the turn's spending; Activity and Troubleshooting
# name it in plain words.
def test_the_planner_sends_a_reader_that_reads_in_its_own_conversation(w, monkeypatch):
    from harness.subscription import planning_requests
    from harness.ui import run_troubleshooting as ts

    seen: dict = {}

    # The planner: search, send the reader, then ask the person. The reader: search, history,
    # then its findings.
    def script(body, sent):
        done = _results(body)
        if _reader(body):
            seen.setdefault("reader", body)
            if not done:
                return {"tool_call": ("code_search", {"query": "TIMEOUT", "literal": True})}
            if len(done) == 1:
                seen["search"] = done[0]
                return {"tool_call": ("git_history", {"op": "log", "path": "app.py"})}
            seen["history"] = done[1]
            return {"tool_call": ("finish", {"message": "done", "report": "Set in app.py.",
                                             "findings": [FINDING]})}
        seen.setdefault("planner", body)
        if not done:
            return {"tool_call": ("code_search", {"query": "TIMEOUT", "literal": True})}
        if len(done) == 1:
            return {"tool_call": ("delegate", {"operation": "assign", "task": QUESTION,
                                               "expected_output": "Findings with file:line."})}
        seen["back"] = done[1]
        return _ask()

    done, sent = _turn(w, monkeypatch, script)
    assert done.turns[-1].text == "Which default should the timeout keep?", done.turns[-1]
    assert len(sent) == 6 and sum(_reader(b) for b in sent) == 3
    planner, reader = seen["planner"], seen["reader"]
    assert {"code_search", "git_history", "delegate"} <= _tools(planner)
    assert _tools(reader) >= {"code_search", "git_history", "finish"}
    assert not _tools(reader) & {"terminal", "delegate", "web_search", "fetch_url", "run_tests"}
    assert done.objective not in json.dumps(reader["messages"]), "the planner's conversation"
    assert QUESTION in json.dumps(reader["messages"])
    assert "app.py" in seen["search"] and "Raise the timeout" in seen["history"]
    assert FINDING in seen["back"], "the findings reach the planner"
    assert planning_requests.usage(w.tickets, w.s.session_id)["used"] == 6
    proxied = [json.loads(x) for x in (w.runs / "run-read" / "proxy.jsonl").read_text().splitlines()]
    helper = [r for r in proxied if r["role"] == "helper"]
    assert len(helper) == 3 and sum(r["calculated_usd"] for r in helper) > 0
    assert done.spend_usd == pytest.approx(sum(r["calculated_usd"] for r in proxied))
    lines = repository_reader.turn_lines(w.runs / "run-read")
    assert [(x["question"], x["status"], x["findings"]) for x in lines] == [(QUESTION, "done", 1)]
    assert lines[0]["line"] == "It answered with 1 finding."
    assert (lines[0]["route"], lines[0]["model"]) == ("kimi", "kimi/kimi-k3")
    brief = ts.run_brief(w.runs / "run-read")
    assert brief["repository_readers"][0]["question"] == QUESTION
    hooks = (w.runs / "run-read" / "hooks.jsonl").read_text()
    assert "HaskapGitHistoryTool" in hooks or "git_history" in hooks


# A direct question about the repository is answered in the conversation: the Task Planner's
# instructions say to answer it here with its reading tools rather than propose a run, and the
# request offers those tools (code search, git history, the repository reader); its answer
# (ready false, citing file:line and the commit) is the turn's reply, and the conversation has no
# ready task, so the page shows no Proposed plan card (index.html planCardDue).
def test_a_question_about_the_repository_is_answered_in_chat(w, monkeypatch):
    answer = ("TIMEOUT is set in app.py:2 (30 seconds). It last changed in the commit "
              "'Raise the timeout', from 5.")
    s = spec_session.load(w.tickets, w.s.session_id)
    s.objective, s.turns = QUESTION, []
    spec_session.append(s, "human", QUESTION)
    spec_session.save(s, w.tickets)

    # The planner reads (search, then history), then answers in its reply with no ticket.
    def script(body, sent):
        done = _results(body)
        if not done:
            return {"tool_call": ("code_search", {"query": "TIMEOUT", "literal": True})}
        if len(done) == 1:
            return {"tool_call": ("git_history", {"op": "log", "path": "app.py"})}
        return {"tool_call": ("finish", {"message": "answered", "ready": False, "reply": answer})}

    done, sent = _turn(w, monkeypatch, script)
    first = sent[0]
    system = first["messages"][0]["content"]
    said = " ".join(" ".join(x.get("text", "") for x in system).split() if isinstance(system, list)
                    else str(system).split())
    assert "Answer a question here, in this conversation" in said
    assert "Never propose a run to answer a question that reading the repository answers" in said
    assert {"code_search", "git_history", "delegate"} <= _tools(first)
    assert QUESTION in json.dumps(first["messages"])
    assert done.turns[-1].who == "spec" and done.turns[-1].text == answer, done.turns[-1]
    assert done.status != "ready" and not done.ticket_path, (done.status, done.ticket_path)


# A reader is bounded: its own call stops at the reader's request bound, and a turn sends at
# most PER_TURN readers; one more is refused with the plain sentence and nothing is sent for it.
def test_readers_are_bounded_per_call_and_per_turn(w, monkeypatch):
    from harness.runtime.agent_profiles import SYSTEM_HELPERS

    bound = SYSTEM_HELPERS[repository_reader.PROFILE][2]
    back: list[str] = []

    # The planner sends three readers one after another; each reader searches forever.
    def script(body, sent):
        done = _results(body)
        if _reader(body):
            return {"tool_call": ("code_search", {"query": f"TIMEOUT{len(done)}", "literal": True})}
        if len(done) < repository_reader.PER_TURN + 1:
            if done:
                back.append(done[-1])
            return {"tool_call": ("delegate", {"operation": "assign",
                                               "task": f"Question {len(done) + 1}"})}
        back.append(done[-1])
        return _ask()

    _done, sent = _turn(w, monkeypatch, script)
    readers = [b for b in sent if _reader(b)]
    assert len(readers) <= repository_reader.PER_TURN * (bound + 1)
    lines = repository_reader.turn_lines(w.runs / "run-read")
    assert [x["status"] for x in lines][-1] == "refused"
    assert lines[0]["line"] == "It ended without an answer (no answer)."
    assert len([x for x in lines if x["status"] != "refused"]) == repository_reader.PER_TURN
    assert repository_reader.LIMIT_REFUSAL in back[-1]
    assert lines[-1]["line"] == "Not sent: " + repository_reader.LIMIT_REFUSAL
    per = {}
    for b in readers:
        q = next(m for m in json.dumps(b["messages"]).split("Question ")[1:2])
        per[q[:1]] = per.get(q[:1], 0) + 1
    assert per == {"1": bound, "2": bound}, per


# A conversation without requests to spare for one reader's bound and a planner call gets no
# reader.
def test_no_reader_without_requests_to_spare(tmp_path):
    assert repository_reader.tree_for(tmp_path, None, requests_left=3) is None
    assert repository_reader.tree_for(tmp_path, None, requests_left=200) is not None
