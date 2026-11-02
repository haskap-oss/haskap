# tests/ui/test_action_progress.py
# Purpose: Checks the stage lists the Approve tab's stage indicator draws (harness.ui.action_progress)
#   against real records: each Git operation's stages as its publication journal holds them after
#   the real stages carried it out (no pull request stage for Prepare commit or Commit and push),
#   a failure placed on its step, a publisher that is gone read as stopped, never working; and a
#   revision's stages from its journal and its run's audit log, only those that happened or come
#   next (none after a refusal before planning), a quiet but living run still working, a run whose
#   process is gone stopped, and a ready one done.
# Used by: pytest (scripts/run_tests.py collects it).
#
# Publications run through harness.github.stages (authorize, execute) on the published-run world
# (tests/support/github_world.py: a bare repository and FakeGitHub stand in for GitHub). Revision
# journals and revision-run audit rows are written as the UI and a revision run write them.

from __future__ import annotations

import time
from datetime import UTC, datetime, timedelta

import pytest

from harness.github.record import read_publication
from harness.ui import action_progress as ap
from tests.support.github_world import FakeGitHub, _authorize, _execute, git

RUN = "run-1"


# The stage ids and states of progress p.
def _ids(p):
    return [(s["id"], s["state"]) for s in p["stages"]]


# Each Git operation the Approve tab offers, carried out by the real stages: its stage list is the
# operation's own stages, every one done, in the journal's order, ending "Completed"; Prepare
# commit has no push or pull request stage and Commit and push no pull request stage.
@pytest.mark.parametrize(("operation", "extra", "stages", "words"), [
    ("prepare_commit", {"head_branch": ""}, ["authorized", "validate", "prepare", "done"],
     "Commit prepared locally."),
    ("push_branch", {}, ["authorized", "validate", "prepare", "check_repository", "push", "done"],
     "Pushed to branch haskap/run-1."),
    ("open_pr", {}, ["authorized", "validate", "prepare", "check_repository", "push", "open_pr",
                     "done"], "Draft pull request #1 opened."),
    ("open_pr", {"draft": False}, ["authorized", "validate", "prepare", "check_repository", "push",
                                   "open_pr", "done"], "Pull request #1 opened."),
])
def test_each_operation_shows_only_its_own_stages(world, operation, extra, stages, words):
    a = _authorize(world, operation=operation, **extra)
    _execute(world, a)
    p = ap.publication(read_publication(RUN), alive=False)
    assert [s for s, _ in _ids(p)] == stages, p
    assert all(st == "done" for _, st in _ids(p)) and p["state"] == "done", p
    assert p["words"] == words and p["current"] == "done" and p["last_done"] == "done", p
    labels = {s["id"]: s["label"] for s in p["stages"]}
    assert labels["authorized"] == "Approval recorded" and labels["done"] == "Completed", labels
    if operation == "open_pr":
        assert labels["open_pr"] == ("Creating pull request" if extra else
                                     "Creating draft pull request"), labels
    # Every done stage has the time its record gives.
    assert all(s["at"] for s in p["stages"]), p["stages"]


# A push GitHub refused (the branch moved under a protected rule) fails on the push stage; the
# stages before it are done, the ones after it pending; nothing is said to be working.
def test_a_refused_push_fails_on_its_stage(world):
    from harness.github.publish import PublishRefused

    a = _authorize(world, operation="push_branch")
    # A branch of that name already on GitHub at another commit: the push is refused.
    base = git(world["bare"], "rev-parse", "main")
    git(world["bare"], "update-ref", "refs/heads/haskap/run-1", base)
    with pytest.raises(PublishRefused):
        _execute(world, a)
    p = ap.publication(read_publication(RUN), alive=False)
    states = dict(_ids(p))
    assert p["state"] == "failed" and p["current"] == "push", p
    assert states["push"] == "failed" and states["done"] == "pending", p
    assert all(states[s] == "done" for s in ("authorized", "validate", "prepare",
                                              "check_repository")), p
    assert p["words"].startswith("Publishing branch did not finish"), p
    assert p["waiting_for"] == "authorization"


# An authorization whose publisher holds the lock reads as working at the step its journal is at;
# the same journal with no publisher (the process is gone) reads as stopped at that step, never
# as an endless "working"; one just recorded reads as starting.
def test_alive_is_working_and_a_gone_publisher_is_stopped(world):
    from harness.github.stages import _Journal

    a = _authorize(world, operation="open_pr")
    just = ap.publication(read_publication(RUN), alive=False)
    assert just["state"] == "working" and just["current"] == "validate", just
    assert just["words"] == "Approval recorded. Validating candidate.", just
    j = _Journal(RUN, a["auth_id"])
    j.start("prepare")
    j.done("prepare", final_commit="x")
    j.start("check_repository")
    j.done("check_repository")
    j.start("push")
    alive = ap.publication(read_publication(RUN), alive=True)
    assert alive["state"] == "working" and alive["current"] == "push" and alive["alive"], alive
    assert dict(_ids(alive))["push"] == "active" and dict(_ids(alive))["check_repository"] == "done"
    assert alive["words"] == "Publishing branch.", alive
    assert alive["stage_started_at"] and not alive["quiet"], alive
    gone = ap.publication(read_publication(RUN), alive=False)
    assert gone["state"] == "stopped" and dict(_ids(gone))["push"] == "paused", gone
    assert "stopped" in gone["words"] and "Try again" in gone["words"], gone
    exited = ap.publication(read_publication(RUN), alive=False, exited=3)
    assert exited["state"] == "stopped" and "code 3" in exited["words"], exited


# Checks the words the Approve tab shows while a draft pull request is published, each from the
# record of the step the publisher is at: the approval first, then the push and the pull request,
# and the pull request's number only after GitHub answered with it (its pr_opened record).
def test_progress_words_follow_the_publishing_records(world):
    from harness.github.stages import _Journal

    a = _authorize(world, operation="open_pr")
    j = _Journal(RUN, a["auth_id"])
    said = [ap.publication(read_publication(RUN), alive=True)["words"]]
    j.start("prepare")
    said.append(ap.publication(read_publication(RUN), alive=True)["words"])
    j.done("prepare", final_commit="x")
    j.start("check_repository")
    said.append(ap.publication(read_publication(RUN), alive=True)["words"])
    j.done("check_repository")
    j.start("push")
    said.append(ap.publication(read_publication(RUN), alive=True)["words"])
    j.done("push")
    j.start("open_pr")
    said.append(ap.publication(read_publication(RUN), alive=True)["words"])
    assert said == ["Approval recorded. Validating candidate.", "Approval recorded. Preparing commit.",
                    "Checking the repository.", "Publishing branch.",
                    "Opening draft pull request."], said
    assert all("#" not in w for w in said)
    # Carried out for real: the done words name the number GitHub gave.
    _execute(world, a)
    done = ap.publication(read_publication(RUN), alive=False)
    opened = [r for r in read_publication(RUN) if r.get("event") == "pr_opened"]
    assert done["state"] == "done" and done["words"] == f"Draft pull request #{opened[-1]['number']} opened."


# Times relative to now, as records write them.
def _ts(seconds_ago=0.0):
    return (datetime.now(UTC) - timedelta(seconds=seconds_ago)).isoformat()


# A revision request's journal rows as the UI writes them up to phase: requested (facts built),
# planning, planned, started.
def _journal(upto, *, facts=True, ago=0.0):
    rows = [{"event": "revision_requested", "request_id": "rc-1", "revision": 2,
             "feedback": "Add a test.", "facts": {"files": ["a.py"]} if facts else {},
             "ts": _ts(ago + 40)}]
    if upto in ("planning", "planned", "started"):
        rows.append({"event": "revision_planning", "request_id": "rc-1", "ts": _ts(ago + 30)})
    if upto in ("planned", "started"):
        rows.append({"event": "revision_planned", "request_id": "rc-1", "ts": _ts(ago + 20)})
    if upto == "started":
        rows.append({"event": "revision_started", "request_id": "rc-1", "run_id": "run-2",
                     "ts": _ts(ago + 15)})
    return rows


REQ = {"request_id": "rc-1", "revision": 2, "requested_at": "", "phase": "planning"}


# The revision run's audit rows: its builder, its tests, its reviewers, as far as upto.
def _run_rows(upto, ago=0.0):
    rows = [{"event": "round_start", "round": 1, "ts": _ts(ago + 14)},
            {"event": "role_started", "stage": "build", "role": "builder", "ts": _ts(ago + 13)}]
    if upto in ("checks", "review", "done"):
        rows += [{"event": "role_ended", "stage": "build", "role": "builder", "outcome": "ok",
                  "ts": _ts(ago + 12)},
                 {"event": "build", "ts": _ts(ago + 11)},
                 {"event": "check_started", "check": "tests", "ts": _ts(ago + 10)}]
    if upto in ("review", "done"):
        rows += [{"event": "check_ended", "check": "tests", "outcome": "passed", "ts": _ts(ago + 9)},
                 {"event": "role_started", "stage": "review", "role": "security_reviewer",
                  "ts": _ts(ago + 8)}]
    if upto == "done":
        rows += [{"event": "verdict", "ts": _ts(ago + 7)}, {"event": "gate", "ts": _ts(ago + 6)},
                 {"event": "ticket_outcome", "status": "awaiting_approval", "ts": _ts(ago + 5)}]
    return rows


# A refusal before planning (the candidate changed, no facts built) shows only Feedback received:
# no Task Planner stage and no builder stage, and the revision is failed; while the Task Planner
# plans, Planning changes is the active stage, with the stages still to come pending; a budget
# or a clarification asked for pauses the step it waits at, and a clarification answered is done.
def test_revision_stages_follow_the_journal():
    refused = _journal("requested", facts=False) + [
        {"event": "revision_not_started", "request_id": "rc-1", "kind": "candidate_changed",
         "error": "not the candidate", "ts": _ts()}]
    p = ap.revision(REQ, {"revision": 2, "phase": "failed", "words": "Revision 2 did not finish."},
                    refused, [], alive=False)
    assert _ids(p) == [("feedback", "done")] and p["state"] == "failed", p
    planning = ap.revision(REQ, {"revision": 2, "phase": "planning"}, _journal("planning"), [],
                           alive=True)
    assert _ids(planning) == [("feedback", "done"), ("facts", "done"), ("planning", "active"),
                              ("revising", "pending"), ("checks", "pending"),
                              ("review", "pending"), ("ready", "pending")], planning
    assert planning["current"] == "planning" and planning["state"] == "working", planning
    assert planning["words"].startswith("Request received. Preparing the revision"), planning
    labels = [s["label"] for s in planning["stages"]]
    assert labels == ["Feedback received", "Reviewing existing work", "Planning changes",
                      "Revising candidate", "Running checks", "Review independently",
                      "Ready for your review"], labels
    budget = ap.revision(REQ, {"revision": 2, "phase": "needs_budget"},
                         _journal("requested") + [{"event": "revision_not_started",
                                                   "request_id": "rc-1", "kind": "budget",
                                                   "ts": _ts()}], [], alive=False)
    assert dict(_ids(budget))["planning"] == "paused" and budget["waiting_for"] == "budget", budget
    assert budget["state"] == "waiting", budget
    asked = _journal("requested") + [{"event": "revision_clarifying", "request_id": "rc-1",
                                      "session_id": "spec-c", "ts": _ts(35)}]
    clar = ap.revision(REQ, {"revision": 2, "phase": "clarifying"}, asked, [], alive=False)
    assert clar["current"] == "clarify" and dict(_ids(clar))["clarify"] == "paused", clar
    assert clar["waiting_for"] == "clarification" and clar["state"] == "waiting", clar
    assert [s["label"] for s in clar["stages"]][2] == "Waiting for clarification", clar
    answered = asked + [{"event": "revision_clarified", "request_id": "rc-1", "ts": _ts(33)},
                        {"event": "revision_planning", "request_id": "rc-1", "ts": _ts(32)}]
    after = ap.revision(REQ, {"revision": 2, "phase": "planning"}, answered, [], alive=True)
    assert _ids(after)[:4] == [("feedback", "done"), ("facts", "done"), ("clarify", "done"),
                               ("planning", "active")], after
    assert after["stages"][2]["label"] == "Clarified" and after["waiting_for"] is None, after


# The revision run's records place it: building, then its tests, then its review; each earlier
# stage done; ready once its outcome awaits approval (waiting for your authorization).
@pytest.mark.parametrize(("upto", "current"), [("build", "revising"), ("checks", "checks"),
                                               ("review", "review")])
def test_revision_run_stages_follow_its_audit_log(upto, current):
    view = {"revision": 2, "phase": "reviewing" if upto == "review" else "revising",
            "child_run_id": "run-2"}
    p = ap.revision(REQ, view, _journal("started"), _run_rows(upto), alive=True,
                    requests={"used": 7, "limit": 40})
    states = dict(_ids(p))
    assert p["current"] == current and states[current] == "active", p
    order = [s["id"] for s in p["stages"]]
    assert all(states[k] == "done" for k in order[:order.index(current)]), p
    assert all(states[k] == "pending" for k in order[order.index(current) + 1:]), p
    assert p["requests"] == {"used": 7, "limit": 40} and p["ref"]["child_run_id"] == "run-2", p
    ready = ap.revision(REQ, {"revision": 2, "phase": "ready", "child_run_id": "run-2"},
                        _journal("started"), _run_rows("done"), alive=False)
    assert all(st == "done" for _, st in _ids(ready)) and ready["state"] == "done", ready
    assert ready["current"] == "" or ready["current"] == "ready"
    assert ready["waiting_for"] == "authorization", ready


# A long revision whose process runs but has written nothing for minutes is still working (and
# said to be quiet); the same records with its process gone are stopped, the stage it was at
# marked stopped, never an endless spinner; a revision run that failed marks its stage failed.
def test_quiet_but_alive_is_working_and_a_dead_run_is_stopped():
    view = {"revision": 2, "phase": "revising", "child_run_id": "run-2"}
    beat = {"ts": _ts(2), "age": 2.0}
    quiet = ap.revision(REQ, view, _journal("started", ago=600), _run_rows("build", ago=600),
                        alive=True, heartbeat=beat)
    assert quiet["state"] == "working" and quiet["quiet"] is True and quiet["alive"], quiet
    assert quiet["heartbeat_at"] == beat["ts"] and quiet["last_record_at"], quiet
    busy = ap.revision(REQ, view, _journal("started"), _run_rows("build"), alive=True)
    assert busy["state"] == "working" and busy["quiet"] is False, busy
    dead = ap.revision(REQ, {**view, "phase": "stopped", "words": "Revision 2 was stopped."},
                       _journal("started", ago=600), _run_rows("checks", ago=600), alive=False)
    assert dead["state"] == "stopped" and dict(_ids(dead))["checks"] == "paused", dead
    assert not any(st in ("active", "pending") for _, st in _ids(dead)), dead
    gone = ap.revision(REQ, view, _journal("started"), _run_rows("checks"), alive=False)
    assert gone["state"] == "stopped" and dict(_ids(gone))["checks"] == "paused", gone
    failed = ap.revision(REQ, {**view, "phase": "failed", "words": "Revision 2 did not finish."},
                         _journal("started"), _run_rows("review"), alive=False)
    assert failed["state"] == "failed" and dict(_ids(failed))["review"] == "failed", failed


# A second round (the final checks sent the candidate back) makes Revising candidate the active
# stage again, its later stages pending, and the words name the round.
def test_a_second_round_revises_again():
    rows = _run_rows("done")[:-1] + [{"event": "round_start", "round": 2, "ts": _ts(1)},
                                     {"event": "role_started", "stage": "build",
                                      "role": "builder", "ts": _ts(0.5)}]
    p = ap.revision(REQ, {"revision": 2, "phase": "revising", "child_run_id": "run-2"},
                    _journal("started"), rows, alive=True)
    states = dict(_ids(p))
    assert p["current"] == "revising" and states["checks"] == "pending", p
    assert states["review"] == "pending" and "round 2" in p["words"], p


# The server's reading (UIState.action_progress, GET /api/run/<id>/action-progress and the live
# view) follows the publication record, with the publish lock as the publisher's liveness.
def test_the_server_reads_the_progress(ui):
    from harness.github.record import hold_lock
    from harness.github.stages import _Journal
    from tests.support.github_world import get

    a = _authorize(ui["world"], operation="push_branch")
    j = _Journal(RUN, a["auth_id"])
    j.start("prepare")
    with hold_lock(RUN) as taken:
        assert taken
        live = get(ui, f"/api/run/{RUN}/action-progress")["progress"]
        lv = get(ui, f"/api/run/{RUN}/live")["action_progress"]
    time.sleep(0.05)
    after = get(ui, f"/api/run/{RUN}/action-progress")["progress"]
    assert live["state"] == "working" and live["current"] == "prepare" and live["alive"], live
    assert lv["current"] == "prepare" and lv["kind"] == "publication", lv
    assert after["state"] == "stopped" and not after["alive"], after
    assert isinstance(ui["fake"], FakeGitHub)
