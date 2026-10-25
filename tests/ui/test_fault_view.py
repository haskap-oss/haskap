# tests/ui/test_fault_view.py
# Purpose: Checks the run header's account of a Haskap fault
#   (harness.ui.fault_view.fault_of), from records written by the harness's own writer.
# Used by: pytest (scripts/run_tests.py collects it).
#
# Only Haskap's own fault counts as one; what it says is saved is in the run's folder;
# "can be resumed" follows the rule harness resume applies. Reading never writes.

from __future__ import annotations

import json
from pathlib import Path

from harness.record import events
from harness.ui import fault_view
from tests.support import audit_fixture as F

ERR = "[Errno 16] Device or resource busy: '/tmp/haskap-acceptance-abc/tree'"


# Writes a run that ended with run_failed (outcome `outcome`, detail ERR) after the
# `extra` records.
# Inputs: conversations, when true, creates a conversations folder so the run has
# something to resume.
# Returns: the run directory.
def _run(tmp_path: Path, *extra, outcome: str = "error", conversations: bool = True) -> Path:
    run = F.write(tmp_path / "runs" / "run-f", F.run_start(), F.round_start(1), *extra,
                  events.RunFailed(stage=None, outcome=outcome, detail=ERR), F.run_end())
    if conversations:
        (run / "conversations" / "c").mkdir(parents=True)
    return run


# Appends a candidate bundle entry for round `rnd` to the run's
# working-state/index.jsonl, writing the bundle file unless write is false.
def _bundle(run: Path, rnd: int, name: str, *, write: bool = True) -> None:
    ws = run / "working-state"
    ws.mkdir(exist_ok=True)
    if write:
        (ws / Path(name).name).write_bytes(b"x")
    with open(ws / "index.jsonl", "a") as fh:
        fh.write(json.dumps({"kind": "candidate", "round": rnd, "candidate_id": "candidate-a",
                             "bundle": name, "commit": str(rnd) * 40, "snapshot": "complete"}) + "\n")


# Returns every file under the run folder, keyed by relative path, with its bytes.
def _snapshot(run: Path) -> dict:
    return {p.relative_to(run).as_posix(): p.read_bytes() for p in sorted(run.rglob("*")) if p.is_file()}


# A harness fault names its error and the paths in it, lists only the saved bundles that
# exist inside the run folder, is resumable, and reading it writes nothing.
def test_a_harness_fault_names_its_error_paths_and_what_is_saved(tmp_path):
    run = _run(tmp_path)
    _bundle(run, 1, "candidate-a-r1.bundle")
    _bundle(run, 2, "candidate-a-r2.bundle")
    _bundle(run, 3, "candidate-a-r3.bundle", write=False)      # recorded, but the file is not there
    _bundle(run, 4, "../escape.bundle")                          # not a file of this folder
    before = _snapshot(run)
    f = fault_view.fault_of(run, "run_failed")
    assert _snapshot(run) == before
    assert f["kind"] == "harness" and f["error"] == ERR
    assert f["paths"] == ["/tmp/haskap-acceptance-abc/tree"]
    assert [(s["round"], s["candidate_id"]) for s in f["saved"]] == [(1, "candidate-a"), (2, "candidate-a")]
    assert f["resumable"] is True and f["records"] >= 4


# An agent failure, a provider refusal or a request bound is not reported as a harness
# fault.
def test_an_agents_stop_is_not_a_harness_fault(tmp_path):
    for outcome in ("agent_failed", "provider_refused", "request_bound"):
        run = _run(tmp_path / outcome, outcome=outcome)
        assert fault_view.fault_of(run, "run_failed") is None, outcome


# A run is resumable only when it kept conversations and its last ticket outcome, if
# any, is resumable: escalated_gate is not, interrupted is.
def test_resumable_follows_the_resume_rule(tmp_path):
    # No conversations kept: nothing to resume.
    assert fault_view.fault_of(_run(tmp_path / "a", conversations=False))["resumable"] is False
    # A run that ended with an answer is not resumed; one that was interrupted is.
    answered = _run(tmp_path / "b", F.outcome("escalated_gate"))
    assert fault_view.fault_of(answered)["resumable"] is False
    stopped = _run(tmp_path / "c", F.outcome("interrupted"))
    assert fault_view.fault_of(stopped)["resumable"] is True


# The live view carries the fault for a failed run and None for a finished one.
def test_the_live_view_carries_it(tmp_path):
    from harness.ui import reader

    run = _run(tmp_path)
    lv = reader.live_view(run)
    assert lv["fault"]["error"] == ERR
    ok = F.finished(tmp_path / "runs" / "run-ok")
    assert reader.live_view(ok)["fault"] is None
