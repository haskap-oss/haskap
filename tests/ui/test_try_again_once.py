# tests/ui/test_try_again_once.py
# Purpose: Checks that Fix it and try again pressed several times starts one new round for the
#   run, and says so, instead of a round per press.
# Used by: pytest (scripts/run_tests.py collects it).
# relaunch is a stand-in that records the round it would start; nothing is launched.

from __future__ import annotations

import json
import threading
import time
from types import SimpleNamespace

import pytest

from harness.ui import host_runs, run_finish

OLD = "host-20261123-111256-9f66f3"


def test_presses_start_one_round(tmp_path, monkeypatch):
    state = SimpleNamespace(host_runs_root=str(tmp_path))
    (tmp_path / OLD).mkdir()
    started = []

    def relaunch(state_, rid, **_kw):
        new = f"host-20261123-1115{len(started):02d}-aaaaaa"
        ui = tmp_path / host_runs.UI_DIR / new
        ui.mkdir(parents=True)
        (ui / "started.json").write_text(json.dumps({"again_of": rid, "at": time.time(),
                                                     "prepared": True}), encoding="utf-8")
        started.append(new)
        return 202, {"run_id": new}

    monkeypatch.setattr(run_finish, "relaunch", relaunch)
    monkeypatch.setattr(host_runs, "view", lambda st, rid: (200, {"state": "starting"}))
    outs = []
    threads = [threading.Thread(target=lambda: outs.append(
        run_finish.act(state, OLD, {"action": "rerun"}))) for _ in range(3)]
    for t in threads:
        t.start()
    for t in threads:
        t.join(10)
    assert len(started) == 1
    assert {o[1]["run_id"] for o in outs} == {started[0]}
    assert all(o[0] == 202 and o[1]["words"] for o in outs)
    assert sum(1 for o in outs if o[1].get("repeated")) == 2


def test_a_round_that_ended_can_be_tried_again(tmp_path, monkeypatch):
    state = SimpleNamespace(host_runs_root=str(tmp_path))
    ui = tmp_path / host_runs.UI_DIR / "host-20261123-111501-974926"
    ui.mkdir(parents=True)
    (ui / "started.json").write_text(json.dumps({"again_of": OLD, "at": time.time() - 600,
                                                 "prepared": True}), encoding="utf-8")
    monkeypatch.setattr(host_runs, "view", lambda st, rid: (200, {"state": "ended"}))
    assert run_finish.live_again(state, OLD) == ""


def test_a_failure_carries_known_causes():
    from harness.ui import fix_hints

    osv = {"reason": "", "detail": "tls: failed to verify certificate: x509: OSStatus -26276"}
    hints = fix_hints.hints(osv)
    assert any("certificate" in h and "update Haskap" in h for h in hints)
    assert fix_hints.hints({"reason": "fine", "detail": ""}) == []
    school = {"reason": "",
              "detail": "SSL: CERTIFICATE_VERIFY_FAILED certificate verify failed"}
    got = fix_hints.hints(school)
    assert any("another network" in h for h in got)
    assert not any("update Haskap" in h for h in got)


def test_no_test_command_is_named():
    from harness.ui import fix_hints

    f = {"reason": "", "detail": "required_check:tests: failed — the test command did not run "
         "the suite: no test command was given (the check's tests, or the run's --test-command)"}
    got = fix_hints.hints(f)
    assert len([h for h in got if "test command" in h]) == 1 and "npm test" in got[0]


def test_a_round_that_failed_to_start_does_not_block_the_next_press(tmp_path, monkeypatch):
    state = SimpleNamespace(host_runs_root=str(tmp_path))
    (tmp_path / OLD).mkdir()
    calls = []

    def launch(st, new, record, **_kw):
        ui = tmp_path / host_runs.UI_DIR / new
        host_runs._write(ui / "started.json", {**record, "at": time.time(), "prepared": True})
        calls.append(new)
        return (500, {"error": "no"}) if len(calls) == 1 else (202, {"run_id": new})

    monkeypatch.setattr(host_runs, "launch", launch)
    monkeypatch.setattr(run_finish, "_folder", lambda st, rid: tmp_path / OLD)
    monkeypatch.setattr(run_finish, "_ui", lambda st, rid: tmp_path / host_runs.UI_DIR / rid)
    (tmp_path / host_runs.UI_DIR / OLD).mkdir(parents=True)
    (tmp_path / host_runs.UI_DIR / OLD / "started.json").write_text('{"entry": "x"}', encoding="utf-8")
    (tmp_path / OLD / "host").mkdir()
    (tmp_path / OLD / "host" / "workflow.json").write_text('{"nodes": []}', encoding="utf-8")
    monkeypatch.setattr(host_runs, "view", lambda st, rid: (200, {"state": "not_started"}))
    assert run_finish.act(state, OLD, {"action": "rerun"})[0] == 500
    code, out = run_finish.act(state, OLD, {"action": "rerun"})
    assert code == 202 and not out.get("repeated") and len(calls) == 2


def test_fix_request_does_not_answer_an_open_question(tmp_path):
    from harness.haskap_agents import planner

    conv = planner.Planner.new("claude-code/x", tmp_path, request="r", questions=[
        {"n": 1, "question": "Which?", "answer": None}], task=None, plan=[], alternatives=[],
        runs=[])
    conv.person_says("The run failed. Fix it.", answers=False)
    assert conv.doc["questions"][-1]["answer"] is None
    conv.person_says("Option A")
    assert conv.doc["questions"][-1]["answer"] == "Option A"


def test_rust_tests_that_could_not_run_or_failed_are_named():
    from harness.checks import beside
    from harness.models import SuiteResults
    from harness.runtime.rust_tests import MISSING
    from harness.ui import fix_hints

    # Returns: The hints for a check whose Rust tests came out as ``kw`` while the project's passed.
    def hints(**kw):
        ran = [(beside.PROJECT, SuiteResults(passed=True, command="pytest", summary="")),
               ("Rust", SuiteResults(command="cargo test in rust", summary="", **kw))]
        return fix_hints.hints({"reason": "", "detail": "required_check:tests: " + beside.tests_check(ran)[1]})

    (got,) = hints(passed=False, runner_error=MISSING)
    assert "install Rust Anything" in got
    (got,) = hints(passed=False, failing_tests=("rust/tests/a.rs::b",))
    assert "tests of its Rust code did not pass" in got
    assert not hints(passed=True)


# The card of a run that had no session to go on with names the place its project may have been at; pressing that it
# was starts one new round, with that project's name. A place Haskap did not offer is refused.
def test_the_card_offers_the_project_that_was_elsewhere(tmp_path, monkeypatch):
    from harness.entries import project_names
    from harness.host import cli

    runs, was, now = tmp_path / "runs", tmp_path / "was" / "app", tmp_path / "now" / "app"
    state = SimpleNamespace(host_runs_root=str(runs))
    for p in (runs, now):
        p.mkdir(parents=True)
    monkeypatch.setattr(cli, "runs_root", lambda given="": runs)
    monkeypatch.setattr(project_names, "_homes", lambda: tmp_path / "homes")
    for rid, repo, at in (("host-20261122-111256-9f66f3", was, "2026-12-30"), (OLD, now, "2026-12-31")):
        (runs / rid / "host").mkdir(parents=True)
        (runs / rid / "host" / "run.json").write_text(json.dumps({
            "repo": str(repo), "started": at, "project": project_names.of(repo), project_names.RECORDED: 3}))
    (runs / OLD / "host" / "workflow.json").write_text("{}")
    view = {"state": "ended", "outcome": "external_blocker", "detail": "Qwen Code cannot run this"}
    # (What the step's agent printed calls up no question; only what Haskap's own refusal noted does.)
    view["detail"] += ": " + project_names.command(str(was), str(now))
    step = {"event": "host_step", "node": "run", "node_type": "entry", "outcome": "failed", "detail": view["detail"]}
    for more in ({}, {"moved_from": str(tmp_path / "other")}):
        (runs / OLD / "audit.jsonl").write_text(json.dumps({**step, **more}) + "\n")
        assert run_finish.failure_of(runs / OLD, view)["moved"] is None
    (runs / OLD / "audit.jsonl").write_text(json.dumps({**step, "moved_from": str(was)}) + "\n")
    asked = run_finish.failure_of(runs / OLD, view)["moved"]
    assert asked["now"] == project_names.of(now)
    assert asked["place"] == str(was) and "it may be a copy" in asked["words"] and "not connected" in asked["words"]
    # (A note that cannot be read breaks no page, and is no "none".)
    note = tmp_path / "homes" / project_names.PLACES
    note.parent.mkdir(exist_ok=True)
    note.write_text("[]")
    assert run_finish.failure_of(runs / OLD, view)["moved"] is None
    yes = {"action": "moved", "from": str(was), "now": asked["now"]}
    code, said = run_finish.act(state, OLD, yes)
    assert code == 409 and str(note) in said["error"] and note.read_text() == "[]"
    note.unlink()
    started = []
    monkeypatch.setattr(run_finish, "relaunch", lambda st, rid, **_kw: started.append(rid) or (202, {"run_id": "new"}))
    assert run_finish.act(state, OLD, {**yes, "from": str(tmp_path / "other")})[0] == 409 and not started
    # (A page that is older than what is in the folder now, or that says nothing of it.)
    for other in ("", "app-00000000000000000000"):
        for action in ("moved", "apart"):
            assert run_finish.act(state, OLD, {**yes, "action": action, "now": other})[0] == 409 and not started
    assert project_names.named(now) == project_names.of(now)
    assert run_finish.act(state, OLD, yes)[0] == 202 and started == [OLD]
    assert project_names.named(now) == project_names.of(was)
    monkeypatch.setattr(run_finish, "live_again", lambda st, rid: "new")
    assert run_finish.act(state, OLD, yes)[1]["repeated"]


# The question on a run's page is about the project of that run: answered on an old page, when another folder has come
# there since, it gives that one nothing; pressed twice it is said twice, and nothing is tried again.
def test_an_old_page_answers_for_no_other_folder(tmp_path, monkeypatch):
    from harness.entries import project_names
    from harness.host import cli

    runs, at = tmp_path / "runs", tmp_path / "app"
    state = SimpleNamespace(host_runs_root=str(runs))
    monkeypatch.setattr(cli, "runs_root", lambda given="": runs)
    monkeypatch.setattr(project_names, "_homes", lambda: tmp_path / "homes")
    monkeypatch.setattr(run_finish, "relaunch", lambda *_a, **_kw: pytest.fail("nothing is tried again"))

    def run(n: int) -> str:
        if at.exists():
            at.rmdir()
            time.sleep(0.01)
        at.mkdir(parents=True)
        folder = runs / f"host-20261122-11125{n}-9f66f3"
        (folder / "host").mkdir(parents=True)
        (folder / "host" / "run.json").write_text(json.dumps({
            "repo": str(at), "started": f"2026-12-3{n}", "project": project_names.begins(at),
            "repo_ident": project_names.ident(at), project_names.RECORDED: 3}))
        return folder.name

    one, two = run(0), run(1)
    first, second = (json.loads((runs / r / "host/run.json").read_text())["project"] for r in (one, two))
    yes, no = ({"action": a, "from": str(at), "stay": True} for a in ("moved", "apart"))
    assert run_finish.replaced_of(runs / one, None) is None
    assert run_finish.replaced_of(runs / two, None) == {"place": str(at), "how": "open"}
    assert run_finish.act(state, one, yes)[0] == 409 and run_finish.act(state, two, {**yes, "from": "/"})[0] == 409
    for _ in range(2):
        code, out = run_finish.act(state, two, yes)
        assert code == 200 and "From the next run on" in out["words"] and project_names.named(at) == first
    assert run_finish.replaced_of(runs / two, None) == {"place": str(at), "how": "same"}
    for _ in range(2):
        code, out = run_finish.act(state, two, no)
        assert code == 200 and "a project of its own" in out["words"] and project_names.named(at) == second
    assert run_finish.replaced_of(runs / two, None) is None and run_finish.act(state, two, yes)[0] == 409
    three = run(2)
    assert run_finish.replaced_of(runs / three, None)["how"] == "open" and run_finish.replaced_of(runs / two, None) is None
    for press in (yes, no):
        code, out = run_finish.act(state, two, press)
        assert code == 409 and "The page shows how it is" in out["error"]
    assert run_finish.replaced_of(runs / three, None)["how"] == "open" and project_names.named(at) not in (first, second)
