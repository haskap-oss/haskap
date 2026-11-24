# tests/haskap_agents/test_plan_versions.py
# Purpose: Checks the earlier versions of a conversation's plan (harness.haskap_agents.plan_versions)
#   and their route (harness.ui.plan_runs): each plan Haskap proposes keeps the one it replaces with
#   its task, steps, alternatives, its own workflow and when it was proposed, bounded, on the record
#   across a restart; the view lists them in brief; GET /api/agents/c/<id>/plan?version=N is read
#   only and never offers a start; a start of a replaced version is refused; a conversation from
#   before they were kept works, and nothing else (the ledger, what Haskap holds) reads an earlier
#   version as the plan.
# Used by: pytest (scripts/run_tests.py collects it).

from __future__ import annotations

import json

import pytest

from harness.haskap_agents import conversation, ledger, plan_versions, planner
from harness.ui import plan_runs
from tests.haskap_agents.test_haskap_agents import CLAUDE, TASK, opener


# Every entry installed, one connection, no project chosen.
@pytest.fixture(autouse=True)
def _world(monkeypatch, tmp_path):
    from harness.entries import install
    from harness.haskap_agents import hosting
    from harness.ui import host_runs

    monkeypatch.setattr(install, "installed", lambda entry: tmp_path)
    monkeypatch.setattr(hosting, "connected_refs", lambda prefer="", **_kw: [CLAUDE])
    monkeypatch.setattr(host_runs, "_project", lambda st: None)
    monkeypatch.setattr(host_runs, "connections_for", lambda m: [
        {"ref": CLAUDE, "route": "claude-code", "route_name": "Claude", "model": "claude-haiku-5-5",
         "connection": "claude_sub", "connection_name": "Claude plan", "works": True, "why": ""}])
    host_runs._REQUESTS.clear()


# TASK as its version n: another title and goal, n steps.
def _task(n: int) -> dict:
    steps = [{"entry": "superpowers", "does": f"build part {k}"} for k in range(1, n + 1)]
    return {**TASK, "title": f"Plan {n}", "goal": f"Goal {n}", "plan": steps,
            "alternatives": [{"summary": f"Other way {n}", "tradeoff": "slower"}]}


# A conversation whose turns propose versions 1 to n (one a turn). Returns: its id.
def _proposed(n: int, extra=()) -> str:
    turns = [[("call", "propose_task", _task(k)), *([x for at, x in extra if at == k]),
              ("text", f"Plan {k}.")] for k in range(1, n + 1)]
    op, _made = opener(turns)
    cid = planner.start("Make it", CLAUDE, opener=op)["id"]
    for k in range(2, n + 1):
        planner.say(cid, f"change {k}", opener=op)
    return cid


def test_each_replaced_version_is_kept_with_what_its_card_shows():
    cid = _proposed(3)
    v = planner.get(cid)
    assert v["task"]["version"] == 3 and "plan_history" not in v
    assert [(b["version"], b["title"], b["steps"]) for b in v["plan_versions"]] == [
        (1, "Plan 1", 1), (2, "Plan 2", 2)]
    # When each was proposed: before Haskap's reply that came with it, in order.
    ats = [b["at"] for b in v["plan_versions"]] + [v["plan_at"]]
    said = [m["at"] for m in v["messages"] if m["who"] == "planner"]
    people = [m["at"] for m in v["messages"] if m["who"] == "person"]
    assert ats == sorted(ats) and all(p <= a <= s for p, a, s in zip(people, ats, said, strict=True))
    old = planner.plan_version(cid, 1)
    assert old["task"]["title"] == "Plan 1" and len(old["plan"]) == 1
    assert old["alternatives"][0]["summary"] == "Other way 1"
    assert planner.plan_version(cid, 3) is None and planner.plan_version(cid, 9) is None
    # Reading one changes nothing of what the conversation holds.
    assert planner.get(cid)["task"]["title"] == "Plan 3"


def test_they_are_on_the_record_after_a_restart_and_nothing_takes_one_as_the_plan():
    cid = _proposed(2)
    doc = json.loads((conversation.store() / f"{cid}.json").read_text(encoding="utf-8"))
    assert [r["version"] for r in doc["plan_history"]] == [1]
    planner.close(cid)
    conversation._LIVE.pop(cid, None)
    assert planner.plan_version(cid, 1)["task"]["goal"] == "Goal 1"
    led = ledger.of(cid)
    assert led["task"]["title"] == "Plan 2" and led["plan"]["task_version"] == 2
    conv = planner._load(planner.Planner, cid)
    held = conv.holding()
    assert "Goal 2" in held and "Goal 1" not in held
    assert planner.listing()[0]["title"] == "Plan 2"


def test_haskaps_own_workflow_is_kept_with_the_version_it_was_for():
    wf = {"format": "haskap-host/1", "name": "Mine", "start": "build",
          "nodes": [{"type": "entry", "id": "build", "entry": "superpowers",
                     "entry_point": "plan-and-build", "task": "build it"},
                    {"type": "check", "id": "check", "of": ["build"]},
                    {"type": "person", "id": "approve", "question": "Ship it?", "of": ["build"]}],
          "edges": [{"from": "build", "to": "check", "when": ["completed"]},
                    {"from": "check", "to": "approve", "when": ["passed"]},
                    {"from": "approve", "to": "end", "when": ["accept"]}]}
    cid = _proposed(2, extra=[(1, ("call", "propose_workflow", {"workflow": wf, "notes": "own"}))])
    conv = planner._load(planner.Planner, cid)
    kept = conv.doc["plan_history"][0]
    assert kept["workflow"]["name"] == "Mine" and kept["workflow_notes"] == "own"
    assert conv.doc["workflow_from"] == "plan"
    status, f = plan_runs.plan_form(_state(), cid, 1)
    assert status == 200 and [w["id"] for w in f["workflows"]] == ["haskap"]
    assert f["workflows"][0]["workflow"]["name"] == "Mine"


def test_the_history_is_bounded():
    doc: dict = {}
    for n in range(1, plan_versions.MOST + 6):
        plan_versions.keep(doc, float(n))
        doc.update(task={"version": n, "title": f"t{n}"}, plan=[{"n": 1}], plan_at=float(n))
    kept = [r["version"] for r in doc["plan_history"]]
    assert len(kept) == plan_versions.MOST and kept[-1] == plan_versions.MOST + 4
    # Kept once each, and as they stood: a later change of the record is not one of theirs.
    doc["plan"][0]["n"] = 99
    plan_versions.keep(doc, 99.0)
    plan_versions.keep(doc, 100.0)
    assert len([r for r in doc["plan_history"] if r["version"] == plan_versions.MOST + 5]) == 1
    doc["plan"][0]["n"] = 1
    assert doc["plan_history"][-1]["plan"] == [{"n": 99}]


# A conversation from before versions were kept: its plan is placed by what it did (the last
# propose_task that was taken, else Haskap's last reply), and replacing it keeps it from then on.
def test_a_conversation_from_before_they_were_kept():
    cid = _proposed(1)
    conv = planner._load(planner.Planner, cid)
    del conv.doc["plan_at"]
    conv.save()
    conversation._LIVE.pop(cid, None)
    v = planner.get(cid)
    assert v["plan_versions"] == [] and "plan_at" not in v
    assert plan_runs.plan_form(_state(), cid)[0] == 200
    first = planner.get(cid)["messages"][-1]["at"]
    op, _ = opener([[("call", "propose_task", _task(2)), ("text", "Plan 2.")]])
    planner.say(cid, "change it", opener=op)
    v = planner.get(cid)
    assert [b["version"] for b in v["plan_versions"]] == [1]
    assert v["plan_versions"][0]["at"] <= first < v["plan_at"]
    doc = {"task": {"version": 1}, "plan": [], "messages": [{"who": "planner", "at": 5.0}]}
    plan_versions.keep(doc, 9.0, list)
    assert doc["plan_history"][0]["at"] == 5.0
    doc = {"task": {"version": 1}, "plan": []}
    plan_versions.keep(doc, 9.0, list)
    assert doc["plan_history"][0]["at"] is None


# The state a plan's form reads (no project chosen).
def _state():
    from types import SimpleNamespace

    return SimpleNamespace(config=SimpleNamespace(resolved_project_root=None), runs_root=None)


def test_an_earlier_versions_form_is_read_only():
    cid = _proposed(2)
    status, f = plan_runs.plan_form(_state(), cid, 1)
    assert status == 200 and f["read_only"] is True and f["task_version"] == 1
    assert f["title"] == "Plan 1" and f["task"]["goal"] == "Goal 1" and len(f["plan"]) == 1
    assert [s["entry"] for s in f["steps"]] == ["superpowers"] and f["steps"][0]["credit"]
    assert f["workflows"][0]["graph"] and len(f["workflows"]) == 1
    for k in ("blockers", "accounts_missing", "accounts_optional", "signins", "confirm"):
        assert f[k] == [], k
    assert f["setup_line"] and f["runs"] == []
    # The plan's own version is its ordinary form, with or without its number.
    status, now = plan_runs.plan_form(_state(), cid, 2)
    assert status == 200 and "read_only" not in now and now["task_version"] == 2
    assert plan_runs.plan_form(_state(), cid, 7)[0] == 404
    # A start of the replaced version stays refused.
    status, said = plan_runs.start(_state(), cid, {"task_version": 1, "request_id": "old"})
    assert status == 409 and said["kind"] == "stale"


def test_a_step_whose_entry_left_the_catalog_keeps_its_line():
    cid = _proposed(2)
    conv = planner._load(planner.Planner, cid)
    conv.doc["plan_history"][0]["plan"][0]["entry"] = "gone-entry"
    status, f = plan_runs.plan_form(_state(), cid, 1)
    assert status == 200 and f["steps"][0]["name"] == "gone-entry"
    assert f["steps"][0]["does"] == "build part 1" and f["blockers"] == []


def test_the_route_takes_a_version(monkeypatch):
    asked: list = []
    answers: list = []

    class Handler:
        state = None

        def _json(self, status, body):
            answers.append((status, body))

    monkeypatch.setattr(plan_runs, "plan_form",
                        lambda state, cid, version=None: (asked.append(version), (200, {}))[1])
    path = "/api/agents/c/planner-0123456789abcdef/plan"
    assert plan_runs.get(Handler(), path, {}) and plan_runs.get(Handler(), path, {"version": ["2"]})
    assert asked == [None, 2]
    assert plan_runs.get(Handler(), path, {"version": ["two"]}) and answers[-1][0] == 400
    assert asked == [None, 2]
