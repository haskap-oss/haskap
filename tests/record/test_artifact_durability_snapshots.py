# tests/record/test_artifact_durability_snapshots.py
# Purpose: Checks immutable per-version artifact snapshots and their inclusion in durable archives.
# Used by: pytest (scripts/run_tests.py collects it).

from __future__ import annotations

import hashlib

from harness.decide.archive import archive_run
from harness.record import artifacts, jsonl


def test_overwriting_one_report_keeps_distinct_immutable_versions(tmp_path):
    run = tmp_path / "run-reports"
    run.mkdir()
    report = run / "report.md"
    report.write_text("first report\n", encoding="utf-8")
    first = artifacts.record(run, name="report.md", kind="report", step="report",
                             store="report.md")
    report.write_text("second report\n", encoding="utf-8")
    second = artifacts.record(run, name="report.md", kind="report", step="report",
                              store="report.md")

    assert [v["version"] for v in second["versions"]] == [1, 2]
    assert first["latest"]["snapshot"] != second["latest"]["snapshot"]
    assert first["latest"]["run_id"] == second["latest"]["run_id"] == run.name
    for version, content in zip(second["versions"], (b"first report\n", b"second report\n")):
        snapshot = run / version["snapshot"]
        assert snapshot.read_bytes() == content
        assert version["sha256"] == hashlib.sha256(content).hexdigest()
        assert version["content_status"] == "recorded"

    repeated = artifacts.record(run, name="report.md", kind="report", step="report",
                                store="report.md")
    assert len(repeated["versions"]) == 2
    assert len(jsonl.read_jsonl(run / artifacts.FILE)) == 2


def test_candidate_content_uses_only_the_commit_tree_and_missing_sources_are_recorded(tmp_path):
    run = tmp_path / "run-candidate"
    commit = "a" * 40
    source = run / "loop" / "trees" / commit[:16] / "model.step"
    source.parent.mkdir(parents=True)
    source.write_bytes(b"committed model")
    recorded = artifacts.record(run, name="model.step", kind="cad-model", step="build",
                                store="candidate:model.step", commit=commit)
    snapshot = run / recorded["latest"]["snapshot"]
    assert snapshot.read_bytes() == b"committed model"

    source.unlink()
    (run / "model.step").write_bytes(b"unrelated working-copy file")
    assert snapshot.read_bytes() == b"committed model"
    missing = artifacts.record(run, name="other.step", kind="cad-model", step="build",
                               store="candidate:model.step")
    assert missing["latest"]["snapshot"] == ""
    assert missing["latest"]["content_status"] == "unavailable"
    assert missing["latest"]["run_id"] == run.name


def test_archive_contains_recorded_snapshots_and_journal_but_not_loop_records(tmp_path):
    runs = tmp_path / "runs"
    run = runs / "run-archive"
    run.mkdir(parents=True)
    (run / "audit.jsonl").write_text('{"event":"run_start"}\n', encoding="utf-8")
    (run / "spans.jsonl").write_text('{"stage":"report"}\n', encoding="utf-8")
    (run / "report.md").write_text("durable report\n", encoding="utf-8")
    recorded = artifacts.record(run, name="report.md", kind="report", step="report",
                                store="report.md")
    unrelated = run / "loop" / "unrelated.txt"
    unrelated.parent.mkdir()
    unrelated.write_text("not an artifact snapshot\n", encoding="utf-8")

    result = archive_run(runs_root=runs, run_id=run.name,
                         destination_root=tmp_path / "durable", secrets={})

    snapshot = recorded["latest"]["snapshot"]
    assert artifacts.FILE in result.files
    assert snapshot in result.files
    assert (result.path / snapshot).read_bytes() == b"durable report\n"
    assert "loop/unrelated.txt" not in result.files
    assert not (result.path / unrelated.relative_to(run)).exists()
