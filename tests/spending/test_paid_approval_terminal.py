# tests/spending/test_paid_approval_terminal.py
# Purpose: Checks the dispatch decision for a paid API (harness.runtime.dispatch_gate): the
#   planner conversation with Haskap's paid primary is billed up to its own limit, a backup
#   there and every paid call of a run need the person's approval.
# Used by: pytest (scripts/run_tests.py collects it).
#
# Nothing is sent: only the decision is called.

from __future__ import annotations

from harness.runtime import dispatch_gate
from tests.spending.test_dispatch_gate import _post, upstream  # noqa: F401


# The conversation with Haskap's paid primary is billed up to the conversation's own
# limit; a backup there still needs the person's Allow.
def test_the_planner_conversation_keeps_its_own_rule():
    # Returns: whether the dispatch decision lets an Anthropic call at position go, in where
    # (the planner conversation or a run), with approved dollars.
    def ok(position, where, approved=0.0):
        return dispatch_gate.decide("anthropic", state="on", auth=dispatch_gate.Authorization(
            position=position, approved_usd=approved, where=where, in_run=True)).ok

    assert ok(0, "planner") and not ok(1, "planner") and ok(1, "planner", 2.0)
    assert not ok(0, "run") and ok(0, "run", 2.0)


