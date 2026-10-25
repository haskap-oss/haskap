# tests/review_gate/test_trace_never_kills_the_run.py
# Purpose: Checks that a failing trace write cannot kill the work it traces: on an
#   unwritable spans directory the role completes, its own error is not masked, and
#   its spend is charged before the trace is written; a non-disk error in the span
#   writer is still raised.
# Used by: pytest (scripts/run_tests.py collects it).
#
# Tool spans are written from an SDK callback the SDK invokes unguarded, and the role
# span from a `finally:` block, where an OSError would replace the body's exception.
# The tests make the directory really unwritable instead of mocking the guard.

from __future__ import annotations

import asyncio
import json
import os
import stat

import pytest

from harness.agents import sdk_stages
from harness.agents.sdk_stages import run_traced_role
from harness.config import ModelSpec
from harness.models import Role
from harness.record.budget import Ledger
from harness.record.observability import TraceLog, Tracer


# Provides a Tracer whose real spans directory is made read-only for the test, and
# restores write permission afterwards.
@pytest.fixture
def unwritable(tmp_path):
    log = TraceLog(tmp_path, "run-1")
    os.chmod(log.dir, stat.S_IRUSR | stat.S_IXUSR)
    yield Tracer(log)
    os.chmod(log.dir, stat.S_IRWXU)


# Stand-in conversation with no agent.
class _Conversation:
    agent = None


# The run's real Ledger, also keeping every charge in `charges` for the test.
class _Ledger(Ledger):
    # Creates the ledger with a $100 run ceiling and an empty charge list.
    def __init__(self):
        super().__init__(run_usd_ceiling=100.0)
        self.charges = []

    # Records the charge's arguments, then charges the real ledger.
    def charge(self, **kw):
        self.charges.append(kw)
        super().charge(**kw)


# Replaces sdk_stages.run_role with a stand-in agent loop that reports a grant and a
# conversation, emits one terminal action and then returns or raises `raises`; usage is
# $0.42 with 70000/4704 tokens. Side effects: monkeypatches sdk_stages.
def _patch(monkeypatch, *, raises=None):
    from openhands.sdk.event import ActionEvent
    from openhands.sdk.llm.message import MessageToolCall, TextContent
    from openhands.tools.terminal.definition import TerminalAction

    # Returns a real SDK terminal ActionEvent for call c1.
    def action():
        return ActionEvent(
            thought=[TextContent(text="t")], tool_name="terminal",
            tool_call_id="c1", action=TerminalAction(command="q"),
            tool_call=MessageToolCall(id="c1", name="terminal",
                                      arguments=json.dumps({"query": "q"}),
                                      origin="completion"),
            llm_response_id="r")

    # Stand-in run_role: fills the grant and conversation sinks, emits the action, then
    # raises or returns (None, conversation).
    async def fake(*, on_event=None, grant_sink=None, conversation_sink=None,
                   **kwargs):
        if grant_sink is not None:
            grant_sink.append("hx-abc")
        if conversation_sink is not None:
            conversation_sink.append(_Conversation())
        if on_event:
            on_event(action())
        if raises is not None:
            raise raises
        return None, _Conversation()

    monkeypatch.setattr(sdk_stages, "run_role", fake)
    monkeypatch.setattr(sdk_stages, "usage_of", lambda c: (0.42, 70000, 4704))
    monkeypatch.setattr(sdk_stages, "stuck_detected", lambda c: False)


# Runs a builder role through the real run_traced_role with `tracer` and `ledger`.
# Returns: run_traced_role's result.
def _go(tracer, ledger, config, tmp_path):
    return asyncio.run(run_traced_role(
        stage="build", builder_id="builder-a", tracer=tracer, ledger=ledger,
        role=Role.BUILDER, spec=ModelSpec(model="anthropic/claude-sonnet-4-6"),
        message="m", response_schema=None, config=config,
        config_path=tmp_path / "c.yaml",
    ))


# Checks that a role completes on an unwritable trace and the tracer counts the
# spans it dropped.
def test_a_full_disk_does_not_kill_a_healthy_role(
    monkeypatch, unwritable, config, tmp_path
):
    _patch(monkeypatch)
    _go(unwritable, _Ledger(), config, tmp_path)
    assert unwritable.dropped_spans > 0, (
        "nothing was dropped, so this test is not exercising a failing write")


# Checks that when the role raises on an unwritable trace, the role's own error (the
# 503) propagates, not an OSError from the span write in `finally:`.
def test_a_full_disk_does_not_mask_the_error_that_killed_the_run(
    monkeypatch, unwritable, config, tmp_path
):
    _patch(monkeypatch, raises=RuntimeError("GeminiException: 503 high demand"))

    with pytest.raises(RuntimeError) as caught:
        _go(unwritable, _Ledger(), config, tmp_path)

    assert "503 high demand" in str(caught.value)
    assert not isinstance(caught.value, OSError)


# Checks that a role that raises on an unwritable trace still charges its spend to
# the ledger.
def test_a_full_disk_does_not_lose_the_spend_record(
    monkeypatch, unwritable, config, tmp_path
):
    _patch(monkeypatch, raises=RuntimeError("GeminiException: 503 high demand"))
    ledger = _Ledger()

    with pytest.raises(RuntimeError):
        _go(unwritable, ledger, config, tmp_path)

    assert ledger.charges, "spend already made was never charged"


# Checks that on a writable disk nothing is dropped and the tool span is written.
def test_a_writable_disk_still_records_everything(
    monkeypatch, config, tmp_path
):
    tracer = Tracer(TraceLog(tmp_path, "run-ok"))
    _patch(monkeypatch)
    _go(tracer, _Ledger(), config, tmp_path)

    spans = [json.loads(x) for x
             in (tmp_path / "run-ok" / "spans.jsonl").read_text().splitlines()]
    assert tracer.dropped_spans == 0
    assert any(s["tool_name"] == "terminal" for s in spans)


# Checks that a span dropped on a failed write leaves the chain intact: the next
# written span does not claim the dropped one as its predecessor.
def test_a_dropped_span_leaves_the_hash_chain_intact(unwritable, tmp_path):
    unwritable.tool_span(stage="build", role="builder", tool_name="t")
    os.chmod(unwritable.log.dir, stat.S_IRWXU)
    unwritable.tool_span(stage="build", role="builder", tool_name="t2")

    ok, detail = unwritable.log.verify_chain()
    assert ok, detail


# Stand-in span log whose append raises `exc`, an error that is not a disk error.
class _HostileLog:
    # Stores the run id, directory and the exception to raise.
    def __init__(self, tmp_path, exc):
        self.run_id = "run-hostile"
        self.dir = tmp_path
        self._exc = exc

    # Raises the stored exception.
    def append(self, span):
        raise self._exc


# Checks that a ValueError from the span log is raised and not counted as a dropped
# span: the guard catches only OSError, so tracer defects stay visible.
def test_a_defect_in_the_span_write_is_not_swallowed(tmp_path):
    tracer = Tracer(_HostileLog(tmp_path, ValueError("bad span")))

    with pytest.raises(ValueError):
        tracer.tool_span(stage="build", role="builder", tool_name="t")
    assert tracer.dropped_spans == 0, "a defect was counted as a dropped span"


# Checks that spend is charged before the trace is flushed, using a span log that
# fails with ValueError (which the OSError guard does not catch).
def test_money_is_charged_before_the_trace_is_written(
    monkeypatch, tmp_path, config
):
    _patch(monkeypatch, raises=RuntimeError("GeminiException: 503 high demand"))
    ledger = _Ledger()
    tracer = Tracer(_HostileLog(tmp_path, ValueError("bad span")))

    # Either exception may propagate: which one wins depends on the ordering, not on
    # this test. What is asserted is that the charge survived either way.
    with pytest.raises((ValueError, RuntimeError)):
        _go(tracer, ledger, config, tmp_path)

    assert ledger.charges, (
        "the trace write failed and took the spend record with it; charge "
        "first so money never depends on the trace succeeding")
