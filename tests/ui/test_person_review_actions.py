# tests/ui/test_person_review_actions.py
# Purpose: Checks Preview decisions route mid-workflow reviews to durable run resume, not publishing or revision.
# Used by: pytest (scripts/run_tests.py collects it).

from __future__ import annotations

from types import SimpleNamespace

from harness.record import annotations, artifacts, jsonl, person_review
from harness.ui import reader
from harness.ui.server import UIState


def test_mid_workflow_send_back_records_once_and_resumes_the_run(tmp_path, monkeypatch):
    run_dir = tmp_path / "run-1"
    run_dir.mkdir()
    rid = "root:phase-0:review:visit-1"
    jsonl.append(run_dir / "audit.jsonl", {"event": "ticket_outcome", "status": "awaiting_review"})
    person_review.pending(run_dir, rid)
    calls = []
    fake = SimpleNamespace(
        runs_root=tmp_path,
        state=SimpleNamespace(owner_email="owner@example.test"),
        preview_answer=lambda _run_id: {"artifacts": []},
        resume_run=lambda run_id, request_id: calls.append((run_id, request_id)) or {
            "started": True, "run_id": "run-2"},
        start_revision=lambda *_args: (_ for _ in ()).throw(AssertionError("no separate revision")),
    )
    monkeypatch.setattr(reader, "find_run", lambda _roots, _run_id: ("live", run_dir))
    body = {"action": "sent_back", "request_id": rid, "notes": []}
    out = UIState.person_review_action(fake, "run-1", body)
    assert out["ok"] and out["decision"]["state"] == "sent_back"
    assert calls == [("run-1", rid)]
    again = UIState.person_review_action(fake, "run-1", body)
    assert again["decision"]["decision_id"] == out["decision"]["decision_id"]
    assert len(calls) == 1


def test_steering_transitions_one_note_and_never_duplicates_delivery(tmp_path, monkeypatch):
    from harness.delegation import steering

    run_dir = tmp_path / "run-1"
    model = artifacts.record(run_dir, name="model.step", kind="cad-model", step="build",
                             store="candidate:model.step")
    note = annotations.create(run_dir, text="Thicken the lid", author="owner", anchors=[{
        "artifact": model["id"], "version": 1, "kind": "part", "parts": ["lid"]}])
    sent = []
    monkeypatch.setattr(reader, "find_run", lambda _roots, _run_id: ("live", run_dir))
    monkeypatch.setattr(steering, "append", lambda *_args, **kw: sent.append(kw["annotation"]))
    fake = SimpleNamespace(runs_root=tmp_path, state=SimpleNamespace(owner_email="owner"),
                           preview_answer=lambda _run_id: {"artifacts": []})
    body = {"action": "steer", "note_id": note["id"]}
    first = UIState.annotation_action(fake, "run-1", body)
    second = UIState.annotation_action(fake, "run-1", body)
    assert first["note"]["status"] == second["note"]["status"] == "steering"
    assert len(sent) == 1
    assert [n["id"] for n in annotations.listing(run_dir)] == [note["id"]]
