# tests/ui/test_library_plan_inputs.py
# Purpose: Checks Library items handed to a plan's run on the real UI server signed in as the
#   owner, offline (harness.ui.agents_routes, harness.ui.plan_runs, harness.record.
#   library_inputs): items sent with a message are held by the conversation (said there); the
#   plan's start form says which steps take each and draws it in their Takes; Start copies each
#   into the run's folder read-only and writes it on the steps that take it, recorded on the
#   conversation and in its ledger; an item no step takes is said plainly before the run starts
#   and Start waits until it is removed; a gone item is refused when it is sent; the Library page
#   lists each item's kind.
# Used by: pytest (scripts/run_tests.py collects it).
# The plan's client is the fake host sessions of tests/haskap_agents; `harness host` is never
# started (host_spawn records each argv); nothing reaches a provider.

from __future__ import annotations

import json
import stat
import time

from harness.haskap_agents import ledger
from harness.record import artifacts
from harness.ui import host_runs
from tests.haskap_agents.test_haskap_agents import CLAUDE, TASK
from tests.ui.test_catalog_and_results import call, ui  # noqa: F401 - the fixture
from tests.ui.test_plan_on_host import _until, world  # noqa: F401 - the fixture

PDF = b"%PDF-1.4\n% the weekly report\n%%EOF\n"
# A plan whose first step takes documents (a files input), then a check.
TRANSLATE = {**TASK, "title": "Translate the report", "goal": "The report in French",
             "plan": [{"entry": "pdf-math-translate", "entry_point": "translate",
                       "does": "translate the report into French"},
                      {"entry": "gitleaks", "entry_point": "scan", "does": "check for secrets",
                       "uses": [1]}],
             "alternatives": []}


# A plan whose one step is a scanner of the working copy: it reads no file it is given.
SCAN_ONLY = {**TASK, "title": "Check for secrets", "goal": "No secrets in the code",
             "plan": [{"entry": "gitleaks", "entry_point": "scan", "does": "check for secrets"}],
             "alternatives": []}
# A plan whose one step is a coding agent (Claude Code's skill pack): it reads the files.
BUILD = {**TASK, "plan": [{"entry": "superpowers", "does": "plan and build the fix"}],
         "alternatives": []}


# Puts run outputs in the window's runs folder: the Library's items. Returns: {name: id}.
def _library(state, files: dict) -> dict:
    run_dir = state.runs_root / "run-lib"
    (run_dir / "rec").mkdir(parents=True, exist_ok=True)
    for name, data in files.items():
        (run_dir / "rec" / name).write_bytes(data)
        artifacts.record(run_dir, name=name, kind="files", step="build", store=f"rec/{name}")
    _status, out = call_items(state)
    return {i["name"]: i["id"] for i in out["items"]}


def call_items(state):
    from harness.ui import library_view

    return 200, library_view.answer(state)


# Starts a conversation with Haskap whose first message carries Library items ``ids``; Haskap
# proposes ``task``. Returns: its id.
def _planned(u, world, task, ids) -> str:  # noqa: F811
    world["script"]([[("call", "propose_task", task), ("text", "Proposed.")]])
    status, r = call(u, "POST", "/api/agents/planner",
                     {"request": "Do it with my report", "connection": CLAUDE,
                      "request_id": f"rq-{time.time_ns()}", "library": ids})
    assert status == 202, r
    _until(u, f"/api/agents/c/{r['id']}", lambda v: v.get("task") and not v["speaking"])
    return r["id"]


def test_a_library_item_goes_to_the_steps_that_take_it_read_only(ui, world):  # noqa: F811
    state = world["state"]
    ids = _library(state, {"weekly-report.pdf": PDF})
    _status, page = call_items(state)
    assert page["items"][0]["input_kind"] == "pdf" and page["items"][0]["input_kind_name"] == "PDF"
    cid = _planned(ui, world, TRANSLATE, [ids["weekly-report.pdf"]])
    v = call(ui, "GET", f"/api/agents/c/{cid}")[1]
    assert [x["name"] for x in v["library"]] == ["weekly-report.pdf"] and v["library"][0]["by"] == "person"
    assert any(m["who"] == "system" and m["text"] == "Added from your Library: weekly-report.pdf"
               for m in v["messages"])
    status, f = call(ui, "GET", f"/api/agents/c/{cid}/plan")
    assert status == 200, f
    assert f["library"] == [{**f["library"][0], "steps": [1], "taken": True}], f["library"]
    assert not any("Nothing in this plan" in b for b in f["blockers"]), f["blockers"]
    # Its step's Takes names it, on the graph shown with the plan.
    graph = next(w["graph"] for w in f["workflows"] if w["id"] == "plan")
    takes = [t for n in graph["nodes"] for t in n.get("takes") or []]
    assert takes == ["weekly-report.pdf from your Library"], takes
    status, out = call(ui, "POST", f"/api/agents/c/{cid}/start",
                       {"task_version": f["task_version"], "request_id": "rq-lib-start",
                        "works_on": "nothing"})
    assert status == 202, out
    rid = out["run_id"]
    ui_dir = host_runs._ui_dir(state, rid)
    copy = ui_dir / "library" / ids["weekly-report.pdf"] / "weekly-report.pdf"
    assert copy.read_bytes() == PDF and stat.S_IMODE(copy.stat().st_mode) == 0o444
    wf = json.loads((ui_dir / "workflow.json").read_text())
    given = {n["id"]: n.get("library") for n in wf["nodes"]}
    first = next(n for n in wf["nodes"] if n.get("entry") == "pdf-math-translate")
    assert first["library"] == [{"item": ids["weekly-report.pdf"], "name": "weekly-report.pdf",
                                 "kind": "pdf", "port": "documents"}], given
    assert sum(1 for x in given.values() if x) == 1
    # The run's graph (drawn from the workflow it runs) names it in the step's Takes too.
    from harness.ui import plan_graph

    g = plan_graph.of_workflow(wf, {first["id"]: "working"})
    assert "weekly-report.pdf from your Library" in [t for n in g["nodes"]
                                                     for t in n.get("takes") or []]
    # Recorded on the conversation and as an input of its step in the ledger.
    v = call(ui, "GET", f"/api/agents/c/{cid}")[1]
    assert v["runs"][-1]["library"][0]["name"] == "weekly-report.pdf"
    led = ledger.of(cid)
    assert [(r["run_id"], r["step"], r["port"]) for r in led["inputs"]] == [(rid, 1, "documents")]


def test_an_item_no_step_takes_is_said_plainly_and_start_waits(ui, world):  # noqa: F811
    state = world["state"]
    ids = _library(state, {"budget.xlsx": b"PK\x03\x04 a spreadsheet"})
    cid = _planned(ui, world, SCAN_ONLY, [ids["budget.xlsx"]])
    status, f = call(ui, "GET", f"/api/agents/c/{cid}/plan")
    said = ("Nothing in this plan takes a spreadsheet (budget.xlsx). Ask Haskap to change the "
            "plan, or remove it.")
    assert said in f["blockers"] and f["library"][0]["taken"] is False, f["blockers"]
    status, out = call(ui, "POST", f"/api/agents/c/{cid}/start",
                       {"task_version": f["task_version"], "request_id": "rq-lib-refused"})
    assert status == 409 and world["started"] == [], out
    # Removed: said in the conversation, and the plan can start.
    status, v = call(ui, "POST", f"/api/agents/c/{cid}/library-remove", {"item": ids["budget.xlsx"]})
    assert status == 200 and v["library"] == [], v
    assert v["messages"][-1]["text"] == "Removed from this conversation: budget.xlsx"
    status, f = call(ui, "GET", f"/api/agents/c/{cid}/plan")
    assert said not in f["blockers"] and f["library"] == []
    status, again = call(ui, "POST", f"/api/agents/c/{cid}/library-remove", {"item": ids["budget.xlsx"]})
    assert status == 400 and "does not hold" in again["error"]


def test_a_gone_item_is_refused_when_it_is_sent(ui, world):  # noqa: F811
    world["script"]([[("text", "Hello.")]])
    status, out = call(ui, "POST", "/api/agents/planner",
                       {"request": "Use it", "connection": CLAUDE, "request_id": "rq-gone",
                        "library": ["0" * 64]})
    assert status == 422 and out["kind"] == "library" and "gone" in out["error"], out
    status, out = call(ui, "POST", "/api/agents/planner",
                       {"request": "Use it", "connection": CLAUDE, "request_id": "rq-bad",
                        "library": "not a list"})
    assert status == 422 and out["kind"] == "library", out


def test_a_coding_agent_takes_any_library_file_beside_its_work(ui, world):  # noqa: F811
    state = world["state"]
    ids = _library(state, {"budget.xlsx": b"PK\x03\x04 a spreadsheet"})
    cid = _planned(ui, world, BUILD, [ids["budget.xlsx"]])
    _status, f = call(ui, "GET", f"/api/agents/c/{cid}/plan")
    assert f["library"][0]["steps"] == [1] and f["library"][0]["taken"], f["library"]
    assert not any("Nothing in this plan" in b for b in f["blockers"]), f["blockers"]
    # It is not documents to work on: the run works on the project, as Haskap's setup chose.
    assert "documents" not in [o["id"] for o in f["works_on"]]
    status, out = call(ui, "POST", f"/api/agents/c/{cid}/start",
                       {"task_version": f["task_version"], "request_id": "rq-lib-build"})
    assert status == 202, out
    wf = json.loads((host_runs._ui_dir(state, out["run_id"]) / "workflow.json").read_text())
    step = next(n for n in wf["nodes"] if n.get("entry") == "superpowers")
    assert [(x["name"], x["port"]) for x in step["library"]] == [("budget.xlsx", "library")]
