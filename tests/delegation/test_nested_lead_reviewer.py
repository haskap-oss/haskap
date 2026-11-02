# tests/delegation/test_nested_lead_reviewer.py
# Purpose: Checks that a Lead Reviewer's helper may itself lead helpers, while nothing
#   in a review can change the candidate it judges at any depth.
# Used by: pytest (scripts/run_tests.py collects it); its _reviewing_roster, _admit and
#   _run_review are imported by tests/support/trouble_world.py,
#   tests/delegation/test_nested_reviewer_role.py and test_helper_names.py.
#
# Nothing in a review may change the candidate it judges. That is a rule about
# permissions, and permissions only shrink down a tree (a helper has its lead's
# or fewer), so it holds at every depth without a ban on nesting. Checked: the
# setup rule and the run's rule are the same rule for every pair of profiles; a
# Lead Reviewer or Lead Researcher under a Lead Reviewer validates and resolves
# within the run's depth and children limits, and an editing profile anywhere
# under a reviewer is refused, directly or through leads in between, with the
# editor's payload saying why; at run time a nested lead's requests are admitted
# against its own declared templates only, a template that would edit is never
# run, and a reviewer's helper at any depth (a reader lead's own helper
# included) starts on a family that did not write the candidate; the post-run
# check fails a reviewer's tree that holds an editing helper or a family that
# wrote the candidate, at any depth, and passes the tree the run recorded.

from __future__ import annotations

import asyncio
import copy
import json

import pytest

from harness import delegation as dlg
from harness.agents import chain
from harness.decide import postrun
from harness.delegation import agents as dagents
from harness.runtime import agent_profiles as ap
from harness.workflow import agents as wa
from harness.workflow import definition as wf
from harness.workflow import v4
from tests.delegation.test_delegation_agents import (
    ANTHROPIC,
    CLAUDE_PLAN,
    OPENAI,
    _ask,
    _chain,
    _events,
    _parent,
    _sub_parent,
    _tree,
)
from tests.delegation.test_delegation_agents import GLM as GLM_ENTRY
from tests.support import team_world as tw
from tests.support.team_world import (
    ANTHROPIC_API,
    CLAUDE2,
    CONFIG,
    GPT,
    GPT2,
    KIMI,
    KIMI2,
    KIMI_API,
    OPENAI_API,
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


# Saves the team and the lead and helper profiles a nested review team uses.
def _save_reviewing(world):
    tw.save_team(world["rts"])
    tw.save("lead-reviewer", sel(ANTHROPIC_API, CLAUDE2), rts=world["rts"])
    tw.save("reviewer-helper", sel(OPENAI_API, GPT2), rts=world["rts"])
    tw.save("lead-researcher", sel(OPENAI_API, GPT), rts=world["rts"])
    tw.save("research-helper", sel(KIMI_API, KIMI2), rts=world["rts"])
    tw.save("builder-helper", sel(KIMI_API, KIMI), rts=world["rts"])
    tw.save("lead-builder", sel(OPENAI_API, GPT2), rts=world["rts"])


# Returns: The team's parameters built with kw.
def _params(world, **kw):
    return v4.build_parameters(world["cfg"], **kw)


# Returns: The parameter problems other than not_configured.
def _problems(world, params):
    return [x for x in v4.check_parameters(params, world["cfg"], CONFIG)
            if x.code != "not_configured"]


# Returns: An edited agent entry of profile under parent on one chain entry.
def _kid(parent, profile, entry, **extra):
    return {"profile": profile, "parent": parent, "chain": [entry], "edited": True, **extra}


# Returns: Team parameters in which the architecture reviewer is a Lead Reviewer with a nested
#   Lead Reviewer (which has its own reviewer helper) and a Lead Researcher with a
#   research helper, delegation on to depth 2.
def _reviewing_team(world):
    _save_reviewing(world)
    p = _params(world, variants={"reviewer-architecture": "lead-reviewer"})
    a = p["agents"]
    for k in [k for k, v in a.items() if v["parent"]]:
        del a[k]
    a["design-reviewer--lead-reviewer"] = _kid("design-reviewer", "lead-reviewer",
                                               sel(OPENAI_API, GPT2))
    a["design-reviewer--lead-reviewer--reviewer-helper"] = _kid(
        "design-reviewer--lead-reviewer", "reviewer-helper", sel(KIMI_API, KIMI2))
    a["design-reviewer--lead-researcher"] = _kid("design-reviewer", "lead-researcher",
                                                 sel(OPENAI_API, GPT))
    a["design-reviewer--lead-researcher--research-helper"] = _kid(
        "design-reviewer--lead-researcher", "research-helper", sel(KIMI_API, KIMI))
    p["delegation"] = {**p["delegation"], "enabled": True, "max_depth": 2}
    return p


# ----------------------------------------------------------------------------- one rule

# allowed_children, child_refusal and may_serve agree for every lead and child profile:
# a helper has its lead's permissions or fewer.
def test_the_setup_rule_and_the_runs_rule_are_the_same_rule_for_every_pair_of_profiles():
    leads = [d for d in ap.PROFILES if d.lead]
    kids = [d for d in ap.PROFILES if d.lead or d.helper]
    assert {d.id for d in leads} == {"lead-builder", "lead-researcher", "lead-reviewer"}
    for lead in leads:
        allowed = set(wa.allowed_children(lead.id))
        for kid in kids:
            run_rule = dagents.may_serve(dagents.kind_of(kid.id), dagents.kind_of(lead.id))
            assert (kid.id in allowed) == run_rule, (lead.id, kid.id)
            assert (wa.child_refusal(lead.id, kid.id) == "") == run_rule, (lead.id, kid.id)


# A Lead Reviewer may have reviewer and research helpers and leads of those kinds but
# never an editor; a Lead Researcher only readers; a Lead Builder what it always had.
def test_a_lead_reviewer_may_have_readers_reviewers_and_leads_of_those_kinds_and_never_an_editor():
    got = set(wa.allowed_children("lead-reviewer"))
    assert got == {"reviewer-helper", "research-helper", "lead-reviewer", "lead-researcher"}
    assert not got & {"builder-helper", "lead-builder"}
    # Permissions only shrink: nothing under a reader but readers.
    assert set(wa.allowed_children("lead-researcher")) == {"research-helper", "lead-researcher"}
    # The other leads keep exactly what they had.
    assert set(wa.allowed_children("lead-builder")) == {
        "builder-helper", "research-helper", "lead-builder", "lead-researcher"}


# ----------------------------------------------------------------------------- setup

# The nested review team validates and resolves, its depth-two helper keeps its own
# chain and inherits its slot's settings, and the run's roster has the same templates,
# kinds and parents.
def test_a_lead_reviewer_with_a_nested_lead_and_its_own_helper_validates_and_resolves(world):
    p = _reviewing_team(world)
    assert set(p["agent_parameters"]) <= set(p["agents"])
    assert _problems(world, p) == []
    d = v4.resolve_parameters(p, world["cfg"], CONFIG)
    assert wf.validate(json.loads(json.dumps(d)), world["cfg"], CONFIG) == d
    agents = d["parameters"]["agents"]
    assert agents["design-reviewer"]["profile"] == "lead-reviewer"
    deep = agents["design-reviewer--lead-reviewer--reviewer-helper"]
    assert wa.depth_of(agents, "design-reviewer--lead-reviewer--reviewer-helper") == 2
    assert deep["parent"] == "design-reviewer--lead-reviewer"
    assert deep["chain"] == [sel(KIMI_API, KIMI2)], "its own model and connection"
    settings = d["parameters"]["agent_parameters"]
    assert set(settings) <= set(agents)
    for aid in ("design-reviewer--lead-reviewer",
                "design-reviewer--lead-reviewer--reviewer-helper",
                "design-reviewer--lead-researcher",
                "design-reviewer--lead-researcher--research-helper"):
        assert settings[aid] == settings["design-reviewer"]
    # The roster the run executes agrees: the same templates, kinds and parents.
    roster = dagents.Roster(agents)
    assert dagents.problems(agents, max_depth=2) == []
    assert [(t.id, t.kind) for t in roster.children("design-reviewer--lead-reviewer")] == [
        ("design-reviewer--lead-reviewer--reviewer-helper", "reviewer")]
    assert {t.id: t.kind for t in roster.children("design-reviewer")} == {
        "design-reviewer--lead-reviewer": "reviewer", "design-reviewer--lead-researcher": "reader"}


# Inheritance follows the actual top-level slot, not a lead variant's first base profile;
# a nested declaration wins and passes to its own helpers.
def test_nested_settings_inherit_from_the_actual_slot_and_keep_nested_overrides():
    security = {"communication": "handoffs", "reason": "Security review."}
    architecture = {"communication": "blind", "reason": "Architecture review."}
    params = {
        "agents": {
            "security-reviewer": {"profile": "lead-reviewer", "parent": None},
            "security-reviewer--reviewer-helper": {
                "profile": "reviewer-helper", "parent": "security-reviewer"},
            "design-reviewer": {"profile": "lead-reviewer", "parent": None},
            "design-reviewer--lead-reviewer": {
                "profile": "lead-reviewer", "parent": "design-reviewer"},
            "design-reviewer--lead-reviewer--reviewer-helper": {
                "profile": "reviewer-helper", "parent": "design-reviewer--lead-reviewer"},
        },
        "agent_parameters": {
            "security-reviewer": security,
            "design-reviewer": architecture,
            "design-reviewer--lead-reviewer": {"reason": "Nested architecture review."},
        },
    }
    got = wa.inherit_agent_parameters(params)["agent_parameters"]
    assert got["security-reviewer--reviewer-helper"] == security
    nested = {"communication": "blind", "reason": "Nested architecture review."}
    assert got["design-reviewer--lead-reviewer"] == nested
    assert got["design-reviewer--lead-reviewer--reviewer-helper"] == nested
    assert "design-reviewer--lead-reviewer--reviewer-helper" not in params["agent_parameters"]


# Deferring generated helper inheritance does not admit an override for an agent the
# submitted roster does not have.
def test_an_override_for_a_removed_helper_is_still_refused(world):
    p = _reviewing_team(world)
    p["agent_parameters"]["design-reviewer--reviewer-helper"] = dict(
        p["agent_parameters"]["design-reviewer"])
    got = [x for x in _problems(world, p)
           if x.path == "parameters.agent_parameters.design-reviewer--reviewer-helper"]
    assert [x.message for x in got] == ["names an agent this workflow does not have"]


# A depth limit of 1 refuses both depth-two helpers on their parent fields, and a
# children limit of 2 refuses a third child.
def test_the_depth_and_children_limits_bound_a_nested_review_tree(world):
    p = _reviewing_team(world)
    p["delegation"]["max_depth"] = 1
    deep = [x for x in _problems(world, p) if "level" in x.message]
    assert {x.path for x in deep} == {
        "parameters.agents.design-reviewer--lead-reviewer--reviewer-helper.parent",
        "parameters.agents.design-reviewer--lead-researcher--research-helper.parent"}
    p["delegation"]["max_depth"] = 2
    p["agents"]["design-reviewer--more"] = _kid("design-reviewer", "reviewer-helper",
                                                sel(OPENAI_API, GPT))
    p["delegation"]["max_children"] = 2
    assert any(x.path == "parameters.agents.design-reviewer" and "allows 2" in x.message
               for x in _problems(world, p)), "three kinds under it, two allowed"


# An editing helper or Lead Builder under a reviewer, directly or through a nested lead,
# is refused on its profile with the hierarchy rule's reason, and the definition does
# not resolve.
@pytest.mark.parametrize("where, profile, under", [
    ("directly", "builder-helper", "design-reviewer"),
    ("directly", "lead-builder", "design-reviewer"),
    ("through a nested Lead Reviewer", "builder-helper", "design-reviewer--lead-reviewer"),
    ("through a nested Lead Reviewer", "lead-builder", "design-reviewer--lead-reviewer"),
    ("through a nested Lead Researcher", "builder-helper", "design-reviewer--lead-researcher"),
    ("through a nested Lead Researcher", "lead-builder", "design-reviewer--lead-researcher"),
])
def test_nothing_that_edits_sits_anywhere_under_a_reviewer(world, where, profile, under):
    p = _reviewing_team(world)
    p["agents"]["edit"] = _kid(under, profile, sel(KIMI_API, KIMI))
    got = [x for x in _problems(world, p) if x.path.startswith("parameters.agents.edit")]
    assert got, (where, profile)
    assert all(x.path == "parameters.agents.edit.profile" for x in got)
    # The reason is the hierarchy rule's own, for this lead and this helper.
    assert wa.child_refusal(p["agents"][under]["profile"], profile) in got[0].message
    with pytest.raises(wf.WorkflowError):
        v4.resolve_parameters(p, world["cfg"], CONFIG)


# A Lead Researcher under a reviewer may have a research helper, but neither a reviewer
# (a reviewer helper, a Lead Reviewer) nor an editor (a builder helper, a Lead Builder).
def test_a_reader_lead_under_a_reviewer_has_readers_only_neither_a_reviewer_nor_an_editor(world):
    p = _reviewing_team(world)
    kids = {"x": "reviewer-helper", "y": "lead-reviewer", "z": "builder-helper",
            "w": "lead-builder", "v": "research-helper"}
    for agent_id, profile in kids.items():
        p["agents"][agent_id] = _kid("design-reviewer--lead-researcher", profile,
                                     sel(OPENAI_API, GPT))
    paths = {x.path for x in _problems(world, p)}
    refused = {f"parameters.agents.{a}.profile" for a in ("x", "y", "z", "w")}
    assert refused <= paths, refused - paths
    assert not {x for x in paths if x.startswith("parameters.agents.v.")}, \
        "a research helper is a reader and is allowed"


# The team editor offers each reviewer lead its valid children and says why it refuses
# editors, offers a reader lead readers only, and offers a Lead Builder what it always
# had.
def test_the_editor_offers_a_reviewer_lead_its_valid_children_and_says_why_not_the_others(world):
    p = _reviewing_team(world)
    team = v4.team_payload(p, world["cfg"], CONFIG, rts=world["rts"])
    rows = {a["id"]: a for a in team["agents"]}
    lead = rows["design-reviewer"]
    assert {c["profile"] for c in lead["children_allowed"]} == {
        "reviewer-helper", "research-helper", "lead-reviewer", "lead-researcher"}
    refused = {c["profile"]: c["reason"] for c in lead["children_refused"]}
    assert set(refused) == {"builder-helper", "lead-builder"}
    assert all("review must not change the candidate" in why for why in refused.values())
    # The nested lead is offered its own helpers, to add a grandchild with the editor.
    nested = rows["design-reviewer--lead-reviewer"]
    assert nested["lead"] and nested["depth"] == 1
    assert {c["profile"] for c in nested["children_allowed"]} == {
        "reviewer-helper", "research-helper", "lead-reviewer", "lead-researcher"}
    assert {c["profile"] for c in nested["children_refused"]} == {"builder-helper", "lead-builder"}
    grand = rows["design-reviewer--lead-reviewer--reviewer-helper"]
    assert grand["depth"] == 2 and grand["children_allowed"] == [] and not grand["lead"]
    # The reader lead under it: readers only, and why.
    reader = rows["design-reviewer--lead-researcher"]
    assert {c["profile"] for c in reader["children_allowed"]} == {"research-helper",
                                                                   "lead-researcher"}
    assert {"lead-reviewer", "reviewer-helper", "builder-helper", "lead-builder"} == {
        c["profile"] for c in reader["children_refused"]}
    # A Lead Builder is offered what it always was, and never a reviewer.
    builder = copy.deepcopy(p)
    builder["agents"]["builder-a"]["profile"] = "lead-builder"
    row = next(a for a in wa.team_view(builder)["agents"] if a["id"] == "builder-a")
    assert {c["profile"] for c in row["children_allowed"]} == {
        "builder-helper", "research-helper", "lead-builder", "lead-researcher"}


# Before Start the page notes, without stopping the start, each reviewer's helper at any
# depth whose models are all of the builder's family.
def test_the_page_says_when_a_reviewers_helper_at_any_depth_has_no_model_outside_the_authors(
        world):
    p = _reviewing_team(world)
    p["allowance_approved"] = True
    tw.save("builder", sel(OPENAI_API, GPT), rts=world["rts"])
    p["agents"]["builder-a"] = {**p["agents"]["builder-a"], "chain": [sel(OPENAI_API, GPT)]}
    p["agents"]["design-reviewer--lead-reviewer--reviewer-helper"]["chain"] = [
        sel(OPENAI_API, GPT2)]                       # the builder's family, two levels down
    got = wa.availability(p, rts=world["rts"])
    said = {n["agent"]: n for n in got["notes"] if n.get("kind") == "review_helper_family"}
    # The two leads on the builder's family say it too, and the deep helper two levels down.
    assert set(said) == {"design-reviewer--lead-reviewer", "design-reviewer--lead-researcher",
                         "design-reviewer--lead-reviewer--reviewer-helper"}
    note = said["design-reviewer--lead-reviewer--reviewer-helper"]
    # (The note names the contributing agent and its family in words.)
    assert note["reviewers"] == ["design-reviewer"] and "Builder (OpenAI)" in note["message"], note
    assert not [x for x in got["problems"] if "family" in x.message], "it does not stop the start"
    # Another family two levels down: nothing to say about it.
    p["agents"]["design-reviewer--lead-reviewer--reviewer-helper"]["chain"] = [
        sel(OPENAI_API, GPT2), sel(KIMI_API, KIMI2)]
    again = {n["agent"] for n in wa.availability(p, rts=world["rts"])["notes"]
             if n.get("kind") == "review_helper_family"}
    assert again == {"design-reviewer--lead-reviewer", "design-reviewer--lead-researcher"}


# ----------------------------------------------------------------------------- the run

# Returns: A Lead Reviewer on the Anthropic API with a nested Lead Reviewer (whose
#   helpers list GLM then the Claude subscription, GLM only, or OpenAI) and a nested
#   Lead Researcher (whose helper lists GLM then Anthropic), plus extra.
def _reviewing_roster(**extra) -> dict:
    out = {
        "security-reviewer": {"profile": "lead-reviewer", "parent": None,
                              "chain": _chain(ANTHROPIC)},
        "security-reviewer.lead": {"profile": "lead-reviewer", "parent": "security-reviewer",
                                   "chain": _chain(OPENAI)},
        "security-reviewer.lead.deep": {"profile": "reviewer-helper",
                                        "parent": "security-reviewer.lead",
                                        "chain": _chain(GLM_ENTRY, CLAUDE_PLAN)},
        "security-reviewer.lead.glm": {"profile": "reviewer-helper",
                                       "parent": "security-reviewer.lead",
                                       "chain": _chain(GLM_ENTRY)},
        "security-reviewer.lead.oai": {"profile": "reviewer-helper",
                                       "parent": "security-reviewer.lead",
                                       "chain": _chain(OPENAI)},
        "security-reviewer.read": {"profile": "lead-researcher", "parent": "security-reviewer",
                                   "chain": _chain(OPENAI)},
        "security-reviewer.read.deep": {"profile": "research-helper",
                                        "parent": "security-reviewer.read",
                                        "chain": _chain(GLM_ENTRY, ANTHROPIC)},
    }
    out.update(extra)
    return out


# Records what run_helper records before a helper's model call: its admission and the
# chain entry it starts on.
def _admit(tree, node) -> None:
    from harness.record import events

    tree._record(events.DelegationAdmitted(
        node_id=node.id, permissions=node.permissions, model=node.model, route=node.route,
        ticket_id="T-1", builder_id=node.builder_id, parent=node.parent, parent_role=node.role,
        parent_node=node.parent_node, depth=node.depth, round=node.round,
        candidate_id=node.candidate_id, billing=node.billing, account=node.account,
        billing_role=node.billing_role, agent=node.agent, profile=node.profile,
        chain=list(node.chain),
        family=node.chain[node.start].get("family", "") if node.chain else ""))
    tree.record_entry(node, node.route, node.model, reason="primary")


# Returns: A stand-in runner whose nested leads ask for the helpers plan names, as a
#   real one would; log[agent] holds what each got back, or None when it was not offered
#   the tool.
def _leading(log, plan):
    # Admits the helper, then, for a nested lead, offers it the tool and asks its
    # planned helpers.
    async def runner(tree, node, parent):
        _admit(tree, node)
        token = dlg.HELPER_NODE.set((tree, node))
        try:
            asked = plan.get(node.agent, [])
            if asked:
                h = tree.offer(_sub_parent(node, tree))
                if h is None:
                    log[node.agent] = None
                    return {"report": node.agent}
                try:
                    got = [await _ask(tree, h, f"look at {a}", agent=a) for a in asked]
                    await asyncio.to_thread(tree.results, h)
                finally:
                    await tree.end(h)
                log[node.agent] = got
            return {"report": node.agent}
        finally:
            dlg.HELPER_NODE.reset(token)
    return runner


# Runs a review tree with the candidate written by wrote, the top reviewer asking
# top_asks and the nested leads following plan.
# Returns: (the tree, the top requests' answers, the nested leads' log).
def _run_review(tmp_path, plan, roster=None, wrote=frozenset({"zai"}),
                top_asks=("security-reviewer.lead", "security-reviewer.read"), **limits):
    log: dict = {}

    # Offers the reviewer under the candidate's families, asks the top helpers, collects
    # them and closes the tree.
    # Returns: The tree and the top answers.
    async def main():
        token = chain.CANDIDATE_FAMILIES.set(frozenset(wrote))
        try:
            tree = _tree(tmp_path, _leading(log, plan), roster=roster or _reviewing_roster(),
                         **limits)
            h = tree.offer(_parent("security-reviewer"))
        finally:
            chain.CANDIDATE_FAMILIES.reset(token)
        top = {a: await _ask(tree, h, f"look at {a}", agent=a) for a in top_asks}
        await asyncio.to_thread(tree.results, h)
        await tree.close(reason="ended")
        return tree, top

    tree, top = asyncio.run(main())
    return tree, top, log


# A nested Lead Reviewer's depth-two helper skips the GLM entry that wrote the candidate
# (recorded with its reason) and starts on the Claude subscription; a GLM-only helper is
# refused.
def test_a_nested_reviewer_lead_asks_for_its_own_helpers_on_a_family_that_did_not_write_the_candidate(
        tmp_path):
    plan = {"security-reviewer.lead": ["security-reviewer.lead.deep", "security-reviewer.lead.glm"]}
    tree, top, log = _run_review(tmp_path, plan)
    assert top["security-reviewer.lead"]["ok"]
    n = tree.nodes
    lead = n[top["security-reviewer.lead"]["id"]]
    assert (lead.depth, lead.permissions, lead.serves, lead.route) == (1, "reviewer", "reviewer",
                                                                      "openai")
    [deep, glm] = log["security-reviewer.lead"]
    # Two levels down, a reviewer's helper with a chain of its own: it never starts on the
    # family that wrote the candidate, and the entry passed over is recorded with its reason.
    d = n[deep["id"]]
    assert (d.depth, d.parent_node, d.permissions, d.serves) == (2, lead.id, "reviewer",
                                                                 "reviewer")
    assert (d.start, d.route, d.model) == (1, "claude-code", "anthropic/claude-sonnet-5")
    assert [(x["route"], x["family"]) for x in d.skipped] == [("glm", "zai")]
    assert "wrote part of this candidate" in d.skipped[0]["reason"]
    assert d.record()["skipped"] == d.skipped and d.record()["parent_node"] == lead.id
    # One whose only model is of that family is not started at all, and says why.
    assert not glm["ok"] and "may review this candidate" in glm["refused"]
    assert n[glm["id"]].status == "refused"
    refused = [e for e in _events(tmp_path / "runs" / "run-t", "delegation_refused")
               if e["node_id"] == glm["id"]]
    assert refused and "zai" in refused[0]["reason"]


# A Lead Researcher under a reviewer serves the review, and its own helper is held to
# the review's family rule at depth two.
def test_a_reader_lead_under_a_reviewer_has_helpers_that_are_still_a_reviews(tmp_path):
    plan = {"security-reviewer.read": ["security-reviewer.read.deep"]}
    tree, top, log = _run_review(tmp_path, plan)
    read = tree.nodes[top["security-reviewer.read"]["id"]]
    assert (read.permissions, read.serves, read.depth) == ("reader", "reviewer", 1)
    [deep] = log["security-reviewer.read"]
    d = tree.nodes[deep["id"]]
    assert (d.permissions, d.serves, d.depth, d.parent_node) == ("reader", "reviewer", 2, read.id)
    assert (d.start, d.route) == (1, "anthropic"), "GLM wrote the candidate: not asked"
    routed = [e for e in _events(tmp_path / "runs" / "run-t", "delegation_routed")
              if e["node_id"] == d.id]
    assert [(e["route"], e["family"], e["position"], e["in_chain"]) for e in routed] == [
        ("anthropic", "anthropic", 1, True)]
    assert "passed over" in routed[0]["reason"] and "zai" in routed[0]["reason"]


# An editing template declared under a reviewer, refused as a declaration, is still
# never run at any depth or at the top.
def test_a_template_that_would_edit_is_never_run_under_a_reviewer_whatever_was_declared(tmp_path):
    roster = _reviewing_roster(**{
        "security-reviewer.lead.writes": {"profile": "builder-helper",
                                          "parent": "security-reviewer.lead",
                                          "chain": _chain(OPENAI)},
        "security-reviewer.read.writes": {"profile": "builder-helper",
                                          "parent": "security-reviewer.read",
                                          "chain": _chain(OPENAI)},
        "security-reviewer.writes": {"profile": "lead-builder", "parent": "security-reviewer",
                                     "chain": _chain(OPENAI)}})
    assert dagents.problems(roster), "the declaration is refused as a declaration"
    plan = {"security-reviewer.lead": ["security-reviewer.lead.writes"],
            "security-reviewer.read": ["security-reviewer.read.writes"]}
    tree, _top, log = _run_review(tmp_path, plan, roster=roster)
    for lead in ("security-reviewer.lead", "security-reviewer.read"):
        [out] = log[lead]
        assert not out["ok"] and "permissions" in out["refused"], out
        assert "or fewer" in out["refused"]
    assert [n.permissions for n in tree.nodes.values() if n.status != "refused"] == [
        "reviewer", "reader"], "only the two leads ran"
    # A top-level request for the editing lead is refused the same way.
    h_roster = _reviewing_roster(**{"security-reviewer.writes": {
        "profile": "lead-builder", "parent": "security-reviewer", "chain": _chain(OPENAI)}})

    # Asks for the editing lead at the top of a new tree.
    # Returns: The answer.
    async def asking():
        tree2 = _tree(tmp_path / "second", _leading({}, {}), roster=h_roster, run_id="run-2")
        h = tree2.offer(_parent("security-reviewer"))
        return await _ask(tree2, h, "build it", agent="security-reviewer.writes")

    refused = asyncio.run(asking())
    assert not refused["ok"]
    assert "a review never changes the candidate it judges" in refused["refused"]


# Leads nest three levels when the run allows three, each level serving the review and
# the deep helper off the candidate's family; with two allowed the second nested lead is
# not offered the tool.
def test_leads_nest_to_as_many_levels_as_the_run_allows_and_every_level_is_a_review(tmp_path):
    roster = _reviewing_roster(**{
        "security-reviewer.lead.sub": {"profile": "lead-reviewer",
                                       "parent": "security-reviewer.lead",
                                       "chain": _chain(CLAUDE_PLAN)},
        "security-reviewer.lead.sub.deep": {"profile": "reviewer-helper",
                                            "parent": "security-reviewer.lead.sub",
                                            "chain": _chain(GLM_ENTRY, ANTHROPIC)}})
    plan = {"security-reviewer.lead": ["security-reviewer.lead.sub"],
            "security-reviewer.lead.sub": ["security-reviewer.lead.sub.deep"]}
    assert dagents.problems(roster, max_depth=3) == []
    assert [p for p, _m in dagents.problems(roster, max_depth=2)] == [
        "parameters.agents.security-reviewer.lead.sub.deep"], "the one too deep, named"
    tree, _top, log = _run_review(tmp_path, plan, roster=roster, max_depth=3,
                                  top_asks=("security-reviewer.lead",))
    by = {n.agent: n for n in tree.nodes.values()}
    assert [by[a].depth for a in ("security-reviewer.lead", "security-reviewer.lead.sub",
                                  "security-reviewer.lead.sub.deep")] == [1, 2, 3]
    deep = by["security-reviewer.lead.sub.deep"]
    assert (deep.parent_node, deep.serves, deep.permissions, deep.start, deep.route) == (
        by["security-reviewer.lead.sub"].id, "reviewer", "reviewer", 1, "anthropic")
    assert by["security-reviewer.lead.sub"].route == "claude-code"
    assert [x["ok"] for x in log["security-reviewer.lead.sub"]] == [True]
    # With two levels allowed the second nested lead is not given the tool to ask at all.
    tree, _top, log = _run_review(tmp_path / "b", plan, roster=roster, max_depth=2,
                                  top_asks=("security-reviewer.lead",))
    assert log["security-reviewer.lead.sub"] is None
    assert sorted(n.agent for n in tree.nodes.values()) == ["security-reviewer.lead",
                                                            "security-reviewer.lead.sub"]


# At the depth limit a nested lead is not offered the tool, and beyond the helper limit
# a nested request is refused naming it.
def test_the_nested_tree_is_bounded_by_the_runs_depth_and_helper_limits(tmp_path):
    plan = {"security-reviewer.lead": ["security-reviewer.lead.deep"]}
    # At the depth limit the nested lead is not given the tool at all.
    tree, top, log = _run_review(tmp_path, plan, max_depth=1, top_asks=("security-reviewer.lead",))
    assert top["security-reviewer.lead"]["ok"] and log["security-reviewer.lead"] is None
    assert len(tree.nodes) == 1
    # Beyond the total number of helpers, a nested request is refused and says which limit.
    plan = {"security-reviewer.lead": ["security-reviewer.lead.deep", "security-reviewer.lead.oai"]}
    tree, top, log = _run_review(tmp_path / "b", plan, max_children=2,
                                 top_asks=("security-reviewer.lead",))
    [first, second] = log["security-reviewer.lead"]
    assert first["ok"] and not second["ok"] and "limit of 2 helpers" in second["refused"]


# A resumed tree takes over the recorded depth, parent, serving kind, start entry and
# skipped entries of the review's depth-two helpers.
def test_a_resumed_run_takes_over_what_the_reviewers_tree_recorded_at_depth(tmp_path):
    from harness.delegation import durable

    plan = {"security-reviewer.lead": ["security-reviewer.lead.deep"],
            "security-reviewer.read": ["security-reviewer.read.deep"]}
    tree, _top, _log = _run_review(tmp_path, plan)
    origin = tmp_path / "runs" / "run-t"
    recorded = {n["agent"]: n for n in durable.read(origin)["nodes"]}
    deep = recorded["security-reviewer.read.deep"]
    assert (deep["depth"], deep["serves"], deep["permissions"], deep["start"]) == (
        2, "reviewer", "reader", 1)
    assert [x["family"] for x in deep["skipped"]] == ["zai"]

    # Returns: A tree replaying the origin run.
    async def resumed():
        return _tree(tmp_path, _leading({}, {}), roster=_reviewing_roster(), run_id="run-2",
                     replay_from=origin)

    again = {n.agent: n for n in asyncio.run(resumed()).nodes.values()}
    for agent in ("security-reviewer.read.deep", "security-reviewer.lead.deep"):
        old, new = next(n for n in tree.nodes.values() if n.agent == agent), again[agent]
        assert (new.depth, new.parent_node, new.serves, new.start, new.skipped) == (
            old.depth, old.parent_node, "reviewer", old.start, old.skipped), agent


# A nested Lead Reviewer's instructions carry the nested and no-verdict notes; other
# leads' do not, and a plain helper has none.
def test_a_nested_lead_reviewer_is_told_it_gives_no_verdict_and_other_leads_are_not():
    from harness.delegation import runner

    told = runner.lead_instructions("lead-reviewer")
    assert told.startswith("LEAD REVIEWER") and runner.NESTED_NOTE in told
    assert runner.NESTED_REVIEW_NOTE in told
    for other in ("lead-researcher", "lead-builder"):
        assert runner.NESTED_REVIEW_NOTE not in runner.lead_instructions(other)
    assert runner.lead_instructions("reviewer-helper") == ""


# ----------------------------------------------------------------------------- after the run

# Runs a review tree.
# Returns: (the tree, all its audit rows).
def _audit_of(tmp_path, plan, **kw):
    tree, _top, _log = _run_review(tmp_path, plan, **kw)
    return tree, _events_all(tmp_path / "runs" / "run-t")


# Returns: Every row of run_dir/audit.jsonl.
def _events_all(run_dir):
    return [json.loads(ln) for ln in (run_dir / "audit.jsonl").read_text().splitlines()]


# Returns: A build event for candidate-a written by families[0], with kw.
def _build(families=("zai",), **kw):
    return {"event": "build", "ticket_id": "T-1", "round": 1, "candidate_id": "candidate-a",
            "builder_id": "builder-a", "model": "glm/glm-5.3", "family": families[0],
            "helpers": [], "ran": [], **kw}


# The post-run independence check passes the recorded review tree and fails it with an
# editing helper or the candidate's family at depth two, or a helper's verdict.
def test_the_post_run_check_passes_the_tree_the_run_recorded_and_fails_what_it_must_not_hold(
        tmp_path):
    plan = {"security-reviewer.lead": ["security-reviewer.lead.deep"],
            "security-reviewer.read": ["security-reviewer.read.deep"]}
    tree, audit = _audit_of(tmp_path, plan)
    assert postrun.check_review_independence([_build(), *audit]) == []
    nodes = {n.agent: n for n in tree.nodes.values()}
    assert nodes["security-reviewer.lead.deep"].depth == 2
    assert nodes["security-reviewer.read.deep"].depth == 2

    # Returns: The independence violations of events with the build, as text.
    def violations(events):
        return [str(v) for v in postrun.check_review_independence([_build(), *events])]

    # (1) An editing helper anywhere under a reviewer, at depth two, however it got there.
    bad = copy.deepcopy(audit)
    deep = nodes["security-reviewer.lead.deep"].id
    for e in bad:
        if e["event"] == "delegation_admitted" and e["node_id"] == deep:
            e["permissions"] = "builder"
    [v] = violations(bad)
    assert "review-independence" in v and deep in v and "builder permissions" in v
    # (2) A family that wrote the candidate in the tree, at depth two, whatever its permissions.
    bad = copy.deepcopy(audit)
    reader_deep = nodes["security-reviewer.read.deep"].id
    for e in bad:
        if e["event"] == "delegation_routed" and e["node_id"] == reader_deep:
            e.update(route="glm", model="glm/glm-5.3", family="zai")
    [v] = violations(bad)
    assert reader_deep in v and "zai" in v and "depth 2" in v
    # The same family in a candidate it did not write is nothing.
    assert [str(x) for x in postrun.check_review_independence(
        [_build(candidate_id="candidate-z"), *bad])] == []
    # (3) A helper's verdict is still never a review, at any depth.
    extra = [{"event": "verdict", "role": "helper", "ticket_id": "T-1", "round": 1,
              "candidate_id": "candidate-a", "model": "openai/gpt-5.6-terra", "family": "openai"}]
    [helper_verdict] = postrun.check_review_independence([_build(), *audit, *extra])
    assert helper_verdict.invariant == "review-independence"
    assert "helper" in helper_verdict.detail and "candidate-a" in helper_verdict.detail


# ----------------------------------------------------------------------------- the review count

# A helper's verdict, a nested Lead Reviewer's included, is not a review: it blocks
# consensus as a foreign role and the verdict collector refuses it.
def test_a_nested_helpers_verdict_is_evidence_only_and_never_raises_the_review_count():
    from harness.decide import gate
    from harness.models import REVIEWER_ROLES, ReviewVerdict, Role, Verdict
    from harness.review.blind import BlindnessError, VerdictCollector

    # Returns: A passing verdict for role.
    def v(role):
        return ReviewVerdict(role=role, verdict=Verdict.PASS, reasoning="ok", model="m",
                             family="f", checked=("a.py",))

    both = [v(Role.SECURITY_REVIEWER), v(Role.ARCHITECTURE_REVIEWER)]
    # A nested Lead Reviewer is a helper however it is profiled (it answers in a helper's
    # form), so a verdict in its name is the helper role's, which is no reviewer's.
    nested = [*both, v(Role.HELPER), v(Role.HELPER)]
    assert gate.resolve_consensus(branch="b", verdicts=both, expected=2).approved
    outcome = gate.resolve_consensus(branch="b", verdicts=nested, expected=2)
    assert not outcome.approved and set(outcome.foreign_roles) == {Role.HELPER}
    assert len(gate.not_reviews(nested)) == 2

    # Adds both reviewers' verdicts and a helper's to a verdict collector.
    async def go():
        collector = VerdictCollector(expected=2, roles=REVIEWER_ROLES)
        await collector.add(both[0])
        with pytest.raises(BlindnessError, match="never a helper's"):
            await collector.add(v(Role.HELPER))
        await collector.add(both[1])
        assert collector.sealed and len(collector.result()) == 2

    asyncio.run(go())
