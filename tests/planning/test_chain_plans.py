# tests/planning/test_chain_plans.py
# Purpose: Checks how a saved chain whose primary is the GLM Coding Plan moves on, pauses and
#   resumes at a plan limit or refusal.
# Used by: pytest (scripts/run_tests.py collects it).
# The chain runs on the real pinned Claude Code against the stand-in for Z.ai's coding endpoint
# (tests/support/zai_coding_world.py). A plan limit moves the call down its saved chain to an
# API backup (the Anthropic API, on its stand-in) only with the allowance the person approved;
# without it the run pauses at the plan's limit, its work saved, and nothing is sent to the
# API; a run that resumes goes on from the entry its origin was on. The tests need the pinned
# Claude Code (`./setup.sh install claude-code`) and are marked `toolchain`.

from __future__ import annotations

import time

import pytest

from harness.agents import chain
from harness.subscription import plan_role, policy
from tests.support import chain_world as cw
from tests.support import glm_coding_fixture, provider_standin
from tests.support.chain_world import agent, definition, entry
from tests.support.claude_standin import answer_schema, minimal
from tests.support.zai_coding_world import limit, refusal

glm = glm_coding_fixture.glm
pytestmark = [pytest.mark.toolchain, glm_coding_fixture.needs_claude()]

SONNET, GPT = "anthropic/claude-sonnet-5", "openai/gpt-5.6-terra"
PLAN, API = "glm-coding/glm-5.3", SONNET
RESET = 4_102_444_800        # a time well in the future


# Stand-in reply for the plan's model: a structured answer that finishes the research call.
def answers(body, n):
    return {"structured": minimal(answer_schema(body), value=cw.FINISH_RESEARCH)}


# Provides the OpenAI and Anthropic API stand-ins (tests.support.chain_world.Apis); closes
# them after the test.
@pytest.fixture
def apis(monkeypatch):
    srv = cw.Apis(monkeypatch)
    yield srv
    srv.close()


# Saves valid stand-in API keys for Anthropic and OpenAI, alongside the GLM Coding Plan
# connection and the API stand-ins.
@pytest.fixture
def connected(glm, apis):
    from harness.runtime import provider_keys

    provider_keys.save("anthropic", provider_standin.GOOD["anthropic"])
    provider_keys.save("openai", provider_standin.GOOD["openai"])


# Returns: a ChainWorld whose definition has one "research" agent with `chain_entries`
#   (`def_` goes to the definition, other keyword arguments to ChainWorld).
def world(tmp_path, config, monkeypatch, *chain_entries, allowance=True, **kw):
    return cw.ChainWorld(tmp_path, config,
                         definition({"research": agent("research", *chain_entries)},
                                    allowance=allowance, **kw.pop("def_", {})),
                         monkeypatch, **kw)


# With the allowance approved, a 1308 plan limit hands the call to the Anthropic API backup
# once, recording the switch with the provider's reset time and a billing move to API fallback.
def test_a_plan_limit_moves_to_the_api_backup_within_the_approved_allowance(
        glm, apis, connected, tmp_path, config, monkeypatch):
    w = world(tmp_path, config, monkeypatch, entry("glm-coding", PLAN), entry("anthropic", API),
              entry("openai", GPT), allowance=True)
    glm.world.reply = lambda body, n: limit("1308", reset_at=RESET)

    out, _ = w.call("research")

    assert out is not None and len(out.approaches) == 3
    assert len(glm.world.messages_requests()) >= 1
    assert glm.world.foreign == [], "the plan's Claude Code reached only the coding endpoint"
    assert len(apis.posts("anthropic")) == 1 and apis.posts("openai") == []
    plan_call, = w.events("plan_call")
    assert plan_call["route"] == "glm-coding" and plan_call["agent_id"] == "research"
    assert plan_call["entry_index"] == 0 and plan_call["outcome"] == "paused"
    api_call, = w.events("call_dispatched")
    assert (api_call["route"], api_call["entry_index"]) == ("anthropic", 1)
    [hop] = w.transitions()
    assert (hop["from_route"], hop["to_route"], hop["outcome"]) == ("glm-coding", "anthropic", "switched")
    assert hop["cause"]["class"] == chain.LIMIT and hop["cause"]["code"] == "zai_usage_limit"
    assert hop["cause"]["reset_at"] == RESET, "the provider's own reset time, never a guess"
    assert hop["allowance_admitted"] is True and w.ledger.usd > 0
    # What moved from a plan to API keys is a billing transition, on the record
    # beside the chain's own rows.
    moves = [r for r in w.billing_rows() if r.get("to") == "api_fallback"]
    assert len(moves) == 1 and moves[0]["model"] == API
    assert w.billing.state == "api_fallback"


# Without the approved allowance a plan limit raises PlanPaused: no API request, both backups
# skipped on the spending check, and a checkpoint that resumes automatically at the reset.
def test_without_the_approved_allowance_a_plan_limit_pauses_the_run_and_sends_nothing_to_the_api(
        glm, apis, connected, tmp_path, config, monkeypatch):
    w = world(tmp_path, config, monkeypatch, entry("glm-coding", PLAN), entry("anthropic", API),
              entry("openai", GPT), allowance=False, def_={"on_exhausted": "save_and_resume"})
    glm.world.reply = lambda body, n: limit("1308", reset_at=RESET)

    with pytest.raises(plan_role.PlanPaused) as paused:
        w.call("research")

    stop = paused.value
    assert apis.posts() == [], "no paid route was reached"
    assert w.ledger.usd == 0 and w.events("call_dispatched") == []
    assert stop.failure.reset_at == RESET and stop.provider == "glm-coding"
    assert [e["outcome"] for e in stop.chain["entries"]] == ["failed", "skipped", "skipped"]
    assert [e["failed_checks"] for e in stop.chain["entries"][1:]] == [["spending"], ["spending"]]
    [event] = w.events("chain_exhausted")
    assert event["action"] == "paused" and event["reset_at"] == RESET
    token = policy.BILLING.set(w.billing)
    try:
        extra = stop.checkpoint_extra()
    finally:
        policy.BILLING.reset(token)
    assert extra["reset_at"] == RESET and extra["on_limit"] == "resume_automatically"
    assert extra["fallback_usd"] == 0 and extra["chain"]["agent"] == "research"
    skipped = [t for t in w.transitions() if t["outcome"] == "skipped"]
    assert [t["to_route"] for t in skipped] == ["anthropic", "openai"]
    assert all(t["constraints"]["spending"]["ok"] is False for t in skipped)


# A plan that does not include the model (Z.ai's 1311) is unavailable, not limited: the call
# moves on to the backup.
def test_a_plan_the_provider_will_not_serve_is_left_for_the_backup(
        glm, apis, connected, tmp_path, config, monkeypatch):
    w = world(tmp_path, config, monkeypatch, entry("glm-coding", PLAN), entry("anthropic", SONNET))
    glm.world.reply = lambda body, n: refusal("1311", "The current plan does not include this model")

    out, _ = w.call("research")

    assert out is not None and len(apis.posts("anthropic")) == 1
    [hop] = w.transitions()
    assert hop["cause"]["class"] == chain.UNAVAILABLE and hop["cause"]["code"] == "zai_plan_model"


# Z.ai's content filter (1301) is the task's failure: PlanRefused ends the call on the plan,
# and the paid backup is never asked.
def test_a_plan_that_answers_but_fails_the_task_is_not_left(
        glm, apis, connected, tmp_path, config, monkeypatch):
    w = world(tmp_path, config, monkeypatch, entry("glm-coding", PLAN), entry("anthropic", SONNET))
    glm.world.reply = lambda body, n: refusal("1301", "flagged")
    with pytest.raises(plan_role.PlanRefused):
        w.call("research")
    assert w.transitions() == [] and apis.posts() == [] and w.events("chain_exhausted") == []


# The origin's plan hit a limit and its API backup answered; the resumed run replays that
# answer from the backup's entry, asking neither again and costing nothing.
def test_a_resumed_run_continues_on_the_entry_its_origin_was_on_not_on_the_primary(
        glm, apis, connected, tmp_path, config, monkeypatch):
    entries = (entry("glm-coding", PLAN), entry("anthropic", API))
    origin = world(tmp_path / "origin", config, monkeypatch, *entries)
    glm.world.reply = lambda body, n: limit("1308", reset_at=RESET)
    first = origin.call("research", resume_dir=origin.run_dir / "conversations")[0]
    assert first is not None
    asked = (len(glm.world.messages_requests()), len(apis.posts()))
    assert asked[1] == 1, "the origin's backup answered"

    resumed = world(tmp_path / "resumed", config, monkeypatch, *entries, run_id="run-resumed")
    used: list = []
    replayed: list[bool] = []
    out, _ = resumed.call(
        "research", resume_dir=resumed.run_dir / "conversations",
        replay_from=origin.run_dir / "conversations", entries_used=used, replayed_sink=replayed)

    assert out is not None and out.approaches == first.approaches
    assert replayed == [True], "answered from what the origin finished"
    assert (len(glm.world.messages_requests()), len(apis.posts())) == asked, "nothing asked again"
    assert [(e.route, e.model) for e in used] == [("anthropic", API)]
    assert resumed.transitions() == [], "it started where the origin was: no move to record"
    assert resumed.ledger.usd == 0, "a replayed call costs nothing"


# The origin's plan call stopped at a limit; the resume goes back to that entry (not to a
# backup the origin never reached) and its call there succeeds once the limit has passed, as
# the resumed call in the paused call's conversation and plan session.
def test_a_resumed_run_whose_origin_was_still_on_the_plan_continues_the_plan_session(
        glm, apis, connected, tmp_path, config, monkeypatch):
    entries = (entry("glm-coding", PLAN), entry("anthropic", API))
    origin = world(tmp_path / "origin", config, monkeypatch, *entries, allowance=False)
    glm.world.reply = lambda body, n: limit("1308", reset_at=time.time() + 3600)
    with pytest.raises(plan_role.PlanPaused):
        origin.call("research", resume_dir=origin.run_dir / "conversations")
    assert apis.posts() == []

    resumed = world(tmp_path / "resumed", config, monkeypatch, *entries, run_id="run-resumed",
                    allowance=False)
    # The provider's limit has passed (what the person is told, and the
    # account's record of it, is the plan's own).
    monkeypatch.setattr("harness.providers.chain.routes_now", lambda: _routes_with_plan_ready())
    glm.world.reply = answers
    used: list = []
    out, _ = resumed.call("research", resume_dir=resumed.run_dir / "conversations",
                          replay_from=origin.run_dir / "conversations", entries_used=used)
    assert out is not None and [(e.route) for e in used] == ["glm-coding"]
    assert apis.posts() == [], "the backup the origin never reached was not touched"
    calls = resumed.events("plan_call")
    assert calls and calls[-1]["route"] == "glm-coding" and calls[-1]["outcome"] == "ok"
    # The same plan session: the call is recorded as resumed, in the paused call's
    # conversation and runtime session.
    [paused] = origin.events("plan_call")
    assert paused["outcome"] == "paused" and paused["thread_id"]
    assert calls[-1]["resumed"] is True
    assert (calls[-1]["conversation_id"], calls[-1]["thread_id"], calls[-1]["runtime"]["session"]) == (
        paused["conversation_id"], paused["thread_id"], paused["runtime"]["session"])


# Returns: every registered provider as a connected, permitted, ready route.
def _routes_with_plan_ready():
    from harness import providers
    from harness.providers import accounts

    return {rid: accounts.Route(a, True, True, "ready") for rid, a in providers.registry().items()}


# The post-run checks hold each call to the routes the run recorded at its start: the plan's
# entry and its API backup are on the chain's routes; a model no chain names is not.
def test_a_chain_run_passes_the_post_run_checks_on_the_routes_it_actually_used(
        glm, apis, connected, tmp_path, config, monkeypatch):
    from harness.decide import postrun
    from harness.record import events
    w = world(tmp_path, config, monkeypatch, entry("glm-coding", PLAN), entry("anthropic", API))
    w.audit.record(events.BillingRoutes(
        policy=policy.CHAINS, plan_roles=[list(r) for r in sorted(
            w.billing.plan_roles)], chain_routes=w.billing.chain_route_rows(),
        allowance_approved_usd=w.billing.allowance_usd))
    glm.world.reply = lambda body, n: limit("1308", reset_at=RESET)
    w.call("research")

    audit = w.audit.entries()
    spans = w.tracer.log.read()
    violations, _verified = postrun.check_subscription_calls(spans, audit)
    assert [v for v in violations if v.invariant == "unexpected-billing-route"] == []
    routes = postrun.billing_routes(audit)
    assert postrun.chain_kinds(routes) == {(PLAN, "plan"), (API, "api")}
    assert postrun._unexpected_api(routes, "rnd_compare", API) is False
    assert postrun._unexpected_api(routes, "rnd_compare", GPT) is True
    assert postrun._on_plan_route(routes, "rnd_compare", PLAN) is True
    assert postrun._on_plan_route(routes, "rnd_compare", API) is False
