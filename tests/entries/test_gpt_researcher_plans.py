# tests/entries/test_gpt_researcher_plans.py
# Purpose: The real, pinned GPT Researcher in its jail on every plan Haskap offers, its "quick" and
#   its "research" entry points: each of its model requests is answered by a turn of the plan's own
#   runtime (harness.entries.rehost) through Haskap's real proxy: the pinned Claude Code against the
#   stand-in Anthropic (the Claude plan) and the stand-in Z.ai (the GLM Coding Plan), the pinned
#   Codex against the stand-in OpenAI (the ChatGPT plan), the pinned Kimi Code CLI against the
#   stand-in Kimi (the Kimi Code plan) and the project's stand-in GitHub Copilot CLI (a Copilot
#   plan), each in its own sandbox. The searches and pages are the world of
#   tests/entries/test_gpt_researcher_quick.py; its answer cites them and is billed to the plan.
# Used by: pytest (scripts/run_tests.py collects it). Skipped where the entry, or a plan's pinned
#   client, is not installed, or bubblewrap cannot start a sandbox.

from __future__ import annotations

import json
from types import SimpleNamespace

import pytest

from harness.entries import install, registry
from harness.runtime import dispatch_gate
from tests.entries import test_real_clients_on_plans as _plans
from tests.entries.test_gpt_researcher_quick import (
    ANSWER,
    QUESTION,
    WIKI,
    World,
    inside,
    jailed,
)
from tests.support.glm_coding_fixture import glm  # noqa: F401 - the GLM Coding Plan, stood in

chatgpt_plan = _plans.chatgpt_plan      # the ChatGPT plan, stood in
# Each plan: (its provider route, a model on it, the pinned client its runtime is).
PLANS = {"claude": ("claude-code", "claude-code/claude-haiku-5-5", "claude-code"),
         "chatgpt": ("chatgpt", "chatgpt/gpt-6-luna", "codex"),
         "kimi": ("kimi-code", "kimi-code/kimi-for-coding", "kimi-code"),
         "glm": ("glm-coding", "glm-coding/glm-5.3", "claude-code"),
         "copilot": ("copilot", "copilot/claude-sonnet-4.5", "")}


# Returns: Whether the pinned client ``entry_id`` is installed ("" none is needed).
def _client(entry_id: str) -> bool:
    if entry_id == "kimi-code":
        from harness.runtime import toolchains

        return toolchains.kimi_code() is not None
    e = registry.entries().get(entry_id)
    return not entry_id or (e is not None and install.installed(e) is not None)


# Sets up ``plan``'s account so each turn of its runtime answers as ``world``'s model does.
# Returns: The question to ask (a Copilot plan's stand-in answers what its prompt says to).
def _answers(request, plan: str, world: World, point: str) -> str:
    def text(body) -> str:
        return world.says({"messages": body})

    if plan == "claude":
        claude = request.getfixturevalue("claude")
        claude.sign_in()
        claude.world.reply = lambda body, n: {"text": text([body.get("system"),
                                                            body.get("messages")])}
    elif plan == "glm":
        request.getfixturevalue("glm").world.reply = lambda body, n: {
            "text": text([body.get("system"), body.get("messages")])}
    elif plan == "chatgpt":
        replies = request.getfixturevalue("chatgpt_plan")["replies"]
        # One scripted reply for each request, in GPT Researcher's order.
        from tests.support.standin_responses import text as say

        order = (["search queries to research", "How to answer:"] if point == "quick" else
                 ["agent_role_prompt", "search queries to research", "report", "librarian"])
        replies.extend(say(world.says({"messages": x})) for x in order)
    elif plan == "kimi":
        from tests.support.kimi_world import reply_text

        kimi = request.getfixturevalue("kimi")
        kimi.real()
        kimi.sign_in()
        kimi.world.script = lambda body, n: reply_text(text(body.get("messages")))
    else:
        request.getfixturevalue("copilot").sign_in()
        return (f"{QUESTION}\nSAY {ANSWER}" if point == "quick" else
                f"{QUESTION}\nSAY It is hardy to about -46 C ([Haskap]({WIKI})).")
    return QUESTION


@jailed
@pytest.mark.parametrize("point", ["quick", "research"])
@pytest.mark.parametrize("plan", sorted(PLANS))
def test_it_runs_on_every_plan(request, tmp_path, monkeypatch, plan, point):
    route, model, client = PLANS[plan]
    if not _client(client):
        pytest.skip(f"the plan's pinned client ({client}) is not installed here")
    world = World()
    question = _answers(request, plan, world, point)
    monkeypatch.setattr(dispatch_gate, "decide", lambda r, **kw: SimpleNamespace(
        ok=True, billing="subscription", state="on", reason="", code=""))
    if point == "research":
        question = "pdf: off\ndocx: off\n" + question
    got = inside(world, tmp_path, monkeypatch, {}, point=point, provider=route, model=model,
                 question=question)
    assert got["outcome"].status == "completed", (got["outcome"], got["calls"])
    model_calls = [c for c in got["calls"] if c.provider == route]
    assert model_calls and all(c.status == 200 and c.billing == "subscription"
                               for c in model_calls), model_calls
    assert len(model_calls) == 2 if point == "quick" else len(model_calls) >= 3
    assert [r["query"] for r in got["rows"] if r.get("status") == "searched"] == world.queries
    if point == "quick":
        assert ANSWER in got["doc"]["answer"], got["doc"]
        assert next(s["url"] for s in got["doc"]["sources"]) in dict(world.hits)
    else:
        report = next(o for o in got["outcome"].outputs if o.name == "report")
        assert WIKI in report.path.read_text(encoding="utf-8")
    assert "hx-" not in json.dumps([s.get("body") for s in world.asked])
