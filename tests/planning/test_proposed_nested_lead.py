# tests/planning/test_proposed_nested_lead.py
# Purpose: Checks that a Lead Builder the Task Planner proposes under the run's Lead Builder
#   is built with a helper of its own, so the proposed team can start unchanged.
# Used by: pytest (scripts/run_tests.py collects it).
# Builds the parameters of a delegated implementation from saved profiles (team_world stand-in
# connections) with the planner's proposed helper kinds, then checks the agent tree and that
# validation finds nothing to refuse.

from __future__ import annotations

import pytest

from harness.workflow import agents, blueprints, v4
from harness.workflow import stack as stack_mod
from tests.support import team_world as tw
from tests.support.team_world import CONFIG, GPT, GPT2, KIMI, KIMI_API, OPENAI_API, sel

STACK = ["prepare", "test-design", "implement-delegated", "independent-review"]
PROPOSED = {"builder": ["builder-helper", "lead-builder"]}


# Saves the team's profiles on stand-in connections in scratch XDG dirs, plus Lead Builder,
# Builder helper and Test engineer profiles; provides the routes and the trial config.
@pytest.fixture
def world(monkeypatch, tmp_path):
    monkeypatch.setenv("XDG_CONFIG_HOME", str(tmp_path / "cfg"))
    monkeypatch.setenv("XDG_STATE_HOME", str(tmp_path / "state"))
    rts = tw.routes(monkeypatch)
    tw.save_team(rts)
    tw.save("lead-builder", sel(OPENAI_API, GPT2), sel(OPENAI_API, GPT), rts=rts)
    tw.save("builder-helper", sel(KIMI_API, KIMI), rts=rts)
    tw.save("test-engineer", sel(OPENAI_API, GPT), rts=rts)
    return {"rts": rts, "cfg": tw.config()}


# Builds the delegated stack's parameters with the planner's proposed builder helpers.
# Inputs: delegation settings merged over {"enabled": True} (for example max_depth).
# Returns: the v4 parameters, including the built agent tree under "agents".
def _proposed(world, **delegation):
    compiled = stack_mod.compile_stack(STACK)
    assert compiled.ok, compiled.issues
    return v4.build_parameters(world["cfg"], compiled.components, builders=1, variants={},
                               delegation={"enabled": True, **delegation}, children=PROPOSED)


# With depth 2 allowed, the nested Lead Builder gets its own Builder helper (saved chain) and
# the team passes blueprints.problems and v4.check_parameters with no problem.
def test_the_proposed_nested_lead_has_its_own_helper_and_the_team_can_start(world):
    p = _proposed(world, max_depth=2)
    a = p["agents"]
    assert a["builder-a"]["profile"] == "lead-builder"
    under_top = sorted(a[k]["profile"] for k in agents.children_of(a, "builder-a"))
    assert under_top == ["builder-helper", "lead-builder"]
    [nested] = [k for k in agents.children_of(a, "builder-a")
                if a[k]["profile"] == "lead-builder"]
    [grand] = agents.children_of(a, nested)
    assert a[grand] == {"profile": "builder-helper", "parent": nested,
                        "chain": [sel(KIMI_API, KIMI)], "edited": False}
    # Nothing a Delegated implementation requires is missing, and nothing else
    # blocks the team as proposed.
    assert blueprints.problems(p) == []
    assert v4.check_parameters(p, world["cfg"], CONFIG) == []
    # Exactly one Lead Builder under the top one: two in the whole team.
    assert [a[k]["profile"] for k in a].count("lead-builder") == 2


# With max_depth 1 the proposed nested Lead Builder is built with no helpers under it.
def test_one_level_allowed_builds_no_second_level(world):
    p = _proposed(world, max_depth=1)
    a = p["agents"]
    [nested] = [k for k in agents.children_of(a, "builder-a")
                if a[k]["profile"] == "lead-builder"]
    assert agents.children_of(a, nested) == []
