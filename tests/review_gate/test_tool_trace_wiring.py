# tests/review_gate/test_tool_trace_wiring.py
# Purpose: Checks that the tool-call recorder is installed: run_role passes the event
#   callback to the SDK, and run_traced_role builds a recorder, parents its tool spans
#   to the role's span and flushes them even when the role raises.
# Used by: pytest (scripts/run_tests.py collects it).
#
# tests/review_gate/test_tool_trace.py checks that the recorder turns SDK events into
# spans; this module checks that production code installs it.

from __future__ import annotations

import asyncio
import json

import pytest

from harness.agents import sdk_stages
from harness.agents.sdk_stages import run_traced_role
from harness.config import ModelSpec
from harness.models import Role
from harness.record.observability import TraceLog, Tracer


# Checks that run_role passes on_event to the SDK Conversation's callbacks.
def test_run_role_hands_the_callback_to_the_sdk(monkeypatch, config, tmp_path):
    from tests.support.real_run_role import drive

    # The callback whose identity the test looks for; it does nothing.
    def on_event(_e):
        return None

    _, seen = drive(monkeypatch, config, tmp_path, on_event=on_event)
    assert seen["callbacks"] == [on_event], (
        "run_role must pass on_event to the SDK's callbacks parameter; "
        "without it the recorder is constructed and never called")


# Returns a Tracer writing run-1's spans under tmp_path.
def _tracer(tmp_path):
    return Tracer(TraceLog(tmp_path, "run-1"))


# Returns run-1's recorded spans, or [] when none were written.
def _spans(tmp_path):
    path = tmp_path / "run-1" / "spans.jsonl"
    if not path.exists():
        return []
    return [json.loads(line) for line in path.read_text().splitlines()]


# Replaces sdk_stages.run_role with a stand-in agent loop that feeds `emit_events` to
# on_event and then returns or raises `raises`; usage_of and stuck_detected are
# replaced too. Side effects: monkeypatches sdk_stages.
def _patch_run_role(monkeypatch, *, emit_events=(), raises=None):
    # Stand-in conversation with no agent.
    class _Conversation:
        agent = None

    # Stand-in run_role: registers a conversation, emits the events, then raises or
    # returns (None, conversation).
    async def fake(*, on_event=None, grant_sink=None, conversation_sink=None,
                   **kwargs):
        if conversation_sink is not None:
            conversation_sink.append(_Conversation())
        for event in emit_events:
            if on_event is not None:
                on_event(event)
        if raises is not None:
            raise raises
        return None, _Conversation()

    monkeypatch.setattr(sdk_stages, "run_role", fake)
    monkeypatch.setattr(sdk_stages, "usage_of", lambda c: (0.0, 0, 0))
    monkeypatch.setattr(sdk_stages, "stuck_detected", lambda c: False)


# Returns one action/observation pair for tool call c1 (a urllib3 pin question).
def _events():
    from tests.review_gate.test_tool_trace import _action, _observation

    return [_action("c1", "how do I pin urllib3"),
            _observation("c1", "pin it in requirements.lock")]


# Checks through the real run_traced_role that the tool call made in the role leaves
# one span with its input, output and candidate id.
def test_a_traced_role_records_the_tool_calls_it_made(monkeypatch, tmp_path, config):
    _patch_run_role(monkeypatch, emit_events=_events())
    tracer = _tracer(tmp_path)

    asyncio.run(run_traced_role(
        stage="build", builder_id="builder-a", tracer=tracer, ledger=None,
        candidate_id="candidate-a",
        role=Role.BUILDER, spec=ModelSpec(model="anthropic/claude-sonnet-4-6"),
        message="m", response_schema=None, config=config,
        config_path=tmp_path / "c.yaml",
    ))

    tools = [s for s in _spans(tmp_path) if s["tool_name"]]
    assert len(tools) == 1, "the tool call made inside the role left no span"
    assert "pin urllib3" in tools[0]["tool_input"]
    assert "requirements.lock" in tools[0]["tool_output"]
    assert tools[0]["candidate_id"] == "candidate-a"


# Checks that the tool span's parent is the role's span.
def test_a_tool_span_hangs_under_its_role_span(monkeypatch, tmp_path, config):
    _patch_run_role(monkeypatch, emit_events=_events())
    tracer = _tracer(tmp_path)

    asyncio.run(run_traced_role(
        stage="build", builder_id="builder-a", tracer=tracer, ledger=None,
        role=Role.BUILDER, spec=ModelSpec(model="anthropic/claude-sonnet-4-6"),
        message="m", response_schema=None, config=config,
        config_path=tmp_path / "c.yaml",
    ))

    spans = _spans(tmp_path)
    role_span = next(s for s in spans if not s["tool_name"])
    tool_span = next(s for s in spans if s["tool_name"])
    assert tool_span["parent_span_id"] == role_span["span_id"]


# Checks that when the role raises mid-tool, the pending action is still flushed as a
# tool span with outcome error.
def test_a_role_that_dies_still_records_what_it_was_doing(
    monkeypatch, tmp_path, config
):
    from tests.review_gate.test_tool_trace import _action

    _patch_run_role(
        monkeypatch,
        emit_events=[_action("c1", "the last thing it tried")],
        raises=RuntimeError("provider outage"),
    )
    tracer = _tracer(tmp_path)

    with pytest.raises(RuntimeError):
        asyncio.run(run_traced_role(
            stage="build", builder_id="builder-a", tracer=tracer, ledger=None,
            role=Role.BUILDER, spec=ModelSpec(model="anthropic/claude-sonnet-4-6"),
            message="m", response_schema=None, config=config,
            config_path=tmp_path / "c.yaml",
        ))

    tools = [s for s in _spans(tmp_path) if s["tool_name"]]
    assert len(tools) == 1
    assert "the last thing it tried" in tools[0]["tool_input"]
    assert tools[0]["outcome"] == "error"
