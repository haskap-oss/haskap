# tests/planning/test_report_substitution.py
# Purpose: Checks that a report's workflow is never silently substituted, and that a plan's schema
#   has no Simulated user journey (the removed workflow).
# Used by: pytest (scripts/run_tests.py collects it).
# A report-only Delegated research and preparation is judged as itself: an investigation whose
# Lead Researcher must delegate. A report of Plan a change alone runs as Research from sources,
# and the Workflows card says so. The end-to-end run is tests/journeys/test_report_delegated.py.

from __future__ import annotations

from harness.decide import criteria_plan
from harness.workflow import blueprints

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


# The Workflows cards say that prepare alone runs as Research from sources, with its Use helpers
# option, and list no prepare-delegated card.
def test_the_cards_say_what_runs():
    from harness.ui import team

    cards = {c["id"]: c for c in team.components_library()}
    assert cards["prepare"]["outcome"] == team.REPORT_ALONE
    assert "Research from sources" in team.REPORT_ALONE
    assert "prepare-delegated" not in cards
    assert [o["id"] for o in cards["prepare"]["options"]] == ["helpers"]


# ------------------------------------------------------------------ removed workflows

# The Simulated user journey workflow is gone: the plan's schema has no journey.
def test_the_schema_has_no_journey():
    from harness.agents.schemas import SpecOut
    from harness.subscription import schema

    defs = schema.strict(SpecOut).get("$defs") or {}
    assert "journey" not in defs["SetupOut"]["properties"] and "JourneyOut" not in defs
