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

import ast
import asyncio
from pathlib import Path

import pytest

import harness.agents.sdk_stages as stages_mod
from harness.agents.schemas import SynthesisOut
from harness.models import Role
from harness.record import events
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

# Checks that logs of schema 3 to 6 are refused as unreadable and that the current
# schema is 7.
def test_a_log_from_an_older_schema_is_refused_whole():
    from harness.ui import reader

    raw = [{"ts": "2026-01-01T00:00:00Z", "run_id": "run-old", "event": "run_start",
            "schema_version": 3, "objective": "o", "ticket_path": "", "config": "c",
            "resumed_from": ""}]
    for older in (3, 4, 5, 6):
        raw[0]["schema_version"] = older
        with pytest.raises(events.UnreadableEvent, match=f"schema {older}"):
            events.parse_all(raw)
    assert events.SCHEMA == 7
    assert reader is not None


# Checks that a schema-6 log (an unsupported development version's) is refused, never
# upgraded: parse_all raises, the run page cannot open it and says only the unsupported
# sentence, and its file is left byte for byte.
def test_a_schema_6_log_is_refused_as_unsupported_and_kept(tmp_path):
    import json

    from harness.record import run_build
    from harness.ui import reader
    from tests.support import audit_fixture as af

    run = af.finished(tmp_path / "run-six", "ready_for_pr", af.verdict())
    lines = [json.loads(x) for x in (run / "audit.jsonl").read_text().splitlines()]
    lines[0]["schema_version"] = 6
    (run / "audit.jsonl").write_text("".join(json.dumps(x) + "\n" for x in lines))
    before = (run / "audit.jsonl").read_bytes()
    with pytest.raises(events.UnreadableEvent, match="unsupported development version"):
        events.parse_all(lines)
    with pytest.raises(reader.UnreadableRun):
        reader.live_view(run)
    held = reader.record_restriction(run)
    assert held["kind"] == "unsupported" and held["sentence"] == run_build.SENTENCE
    assert held["read_only"] is True
    assert (run / "audit.jsonl").read_bytes() == before
    assert reader.record_restriction(af.finished(tmp_path / "run-seven")) is None


# Checks that a log without run_start (as the negative-control runner writes) is
# refused unless archive.json names this version's schema, and refused as unsupported
# for any other.
def test_an_eval_log_without_run_start_reads_under_its_marker_schema(tmp_path):
    import json

    from harness.ui import reader
    from tests.support import audit_fixture as af

    run = tmp_path / "run-eval"
    af.write(run, af.build(), af.verdict(), af.rerun(outcome="inconclusive"),
             af.outcome("escalated_round_cap"))
    with pytest.raises(reader.UnreadableRun, match="not run_start"):
        reader.build_view(run)
    (run / "archive.json").write_text(json.dumps({"schema_version": events.SCHEMA}))
    view = reader.build_view(run)
    assert view.decision.status == "escalated_round_cap"
    assert view.started, "a headless log still has a start time"
    (run / "archive.json").write_text(json.dumps({"schema_version": 6}))
    with pytest.raises(reader.UnreadableRun, match="unsupported development version"):
        reader.build_view(run)


# Checks in harness/ui/reader.py's source text that the removed inference snippets
# do not appear, and that _builder_activity still exists and reads RoleStarted and
# RoleEnded, not grant ids.
def test_the_four_inference_paths_are_gone():
    src = (ROOT / "harness/ui/reader.py").read_text()
    for gone in (
        'if s.get("stage") == "build" and s.get("grant_id")',   # proxy/span join
        'cid = s.get("conversation_id") or s.get("span_id")',    # span-keyed agents
        'a["status"] == LaneStatus.RUNNING and not live',        # cut from absence
        '"verdict": "reviewing"',                                # stage from side-effects
        "_SPAN_OUTCOME",                                         # status from the span
    ):
        assert gone not in src, f"an inference path is back: {gone!r}"
    tree = ast.parse(src)
    names = {n.name for n in ast.walk(tree) if isinstance(n, ast.FunctionDef)}
    assert "_builder_activity" in names, "the builder-activity reader was removed, not rewritten"
    fn = next(n for n in ast.walk(tree) if isinstance(n, ast.FunctionDef)
              and n.name == "_builder_activity")
    body = ast.unparse(fn)
    assert "RoleStarted" in body and "RoleEnded" in body
    assert "grant_id" not in body


# Checks that a role_started record alone, with no spans or proxy rows, shows the
# role as running in the live view.
def test_the_reader_reads_a_running_role_from_its_start(tmp_path):
    from harness.ui import reader
    from tests.support import audit_fixture as F

    run = tmp_path / "run-x"
    F.write(run, F.run_start(),
            F.role_started(stage="plan", role="planner", builder_id=None, round=None))
    (run / "proxy.jsonl").write_text("")
    lv = reader.live_view(run)
    lane = next(s["lanes"][0] for s in lv["stages"] if s.get("id") == "planner")
    assert lane["status"] == "running"
    assert lv["stage"] == "planning"
