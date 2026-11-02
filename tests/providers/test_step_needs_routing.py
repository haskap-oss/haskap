# tests/providers/test_step_needs_routing.py
# Purpose: Checks that what an agent step needs of a model, and what is turned off, hold on every
#   route its calls can take: a visual review skips a text-only backup and is never answered by
#   one, a turned-off connection stays off for a step's backups and resumed calls, and Web search
#   off holds for every step's agent.
# Used by: pytest (scripts/run_tests.py collects it).
#
# The step's call goes through the real loop call path (harness.loop.calls.SdkAgents.call) with
# the step's needs; a stand-in for the model run (sdk_stages.run_traced_role) picks the entry a
# run would begin on with chain.evaluate over the step slot's own chain, as the chain loop does.
# Connections are local records (tests/support/team_world.py); nothing is sent to a provider.

from __future__ import annotations

import asyncio
from types import SimpleNamespace

import pytest

from harness.agents import chain as chain_mod
from harness.agents import sdk_stages
from harness.loop import calls
from harness.loop.schemas import StepReviewOut
from harness.providers import accounts
from harness.subscription.policy import RunBilling
from harness.workflow import custom_workflows as cw
from tests.support import loop_world as lw
from tests.support import team_world as tw

TEXT_ONLY = tw.sel(tw.GLM_CODING, tw.GLM_PLAN)
SEES = tw.sel(tw.ANTHROPIC_API, tw.CLAUDE)


# The person's connections and saved profiles: the Evaluator reads images.
@pytest.fixture
def team_routes(monkeypatch):
    rts = tw.routes(monkeypatch)
    tw.save_team(rts, evaluator=[SEES])
    return rts


# Returns: the definition of a run whose review step s2 (the Evaluator, run as a review) has
#   chain, in its own slot.
def _definition(chain: list[dict]) -> dict:
    return {"parameters": {"agents": {"step-s2": {"profile": "evaluator", "parent": None,
                                                  "chain": chain, "edited": False}},
                           "steps": [{"id": "s2", "agent": "evaluator", "mode": "review",
                                      "needs": ["vision"]}]}}


# Makes one review call of step s2 needing image input through SdkAgents.call, with a stand-in
# model run that begins on the first entry of the slot's chain chain.evaluate passes, resuming
# at entry resume when given. Returns: (the entry index begun on or None, the CallResult).
def _review_call(tmp_path, chain: list[dict], monkeypatch, *, needs=("vision",), resume=None):
    picked: list = []

    # Stand-in for the model run: the chain a run uses for the agent the call is, held to
    # the call's needs, entry by entry as the chain loop checks them.
    async def run(**kw):
        c = chain_mod.chains_of(_definition(chain)["parameters"])[chain_mod.CURRENT_AGENT.get()]
        start = chain_mod.start_index(c, "", resume=resume)
        for i in range(start, len(c.entries)):
            checks = chain_mod.evaluate(c, i, billing=RunBilling(allowance_usd=1.0),
                                        routes=accounts.routes(), role="evaluator")
            if not chain_mod.failed(checks):
                picked.append(i)
                return StepReviewOut(verdict="accept"), None
        raise chain_mod.ChainExhaustedError(chain_mod.exhausted_view(c, []), c.name)

    monkeypatch.setattr(sdk_stages, "run_traced_role", run)
    monkeypatch.setattr(sdk_stages, "_persistence", lambda *a: {})
    monkeypatch.setattr(sdk_stages, "hook_log_for", lambda *a: None)
    agents = calls.SdkAgents(ticket=lw.ticket(), config=SimpleNamespace(repo_path=str(tmp_path), roles={},
                                                           builders=()),
                             config_path=tw.CONFIG, run_id="r", resumed_from="",
                             audit=SimpleNamespace(dir=tmp_path), ledger=None, tracer=None,
                             stages=None, team=SimpleNamespace(get=lambda role: None),
                             roles={}, definition=_definition(chain))
    res = asyncio.run(agents.call(calls.CallRequest(
        agent="s2", role="evaluator", schema="StepReviewOut", message="m", identity="i",
        state="s2", iteration=1, slot="step-s2", needs=needs)))
    return (picked[0] if picked else None), res


# J13: a visual review step skips a text-only primary for a backup that reads images; with
# only text-only entries no model answers it (the step then fails and the run is blocked,
# never accepted: tests/loops/test_composed_steps.py). Without the step's need, the text-only
# primary would have answered.
def test_a_visual_review_step_is_never_routed_to_a_text_only_model(tmp_path, monkeypatch):
    tw.routes(monkeypatch)
    at, res = _review_call(tmp_path, [TEXT_ONLY, SEES], monkeypatch)
    assert (at, res.output.verdict, res.error) == (1, "accept", "")
    at, res = _review_call(tmp_path, [TEXT_ONLY], monkeypatch)
    assert at is None and res.output is None and "No model" in res.error
    at, _res = _review_call(tmp_path, [TEXT_ONLY, SEES], monkeypatch, needs=())
    assert at == 0
    # Reset after the call: nothing leaks into the next one.
    assert chain_mod.EXTRA_NEEDS.get() == () and chain_mod.CURRENT_AGENT.get() is None


# J14: a connection turned off stays off for a step's backup and for a resumed call that would
# begin on it: the call finds nothing to run on rather than using it.
def test_a_turned_off_connection_stays_off_for_step_backups_and_resumes(tmp_path, monkeypatch):
    off = tw.route(tw.ANTHROPIC_API, "not_permitted", "Turned off in Model providers.",
                   permitted=False)
    tw.routes(monkeypatch, anthropic=off)
    at, res = _review_call(tmp_path, [TEXT_ONLY, SEES], monkeypatch)
    assert at is None and res.output is None
    at, res = _review_call(tmp_path, [TEXT_ONLY, SEES], monkeypatch, resume=1)
    assert at is None and res.output is None
    tw.routes(monkeypatch)
    assert _review_call(tmp_path, [TEXT_ONLY, SEES], monkeypatch, resume=1)[0] == 1


# J14: Web search off (in Settings, or for the workflow) holds for every step's agent, and a
# step's agent searches only when everything allows it.
def test_web_search_off_holds_for_every_step(team_routes):
    from harness.research import search_policy

    rec = {"name": "Look it up", "stages": [
        {"type": "agent", "id": "s1", "agent": "research"},
        {"type": "agent", "id": "s2", "agent": "evaluator", "do": "review", "of": "s1",
         "revisions": 0}]}

    # Settings as the person set them: Web search on or off, every profile On.
    # The retired global switch is ignored; only the profile and run decide.
    def settings(enabled: bool):
        return SimpleNamespace(enabled=enabled, paid_enabled=False, limit_per_run=10,
                               fallback=False, strict=False, mode_of=lambda pid: "on")

    params = cw.to_parameters(rec, tw.config())
    on = search_policy.compute(params, settings=settings(True))["agents"]
    assert on["step-s1"]["search"] is True
    off = search_policy.compute(params, settings=settings(False))["agents"]
    assert [off[a]["search"] for a in off] == [True, True]
    assert off["step-s1"]["reason"] == "profile_on" and off["step-s2"]["reason"] == "profile_on"
    params = cw.to_parameters({**rec, "settings": {"web_research": "off"}}, tw.config())
    off = search_policy.compute(params, settings=settings(True))["agents"]
    assert [off[s]["search"] for s in ("step-s1", "step-s2")] == [False, False]
    assert off["step-s1"]["reason"] == "run_off"


# A call made as an agent step records its step's slot on its role records (the run page
# names the step by it); any other call records none.
def test_role_records_name_the_step_a_call_ran_as():
    token = chain_mod.CURRENT_AGENT.set("step-s2")
    try:
        assert sdk_stages._step_agent() == {"agent": "step-s2"}
    finally:
        chain_mod.CURRENT_AGENT.reset(token)
    token = chain_mod.CURRENT_AGENT.set("builder-a")
    try:
        assert sdk_stages._step_agent() == {}
    finally:
        chain_mod.CURRENT_AGENT.reset(token)
