# tests/subscriptions/test_search_backend.py
# Purpose: Checks how backend searches behind Haskap's searches are counted and recorded
#   on the pinned Claude Code and Codex, against local stand-ins.
# Used by: pytest (scripts/run_tests.py collects it).
# Claude Code 2.1.296: one WebSearch call is one of Haskap's searches; Anthropic may run
# several searches for it inside the one side request Claude Code sends, with max_uses 8
# whatever Haskap's cap says. Claude Code reports their number for the call
# (searchCount) and Anthropic's own count for the turn (modelUsage.webSearchRequests);
# both are kept. Codex 0.160: one standalone search call may list several queries, all
# sent in one request; each is one of the run's searches, taken when Haskap's hook asks,
# and a call listing more than are left is refused before it is sent. Nothing reaches a
# provider.

from __future__ import annotations

from pathlib import Path

import pytest

from harness.research import helper_search as hs
from harness.research import routes, search_usage
from tests.subscriptions.test_codex_search_gate import _turn
from tests.subscriptions.test_search_runtime_results import (  # noqa: F401
    QUERY,
    RESULTS,
    _acted,
    _is_search_request,
    _policy_setup,
    _ready,
    _rows,
    claude,
)
from tests.subscriptions.test_search_runtimes import codex  # noqa: F401
from tests.support.claude_standin import needs_claude_code, web_search_answer
from tests.support.plan_standin import needs_codex
from tests.support.policy_lift import lift_claude_relay  # noqa: F401
from tests.support.standin_responses import call

pytestmark = pytest.mark.toolchain


# Returns Anthropic's stand-in answer to Claude Code's side request: n searches run
# inside it and its own usage reporting reported searches.
def _several(n: int, reported: int) -> dict:
    blocks: list = []
    for i in range(n):
        blocks += web_search_answer(f"{QUERY} {i}", RESULTS[i % 3:i % 3 + 1])["blocks"]
    blocks.append({"type": "text", "text": "Found httpx releases."})
    return {"blocks": blocks, "usage": {"server_tool_use": {"web_search_requests": reported}}}


# Checks that one Claude WebSearch counts as one Haskap search, keeps the reported
# backend searches and Anthropic's turn count apart, and is described in plain words.
@pytest.mark.usefixtures("web_search_on")
@needs_claude_code()
def test_one_claude_websearch_is_one_search_and_what_anthropic_ran_for_it_is_kept(
        claude, tmp_path, config):  # noqa: F811
    import asyncio

    from pydantic import BaseModel

    from harness.config import ModelSpec
    from harness.models import Role
    from harness.research.tools import install, uninstall
    from harness.subscription import plan_role
    from harness.ui import search_activity

    # Minimal response schema for the research role.
    class Out(BaseModel):
        answer: str

    side: list[dict] = []

    # Stand-in Anthropic reply: three searches in the side request, one WebSearch call
    # from the role, then the structured answer.
    def answer(body, _k):
        if _is_search_request(body):
            side.append(body)
            # Three searches run; Anthropic's usage counts two (they may differ).
            return _several(3, 2)
        if "WebSearch" in [t.get("name") for t in body.get("tools") or []] and not _acted(body):
            return {"tool": "WebSearch", "input": {"query": QUERY}}
        return {"structured": {"answer": "done"}}

    claude.reply = answer
    run_dir = tmp_path / "run"
    # One search left of the run's: Claude Code is told its cap is 1.
    setup, policy = _policy_setup(run_dir, {"search_limit": 1}, _ready("claude-code"))
    handle = install(setup)
    cfg = config.model_copy(update={"repo_path": tmp_path, "runs_root": tmp_path / "runs"})
    try:
        out, plan = asyncio.run(plan_role.run_role_on_plan(
            role=Role.RND_COMPARE, spec=ModelSpec(model="anthropic/claude-sonnet-5",
                                                  api_key_env="ANTHROPIC_API_KEY"),
            message="research it", response_schema=Out, config=cfg,
            config_path=Path(__file__).resolve().parents[2] / "config/pipeline.yaml",
            provider="claude-code", research=handle))
    finally:
        uninstall(handle)
    assert out is not None
    # What Haskap cannot change: Claude Code's own request lets Anthropic run
    # up to 8 searches for the call, whatever its session cap.
    [body] = side
    assert [t.get("max_uses") for t in body["tools"]] == [routes.CLAUDE_BACKEND_MAX]
    # One of Haskap's searches, with what Claude Code reported running for it.
    [row] = [r for r in _rows(run_dir) if r["kind"] == "search"]
    assert row["usage"]["searches"] == 1 and policy.counter.used == 1
    assert (row["usage"]["backend_searches"], row["usage"]["backend_basis"],
            row["usage"]["backend_max"]) == (3, search_usage.REPORTED, 8)
    # Anthropic's own count for the turn, on the call's record.
    assert plan.runtime["web_search_requests"] == 2
    # Said in plain words, never as a cap.
    assert search_activity.summary(run_dir) == (
        "1 search by Haskap's count; Claude ran 3 backend searches (reported).")
    [line] = search_activity.lines(run_dir)
    assert line["text"].endswith("Claude ran 3 backend searches for it (reported).")


# ------------------------------------------------------------------ Codex

# Returns a Codex standalone search call listing the given queries.
def _multi(*qs: str) -> dict:
    return call("run", {"search_query": [{"q": q} for q in qs]}, namespace="web")


# Checks that a Codex call listing three queries is sent as one request and counts as
# three of the run's searches.
@needs_codex()
def test_a_codex_call_listing_three_queries_is_three_of_the_runs_searches(codex):  # noqa: F811
    run = hs.SearchCounter(limit=5)
    a, out, _items, _seen = _turn(codex, [_multi("alpha", "beta", "gamma")], cap=5, budget=run)
    assert a.boundary["search_gate"] == "hook"
    # One request to the provider carrying the three queries.
    [sent] = codex["search"]
    assert [q["q"] for q in sent["body"]["commands"]["search_query"]] == ["alpha", "beta",
                                                                        "gamma"]
    [found] = [i for i in out.items if i.get("type") == "webSearch"]
    assert found["status"] == "completed" and found["searches"] == 3
    assert found["budget"] == run.token and run.used == 3
    u = search_usage.backend_of(found, routes.CHATGPT)
    assert (u["backend_searches"], u["backend_basis"]) == (3, search_usage.QUERIES)


# Checks that a call listing more queries than are left is refused unsent, the model is
# told how many it may list, and its smaller call goes through.
@needs_codex()
def test_a_codex_call_listing_more_queries_than_are_left_is_never_sent(codex):  # noqa: F811
    run = hs.SearchCounter(limit=5, used=3)
    _a, out, _items, seen = _turn(codex, [_multi("alpha", "beta", "gamma"), _multi("alpha", "beta")],
                                cap=5, budget=run)
    searches = [i for i in out.items if i.get("type") == "webSearch"]
    refused = [i for i in searches if i.get("status") == "failed"]
    done = [i for i in searches if i.get("status") == "completed"]
    # The three-query call was refused before anything was sent; the model
    # was told how many it may still list, and its two-query call went through.
    assert len(refused) == 1 and refused[0]["sent"] is False
    told = "\n".join(str(b) for b in seen[1:])
    assert "at most 2 queries" in told
    assert len(done) == 1 and done[0]["searches"] == 2 and run.used == 5
    assert len(codex["search"]) == 1
    assert [q["q"] for q in codex["search"][0]["body"]["commands"]["search_query"]] == [
        "alpha", "beta"]
    assert out.status == "completed", out.error
