# tests/record/test_annotations.py
# Purpose: Checks multi-artifact annotations, statuses, idempotency, linked clearing and undo.
# Used by: pytest (scripts/run_tests.py collects it).

from __future__ import annotations

import pytest

from harness.record import annotations, artifacts


def _world(tmp_path):
    model = artifacts.record(tmp_path, name="model.step", kind="cad-model", step="build",
                             store="candidate:model")
    drawing = artifacts.record(tmp_path, name="model.pdf", kind="cad-drawing", step="render",
                               store="evidence:drawing", source_artifact=model["id"],
                               source_version=1)
    anchors = [{"artifact": model["id"], "version": 1, "kind": "part", "parts": ["lid"]},
               {"artifact": drawing["id"], "version": 1, "kind": "drawing",
                "marks": [{"type": "box", "box": [1, 2, 3, 4]}], "crop": {"x": 0, "y": 0}}]
    return model, drawing, anchors


def test_multi_artifact_note_statuses_and_idempotency(tmp_path):
    _model, _drawing, anchors = _world(tmp_path)
    note = annotations.create(tmp_path, text="These do not match", author="owner",
                              anchors=anchors, key="request-1")
    assert annotations.create(tmp_path, text="These do not match", author="owner",
                              anchors=anchors, key="request-1") == note
    assert len(note["anchors"]) == 2
    assert note["anchors"][0]["parts"] == ["lid"]
    assert note["anchors"][1]["crop"] == {"x": 0, "y": 0}
    [sent] = annotations.mark(tmp_path, [note["id"]], "steering", steering_id="st-1")
    assert sent["status"] == "steering" and sent["steering_id"] == "st-1"
    [back] = annotations.mark(tmp_path, [note["id"]], "sent_back", revision="rev-2")
    assert back["status"] == "sent_back" and back["revision"] == "rev-2"
    [resolved] = annotations.mark(tmp_path, [note["id"]], "resolved", revision="rev-3")
    assert resolved["status"] == "resolved" and resolved["revision"] == "rev-3"
    recorded = artifacts.get(tmp_path, artifacts.artifact_id("annotations.jsonl", "annotations", "person"))
    assert recorded["kind"] == "annotations"
    assert recorded["latest_version"] == 4


def test_clear_linked_artifacts_and_undo(tmp_path):
    model, drawing, anchors = _world(tmp_path)
    linked = annotations.create(tmp_path, text="Linked", author="owner", anchors=anchors)
    other = annotations.create(tmp_path, text="Only drawing", author="owner",
                               anchors=[anchors[1]])
    transaction = annotations.clear(tmp_path, artifact=drawing["id"])["transaction"]
    current = annotations.get(tmp_path, linked["id"])
    assert not current["cleared"]
    assert [a["artifact"] for a in current["anchors"]] == [model["id"]]
    assert annotations.get(tmp_path, other["id"]) is None
    annotations.undo(tmp_path, transaction)
    assert annotations.get(tmp_path, other["id"]) is not None
    assert annotations.get(tmp_path, linked["id"])["anchors"] == linked["anchors"]
    assert annotations.get(tmp_path, other["id"])["anchors"] == other["anchors"]

    everything = annotations.clear(tmp_path, all_run=True)["transaction"]
    assert annotations.listing(tmp_path) == []
    restored = annotations.undo(tmp_path, everything)
    assert {n["id"] for n in restored} == {linked["id"], other["id"]}
    assert {n["id"] for n in annotations.listing(tmp_path)} == {linked["id"], other["id"]}


def test_anchor_must_name_a_recorded_version(tmp_path):
    with pytest.raises(ValueError, match="recorded version"):
        annotations.create(tmp_path, text="Bad", author="owner",
                           anchors=[{"artifact": "missing", "version": 99, "kind": "part"}])


def test_subassembly_anchor_carries_exact_version_geometry_and_relationships(tmp_path):
    geometry = {"volume": 120.0, "bbox": [0, 0, 0, 60, 40, 30]}
    relation = {"a": "base", "b": "lid", "distance": 0.2}
    parts = [{"name": "base", "kind": "part", "parent": "cover", "geometry": geometry,
              "relations": [relation]},
             {"name": "lid", "kind": "part", "parent": "cover", "geometry": {},
              "relations": [relation]},
             {"name": "cover", "kind": "assembly", "parent": "enclosure",
              "children": ["base", "lid"]}]
    model = artifacts.record(tmp_path, name="assembly.step", kind="cad-model", step="build",
                             store="candidate:assembly.step", parts=parts)
    note = annotations.create(tmp_path, text="Check this assembly", author="owner", anchors=[{
        "artifact": model["id"], "version": 1, "kind": "part", "parts": ["cover"]}])
    selected = note["anchors"][0]["parts"][0]
    assert selected["kind"] == "assembly"
    assert [m["name"] for m in selected["members"]] == ["base", "lid"]
    assert selected["members"][0]["geometry"] == geometry
    assert selected["members"][0]["relations"] == [relation]
