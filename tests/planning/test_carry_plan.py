# tests/planning/test_carry_plan.py
# Purpose: Checks which criteria evidence a composed plan can show, as judged before Start.
# Used by: pytest (scripts/run_tests.py collects it).
# A criterion shown by its tests and by the review of the finished change (`tests` plus
# `records:review; scope: final`) is reachable in a composed plan: the review runs at the final
# loop's verdict (Refine against a rubric here) and harness.loop.carry carries it there, so
# criteria_plan.problems must not refuse it. Evidence no loop of the plan can show is still
# refused: in a composed plan each loop measures only with its own task inputs
# (blueprints.TICKET_USES). Tickets are built from tests/support/handoff_world.TICKET.

from __future__ import annotations

from harness.decide import criteria_plan, ticket_doc
from harness.workflow import blueprints
from tests.support import handoff_world as hw

# The five-component plan whose criteria evidence these tests judge.
LIVE_STACK = ["prepare", "long-horizon", "quality-refinement", "browser-validation",
              "independent-review"]
REVIEWED = "## Criteria evidence\n\n- AC1: tests\n- AC2: tests\n- AC3: tests\n" \
           "- AC3: records:review; scope: final\n\n## Constraints\n"
MEASURED = "## Criteria evidence\n\n- AC1: tests\n- AC2: tests\n- AC3: measure; metric: seconds\n" \
           "\n## Constraints\n"
EVALUATOR = "## Evaluator\n\n- command: python bench.py\n- metric: seconds\n- direction: min\n" \
            "- repeats: 1\n\n## Notes\n"


# Parses handoff_world's ticket with `evidence` (a section ending in the Constraints heading)
# inserted before its Constraints section.
# Inputs: rubric=False drops the Rubric section; evaluator=True adds an Evaluator section.
# Returns: the parsed ticket.
def _ticket(evidence: str, *, rubric: bool = True, evaluator: bool = False):
    text = hw.TICKET.replace("## Constraints\n", evidence, 1)
    if not rubric:
        text = text.replace("## Rubric\n\nrubric/rubric.yaml\n\n", "")
    if evaluator:
        text = text.replace("## Notes\n", EVALUATOR, 1)
    t, _ = ticket_doc.parse(text)
    return t


# A final-scope review is not refused for composed stacks or for a saved definition whose
# loop phases record their own task inputs (only the rubric measures there).
def test_a_review_shown_at_the_final_loops_verdict_is_not_refused_for_the_composed_plan():
    t = _ticket(REVIEWED)
    for stack in (LIVE_STACK, ["long-horizon", "quality-refinement", "independent-review"],
                  ["long-horizon", "independent-review"]):
        cap = criteria_plan.of_stack(stack)
        assert cap is not None and criteria_plan.problems(t, cap) == [], stack
    # A saved definition records each loop's own task inputs.
    phases = blueprints.phases(["long-horizon", "quality-refinement", "independent-review"],
                               {}, hw.SLOTS)
    definition = {"stack": {"components": ["long-horizon", "quality-refinement",
                                           "independent-review"], "plan": {"phases": phases}}}
    cap = criteria_plan.of_definition(definition)
    assert cap["measures_with"] == ["rubric"] and cap["reviews_final"]
    assert criteria_plan.problems(t, cap) == []


# A measured criterion is reachable when the final loop (Refine against a rubric) measures with
# the task's rubric.
def test_a_measurement_the_final_loop_makes_is_reachable_and_not_refused():
    t = _ticket(MEASURED)
    assert criteria_plan.problems(t, criteria_plan.of_stack(
        ["long-horizon", "quality-refinement", "independent-review"])) == []


# A measurement with the task's evaluator is refused in a composed plan where only Quality
# refinement (the rubric's loop) measures, and accepted when that loop runs alone.
def test_a_measurement_no_loop_of_the_composed_plan_makes_is_refused_before_start():
    t = _ticket(MEASURED, evaluator=True, rubric=False)
    said = criteria_plan.problems(t, criteria_plan.of_stack(
        ["long-horizon", "quality-refinement", "independent-review"]))
    assert said == [("AC3 is to be shown by a measurement, but no workflow of this plan measures "
                     "with the task's evaluator: add the workflow that measures with it, or have "
                     "the criterion shown by tests")]
    # A single loop measures with every task input, so the same ticket is not refused.
    assert criteria_plan.problems(t, criteria_plan.of_stack(
        ["quality-refinement", "independent-review"])) == []


# A Long-horizon-only plan without reviews refuses a review criterion, and a lone Quality
# refinement loop measures with both the evaluator and the rubric.
def test_a_plan_of_one_loop_is_judged_as_before():
    t = _ticket(REVIEWED, rubric=False)
    cap = criteria_plan.capabilities(components=["long-horizon"], workflow="loop")
    assert criteria_plan.problems(t, cap) == [
        ("AC3 asks for an independent review, but this plan holds no reviews: add Review "
         "independently to the plan")]
    one = criteria_plan.capabilities(components=["quality-refinement"], workflow="loop")
    assert one["measures_with"] == ["evaluator", "rubric"]
