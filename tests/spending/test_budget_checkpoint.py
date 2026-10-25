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
import os
import threading
import time
from pathlib import Path

import pytest

from harness.record import checkpoints
from harness.workflow import stack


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

# Checks the journey through the real UI server and sandboxed runs: the run pauses
# in checkpoint mode with its finished calls recorded, one approval starts one
# continuation with a larger envelope, the same price table, the paused run's
# clock and replayed calls, and presenting the applied approval again to resume
# exits 2.
@pytest.mark.slow
def test_a_run_pauses_at_its_threshold_and_continues_once_with_an_approval(journey, monkeypatch):
    from harness.decide import spec_session
    from harness.github import auth
    from harness.ui import reader
    from tests.support import standin

    st = journey["state"]
    auth.save_token(standin.TOKEN)
    assert st.github_select(standin.FULL)["ok"]
    _, s = st.open_conversation("Pagination drops the last partial page. An empty list has no pages.",
                                "trial", "req-pause")
    sid = s["session_id"]
    for _ in range(1500):
        v = st.session_view(spec_session.load(st.tickets_root, sid))
        if not v["in_flight"] and v["turns"] and v["turns"][-1]["who"] != "human":
            break
        time.sleep(0.2)
    assert v["status"] == "ready" and v["ticket_path"], v["turns"]
    # From here on the scripted calls report enough tokens to cost money.
    monkeypatch.setenv("HASKAP_SCRIPTED_TOKENS", "10000")
    params = st.setup(stack=list(stack.DEFAULT))["parameters"]
    # Every saved profile on an API key: the allowance approved, as the setup
    # page asks before Start.
    params.update(run_usd=3.0, max_rounds=1, allowance_approved=True)
    checked = st.workflow_check(parameters=params, mode="trial", version=4)
    assert checked["ok"], [(p["path"], p["message"]) for p in checked["problems"]]
    assert checked["definition"]["budget"]["working_usd"] == 2.7
    run = st.start_run(ticket_path=Path(v["ticket_path"]).name, mode="trial",
                       workflow=checked["definition"], request_id="req-pause-run")

    # Waits up to 900 seconds for the run to stop running.
    # Returns: the run folder.
    # Errors: AssertionError when the run does not end in time.
    def finished(run_id):
        d = st.runs_root / run_id
        for _ in range(4500):
            if (d / "audit.jsonl").exists() and not reader.live_view(d)["running"]:
                return d
            time.sleep(0.2)
        raise AssertionError("the run did not end")

    first = finished(run["run_id"])
    lv = reader.live_view(first)
    assert lv["outcome"]["status"] == "paused_budget", lv["outcome"]
    cp = lv["checkpoint"]
    assert cp and cp["state"] == "pending" and cp["verified"] and cp["envelope_usd"] == 3.0
    # It paused where a threshold was reached, and says which: here research's
    # own stage threshold, which the scaled calls pass first.
    assert cp["stage"] in cp["detail"] and cp["recorded_usd"] > 0, cp
    from harness.record.jsonl import read_jsonl

    done = [json.loads(x) for x in (first / "spans.jsonl").read_text().splitlines()]
    done = [x for x in done if x.get("outcome") == "ok" and (x.get("cost_usd") or 0) > 0]
    assert done, "the calls finished before the pause are recorded, with what they cost"

    # Approve through the page's endpoint; the continuation starts once.
    body = {"checkpoint_id": cp["checkpoint_id"], "sha256": cp["sha256"], "amount_usd": 3.0,
            "key": "tab-1"}
    r = st.checkpoint_action(run["run_id"], "approve", body)
    assert r["ok"] and r["run_id"], r
    again = st.checkpoint_action(run["run_id"], "approve", {**body, "key": "tab-2"})
    assert again.get("already") and not again.get("run_id"), "a second tab starts nothing"
    second = finished(r["run_id"])
    audit = read_jsonl(second / "audit.jsonl")
    applied = next(e for e in audit if e.get("event") == "budget_authorisation_applied")
    assert applied["envelope_usd"] == 6.0 and applied["working_usd"] == 5.4
    first_audit = read_jsonl(first / "audit.jsonl")
    # One price table for both: the continuation pinned the one its origin did.
    pins = [next(e for e in log if e.get("event") == "prices_pinned") for log in (first_audit, audit)]
    assert pins[1]["sha256"] == pins[0]["sha256"] and run["run_id"] in pins[1]["taken_from"]
    # Every call admitted was charged and its hold released, in both runs.
    for log in (first_audit, audit):
        dispatched = {e["call_id"] for e in log if e.get("event") == "call_dispatched"}
        charged = {e["call_id"] for e in log if e.get("event") == "call_charged"}
        assert dispatched and dispatched == charged
        assert all(e["hold_usd"] > 0 and e["basis"] for e in log if e.get("event") == "call_dispatched")
    # The continuation's clock starts where the paused run's stopped.
    start2 = next(e for e in audit if e.get("event") == "run_start")
    end1 = [e for e in first_audit if e.get("event") == "run_end"][-1]
    assert end1["active_seconds"] > 0 and start2["deadline_used_seconds"] == end1["active_seconds"]
    # Its round was admitted on an estimate it names.
    adm = [e for e in audit if e.get("event") == "round_admission"]
    assert adm and adm[0]["admitted"] and adm[0]["basis"], adm
    # Stage thresholds rose in proportion with the envelope, so the stage that
    # stopped the run has room: the continuation got past it.
    roles = [e for e in audit if e.get("event") == "role_ended"]
    assert any(e["stage"] != cp["stage"] for e in roles), "it went on past the stage that paused it"
    spans = [json.loads(x) for x in (second / "spans.jsonl").read_text().splitlines()]
    assert any(s.get("outcome") == "replayed" for s in spans), "completed calls are reused"
    assert [x["state"] for x in checkpoints.records(first)] == ["approved", "applied"]
    end = reader.live_view(second)["outcome"]["status"]
    assert end in ("awaiting_approval", "paused_budget"), end
    # The definition's limits are what it recorded: one round, the same team.
    saved = json.loads((second / "workflow.json").read_text())
    assert saved["parameters"]["max_rounds"] == 1 and saved["parameters"]["run_usd"] == 3.0

    # The same approval presented again is refused by the supervisor.
    import subprocess
    import sys
    argv = st.cli_argv("resume", "--budget-approval", applied["approval_id"], "--", run["run_id"],
                       mode="")
    out = subprocess.run(argv, capture_output=True, text=True, timeout=300,
                         env={**os.environ}, cwd=str(Path.cwd()), check=False)
    assert out.returncode == 2 and "already applied" in out.stderr, out.stderr[-600:]
    del sys
