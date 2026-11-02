# tests/record/test_person_review_lineage.py
# Purpose: Checks Person review decisions survive resume lineage and revised approval resolves parent notes.
# Used by: pytest (scripts/run_tests.py collects it).

from __future__ import annotations

from harness.record import annotations, artifacts, jsonl, person_review, revision


def test_decision_is_read_by_the_resumed_run(tmp_path):
    parent = tmp_path / "parent"
    child = tmp_path / "child"
    parent.mkdir()
    child.mkdir()
    rid = "root:phase-0:review:visit-1"
    person_review.pending(parent, rid)
    decision = person_review.decide(parent, "approved", by="owner", request_id=rid)
    jsonl.append(child / "audit.jsonl", {"event": "run_start", "resumed_from": "parent"})
    assert person_review.latest(child) == decision


def test_revised_approval_resolves_the_parent_send_back_notes(tmp_path):
    parent = tmp_path / "parent"
    child = tmp_path / "child"
    parent.mkdir()
    child.mkdir()
    model = artifacts.record(parent, name="model.step", kind="cad-model", step="build",
                             store="candidate:model.step")
    note = annotations.create(parent, text="Make the lid thicker", author="owner", anchors=[{
        "artifact": model["id"], "version": 1, "kind": "part", "parts": ["lid"]}])
    person_review.decide(parent, "sent_back", by="owner", notes=[note["id"]], revision="2")
    jsonl.append(child / "audit.jsonl", {"event": "run_start", "resumed_from": "parent"})
    assert person_review.latest(child, inherited=False)["state"] == "pending"
    assert person_review.latest(child)["state"] == "sent_back"
    [resolved] = person_review.resolve_revised(child)
    assert resolved["status"] == "resolved"
    assert resolved["revision"] == "child"
    assert annotations.get(parent, note["id"])["status"] == "resolved"


def test_revision_facts_keep_every_annotation_anchor(tmp_path):
    model = artifacts.record(tmp_path, name="model.step", kind="cad-model", step="build",
                             store="candidate:model.step")
    drawing = artifacts.record(tmp_path, name="drawing.pdf", kind="cad-drawing", step="draw",
                               store="evidence:drawing.pdf", source_artifact=model["id"],
                               source_version=1)
    anchors = [{"artifact": model["id"], "version": 1, "kind": "part", "parts": ["lid"]},
               {"artifact": drawing["id"], "version": 1, "kind": "drawing",
                "marks": [{"type": "box", "points": [[1, 2], [3, 4]]}],
                "crop": {"x": 0, "y": 0, "width": 100, "height": 100},
                "resolved_elements": [{"id": "thickness", "label": "Lid thickness"}]}]
    note = annotations.create(tmp_path, text="These do not match", author="owner", anchors=anchors)
    initial = revision.facts(tmp_path, feedback="Fix the mismatch", request_id="request-1",
                             revision=2, annotation_ids=[note["id"]])
    assert initial["annotations"][0]["anchors"] == note["anchors"]
    person_review.decide(tmp_path, "sent_back", by="owner", notes=[note["id"]], revision="2")
    facts = revision.facts(tmp_path, feedback="Fix the mismatch", request_id="request-1", revision=2)
    assert facts["annotations"][0]["anchors"] == note["anchors"]
    assert facts["annotations"][0]["anchors"][1]["marks"] == anchors[1]["marks"]
    assert facts["annotations"][0]["anchors"][1]["crop"] == anchors[1]["crop"]
    rendered = revision.facts_text(facts)
    assert "Lid thickness" in rendered
    assert "These do not match" in rendered


def test_concurrent_decisions_with_one_request_id_are_recorded_once(tmp_path):
    from concurrent.futures import ThreadPoolExecutor

    person_review.pending(tmp_path, "request-1")
    with ThreadPoolExecutor(max_workers=4) as pool:
        made = list(pool.map(lambda _n: person_review.decide(
            tmp_path, "approved", by="owner", request_id="request-1"), range(4)))
    assert {r["decision_id"] for r in made} == {made[0]["decision_id"]}
    rows = [r for r in jsonl.read_jsonl(tmp_path / person_review.FILE)
            if r.get("request_id") == "request-1" and r.get("state") == "approved"]
    assert len(rows) == 1
