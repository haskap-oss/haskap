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

import asyncio
import json
from pathlib import Path

import pytest

from harness.catalog import capabilities as cap
from harness.runtime import agent_profiles as ap
from harness.runtime import context_strategy as cs
from harness.subscription import request_limit

ROOT = Path(__file__).resolve().parents[2]
PAIRS = [(r, ref) for r in cap.route_ids() if r != "glm" for ref in cap.models_on(r)]


# Autouse fixture: clears any task complexity another test left in this process.
@pytest.fixture(autouse=True)
def _no_task(monkeypatch):
    monkeypatch.setattr(cs, "_TASK", {})


# Sets each profile's context mode for this process through cs.ENV.
def _modes(monkeypatch, **profiles) -> None:
    monkeypatch.setenv(cs.ENV, json.dumps({"profiles": profiles}))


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


# Checks on API keys that the builder's condenser window follows the mode, reviewers and
# the evaluator refuse condensation, and research is condensed only when lean.
def test_on_an_api_key_the_condenser_follows_the_strategy_and_never_condenses_a_review(
        monkeypatch):
    from harness.agents import roles
    from harness.config import ModelSpec
    from harness.models import Role
    from harness.review import masking

    spec = ModelSpec(model="anthropic/claude-opus-5-5", api_key_env="ANTHROPIC_API_KEY")
    base = masking.window_for(spec.model)
    seen = {}
    for mode in cs.MODES:
        _modes(monkeypatch, builder=mode, research=mode, evaluator=mode,
               **{"reviewer-security": mode})
        b = roles._condenser_for(Role.BUILDER, spec)
        assert b.window == round(base * cs.MASK_SCALE[cs.behaviour("builder", mode)])
        seen[mode] = b.window
        for r in (Role.EVALUATOR, Role.SECURITY_REVIEWER):
            assert isinstance(roles._condenser_for(r, spec), masking.RefuseCondensation)
        research = roles._condenser_for(Role.RND_COMPARE, spec)
        # Lean: every agent with tools is condensed; otherwise only builders.
        assert (research is not None) is (cs.behaviour("research", mode) == cs.LEAN)
    assert seen[cs.QUALITY] > seen[cs.AUTO] > seen[cs.CONSERVE]


# Checks that the context mode is saved per profile, invalid values are refused, and the
# handoff carries it into a run.
def test_the_saved_setting_is_per_profile_and_handed_to_a_run(monkeypatch):
    monkeypatch.delenv(cs.ENV, raising=False)
    assert cs.current().mode_of("builder") == cs.AUTO
    assert cs.save_profile("builder", cs.CONSERVE)["ok"]
    assert not cs.save_profile("builder", "global")["ok"]
    assert not cs.save_profile("nobody", cs.AUTO)["ok"]
    assert cs.current().mode_of("builder") == cs.CONSERVE
    assert cs.current().mode_of("evaluator") == cs.AUTO
    monkeypatch.setenv(cs.ENV, cs.handoff())
    assert cs.for_call("builder", "openai", "gpt-5.6-sol", plan=True).behaviour == cs.LEAN
    assert cs.for_call("builder", "openai", "openai/gpt-5.6-sol", plan=False).route == "openai"


# Checks how task complexity is derived from the workflow definition.
def test_task_complexity_comes_from_the_definition():
    assert cs.complexity_of({"stack": ["diagnose-repair"]}) == cs.SMALL
    assert cs.complexity_of({"stack": ["prepare", "implement-delegated"]}) == cs.LARGE
    assert cs.complexity_of({"stack": ["implement"], "builders": 2}) == cs.LARGE
    assert cs.complexity_of({"stack": ["implement", "independent-review"]}) == cs.MEDIUM
    assert cs.complexity_of(None) == cs.MEDIUM


# ------------------------------------------------------------------ the state card

# Stand-in plan session that reports a compaction in its first turn and answers in its
# second, keeping every text Haskap sends.
class _FakeSession:
    # Keeps the shared record dict and a turn count.
    def __init__(self, record: dict):
        self.record, self.on_item, self.on_started, self.n = record, None, None, 0

    # Records the text sent and returns a compaction report on turn one, the answer
    # after.
    def turn(self, *, text, **_kw):
        self.record["texts"].append(text)
        self.n += 1
        usage = {"inputTokens": 1000, "outputTokens": 10}
        if self.n == 1:
            return {"status": "completed", "text": "thinking aloud, no answer", "requests": 1,
                    "usage": usage, "request_usage": [usage],
                    "context": {"compactions": [{"trigger": "auto"}], "last_input_tokens": 900}}
        return {"status": "completed", "text": json.dumps({"summary": "done"}), "requests": 1,
                "usage": usage, "request_usage": [usage], "context": {}}

    # Does nothing.
    def close(self):
        pass


# Checks on every plan route that after a compaction the next turn begins with the state
# card (role, run, stage and the exact task) before the answer prompt, and that the
# session used the coordinator's own strategy.
@pytest.mark.parametrize("provider,model", [
    ("claude-code", "anthropic/claude-opus-5-5"), ("glm-coding", "glm-coding/glm-5.3"),
    ("openai", "openai/gpt-5.6-sol"), ("kimi-code-signin", "kimi-code/k3")])
def test_after_a_compaction_the_next_turn_carries_the_state_card_on_every_route(
        tmp_path, monkeypatch, provider, model):
    from pydantic import BaseModel

    from harness.config import ModelSpec, load_config
    from harness.models import Role
    from harness.subscription import plan_role

    # Minimal response schema for the synthesizer.
    class Out(BaseModel):
        summary: str

    record: dict = {"texts": [], "opened": []}

    # Stand-in for plan_role.session: records its arguments and returns a _FakeSession.
    def fake_session(**kw):
        record["opened"].append(kw)
        return _FakeSession(record), {"thread_id": "thread-1"}

    monkeypatch.setattr(plan_role, "session", fake_session)
    _modes(monkeypatch, coordinator=cs.CONSERVE)
    request_limit.reset()
    task = "Combine the two reviews of candidate abc1234 (tree 5e6f7a8b).\n" + "evidence " * 200
    config = load_config(ROOT / "config/pipeline.yaml").model_copy(
        update={"runs_root": tmp_path / "runs", "repo_path": tmp_path})
    out, conv = asyncio.run(plan_role.run_role_on_plan(
        role=Role.SYNTHESIZER, spec=ModelSpec(model=model, api_key_env="X"), message=task,
        response_schema=Out, config=config, config_path=ROOT / "config/pipeline.yaml",
        provider=provider, run_id="run-card", stage="synthesis"))
    assert out is not None and out.summary == "done"
    first, second = record["texts"]
    assert "BEFORE YOU GO ON" not in first
    # The card first, then the turn Haskap meant to send.
    assert second.startswith("BEFORE YOU GO ON")
    assert "- Role: synthesizer" in second and "Run run-card, stage synthesis" in second
    assert "THE TASK AS FIRST GIVEN (exact)\n" + task in second, "the task, exact"
    assert "read it again rather than relying on the condensed summary" in second
    assert second.index(task) < second.index(plan_role.ANSWER_ONLY)
    # The session was asked for the coordinator's own strategy on this model.
    [opened] = record["opened"]
    want = cs.for_call("coordinator", provider, model, plan=True)
    assert opened["context"] == want.behaviour == cs.LEAN
    assert conv.runtime["context_strategy"] == want.view()
    assert conv.runtime["state_cards"] == 1


# Checks that a task too long for the card is saved exactly in a file the card names,
# and is repeated whole when there is nowhere to keep it.
def test_a_task_too_long_to_repeat_is_kept_exact_in_a_file_and_named(tmp_path):
    from harness.context import continuity

    task = "x" * (continuity.CARD_TASK_CHARS + 1)
    card = continuity.state_card(continuity.CallPins(task=task, role="builder",
                                                     scratch=tmp_path))
    path = tmp_path / continuity.CARD_TASK_FILE
    assert path.read_text() == task and str(path) in card["text"]
    assert task not in card["text"], "named, not cut and not repeated"
    # Without anywhere to keep it, it is repeated whole: never cut.
    whole = continuity.state_card(continuity.CallPins(task=task, role="builder"))
    assert task in whole["text"]


# ------------------------------------------------------------------ the pinned runtimes

from harness.runtime import confine
from tests.support.claude_standin import needs_claude_code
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
from tests.support.policy_lift import lift_claude_relay  # noqa: F401

COMPACTING = "Your task is to create a detailed summary of the conversation so far"


# Checks with the pinned Claude Code that a 1M model is compacted at 180,000 tokens only
# when lean, and only through documented settings.
@pin
@needs_claude_code()
@pytest.mark.parametrize("behaviour,compacts", [(cs.LEAN, True), (cs.FULL, False)])
def test_claude_code_holds_a_1m_model_to_200k_only_when_lean(world, behaviour,  # noqa: F811
                                                             compacts):
    from harness.subscription import claude_runtime as cr
    from tests.support.claude_standin import text_of

    big = {"input_tokens": 3000, "cache_read_input_tokens": 172_000,
           "cache_creation_input_tokens": 5000, "output_tokens": 50}

    # Stand-in Anthropic reply: a summary for compaction requests, a large tool call
    # first, then an answer.
    def reply(body, n):
        if COMPACTING in text_of(body):
            return {"text": "<summary>the summary</summary>", "usage": {"input_tokens": 2000}}
        if n == 0:
            return {"tool": "mcp__haskap__nothing", "input": {"x": 1}, "usage": big}
        return {"text": "done", "usage": {"input_tokens": 1200, "output_tokens": 20}}

    world.reply = reply
    ctx = cs.concrete("claude-code", "claude-sonnet-5", behaviour)
    rt = cr.ClaudeRuntime(instructions="ROLE: probe.", context=ctx)
    rt.start()
    sid = rt.start_thread(model="claude-sonnet-5", instructions="ROLE: probe.")["id"]
    out = rt.run_turn(sid, [{"type": "text", "text": "go"}], output_schema=None, timeout=180)
    rt.close()
    assert out.status == "completed", out.error
    # 180,000 tokens of a 1,000,000-token window: compacted only when held to
    # its documented 200K, never by an undocumented setting.
    assert bool(out.context.get("compactions")) is compacts
    assert rt.boundary["context"]["settings"] == ctx.settings
    assert all(cap.control("claude-code", k).documented for k in ctx.settings)


from tests.support.kimi_fixture import kimi, needs_real_cli  # noqa: F401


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
