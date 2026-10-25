# tests/loops/test_loop_call_chain_context.py
# Purpose: Checks that a loop role call whose snapshot cannot be made for a reason other
#   than a tree mismatch (an OSError, a cancellation) raises it and leaves the chain's
#   context variables (CURRENT_AGENT, CANDIDATE_FAMILIES, EXTRA_NEEDS) as they were before
#   the call, so the next call in the same context is not routed as this one's agent.
# Used by: pytest (scripts/run_tests.py collects it).
#
# The SdkAgents is made without a run (only what the call reads before the snapshot);
# nothing is asked of a model.

from __future__ import annotations

import asyncio
from types import SimpleNamespace

import pytest

from harness.agents import chain, sdk_stages
from harness.loop import calls


# Runs one call whose snapshot raises exc; returns the chain variables after it and what
# the call raised.
def _call_failing_with(exc: BaseException, monkeypatch):
    agents = object.__new__(calls.SdkAgents)
    agents.config, agents.run_id, agents.resumed_from, agents.roles = None, "run-x", "", {}
    agents._effective = lambda agent, role: (SimpleNamespace(value="evaluator"), None)

    # Stands in for the call's workspace snapshot: raises exc.
    def snapshot(req, slot):
        raise exc

    agents._workspace = snapshot
    monkeypatch.setattr(sdk_stages, "_persistence", lambda *a, **k: {})
    req = calls.CallRequest(agent="evaluator", role="evaluator", schema="verdict", message="m",
                            identity="i", state="evaluate", iteration=1, slot="evaluator-a",
                            families=("anthropic",), images=("shot.png",), commit="c" * 40)

    # Makes the call; returns what it raised and the chain variables after it.
    async def go():
        try:
            await agents.call(req)
        except BaseException as got:  # noqa: BLE001 - returned to the test
            return got, (chain.CURRENT_AGENT.get(), chain.CANDIDATE_FAMILIES.get(),
                         chain.EXTRA_NEEDS.get())
        return None, None

    return asyncio.run(go())


# Checks both kinds of snapshot failure: each propagates and the variables are their defaults.
@pytest.mark.parametrize("exc", [OSError("no space left on device"), asyncio.CancelledError()])
def test_a_snapshot_error_resets_the_chain_variables(exc, monkeypatch):
    got, after = _call_failing_with(exc, monkeypatch)
    assert got is exc
    assert after == (chain.CURRENT_AGENT.get(), chain.CANDIDATE_FAMILIES.get(), chain.EXTRA_NEEDS.get())
    assert after == (None, None, ())
