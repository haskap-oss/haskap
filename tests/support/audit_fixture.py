# tests/support/audit_fixture.py
# Purpose: Audit logs and record rows for tests, written by the real writers.
# Used by: tests/support/github_world.py, tests/support/graph_world.py, tests/support/trouble_world.py,
#   tests/support/exec_world.py, tests/execution/test_run_history.py and 89 other test modules.
# Hand-written audit.jsonl dicts would let a test's idea of an event and the pipeline's drift apart
# without either noticing (the reader tested against shapes no run produced). These go through
# AuditLog.record and the declared event classes, so a fixture that does not match the schema
# fails where it is built.

from __future__ import annotations

from pathlib import Path

from harness.record import events
from harness.record.audit import AuditLog


# A run_start event with defaults (the tools confined and the role instructions given); `kw`
# overrides any field.
def run_start(**kw) -> events.RunStart:
    # Written as this version writes them: with the tools confined and the
    # role instructions given. A test about an unconfined or unsupported log
    # passes tool_confinement=0, or role_instructions="".
    return events.RunStart(**{"objective": "o", "ticket_path": "", "config": "c",
                              "resumed_from": "", "tool_confinement": events.MIN_CONFINEMENT,
                              "role_instructions": events.ROLE_INSTRUCTIONS, **kw})


# A ticket_outcome event with `status`.
def outcome(status: str, *, ticket_id: str = "T-1", rounds_used: int = 1,
            **kw) -> events.TicketOutcome:
    return events.TicketOutcome(ticket_id=ticket_id, status=status,
                                rounds_used=rounds_used, **kw)


# A Spend summary with zero spending and a 40 USD ceiling; `kw` overrides any field.
def spend(**kw) -> events.Spend:
    return events.Spend(**{"usd": 0.0, "usd_ceiling": 40.0, "tokens": 0,
                           "usd_by_stage": {},
                           "usd_by_role": {}, "usd_by_builder": {}, **kw})


# A run_end event whose spend is spend(**kw).
def run_end(**kw) -> events.RunEnd:
    return events.RunEnd(spend=spend(**kw))


# Appends `records` to <run_dir>/audit.jsonl through AuditLog.record.
# Returns: run_dir.
def write(run_dir: Path, *records: events.AuditEvent) -> Path:
    run_dir = Path(run_dir)
    log = AuditLog(run_dir.parent, run_dir.name)
    for r in records:
        log.record(r)
    return run_dir


# Appends the run's post-run integrity result, as the run writes it: classified and bound to the
# evidence on disk now. `violations` ({"invariant", "detail"}) make it failed, indeterminate or,
# when only informational, passed with warnings.
# Returns: run_dir.
def validated(run_dir: Path, violations=()) -> Path:
    from harness.decide import integrity

    return write(run_dir, events.PostrunResult(**integrity.result_fields(
        Path(run_dir), list(violations))))


# Writes the smallest log a reader accepts as a finished run: run_start, `extra`, the outcome and
# run_end.
# Returns: run_dir.
def finished(run_dir: Path, status: str = "ready_for_pr", *extra) -> Path:
    return write(run_dir, run_start(), *extra, outcome(status), run_end())


# ------------------------------------------------------------------ factories
#
# Defaults that make a valid event; tests override only what they are about.

# A round_start event.
def round_start(round: int = 1, ticket_id: str = "T-1") -> events.RoundStart:
    return events.RoundStart(ticket_id=ticket_id, round=round)


# A build event with defaults for one passing candidate; `kw` overrides any field.
def build(**kw) -> events.Build:
    return events.Build(**{
        "ticket_id": "T-1", "round": 1, "branch": "b1", "candidate_id": "candidate-a",
        "builder_id": "builder-x", "model": "m", "family": "f", "approach": "A1",
        "files": ["a.py"], "lines_changed": 1, "diff_sha256": "0" * 64,
        "tests_passed": True, "failing_tests": [], "flaky_suspected": False,
        "base_ref": "HEAD", "base_is_root": False, "secret_findings": [],
        "dependency_changes": [], "efficacy_outcome": "verified",
        "efficacy_detail": "", "efficacy_already_failing": [],
        "unrelated_observations": [], "injection_attempt_reported": False,
        "changed_tests": [], **kw})


# A build_abstained event with defaults; `kw` overrides any field.
def abstained(**kw) -> events.BuildAbstained:
    return events.BuildAbstained(**{
        "ticket_id": "T-1", "round": 1, "branch": "b1", "candidate_id": "candidate-a",
        "builder_id": "builder-x", "model": "m", "family": "f", "approach": "A1",
        "abstain_reason": "nothing to do", "unrelated_observations": [],
        "injection_attempt_reported": False, **kw})


# A reviewer verdict with defaults (a block carries an evidence record); `kw` overrides any field.
def verdict(**kw) -> events.Verdict:
    from harness.models import EvidenceRecord

    v = kw.get("verdict", "pass")
    return events.Verdict(**{
        "ticket_id": "T-1", "round": 1, "branch": "b1", "candidate_id": "candidate-a",
        "role": "security_reviewer", "verdict": v, "model": "m", "family": "f",
        "reasoning": "r", "checked": [],
        "evidence": (EvidenceRecord(claim="it breaks", test_path="t.py",
                                    command="pytest t.py", observed="failed")
                     if v == "block" else None),
        "span_id": "s", "diff_sha256": "0" * 64, "presented_sha256": "0" * 64,
        "injection_attempt_detected": False, "partial_set": False,
        "exposure": None, "test_changes": [], "test_changes_missing": [],
        "test_changes_unexplained": [], "test_changes_lost": [], **kw})


# An evidence_rerun event; `outcome` is one of reproduced / witness_passed / inconclusive.
def rerun(**kw) -> events.EvidenceRerun:
    return events.EvidenceRerun(**{
        "ticket_id": "T-1", "round": 1, "candidate_id": "candidate-a",
        "role": "security_reviewer", "ran": True, "witness_ran": True,
        "outcome": "reproduced", "exit_code": 1, "detail": "d",
        "witness_cases": 1, "witness_passed": 0, "witness_failed": 1,
        "witness_errored": 0, "witness_skipped": 0, "other_failed": 0,
        "other_errored": 0, "attributed_without_file": 0, "repairs": [], **kw})


# An escalated event with `reason`.
def escalated(reason: str, **kw) -> events.Escalated:
    return events.Escalated(**{"ticket_id": "T-1", "reason": reason,
                               "detail": "", "rounds": 1, **kw})


# A builder_dropped event with defaults.
def builder_dropped(**kw) -> events.BuilderDropped:
    return events.BuilderDropped(**{"ticket_id": "T-1", "round": 1,
                                    "detail": "TimeoutError", "surviving": 2,
                                    "configured": 3, **kw})


# A proxy.jsonl row, as the proxy writes it (harness.runtime.proxy.call_line).
def proxy_row(**kw) -> dict:
    from harness.runtime.proxy import CallRecord, call_line

    run_id = kw.pop("run_id", "run-test")
    return call_line(CallRecord(**{
        "grant_id": "grant-a", "role": "builder", "builder_id": None,
        "provider": "openai", "route": "/responses", "status": 200, **kw}), run_id)


# A hooks.jsonl row, as pathguard writes it (harness.runtime.pathguard.hook_line).
def hook_row(tool_name: str = "terminal", decision: str = "allow", reason: str = "",
             *, session_id: str = "", working_dir: str = "", run_id: str = "run-test"
             ) -> dict:
    from harness.runtime.pathguard import hook_line

    return hook_line({"tool_name": tool_name, "session_id": session_id,
                      "working_dir": working_dir}, decision, reason, run_id=run_id)


# A spans.jsonl row, through the Span model.
def span_row(**kw) -> dict:
    from harness.record.observability import Span

    return Span(**{"run_id": "run-test", "span_id": "0" * 16, "stage": "build",
                   "role": "builder", **kw}).model_dump(mode="json")


# A role beginning; `role` and `stage` default to a builder in round 1.
def role_started(**kw) -> events.RoleStarted:
    return events.RoleStarted(**{"stage": "build", "role": "builder", "ticket_id": "T-1",
                                 "builder_id": "builder-x", "round": 1, **kw})


# The same role ending, "ok" unless said otherwise.
def role_ended(**kw) -> events.RoleEnded:
    return events.RoleEnded(**{"stage": "build", "role": "builder", "ticket_id": "T-1",
                               "builder_id": "builder-x", "round": 1, "outcome": "ok",
                               **kw})
