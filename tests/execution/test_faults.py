# tests/execution/test_faults.py
# Purpose: Checks that find_context_overflow recognises a context-window overflow however the
#   SDK wraps it, and that an overflow outcome can only carry the context_overflow reason.
# Used by: pytest (scripts/run_tests.py collects it).
# A context overflow is a harness fault and must stay countable as one, apart from
# runs that a candidate lost on merit.

from __future__ import annotations

from harness.record.budget import BudgetExceeded
from harness.runtime.faults import find_context_overflow


# Stand-in for litellm's ContextWindowExceededError: find_context_overflow matches it by
# class name, so only the name has to agree.
class ContextWindowExceededError(Exception):
    pass


# Stand-in for the SDK's ConversationRunError wrapper.
class ConversationRunError(Exception):
    pass


# Builds the shape the SDK delivers: a ConversationRunError carrying the provider's
# overflow error as an argument.
# Returns: the ConversationRunError (not raised).
def _wrapped():
    try:
        raise ContextWindowExceededError("prompt is too long: 586013 > 200000")
    except ContextWindowExceededError as inner:
        return ConversationRunError("Conversation run failed for id=abc", inner)


# An overflow raised as the __cause__ of the SDK wrapper is found.
def test_an_overflow_is_found_through_the_sdk_wrapper():
    try:
        raise _wrapped() from ContextWindowExceededError("prompt is too long")
    except ConversationRunError as exc:
        assert find_context_overflow(exc) is not None


# An overflow inside an ExceptionGroup is found: reviewers run concurrently, so a fault
# can arrive grouped with others.
def test_an_overflow_is_found_inside_an_exception_group():
    group = ExceptionGroup(
        "review", [RuntimeError("provider 500"),
                   ContextWindowExceededError("prompt is too long")])
    assert find_context_overflow(group) is not None


# A provider error or a spending-limit stop is not reported as an overflow.
def test_an_unrelated_error_is_not_an_overflow():
    assert find_context_overflow(RuntimeError("provider 500")) is None
    assert find_context_overflow(BudgetExceeded("run", 1.0, 1.0, "USD")) is None


# A provider's subclass of the overflow error still counts: the base class name is
# what is matched, not the leaf class name.
def test_a_subclass_of_the_overflow_is_still_an_overflow():
    # A provider-specific leaf class, as litellm defines for some providers.
    class GeminiContextWindowExceededError(ContextWindowExceededError):
        pass

    assert find_context_overflow(GeminiContextWindowExceededError("x")) is not None


# A __context__ chain that loops back on itself ends the search with no result.
def test_a_cycle_in_the_exception_chain_terminates():
    a = RuntimeError("a")
    b = RuntimeError("b")
    a.__context__ = b
    b.__context__ = a
    assert find_context_overflow(a) is None


# TicketOutcome refuses an escalated_context_overflow status with any reason other than
# context_overflow. If an overflow were filed under "gate", a size bound that stopped
# working would look like a run the candidate lost on merit.
def test_the_overflow_reason_is_not_the_gate_reason():
    import pytest
    from pydantic import ValidationError

    from harness.pipeline import Escalation, TicketOutcome

    # The outcome model enforces this, so no handler, in the CLI or anywhere else,
    # can file an overflow under "gate".
    for wrong in ("gate", "undecided"):
        with pytest.raises(ValidationError, match="cannot carry reason"):
            TicketOutcome(ticket_id="T-1", status="escalated_context_overflow",
                          rounds_used=0,
                          escalated=Escalation(reason=wrong, detail="x"))
    TicketOutcome(ticket_id="T-1", status="escalated_context_overflow", rounds_used=0,
                  escalated=Escalation(reason="context_overflow", detail="x"))
    # That the CLI concludes with that status is driven through cmd_run in
    # tests/execution/test_run_frame.py::test_a_context_overflow_is_recorded_as_one.
