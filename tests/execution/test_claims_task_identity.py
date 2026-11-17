# tests/execution/test_claims_task_identity.py
# Purpose: Checks that a ticket claim is keyed by the task's identity, not its id: tasks that
#   share an id run side by side, the same task twice is refused and recorded as a refusal to
#   start, and id-only claims of the earlier form are honoured only while they hold.
# Used by: pytest (scripts/run_tests.py collects it); tests/planning/test_criteria_evidence.py
#   imports _script and _target.
# Every task a conversation writes is T-1 (0008-T-1.md, 0009-T-1.md, ...), so a claim keyed by
# the id alone would refuse an unrelated conversation's task. The identity is the sha256 of the
# ticket file the run started from (the one run_start records). An id-only claim held by a live
# run on the same task, or on a task that cannot be told, still blocks.

from __future__ import annotations

import json
import os
import signal
import subprocess
import sys
import textwrap
from pathlib import Path

import pytest

from harness.decide import postrun
from harness.models import Ticket
from harness.runtime import claims
from harness.runtime.claims import TicketClaimed, claim_ticket, identity_of

ROOT = Path(__file__).resolve().parents[2]
A = "a" * 64
B = "b" * 64


# Starts another Python process that claims T-1 under `root` and sleeps until killed; with
# no `identity` the claim is of the earlier, id-only form.
# Returns: the running process, once it has printed that it holds the claim.
def _holder(root: Path, run_id: str, *, identity: str = "") -> subprocess.Popen:
    code = textwrap.dedent(f"""
        import sys, time
        sys.path.insert(0, {str(ROOT)!r})
        from pathlib import Path
        from harness.runtime.claims import claim_ticket
        claim_ticket(root=Path({str(root)!r}), ticket_id="T-1", run_id={run_id!r},
                     identity={identity!r})
        print("claimed", flush=True)
        time.sleep(3600)
    """)
    proc = subprocess.Popen([sys.executable, "-c", code], stdout=subprocess.PIPE, text=True)
    assert proc.stdout.readline().strip() == "claimed"
    return proc


# Kills the holder process with SIGKILL and waits for it to exit.
def _kill(proc: subprocess.Popen) -> None:
    proc.send_signal(signal.SIGKILL)
    proc.wait(timeout=10)


# Writes runs/<run_id>/audit.jsonl with a single run_start recording ticket_sha256 `sha`, so
# an id-only claim by that run can be matched to its task.
def _started_on(runs: Path, run_id: str, sha: str) -> None:
    run = runs / run_id
    run.mkdir(parents=True)
    (run / "audit.jsonl").write_text(json.dumps(
        {"event": "run_start", "ticket_path": "/t/0008-T-1.md", "ticket_sha256": sha}) + "\n")


# ------------------------------------------------------------------ the key

# Two tasks with the same id but different identities are claimed at once, in a file other
# than the id-only one; the same identity from another run is refused until the holder dies.
def test_two_tasks_that_share_an_id_are_claimed_side_by_side(tmp_path):
    proc = _holder(tmp_path, "run-a", identity=A)
    try:
        other = claim_ticket(root=tmp_path, ticket_id="T-1", run_id="run-b", identity=B)
        assert other.run_id == "run-b" and other.path != tmp_path / "T-1.claim.json"
        # The same task, from another run, while the first holds it: refused.
        with pytest.raises(TicketClaimed, match="run-a"):
            claim_ticket(root=tmp_path, ticket_id="T-1", run_id="run-c", identity=A)
    finally:
        _kill(proc)
    # The holder gone, the task is free again.
    assert claim_ticket(root=tmp_path, ticket_id="T-1", run_id="run-c", identity=A).run_id == "run-c"


# identity_of is the content hash without a file sha256 (equal for equal content, different
# for different content) and the file sha256 when given; a non-sha256 identity is rejected.
def test_a_tasks_identity_is_its_file_or_its_content():
    t1 = Ticket(id="T-1", problem="src/a.py: one thing", expected_files=["src/a.py"],
                definition_of_done="1. done")
    t2 = t1.model_copy(update={"problem": "src/b.py: another thing"})
    assert identity_of(t1) == identity_of(t1.model_copy()) != identity_of(t2)
    assert identity_of(t1, file_sha256=A) == identity_of(t2, file_sha256=A) == A
    with pytest.raises(ValueError):
        claim_ticket(root=Path("/nonexistent"), ticket_id="T-1", run_id="r", identity="../x")


# A write that fails after the lock is taken closes the descriptor: the lock is let go (the
# task can be claimed again at once) and no descriptor is left open.
@pytest.mark.parametrize("step", ["ftruncate", "pwrite"])
def test_a_failed_claim_write_lets_the_lock_go(tmp_path, monkeypatch, step):
    fds = set(os.listdir("/proc/self/fd"))

    # Stands in for the failing write call.
    def fail(*_a):
        raise OSError(28, "No space left on device")

    with monkeypatch.context() as m:
        m.setattr(claims.os, step, fail)
        with pytest.raises(OSError, match="No space left"):
            claim_ticket(root=tmp_path, ticket_id="T-1", run_id="run-a", identity=A)
    assert set(os.listdir("/proc/self/fd")) <= fds
    again = claim_ticket(root=tmp_path, ticket_id="T-1", run_id="run-b", identity=A)
    assert again.run_id == "run-b"
    again.release()


# ------------------------------------------------- claims of the earlier form

# A live id-only claim by a run whose recorded task has this identity refuses the claim, and
# the refused attempt leaves no claim of its own behind.
def test_an_earlier_claim_on_the_same_task_is_honoured(tmp_path):
    runs = tmp_path / "runs"
    _started_on(runs, "run-old", A)
    proc = _holder(runs / "claims", "run-old")          # T-1.claim.json, id only
    try:
        with pytest.raises(TicketClaimed, match="run-old"):
            claim_ticket(root=runs / "claims", ticket_id="T-1", run_id="run-new", identity=A)
        # Refused, and holding nothing: the task's own claim is let go.
        assert claim_ticket(root=runs / "claims", ticket_id="T-1", run_id="run-x",
                            identity=B).run_id == "run-x"
    finally:
        _kill(proc)


# A live id-only claim by a run recorded on another task does not block this task, and its
# file is left in place.
def test_an_earlier_claim_on_another_task_does_not_hold_this_one(tmp_path):
    runs = tmp_path / "runs"
    _started_on(runs, "run-old", B)
    proc = _holder(runs / "claims", "run-old")
    try:
        got = claim_ticket(root=runs / "claims", ticket_id="T-1", run_id="run-new", identity=A)
        assert got.run_id == "run-new"
        # Its holder's file is its holder's: left in place.
        assert (runs / "claims" / "T-1.claim.json").exists()
    finally:
        _kill(proc)


# A live id-only claim whose run has no record (so its task cannot be told) still blocks.
def test_an_earlier_claim_whose_task_cannot_be_told_is_honoured(tmp_path):
    runs = tmp_path / "runs"                         # no record of run-old at all
    proc = _holder(runs / "claims", "run-old")
    try:
        with pytest.raises(TicketClaimed, match="run-old"):
            claim_ticket(root=runs / "claims", ticket_id="T-1", run_id="run-new", identity=A)
    finally:
        _kill(proc)


# An id-only claim file nobody holds is removed when a task claims, and the new claim
# records its identity.
def test_an_earlier_claim_no_run_holds_is_cleaned_up(tmp_path):
    root = tmp_path / "runs" / "claims"
    root.mkdir(parents=True)
    old = root / "T-1.claim.json"
    old.write_text(json.dumps({"ticket_id": "T-1", "run_id": "run-gone", "pid": 2,
                               "created_at": 0}))
    got = claim_ticket(root=root, ticket_id="T-1", run_id="run-new", identity=A)
    assert got.run_id == "run-new"
    assert not old.exists()
    assert json.loads(got.path.read_text())["identity"] == A


# ------------------------------------------------------ postrun of a refused run

# A run that planned and then had its only ticket refused as held marks compare,
# rnd_compare and build as not applicable in postrun; without the refusal compare counts.
def test_a_planned_run_whose_every_ticket_was_held_reached_no_compare():
    audit = [{"event": "run_start"}, {"event": "role_started", "stage": "plan"},
             {"event": "plan", "tickets": [{"id": "T-1"}], "ticket_path": ""},
             {"event": "claim_refused", "ticket_id": "T-1", "detail": "held"},
             {"event": "run_failed", "stage": None, "outcome": "refused", "detail": "held"},
             {"event": "run_end"}]
    reasons = postrun.not_applicable(audit)
    assert {"compare", "rnd_compare", "build"} <= set(reasons), reasons
    # A planned ticket that was not held: compare was reached.
    worked = [e for e in audit if e["event"] != "claim_refused"]
    assert "compare" not in postrun.not_applicable(worked)


# ------------------------------------------- the weekly view, across T-1 runs

# The weekly aggregate joins a reviewer's block to the evidence re-run of the same run: two
# runs with alike task and candidate names do not judge each other's blocks.
def test_a_block_is_judged_on_its_own_runs_evidence_rerun():
    from harness.record.aggregates import weekly
    from tests.review_gate.test_aggregates import _rerun, _verdict

    # Builds one run's (spans, audit) pair for weekly(): no spans, and an audit with a block
    # verdict by rev1 and its evidence re-run for candidate-a.
    def run(run_id, reproduced):
        return [], [{**_verdict("rev1", "block"), "run_id": run_id},
                    {**_rerun(candidate="candidate-a", reproduced=reproduced), "run_id": run_id}]

    agg = weekly([run("run-a", False), run("run-b", True)])
    assert (agg.unsubstantiated_block_rate["rev1"].numerator,
            agg.unsubstantiated_block_rate["rev1"].denominator) == (1, 2)
    agg = weekly([run("run-a", True), run("run-b", False)])
    assert agg.unsubstantiated_block_rate["rev1"].numerator == 1


# ----------------------------------------------------------- the whole runs

