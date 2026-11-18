# tests/planning/test_planner_steps.py
# Purpose: Checks what the Task Planner is offered and may propose for workflows made agent by agent: the person's agents by eligibility, step lists checked before anything runs, and Haskap's Design a CAD part workflow with its CAD Builder and CAD Reviewer.
# Used by: pytest (scripts/run_tests.py collects it).
#
# The planner's turn runs in a sandbox that cannot read the stores, so the host hands it the
# set it may propose from (harness.agents.spec.custom_set): the person's workflows, the agents a
# step may use (by harness.catalog.protocols, never by name) and Haskap's workflows made agent
# by agent with what this computer lacks for them. These tests read that set, the WORKFLOWS
# section built from it, the checks a proposed step list must pass, the recommendation it
# becomes and the setup the UI builds from it (harness.ui.server.UIState.setup). Custom agents
# are made in the test's own store (tests/conftest.py); connections are simulated
# (tests/support/team_world.py); no model or provider is called. The CAD tools are hidden by
# pointing HASKAP_TOOLCHAINS at an empty folder.

from __future__ import annotations

from pathlib import Path

import pytest

from harness.agents import spec
from harness.agents.schemas import SetupOut
from harness.catalog import custom, protocols
from harness.decide import spec_session
from harness.runtime import agent_profiles as ap
from harness.workflow import builtin_workflows as bw
from tests.support import team_world as tw


# The person's connections and saved team, and the CAD tools hidden (an empty toolchains folder).
@pytest.fixture
def team(monkeypatch, tmp_path):
    rts = tw.routes(monkeypatch)
    tw.save_team(rts)
    empty = tmp_path / "toolchains"
    empty.mkdir()
    monkeypatch.setenv("HASKAP_TOOLCHAINS", str(empty))
    return rts


# Returns: A saved custom agent with capabilities caps and a model, its id.
def _agent(name: str, caps: list[str], rts, template: str = "") -> str:
    a = custom.create({"name": name, "template": template, "description": f"{name}.",
                       "purpose": f"Works as {name}.", "capabilities": caps})
    ap.save(a.id, tw.sel(tw.OPENAI_API, tw.GPT2), [], rts=rts)
    return a.id


# Returns: The three agents of these tests: one that changes files, one that reviews, and one
#   that only uses the app in a browser (it fits no step).
def _three(rts) -> tuple[str, str, str]:
    maker = _agent("Change maker", ["read_files", "edit_files", "run_commands"], rts)
    checker = _agent("Change checker", ["read_files", "run_commands"], rts)
    clicker = _agent("Page clicker", ["browser", "see_images"], rts)
    return maker, checker, clicker


# The planner is handed the person's agents by what their capabilities let them do in a step;
# an agent that fits no step is not offered at all, and the WORKFLOWS section says so.
def test_the_planner_is_offered_eligible_agents_and_never_an_ineligible_one(team):
    maker, checker, clicker = _three(team)
    handed = spec.custom_set()
    agents = handed["agents"]
    assert agents[maker]["custom"] and "work (changes files)" in agents[maker]["can"], agents[maker]
    assert "review" in agents[checker]["can"], agents[checker]
    assert clicker not in agents, "an agent no step protocol admits is never offered"
    # Haskap's own CAD agents are offered for the step each fits, as built-in agents.
    assert agents["cad-builder"]["can"] == ["work (changes files)"] and not agents["cad-builder"]["custom"]
    assert agents["cad-reviewer"]["can"] == ["review"]
    tok = spec._TURN_SET.set(handed)
    try:
        text = spec.workflows_section()
    finally:
        spec._TURN_SET.reset(tok)
    assert "AGENTS FOR STEPS" in text and f'{maker} "Change maker" (theirs)' in text, text
    assert clicker not in text and "Page clicker" not in text


# A step list naming an agent not offered for that kind of step goes back to the planner with
# one sentence each (the turn corrects it); a sound one becomes the recommendation's workflow
# made agent by agent, never a silent swap.
def test_a_proposed_step_list_is_checked_by_eligibility_before_it_becomes_the_plan(team):
    maker, checker, clicker = _three(team)
    tok = spec._TURN_SET.set(spec.custom_set())
    try:
        bad = SetupOut.model_validate({"steps": [
            {"id": "s1", "agent": clicker, "assignment": "Click through the page."},
            {"id": "s2", "agent": "cad-reviewer", "do": "work", "assignment": "Build it."},
            {"id": "s3", "agent": checker, "do": "review", "of": "s9", "assignment": "Check."}]})
        problems = spec.steps_problems(bad)
        good = SetupOut.model_validate({"steps": [
            {"id": "s1", "agent": maker, "label": "Make", "assignment": "Fix the bug with a test."},
            {"id": "s2", "agent": checker, "do": "review", "of": "s1", "revisions": 1,
             "assignment": "Check it against every criterion."}]})
        rec = spec.recommendation_from(good, tw.config())
        refused = spec.recommendation_from(bad, tw.config())
    finally:
        spec._TURN_SET.reset(tok)
    assert any("setup.steps[0].agent" in p and "AGENTS FOR STEPS" in p for p in problems), problems
    assert any("setup.steps[1].agent" in p and "CAD Reviewer cannot do a work step" in p
               for p in problems), problems
    assert any("setup.steps[2].of" in p for p in problems), problems
    assert spec.steps_problems(good) == []
    assert rec["stack"] == ["agent-steps"] and rec["composed"]["id"] == ""
    assert [(s["agent"], s["do"]) for s in rec["composed"]["stages"]] == [(maker, "work"),
                                                                          (checker, "review")]
    assert "composed" not in refused and any("could not be used" in n for n in refused["notes"])


# Returns: A UI state on the test configuration with a ready conversation whose recommendation
#   came from setup; (state, session id).
def _ready(tmp_path: Path, setup: SetupOut):
    from harness.ui import server

    state = server.UIState(tw.config(), tw.CONFIG, tmp_path / "tickets")
    s = spec_session.Session(session_id=spec_session.new_session_id(), objective="Do it.")
    spec_session.append(s, "human", "Do it.")
    s.recommendation = spec.recommendation_for(s, setup, tw.config())
    s.status = "ready"
    spec_session.save(s, state.tickets_root)
    return state, s.session_id


# The CAD Builder and CAD Reviewer are built-in agents in the capability format: listed with the
# built-in agents, never in the person's store, duplicable into My agents with the same tools,
# and eligible only for the steps their capabilities fit.
def test_the_cad_agents_are_built_in_capability_agents(team):
    b, r = ap.BY_ID["cad-builder"], ap.BY_ID["cad-reviewer"]
    assert (b.group, r.group, b.custom, r.custom) == ("Building", "Review", False, False)
    assert "cad_modeling" in b.capabilities and "cad_view" in r.capabilities
    assert "vision" in r.needs and ap.base_of("cad-builder") == "builder"
    assert custom.listing()["agents"] == {}, "nothing of Haskap's is in the person's store"
    assert protocols.eligible("cad-builder", "step_work") == []
    assert protocols.eligible("cad-reviewer", "step_review", ("vision",)) == []
    assert protocols.eligible("cad-builder", "step_review") and protocols.eligible("cad-reviewer", "step_work")
    copy = custom.duplicate("cad-reviewer", rts=team)
    assert custom.ID_RE.match(copy.id) and copy.name == "CAD Reviewer copy"
    assert set(copy.capabilities) == set(custom.builtin_agent("cad-reviewer").capabilities)
    assert ap.BY_ID[copy.id].custom and ap.BY_ID[copy.id].group == "My agents"
    with pytest.raises(KeyError):
        custom.update("cad-builder", {"name": "Mine now"})
    with pytest.raises(KeyError):
        custom.delete("cad-builder")


# The Proposed plan names each agent of Design a CAD part and Haskap's CAD check in its checks line.
def test_the_plan_names_the_cad_agents_and_haskap_s_cad_check(team):
    from harness.ui import plan_view
    from harness.workflow import custom_workflows as cw

    body, _ = cw.parse(bw.get("cad-design")["body"])
    words = plan_view.steps({"parameters": {"stack": ["agent-steps", "independent-review"],
                                            "steps": cw.compile_steps(body)}})
    texts = [s["text"] for s in words["steps"]]
    assert texts[0].startswith("CAD Builder: ") and texts[1].startswith(
        "CAD Reviewer reviews step 1 (CAD Builder): "), texts
    assert texts[1].endswith("Sends it back at most 2 times."), texts
    assert "the CAD check of each candidate" in words["checks"], words["checks"]


# Each step of a workflow made agent by agent says its rules on its own line, once: which step it
# runs at the same time as, how it repeats, which step it reviews and under which condition.
def test_the_plan_says_each_step_s_rules_once():
    from harness.ui import plan_view

    steps = [{"id": "s1", "agent_name": "Maker", "mode": "write", "assignment": "Make it."},
             {"id": "s2", "agent_name": "Tester", "mode": "read", "assignment": "Test it.",
              "with": "s1"},
             {"id": "s3", "agent_name": "Fixer", "mode": "write", "assignment": "Fix it.",
              "repeat": {"until": "step_done", "max": 2, "from": ""}},
             {"id": "s4", "agent_name": "Checker", "mode": "review", "of": "s3", "revisions": 1,
              "assignment": "Check it.", "when": "review_revise"}]
    got = [(x["text"], x["when"]) for x in plan_view._agent_step_words(steps)]
    assert got == [
        ("Maker: Make it.", ""),
        ("Tester: Test it. At the same time as step 1.", ""),
        ("Fixer: Fix it. Repeats until the step says its work is finished, at most 2 more times.", ""),
        ("Checker reviews step 3 (Fixer): Check it. Sends it back at most 1 time.",
         "When the last review asks for changes")], got

