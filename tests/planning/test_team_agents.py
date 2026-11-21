# tests/planning/test_team_agents.py
# Purpose: Checks that a run's team (`parameters.agents`, harness.workflow.agents and v4) is built
#   from the person's saved agent profiles only, and how its chains, leads and helpers are checked.
# Used by: pytest (scripts/run_tests.py collects it).
# Each check is on behaviour (state, definitions, what compiles), not wording: with no profile
# saved no model is filled in and every role the run uses is missing, with the profile that would
# fix it; with profiles saved the team is exactly those chains, a run-specific edit changes the
# run and never the profile, and saving is a separate act; a lead variant runs on its own
# profile's saved selection with its helpers below it, and the hierarchy is validated; the legacy
# fields (`models`, `variants`) are derived from the agents, and a definition that disagrees with
# them or carries a `usage` policy is refused; what can start now (primary and backups) and what
# spending needs; a definition without `agents` is an earlier build's and is refused. Connections
# come from the stand-in routes of tests/support/team_world.py; nothing touches the network.

from __future__ import annotations

import copy
import json

import pytest

from harness.runtime import agent_profiles as ap
from harness.workflow import agents, v4
from harness.workflow import definition as wf
from tests.support import team_world as tw
from tests.support.team_world import (
    ANTHROPIC_API,
    CHATGPT,
    CLAUDE,
    CLAUDE2,
    CLAUDE_SUB,
    CONFIG,
    GLM_CODING,
    GLM_PLAN,
    GPT,
    GPT2,
    KIMI,
    KIMI2,
    KIMI_API,
    OPENAI_API,
    sel,
)


# Provides an isolated configuration and state directory and the team_world routes (every
# connection ready except Kimi Code, not connected, and the GLM API, connected but unsupported).
# Returns: {"rts": the routes, "cfg": the trial-mode pipeline configuration}.
@pytest.fixture
def world(monkeypatch, tmp_path):
    monkeypatch.setenv("XDG_CONFIG_HOME", str(tmp_path / "cfg"))
    monkeypatch.setenv("XDG_STATE_HOME", str(tmp_path / "state"))
    rts = tw.routes(monkeypatch)
    return {"rts": rts, "cfg": tw.config()}


LED = ["prepare", "implement-delegated", "independent-review"]      # the builder leads
LED_RESEARCH = ["prepare-delegated", "implement", "independent-review"]


# Returns: `v4.build_parameters` for the stack ids (the default stack when None), from the
#   saved profiles.
def _params(world, ids=None, **kw):
    return v4.build_parameters(world["cfg"], ids, **kw)


# Returns: The problems `v4.check_parameters` finds in the parameters.
def _problems(world, params):
    return v4.check_parameters(params, world["cfg"], CONFIG)


# Returns: The definition `v4.resolve_parameters` builds from the parameters.
def _definition(world, params):
    return v4.resolve_parameters(params, world["cfg"], CONFIG)


# Returns: A copy of the parameters with the API allowance approved.
def _approved(p):
    return {**p, "allowance_approved": True}


# ------------------------------------------------------------ nothing is filled in

# With no profile saved every agent's chain is empty, each is reported `not_configured` with its
# Agent profiles anchor and blocks start in the team view, and viewing saves nothing.
def test_with_no_profile_saved_nothing_is_filled_in_and_each_role_is_missing(world):
    assert ap.saved() == {}
    p = _params(world)
    assert p["models"] == {}, "no model chosen for anyone"
    assert {a["profile"] for a in p["agents"].values()} == {
        "research", "builder", "reviewer-security", "reviewer-architecture", "coordinator",
        "dependency-check", "escalation", "documentation"}
    assert all(a["chain"] == [] and a["edited"] is False for a in p["agents"].values())
    problems = _problems(world, p)
    assert {x.anchor for x in problems} == {"#agent-profiles"}
    assert {x.code for x in problems} == {"not_configured"}
    team = v4.team_payload(p, world["cfg"], CONFIG, rts=world["rts"])
    assert {m["profile"] for m in team["missing"] if m["blocks_start"]} == {
        a["profile"] for a in p["agents"].values()}
    assert all(m["anchor"] == "#agent-profiles" for m in team["missing"])
    assert all(a["chain"] == [] and a["configured"] is False for a in team["agents"])
    assert ap.saved() == {}, "viewing the team saved nothing"


# A stack without a role's workflow neither includes nor requires that role's profile.
def test_a_role_the_stack_does_not_use_is_never_required(world):
    tw.save("visual-inspector", sel(ANTHROPIC_API, CLAUDE), rts=world["rts"])
    tw.save("browser-acceptance", sel(ANTHROPIC_API, CLAUDE), rts=world["rts"])
    p = _params(world, ["browser-validation", "browser-screenshots"])
    assert sorted(p["agents"]) == ["browser-acceptance", "visual-inspector"]
    assert _problems(world, p) == []
    # Nor are profiles another workflow would add.
    p = _params(world)
    assert "test-engineer" not in p["agents"] and "visual-inspector" not in p["agents"]
    assert not any("test-engineer" in x.path for x in _problems(world, p))


# ------------------------------------------------------------ saved profiles

# The parameters hold exactly the saved chains, the legacy `models` agree, and the definition
# validates and compiles to those models with none of the shipped configuration's fallbacks.
def test_the_team_is_exactly_the_saved_profiles(world):
    tw.save_team(world["rts"], builder=[sel(OPENAI_API, GPT), sel(CHATGPT, GPT2)],
                 reviewer_security=[sel(ANTHROPIC_API, CLAUDE), sel(CLAUDE_SUB, CLAUDE2)])
    p = _params(world)
    assert p["agents"]["builder-a"] == {"profile": "builder", "parent": None,
                                        "chain": [sel(OPENAI_API, GPT), sel(CHATGPT, GPT2)],
                                        "edited": False}
    assert p["agents"]["research"]["chain"] == [sel(KIMI_API, KIMI)]
    # The legacy fields say the same: a primary per slot, a reviewer pool in order.
    assert p["models"]["builder-a"] == GPT and p["models"]["research"] == KIMI
    assert p["models"]["security-reviewer"] == [CLAUDE, CLAUDE2]
    assert _problems(world, p) == []
    d = _definition(world, p)
    assert wf.validate(json.loads(json.dumps(d)), world["cfg"], CONFIG) == d
    assert d["version"] == 4 and d["parameters"]["agents"] == p["agents"]
    cc = wf.compile_config(d, world["cfg"], CONFIG)
    assert [b.llm.model for b in cc.builders] == [GPT]
    assert [s.model for s in cc.security_reviewers] == [CLAUDE, CLAUDE2]
    assert cc.roles[__import__("harness.models", fromlist=["Role"]).Role.RND_COMPARE].model == KIMI
    # The shipped configuration's own fallbacks are not substitutes the person chose.
    assert all(not b.llm.fallbacks for b in cc.builders)
    assert all(not s.fallbacks for s in cc.security_reviewers)


# Editing a chain for one run changes its definition and compiled models but not the saved profile
# (the team view shows the saved chain); saving the profile changes the next team.
def test_a_run_edit_changes_the_run_and_not_the_profile_and_saving_is_separate(world):
    tw.save_team(world["rts"])
    before = ap.get("builder")
    p = _params(world)
    p["agents"]["builder-a"] = {**p["agents"]["builder-a"], "chain": [sel(KIMI_API, KIMI2)],
                                "edited": True}
    p["agents"]["security-reviewer"] = {**p["agents"]["security-reviewer"],
                                        "chain": [sel(OPENAI_API, GPT)], "edited": True}
    # The Documentation role is of the builders' side: off OpenAI too, for the reviewer.
    p["agents"]["documentation"] = {**p["agents"]["documentation"],
                                    "chain": [sel(KIMI_API, KIMI2)], "edited": True}
    d = _definition(world, p)
    assert d["parameters"]["models"]["builder-a"] == KIMI2
    assert d["parameters"]["models"]["security-reviewer"] == [GPT]
    assert wf.compile_config(d, world["cfg"], CONFIG).builders[0].llm.model == KIMI2
    team = v4.team_payload(p, world["cfg"], CONFIG, rts=world["rts"])
    row = next(a for a in team["agents"] if a["id"] == "builder-a")
    assert row["edited"] is True and row["saved_chain"] == [sel(OPENAI_API, GPT)]
    assert ap.get("builder") == before, "the saved profile is untouched by a run's edit"
    # Saving is its own act, and then the profile (and so the next team) follows it.
    ap.save("builder", sel(KIMI_API, KIMI2), [], rts=world["rts"])
    assert _params(world)["agents"]["builder-a"]["chain"] == [sel(KIMI_API, KIMI2)]


# A saved chain whose connection was disconnected is kept, not replaced, and reported as
# `unavailable` ("cannot start") by `availability_problems`.
def test_a_saved_choice_that_became_unavailable_is_kept_and_said(world, monkeypatch):
    tw.save_team(world["rts"])
    tw.routes(monkeypatch, connected=("anthropic", "kimi", "chatgpt"))     # OpenAI API goes
    p = _approved(_params(world))
    assert p["agents"]["builder-a"]["chain"] == [sel(OPENAI_API, GPT)], "not replaced"
    problems = v4.availability_problems({"parameters": p})
    [one] = [x for x in problems if x.path == "parameters.agents.builder-a.chain"]
    assert "cannot start" in one.message and one.code == "unavailable"


# ------------------------------------------------------------ leads and their helpers

# Saves the default team plus profiles for Lead Builder, its builder helper, Lead Researcher and
# its research helper.
def _save_leads(world):
    tw.save_team(world["rts"])
    tw.save("lead-builder", sel(OPENAI_API, GPT2), sel(OPENAI_API, GPT), rts=world["rts"])
    tw.save("builder-helper", sel(KIMI_API, KIMI), rts=world["rts"])
    tw.save("lead-researcher", sel(OPENAI_API, GPT2), rts=world["rts"])
    tw.save("research-helper", sel(KIMI_API, KIMI2), rts=world["rts"])


# Under a delegated implementation the builder slot runs on Lead Builder's own saved chain with a
# builder helper below it; the legacy fields name the lead's model, never the helper's.
def test_a_variant_runs_on_its_own_profile_with_its_helpers_below_it(world):
    _save_leads(world)
    p = _params(world, LED)
    a = p["agents"]
    assert a["builder-a"]["profile"] == "lead-builder"
    assert a["builder-a"]["chain"] == [sel(OPENAI_API, GPT2), sel(OPENAI_API, GPT)], \
        "the lead builder's own saved selection, not the builder's"
    [kid] = [k for k, v in a.items() if v["parent"] == "builder-a"]
    assert kid == "builder-a--builder-helper"
    assert a[kid] == {"profile": "builder-helper", "parent": "builder-a",
                      "chain": [sel(KIMI_API, KIMI)], "edited": False}
    assert p["variants"] == {"builder": "lead-builder"}
    assert _problems(world, p) == []
    d = _definition(world, p)
    assert d["parameters"]["variants"] == {"builder": "lead-builder"}
    assert [s["profile"] for s in d["slots"] if s["id"] == "builder-a"] == ["lead-builder@1"]
    # The helper's model is not the lead's and appears nowhere in the legacy slots.
    assert d["parameters"]["models"]["builder-a"] == GPT2
    assert KIMI not in json.dumps(d["parameters"]["models"]).replace(
        d["parameters"]["models"]["research"], "")
    assert wf.validate(json.loads(json.dumps(d)), world["cfg"], CONFIG) == d


# Children Haskap names for research get the research helper's saved chain, and research
# runs on Lead Researcher's.
def test_the_task_planners_hierarchy_picks_the_kinds_and_the_saved_profiles_give_the_models(world):
    _save_leads(world)
    p = _params(world, LED_RESEARCH,
                children={"research": ["research-helper"]})
    [kid] = [k for k, v in p["agents"].items() if v["parent"] == "research"]
    assert p["agents"][kid]["profile"] == "research-helper"
    assert p["agents"][kid]["chain"] == [sel(KIMI_API, KIMI2)]
    assert p["agents"]["research"]["chain"] == [sel(OPENAI_API, GPT2)]
    assert _problems(world, p) == []


# Each invalid hierarchy edit (not a lead, a helper kind not allowed, a missing parent, a cycle, a
# required slot removed or moved, a loose helper) is reported at its path and refused on resolve.
@pytest.mark.parametrize(("edit", "path", "words"), [
    (lambda a: a.update({"x--h": {"profile": "builder-helper", "parent": "builder-a",
                                  "chain": [sel(KIMI_API, KIMI)], "edited": True}}),
     "parameters.agents.x--h.parent", "cannot lead helpers"),
    (lambda a: a["builder-a"].update({"profile": "lead-builder"}) or a.update(
        {"builder-a--bad": {"profile": "reviewer-helper", "parent": "builder-a",
                            "chain": [sel(KIMI_API, KIMI)], "edited": True}}),
     "parameters.agents.builder-a--bad.profile", "cannot sit under"),
    (lambda a: a["builder-a"].update({"profile": "lead-builder"}) or a.update(
        {"p": {"profile": "builder-helper", "parent": "ghost", "chain": [sel(KIMI_API, KIMI)],
               "edited": True}}),
     "parameters.agents.p.parent", "not in this team"),
    (lambda a: a["builder-a"].update({"profile": "lead-builder"}) or a.update(
        {"p": {"profile": "lead-builder", "parent": "q", "chain": [sel(OPENAI_API, GPT)],
               "edited": True},
         "q": {"profile": "lead-builder", "parent": "p", "chain": [sel(OPENAI_API, GPT)],
               "edited": True}}),
     "parameters.agents.", "its own helper"),
    (lambda a: a.pop("coordinator"), "parameters.agents.coordinator", "cannot be removed"),
    (lambda a: a["builder-a"].update({"parent": "research"}),
     "parameters.agents.builder-a.parent", "cannot be moved"),
    (lambda a: a.update({"loose": {"profile": "builder-helper", "parent": None,
                                   "chain": [sel(KIMI_API, KIMI)], "edited": True}}),
     "parameters.agents.loose", "not a place in this team"),
], ids=["not-a-lead", "kind-not-allowed", "lead-missing", "cycle", "required-slot", "slot-moved",
         "loose"])
def test_an_invalid_hierarchy_is_refused_with_the_path_and_one_sentence(world, edit, path, words):
    _save_leads(world)
    p = _params(world)
    edit(p["agents"])
    problems = [x for x in _problems(world, p) if x.code != "not_configured"]
    assert any(x.path.startswith(path) and words in x.message for x in problems), problems
    with pytest.raises(wf.WorkflowError):
        _definition(world, p)


# `max_depth` limits how many levels of helpers sit below a lead, a helper that leads is itself a
# lead, and `max_children` limits the helper kinds under one lead.
def test_depth_and_the_number_of_helper_kinds_are_the_delegation_limits(world):
    _save_leads(world)
    p = _params(world, LED)
    p["agents"]["builder-a--lead"] = {"profile": "lead-builder", "parent": "builder-a",   # a lead itself
                                      "chain": [sel(OPENAI_API, GPT)], "edited": True}
    p["agents"]["deep"] = {"profile": "builder-helper", "parent": "builder-a--lead",
                           "chain": [sel(KIMI_API, KIMI)], "edited": True}
    p["delegation"]["max_depth"] = 1
    assert any(x.path == "parameters.agents.deep.parent" and "level" in x.message
               for x in _problems(world, p))
    p["delegation"]["max_depth"] = 2
    assert _problems(world, p) == [], "a child that leads further children is a lead too"
    p["delegation"]["max_children"] = 1
    p["agents"]["builder-a--more"] = {"profile": "research-helper", "parent": "builder-a",
                                      "chain": [sel(KIMI_API, KIMI)], "edited": True}
    assert any(x.path == "parameters.agents.builder-a" and "allows 1" in x.message
               for x in _problems(world, p))
    # (Delegation turned off under a delegated workflow runs with it on:
    # tests/planning/test_blueprints.py.)


# Both builders must be the same kind (a lead or not), and a lead needs delegation on (the
# reason from `v4.delegation_problem`).
def test_both_builders_are_one_kind_and_a_lead_needs_delegation_on(world):
    _save_leads(world)
    tw.save("lead-reviewer", sel(ANTHROPIC_API, CLAUDE2), rts=world["rts"])
    p = _params(world, builders=2)
    p["agents"]["builder-a"]["profile"] = "lead-builder"
    assert any(x.path == "parameters.agents.builder-b.profile" for x in _problems(world, p))
    p["agents"]["builder-b"]["profile"] = "lead-builder"
    p["delegation"]["enabled"] = False
    why = v4.delegation_problem(p)
    assert why and any(x.path == "parameters.agents.builder-a.profile" and why in x.message
                       for x in _problems(world, p))


# ------------------------------------------------------------ derived legacy fields

# `chain.routing_summary` reads where each agent runs from its chain: an API primary is assigned,
# an API backup behind a plan primary is a possible paid route; the parameters derive no usage
# policy.
def test_where_each_agent_runs_is_read_from_its_chain_and_no_usage_policy_is_derived(world):
    from harness.agents import chain
    from harness.subscription import policy

    tw.save_team(world["rts"])
    p = _params(world)
    assert "usage" not in p
    s = chain.routing_summary({"parameters": p})
    assert s["api_assigned"] and s["subscription_with_backup"] == [], "an API team pays from its first call"
    # A subscription primary with no API anywhere: no paid route.
    tw.save_team(world["rts"], builder=[sel(CHATGPT, GPT)], research=[sel(GLM_CODING, GLM_PLAN)],
                 reviewer_security=[sel(CLAUDE_SUB, CLAUDE)], reviewer_architecture=[sel(CLAUDE_SUB, CLAUDE2)],
                 coordinator=[sel(CHATGPT, GPT2)], dependency_check=[sel(CHATGPT, GPT2)],
                 escalation=[sel(CHATGPT, GPT2)], documentation=[sel(CHATGPT, GPT2)])
    s = chain.routing_summary({"parameters": _params(world)})
    assert s["api_assigned"] == [] and s["possible_api_routes"] == []
    # An API backup behind a plan primary: a possible paid route of that agent alone.
    tw.save("builder", sel(CHATGPT, GPT), sel(OPENAI_API, GPT), rts=world["rts"])
    tw.save("research", sel(GLM_CODING, GLM_PLAN), sel(KIMI_API, KIMI), rts=world["rts"])
    q = _params(world)
    s = chain.routing_summary({"parameters": q})
    assert {(r["agent"], r["route"], r["model"]) for r in s["possible_api_routes"]} == {
        ("builder-a", OPENAI_API, GPT), ("research", KIMI_API, KIMI)}
    assert s["requires_allowance"] is True and s["api_assigned"] == []
    q["on_chain_exhausted"] = "save_and_resume"
    assert chain.routing_summary({"parameters": agents.derive(q)})["on_exhaustion"] == "save_and_resume"
    assert policy.RunBilling.from_definition({"parameters": q}, None).on_limit == "resume_automatically"
    assert _problems(world, _approved(q)) == []
    _definition(world, _approved(q))


# A stale `models` copy is replaced from the agents on resolve; a definition whose `models`, `usage`
# or chains disagree with its derived fields is refused by `wf.validate`.
def test_a_stale_copy_of_a_derived_field_is_replaced_and_a_definition_that_disagrees_is_refused(world):
    tw.save_team(world["rts"])
    p = _params(world)
    p["models"]["builder-a"] = CLAUDE            # a page's stale copy
    d = _definition(world, _approved(p))
    assert d["parameters"]["models"]["builder-a"] == GPT
    assert "usage" not in d["parameters"]
    bad = copy.deepcopy(d)
    bad["parameters"]["models"]["builder-a"] = CLAUDE
    with pytest.raises(wf.WorkflowError) as err:
        wf.validate(bad, world["cfg"], CONFIG)
    assert any(x.path == "parameters.models.builder-a" for x in err.value.problems)
    bad = copy.deepcopy(d)
    bad["parameters"]["usage"] = {"policy": "subscription_only", "provider": "openai",
                                  "continuation": "ask"}
    with pytest.raises(wf.WorkflowError):
        wf.validate(bad, world["cfg"], CONFIG)
    bad = copy.deepcopy(d)
    bad["parameters"]["agents"]["builder-a"]["chain"] = [sel(ANTHROPIC_API, CLAUDE)]
    with pytest.raises(wf.WorkflowError):
        wf.validate(bad, world["cfg"], CONFIG)


# Changing one agent's chain changes the settings digest and the definition digest, and the
# backup's model is among `v4.chosen_models`.
def test_the_digests_bind_the_chains(world):
    tw.save_team(world["rts"])
    d1 = _definition(world, _params(world))
    p = _params(world)
    p["agents"]["research"]["chain"] = [sel(KIMI_API, KIMI), sel(KIMI_API, KIMI2)]
    d2 = _definition(world, p)
    assert d1["settings"]["sha256"] != d2["settings"]["sha256"]
    assert wf.sha256(d1) != wf.sha256(d2)
    assert KIMI2 in v4.chosen_models(d2["parameters"]) and KIMI2 not in v4.chosen_models(
        d1["parameters"])


# ------------------------------------------------------------ chains are checked

# A chain entry that cannot do the role's work (a model without vision for browser acceptance)
# is skipped when it runs, as the picker says, so the chain is refused only when no entry can;
# a route not serving the model, a repeat and too many backups get one refusal naming the
# position.
def test_an_entry_that_cannot_do_the_role_is_refused_with_one_reason(world):
    tw.save_team(world["rts"])
    tw.save("browser-acceptance", sel(OPENAI_API, GPT), rts=world["rts"])
    p = _params(world, ["prepare", "implement", "browser-validation", "independent-review"])
    p["agents"]["browser-acceptance"]["chain"] = [sel(OPENAI_API, GPT), sel(GLM_CODING, GLM_PLAN)]
    bad = agents.entry_problem(sel(GLM_CODING, GLM_PLAN), "browser-acceptance")
    assert bad is not None and bad["kind"] == "capability", bad
    assert not [x for x in _problems(world, p)
                if x.path == "parameters.agents.browser-acceptance.chain"]
    p["agents"]["browser-acceptance"]["chain"] = [sel(GLM_CODING, GLM_PLAN)]
    [one] = [x for x in _problems(world, p)
             if x.path == "parameters.agents.browser-acceptance.chain"]
    assert one.message.startswith("None of Browser acceptance's models reads images"), one
    p["agents"]["browser-acceptance"]["chain"] = [sel(OPENAI_API, GPT)]
    # A connection that does not serve the model, an unknown model and a repeat.
    p["agents"]["builder-a"]["chain"] = [sel(ANTHROPIC_API, GPT)]
    assert any(x.path == "parameters.agents.builder-a.chain" and "does not serve" in x.message
               for x in _problems(world, p))
    p["agents"]["builder-a"]["chain"] = [sel(OPENAI_API, GPT), sel(OPENAI_API, GPT)]
    # One refusal on that chain: the repeat, on Backup 1 (the primary itself is fine).
    [repeat] = [x for x in _problems(world, p) if x.path == "parameters.agents.builder-a.chain"]
    assert "Backup 1" in repeat.message and "Primary" not in repeat.message, repeat
    p["agents"]["builder-a"]["chain"] = [
        sel(OPENAI_API, GPT), sel(CHATGPT, GPT), sel(OPENAI_API, GPT2), sel(CHATGPT, GPT2)] + [
        sel(OPENAI_API, f"openai/none-{i}") for i in range(ap.POSITIONS - 3)]
    assert any("up to 5 backups" in x.message for x in _problems(world, p))


# An entry whose connection is down still defines; `availability_problems` then says the agent
# cannot start and names Kimi Platform.
def test_an_entry_unavailable_only_because_a_connection_is_down_is_allowed_at_definition_time(
        world, monkeypatch):
    tw.save_team(world["rts"])
    tw.routes(monkeypatch, connected=("openai", "anthropic"))            # no Kimi Platform now
    p = _approved(_params(world))
    assert _problems(world, p) == [], "research on a disconnected route still defines"
    d = _definition(world, p)
    [one] = [x for x in v4.availability_problems(d)]
    assert one.path == "parameters.agents.research.chain" and "cannot start" in one.message
    assert "Kimi Platform" in one.message


# With the primary's connection gone and a backup available, the run can start and its start notes
# say the agent begins on the backup; with no entry available, the agent cannot start.
def test_a_backup_that_can_run_lets_the_run_start_and_says_it_begins_there(world, monkeypatch):
    tw.save_team(world["rts"], builder=[sel(CHATGPT, GPT), sel(OPENAI_API, GPT)])
    tw.routes(monkeypatch, connected=("openai", "anthropic", "kimi"))    # the ChatGPT plan is gone
    p = _approved(_params(world))
    d = _definition(world, p)
    assert v4.availability_problems(d) == []
    [note] = [n for n in v4.start_notes(d) if n["agent"] == "builder-a"]
    assert note["begins_on"] == sel(OPENAI_API, GPT) and "backup" in note["message"]
    rows = [r for r in v4.resolved_routes(d) if r["agent"] == "builder-a"]
    assert [(r["position"], r["state"], r["begins"]) for r in rows] == [
        ("primary", "Unavailable", False), ("backup 1", "Available", True)]
    # With every entry unavailable the agent cannot start.
    tw.routes(monkeypatch, connected=("anthropic", "kimi"))
    assert any(x.path == "parameters.agents.builder-a.chain" for x in v4.availability_problems(d))


# Any API route in a chain needs the approved allowance; a subscription-only team needs none unless
# web search is on, whose paid search route then needs it (and without a search key nothing does).
@pytest.mark.usefixtures("web_search_on")
def test_an_api_route_in_any_chain_needs_the_approved_allowance(world, monkeypatch):
    tw.save_team(world["rts"], builder=[sel(CHATGPT, GPT), sel(OPENAI_API, GPT)])
    p = _params(world)
    d = _definition(world, p)
    [one] = [x for x in v4.availability_problems(d) if x.code == "allowance_not_approved"]
    assert one.path == "parameters.allowance_approved"
    assert v4.availability_problems(_definition(world, _approved(p))) == []
    # No API route anywhere: nothing to approve, nothing spent.
    tw.save_team(world["rts"], builder=[sel(CHATGPT, GPT)], research=[sel(GLM_CODING, GLM_PLAN)],
                 reviewer_security=[sel(CLAUDE_SUB, CLAUDE)], reviewer_architecture=[sel(CLAUDE_SUB, CLAUDE2)],
                 coordinator=[sel(CHATGPT, GPT2)], dependency_check=[sel(CHATGPT, GPT2)],
                 escalation=[sel(CHATGPT, GPT2)], documentation=[sel(CHATGPT, GPT2)])
    plain = _definition(world, _params(world))
    assert v4.availability_problems(plain) == []
    # The Kimi Platform key is held in this world, but paid use is explicit:
    # the research agent on the GLM Coding Plan searches with the plan's own
    # search (harness.research.routes), so there is no note and nothing
    # to set.
    team = v4.team_payload(_params(world), world["cfg"], CONFIG, rts=world["rts"])
    assert team["routing"]["requires_allowance"] is False and team["allowance"]["required"] is False
    assert team["routing"]["possible_api_routes"] == []
    assert team["routing"]["web_search_note"] == ""
    # Turned on, search is the run's one paid route: that alone is what the
    # API spending limit covers, and no agent is on or may fall back to an API.
    team = v4.team_payload({**_params(world), "search_connection": "kimi"}, world["cfg"], CONFIG,
                           rts=world["rts"])
    assert team["routing"]["requires_allowance"] is True and team["allowance"]["required"] is True
    assert team["routing"]["api_assigned"] == [] and team["routing"]["subscription_with_backup"] == []
    # (Each agent may search now, so each agent's search is that paid route: search alone.)
    assert {r["kind"] for r in team["routing"]["possible_api_routes"]} == {"web_search"}
    assert team["routing"]["web_search_note"] == ""
    # With no search key held there is nothing to approve.
    bare = tw.routes(monkeypatch, connected=("chatgpt", "claude-code", "glm-coding"))
    team = v4.team_payload(_params(world), world["cfg"], CONFIG, rts=bare)
    assert team["routing"]["requires_allowance"] is False and team["allowance"]["required"] is False


# Two agents using one model on a plan and on an API are refused ("use the same kind"); one agent's
# plan primary with an API backup of the same model is not.
def test_the_same_model_on_a_plan_for_one_agent_and_an_api_for_another_is_refused(world):
    tw.save_team(world["rts"])
    p = _params(world, builders=2)
    p["agents"]["builder-a"]["chain"] = [sel(CHATGPT, GPT)]
    p["agents"]["builder-b"]["chain"] = [sel(OPENAI_API, GPT)]
    [one] = [x for x in _problems(world, p) if "use the same kind" in x.message]
    assert one.path.startswith("parameters.agents.builder-")
    p["agents"]["builder-b"]["chain"] = [sel(CHATGPT, GPT)]
    assert not [x for x in _problems(world, p) if "use the same kind" in x.message]
    # One agent's own plan primary with an API backup of the same model is not a conflict.
    p["agents"]["builder-b"]["chain"] = [sel(CHATGPT, GPT), sel(OPENAI_API, GPT)]
    p["agents"]["builder-a"]["chain"] = [sel(CHATGPT, GPT), sel(OPENAI_API, GPT)]
    assert not [x for x in _problems(world, p) if "use the same kind" in x.message]


# A reviewer must use a model family outside its candidate's, which includes the lead's helpers;
# with Claude on a helper and GPT on the builder, no reviewer chain passes.
def test_a_reviewer_needs_a_model_outside_the_family_of_its_candidate_and_its_helpers(world):
    _save_leads(world)
    p = _params(world, LED)
    p["agents"]["security-reviewer"]["chain"] = [sel(ANTHROPIC_API, CLAUDE)]
    p["agents"]["builder-a"]["chain"] = [sel(ANTHROPIC_API, CLAUDE2)]
    assert any(x.path == "parameters.agents.security-reviewer.chain" and "family" in x.message
               for x in _problems(world, p))
    # A helper from another family is part of the candidate too.
    p["agents"]["builder-a"]["chain"] = [sel(OPENAI_API, GPT)]
    p["agents"]["security-reviewer"]["chain"] = [sel(OPENAI_API, GPT2)]
    p["agents"]["design-reviewer"]["chain"] = [sel(OPENAI_API, GPT2)]
    assert any("family" in x.message for x in _problems(world, p))
    p["agents"]["security-reviewer"]["chain"] = [sel(OPENAI_API, GPT2), sel(ANTHROPIC_API, CLAUDE)]
    p["agents"]["design-reviewer"]["chain"] = [sel(OPENAI_API, GPT2), sel(ANTHROPIC_API, CLAUDE)]
    p["agents"]["builder-a--builder-helper"]["chain"] = [sel(ANTHROPIC_API, CLAUDE2)]
    # Reviewers: Claude is the helper's family, GPT the builder's: nothing is outside both.
    assert any("family" in x.message for x in _problems(world, p))


# ------------------------------------------------------------ old definitions

# Parameters without `agents` (one model per slot) are refused: each agent's chain is required.
def test_a_definition_without_agents_is_refused(world):
    p = tw.one_each()
    assert "agents" not in p
    with pytest.raises(wf.WorkflowError, match="each agent's model chain"):
        v4.resolve_parameters(p, world["cfg"], CONFIG)


# The team view gives each agent what the setup page edits (lead and helper options, needs, depth,
# removability, chain state), the tree, delegation bounds and no connection problems.
def test_the_team_view_carries_what_the_page_edits(world):
    _save_leads(world)
    p = _params(world, LED)
    team = v4.team_payload(p, world["cfg"], CONFIG, rts=world["rts"])
    rows = {a["id"]: a for a in team["agents"]}
    lead, kid, research = rows["builder-a"], rows["builder-a--builder-helper"], rows["research"]
    assert lead["lead"] and lead["required"] and not lead["removable"] and lead["depth"] == 0
    assert {c["profile"] for c in lead["children_allowed"]} >= {"builder-helper", "research-helper"}
    assert "reviewer-helper" not in {c["profile"] for c in lead["children_allowed"]}
    assert kid["parent"] == "builder-a" and kid["depth"] == 1 and kid["removable"] and kid["runs"]
    assert [o["profile"] for o in research["lead_options"]] == ["lead-researcher"]
    assert [o["profile"] for o in rows["builder-a"]["lead_options"]] == []
    assert [o["profile"] for o in rows["builder-a"]["base_options"]] == ["builder"]
    assert rows["research"]["base_options"] == [] and kid["base_options"] == []
    assert rows["builder-a"]["needs"] == ["tool_calls"] and kid["needs"] == ["tool_calls"]
    assert team["tree"][next(i for i, n in enumerate(team["tree"]) if n["id"] == "builder-a")][
        "children"] == [{"id": "builder-a--builder-helper", "children": []}]
    assert lead["chain"][0]["name"] and lead["chain"][0]["state"] == "Available"
    assert team["delegation"]["bounds"]["max_depth"] == [0, 3]
    # The one problem: the paid API route on this team waits for the spending limit.
    assert [p["code"] for p in team["problems"]] == ["allowance_not_approved"], team["problems"]
    assert set(team) == {"agents", "tree", "missing", "routing", "allowance", "delegation",
                         "notes", "problems", "connection_problems", "search",
                         "agent_settings", "review_warnings", "setting_choices"}
    # Every agent here has a working connection: nothing to group.
    assert team["connection_problems"] == []


# `resolve.vision_recovery` with only the GLM Coding Plan connected links the providers that read
# images; with OpenAI turned off it reports `not_permitted` and links only OpenAI's card.
def test_the_vision_recovery_tells_missing_credentials_from_a_connection_not_offered(world, monkeypatch):
    from harness.workflow import resolve

    tw.routes(monkeypatch, connected=("glm-coding",))                    # GLM reads no images
    r = resolve.vision_recovery(tw.accounts.routes())
    assert r["state"] == "no_credentials" and r["capability"] == "vision"
    assert {link["anchor"] for link in r["links"]} == {"#settings/models/openai",
                                                       "#settings/models/anthropic",
                                                       "#settings/models/kimi",
                                                       "#settings/models/gemini",
                                                       "#settings/models/openrouter"}
    tw.routes(monkeypatch, connected=("glm-coding",), openai=tw.route("openai", "not_permitted",
                                                              "Turned off in Model providers.",
                                                              permitted=False))
    r = resolve.vision_recovery(tw.accounts.routes())
    # Turned off is its own state, and the way back is the connection's own card.
    assert r["state"] == "not_permitted" and r["capability"] == "vision"
    assert [link["anchor"] for link in r["links"]] == ["#settings/models/openai"], r["links"]
