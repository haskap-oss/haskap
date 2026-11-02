# tests/record/test_interruptions.py
# Purpose: Checks durable person interruptions, exact decisions, lineage and one-time consumption.
# Used by: pytest (scripts/run_tests.py collects it).

from __future__ import annotations

import threading

import pytest

from harness.record import interruptions, jsonl
from harness.record.budget import BudgetExceeded


def _request(run, **changes):
    args = {
        "agent": "step-build",
        "conversation_id": "conversation-1",
        "question": "Which interface should I keep?",
        "options": ["small", "compatible"],
        "request_id": "tool-call-1",
    }
    return interruptions.request(run, **(args | changes))


def test_notices_and_requests_are_idempotent_and_digested(tmp_path):
    notice = interruptions.notify(
        tmp_path,
        agent="step-build",
        conversation_id="conversation-1",
        text="The first build is ready",
        level="important",
        request_id="notice-call-1",
    )
    assert interruptions.notify(
        tmp_path,
        agent="step-build",
        conversation_id="conversation-1",
        text="The first build is ready",
        level="important",
        request_id="notice-call-1",
    ) == notice
    made = _request(tmp_path)
    assert _request(tmp_path) == made
    assert made["id"] == made["request_id"]
    assert made["sha256"] == made["request_sha256"]
    assert interruptions.request_for(tmp_path, made["id"]) == made
    assert interruptions.pending(tmp_path) == [made]
    assert [row["event"] for row in interruptions.history(tmp_path)] == [
        "person_notice",
        "person_request",
    ]
    with pytest.raises(interruptions.InterruptionError, match="different content"):
        _request(tmp_path, question="A different question")


def test_decisions_are_exactly_bound_idempotent_and_applied_once(tmp_path):
    made = _request(tmp_path)
    with pytest.raises(interruptions.InterruptionError, match="exact person request"):
        interruptions.decide(
            tmp_path,
            request_id=made["id"],
            request_sha256="0" * 64,
            action="answered",
            key="tab-1",
            answer="compatible",
        )
    decided = interruptions.decide(
        tmp_path,
        request_id=made["id"],
        request_sha256=made["sha256"],
        action="answered",
        key="tab-1",
        answer="compatible",
    )
    repeated = interruptions.decide(
        tmp_path,
        request_id=made["id"],
        request_sha256=made["sha256"],
        action="answered",
        key="tab-1",
        answer="compatible",
    )
    other_tab = interruptions.decide(
        tmp_path,
        request_id=made["id"],
        request_sha256=made["sha256"],
        action="declined",
        key="tab-2",
    )
    assert repeated["repeat"] and repeated["decision_id"] == decided["decision_id"]
    assert other_tab["already"] and other_tab["answer"] == "compatible"
    assert interruptions.pending(tmp_path) == []
    assert interruptions.decision_for(tmp_path, "conversation-1") == {
        "request": made,
        "decision": decided,
    }
    applied = interruptions.apply_decision(
        tmp_path, request_id=made["id"], decision_id=decided["decision_id"], new_run_id="run-new"
    )
    assert applied["state"] == "applied" and applied["new_run_id"] == "run-new"
    assert interruptions.decision_for(tmp_path, "conversation-1") is None
    with pytest.raises(interruptions.InterruptionError, match="already applied"):
        interruptions.apply_decision(
            tmp_path,
            request_id=made["id"],
            decision_id=decided["decision_id"],
            new_run_id="run-other",
        )


def test_requests_decisions_and_consumption_read_through_lineage(tmp_path):
    parent, child = tmp_path / "parent", tmp_path / "child"
    made = _request(parent)
    jsonl.append(child / "audit.jsonl", {"event": "run_start", "resumed_from": "parent"})
    assert interruptions.pending(child) == [made]
    assert interruptions.pending(child, inherited=False) == []
    decided = interruptions.decide(
        child,
        request_id=made["id"],
        request_sha256=made["sha256"],
        action="answered",
        key="resume-answer",
        answer="small",
    )
    assert interruptions.decision_for(child, "conversation-1")["decision"] == decided
    interruptions.apply_decision(
        child, request_id=made["id"], decision_id=decided["decision_id"], new_run_id="child"
    )
    assert interruptions.decision_for(child, "conversation-1") is None
    assert [row["event"] for row in interruptions.history(child)] == [
        "person_request",
        "person_decision",
        "person_decision_applied",
    ]


def test_person_pause_is_not_a_budget_checkpoint(tmp_path):
    made = _request(tmp_path, kind="approval", approval_kind="compute", details={"machine": "VM1"})
    paused = interruptions.PersonPaused(made)
    assert isinstance(paused, BudgetExceeded)
    assert paused.scope == "person"
    assert paused.request == made
    assert paused.conversation_id == "conversation-1"
    assert not hasattr(paused, "checkpoint_extra")


def test_parallel_consumption_has_one_winner(tmp_path):
    made = _request(tmp_path)
    decided = interruptions.decide(
        tmp_path,
        request_id=made["id"],
        request_sha256=made["sha256"],
        action="answered",
        key="tab-1",
    )
    winners, refusals = [], []

    def consume(index):
        try:
            winners.append(
                interruptions.apply_decision(
                    tmp_path,
                    request_id=made["id"],
                    decision_id=decided["decision_id"],
                    new_run_id=f"run-{index}",
                )
            )
        except interruptions.InterruptionError:
            refusals.append(index)

    threads = [threading.Thread(target=consume, args=(index,)) for index in range(6)]
    for thread in threads:
        thread.start()
    for thread in threads:
        thread.join()
    assert len(winners) == 1
    assert len(refusals) == 5
    assert len([
        row for row in interruptions.history(tmp_path)
        if row["event"] == "person_decision_applied"
    ]) == 1


def test_important_notice_is_acknowledged_once(tmp_path):
    notice = interruptions.notify(tmp_path, agent="builder-a", conversation_id="c1",
                                  text="Review the resource request", level="important",
                                  request_id="notice-1")
    assert interruptions.notices(tmp_path)[0]["state"] == "open"
    ack = interruptions.acknowledge(tmp_path, request_id=notice["id"], key="tab-1")
    again = interruptions.acknowledge(tmp_path, request_id=notice["id"], key="tab-1")
    assert again["repeat"] and again["id"] == ack["id"]
    assert interruptions.notices(tmp_path)[0]["state"] == "acknowledged"
