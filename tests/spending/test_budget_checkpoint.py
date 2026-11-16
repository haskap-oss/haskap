# tests/spending/test_budget_checkpoint.py
# Purpose: Checks pausing at the spending threshold and continuing, once, with an
#   approval.
# Used by: pytest (scripts/run_tests.py collects it).
#
# The record-level tests drive harness.record.checkpoints directly. The journey
# runs a real sandboxed run on the scripted models, with the token counts they
# report scaled so the real pricing path reaches a small allowance; nothing is
# called or billed.

from __future__ import annotations

import json
import multiprocessing
import threading
from pathlib import Path

import pytest

from harness.record import checkpoints


# Writes one checkpoint and its budget_checkpoint audit line into `run_dir`, as a
# pause leaves them.
# Returns: the checkpoint as checkpoints.write returned it.
def _paused(run_dir: Path, envelope: float = 6.0) -> dict:
    run_dir.mkdir(parents=True, exist_ok=True)
    cp = checkpoints.write(run_dir, {"ticket_id": "T-1", "round": 1, "stage": "review",
                                     "detail": "stage 'review' spent", "spend": {"usd": 5.5},
                                     "envelope_usd": envelope, "working_usd": envelope * 0.9})
    rec = {"event": "budget_checkpoint", "ticket_id": "T-1", "round": 1, "stage": "review",
           "checkpoint_id": cp["checkpoint_id"], "sha256": cp["sha256"], "path": cp["path"],
           "detail": "x", "recorded_usd": 5.5, "envelope_usd": envelope, "working_usd": envelope * 0.9}
    with open(run_dir / "audit.jsonl", "a") as fh:
        fh.write(json.dumps(rec) + "\n")
    return cp


# Proves that a checkpoint is read only while its file matches the recorded
# digest; an edited file is no checkpoint.
def test_a_checkpoint_is_verified_against_its_digest(tmp_path):
    cp = _paused(tmp_path / "run-a")
    got = checkpoints.latest(tmp_path / "run-a")
    assert got["checkpoint_id"] == cp["checkpoint_id"] and got["content"]["stage"] == "review"
    (tmp_path / "run-a" / cp["path"]).write_text("{}")
    assert checkpoints.latest(tmp_path / "run-a") is None, "an edited checkpoint is not one"


# Proves that an approval with a wrong digest, another checkpoint id, a zero
# amount or too large an amount raises AuthorisationError and records nothing.
def test_an_approval_is_bound_to_the_latest_checkpoint_and_amount(tmp_path):
    run = tmp_path / "run-b"
    cp = _paused(run)
    for cid, sha, amount, says in ((cp["checkpoint_id"], "0" * 64, 2, "latest checkpoint"),
                                   ("cp9-other", cp["sha256"], 2, "latest checkpoint"),
                                   (cp["checkpoint_id"], cp["sha256"], 0, r"above \$0"),
                                   (cp["checkpoint_id"], cp["sha256"], 99, "at most")):
        with pytest.raises(checkpoints.AuthorisationError, match=says):
            checkpoints.approve(run, checkpoint_id=cid, checkpoint_sha=sha, amount_usd=amount,
                                key="k", base_usd=6.0)
    assert checkpoints.records(run) == [], "a refused approval appends nothing"


# Proves an approval is idempotent per key, a second tab sees the first decision,
# it is applied once (a second apply raises AuthorisationError), and ending
# afterwards reports the earlier decision.
def test_an_approval_is_recorded_once_and_applied_once(tmp_path):
    run = tmp_path / "run-c"
    cp = _paused(run)
    args = {"checkpoint_id": cp["checkpoint_id"], "checkpoint_sha": cp["sha256"],
            "amount_usd": 3.0, "base_usd": 6.0}
    first = checkpoints.approve(run, key="tab-1", **args)
    assert first["state"] == "approved" and first["envelope_after"] == 9.0
    again = checkpoints.approve(run, key="tab-1", **args)
    assert again["repeat"] and again["approval_id"] == first["approval_id"], "a resend"
    other = checkpoints.approve(run, key="tab-2", **{**args, "amount_usd": 1.0})
    assert other["already"] and other["amount_usd"] == 3.0, "another tab sees the first decision"
    applied = checkpoints.apply(run, approval_id=first["approval_id"], new_run_id="run-new")
    assert applied["state"] == "applied" and applied["new_run_id"] == "run-new"
    with pytest.raises(checkpoints.AuthorisationError, match="already applied"):
        checkpoints.apply(run, approval_id=first["approval_id"], new_run_id="run-second")
    assert [r["state"] for r in checkpoints.records(run)] == ["approved", "applied"]
    assert checkpoints.end(run, checkpoint_id=cp["checkpoint_id"], key="tab-3")["already"]


# Checks that after a checkpoint is ended a later approval is reported as already
# ended.
def test_ending_keeps_the_work_and_refuses_a_later_approval(tmp_path):
    run = tmp_path / "run-d"
    cp = _paused(run)
    assert checkpoints.end(run, checkpoint_id=cp["checkpoint_id"], key="k1")["state"] == "ended"
    late = checkpoints.approve(run, checkpoint_id=cp["checkpoint_id"], checkpoint_sha=cp["sha256"],
                               amount_usd=1.0, key="k2", base_usd=6.0)
    assert late["already"] and late["state"] == "ended"


# Proves that an approval taking the envelope above three base allowances raises
# AuthorisationError.
def test_the_total_cannot_pass_three_base_allowances(tmp_path):
    run = tmp_path / "run-e"
    cp = _paused(run, envelope=15.0)
    with pytest.raises(checkpoints.AuthorisationError, match="above the"):
        checkpoints.approve(run, checkpoint_id=cp["checkpoint_id"], checkpoint_sha=cp["sha256"],
                            amount_usd=6.0, key="k", base_usd=6.0)


# Proves that eight threads approving at once record exactly one approval.
def test_two_tabs_approving_at_once_record_one_approval(tmp_path):
    run = tmp_path / "run-f"
    cp = _paused(run)
    results = []

    # Thread body: approves the checkpoint under `key` and keeps the result.
    def go(key):
        results.append(checkpoints.approve(run, checkpoint_id=cp["checkpoint_id"],
                                           checkpoint_sha=cp["sha256"], amount_usd=2.0, key=key,
                                           base_usd=6.0))
    threads = [threading.Thread(target=go, args=(f"tab-{i}",)) for i in range(8)]
    for t in threads:
        t.start()
    for t in threads:
        t.join()
    assert [r["state"] for r in checkpoints.records(run)] == ["approved"]
    assert sum(1 for r in results if not r.get("already")) == 1


# Child process body: applies the approval and puts "applied" or "refused" on
# `out`.
def _apply_in_process(run, approval_id, new_run_id, out):
    try:
        checkpoints.apply(Path(run), approval_id=approval_id, new_run_id=new_run_id)
        out.put("applied")
    except checkpoints.AuthorisationError:
        out.put("refused")


# Proves that four forked processes applying the same approval at once apply it
# exactly once.
def test_two_resumes_racing_apply_the_approval_once(tmp_path):
    run = tmp_path / "run-g"
    cp = _paused(run)
    ap = checkpoints.approve(run, checkpoint_id=cp["checkpoint_id"], checkpoint_sha=cp["sha256"],
                             amount_usd=2.0, key="k", base_usd=6.0)
    ctx = multiprocessing.get_context("fork")
    q = ctx.Queue()
    procs = [ctx.Process(target=_apply_in_process, args=(str(run), ap["approval_id"], f"run-{i}", q))
             for i in range(4)]
    for p in procs:
        p.start()
    for p in procs:
        p.join(20)
    got = sorted(q.get(timeout=5) for _ in procs)
    assert got == ["applied", "refused", "refused", "refused"]


# --------------------------------------------------------------- the journey

