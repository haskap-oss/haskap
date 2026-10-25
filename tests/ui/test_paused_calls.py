# tests/ui/test_paused_calls.py
# Purpose: Checks that a call the run paused at is recorded and shown as a pause, never
#   a failure, whatever its role.
# Used by: pytest (scripts/run_tests.py collects it).
#
# The engine records role_ended "paused" for any role whose call stopped at the run's
# request limit or before a call outside the approved resume plan: on a plan route
# (sdk_stages._run_plan_traced), on a subscription route through the egress proxy
# (sdk_stages._run_subscription_proxied) and on an API route
# (sdk_stages.run_traced_role); another exception is still "error", and the call's span
# agrees.
# The readers read a role_ended "error" as the failure it records, never as a pause
# inferred from other records.
# The engine's call paths are real, with only the provider call replaced (it raises what
# the request limit raises); the readers run on synthetic records.

from __future__ import annotations

import asyncio
import json
from types import SimpleNamespace

import pytest

from harness.agents import sdk_stages
from harness.config import ModelSpec, load_config
from harness.models import Role
from harness.record import events
from harness.record.audit import AuditLog
from harness.subscription import plan_role, request_limit
from harness.ui import reader
from tests.support.resume_chain_world import CONFIG

ROLES = (("compare", Role.RND_COMPARE, None), ("review", Role.SECURITY_REVIEWER, 2))


# The exception a stand-in provider call raises: ScopePaused for kind "limit" or
# "outside" (naming role and round rnd, 3 of 3 requests used), RuntimeError for "other".
def _stop(kind: str, role: Role, rnd) -> BaseException:
    if kind == "other":
        return RuntimeError("the provider went away")
    return request_limit.ScopePaused(
        kind, "Paused before sending: " + ("this run used its request limit (3 of 3 model "
                                           "requests)" if kind == "limit" else
                                           "a call outside the approved plan"),
        call={"role": role.value, "round": rnd}, used=3, limit=3)


# Returns the role_ended rows of run run_id's audit.jsonl under runs.
def _ended(runs, run_id: str) -> list[dict]:
    rows = [json.loads(x) for x in (runs / run_id / "audit.jsonl").read_text().splitlines()]
    return [r for r in rows if r["event"] == "role_ended"]


# A plan-route call stopped at the request limit or outside the approved plan ends
# "paused"; any other exception ends "error".
# "outside" asserts identically to "limit" here (both ScopePaused → "paused"; the differing
# message is not asserted); outside→paused on every route is covered by test_the_span below.
@pytest.mark.parametrize("kind,want", [("limit", "paused"), ("other", "error")])
@pytest.mark.parametrize("stage,role,rnd", ROLES)
def test_a_plan_route_call_stopped_by_the_request_limit_records_paused(
        tmp_path, monkeypatch, stage, role, rnd, kind, want):
    # Stand-in plan call that raises the stop for this case.
    async def run_role_on_plan(**kw):
        raise _stop(kind, role, rnd)

    monkeypatch.setattr(plan_role, "run_role_on_plan", run_role_on_plan)
    audit = AuditLog(tmp_path, "run-p")
    billing = SimpleNamespace(may_fall_back=lambda f: False, record=lambda **k: None)
    with pytest.raises((request_limit.ScopePaused, RuntimeError)):
        asyncio.run(sdk_stages._run_plan_traced(
            stage=stage, tracer=None, ticket_id="T-1", candidate_id=None, builder_id=None,
            round=rnd, span_ids=[], run_id="run-p", replayed_sink=[], audit=audit,
            tool_sink=None, billing=billing, plan_provider="codex", role=role,
            spec=ModelSpec(model="openai/gpt-5.6-terra", api_key_env="OPENAI_API_KEY"),
            message="m", config=load_config(CONFIG), config_path=CONFIG))
    [end] = _ended(tmp_path, "run-p")
    assert (end["role"], end["outcome"]) == (role.value, want), end


# An API-route reviewer call stopped at the request limit or outside the approved plan
# ends "paused"; any other exception ends "error".
@pytest.mark.parametrize("kind,want", [("limit", "paused"), ("outside", "paused"),
                                       ("other", "error")])  # api route keeps outside (its distinct route)
def test_an_api_route_reviewer_stopped_by_the_request_limit_records_paused(
        tmp_path, monkeypatch, kind, want):
    # Stand-in API call that raises the stop for this case.
    async def run_role(**kw):
        raise _stop(kind, Role.SECURITY_REVIEWER, 2)

    monkeypatch.setattr(sdk_stages, "run_role", run_role)
    audit = AuditLog(tmp_path, "run-a")
    with pytest.raises((request_limit.ScopePaused, RuntimeError)):
        asyncio.run(sdk_stages.run_traced_role(
            stage="review", tracer=None, ledger=None, run_id="run-a", audit=audit,
            ticket_id="T-1", round=2, role=Role.SECURITY_REVIEWER,
            spec=ModelSpec(model="anthropic/claude-sonnet-5", api_key_env="ANTHROPIC_API_KEY"),
            message="m", config=load_config(CONFIG), config_path=CONFIG, replayed_sink=[]))
    ends = _ended(tmp_path, "run-a")
    assert ends and ends[-1]["outcome"] == want, ends


# A Kimi Code call through the egress proxy stopped at the request limit or outside the
# approved plan ends "paused"; any other exception ends "error".
@pytest.mark.parametrize("kind,want", [("limit", "paused"), ("other", "error")])
@pytest.mark.parametrize("stage,role,rnd", ROLES)
def test_a_proxied_subscription_call_stopped_by_the_request_limit_records_paused(
        tmp_path, monkeypatch, stage, role, rnd, kind, want):
    # Stand-in proxied call that raises the stop for this case.
    async def run_role(**kw):
        raise _stop(kind, role, rnd)

    monkeypatch.setattr(sdk_stages, "run_role", run_role)
    audit = AuditLog(tmp_path, "run-k")
    billing = SimpleNamespace(may_fall_back=lambda f: False, record=lambda **k: None)
    with pytest.raises((request_limit.ScopePaused, RuntimeError)):
        asyncio.run(sdk_stages._run_subscription_proxied(
            stage=stage, tracer=None, ticket_id="T-1", candidate_id=None, builder_id=None,
            round=rnd, span_ids=[], run_id="run-k", replayed_sink=[], audit=audit,
            tool_sink=None, billing=billing, adapter=SimpleNamespace(id="kimi-code-standin",
                                                                     name="Kimi Code"),
            role=role, spec=ModelSpec(model="kimi/kimi-k3", api_key_env="KIMI_API_KEY"),
            message="m", config=load_config(CONFIG), config_path=CONFIG))
    [end] = _ended(tmp_path, "run-k")
    assert (end["role"], end["outcome"]) == (role.value, want), end


# Returns the spans that name a model in run run_id's trace log, after asserting its
# hash chain verifies.
def _spans(tmp_path, run_id: str) -> list[dict]:
    from harness.record.observability import TraceLog

    log = TraceLog(tmp_path / "traces", run_id)
    assert log.verify_chain()[0], log.verify_chain()
    return [s for s in log.read() if s.get("model")]


# On the plan, proxied and API routes, the stopped call's span outcome agrees with its
# role_ended and the trace chain holds.
@pytest.mark.parametrize("kind,want", [("limit", "paused"), ("outside", "paused"),
                                       ("other", "error")])
@pytest.mark.parametrize("path", ["plan", "proxied", "api"])
def test_the_span_of_a_call_stopped_by_the_request_limit_says_paused(
        tmp_path, monkeypatch, path, kind, want):
    from harness.record.observability import TraceLog, Tracer

    role, rnd = (Role.RND_COMPARE, None) if path != "api" else (Role.SECURITY_REVIEWER, 2)

    # Stand-in provider call for every route that raises the stop for this case.
    async def raising(**kw):
        raise _stop(kind, role, rnd)

    monkeypatch.setattr(plan_role, "run_role_on_plan", raising)
    monkeypatch.setattr(sdk_stages, "run_role", raising)
    tracer = Tracer(TraceLog(tmp_path / "traces", "run-s"))
    audit = AuditLog(tmp_path, "run-s")
    billing = SimpleNamespace(may_fall_back=lambda f: False, record=lambda **k: None)
    common = {"stage": "compare" if rnd is None else "review", "tracer": tracer,
              "ticket_id": "T-1", "round": rnd, "run_id": "run-s", "replayed_sink": [],
              "audit": audit, "role": role, "message": "m", "config": load_config(CONFIG),
              "config_path": CONFIG}
    with pytest.raises((request_limit.ScopePaused, RuntimeError)):
        if path == "plan":
            asyncio.run(sdk_stages._run_plan_traced(
                candidate_id=None, builder_id=None, span_ids=[], tool_sink=None,
                billing=billing, plan_provider="codex",
                spec=ModelSpec(model="openai/gpt-5.6-terra", api_key_env="OPENAI_API_KEY"),
                **common))
        elif path == "proxied":
            asyncio.run(sdk_stages._run_subscription_proxied(
                candidate_id=None, builder_id=None, span_ids=[], tool_sink=None,
                billing=billing, adapter=SimpleNamespace(id="kimi-code-standin", name="Kimi Code"),
                spec=ModelSpec(model="kimi/kimi-k3", api_key_env="KIMI_API_KEY"), **common))
        else:
            asyncio.run(sdk_stages.run_traced_role(
                ledger=None, spec=ModelSpec(model="anthropic/claude-sonnet-5",
                                            api_key_env="ANTHROPIC_API_KEY"), **common))
    [span] = _spans(tmp_path, "run-s")
    assert span["outcome"] == want, span
    assert _ended(tmp_path, "run-s")[-1]["outcome"] == want


# Writes a run whose paused call ended "error" (a shape the engine does not write), with its
#   request_limit_paused and a pausing ticket outcome.
# Returns: the run directory.
def _error_record(tmp_path, role: Role, rnd):
    audit = AuditLog(tmp_path / "runs", "run-err")
    audit.record(events.RunStart(objective="T", ticket_path="", config=str(CONFIG), resumed_from="",
                                 tool_confinement=events.MIN_CONFINEMENT,
                                 role_instructions=events.ROLE_INSTRUCTIONS))
    audit.record(events.RoleStarted(stage="compare" if rnd is None else "review", role=role,
                                    ticket_id="T-1", round=rnd))
    detail = "Paused before sending: this run used its request limit (3 of 3)."
    audit.record(events.RequestLimitPaused(reason="limit", detail=detail, agent=role.value,
                                           round=rnd, used=3, limit=3))
    audit.record(events.RoleEnded(stage="compare" if rnd is None else "review", role=role,
                                  outcome="error", ticket_id="T-1", round=rnd, detail=detail))
    audit.record(events.TicketOutcome(ticket_id="T-1", status="paused_scope", rounds_used=0))
    return tmp_path / "runs" / "run-err"


# A role_ended "error" reads as the failure it records, even in a run that paused: no
# outcome is reinterpreted from other records.
def test_an_error_outcome_is_never_read_as_a_pause(tmp_path):
    run_dir = _error_record(tmp_path, Role.RND_COMPARE, None)
    view = reader.live_view(run_dir)
    states = [x["state"] for x in view["execution"]["executions"] if x.get("kind") == "agent"]
    assert states == ["failed"], states
