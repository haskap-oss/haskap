# tests/ui/test_plan_on_host.py
# Purpose: Checks the conversation box's plan flow with Haskap, on the real UI server
#   signed in as the owner (harness.ui.plan_runs over harness.haskap_agents and
#   harness.ui.host_runs), offline: a new conversation is made at once and follows its first
#   turn; the plan's start form names its catalog steps with credit, the connections every step
#   works on, what it works on, the spending limit and the approval mode; Start writes a host
#   workflow (the steps in order, Haskap's checks, the person's decision; asking for changes runs
#   them again, bounded), shown with the plan, and starts `harness host run` with the chosen
#   model, limit and project, once per request; a plan revised meanwhile, a connection a step
#   cannot use, a bad limit and a workflow that is not offered are refused with nothing started;
#   a workflow Haskap made itself for the plan is offered first and runs as made, until the plan
#   is revised; the run has the entry runs' page, which names the plan's steps and the
#   conversation; GET /api/planner says which connection Haskap runs on.
# Used by: pytest (scripts/run_tests.py collects it).
# The plan's client is stood in by the fake host sessions of tests/haskap_agents (they call
# Haskap's MCP tools over the real socket) in place of the session broker; `harness host` is
# never started (host_spawn records each argv); nothing reaches a provider.

from __future__ import annotations

import json
import time
from pathlib import Path
from types import SimpleNamespace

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
    # The plan's first step (Superpowers) has builds for Linux and macOS only: the computer is
    # one of those, so the flow is the same wherever the tests run.
    monkeypatch.setattr(install, "platform_key", lambda: "linux-x64")
    monkeypatch.setattr(host_runs, "connections_for", lambda m: [dict(c) for c in CONNS])
    project = tmp_path / "project"
    project.mkdir()
    monkeypatch.setattr(host_runs, "_project", lambda st: {"path": str(project), "name": "project"})
    monkeypatch.setattr(hosting, "connected_refs", lambda prefer="", **_kw: [CLAUDE])
    # The answers include a spending limit, asked only with a pay-per-use key connected.
    from harness.haskap_agents import planner
    monkeypatch.setattr(planner, "_key_billed", lambda: True)
    host_runs._REQUESTS.clear()
    host_runs._PROCS.clear()

    def script(*scripts):
        op, made = opener(*scripts)
        monkeypatch.setattr(broker, "session", op)
        return made

    return {"state": state, "started": started, "script": script, "project": project}


# Starts a conversation with Haskap that proposes TASK in its first turn; its session's later
# turns follow the scripts of turns given, then each further session's. Returns: its id.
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
    assert [o["id"] for o in f["works_on"]] == ["project", "empty"] and f["works_on"][0]["available"]
    # The workflow that runs the plan is shown with it: its steps in order, Haskap's checks,
    # the person's decision.
    [shown] = f["workflows"]
    assert shown["id"] == "plan" and shown["current"]
    wf = hw.parse(shown["workflow"])
    assert wf.start == "s1-superpowers" and wf.node("s2-gitleaks").inputs[0] == "s1-superpowers"
    assert wf.node("check").type == "check" and wf.node("approve").type == "person"
    assert f["max_usd"] == host_runs.DEFAULT_USD and f["approval"] and f["blockers"] == []
    assert f["task_version"] == 1 and f["runs"] == []
    from harness.entries import install

    # A step not installed blocks Start and offers its install, with its size.
    install_was = install.installed
    try:
        install.installed = lambda entry: None
        status, f2 = call(ui, "GET", f"/api/agents/c/{cid}/plan")
    finally:
        install.installed = install_was
    assert f2["blockers"][0].startswith("Superpowers isn't installed yet (")
    assert f2["blockers"][0].endswith("Install it to start.")
    assert f2["install_blockers"] == {"superpowers": 0, "gitleaks": 1}
    assert call(ui, "GET", "/api/agents/c/planner-0000000000000000/plan")[0] == 404


# A plan, a paused run and an entry's graph read the entries they name, never the whole catalog, and say what
# cannot be used.
def test_a_plan_and_a_run_read_only_the_entries_they_name(ui, world, monkeypatch):  # noqa: F811
    from harness.entries import registry
    from harness.ui import entries_routes

    every = registry.entries()
    got, bad = entries_routes.entries_of(["gpt-researcher", "superpowers", "", None, "gpt-researcher", "no-such", "custom-none"])
    assert got == {i: every[i] for i in ("gpt-researcher", "superpowers")} and list(bad) == ["custom-none"]
    load = registry._checkout_one

    def odd(i):
        if i == "marp":
            raise ValueError("odd")
        return load(i)

    monkeypatch.setattr(registry, "_checkout_one", odd)
    assert entries_routes.entries_of(["marp"]) == ({}, {"marp": "odd"})
    monkeypatch.setattr(registry, "entries", lambda base=None: pytest.fail("the whole catalog was read"))
    status, form = call(ui, "GET", f"/api/agents/c/{_planned(ui, world)}/plan")
    assert status == 200 and [s["entry"] for s in form["steps"]] == ["superpowers", "gitleaks"]
    assert host_runs.resume_compute([{"entry": "gpt-researcher"}, {"entry": "no-such"}])[0]["id"] == "local"
    assert host_runs.resume_compute([{"entry": "no-such"}]) == []
    assert entries_routes.graph_page("no-such")[0] == 404 and entries_routes.graph_page("gpt-researcher")[0] == 200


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
    # (Haskap drives it live: harness.haskap_agents.driving.)
    assert "--live" in argv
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
    assert page["plan"] == {"conversation": cid, "task_version": 1, "workflow": "plan",
                            "title": "Fix the login bug"}
    started = json.loads((world["state"].host_runs_root / ".ui" / rid / "started.json").read_text(encoding="utf-8"))
    assert started["plan"]["conversation"] == cid and started["request_id"] == "start-1"
    # A project that has no test command: none is given, as before.
    assert not any(a.startswith("--test-command") for a in argv)
    assert "test_command" not in started


# Driving is no Experiment: with them off, a run is driven all the same.
@pytest.mark.experiments_off
def test_a_run_is_driven_with_the_experiments_off(ui, world, monkeypatch):  # noqa: F811
    from harness import experiments

    monkeypatch.setattr(experiments, "on", lambda: False)
    cid = _planned(ui, world)
    st, out = call(ui, "POST", f"/api/agents/c/{cid}/start", {"task_version": 1, "works_on": "project"})
    assert st == 202, out
    assert "--live" in world["started"][0]


# Starting the same plan again (another request id, or two requests at once) starts no second
# run while the first one has not ended: the start returns that run.
def test_starting_the_same_plan_twice_starts_one_run(ui, world):  # noqa: F811
    import threading

    cid = _planned(ui, world)
    body = {"task_version": 1, "workflow": "plan", "model": CLAUDE, "works_on": "project",
            "max_usd": "2"}
    status, first = call(ui, "POST", f"/api/agents/c/{cid}/start", {**body, "request_id": "a"})
    assert status == 202, first
    again = call(ui, "POST", f"/api/agents/c/{cid}/start", {**body, "request_id": "b"})
    assert again == (202, {"run_id": first["run_id"], "repeated": True})
    assert len(world["started"]) == 1
    # A fresh plan version, two threads at once with different request ids.
    cid2 = _planned(ui, world)
    got: list = []
    gate = threading.Barrier(2)

    def go(n):
        gate.wait()
        got.append(plan_runs.start(world["state"], cid2, {**body, "request_id": f"t{n}"}))

    threads = [threading.Thread(target=go, args=(n,)) for n in range(2)]
    [t.start() for t in threads]
    [t.join() for t in threads]
    assert [c for c, _ in got] == [202, 202], got
    assert len({o["run_id"] for _, o in got}) == 1
    assert len(world["started"]) == 2    # one for each conversation
    assert len(call(ui, "GET", f"/api/agents/c/{cid2}")[1]["runs"]) == 1


# Start gives the run the test command the project has, as `harness run --test-command` was
# given it: the runner its files name, else the one chosen with it; the host reads it as the
# run's tests (what Haskap's checks run), and a "tests must pass" modifier that names its own
# command is the one used.
def test_start_gives_the_run_the_projects_test_command(ui, world, monkeypatch):  # noqa: F811
    from harness.cli import build_parser
    from harness.host import modifiers

    state = world["state"]
    (world["project"] / "pytest.ini").write_text("[pytest]\n", encoding="utf-8")
    cid = _planned(ui, world)
    body = {"task_version": 1, "workflow": "plan", "model": CLAUDE, "works_on": "project",
            "max_usd": "2"}
    status, out = call(ui, "POST", f"/api/agents/c/{cid}/start", {**body, "request_id": "t-1"})
    assert status == 202, out
    argv = world["started"][-1]
    assert _arg(argv, "--test-command") == state.config.test_command
    args = build_parser().parse_args(argv[argv.index("harness.cli") + 1:])
    assert args.test_command == state.config.test_command and args.repo == str(world["project"])
    started = json.loads((state.host_runs_root / ".ui" / out["run_id"] / "started.json")
                         .read_text(encoding="utf-8"))
    assert started["test_command"] == state.config.test_command
    # The command chosen with the project (the project picker's), when it is this window's.
    monkeypatch.setattr(state, "target_override", world["project"])
    monkeypatch.setattr(state, "test_command_override", "make check -- --fast")
    # (The first run counted as ended, so this start is a new run.)
    monkeypatch.setattr(plan_runs, "_live_run_of_plan", lambda *a: "")
    status, out = call(ui, "POST", f"/api/agents/c/{cid}/start", {**body, "request_id": "t-2"})
    assert status == 202, out
    argv = world["started"][-1]
    # Bound to its flag: a command that starts with a dash is never read as an option.
    assert "--test-command=make check -- --fast" in argv
    assert build_parser().parse_args(argv[argv.index("harness.cli") + 1:]).test_command == \
        "make check -- --fast"
    # The host makes it the run's tests; a "tests must pass" modifier's own command wins, and
    # one that names none keeps the project's.
    run = SimpleNamespace(tests="make check", fail_to_pass=(), modifiers=[
        {"kind": "tests_must_pass", "step": "", "settings": {"command": "", "fail_to_pass": ["t::x"]}}])
    modifiers.apply_to_run(run)
    assert run.tests == "make check" and run.fail_to_pass == ("t::x",)
    run.modifiers = [{"kind": "tests_must_pass", "step": "",
                      "settings": {"command": "pytest -q tests/a", "fail_to_pass": []}}]
    modifiers.apply_to_run(run)
    assert run.tests == "pytest -q tests/a"


# A project the window has no command for, whose files name no runner: nothing is given.
def test_a_project_with_no_test_command_is_started_as_before(ui, world, monkeypatch):  # noqa: F811
    (world["project"] / "README.md").write_text("notes\n", encoding="utf-8")
    (world["project"] / "main.rs").write_text("fn main() {}\n", encoding="utf-8")
    assert host_runs.project_test_command(world["state"], str(world["project"])) == ""
    cid = _planned(ui, world)
    status, out = call(ui, "POST", f"/api/agents/c/{cid}/start",
                       {"task_version": 1, "workflow": "plan", "model": CLAUDE,
                        "works_on": "project", "max_usd": "2", "request_id": "t-none"})
    assert status == 202, out
    assert not any(a.startswith("--test-command") for a in world["started"][-1])


# Haskap's questions set the run up: the plan says it in one line with the modifiers for this
# run, and Start sends only the version read (no model, place or limit from the card); the
# modifiers go to the host with the run, never into its workflow.
def test_the_answers_set_up_the_run_and_its_modifiers(ui, world):  # noqa: F811
    survey = {"questions": [
        {"question": "Which model?", "sets": "model", "options": [
            {"label": "Claude Haiku 5.5", "value": CLAUDE}, {"label": "GPT", "value": "x/y"}]},
        {"question": "A limit?", "sets": "max_usd", "options": [{"label": "$3", "value": "3"},
                                                                {"label": "$9", "value": "9"}]},
        {"question": "Remember?", "sets": "memory", "options": [{"label": "Yes", "value": "on"},
                                                                {"label": "No", "value": "off"}]}]}
    world["script"]([[("call", "ask_questions", survey), ("text", "Questions.")],
                     [("call", "propose_task", TASK), ("text", "Proposed.")]])
    status, r = call(ui, "POST", "/api/agents/planner",
                     {"request": "Fix my login bug", "connection": CLAUDE, "request_id": "rq-setup"})
    cid = r["id"]
    _until(ui, f"/api/agents/c/{cid}", lambda v: v.get("surveys") and not v["speaking"])
    assert call(ui, "POST", f"/api/agents/c/{cid}/survey", {"answers": [
        {"choice": 0}, {"choice": 0}, {"choice": 0}]})[0] == 202
    _until(ui, f"/api/agents/c/{cid}", lambda v: v.get("task") and not v["speaking"])
    # Spread models is the plan card's own switch, off until the person turns it on (not a
    # question; the composer has no Spread switch or route, and the agents have none of their own).
    assert call(ui, "POST", "/api/composer/spread", {"conversation": cid, "on": True})[0] == 404
    assert call(ui, "POST", "/api/agents/spread", {"on": True})[0] == 404
    form = call(ui, "GET", f"/api/agents/c/{cid}/plan")[1]
    assert form["chips"] == ["Project memory"] and form["modifiers"] == []
    assert form["spread"]["on"] is False and "Haiku" in form["spread"]["model"], form["spread"]
    for wrong in ({"version": 1}, {"version": 1, "on": "yes"}, {"on": True}, {"version": 9, "on": True}):
        assert call(ui, "POST", f"/api/agents/c/{cid}/spread", wrong)[0] == 400, wrong
    status, got = call(ui, "POST", f"/api/agents/c/{cid}/spread", {"version": 1, "on": True})
    assert status == 200 and got["task"]["version"] == 1, got
    form = call(ui, "GET", f"/api/agents/c/{cid}/plan")[1]
    assert form["spread"]["on"] is True
    assert form["setup"]["model"] == CLAUDE and form["setup"]["max_usd"] == 3.0
    assert set(form["setup"]["from_answers"]) == {"model", "max_usd", "memory"}
    # The answered limit is kept (max_usd above, --max-usd below), but a model on a plan cannot
    # spend money, so the line names no dollar figure (host_runs.may_spend, 27c5ec05).
    assert form["setup_line"].endswith("works on a copy of your project · from your answers")
    assert "$" not in form["setup_line"]
    assert form["setup_line"].startswith("claude-haiku-5-5 on Claude")
    assert form["chips"] == ["Spread models", "Project memory"]
    status, out = call(ui, "POST", f"/api/agents/c/{cid}/start",
                       {"task_version": 1, "request_id": "start-setup"})
    assert status == 202, out
    argv = world["started"][-1]
    assert _arg(argv, "--model") == CLAUDE and _arg(argv, "--max-usd") == "3"
    assert json.loads(_arg(argv, "--modifiers")) == [
        {"kind": "spread_reviewers", "settings": {"models": []}}]
    wf = json.loads(Path(argv[argv.index("run") + 1]).read_text(encoding="utf-8"))
    assert "modifiers" not in json.dumps(wf)


# "New empty project" in the setup answers makes a new git project of Haskap's and runs there,
# never in the conversation's own project.
def test_new_empty_project_runs_in_a_fresh_project_not_the_conversations(ui, world, monkeypatch, tmp_path):  # noqa: F811
    import subprocess

    state = world["state"]
    projects = tmp_path / "haskap-projects"
    monkeypatch.setattr(type(state.config), "resolved_project_root", property(lambda self: projects))
    world["script"]([[("call", "propose_task", {**TASK, "works_on": "empty"}), ("text", "Proposed.")]])
    status, r = call(ui, "POST", "/api/agents/planner",
                     {"request": "Make a login page, in a new project of its own", "connection": CLAUDE,
                      "request_id": "rq-empty"})
    cid = r["id"]
    _until(ui, f"/api/agents/c/{cid}", lambda v: v.get("task") and not v["speaking"])
    form = call(ui, "GET", f"/api/agents/c/{cid}/plan")[1]
    assert form["setup"]["works_on"] == "empty" and "works_on" in form["setup"]["from_answers"]
    status, out = call(ui, "POST", f"/api/agents/c/{cid}/start",
                       {"task_version": 1, "model": CLAUDE, "request_id": "start-empty"})
    assert status == 202, out
    repo = Path(_arg(world["started"][-1], "--repo"))
    assert repo != world["project"] and repo.parent == projects and repo.is_dir()
    assert (repo / ".git").exists() and not any(world["project"].iterdir())
    files = subprocess.run(["git", "-C", str(repo), "ls-files"], capture_output=True, text=True, check=False).stdout
    assert "README.md" in files and "snake" not in files
    # Started again while that run has not ended: the same run, and no other new project.
    before = len(world["started"])
    status, out = call(ui, "POST", f"/api/agents/c/{cid}/start",
                       {"task_version": 1, "model": CLAUDE, "request_id": "start-empty-2"})
    assert status == 202, out
    assert len(world["started"]) == before


# Refusals start nothing: a plan revised since it was read, a connection a step cannot use, a
# limit out of bounds (what is not given is what Haskap's questions set up), what it works on not offered, documents for a plan that takes
# none.
def test_refusals_start_nothing(ui, world):  # noqa: F811
    cid = _planned(ui, world, [("call", "propose_task", REVISED), ("text", "Smaller.")])
    good = {"task_version": 1, "model": CLAUDE, "works_on": "project", "max_usd": "2"}
    for change, code, words in [({"task_version": 2}, 409, "changed since you read it"),
                                ({"model": "chatgpt/gpt-5.6"}, 400, "does not work on ChatGPT"),
                                ({"max_usd": "5000"}, 400, "at most $1000"),
                                ({"works_on": "nothing"}, 400, "Choose what it works on"),
                                ({"works_on": "project", "documents": ["att-1"]}, 400,
                                 "only given when it works on documents"),
                                ({"workflow": "designer-0000000000000000"}, 400, "Choose the plan"),
                                ({"workflow": "haskap"}, 400, "Choose the plan")]:
        status, out = call(ui, "POST", f"/api/agents/c/{cid}/start", {**good, **change})
        assert status == code and words in out["error"], (change, out)
    assert world["started"] == []
    # The revised plan is version 2: Start with the version read before is refused.
    assert call(ui, "POST", f"/api/agents/c/{cid}/say", {"text": "make it smaller"})[0] == 202
    _until(ui, f"/api/agents/c/{cid}", lambda v: v["task"]["version"] == 2 and not v["speaking"])
    status, out = call(ui, "POST", f"/api/agents/c/{cid}/start", good)
    assert status == 409 and out["kind"] == "stale"
    assert world["started"] == []


# A workflow of Haskap's own: the plan's steps with a bounded loop (build, then scan until it
# passes, at most twice), Haskap's checks and the person's decision.
OWN = {"format": "haskap-host/1", "name": "Build and scan until clean", "start": "build",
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


# A workflow Haskap made itself for this version of the plan is offered first, beside the plan's
# steps in order, and runs as made; once the plan is revised it is no longer offered, and asking
# for it is refused.
def test_haskaps_own_workflow_for_the_plan_runs_as_made(ui, world):  # noqa: F811
    cid = _planned(ui, world,
                   [("call", "propose_workflow", {"workflow": OWN, "notes": "Scan until clean."}),
                    ("text", "Made a workflow.")],
                   [("call", "propose_task", REVISED), ("text", "Smaller.")])
    assert call(ui, "POST", f"/api/agents/c/{cid}/say", {"text": "loop until the scan is clean"})[0] == 202
    v = _until(ui, f"/api/agents/c/{cid}",
               lambda v: v.get("workflow_from") == "haskap" and not v["speaking"])
    f = call(ui, "GET", f"/api/agents/c/{cid}/plan")[1]
    assert [w["id"] for w in f["workflows"]] == ["haskap", "plan"]
    own = f["workflows"][0]
    assert own["current"] and own["name"] == "Haskap's workflow: Build and scan until clean"
    assert own["text"] == "Scan until clean." and own["workflow"] == v["workflow"]
    body = {"task_version": 1, "workflow": "haskap", "model": CLAUDE, "works_on": "project",
            "max_usd": "3", "request_id": "start-d"}
    status, out = call(ui, "POST", f"/api/agents/c/{cid}/start", body)
    assert status == 202, out
    argv = world["started"][-1]
    ran = json.loads(Path(argv[argv.index("run") + 1]).read_text(encoding="utf-8"))
    assert ran == v["workflow"]
    assert call(ui, "POST", f"/api/agents/c/{cid}/say", {"text": "make it smaller"})[0] == 202
    _until(ui, f"/api/agents/c/{cid}", lambda v: v["task"]["version"] == 2 and not v["speaking"])
    f = call(ui, "GET", f"/api/agents/c/{cid}/plan")[1]
    assert [w["id"] for w in f["workflows"]] == ["plan"]
    status, out = call(ui, "POST", f"/api/agents/c/{cid}/start",
                       {**body, "task_version": 2, "request_id": "start-d2"})
    assert status == 400 and "Haskap's own workflow" in out["error"]
    assert len(world["started"]) == 1


# Which connection a new conversation with Haskap runs on: Haskap's model, on a plan or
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
