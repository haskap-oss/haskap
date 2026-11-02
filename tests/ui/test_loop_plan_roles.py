# tests/ui/test_loop_plan_roles.py
# Purpose: Checks that a loop's plan graph draws the roles the loop runs, and no other.
# Used by: pytest (scripts/run_tests.py collects it).
#
# A loop chooses from its own records (its select and judge states): it has no
# coordinator, no escalation summary and no research-compare step, and a run records
# each as skipped with why (harness.loop.engine.record_unused).
# Its plan graph therefore does not draw them (harness.ui.loop_graph.NEVER_IN_A_LOOP),
# while the reviewers and specialists that work inside each verdict are drawn; a plan
# without a loop still draws its coordinator.
# Refine against a rubric says which loops it may follow (Build in milestones and Measured
# optimization hand it a candidate) and is refused after any other loop workflow
# (Evidence-based and Computational research).
# Connections are simulated by the fixed team of tests/planning/test_blueprints.py;
# previews send no model request.

from __future__ import annotations

import pytest

from harness.ui import loop_graph
from harness.workflow import blueprints as bp
from tests.planning.test_blueprints import CONFIG, world  # noqa: F401 - the fixed team

LOOP_STACKS = [["long-horizon", "independent-review"],
               ["diagnose-repair", "browser-validation", "independent-review"],
               ["quality-refinement", "independent-review"],
               ["measured-optimization", "independent-review"],
               ["test-design", "diagnose-repair", "browser-validation", "independent-review"]]


# Returns the preview graph that plan_preview.plan_graph builds for `stack` with the
# fixed team.
# Errors: fails the test when the answer's status is not 200.
def _graph(world, stack):  # noqa: F811
    from harness.ui import plan_preview

    code, g = plan_preview.plan_graph({"stack": stack}, world["cfg"], CONFIG)
    assert code == 200, g
    return g


# Each loop stack's plan graph draws no coordinator, synthesizer, escalation or
# research-compare agent outside the loop's states, draws the reviewers (and browser
# acceptance when chosen) in the services row, and has no edge to an undrawn node.
@pytest.mark.parametrize("stack", LOOP_STACKS, ids=lambda s: "+".join(s))
def test_a_loop_plan_graph_draws_no_role_the_loop_never_runs(world, stack):  # noqa: F811
    g = _graph(world, stack)
    roles = {n["id"]: n.get("role", "") for n in g["nodes"] if n.get("kind") in ("agent", "helper")}
    assert not {i for i, r in roles.items() if r in loop_graph.NEVER_IN_A_LOOP
                and not i.startswith("state:")}, roles
    assert "agent:coordinator" not in roles, roles
    # The reviewers inside each verdict are drawn, with what they are part of.
    inside = {n["id"] for n in g["nodes"] if n.get("row") == "row:services"}
    assert {"agent:security-reviewer", "agent:design-reviewer"} <= inside, inside
    if "browser-validation" in stack:
        assert "agent:browser-acceptance" in inside, inside
    # No edge reaches a node that is not drawn.
    ids = {n["id"] for n in g["nodes"]}
    assert all(e["from"] in ids and e["to"] in ids for e in g["edges"]), [
        e for e in g["edges"] if e["from"] not in ids or e["to"] not in ids]


# A plan of Build and Review independently draws the coordinator.
def test_a_plan_without_a_loop_still_draws_its_coordinator(world):  # noqa: F811
    g = _graph(world, ["implement", "independent-review"])
    assert "agent:coordinator" in {n["id"] for n in g["nodes"]}


# The engine's skip reason for each role the plan graph leaves out holds for every loop:
# none says the run "did not reach" it.
def test_the_loop_never_runs_what_its_plan_graph_leaves_out():
    from harness.loop import engine

    for role in loop_graph.NEVER_IN_A_LOOP:
        stage = engine._STAGE_OF[role]
        assert "did not reach" not in engine._UNUSED_WHY[stage], (role, engine._UNUSED_WHY[stage])


# Refine against a rubric's blueprint text names the loops it follows (Build in milestones and
# Improve a measured result), it composes after each, and it is refused, with the reason naming
# the loop, after each other loop workflow.
def test_quality_refinement_says_which_loop_it_follows_and_refuses_any_other():
    from tests.planning.test_loop_workflows import LOOPS

    b = bp.blueprint("quality-refinement")
    said = f"{b.purpose} {b.excludes_why} {b.order_why}"
    follows = ("long-horizon", "measured-optimization")
    for before in follows:
        assert bp.blueprint(before).name in said, (before, said)
        assert not bp.compose([before, "quality-refinement", "independent-review"]).issues, before
    assert "only loop" not in said, said
    others = [x for x in LOOPS if x not in (*follows, "quality-refinement")]
    assert others == ["evidence-research", "computational-research"], others
    for other in others:
        issues = bp.compose([other, "quality-refinement", "independent-review"]).issues
        name = bp.blueprint(other).name
        assert any(i.component == "quality-refinement" and i.message.startswith(
            f"Refine against a rubric cannot follow {name} in one run") for i in issues), (other, issues)
