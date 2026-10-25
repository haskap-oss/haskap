# tests/subscriptions/test_claude_turn_tokens.py
# Purpose: Checks that the output tokens of a Claude Code turn's requests, as counted in
#   the run's ledger, add up to the turn's own output.
# Used by: pytest (scripts/run_tests.py collects it).
# Claude Code's stream writes each model response as an assistant event whose usage is
# the response's usage when it began, so its output tokens are a handful. The turn's own
# usage (the session's modelUsage) has the whole; harness.subscription.claude_runtime
# _finish puts what the stream did not report on the turn's last request. Checked on the
# event shape the pinned binary writes (content synthetic), and end to end with the
# pinned binary against the stand-in Anthropic, whose responses start at 1 output token
# and end at the figure each step gives.

from __future__ import annotations

import pytest

from tests.subscriptions.test_claude_cut_answer import (
    _assistant,
    _replay,
    _success,
    _tool_result,
)
from tests.subscriptions.test_claude_runtime import _turn, world  # noqa: F401
from tests.support import testroot
from tests.support.claude_mcp import Mcp
from tests.support.claude_standin import needs_claude_code
from tests.support.policy_lift import lift_claude_relay  # noqa: F401

MODEL = "claude-sonnet-5"


# Returns a result-event modelUsage block for MODEL with the given output and input
# tokens.
def _usage(output: int, input: int = 900) -> dict:
    return {"modelUsage": {MODEL: {"inputTokens": input, "outputTokens": output,
                                   "cacheReadInputTokens": 0, "cacheCreationInputTokens": 0}}}


# Checks that a turn of one StructuredOutput response is counted at the turn's 1,396
# output tokens while its input stays the request's own.
def test_a_structured_answer_is_counted_at_the_turns_output_not_the_streams_start():
    out = _replay([
        _assistant("msg_1", [{"type": "tool_use", "id": "toolu_1", "name": "StructuredOutput",
                              "input": {"what": "a long synthesis"}}]),
        _tool_result("toolu_1", "Structured output provided successfully"),
        {**_success({"what": "a long synthesis"}), **_usage(1396, 6941)}])
    assert out.status == "completed"
    assert out.usage["outputTokens"] == 1396
    assert [r["outputTokens"] for r in out.request_usage] == [1396]
    assert out.request_usage[0]["inputTokens"] == 900, "each request's input stays its own"


# Checks that the remainder of the turn's output goes on the last request, so the
# requests add up to the turn's total.
def test_a_turn_of_several_requests_adds_up_to_its_output():
    out = _replay([
        _assistant("msg_1", [{"type": "tool_use", "id": "toolu_1",
                              "name": "mcp__haskap__terminal", "input": {"command": "true"}}]),
        _tool_result("toolu_1", "ok"),
        _assistant("msg_2", [{"type": "tool_use", "id": "toolu_2", "name": "StructuredOutput",
                              "input": {"what": "done"}}]),
        _tool_result("toolu_2", "Structured output provided successfully"),
        {**_success({"what": "done"}), **_usage(500)}])
    assert [r["outputTokens"] for r in out.request_usage] == [1, 499]
    assert sum(r["outputTokens"] for r in out.request_usage) == out.usage["outputTokens"] == 500


# Checks that, with no session usage, a later event of the same response that reports
# more output sets the request's count once.
def test_a_later_block_of_the_same_response_raises_its_count_and_nothing_is_counted_twice():
    later = _assistant("msg_1", [{"type": "tool_use", "id": "toolu_1", "name": "StructuredOutput",
                                  "input": {"what": "x"}}])
    later["message"]["usage"] = {"input_tokens": 900, "output_tokens": 60}
    out = _replay([
        _assistant("msg_1", [{"type": "text", "text": "Answering."}]), later,
        _tool_result("toolu_1", "Structured output provided successfully"),
        _success({"what": "x"})])
    assert out.requests == 1 and [r["outputTokens"] for r in out.request_usage] == [60]
    assert out.usage["outputTokens"] == 60


# Checks with the pinned binary that a tool call (30 output tokens) and an answer (700)
# add up to the turn's 730, not to the 1 each response began with.
@pytest.mark.toolchain
@needs_claude_code()
def test_the_pinned_claude_codes_turn_is_counted_at_its_whole_output(world):  # noqa: F811
    world.queue({"tool": "mcp__haskap__terminal", "input": {"command": "true"},
                 "usage": {"final_output_tokens": 30}},
                {"structured": {"what": "done"}, "usage": {"final_output_tokens": 700}})
    sock = testroot.tools_socket("tokens")
    mcp = Mcp(sock)
    try:
        _, _, out = _turn(socket=sock, schema={
            "type": "object", "properties": {"what": {"type": "string"}}, "required": ["what"],
            "additionalProperties": False})
    finally:
        mcp.close()
    assert out.status == "completed", out.error
    assert out.requests == 2 and out.usage["outputTokens"] == 730, (out.usage, out.request_usage)
    assert sum(r["outputTokens"] for r in out.request_usage) == 730
