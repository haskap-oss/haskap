# tests/haskap_agents/test_race_plans.py
# Purpose: Checks how a step two agents try at the same time (harness.host.race) gets into a plan, offline:
#   propose_task's step field "race" for the step's own agent again, another entry or a named model; what
#   is refused and why; what Haskap is told of the cost; the workflow that runs it; a plan proposed again
#   without it; and a saved workflow, which keeps the choice and no model, used on a task again.
# Used by: pytest (scripts/run_tests.py collects it).

from __future__ import annotations

import pytest

from harness.haskap_agents import catalog_view, planner, workflow_recipes
from harness.host import workflow as hw
from harness.record import saved_workflows
from tests.haskap_agents.test_haskap_agents import CLAUDE, TASK, _error, opener

FIX = {"entry": "superpowers", "entry_point": "plan-and-build", "does": "plan and build the fix"}
SCAN = {"entry": "gitleaks", "entry_point": "scan", "does": "check for secrets", "uses": [1]}
OTHER = {"entry": "mini-swe-agent", "entry_point": "solve"}


# What is installed is this computer's, not the test's: every entry counts as installed.
@pytest.fixture(autouse=True)
def installed(monkeypatch):
    monkeypatch.setattr(planner, "install_problems", lambda doc, steps: [])


# Returns: TASK planned with steps ``steps`` alone.
def _task(*steps) -> dict:
    return {**TASK, "alternatives": [], "plan": list(steps)}


# Proposes each of ``tasks`` in one turn. Returns: (the conversation, each answer's (refused, words)).
def _propose(tmp_path, *tasks) -> tuple[dict, list[tuple[bool, str]]]:
    op, made = opener([[*(("call", "propose_task", t) for t in tasks), ("text", "Here.")]])
    v = planner.start("Have two agents try the login fix", CLAUDE, root=tmp_path, opener=op)
    return v, [_error(r) for r in made[0].results]


# Returns: Node ``k`` of workflow ``wf``, which holds, as data, its race without what it leaves unsaid.
def _node(wf: dict, k: int = 0) -> dict:
    hw.parse(wf)
    n = wf["nodes"][k]
    return {**n, "race": {a: b for a, b in n["race"].items() if b}} if n.get("race") is not None else {
        a: b for a, b in n.items() if a != "race"}


def test_the_steps_own_agent_tries_it_twice(tmp_path):
    v, [(refused, said)] = _propose(tmp_path, _task({**FIX, "race": {}}, SCAN))
    assert not refused, said
    assert "Two agents try step 1 at the same time, which costs about twice as much" in said
    assert v["plan"][0]["race"] == {} and "race" not in v["plan"][1]
    assert _node(v["workflow"])["race"] == {} and "race" not in _node(v["workflow"], 1)
    # (To the rest of the plan it is one step.)
    assert [n["id"] for n in v["workflow"]["nodes"]][:2] == ["s1-superpowers", "s2-gitleaks"]


def test_another_agent_or_model_is_the_second(tmp_path, monkeypatch):
    model = "claude-code/claude-opus-4-8"
    monkeypatch.setattr(planner, "_offered", lambda: [CLAUDE, model])
    v, answers = _propose(tmp_path, _task({**FIX, "race": OTHER}, SCAN), _task({**FIX, "race": {"model": model}}))
    assert not any(r for r, _ in answers), answers
    assert v["plan"][0]["race"] == {"model": model} and _node(v["workflow"])["race"] == {"model": model}
    first, why = catalog_view.check_plan([{**FIX, "race": OTHER}])
    assert not why and first[0]["race"]["entry"] == "mini-swe-agent" and first[0]["race"]["credit"]
    wf = planner.plan_to_workflow({"title": "T", "goal": "G", "kill_criteria": []}, first)
    assert wf["nodes"][0]["race"] == OTHER
    # Both agents are the plan's: their licences, installs and accounts are asked for.
    assert {"superpowers", "mini-swe-agent"} <= planner.entries_of(wf)
    assert [s["entry"] for s in catalog_view.every_agent(first)] == ["superpowers", "mini-swe-agent"]


# Asked not to, the plan proposed again runs the step once.
def test_a_plan_proposed_again_without_it(tmp_path):
    v, answers = _propose(tmp_path, _task({**FIX, "race": {}}), _task(FIX))
    assert not any(r for r, _ in answers), answers
    assert "race" not in v["plan"][0] and "race" not in _node(v["workflow"])
    assert "Two agents" not in answers[1][1]


@pytest.mark.parametrize("step, says", [
    ({**SCAN, "check": {"fail_at": "error"}, "race": {}}, "cannot race on a check"),
    ({**FIX, "race": {"entry": "made-up"}}, "its second agent"),
    ({**FIX, "race": {"model": "nowhere/at-all"}}, "its second agent")])
def test_what_is_refused_says_why(tmp_path, step, says):
    _v, [(refused, said)] = _propose(tmp_path, _task(FIX, {**step, "uses": [1]}))
    assert refused and "step 2" in said and says in said, said


# Every step that runs in parallel routes, or is led, races as any other.
def test_steps_of_routes_race_too():
    steps, why = catalog_view.check_plan([{**FIX, "route": "API", "race": {}}, {**FIX, "route": "Page"}])
    assert not why
    wf = hw.parse(planner.plan_to_workflow({"title": "T", "goal": "G", "kill_criteria": []}, steps))
    assert [n.id for n in wf.nodes if getattr(n, "race", None) is not None] == ["s1-superpowers"]


# A saved workflow, and so each run of its schedule, keeps that two agents try the step, and which; the
# second's model is picked when it runs, as every step's is.
def test_a_saved_workflow_keeps_it(tmp_path):
    recipe = {"name": "Fix and scan", "description": "Two agents try the fix, gitleaks scans it.",
              "steps": [{**FIX, "race": OTHER}, SCAN]}
    op, made = opener([[("call", "propose_reusable_workflow", recipe), ("text", "Here.")]])
    v = planner.start("A workflow that fixes and scans", CLAUDE, root=tmp_path, opener=op)
    assert not _error(made[0].results[0])[0], made[0].results
    rec = workflow_recipes._save(planner._load(planner.Planner, v["id"], tmp_path), 1)
    assert rec["steps"][0]["race"] == OTHER and _node(rec["workflow"])["race"] == OTHER
    use = {k: x for k, x in TASK.items() if k not in ("plan", "alternatives")}
    u, [(refused, said)] = _propose(tmp_path, {**use, "from_workflow": {"id": rec["id"]}})
    assert not refused and "Two agents try step 1" in said, said
    assert _node(u["workflow"])["race"] == OTHER


def test_a_saved_workflow_keeps_no_model_of_the_second():
    steps, _ = catalog_view.check_plan([{**FIX, "race": {}}])
    wf = planner.plan_to_workflow({"title": "T", "goal": "G", "kill_criteria": []}, steps)
    wf["nodes"][0]["race"] = {"model": "openai/gpt-6-luna"}
    kept, said = saved_workflows.strip_run_only(wf)
    assert kept["nodes"][0]["race"] == {} and any("second agent's model" in x for x in said)
    assert workflow_recipes.plan_steps([{**steps[0], "race": {"model": "openai/gpt-6-luna"}}])[0]["race"] == {}
