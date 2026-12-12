# tests/record/test_unified_library.py
# Purpose: Checks unified Library indexing (a host run's step outputs, uploads), deletion,
#   storage limits and tombstones.
# Used by: pytest (scripts/run_tests.py collects it).

from __future__ import annotations

from pathlib import Path
from types import SimpleNamespace

import pytest

from harness.documents import attachments
from harness.record import library, storage
from harness.ui import library_view


# Records the run output at run_dir/store (named name, of kind) the way a host run's audit log
# holds a step's output (adapter_finished), as the Library reads it
# (harness.record.library.run_outputs).
def _recorded(run_dir: Path, *, name: str, kind: str, store: str) -> None:
    from tests.support import host_records

    host_records.output(run_dir, name=name, kind=kind, path=store)


def _world(tmp_path, monkeypatch):
    monkeypatch.setenv("HASKAP_HOME", str(tmp_path / "home"))
    run_dir = tmp_path / "runs" / "run-1"
    (run_dir / "rec").mkdir(parents=True)
    (run_dir / "rec" / "report.md").write_text("same bytes", encoding="utf-8")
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
    state = SimpleNamespace(host_runs_root=run_dir.parent, tickets_root=tmp_path / "tickets")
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
        storage.check(tmp_path, 1, agent="builder-a")


def test_library_answer_filters_and_sorts(tmp_path, monkeypatch):
    run_dir, _attachment = _world(tmp_path, monkeypatch)
    state = SimpleNamespace(host_runs_root=run_dir.parent, tickets_root=tmp_path / "tickets")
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


# A host run's outputs are Library items as its audit log records them: the latest version of
# each step's output (an earlier run of the step makes way), named by its file, its kind kept,
# linked to the run's page and titled by the run's plan; a recorded path outside the run folder
# or a file no longer there is not listed, and a loop engine's artifacts.jsonl is not read.
def test_a_host_runs_outputs_are_library_items(tmp_path, monkeypatch):
    from harness.record import events
    from tests.support import host_records as hr

    monkeypatch.setenv("HASKAP_HOME", str(tmp_path / "home"))
    root = tmp_path / "host-runs"
    rid = "host-20261201-100000-aaaaaa"
    d = hr.write_run(root, rid, conversation="planner-0123456789abcdef", files={
        "host/nodes/report-1/outputs/report.md": "first draft",
        "host/nodes/report-2/outputs/report.md": "second draft",
        "host/nodes/chart-1/outputs/chart.png": "png bytes"},
        wf={**hr.plan_workflow(), "name": "CSV export"}, evs=(
        hr.finished("report", {"report": ("report", "host/nodes/report-1/outputs/report.md",
                                          "first draft")}),
        hr.finished("chart", {"chart": ("image", "host/nodes/chart-1/outputs/chart.png",
                                        "png bytes"),
                              "gone": ("image", "host/nodes/chart-1/outputs/gone.png", "x"),
                              "outside": ("image", "../elsewhere.png", "y")}),
        hr.finished("report", {"report": ("report", "host/nodes/report-2/outputs/report.md",
                                          "second draft")})))
    (tmp_path / "host-runs" / "elsewhere.png").write_text("y", encoding="utf-8")
    loop = tmp_path / "host-runs" / "run-20261019-old1"
    (loop / "rec").mkdir(parents=True)
    (loop / "rec" / "old.md").write_text("old", encoding="utf-8")
    (loop / "artifacts.jsonl").write_text(
        '{"event": "artifact", "id": "a", "name": "old.md", "kind": "report", "version": '
        '{"version": 1, "snapshot": "rec/old.md", "sha256": "", "update_key": "k"}}\n', encoding="utf-8")
    rows = library.index([root], tmp_path / "tickets")
    assert sorted((r["name"], r["kind"]) for r in rows) == [("chart.png", "image"),
                                                           ("report.md", "report")]
    report = next(r for r in rows if r["name"] == "report.md")
    assert report["sha256"] == hr.sha("second draft") and report["size"] == len("second draft")
    assert report["path"] == str((d / "host/nodes/report-2/outputs/report.md").resolve())
    [use] = report["uses"]
    assert use == {"kind": "run", "run_id": rid, "title": "CSV export",
                   "path": f"#entryrun/{rid}", "step": "report", "output": "report"}
    # The page's answer: searched by the run, its kind for a run's inputs, not used by a run
    # still going (this one has no live process and did not stop at a safe point).
    state = SimpleNamespace(host_runs_root=root, tickets_root=tmp_path / "tickets")
    answer = library_view.answer(state, search=rid)
    assert {r["name"] for r in answer["items"]} == {"report.md", "chart.png"}
    assert all(r["active_run"] == [] for r in answer["items"])
    assert next(r for r in answer["items"] if r["name"] == "report.md")["input_kind"] == "report"
    # While the run waits for the person, its files are used by an active run.
    hr.append(d, events.HostPaused(node="approve", reason="person"))
    (d / "host" / "status.json").write_text('{"status": "waiting", "node": "approve"}', encoding="utf-8")
    assert library_view.answer(state)["items"][0]["active_run"] == [rid]

