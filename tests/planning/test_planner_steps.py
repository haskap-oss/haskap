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

import json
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


# The setup builds a proposed step list exactly as a saved workflow of the same steps: the
# steps component, each step's agent in its own slot, the custom agents' snapshot.
def test_a_proposed_step_list_is_set_up_as_the_validated_workflow_the_run_gets(team, tmp_path):
    maker, checker, _ = _three(team)
    tok = spec._TURN_SET.set(spec.custom_set())
    try:
        state, sid = _ready(tmp_path, SetupOut.model_validate({"steps": [
            {"id": "s1", "agent": maker, "assignment": "Fix the bug with a test."},
            {"id": "s2", "agent": checker, "do": "review", "of": "s1",
             "assignment": "Check it against every criterion."}]}))
    finally:
        spec._TURN_SET.reset(tok)
    got = state.setup(sid)
    assert got["ok"], got.get("error")
    p = got["parameters"]
    assert p["stack"][0] == "agent-steps" and [s["agent"] for s in p["steps"]] == [maker, checker]
    assert p["agents"]["step-s1"]["profile"] == maker and set(p["custom_agents"]) == {maker, checker}
    assert got["composed"] == {"id": "", "name": spec.PROPOSED_STEPS}
    assert "custom_workflow" not in p        # the planner's steps keep their label


# With the CAD tools missing from the installation (a broken or unfinished install), Design a CAD part is
# listed for the planner with the repair to run, and a plan naming it is refused at the setup with
# that sentence: it never pretends to run.
def test_cad_design_with_its_component_missing_is_listed_and_never_runs(team, tmp_path):
    repair = "The CAD tools are missing from this installation: run ./setup.sh to repair it."
    assert bw.availability("cad-design") == {"ok": False, "why": repair}
    handed = spec.custom_set()
    assert handed["composed"]["cad-design"]["ok"] is False
    tok = spec._TURN_SET.set(handed)
    try:
        text = spec.workflows_section()
        state, sid = _ready(tmp_path, SetupOut.model_validate({"stack": ["cad-design"]}))
    finally:
        spec._TURN_SET.reset(tok)
    line = next(x for x in text.splitlines() if x.startswith('- cad-design "Design a CAD part"'))
    assert f"Not on this computer: {repair}" in line, line
    assert "--with-cad" not in text
    got = state.setup(sid)
    assert not got["ok"] and got["composed"]["id"] == "cad-design", got
    assert got["error"] == f"Design a CAD part cannot run on this computer. {repair}", got["error"]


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


# A saved workflow of agent steps reaches the Task Planner with the rest of the person's
# workflows, and a plan naming it (or "Use in a new task") is set up as saved: its steps, its
# agents in their own slots.
def test_a_saved_agent_step_workflow_is_offered_and_set_up_as_saved(team, tmp_path):
    from harness.ui import plan_view
    from harness.workflow import custom_workflows as cw

    maker, checker, _ = _three(team)
    rec = cw.create({"name": "Make and check", "description": "One makes, one checks.",
                     "stages": [{"type": "agent", "id": "s1", "agent": maker, "do": "work",
                                 "assignment": "Fix the bug with a test."},
                                {"type": "agent", "id": "s2", "agent": checker, "do": "review",
                                 "of": "s1", "assignment": "Check it."}]},
                    config=tw.config(), config_path=tw.CONFIG)
    handed = spec.custom_set()
    assert rec.id in handed["workflows"] and any(x.startswith(rec.id) for x in handed["lines"])
    tok = spec._TURN_SET.set(handed)
    try:
        state, sid = _ready(tmp_path, SetupOut.model_validate({"stack": [rec.id]}))
    finally:
        spec._TURN_SET.reset(tok)
    for got in (state.setup(sid), state.setup(custom_workflow=rec.id)):
        assert got["ok"], got.get("error")
        assert [s["agent"] for s in got["parameters"]["steps"]] == [maker, checker]
        assert got["custom_workflow"]["id"] == rec.id
        # The person's own workflow keeps its words; the steps component is not renamed.
        assert plan_view.workflow_words(got["parameters"]) == "My workflow: Make and check"
        assert "builtin" not in got["parameters"]["custom_workflow"]


# Design a CAD part reaches its run by its own name: the definition the setup builds carries the
# built-in workflow's id and name from this build (never the planner's copy), so the Proposed
# plan, the started plan, the run's header, Activity and graph say "Design a CAD part", never "Your
# steps" and never "My workflow". A definition naming a built-in workflow this build does not
# have is refused.
def test_cad_design_reaches_its_run_by_its_name(team, tmp_path, monkeypatch):
    from harness.cad import runtime
    from harness.record import events
    from harness.ui import context_view, plan_view, run_graph
    from harness.workflow import definition as d
    from harness.workflow import stack as stack_mod
    from harness.workflow import v4

    # The CAD tools said ready (no CAD program runs in this test).
    monkeypatch.setattr(runtime, "preflight", lambda probe=False: {"state": "ready"})
    ap.save("cad-builder", tw.sel(tw.OPENAI_API, tw.GPT2), [], rts=team)
    ap.save("cad-reviewer", tw.sel(tw.ANTHROPIC_API, tw.CLAUDE), [], rts=team)
    tok = spec._TURN_SET.set(spec.custom_set())
    try:
        state, sid = _ready(tmp_path, SetupOut.model_validate({"stack": ["cad-design"]}))
    finally:
        spec._TURN_SET.reset(tok)
    rec = spec_session.load(state.tickets_root, sid)
    rec.recommendation["composed"]["name"] = "Something else"      # the planner's copy
    spec_session.save(rec, state.tickets_root)
    got = state.setup(sid)
    assert got["ok"], got.get("error")
    snap = got["parameters"].get("custom_workflow") or {}
    assert (snap.get("id"), snap.get("name"), snap.get("builtin")) == ("cad-design", "Design a CAD part",
                                                                       True), snap
    assert got["composed"] == {"id": "cad-design", "name": "Design a CAD part"}
    assert got["custom_workflow"] is None
    definition = d.validate(v4.canonical(got["parameters"], tw.config(), tw.CONFIG), tw.config(),
                            tw.CONFIG)
    assert plan_view.workflow_words(definition) == "Design a CAD part"
    assert plan_view.started_record("r1", {"definition": definition}, None,
                                    name="Something else")["workflow"] == "Design a CAD part"
    assert stack_mod.names(definition["parameters"])["agent-steps"] == "Design a CAD part"
    assert [c["name"] for c in stack_mod.selected_of(definition)["components"]] == ["Design a CAD part"]
    graph = run_graph.plan_graph(definition)
    assert [c["name"] for c in graph["stack"]["components"]] == ["Design a CAD part"]
    # Its workflow view: the rounds its review repeats, the steps by their names.
    assert graph["view"] == "workflow" and [x["label"] for x in graph["loops"]] == ["Up to 3 rounds"], graph["loops"]
    assert "Your steps" not in json.dumps(graph)
    run_dir = tmp_path / "runs" / "r1"
    run_dir.mkdir(parents=True)
    d.save(run_dir, definition)
    started = events.LoopStarted(ticket_id="T", blueprint="agent-steps", spec_sha256="e" * 64,
                                 bounds={"iterations": 4}, scope_sha256="a" * 64,
                                 state_version=1)
    raw = [{"event": "loop_started", **started.model_dump(mode="json")}]
    assert context_view.loop_of(run_dir, raw=raw)["workflow_name"] == "Design a CAD part"
    assert context_view.loop_strip(run_dir, raw=raw)["workflow_name"] == "Design a CAD part"
    assert context_view.activity_words(started, run_dir=run_dir).startswith(
        "Loop started: Design a CAD part")
    bad = {**got["parameters"], "custom_workflow": {**snap, "id": "cad-other"}}
    assert [p.path for p in v4.snapshot_problems(bad)] == ["parameters.custom_workflow.builtin"]


# Plan details and Adjust plan send the stack they show back with each change: a Design a CAD part plan's
# setup resolves the same with its stack sent (its steps are the plan's, never "There is no
# workflow 'agent-steps'"), and the stack check of its order compiles with those steps and names
# them "Design a CAD part".
def test_a_cad_design_plan_resolves_with_the_stack_its_page_sends(team, tmp_path, monkeypatch):
    from harness.cad import runtime
    from harness.ui import plan_preview

    monkeypatch.setattr(runtime, "preflight", lambda probe=False: {"state": "ready"})
    ap.save("cad-builder", tw.sel(tw.OPENAI_API, tw.GPT2), [], rts=team)
    ap.save("cad-reviewer", tw.sel(tw.ANTHROPIC_API, tw.CLAUDE), [], rts=team)
    tok = spec._TURN_SET.set(spec.custom_set())
    try:
        state, sid = _ready(tmp_path, SetupOut.model_validate({"stack": ["cad-design"]}))
    finally:
        spec._TURN_SET.reset(tok)
    first = state.setup(sid)
    assert first["ok"], first.get("error")
    shown = list(first["parameters"]["stack"])
    again = state.setup(sid, stack=shown)
    assert again["ok"], again.get("error")
    assert again["parameters"]["steps"] == first["parameters"]["steps"]
    names = [c["name"] for c in again["stack_view"]["components"]]
    assert names[0] == "Design a CAD part" and "Your steps" not in names, names
    assert not any(c["problem"] for c in again["stack_view"]["components"])
    code, view = plan_preview.stack_check({"stack": shown, "parameters": again["parameters"]})
    assert code == 200 and view["ok"], view
    assert view["components"][0]["name"] == "Design a CAD part"
    _code, bare = plan_preview.stack_check({"stack": shown})
    assert not bare["ok"], "without the plan's steps the order cannot compile"
