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
import time
from pathlib import Path

import pytest

from harness.decide import integrity, postrun
from harness.decide.requirement_changes import ticket_sha256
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

HOLD = '''
# ---------------------------------------------------------------- holding run A
# Run A's research waits until the test lets it go, so the other runs start
# while it holds its task.
import asyncio as _hasyncio, os as _hos
_held_then = llm_mod.litellm_acompletion
_HOLD = {hold!r}


async def _holding(**kw):
    if _HOLD and "approaches" in finish_props(kw):
        print("E2E holding", flush=True)
        for _ in range(3000):
            if _hos.path.exists(_HOLD):
                break
            await _hasyncio.sleep(0.1)
    return await _held_then(**kw)

llm_mod.litellm_acompletion = _holding
'''

TICKET = """# T-1: {headline}

<!-- haskap-ticket v2 -->
<!-- written 2026-01-01 00:00:00Z by spec -->

## Problem

src/paginate.py:total_pages floors: total_pages([1,2,3], 2) returns 1 where it must
return 2. {problem} Use ceiling division and add a regression test.

## Expected files

- src/paginate.py
- test_paginate.py

## Definition of done

1. total_pages([1,2,3], 2) == 2. 2. The suite passes.

## Notes

(none)
"""


# Creates a git repository at `where` with a floor-dividing src/paginate.py and a trivial
# test file, committed on main.
# Returns: `where`.
def _target(where: Path) -> Path:
    from tests.support.github_world import git

    (where / "src").mkdir(parents=True)
    (where / "src" / "paginate.py").write_text(
        "def total_pages(items, per_page):\n    return len(items) // per_page\n")
    (where / "test_paginate.py").write_text("def test_nothing():\n    pass\n")
    subprocess.run(["git", "init", "-q", "-b", "main", str(where)], check=True)
    git(where, "-c", "user.email=t@t", "-c", "user.name=t", "add", "-A")
    git(where, "-c", "user.email=t@t", "-c", "user.name=t", "commit", "-qm", "base")
    return where


# Writes a scripted `harness run` entry script into `where`: the standin SCRIPTED program with
# HOLD and the standin PROXIED block inserted before `from harness import cli`.
# Inputs: hold is a file path; when non-empty, the run's research call waits until that file
#   exists.
# Returns: the script path (scripted_holding.py or scripted_plain.py).
def _script(where: Path, hold: str) -> Path:
    from tests.support.standin import PROXIED, SCRIPTED

    head, tail = SCRIPTED.format(root=str(ROOT)).split("from harness import cli\n")
    path = where / f"scripted_{'holding' if hold else 'plain'}.py"
    path.write_text(head + HOLD.format(hold=hold) + PROXIED + "from harness import cli\n" + tail)
    return path


# Returns: the run's audit.jsonl records, parsed.
def _audit(runs: Path, run_id: str) -> list[dict]:
    return [json.loads(x) for x in (runs / run_id / "audit.jsonl").read_text().splitlines()]


# Provides the setting for the whole-run test: two T-1 ticket files with different content,
# a stand-in config, the subprocess environment, the runs folder and the release file path.
# Skips (or fails when HASKAP_SANDBOX_TESTS=required) without the sandbox and Landlock ABI 6.
@pytest.fixture
def world(tmp_path, monkeypatch):
    from harness.runtime import confine, sandbox
    from tests.support.standin import write_config

    can, why = sandbox.available()
    if not can or confine.abi() < 6:
        if os.environ.get("HASKAP_SANDBOX_TESTS") == "required":
            pytest.fail(f"the sandbox is required here: {why or 'no Landlock ABI 6'}")
        pytest.skip(f"no sandbox here: {why or 'no Landlock ABI 6'}")
    monkeypatch.setenv("XDG_DATA_HOME", str(tmp_path / "data"))
    tickets = tmp_path / "tickets"
    tickets.mkdir()
    first = tickets / "0008-T-1.md"
    first.write_text(TICKET.format(headline="total_pages drops the final partial page.",
                                   problem="Seen in the invoice list."))
    second = tickets / "0009-T-1.md"
    second.write_text(TICKET.format(headline="the last page of search results is missing.",
                                    problem="Seen in search, an unrelated conversation."))
    env = {**os.environ, "OPENHANDS_SUPPRESS_BANNER": "1", "PYTHONUNBUFFERED": "1",
           "ANTHROPIC_API_KEY": "sk-test", "OPENAI_API_KEY": "sk-test",
           "XDG_DATA_HOME": str(tmp_path / "data")}
    return {"tmp": tmp_path, "config": write_config(tmp_path), "tickets": tickets,
            "first": first, "second": second, "env": env, "runs": tmp_path / "runs",
            "go": tmp_path / "go"}


# Returns: the argv for `harness run` of `ticket` on `repo` through `script` with `run_id`,
#   with the person's approval to spend at the configuration's budget.
def _argv(w, script: Path, repo: Path, ticket: Path, run_id: str) -> list[str]:
    from tests.support.standin import spending_approval


    return [sys.executable, str(script), "--config", str(w["config"]),
            "--tickets-root", str(w["tickets"]), "--repo", str(repo),
            "run", "--run-id", run_id, "--ticket", str(ticket), *spending_approval(w["config"])]



# Whole runs: while run A holds its T-1 task, run B on another conversation's T-1 starts and
# finishes, and run C on A's own task is refused before any agent, recorded as a refusal to
# start; each run's claim file is keyed by the ticket sha256 its run_start recorded.
@pytest.mark.slow
def test_two_tasks_named_t1_run_together_and_the_same_task_twice_is_refused(world):
    w = world
    tmp, runs = w["tmp"], w["runs"]
    holding, plain = _script(tmp, str(w["go"])), _script(tmp, "")
    log = tmp / "run-a.log"
    with log.open("w") as out:
        a = subprocess.Popen(_argv(w, holding, _target(tmp / "repo-a"), w["first"],
                                   "run-aaaaaaaaaaaa"),
                             cwd=tmp, env=w["env"], stdout=out, stderr=subprocess.STDOUT)
    try:
        deadline = time.monotonic() + 300
        while "E2E holding" not in log.read_text(errors="replace"):
            assert a.poll() is None, log.read_text(errors="replace")[-4000:]
            assert time.monotonic() < deadline, "run A never reached its research"
            time.sleep(0.2)

        # B: another conversation's task, also T-1, on its own repository,
        # while A holds its claim. It starts and finishes.
        b = subprocess.run(_argv(w, plain, _target(tmp / "repo-b"), w["second"],
                                 "run-bbbbbbbbbbbb"),
                           cwd=tmp, env=w["env"], capture_output=True, text=True, timeout=900,
                           check=False)
        audit_b = _audit(runs, "run-bbbbbbbbbbbb")
        names_b = [e["event"] for e in audit_b]
        assert "claim_refused" not in names_b, (b.stdout + b.stderr)[-4000:]
        assert [e["status"] for e in audit_b if e["event"] == "ticket_outcome"] == \
            ["awaiting_approval"], (b.stdout + b.stderr)[-4000:]
        assert b.returncode == 0, (b.stdout + b.stderr)[-4000:]

        # C: A's own task again, from a third repository (so no working copy
        # is shared): refused at its start, before any agent, and recorded so.
        c = subprocess.run(_argv(w, plain, _target(tmp / "repo-c"), w["first"],
                                 "run-cccccccccccc"),
                           cwd=tmp, env=w["env"], capture_output=True, text=True, timeout=900,
                           check=False)
        audit_c = _audit(runs, "run-cccccccccccc")
        names_c = [e["event"] for e in audit_c]
        assert c.returncode == 1, (c.stdout + c.stderr)[-4000:]
        [refused] = [e for e in audit_c if e["event"] == "claim_refused"]
        assert "run-aaaaaaaaaaaa" in refused["detail"]
        [failed] = [e for e in audit_c if e["event"] == "run_failed"]
        assert failed["outcome"] == "refused" and failed["stage"] is None, failed
        assert not {"role_started", "approaches", "postrun_failed", "postrun_result",
                    "ticket_outcome"} & set(names_c), names_c
        assert "run_end" in names_c
        # Its integrity reads it as refused before anything ran.
        st = integrity.state(runs / "run-cccccccccccc")
        assert st["reasons"] == [("The run was refused before anything ran, so there is "
                                  "nothing to validate or approve.")], st
        assert not (runs / "run-cccccccccccc" / "spans.jsonl").exists() or not any(
            json.loads(x).get("role") for x in
            (runs / "run-cccccccccccc" / "spans.jsonl").read_text().splitlines()
            if not json.loads(x).get("tool_name"))
    finally:
        w["go"].write_text("go")
    try:
        assert a.wait(timeout=900) == 0, log.read_text(errors="replace")[-4000:]
    finally:
        if a.poll() is None:
            a.kill()
    audit_a = _audit(runs, "run-aaaaaaaaaaaa")
    assert "claim_refused" not in [e["event"] for e in audit_a]
    assert [e["status"] for e in audit_a if e["event"] == "ticket_outcome"] == ["awaiting_approval"]
    # Each run claimed its own task, by the sha256 its run_start bound.
    for run_id, ticket in (("run-aaaaaaaaaaaa", w["first"]), ("run-bbbbbbbbbbbb", w["second"])):
        [start] = [e for e in _audit(runs, run_id) if e["event"] == "run_start"]
        assert start["ticket_sha256"] == ticket_sha256(ticket.read_bytes())
        assert (runs / "claims" / f"T-1@{start['ticket_sha256']}.claim.json").is_file()
    assert not (runs / "claims" / "T-1.claim.json").exists()
    assert claims._claim_path(runs / "claims", "T-1", A).name == f"T-1@{A}.claim.json"
