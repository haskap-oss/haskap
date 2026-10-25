# tests/subscriptions/test_runtime_output_bound.py
# Purpose: Checks that the user's output bound (HASKAP_MAX_OUTPUT_TOKENS) reaches each
#   pinned subscription runtime only through the setting that runtime documents, and
#   that each turn's plan_call record carries the bound given.
# Used by: pytest (scripts/run_tests.py collects it).
# Against the local stand-ins. Claude Code (the Claude subscription and the GLM Coding
# Plan) gets CLAUDE_CODE_MAX_OUTPUT_TOKENS; checked on the real UI's Task Planner turn
# in its sandboxed child and on the max_tokens of each request the stand-in received.
# The Kimi Code CLI 2.1.1 gets KIMI_MODEL_MAX_COMPLETION_TOKENS; checked on a Task
# Planner turn through spec.metered_run and the max_completion_tokens of the requests
# the stand-in Kimi account received. Codex documents no such setting: nothing is
# passed, and the record says max_output_tokens None.
# Without the user's bound (there is no global output setting) Claude Code is given
# nothing of Haskap's (its own default applies, capped at the model's maximum), and the
# Kimi Code CLI is given the model's own maximum, since its requests would otherwise ask
# for the whole window (harness.runtime.context_strategy, from the capability registry).

from __future__ import annotations

import asyncio
import json
from pathlib import Path

import pytest

from harness.agents import spec as spec_mod
from harness.decide import spec_session
from harness.runtime import confine, sandbox
from tests.support.claude_fixture import toolchains_root
from tests.support.claude_standin import needs_claude_code
from tests.support.kimi_fixture import needs_real_cli
from tests.support.plan_standin import needs_codex
from tests.support.planner_world import open_conversation, plan_ui_factory, settle

ROOT = Path(__file__).resolve().parents[2]
CONFIG = ROOT / "config/pipeline.yaml"
CAN, WHY = sandbox.available()
LIVE = [pytest.mark.slow, pytest.mark.toolchain,
        pytest.mark.skipif(not CAN, reason=f"no sandbox here: {WHY}"),
        pytest.mark.skipif(confine.abi() < 6, reason="no Landlock ABI 6")]


# Function-scoped fixture: yields the planner_world factory that starts the real UI on a
# given route with its stand-in.
@pytest.fixture
def plan_ui_for(tmp_path, monkeypatch):
    yield from plan_ui_factory(tmp_path, monkeypatch)


# Returns the turn's plan_call events from the run's audit log.
def _plan_calls(run_dir: Path) -> list[dict]:
    lines = (run_dir / "audit.jsonl").read_text().splitlines()
    return [e for e in map(json.loads, lines) if e["event"] == "plan_call"]


# What the record keeps beside the output bound, not compared here.
OTHER = ("collection", "turn_collections", "request_enforcement", "token_enforcement",
         "context", "context_strategy")


# Sets HASKAP_MAX_OUTPUT_TOKENS to bound, or removes it when bound is None.
# Returns: The bound Haskap then gives the runtime: bound capped at model_max, or
# model_max without the user's bound (None when model_max is not given).
def _bounded(monkeypatch, bound, model_max=None):
    monkeypatch.delenv("HASKAP_MAX_OUTPUT_TOKENS", raising=False)
    if bound is not None:
        monkeypatch.setenv("HASKAP_MAX_OUTPUT_TOKENS", str(bound))
        return min(bound, model_max) if model_max else bound
    return model_max


# Returns the output limit of each model request the route's stand-in received.
def _limits(plan, route: str) -> list:
    if route == "chatgpt":
        return [r["body"].get("max_output_tokens") for r in plan.api.requests
                if r["path"].endswith("/responses") and isinstance(r.get("body"), dict)]
    return [m["body"].get("max_tokens") for m in plan.world.messages]


# Checks on Claude Code (unset, and 512) that each request asks for at most the bound, or no
# Haskap bound when unset, and that plan_call records it. One Claude Code session class and one
# variable (claude_runtime.output_env) serve the Claude subscription and the GLM Coding Plan;
# the GLM Coding Plan never runs the Task Planner (it needs image input), so both cases run on
# the Claude subscription.
@pytest.mark.parametrize("route,bound", [
    pytest.param("claude-code", None, marks=[*LIVE, needs_claude_code()], id="None-claude-code"),
    pytest.param("claude-code", 512, marks=[*LIVE, needs_claude_code()], id="512-claude-code")])
def test_claude_code_is_given_the_owner_s_output_bound_and_the_turn_records_it(
        plan_ui_for, monkeypatch, route, bound):
    ui, plan = plan_ui_for(route)
    bound = _bounded(monkeypatch, bound)
    sid = open_conversation(ui)
    view = settle(ui, sid)
    assert view["turn"]["state"] == "completed", view["turn"]
    limits = _limits(plan, route)
    assert limits, "the Task Planner's turn reached the stand-in"
    if bound is not None:
        assert set(limits) == {bound}, f"every request asks for at most {bound}: {limits}"
    else:
        assert 512 not in limits and all(isinstance(n, int) for n in limits), limits
    [call] = _plan_calls(ui["state"].runs_root / view["run_ids"][-1])
    assert call["route"] == route and call["runtime"]["max_output_tokens"] == bound


# Checks that Codex is given no output limit even when the variable is set, that the
# record says None, and that its token enforcement is best effort.
@pytest.mark.parametrize("route", [pytest.param("chatgpt", marks=[*LIVE, needs_codex()])])
def test_codex_documents_no_output_limit_so_none_is_given_and_the_record_says_so(
        plan_ui_for, monkeypatch, route):
    monkeypatch.setenv("HASKAP_MAX_OUTPUT_TOKENS", "512")
    ui, plan = plan_ui_for(route)
    sid = open_conversation(ui)
    view = settle(ui, sid)
    assert view["turn"]["state"] == "completed", view["turn"]
    limits = _limits(plan, route)
    assert limits and all(n is None for n in limits), (
        "Codex sends no output limit of its own, and Haskap adds none", limits)
    [call] = _plan_calls(ui["state"].runs_root / view["run_ids"][-1])
    # The output bound, and how each turn's answer was collected (no text).
    assert call["route"] == route and {k: v for k, v in call["runtime"].items()
                                       if k not in OTHER} == {"max_output_tokens": None}
    # The task's token limit is best effort there (no request passes Haskap).
    assert call["runtime"]["token_enforcement"]["enforcement"] == "best_effort"
    assert call["runtime"]["collection"] == call["runtime"]["turn_collections"][-1]


# Checks on the Kimi Code CLI, with and without the variable, that every request carries
# the expected bound and plan_call records it.
@pytest.mark.toolchain
@needs_real_cli()
@pytest.mark.parametrize("bound", [512, None])
def test_the_kimi_code_cli_is_given_the_owner_s_output_bound_and_the_turn_records_it(
        kimi, tmp_path, config, monkeypatch, bound):
    from harness.catalog import capabilities
    from tests.support.planner_world import kimi_script

    model = "kimi-code/kimi-for-coding"
    bound = _bounded(monkeypatch, bound, capabilities.capability("kimi-code", model).max_output)
    kimi.real()
    seen: list[dict] = []
    bodies: list[dict] = []
    answer = kimi_script(seen)

    # Stand-in Kimi reply: keeps the request body, then answers with the planner script.
    def script(body, n):
        bodies.append(body)
        return answer(body, n)

    kimi.world.script = script
    monkeypatch.setenv("HASKAP_TOOLCHAINS", str(toolchains_root()))
    kimi.sign_in()
    (tmp_path / "app.py").write_text("def total(xs):\n    return sum(xs) + 1\n")
    config = config.model_copy(update={"runs_root": tmp_path / "runs"})
    tickets = tmp_path / "tickets"
    s = spec_session.Session(
        session_id=spec_session.new_session_id(), objective="fix total",
        planner={"model": model, "route": "kimi-code",
                 "chain": [{"route": "kimi-code", "model": model}], "allowance_usd": 0.5})
    spec_session.append(s, "human", "fix total")
    spec_session.save(s, tickets)

    # Advances the planner session under the metered run's tracer and ledger.
    async def drive(tracer, ledger):
        return await spec_mod.advance(session=s, config=config, config_path=CONFIG,
                                      tickets_root=tickets, tracer=tracer, ledger=ledger)

    done = asyncio.run(spec_mod.metered_run(
        session=s, run_id="run-kimi-bound", config=config, config_path=CONFIG,
        tickets_root=tickets, drive=drive))
    assert done.status in ("awaiting_human", "ready")
    assert bodies, "the turn reached the stand-in Kimi account"
    limits = [b.get("max_completion_tokens", b.get("max_tokens")) for b in bodies]
    assert set(limits) == {bound}, limits
    [call] = _plan_calls(tmp_path / "runs/run-kimi-bound")
    assert call["route"] == "kimi-code" and {k: v for k, v in call["runtime"].items()
                                             if k not in OTHER} == {"max_output_tokens": bound}
    assert call["runtime"]["token_enforcement"]["enforcement"] == "best_effort"
    assert call["runtime"]["collection"] == call["runtime"]["turn_collections"][-1]

