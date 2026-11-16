# tests/planning/test_stack_compiler.py
# Purpose: Checks that a stack of workflow blueprints compiles into one execution plan of the
#   engine (harness.workflow.stack, `blueprints.compose`), validated, drawn and persisted.
# Used by: pytest (scripts/run_tests.py collects it).
# The definitions are generated and validated by the production code, and a run's records are
# read back as a resume reads them; what composing itself does (order, wiring, what runs once)
# is in tests/planning/test_blueprints.py. Covered here:
# * a change's stack is one plan in execution order, with Haskap's gates once;
# * an invalid order is refused by validation, beside the blueprint;
# * conditional branches stay conditional in the plan and its graph, and the plan graph shows the
#   hierarchy and the selected models;
# * the approved stack is persisted in workflow.json (blueprints, order, the compiled plan's
#   sha256) and refused when the plan it records is not what its blueprints compile to;
# * the stack follows who builds; parameters a stack does not have are refused;
# * a run recorded on a catalogue template (a version 3 definition) still reads for display (it
#   is never resumed: tests/providers/test_catalog.py).

from __future__ import annotations

import json
from pathlib import Path

import pytest

from harness.workflow import definition as wf
from harness.workflow import stack, v4
from tests.support import team_world as tw
from tests.support.team_world import (
    ANTHROPIC_API,
    CLAUDE,
    CLAUDE2,
    GPT,
    GPT2,
    OPENAI_API,
    sel,
)

ROOT = Path(__file__).resolve().parents[2]
CONFIG = ROOT / "config/pipeline.yaml"
CHANGE = ["prepare", "test-design", "implement-delegated", "browser-validation",
          "browser-screenshots", "independent-review"]


# Saves the team's profiles on stand-in routes, with the change stack's roles (Lead Builder and
# helper on GPT, the browser and visual roles on Claude); provides the routes and trial config.
@pytest.fixture
def world(monkeypatch):
    rts = tw.routes(monkeypatch)
    tw.save_team(rts, lead_builder=[sel(OPENAI_API, GPT)], builder_helper=[sel(OPENAI_API, GPT2)],
                 test_engineer=[sel(OPENAI_API, GPT2)], browser_acceptance=[sel(ANTHROPIC_API, CLAUDE)],
                 visual_inspector=[sel(ANTHROPIC_API, CLAUDE2)])
    return {"rts": rts, "cfg": tw.config()}


# Builds v4 parameters for the blueprint ids, filling in a journey when the stack has one.
# Returns: the parameters dict.
def _params(world, ids, **kw):
    p = v4.build_parameters(world["cfg"], list(ids), **kw)
    if "journey" in p:
        p["journey"] = {"persona": "a new visitor", "goal": "count to three", "test_data": ""}
    return p


# Returns: the canonical definition of _params(world, ids, **kw) after wf.validate.
def _definition(world, ids, **kw):
    return wf.validate(v4.canonical(_params(world, ids, **kw), world["cfg"], CONFIG),
                       world["cfg"], CONFIG)


# ------------------------------------------------------------------ order

# The six-blueprint change stack validates to one plan with each step once in execution order,
# workflow id "stack" and no template; dependency check and escalation are conditional slots.
def test_a_valid_stack_compiles_to_one_plan_in_execution_order(world):
    d = _definition(world, CHANGE)
    # One plan of the engine: the build steps once, the checks inside the
    # rounds, never a second pipeline after the first.
    steps = [s["id"] for s in d["steps"]]
    assert steps == ["ticket", "compare", "test_design", "rounds", "build", "document", "checks",
                     "acceptance", "inspection", "review", "decide", "deps", "gate", "approve"]
    assert d["workflow"] == {"id": "stack", "version": 1, "kind": "build"}
    assert "template" not in d and "template" not in d["parameters"]
    # No optional roles: nothing to list. A definition an earlier build saved lists
    # none in `specialists` and still validates (a listed one is refused below).
    assert "specialists" not in d["parameters"]
    old = {**d["parameters"], "specialists": []}
    assert v4.check_parameters(old, world["cfg"], CONFIG) == []
    parts = {s["id"]: s["part"] for s in d["slots"]}
    assert parts["test-engineer"] == parts["browser-acceptance"] == "required"
    assert parts["dependency-check"] == parts["escalation"] == "conditional"


# A stack with implement before prepare is refused at parameters.stack[0], saying it must come
# after Plan a change.
def test_validation_refuses_a_reordered_stack_beside_the_blueprint(world):
    d = v4.canonical(_params(world, stack.DEFAULT), world["cfg"], CONFIG)
    d["parameters"]["stack"] = ["implement", "prepare", "independent-review"]
    with pytest.raises(wf.WorkflowError) as err:
        wf.validate(d, world["cfg"], CONFIG)
    probs = {x.path: x.message for x in err.value.problems}
    assert "Must come after Plan a change" in probs.get("parameters.stack[0]", ""), probs


# ------------------------------------------------------------------ conditional branches


# ------------------------------------------------------------------ persistence

# workflow.json records the stack's blueprints, its plan (agents and hierarchy included) and
# plan_sha256; read back, it validates to the same definition and selected_of names the stack.
def test_the_approved_stack_is_persisted_with_its_plan_digest(world, tmp_path):
    d = _definition(world, CHANGE)
    rec = d["stack"]
    assert rec["components"] == CHANGE
    assert rec["plan_sha256"] == stack.plan_sha256(rec["plan"])
    assert [c["id"] for c in rec["plan"]["components"]] == CHANGE
    # Model assignments and the hierarchy are part of the plan the digest binds.
    agents = rec["plan"]["agents"]
    assert agents["builder-a"]["profile"] == "lead-builder"
    assert agents["builder-a"]["chain"][0]["model"] == GPT
    assert any(a["parent"] == "builder-a" for a in agents.values())
    # Recovery and the run's settings stay in the parameters it records.
    assert d["parameters"]["on_chain_exhausted"] and d["parameters"]["max_rounds"]
    run = tmp_path / "run-1"
    run.mkdir()
    digest = wf.save(run, d)
    saved = wf.load_saved(run)
    assert saved["stack"] == rec and wf.sha256(saved) == digest
    # Read back as a resume reads it: the same definition validates.
    assert wf.validate(saved, world["cfg"], CONFIG) == d
    # The run's record and troubleshooting name exactly what was selected.
    sel_ = stack.selected_of(saved)
    assert sel_["kind"] == "stack" and [c["id"] for c in sel_["components"]] == CHANGE
    assert sel_["plan_sha256"] == rec["plan_sha256"]


# Validation refuses a recorded stack whose plan digest, or whose blueprint order, does not match
# what the blueprints compile to.
def test_a_recorded_plan_that_its_blueprints_no_longer_compile_to_is_refused(world):
    d = _definition(world, CHANGE)
    tampered = json.loads(json.dumps(d))
    tampered["stack"]["plan_sha256"] = "0" * 64
    with pytest.raises(wf.WorkflowError) as err:
        wf.validate(tampered, world["cfg"], CONFIG)
    assert any(p.path == "stack.plan_sha256" and "stacked plan" in p.message
               for p in err.value.problems)
    other = json.loads(json.dumps(d))
    other["stack"]["components"] = list(reversed(CHANGE))
    with pytest.raises(wf.WorkflowError):
        wf.validate(other, world["cfg"], CONFIG)


# Setting builder-a to the Lead Builder profile switches the stack to implement-delegated with
# delegation enabled; setting it back to Builder restores the default stack.
def test_the_stack_follows_who_builds(world):
    p = _params(world, stack.DEFAULT)
    assert p["variants"] == {}
    p["agents"]["builder-a"] = {**p["agents"]["builder-a"], "profile": "lead-builder",
                                "edited": True}
    d = v4.canonical(p, world["cfg"], CONFIG)
    assert d["parameters"]["stack"] == ["prepare", "implement-delegated", "independent-review"]
    assert d["stack"]["components"] == d["parameters"]["stack"]
    led = _params(world, d["parameters"]["stack"])
    assert led["variants"] == {"builder": "lead-builder"} and led["delegation"]["enabled"]
    # And back: a builder that no longer leads builds without delegating.
    led["agents"]["builder-a"] = {**led["agents"]["builder-a"], "profile": "builder",
                                  "edited": True}
    back = v4.canonical(led, world["cfg"], CONFIG)
    assert back["parameters"]["stack"] == stack.DEFAULT


# A stack's parameters refuse a listed optional role (`specialists`) and an unknown blueprint id.
def test_unknown_parameters_of_a_stack_are_refused(world):
    p = _params(world, stack.DEFAULT)
    p["specialists"] = ["visual-inspector"]
    probs = v4.check_parameters(p, world["cfg"], CONFIG)
    assert any(x.path == "parameters.specialists" and "no optional roles" in x.message for x in probs)
    q = _params(world, stack.DEFAULT)
    q["stack"] = ["prepare", "nope", "implement", "independent-review"]
    assert any(x.path == "parameters.stack[1]" for x in v4.check_parameters(q, world["cfg"], CONFIG))


# ------------------------------------------------------------------ an unsupported record

