# tests/providers/test_recovery_paid_primary.py
# Purpose: Checks the paused-run panel for an agent whose first chain entry is a paid API
#   route in a run approved no allowance: the entry reads "needs_allowance" and not usable
#   (as the dispatch gate refuses any paid entry of a run without one), Retry now is off,
#   and Approve says that a run started without an allowance cannot be given one. With an
#   allowance approved, the same entry is usable.
# Used by: pytest (scripts/run_tests.py collects it).
#
# Stand-in saved parameters and checkpoint; a stand-in key is saved for the route. Nothing
# reaches a provider.

from __future__ import annotations

from pathlib import Path

from harness.providers import accounts
from harness.runtime import dispatch_gate, provider_keys
from harness.subscription import continuation as cont

CLAUDE = {"route": "anthropic", "model": "anthropic/claude-sonnet-5"}


# The panel for builder-a, paused, whose chain is CLAUDE alone, with the given parameters;
# `content` adds to the checkpoint's content (its allowance figures).
def _recovery(monkeypatch, content=None, **more):
    params = {"agents": {"builder-a": {"profile": "builder", "chain": [dict(CLAUDE)]}},
              "run_usd": 1.0, **more}
    monkeypatch.setattr(cont, "_saved_params", lambda run_dir: params)
    cp = {"content": {"kind": "plan_limit", "agent": "builder-a", "chain": {"agent": "builder-a"},
                      **(content or {})}}
    return cont.recovery(Path("/nonexistent-run"), cp, None, [], rts=accounts.routes())


# Checks the paid primary without an allowance: refused by the gate, and the panel agrees.
def test_a_paid_first_entry_without_an_allowance_is_not_offered(monkeypatch):
    provider_keys.save("anthropic", "sk-ant-test-recovery-key-000000000000")
    d = dispatch_gate.decide("anthropic", auth=dispatch_gate.Authorization(
        position=0, approved_usd=0.0, where="run", in_run=True), state="on")
    assert d.code == dispatch_gate.NOT_APPROVED, "the gate refuses it"
    rec = _recovery(monkeypatch)
    [row] = rec["routes"]
    assert row["paid"] and row["state"] == "needs_allowance" and row["usable"] is False, row
    assert row["what"] == "no allowance was approved for paid use"
    acts = rec["actions"]
    assert acts["retry"]["enabled"] is False
    assert acts["approve"]["shown"] and acts["approve"]["enabled"] is False
    assert "started without an allowance" in acts["approve"]["reason"]


# Checks the same entry with an allowance approved: usable, and Retry now uses it.
def test_a_paid_first_entry_with_an_allowance_is_usable(monkeypatch):
    provider_keys.save("anthropic", "sk-ant-test-recovery-key-000000000000")
    rec = _recovery(monkeypatch, allowance_approved=True)
    [row] = rec["routes"]
    assert row["state"] == "available" and row["usable"] is True, row
    assert rec["actions"]["retry"]["enabled"] is True and rec["actions"]["retry"]["spends"] is True


# The checkpoint content of a run approved $0.05 that spent $0.01, whose paused step needs
# `needed` for one call on CLAUDE.
def _short(needed: float) -> dict:
    return {"envelope_usd": 0.05, "working_usd": 0.05, "spend": {"usd": 0.01},
            "chain": {"agent": "builder-a", "allowance": {
                "needed_usd": {f"{CLAUDE['route']}|{CLAUDE['model']}": needed}}}}


# Checks Approve against what the paused step needs: a step one approval can cover is offered
#   with the amount still needed, which the suggestion covers; a step no approval this run may
#   still get can cover is not offered as if more money would let it run, and says why with
#   the figures.
def test_approve_offers_only_an_amount_that_can_let_the_step_run(monkeypatch):
    provider_keys.save("anthropic", "sk-ant-test-recovery-key-000000000000")
    fits = _recovery(monkeypatch, _short(0.08), run_usd=0.05, allowance_approved=True)["actions"]["approve"]
    assert fits["enabled"] is True and fits["needed_more_usd"] == 0.04, fits
    assert fits["needed_more_usd"] <= fits["suggested_usd"] <= fits["max_usd"] == 0.05, fits
    rec = _recovery(monkeypatch, _short(0.24), run_usd=0.05, allowance_approved=True)
    [row] = rec["routes"]
    assert row["state"] == "needs_more_allowance", row
    beyond = rec["actions"]["approve"]
    assert beyond["shown"] is True and beyond["enabled"] is False, beyond
    assert "$0.24" in beyond["reason"] and "$0.15" in beyond["reason"], beyond["reason"]
