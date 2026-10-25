# tests/review_gate/test_postrun_subscription.py
# Purpose: Checks the post-run checks (harness.decide.postrun) on a run whose calls are
#   billed two ways: a plan (subscription) call is verified against its own plan_call
#   record, recorded route, identity and guard evidence instead of an API grant, and
#   API calls are still held to their grants, routes and stage charges.
# Used by: pytest (scripts/run_tests.py collects it).
#
# A plan call holds no API grant and charges no dollars, so the grant and ledger checks
# cannot see it. These tests show that a plan label without its execution record, guard
# evidence or recorded route is still reported.

from __future__ import annotations

import pytest

from harness.decide import postrun
from harness.subscription import policy
from tests.support.chain_billing import billing

RUN = "run-mixed"
# This build's record: the builder and the comparer on the ChatGPT plan, the
# security reviewer on API keys, each its agent's chain entry.
_BILLING = billing(("builder", "chatgpt", "openai/gpt-5.6-terra"),
                   ("rnd_compare", "chatgpt", "openai/gpt-5.6-terra"),
                   ("security_reviewer", "anthropic", "anthropic/claude-sonnet-5"))
ROUTES = {"event": "billing_routes", "policy": policy.CHAINS,
          "plan_roles": [list(r) for r in sorted(_BILLING.plan_roles)],
          "chain_routes": _BILLING.chain_route_rows()}
# A record from an earlier Haskap build: a run-level usage policy and no chains.
EARLIER = {"event": "billing_routes", "policy": "subscription_first", "provider": "openai",
           "fallback_usd": 3.0, "fallback_on": [],
           "plan_roles": [["builder", "openai/gpt-5.6-terra"], ["rnd_compare", "openai/gpt-5.6-terra"]]}


# Returns a plan-billed span (no grant, no cost) for `role` in `stage` with its plan
# call id, runtime thread and request count; `kw` adds or replaces fields.
def plan_span(span_id="s-build", *, role="builder", stage="build", model="openai/gpt-5.6-terra",
              conv="c0ffee", call_id="plan-1", thread="t-1", requests=9, **kw):
    return {"span_id": span_id, "run_id": RUN, "stage": stage, "role": role, "model": model,
            "builder_id": "builder-openai" if role == "builder" else None, "outcome": "ok",
            "grant_id": None, "cost_usd": 0.0, "conversation_id": conv, "tokens_in": 100,
            "attributes": {"harness.billing": "plan", "harness.plan.call_id": call_id,
                           "harness.plan.thread_id": thread, "harness.plan.requests": requests},
            **kw}


# Returns the plan_call audit record matching plan_span's defaults; arguments change
# the fields to compare.
def plan_record(*, role="builder", stage="build", model="openai/gpt-5.6-terra", conv="c0ffee",
                call_id="plan-1", thread="t-1", requests=9, outcome="ok"):
    return {"event": "plan_call", "call_id": call_id, "stage": stage, "role": role, "model": model,
            "provider": "openai", "thread_id": thread, "conversation_id": conv,
            "outcome": outcome, "requests": requests}


# Returns `n` terminal tool spans under span `parent`.
def tools(parent="s-build", n=3):
    return [{"span_id": f"{parent}-t{i}", "parent_span_id": parent, "tool_name": "terminal",
             "run_id": RUN} for i in range(n)]


# Returns `n` path-guard allow records for conversation `conv`, `role` and `run_id`.
def guard(conv="c0ffee", n=3, role="builder", run_id=RUN):
    return [{"run_id": run_id, "role": role, "conversation_id": conv, "tool_name": "terminal",
             "decision": "allow"} for _ in range(n)]


# Returns an API-billed security review span with grant `grant` and a $0.07 cost.
def api_span(span_id="s-rev", grant="grant-1", role="security_reviewer", **kw):
    return {"span_id": span_id, "run_id": RUN, "stage": "review", "role": role,
            "model": "anthropic/claude-sonnet-5", "outcome": "ok", "grant_id": grant,
            "cost_usd": 0.07, "conversation_id": "rev1", "tokens_in": 1000, "attributes": {}, **kw}


# Returns the sorted invariant names of `violations`.
def kinds(violations):
    return sorted(v.invariant for v in violations)


# Checks that a plan span with a matching record, a recorded plan route and guard
# records for each tool call is verified, needs no charge or proxy row, and its stage
# is described as on a subscription plan.
def test_a_plan_call_with_its_record_route_identity_and_guard_evidence_is_a_subscription_call():
    spans = [plan_span(), *tools()]
    out, ok = postrun.check_subscription_calls(spans, [ROUTES, plan_record()], guard())
    assert out == [] and ok == {"s-build"}
    # Nothing reserved or charged for it, and nothing needed.
    calls = postrun.stage_calls(spans, [], ok)
    assert calls["build"].plan == 1 and calls["build"].bought_nothing
    assert postrun.check_proxy_calls(spans, [], ok) == []
    assert "subscription plan" in postrun.uncharged_stages(spans, [], ok)["build"]


# Checks that missing, too few, conversation-less, other-role or other-run guard
# records leave the plan call unverified with the matching reason; with an empty
# conversation id the path-guard check also reports it.
@pytest.mark.parametrize("hooks,why", [
    ([], "the guard recorded 0 invocations under its conversation for its 3 tool calls"),
    (guard(n=2), "the guard recorded 2 invocations under its conversation for its 3 tool calls"),
    # The live run's records: the plan path left the conversation id empty.
    (guard(conv="", n=3), "the guard recorded 0 invocations"),
    (guard(role="security_reviewer"), "name another role"),
    (guard(run_id="run-other"), "name another run"),
])
def test_missing_or_misattributed_guard_evidence_is_rejected(hooks, why):
    spans = [plan_span(), *tools()]
    out, ok = postrun.check_subscription_calls(spans, [ROUTES, plan_record()], hooks)
    assert ok == frozenset() and kinds(out) == ["subscription-call-unverified"]
    assert why in out[0].detail
    # And the existing guard check still says so when the id is missing.
    if hooks and not hooks[0]["conversation_id"]:
        assert kinds(postrun.check_hook_enforcement(spans, hooks)) == ["pathguard-not-enforced"]


# Checks that a plan span is unverified when its record is missing or differs (thread,
# requests, conversation, outcome), when it carries a grant, when no routes were
# recorded, or when its role is not a recorded plan route; without a grant it is then
# reported as a span without a grant.
@pytest.mark.parametrize("span,records,routes,why", [
    (plan_span(), [], ROUTES, "no plan_call record matches it"),
    (plan_span(conv=""), [plan_record(conv="")], ROUTES, "records no conversation id"),
    (plan_span(grant_id="grant-x"), [plan_record()], ROUTES, "carries an API grant or cost"),
    (plan_span(thread="t-2"), [plan_record()], ROUTES, "runtime thread differs"),
    (plan_span(requests=4), [plan_record()], ROUTES, "request count differs"),
    (plan_span(), [plan_record(conv="other")], ROUTES, "conversation differs"),
    (plan_span(), [plan_record(outcome="error")], ROUTES, "outcome differs"),
    (plan_span(), [plan_record()], None, "recorded no billing routes"),
    (plan_span(role="synthesizer", stage="synthesize", model="openai/gpt-6"),
     [plan_record(role="synthesizer", stage="synthesize", model="openai/gpt-6")],
     ROUTES, "not a plan route the run recorded"),
    (plan_span(), [plan_record()], EARLIER, "not a plan route the run recorded"),
])
def test_a_plan_label_without_its_execution_record_is_not_exempt(span, records, routes, why):
    spans = [span, *tools()]
    audit = ([routes] if routes else []) + records
    out, ok = postrun.check_subscription_calls(spans, audit, guard(conv=span["conversation_id"]))
    assert ok == frozenset(), out
    assert any(why in v.detail for v in out if v.invariant == "subscription-call-unverified"), out
    # Not a subscription call, so it is judged as an API call: no grant.
    if not span.get("grant_id"):
        assert "span-without-grant" in kinds(postrun.check_proxy_calls(
            spans + [api_span()], [{"grant_id": "grant-1", "status": 200, "tokens": 10}], ok))


# Checks that next to a verified plan call, an API span without a grant and a proxy
# row without a span are both reported.
def test_api_calls_without_their_grants_are_still_rejected():
    spans = [plan_span(), *tools(), api_span(grant=None)]
    audit = [ROUTES, plan_record()]
    ok = postrun.subscription_calls(spans, audit, guard())
    assert ok == {"s-build"}
    found = postrun.check_proxy_calls(spans, [{"grant_id": "grant-9", "status": 200, "tokens": 5}], ok)
    assert {"span-without-grant", "proxy-call-without-span"} <= set(kinds(found))


# Checks that an API call for a role and model with no API-key chain entry is an
# unexpected billing route, and that a paid backup entry in the chain allows it.
def test_an_api_call_needs_a_chain_entry_on_api_keys():
    # No chain entry runs this model on API keys: off the run's routes.
    stray = api_span(role="builder", model="openai/gpt-5.6-terra", grant="grant-2")
    out, _ = postrun.check_subscription_calls([stray], [ROUTES])
    assert kinds(out) == ["unexpected-billing-route"]
    # A paid backup in the builder's chain puts it there.
    backed = billing(("builder", "chatgpt", "openai/gpt-5.6-terra"),
                     ("builder", "openai", "openai/gpt-5.6-terra"))
    with_backup = {**ROUTES, "chain_routes": backed.chain_route_rows()}
    assert postrun.check_subscription_calls([stray], [with_backup])[0] == []
    # The security reviewer's own entry is on API keys.
    assert postrun.check_subscription_calls([api_span()], [ROUTES])[0] == []


# Checks that routes recorded under the earlier run-level usage policy verify no call
# and are reported once as unsupported.
def test_an_earlier_builds_routes_cannot_verify_any_call():
    # Recorded under a run-level usage policy: the routes cannot be read by
    # this build's rule, so it says so once and verifies nothing.
    spans = [plan_span(), *tools(), api_span()]
    out, ok = postrun.check_subscription_calls(spans, [EARLIER, plan_record()], guard())
    assert ok == frozenset()
    assert kinds(out).count("billing-routes-unsupported") == 1
    assert "unexpected-billing-route" not in kinds(out)


# Checks that a stage with a verified plan call and an answered API call but no
# recorded spend is still reported.
def test_a_mixed_stage_still_has_to_charge_for_its_api_calls(shipped_config):
    spans = [plan_span(), *tools(), api_span(span_id="s-b2", role="builder", stage="build",
                                             grant="grant-3")]
    ok = postrun.subscription_calls(spans, [ROUTES, plan_record()], guard())
    out = postrun.check_stage_spend(shipped_config, {"usd_by_stage": {}}, {}, {}, spans, [], ok)
    assert any("'build'" in v.detail and "got an answer" in v.detail for v in out), out


# Checks that a plan_call record with no span is reported as plan-call-without-span.
def test_a_plan_record_with_no_span_is_unaccounted():
    out, _ = postrun.check_subscription_calls([], [ROUTES, plan_record()])
    assert kinds(out) == ["plan-call-without-span"]


# Provides the shipped config/pipeline.yaml loaded in trial mode.
@pytest.fixture
def shipped_config():
    from pathlib import Path

    from harness.config import load_config

    return load_config(Path(__file__).resolve().parents[2] / "config/pipeline.yaml", mode="trial")


# Checks that the plan record's tool_calls count, not the traced tool spans, sets how
# many guard records are required.
def test_the_tool_server_s_count_holds_the_guard_evidence_when_the_trace_shows_fewer():
    # The plan record says the tool server served 3 calls; the trace shows
    # none (a recorder failure, say). The guard must still have 3 records.
    rec = {**plan_record(), "tool_calls": 3}
    out, ok = postrun.check_subscription_calls([plan_span()], [ROUTES, rec], guard(n=1))
    assert ok == frozenset() and "for its 3 tool calls" in out[0].detail
    assert postrun.check_subscription_calls([plan_span()], [ROUTES, rec], guard(n=3))[0] == []


# Checks that a verified plan call recording zero tool calls needs no guard record,
# while an unverified one is held to the path-guard check.
def test_a_plan_call_that_made_no_tool_call_needs_no_guard_record_but_a_labelled_one_does():
    # A resumed builder can finish its saved thread without a tool call:
    # there is no `finish` tool on the plan path.
    rec = {**plan_record(), "tool_calls": 0}
    spans = [plan_span()]
    out, ok = postrun.check_subscription_calls(spans, [ROUTES, rec], [])
    assert out == [] and ok == {"s-build"}
    assert postrun.check_hook_enforcement(spans, [], ok) == []
    # Unverified (no plan record), it is held to the API rule: no guard
    # record under its conversation is a failure.
    out, ok = postrun.check_subscription_calls(spans, [ROUTES], [])
    assert ok == frozenset()
    assert kinds(postrun.check_hook_enforcement(spans, [], ok)) == ["pathguard-not-enforced"]


# Checks that a replayed plan span verifies against a replayed record with no requests
# and not against a record of a call that was made.
def test_a_replayed_plan_call_pairs_with_its_replayed_record():
    replayed = plan_span(span_id="s-cmp", role="rnd_compare", stage="compare", call_id="plan-2",
                         outcome="replayed")
    rec = plan_record(role="rnd_compare", stage="compare", call_id="plan-2", outcome="replayed",
                      requests=0)
    assert postrun.check_subscription_calls([replayed], [ROUTES, rec])[0] == []
    made = {**rec, "outcome": "ok", "requests": 1}
    assert kinds(postrun.check_subscription_calls([replayed], [ROUTES, made])[0]) == [
        "subscription-call-unverified"]


# Checks that a run paused at a limit in build scopes review, synthesize, gate and the
# security reviewer as unreached, still judges build, and that an unpaused run scopes
# nothing.
def test_a_run_paused_at_a_limit_is_judged_up_to_the_stage_it_paused_in():
    audit = [{"event": "plan", "tickets": [{"id": "T-1"}]}, {"event": "round_start"},
             {"event": "build"}, {"event": "budget_checkpoint", "stage": "build"},
             {"event": "ticket_outcome", "status": "paused_limit"}, {"event": "run_end"}]
    na = postrun.not_applicable(audit)
    assert {"review", "synthesize", "gate", "security_reviewer"} <= set(na)
    assert "build" not in na and "compare" not in na, "stages before the pause are still judged"
    assert "paused at a limit in its build stage" in na["review"]
    # Not paused: a build on record means review was reached.
    done = [e for e in audit if e["event"] != "budget_checkpoint"]
    done[-2] = {"event": "ticket_outcome", "status": "awaiting_approval"}
    assert postrun.not_applicable(done) == {}
