# tests/execution/test_spending_limit_runs.py
# Purpose: Checks that the API spending limit keeps execution's safeguards: a subscription at
#   its usage limit never moves to an API backup without a limit, and a paused run an earlier
#   build saved resumes with its approval, limit and ledger.
# Used by: pytest (scripts/run_tests.py collects it).
# The first test drives the production call path (`run_traced_role` via ChainWorld) with the
# API stand-ins listening; the others read local run records. Nothing reaches a provider.

from __future__ import annotations

import json
import time

import pytest

from harness.agents import chain
from harness.subscription import plan_role
from tests.support import chain_world as cw
from tests.support import limit_world as lw
from tests.support import provider_standin
from tests.support.chain_world import agent, definition, entry

SONNET, GPT, KIMI = "anthropic/claude-sonnet-5", "openai/gpt-5.6-terra", "kimi/kimi-k3"


# Anthropic and OpenAI API stand-in (cw.Apis) behind the egress proxy; closed afterwards.
@pytest.fixture
def apis(monkeypatch):
    srv = cw.Apis(monkeypatch)
    yield srv
    srv.close()


# Kimi Platform API stand-in (cw.KimiApi) behind the egress proxy; closed afterwards.
@pytest.fixture
def kimi_api(monkeypatch):
    srv = cw.KimiApi(monkeypatch)
    yield srv
    srv.close()


# Signs in the Claude subscription (claude-code) and saves working Anthropic and OpenAI API
# keys for its backups. Provides nothing; used for its side effects.
@pytest.fixture
def connected(apis, kimi_api, monkeypatch):
    from harness.runtime import provider_keys

    lw.connect(monkeypatch, "claude-code")
    provider_keys.save("anthropic", provider_standin.GOOD["anthropic"])
    provider_keys.save("openai", provider_standin.GOOD["openai"])


# With the Claude subscription at its usage limit and working Anthropic and OpenAI backups
# but no spending limit (not approved, or $0), the call pauses: no request reaches either
# API, nothing is charged, both backups are skipped on spending, and no billing row records a
# move to an API fallback.
@pytest.mark.parametrize("approved", [False, 0.0])
def test_a_subscription_at_its_usage_limit_never_moves_to_an_api_backup_without_a_limit(
        tmp_path, config, monkeypatch, apis, kimi_api, connected, approved):
    lw.hit_limit("claude-code", reset_at=time.time() + 3600)
    w = cw.ChainWorld(tmp_path, config, definition(
        {"research": agent("research", entry("claude-code", SONNET), entry("anthropic", SONNET),
                           entry("openai", GPT))}, allowance=approved), monkeypatch)
    assert w.billing.allowance_usd == 0
    with pytest.raises((plan_role.PlanPaused, chain.ChainExhaustedError)):
        w.call("research")
    assert apis.posts() == [], "no request reached an API"
    assert w.ledger.usd == 0 and w.events("call_dispatched") == []
    skipped = {t["to_route"]: t for t in w.transitions() if t["outcome"] == "skipped"}
    for route in ("anthropic", "openai"):
        assert skipped[route]["constraints"]["spending"]["ok"] is False, route
    # A run moves only along its chains, under the chains' checks: nothing
    # else moves it to an API.
    assert [r for r in w.billing_rows() if r.get("to") == "api_fallback"] == []


# ------------------------------------------------------------------ a paused run an earlier build saved

PAUSED_RUN_AGENTS = {
    # A realistic paused run: Research on the Kimi Platform API, the Lead Builder and a
    # reviewer on subscriptions with an OpenAI API backup.
    "research": agent("research", entry("kimi", KIMI)),
    "builder-a": agent("lead-builder", entry("claude-code", SONNET), entry("openai", GPT)),
    "reviewer-architecture": agent("reviewer-architecture", entry("kimi-code", "kimi-code/kimi-k3"),
                                   entry("openai", GPT)),
}


# Writes runs/3525e9 as an earlier build left a paused run: its saved definition (allowance
# `approved`, run_usd $40 by default, save_and_resume on exhaustion) and an audit with one
# charged call of `spent` dollars and a `run_end` carrying the ledger it paused with
# (including an unresolved call c2 of $0.21).
# Returns: (run directory, saved definition).
def _earlier_paused_run(tmp_path, *, approved=True, run_usd=40.0, spent=1.37):
    from harness.workflow import definition as wf

    run_dir = tmp_path / "runs" / "3525e9"
    run_dir.mkdir(parents=True)
    d = definition(PAUSED_RUN_AGENTS, allowance=approved, run_usd=run_usd,
                   on_exhausted="save_and_resume")
    wf.save(run_dir, d)
    events = [
        {"event": "run_start", "run_id": "3525e9", "objective": "cad defects",
         "deadline_seconds": 14400},
        {"event": "call_charged", "call_id": "c1", "stage": "compare", "role": "rnd_compare",
         "model": KIMI, "calculated_usd": spent, "tokens": 51234, "outcome": "ok"},
        {"event": "ticket_outcome", "status": "paused"},
        {"event": "run_end", "spend": {
            "usd": spent, "tokens": 51234, "usd_by_stage": {"compare": spent},
            "usd_ceiling": run_usd, "unresolved": {"c2": 0.21},
            "history": {"call_min": {"rnd_compare": spent}, "request_max": {},
                        "model_request_max": {}, "censored": {}, "round_usd": {}}}},
    ]
    (run_dir / "audit.jsonl").write_text("".join(json.dumps(e) + "\n" for e in events))
    return run_dir, d


