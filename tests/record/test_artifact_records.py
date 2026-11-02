# tests/record/test_artifact_records.py
# Purpose: Checks append-only artifact versions, idempotent replay, source links and revision lineage.
# Used by: pytest (scripts/run_tests.py collects it).

from __future__ import annotations

from harness.record import artifacts, jsonl


def test_live_versions_are_idempotent_and_followers_keep_the_source_version(tmp_path):
    run = tmp_path / "run"
    first = artifacts.record(run, name="model.step", kind="cad-model", step="build",
                             store="candidate:model.step", sha256="a" * 64, commit="c1")
    second = artifacts.record(run, name="model.step", kind="cad-model", step="repair",
                              store="candidate:model.step", sha256="b" * 64, commit="c2")
    assert [v["version"] for v in second["versions"]] == [1, 2]
    repeated = artifacts.record(run, name="model.step", kind="cad-model", step="repair",
                                store="candidate:model.step", sha256="b" * 64, commit="c2")
    assert len(repeated["versions"]) == 2
    assert len(jsonl.read_jsonl(run / artifacts.FILE)) == 2

    drawing = artifacts.record(run, name="model.pdf", kind="cad-drawing", step="render",
                               store="evidence:model.pdf", source_artifact=first["id"],
                               source_version=second["latest_version"], sha256="c" * 64)
    assert drawing["from"] == first["id"]
    assert drawing["from_kind"] == "cad-model"
    assert drawing["latest"]["source_artifact"] == first["id"]
    assert drawing["latest"]["source_version"] == 2


def test_non_live_artifacts_keep_one_current_version(tmp_path):
    run = tmp_path / "run"
    artifacts.record(run, name="Report", kind="report", step="report", store="rec:one")
    # Reports are live by declaration; a data artifact is not live and has one pointer.
    artifacts.record(run, name="Result", kind="data", step="analysis", store="rec:old")
    current = artifacts.record(run, name="Result", kind="data", step="analysis", store="rec:new")
    assert len(current["versions"]) == 1
    assert current["latest"]["store"] == "rec:new"
    assert len(jsonl.read_jsonl(run / artifacts.FILE)) == 3


def test_revision_lineage_reads_earlier_artifacts_without_renumbering(tmp_path):
    runs = tmp_path / "runs"
    parent, child = runs / "parent", runs / "child"
    jsonl.append(parent / "audit.jsonl", {"event": "run_start", "root_run": "parent"})
    jsonl.append(child / "audit.jsonl", {"event": "run_start", "root_run": "parent",
                                         "resumed_from": "parent"})
    old = artifacts.record(parent, name="model.step", kind="cad-model", step="build",
                           store="candidate:old", sha256="a" * 64)
    artifacts.record(child, name="model.step", kind="cad-model", step="repair",
                     store="candidate:new", sha256="b" * 64)
    got = artifacts.get(child, old["id"])
    assert [v["store"] for v in got["versions"]] == ["candidate:old", "candidate:new"]
    assert [v["version"] for v in got["versions"]] == [1, 2]
    assert len(artifacts.listing(child, lineage=False)) == 1
    assert artifacts.listing(child, lineage=False)[0]["latest"]["store"] == "candidate:new"
