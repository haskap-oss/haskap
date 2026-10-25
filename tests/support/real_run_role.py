# tests/support/real_run_role.py
# Purpose: Drives the real harness.agents.roles.run_role with the SDK stood in for.
# Used by: tests/execution/test_orphaned_grants.py, tests/review_gate/test_tool_trace_wiring.py.
# The agent and the conversation are fakes; everything run_role does around them (what it hands
# the SDK, and when) is the real code. A tool-less role, so no confinement or hooks are involved.

from __future__ import annotations

import asyncio

from harness.agents import roles as roles_mod
from harness.models import Role


# Runs one Synthesizer turn through run_role with a fake Conversation and agent.
# Inputs: arun_raises is an exception the fake conversation raises when run; kwargs go to run_role.
# Returns: (run_role's result, what Conversation was given plus "instance", the fake).
# Side effects: monkeypatches Conversation, build_agent, _parse_finish and stopped_by_the_sdk in
#   harness.agents.roles for the test.
def drive(monkeypatch, config, tmp_path, *, arun_raises=None, **kwargs):
    seen: dict = {}

    # A fake SDK conversation that records its constructor arguments and does nothing when run.
    class _Conversation:
        agent = None
        state = None

        # Records the keyword arguments and this instance.
        def __init__(self, **kw):
            seen.update(kw)
            seen["instance"] = self

        # Ignores the message.
        def send_message(self, _m):
            pass

        # Raises `arun_raises` when given; otherwise returns at once.
        async def arun(self):
            if arun_raises is not None:
                raise arun_raises

    monkeypatch.setattr(roles_mod, "Conversation", _Conversation)
    monkeypatch.setattr(roles_mod, "build_agent", lambda **_k: object())
    monkeypatch.setattr(roles_mod, "_parse_finish", lambda *_a: None)
    monkeypatch.setattr(roles_mod, "stopped_by_the_sdk", lambda _c: True)
    from harness.agents.schemas import SynthesisOut

    run = roles_mod.run_role(
        role=Role.SYNTHESIZER, spec=config.roles[Role.SYNTHESIZER], message="m",
        response_schema=SynthesisOut, config=config, config_path=tmp_path / "p.yaml",
        **kwargs)
    return asyncio.run(run), seen
