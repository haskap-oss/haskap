# tests/execution/test_chain_start_screen.py
# Purpose: Checks, as behaviour (calls made, stand-in requests, definitions and the routing
#   summary, never wording), reviewer independence across a builder's chain, a lead reviewer's
#   slot role, and paid web search as a paid route on the chains and the Start screen.
# Used by: pytest (scripts/run_tests.py collects it).
# Reviewer independence: a builder that moves to a backup writes the candidate in that backup's
# family. Start notes which backup would leave a reviewer slot with nobody independent to review
# it, and stops only when the entry the builder would begin on already does; the run refuses such
# a move when it comes to it, so no build is paid for on a route that can never be reviewed, and
# the chain ends the way every chain ends. A reviewer's helpers never count as an extra review.
# Slot roles: a Lead Reviewer in the Architecture reviewer slot is the architecture reviewer, exactly as
# the plain reviewer in that slot is, for conflicts, chains and billing.
# Paid web search: a run is given a search key only when the person selected the paid Kimi
# Platform search and approved the allowance (never by itself, never as a fallback); the Start
# screen lists it among the paid routes; a search that is made is charged to the run's ledger.

from __future__ import annotations

import argparse
import asyncio
import json
from pathlib import Path

import pytest

from harness.agents import chain
from harness.research import run as research_run
from harness.runtime import agent_profiles as ap
from harness.subscription import plan_role, policy
from harness.workflow import agents as wa
from harness.workflow import v4
from tests.execution import test_chain_execution as chain_tests
from tests.support import chain_world as cw
from tests.support import team_world as tw
from tests.support.chain_world import agent, definition, entry
from tests.support.team_world import CONFIG, sel

KIMI, GPT, SONNET = chain_tests.KIMI, chain_tests.GPT, chain_tests.SONNET
chain_world = chain_tests.world
# The fixtures of the chain tests (the Anthropic, OpenAI and Kimi Platform
# stand-ins, the saved keys).
apis, connected, kimi_api = chain_tests.apis, chain_tests.connected, chain_tests.kimi_api

ROOT = Path(__file__).resolve().parents[2]


# ================================================================== reviewer independence: at run time

# Returns: agents for a builder, a security reviewer and an architecture reviewer with the given chain
# entries, plus any `extra` agents.
def _team(builder, security, design, **extra):
    agents = {"builder-a": agent("builder", *builder),
              "security-reviewer": agent("reviewer-security", *security),
              "design-reviewer": agent("reviewer-architecture", *design)}
    agents.update(extra)
    return agents


# With its Kimi primary out of balance, a builder is not moved to an Anthropic backup that would
# leave the security reviewer (also Anthropic) not independent: nothing is sent, the backup is
# skipped on independence, and the chain pauses with each entry's reason.
def test_a_builder_is_not_moved_to_a_backup_no_reviewer_could_independently_review(
        tmp_path, config, monkeypatch, kimi_api, apis, connected):
    from harness.agents.schemas import BuilderOut
    from harness.models import Role

    w = chain_world(tmp_path, config, monkeypatch, _team(
        [entry("kimi", KIMI), entry("anthropic", SONNET)],
        security=[entry("anthropic", SONNET)], design=[entry("openai", GPT)]))
    kimi_api.default = cw.kimi_balance()       # the primary is out of balance

    with pytest.raises(plan_role.PlanPaused) as stopped:
        w.call("builder-a", role=Role.BUILDER, schema=BuilderOut, stage="build", message="Build.")

    # Nothing was sent to the backup: the build was not paid for on a route that
    # could never be reviewed. The chain ended the way every chain ends: a pause
    # (a limit is among the reasons) with each entry's reason.
    assert apis.posts() == []
    entries = stopped.value.chain["entries"]
    assert [(e["route"], e["outcome"]) for e in entries] == [("kimi", "failed"),
                                                             ("anthropic", "skipped")]
    assert entries[1]["failed_checks"] == ["independence"]
    assert "Security reviewer" in entries[1]["reason"], "the reviewer slot it would leave is named"
    [hop] = w.transitions()
    assert hop["outcome"] == "skipped" and hop["to_route"] == "anthropic"
    assert hop["constraints"]["independence"]["ok"] is False
    assert hop["constraints"]["capability"]["ok"] and hop["constraints"]["availability"]["ok"]
    [event] = w.events("chain_exhausted")
    assert event["agent_id"] == "builder-a" and event["action"] == "paused"
    assert [e["outcome"] for e in event["entries"]] == ["failed", "skipped"]


# A Lead Reviewer whose only own model is in the builder's backup family is not rescued by its
# helper on another family: the helper reviews nothing by itself, so the move fails independence.
def test_a_reviewers_helper_is_not_a_review_and_never_rescues_a_reviewer_slot(
        tmp_path, config, monkeypatch, kimi_api, apis, connected):
    agents = _team(
        [entry("kimi", KIMI), entry("anthropic", SONNET)],
        security=[entry("anthropic", SONNET)], design=[entry("openai", GPT)],
        **{"security-reviewer--reviewer-helper": agent(
            "reviewer-helper", entry("openai", GPT), parent="security-reviewer")})
    agents["security-reviewer"] = agent("lead-reviewer", entry("anthropic", SONNET))
    chains = chain.chains_of(definition(agents)["parameters"])
    assert [c.agent_id for c in chain.reviewer_slots(chains)] == [
        "design-reviewer", "security-reviewer"]
    billing = policy.RunBilling.from_definition(definition(agents), None)
    refused = chain.evaluate(chains["builder-a"], 1, billing=billing, routes=_rts(), role="builder")
    assert chain.failed(refused) == ["independence"]
    assert "Security reviewer" in refused["independence"].reason or \
        "Lead Reviewer" in refused["independence"].reason


# Returns: an accounts.Route for every registered adapter, connected and permitted, "ready"
# unless `state` names another state for it.
def _rts(**state):
    from harness import providers
    from harness.providers import accounts

    return {rid: accounts.Route(a, True, True, state.get(rid, "ready"),
                                "stand-in" if state.get(rid, "ready") != "ready" else "")
            for rid, a in providers.registry().items()}


# A builder that worked on one family and moves to another wrote the candidate in both, so a
# reviewer must be outside both: `worked` families count as authors when checking independence.
def test_the_families_a_call_already_worked_in_count_as_authors_when_it_moves_on():
    agents = _team([entry("kimi", KIMI), entry("anthropic", SONNET)],
                   security=[entry("kimi", KIMI), entry("openai", GPT)],
                   design=[entry("openai", GPT)])
    chains = chain.chains_of(definition(agents)["parameters"])
    billing = policy.RunBilling.from_definition(definition(agents), None)

    # Returns: the failed checks for moving builder-a to its backup, given extra evaluate kwargs.
    def check(**kw):
        return chain.failed(chain.evaluate(chains["builder-a"], 1, billing=billing,
                                           routes=_rts(), role="builder", **kw))

    assert check() == [], "the Kimi primary did nothing: the security reviewer keeps OpenAI"
    # But had it worked, OpenAI is still independent; Kimi-only reviewers would not be.
    assert check(worked=frozenset({"moonshot"})) == []
    only_kimi = _team([entry("kimi", KIMI), entry("anthropic", SONNET)],
                     security=[entry("kimi", KIMI)], design=[entry("openai", GPT)])
    chains = chain.chains_of(definition(only_kimi)["parameters"])
    billing = policy.RunBilling.from_definition(definition(only_kimi), None)
    assert check() == [], "backup alone: the reviewer's Kimi is independent of Anthropic"
    assert check(worked=frozenset({"moonshot"})) == ["independence"], \
        "the primary worked on it first: now Kimi wrote part of it"


# A builder's move to a backup fails no check when the run has no reviewer slot.
def test_a_run_that_has_no_reviewer_slot_has_nothing_to_leave_unreviewed():
    agents = {"builder-a": agent("builder", entry("kimi", KIMI), entry("anthropic", SONNET))}
    chains = chain.chains_of(definition(agents)["parameters"])
    billing = policy.RunBilling.from_definition(definition(agents), None)
    assert chain.failed(chain.evaluate(chains["builder-a"], 1, billing=billing, routes=_rts(),
                                       role="builder")) == []


# ================================================================== reviewer independence: at Start

# Provides isolated config and state folders, stand-in routes for every connection
# (tw.routes), the trial-mode config and the monkeypatch, as {"rts", "cfg", "mp"}.
@pytest.fixture
def world(monkeypatch, tmp_path):
    monkeypatch.setenv("XDG_CONFIG_HOME", str(tmp_path / "cfg"))
    monkeypatch.setenv("XDG_STATE_HOME", str(tmp_path / "state"))
    rts = tw.routes(monkeypatch)
    return {"rts": rts, "cfg": tw.config(), "mp": monkeypatch}


# Saves a focused-change team with the given builder and reviewer chains and fixed models for
# the other roles.
def _save(world, *, builder, security, design):
    # Documentation builds the change with the builder: on the builder's model.
    tw.save_team(world["rts"], builder=builder, reviewer_security=security,
                 reviewer_architecture=design, research=[sel("kimi", tw.KIMI)],
                 coordinator=[sel("openai", tw.GPT2)], dependency_check=[sel("openai", tw.GPT2)],
                 escalation=[sel("openai", tw.GPT2)], documentation=builder[:1])


# Returns: v4 parameters built from the saved profiles, with the allowance approved.
def _params(world, **kw):
    p = v4.build_parameters(world["cfg"], **kw)
    return {**p, "allowance_approved": True}


# Returns: the Start screen's team payload for parameters `p` under routes `rts` (default the
# world's).
def _payload(world, p, rts=None):
    return v4.team_payload(p, world["cfg"], CONFIG, rts=rts or world["rts"])


# Returns: the payload's reviewer_independence notes.
def _independence_notes(team):
    return [n for n in team["notes"] if n.get("kind") == "reviewer_independence"]


# A builder backup on the reviewers' only family gives one reviewer_independence note naming the
# builder, the backup and the reviewer slots, and Start stays allowed.
def test_start_says_which_backup_would_leave_a_reviewer_nobody_independent_and_allows_start(world):
    _save(world, builder=[sel("anthropic", tw.CLAUDE), sel("openai", tw.GPT)],
          security=[sel("openai", tw.GPT2)], design=[sel("openai", tw.GPT2)])
    p = _params(world)
    team = _payload(world, p)
    assert [x for x in team["problems"] if x["code"] == "unavailable"] == [], "Start is allowed"
    assert v4.availability_problems(v4.resolve_parameters(p, world["cfg"], CONFIG)) == []
    [note] = _independence_notes(team)
    assert note["agent"] == "builder-a"
    assert note["backup"] == {"route": "openai", "model": tw.GPT}
    assert note["reviewers"] == ["design-reviewer", "security-reviewer"] or \
        sorted(note["reviewers"]) == ["design-reviewer", "security-reviewer"]
    assert "Builder" in note["message"] and "Security reviewer" in note["message"]
    assert "backup" in note["message"] and "OpenAI" in note["message"]


# No independence note is made when every reviewer also has a model outside the backup's family.
def test_no_note_is_made_when_every_reviewer_keeps_a_model_outside_the_backups_family(world):
    _save(world, builder=[sel("anthropic", tw.CLAUDE), sel("openai", tw.GPT)],
          security=[sel("openai", tw.GPT2), sel("kimi", tw.KIMI)],
          design=[sel("openai", tw.GPT2), sel("kimi", tw.KIMI)])
    assert _independence_notes(_payload(world, _params(world))) == []


# With the builder's primary disconnected, it would begin on a backup no reviewer is independent
# of: Start is blocked on both reviewer slots' chains, and allowed again once reconnected.
def test_start_is_stopped_when_the_entry_the_builder_begins_on_now_leaves_a_reviewer_nobody(world):
    _save(world, builder=[sel("anthropic", tw.CLAUDE), sel("openai", tw.GPT)],
          security=[sel("openai", tw.GPT2)], design=[sel("openai", tw.GPT2)])
    p = _params(world)
    # Anthropic is disconnected: the builder would begin on its OpenAI backup, which
    # no reviewer is independent of.
    gone = tw.routes(world["mp"], connected=("openai", "kimi", "chatgpt"))
    team = _payload(world, p, gone)
    blocked = [x for x in team["problems"] if x["code"] == "unavailable"
               and x["path"].endswith(".chain") and "reviewer" in x["path"]]
    assert {x["path"] for x in blocked} == {"parameters.agents.security-reviewer.chain",
                                            "parameters.agents.design-reviewer.chain"}
    assert {x["anchor"] for x in blocked} == {"#agent-profiles/reviewer-security",
                                              "#agent-profiles/reviewer-architecture"}
    d = v4.resolve_parameters(p, world["cfg"], CONFIG)
    assert any(x.path.endswith("security-reviewer.chain") for x in v4.availability_problems(d, gone))
    # Connected again, Start is allowed (and only the backups are noted).
    back = tw.routes(world["mp"])
    assert [x for x in _payload(world, p, back)["problems"] if x["code"] == "unavailable"] == []


# A Lead Builder's helper whose backup is on the reviewers' family gets the independence note,
# and the lead itself does not.
def test_a_builders_helper_moving_to_a_backup_is_noted_with_the_reviewers_it_would_leave(world):
    tw.save_team(world["rts"], reviewer_security=[sel("openai", tw.GPT2)],
                 reviewer_architecture=[sel("openai", tw.GPT2)],
                 documentation=[sel("anthropic", tw.CLAUDE)])
    tw.save("lead-builder", sel("anthropic", tw.CLAUDE), rts=world["rts"])
    tw.save("builder-helper", sel("anthropic", tw.CLAUDE2), sel("openai", tw.GPT), rts=world["rts"])
    p = _params(world, stack=["prepare", "implement-delegated", "independent-review"],
                variants={"builder": "lead-builder"})
    team = _payload(world, p)
    notes = _independence_notes(team)
    assert [n["agent"] for n in notes] == ["builder-a--builder-helper"]
    assert notes[0]["backup"]["route"] == "openai"


# ================================================================== the slot's role

SLOTS = {"security-reviewer": ("reviewer-security", "security_reviewer"),
         "design-reviewer": ("reviewer-architecture", "architecture_reviewer")}


# Builds delegated parameters whose two reviewers use the same model on routes of the given
# kinds (one on a plan and one on an API is a conflict only if both have the same role), with
# `profile` in `slot`.
# Returns: the derived parameters (wa.derive).
def _reviewer_params(world, slot, profile, *, security_kind="chatgpt", design_kind="chatgpt"):
    p = v4.build_parameters(world["cfg"], builders=1)
    G = "openai/gpt-5.6-terra"
    chains = {
        "research": ("research", [sel("openai", G)]),
        "builder-a": ("builder", [sel("anthropic", "anthropic/claude-sonnet-5")]),
        "security-reviewer": ("reviewer-security", [sel(security_kind, G)]),
        "design-reviewer": ("reviewer-architecture", [sel(design_kind, G)]),
        "coordinator": ("coordinator", [sel("anthropic", "anthropic/claude-opus-5")]),
        "dependency-check": ("dependency-check", [sel("anthropic", "anthropic/claude-sonnet-5")]),
        "escalation": ("escalation", [sel("anthropic", "anthropic/claude-sonnet-5")])}
    chains[slot] = (profile, chains[slot][1])
    p["agents"] = {sid: {"profile": pr, "parent": None, "chain": ch, "edited": False}
                   for sid, (pr, ch) in chains.items()}
    p["delegation"] = {**p.get("delegation", {}), "enabled": True}
    return wa.derive(p)


# A Lead Reviewer in either reviewer slot takes that slot's role and gives the same roles, pairs,
# billing kinds, plan roles and (no) problems as the plain reviewer profile there.
@pytest.mark.parametrize("slot", sorted(SLOTS))
def test_a_lead_reviewer_in_a_reviewer_slot_behaves_as_the_plain_reviewer_in_that_slot(world, slot):
    plain, role = SLOTS[slot]
    assert ap.BY_ID["lead-reviewer"].role == "security_reviewer", "the profile alone says one role"

    # Returns: problems, roles, pairs and billing facts for the team with `profile` in the slot.
    def run(profile):
        params = _reviewer_params(world, slot, profile, security_kind="openai",
                                  design_kind="chatgpt")
        chains = chain.chains_of(params)
        billing = policy.RunBilling.from_definition({"version": 4, "parameters": params}, None)
        return {"problems": [(x.path, x.message) for x in wa.check(params)],
                "role": chains[slot].role,
                "roles": {a: c.role for a, c in chains.items()},
                "pairs": (chain.pairs(chains, "api"), chain.pairs(chains, "subscription")),
                "kinds": dict(billing.pair_kinds),
                "plan_roles": set(billing.plan_roles)}

    lead, base = run("lead-reviewer"), run(plain)
    assert lead["role"] == base["role"] == role
    assert lead["roles"] == base["roles"]
    assert lead["pairs"] == base["pairs"] and lead["kinds"] == base["kinds"]
    assert lead["plan_roles"] == base["plan_roles"]
    assert lead["problems"] == base["problems"], "a conflict for the lead only is the defect"
    assert lead["problems"] == [], "no conflict at all, the kind of model included"
    # The lead variant is a real choice for the slot (nothing else refused it).
    assert not [m for _p, m in lead["problems"] if "can be" in m]


# Lead Builder and Lead Researcher take their slots' roles; helpers, and a lead reviewer placed as
# another agent's child, are "helper".
def test_a_lead_builder_and_a_lead_researcher_keep_their_slots_roles_and_a_helper_its_own(world):
    for aid, profile, role in (("builder-a", "lead-builder", "builder"),
                               ("research", "lead-researcher", "rnd_compare"),
                               ("builder-a", "builder", "builder")):
        assert chain.role_of(aid, profile) == role
    assert chain.role_of("builder-a--builder-helper", "builder-helper", "builder-a") == "helper"
    assert chain.role_of("security-reviewer--reviewer-helper", "reviewer-helper",
                         "security-reviewer") == "helper"
    # A lead reviewer that is somebody's child is a helper, neither a slot's role
    # nor its profile's (never a second Security reviewer).
    assert chain.role_of("design-reviewer", "lead-reviewer", "builder-a") == "helper"


# ================================================================== paid web search

# Provides the world with web search on and paid search allowed in the web search settings (paid
# search still chosen per run) and an all-subscription team saved (no API route in any chain).
# Keys are held by _hold_search_keys.
@pytest.fixture
def searchable(world):
    from harness.runtime import search_settings

    search_settings.save({"enabled": True, "paid_enabled": True})
    tw.save_team(world["rts"], builder=[sel("chatgpt", tw.GPT)],
                 research=[sel("chatgpt", tw.GPT2)],
                 reviewer_security=[sel("claude-code", tw.CLAUDE)],
                 reviewer_architecture=[sel("claude-code", tw.CLAUDE2)],
                 coordinator=[sel("chatgpt", tw.GPT2)], dependency_check=[sel("chatgpt", tw.GPT2)],
                 escalation=[sel("chatgpt", tw.GPT2)], documentation=[sel("chatgpt", tw.GPT2)])
    return world


# Makes accounts.routes report ChatGPT, Claude Code and the `held` connections as connected; a
# held "glm" is reported as unsupported (its adapter's reason), whatever key is saved.
# Returns: the routes.
def _hold_search_keys(world, *held):
    from harness import providers

    over = ({"glm": tw.route("glm", "unsupported", providers.adapter("glm").unsupported)}
            if "glm" in held else {})
    return tw.routes(world["mp"], connected=("chatgpt", "claude-code",
                                             *(h for h in held if h != "glm")), **over)


# Resolves `p` into a definition and asks the CLI which key names a run of it is given.
# Returns: (key names, definition).
def _keys_for(world, p):
    from harness import cli

    d = v4.resolve_parameters(p, world["cfg"], CONFIG)
    args = argparse.Namespace(func=cli.cmd_run, workflow_json=json.dumps(d))
    return cli._definition_key_names(args, world["cfg"]), d


# A subscription-only team without approval gets no search key, no note and no allowance; with
# web search turned on it lists Kimi Platform search as a paid route and Start waits for the
# limit, still without a key.
@pytest.mark.usefixtures("web_search_on")
def test_a_team_with_no_api_route_and_no_approval_is_given_no_search_key(searchable):
    rts = _hold_search_keys(searchable, "kimi", "glm")
    p = {**v4.build_parameters(searchable["cfg"]), "allowance_approved": False}
    assert wa.has_api_route(p["agents"]) is False, "nothing in any chain is billed per token"
    names, _d = _keys_for(searchable, p)
    assert "KIMI_API_KEY" not in names and "ZAI_API_KEY" not in names
    team = _payload(searchable, p, rts)
    # A subscription-only team includes no paid route by default.
    # Its researcher on ChatGPT searches with the plan's own search,
    # so there is no note, no spending limit to set and nothing blocking Start.
    assert [n for n in team["notes"] if n.get("kind") == "web_search_off"] == []
    assert team["routing"]["requires_allowance"] is False and team["allowance"]["required"] is False
    assert team["routing"]["possible_api_routes"] == []
    assert not any(x.get("code") == "allowance_not_approved" for x in team["problems"])
    # Paid search chosen by the person: search is a paid route of the run, listed, and
    # Start waits for the API spending limit.
    p = {**p, "search_connection": "kimi"}
    team = _payload(searchable, p, rts)
    assert [n for n in team["notes"] if n.get("kind") == "web_search_off"] == []
    assert team["routing"]["requires_allowance"] is True and team["allowance"]["required"] is True
    assert any(x.get("code") == "allowance_not_approved" for x in team["problems"])
    names, _d = _keys_for(searchable, p)
    assert "KIMI_API_KEY" not in names, "chosen, but no limit set: still no key"
    search = [r for r in team["routing"]["possible_api_routes"] if r.get("kind") == "web_search"]
    assert [(r["agent"], r["route"], r["model"]) for r in search] == [
        ("research", "kimi", "Web search (Kimi Platform)")]
    assert search[0]["model"] and set(team["routing"]) == {
        "api_assigned", "subscription_with_backup", "possible_api_routes", "requires_allowance",
        "allowance_usd", "on_exhaustion", "web_search_note"}


# With approval and search selected, the run gets only the Kimi Platform key and both routing
# summaries list it; without search selected, or with only an unsupported GLM key, no key is given.
@pytest.mark.usefixtures("web_search_on")
def test_with_the_approval_the_run_is_given_the_search_key_it_would_use_and_the_summary_lists_it(
        searchable):
    p = {**v4.build_parameters(searchable["cfg"]), "allowance_approved": True,
         "search_connection": "kimi"}
    _hold_search_keys(searchable, "kimi", "glm")
    names, d = _keys_for(searchable, p)
    assert "KIMI_API_KEY" in names and "ZAI_API_KEY" not in names, "only the key it searches with"
    # An approval with no paid search selected (search left as it was) gives no
    # search key: paid search is never chosen by itself.
    old = {k: v for k, v in p.items() if k != "search_connection"}
    assert "KIMI_API_KEY" not in _keys_for(searchable, old)[0]
    rts = _hold_search_keys(searchable, "kimi", "glm")
    team = _payload(searchable, p, rts)
    assert [n for n in team["notes"] if n.get("kind") == "web_search_off"] == []
    assert [r["model"] for r in team["routing"]["possible_api_routes"]] == [
        "Web search (Kimi Platform)"]
    # chain.routing_summary (the chain loop's own) says the same.
    again = chain.routing_summary(d, rts)
    assert again["possible_api_routes"] == team["routing"]["possible_api_routes"]
    assert again["requires_allowance"] is True
    # Kimi gone: the GLM API key held is never a search key (the GLM API is no
    # longer supported), so nothing is listed and no key is given.
    rts = _hold_search_keys(searchable, "glm")
    names, d = _keys_for(searchable, p)
    assert "ZAI_API_KEY" not in names and "KIMI_API_KEY" not in names
    team = _payload(searchable, p, rts)
    assert team["routing"]["possible_api_routes"] == []
    assert chain.routing_summary(d, rts)["possible_api_routes"] == []


# Web search disabled for the run (search_mode "disable") gives no search key despite approval
# and a held Kimi Platform key, lists no search route, asks no allowance, and makes one note;
# with another level and Kimi search selected the key is given again; the web_search setting
# of an unsupported development version is refused.
@pytest.mark.usefixtures("web_search_on")
def test_with_web_search_off_the_run_gets_no_search_key_even_with_the_allowance_approved(
        searchable):
    rts = _hold_search_keys(searchable, "kimi")
    p = {**v4.build_parameters(searchable["cfg"]), "allowance_approved": True,
         "search_mode": "disable"}
    names, d = _keys_for(searchable, p)
    assert d["parameters"]["search_mode"] == "disable", "the setting is saved with the run"
    assert "KIMI_API_KEY" not in names and "ZAI_API_KEY" not in names
    from harness.research import search_policy

    assert search_policy.paid_refusal(d) == "web search is off for this run"
    team = _payload(searchable, p, rts)
    assert team["routing"]["possible_api_routes"] == []
    assert team["routing"]["requires_allowance"] is False
    assert chain.routing_summary(d, rts)["possible_api_routes"] == []
    off = [n for n in team["notes"] if n.get("kind") == "web_search_off"]
    assert len(off) == 1 and off[0]["message"].startswith("Web search is off for this run")
    # Back on with the paid search selected: it follows the approved allowance again.
    del p["search_mode"]
    names, _d = _keys_for(searchable, {**p, "search_connection": "kimi"})
    assert "KIMI_API_KEY" in names
    # The older web_search setting, on or off, is refused.
    for value in ("on", "off"):
        with pytest.raises(Exception, match="web_search"):
            v4.resolve_parameters({**p, "web_search": value}, searchable["cfg"], CONFIG)


# With no search key held, no search route is listed, no allowance is required and no key is given.
def test_with_no_search_key_held_nothing_is_listed_and_no_approval_is_asked(searchable):
    rts = _hold_search_keys(searchable)
    p = {**v4.build_parameters(searchable["cfg"]), "allowance_approved": False}
    team = _payload(searchable, p, rts)
    assert team["routing"]["possible_api_routes"] == []
    assert team["routing"]["requires_allowance"] is False and team["allowance"]["required"] is False
    assert [n for n in team["notes"] if n.get("kind") == "web_search_off"] == []
    names, _d = _keys_for(searchable, p)
    assert "KIMI_API_KEY" not in names and "ZAI_API_KEY" not in names


# chain.routing_summary (what the run reads) lists no paid route for a definition without
# agents or without a research agent, and the Start page's summary (wa.routing_for, which
# the team view shows) is the same for both.
def test_the_summary_that_the_run_reads_and_the_one_the_page_shows_agree_without_agents():
    rts = _rts()
    d = {"version": 4, "parameters": {"models": {}}}
    s = chain.routing_summary(d, rts)
    assert s["possible_api_routes"] == [] and s["requires_allowance"] is False
    assert wa.routing_for(d["parameters"], rts) == s
    only_builder = definition({"builder-a": agent("builder", entry("chatgpt", GPT))})
    run_reads = chain.routing_summary(only_builder, rts)
    assert run_reads["possible_api_routes"] == []
    assert wa.routing_for(only_builder["parameters"], rts) == run_reads
    assert wa.team_view(only_builder["parameters"], rts=rts)["routing"] == run_reads


# ------------------------------------------------------------------ the search itself

# Starts the Kimi Platform and research search stand-ins, points the proxy's Kimi upstream and
# key at the former, and shuts both down afterwards. Provides (kimi stand-in, search stand-in).
@pytest.fixture
def stands(monkeypatch):
    from harness.runtime import credentials
    from harness.runtime import proxy as proxy_mod
    from tests.support import kimi_standin, research_standin

    kimi, web = kimi_standin.start(), research_standin.start()
    monkeypatch.setitem(proxy_mod.UPSTREAM, "kimi", kimi.base + "/v1")
    monkeypatch.setitem(credentials._SECRETS, "KIMI_API_KEY", kimi_standin.PLATFORM_KEY)
    yield kimi, web
    kimi.shutdown()
    web.shutdown()


# Returns: the search requests the research stand-in received.
def _searches(web) -> list[dict]:
    return [r for r in web.seen if r["path"] == "/v1/tools/search"]


# Runs the research role (rnd_compare) through sdk_stages.run_traced_role and the egress proxy on
# the Kimi Platform stand-in, scripted to search once and then finish, with the search backend
# and policy a run of definition `d` is given.
# Returns: (the answer, the ledger, the search backend, the run directory).
def _research_run(stands, tmp_path, config, d):
    from harness.agents import sdk_stages
    from harness.agents.schemas import CompareOut
    from harness.config import ModelSpec
    from harness.models import Role
    from harness.record import prices
    from harness.record.audit import AuditLog
    from harness.record.budget import Ledger
    from harness.research import run as research_run
    from harness.runtime import proxy as proxy_mod
    from tests.support import research_standin

    kimi, web = stands
    runs, run_id = tmp_path / "runs", "run-s"
    cfg = config.model_copy(update={"runs_root": runs})
    ledger = Ledger(run_usd_ceiling=2.0, envelope_usd=2.0,
                    stage_usd_ceilings={"compare": 1.0},
                    prices=prices.snapshot_for(["kimi/kimi-k3"]))
    audit = AuditLog(runs, run_id)
    kimi.replies = [
        {"tool_call": ("web_search", {"query": "haskap install", "limit": 2})},
        {"tool_call": ("finish", {
            "message": "done", "note": "", "ticket_invalid": False, "invalid_reason": "",
            "approaches": [{"id": f"A{i}", "overview": "x", "tradeoffs": "y", "risks": "z",
                            "sources": []} for i in (1, 2, 3)]})}]
    spec = ModelSpec(model="kimi/kimi-k3", api_key_env="KIMI_API_KEY", temperature=1.0,
                     max_output_tokens=4000, num_retries=0)
    backend = research_run.backend_for_definition(
        d, {"KIMI_API_KEY": research_standin.KEY}, {"kimi"}, base_url=web.base + "/v1")
    # As a run sets it up (harness.cli): the search policy of its definition,
    # which also hands the paid backend what the run approved.
    research_run.policy_for(d, backend)
    rr = research_run.RunResearch(run_dir=runs / run_id, roles=research_run.web_tools_by_role(None),
                                  backend=backend, audit=audit)

    # Makes the role call with the run's research setup installed.
    async def go():
        tok = research_run.RESEARCH.set(rr)
        try:
            with proxy_mod.egress(runs_root=runs, run_id=run_id, ledger=ledger):
                return await sdk_stages.run_traced_role(
                    stage="compare", tracer=None, ledger=ledger, run_id=run_id, audit=audit,
                    ticket_id="T-1", role=Role.RND_COMPARE, spec=spec, message="Setup?",
                    response_schema=CompareOut, config=cfg, config_path=ROOT / "config/pipeline.yaml")
        finally:
            research_run.RESEARCH.reset(tok)

    out, _ = asyncio.run(go())
    return out, ledger, backend, runs / run_id


# Returns: a resolved definition with the allowance `approved` and, when `selected`, Kimi Platform
# as the search connection.
def _definition(world, approved, selected=True):
    p = {**v4.build_parameters(world["cfg"]), "allowance_approved": approved,
         **({"search_connection": "kimi"} if selected else {})}
    return v4.resolve_parameters(p, world["cfg"], CONFIG)


# Without approval the research role runs without web search: the backend is unavailable, no
# search request reaches the stand-in, and only model calls are charged.
@pytest.mark.usefixtures("web_search_on")
def test_without_the_approval_no_search_request_reaches_the_service_even_with_the_key_held(
        stands, searchable, tmp_path, config):
    from harness.research.search import UnavailableSearch

    _kimi, web = stands
    out, ledger, backend, run_dir = _research_run(
        stands, tmp_path, config, _definition(searchable, approved=False))
    assert out is not None, "the research role still ran, without web search"
    assert isinstance(backend, UnavailableSearch) and "no API spending" in backend.reason
    assert _searches(web) == [], "no search request reached the stand-in"
    assert ledger.usd_by_stage.get("compare", 0) == pytest.approx(
        sum(json.loads(ln)["calculated_usd"] or 0 for ln in
            (run_dir / "proxy.jsonl").read_text().splitlines())), "nothing but model calls"
    research = run_dir / "research.jsonl"
    rows = ([json.loads(ln) for ln in research.read_text().splitlines()]
            if research.exists() else [])
    assert [r for r in rows if r["kind"] == "search"] == [], "a search was recorded"


# With approval the Kimi search is made once and its $0.002 is charged to the run's ledger and
# recorded as research_charged.
@pytest.mark.usefixtures("web_search_on")
def test_with_the_approval_the_search_is_made_and_counted_against_the_runs_ledger(
        stands, searchable, tmp_path, config):
    from harness.research.search import KimiSearch

    _kimi, web = stands
    out, ledger, backend, run_dir = _research_run(
        stands, tmp_path, config, _definition(searchable, approved=True))
    assert out is not None and isinstance(backend, KimiSearch)
    assert len(_searches(web)) == 1
    model_usd = sum(json.loads(ln)["calculated_usd"] or 0 for ln in
                    (run_dir / "proxy.jsonl").read_text().splitlines())
    assert ledger.usd == pytest.approx(model_usd + 0.002, rel=1e-6), "the search was charged"
    charged = [json.loads(ln) for ln in (run_dir / "audit.jsonl").read_text().splitlines()
               if json.loads(ln).get("event") == "research_charged"]
    assert len(charged) == 1 and charged[0]["cost_usd"] == pytest.approx(0.002)


# With approval and the key held but paid search not selected, the backend refuses as not
# selected, no search request is sent and nothing is charged.
def test_with_the_approval_but_no_paid_search_selected_nothing_is_sent_and_nothing_charged(
        stands, searchable, tmp_path, config):
    from harness.research.search import UnavailableSearch

    _kimi, web = stands
    out, _ledger, backend, run_dir = _research_run(
        stands, tmp_path, config, _definition(searchable, approved=True, selected=False))
    assert out is not None, "the research role still ran, without the paid search"
    assert isinstance(backend, UnavailableSearch) and backend.reason == research_run.NOT_SELECTED
    assert _searches(web) == []
    charged = [json.loads(ln) for ln in (run_dir / "audit.jsonl").read_text().splitlines()
               if json.loads(ln).get("event") == "research_charged"]
    assert charged == []


# With web search off for the run (despite approval and the key), the role still runs, the
# search tool answers with the off note, and no search request or charge is made.
def test_with_web_search_off_the_research_tool_refuses_search_and_nothing_is_sent(
        stands, searchable, tmp_path, config):
    from harness.research.search import UnavailableSearch

    kimi, web = stands
    d = v4.resolve_parameters({**v4.build_parameters(searchable["cfg"]),
                               "allowance_approved": True, "search_mode": "disable"},
                              searchable["cfg"], CONFIG)
    out, _ledger, backend, run_dir = _research_run(stands, tmp_path, config, d)
    assert out is not None, "the research role still ran, without web search"
    assert isinstance(backend, UnavailableSearch) and backend.reason == research_run.SEARCH_OFF
    assert _searches(web) == [], "no search request reached the service"
    # What the model was told when it asked to search: the note, as the tool's answer.
    told = json.dumps([r.get("body") for r in kimi.seen])
    assert "web search is off for this run" in told
    charged = [json.loads(ln) for ln in (run_dir / "audit.jsonl").read_text().splitlines()
               if json.loads(ln).get("event") == "research_charged"]
    assert charged == []
