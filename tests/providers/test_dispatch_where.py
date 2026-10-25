# tests/providers/test_dispatch_where.py
# Purpose: Checks that the dispatch gate reads where a call runs (the
#   conversation, or a run's roles) as the entry check does, and that Kimi Code
#   is sent for both.
# Used by: pytest (scripts/run_tests.py collects it).

from __future__ import annotations

import pytest

from harness.agents import chain
from harness.runtime import dispatch_gate

ENTRY = chain.Entry("kimi-code", "kimi-for-coding")


# Runs dispatch_gate.decide for kimi-code with `active` set as the current chain
# entry and returns the Decision; the context variable is reset afterwards.
def _decide(active: chain.Active) -> dispatch_gate.Decision:
    token = chain.ACTIVE.set(active)
    try:
        return dispatch_gate.decide("kimi-code", auth=dispatch_gate.for_call(), state="on")
    finally:
        chain.ACTIVE.reset(token)


# dispatch_gate.for_call reports "planner" for the conversation's agents and
# "run" for a run's role, matching chain.interactive.
@pytest.mark.parametrize("active, where", [
    (chain.Active("spec", 0, ENTRY), "planner"),
    (chain.Active("designer", 0, ENTRY, "designer"), "planner"),
    (chain.Active("builder-a", 0, ENTRY, "builder"), "run"),
])
def test_the_gate_reads_where_a_call_runs_as_the_entry_check_does(active, where):
    token = chain.ACTIVE.set(active)
    try:
        assert dispatch_gate.for_call().where == where
    finally:
        chain.ACTIVE.reset(token)
    assert chain.interactive(active.agent_id, active.profile) is (where == "planner")


# Kimi Code is sent for the conversation's agents and for a run's roles alike,
# and a run's builder profile can save it as its primary model.
def test_kimi_code_is_sent_for_the_conversation_and_for_a_runs_roles(monkeypatch):
    from harness.providers import accounts, route_policy
    from harness.runtime import agent_profiles as ap

    assert route_policy.reason("kimi-code", route_policy.UNATTENDED) == ""
    for active in (chain.Active("spec", 0, ENTRY),
                   chain.Active("designer", 0, ENTRY, "designer"),
                   chain.Active("builder-a", 0, ENTRY, "builder")):
        got = _decide(active)
        assert got.ok, (active.agent_id, got.reason)
    monkeypatch.setattr(accounts, "_kimi_code_route",
                        lambda a, allowed, cwd: accounts.Route(a, True, True, "ready"))
    rts = chain._from_snapshot(chain.snapshot(["kimi-code"]))
    sel = {"route": "kimi-code", "model": "kimi-code/kimi-for-coding"}
    ap.save("builder", sel, [], rts=rts)
    assert ap.get("builder").primary == ap.normalise(sel)
