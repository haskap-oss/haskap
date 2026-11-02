# tests/planning/test_workflow_options.py
# Purpose: Checks the workflow lineup: the workflows a person or the Task Planner chooses, each
#   workflow's options and the parts they add, and the plain refusal of a removed workflow.
# Used by: pytest (scripts/run_tests.py collects it).
#
# The Workflows page, the Task Planner and Designer offer the kept workflows only
# (harness.workflow.blueprints.selectable). An option is a parameter the stack already has
# (blueprints.OPTIONS): Use helpers is the lead in parameters.variants, which makes the stack
# hold the delegated part; Write the tests first and the appearance check add their part to
# parameters.stack. A plan made by turning an option on is the plan the old workflow of that
# part made, so each option keeps its old behaviour (the stand-in runs of those parts:
# tests/journeys/test_journey_nested_leads.py, tests/execution/test_test_first_journey.py,
# tests/planning/test_specialists.py). Review independently runs inside every workflow that makes
# a change. A removed workflow named by a saved plan, a proposal or a custom workflow is refused
# with one sentence. A workflow's own graph draws each option's cards dashed with its rule.

from __future__ import annotations

import copy

import pytest

from harness.workflow import blueprints as bp
from harness.workflow import definition as wf
from tests.planning.test_blueprints import (  # noqa: F401 - the fixed team
    CONFIG,
    _definition,
    world,
)

KEPT = {"evidence-research", "computational-research", "prepare", "implement", "diagnose-repair",
        "long-horizon", "measured-optimization", "quality-refinement", "browser-validation",
        "independent-review", "illustrate", "author-paper"}


# The workflows offered are exactly the kept ones, with Haskap's workflow made agent by agent
# (Design a CAD part); every other blueprint is a part of one of them, and none of the removed ones
# exists.
def test_the_lineup_is_the_kept_workflows_and_their_parts():
    from harness.workflow import builtin_workflows

    assert set(bp.selectable()) == KEPT
    assert set(bp.blueprints()) == KEPT | set(bp.PARTS)
    assert not set(bp.REMOVED) & set(bp.blueprints())
    made = set(builtin_workflows.listing())
    assert made == {"cad-design", "security-testing"}
    cats = bp.library_categories()
    assert {t["id"] for c in cats for t in c["workflows"]} == KEPT
    assert {t["id"] for c in cats for t in c["steps_workflows"]} == made
    # Every part belongs to a kept workflow, or is Haskap's own (the independent reviews),
    # which every workflow that makes a change requires.
    assert {w for w in bp.PARTS.values() if w} <= KEPT
    makers = [b for b in bp.blueprints().values() if b.id not in bp.PARTS
              and any(p.artifact == "candidate" for p in b.outputs)]
    assert makers and all(["independent-review"] in [list(g) for g in b.requires]
                          for b in makers), [b.id for b in makers]


# Test security is not offered (it cannot yet reach the application it would attack), and
# no built-in agent is the Attacker: none is listed, ranked, offered to a step or the Task
# Planner, and a saved workflow naming it is refused with one sentence.
def test_security_testing_and_the_attacker_are_offered():
    from harness.catalog import custom, enforcement
    from harness.catalog import protocols as pr
    from harness.runtime import agent_profiles as ap
    from harness.runtime import context_strategy, profile_defaults, role_setup
    from harness.workflow import builtin_workflows

    # The security-testing workflow is a built-in composed workflow (Evaluate & Verify).
    assert "security-testing" in builtin_workflows.listing()
    verify = next(c for c in bp.library_categories() if c["id"] == "verify")
    assert any(w["id"] == "security-testing"
               for w in verify["workflows"] + verify["steps_workflows"])
    # The Attacker agent is registered everywhere a built-in capability agent is.
    assert "attacker" in set(custom.BUILTIN_IDS) & set(custom.builtin_agents()) & set(ap.ORDER) \
        & set(role_setup.TIERS) & set(context_strategy.KIND) & set(profile_defaults.ROLE_ORDER)
    assert custom.capabilities_of("attacker") == frozenset(
        {"read_files", "code_search", "run_commands", "attack_app"})
    # The app-scoped capability is offered, and no agent edits files with it.
    assert "attack_app" in enforcement.CAPABILITIES_SELECTABLE
    assert "edit_files" not in custom.capabilities_of("attacker")
    assert [p.id for p in pr.PROTOCOLS.values() if "attack_app" in p.offers]
    # It is no longer a removed agent.
    assert "attacker" not in custom.REMOVED


# Turning each option on gives the plan the old workflow of its part made (the same plan digest
# as the stack naming that part), with its roles; turning it off again gives the plain plan.
@pytest.mark.parametrize("wf_id,opt,old", [
    ("prepare", "helpers", ["prepare-delegated", "implement", "independent-review"]),
    ("implement", "team", ["prepare", "implement-collaborate", "independent-review"]),
    ("implement", "competing", ["prepare", "implement-compete", "independent-review"]),
    ("implement", "tests_first", ["prepare", "test-design", "implement", "independent-review"]),
    ("browser-validation", "screenshots", ["prepare", "implement", "browser-validation",
                                           "browser-screenshots", "independent-review"]),
])
def test_each_option_runs_its_old_workflow(world, wf_id, opt, old):  # noqa: F811
    base = ["prepare", "implement", "browser-validation", "independent-review"] \
        if wf_id == "browser-validation" else list(bp.DEFAULT)
    choice = opt in ("team", "competing")
    option = "builders" if choice else opt
    on = bp.with_option(base, wf_id, option, opt if choice else True)
    assert on == old and bp.compose(on).ok
    assert _definition(world, on)["stack"]["plan_sha256"] == \
        _definition(world, old)["stack"]["plan_sha256"]
    assert bp.with_option(on, wf_id, option, "alone" if choice else False) == base
    roles = {s["role"] for s in _definition(world, on)["slots"]}
    plain = {s["role"] for s in _definition(world, base)["slots"]}
    added = {"helpers": set(), "team": set(), "competing": set(),
             "tests_first": {"test_engineer"}, "screenshots": {"visual_inspector"}}[opt]
    assert roles - plain == added
    team = bp.compose(on).team
    if opt == "helpers":
        # The lead with its required helpers, as the delegated workflow had.
        lead = bp.OPTIONS[wf_id][0]["lead"]
        assert team.variants.get(lead[0]) == lead[1]
        assert bp.blueprints()[bp.OPTIONS[wf_id][0]["part"]].delegation.required
    if opt == "team":
        assert bp.blueprints()["implement-collaborate"].delegation.required
    if opt == "competing":
        assert team.builders["default"] == 2
    assert [o["on"] for o in bp.options_of(wf_id, on) if o["id"] == option] == [True]


# Every current and earlier implementation id resolves to one Build choice; legacy forms are marked.
def test_build_choices_include_legacy_ids_without_rewriting_them():
    cases = [(["implement"], 1, "alone", False),
             (["implement-collaborate"], 1, "team", False),
             (["implement-compete"], 2, "competing", False),
             (["implement-delegated"], 1, "team", True),
             (["implement"], 2, "competing", True)]
    for ids, builders, value, earlier in cases:
        option = bp.options_of("implement", ids, builders=builders)[0]
        assert (option["value"], option["earlier"]) == (value, earlier), (ids, builders, option)
        assert option["choices"][0]["builders"] == 1
        assert option["choices"][-1]["builders"] == 2
    assert bp.with_option(["implement-delegated"], "implement", "builders", "alone") == ["implement"]
    assert bp.with_option(["implement"], "implement", "builders", "team") == ["implement-collaborate"]
    assert bp.with_option(["implement"], "implement", "builders", "competing") == ["implement-compete"]


# A proposal naming an option's part without its workflow has the part left out, said why; a
# lead option's part stands for its workflow and is kept.
def test_an_option_without_its_workflow_is_left_out():
    ids, notes = bp.repair(["test-design", "diagnose-repair"])
    assert ids == ["diagnose-repair", "independent-review"]
    assert any("Write tests first was left out: it is an option of Build"
               in n for n in notes), notes
    ids, _ = bp.repair(["browser-screenshots"])
    assert "browser-validation" in ids and "browser-screenshots" in ids
    for part in ("illustrate", "author-paper"):
        assert bp.repair([part])[0] == ["computational-research", part]
    assert bp.repair(["implement-delegated"])[0] == ["implement-delegated", "independent-review"]


# The appearance check stays advisory inside Test in a browser: its findings never change a
# candidate's standing, while browser acceptance blocks.
def test_the_appearance_option_is_advisory():
    from harness import catalog

    cat = catalog.load()
    assert cat.profile("visual-inspector").authority.kind == "advisory"
    assert cat.profile("browser-acceptance").authority.kind == "blocking"
    assert "advisory" in bp.blueprint("browser-screenshots").purpose.lower()
    assert "block" in next(o["rule"] for o in bp.OPTIONS["browser-validation"]).lower()


# A removed workflow is refused with one plain sentence wherever it is named: a stack, a saved
# definition (not resumed or started), a proposal (left out, said why) and a custom workflow.
@pytest.mark.parametrize("gone", sorted(bp.REMOVED))
def test_a_removed_workflow_is_refused_plainly(world, gone):  # noqa: F811
    from harness.workflow import custom_workflows as cw

    words = bp.REMOVED[gone]
    c = bp.compose(["prepare", gone])
    assert not c.ok and [x.message for x in c.issues] == [words]
    saved = copy.deepcopy(_definition(world, ["browser-validation"]))
    saved["parameters"]["stack"] = [gone]
    with pytest.raises(wf.WorkflowError) as err:
        wf.validate(saved, world["cfg"], CONFIG)
    assert words in str(err.value) or any(words in x.message for x in err.value.problems), err.value
    ids, notes = bp.repair(["implement", gone])
    assert gone not in ids and any(words.rstrip(".").lower() in n.lower() for n in notes), notes
    found = cw.validate({"name": "Old", "stages": [{"workflow": gone}]}, config=world["cfg"],
                        config_path=CONFIG)
    assert not found["ok"] and words in [p["message"] for p in found["problems"]], found


# A workflow's own graph draws every option's cards dashed with the option's rule (the
# Build style), and its other cards solid.
@pytest.mark.parametrize("wf_id,dashed", [
    ("prepare", {"agent:research--research-helper"}),
    ("implement", {"agent:test-engineer", "agent:builder-a--builder-helper"}),
    ("browser-validation", {"agent:visual-inspector", "io:out:visual-findings"}),
])
def test_a_workflow_graph_draws_its_options_dashed_with_their_rule(wf_id, dashed):
    from harness.config import load_config
    from harness.ui import plan_preview

    code, g = plan_preview.plan_graph({"component": wf_id}, load_config(CONFIG), CONFIG)
    assert code == 200, g
    nodes = {n["id"]: n for n in g["nodes"]}
    assert dashed <= set(nodes), set(nodes)
    for nid in dashed:
        assert nodes[nid]["conditional"], nid
    rules = {o["rule"] for o in bp.OPTIONS[wf_id]}
    for nid in dashed - {"io:out:visual-findings"}:
        assert nodes[nid]["condition"]["rule"] in rules, nodes[nid]
        assert nodes[nid]["condition"]["short"].startswith("With "), nodes[nid]
    solid = {n["id"] for n in g["nodes"] if n["kind"] == "agent"
             and n.get("owner") in (wf_id, *(p for o in bp.OPTIONS[wf_id] for p in bp.option_parts(o)
                                             if o.get("lead") or o.get("choices")))
             and n["id"] not in dashed and n.get("role") != "documentation"}
    assert solid and not [x for x in solid if nodes[x]["conditional"]], solid
    if wf_id != "browser-validation":
        choice = next((o for o in bp.OPTIONS[wf_id] if o.get("choices")), None)
        tag = choice["choices"][1]["label"] if choice else \
            next(o for o in bp.OPTIONS[wf_id] if o.get("lead"))["tag"]
        card = next(nodes[x] for x in solid)
        assert card["sub"].endswith("when " + tag + " is on"), card
