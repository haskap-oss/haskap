# tests/subscriptions/test_planner_search_runtime.py
# Purpose: Checks the Task Planner's web search on its own runtime: a conversation turn
#   on the Claude subscription through the production path (spec.metered_run and
#   spec.advance) with the pinned Claude Code.
# Used by: pytest (scripts/run_tests.py collects it).
# Runs against a local stand-in of Anthropic; nothing reaches a provider. Auto on a
# "latest version" request offers Claude Code's own WebSearch, asked of Haskap before it
# is sent; the search is on the turn's own record with the planner's role, within the
# conversation's limit, and the page the answer cited goes into the task's notes. Auto
# on a refactor offers no search.

from __future__ import annotations

import asyncio
import json
from pathlib import Path

import pytest

from harness.agents import chain as chain_mod
from harness.agents import spec as spec_mod
from harness.config import load_config
from harness.decide import spec_session, ticket_doc
from harness.research import planner_search as ps
from harness.runtime import confine
from harness.runtime import search_settings as ss
from tests.support.claude_standin import (
    ClaudeWorld,
    answer_schema,
    needs_claude_code,
    web_search_answer,
)
from tests.support.plan_standin import fill
from tests.support.policy_lift import lift_claude_relay  # noqa: F401
from tests.support.team_world import CLAUDE2

ROOT = Path(__file__).resolve().parents[2]
CONFIG = ROOT / "config/pipeline.yaml"
pytestmark = [pytest.mark.toolchain,
              pytest.mark.skipif(confine.abi() < 1, reason="no Landlock on this kernel")]
QUERY = "httpx latest release"
PYPI = "https://pypi.org/project/httpx/"
OTHER = "https://example.org/httpx-mirror"
LATEST = "Which is the latest version of httpx? Pin it in requirements.txt."
REFACTOR = "Refactor src/export.py: split export() into two smaller functions."
TICKET = {"id": "T-1", "problem": "requirements.txt pins httpx 0.27; pin the latest release.",
          "expected_files": ["requirements.txt"],
          "definition_of_done": "1. requirements.txt pins httpx==0.28.1.",
          "acceptance_criteria": ["requirements.txt pins httpx==0.28.1"],
          "new_files": [], "new_symbols": [], "external_names": []}
SETUP = {"stack": ["implement", "independent-review"], "builders": 1, "rounds": 1,
         "delegation": False, "verification": ["requirements.txt pins httpx==0.28.1"],
         "explanation": "A one-line pin."}


# Function-scoped fixture: a stand-in Anthropic signed in through Claude Code with
# scratch state and config folders and no search settings; cancels the sign-in and
# closes it afterwards.
@pytest.fixture
def claude(tmp_path, monkeypatch):
    from harness.subscription import claude_signin

    w = ClaudeWorld(tmp_path / "world")
    for k, v in w.env().items():
        monkeypatch.setenv(k, v)
    monkeypatch.setenv("XDG_STATE_HOME", str(tmp_path / "state"))
    monkeypatch.setenv("XDG_CONFIG_HOME", str(tmp_path / "cfg"))
    monkeypatch.delenv(ss.ENV, raising=False)
    monkeypatch.delenv(ps.SEARCHED_ENV, raising=False)
    monkeypatch.setenv("HASKAP_CLAUDE_CODE_HOME", str(tmp_path / "claude-code"))
    monkeypatch.setenv("HASKAP_LOCAL_ONLY", "1")
    view = claude_signin.start()
    claude_signin.submit(w.approve(view["url"]))
    yield w
    claude_signin.cancel()
    w.close()


# Runs one planner conversation turn on objective in a scratch repository, with prior
# earlier searches recorded against the conversation.
# Returns: The saved session, the tool names offered per request, the search side
# requests, and the turn's research.jsonl rows.
def _turn(claude, tmp_path, monkeypatch, objective, *, prior=0):
    from tests.support import team_world as tw

    offered: list = []
    searched: list = []

    # Stand-in Anthropic reply: answers search side requests, records the offered tools,
    # calls WebSearch once when offered, then returns a filled planner answer.
    def answer(body, n):
        tools = body.get("tools") or []
        if any(str(t.get("type") or "").startswith("web_search") for t in tools):
            searched.append(body)
            return web_search_answer(QUERY, [{"title": "httpx · PyPI", "url": PYPI},
                                             {"title": "a mirror", "url": OTHER}],
                                     "httpx 0.28.1 is the latest release.", cited=[PYPI])
        names = [t.get("name") for t in tools]
        offered.append(names)
        acted = any(isinstance(m.get("content"), list) and any(
            isinstance(b, dict) and b.get("type") == "tool_result" for b in m["content"])
            for m in body.get("messages") or [])
        if "WebSearch" in names and not acted:
            return {"tool": "WebSearch", "input": {"query": QUERY}}
        return {"structured": fill({"message": "done", "ready": True,
                                    "reply": "The task is written.", "ticket": TICKET,
                                    "setup": SETUP, "refusal": "",
                                    "notes": f"httpx 0.28.1 is the latest release ({PYPI})."},
                                   answer_schema(body))}

    claude.reply = answer
    rts = tw.routes(monkeypatch, connected=("claude-code",))
    monkeypatch.setattr(chain_mod, "routes_now", lambda: rts)
    repo = tmp_path / "repo"
    (repo / "src").mkdir(parents=True)
    (repo / "requirements.txt").write_text("httpx==0.27.0\n")
    (repo / "src" / "export.py").write_text("def export(rows):\n    return rows\n")
    tickets = tmp_path / "tickets"
    runs = tmp_path / "runs"
    s = spec_session.Session(session_id=spec_session.new_session_id(), objective=objective,
                             repo_path=str(repo),
                             planner={"model": CLAUDE2, "route": "claude-code",
                                      "chain": [{"route": "claude-code", "model": CLAUDE2}]})
    spec_session.append(s, "human", objective)
    if prior:
        (runs / "earlier").mkdir(parents=True)
        (runs / "earlier" / "research.jsonl").write_text("".join(
            json.dumps({"kind": "search", "agent": "spec", "query": f"q{i}", "results": []})
            + "\n" for i in range(prior)))
        s.run_ids.append("earlier")
    spec_session.save(s, tickets)
    cfg = load_config(CONFIG).model_copy(update={"repo_path": repo, "runs_root": runs})

    # Advances the planner session under the metered run's tracer and ledger.
    async def drive(tracer, ledger):
        return await spec_mod.advance(session=s, config=cfg, config_path=CONFIG,
                                      tickets_root=tickets, tracer=tracer, ledger=ledger)

    asyncio.run(spec_mod.metered_run(session=s, run_id="spec-turn", config=cfg,
                                     config_path=CONFIG, tickets_root=tickets, drive=drive))
    done = spec_session.load(tickets, s.session_id)
    f = runs / "spec-turn" / "research.jsonl"
    rows = [json.loads(x) for x in f.read_text().splitlines()] if f.exists() else []
    return done, offered, searched, rows


# Checks that a "latest version" request is offered WebSearch and fetch_url, searches
# once, records the search and its citation, and puts only the cited page in the notes.
@pytest.mark.usefixtures("web_search_on")
@needs_claude_code()
def test_auto_on_a_latest_version_request_searches_with_claude_codes_own_tool(
        claude, tmp_path, monkeypatch):
    s, offered, searched, rows = _turn(claude, tmp_path, monkeypatch, LATEST)
    assert s.status == "ready", (s.status, s.problems)
    assert "WebSearch" in offered[0] and "mcp__haskap__fetch_url" in offered[0], offered[0]
    assert "mcp__haskap__web_search" not in offered[0]
    assert len(searched) == 1
    [row] = [r for r in rows if r["kind"] == "search"]
    assert (row["agent"], row["role"], row["via"], row["connection"], row["query"]) == (
        "spec", "spec", "own", "claude-code", QUERY)
    # Claude Code keeps no citation objects: the page the planner's answer
    # names is its citation, derived from the answer and kept with the
    # conversation.
    assert [r["citations"] for r in rows if r["kind"] == "citations"] == [[PYPI]]
    assert [w["url"] for w in s.web_sources] == [PYPI]
    assert ps.turn_lines(tmp_path / "runs" / "spec-turn")[0]["results"] == 2
    notes = ticket_doc.parse(Path(s.ticket_path).read_text())[0].notes
    assert PYPI in notes and OTHER not in notes


# Checks that a refactor request is offered no search or fetch tool and records nothing.
@needs_claude_code()
def test_auto_on_a_refactor_request_offers_claude_code_no_search(claude, tmp_path, monkeypatch):
    _s, offered, searched, rows = _turn(claude, tmp_path, monkeypatch, REFACTOR)
    assert offered and not any("WebSearch" in o or "mcp__haskap__fetch_url" in o
                               or "mcp__haskap__web_search" in o for o in offered)
    assert searched == [] and rows == []


# Checks that a conversation whose search limit is used up is not offered WebSearch.
@needs_claude_code()
def test_a_conversation_at_its_limit_is_offered_no_runtime_search(claude, tmp_path, monkeypatch):
    ss.save({"limit_per_run": 2})
    _s, offered, searched, rows = _turn(claude, tmp_path, monkeypatch, LATEST, prior=2)
    # Nothing is left: Claude Code's own search is not granted and none is sent.
    assert "WebSearch" not in offered[0] and searched == []
    assert not [r for r in rows if r["kind"] == "search"]
