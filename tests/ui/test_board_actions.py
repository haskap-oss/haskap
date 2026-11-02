# tests/ui/test_board_actions.py
# Purpose: Checks person board posts are recorded once, delivered as steering and shown in Activity.
# Used by: pytest (scripts/run_tests.py collects it).

from __future__ import annotations

from types import SimpleNamespace

from harness.delegation import steering
from harness.ui import reader, story
from harness.ui.server import UIState


def test_person_board_post_is_steering_and_activity(tmp_path, monkeypatch):
    run_dir = tmp_path / "run-board"
    monkeypatch.setattr(reader, "find_run", lambda _roots, _run_id: ("live", run_dir))
    calls = []
    monkeypatch.setattr(steering, "append", lambda *_args, **kw: calls.append(kw))
    fake = SimpleNamespace(runs_root=tmp_path, roots=[("live", tmp_path)])
    body = {"kind": "note", "text": "Please share the measured result", "request_id": "person-1"}
    made = UIState.board_post_action(fake, "run-board", body)
    again = UIState.board_post_action(fake, "run-board", body)
    assert made["post"] == again["post"]
    assert len(calls) == 1 and calls[0]["board_post"] == made["post"]
    timeline = story.timeline([], {}, {}, {}, run_dir=run_dir)
    assert [e["text"] for e in timeline if e["kind"] == "board"] == [body["text"]]
    assert UIState.board_answer(fake, "run-board")["kinds"]
