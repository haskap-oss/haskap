# tests/review_gate/test_integrity_gate.py
# Purpose: Checks that only a run whose post-run integrity state is "passed" can be
#   approved or published: the four states (pending, passed, failed, indeterminate),
#   binding of a result to its evidence and candidate, the publisher re-reading the
#   state before each write, and the same refusal from the CLI, the approval endpoint
#   and the run page.
# Used by: pytest (scripts/run_tests.py collects it).
#
# The `world` fixture is a real git candidate behind a stand-in GitHub
# (tests/support/github_world.py) whose run validated as passed unless a test
# changes it.

from __future__ import annotations

import json
import time
from datetime import UTC, datetime
from pathlib import Path

import pytest

from harness.decide import integrity
from harness.github import auth, stages
from harness.github import client as gh_client
from harness.github import publish as pub
from harness.github.record import read_publication
from tests.support import audit_fixture as af
from tests.support.github_world import FULL, TOKEN, _publish, get, git

GUARD_MISSING = {"invariant": "pathguard-not-enforced", "detail": "builder: no guard record"}
UNMETERED = {"invariant": "unmetered-spend", "detail": "40,000 tokens charged to no span"}
REFUSED_CALL = {"invariant": "proxy-refused-a-call", "detail": "builder attempted api.example"}


# Removes every postrun_result line from the run's audit log, as it stood before the
# validation was written. Side effects: rewrites audit.jsonl.
def _without_result(run_dir: Path) -> None:
    log = run_dir / "audit.jsonl"
    keep = [ln for ln in log.read_text().splitlines()
            if json.loads(ln).get("event") != "postrun_result"]
    log.write_text("\n".join(keep) + "\n")


# Replaces the run's validation result with one carrying `violations`.
# Side effects: rewrites audit.jsonl.
def _revalidate(run_dir: Path, violations) -> None:
    _without_result(run_dir)
    af.validated(run_dir, violations)


# Writes an ended heartbeat stamped `ended_seconds_ago` seconds in the past.
def _heartbeat(run_dir: Path, *, ended_seconds_ago: float) -> None:
    ts = datetime.fromtimestamp(time.time() - ended_seconds_ago, UTC).isoformat()
    (run_dir / "heartbeat.json").write_text(json.dumps({"run_id": run_dir.name, "ts": ts,
                                                        "ended": True}))


# ------------------------------------------------------------------ the states

# Checks that a clean result is passed and permitted, a blocking violation is failed,
# a missing-guard violation is indeterminate, and no result just after the end is
# pending.
def test_the_four_states_and_what_each_permits(world):
    run_dir = world["run_dir"]
    assert integrity.state(run_dir)["state"] == "passed"
    assert integrity.refusal(integrity.state(run_dir)) is None
    _revalidate(run_dir, [UNMETERED])
    st = integrity.state(run_dir)
    assert st["state"] == "failed" and "unmetered-spend" in st["reasons"][0]
    _revalidate(run_dir, [GUARD_MISSING])
    st = integrity.state(run_dir)
    assert st["state"] == "indeterminate" and "pathguard-not-enforced" in st["reasons"][0]
    _without_result(run_dir)
    _heartbeat(run_dir, ended_seconds_ago=5)
    assert integrity.state(run_dir)["state"] == "pending"
    for st in ("failed", "indeterminate", "pending"):
        assert st in integrity.STATES


# Checks that a proxy-refused-a-call finding is a warning that leaves the state passed,
# and the run still publishes (a final commit of the candidate's tree pushed, pull request
# opened).
def test_informational_warnings_do_not_block(world):
    _revalidate(world["run_dir"], [REFUSED_CALL])
    st = integrity.state(world["run_dir"])
    assert st["state"] == "passed" and st["reasons"] == []
    assert st["warnings"] == ["proxy-refused-a-call: builder attempted api.example"]
    _publish(world)
    assert world["fake"].pulls and git(world["bare"], "rev-parse", "refs/heads/haskap/run-1^{tree}") \
        == git(world["copy"], "rev-parse", f"{world['tip']}^{{tree}}")


# Checks that a run with no result is pending while going or just ended, and becomes
# indeterminate ("never completed") once the grace period has passed.
def test_a_run_still_going_or_just_ended_is_pending_and_a_crash_never_becomes_publishable(world):
    run_dir = world["run_dir"]
    _without_result(run_dir)
    lines = (run_dir / "audit.jsonl").read_text().splitlines()
    (run_dir / "audit.jsonl").write_text("\n".join(
        ln for ln in lines if json.loads(ln).get("event") != "run_end") + "\n")
    assert integrity.state(run_dir)["state"] == "pending", "awaiting approval, not yet validated"
    af.write(run_dir, af.run_end())
    _heartbeat(run_dir, ended_seconds_ago=10)
    assert integrity.state(run_dir)["state"] == "pending"
    # Ended long ago with no result: the validation never completed.
    _heartbeat(run_dir, ended_seconds_ago=integrity.GRACE_SECONDS + 60)
    st = integrity.state(run_dir)
    assert st["state"] == "indeterminate" and "never completed" in st["reasons"][0]


# Checks that a result becomes indeterminate when the trace changed after validation
# or when more work (a later gate) was recorded after it.
def test_a_result_is_bound_to_its_evidence_and_its_candidate(world):
    run_dir = world["run_dir"]
    # Evidence the validation did not read: the trace changed afterwards.
    (run_dir / "spans.jsonl").write_text('{"span_id": "added later"}\n')
    st = integrity.state(run_dir)
    assert st["state"] == "indeterminate" and "evidence changed" in st["reasons"][0]
    (run_dir / "spans.jsonl").unlink()
    assert integrity.state(run_dir)["state"] == "passed"
    # More work after the validation: a later gate on another candidate.
    from harness.record import events

    af.write(run_dir, events.Gate(ticket_id="T-1", round=2, branch="harness/run-1/fff0000000",
                                  passed=False, failures=["human_approval"], findings=[]))
    st = integrity.state(run_dir)
    assert st["state"] == "indeterminate" and "more work after its validation" in st["reasons"][0]


# Checks that a run with only a postrun_failed record (no bound result) is indeterminate,
# its findings are not read as a result, and its audit log is not rewritten.
def test_a_run_without_a_bound_result_is_indeterminate_not_relabelled(world):
    from harness.record import events

    run_dir = world["run_dir"]
    _without_result(run_dir)
    af.write(run_dir, events.PostrunFailed(violations=[GUARD_MISSING]))
    before = (run_dir / "audit.jsonl").read_bytes()
    st = integrity.state(run_dir)
    assert st["state"] == "indeterminate"
    assert "never completed" in st["reasons"][0], st["reasons"]
    assert (run_dir / "audit.jsonl").read_bytes() == before


# ------------------------------------------------------------------ the publisher

# Checks that when the state turns failed just before the approval record, the push or the
# pull request (the publication record says which step is next), that write and every later
# one does not happen and the refusal kind is integrity_failed.
@pytest.mark.parametrize("write", ["approved", "push", "pr"])
def test_integrity_is_read_again_before_every_write(world, monkeypatch, write):
    real = integrity.state

    # Wrapper for integrity.state: the real state until the publication record reaches the
    #   step before `write` (the repository checked, the approval recorded, the branch
    #   pushed), then a failed state.
    def state(run_dir, **kw):
        st = real(run_dir, **kw)
        recs = read_publication(world["run_dir"].name)
        events_ = [r["event"] for r in recs]
        turned = {"approved": any(r.get("step") == "check_repository" and r.get("phase") == "done"
                                  for r in recs),
                  "push": "approved" in events_, "pr": "pushed" in events_}[write]
        return {**st, "state": "failed", "reasons": ["changed"]} if turned else st

    monkeypatch.setattr(integrity, "state", state)
    with pytest.raises(pub.PublishRefused) as exc:
        _publish(world)
    assert exc.value.kind == "integrity_failed"
    events_ = [r["event"] for r in read_publication(world["run_dir"].name)]
    assert ("approved" in events_) is (write != "approved")
    assert (git(world["bare"], "branch", "--list", "haskap/*") != "") is (write == "pr")
    assert world["fake"].pulls == []


# The empty repository's base branch, created only after integrity is read
# again: tests/journeys/test_new_feature_flows.py
# ::test_the_base_branch_is_not_created_without_integrity_read_just_before_it.


# ------------------------------------------------------------------ CLI and page

# Checks the terminal on a run whose integrity turned indeterminate: the removed one-step
# `harness publish --tip` exits 2 and records nothing; an authorization recorded before the
# change, carried out with `harness publish --authorization`, exits 3, pushes nothing and
# records the refusal; and the approval endpoint refuses before recording or starting
# anything.
def test_direct_cli_publication_enforces_the_same_rules(ui, monkeypatch, capsys):
    from harness import cli
    from tests.support.github_world import approve_body, viewer_of

    w, state = ui["world"], ui["state"]
    approved = stages.authorize(w["run_dir"], approve_body(ui, "run-1", w["tip"]),
                                where=w["where"], git_base=w["git_base"],
                                viewer=viewer_of(ui["fake"]))
    _revalidate(w["run_dir"], [GUARD_MISSING])
    # The stand-in's account, connected where the terminal reads it: the CLI reads the account
    # for every operation and refuses a token GitHub rejects before anything else.
    auth.save_token(TOKEN)
    monkeypatch.setattr(gh_client, "urllib_transport", ui["fake"])
    monkeypatch.setattr(cli, "_config_for", lambda args: ui["config"])
    tail = ["--github-api", state.github_api, "--github-git", state.github_git, "--", "run-1"]
    before = read_publication("run-1")
    assert cli.main(["publish", "--tip", w["tip"], "--destination", FULL, *tail]) == 2
    assert "Approve tab" in capsys.readouterr().err and read_publication("run-1") == before
    code = cli.main(["publish", "--authorization", approved["auth_id"], *tail])
    err = capsys.readouterr().err
    assert code == 3 and "integrity validation is indeterminate" in err, err
    assert git(w["bare"], "branch", "--list", "haskap/*") == ""
    rec = read_publication("run-1")
    assert rec[-1]["kind"] == "integrity_indeterminate" and rec[-1]["pushed_nothing"] is True
    # The approval endpoint refuses before recording or starting anything.
    _, r = state.git_authorize("run-1", approve_body(ui, "run-1", w["tip"]))
    assert r["started"] is False and r["kind"] == "integrity_indeterminate"
    assert len([e for e in read_publication("run-1") if e.get("event") == "authorized"]) == 1


# Checks that the live view of a failed-integrity run offers no action, says the code
# passed but the run is not eligible, shows the warnings and still serves the diff,
# and offers approve once the result is clean.
def test_the_run_page_says_the_code_passed_and_the_run_is_not_eligible(ui):
    run_dir = ui["world"]["run_dir"]
    _revalidate(run_dir, [UNMETERED, REFUSED_CALL])
    lv = get(ui, "/api/run/run-1/live")
    assert lv["integrity"]["state"] == "failed"
    assert lv["phase"]["action"] == "" and lv["phase"]["phase"] == "blocked"
    assert "The code passed its tests and reviews" in lv["phase"]["next"]
    assert "not eligible for approval or publication" in lv["phase"]["next"]
    assert lv["integrity"]["warnings"] == ["proxy-refused-a-call: builder attempted api.example"]
    d = get(ui, "/api/run/run-1/diff")
    assert d.get("patch") and d["integrity"]["state"] == "failed", "the change is still readable"
    _revalidate(run_dir, [])
    lv = get(ui, "/api/run/run-1/live")
    assert lv["integrity"]["state"] == "passed" and lv["phase"]["action"] == "approve"


# Checks that a run refused before anything ran is indeterminate with a reason that
# says so.
def test_a_refused_run_says_it_was_refused_not_that_validation_crashed(tmp_path):
    from harness.record import events

    run = af.write(tmp_path / "runs" / "run-refused", af.run_start(),
                   events.RunFailed(stage=None, outcome="refused", detail="missing API keys: X"),
                   af.run_end())
    st = integrity.state(run)
    assert st["state"] == "indeterminate" and "refused before anything ran" in st["reasons"][0]
