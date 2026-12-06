# tests/subscriptions/test_request_enforcement_claude.py
# Purpose: Checks that Claude Code holds each turn to its request grant itself
#   (--max-turns per turn, harness.subscription.request_enforcement).
# Used by: pytest (scripts/run_tests.py collects it).
# Runs the pinned Claude Code against the stand-in account. A call to a tool Claude Code
# does not have is answered by Claude Code at once, with no round trip to Haskap, and
# still no turn sends a request past its grant.

from __future__ import annotations

import pytest

from harness.subscription import claude_runtime as cr
from harness.subscription import request_enforcement
from tests.subscriptions.test_claude_runtime import _turn, world  # noqa: F401
from tests.support.claude_standin import needs_claude_code

# The dormant path the provider rules keep Haskap from using, exercised
# against stand-ins only (docs/models/providers-policy.md), as test_claude_runtime.
from tests.support.policy_lift import lift_claude_relay  # noqa: F401

pytestmark = [pytest.mark.toolchain, needs_claude_code()]


# Checks, for grants of 2, 1 and 3 on one resumed session, that a turn asking for more
# tool calls than its grant sends exactly the granted number of requests and fails with
# haskapRequestBound.
def test_a_claude_code_turn_never_sends_a_request_past_its_grant(world):  # noqa: F811
    assert request_enforcement.of("claude-code").kind == request_enforcement.HARD
    session = None
    for grant in (2, 1, 3):
        world.queue(*[{"tool": "nosuch_tool", "input": {"n": i}} for i in range(grant + 3)])
        before = len(world.messages)
        rt, session, out = _turn(max_requests=grant, session=session)
        rt.close()
        assert cr.failure_of(out).code == "haskapRequestBound"
        assert len(world.messages) - before == grant and out.requests == grant, (grant, out.requests)
