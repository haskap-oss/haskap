# tests/planning/test_cad_agent_steps.py
# Purpose: Checks Haskap's Design a CAD part workflow (its CAD Builder and CAD Reviewer, built-in agents in the capability format) and how the plan words the steps of a workflow made agent by agent.
# Used by: pytest (scripts/run_tests.py collects it).
#
# Connections are simulated (tests/support/team_world.py); no model or provider is called. The
# CAD tools are hidden by pointing HASKAP_TOOLCHAINS at an empty folder.

from __future__ import annotations

import pytest

from harness.catalog import custom, protocols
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

