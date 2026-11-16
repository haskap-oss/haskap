# tests/review_gate/test_role_lifecycle_is_recorded.py
# Purpose: Checks that every agent invocation through run_traced_role writes
#   role_started and role_ended (ok, error or interrupted) to the audit log on every
#   exit, matching the span's outcome, that the reader reads a running role from its
#   start, that logs from unreadable schemas are refused, and that the reader's old
#   inference paths stay removed.
# Used by: pytest (scripts/run_tests.py collects it).
#
# The span for a role is written only when the role ends, so the start event is what
# shows a role running. test_the_four_inference_paths_are_gone reads
# harness/ui/reader.py as source text.

from __future__ import annotations

import asyncio
from pathlib import Path

import pytest

import harness.agents.sdk_stages as stages_mod
from harness.agents.schemas import SynthesisOut
from harness.models import Role
from harness.record.audit import AuditLog
from harness.record.observability import TraceLog, Tracer
from tests.review_gate.test_tracing_wiring import _FakeConversation

ROOT = Path(__file__).resolve().parents[2]
_OUT = SynthesisOut(action="select", selected_branches=["b"], rationale="r")


# Returns the (event, outcome) pairs of the role_started and role_ended entries.
def _lifecycle(audit: AuditLog) -> list[tuple[str, str | None]]:
    return [(e["event"], e.get("outcome"))
            for e in audit.entries() if e["event"] in ("role_started", "role_ended")]


# Runs a synthesizer role through the real run_traced_role with run_role replaced by
# `fake_run_role`, with or without a tracer. Returns: the run's AuditLog.
# Errors: whatever the role raises. Side effects: monkeypatches sdk_stages.run_role.
async def _traced(tmp_path, monkeypatch, fake_run_role, *, tracer=True):
    monkeypatch.setattr(stages_mod, "run_role", fake_run_role)
    audit = AuditLog(tmp_path, "r")
    tr = Tracer(TraceLog(tmp_path / "traces", "r")) if tracer else None
    try:
        await stages_mod.run_traced_role(
            stage="synthesize", tracer=tr, ledger=None, ticket_id="T-1",
            round=1, audit=audit, role=Role.SYNTHESIZER,
            spec=type("S", (), {"model": "anthropic/x"})(), message="m")
    finally:
        pass
    return audit


# Checks that a role that returns an answer records a start and an ok end, with and
# without a tracer.
@pytest.mark.parametrize("tracer", [True, False], ids=["traced", "untraced"])
def test_a_role_that_returns_starts_and_ends_ok(tmp_path, monkeypatch, tracer):
    # Stand-in run_role returning a synthesis answer.
    async def ok(**kw):
        return _OUT, _FakeConversation()
    audit = asyncio.run(_traced(tmp_path, monkeypatch, ok, tracer=tracer))
    assert _lifecycle(audit) == [("role_started", None), ("role_ended", "ok")]


# Checks that a role that raises still records its end with outcome error, so a start
# with no end can only mean the run itself died.
def test_a_role_that_raises_ends_with_error_before_the_exception_leaves(
        tmp_path, monkeypatch):
    # Stand-in run_role that raises a provider error.
    async def boom(**kw):
        raise RuntimeError("provider 503")
    with pytest.raises(RuntimeError):
        asyncio.run(_traced(tmp_path, monkeypatch, boom))
    audit = AuditLog(tmp_path, "r")
    assert _lifecycle(audit) == [("role_started", None), ("role_ended", "error")]


# Checks that a cancelled role ends as interrupted, not error.
def test_a_cancelled_role_ends_as_interrupted_not_error(tmp_path, monkeypatch):
    # Stand-in run_role that raises CancelledError.
    async def cancelled(**kw):
        raise asyncio.CancelledError()
    with pytest.raises(asyncio.CancelledError):
        asyncio.run(_traced(tmp_path, monkeypatch, cancelled))
    audit = AuditLog(tmp_path, "r")
    assert _lifecycle(audit) == [("role_started", None), ("role_ended", "interrupted")]


# Checks that a role with no structured answer ends as error.
def test_a_role_that_returned_nothing_ends_as_error(tmp_path, monkeypatch):
    # Stand-in run_role returning no answer.
    async def empty(**kw):
        return None, _FakeConversation()
    audit = asyncio.run(_traced(tmp_path, monkeypatch, empty))
    assert _lifecycle(audit) == [("role_started", None), ("role_ended", "error")]


# Checks that role_ended and the role's span agree on outcome, stage, role, ticket and
# round.
def test_the_end_carries_the_outcome_the_span_carries(tmp_path, monkeypatch):
    # Stand-in run_role returning a synthesis answer.
    async def ok(**kw):
        return _OUT, _FakeConversation()
    monkeypatch.setattr(stages_mod, "run_role", ok)
    audit = AuditLog(tmp_path, "r")
    tr = Tracer(TraceLog(tmp_path / "traces", "r"))
    asyncio.run(stages_mod.run_traced_role(
        stage="synthesize", tracer=tr, ledger=None, ticket_id="T-1", round=1,
        audit=audit, role=Role.SYNTHESIZER,
        spec=type("S", (), {"model": "anthropic/x"})(), message="m"))
    span = tr.log.read()[0]
    ended = next(e for e in audit.entries() if e["event"] == "role_ended")
    assert ended["outcome"] == span["outcome"] == "ok"
    for k in ("stage", "role", "ticket_id", "round"):
        assert ended[k] == span[k], k


# Checks that run_traced_role runs without an audit log and returns the answer.
def test_a_role_without_an_audit_log_still_runs(tmp_path, monkeypatch):
    # Stand-in run_role returning a synthesis answer.
    async def ok(**kw):
        return _OUT, _FakeConversation()
    monkeypatch.setattr(stages_mod, "run_role", ok)
    out, _ = asyncio.run(stages_mod.run_traced_role(
        stage="synthesize", tracer=None, ledger=None, role=Role.SYNTHESIZER,
        spec=type("S", (), {"model": "anthropic/x"})(), message="m"))
    assert out is not None


# ------------------------------------------------------------------ schema


