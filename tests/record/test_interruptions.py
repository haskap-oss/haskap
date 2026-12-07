# tests/record/test_interruptions.py
# Purpose: Checks durable person interruptions, exact decisions, lineage and one-time consumption.
# Used by: pytest (scripts/run_tests.py collects it).

from __future__ import annotations

from harness.record import interruptions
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


def test_person_pause_is_not_a_budget_checkpoint(tmp_path):
    made = _request(tmp_path, kind="approval", approval_kind="compute", details={"machine": "VM1"})
    paused = interruptions.PersonPaused(made)
    assert isinstance(paused, BudgetExceeded)
    assert paused.scope == "person"
    assert paused.request == made
    assert paused.conversation_id == "conversation-1"
    assert not hasattr(paused, "checkpoint_extra")


