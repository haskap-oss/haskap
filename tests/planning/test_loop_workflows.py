# tests/planning/test_loop_workflows.py
# Purpose: Checks that the loop workflows are distinct state machines with real roles, inputs,
#   outputs, decisions and completion, the scientific rules their machines enforce, how they
#   stack and compose, and what blocks them from starting.
# Used by: pytest (scripts/run_tests.py collects it).
# Behavioural, through the production code: the blueprints are loaded from the catalogue, stacks
# compiled, definitions generated and validated as a run saves and resumes them, and compiled
# into the executor's settings. The fixed team and definition helpers come from
# tests/planning/test_blueprints.py.

from __future__ import annotations

import itertools
import json
import re
from pathlib import Path

import pytest

from harness.loop.spec import LoopSpec
from harness.workflow import blueprints, stack, v4
from harness.workflow import definition as wf
from harness.workflow import loop_words as loop_graph
from tests.planning.test_blueprints import (  # noqa: F401 - the fixed team
    CONFIG,
    _definition,
    _params,
    _resealed,
    world,
)

ROOT = Path(__file__).resolve().parents[2]
LOOPS = ["evidence-research", "computational-research", "measured-optimization",
         "long-horizon", "quality-refinement"]
# The blueprint list an earlier build saved.
EARLIER_BLUEPRINTS = ["prepare", "prepare-delegated", "test-design", "implement",
                      "implement-delegated", "browser-validation", "browser-screenshots",
                      "independent-review"]


# Returns: the catalogue blueprint with id bid.
def _bp(bid):
    return blueprints.blueprint(bid)


# ------------------------------------------------------------------ distinct graphs

# Each loop in LOOPS has its own structural hash (states with actions, guarded edges, agents,
# inputs, outputs, success) and differs pairwise in states, edges, roles and inputs or outputs,
# so none is another's graph under a different title.
def test_no_two_loop_workflows_share_a_graph():
    shapes = {bid: loop_graph.structure(_bp(bid)) for bid in LOOPS}
    assert len({s["sha256"] for s in shapes.values()}) == len(LOOPS)
    for a, b in itertools.combinations(LOOPS, 2):
        sa, sb = shapes[a], shapes[b]
        for part in ("states", "edges", "roles"):
            assert sa[part] != sb[part], (a, b, part)
        assert (sa["inputs"], sa["outputs"]) != (sb["inputs"], sb["outputs"]), (a, b)
        # Not the same machine with renamed states either: the multiset of
        # actions and the number of transitions differ, or the ends do.
        acts = lambda s: sorted(x[1] for x in s["states"])
        ends = lambda s: sorted(x[6] for x in s["states"] if x[1] == "end")
        assert (acts(sa), len(sa["edges"]), ends(sa)) != (acts(sb), len(sb["edges"]), ends(sb)), \
            (a, b)


# The structural hash ignores a blueprint's name and purpose but changes when one guard changes.
def test_the_structural_hash_sees_a_renamed_title_as_the_same_graph():
    b = _bp("long-horizon")
    renamed = b.model_copy(update={"name": "Something else", "purpose": "Other words."})
    assert loop_graph.structure(renamed)["sha256"] == loop_graph.structure(b)["sha256"]
    raw = json.loads(json.dumps(b.loop.model_dump(mode="json", by_alias=True)))
    raw["states"]["verify"]["next"][1]["if"] = "repairs_left"
    moved = b.model_copy(update={"loop": LoopSpec.model_validate(raw)})
    assert loop_graph.structure(moved)["sha256"] != loop_graph.structure(b)["sha256"]


# Each loop blueprint has inputs, outputs, completion, roles that all take part, at least two
# guarded decisions, named ends including completed, and an iteration head.
@pytest.mark.parametrize("bid", LOOPS)
def test_each_workflow_has_real_inputs_outputs_roles_decisions_and_completion(bid):
    b = _bp(bid)
    spec = b.loop
    assert b.workflows == ("loop",) and b.inputs and b.outputs and b.completion
    assert all(r.responsibility and r.key for r in b.roles)
    # Every agent a state names is a role of it; every role takes part. The
    # Documentation role takes part in every build state, after the
    # builder (harness.specialists.documentation), not in a state of its own.
    used = {st.agent for st in spec.states.values() if st.agent}
    inside = {k for k, a in b.agent_keys().items() if a["profile"] == "documentation"}
    assert not inside or any(st.action == "build" for st in spec.states.values())
    assert used | inside == set(b.agent_keys()), (bid, used, set(b.agent_keys()))
    # Loop decisions: states that choose between transitions on guards.
    decisions = [s for s, st in spec.states.items() if len(st.next) > 1]
    assert len(decisions) >= 2, bid
    # Every way it ends is named, and completed is one of them.
    ends = {st.outcome for st in spec.states.values() if st.action == "end"}
    assert "completed" in ends and set(b.outcomes) == ends
    assert spec.success
    # At least one loop: a cycle, guarded by a bound (LoopSpec refuses one
    # without), and an iteration head that counts against the bound.
    assert any(st.iteration for st in spec.states.values()), bid
    assert loop_graph._order(spec)[0][0] == spec.start


# Each loop blueprint lists the published sources that informed it (ids like S1.a), and its
# YAML file opens with a comment saying "Informed by".
@pytest.mark.parametrize("bid", LOOPS)
def test_each_workflow_records_the_published_ideas_that_informed_it(bid):
    b = _bp(bid)
    assert b.informed_by, bid
    for line in b.informed_by:
        sid = line.split(" ", 1)[0]
        assert re.fullmatch(r"S\d\.[a-j]", sid), line
    text = (blueprints.BUILTIN / f"{bid}.yaml").read_text()
    assert text.startswith("# ") and "Informed by" in text.split("\nid:")[0], bid


# ------------------------------------------------------------------ what the machines enforce

# Returns: True when every path from the start to to_state passes through `through` (a dominator
#   check: without `through`, to_state is unreachable).
def _paths_pass(spec, to_state: str, through: str) -> bool:
    seen, todo = set(), [spec.start]
    while todo:
        s = todo.pop()
        if s in seen or s == through:
            continue
        seen.add(s)
        todo += [t.target for t in spec.states[s].next]
    return to_state not in seen


# Computational research freezes its preregistration and gets an independent critique before any
# measurement, replicates before interpreting, runs its report checks before reporting, reports
# a negative result instead of completing, stops beyond the local compute envelope, and claims no
# novelty.
def test_computational_research_preregisters_before_measuring_and_reports_honestly():
    spec = _bp("computational-research").loop
    measures = [s for s, st in spec.states.items() if st.action == "measure"]
    freeze = next(s for s, st in spec.states.items() if st.check == "preregistration_freeze")
    critique = next(s for s, st in spec.states.items() if st.action == "evaluate"
                    and st.schema_ == "CritiqueOut")
    for m in measures:
        assert _paths_pass(spec, m, freeze), m           # hypotheses fixed first
        assert _paths_pass(spec, m, critique), m         # an independent critique first
    report = next(s for s, st in spec.states.items() if st.action == "report")
    for need in ("exploratory_labels", "interpretation_vs_rule", "report_claims"):
        node = next(s for s, st in spec.states.items() if st.check == need)
        assert _paths_pass(spec, report, node), need
    rep = next(s for s, st in spec.states.items() if st.purpose == "replication")
    interp = next(s for s, st in spec.states.items() if st.schema_ == "InterpretationOut")
    assert _paths_pass(spec, interp, rep), "replicated before it is interpreted"
    outcomes = {st.outcome for st in spec.states.values()}
    assert {"negative_result", "external_blocker"} <= outcomes
    # A negative result is reported, never completed.
    write = spec.states[report]
    assert [(t.guard, spec.states[t.target].outcome) for t in write.next] == [
        ("answered & supported & replicated", "completed"), ("else", "negative_result")]
    assert spec.success == ("verified & answered & supported & replicated",)
    # No state measures a baseline: a comparison is one design the study may
    # choose, never a step every study runs.
    assert not [s for s, st in spec.states.items() if st.purpose == "baseline"]
    # Compute beyond the local envelope ends before any measurement.
    after_freeze = {t.target: t.guard for t in spec.states[freeze].next}
    blocked = next(s for s, g in after_freeze.items() if g == "envelope_exceeded")
    assert spec.states[blocked].outcome == "external_blocker"
    words = " ".join([_bp("computational-research").purpose,
                      *_bp("computational-research").completion]).lower()
    assert "novel" not in words.replace("no novelty", "").replace("novelty claim", "")


# Evidence research checks citations before judging support, and the report's claims before
# writing the report.
def test_evidence_research_checks_citations_and_claims_before_trusting_them():
    er = _bp("evidence-research").loop
    cite = next(s for s, st in er.states.items() if st.check == "citations")
    support = next(s for s, st in er.states.items() if st.action == "evaluate")
    assert _paths_pass(er, support, cite)
    write = next(s for s, st in er.states.items() if st.action == "report")
    claims = next(s for s, st in er.states.items() if st.check == "report_claims")
    assert _paths_pass(er, write, claims)


# Improve a measured result completes only through verification and judging, Refine against a rubric only
# through a fresh-session confirmation, and each Long-horizon increment runs in a fresh session
# after the milestone coverage check.
def test_optimization_and_refinement_verify_the_best_before_offering_it():
    mo = _bp("measured-optimization").loop
    verify = next(s for s, st in mo.states.items() if st.purpose == "verification")
    judge = next(s for s, st in mo.states.items() if st.action == "judge")
    done = next(s for s, st in mo.states.items() if st.outcome == "completed")
    assert _paths_pass(mo, done, verify) and _paths_pass(mo, done, judge)
    assert {"target_unmet", "resources_exhausted"} <= {st.outcome for st in mo.states.values()}
    qr = _bp("quality-refinement").loop
    confirm = next(s for s, st in qr.states.items() if st.action == "evaluate"
                   and st.session == "fresh" and s != "score")
    done = next(s for s, st in qr.states.items() if st.outcome == "completed")
    assert _paths_pass(qr, done, confirm)
    lh = _bp("long-horizon").loop
    increment = next(s for s, st in lh.states.items() if st.iteration)
    assert lh.states[increment].session == "fresh"
    coverage = next(s for s, st in lh.states.items() if st.check == "milestone_coverage")
    assert _paths_pass(lh, increment, coverage)


# ------------------------------------------------------------------ stacking

TABLE = [
    # Reproduce a paper or result is retired (a new definition naming
    # it is refused); Fix a bug stacks with tests first and browser checks.
    (["test-design", "diagnose-repair", "browser-validation", "independent-review"],
     {"diagnose-repair": {"acceptance-tests": "test-design"},
      "browser-validation": {"candidate": "diagnose-repair"},
      "independent-review": {"candidate": "diagnose-repair"}}),
    (["test-design", "long-horizon", "browser-validation", "independent-review"],
     {"long-horizon": {"acceptance-tests": "test-design"},
      "browser-validation": {"candidate": "long-horizon"},
      "independent-review": {"candidate": "long-horizon"}}),
    (["measured-optimization", "independent-review"],
     {"measured-optimization": {"evaluator": "ticket"},
      "independent-review": {"candidate": "measured-optimization"}}),
    (["quality-refinement", "independent-review"],
     {"independent-review": {"candidate": "quality-refinement"}}),
]
# Loops compose through hand-off contracts (harness.loop.handoff): each later loop's hand-off is
# recorded, and the engine starts it from the actual artifact (tests/loops/test_loop_handoff.py).
COMPOSED = [
    (["prepare", "long-horizon", "quality-refinement", "browser-validation", "independent-review"],
     {"long-horizon": ("prepare", ["plan"]), "quality-refinement": ("long-horizon", ["candidate"])}),
    (["evidence-research", "computational-research"],
     {"computational-research": ("evidence-research", ["report"])}),
    (["evidence-research", "long-horizon", "independent-review"],
     {"long-horizon": ("evidence-research", ["report"])}),
    (["long-horizon", "quality-refinement", "independent-review"],
     {"quality-refinement": ("long-horizon", ["candidate"])}),
    # Refine against a rubric after Improve a measured result keeps its fixed evaluator; Delegated research
    # and preparation's plan is handed to Build in milestones (tests/loops/test_loop_compose.py).
    (["measured-optimization", "quality-refinement", "independent-review"],
     {"quality-refinement": ("measured-optimization", ["candidate"])}),
    (["prepare-delegated", "long-horizon", "independent-review"],
     {"long-horizon": ("prepare-delegated", ["plan"])}),
]
# Pairs no contract carries anything between: refused for a new setup with the
# reason, beside the later workflow.
INCOMPATIBLE = [
    (["evidence-research", "quality-refinement", "independent-review"], "quality-refinement",
     ("Refine against a rubric cannot follow Research from sources in one run: it takes a candidate "
      "only from Build in milestones or Improve a measured result")),
    (["evidence-research", "measured-optimization", "independent-review"], "measured-optimization",
     ("Improve a measured result cannot follow Research from sources in one run: it takes nothing "
      "from an earlier workflow")),
    (["computational-research", "long-horizon", "independent-review"], "long-horizon",
     "Build in milestones cannot follow Research by computation in one run"),
    (["prepare", "quality-refinement", "independent-review"], "prepare",
     "Its plan has no use here: Refine against a rubric does not take a plan (it produces one version"),
    (["prepare-delegated", "measured-optimization", "independent-review"], "prepare-delegated",
     "Its plan has no use here: Improve a measured result does not take a plan (its builders propose"),
    (["prepare", "diagnose-repair", "independent-review"], "prepare",
     ("Its plan has no use here: Fix a bug does not take a plan (it starts by "
      "reproducing the failure")),
]


# A compatible composition compiles with each later loop's hand-off recorded, one final loop,
# each loop on its own ticket inputs, the request bound summed and capped at 3000, and the
# engine reading the same phases.
@pytest.mark.parametrize("ids,handed", COMPOSED, ids=[",".join(t[0]) for t in COMPOSED])
def test_a_compatible_composition_compiles_with_each_handoff_recorded(world, ids, handed):  # noqa: F811
    d = _definition(world, ids)
    plan = d["stack"]["plan"]
    assert plan["compiler"] == blueprints.COMPILER >= 12
    loops = [p for p in plan["phases"] if p.get("loop")]
    for p in loops:
        want = handed.get(p["blueprint"])
        got = p["handoff"]
        if want is None:
            assert got == {}, p["blueprint"]
            continue
        assert got["from"] == want[0] and [a["artifact"] for a in got["artifacts"]] == want[1]
        assert got["continue_on"] == ["completed"]
    # One final verdict: the last loop's; each loop uses only its own task inputs.
    assert [p["final"] for p in loops] == [False] * (len(loops) - 1) + [True]
    for p in loops:
        assert p["ticket_inputs"] == list(blueprints.TICKET_USES.get(p["blueprint"], ()))
    assert plan["run_bounds"]["requests"] == min(3000, sum(p["bounds"]["requests"] for p in loops))
    research = [p for p in plan["phases"] if p.get("hands")]
    first = ids[0] if ids[0] in ("prepare", "prepare-delegated") else None
    assert [p["blueprint"] for p in research] == ([first] if first else [])
    # What a later loop keeps of the earlier one's checks (revision 12).
    for p in loops:
        assert p["handoff"].get("keeps", []) == (
            ["evaluator"] if p["handoff"].get("from") == "measured-optimization" else [])
    # The engine reads the same phases (harness.loop.engine.phases_of).
    from harness.loop import engine as le

    phs = le.phases_of(None, d)
    assert [(x.blueprint, x.composed, x.final) for x in phs] == [
        (p["blueprint"], True, p["final"]) for p in loops]
    assert (le.research_of(None, d) or {}).get("blueprint") == first


# An incompatible combination is refused by compile_stack, the setup view and definition
# building, with the reason beside the later workflow; the Task Planner's repair drops one side
# and says so.
@pytest.mark.parametrize("ids,later,words", INCOMPATIBLE, ids=[",".join(t[0]) for t in INCOMPATIBLE])
def test_an_incompatible_combination_is_refused_before_start_with_the_reason(world, ids, later,  # noqa: F811
                                                                           words):
    c = stack.compile_stack(ids)
    said = [(x.component, x.message) for x in c.issues]
    assert not c.ok and said[0][0] == later and said[0][1].startswith(words), said
    # The setup page shows it beside that workflow, and Start is refused.
    v = blueprints.view(ids)
    assert not v["ok"] and [r["id"] for r in v["components"] if r["problem"]] == [later], v
    with pytest.raises(stack.StackError, match=words.split(":")[0]):
        _definition(world, ids)
    # A Task Planner proposal keeps what composes, leaves the rest out and says why.
    fixed, notes = blueprints.repair(list(ids))
    assert stack.compile_stack(fixed).ok, fixed
    assert later not in fixed or ids[0] not in fixed, fixed
    assert any("was left out" in n for n in notes), notes


# Plan a change (or its delegated form) runs before a loop only when a contract hands
# its plan to it; before Computational research its plan would never be used, so compile_stack
# refuses it with that loop's own reason.
@pytest.mark.parametrize("ids", [["prepare", "computational-research"],
                                 ["prepare-delegated", "computational-research"]])
def test_a_phase_a_loop_never_runs_is_refused_at_compile_time(ids):
    c = stack.compile_stack(ids)
    said = [x.message for x in c.issues if x.component == ids[0]]
    assert not c.ok and any("Its plan has no use here" in m and "verified claims" in m
                            for m in said), c.issues


# Each stacking contract compiles in order with its inputs wired, each loop phase carrying its
# machine, digest, bounds and roles; the steps follow whether a candidate is produced, and the
# executor gets the Evaluator's model.
@pytest.mark.parametrize("ids,consumes", TABLE, ids=[",".join(t[0]) for t in TABLE])
def test_each_stacking_contract_compiles_with_its_wiring_recorded(world, ids, consumes):  # noqa: F811
    d = _definition(world, ids)
    plan = d["stack"]["plan"]
    assert plan["compiler"] == blueprints.COMPILER >= 12 and plan["workflow"] == "loop"
    phases = {p["blueprint"]: p for p in plan["phases"]}
    assert [p["blueprint"] for p in plan["phases"]] == ids
    for bid, want in consumes.items():
        for art, src in want.items():
            assert phases[bid]["consumes"].get(art) == src, (bid, art, phases[bid]["consumes"])
    for bid, p in phases.items():
        b = _bp(bid)
        if b.loop is None:
            assert p["kind"] in ("phase", "service")
            continue
        # The approved plan carries the machine the engine runs, and its bounds.
        assert p["loop_sha256"] == b.loop.sha256()
        assert LoopSpec.model_validate(p["loop"]).sha256() == b.loop.sha256()
        assert p["bounds"] == b.loop.bounds.model_dump()
        keys = {r["key"] for r in p["roles"]}
        assert keys == set(b.agent_keys())
        for r in p["roles"]:
            assert r.get("slots") or r.get("under"), r
    steps = [s["id"] for s in d["steps"]]
    makes = "candidate" in {a for p in plan["phases"] for a in p["produces"]}
    assert steps == (["ticket", "loop", "gate", "approve"] if makes
                     else ["ticket", "loop", "report", "read"])
    # The executor gets the Evaluator's model when a loop names an evaluator.
    cfg = v4.compile_config(d, world["cfg"], CONFIG)
    from harness.models import Role

    if any(r["role"] == "evaluator" for p in plan["phases"] for r in p.get("roles") or []):
        assert cfg.roles[Role.EVALUATOR].model == "glm-coding/glm-5.3"


# loop_bounds may lower a loop's bounds (which changes the plan digest), but a bound above the
# blueprint's, or one for a loop not in the stack, is refused.
def test_a_definition_may_lower_a_loops_bounds_but_never_raise_them(world):  # noqa: F811
    ids = ["evidence-research"]
    p = _params(world, ids)
    p["loop_bounds"] = {"evidence-research": {"iterations": 2, "requests": 100}}
    d = wf.validate(v4.canonical(p, world["cfg"], CONFIG), world["cfg"], CONFIG)
    [ph] = d["stack"]["plan"]["phases"]
    assert ph["bounds"]["iterations"] == 2 and ph["bounds"]["requests"] == 100
    # The bounds are part of the approved plan: changing them changes its digest.
    assert d["stack"]["plan_sha256"] != _definition(world, ids)["stack"]["plan_sha256"]
    p["loop_bounds"] = {"evidence-research": {"iterations": 9}}
    found = v4.check_parameters(p, world["cfg"], CONFIG)
    assert any(x.path == "parameters.loop_bounds.evidence-research.iterations"
               and "from 1 to 3" in x.message for x in found), [(x.path, x.message) for x in found]
    p["loop_bounds"] = {"long-horizon": {"iterations": 1}}
    assert any(x.path == "parameters.loop_bounds.long-horizon"
               for x in v4.check_parameters(p, world["cfg"], CONFIG))


# Invalid stacks (two candidate producers, two implementations, a loop without Independent
# review, two research steps, a research loop with browser checks) are refused in plain words.
@pytest.mark.parametrize("ids,words", [
    (["long-horizon", "measured-optimization", "independent-review"],
     "a stack has one builder of the candidate"),
    (["implement", "quality-refinement", "independent-review"],
     "a stack has one implementation"),
    # One candidate-producing loop without a review: the guard is uniform across the loops (same
    # branch, same message); each loop's candidate production is guarded by the composition tests.
    (["long-horizon"], "Needs Review independently"),
    (["evidence-research", "prepare"], "a stack has one research step"),
    (["computational-research", "browser-validation"], "Runs with a change"),
])
def test_invalid_stacks_are_refused_with_plain_reasons(ids, words):
    c = stack.compile_stack(ids)
    assert not c.ok and any(words in x.message for x in c.issues), [x.message for x in c.issues]


# Improve a measured result needs an `## Evaluator` ticket section and Refine against a rubric a
# `## Rubric`; without it ticket_problems and Start's ticket check refuse the stack.
def test_measured_optimization_without_an_evaluator_or_quality_refinement_without_a_rubric_cannot_start(
        tmp_path):
    from harness.decide import ticket_doc

    ids = ["measured-optimization", "independent-review"]
    plain, _ = ticket_doc.parse((ROOT / "tests/fixtures/loops/notes-cli/ticket.md").read_text())
    said = blueprints.ticket_problems(ids, plain)
    assert said and "## Evaluator" in said[0]
    good, _ = ticket_doc.parse((ROOT / "tests/fixtures/loops/unique-speed/ticket.md").read_text())
    assert blueprints.ticket_problems(ids, good) == []
    said = blueprints.ticket_problems(["quality-refinement", "independent-review"], plain)
    assert said and "## Rubric" in said[0]
    rubric, _ = ticket_doc.parse((ROOT / "tests/fixtures/loops/readme-rubric/ticket.md").read_text())
    assert blueprints.ticket_problems(["quality-refinement", "independent-review"], rubric) == []
    # At Start: the definition's availability problems say it.
    t = tmp_path / "t.md"
    t.write_text((ROOT / "tests/fixtures/loops/notes-cli/ticket.md").read_text())
    from harness.workflow.v4 import _ticket_problems

    assert _ticket_problems({"stack": ids}, str(t))


# ------------------------------------------------------------------ compatibility


# A new stack of research alone becomes Research from sources with REPORT_NOTE; Delegated
# research alone, and research before a build, are kept as they are.
def test_a_new_report_only_research_setup_becomes_evidence_research_with_a_note():
    out, notes = stack.new_stack_of(["prepare"])
    assert out == ["evidence-research"] and notes == [blueprints.REPORT_NOTE]
    # Delegated research on its own runs as itself: a
    # report whose lead must delegate, never converted to another workflow.
    out, notes = stack.new_stack_of(["prepare-delegated"])
    assert out == ["prepare-delegated"] and notes == []
    # Research before a build is preparation, kept.
    out, _ = stack.new_stack_of(["prepare", "implement", "independent-review"])
    assert out == ["prepare", "implement", "independent-review"]


# The Task Planner's workflow menu offers every loop, never reproduce-result, and sends a research
# question to evidence-research; is_change is false for that stack and true for a long-horizon one.
def test_the_planner_menu_offers_the_loop_workflows_and_a_research_question_is_not_a_change():
    from harness.agents import spec as spec_mod

    menu = spec_mod.workflows_section() if hasattr(spec_mod, "workflows_section") else ""
    if not menu:
        import inspect

        fn = next(f for n, f in inspect.getmembers(spec_mod, inspect.isfunction)
                  if "WORKFLOWS (choose" in inspect.getsource(f))
        menu = fn()
    for bid in LOOPS:
        assert f"- {bid} [loop, " in menu, bid
    assert "reproduce-result" not in menu, "deleted, never offered"
    assert "A question to answer from sources: evidence-research." in menu

    # Minimal setup stand-in: is_change reads only its `stack`.
    class Setup:
        stack = ["evidence-research"]  # noqa: RUF012
    assert spec_mod.is_change(Setup()) is False
    Setup.stack = ["long-horizon", "independent-review"]
    assert spec_mod.is_change(Setup()) is True


# The loop workflow example in docs/extending.md validates as a Blueprint as written.
def test_the_documented_loop_example_is_a_valid_loop_blueprint():
    import yaml

    text = (ROOT / "docs" / "extending.md").read_text()
    block = text.split("### A loop workflow", 1)[1].split("```yaml", 1)[1].split("```", 1)[0]
    b = blueprints.Blueprint.model_validate(yaml.safe_load(block))
    assert b.loop is not None and b.loop.start == "fix"


# Research from sources admits research helpers under its lead, so the team needs one with a
# model and the run has delegation on whatever the proposal said.
def test_a_loop_that_fans_out_needs_its_helpers_with_a_model_and_runs_with_delegation_on(
        world, monkeypatch):  # noqa: F811
    from harness.runtime import agent_profiles as ap

    p = _params(world, ["evidence-research"], delegation={"enabled": False})
    assert p["delegation"]["enabled"] is False
    d = v4.canonical(p, world["cfg"], CONFIG)
    assert d["parameters"]["delegation"]["enabled"] is True
    assert any(a.get("profile") == "research-helper" for a in p["agents"].values())
    assert not [x for x in v4.check_parameters(p, world["cfg"], CONFIG)
                if "Research helper" in x.message]
    ap.clear("research-helper")
    p = _params(world, ["evidence-research"])
    found = v4.check_parameters(p, world["cfg"], CONFIG)
    assert any(x.code == "not_configured" and "Research helper" in x.message for x in found), \
        [(x.path, x.message) for x in found]


# For Refine against a rubric whose rubric judges a UI from screenshots (`artifact: ui`), Start holds
# the Evaluator's chain to the image-reading check: GLM alone is refused with the reason, a chain
# with an image-reading backup starts, and the same rubric on a document asks nothing more.
def test_an_evaluator_judging_an_interface_needs_a_model_that_reads_images(world, tmp_path):  # noqa: F811
    import shutil

    import yaml

    from harness.decide import spec_session
    from harness.runtime import agent_profiles as ap
    from tests.support import team_world as tw

    src = ROOT / "tests/fixtures/loops/readme-rubric"
    repo = tmp_path / "repo"
    shutil.copytree(src / "repo", repo)
    rubric = yaml.safe_load((repo / "rubric/rubric.yaml").read_text())
    rubric["artifact"] = "ui"
    (repo / "rubric/rubric.yaml").write_text(yaml.safe_dump(rubric))
    tickets = tmp_path / "tickets"
    tickets.mkdir()
    ticket = tickets / "0001-T-README.md"
    ticket.write_text((src / "ticket.md").read_text())
    s = spec_session.Session(session_id=spec_session.new_session_id(), objective="readme",
                             status="ready")
    s.ticket_path, s.repo_path = str(ticket), str(repo)
    spec_session.save(s, tickets)

    ids = ["quality-refinement", "independent-review"]

    # Returns: Start's availability problems on the Evaluator's chain for this stack and ticket.
    def problems():
        d = _definition(world, ids)
        return [p for p in v4.availability_problems(d, world["rts"], tickets_root=tickets,
                                                    ticket_path=str(ticket))
                if p.path == "parameters.agents.evaluator.chain"]

    said = problems()           # the world's Evaluator: the GLM Coding Plan only
    assert said and "screenshots" in said[0].message and "GLM" in said[0].message, \
        [p.message for p in said]
    ap.save("evaluator", tw.sel(tw.GLM_CODING, tw.GLM_PLAN), [tw.sel(tw.ANTHROPIC_API, tw.CLAUDE)])
    assert problems() == []
    ap.save("evaluator", tw.sel(tw.GLM_CODING, tw.GLM_PLAN), [])
    rubric["artifact"] = "document"
    (repo / "rubric/rubric.yaml").write_text(yaml.safe_dump(rubric))
    assert problems() == []
    assert blueprints.evaluator_needs({"artifact": "ui"}) == ("tool_calls", "vision")
