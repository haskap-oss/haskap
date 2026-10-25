# tests/troubleshooting/test_report_keeps_evidence.py
# Purpose: Checks that the troubleshooting download keeps everything the plainer run page
#   leaves out: every chain transition with its cause, a provider's refusal in its own words
#   with its kind and code, every spending item and total, every billing transition, and the
#   run's failure.
# Used by: pytest (scripts/run_tests.py collects it).
# The run is written with the harness's own event models: research on a paid API with web
#   searches, acceptance tests refused on Kimi Code and continued on the GLM Coding Plan, a
#   reviewer entry passed over, a move to API keys, the request bound, and a failed end. The
#   report is fetched through the real server, as the page's download button does.

from __future__ import annotations

import json

from harness.record import events
from harness.subscription import policy
from tests.spending.test_limit_choice_consistency import _params
from tests.support import audit_fixture as F
from tests.troubleshooting.test_troubleshooting_report import _raw, _runs

RUN = "run-keptevidence01"
REFUSAL_WORDS = "Your current subscription does not have access to kimi-for-coding-highspeed"
REFUSAL = ("Model or capability not available on this plan: " + REFUSAL_WORDS
           + ". Upgrade to higher-tier Kimi Code plans. Upgrade: Upgrade: https://www.kimi.com/code?from=x#pricing")


# Writes the run under root with its workflow definition.
# Returns: (the run directory, the records written).
def _write(root):
    run = root / RUN
    params = _params("save_and_resume")
    billing = policy.RunBilling.from_definition({"parameters": params}, None)
    cause = {"class": "unavailable", "kind": "model_unsupported", "code": "kimi_plan_access",
             "label": "Model or capability not available on this plan", "reset_at": None, "confirmed": True,
             "detail": REFUSAL.split(": ", 1)[1]}
    records = [
        F.run_start(),
        events.BillingRoutes(policy=policy.CHAINS, plan_roles=[list(r) for r in sorted(billing.plan_roles)],
                             chain_routes=billing.chain_route_rows(), allowance_approved_usd=40.0),
        events.CallDispatched(call_id="c-research", stage="compare", role="rnd_compare", model="kimi/kimi-k3",
                              ceiling_usd=1.38, overshoot_usd=0.12, hold_usd=1.5, basis="estimated", route="kimi",
                              agent_id="research", ticket_id="T-1"),
        events.RoleStarted(stage="compare", role="rnd_compare", ticket_id="T-1"),
        events.ResearchCharged(stage="compare", role="rnd_compare", tool="web_search", backend="kimi", cost_usd=0.002),
        events.ResearchCharged(stage="compare", role="rnd_compare", tool="web_search", backend="kimi", cost_usd=0.002),
        events.CallCharged(call_id="c-research", stage="compare", role="rnd_compare", calculated_usd=0.1487,
                           tokens=79978, requests=1, outcome="ok"),
        events.RoleEnded(stage="compare", role="rnd_compare", outcome="ok", ticket_id="T-1"),
        events.RoleStarted(stage="test_design", role="test_engineer", ticket_id="T-1"),
        events.PlanCall(call_id="p1", stage="test_design", role="test_engineer",
                        model="kimi-code/kimi-for-coding-highspeed", provider="kimi-code-signin", outcome="error",
                        requests=1, failure="model_unsupported", route="kimi-code", agent_id="test-engineer",
                        entry_index=0, ticket_id="T-1"),
        events.RoleEnded(stage="test_design", role="test_engineer", outcome="error", detail=REFUSAL, ticket_id="T-1"),
        events.ChainTransition(agent_id="test-engineer", profile="test-engineer", role="test_engineer",
                               stage="test_design", from_index=0, from_route="kimi-code",
                               from_model="kimi-code/kimi-for-coding-highspeed", to_index=1, to_route="glm-coding",
                               to_model="glm-coding/glm-5.3-flash", outcome="switched", cause=cause, ticket_id="T-1"),
        events.ChainTransition(agent_id="design-reviewer", profile="reviewer-architecture",
                               role="architecture_reviewer", stage="review", from_index=0, from_route="anthropic",
                               from_model="anthropic/claude-opus-5", to_index=1, to_route="openai",
                               to_model="openai/gpt-5.6-sol", outcome="skipped",
                               constraints={"independence": {"ok": False, "applies": True,
                                                             "reason": "Anthropic wrote the candidate"}},
                               ticket_id="T-1"),
        events.BillingTransition(billed_from="plan", billed_to="api_fallback", reason="usage_limit", role="builder",
                                 model="openai/gpt-5.6-sol", policy=policy.CHAINS, allowance_usd=40.0),
        events.RoleStarted(stage="test_design", role="test_engineer", ticket_id="T-1"),
        events.PlanCall(call_id="p2", stage="test_design", role="test_engineer", model="glm-coding/glm-5.3-flash",
                        provider="glm-coding", outcome="error", requests=40, failure="role_failed",
                        route="glm-coding", agent_id="test-engineer", entry_index=1, ticket_id="T-1"),
        events.RoleEnded(stage="test_design", role="test_engineer", outcome="error", ticket_id="T-1",
                         detail="The role could not finish: stopped at the request bound: Reached maximum number of turns (40)"),
        events.RunFailed(stage=None, outcome="error",
                         detail="The role could not finish: stopped at the request bound: Reached maximum number of turns (40)"),
        F.run_end(usd=0.1527, usd_by_stage={"compare": 0.1527}, usd_by_role={"rnd_compare": 0.1527}),
    ]
    F.write(run, *records)
    (run / "workflow.json").write_text(json.dumps({"version": 4, "id": "wf", "parameters": params}))
    return run, records


# Yields every string inside obj (nested dicts and lists).
def _strings(obj):
    if isinstance(obj, dict):
        for v in obj.values():
            yield from _strings(v)
    elif isinstance(obj, list):
        for v in obj:
            yield from _strings(v)
    elif isinstance(obj, str):
        yield obj


# Checks that the downloaded report keeps both chain transitions with their causes, the
#   refusal's own words, every recorded event, the per-kind event counts, the spent total by
#   role, the move to API keys and the limit choice at start, and that the Troubleshooting
#   summary shows the same transitions.
def test_the_download_keeps_every_transition_refusal_and_spending_item(ui):
    _run, records = _write(_runs(ui))
    status, _h, body = _raw(ui, f"/api/run/{RUN}/report")
    assert status == 200, body[:300]
    report = json.loads(body)
    summary = report["summary"]
    text = "\n".join(_strings(report))

    # Every move along a chain, switched and passed over, each with its cause.
    moves = summary["transitions"]
    want = [(e.agent_id, e.outcome) for e in records if isinstance(e, events.ChainTransition)]
    got = json.dumps(moves)
    for agent, outcome in want:
        assert agent in got and outcome in got, (agent, outcome, moves)
    # One entry per recorded chain transition, in order, and the billing change after them.
    assert [m["kind"] for m in moves] == ["chain"] * len(want) + ["billing"], moves
    assert [m["outcome"] for m in moves if m["kind"] == "chain"] == [o for _a, o in want], moves
    assert "kimi_plan_access" in got and "model_unsupported" in got

    # The refusal in the provider's own words, as recorded (the page's headline is the plain sentence).
    assert REFUSAL_WORDS in text and "Upgrade to higher-tier Kimi Code plans" in text

    # Every spending item: the charged call, each web search, the total; and the billing change.
    names = [r.get("event") for r in report["audit_records"] if isinstance(r, dict)]
    assert len(names) == len(records), "every recorded event is in the download"
    for kind, n in (("call_charged", 1), ("research_charged", 2), ("billing_transition", 1),
                    ("chain_transition", 2), ("run_failed", 1)):
        assert names.count(kind) == n, (kind, names)
    counts = summary.get("technical", {}).get("events") or {}
    for kind, n in (("call_charged", 1), ("research_charged", 2), ("billing_transition", 1),
                    ("chain_transition", 2), ("run_failed", 1), ("plan_call", 2)):
        assert counts.get(kind) == n, (kind, counts)
    sp = summary["spending"]
    assert abs(float(sp["spent_usd"]) - 0.1527) < 1e-9 and sp["by_role"] == {"rnd_compare": 0.1527}, sp
    assert "api_fallback" in text and "usage_limit" in text, "the move to API keys is kept"
    # The limit choice approved at the start, as enforced.
    assert sp["approved_at_start"]["on_chain_exhausted"] == "save_and_resume"

    # The page's summary (what Troubleshooting shows) carries the same transitions.
    status, _h, page_body = _raw(ui, f"/api/run/{RUN}/troubleshooting")
    page = json.loads(page_body)
    assert status == 200 and len(page["summary"]["transitions"]) == len(moves)
