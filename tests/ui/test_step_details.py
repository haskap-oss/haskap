# tests/ui/test_step_details.py
# Purpose: Checks what a run graph's step says when it is clicked (harness.ui.step_details, served
#   in GET /api/entry-runs/<id>/graph by harness.ui.host_runs), from stand-in run records only:
#   the machine it runs on (with the standing request that decided it, from the conversation's
#   ledger), its agent, model and connection (with Spread's reason, from the ledger), what it
#   spent (requests, dollars, and the plan's usage limit used while it works), how long it
#   usually takes (your past runs, else the manifest's measured minutes), the tool doing the work,
#   what it takes and makes; a finished step keeps its own numbers; and the ledger carries
#   Spread's pick and reason for each plan step, or "Spread off for this agent" when its agent's
#   own pill keeps it out.
# Used by: pytest (scripts/run_tests.py collects it).

from __future__ import annotations

import json
import time
from pathlib import Path
from types import SimpleNamespace

import pytest

from harness.haskap_agents import ledger, planner
from harness.host import step_time
from harness.ui import step_details
from tests.ui.test_catalog_and_results import call, ui  # noqa: F401 - the fixture
from tests.ui.test_entry_start import ready  # noqa: F401 - the fixture

CID = "planner-5ec0de7a11b0a2c3"
LUNA = "chatgpt/gpt-6-luna"
SPREAD_WHY = "spread: a different family from Haskap"
OFF = "Spread off for this agent"
ASK = "always scan on the lab box"


# Returns: The plan: Claude Code writing the change on the model Spread chose, then gitleaks
#   scanning it on the lab box, as the standing request said on ``said`` asked.
def plan_of(said: str = "2026-11-17") -> list[dict]:
    return [{"n": 1, "entry": "claude-code", "entry_point": "change", "does": "Write the change",
             "model": LUNA, "spread": True, "model_why": SPREAD_WHY},
            {"n": 2, "entry": "gitleaks", "entry_point": "scan", "does": "Scan for leaks",
             "uses": [1], "machine": "lab-box", "machine_label": "Lab box",
             "asked": [{"id": "r1", "text": ASK, "said": said}]}]


PLAN = plan_of()
TASK = {"version": 1, "title": "Fix login", "goal": "Users log in", "done_when": ["tests pass"]}
WRITE, SCAN = planner._nid(PLAN[0]), planner._nid(PLAN[1])


def _jsonl(path: Path, rows: list[dict]) -> None:
    with open(path, "a", encoding="utf-8") as fh:
        fh.writelines(json.dumps(r) + "\n" for r in rows)


# A past run of the same entry point on the same model, its step taking ``seconds``.
def _past(root: Path, rid: str, seconds: int) -> None:
    d = root / rid
    (d / "host").mkdir(parents=True)
    (d / "host" / "workflow.json").write_text(json.dumps(
        planner.plan_to_workflow(TASK, PLAN[:1])), encoding="utf-8")
    _jsonl(d / "audit.jsonl", [
        {"ts": "2026-11-10T10:00:00Z", "event": "adapter_started", "entry_id": "claude-code",
         "entry_point": "change", "model": LUNA, "state": WRITE, "grant_id": "old"},
        {"ts": f"2026-11-10T10:{seconds // 60:02d}:{seconds % 60:02d}Z",
         "event": "adapter_finished", "entry_id": "claude-code", "entry_point": "change",
         "state": WRITE, "status": "completed", "outputs": []}])


# A run of PLAN started from conversation ``cid``: its first step working on LUNA (three requests
#   on its call so far, one more on another call), its second waiting to run on the lab box.
# Returns: The modifiers a run of PLAN takes with Spread models on (Haskap's own pill, set for
#   this read only and put back after).
def _spread_modifiers(wf: dict) -> list[dict]:
    from harness.haskap_agents import spread

    # A plan's steps follow Haskap's own Spread models pill.
    was = spread.takes_part("haskap")
    spread.set_takes_part("haskap", True)
    try:
        return planner.modifiers_of({"plan": PLAN}, wf)
    finally:
        spread.set_takes_part("haskap", was)


def _running(root: Path, rid: str = "host-d1", start: str = "2026-11-21T10:00:01Z",
             cid: str = CID) -> Path:
    d = root / rid
    (d / "host").mkdir(parents=True)
    wf = planner.plan_to_workflow(TASK, PLAN)
    (d / "host" / "workflow.json").write_text(json.dumps(wf), encoding="utf-8")
    (d / "host" / "run.json").write_text(json.dumps({
        "run_id": rid, "model": "claude-code/claude-opus-5-5", "max_usd": 2,
        "started": "2026-11-21T10:00:00+00:00",
        "modifiers": _spread_modifiers(wf)}), encoding="utf-8")
    (d / "host" / "status.json").write_text(json.dumps({"status": "running"}), encoding="utf-8")
    _jsonl(d / "audit.jsonl", [
        {"ts": "2026-11-21T10:00:00Z", "event": "host_started", "resumed": False},
        {"ts": start, "event": "adapter_started", "entry_id": "claude-code",
         "entry_point": "change", "model": LUNA, "connection": "chatgpt_sub", "state": WRITE,
         "grant_id": "g1"}])
    _jsonl(d / "proxy.jsonl", [
        *({"ts": "2026-11-21T10:00:05Z", "grant_id": "g1", "call_id": "c1", "status": 200,
           "model": "openai/gpt-6-luna"} for _ in range(3)),
        {"ts": "2026-11-21T10:00:06Z", "grant_id": "g9", "call_id": "c9", "status": 200}])
    ui_dir = root / ".ui" / rid
    ui_dir.mkdir(parents=True)
    (ui_dir / "started.json").write_text(json.dumps({
        "run_id": rid, "plan": {"conversation": cid, "task_version": 1, "workflow": "plan"}}), encoding="utf-8")
    return d


# Stages, under host runs folder ``root``, two past runs of the first step (4 and 6 minutes),
#   the run of plan_of(said) from conversation ``cid`` working on its first step since ``start``, the conversation's
#   ledger, the lab box on Settings, Machines, and the plan's usage reading (stand-ins: no
#   provider is asked). Returns: the run's folder.
def stage(root: Path, monkeypatch, *, rid: str = "host-d1", start: str = "2026-11-21T10:00:01Z",
          said: str = "2026-11-17", cid: str = CID) -> Path:
    from harness.machines import registry

    root.mkdir(parents=True, exist_ok=True)
    _past(root, "host-old-1", 240)
    _past(root, "host-old-2", 360)
    d = _running(root, rid, start, cid)
    ledger.update(cid, {"kind": "plan", "task_version": 1, "steps": plan_of(said), "setup": {},
                        "connection": "claude-code/claude-opus-5-5"})
    monkeypatch.setattr(registry, "load", lambda: [{"id": "lab-box", "label": "Lab box"}])
    # The plan's usage as Settings, Models last read it (a stand-in: no provider is asked).
    monkeypatch.setattr(step_details, "_limit_readings", lambda route: [
        (time.time(), [{"name": "5-hour window", "used_percent": 62.4},
                       {"name": "Weekly window", "used_percent": 20.0}])] if route == "chatgpt"
        else [])
    step_time._PAST.clear()
    step_details._LIMITS.clear()
    return d


@pytest.fixture
def world(ui, ready, monkeypatch):  # noqa: F811 - the fixtures
    state, _started = ready
    return stage(state.host_runs_root, monkeypatch)


def _steps(ui) -> dict[str, dict]:  # noqa: F811
    status, g = call(ui, "GET", "/api/entry-runs/host-d1/graph")
    assert status == 200, g
    out = {}
    for n in g["nodes"]:
        if n.get("details"):
            out.setdefault(n["details"]["node"], n)
    return out


# The step working now: where it runs, its agent, model and connection with Spread's reason,
# what it spent on the plan and how much of the plan's limit is used, how long it usually takes
# (the median of the two past runs), the tool doing the work, and what it makes.
def test_a_working_steps_details(ui, world):  # noqa: F811
    s = _steps(ui)[WRITE]["details"]
    assert s["state"] == "working" and s["start"] == "2026-11-21T10:00:01Z" and not s["end"]
    assert s["elapsed_s"] > 0
    assert s["machine"] == {"id": "", "name": "This computer"} and s["asked"] == []
    assert s["agent"] == "Claude Code" and s["name"] == "Claude Code"
    assert s["model"]["ref"] == LUNA and s["model"]["name"]
    assert s["connection"] == {"id": "chatgpt", "name": "ChatGPT plan"}
    assert s["spread"] is True and s["model_why"] == SPREAD_WHY
    assert s["billing"] == "plan" and s["requests"] == 3 and s["usd"] is None
    assert s["limit"] == {"percent": 62, "window": "5-hour window"}
    assert s["usual"] == {"seconds": 300.0, "basis": "your runs", "runs": 2}
    assert s["using"]["name"] == "Claude Code" and s["using"]["version"] == "2.1.332"
    assert [m["name"] for m in s["makes"]] and not any(m["made"] for m in s["makes"])


# The step still to run: the machine the plan put it on, with the standing request behind it;
# an entry that calls no model has no model, connection or agent; what it takes names the step
# it uses; it has spent nothing yet and shows no limit.
def test_a_step_still_to_run_and_its_reasons(ui, world):  # noqa: F811
    n = _steps(ui)[SCAN]
    s = n["details"]
    assert s["state"] == "planned" and not s["start"] and s["elapsed_s"] is None
    assert s["machine"] == {"id": "lab-box", "name": "Lab box"}
    assert s["asked"] == [{"id": "r1", "text": ASK, "said": "2026-11-17"}]
    assert s["model"] == {} and s["connection"] == {} and s["agent"] == "" and not s["calls_model"]
    assert s["spread"] is False and s["model_why"] == ""
    assert s["requests"] is None and s["usd"] is None and s["limit"] is None
    assert n["takes"] == ["Your request", "What “Claude Code” made"]
    assert s["using"]["name"] == "gitleaks" and s["usual"] is None


# Every card of a step (its entry's own steps) carries the same details.
def test_each_card_of_a_step_carries_them(ui, world):  # noqa: F811
    status, g = call(ui, "GET", "/api/entry-runs/host-d1/graph")
    assert status == 200, g
    mine = [n for n in g["nodes"] if n["id"].startswith(WRITE + "/")]
    assert len(mine) > 1 and all(n["details"]["node"] == WRITE for n in mine)
    assert not any("details" in n for n in g["nodes"] if n["id"] in ("wf:uses", "wf:out", "wf:check"))


# A finished step keeps its own numbers: its time is from its start to its end, its requests are
# its own, and the plan's limit (a reading of now, not of the step) is no longer shown.
def test_a_finished_step_keeps_its_numbers(ui, world):  # noqa: F811
    _jsonl(world / "audit.jsonl", [
        {"ts": "2026-11-21T10:04:03Z", "event": "adapter_finished", "entry_id": "claude-code",
         "entry_point": "change", "state": WRITE, "status": "completed", "outputs": []}])
    s = _steps(ui)[WRITE]["details"]
    assert s["state"] == "completed" and s["end"] == "2026-11-21T10:04:03Z"
    assert s["elapsed_s"] == 242.0 and s["requests"] == 3 and s["limit"] is None
    time.sleep(0.05)
    assert _steps(ui)[WRITE]["details"]["elapsed_s"] == 242.0


# Dollars billed on a connection priced per token, from the requests' own prices.
def test_spend_in_dollars(tmp_path):
    (tmp_path / "proxy.jsonl").write_text("".join(json.dumps(r) + "\n" for r in [
        {"grant_id": "g1", "call_id": "c1", "status": 200, "calculated_usd": 0.25},
        {"grant_id": "g1", "call_id": "c1", "status": 200, "calculated_usd": 0.5},
        {"grant_id": "g1", "call_id": "c1", "status": 429, "calculated_usd": 9},
        {"grant_id": "g2", "call_id": "c2", "status": 200}]), encoding="utf-8")
    runs = {"a": [{"grants": ["g1"]}], "b": [{"grants": ["g2"]}], "c": [{"grants": []}]}
    assert step_details.spend(tmp_path, runs) == {
        "a": {"requests": 2, "usd": 0.75}, "b": {"requests": 1, "usd": None},
        "c": {"requests": 0, "usd": None}}


# With no past runs, the usual time is the minutes the manifest's measured usage records (the
# same model first, then the family, then any); none at all says nothing.
def test_usual_time_from_the_manifest():
    def u(model, lo, hi):
        return SimpleNamespace(entry_point="change", model=model, minutes=(lo, hi), runs=2)

    m = SimpleNamespace(usage=[u("claude-code/claude-haiku-5-5", 2, 4), u(LUNA, 6, 8),
                               SimpleNamespace(entry_point="change", model=LUNA, minutes=None,
                                               runs=1)])
    assert step_time.usual(None, "", "x", "change", LUNA, m) == {
        "seconds": 420.0, "basis": "Haskap's tests", "runs": 2}
    assert step_time.usual(None, "", "x", "change", "claude-code/claude-opus-5-5", m)[
        "seconds"] == 180.0
    assert step_time.usual(None, "", "x", "other", LUNA, m) is None
    from harness.entries.manifest import Usage

    assert Usage(entry_point="a", model="r/m", requests=(1, 2), measured="t",
                 minutes=(1, 3)).minutes == (1.0, 3.0)
    with pytest.raises(ValueError):
        Usage(entry_point="a", model="r/m", requests=(1, 2), measured="t", minutes=(3, 1))


# The plan's limit: the most used window of the newest reading that is not stale; nothing when
# Haskap has no reading.
def test_plan_limit_share(monkeypatch):
    step_details._LIMITS.clear()
    monkeypatch.setattr(step_details, "_limit_readings", lambda route: [
        (100.0, [{"name": "5-hour window", "used_percent": 90}]),
        (200.0, [{"name": "5-hour window", "used_percent": 10.6},
                 {"name": "Weekly window", "used_percent": 33.2},
                 {"name": "Old window", "used_percent": 99, "reset_passed": True}])])
    assert step_details.plan_limit("claude-code") == {"percent": 33, "window": "Weekly window"}
    monkeypatch.setattr(step_details, "_limit_readings", lambda route: [])
    step_details._LIMITS.clear()
    assert step_details.plan_limit("claude-code") is None and step_details.plan_limit("") is None


# The plan card's steps carry the same reasons, said quietly there: the standing request a step
# follows, and the model Spread chose for it with Spread's reason.
def test_the_plan_cards_steps_carry_their_reasons(ui, monkeypatch):  # noqa: F811
    from harness.ui import plan_runs

    monkeypatch.setattr(planner, "get", lambda cid: {"id": cid, "task": TASK, "plan": PLAN})
    status, f = plan_runs.plan_form(ui["state"], CID)
    assert status == 200, f
    s1, s2 = f["steps"]
    assert s1["spread"] is True and s1["model_why"] == SPREAD_WHY and s1["model_name"]
    assert s1["asked"] == []
    assert s2["spread"] is False and s2["model_name"] == "" and s2["model_why"] == ""
    assert s2["asked"] == [{"text": ASK, "said": "2026-11-17"}]
    assert (s2["machine"], s2["machine_label"]) == ("lab-box", "Lab box")


# A model the plan itself gave a step (not Spread) is on the card too: that step does not run on the
# model the person picked for the run.
def test_the_plan_card_names_a_model_the_plan_gave_a_step(ui, monkeypatch):  # noqa: F811
    from harness.ui import plan_runs

    plan = [{**PLAN[0], "spread": False, "model_why": ""}, PLAN[1]]
    monkeypatch.setattr(planner, "get", lambda cid: {"id": cid, "task": TASK, "plan": plan})
    status, f = plan_runs.plan_form(ui["state"], CID)
    s1, s2 = f["steps"]
    assert status == 200 and s1["model_name"] and not s1["spread"] and s1["model_why"] == ""
    assert s2["model_name"] == ""


# A step whose agent's own Spread models pill is off (Haskap's) says
# "Spread off for this agent" where Spread's reason is said: its details and the plan card,
# whose model is then the run's own.
def test_a_step_kept_out_by_its_agent_s_pill_says_so(ui, world, monkeypatch):  # noqa: F811
    from harness.ui import plan_runs

    off = [{k: v for k, v in s.items() if k not in ("model", "spread", "model_why")}
           for s in plan_of()]
    off[0].update(spread_off=True, model_why=OFF)
    ledger.update(CID, {"kind": "plan", "task_version": 1, "steps": off, "setup": {},
                        "connection": "claude-code/claude-opus-5-5"})
    s = _steps(ui)[WRITE]["details"]
    assert s["spread"] is False and s["spread_off"] is True and s["model_why"] == OFF
    scan = _steps(ui)[SCAN]["details"]
    assert scan["spread_off"] is False and scan["model_why"] == ""
    monkeypatch.setattr(planner, "get", lambda cid: {"id": cid, "task": TASK, "plan": off,
                                                     "connection": "claude-code/claude-opus-5-5"})
    status, f = plan_runs.plan_form(ui["state"], CID)
    assert status == 200, f
    s1, s2 = f["steps"]
    assert s1["spread_off"] is True and s1["spread"] is False and s1["model_why"] == OFF
    assert s1["model_name"] == step_details.model_name("claude-code/claude-opus-5-5")
    assert not s2.get("spread_off") and s2["model_why"] == ""


# The ledger keeps Spread's pick and its reason on each plan step, and says it as why the model
# was chosen; a standing request still says why the machine was.
def test_the_ledger_carries_spread_and_standing_reasons(tmp_path):
    led = ledger.update(CID, {"kind": "plan", "task_version": 1, "steps": PLAN, "setup": {},
                              "connection": "claude-code/claude-opus-5-5"}, root=tmp_path)
    s1, s2 = led["plan"]["steps"]
    assert s1["spread"] is True and s1["model_why"] == SPREAD_WHY
    assert s1["why"]["model"] == SPREAD_WHY
    assert s2["spread"] is False and s2["model_why"] == ""
    assert s2["why"]["machine"] == f"you asked on 2026-11-17: “{ASK}”"
    got = step_details.ledger_steps("planner-0000000000000000")
    assert got == {}
