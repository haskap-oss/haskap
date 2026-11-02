# tests/ui/test_interruption_actions.py
# Purpose: Checks generic interruption views, idempotent decisions, acknowledgement and resume routing.
# Used by: pytest (scripts/run_tests.py collects it).

from __future__ import annotations

from types import SimpleNamespace

import pytest

from harness.record import interruptions
from harness.ui import plan_view, story
from harness.ui.server import UIState


def _world(tmp_path, monkeypatch):
    run_dir = tmp_path / "run-1"
    monkeypatch.setattr("harness.ui.reader.find_run", lambda _roots, _run_id: ("live", run_dir))
    resumes = []

    def resume(*args, **kw):
        if not any(call[1].get("request_id") == kw.get("request_id") for call in resumes):
            resumes.append((args, kw))
        return {"started": True}

    fake = SimpleNamespace(runs_root=tmp_path, roots=[("live", tmp_path)], resume_run=resume)
    return run_dir, fake, resumes


def test_question_is_decided_once_and_answered_in_conversation(tmp_path, monkeypatch):
    run_dir, fake, resumes = _world(tmp_path, monkeypatch)
    made = interruptions.request(run_dir, agent="builder-a", conversation_id="conversation-1",
                                 question="Keep the interface?", options=["yes", "no"], request_id="call-1")
    assert plan_view.step_question(run_dir)["request_id"] == made["id"]
    body = {"action": "answer", "request_id": made["id"], "answer": "yes", "key": "tab-1"}
    first = UIState.interruption_action(fake, "run-1", body)
    second = UIState.interruption_action(fake, "run-1", body)
    assert first["ok"] and first["resume"]["started"]
    assert second["decision"]["repeat"]
    assert len(resumes) == 1
    assert resumes[0][1]["answer"] == "yes"
    rows = story.timeline([], {}, {}, {}, run_dir=run_dir)
    assert any(r["kind"] == "interruption" and r["text"] == "yes" for r in rows)


def test_approval_waits_for_every_pending_request_before_resuming(tmp_path, monkeypatch):
    run_dir, fake, resumes = _world(tmp_path, monkeypatch)
    first = interruptions.request(run_dir, agent="builder-a", conversation_id="c1", question="Use VM1?",
                                  kind="approval", approval_kind="compute", request_id="approval-1")
    second = interruptions.request(run_dir, agent="builder-b", conversation_id="c2", question="More time?",
                                   kind="approval", approval_kind="time", request_id="approval-2")
    one = UIState.interruption_action(fake, "run-1", {
        "action": "approve", "request_id": first["id"], "key": "tab-1"})
    assert len(one["waiting_for"]) == 1 and resumes == []
    two = UIState.interruption_action(fake, "run-1", {
        "action": "decline", "request_id": second["id"], "key": "tab-2"})
    assert two["waiting_for"] == [] and len(resumes) == 1
    assert resumes[0][1]["answer"] == ""
    assert UIState.interruptions_answer(fake, "run-1")["requests"] == []


def test_approve_everything_run_decision_is_recorded_and_resumes(tmp_path, monkeypatch):
    run_dir, fake, resumes = _world(tmp_path, monkeypatch)
    with pytest.raises(interruptions.PersonPaused) as caught:
        interruptions.require_approval(run_dir, kind="install", key="requirements-sha",
                                       agent="builder-a", question="Install these packages?")
    made = caught.value.request
    out = UIState.interruption_action(fake, "run-1", {
        "action": "approve_run", "request_id": made["id"], "key": "tab-1"})
    assert out["ok"] and out["decision"]["action"] == "approve_run"
    assert interruptions.require_approval(run_dir, kind="install", key="requirements-sha",
                                          agent="builder-a", question="Install these packages?")
    assert len(resumes) == 1


def test_risky_action_can_be_overridden_from_the_run_page(tmp_path, monkeypatch):
    from harness.record import jsonl
    from harness.runtime import risk_checker

    run_dir, fake, resumes = _world(tmp_path, monkeypatch)
    action = {"kind": "command", "command": "bash downloaded.sh", "url": "", "host": "",
              "size_bytes": None, "sha256": "", "file_type": ""}
    jsonl.append(run_dir / risk_checker.RECORD_FILE, {
        "event": "risk_check", "decision": "block", "reason": "Downloaded code needs review.",
        "action": action, "agent": "builder-a"})
    assert UIState.interruptions_answer(fake, "run-1")["risk_checks"][0]["agent"] == "builder-a"
    out = UIState.interruption_action(fake, "run-1", {
        "action": "override_risk", "risk_action": action, "agent": "builder-a",
        "reason": "Reviewed", "key": "person-tab"})
    assert out["ok"] and out["override"]["allowed"] and len(resumes) == 1
    assert UIState.interruptions_answer(fake, "run-1")["risk_checks"] == []


def test_important_notice_toast_record_is_acknowledged_without_resume(tmp_path, monkeypatch):
    run_dir, fake, resumes = _world(tmp_path, monkeypatch)
    notice = interruptions.notify(run_dir, agent="builder-a", conversation_id="c1",
                                  text="The first build is ready", level="important", request_id="notice-1")
    body = {"action": "ack", "request_id": notice["id"], "key": "tab-1"}
    first = UIState.interruption_action(fake, "run-1", body)
    second = UIState.interruption_action(fake, "run-1", body)
    assert first["ok"] and second["ok"] and second["decision"]["repeat"]
    assert interruptions.notices(run_dir)[0]["state"] == "acknowledged"
    assert len([row for row in interruptions.history(run_dir)
                if row["event"] == "person_notice_ack"]) == 1
    assert resumes == []
