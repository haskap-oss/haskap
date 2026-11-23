# tests/execution/test_claims_liveness.py
# Purpose: Checks that a ticket claim lasts exactly as long as the run holding it: a live
#   holder blocks others, a killed holder frees the ticket at once, and age never breaks it.
# Used by: pytest (scripts/run_tests.py collects it).
# A claim is a kernel lock held by the run, which the kernel drops when the run exits however
# it exits. A pid or a timestamp would not do: inside the sandbox's PID namespace a dead
# run's pid can look alive, and a time limit would let a second run break a live claim.

from __future__ import annotations

import json
import signal
import subprocess
import sys
import textwrap
from pathlib import Path

import pytest

from harness.runtime.claims import TicketClaimed, claim_ticket

ROOT = Path(__file__).resolve().parents[2]


# Starts another Python process that claims T-1 under `root` as `run_id` and then sleeps
# until it is killed.
# Returns: the running process, once it has printed that it holds the claim.
def _holder(root: Path, run_id: str) -> subprocess.Popen:
    code = textwrap.dedent(f"""
        import sys, time
        sys.path.insert(0, {str(ROOT)!r})
        from pathlib import Path
        from harness.runtime.claims import claim_ticket
        claim = claim_ticket(root=Path({str(root)!r}), ticket_id="T-1", run_id={run_id!r})
        print("claimed", flush=True)
        time.sleep(3600)
    """)
    proc = subprocess.Popen([sys.executable, "-c", code], stdout=subprocess.PIPE, text=True)
    assert proc.stdout.readline().strip() == "claimed"
    return proc


# A held claim makes another run's claim raise TicketClaimed naming the holder, and after
# release the other run gets the ticket.
def test_a_live_holder_blocks_another_run(tmp_path):
    held = claim_ticket(root=tmp_path, ticket_id="T-1", run_id="run-a")
    with pytest.raises(TicketClaimed, match="run-a"):
        claim_ticket(root=tmp_path, ticket_id="T-1", run_id="run-b")
    held.release()
    assert claim_ticket(root=tmp_path, ticket_id="T-1", run_id="run-b").run_id == "run-b"


# A holder process killed with SIGKILL frees the ticket immediately, and the new claim
# rewrites the claim file with its own run id.
def test_a_holder_killed_with_sigkill_frees_the_ticket_at_once(tmp_path):
    proc = _holder(tmp_path, "run-a")
    try:
        with pytest.raises(TicketClaimed):
            claim_ticket(root=tmp_path, ticket_id="T-1", run_id="run-b")
    finally:
        proc.send_signal(signal.SIGKILL)
        proc.wait(timeout=10)
    got = claim_ticket(root=tmp_path, ticket_id="T-1", run_id="run-b")
    assert got.run_id == "run-b"
    assert json.loads(got.path.read_text())["run_id"] == "run-b"


# A live claim still blocks after its file is rewritten with a zero timestamp and pid 2:
# the lock is the claim, not what the file says.
def test_a_claim_holds_however_old_it_is(tmp_path):
    proc = _holder(tmp_path, "run-a")
    try:
        path = tmp_path / "T-1.claim.json"
        record = json.loads(path.read_text())
        path.write_text(json.dumps({**record, "created_at": 0, "pid": 2}))
        with pytest.raises(TicketClaimed):
            claim_ticket(root=tmp_path, ticket_id="T-1", run_id="run-b")
    finally:
        proc.send_signal(signal.SIGKILL)
        proc.wait(timeout=10)


# A run restarted under the same run id after its process was killed claims its ticket again.
def test_a_restarted_run_reclaims_its_own_ticket(tmp_path):
    proc = _holder(tmp_path, "run-a")
    proc.send_signal(signal.SIGKILL)
    proc.wait(timeout=10)
    assert claim_ticket(root=tmp_path, ticket_id="T-1", run_id="run-a").run_id == "run-a"


# Releasing a claim twice is harmless and leaves the claim file in place.
def test_release_is_idempotent_and_the_file_stays(tmp_path):
    claim = claim_ticket(root=tmp_path, ticket_id="T-1", run_id="run-a")
    claim.release()
    claim.release()
    assert claim.path.exists(), "removing a lock file lets two runs lock two files"


# Windows Python has no os.pwrite: a claim is still taken and its record written there.
def test_a_claim_is_recorded_without_pwrite(tmp_path, monkeypatch):
    import os

    monkeypatch.delattr(os, "pwrite", raising=False)
    held = claim_ticket(root=tmp_path, ticket_id="T-1", run_id="run-a")
    try:
        assert json.loads(held.path.read_text(encoding="utf-8"))["run_id"] == "run-a"
    finally:
        held.release()
