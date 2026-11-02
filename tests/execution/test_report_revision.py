# tests/execution/test_report_revision.py
# Purpose: Checks a viewable non-candidate result can enter the checked revision path without a fabricated git baseline.
# Used by: pytest (scripts/run_tests.py collects it).

from __future__ import annotations

from types import SimpleNamespace

from harness.cli import _revision_setup
from harness.record import revision


def test_report_revision_needs_no_candidate_commit_or_tree(tmp_path):
    run = tmp_path / "run-report"
    run.mkdir()
    request_id = "request-report"
    plan = {"must_change": ["Answer the Preview notes in the report"]}
    note = {"id": "note-1", "text": "Correct the dimension",
            "anchors": [{"artifact": "art-1", "version": 1, "kind": "drawing",
                         "crop": {"x": 10, "y": 20, "width": 160, "height": 110},
                         "resolved_elements": [{"id": "lid", "label": "Lid thickness"}]}]}
    revision.append(run, {"event": "revision_requested", "request_id": request_id,
                          "revision": 2, "feedback": "Correct the marked report",
                          "candidate": {}, "facts": {"task": {}, "annotations": [note]}})
    revision.append(run, {"event": "revision_planned", "request_id": request_id,
                          "plan": plan, "plan_sha256": revision.plan_sha256(plan),
                          "ticket_path": "", "ticket_sha256": ""})
    revision.append(run, {"event": "revision_started", "request_id": request_id,
                          "revision": 2, "run_id": "run-revised"})
    records = [{"event": "run_start", "ticket_path": "ticket.md"},
               {"event": "ticket_outcome", "status": "awaiting_review"}]
    args = SimpleNamespace(revision=request_id, new_run_id="run-revised")
    assert _revision_setup(args, run, records, None) == ""
    assert args.revision_info["baseline"]["commit"] == ""
    assert args.revision_info["parent_run_id"] == run.name
    assert args.revision_info["request_id"] == request_id
    assert "Lid thickness" in args.revision_info["instructions"]
    assert '"width": 160' in args.revision_info["instructions"]
