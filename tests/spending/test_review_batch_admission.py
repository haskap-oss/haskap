# tests/spending/test_review_batch_admission.py
# Purpose: Checks that a review round's spending batch is sized and admitted by the entries the
#   reviewers will actually run on, and that a delegated helper's admission is not refused
#   because of a request of its lead whose cost is unknown; and that such a request stays counted
#   at its worst case while every figure says it apart from the confirmed spend, a
#   conversation's spend included; and that a conversation counts a call with no known price
#   held in full, as a run does.
# Used by: pytest (scripts/run_tests.py collects it).
# Calls go through the production path (harness.loop.judge._reviews_admitted, the chain loop,
# the egress proxy and the ledger); the Kimi Platform is a stand-in (tests/support/kimi_standin.py)
# and the Claude subscription and the Anthropic API are connected and turned off, so nothing is
# sent to them.

from __future__ import annotations

import asyncio

import pytest

from harness.agents import chain
from harness.record.budget import Ledger, current_batch
from tests.support import chain_world as cw
from tests.support import kimi_standin, provider_standin
from tests.support import limit_world as lw
from tests.support.chain_world import agent, definition, entry

SONNET, OPUS = "anthropic/claude-sonnet-5", "anthropic/claude-opus-5"
K3, K26 = "kimi/kimi-k3", "kimi/kimi-k2.6"
PASS = {"message": "reviewed", "verdict": "pass", "reasoning": "The change is right.",
        "checked": ["pager.py"]}


# The Kimi Platform stand-in (answering every request with a passing verdict) with its key saved,
# and the Claude subscription and the Anthropic API connected and then turned off.
@pytest.fixture
def turned_off(tmp_path, monkeypatch):
    from harness.providers import accounts
    from harness.runtime import provider_keys

    monkeypatch.chdir(tmp_path)
    kimi = cw.KimiApi(monkeypatch)
    kimi.default = {"tool_call": ("finish", PASS)}
    provider_keys.save("kimi", kimi_standin.PLATFORM_KEY)
    provider_keys.save("anthropic", provider_standin.GOOD["anthropic"])
    lw.connect(monkeypatch, "claude-code")
    for route in ("claude-code", "anthropic"):
        accounts.set_permitted(route, False)
    yield kimi
    kimi.close()


# A run whose two reviewers begin on a connection the person turned off: the security reviewer
# on the Claude subscription, the architecture reviewer on the Anthropic API, each with a Kimi Platform
# backup. The review batch has a place for each paid backup, so both reviews run on the Kimi
# Platform, each holding half of the allowance, and nothing is refused for spending.
def test_reviewers_whose_turned_off_primaries_fall_to_paid_backups_both_review(
        tmp_path, config, monkeypatch, turned_off):
    from harness import pipeline
    from harness.agents import sdk_stages
    from harness.agents.schemas import VerdictOut
    from harness.loop import judge
    from harness.models import Role
    from harness.review import blind
    from harness.runtime import proxy as proxy_mod
    from harness.subscription import policy

    w = cw.ChainWorld(tmp_path, config, definition({
        "security-reviewer": agent("reviewer-security", entry("claude-code", SONNET),
                                   entry("kimi", K3)),
        "design-reviewer": agent("reviewer-architecture", entry("anthropic", OPUS),
                                 entry("kimi", K26))}), monkeypatch)
    picked = {Role.SECURITY_REVIEWER: w.spec(SONNET), Role.ARCHITECTURE_REVIEWER: w.spec(OPUS)}
    monkeypatch.setattr(blind, "select_reviewer_models", lambda **_: picked)
    batches = []

    # The round's reviews, both at once, each on its agent's chain (pipeline._review_all's place).
    async def review_all(builds, *_args):
        batches.append(current_batch.get())

        # One reviewer's call, as its stage makes it.
        async def one(agent_id, role, model):
            tok = chain.CURRENT_AGENT.set(agent_id)
            try:
                out, _ = await sdk_stages.run_traced_role(
                    stage="review", tracer=w.tracer, ledger=w.ledger, run_id=w.run_id,
                    audit=w.audit, role=role, spec=w.spec(model), message="Review.",
                    response_schema=VerdictOut, config=w.config, config_path=cw.CONFIG,
                    workspace=w.tmp, hook_log=(w.run_dir / "hooks.jsonl").resolve())
                return out
            finally:
                chain.CURRENT_AGENT.reset(tok)

        return [await asyncio.gather(one("security-reviewer", Role.SECURITY_REVIEWER, SONNET),
                                     one("design-reviewer", Role.ARCHITECTURE_REVIEWER, OPUS))]

    monkeypatch.setattr(pipeline, "_review_all", review_all)

    # The review stage of a round, with the run's billing, inside the egress proxy.
    async def go():
        tok = policy.BILLING.set(w.billing)
        try:
            with proxy_mod.egress(runs_root=w.root, run_id=w.run_id, ledger=w.ledger):
                return await judge._reviews_admitted(None, None, w.config, None, 1, w.audit, {},
                                                     w.ledger)
        finally:
            policy.BILLING.reset(tok)

    [verdicts] = asyncio.run(go())
    assert [v.verdict for v in verdicts] == ["pass", "pass"], w.ledger.refusals
    assert w.ledger.refusals == []
    [batch] = batches
    assert (batch.size, batch.share) == (2, pytest.approx(1.5)), batch
    holds = [e for e in w.events("call_dispatched") if e["stage"] == "review"]
    assert sorted(e["model"] for e in holds) == [K26, K3]
    assert all(e["hold_usd"] == pytest.approx(1.5) for e in holds), holds
    assert sorted(p["body"]["model"] for p in turned_off.posts) == ["kimi-k2.6", "kimi-k3"]
    assert {(t["agent_id"], t["from_route"], t["to_route"], t["outcome"])
            for t in w.transitions()} == {("security-reviewer", "claude-code", "kimi", "switched"),
                                          ("design-reviewer", "anthropic", "kimi", "switched")}


# A batch with places by role: a call of a role whose place is taken (a reviewer that moved to a
# paid entry after the batch was sized) is admitted on its own from what is free, here nothing, and
# the role the place was for still gets it.
def test_a_reviewer_outside_the_batch_never_takes_another_reviewers_place():
    from harness.record import prices
    from harness.record.budget import BudgetExceeded

    led = Ledger(run_usd_ceiling=4.0, stage_usd_ceilings={"review": 4.0},
                 prices=prices.snapshot_for([K3, K26]))
    batch = led.open_batch(stage="review", roles=("security_reviewer", "architecture_reviewer"),
                           models=[K26], size=1, shrinkable=False,
                           members={"architecture_reviewer": 1})
    token = current_batch.set(batch)
    try:
        with pytest.raises(BudgetExceeded):
            led.admit(call_id="sec", stage="review", role="security_reviewer", model=K3)
        arch = led.admit(call_id="arch", stage="review", role="architecture_reviewer", model=K26)
    finally:
        current_batch.reset(token)
        led.close_batch(batch)
    assert arch.amount == pytest.approx(4.0), "the place sized for the architecture reviewer is its own"


# A Lead Researcher's request answered 503 with no usage report is counted at its worst case
# (128,000 output tokens on GPT-5.6 Terra, more than the research stage's whole $1.50): its
# helper cannot be given a share, and the refusal says so, never "Your approved allowance for this
# run is used up." while most of the run's allowance is left, and with no figure of an ordinary
# admission it was never held to.
def test_a_helper_refused_after_its_leads_unreported_request_is_told_why():
    from harness.record import prices
    from harness.record.budget import BudgetExceeded

    terra = "openai/gpt-5.6-terra"
    led = Ledger(run_usd_ceiling=36.0, envelope_usd=40.0, stage_usd_ceilings={"compare": 1.5},
                 prices=prices.snapshot_for([terra, K3]))
    lead = led.admit(call_id="lead", stage="compare", role="rnd_compare", model=terra)
    # As the egress proxy reserves a request that names no output limit.
    rate_in, rate_out = led.prices.price(terra).bound_rates(8_000)
    limit, reserved, refusal, _ = led.reserve_request(
        call_id="lead", request_id="r1", input_usd=8_000 * rate_in, output_rate=rate_out,
        requested=prices.DEFAULT_OUTPUT_LIMIT, minimum=prices.MIN_OUTPUT)
    assert not refusal and limit == prices.DEFAULT_OUTPUT_LIMIT and reserved > lead.amount
    led.request_done("lead", "r1", None)           # 503, no usage report
    with pytest.raises(BudgetExceeded) as stop:
        led.admit_child(call_id="helper", parent_call="lead", stage="compare", role="helper",
                        model=K3)
    assert stop.value.scope == "delegation"
    assert stop.value.unknown_usd == pytest.approx(reserved)
    assert "no usage report" in str(stop.value)
    words = chain.admission_words(stop.value, "compare")
    assert "allowance for this run is used up" not in words
    assert words.startswith("The agent that asked for this helper has too little of its share")
    assert f"${reserved:.2f}" in words
    c = chain.AgentChain("research.helper", "research-helper", "helper",
                         (chain.Entry("kimi", K3),))
    view = chain.allowance_view(led, c, "helper", stage="compare")
    assert view["left_usd"] > 30 and "needed_usd" not in view


# The strict count stays: a request answered with no usage report is counted at its worst case
# through its call's settlement, into the run's recorded spend, a resumed run and the refusal that
# follows. Each keeps that worst case apart (unreported_usd), so a page says the confirmed spend
# and what is held, and the refusal says the held part is not confirmed spending.
def test_unreported_usage_is_counted_in_full_and_said_apart_from_confirmed_spend():
    from harness.agents import sdk_stages
    from harness.models import Role
    from harness.record import prices
    from harness.record.budget import BudgetExceeded
    from harness.subscription import continuation

    terra = "openai/gpt-5.6-terra"
    led = Ledger(run_usd_ceiling=36.0, envelope_usd=40.0, prices=prices.snapshot_for([terra]))
    hold = led.admit(call_id="lead", stage="compare", role="rnd_compare", model=terra)
    rate_in, rate_out = led.prices.price(terra).bound_rates(8_000)
    for rid in ("r1", "r2"):
        _limit, reserved, refusal, _ = led.reserve_request(
            call_id="lead", request_id=rid, input_usd=8_000 * rate_in, output_rate=rate_out,
            requested=prices.DEFAULT_OUTPUT_LIMIT, minimum=prices.MIN_OUTPUT)
        assert not refusal
    led.request_done("lead", "r1", 0.10)           # answered, usage reported
    led.request_done("lead", "r2", None)           # 503, no usage report

    class Audit:
        def __init__(self):
            self.records = []

        def record(self, e):
            self.records.append(e)

    audit = Audit()
    total, _tin, _tout = sdk_stages._settle(led, audit, hold, None, stage="compare",
                                            role=Role.RND_COMPARE, builder_id=None, model=terra,
                                            outcome="error", unwinding=True)
    assert total == pytest.approx(0.10 + reserved), "counted in full, never assumed free"
    assert led.usd == pytest.approx(total) and led.left() == pytest.approx(36.0 - total)
    assert led.unreported_usd == pytest.approx(reserved)
    charged = audit.records[-1]
    assert charged.calculated_usd == pytest.approx(total)
    assert charged.unreported_usd == pytest.approx(reserved)
    summary = led.summary()
    assert summary["unreported_usd"] == pytest.approx(reserved)
    # The pause panel's figures: spent in full, the held part said apart.
    fig = continuation._figures({"spend": summary, "envelope_usd": 40.0, "working_usd": 36.0}, {})
    assert fig["spent_usd"] == pytest.approx(total, abs=1e-4)
    assert fig["unreported_usd"] == pytest.approx(reserved, abs=1e-4)
    # A resumed run carries it, and its refusal says what is held is not spending.
    resumed = Ledger(run_usd_ceiling=summary["usd"], envelope_usd=summary["usd"], prices=led.prices)
    resumed.carry(summary)
    assert resumed.unreported_usd == pytest.approx(reserved)
    with pytest.raises(BudgetExceeded) as stop:
        resumed.check(stage="compare")
    assert stop.value.unknown_usd == pytest.approx(reserved)
    words = chain.admission_words(stop.value, "compare")
    assert words.startswith("Your approved allowance for this run is used up.")
    assert (f"Up to ${reserved:.2f} of what is counted against it is held for requests whose usage "
            "was not reported") in words and "not confirmed spending" in words
    c = chain.AgentChain("research.compare", "research", "rnd_compare", (chain.Entry("openai", terra),))
    view = chain.allowance_view(resumed, c, "rnd_compare", stage="compare")
    assert view["spent_usd"] == pytest.approx(total) and view["unreported_usd"] == pytest.approx(reserved)


# A conversation's spend (Task Planner, Designer) is kept like a run's: each turn's ledger
# adds what it charged, the worst case of a request with no usage report included, and the
# part held for it is kept apart across turns and on disk, and said apart in Troubleshooting.
def test_a_conversation_keeps_what_is_held_for_unreported_usage_apart_from_its_spend(tmp_path):
    from harness.agents import sdk_stages
    from harness.decide import spec_session
    from harness.models import Role
    from harness.record import prices
    from harness.ui import troubleshooting

    terra = "openai/gpt-5.6-terra"

    # One turn on a fresh ledger (the page makes one per turn): one request answered and
    # reported, and one answered with no usage report when unreported is set.
    def turn(session, unreported: bool) -> float:
        led = Ledger(run_usd_ceiling=36.0, envelope_usd=40.0, prices=prices.snapshot_for([terra]))
        mark = spec_session.ledger_mark(led)
        hold = led.admit(call_id="spec", stage="spec", role="spec", model=terra)
        rate_in, rate_out = led.prices.price(terra).bound_rates(8_000)
        held = 0.0
        for rid in ("r1", "r2") if unreported else ("r1",):
            _limit, reserved, refusal, _ = led.reserve_request(
                call_id="spec", request_id=rid, input_usd=8_000 * rate_in, output_rate=rate_out,
                requested=prices.DEFAULT_OUTPUT_LIMIT, minimum=prices.MIN_OUTPUT)
            assert not refusal
            if rid == "r2":
                held = reserved
        led.request_done("spec", "r1", 0.10)
        if unreported:
            led.request_done("spec", "r2", None)
        sdk_stages._settle(led, None, hold, None, stage="spec", role=Role.PLANNER, builder_id=None,
                           model=terra, outcome="ok", unwinding=True)
        session.add_spend(led, mark)
        return held

    s = spec_session.Session(session_id=spec_session.new_session_id(), objective="add export")
    held = turn(s, unreported=True)
    turn(s, unreported=False)
    assert held > 0
    assert s.spend_usd == pytest.approx(0.20 + held, abs=1e-5), "counted in full, never assumed free"
    assert s.spend_unreported_usd == pytest.approx(held, abs=1e-5)
    spec_session.save(s, tmp_path)
    again = spec_session.load(tmp_path, s.session_id)
    assert again.spend_unreported_usd == pytest.approx(held, abs=1e-5)
    report = troubleshooting.build_session(again.to_json())["summary"]["spending"]
    assert report["spent_usd"] == pytest.approx(0.20 + held, abs=1e-5)
    assert report["unreported_usd"] == pytest.approx(held, abs=1e-5)


# A conversation counts a call whose usage has no known price as a run counts it: held in full
# (Ledger.unresolve, or Ledger.abandon for a call the turn left running), in its spend and in the
# part held for unreported usage. So when the turn goes on to an entry that answers, and when the
# turn ends on it; nothing is counted twice.
@pytest.mark.parametrize("ending", ["answered", "failed", "left running"])
def test_a_conversation_counts_a_call_with_no_known_price_held_in_full(tmp_path, config,
                                                                       monkeypatch, ending):
    from harness.agents import sdk_stages
    from harness.agents import spec as spec_mod
    from harness.decide import spec_session
    from harness.models import Role
    from harness.record import prices

    terra = "openai/gpt-5.6-terra"
    config = config.model_copy(update={"runs_root": tmp_path / "runs"})
    tickets = tmp_path / "tickets"
    s = spec_session.Session(
        session_id=spec_session.new_session_id(), objective="fix total",
        planner={"model": terra, "route": "openai", "allowance_usd": 5.0,
                 "chain": [{"route": "openai", "model": terra}]})
    spec_session.append(s, "human", "fix total")
    spec_session.save(s, tickets)
    # The call's answers name a model the price table does not know.
    monkeypatch.setattr(sdk_stages, "usage_of", lambda c: (0.0, 5_000, 500))
    held: list[float] = []

    # One turn: a call admitted on the planner's model, one request answered, then the call
    # fails on a model with no known price, or is left running when the turn fails.
    async def drive(tracer, ledger):
        mark = spec_session.ledger_mark(ledger)
        hold = ledger.admit(call_id="spec-1", stage="spec", role="spec", model=terra)
        held.append(hold.amount)
        rate_in, rate_out = ledger.prices.price(terra).bound_rates(8_000)
        ledger.reserve_request(call_id="spec-1", request_id="r1", input_usd=8_000 * rate_in,
                               output_rate=rate_out, requested=prices.DEFAULT_OUTPUT_LIMIT,
                               minimum=prices.MIN_OUTPUT)
        ledger.request_done("spec-1", "r1", 0.01)
        if ending == "left running":
            raise RuntimeError("the turn failed")
        sdk_stages._settle(ledger, None, hold, None, stage="spec", role=Role.SPEC,
                           builder_id=None, model="acme/unpriced", outcome="error",
                           unwinding=True)
        if ending == "failed":
            raise RuntimeError("no entry could answer")
        s.add_spend(ledger, mark)
        spec_session.save(s, tickets)
        return s

    run = spec_mod.metered_run(session=s, run_id=f"run-{ending.replace(' ', '-')}", config=config,
                               config_path=tmp_path / "pipeline.yaml", tickets_root=tickets,
                               drive=drive)
    if ending == "answered":
        asyncio.run(run)
    else:
        with pytest.raises(RuntimeError):
            asyncio.run(run)
    again = spec_session.load(tickets, s.session_id)
    assert held and held[0] > 0.01
    assert again.spend_usd == pytest.approx(held[0], abs=1e-6), "held in full, never left out"
    assert again.spend_unreported_usd == pytest.approx(held[0], abs=1e-6)
