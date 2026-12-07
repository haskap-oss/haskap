# tests/record/test_unified_library.py
# Purpose: Checks unified Library indexing, deletion, storage limits and tombstones.
# Used by: pytest (scripts/run_tests.py collects it).

from __future__ import annotations

from pathlib import Path
from types import SimpleNamespace

import pytest

from harness.documents import attachments
from harness.record import library, storage
from harness.ui import library_view


# Records the run output at run_dir/store (named name, of kind) the way a run's record holds it
# (artifacts.jsonl and the version's snapshot), as the Library reads it
# (harness.record.artifacts.listing).
def _recorded(run_dir: Path, *, name: str, kind: str, store: str) -> None:
    import hashlib
    import json
    from datetime import UTC, datetime

    data = (run_dir / store).read_bytes()
    digest = hashlib.sha256(data).hexdigest()
    aid = f"{kind}-{name}"
    snap = f"artifact-versions/{aid}/v000001-{digest}"
    (run_dir / snap).parent.mkdir(parents=True, exist_ok=True)
    (run_dir / snap).write_bytes(data)
    version = {"version": 1, "at": datetime.now(UTC).isoformat(timespec="seconds"),
               "step": "build", "store": store, "sha256": digest, "run_id": run_dir.name,
               "snapshot": snap, "content_status": "recorded", "update_key": digest}
    with (run_dir / "artifacts.jsonl").open("a", encoding="utf-8") as f:
        f.write(json.dumps({"event": "artifact", "id": aid, "name": name, "kind": kind,
                            "step": "build", "version": version}) + "\n")


def _world(tmp_path, monkeypatch):
    monkeypatch.setenv("HASKAP_HOME", str(tmp_path / "home"))
    run_dir = tmp_path / "runs" / "run-1"
    (run_dir / "rec").mkdir(parents=True)
    (run_dir / "rec" / "report.md").write_text("same bytes")
    _recorded(run_dir, name="report.md", kind="report", store="rec/report.md")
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


def test_active_run_file_cannot_be_deleted(tmp_path, monkeypatch):
    run_dir, _attachment = _world(tmp_path, monkeypatch)
    monkeypatch.setattr(library, "active_uses", lambda _roots, _row: ["run-1"])
    with pytest.raises(ValueError, match="active run"):
        library.delete([run_dir.parent], [library.index([run_dir.parent], tmp_path / "tickets")[0]["id"]])
    assert (run_dir / "rec" / "report.md").exists()


def test_storage_limit_ends_a_write_cleanly(tmp_path, monkeypatch):
    monkeypatch.setenv("HASKAP_HOME", str(tmp_path / "home"))
    storage.set_limit(1e-9)
    monkeypatch.setattr(storage, "used_bytes", lambda: 1)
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


