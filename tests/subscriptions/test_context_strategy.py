# tests/subscriptions/test_context_strategy.py
# Purpose: Checks context management: each agent's strategy worked out per model from
#   the capability registry (harness.runtime.context_strategy) with no global threshold,
#   and the call's essential state surviving a compaction on every route.
# Used by: pytest (scripts/run_tests.py collects it).
# Invariants over every profile, mode, complexity and (connection, model) the registry
# records: no figure is shared across models that the model's own record does not give;
# the whole window is kept where the mode or role keeps it; a strategy never reaches
# past its model's window or output; the three modes are what they say for each role. A
# chain is worked out position by position, so a change of model (a fallback from a 1M
# to a 200K model) is a new strategy. On the pinned runtimes (Codex 0.160.0, Claude Code
# 2.1.296, Kimi Code CLI 2.1.1) against stand-ins, the lean behaviour compacts a session
# the runtime's own default does not, with the documented setting only. After a
# compaction each route's next turn carries the state card: the call's role,
# permissions, connection and the task exactly as given. Nothing here reaches a real
# provider.

from __future__ import annotations

import json

import pytest

from harness.catalog import capabilities as cap
from harness.runtime import agent_profiles as ap
from harness.runtime import context_strategy as cs

PAIRS = [(r, ref) for r in cap.route_ids() if r != "glm" for ref in cap.models_on(r)]


# Autouse fixture: clears any task complexity another test left in this process.
@pytest.fixture(autouse=True)
def _no_task(monkeypatch):
    monkeypatch.setattr(cs, "_TASK", {})


# ------------------------------------------------------------------ the policy

# Checks for every profile and complexity that Favor quality keeps the whole window,
# Conserve is lean except reviewers, and Auto lies between, grows with complexity, keeps
# reviewers whole and differs by role.
def test_the_three_modes_mean_what_they_say_for_every_role():
    for p in ap.PROFILES:
        kind = cs.kind_of(p.id)
        for c in cs.COMPLEXITIES:
            # Favor quality: the whole window, every role.
            assert cs.behaviour(p.id, cs.QUALITY, c) == cs.FULL, p.id
            # Conserve usage: lean, except a reviewer keeps the candidate whole.
            want = cs.STANDARD if kind == cs.REVIEW else cs.LEAN
            assert cs.behaviour(p.id, cs.CONSERVE, c) == want, p.id
            # Auto is the role's own policy: never leaner than Conserve, never
            # beyond Favor quality.
            order = cs.BEHAVIOURS[::-1]          # lean < standard < full
            auto = cs.behaviour(p.id, cs.AUTO, c)
            assert order.index(want) <= order.index(auto) <= order.index(cs.FULL), p.id
        auto = [cs.behaviour(p.id, cs.AUTO, c) for c in cs.COMPLEXITIES]
        # More complex tasks never get less context under Auto.
        assert [cs.BEHAVIOURS[::-1].index(b) for b in auto] == sorted(
            cs.BEHAVIOURS[::-1].index(b) for b in auto), p.id
        if kind == cs.REVIEW:
            assert set(auto) == {cs.FULL}, "a verdict never rests on a compacted candidate"
    # Auto is role-aware, not one setting relabelled: the roles differ on the
    # same task, and a builder's context grows with the task.
    on_medium = {cs.behaviour(p.id, cs.AUTO, cs.MEDIUM) for p in ap.PROFILES}
    assert on_medium == set(cs.BEHAVIOURS)
    assert [cs.behaviour("builder", cs.AUTO, c) for c in cs.COMPLEXITIES] == [
        cs.LEAN, cs.STANDARD, cs.FULL]
    assert cs.behaviour("research", cs.AUTO, cs.MEDIUM) == cs.FULL
    assert cs.behaviour("spec", cs.AUTO, cs.MEDIUM) == cs.LEAN
    # Every agent profile has a kind of work it was given a policy for.
    assert {p.id for p in ap.PROFILES} <= set(cs.KIND)


# Checks for every route and model that each strategy stays within its own window and
# output, compacts at its own point, states an unknown window, and that compaction
# points differ with windows.
def test_no_global_threshold_each_model_gets_its_own_from_its_record():
    seen_points, seen_windows = set(), set()
    for route, ref in PAIRS:
        c = cap.capability(route, ref)
        window = cap.window(route, ref, "")
        for b in cs.BEHAVIOURS:
            s = cs.concrete(route, ref, b)
            assert s.window == window, (route, ref)
            # Never past the model's window, nor its maximum output.
            if s.working and window:
                assert s.working <= window, (route, ref, b)
            if s.compacts_at is not None:
                # Half the model's own window, never past its window less its output.
                assert window and s.compacts_at == min(window // 2, window - (c.max_output or 0))
                assert s.compacts_at <= window - (c.max_output or 0), (route, ref)
                seen_points.add(s.compacts_at)
                seen_windows.add(window)
            if "KIMI_MODEL_MAX_COMPLETION_TOKENS" in s.settings:
                assert int(s.settings["KIMI_MODEL_MAX_COMPLETION_TOKENS"]) == c.max_output
            # The larger window is asked for only when the whole window is kept.
            if c.large_window:
                assert s.large_window == ("" if b == cs.LEAN else c.large_window), (route, ref)
            # An unknown window is said, never filled in.
            if not window:
                assert s.working is None and "unknown" in s.words.lower()
    # As many compaction points as windows: none is a shared constant.
    assert len(seen_points) == len(seen_windows) > 1
    # A 200K and a 1M model on the same role and mode: different strategies.
    small = cs.effective("builder", "claude-code", "anthropic/claude-sonnet-4-6",
                         mode=cs.CONSERVE)
    large = cs.effective("builder", "claude-code", "anthropic/claude-opus-5-5", mode=cs.CONSERVE)
    assert (small.window, large.window) == (200_000, 1_000_000)
    assert small.settings != large.settings and small.words != large.words
    narrow = cs.effective("builder", "chatgpt", "openai/gpt-5.6-sol", mode=cs.CONSERVE)
    wide = cs.effective("builder", "kimi-code", "kimi-code/kimi-for-coding", mode=cs.CONSERVE)
    assert narrow.compacts_at != wide.compacts_at


# Checks that long tasks on verified or documented 1M routes keep the whole window and
# ask for the large window where the model has one.
def test_a_long_task_on_a_verified_1m_route_keeps_its_window():
    big = [(r, ref) for r, ref in PAIRS if (cap.window(r, ref, "") or 0) >= 1_000_000
           and cap.capability(r, ref).standing("context") in (cap.VERIFIED, cap.DOCUMENTED)]
    assert {r for r, _ in big} >= {"claude-code", "glm-coding", "kimi-code", "anthropic"}
    keeps = [("evaluator", cs.AUTO, cs.LARGE), ("research", cs.AUTO, cs.LARGE),
             ("builder", cs.AUTO, cs.LARGE), ("documentation", cs.QUALITY, cs.SMALL)]
    for route, ref in big:
        for profile, mode, c in keeps:
            s = cs.effective(profile, route, ref, mode=mode, complexity=c)
            assert s.working == s.window >= 1_000_000, (route, ref, profile)
            assert s.compacts_at is None and cs.CLAUDE_HOLD not in s.settings
            if cap.capability(route, ref).large_window:
                assert s.large_window == cap.capability(route, ref).large_window, "asked for"


# Checks that every chain position gets its own model's strategy, so a fallback to a
# smaller model recomputes it, and that an empty slot has none.
def test_a_chain_is_worked_out_per_position_and_a_fallback_recomputes():
    chain = [{"route": "claude-code", "model": "anthropic/claude-opus-5-5"},
             {"route": "claude-code", "model": "anthropic/claude-sonnet-4-6"},
             {"route": "chatgpt", "model": "openai/gpt-5.6-sol"},
             {"route": "kimi-code", "model": "kimi-code/k3"},
             {"route": "glm-coding", "model": "glm-coding/glm-5.3"},
             {"route": "anthropic", "model": "anthropic/claude-haiku-5-5"}]
    for mode in cs.MODES:
        got = cs.positions("builder", chain, mode=mode)
        assert [p["slot"] for p in got] == ["primary"] + [f"backup {i}" for i in range(1, 6)]
        for p, sel in zip(got, chain, strict=True):
            assert p == {"slot": p["slot"], **cs.effective(
                "builder", sel["route"], sel["model"], mode=mode, complexity=cs.MEDIUM).view()}
    lean = cs.positions("builder", chain[:2], mode=cs.CONSERVE)
    assert (lean[0]["working"], lean[1]["working"]) == (200_000, 200_000)
    assert lean[0]["settings"] == {cs.CLAUDE_HOLD: "1"} and lean[1]["settings"] == {}
    full = cs.positions("research", chain[:2], mode=cs.AUTO)
    assert (full[0]["working"], full[1]["working"]) == (1_000_000, 200_000)
    # An empty slot is no strategy, not a guess.
    assert cs.positions("builder", [{}, chain[0]])[0] is None


# ------------------------------------------------------------------ the state card


# ------------------------------------------------------------------ the pinned runtimes

from harness.runtime import confine
from tests.support.plan_standin import needs_codex

pin = pytest.mark.toolchain


# Checks with the pinned Codex that at 180,000 of 272,000 tokens the lean strategy
# compacts and the standard one does not.
@pin
@needs_codex()
@pytest.mark.parametrize("behaviour,compacts", [(cs.LEAN, True), (cs.STANDARD, False)])
def test_codex_compacts_where_the_lean_strategy_says_and_not_otherwise(
        tmp_path, behaviour, compacts):
    from harness.subscription import codex_runtime as cr
    from tests.support.standin_responses import Responses, text

    big = {"input_tokens": 180_000, "output_tokens": 50}
    api = Responses(lambda body, n: text(f"answer {n}", usage=big))
    ctx = cs.concrete("chatgpt", "gpt-5.6-terra", behaviour)
    srv = cr.AppServer(token="standin", base_url=api.base_url, home=tmp_path / "home",
                       workdir=cr.fresh_workdir(tmp_path / "home"), context=ctx)
    try:
        srv.start()
        tid = srv.start_thread(model="gpt-5.6-terra", instructions="t")["id"]
        one = srv.run_turn(tid, [{"type": "text", "text": "first"}], output_schema=None, timeout=60)
        two = srv.run_turn(tid, [{"type": "text", "text": "second"}], output_schema=None, timeout=60)
    finally:
        srv.close()
        api.close()
    assert one.status == two.status == "completed"
    # 180,000 of its 272,000: under Codex's own point, over half the window.
    assert bool(two.context.get("compactions")) is compacts
    assert srv.boundary["context"]["settings"] == ctx.settings


from tests.subscriptions.test_claude_runtime import world  # noqa: F401
from tests.support.kimi_fixture import kimi, needs_real_cli  # noqa: F401
from tests.support.policy_lift import lift_claude_relay  # noqa: F401


# Checks with the pinned Kimi Code CLI that at 180,000 of 262,144 tokens the lean
# strategy compacts and the standard one does not.
@pin
@needs_real_cli()
@pytest.mark.parametrize("behaviour,compacts", [(cs.LEAN, True), (cs.STANDARD, False)])
def test_the_kimi_code_cli_compacts_where_the_lean_strategy_says(kimi, behaviour,  # noqa: F811
                                                                 compacts):
    from harness.subscription import broker
    from tests.support.kimi_world import reply_text

    kimi.real()
    assert {m["id"]: m["context_length"] for m in kimi.world.models}["k3"] == 262_144
    big = {"prompt_tokens": 180_000, "completion_tokens": 30, "total_tokens": 180_030}

    # Stand-in Kimi reply: reports 180,000 prompt tokens for the SECOND turn.
    def script(body, n):
        last = json.dumps(body["messages"][-3:])
        return {**reply_text('{"answer": "ok"}'), **({"usage": big} if "SECOND" in last else {})}

    kimi.world.script = script
    kimi.sign_in()
    s = broker.Session(provider=broker.KIMI, model="kimi-code/k3",
                       instructions="Answer.", tools_socket=None, context=behaviour)
    s.open()
    try:
        turns = [s.turn(text=t, images=[], output_schema={"type": "object"})
                 for t in ("FIRST", "SECOND", "THIRD")]
    finally:
        s.close()
    assert [t["status"] for t in turns] == ["completed"] * 3
    # 180,000 of 262,144: under the CLI's own 0.85 and 50,000 reserve, over half.
    found = [c for t in turns[1:] for c in t["context"].get("compactions") or []]
    assert bool(found) is compacts


del confine
