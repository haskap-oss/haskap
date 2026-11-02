# tests/planning/test_blueprints.py
# Purpose: Checks workflow blueprints (harness.workflow.blueprints): distinct pieces of work
#   composed into one plan the existing engine executes.
# Used by: pytest (scripts/run_tests.py collects it); its world fixture, CONFIG and _definition
#   are also imported by tests/planning/test_loop_workflows.py,
#   tests/planning/test_blueprint_compiler_revision.py and 15 other test modules (mostly
#   tests/ui/ graph tests).
# Behavioural, through the production code: blueprints are loaded from the catalogue, stacks
# compiled, definitions generated and validated as a run saves and resumes them, and compiled
# into the executor's settings.
# - Each blueprint's own definition, and that no two are the same; each one, chosen alone for a
#   new setup, gives a stack that compiles into a definition.
# - Composition: outputs wired to later inputs, order by dependency, what is equivalent counted
#   once, review perspectives kept apart, every role required (a delegated blueprint's helpers
#   too), Haskap's gates apart.
# - The definition: no research step without research, the plan recorded and bound by its
#   digest, the delegation a blueprint requires reaching the executor and its lead's instructions.
# A definition naming retired components or a catalogue template is refused
# (tests/providers/test_catalog.py).

from __future__ import annotations

import json
from pathlib import Path

import pytest

from harness.workflow import blueprint_run, blueprints, stack, v4
from harness.workflow import definition as wf
from tests.support import team_world as tw
from tests.support.team_world import (
    ANTHROPIC_API,
    CLAUDE,
    CLAUDE2,
    GPT,
    GPT2,
    KIMI,
    KIMI_API,
    OPENAI_API,
    sel,
)

ROOT = Path(__file__).resolve().parents[2]
CONFIG = ROOT / "config/pipeline.yaml"
GATE_STEPS = {"ticket", "checks", "deps", "gate", "approve", "report", "read"}


# Provides a fixed team on stand-in routes (OpenAI API builders, Kimi and Anthropic research, a
# GLM Coding Plan evaluator) and the test pipeline config.
# Returns: {"rts": routes, "cfg": config}.
@pytest.fixture
def world(monkeypatch):
    rts = tw.routes(monkeypatch)
    tw.save_team(rts, lead_builder=[sel(OPENAI_API, GPT)], builder_helper=[sel(OPENAI_API, GPT2)],
                 lead_researcher=[sel(KIMI_API, KIMI)], research_helper=[sel(ANTHROPIC_API, CLAUDE2)],
                 test_engineer=[sel(OPENAI_API, GPT2)], browser_acceptance=[sel(ANTHROPIC_API, CLAUDE)],
                 visual_inspector=[sel(ANTHROPIC_API, CLAUDE2)],
                 # The loop workflows' Evaluator, of a family no producer
                 # here has (builders OpenAI, research Kimi and Anthropic).
                 evaluator=[sel(tw.GLM_CODING, tw.GLM_PLAN)],
                 author=[sel(OPENAI_API, GPT)], illustrator=[sel(OPENAI_API, GPT2)])
    return {"rts": rts, "cfg": tw.config()}


# Returns: Version 4 parameters for the stack ids, with a simulated user's journey filled in when
#   the stack has one.
def _params(world, ids, **kw):
    p = v4.build_parameters(world["cfg"], list(ids), **kw)
    if "journey" in p:           # a simulated user's journey, as the page asks for it
        p["journey"] = {"persona": "a new visitor", "goal": "count to three", "test_data": ""}
    return p


# Returns: The validated canonical definition for the stack ids.
def _definition(world, ids, **kw):
    return wf.validate(v4.canonical(_params(world, ids, **kw), world["cfg"], CONFIG),
                       world["cfg"], CONFIG)


# Research, implementation and review each run their own steps; both implementations share the
# build steps, Documentation running inside the build.
def test_the_change_blueprints_each_run_their_own_steps():
    # Research, implementation and review are each their own work.
    own = {b: tuple(blueprints.blueprint(b).steps) for b in
           ("prepare", "implement", "implement-delegated", "independent-review")}
    assert len(set(own.values())) == 3          # the two implementations share build steps
    # The Documentation role runs inside the build, after each builder.
    assert own["implement"] == own["implement-delegated"] == ("rounds", "build", "document")


# ------------------------------------------------------------------ each blueprint

# Every blueprint has a purpose, completion, inputs, outputs and role responsibilities, none
# includes Haskap's gate steps, no two share a shape, and the delegated ones require a lead
# with helpers.
def test_every_blueprint_defines_its_own_work_and_no_two_are_the_same():
    bps = blueprints.blueprints()
    # Among them the five loop workflows (tests/planning/test_loop_workflows.py holds them to their
    # own, distinct state machines) and Fix a bug, also a loop; and the parts of a
    # workflow (its options' and Haskap's independent reviews, blueprints.PARTS).
    assert list(bps) == ["prepare", "prepare-delegated", "diagnose-repair", "evidence-research",
                         "computational-research", "illustrate", "author-paper", "test-design", "implement",
                         "implement-delegated", "measured-optimization", "implement-collaborate",
                         "long-horizon", "implement-compete",
                         "quality-refinement", "browser-validation", "browser-screenshots",
                         "independent-review"]
    assert set(blueprints.PARTS) <= set(bps)
    assert blueprints.selectable() == [x for x in bps if x not in blueprints.PARTS]
    seen = set()
    for b in bps.values():
        assert b.purpose and b.completion and b.outputs and b.inputs, b.id
        assert all(r.responsibility for r in b.roles), b.id
        assert all(h.responsibility for r in b.roles for h in r.helpers), b.id
        # Haskap's shared gates are no blueprint's steps.
        assert not set(b.steps) & GATE_STEPS, (b.id, b.steps)
        shape = (b.steps, tuple(r.profile for r in b.roles), tuple(r.lead for r in b.roles),
                 tuple(json.dumps(r.parameters, sort_keys=True) for r in b.roles),
                 tuple(p.artifact for p in b.inputs), tuple(p.artifact for p in b.outputs),
                 tuple(sorted(b.builders.items())), b.loop.sha256() if b.loop else "")
        assert shape not in seen, b.id
        seen.add(shape)
    # Advertised as delegated means: a lead, its helpers, and required delegation.
    for bid in ("prepare-delegated", "implement-delegated"):
        b = bps[bid]
        assert b.delegation is not None and b.delegation.required
        assert b.lead_role is not None and b.lead_role.helpers
    for bid in ("prepare", "implement"):
        assert bps[bid].delegation is None and bps[bid].lead_role is None


# No built-in blueprint file names a model, a provider or a route.
def test_a_blueprint_names_no_model():
    for f in sorted(blueprints.BUILTIN.glob("*.yaml")):
        text = f.read_text()
        for word in ("openai/", "anthropic/", "kimi", "glm", "model:", "route:"):
            assert word not in text.lower(), (f.name, word)


# ------------------------------------------------------------------ composing

# Compiling a full stack wires each output to the later workflows and gates that use it.
def test_outputs_feed_the_later_workflows_and_gates_that_use_them():
    c = stack.compile_stack(["prepare", "test-design", "implement", "browser-validation",
                             "browser-screenshots", "independent-review"])
    assert c.ok and c.format == 2
    w = {x["artifact"]: x for x in c.wiring if x.get("from")}
    assert w["plan"]["from"] == "prepare" and w["plan"]["to"] == ["implement"]
    assert w["acceptance-tests"]["to"] == ["implement", "independent-review"]
    assert "checks" in w["acceptance-tests"]["gates"]
    assert w["candidate"]["to"] == ["browser-validation", "browser-screenshots",
                                    "independent-review"]
    assert {"checks", "gate", "app"} <= set(w["candidate"]["gates"])
    assert w["browser-results"]["to"] == ["independent-review"] and "gate" in w["browser-results"]["gates"]
    assert w["visual-findings"]["to"] == ["independent-review"]
    assert w["verdict"]["gates"] == ["gate"]
    assert w["revision"]["to"] == ["implement"] and w["revision"]["conditional"]


# A stack whose order breaks what a workflow uses is refused with "Must come after ..."; two
# independent workflows are accepted in either order and run in the engine's order.
def test_order_follows_what_each_workflow_uses():
    # The review uses the candidate: it cannot come before the implementation.
    c = stack.compile_stack(["independent-review", "implement"])
    assert not c.ok and c.issues[0].index == 0
    assert c.issues[0].message.startswith("Must come after Build")
    # The implementation uses the plan and the tests written first.
    c = stack.compile_stack(["implement", "prepare", "independent-review"])
    assert any(x.index == 0 and "Must come after Plan a change" in x.message
               for x in c.issues), c.issues
    c = stack.compile_stack(["prepare", "implement", "test-design", "independent-review"])
    assert any(x.index == 1 and "Must come after Write tests first" in x.message
               for x in c.issues)
    # Independent of each other: either order, run in the order the engine runs them.
    c = stack.compile_stack(["test-design", "prepare", "implement", "independent-review"])
    assert c.ok and c.components == ["prepare", "test-design", "implement", "independent-review"]
    assert any("order their work depends on" in n for n in c.notes)


# A workflow listed twice runs once, two application checks share one start, each review
# perspective keeps its own verdict, and two workflows feeding tests give one checks step.
def test_what_is_equivalent_runs_once_and_review_perspectives_stay_apart(world):
    twice = ["prepare", "implement", "browser-validation", "browser-screenshots",
             "independent-review", "independent-review"]
    c = stack.compile_stack(twice)
    assert c.ok and c.components.count("independent-review") == 1
    assert sum("listed twice" in n for n in c.notes) == 1
    assert any("share one application start" in n for n in c.notes)
    assert any("Separate verdicts are kept for security review, design review, browser "
               "acceptance and the advisory appearance check" in n for n in c.notes)
    d = _definition(world, twice[:-1])
    roles = [s["role"] for s in d["slots"]]
    for r in ("security_reviewer", "architecture_reviewer", "browser_acceptance",
              "visual_inspector"):
        assert roles.count(r) == 1, (r, roles)
    # One test step on each candidate though two workflows feed it.
    t = _definition(world, ["test-design", "implement", "independent-review"])
    assert [s["id"] for s in t["steps"]].count("checks") == 1
    checks = next(s for s in t["stack"]["plan"]["steps"] if s["id"] == "checks")
    assert checks["haskap"] and checks["components"] == []
    # A report's two checks of the application: one start.
    r = stack.compile_stack(["browser-validation", "browser-screenshots"])
    assert r.ok and r.workflow == "investigate"
    rd = _definition(world, r.components)
    assert [s["id"] for s in rd["steps"]].count("app") == 1


# Every workflow role in a change is required (Haskap's dependency check, escalation and
# Documentation are conditional), the gates end the steps, and Review independently cannot be dropped.
def test_every_role_is_required_and_a_change_keeps_its_gates(world):
    d = _definition(world, ["prepare", "implement", "independent-review"])
    parts = {s["id"]: s["part"] for s in d["slots"]}
    # Haskap's own roles for a change run in their case; every workflow's role is required,
    # but for the Documentation role, which runs only when its rule holds.
    assert parts.pop("dependency-check") == "conditional" and parts.pop("escalation") == "conditional"
    assert parts.pop("documentation") == "conditional"
    assert set(parts.values()) == {"required"}, parts
    assert [s["id"] for s in d["steps"]][-3:] == ["deps", "gate", "approve"]
    # The independent review cannot be dropped from a change.
    c = stack.compile_stack(["prepare", "implement"])
    assert not c.ok and "Needs Review independently" in c.issues[0].message


# A delegated workflow needs a helper with a model (said on its lead), turns delegation on when
# it was left off, and is refused when no helper is allowed.
def test_a_delegated_workflow_requires_its_helpers_with_a_model(world, monkeypatch):
    from harness.runtime import agent_profiles as ap

    ids = ["prepare-delegated", "implement-delegated", "independent-review"]
    p = _params(world, ids)
    assert v4.check_parameters(p, world["cfg"], CONFIG) == []
    # A helper with no model: said on its lead, as a profile to choose.
    p["agents"]["builder-a--builder-helper"]["chain"] = []
    probs = v4.check_parameters(p, world["cfg"], CONFIG)
    mine = [x for x in probs if x.path == "parameters.agents.builder-a"]
    assert mine and mine[0].code == "not_configured" and "Builder helper" in mine[0].message
    assert mine[0].anchor == "#agent-profiles/builder-helper"
    # No helper at all (its profile never saved): the same.
    ap.clear("research-helper")
    q = _params(world, ids)
    assert "research--research-helper" not in q["agents"]
    probs = v4.check_parameters(q, world["cfg"], CONFIG)
    assert any(x.path == "parameters.agents.research" and x.code == "not_configured"
               for x in probs), probs
    # Delegation left off (a plan proposed without it, then a delegated
    # workflow chosen): the workflow runs with it on, checked and recorded so.
    built = ["prepare", "implement-delegated", "independent-review"]   # its helper is saved
    r = _params(world, built)
    r["delegation"] = {**r["delegation"], "enabled": False}
    assert v4.check_parameters(r, world["cfg"], CONFIG) == []
    d = wf.validate(v4.canonical(r, world["cfg"], CONFIG), world["cfg"], CONFIG)
    assert d["parameters"]["delegation"]["enabled"] is True
    # No helper allowed at all: refused, never quietly undelegated.
    z = _params(world, built)
    z["delegation"] = {**z["delegation"], "max_children": 0}
    assert any(x.path.startswith("parameters.delegation") for x in
               v4.check_parameters(z, world["cfg"], CONFIG))


# Two builders need a planning step to build two approaches.
def test_two_builders_need_a_plan_to_build_two_approaches(world):
    p = _params(world, ["implement", "independent-review"], builders=2)
    assert p["builders"] == 2
    probs = v4.check_parameters(p, world["cfg"], CONFIG)
    assert any(x.path == "parameters.builders" for x in probs), probs
    q = _params(world, ["prepare", "implement", "independent-review"], builders=2)
    assert v4.check_parameters(q, world["cfg"], CONFIG) == []


# ------------------------------------------------------------------ the definition

# A stack without research has no compare step; a version 2 definition counts as researched.
def test_a_plan_without_research_has_no_research_step(world):
    d = _definition(world, ["implement", "independent-review"])
    ids = [s["id"] for s in d["steps"]]
    assert "compare" not in ids and ids[:2] == ["ticket", "rounds"]
    assert next(s for s in d["steps"] if s["id"] == "rounds")["after"] == ["ticket"]
    assert not blueprint_run.researched(d)
    assert blueprint_run.researched(_definition(world, ["prepare", "implement",
                                                        "independent-review"]))
    # Every definition before blueprints had research.
    assert blueprint_run.researched({"version": 2, "slots": []})


# The definition records the composed plan and its digest; it validates again unchanged, and a
# tampered plan is refused.
def test_the_plan_is_recorded_and_bound_by_its_digest(world):
    d = _definition(world, ["prepare-delegated", "test-design", "implement-delegated",
                            "independent-review"])
    rec = d["stack"]
    assert rec["components"] == ["prepare-delegated", "test-design", "implement-delegated",
                                 "independent-review"]
    plan = rec["plan"]
    assert plan["format"] == 2 and [b["id"] for b in plan["blueprints"]] == rec["components"]
    assert [g["step"] for g in plan["gates"]] == ["ticket", "checks", "deps", "gate", "approve"]
    assert stack.plan_sha256(plan) == rec["plan_sha256"]
    # Saved and read back as a resume reads it: the same definition.
    again = wf.validate(json.loads(json.dumps(d)), world["cfg"], CONFIG)
    assert wf.sha256(again) == wf.sha256(d)
    tampered = json.loads(json.dumps(d))
    tampered["stack"]["plan"]["delegation_required"] = {}
    with pytest.raises(wf.WorkflowError):
        wf.validate(tampered, world["cfg"], CONFIG)


# The delegation a delegated blueprint requires reaches the compiled settings and the leads'
# instructions; a stack without one requires nothing.
def test_the_delegation_a_blueprint_requires_reaches_the_executor_and_the_lead(world):
    d = _definition(world, ["prepare-delegated", "implement-delegated", "independent-review"])
    cfg = v4.compile_config(d, world["cfg"], CONFIG)
    assert set(cfg.delegation_required) == {"rnd_compare", "builder"}
    assert cfg.delegation_required["builder"]["integrated"] is True
    for role in ("rnd_compare", "builder"):
        assert "THIS RUN'S WORKFLOW REQUIRES DELEGATION" in cfg.variant_instructions[role]
    # Without a delegated blueprint: nothing required, the leads' text as it was.
    plain = v4.compile_config(_definition(world, ["prepare", "implement", "independent-review"]),
                              world["cfg"], CONFIG)
    assert plain.delegation_required == {}
    assert not any("REQUIRES DELEGATION" in v for v in plain.variant_instructions.values())


# The final gate check follows what was recorded for the candidate's own builder only.
def test_the_final_gate_check_follows_what_was_recorded():
    blueprint_run.reset("T-9")
    assert blueprint_run.gate_check("T-9", "builder-x") is None
    req = {"name": "Delegated implementation", "min": 1, "integrated": True}
    blueprint_run.record(None, ticket_id="T-9", req=req, role="builder", stage="build",
                         round_no=1, builder_id="builder-x", found=[], corrected=True)
    ok, why = blueprint_run.gate_check("T-9", "builder-x")
    assert ok is False and why.startswith("Delegated implementation: 0 integrated helper")
    # Another builder's requirement is not this candidate's.
    assert blueprint_run.gate_check("T-9", "builder-y") is None
    blueprint_run.reset("T-9")


# ------------------------------------------------------------------ a new setup

# Every built-in blueprint chosen alone becomes a new stack that compiles and resolves to a valid
# definition, keeping the blueprint or saying what replaced it.
@pytest.mark.parametrize("bid", sorted(f.stem for f in blueprints.BUILTIN.glob("*.yaml")))
def test_every_blueprint_chosen_alone_starts_a_stack_that_runs(world, bid):
    ids, notes = stack.new_stack_of([bid])
    c = stack.compile_stack(ids)
    assert c.ok, (bid, ids, c.issues)
    # Kept, or replaced by the workflow that does its work, with the reason said.
    assert bid in ids or notes, (bid, ids)
    d = _definition(world, ids)
    assert d["stack"]["components"] == c.components


# contributions counts a finished helper of this lead, at this stage and round, with a result (a
# builder's helper only once integrated), and a finished helper of the resumed run; nothing else.
def test_a_helper_counts_only_when_its_result_reached_the_lead():
    import threading
    from types import SimpleNamespace as N

    # Returns: A delegation tree node with the given overrides on a finished, integrated builder helper.
    def node(i, **kw):
        base = {"id": i, "parent": "builder-x", "depth": 1, "stage": "build", "round": 1,
                "status": "done", "result": {"report": "r"}, "integrated": True, "origin": {},
                "entries": [], "agent": "a", "profile": "builder-helper", "model": "m",
                "route": "r", "task": "t"}
        return N(**{**base, **kw})

    nodes = [node("d1"), node("d2", integrated=False), node("d3", status="failed"),
             node("d4", parent="builder-y"),
             node("d5", depth=2, parent="builder-x.d1"), node("d6", round=2),
             node("d7", result=None),
             node("d8", status="dormant", origin={"status": "done"}),
             node("d9", stage="review")]
    tree = N(nodes={n.id: n for n in nodes}, _lock=threading.RLock())
    got = blueprint_run.contributions(tree, "builder-x", stage="build", round_no=1,
                                      integrated=True)
    assert [h["node"] for h in got] == ["d1", "d8"]
    got = blueprint_run.contributions(tree, "builder-x", stage="build", round_no=1)
    assert [h["node"] for h in got] == ["d1", "d2", "d8"]
    assert blueprint_run.contributions(None, "builder-x", stage="build") == []


# ------------------------------------------------------------------ recorded plans

# Returns: A copy of d with its recorded plan edited by edit and its plan digest recomputed, as
#   an earlier compiler would have recorded it.
def _resealed(d: dict, edit) -> dict:
    out = json.loads(json.dumps(d))
    edit(out["stack"]["plan"])
    out["stack"]["plan_sha256"] = stack.plan_sha256(out["stack"]["plan"])
    return out


DELEGATED = ["prepare-delegated", "test-design", "implement-delegated", "browser-validation",
             "independent-review"]


# A recorded plan is refused when edited without its digest, made by another compiler revision
# (named as another build's), pinned to an unknown blueprint revision or not matching the stack.
def test_a_recorded_plan_is_held_to_its_digest_its_compiler_and_its_blueprints(world):
    from harness.record import run_build

    d = _definition(world, DELEGATED)
    assert wf.validate(json.loads(json.dumps(d)), world["cfg"], CONFIG) == d

    # Validates x expecting refusal. Returns: The WorkflowError raised.
    def refused(x):
        with pytest.raises(wf.WorkflowError) as err:
            wf.validate(x, world["cfg"], CONFIG)
        return err.value

    # Edited without its digest: refused.
    edited = json.loads(json.dumps(d))
    edited["stack"]["plan"]["delegation_required"] = {}
    refused(edited)
    # A plan another compiler revision made: another build's, said as that.
    for other in (1, blueprints.COMPILER - 1, 99):
        err = refused(_resealed(d, lambda p, n=other: p.update(compiler=n)))
        assert run_build.WORDS in str(err), err
    # A blueprint revision this build does not have.
    refused(_resealed(d, lambda p: p["components"][0].update(sha256="0" * 64)))
    # Components that are not the parameters' stack.
    refused(_resealed(d, lambda p: p["components"].reverse()))


# ------------------------------------------------------------------ a lead under a lead

# Adds a nested Lead Builder under builder-a and, unless helper is False, a builder helper under it.
# Returns: p, modified in place.
def _with_nested(p: dict, helper: bool = True) -> dict:
    chain = json.loads(json.dumps(p["agents"]["builder-a"]["chain"]))
    p["agents"]["builder-a--lead-builder"] = {"profile": "lead-builder", "parent": "builder-a",
                                              "chain": chain, "edited": True}
    if helper:
        p["agents"]["builder-a--lead-builder--builder-helper"] = {
            "profile": "builder-helper", "parent": "builder-a--lead-builder",
            "chain": [sel(OPENAI_API, GPT2)], "edited": True}
    return p


# A lead nested under a delegated lead must delegate too: without its own helper it is refused
# before Start, and the plan graph draws it as required.
def test_a_lead_under_a_delegated_lead_is_required_to_delegate_too(world):
    ids = ["prepare", "implement-delegated", "independent-review"]
    ok = _with_nested(_params(world, ids))
    assert v4.check_parameters(ok, world["cfg"], CONFIG) == []
    # Without a helper of its own it could not delegate: said on it, before Start.
    bad = _with_nested(_params(world, ids), helper=False)
    probs = [x for x in v4.check_parameters(bad, world["cfg"], CONFIG)
             if x.path == "parameters.agents.builder-a--lead-builder"]
    assert probs and probs[0].code == "not_configured" and "must delegate too" in probs[0].message
    # The team review draws it as required, not as available.
    from harness.ui import run_graph

    d = wf.validate(v4.canonical(ok, world["cfg"], CONFIG), world["cfg"], CONFIG)
    g = run_graph.plan_graph(d)
    nested = next(n for n in g["nodes"] if n["id"] == "agent:builder-a--lead-builder")
    assert nested.get("required") and "delegates in turn" in nested["assignment"], nested


# The delegation requirement needs a share from each lead under the lead, the correction names
# the missing one, and the final gate holds a candidate to its own leads only.
def test_the_requirement_counts_a_share_for_each_lead_under_the_lead():
    req = {"name": "Delegated implementation", "min": 1, "integrated": True}
    one = [{"agent": "builder-a--builder-helper"}]
    met, missing = blueprint_run.unmet(req, one, ["builder-a--lead-builder"])
    assert not met and missing == ["builder-a--lead-builder"]
    text = blueprint_run.correction(req, one, missing)
    assert '"builder-a--lead-builder"' in text and "delegate" in text
    both = [*one, {"agent": "builder-a--lead-builder"}]
    assert blueprint_run.unmet(req, both, ["builder-a--lead-builder"]) == (True, [])
    # The final gate holds a candidate to every lead in its own work, and only its.
    blueprint_run.reset("T-8")
    blueprint_run.record(None, ticket_id="T-8", req=req, role="builder", stage="build",
                         round_no=1, builder_id="builder-x", found=both, corrected=False)
    blueprint_run.record(None, ticket_id="T-8", req=req, role="helper", stage="build",
                         round_no=1, builder_id="builder-x.d2", found=[], corrected=True)
    ok, why = blueprint_run.gate_check("T-8", "builder-x")
    assert ok is False and "0 integrated helper changes" in why
    assert blueprint_run.gate_check("T-8", "builder-y") is None
    blueprint_run.reset("T-8")


# A Lead Researcher under the Lead Builder is reached by its finding (never an integrated
# change); a lead under the lead with no finished share is still missing.
def test_a_lead_researcher_under_a_lead_builder_is_reached_by_its_finding():
    req = {"name": "Delegated implementation", "min": 1, "integrated": True}
    lr = "builder-a--lead-researcher"
    found = [{"agent": "builder-a--builder-helper", "integrated": True}]
    reached = [*found, {"agent": lr, "integrated": False}]
    assert blueprint_run.unmet(req, found, [lr], reached=reached) == (True, [])
    assert blueprint_run.unmet(req, found, [lr], reached=found) == (False, [lr])
    # Enough contributions are still counted from the integrated ones only.
    assert blueprint_run.unmet(req, [], [lr], reached=reached) == (False, [])
