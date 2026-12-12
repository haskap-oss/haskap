# tests/haskap_agents/test_workflow_recipes.py
# Purpose: Checks reusable workflows in a conversation with Haskap (harness.haskap_agents.
#   workflow_recipes) offline, with the fake host sessions of tests/haskap_agents calling Haskap's
#   real MCP tools over the socket: propose_reusable_workflow's schema and checks (its name,
#   inputs, checks and delivers; its steps checked as a plan's; its workflow built and checked as a
#   plan's is, or its own refused for an unbounded loop or an entry its steps do not name), Save
#   workflow (the version read, once; the conversation then only says it was saved and where),
#   save_proposed_workflow only on the person's own words, the saved workflows listed and read,
#   and a saved workflow used on a task: a missing input is asked first, its steps are the plan,
#   its inputs reach each step's task, and its own workflow runs under the plan's checks; New
#   workflow's first turn tells Haskap to propose a reusable workflow, not a task.
# Used by: pytest (scripts/run_tests.py collects it).

from __future__ import annotations

import copy
import json

import pytest

from harness.haskap_agents import conversation, planner, tools, workflow_recipes
from harness.record import saved_workflows
from tests.haskap_agents.test_haskap_agents import CLAUDE, _error, opener

STEPS = [{"entry": "superpowers", "does": "builds the fix"},
         {"entry": "gitleaks", "entry_point": "scan", "does": "scans it for secrets",
          "uses": [1], "check": {"fail_at": "error"}}]
RECIPE = {"name": "Build and scan until clean",
          "description": "Superpowers builds the fix, gitleaks scans it for secrets, Haskap "
                         "checks what they made, and you decide.",
          "steps": STEPS,
          "inputs": [{"name": "What to fix", "hint": "The bug or change, in a sentence"},
                     {"name": "Repository", "hint": "The repository it works on",
                      "default": "The chosen project"}],
          "checks": ["gitleaks finds no secret"], "delivers": ["The fix, checked"]}
# A workflow of its own: the scan loops back to the build at most twice.
OWN = {"format": "haskap-host/1", "name": "x", "start": "build",
       "nodes": [{"type": "entry", "id": "build", "entry": "superpowers",
                  "entry_point": "plan-and-build", "task": "build it"},
                 {"type": "entry", "id": "scan", "entry": "gitleaks", "entry_point": "scan",
                  "inputs": ["build"], "check": {"of": ["build"], "fail_at": "error"}},
                 {"type": "check", "id": "check", "of": ["build"]},
                 {"type": "person", "id": "approve", "question": "Ship it?", "of": ["build"]}],
       "edges": [{"from": "build", "to": "scan", "when": ["completed"]},
                 {"from": "scan", "to": "check", "when": ["passed"]},
                 {"from": "scan", "to": "build", "when": ["failed"], "max": 2},
                 {"from": "check", "to": "approve", "when": ["passed"]},
                 {"from": "approve", "to": "end", "when": ["accept"]}]}
USE = {"title": "Fix the login bug", "goal": "Users can log in again",
       "kill_criteria": ["the fix needs a schema change"], "done_when": ["the login test passes"]}


def _said(result: dict) -> str:
    return result["content"][0]["text"]


# What is installed is this computer's, not the test's: every entry counts as installed here
# (the install question is tests/haskap_agents/test_install_questions.py's).
@pytest.fixture(autouse=True)
def installed(monkeypatch):
    monkeypatch.setattr(planner, "install_problems", lambda doc, steps: [])


# The tool's schema: what it takes, what it requires, and the inputs' shape; every planner gets it
# with the tools that list and read the saved workflows, and propose_task takes from_workflow.
def test_the_reusable_workflow_tools_and_their_schema(tmp_path):
    s = workflow_recipes.RECIPE_SCHEMA
    assert s["required"] == ["name", "description", "steps"] and s["additionalProperties"] is False
    assert set(s["properties"]) == {"name", "description", "steps", "inputs", "checks",
                                    "delivers", "workflow"}
    step = s["properties"]["steps"]["items"]
    assert step["required"] == ["does"] and "check" in step["properties"]
    assert "saved_agent" in step["properties"]
    ins = s["properties"]["inputs"]
    assert ins["maxItems"] == saved_workflows.MAX_INPUTS
    assert ins["items"]["required"] == ["name", "hint"] and "default" in ins["items"]["properties"]
    assert "from_workflow" in tools.TASK_SCHEMA["properties"]
    assert tools.TASK_SCHEMA["properties"]["from_workflow"]["required"] == ["id"]
    assert "plan" not in tools.TASK_SCHEMA["required"]
    op, made = opener([[("names",), ("text", "Hi")]])
    planner.start("Hello", CLAUDE, root=tmp_path, opener=op)
    assert {"propose_reusable_workflow", "save_proposed_workflow", "list_saved_workflows",
            "read_saved_workflow"} <= set(made[0].listed)


# New workflow's first turn tells Haskap to propose a reusable workflow (not a task); a refused
# proposal says why (a step the catalog does not have, an input named twice, a name too short),
# a good one is recorded with the workflow built from its steps exactly as a plan's is, checked
# as a plan's is, holding nothing a run sets; no goal, kill criteria or Start run come with it.
def test_haskap_proposes_a_reusable_workflow_checked_as_a_plans_workflow(tmp_path):
    bad = {**RECIPE, "name": "x", "steps": [{"entry": "made-up", "does": "x"}],
           "inputs": [{"name": "Thing", "hint": ""}, {"name": "thing", "hint": ""}]}
    op, made = opener([[("call", "propose_reusable_workflow", bad),
                        ("call", "propose_reusable_workflow", RECIPE),
                        ("text", "Here's the workflow. Each time it's used, it asks what to fix.")]])
    conv = planner.create("A workflow that builds a fix and scans it for secrets", CLAUDE,
                          root=tmp_path, intent="workflow")
    v = planner.first_turn(conv, op)
    first = made[0].texts[0]
    assert first.startswith(planner.INTENTS["workflow"]) and "propose_reusable_workflow" in first
    assert "not propose_task" in planner.INTENTS["workflow"]
    refused, why = _error(made[0].results[0])
    assert refused and "made-up" in why and "named twice" in why and "name" in why, why
    assert not _error(made[0].results[1])[0], _said(made[0].results[1])
    r = v["recipe"]
    assert (r["version"], r["name"], r["shape"], r["saved"]) == (1, RECIPE["name"], "steps", None)
    assert [s["name"] for s in r["steps"]] == ["Superpowers", "gitleaks"] and r["steps"][1]["check"]
    assert [i["name"] for i in r["inputs"]] == ["What to fix", "Repository"]
    assert r["inputs"][1]["default"] == "The chosen project" and r["inputs"][0]["default"] == ""
    # The workflow: the plan's own builder and check; no task, goal or kill criteria in it.
    built = planner.plan_to_workflow({"title": RECIPE["name"], "goal": "", "kill_criteria": []},
                                     planner.catalog_view.check_plan(STEPS, None)[0])
    assert [n["id"] for n in r["workflow"]["nodes"]] == [n["id"] for n in built["nodes"]]
    assert planner.checked(r["workflow"])[2] == [] and len(r["workflow_sha256"]) == 64
    assert all(k not in n for n in r["workflow"]["nodes"] for k in saved_workflows.RUN_ONLY)
    assert all(not n.get("kill_criteria") for n in r["workflow"]["nodes"])
    assert v["task"] is None and v["plan"] == [], "a workflow is not a task"
    assert saved_workflows.listing() == [], "nothing is saved before the person saves it"


# A workflow of its own is checked as Haskap's own workflow for a plan is: an unbounded loop and
# an entry its steps do not name are refused; a good one is kept with its own shape.
def test_a_reusable_workflows_own_workflow_is_checked_like_a_plans(tmp_path):
    unbounded = copy.deepcopy(OWN)
    unbounded["edges"][2].pop("max")
    outside = copy.deepcopy(OWN)
    outside["nodes"].append({"type": "agent", "id": "review", "agent": "codex", "task": "x"})
    outside["edges"][3] = {"from": "check", "to": "review", "when": ["passed"]}
    outside["edges"].append({"from": "review", "to": "approve"})
    op, made = opener([[("call", "propose_reusable_workflow", {**RECIPE, "workflow": unbounded}),
                        ("call", "propose_reusable_workflow", {**RECIPE, "workflow": outside}),
                        ("call", "propose_reusable_workflow", {**RECIPE, "workflow": OWN}),
                        ("text", "ok")]])
    v = planner.start("A workflow that scans until clean", CLAUDE, root=tmp_path, opener=op)
    assert _error(made[0].results[0])[0]
    refused, why = _error(made[0].results[1])
    assert refused and "codex" in why and "none of its steps" in why, why
    assert not _error(made[0].results[2])[0]
    r = v["recipe"]
    assert r["shape"] == "own" and r["workflow"]["start"] == "build"
    assert r["workflow"]["name"] == RECIPE["name"] and planner.checked(r["workflow"])[2] == []


# Save workflow saves the version the person read, once; the conversation only says it was saved
# and where; it is listed and read by Haskap's tools, with its inputs.
def test_save_workflow_keeps_the_version_read_once_and_says_where(tmp_path):
    op, made = opener([[("call", "propose_reusable_workflow", RECIPE), ("text", "Here it is.")],
                       [("call", "list_saved_workflows", {}),
                        ("call", "read_saved_workflow", {"id": "build and scan until clean"}),
                        ("call", "read_saved_workflow", {"id": "nope"}), ("text", "ok")]])
    v = planner.start("A workflow that builds and scans", CLAUDE, root=tmp_path, opener=op)
    with pytest.raises(conversation.AgentError, match="changed"):
        workflow_recipes.save(v["id"], 2, root=tmp_path)
    v = workflow_recipes.save(v["id"], 1, root=tmp_path)
    [rec] = saved_workflows.listing()
    assert v["recipe"]["saved"]["id"] == rec["id"] and rec["name"] == RECIPE["name"]
    assert rec["source"] == {"conversation": v["id"], "from": "proposal", "version": 1}
    assert rec["shape"] == "steps" and [s["entry"] for s in rec["steps"]] == ["superpowers",
                                                                              "gitleaks"]
    # The card says Saved; the chat adds no line of it.
    assert not any("as your workflow" in str(m.get("text")) for m in v["messages"])
    with pytest.raises(conversation.AgentError, match="already saved"):
        workflow_recipes.save(v["id"], 1, root=tmp_path)
    planner.say(v["id"], "Which workflows do I have?", root=tmp_path, opener=op)
    r = made[-1].results[-3:]
    [row] = json.loads(_said(r[0]))
    assert row["id"] == rec["id"] and [i["name"] for i in row["asks_for"]] == ["What to fix",
                                                                              "Repository"]
    got = json.loads(_said(r[1]))
    assert got["id"] == rec["id"] and got["workflow"]["format"] == "haskap-host/1"
    assert _error(r[2])[0] and "list_saved_workflows" in _said(r[2])


# Haskap saves the proposed workflow only when the person's last message asks for it in their own
# words; then it is saved once.
def test_haskap_saves_a_workflow_only_when_the_person_asks(tmp_path):
    op, made = opener([[("call", "propose_reusable_workflow", RECIPE),
                        ("call", "save_proposed_workflow", {}), ("text", "Here it is.")],
                       [("call", "save_proposed_workflow", {}), ("text", "Saved.")]])
    v = planner.start("A workflow that builds and scans", CLAUDE, root=tmp_path, opener=op)
    refused, why = _error(made[0].results[1])
    assert refused and "only the person saves" in why
    assert saved_workflows.listing() == []
    v = planner.say(v["id"], "Save it, please.", root=tmp_path, opener=op)
    assert not _error(made[-1].results[-1])[0], _said(made[-1].results[-1])
    [rec] = saved_workflows.listing()
    assert v["recipe"]["saved"]["id"] == rec["id"]
    # (The chat adds no "saved as your workflow" line: the card says Saved.)
    assert not any("as your workflow" in str(m.get("text")) for m in v["messages"])


# Using a saved workflow on a task: an input not said is asked first; a plan given beside it is
# refused; then its steps are the plan (checked as any plan's), its inputs reach each step's task,
# the conversation says which workflow it came from, and it counts as used once.
def test_a_saved_workflow_used_on_a_task_fills_its_inputs_and_is_the_plan(tmp_path):
    op, _made = opener([[("call", "propose_reusable_workflow", RECIPE), ("text", "Here.")]])
    v = planner.start("A workflow that builds and scans", CLAUDE, root=tmp_path, opener=op)
    rec = workflow_recipes._save(planner._load(planner.Planner, v["id"], tmp_path), 1)
    missing = {**USE, "from_workflow": {"id": rec["id"]}}
    both = {**USE, "plan": STEPS, "from_workflow": {"id": rec["id"],
                                                     "inputs": {"What to fix": "x"}}}
    good = {**USE, "from_workflow": {"id": rec["id"],
                                     "inputs": {"what to fix": "The login form rejects valid "
                                                               "passwords"}}}
    op2, made2 = opener([[("call", "propose_task", missing), ("call", "propose_task", both),
                          ("call", "propose_task", {**USE, "from_workflow": {"id": "ws-0000000000"}}),
                          ("call", "propose_task", good), ("text", "Here's the plan, from it.")]])
    u = planner.start("Use Build and scan until clean to fix my login bug", CLAUDE,
                      root=tmp_path, opener=op2)
    r = made2[0].results
    refused, why = _error(r[0])
    assert refused and "What to fix" in why and "ask_questions" in why, why
    assert _error(r[1])[0] and "leave plan out" in _said(r[1])
    assert _error(r[2])[0] and "list_saved_workflows" in _said(r[2])
    assert not _error(r[3])[0] and "from their workflow Build and scan until clean" in _said(r[3])
    assert u["from_workflow"] == {"id": rec["id"], "name": RECIPE["name"], "inputs": [
        {"name": "What to fix", "value": "The login form rejects valid passwords"},
        {"name": "Repository", "value": "The chosen project"}]}
    assert [s["entry"] for s in u["plan"]] == ["superpowers", "gitleaks"]
    assert u["workflow_from"] == "plan", "a workflow of steps runs as every plan's does"
    tasks = [n["task"] for n in u["workflow"]["nodes"] if n["type"] == "entry"]
    assert all("What to fix: The login form rejects valid passwords" in t for t in tasks), tasks
    assert u["workflow"]["nodes"][-5]["kill_criteria"] == USE["kill_criteria"]
    assert saved_workflows.get(rec["id"])["used_in"] == [u["id"]]
    # The plan again in the same conversation counts once; a plan of its own clears the link.
    conv = planner._load(planner.Planner, u["id"], tmp_path)
    assert not conv.propose_task(good)[1]
    assert saved_workflows.get(rec["id"])["used_in"] == [u["id"]]
    assert not conv.propose_task({**USE, "plan": STEPS})[1]
    assert conv.doc["from_workflow"] is None


# A saved workflow with its own workflow runs on it, as Haskap's own workflow for a plan does:
# each step given the goal and the inputs, its checks the task's kill criteria, checked again.
def test_a_saved_workflow_of_its_own_runs_as_the_plans_own_workflow(tmp_path):
    rec = saved_workflows.save(OWN, name="Scan until clean", description="Loops until clean.",
                               steps=workflow_recipes.steps_of(OWN), shape="own",
                               inputs=[{"name": "What to fix", "hint": "the bug"}])
    op, made = opener([[("call", "propose_task", {**USE, "from_workflow": {
        "id": "Scan until clean", "inputs": {"What to fix": "the login bug"}}}), ("text", "ok")]])
    v = planner.start("Use Scan until clean on my login bug", CLAUDE, root=tmp_path, opener=op)
    assert not _error(made[0].results[0])[0], _said(made[0].results[0])
    assert v["workflow_from"] == "haskap" and v["workflow_notes"] == "From your workflow Scan until clean."
    assert v["from_workflow"]["id"] == rec["id"]
    nodes = {n["id"]: n for n in v["workflow"]["nodes"]}
    assert nodes["build"]["task"].startswith("Users can log in again\n\nIts inputs this time:\n"
                                             "- What to fix: the login bug")
    assert "This step: build it" in nodes["build"]["task"]
    assert nodes["check"]["kill_criteria"] == USE["kill_criteria"]
    assert planner.checked(v["workflow"])[2] == []
    assert [s["entry"] for s in v["plan"]] == ["superpowers", "gitleaks"]


# A saved workflow keeps no models: the ones the person chose are given by step number in
# from_workflow's models, set on the plan's steps and checked as a plan step's model is; a step
# it does not have is refused.
def test_a_saved_workflow_used_on_a_task_takes_the_models_chosen_for_its_steps(tmp_path):
    rec = saved_workflows.save(OWN, name="Scan until clean", description="Loops until clean.",
                               steps=workflow_recipes.steps_of(OWN), shape="own",
                               inputs=[{"name": "What to fix", "hint": "the bug"}])
    fw = {"id": rec["id"], "inputs": {"What to fix": "the login bug"}}
    a, use, problems = workflow_recipes.taking(
        {**USE, "from_workflow": {**fw, "models": {"2": "chatgpt/gpt-6-luna"}}})
    assert problems == [] and use is not None
    assert "model" not in a["plan"][0] and a["plan"][1]["model"] == "chatgpt/gpt-6-luna"
    assert "steps 1 to 2" in workflow_recipes.taking(
        {**USE, "from_workflow": {**fw, "models": {"3": "chatgpt/gpt-6-luna"}}})[2][0]
    op, made = opener([[("call", "propose_task", {**USE, "from_workflow": {
        **fw, "models": {"1": "nowhere/no-such-model"}}}), ("text", "ok")]])
    planner.start("Use Scan until clean on my login bug", CLAUDE, root=tmp_path, opener=op)
    refused, why = _error(made[0].results[0])
    assert refused and "nowhere/no-such-model" in why, why


# A task limited to documentation names its files in documentation_only: Haskap's checks of a
# plan's own workflow and of a saved workflow's are told, and anything else there is refused.
def test_a_documentation_task_tells_haskaps_checks(tmp_path):
    rec = saved_workflows.save(OWN, name="Scan until clean", description="Loops until clean.",
                               steps=workflow_recipes.steps_of(OWN), shape="own",
                               inputs=[{"name": "What to fix", "hint": "the bug"}])
    docs = {**USE, "documentation_only": ["README.md"]}
    own = {**docs, "from_workflow": {"id": rec["id"], "inputs": {"What to fix": "the README"}}}
    op, made = opener([[("call", "propose_task", {**USE, "plan": STEPS,
                                                  "documentation_only": ["app.py"]}),
                        ("call", "propose_task", {**docs, "plan": STEPS}), ("text", "ok")]])
    v = planner.start("Add a usage section to the README", CLAUDE, root=tmp_path, opener=op)
    refused, why = _error(made[0].results[0])
    assert refused and "documentation_only" in why, why
    assert not _error(made[0].results[1])[0], _said(made[0].results[1])
    check = next(n for n in v["workflow"]["nodes"] if n["type"] == "check")
    assert check["documentation"] == ["README.md"]
    assert v["task"]["documentation_only"] == ["README.md"]
    op2, made2 = opener([[("call", "propose_task", own), ("text", "ok")]])
    u = planner.start("Use Scan until clean on my README", CLAUDE, root=tmp_path, opener=op2)
    assert not _error(made2[0].results[0])[0], _said(made2[0].results[0])
    assert {n["id"]: n for n in u["workflow"]["nodes"]}["check"]["documentation"] == ["README.md"]
    assert planner.checked(u["workflow"])[2] == []
