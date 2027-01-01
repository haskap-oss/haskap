# tests/entries/test_jcode_wakes.py
# Purpose: Tests the wake-ups jcode sets itself with its schedule tool (adapters/jcode_adapter/
#   wakes.py, harness/entries/schedules.py): kept after the run that set them, listed and
#   cancelled by a later one, fired by Haskap at their time in the same session, on the project of
#   the run that set them, with the person's decision on what changed.
# Used by: pytest.

from __future__ import annotations

import json
import time
from pathlib import Path

import pytest

from adapters.jcode_adapter import runner, wakes
from harness.entries import homes, registry, schedules, services, setup
from harness.runtime import ui_target
from tests.support import jcode_world
from tests.support.jcode_world import ScriptedModel

LONG_AGO = "2026-01-01T08:00:00+00:00"


# Returns: A wake-up as jcode writes one.
def _item(n: int, **more) -> dict:
    return {"id": f"sched_{n:032x}", "scheduled_for": LONG_AGO, "context": f"job {n}",
            "priority": "Normal", "target": {"kind": "session", "session_id": "session_a_1"},
            "created_by_session": "session_a_1", "created_at": LONG_AGO,
            "task_description": f"job {n}", "relevant_files": [], **more}


# A kept home of its own, and a Haskap run folder: (the kept folder, that run's scratch).
@pytest.fixture
def kept(tmp_path, monkeypatch):
    from harness import paths

    monkeypatch.setattr(paths, "data_dir", lambda: tmp_path / "data")
    monkeypatch.setattr(setup, "_installed", lambda e: e.id == "jcode")
    scratch = tmp_path / "runs" / "host-1" / "steps" / "run-1" / "scratch"
    scratch.mkdir(parents=True)
    (tmp_path / "project").mkdir()
    host = tmp_path / "runs" / "host-1" / "host"
    host.mkdir()
    (host / "run.json").write_text(json.dumps({"repo": str(tmp_path / "project")}), "utf-8")
    (host / "workflow.json").write_text(json.dumps(
        {"nodes": [{"type": "entry", "entry": "jcode", "entry_point": "change"}]}), "utf-8")
    root = homes.home("jcode") / runner.HOME_DIR
    (root / "sessions").mkdir(parents=True)
    return root, scratch


def _write(own: Path, items: list) -> None:
    (own / "queue.json").write_text(json.dumps(items), encoding="utf-8")


def test_a_run_sets_lists_and_cancels_wake_ups_and_each_fires_once(kept):
    root, scratch = kept
    own = wakes.begin(root, scratch)
    assert json.loads((own / "queue.json").read_text("utf-8")) == []
    _write(own, [_item(1), _item(2), {"id": "../../x", "scheduled_for": LONG_AGO}, "junk"])
    wakes.end(root, own)
    assert not own.exists()
    rows = wakes.jobs(root)
    assert [(r["name"], r["next"], r["run"]) for r in rows] == [
        (f"job {n}", LONG_AGO, {"from": "host-1", "task": f"wake: sched_{n:032x}"})
        for n in (1, 2)]
    # The next run's tool lists them, but its own server leaves them alone; it cancels one.
    own = wakes.begin(root, scratch)
    given = json.loads((own / "queue.json").read_text("utf-8"))
    assert [x["target"] for x in given] == [{"kind": "ambient"}] * 2
    _write(own, given[1:])
    wakes.end(root, own)
    assert [r["name"] for r in wakes.jobs(root)] == ["job 2"]
    # A queue it broke cancels nothing.
    own = wakes.begin(root, scratch)
    (own / "queue.json").write_text("{", encoding="utf-8")
    wakes.end(root, own)
    (row,) = wakes.jobs(root)
    job = wakes.take(root, row["id"])
    assert job["item"]["target"]["kind"] == "session" and not job["again"]
    assert wakes.jobs(root) == [] and wakes.take(root, row["id"])["again"]
    with pytest.raises(ValueError):
        wakes.take(root, "sched_1")


def test_a_run_still_going_keeps_its_wake_ups_to_itself(kept, monkeypatch):
    from harness.host import runs

    root, scratch = kept
    state = {"state": "running"}
    monkeypatch.setattr(runs, "describe", lambda folder: state)
    own = wakes.begin(root, scratch)
    _write(own, [_item(1), _item(2)])
    assert [r["next"] for r in wakes.jobs(root)] == ["", ""]
    # Its own server fired one meanwhile.
    _write(own, [_item(2)])
    assert [r["name"] for r in wakes.jobs(root)] == ["job 2"]
    # It was killed and never said it ended: the wake-up fires all the same.
    state["state"] = "interrupted"
    assert [r["next"] for r in wakes.jobs(root)] == [LONG_AGO]


def test_a_wake_up_told_and_spawned_as_its_server_would(kept):
    root, _scratch = kept
    item = _item(1, working_dir="/old/ws", relevant_files=["/old/ws/a.py", "b.py"],
                 git_branch="main", additional_context="Background: x")
    assert wakes.message(item, Path("/new")) == (
        "[Scheduled task]\nA scheduled task for this session is now due.\n\nTask: job 1\n"
        "Working directory: /new\nRelevant files: /new/a.py, b.py\nBranch: main\n\n"
        "Background: x")
    parent = root / "sessions" / "session_a_1.json"
    job = {"item": item}
    assert wakes.session_of(root, job) == ""        # (That session is no longer kept.)
    parent.write_text(json.dumps({"id": "session_a_1", "messages": ["m"]}), encoding="utf-8")
    assert wakes.session_of(root, job) == "session_a_1"
    item["target"] = {"kind": "spawn", "parent_session_id": "session_a_1"}
    sid = wakes.session_of(root, job)
    child = json.loads((root / "sessions" / f"{sid}.json").read_text("utf-8"))
    assert child["id"] == sid != "session_a_1" and child["parent_id"] == "session_a_1"
    assert child["messages"] == ["m"]
    item["target"] = {"kind": "ambient"}
    assert wakes.session_of(root, job) == ""


def test_haskap_starts_each_on_the_project_it_was_set_in(kept, tmp_path, monkeypatch):
    from harness.ui import host_runs

    root, scratch = kept
    e = registry.get("jcode")
    own = wakes.begin(root, scratch)
    _write(own, [_item(1), _item(2, scheduled_for="2099-01-01T08:00:00Z")])
    wakes.end(root, own)
    started, now = [], 1_800_000_000.0
    monkeypatch.setattr(schedules, "_model_for", lambda state, i: "openai/gpt-4.1-mini")
    monkeypatch.setattr(host_runs, "root_of", lambda state: tmp_path / "runs")
    monkeypatch.setattr(host_runs, "start", lambda state, i, body: (
        started.append({"entry": i, **body}), (202, {"run_id": "r1"}))[1])
    monkeypatch.setattr(services, "_describe", lambda state, run: None)
    assert schedules.tick(None, now) == [("jcode", "r1", "")]
    (body,) = started
    assert body["entry_point"] == "wake" and body["purpose"] == "scheduled"
    assert body["task"] == f"wake: sched_{1:032x}"
    assert body["works_on"] == "project" and body["on"] == tmp_path / "project"
    assert body["from_run"] == "host-1", "what that run may not change, this one may not either"
    view = schedules.jobs_view(None, e)
    assert [(j["name"], j["when"], j["on"]) for j in view["jobs"]] == [
        ("job 1", "once", True), ("job 2", "once", True)]
    # Turned off, it waits; a project no longer there is said once and starts nothing.
    assert schedules.turn_job(e, f"sched_{1:032x}", False) == "job 1"
    assert schedules.due(now) == []
    schedules.turn_job(e, f"sched_{1:032x}", True)
    (tmp_path / "project").rmdir()
    for _ in range(2):
        ((_id, run, why),) = schedules.tick(None, now)
        assert not run and why
    assert len(started) == 1
    assert [n["kind"] for n in services.notices()["notices"]] == ["skipped"]


# What a wake-up changes in a project waits for the person, as any run's change does.
def test_its_run_on_a_project_asks_for_the_decision(kept, tmp_path, monkeypatch):
    from harness.ui import host_runs

    form = {"entry_points": [{"id": "wake", "task": "required", "works_on": [
        {"id": "project", "available": True}]}], "blockers": [], "confirm": "",
        "needs_model": False, "compute": [{"id": "local", "startable": True, "kind": "this_pc"}],
        "memory": {"available": False}, "project": {"path": str(tmp_path / "project")}}
    seen = {}

    def start_form(state, entry_id, background=False, on=None):
        seen["on"] = on
        return 200, form

    monkeypatch.setattr(host_runs, "start_form", start_form)
    monkeypatch.setattr(host_runs, "_ui_dir", lambda state, run: tmp_path / "ui" / run)
    monkeypatch.setattr(host_runs, "launch", lambda state, run, record, **kw: (
        seen.update(kw, run=run, kept=record.get("protected_from")), (202, {"run_id": run}))[1])
    monkeypatch.setattr(host_runs, "project_test_command", lambda state, repo: "")
    (tmp_path / "ui" / "host-1").mkdir(parents=True)
    (tmp_path / "ui" / "host-1" / "started.json").write_text('{"protected": ["tests/**"]}', encoding="utf-8")
    monkeypatch.setattr(ui_target, "protected", lambda folder: ["tests/**", "docs/**"])
    for works, person in (("project", True), ("nothing", False)):
        code, got = host_runs.start(None, "jcode", {
            "entry_point": "wake", "purpose": "scheduled", "task": "wake: sched_1",
            "works_on": works, **({"on": tmp_path / "project", "from_run": "host-1"} if person else {})})
        assert code == 202, got
        wf = json.loads((tmp_path / "ui" / seen["run"] / "workflow.json").read_text("utf-8"))
        assert any(n["type"] == "person" for n in wf["nodes"]) is person
        assert seen["repo"] == (str(tmp_path / "project") if person else "")
        # (What the person named for the project since that run counts at once.)
        assert seen["kept"] == ([{"from": "run", "entries": ["tests/**"]}, {"from": "project", "entries": ["docs/**"]}]
                                if person else None)


@pytest.mark.skipif(not jcode_world.ready(), reason=jcode_world.MISSING)
def test_the_real_jcode_sets_a_wake_up_and_goes_on_with_it_in_a_later_run(tmp_path, monkeypatch):
    from harness import paths

    monkeypatch.setattr(paths, "data_dir", lambda: tmp_path / "data")
    root = homes.home("jcode") / runner.HOME_DIR
    heard: list[str] = []
    ScriptedModel.scripts = {"Look again later": [
        ("schedule", {"action": "create", "task": "check the build", "wake_in_minutes": 90,
                      "background_context": "it was slow"}),
        ("schedule", {"action": "create", "task": "tidy up", "wake_in_minutes": 60,
                      "target": "spawn"}),
        lambda r: (heard.extend(r[-2:]), ("text", "Set."))[1]]}
    got = jcode_world.run(tmp_path, "Look again later")
    assert got.status == "completed", got
    assert "Scheduled task 'check the build'" in heard[0]
    tidy, check = wakes.jobs(root)
    assert (tidy["name"], check["name"]) == ("tidy up", "check the build")
    assert 0 < wakes._due({"scheduled_for": check["next"]}) - time.time() <= 5400
    # A later run lists both and cancels one.
    ScriptedModel.scripts = {"What is set": [
        ("schedule", {"action": "list"}),
        ("schedule", {"action": "cancel", "schedule_id": tidy["id"]}),
        lambda r: (heard.extend(r[-2:]), ("text", "Cancelled."))[1]]}
    assert jcode_world.run(tmp_path, "What is set").status == "completed"
    assert "2 scheduled task(s)" in heard[2] and "Cancelled scheduled task 'tidy up'" in heard[3]
    assert [r["id"] for r in wakes.jobs(root)] == [check["id"]]
    # Its time has come: the same session goes on, told its task, in the new copy.
    ScriptedModel.scripts = {"check the build": [
        ("write", {"file_path": "seen.txt", "content": "built\n"}), ("text", "The build is fine.")]}
    got = jcode_world.run(tmp_path, check["run"]["task"], point="wake")
    assert got.status == "completed", got
    said = json.dumps(ScriptedModel.seen[0]["body"]["messages"])
    assert "Look again later" in said and "[Scheduled task]" in said and "it was slow" in said
    assert (tmp_path / "ws" / "seen.txt").read_text("utf-8") == "built\n"
    assert wakes.jobs(root) == []
    # Changes asked of what it did: the same session, told the person's words.
    ScriptedModel.scripts = {"check the build": [("text", "Again.")]}
    again = jcode_world.run(tmp_path, check["run"]["task"] + "\n\nUse capitals.", point="wake")
    assert again.status == "completed", again
    said = json.dumps(ScriptedModel.seen[0]["body"]["messages"])
    assert "Use capitals." in said and "The build is fine." in said
