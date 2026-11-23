# tests/planning/test_saved_workflows.py
# Purpose: Checks the person's saved workflows (harness.workflow.saved_workflows): the inputs a
#   workflow asks for each time (a name, a hint, an optional default; checked); a saved workflow's
#   document is checked exactly as a plan's workflow is (harness.haskap_agents.planner.checked:
#   the same problems refuse it, and nothing is written) and holds nothing a run sets, nor the
#   person's Library items; the saved ones listed newest first, then the imported ones; found by
#   id or name; counted as used once a conversation; and a plan saved as a workflow from its card
#   (workflow_recipes.save_plan): its steps, its goal left out of the steps' tasks, its inputs from
#   the plan's answers and the repository, no model called, the plan's version read.
# Used by: pytest (scripts/run_tests.py collects it).

from __future__ import annotations

import copy

import pytest

from harness.haskap_agents import conversation, planner, workflow_recipes
from harness.workflow import saved_workflows as sw
from tests.haskap_agents.test_haskap_agents import CLAUDE, SURVEY, TASK, opener
from tests.haskap_agents.test_workflow_recipes import OWN

LIB = "a" * 64


@pytest.fixture(autouse=True)
def installed(monkeypatch):
    # What is installed is this computer's, not the test's.
    monkeypatch.setattr(planner, "install_problems", lambda doc, steps: [])


def test_inputs_are_checked():
    got, why = sw.check_inputs([{"name": " What  to fix ", "hint": "the bug"},
                                {"name": "Repository", "hint": "", "default": "The chosen one"}])
    assert why == [] and got == [{"name": "What to fix", "hint": "the bug", "default": ""},
                                 {"name": "Repository", "hint": "", "default": "The chosen one"}]
    assert sw.check_inputs(None) == ([], [])
    for bad, word in (([{"name": ""}], "name"), ([{"name": "x" * 41}], "name"),
                      ([{"name": "A"}, {"name": "a"}], "twice"), ("x", "list"),
                      ([{"name": "A", "hint": "h" * 161}], "hint"),
                      ([{"name": f"n{k}"} for k in range(9)], "at most")):
        assert any(word in p for p in sw.check_inputs(bad)[1]), (bad, word)


# The same check as a plan's workflow: what planner.checked refuses, saving refuses with the same
# problems, and nothing is written; what a run sets and the Library items are left out.
def test_a_saved_workflow_is_checked_as_a_plans_and_holds_nothing_a_run_sets():
    unbounded = copy.deepcopy(OWN)
    unbounded["edges"][2].pop("max")
    unknown = copy.deepcopy(OWN)
    unknown["nodes"][0]["entry"] = "made-up"
    for bad in (unbounded, unknown):
        want = planner.checked(bad)[2]
        with pytest.raises(sw.SavedWorkflowError) as exc:
            sw.save(bad, name="Scan until clean")
        assert want and all(p in exc.value.problems for p in want), (want, exc.value.problems)
    with pytest.raises(sw.SavedWorkflowError) as exc:
        sw.save(OWN, name="x", description="two\nlines", inputs=[{"name": ""}], shape="loop")
    assert len(exc.value.problems) == 4, exc.value.problems
    assert sw.listing() == [], "nothing is written for a refused workflow"
    run = copy.deepcopy(OWN)
    run["nodes"][0].update(model="openai/gpt-6", machine="local", notes="Our notes.",
                           library=[{"item": LIB, "name": "a.pdf", "kind": "pdf",
                                     "port": "docs"}])
    rec = sw.save(run, name="Scan until clean", description="Loops until clean.",
                  inputs=[{"name": "What to fix", "hint": "the bug"}], shape="own",
                  source={"conversation": "planner-0123456789abcdef", "from": "plan",
                          "version": 2})
    assert sw.ID_RE.fullmatch(rec["id"]) and rec["workflow"]["name"] == "Scan until clean"
    assert all(k not in n for n in rec["workflow"]["nodes"] for k in sw.RUN_ONLY)
    assert planner.checked(rec["workflow"])[2] == []
    assert sw.get(rec["id"]) == rec and rec["used_in"] == []


# Listed newest first, then the imported ones; found by id or by name (case and spaces aside);
# a conversation that uses one counts once.
def test_saved_and_imported_workflows_are_listed_found_and_counted():
    first = sw.save(OWN, name="First one")
    second = sw.save(OWN, name="Second one")
    imp = sw.add_imported(planner.checked({**OWN, "name": "Imported one"})[0],
                          [{"name": "Question", "hint": "what to ask"}])
    rows = sw.every()
    assert [r["id"] for r in rows] == [second["id"], first["id"], imp["id"]]
    assert [r["kind"] for r in rows] == ["saved", "saved", "imported"]
    assert rows[2]["inputs"] == [{"name": "Question", "hint": "what to ask", "default": ""}]
    assert sw.find("  first   ONE ")["id"] == first["id"] and sw.find(imp["id"])["id"] == imp["id"]
    assert sw.find("nothing") is None
    for _ in range(2):
        sw.mark_used(first["id"], "planner-0000000000000001")
    sw.mark_used(imp["id"], "planner-0000000000000001")
    assert sw.find("First one")["used"] == 1 and sw.find("Imported one")["used"] == 1


# Save as workflow on a plan's card: its steps in order, named and described by the plan, its
# steps' tasks without this task's goal, its inputs from the questions Haskap asked about the work
# (their answers the defaults) and the repository; the conversation says it was saved and where,
# and the plan's version must be the one read.
def test_a_plan_saved_as_a_workflow_keeps_its_steps_and_asks_for_its_answers(tmp_path):
    op, _made = opener([[("call", "ask_questions", SURVEY), ("text", "Questions.")],
                        [("call", "propose_task", TASK), ("text", "Here is the plan.")]])
    v = planner.start("Fix my login bug", CLAUDE, root=tmp_path, opener=op)
    v = planner.answer_survey(v["id"], [{"choice": 0}, {"choice": 1}, {"choice": 0},
                                        {"choice": 1}], root=tmp_path, opener=op)
    assert v["task"]["version"] == 1, v.get("error")
    inputs = workflow_recipes.inputs_of_plan(v, works_on_project=True)
    assert inputs == [{"name": "Which language", "hint": "Which language?", "default": "Python"},
                      {"name": "Repository", "hint": "The repository it works on",
                       "default": "The chosen project"}]
    with pytest.raises(conversation.AgentError, match="changed"):
        workflow_recipes.save_plan(v["id"], 2, "plan", v["workflow"], inputs, root=tmp_path)
    rec = workflow_recipes.save_plan(v["id"], 1, "plan", v["workflow"], inputs, root=tmp_path)
    assert (rec["name"], rec["description"], rec["shape"]) == (
        "Fix the login bug", "Users can log in again", "steps")
    assert [s["entry"] for s in rec["steps"]] == ["superpowers", "gitleaks"]
    assert rec["inputs"] == inputs and rec["delivers"] == ["the login test passes"]
    tasks = [n["task"] for n in rec["workflow"]["nodes"] if n["type"] == "entry"]
    assert tasks and not any("Users can log in again" in t for t in tasks), tasks
    assert rec["source"] == {"conversation": v["id"], "from": "plan", "version": 1}
    after = planner.get(v["id"], root=tmp_path)
    assert after["plan_saved"]["id"] == rec["id"] and after["plan_saved"]["task_version"] == 1
    assert after["messages"][-1]["who"] == "haskap" and "Workflows tab" in after["messages"][-1]["text"]
    # Saved again, it is a second workflow with a name of its own.
    again = workflow_recipes.save_plan(v["id"], 1, "plan", v["workflow"], [], root=tmp_path)
    assert again["name"] == "Fix the login bug 2"
