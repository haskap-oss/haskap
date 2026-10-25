# tests/review_gate/test_paused_spans.py
# Purpose: Checks that the post-run checks (harness.decide.postrun) read a call paused
#   before sending as a pause that bought nothing, and still report every failed or
#   unaccounted call, including an earlier Haskap build's "error" record of a pause.
# Used by: pytest (scripts/run_tests.py collects it).
#
# A call paused before sending has no grant, runtime thread, conversation or proxy row.
# A plan span "paused" is excused (postrun.paused_unsent) only when it matches its plan
# record by call id (paused, no requests, the same model), is on a recorded plan route
# and carries no grant, tokens or cost. Synthetic records only.

from __future__ import annotations

import pytest

from harness.config import load_config
from harness.decide import postrun
from harness.record.observability import TraceLog, Tracer
from harness.subscription import policy
from tests.execution import test_run_frame as trf
from tests.support.chain_billing import billing
from tests.support.resume_chain_world import CONFIG

MODEL = "anthropic/claude-sonnet-5"
NO_GRANT = "1 of its failed model calls carries no grant"


# Returns a compare-stage plan-billed span for call plan-1 with `outcome`, no grant,
# no tokens and no cost; `over` replaces fields.
def _plan_span(outcome: str = "paused", **over) -> dict:
    return {"span_id": "s1", "parent_span_id": None, "stage": "compare", "role": "rnd_compare",
            "round": None, "model": MODEL, "provider": "claude-code", "grant_id": None,
            "conversation_id": None, "tokens_in": 0, "tokens_out": 0, "cost_usd": 0.0,
            "outcome": outcome,
            "attributes": {"harness.billing": "plan", "harness.plan.call_id": "plan-1",
                           "harness.plan.provider": "claude-code", "harness.plan.thread_id": "",
                           "harness.plan.requests": 0}, **over}


# Returns an audit with the plan route for rnd_compare, a request_limit_paused event
# for `agent`, the plan_call record (rec_outcome, requests) and a ticket_outcome with
# `status`.
def _audit(*, status: str = "paused_scope", agent: str = "rnd_compare", rec_outcome="paused",
           requests: int = 0) -> list[dict]:
    return [
        {"event": "billing_routes", "policy": policy.CHAINS,
         "plan_roles": [["rnd_compare", MODEL]], "accounts": {},
         "chain_routes": billing(("rnd_compare", "claude-code", MODEL)).chain_route_rows()},
        {"event": "request_limit_paused", "reason": "outside", "agent": agent, "round": None,
         "detail": "Paused before sending: …", "used": 0, "limit": 40},
        {"event": "plan_call", "call_id": "plan-1", "conversation_id": "", "stage": "compare",
         "role": "rnd_compare", "model": MODEL, "provider": "claude-code", "thread_id": "",
         "outcome": rec_outcome, "requests": requests, "runtime": {}},
        {"event": "ticket_outcome", "ticket_id": "T-1", "status": status, "rounds_used": 0},
    ]


# Returns the violations from the three checks a paused call can trip, run as verify
# runs them: subscription calls, compare-stage spend and proxy calls.
def _findings(spans, audit, proxy=()) -> list[postrun.Violation]:
    unsent = postrun.paused_unsent(spans, audit, proxy)
    plan, sub = postrun.check_subscription_calls(spans, audit, (), proxy)
    stage = [v for v in postrun.check_stage_spend(
        load_config(CONFIG), {"usd_by_stage": {}}, {}, {}, spans, proxy, sub, {}, unsent)
        if "'compare'" in v.detail]
    return [*plan, *stage, *postrun.check_proxy_calls(spans, proxy, sub, unsent)]


# Checks that a paused plan call matching its record raises no finding, is counted as
# paused and bought nothing, and its stage is described as paused before sending.
def test_a_plan_call_paused_before_sending_is_a_plan_call_that_bought_nothing():
    spans, audit = [_plan_span("paused")], _audit(rec_outcome="paused")
    assert _findings(spans, audit) == []
    read = spans
    assert postrun.paused_unsent(read, audit) == {"s1"}
    # Said as what it was, and its stage needs no charge.
    calls = postrun.stage_calls(read, (), frozenset(), postrun.paused_unsent(read, audit))
    assert calls["compare"].paused == 1 and calls["compare"].bought_nothing
    said = postrun.uncharged_stages(read, (), frozenset(), postrun.paused_unsent(read, audit))
    assert "paused before sending" in said["compare"], said


# Checks that a paused API call with a grant is not reported as missing a proxy row.
def test_an_api_call_paused_before_sending_expects_no_proxy_row():
    span = {**_plan_span(), "role": "rnd_compare", "grant_id": "g1", "attributes": {},
            "provider": "anthropic"}
    assert not [v for v in _findings([span], _audit()) if v.invariant == "proxy-log-missing"]


# Checks that the call is reported when the run did not pause, the pause was for
# another agent, the record counts a request, the span has tokens, an API call was not
# paused, or the records are an earlier build's "error" for a pause.
@pytest.mark.parametrize("case", ["not_paused", "another_call", "requests_counted", "tokens",
                                  "api_not_paused", "earlier_build_error"])
def test_a_failed_or_unaccounted_call_is_still_reported(case):
    span, audit = _plan_span(), _audit()
    if case == "earlier_build_error":
        # An earlier build wrote the call it paused at as "error": not excused.
        span, audit = _plan_span("error"), _audit(rec_outcome="error")
        assert postrun.paused_unsent([span], audit) == frozenset()
    elif case == "not_paused":
        # A genuinely failed plan call with no grant, in a run that did not pause.
        span, audit = _plan_span("error"), _audit(status="escalated_gate", rec_outcome="error")
    elif case == "another_call":
        audit = _audit(agent="synthesizer")
    elif case == "requests_counted":
        audit = _audit(requests=1)
    elif case == "tokens":
        span = _plan_span(tokens_in=1200)
    elif case == "api_not_paused":
        span = {**_plan_span("error"), "grant_id": "g1", "attributes": {}, "provider": "anthropic"}
        audit = _audit(status="escalated_gate")
    found = {v.invariant for v in _findings([span], audit)}
    if case == "tokens":
        # Answered: its plan record and its stage are held to the plan checks.
        assert "subscription-call-unverified" in found, found
    elif case == "api_not_paused":
        assert "proxy-log-missing" in found, found
    else:
        assert "subscription-call-unverified" in found, found
        stage = [v.detail for v in _findings([span], audit) if v.invariant == "stage-ceiling-unused"]
        assert stage and NO_GRANT in stage[0], stage


# Checks that a span closed with outcome "paused" by a raised error is written and the
# trace's hash chain verifies.
def test_a_paused_span_is_a_valid_span_and_its_chain_holds(tmp_path):
    log = TraceLog(tmp_path, "run-t")
    with pytest.raises(RuntimeError), Tracer(log).span(stage="compare", role="rnd_compare") as sp:
        sp.update(outcome="paused")
        raise RuntimeError("paused here")
    [got] = log.read()
    assert got["outcome"] == "paused"
    assert log.verify_chain() == (True, "chain intact across 1 spans")


# Checks that postrun.verify reports an earlier build's "error" span and plan record of
# a paused call, and does not change the span.
def test_verify_never_excuses_an_earlier_builds_error_record_of_a_pause():
    spans, audit = [_plan_span("error")], _audit(rec_outcome="error")
    found = [v for v in postrun.verify(config=load_config(CONFIG), spend={"usd_by_stage": {}},
                                       spans=spans, audit=audit)
             if v.invariant in ("subscription-call-unverified", "proxy-log-missing")
             or (v.invariant == "stage-ceiling-unused" and "'compare'" in v.detail)]
    assert found, "an earlier build's error record was excused"
    assert spans[0]["outcome"] == "error", "the record is not changed"


frame = trf.frame  # the fixture from test_run_frame: cmd_run with its stages stood in


# Checks that the end-of-run report of `harness run` counts the planner's call as
# "paused before sending" when the run paused at it, and as failed when it failed.
@pytest.mark.parametrize("kind", ["paused", "failed"])
def test_the_run_end_report_says_a_call_paused_before_sending_as_paused(
        frame, monkeypatch, capsys, kind):
    from harness.agents import sdk_stages
    from harness.models import Role
    from harness.record import events
    from harness.subscription import request_limit

    paused = kind != "failed"

    # Stand-in planner: writes a plan span with a grant, outcome paused or error, and
    # returns one ticket.
    async def plan(**kw):
        with kw["tracer"].span(stage="plan", role=Role.PLANNER, model="m", grant_id="grant-p",
                               outcome="paused" if kind == "paused" else "error"):
            pass
        return [trf._ticket(1)]

    # Stand-in run_ticket: records a request-limit pause and raises ScopePaused, or
    # concludes with no_change_needed in the failed case.
    async def run_ticket(**kw):
        if not paused:
            return trf.conclude(kw["audit"], trf.TicketOutcome(
                ticket_id=kw["ticket"].id, status="no_change_needed", rounds_used=1))
        kw["audit"].record(events.RequestLimitPaused(
            reason="limit", detail="Paused before sending: …", agent="planner", used=3, limit=3))
        raise request_limit.ScopePaused("limit", "Paused before sending: …",
                                        call={"role": "planner"}, used=3, limit=3)

    monkeypatch.setattr(sdk_stages, "plan", plan)
    monkeypatch.setattr(frame.cli, "run_ticket", run_ticket)
    frame.args.ticket = None
    frame.cli.cmd_run(frame.args)
    [line] = [x for x in capsys.readouterr().out.splitlines() if x.strip().startswith("plan:")]
    if paused:
        assert "1 paused before sending" in line and "failed" not in line, line
    else:
        assert "1 failed before the provider answered" in line and "paused" not in line, line
