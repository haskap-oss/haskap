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

from harness.ui import run_graph
from harness.workflow import definition as wf
from harness.workflow import stack, v4
from tests.support import team_world as tw
from tests.support.team_world import (
    ANTHROPIC_API,
    CLAUDE,
    CLAUDE2,
    GPT,
    GPT2,
    KIMI,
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
# after Research and preparation.
def test_validation_refuses_a_reordered_stack_beside_the_blueprint(world):
    d = v4.canonical(_params(world, stack.DEFAULT), world["cfg"], CONFIG)
    d["parameters"]["stack"] = ["implement", "prepare", "independent-review"]
    with pytest.raises(wf.WorkflowError) as err:
        wf.validate(d, world["cfg"], CONFIG)
    probs = {x.path: x.message for x in err.value.problems}
    assert "Must come after Research and preparation" in probs.get("parameters.stack[0]", ""), probs


# ------------------------------------------------------------------ conditional branches

# Conditional steps and slots stay conditional in the compiled plan and its preview graph, which
# gives each its own condition and draws nothing as having run.
def test_conditional_branches_stay_conditional_in_the_plan_and_its_graph(world):
    d = _definition(world, CHANGE)
    plan = d["stack"]["plan"]
    when = {s["id"]: s["when"] for s in plan["steps"]}
    assert when["decide"] and when["deps"] and when["approve"] and when["document"]
    assert not when["build"] and not when["review"] and not when["checks"]
    cond = {s["id"]: s["conditional"] for s in plan["slots"]}
    assert cond["coordinator"] and cond["dependency-check"] and cond["escalation"]
    assert not cond["builder-a"] and not cond["security-reviewer"]
    g = run_graph.plan_graph(d)
    nodes = {n["id"]: n for n in g["nodes"]}
    assert {n["state"] for n in g["nodes"]} == {"planned"} and g["run"]["preview"] is True
    assert nodes["agent:coordinator"]["conditional"] and nodes["agent:escalation"]["conditional"]
    # The plan's own rule, not a generic "only when needed".
    assert nodes["agent:dependency-check"]["detail"].startswith(
        "Runs when the selected change modifies a dependency manifest")
    assert nodes["agent:dependency-check"]["condition"]["short"] == "If a dependency manifest changed"
    assert not nodes["agent:builder-a"]["conditional"]
    edges = {e["id"]: e for e in g["edges"]}
    rev = edges["revision:agent:coordinator->agent:builder-a"]
    assert rev["state"] == "planned" and rev["label"].startswith("If no candidate is eligible")
    assert edges["handoff:step:gate->agent:escalation"]["label"] == "If it stops without a change"
    # Nothing is drawn as having run.
    assert all(n["planned"] and not n["start"] for n in g["nodes"])


# The plan graph shows the Lead Builder with its helper and delegation edge, each agent's
# selected model, and the same top-level keys as the run graph.
def test_the_plan_graph_shows_the_hierarchy_and_the_selected_models(world):
    d = _definition(world, CHANGE)
    g = run_graph.plan_graph(d)
    nodes = {n["id"]: n for n in g["nodes"]}
    lead = nodes["agent:builder-a"]
    assert "Lead Builder" in (lead["label"], lead["sub"]) and lead["planned_model"]["ref"] == GPT
    helpers = [n for n in g["nodes"] if n["parent"] == "agent:builder-a"]
    assert helpers and helpers[0]["kind"] == "helper"
    assert helpers[0]["planned_model"]["ref"] == GPT2
    assert any(e["kind"] == "delegation" and e["to"] == helpers[0]["id"] for e in g["edges"])
    assert nodes["agent:research"]["planned_model"]["ref"] == KIMI
    assert nodes["agent:research"]["components"] == ["Research and preparation"]
    # The same model the run graph builds, so the page draws both alike.
    assert set(g) >= {"rows", "loops", "nodes", "edges", "states", "run", "version"}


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

# A completed graph_world run rewritten as a version 3 template-named definition is not drawn:
# the graph refuses it as an unsupported development version's, its selection reads as none,
# and its definition file is kept as written.
def test_a_run_recorded_on_a_template_definition_is_unsupported(tmp_path):
    from harness.ui import reader
    from tests.support import graph_world

    run = graph_world.completed_run(tmp_path)
    earlier = wf.load_saved(run)
    earlier["parameters"].pop("stack", None)
    earlier["version"] = 3
    earlier["parameters"]["template"] = "test-backed-implementation"
    earlier["template"] = {"id": "test-backed-implementation", "version": 1,
                           "workflow": earlier.pop("workflow")["kind"]}
    earlier.pop("stack", None)
    (run / wf.FILE_NAME).write_bytes(wf.encode(earlier))
    before = (run / wf.FILE_NAME).read_bytes()
    with pytest.raises(reader.UnreadableRun, match="unsupported development version"):
        run_graph.build(run, destination=None)
    saved = wf.load_saved(run)
    assert stack.selected_of(saved) == {} and wf.workflow_kind(saved) == ""
    assert (run / wf.FILE_NAME).read_bytes() == before
