# tests/delegation/test_nested_reviewer_role.py
# Purpose: Checks that a nested Lead Reviewer counts as a helper for model conflicts and
#   billing while it is still held to reviewer independence.
# Used by: pytest (scripts/run_tests.py collects it).
#
# chain.role_of treats any agent with a parent as a helper, so a team whose
# plain Security reviewer uses model M on an API while a nested Lead Reviewer
# uses M on a subscription is no "same model on a subscription and on an API for
# one role" conflict, and the run's billing kinds (RunBilling.pair_kinds) keep
# the two apart. The nested lead's permissions stay read-only, and it stays held
# to reviewer independence at every depth.

from __future__ import annotations

import types

import pytest

from harness.agents import chain
from harness.decide import postrun
from harness.delegation import agents as dagents
from harness.subscription import policy
from harness.workflow import v4
from tests.delegation.test_delegation_agents import _events
from tests.delegation.test_nested_lead_reviewer import _reviewing_roster, _run_review
from tests.support import team_world as tw
from tests.support.team_world import (
    ANTHROPIC_API,
    CLAUDE,
    CLAUDE_SUB,
    CONFIG,
    KIMI,
    KIMI_API,
    sel,
)


# Function-scoped fixture: scratch XDG directories and stand-in routes.
# Returns: The routes and the configuration.
@pytest.fixture
def world(monkeypatch, tmp_path):
    monkeypatch.setenv("XDG_CONFIG_HOME", str(tmp_path / "cfg"))
    monkeypatch.setenv("XDG_STATE_HOME", str(tmp_path / "state"))
    rts = tw.routes(monkeypatch)
    return {"rts": rts, "cfg": tw.config()}


# Returns: Team parameters with a plain Security reviewer on Claude through the
#   Anthropic API and a Architecture reviewer as a Lead Reviewer whose nested Lead Reviewer
#   runs the same Claude model on the Claude subscription; the builder is GPT.
def _team(world) -> dict:
    tw.save_team(world["rts"])
    tw.save("lead-reviewer", sel(ANTHROPIC_API, CLAUDE), rts=world["rts"])
    tw.save("reviewer-helper", sel(KIMI_API, KIMI), rts=world["rts"])
    p = v4.build_parameters(world["cfg"],
                            variants={"reviewer-architecture": "lead-reviewer"})
    a = p["agents"]
    for k in [k for k, v in a.items() if v["parent"]]:
        del a[k]
    assert a["security-reviewer"]["profile"] == "reviewer-security"
    assert a["security-reviewer"]["chain"] == [sel(ANTHROPIC_API, CLAUDE)]
    a["design-reviewer--lead-reviewer"] = {"profile": "lead-reviewer",
                                           "parent": "design-reviewer",
                                           "chain": [sel(CLAUDE_SUB, CLAUDE)], "edited": True}
    p["delegation"] = {**p["delegation"], "enabled": True, "max_depth": 2}
    p["allowance_approved"] = True
    return p


# The same Claude model for the plain reviewer on the API and the nested lead on the
# subscription is no conflict; the slots keep their roles, the nested lead is a helper
# for chains and billing, and its kind is still a reviewer's.
def test_the_same_model_on_a_subscription_for_a_nested_lead_reviewer_is_no_conflict(world):
    p = _team(world)
    problems = [x for x in v4.check_parameters(p, world["cfg"], CONFIG)
                if x.code != "not_configured"]
    assert not [x for x in problems if "subscription and on an API" in x.message], problems
    d = v4.resolve_parameters(p, world["cfg"], CONFIG)
    chains = chain.chains_of(d["parameters"])
    assert chains["security-reviewer"].role == "security_reviewer"
    assert chains["design-reviewer"].role == "architecture_reviewer", "a slot keeps its role"
    assert chains["design-reviewer--lead-reviewer"].role == "helper"
    # Only the team's slots are reviewer slots: the nested lead never counts as a review.
    assert [c.agent_id for c in chain.reviewer_slots(chains)] == ["design-reviewer",
                                                                  "security-reviewer"]
    # The run's billing kinds: the Security reviewer's Claude is API, the nested lead's
    # Claude is the subscription, and neither is taken for the other.
    billing = policy.RunBilling()
    billing.adopt_chains(d["parameters"])
    assert billing.pair_kinds[("security_reviewer", CLAUDE)] == "api"
    assert billing.pair_kinds[("helper", CLAUDE)] == "subscription"
    assert billing.backend_for("security_reviewer", CLAUDE) == "api"
    assert ("security_reviewer", CLAUDE) not in billing.plan_roles
    assert ("helper", CLAUDE) in billing.plan_roles
    # Its permissions are still a reviewer's: it reads, never edits.
    roster = dagents.Roster(d["parameters"]["agents"])
    t = roster.get("design-reviewer--lead-reviewer")
    assert (t.kind, t.role) == ("reviewer", "helper")


# Returns: A minimal billing object with the given chains and a $10 allowance.
def _billing(chains: dict) -> object:
    return types.SimpleNamespace(blocks={}, chains=chains, allowance_usd=10.0)


# At every nesting depth a reviewer helper's entry of the candidate's family fails
# independence and another family's passes, and the profile alone marks it a reviewer.
@pytest.mark.parametrize("agent", ["security-reviewer.lead", "security-reviewer.lead.sub",
                                   "security-reviewer.lead.sub.deep"])
def test_a_nested_reviewer_at_any_depth_is_still_held_to_independence(world, agent):
    roster = _reviewing_roster(**{
        "security-reviewer.lead.sub": {"profile": "lead-reviewer",
                                       "parent": "security-reviewer.lead",
                                       "chain": [sel(KIMI_API, KIMI), sel(ANTHROPIC_API, CLAUDE)]},
        "security-reviewer.lead.sub.deep": {"profile": "reviewer-helper",
                                            "parent": "security-reviewer.lead.sub",
                                            "chain": [sel(KIMI_API, KIMI),
                                                      sel(ANTHROPIC_API, CLAUDE)]}})
    roster["security-reviewer.lead"]["chain"] = [sel(KIMI_API, KIMI), sel(ANTHROPIC_API, CLAUDE)]
    chains = chain.chains_of({"agents": roster})
    c = chains[agent]
    assert c.role == "helper" and c.parent
    token = chain.CANDIDATE_FAMILIES.set(frozenset({"moonshot"}))
    try:
        kimi = chain.evaluate(c, 0, billing=_billing(chains), routes=world["rts"],
                             role="helper", permissions="reviewer")
        claude = chain.evaluate(c, 1, billing=_billing(chains), routes=world["rts"],
                                role="helper", permissions="reviewer")
    finally:
        chain.CANDIDATE_FAMILIES.reset(token)
    assert not kimi["independence"].ok and "moonshot" in kimi["independence"].reason
    assert claude["independence"].ok and claude["independence"].applies
    # And by the profile alone, whatever permissions the call says it has.
    assert chain.is_reviewer("helper", c, None)


# The delegation records give a nested Lead Reviewer and its helper the helper billing
# role, with reviewer permissions.
def test_billing_records_classify_a_nested_lead_reviewer_as_a_helper(tmp_path):
    plan = {"security-reviewer.lead": ["security-reviewer.lead.deep"]}
    tree, top, _log = _run_review(tmp_path, plan, top_asks=("security-reviewer.lead",))
    lead = tree.nodes[top["security-reviewer.lead"]["id"]]
    assert lead.billing_role == "helper"
    assert (lead.permissions, lead.serves) == ("reviewer", "reviewer")
    audit = [*_events(tmp_path / "runs" / "run-t", "delegation_admitted"),
             *_events(tmp_path / "runs" / "run-t", "delegation_requested")]
    admitted = [e for e in audit if e["event"] == "delegation_admitted"]
    assert {e["agent"]: e["billing_role"] for e in admitted} == {
        "security-reviewer.lead": "helper", "security-reviewer.lead.deep": "helper"}
    assert set(postrun.helper_billing_roles(admitted).values()) == {"helper"}
