# tests/ui/test_preview_records.py
# Purpose: Checks recorded Person review decisions produce the right terminal run state without rewriting audit history.
# Used by: pytest (scripts/run_tests.py collects it).

from __future__ import annotations

from harness.record import events, person_review
from harness.ui import reader
from tests.support import loop_world as lw


def _run(tmp_path, request_id=""):
    log = lw.audit_for(tmp_path, "run-review")
    log.record(events.TicketOutcome(ticket_id="T-1", status="awaiting_review", rounds_used=1))
    person_review.decide(log.dir, "approved", by="owner", request_id=request_id)
    return log.dir


def test_approved_report_is_complete_but_approved_mid_workflow_pause_is_not(tmp_path):
    final = reader.build_view(_run(tmp_path / "final"))
    assert final.decision.status == "report_ready"
    assert final.decision.reason == "approved in Preview"

    mid = reader.build_view(_run(tmp_path / "mid", "root:phase-0:review:visit-1"))
    assert mid.decision.status == "awaiting_review"
