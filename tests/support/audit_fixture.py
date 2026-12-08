# tests/support/audit_fixture.py
# Purpose: Audit logs and record rows for tests, written by the real writers.
# Used by: tests that write a run's audit log or proxy rows (run_start, verdict, write, proxy_row).
# Hand-written audit.jsonl dicts would let a test's idea of an event and the pipeline's drift apart
# without either noticing (the reader tested against shapes no run produced). These go through
# AuditLog.record and the declared event classes, so a fixture that does not match the schema
# fails where it is built.

from __future__ import annotations

from pathlib import Path

from harness.record import events
from harness.record.audit import AuditLog


# A run_start with defaults; `kw` overrides any field.
def run_start(**kw) -> events.RunStart:
    return events.RunStart(**{"objective": "o", "ticket_path": "", "config": "c",
                              "resumed_from": "", **kw})


# Appends `records` to <run_dir>/audit.jsonl through AuditLog.record.
# Returns: run_dir.
def write(run_dir: Path, *records: events.AuditEvent) -> Path:
    run_dir = Path(run_dir)
    log = AuditLog(run_dir.parent, run_dir.name)
    for r in records:
        log.record(r)
    return run_dir


# ------------------------------------------------------------------ factories
#
# Defaults that make a valid event; tests override only what they are about.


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


# A proxy.jsonl row, as the proxy writes it (harness.runtime.proxy.call_line).
def proxy_row(**kw) -> dict:
    from harness.runtime.proxy import CallRecord, call_line

    run_id = kw.pop("run_id", "run-test")
    return call_line(CallRecord(**{
        "grant_id": "grant-a", "role": "builder", "builder_id": None,
        "provider": "openai", "route": "/responses", "status": 200, **kw}), run_id)


