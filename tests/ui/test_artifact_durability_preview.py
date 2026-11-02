# tests/ui/test_artifact_durability_preview.py
# Purpose: Checks Preview serves only the originating run's immutable, digest-verified artifact bytes.
# Used by: pytest (scripts/run_tests.py collects it).

from __future__ import annotations

import pytest

from harness.record import artifacts, jsonl
from harness.ui import preview


def _lineage(tmp_path):
    runs = tmp_path / "runs"
    parent, child = runs / "run-parent", runs / "run-child"
    jsonl.append(parent / "audit.jsonl", {"event": "run_start", "root_run": parent.name})
    jsonl.append(child / "audit.jsonl", {"event": "run_start", "root_run": parent.name,
                                         "resumed_from": parent.name})
    return parent, child


def test_lineage_preview_reads_each_version_from_its_originating_run(tmp_path):
    parent, child = _lineage(tmp_path)
    (parent / "report.md").write_text("parent original\n", encoding="utf-8")
    first = artifacts.record(parent, name="report.md", kind="report", step="report",
                             store="report.md")
    (child / "report.md").write_text("child original\n", encoding="utf-8")
    second = artifacts.record(child, name="report.md", kind="report", step="report",
                              store="report.md")

    (parent / "report.md").write_text("parent overwritten\n", encoding="utf-8")
    (child / "report.md").write_text("child overwritten\n", encoding="utf-8")
    old_path, old_meta = preview.content(child, first["id"], 1)
    new_path, new_meta = preview.content(child, first["id"], 2)

    assert old_path.read_bytes() == b"parent original\n"
    assert new_path.read_bytes() == b"child original\n"
    assert old_path.parent != parent
    assert new_path.parent != child
    assert old_meta["run_id"] == parent.name
    assert new_meta["run_id"] == child.name
    assert len(second["versions"]) == 2


def test_preview_refuses_a_snapshot_whose_digest_changed(tmp_path):
    run = tmp_path / "run-digest"
    run.mkdir()
    (run / "report.md").write_text("recorded bytes\n", encoding="utf-8")
    recorded = artifacts.record(run, name="report.md", kind="report", step="report",
                                store="report.md")
    snapshot = run / recorded["latest"]["snapshot"]
    snapshot.write_bytes(b"tampered bytes\n")

    with pytest.raises(ValueError, match="SHA256"):
        preview.content(run, recorded["id"], 1)


def test_candidate_version_without_a_snapshot_does_not_read_a_same_named_run_file(tmp_path):
    run = tmp_path / "run-unavailable"
    run.mkdir()
    recorded = artifacts.record(run, name="model.step", kind="cad-model", step="build",
                                store="candidate:model.step")
    (run / "model.step").write_bytes(b"must not be served")

    with pytest.raises(ValueError, match="unavailable"):
        preview.content(run, recorded["id"], 1)
