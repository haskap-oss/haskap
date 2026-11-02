# tests/record/test_board.py
# Purpose: Checks attributed idempotent shared-board posts, typed attachments and lineage reads.
# Used by: pytest (scripts/run_tests.py collects it).

from __future__ import annotations

from harness.record import artifacts, board, jsonl


def test_board_posts_are_attributed_idempotent_and_carried_through_lineage(tmp_path):
    parent, child = tmp_path / "parent", tmp_path / "child"
    first = board.post(parent, author="builder-a", step="build", kind="decision",
                       text="Use the simpler interface", request_id="decision-1")
    again = board.post(parent, author="builder-a", step="build", kind="decision",
                       text="Use the simpler interface", request_id="decision-1")
    assert first == again
    jsonl.append(child / "audit.jsonl", {"event": "run_start", "resumed_from": "parent"})
    assert board.listing(child) == [first]
    assert board.listing(child, inherited=False) == []


def test_board_attachment_uses_the_artifact_journal(tmp_path):
    (tmp_path / "result.json").write_text('{"accuracy": 0.75}', encoding="utf-8")
    post = board.post(tmp_path, author="illustrator", step="plot", kind="figure",
                      text="Measured accuracy", data={"epochs": [1, 2]},
                      attachment={"name": "accuracy.svg", "store": "result.json"})
    artifact = artifacts.get(tmp_path, post["artifact"])
    assert artifact["kind"] == "figure"
    assert artifact["latest"]["sha256"]
    assert board.listing(tmp_path)[0]["data"] == {"epochs": [1, 2]}


def test_person_board_post_reaches_agent_steering_with_its_typed_payload(tmp_path):
    from harness.delegation import steering

    made = board.post(tmp_path, author="person", step="person", kind="data",
                      text="Measured result", data={"accuracy": 0.75}, request_id="person-data")
    steering.append(tmp_path, "note", text=made["text"], by="person", board_post=made)
    live = steering.Steering(tmp_path)
    live.apply_new()
    assert live.board_posts == [made]
    assert '"accuracy": 0.75' in live.preface()
