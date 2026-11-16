# tests/spending/test_limit_choice_consistency.py
# Purpose: Checks that the choice for "every route an agent may use has been used
#   up" is recorded, enforced and displayed as one thing.
# Used by: pytest (scripts/run_tests.py collects it);
#   tests/troubleshooting/test_report_keeps_evidence.py imports _params.
#
# For both choices, on a definition derived as the setup page derives one
# (agents.derive):
# * recorded: on_chain_exhausted is the choice, and no `usage` block is derived
#   beside it (the chains are the only routing);
# * enforced: the broker built from the definition pauses or resumes by it and
#   lets no global condition move work to the API (RunBilling.adopt_chains leaves
#   fallback_on empty);
# * displayed: the run's billing view and the troubleshooting report state the
#   same choice, and the retired global "Subscription first, then API" label is
#   not shown.

from __future__ import annotations

import json
from pathlib import Path

import pytest

from harness.subscription import policy
from harness.ui import reader
from harness.ui import run_troubleshooting as ts
from harness.workflow import agents

SETUP_WORDS = {"save_and_resume": "Save the work and resume when the provider says the limit resets",
               "pause": "Pause and ask me"}


# Returns derived workflow parameters for a synthetic mixed team: a Claude Code
# builder with a paid OpenAI backup, Research on the paid Kimi API then Claude Code,
# Acceptance tests on Kimi Code then the GLM Coding Plan, reviewers and a coordinator
# on subscription and paid routes, with `exhausted` as on_chain_exhausted.
def _params(exhausted: str) -> dict:
    sel = lambda r, m: {"route": r, "model": m}
    return agents.derive({
        "stack": ["prepare", "test-design", "implement", "independent-review"],
        "builders": 1, "specialists": [],
        "max_rounds": 3, "run_usd": 40, "on_threshold": "checkpoint", "reserve_pct": 10,
        "allowance_approved": True, "on_chain_exhausted": exhausted, "sharing": [],
        "delegation": {"enabled": False},
        "agents": {
            "research": {"profile": "research", "chain": [sel("kimi", "kimi/kimi-k3"),
                                                          sel("claude-code", "anthropic/claude-opus-5-5")]},
            "test-engineer": {"profile": "test-engineer",
                              "chain": [sel("kimi-code", "kimi-code/kimi-for-coding-highspeed"),
                                        sel("glm-coding", "glm-coding/glm-5.3-flash")]},
            "builder-a": {"profile": "builder", "chain": [sel("claude-code", "anthropic/claude-opus-5-5"),
                                                          sel("openai", "openai/gpt-6.1-sol")]},
            "security-reviewer": {"profile": "reviewer-security",
                                  "chain": [sel("kimi-code", "kimi-code/k3"),
                                            sel("chatgpt", "openai/gpt-6-astra")]},
            "design-reviewer": {"profile": "reviewer-architecture",
                                "chain": [sel("claude-code", "anthropic/claude-opus-5-5"),
                                          sel("openai", "openai/gpt-6.1-sol")]},
            "coordinator": {"profile": "coordinator", "chain": [sel("chatgpt", "openai/gpt-6-astra")]},
        }})


# Writes a synthetic run folder (workflow.json and an audit log with run_start and
# the chains' billing_routes) for `params` and returns its path.
def _run(tmp_path: Path, params: dict) -> Path:
    billing = policy.RunBilling.from_definition({"parameters": params}, None)
    run = tmp_path / "run-limitchoice1"
    run.mkdir()
    (run / "workflow.json").write_text(json.dumps({"version": 4, "id": "wf", "parameters": params}))
    ts0 = "2026-10-11T10:02:02.000000Z"
    rows = [
        {"ts": ts0, "run_id": run.name, "event": "run_start", "objective": "x", "ticket_path": "",
         "config": "", "mode": "build"},
        # What the run recorded it enforces: its chains' routes, nothing global.
        {"ts": ts0, "run_id": run.name, "event": "billing_routes", "policy": policy.CHAINS,
         "plan_roles": [list(r) for r in sorted(billing.plan_roles)], "kimi_via": "signin",
         "accounts": {}, "chain_routes": billing.chain_route_rows(), "allowance_approved_usd": 40.0},
    ]
    (run / "audit.jsonl").write_text("".join(json.dumps(r) + "\n" for r in rows))
    return run


# Checks, for "save_and_resume" and "pause", that the definition records the
# choice with no usage block, the broker's on_limit follows it, and the billing
# view and the troubleshooting report state the same choice with no global label
# or fallback_on.
@pytest.mark.parametrize("exhausted,cont,on_limit", [("save_and_resume", "wait", "resume_automatically"),
                                                      ("pause", "ask", "ask_me")])
def test_the_choice_is_recorded_enforced_and_displayed_identically(tmp_path, exhausted, cont, on_limit):
    params = _params(exhausted)
    # Recorded: the choice, and no derived usage block beside it (the source of the confusion).
    assert params["on_chain_exhausted"] == exhausted and "usage" not in params

    # Enforced: the broker follows the chains and the choice, nothing global.
    b = policy.RunBilling.from_definition({"parameters": params}, None)
    assert b.chains and b.on_limit == on_limit

    # Displayed: the run's Usage & billing view says the same choice, in the setup page's words.
    run = _run(tmp_path, params)
    view = reader.billing_view(run)
    assert view["chain_mode"] is True
    assert (view["continuation"], view["on_limit"], view["on_chain_exhausted"]) == (cont, on_limit, exhausted)
    assert view["continuation_label"].rstrip(".") == SETUP_WORDS[exhausted].replace(" me", " you")
    assert "policy_label" not in view, "no global 'Subscription first, then API' order applies to a chain run"

    # The troubleshooting report: the same choice as enforced.
    summary = ts.build_run(run)["summary"]
    sp = summary["spending"]["approved_at_start"]
    assert (sp["on_chain_exhausted"], sp["on_limit"]) == (exhausted, on_limit)
    assert "fallback_on" not in sp, "no global condition moves this run's work to the API"
    assert "usage_as_recorded" not in sp


# Checks that a version 2 run with only a global usage policy gets no billing view
# made up from that policy.
def test_a_run_without_chains_has_no_billing_view_and_no_global_policy(tmp_path):
    run = tmp_path / "run-legacy00001"
    run.mkdir()
    (run / "workflow.json").write_text(json.dumps({"version": 2, "parameters": {
        "usage": {"policy": "subscription_first", "provider": "openai", "fallback_usd": 5,
                  "fallback_on": ["usage_limit"], "on_limit": "ask_me"}}}))
    (run / "audit.jsonl").write_text("")
    assert reader.billing_view(run) is None


# The shape of a real API run: the builder on the OpenAI API (7 requests, through Haskap's
# proxy, each taken in the run's request ledger and charged on the call), Documentation on the
# ChatGPT plan (4) and two reviewers on the Claude subscription (2 each). Every request the
# run's count holds is on a connection's line of Usage details: the API's are too, never only
# the subscriptions' 8 of the 15.
def test_every_request_the_run_counts_is_on_a_connections_line(tmp_path):
    from harness.subscription import request_ledger

    run = _run(tmp_path, _params("pause"))
    ts0 = "2026-10-21T22:12:11.000000Z"
    rows = [{"ts": ts0, "run_id": run.name, "event": "call_dispatched", "call_id": "call-1",
             "stage": "build", "role": "builder", "model": "openai/gpt-6-luna", "route": "openai"},
            {"ts": ts0, "run_id": run.name, "event": "call_charged", "call_id": "call-1",
             "stage": "build", "role": "builder", "calculated_usd": 0.003096, "tokens": 95945,
             "requests": 7, "outcome": "ok"}]
    rows += [{"ts": ts0, "run_id": run.name, "event": "plan_call", "call_id": f"p{i}",
              "stage": stage, "role": role, "model": "m", "provider": prov, "outcome": "ok",
              "requests": n} for i, (stage, role, prov, n) in enumerate((
                  ("document", "documentation", "openai", 4),
                  ("review", "security_reviewer", "claude-code", 2),
                  ("review", "architecture_reviewer", "claude-code", 2)))]
    with open(run / "audit.jsonl", "a") as fh:
        fh.write("".join(json.dumps(r) + "\n" for r in rows))
    ledger = [{"op": "take", "id": f"req-{k}", "n": 1, "call": {"role": "builder"}}
              for k in range(7)]
    ledger += [x for k, n in enumerate((4, 2, 2))
               for x in ({"op": "reserve", "id": f"r{k}", "n": 8},
                         {"op": "settle", "id": f"r{k}", "spent": n})]
    (run / request_ledger.FILE).write_text("".join(json.dumps(r) + "\n" for r in ledger))
    view = reader.billing_view(run)
    [api] = view["api_routes"]
    assert (api["route"], api["calls"], api["requests"], api["usd"]) == ("openai", 1, 7, 0.003096)
    on_lines = api["requests"] + sum(r["requests"] for r in view["plan_routes"])
    assert on_lines == request_ledger.consumed(run)["requests"] == 15
