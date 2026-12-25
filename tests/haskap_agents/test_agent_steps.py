# tests/haskap_agents/test_agent_steps.py
# Purpose: Checks a person's saved agent as a step of a plan or a reusable workflow, offline, with
#   the fake host sessions of tests/haskap_agents calling Haskap's real MCP tools: the step
#   schemas (a plan's and a reusable workflow's) take saved_agent instead of entry; Haskap lists
#   the person's agents with their purpose (list_saved_agents); a step naming one is checked
#   (planner.checked and the recipe check accept one that is stored, turned on and at a version it
#   still has, and refuse one unknown, deleted, turned off or whose pinned version is gone); the
#   workflow names the agent and the version pinned; a saved workflow whose agent was deleted says
#   so plainly when used, and works again once it is restored; Used in (View details) lists the
#   saved workflows with a step it does; and the step's model comes from the agent's own roster.
# Used by: pytest (scripts/run_tests.py collects it).

from __future__ import annotations

import json

import pytest

from harness.catalog import agent_trash, custom
from harness.haskap_agents import catalog_view, planner, spread, tools, workflow_recipes
from harness.host import saved_agents
from harness.record import saved_workflows
from harness.ui import agent_details
from tests.haskap_agents.test_haskap_agents import CLAUDE, _error, opener

AGENT = {"name": "Secret Spotter", "description": "Finds secrets in a change.",
         "purpose": "Reads a change and reports every hard-coded secret it finds.",
         "instructions": "Name each file and line. Never print a secret's value.",
         "capabilities": ["read_files"]}
STEPS = [{"entry": "superpowers", "does": "builds the fix"},
         {"saved_agent": "Secret Spotter", "does": "reviews the fix for secrets", "uses": [1]}]
RECIPE = {"name": "Build, then my review", "description": "Superpowers builds the fix, then "
          "your Secret Spotter reviews it.", "steps": STEPS}
USE = {"title": "Fix the login bug", "goal": "Users can log in again",
       "kill_criteria": ["the fix needs a schema change"]}


def _said(result: dict) -> str:
    return result["content"][0]["text"]


@pytest.fixture(autouse=True)
def installed(monkeypatch):
    monkeypatch.setattr(planner, "install_problems", lambda doc, steps: [])


# The schemas: a plan's step and a reusable workflow's take saved_agent, and need only what the
# step does (an entry, or one of the person's agents); every planner gets list_saved_agents.
def test_the_step_schemas_take_a_saved_agent_and_haskap_lists_them(tmp_path):
    for step in (tools.PLAN_STEP, workflow_recipes.RECIPE_STEP):
        assert "saved_agent" in step["properties"] and step["required"] == ["does"]
        assert "list_saved_agents" in step["properties"]["saved_agent"]["description"]
    mine = custom.create(AGENT)
    op, made = opener([[("names",), ("call", "list_saved_agents", {}), ("text", "Hi")]])
    planner.start("Hello", CLAUDE, root=tmp_path, opener=op)
    assert "list_saved_agents" in made[0].listed
    got = json.loads(_said(made[0].results[0]))
    [row] = got["agents"]
    assert (row["id"], row["name"], row["version"], row["usable"]) == (mine.id, AGENT["name"],
                                                                       1, True)
    assert row["purpose"] == AGENT["purpose"] and row["capabilities"] == ["Read files"]
    assert row["handle"] == "secret-spotter" and "saved_agent" in got["how"]


# A step naming a saved agent is accepted (by its name, handle or id), pinned at its version now,
# run on Claude Code; one unknown, deleted, turned off or whose pinned version is gone is refused,
# by the plan's check and by planner.checked of a workflow that names it.
def test_a_saved_agent_step_is_checked_and_pinned(tmp_path):
    mine = custom.create(AGENT)
    for key in ("Secret Spotter", "@secret-spotter", mine.id):
        steps, why = catalog_view.check_plan([{"saved_agent": key, "does": "review"}])
        assert not why, why
        assert steps[0]["saved_agent"] == {"id": mine.id, "version": 1, "name": AGENT["name"]}
        assert steps[0]["entry"] == "claude-code" and steps[0]["entry_point"] == "change"
    wf = planner.plan_to_workflow({"title": "t", "goal": "g", "kill_criteria": ["k"]}, steps)
    node = wf["nodes"][0]
    assert node["type"] == "agent" and node["saved_agent"]["version"] == 1
    assert "entry" not in node and planner.checked(wf)[2] == []
    _steps, why = catalog_view.check_plan([{"saved_agent": "Nobody", "does": "review"}])
    assert why and "no saved agent 'Nobody'" in why[0] and "Secret Spotter" in why[0], why
    _steps, why = catalog_view.check_plan([{"entry": "gitleaks", "saved_agent": mine.id,
                                            "does": "review"}])
    assert why and "leave its entry out" in why[0], why
    _steps, why = catalog_view.check_plan([{"does": "review"}])
    assert why and "names no entry" in why[0], why
    # Edited: version 2. A workflow pinned at version 1 still checks (its history keeps it); one
    # pinned at a version it never had does not.
    custom.update(mine.id, {"instructions": "Newer words."})
    assert planner.checked(wf)[2] == []
    assert saved_agents.at_version(mine.id, 1).instructions == AGENT["instructions"]
    gone = json.loads(json.dumps(wf).replace('"version": 1', '"version": 9'))
    _wf, _sha, why = planner.checked(gone)
    assert why and "no longer has version 9" in why[0], why
    _steps, why = catalog_view.check_plan([{"saved_agent": {"id": mine.id, "version": 9},
                                            "does": "review"}])
    assert why and "no longer has version 9" in why[0], why
    custom.set_enabled(mine.id, False)
    _wf, _sha, why = planner.checked(wf)
    assert why and "Secret Spotter is turned off" in why[0], why
    custom.set_enabled(mine.id, True)
    agent_trash.trash(mine.id)
    _wf, _sha, why = planner.checked(wf)
    assert why and "Your agent Secret Spotter was deleted" in why[0], why


# In one conversation: Haskap proposes a reusable workflow with a step done by the person's agent,
# which is saved with the agent's version pinned; Used in lists it; deleted, the saved workflow
# says so plainly when used; restored, it is used on a task, its step naming the pinned agent.
def test_a_reusable_workflow_with_a_saved_agent_step(tmp_path):
    mine = custom.create(AGENT)
    op, made = opener([[("call", "propose_reusable_workflow", RECIPE), ("text", "Here it is.")],
                       [("call", "propose_task", {**USE, "from_workflow": {"id": "later"}}),
                        ("text", "Here's the plan.")]])
    v = planner.start("A workflow that builds a fix and has my Secret Spotter review it", CLAUDE,
                      root=tmp_path, opener=op)
    assert not _error(made[0].results[0])[0], _said(made[0].results[0])
    r = v["recipe"]
    assert [s["name"] for s in r["steps"]] == ["Superpowers", "Secret Spotter"]
    pin = {"id": mine.id, "version": 1, "name": "Secret Spotter"}
    assert r["steps"][1]["saved_agent"] == pin and r["plan"][1]["saved_agent"] == pin
    node = next(n for n in r["workflow"]["nodes"] if n.get("saved_agent"))
    assert node["saved_agent"] == pin and node["agent"] == "claude-code"
    v = workflow_recipes.save(v["id"], 1, root=tmp_path)
    [rec] = saved_workflows.listing()
    assert saved_workflows.users_of(mine.id) == [rec["name"]]
    assert agent_details.details(mine.id)["used_in"]["workflows"] == [rec["name"]]
    # Deleted: listed as missing, and using it is refused in plain words.
    agent_trash.trash(mine.id)
    [row] = workflow_recipes.listing()
    assert "was deleted" in row["steps"][1]["saved_agent"]["missing"]
    _a, use, problems = workflow_recipes.taking({**USE, "from_workflow": {"id": rec["id"]}})
    assert use is None and problems, problems
    assert problems[0].startswith(f"{rec['name']} cannot be used as it is: Step 2: Your agent "
                                  "Secret Spotter was deleted, so its step cannot run.")
    assert "Tell the person this plainly" in problems[0]
    # Restored: used on a task, its steps the plan, the agent's step pinned as saved.
    agent_trash.restore(mine.id)
    made[0].turns[0][0] = ("call", "propose_task", {**USE, "from_workflow": {"id": rec["id"]}})
    v = planner.say(v["id"], "Use it to fix my login bug", root=tmp_path, opener=op)
    assert not _error(made[-1].results[-1])[0], _said(made[-1].results[-1])
    assert v["plan"][1]["saved_agent"] == pin and v["plan"][1]["entry"] == "claude-code"
    assert any(n.get("saved_agent") == pin for n in v["workflow"]["nodes"])


# Haskap's own workflow for a plan may have a saved agent do a turn only when a step of the plan
# names that agent.
def test_an_own_workflow_names_only_the_saved_agents_its_plan_does(tmp_path):
    mine = custom.create(AGENT)
    other = custom.create({**AGENT, "name": "Other Agent"})
    op, made = opener([[("call", "propose_task", {**USE, "plan": STEPS}), ("text", "Plan.")],
                       [("call", "propose_workflow", {"workflow": {}}), ("text", "x")]])
    v = planner.start("Fix my login bug", CLAUDE, root=tmp_path, opener=op)
    wf = json.loads(json.dumps(v["workflow"]).replace(mine.id, other.id).replace(
        "Secret Spotter", "Other Agent"))
    made[0].turns[0][0] = ("call", "propose_workflow", {"workflow": wf})
    planner.say(v["id"], "Use your own workflow", root=tmp_path, opener=op)
    refused, why = _error(made[-1].results[-1])
    assert refused and other.id in why and "no step of the plan names" in why, why


# The step's model comes from the agent's own roster: its first model that is available, with its
# Spread models pill on or off, until Spread is on for the plan; then the first of another family
# than the others', unless its pill is off (said so). The plan's modifiers carry it every time.
def test_a_saved_agent_step_takes_its_model_from_its_own_roster(monkeypatch):
    from harness.haskap_agents import hosting

    mine = custom.create(AGENT)
    kimi, chatgpt = "kimi-code/kimi-k3", "chatgpt/gpt-6-luna"
    monkeypatch.setattr(hosting, "refusal", lambda ref: "")
    monkeypatch.setattr(spread, "roster", lambda aid, planner="", options=None: [
        {"route": "chatgpt", "model": "openai/gpt-6-luna"},
        {"route": "kimi-code", "model": "kimi-code/kimi-k3"}] if aid == mine.id else [])
    doc = {"connection": CLAUDE, "guests": [], "plan": [
        {"n": 1, "entry": "claude-code", "entry_point": "change", "does": "review",
         "saved_agent": {"id": mine.id, "version": 1, "name": AGENT["name"]}}]}
    spread.assign_steps(doc, [CLAUDE, kimi], works=lambda s, r: True, calls=lambda s: True)
    step = doc["plan"][0]
    assert step["model"] == kimi and "spread" not in step and "spread_off" not in step
    assert step["model_why"] == "its first model that is available"
    doc["plan_spread"] = True
    spread.set_takes_part(mine.id, False)
    spread.assign_steps(doc, [CLAUDE, chatgpt, kimi], works=lambda s, r: True,
                        calls=lambda s: True)
    step = doc["plan"][0]
    assert step["model"] == chatgpt and step["spread_off"] and "spread" not in step
    assert step["model_why"].startswith(spread.OFF_FOR_AGENT)
    mods = planner.modifiers_of(doc, planner.plan_to_workflow(
        {"title": "t", "goal": "g", "kill_criteria": ["k"]}, doc["plan"]))
    assert {"kind": "model", "step": "s1-claude-code", "settings": {"model": chatgpt}} in mods
    spread.set_takes_part(mine.id, True)
    spread.assign_steps(doc, [CLAUDE, kimi], works=lambda s, r: True, calls=lambda s: True)
    assert doc["plan"][0]["model"] == kimi and doc["plan"][0]["spread"]


# The plan card and Start check the agent again: deleted after the plan was made, its step says
# so plainly (a blocker), Start refuses with the same words, and the graph draws the step as
# missing; restored, the step is "Your agent" again and nothing blocks it.
def test_start_checks_the_agent_again_and_the_graph_says_it_is_missing(tmp_path, monkeypatch):
    from types import SimpleNamespace

    from harness.entries import install
    from harness.ui import host_runs, plan_runs

    mine = custom.create(AGENT)
    monkeypatch.setattr(install, "installed", lambda e: tmp_path)
    monkeypatch.setattr(host_runs, "_project", lambda st: None)
    op, _made = opener([[("call", "propose_task", {**USE, "plan": [STEPS[1] | {"uses": []}]}),
                         ("text", "Plan.")]])
    v = planner.start("Have my Secret Spotter review the repo", CLAUDE, root=tmp_path, opener=op)
    assert v["plan"], v.get("error")
    monkeypatch.setattr(planner, "get", lambda cid: planner._load(planner.Planner, v["id"],
                                                                  tmp_path).view())

    def card(f):
        g = next(w for w in f["workflows"] if w["id"] == "plan")["graph"]
        return next(n for n in g["nodes"] if n.get("saved_agent"))

    status, f = plan_runs.plan_form(SimpleNamespace(), v["id"])
    assert status == 200, f
    assert not any("Secret Spotter" in b for b in f["blockers"]), f["blockers"]
    step = f["steps"][0]
    assert step["name"] == "Secret Spotter" and step["saved_agent"]["version"] == 1
    assert not step["code"], "it cannot edit files, so it makes no code change"
    c = card(f)
    assert (c["label"], c["line"], c["kind"]) == ("Secret Spotter", "Your agent", "agent")
    agent_trash.trash(mine.id)
    status, f = plan_runs.plan_form(SimpleNamespace(), v["id"])
    said = "Step 1: Your agent Secret Spotter was deleted, so its step cannot run."
    assert any(b.startswith(said) for b in f["blockers"]), f["blockers"]
    assert f["steps"][0]["saved_agent"]["missing"].startswith("Your agent Secret Spotter was")
    c = card(f)
    assert c["line"] == "Your agent · missing" and c["state"] == "blocked"
    assert c["detail"].startswith("Your agent Secret Spotter was deleted")
    status, out = plan_runs.start(SimpleNamespace(), v["id"],
                                  {"task_version": f["task_version"], "request_id": "x-1"})
    assert status == 409 and said in out["error"], out
    agent_trash.restore(mine.id)
    status, f = plan_runs.plan_form(SimpleNamespace(), v["id"])
    assert card(f)["line"] == "Your agent" and not any(said in b for b in f["blockers"])


# A step that is one of the person's saved agents carries its skill packs' licences: a skill from
# a non-commercial pack's part (Scientific Skills' what-if-oracle, CC BY-NC-SA) makes the plan ask
# the licence question
# before it may use the step, as an entry of that licence would, at the version the step pinned.
def test_a_saved_agent_steps_skill_packs_are_asked_about(monkeypatch):
    from types import SimpleNamespace

    carried = SimpleNamespace(skills=(custom.SkillRef(entry="scientific-skills",
                                                      skill="what-if-oracle"),))
    seen = []
    monkeypatch.setattr(saved_agents, "at_version",
                        lambda aid, version: seen.append((aid, version)) or carried)
    steps = [{"entry": "claude-code", "does": "plans",
              "saved_agent": {"id": "ca-1", "version": 3, "name": "Planner"}}]
    [why] = planner.licence_problems({}, steps)
    assert "what-if-oracle" in why and "ask the person first" in why, why
    assert seen == [("ca-1", 3)]
    said = {"setup": {"licence_use": {"scientific-skills/what-if-oracle": {"answer": "non-commercial",
                                                          "label": "Yes"}}}}
    assert planner.licence_problems(said, steps) == []
    assert planner.licence_blockers({"plan": steps})


# A step's short name, which Haskap gives it for the person, goes from the plan to the run's
# workflow and into a saved workflow; it is one short line, and a step may have none.
def test_a_steps_short_name_reaches_its_workflow():
    from harness.host import workflow as hw

    steps, why = catalog_view.check_plan([
        {"entry": "superpowers", "title": " The  fix\n", "does": "Build the fix. Then test it."},
        {"entry": "superpowers", "title": "x" * 200, "does": "more"},
        {"entry": "superpowers", "does": "the rest"}])
    assert not why, why
    assert steps[0]["title"] == "The fix" and "title" not in steps[2]
    assert len(steps[1]["title"]) == catalog_view.TITLE_MAX
    wf = planner.plan_to_workflow({"title": "t", "goal": "g", "kill_criteria": ["k"]}, steps)
    first, _second, third = wf["nodes"][:3]
    assert (first["title"], first["label"]) == ("The fix", "Build the fix. Then test it.")
    assert "title" not in third and "title" not in hw.parse(wf).model_dump(exclude_none=True)["nodes"][2]
    assert workflow_recipes.plan_steps(steps)[0]["title"] == "The fix"
    assert [s.get("title") for s in workflow_recipes.steps_of(wf)][::2] == ["The fix", None]
    for step in (tools.PLAN_STEP, workflow_recipes.RECIPE_STEP):
        assert "title" in step["properties"]
