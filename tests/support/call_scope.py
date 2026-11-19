# tests/support/call_scope.py
# Purpose: The call scope a test's role call is made in, as harness.agents.sdk_stages makes every
#   role call in one (terminal_net.recording): without one Haskap's terminal refuses every command.
# Used by: tests that call a role's path directly (plan_role.run_role_on_plan, roles.run_role)
#   rather than through sdk_stages.run_traced_role: tests/support/glm_coding_fixture.py,
#   tests/subscriptions/test_subscription_codex.py and others.

from __future__ import annotations

import contextlib
from pathlib import Path


# Returns: A context manager setting the scope of a call of `agent` whose run directory is
#   run_dir, unless the test already set one (that one is then kept, unchanged).
def call_scope(run_dir: Path, agent: str = "builder", *, config=None):
    from harness.runtime import terminal_net

    if terminal_net.APPROVAL.get() is not None:
        return contextlib.nullcontext()
    return terminal_net.recording(Path(run_dir), agent, config=config)
