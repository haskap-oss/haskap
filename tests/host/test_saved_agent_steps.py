# tests/host/test_saved_agent_steps.py
# Purpose: Checks a person's saved agent as a step of a workflow on the LangGraph host
#   (harness.host.saved_agents, harness.host.graph): a reusable workflow with a step done by a
#   saved agent is saved with the agent's version pinned, then used on a task (its steps taken as
#   the plan, checked again) and run with the host's stand-in runtime: the step is a turn of
#   Claude Code given the pinned version's purpose, instructions and skills as its notes (never
#   the working copy, never a later version's words), only the tools its capabilities name, no web
#   grant without Web access, its own limits as the step's time limit and request cap (a lower
#   one of the step's own kept), and its own copy of the work when it cannot edit files. An agent
#   deleted after the run was planned fails its step, said plainly; Claude Code's adapter narrows
#   its tools to the capabilities, and the run refuses a runner that cannot.
# Used by: pytest (scripts/run_tests.py collects it). No model or provider is contacted.

from __future__ import annotations

from pathlib import Path

import pytest

from harness.catalog import agent_trash, custom
from harness.haskap_agents import catalog_view, planner, workflow_recipes
from harness.host import saved_agents
from harness.host import workflow as hw
from harness.record import saved_workflows
from tests.host.host_world import World, act

REVIEWER = {"name": "Secret Spotter", "description": "Finds secrets in a change.",
            "purpose": "Reads the change and reports every hard-coded secret it finds.",
            "instructions": "Name each file and line. Never print a secret's value.",
            "capabilities": ["read_files"],
            "limits": {"requests_per_call": 12, "timeout_minutes": 5}}
TASK = {"title": "Check the login change", "goal": "No secret reaches the repository",
        "done_when": ["every secret is named"], "kill_criteria": ["a secret is printed"]}


# Saves a reusable workflow whose one step is done by the saved agent ``name``, then uses it on
# TASK as Haskap's propose_task does (its steps taken as the plan and checked again).
# Returns: (the saved record, the plan's checked steps, the workflow that runs it).
def _saved_and_used(name: str) -> tuple[dict, list[dict], dict]:
    steps, problems = catalog_view.check_plan(
        [{"saved_agent": name, "does": "review the change for secrets"}])
    assert not problems, problems
    wf = workflow_recipes.workflow_of_steps("Secret review", "Your agent reviews it.", steps)
    rec = saved_workflows.save(wf, name="Secret review", description="Your agent reviews it.",
                               steps=workflow_recipes.plan_steps(steps))
    a, use, problems = workflow_recipes.taking({**TASK, "from_workflow": {"id": rec["id"]}})
    assert not problems and use is not None, problems
    used, problems = catalog_view.check_plan(a["plan"])
    assert not problems, problems
    data, _sha, problems = planner.checked(planner.plan_to_workflow(TASK, used))
    assert data is not None, problems
    return rec, used, data


def test_a_saved_agent_step_runs_its_pinned_version_under_its_limits(tmp_path, monkeypatch):
    mine = custom.create(REVIEWER)
    rec, used, data = _saved_and_used("Secret Spotter")
    # The pinned version is in the saved workflow, its step and the host document.
    pin = {"id": mine.id, "version": 1, "name": "Secret Spotter"}
    assert rec["steps"][0]["saved_agent"] == pin, rec["steps"]
    assert used[0]["saved_agent"] == pin and used[0]["entry"] == hw.SAVED_AGENT_HOST
    node = next(n for n in data["nodes"] if n.get("saved_agent"))
    assert node["type"] == "agent" and node["agent"] == "claude-code" and node["saved_agent"] == pin
    assert saved_workflows.users_of(mine.id) == ["Secret review"]
    # Edited after the workflow was saved: the run still uses version 1, as pinned.
    custom.update(mine.id, {"instructions": "A LATER VERSION'S WORDS"})
    w = World(tmp_path, monkeypatch)
    w.script = {"claude-code": lambda n: act(
        outputs={"answer": ("document", "answer.md", "No secret found in app.py.\n")})}
    status = w.host(data).start()
    assert status["trail"][0] == node["id"], status
    call = w.calls[0]
    assert call["entry"] == "claude-code"
    notes = Path(call["inputs"]["notes"]).read_text(encoding="utf-8")
    # Its purpose and instructions, in the words a step gives them, as the turn's notes (the
    # host agent's own appended system prompt, never the working copy).
    assert "You are Secret Spotter, an agent the person saved in Haskap" in notes
    assert "Instructions from the person who set up this agent, Secret Spotter" in notes
    assert "Reads the change and reports every hard-coded secret it finds." in notes
    assert "Never print a secret's value." in notes and "LATER VERSION" not in notes
    assert "review the change for secrets" in call["task"] and "Never print" not in call["task"]
    assert not (w.workspace / "notes.md").exists()
    # Only the tools its capabilities name; its own limits as the step's.
    assert call["kw"]["capabilities"] == frozenset({"read_files"})
    assert call["kw"]["timeout_s"] == 300 and call["kw"]["cap"] == {"at_most": 12}
    # Read files without Edit files: its own copy of the work, never the run's working copy.
    assert call["workspace"] != w.workspace and (call["workspace"] / "app.py").is_file()
    result = next(e for e in w.events() if type(e).__name__ == "HostStep"
                  and e.node == node["id"])
    assert result.outcome == "completed"


def test_an_editing_agent_works_in_the_runs_copy_and_a_lower_step_cap_stays(tmp_path,
                                                                            monkeypatch):
    mine = custom.create({**REVIEWER, "name": "Fixer",
                          "capabilities": ["read_files", "edit_files", "run_commands"],
                          "limits": {"requests_per_call": 30}})
    data = planner.plan_to_workflow(TASK, [{
        "n": 1, "entry": "claude-code", "entry_point": "change", "does": "fix it",
        "saved_agent": {"id": mine.id, "version": 1, "name": "Fixer"}}])
    w = World(tmp_path, monkeypatch)
    nid = data["nodes"][0]["id"]
    run = {"kind": "spending_cap", "scope": "step", "step": nid,
           "settings": {"max_requests": 20}, "words": "At most 20 requests"}
    w.script = {"claude-code": lambda n: act(workspace={"app.py": "print('fixed')\n"})}
    from harness.host import modifiers as mods

    monkeypatch.setattr(mods, "of", lambda r, kind, step="": run["settings"]
                        if kind == "spending_cap" and step == nid else None)
    w.host(data).start()
    call = w.calls[0]
    assert call["workspace"] == w.workspace
    assert call["kw"]["capabilities"] == frozenset({"read_files", "edit_files", "run_commands"})
    # The step's own cap (20) is lower than the agent's (30): it stays (the lower of the two is
    # taken by the run: harness.runtime.request_limit.lowered). No time limit of its own.
    assert call["kw"]["cap"] == {"max_requests": 20, "at_most": 30} and call["kw"].get("timeout_s") is None


def test_a_deleted_agent_fails_its_step_plainly_and_nothing_runs(tmp_path, monkeypatch):
    mine = custom.create(REVIEWER)
    _rec, _used, data = _saved_and_used("Secret Spotter")
    agent_trash.trash(mine.id)
    w = World(tmp_path, monkeypatch)
    status = w.host(data).start()
    assert w.calls == [], "nothing runs for a deleted agent"
    assert status["outcome"] == "external_blocker", status
    step = next(e for e in w.events() if type(e).__name__ == "HostStep")
    assert "Your agent Secret Spotter was deleted, so its step cannot run." in step.detail


def test_the_skills_it_carries_are_given_whole_in_its_notes(monkeypatch):
    mine = custom.create(REVIEWER)
    monkeypatch.setattr(catalog_view, "skill_block",
                        lambda e, s, base=None: f"--- Skill from the catalog: {s}, from {e} ---"
                                                "\n\nSKILL TEXT")
    a = mine.model_copy(update={"skills": (custom.SkillRef(entry="pack", skill="spot"),)})
    text = saved_agents.notes(a)
    assert "Skills from Haskap's catalog that Secret Spotter carries" in text
    assert "--- Skill from the catalog: spot, from pack ---\n\nSKILL TEXT" in text
    assert saved_agents.limits(a) == (12, 300)
    assert not saved_agents.shares_copy(a, "shared")


# Claude Code's adapter gives a saved agent only the tools its capabilities name (the rest
# refused by name); without Read files it has no file tools at all.
def test_claude_code_narrows_its_tools_to_the_capabilities():
    from adapters.claude_code_adapter import runner

    tools, refused = runner.narrowed((*runner.TOOLS, "mcp__haskap-ask__ask_person"),
                                     {"read_files"})
    assert set(tools) == {"Read", "Glob", "Grep", "LS", "TodoWrite", "Agent", "Task",
                          "mcp__haskap-ask__ask_person"}
    assert {"Bash", "Edit", "Write", "MultiEdit", "NotebookEdit"} <= set(refused)
    tools, _ = runner.narrowed(runner.TOOLS, {"read_files", "edit_files", "run_commands"})
    assert {"Bash", "Edit", "Write", "Read"} <= set(tools)
    tools, refused = runner.narrowed(runner.TOOLS, set())
    assert set(tools) == {"TodoWrite", "Agent", "Task"} and "Read" in refused
    assert runner.RUNNER.narrows_to_capabilities is True


# The run never gives a saved agent's capabilities to an entry that is not a host agent, nor to a
# runner that cannot narrow its tools to them.
def test_the_run_refuses_capabilities_it_cannot_enforce(tmp_path):
    from harness.entries import run as entry_run

    with pytest.raises(entry_run.EntryRefused, match="not a host agent"):
        entry_run.run_entry("gitleaks", "scan", proxy_state=None, proxy_port=1,
                            provider="anthropic", workspace=tmp_path, outputs_dir=tmp_path,
                            scratch=tmp_path, inputs={}, connection="api_key", model="x/y",
                            checker=None, broker_path="", capabilities=frozenset())


# The format: a saved agent's turn runs on Claude Code as itself, with an id and a version.
def test_the_format_holds_a_saved_agent_to_claude_code():
    base = {"format": hw.FORMAT, "name": "x", "start": "a",
            "nodes": [{"id": "a", "type": "agent", "agent": "codex", "task": "t",
                       "saved_agent": {"id": "ca-0123456789", "version": 2}}],
            "edges": [{"from": "a", "to": "end"}]}
    with pytest.raises(hw.HostWorkflowError, match="a saved agent runs on claude-code"):
        hw.parse(base)
    base["nodes"][0].update(agent="claude-code", skills_from_workspace=["speckit-*"])
    with pytest.raises(hw.HostWorkflowError, match="carries its own skills"):
        hw.parse(base)
    for bad in ({"id": "someone", "version": 1}, {"id": "ca-0123456789", "version": 0}):
        base["nodes"][0] = {"id": "a", "type": "agent", "agent": "claude-code",
                            "saved_agent": bad}
        with pytest.raises(hw.HostWorkflowError):
            hw.parse(base)
