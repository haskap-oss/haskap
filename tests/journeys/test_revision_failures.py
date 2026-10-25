# tests/journeys/test_revision_failures.py
# Purpose: Checks a revision after Request changes when something goes wrong on real runs: the
#   Task Planner refuses, its turn is stopped and tried again after a UI restart, the UI
#   restarts while the revision run works, a plan fails Haskap's checks first, and the
#   revision's builder fails. The candidate the person reviewed stays as it was each time.
# Used by: pytest (scripts/run_tests.py collects it).
# The world is tests/support/standin.py's (the real UI server and the sandboxed runs it starts,
# the models scripted by role and by the person's feedback); one task is planned and run once
# for the module, and its candidate receives each request in turn (the tests run in order).

from __future__ import annotations

import hashlib
import json
import shutil
import sys
import time
from pathlib import Path

import pytest

from harness.runtime import confine, sandbox

ROOT = Path(__file__).resolve().parents[2]
CAN, WHY = sandbox.available()
pytestmark = [pytest.mark.slow,
              pytest.mark.skipif(not CAN, reason=f"no sandbox here: {WHY}"),
              pytest.mark.skipif(confine.abi() < 6, reason="no Landlock ABI 6")]
XDG = ("XDG_CONFIG_HOME", "XDG_DATA_HOME", "XDG_STATE_HOME")


# Returns: the audit rows of run_dir.
def _rows(run_dir: Path) -> list[dict]:
    return [json.loads(x) for x in (run_dir / "audit.jsonl").read_text().splitlines() if x.strip()]


# Waits until pred() is true, or fails after timeout seconds naming what.
def _wait(pred, what: str, timeout: float = 600.0):
    end = time.monotonic() + timeout
    while True:
        got = pred()
        if got:
            return got
        if time.monotonic() > end:
            raise AssertionError(f"timed out waiting for {what}")
        time.sleep(0.5)


# Returns: the change request record start_revision is given for run_dir's candidate.
def _record(run_dir: Path, rid: str, feedback: str) -> dict:
    from harness.record import taken_up_candidate

    c = taken_up_candidate.judged(_rows(run_dir))
    return {"request_id": rid, "feedback": feedback, "candidate_id": c["candidate_id"],
            "candidate_commit": c["commit"], "candidate_tree": c["tree"]}


# Returns: state's revision view of run_id once its phase is one of phases.
def _phase(state, run_id: str, *phases: str, timeout: float = 900.0) -> dict:
    return _wait(lambda: (v := state.revision_view(run_id)) and v.get("phase") in phases and v,
                 f"revision phase {phases}", timeout)


# Returns: a second UI state over the same data and configuration, as a restarted UI has it
#   (no turn or run of the first is its own); its server is closed by the caller.
def _restarted(ui):
    from harness.ui import server

    s = ui["state"]
    srv = server.serve(config=s.config, config_path=s.config_path, tickets_root=s.tickets_root,
                       port=0)
    return srv, srv.RequestHandlerClass.state


# Module fixture: the stand-in UI and one task planned and run to a candidate awaiting
# approval. Yields the UI dict with "parent", "pdir", "env", "audit_sha" and "candidate".
@pytest.fixture(scope="module")
def world(tmp_path_factory):
    from harness.github import auth
    from harness.github import client as gh_client
    from harness.record import taken_up_candidate
    from tests.support import standin

    sys.path.insert(0, str(ROOT / "scripts"))
    import demo_walkthrough

    data = tmp_path_factory.mktemp("revision-faults")
    switches = standin.switches_dir("revision-faults", data.name)
    with pytest.MonkeyPatch.context() as mp:
        import os

        for name in (*XDG, "ANTHROPIC_API_KEY", "OPENAI_API_KEY", "OPENHANDS_SUPPRESS_BANNER",
                     "HASKAP_JOURNEY_BARE", "HASKAP_JOURNEY_HOLD", "HASKAP_JOURNEY_BLOCK",
                     "HASKAP_JOURNEY_REVISION_HOLD", "HASKAP_JOURNEY_REVISION_PLAN_HOLD"):
            mp.setenv(name, os.environ.get(name, ""))
        mp.setattr(gh_client, "urllib_transport", gh_client.urllib_transport)
        ui = standin.start_ui(data, switches)
        ui["switches"] = switches
        ui["env"] = {k: os.environ[k] for k in XDG}
        try:
            state = ui["state"]
            auth.save_token(standin.TOKEN)
            assert state.github_select(standin.FULL)["ok"]
            conv = demo_walkthrough._conversation(state, "Count a partial last page in "
                                                         "total_pages", "revf")
            parent = demo_walkthrough._run(state, conv, "revf", builders=1)
            state.started[parent].process.wait(timeout=300)
            pdir = state.runs_root / parent
            ui.update(parent=parent, pdir=pdir,
                      audit_sha=hashlib.sha256((pdir / "audit.jsonl").read_bytes()).hexdigest(),
                      candidate=taken_up_candidate.judged(_rows(pdir)))
            yield ui
        finally:
            standin.stop_runs(ui)
            ui["httpd"].shutdown()
            ui["httpd"].server_close()
            shutil.rmtree(switches, ignore_errors=True)


# Provides the world with this test's XDG variables pointed at its directories.
@pytest.fixture
def w(world, monkeypatch):
    for k, v in world["env"].items():
        monkeypatch.setenv(k, v)
    return world


# Checks that the candidate the person reviewed is as it was: its record byte for byte and its
#   branch at its commit.
def _kept(w) -> None:
    import subprocess

    assert hashlib.sha256((w["pdir"] / "audit.jsonl").read_bytes()).hexdigest() == w["audit_sha"]
    copy = next(e for e in _rows(w["pdir"]) if e["event"] == "working_copy")["path"]
    got = subprocess.run(["git", "-C", copy, "rev-parse", w["candidate"]["branch"]],
                         capture_output=True, text=True, check=True).stdout.strip()
    assert got == w["candidate"]["commit"]


# 20 (the Task Planner refuses): the request is recorded through the run page's route, the
#   planner's refusal ends the revision as failed with its reason, no revision run starts, and
#   the reviewed candidate stays as it was.
def test_a_refused_plan_starts_nothing_and_keeps_the_candidate(w):
    from harness.record import revision as rev
    from tests.support.github_world import post

    c = w["candidate"]
    _, out = post(w, f"/api/run/{w['parent']}/git/request-changes", {
        "candidate_id": c["candidate_id"], "candidate_commit": c["commit"],
        "candidate_tree": c["tree"], "feedback": "Please skip the tests for this one.",
        "request_id": "f-1"})
    assert out["ok"] and out["revision_start"]["started"], out
    v = _phase(w["state"], w["parent"], "failed")
    assert "Skipping the tests" in v["error"] and v["child_run_id"] == ""
    assert "you can approve it, or request changes again" in v["recovery"] and v["can_retry"] is False
    events = _wait(lambda: (got := [r["event"] for r in rev.read(w["pdir"])])
                   and "revision_plan_failed" in got and got, "the refusal's record", 60)
    assert "revision_started" not in events
    _kept(w)


# 19 (restart during planning): a planner turn stopped mid-way shows as failed with Try again,
#   also to a restarted UI; Try again plans it and starts the revision run.
# 19 (restart during the revision run): a restarted UI follows the revision run the first UI
#   started, which keeps going and ends with a revised candidate.
def test_restarts_during_planning_and_during_the_revision_run(w):
    from tests.support.github_world import post

    state, sw = w["state"], w["switches"]
    (sw / "revision-plan-hold").write_text("on")
    first = state.start_revision(w["parent"], _record(w["pdir"], "f-2", "Refuse a per_page "
                                                      "below 1 with ValueError."))
    assert first["started"] and first["phase"] == "planning", first
    sid = first["session_id"]
    # Stopped once its process runs (the owner's Stop; a UI that ends takes its turn too).
    _wait(lambda: state.stop_turn(sid)[0] == 202, "the planner's turn to stop", 120)
    v = _phase(state, w["parent"], "failed", timeout=120)
    assert v["can_retry"] is True and v["child_run_id"] == ""
    srv, again = _restarted(w)
    try:
        v2 = again.revision_view(w["parent"])
        assert (v2["phase"], v2["can_retry"], v2["request_id"]) == ("failed", True, "f-2")
    finally:
        srv.server_close()
    (sw / "revision-plan-hold").unlink()
    (sw / "revision-hold").write_text("on")
    code, out = post(w, f"/api/run/{w['parent']}/revision", {"action": "retry",
                                                             "request_id": "retry-1"})
    assert code == 200 and out["started"], out
    v = _phase(state, w["parent"], "revising", timeout=600)
    child = v["child_run_id"]
    srv, again = _restarted(w)
    try:
        assert again.revision_view(w["parent"])["phase"] == "revising"
        (sw / "revision-hold").unlink()
        done = _phase(again, w["parent"], "ready", "failed", timeout=900)
        assert done["phase"] == "ready" and done["child_run_id"] == child, done
        assert done["candidate_commit"]
    finally:
        srv.server_close()
    state.started[child].process.wait(timeout=300)
    _kept(w)


# 20 (a plan that fails Haskap's checks, then the builder fails): the plan naming a criterion
#   the task does not have goes back to the planner, which corrects it; the revision run's
#   builder then fails, the revision ends failed with the run's reason, and the reviewed
#   candidate stays as it was.
def test_an_invalid_plan_is_sent_back_and_a_failed_builder_ends_the_revision(w):
    from harness.decide import spec_session
    from harness.decide.spec_session import VALIDATION_FEEDBACK

    state = w["state"]
    out = state.start_revision(w["parent"], _record(w["pdir"], "f-3", "PLAN-INVALID-FIRST "
                                                    "BUILDER-FAILS: refuse a per_page below 1."))
    assert out["started"], out
    v = _phase(state, w["parent"], "failed", "ready", "stopped")
    assert v["phase"] == "failed" and v["child_run_id"], v
    s = spec_session.load(state.tickets_root, out["session_id"])
    sent_back = [t.text for t in s.turns if t.who == "system"
                 and t.text.startswith(VALIDATION_FEEDBACK)]
    assert sent_back and "AC9" in sent_back[-1]
    assert v["plan"]["criteria_to_reassess"] == ["AC1", "AC2"]
    cdir = state.runs_root / v["child_run_id"]
    _wait(lambda: any(e.get("event") == "run_end" for e in _rows(cdir)), "the run's end", 600)
    assert not [e for e in _rows(cdir) if e.get("event") == "ticket_outcome"
                and e.get("status") == "awaiting_approval"]
    assert v["words"].startswith("Revision") and "did not finish" in v["words"]
    _kept(w)


# 19 and 20 (a revision run stopped, then resumed): Stop run ends the revision run as stopped,
#   said on the run it revises; a resume of it is the same revision continued from the
#   reviewed candidate, and the revision view follows it to its revised candidate.
def test_a_stopped_revision_run_resumes_as_the_same_revision(w):
    from harness.record import revision as rev

    state, sw = w["state"], w["switches"]
    (sw / "revision-hold").write_text("on")
    out = state.start_revision(w["parent"], _record(w["pdir"], "f-4", "Refuse a per_page "
                                                    "below 1 with ValueError."))
    assert out["started"], out
    child = _phase(state, w["parent"], "revising")["child_run_id"]
    # Stopped while its builder works (the hold), once its record has a round.
    _wait(lambda: (state.runs_root / child / "audit.jsonl").exists() and any(
        e.get("event") == "round_start" for e in _rows(state.runs_root / child)),
        "the revision's first round", 600)
    assert state.stop_run(child).get("ok", True) is not False
    v = _phase(state, w["parent"], "stopped", "failed", timeout=600)
    assert v["phase"] == "stopped" and "resume it" in v["recovery"], v
    (sw / "revision-hold").unlink()
    state.started[child].process.wait(timeout=300)
    again = state.resume_run(child, "resume-f-4")
    assert again["started"], again
    resumed = state.runs_root / again["run_id"]
    _wait(lambda: rev.of_run(resumed), "the resumed run's revision record", 600)
    done = _phase(state, w["parent"], "ready", "failed", "stopped", timeout=900)
    assert done["phase"] == "ready" and done["child_run_id"] == again["run_id"], json.dumps(
        [done.get("error"), [e for e in _rows(resumed) if e.get("event") in (
            "run_failed", "ticket_outcome", "revision_baseline", "builder_dropped", "gate")]])
    assert done["first_run_id"] == child
    assert rev.of_run(resumed)["parent_run_id"] == w["parent"]
    assert rev.number_of(resumed) == rev.number_of(state.runs_root / child)
    builds = [e for e in _rows(resumed) if e.get("event") == "build"]
    assert builds and builds[-1]["parent_ref"] == w["candidate"]["commit"]
    state.started[again["run_id"]].process.wait(timeout=300)
    _kept(w)
