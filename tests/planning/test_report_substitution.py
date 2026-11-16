# tests/planning/test_report_substitution.py
# Purpose: Checks that a report's workflow is never silently substituted, and that the removed
#   Simulated user journey is planned without, said why.
# Used by: pytest (scripts/run_tests.py collects it).
# A report-only Delegated research and preparation is judged, recommended and started as itself:
# an investigation whose Lead Researcher must delegate. A report of Plan a change alone
# runs as Research from sources, and that is said wherever the plan is seen: the Task Planner's
# menu, the feedback it gets when a criterion does not fit, the recommendation the setup page
# shows, and the Workflows card. The planner's schema has no journey, and an answer naming the
# removed workflow is planned without it.
# Planner turns run in process with a stand-in answer (`spec._ask` replaced); the end-to-end run
# is tests/journeys/test_report_delegated.py.

from __future__ import annotations

from harness.agents import spec as spec_mod
from harness.decide import criteria_plan
from harness.workflow import blueprints
from tests.planning.test_blueprints import (  # noqa: F401 - the fixed team
    CONFIG,
    _params,
    world,
)

# ------------------------------------------------------------------ what is judged is what runs

# The delegated report stack runs as itself with required delegation and no loop; Research alone
# runs as evidence-research (a loop) with the report note.
def test_a_delegated_report_is_judged_as_itself_with_its_required_delegation():
    cap = criteria_plan.of_stack(["prepare-delegated"])
    assert cap["runs"] == ["prepare-delegated"] and cap["notes"] == []
    assert cap["delegation"] is True and cap["loop"] is False
    # Research alone runs as Research from sources, and says so.
    cap = criteria_plan.of_stack(["prepare"])
    assert cap["runs"] == ["evidence-research"] and cap["notes"] == [blueprints.REPORT_NOTE]
    assert cap["loop"] is True and cap["delegation"] is False


# The Task Planner's workflow menu and the Workflows cards say that prepare alone runs as
# Research from sources and that prepare-delegated is a change or a report.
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
    assert "Research from sources" in team.REPORT_ALONE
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
