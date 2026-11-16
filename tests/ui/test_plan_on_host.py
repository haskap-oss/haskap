# tests/ui/test_plan_on_host.py
# Purpose: Checks the conversation box's plan flow on the new Task Planner, on the real UI server
#   signed in as the owner (harness.ui.plan_runs over harness.haskap_agents and
#   harness.ui.host_runs), offline: a new conversation is made at once and follows its first
#   turn; the plan's start form names its catalog steps with credit, the connections every step
#   works on, what it works on, the spending limit and the approval mode; Start writes a host
#   workflow (the steps in order, Haskap's checks, the person's decision; asking for changes runs
#   them again, bounded) and starts `harness host run` with the chosen model, limit and project,
#   once per request; a plan revised meanwhile, a connection a step cannot use, a bad limit and a
#   stale Designer workflow are refused with nothing started; a Designer workflow made from the
#   plan runs as designed; the run has the entry runs' page, which names the plan's steps and the
#   conversation; GET /api/planner says which connection the new planner runs on (none on an API
#   key, where today's planner still answers).
# Used by: pytest (scripts/run_tests.py collects it).
# The plan's client is stood in by the fake host sessions of tests/haskap_agents (they call
# Haskap's MCP tools over the real socket) in place of the session broker; `harness host` is
# never started (host_spawn records each argv); nothing reaches a provider.

from __future__ import annotations

import json
import time
from pathlib import Path

import pytest

from harness.haskap_agents import hosting
from harness.host import workflow as hw
from harness.ui import host_runs, plan_runs
from tests.haskap_agents.test_haskap_agents import CLAUDE, TASK, opener
from tests.ui.test_catalog_and_results import call, ui  # noqa: F401 - the fixture

CONNS = [{"ref": CLAUDE, "route": "claude-code", "route_name": "Claude", "model": "claude-haiku-5-5",
          "connection": "claude_sub", "connection_name": "Claude plan", "works": True, "why": ""},
         {"ref": "chatgpt/gpt-5.6", "route": "chatgpt", "route_name": "ChatGPT", "model": "gpt-5.6",
          "connection": "chatgpt_sub", "connection_name": "ChatGPT plan", "works": False,
          "why": "not this one"}]
REVISED = {**TASK, "title": "Fix the login bug, smaller"}


# A process stand-in: what host_spawn returned (never a real process).
class _Proc:
    pid = 999999

    def __init__(self, argv):
        self.argv = argv

    def poll(self):
        return 0


# Waits until GET path answers 200 with fn(body) true. Returns: the body.
def _until(u, path, fn, timeout=30.0):
    deadline = time.time() + timeout
    while True:
        status, body = call(u, "GET", path)
        if status == 200 and fn(body):
            return body
        assert time.time() < deadline, {k: body.get(k) for k in ("error", "messages", "speaking", "state")}
        time.sleep(0.05)


# The server with entries installed, connections, a project, the fake plan sessions and a
# host_spawn that records each argv. Returns: {"state", "started" (argvs), "script" (puts the
# fake sessions' scripts in place)}.
@pytest.fixture
def world(ui, monkeypatch, tmp_path):  # noqa: F811 - the fixture
    from harness.entries import install
    from harness.runtime import child_reaper
    from harness.subscription import broker

    state = ui["state"]
    state.host_runs_root = tmp_path / "host-runs"
    started: list[list[str]] = []
    state.host_spawn = lambda argv, **kw: (started.append(list(argv)), _Proc(argv))[1]
    monkeypatch.setattr(child_reaper, "watch", lambda proc: None)
    monkeypatch.setattr(install, "installed", lambda entry: tmp_path)
    monkeypatch.setattr(host_runs, "connections_for", lambda m: [dict(c) for c in CONNS])
    project = tmp_path / "project"
    project.mkdir()
    monkeypatch.setattr(host_runs, "_project", lambda st: {"path": str(project), "name": "project"})
    monkeypatch.setattr(hosting, "connected_refs", lambda prefer="", **_kw: [CLAUDE])
    host_runs._REQUESTS.clear()
    host_runs._PROCS.clear()

    def script(*scripts):
        op, made = opener(*scripts)
        monkeypatch.setattr(broker, "session", op)
        return made

    return {"state": state, "started": started, "script": script, "project": project}


# Starts a planner conversation that proposes TASK in its first turn; its session's later turns
# follow the scripts of turns given, then each further session's (the Designer's). Returns: its id.
def _planned(u, world, *later, more=()) -> str:
    world["script"]([[("call", "propose_task", TASK), ("text", "Proposed.")], *later], *more)
    status, r = call(u, "POST", "/api/agents/planner",
                     {"request": "Fix my login bug", "connection": CLAUDE, "request_id": f"rq-{time.time_ns()}"})
    assert status == 202 and r["id"].startswith("planner-") and r["job"], r
    _until(u, f"/api/agents/c/{r['id']}", lambda v: v.get("task") and not v["speaking"])
    return r["id"]


# Returns: The value of flag in argv: bound to it (flag=value), else the argument after it.
def _arg(argv: list[str], flag: str) -> str:
    bound = [a for a in argv if a.startswith(flag + "=")]
    return bound[0][len(flag) + 1:] if bound else argv[argv.index(flag) + 1]


# A new conversation is named at once and reads as speaking until its first turn ends; the same
# request again makes no second conversation.
def test_a_new_conversation_is_named_at_once_and_followed(ui, world):  # noqa: F811
    world["script"]([[("call", "propose_task", TASK), ("text", "Proposed.")]])
    status, r = call(ui, "POST", "/api/agents/planner",
                     {"request": "Fix my login bug", "connection": CLAUDE, "request_id": "rq-a"})
    assert status == 202 and r["id"].startswith("planner-")
    again = call(ui, "POST", "/api/agents/planner",
                 {"request": "Fix my login bug", "connection": CLAUDE, "request_id": "rq-a"})
    assert again[0] == 202 and again[1]["id"] == r["id"] and again[1]["repeated"]
    v = _until(ui, f"/api/agents/c/{r['id']}", lambda v: not v["speaking"])
    assert v["task"]["title"] == "Fix the login bug" and v["runs"] == []
    job = _until(ui, "/api/agents/job/" + r["job"], lambda j: j["state"] != "running")
    assert job == {**job, "state": "done", "id": r["id"]}
    # A connection nothing can host it on: refused before anything is made.
    status, out = call(ui, "POST", "/api/agents/planner",
                       {"request": "x", "connection": "nosuch/model"})
    assert status == 400 and out["kind"] == "host_unavailable"


# The start form: each step's entry with its credit and install state, the connections every
# step that calls a model works on (the planner's own first), what it works on, the plan's own
# workflow, the limit and the approval mode; nothing blocks it.
def test_the_start_form_names_the_plans_entries_and_controls(ui, world):  # noqa: F811
    cid = _planned(ui, world)
    assert call(ui, "GET", f"/api/agents/c/{cid}/plan", session=False)[0] == 401
    status, f = call(ui, "GET", f"/api/agents/c/{cid}/plan")
    assert status == 200, f
    assert [s["entry"] for s in f["steps"]] == ["superpowers", "gitleaks"]
    assert f["steps"][0]["credit"]["repo"].startswith("https://github.com/")
    assert f["steps"][0]["code"] and not f["steps"][1]["code"] and f["steps"][1]["needs_model"] is False
    assert f["needs_model"] and f["model"] == CLAUDE
    assert [(c["ref"], c["works"]) for c in f["connections"]] == [(CLAUDE, True), ("chatgpt/gpt-5.6", False)]
    assert [o["id"] for o in f["works_on"]] == ["project"] and f["works_on"][0]["available"]
    assert [w["id"] for w in f["workflows"]] == ["plan"]
    assert f["max_usd"] == host_runs.DEFAULT_USD and f["approval"] and f["blockers"] == []
    assert f["task_version"] == 1 and f["runs"] == []
    from harness.entries import install

    # A step not installed blocks Start and says how to install it.
    install_was = install.installed
    try:
        install.installed = lambda entry: None
        status, f2 = call(ui, "GET", f"/api/agents/c/{cid}/plan")
    finally:
        install.installed = install_was
    assert "harness entries install superpowers" in f2["blockers"][0]
    assert call(ui, "GET", "/api/agents/c/planner-0000000000000000/plan")[0] == 404


# Start runs the plan on the host: a workflow of its steps in order, Haskap's checks (of a code
# change, on the project), then the person's decision, with a bounded way back for changes;
# `harness host run` with the chosen model, limit, run id and project; the run recorded on the
# conversation and given the entry runs' page, naming the steps and the conversation. The same
# request again starts nothing new.
def test_start_runs_the_plan_on_the_host(ui, world):  # noqa: F811
    cid = _planned(ui, world)
    body = {"task_version": 1, "workflow": "plan", "model": CLAUDE, "works_on": "project",
            "max_usd": "2", "request_id": "start-1"}
    status, out = call(ui, "POST", f"/api/agents/c/{cid}/start", body)
    assert status == 202, out
    rid = out["run_id"]
    assert call(ui, "POST", f"/api/agents/c/{cid}/start", body) == (202, {"run_id": rid,
                                                                          "repeated": True})
    assert len(world["started"]) == 1
    argv = world["started"][0]
    assert argv[argv.index("harness.cli") + 1:argv.index("harness.cli") + 3] == ["host", "run"]
    assert _arg(argv, "--model") == CLAUDE and _arg(argv, "--max-usd") == "2"
    assert _arg(argv, "--run-id") == rid and _arg(argv, "--repo") == str(world["project"])
    assert _arg(argv, "--goal") == "Fix the login bug"
    wf = hw.load(Path(argv[argv.index("run") + 1]))
    assert [n.type for n in wf.nodes] == ["entry", "entry", "check", "person", "end", "end", "end"]
    first, second = wf.nodes[0], wf.nodes[1]
    assert (first.entry, first.entry_point, first.workspace) == ("superpowers", "plan-and-build", "shared")
    assert second.entry == "gitleaks" and second.inputs == [first.id, "approve"]
    assert "Users can log in again" in first.task and "the login test passes" in first.task
    assert wf.node("check").kinds == ["files"] and wf.node("check").of == [first.id, second.id]
    assert "the fix needs a schema change" in wf.node("approve").question
    back = [e for e in wf.edges_from("approve") if e.to == first.id]
    assert back and back[0].when == ["revise"] and back[0].max == host_runs.REVISIONS
    assert [e.to for e in wf.edges_from(first.id)] == [second.id, "blocked"]
    # Recorded on the conversation, and shown on the start form.
    v = call(ui, "GET", f"/api/agents/c/{cid}")[1]
    assert [(r["run_id"], r["task_version"], r["connection"], r["max_usd"]) for r in v["runs"]] == [
        (rid, 1, CLAUDE, 2.0)]
    assert call(ui, "GET", f"/api/agents/c/{cid}/plan")[1]["runs"][0]["run_id"] == rid
    # The entry runs' page: not started yet (the stand-in process ran nothing), its steps, its plan.
    status, page = call(ui, "GET", f"/api/entry-runs/{rid}")
    assert status == 200 and page["state"] in ("starting", "not_started")
    assert [s["entry"] for s in page["steps"]] == ["superpowers", "gitleaks"]
    assert page["plan"] == {"conversation": cid, "task_version": 1, "workflow": "plan"}
    started = json.loads((world["state"].host_runs_root / ".ui" / rid / "started.json").read_text())
    assert started["plan"]["conversation"] == cid and started["request_id"] == "start-1"


# Refusals start nothing: a plan revised since it was read, a connection a step cannot use, none
# given, a limit out of bounds, what it works on not offered, documents for a plan that takes
# none.
def test_refusals_start_nothing(ui, world):  # noqa: F811
    cid = _planned(ui, world, [("call", "propose_task", REVISED), ("text", "Smaller.")])
    good = {"task_version": 1, "model": CLAUDE, "works_on": "project", "max_usd": "2"}
    for change, code, words in [({"task_version": 2}, 409, "changed since you read it"),
                                ({"model": "chatgpt/gpt-5.6"}, 400, "does not work on ChatGPT"),
                                ({"model": ""}, 400, "Choose one of your connections"),
                                ({"max_usd": "5000"}, 400, "at most $1000"),
                                ({"works_on": "nothing"}, 400, "Choose what it works on"),
                                ({"works_on": "project", "documents": ["att-1"]}, 400,
                                 "only given when it works on documents"),
                                ({"workflow": "designer-0000000000000000"}, 400, "Choose the plan")]:
        status, out = call(ui, "POST", f"/api/agents/c/{cid}/start", {**good, **change})
        assert status == code and words in out["error"], (change, out)
    assert world["started"] == []
    # The revised plan is version 2: Start with the version read before is refused.
    assert call(ui, "POST", f"/api/agents/c/{cid}/say", {"text": "make it smaller"})[0] == 202
    _until(ui, f"/api/agents/c/{cid}", lambda v: v["task"]["version"] == 2 and not v["speaking"])
    status, out = call(ui, "POST", f"/api/agents/c/{cid}/start", good)
    assert status == 409 and out["kind"] == "stale"
    assert world["started"] == []


# A Designer workflow made from this version of the plan can be chosen and runs as designed; once
# the plan is revised, it is offered as made from an earlier version and refused.
def test_a_designer_workflow_from_the_plan_runs_as_designed(ui, world):  # noqa: F811
    cid = _planned(ui, world, [("call", "propose_task", REVISED), ("text", "Smaller.")], more=([[("text", "The draft is fine.")]],))
    status, r = call(ui, "POST", "/api/agents/designer", {"planner": cid})
    assert status == 202
    job = _until(ui, "/api/agents/job/" + r["job"], lambda j: j["state"] != "running")
    did = job["id"]
    assert did.startswith("designer-"), job
    f = call(ui, "GET", f"/api/agents/c/{cid}/plan")[1]
    design = next(w for w in f["workflows"] if w["id"] == did)
    assert design["current"] and design["name"].startswith("Designer: ")
    body = {"task_version": 1, "workflow": did, "model": CLAUDE, "works_on": "project",
            "max_usd": "3", "request_id": "start-d"}
    status, out = call(ui, "POST", f"/api/agents/c/{cid}/start", body)
    assert status == 202, out
    argv = world["started"][-1]
    ran = json.loads(Path(argv[argv.index("run") + 1]).read_text())
    assert ran == call(ui, "GET", f"/api/agents/c/{did}")[1]["workflow"]
    assert call(ui, "POST", f"/api/agents/c/{cid}/say", {"text": "make it smaller"})[0] == 202
    _until(ui, f"/api/agents/c/{cid}", lambda v: v["task"]["version"] == 2 and not v["speaking"])
    f = call(ui, "GET", f"/api/agents/c/{cid}/plan")[1]
    assert not next(w for w in f["workflows"] if w["id"] == did)["current"]
    status, out = call(ui, "POST", f"/api/agents/c/{cid}/start",
                       {**body, "task_version": 2, "request_id": "start-d2"})
    assert status == 409 and "earlier version" in out["error"]
    assert len(world["started"]) == 1


# Which connection a new conversation's planner runs on: the Task Planner's model, on a plan or
# (through Haskap's proxy) on an API key; none, with why, when it cannot host there or there is
# no model, and then nothing is sent.
def test_the_planner_runs_on_the_task_planners_model(ui, monkeypatch):  # noqa: F811
    from harness.haskap_agents import gateway

    assert plan_runs.catalog_connection({"route": "claude-code", "model": "anthropic/claude-haiku-5-5"}) == {
        "connection": CLAUDE, "why": ""}
    monkeypatch.setattr(gateway, "refusal", lambda route: "")
    api = plan_runs.catalog_connection({"route": "anthropic", "model": "anthropic/claude-opus-5"})
    assert api == {"connection": "anthropic/claude-opus-5", "why": ""}
    monkeypatch.setattr(gateway, "refusal", lambda route: "Claude Code is not installed")
    api = plan_runs.catalog_connection({"route": "anthropic", "model": "anthropic/claude-opus-5"})
    assert api["connection"] == "" and "not installed" in api["why"]
    assert plan_runs.catalog_connection(None)["connection"] == ""
    status, opts = call(ui, "GET", "/api/planner")
    assert status == 200 and set(opts["catalog"]) == {"connection", "why"}
