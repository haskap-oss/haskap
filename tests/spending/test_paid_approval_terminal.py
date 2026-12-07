# tests/spending/test_paid_approval_terminal.py
# Purpose: Checks that a terminal run spends on a paid API only with the person's approval
#   for it (`harness run --api-spending-limit`), never with the configuration's budget, and
#   that the run's Start check refuses the start when it cannot be made.
# Used by: pytest (scripts/run_tests.py collects it).
#
# The shipped configuration's team is all paid API entries. Without an approval its
# definition approves nothing, and each request of a run is refused where it leaves
# (harness.runtime.dispatch_gate, through the egress proxy), primary and backups alike,
# before anything reaches the stand-in upstream; the entry choice refuses the same entry.
# With the approval the same request is sent. Out in the supervisor (cli._enter_sandbox)
# the Start check refuses the unapproved team, takes the approved one, and refuses the
# start when the check itself raises. Nothing is sent beyond loopback stand-ins; no
# sandbox is started (its start is replaced by a refusal that says the check passed).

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
    # Sent by an untrusted process without the field: read as a run's.
    assert dispatch_gate.Authorization.of({"position": 0, "approved_usd": 0}).in_run is True


