# tests/planning/test_report_substitution.py
# Purpose: Checks that a report's workflow is never silently substituted, and that the removed
#   Simulated user journey is planned without, said why.
# Used by: pytest (scripts/run_tests.py collects it).
# A report-only Delegated research and preparation is judged, recommended and started as itself:
# an investigation whose Lead Researcher must delegate. A report of Research and preparation alone
# runs as Evidence-based research, and that is said wherever the plan is seen: the Task Planner's
# menu, the feedback it gets when a criterion does not fit, the recommendation the setup page
# shows, and the Workflows card. The planner's schema has no journey, and an answer naming the
# removed workflow is planned without it.
# Planner turns run in process with a stand-in answer (`spec._ask` replaced); the end-to-end run
# is tests/journeys/test_report_delegated.py.

from __future__ import annotations

from pathlib import Path

from harness.agents import spec as spec_mod
from harness.decide import criteria_plan, ticket_doc
from harness.workflow import blueprints, v4
from harness.workflow import definition as wf
from tests.journeys import test_report_delegated as rd
from tests.planning.test_blueprints import (  # noqa: F401 - the fixed team
    CONFIG,
    _params,
    world,
)


# Runs one in-process Task Planner turn answered with the delegated report ticket and `stack`,
# with ticket fields overridden by `ticket`.
# Returns: the planning session after the turn.
def _turn(monkeypatch, tmp_path, stack, **ticket):
    answer = rd.report_answer(stack)
    if ticket:
        answer = answer.model_copy(update={"ticket": answer.ticket.model_copy(update=ticket)})
    return rd.planner_turn(monkeypatch, tmp_path / "tickets", rd.small_repo(tmp_path), answer)


# ------------------------------------------------------------------ what is judged is what runs

# The delegated report stack runs as itself with required delegation and no loop; Research alone
# runs as evidence-research (a loop) with the report note.
def test_a_delegated_report_is_judged_as_itself_with_its_required_delegation():
    cap = criteria_plan.of_stack(["prepare-delegated"])
    assert cap["runs"] == ["prepare-delegated"] and cap["notes"] == []
    assert cap["delegation"] is True and cap["loop"] is False
    # Research alone runs as Evidence-based research, and says so.
    cap = criteria_plan.of_stack(["prepare"])
    assert cap["runs"] == ["evidence-research"] and cap["notes"] == [blueprints.REPORT_NOTE]
    assert cap["loop"] is True and cap["delegation"] is False


# The report-only delegated task is ready on the first turn, recommended as prepare-delegated with
# no Evidence-based note, and its saved ticket fits that plan's criteria.
def test_a_delegated_report_task_is_ready_on_the_first_turn(monkeypatch, tmp_path):
    s = _turn(monkeypatch, tmp_path, ["prepare-delegated"])
    assert s.status == "ready" and not s.problems, s.problems
    assert s.recommendation["stack"] == ["prepare-delegated"]
    assert not any("Evidence-based" in n for n in s.recommendation["notes"])
    t, _ = ticket_doc.parse(Path(s.ticket_path).read_text())
    assert criteria_plan.problems(t, criteria_plan.of_stack(["prepare-delegated"])) == []


# Start's validated definition for the delegated report is an investigation that requires
# delegation and has no loop, and the report ticket has no criterion problems against it.
def test_start_judges_the_delegated_report_on_the_definition_it_starts(world):  # noqa: F811
    d = wf.validate(v4.canonical({**_params(world, ["prepare-delegated"]),
                                  "allowance_approved": True}, world["cfg"], CONFIG),
                    world["cfg"], CONFIG)
    assert d["workflow"]["kind"] == "investigate"
    assert d["stack"]["components"] == ["prepare-delegated"]
    cap = criteria_plan.of_definition(d)
    assert cap["delegation"] and not cap["loop"], cap
    t = spec_mod._to_ticket(rd.report_answer(["prepare-delegated"]))
    assert criteria_plan.problems(t, cap) == []


# A report of Research alone is sent back: the planner is told the plan judged is
# evidence-research (with the report note) and that AC1 asks for delegated work.
def test_research_alone_is_sent_back_naming_the_workflow_that_will_run(monkeypatch, tmp_path):
    s = _turn(monkeypatch, tmp_path, ["prepare"])
    assert s.status != "ready" and not s.ticket_path
    said = s.turns[-1].text
    assert ("the plan judged is the one that will run (evidence-research): "
            + blueprints.REPORT_NOTE) in said, said
    assert "AC1 asks for delegated work" in said


# Research alone with a criterion it can show is ready and recommended as evidence-research, with
# the report note the setup page shows.
def test_research_alone_that_fits_is_recommended_with_the_note_the_page_shows(monkeypatch,
                                                                                tmp_path):
    s = _turn(monkeypatch, tmp_path, ["prepare"], criteria_evidence=[],
              acceptance_criteria=["The brief answers both questions with the lines it cites"])
    assert s.status == "ready", s.turns[-1].text
    assert s.recommendation["stack"] == ["evidence-research"]
    assert blueprints.REPORT_NOTE in s.recommendation["notes"]


# The Task Planner's workflow menu and the Workflows cards say that prepare alone runs as
# Evidence-based research and that prepare-delegated is a change or a report.
def test_the_planner_menu_and_the_cards_say_what_runs():
    from harness.ui import team

    menu = spec_mod.workflows_section()
    assert "- prepare [part of a change; on its own, it runs as evidence-research]" in menu
    # Its Use helpers option is said with it: a report of it with helpers runs as itself.
    assert "Use helpers (put lead-researcher in setup.leads for research)" in menu
    assert "- prepare-delegated [" not in menu
    assert "prepare alone runs as evidence-research" in menu
    cards = {c["id"]: c for c in team.components_library()}
    assert cards["prepare"]["outcome"] == team.REPORT_ALONE
    assert "Evidence-based research" in team.REPORT_ALONE
    assert "prepare-delegated" not in cards
    assert [o["id"] for o in cards["prepare"]["options"]] == ["helpers"]


# ------------------------------------------------------------------ removed workflows

# The Simulated user journey workflow is gone: the Task Planner's schema has no journey, and an
# answer that still names user-journey gets a plan without it, with the sentence that says why.
def test_an_answer_naming_the_removed_journey_workflow_is_planned_without_it():
    from harness.agents.schemas import SpecOut
    from harness.subscription import schema

    defs = schema.strict(SpecOut).get("$defs") or {}
    assert "journey" not in defs["SetupOut"]["properties"] and "JourneyOut" not in defs
    rec = spec_mod.recommendation_from(SpecOut.model_validate({
        "ready": True, "reply": "r", "setup": {"stack": ["user-journey"]}}).setup,
        __import__("harness.config", fromlist=["x"]).load_config(CONFIG))
    assert "user-journey" not in rec["stack"] and "journey" not in rec
    assert any("no longer has the simulated user journey workflow" in n.lower()
               for n in rec["notes"]), rec["notes"]
