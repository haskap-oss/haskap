# tests/record/test_library.py
# Purpose: Checks unified Library indexing, deletion, storage limits and tombstones.
# Used by: pytest (scripts/run_tests.py collects it).

from __future__ import annotations

from types import SimpleNamespace

import pytest

from harness.decide import attachments
from harness.record import artifacts, interruptions, library, storage
from harness.ui import library_view


def _world(tmp_path, monkeypatch):
    monkeypatch.setenv("HASKAP_HOME", str(tmp_path / "home"))
    run_dir = tmp_path / "runs" / "run-1"
    (run_dir / "rec").mkdir(parents=True)
    (run_dir / "rec" / "report.md").write_text("same bytes")
    artifacts.record(run_dir, name="report.md", kind="report", step="build", store="rec/report.md")
    original = attachments.create(tmp_path / "tickets", "same.txt", b"same bytes",
                                  attachments.Limits())
    return run_dir, original


def test_index_deduplicates_by_sha_and_delete_leaves_tombstone(tmp_path, monkeypatch):
    run_dir, _attachment = _world(tmp_path, monkeypatch)
    rows = library.index([run_dir.parent], tmp_path / "tickets")
    assert len(rows) == 1 and len(rows[0]["uses"]) == 2
    assert rows[0]["size"] == 10
    monkeypatch.setattr(library, "active_uses", lambda _roots, _row: [])
    out = library.delete([run_dir.parent], [rows[0]["id"]])
    assert out["freed"] == 10 and out["tombstones"][0]["name"] == "report.md"
    assert library.tombstone(rows[0]["sha256"])["size"] == 10
    state = SimpleNamespace(roots=[("live", run_dir.parent)], tickets_root=tmp_path / "tickets")
    assert library_view.answer(state)["items"][0]["deleted"] is True
    from harness.ui import preview

    with pytest.raises(ValueError, match="File deleted"):
        preview.content(run_dir, artifacts.artifact_id("report.md", "report", "build"), 1)


def test_active_run_file_cannot_be_deleted(tmp_path, monkeypatch):
    run_dir, _attachment = _world(tmp_path, monkeypatch)
    monkeypatch.setattr(library, "active_uses", lambda _roots, _row: ["run-1"])
    with pytest.raises(ValueError, match="active run"):
        library.delete([run_dir.parent], [library.index([run_dir.parent], tmp_path / "tickets")[0]["id"]])
    assert (run_dir / "rec" / "report.md").exists()


def test_storage_limit_pauses_for_approval_and_ends_cleanly_otherwise(tmp_path, monkeypatch):
    monkeypatch.setenv("HASKAP_HOME", str(tmp_path / "home"))
    storage.set_limit(1e-9)
    monkeypatch.setattr(storage, "used_bytes", lambda: 1)
    with pytest.raises(interruptions.PersonPaused) as caught:
        storage.check(tmp_path, 1, agent="builder-a", interrupts="approval")
    assert caught.value.request["approval_kind"] == "storage"
    with pytest.raises(storage.StorageLimitReached):
        storage.check(tmp_path, 1, agent="builder-a", interrupts="silent")


def test_library_answer_filters_and_sorts(tmp_path, monkeypatch):
    run_dir, _attachment = _world(tmp_path, monkeypatch)
    state = SimpleNamespace(roots=[("live", run_dir.parent)], tickets_root=tmp_path / "tickets")
    answer = library_view.answer(state, search="run-1", sort="biggest")
    assert len(answer["items"]) == 1 and answer["storage"]["used"] == 10
    assert library_view.answer(state, search="nothing")["items"] == []
    with pytest.raises(ValueError, match="Recent or Biggest"):
        library_view.answer(state, sort="oldest")


def test_upload_limit_is_refused_before_bytes_are_written(tmp_path, monkeypatch):
    monkeypatch.setenv("HASKAP_HOME", str(tmp_path / "home"))
    storage.set_limit(1e-9)
    monkeypatch.setattr(storage, "used_bytes", lambda: 1)
    with pytest.raises(storage.StorageLimitReached):
        attachments.create(tmp_path / "tickets", "too-big.txt", b"x", attachments.Limits())
    assert not (tmp_path / "tickets" / "attachments").exists()


def test_artifact_write_has_clean_stop_and_durable_pause(tmp_path, monkeypatch):
    run_dir = tmp_path / "run"
    (run_dir / "rec").mkdir(parents=True)
    (run_dir / "rec" / "report.md").write_text("content")
    monkeypatch.setenv("HASKAP_HOME", str(tmp_path / "home"))
    storage.set_limit(1e-9)
    monkeypatch.setattr(storage, "used_bytes", lambda: 1)
    with pytest.raises(storage.StorageLimitReached):
        artifacts.record(run_dir, name="report.md", kind="report", step="build",
                         store="rec/report.md", interrupts="silent")
    with pytest.raises(interruptions.PersonPaused):
        artifacts.record(run_dir, name="report.md", kind="report", step="build",
                         store="rec/report.md", interrupts="approval")


def test_storage_retry_records_decision_and_resumes(tmp_path, monkeypatch):
    monkeypatch.setenv("HASKAP_HOME", str(tmp_path / "home"))
    storage.set_limit(1e-9)
    monkeypatch.setattr(storage, "used_bytes", lambda: 1)
    with pytest.raises(interruptions.PersonPaused) as caught:
        storage.check(tmp_path, 1, agent="builder-a", interrupts="approval")
    made = caught.value.request
    monkeypatch.setattr("harness.record.run_dirs.find_run", lambda _roots, _id: ("live", tmp_path))
    state = SimpleNamespace(runs_root=tmp_path,
                            resume_run=lambda _id, request_id: {"started": True, "request_id": request_id})
    out = library_view.retry(state, "run-1", {"request_id": made["id"], "key": "person"})
    assert out["ok"] and out["resume"]["started"] and out["decision"]["action"] == "approved"
    assert interruptions.pending(tmp_path) == []


def test_pipeline_records_storage_limit_outcome(tmp_path):
    from harness.pipeline import _record_budget_stop

    recorded = []
    audit = SimpleNamespace(record=lambda event: recorded.append(event))
    ticket = SimpleNamespace(id="ticket-1")
    stop = storage.StorageLimitReached(1, 1, 1)
    _record_budget_stop(audit, ticket, stop, round_no=0, stage="build", rounds_used=0)
    outcome = next(row for row in recorded if row.EVENT == "ticket_outcome")
    assert outcome.status == "storage_limit_reached" and stop.recorded
