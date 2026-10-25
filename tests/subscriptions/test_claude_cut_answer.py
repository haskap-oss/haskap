# tests/subscriptions/test_claude_cut_answer.py
# Purpose: Checks that an answer the connection cut is never the role's answer on every
#   Claude Code Haskap runs (the Claude subscription and the GLM Coding Plan).
# Used by: pytest (scripts/run_tests.py collects it);
#   tests/subscriptions/test_claude_turn_tokens.py imports its event builders and
#   _replay.
# From 2.1.288 Claude Code continues from a response the connection cut after its
# content arrived: it runs the cut message's tool calls, StructuredOutput among them,
# reports the drop in its own API-error notice ("API Error: Connection lost
# mid-response. The response above may be incomplete.", is_api_error_message, error
# server_error) and ends the turn with result success, the cut answer as its
# structured_output. 2.1.285 asked again instead. Haskap takes neither the cut answer
# nor the success: such a turn fails as a connection fault (claude_incomplete_response,
# classified AMBIGUOUS), and the plan path asks again within its bound without rerunning
# finished tool calls (tests/journeys/test_prelive_stream_faults.py).
# The rule is checked on the event sequence the pinned 2.1.296 writes (shape recorded
# from the binary against the stand-in, content synthetic), and end to end with the real
# pinned binary against the stand-in Anthropic and the stand-in Z.ai coding endpoint.

from __future__ import annotations

from types import SimpleNamespace

import pytest

from harness.subscription import classify
from harness.subscription import claude_runtime as cr
from harness.subscription.codex_runtime import TurnResult
from tests.subscriptions.test_claude_runtime import _turn, world  # noqa: F401
from tests.support import glm_coding_fixture as fixture
from tests.support.claude_fixture import needs_claude
from tests.support.claude_standin import acted
from tests.support.policy_lift import lift_claude_relay  # noqa: F401

REAL = needs_claude()
glm = fixture.glm
SCHEMA = {"type": "object", "properties": {"what": {"type": "string"}}, "required": ["what"],
          "additionalProperties": False}
SESSION = "c3b5f1d7-0000-4000-8000-000000000001"


# Returns a Claude Code stream assistant event with the given message id and content
# blocks; extra may set model, stop_reason and other top-level fields.
def _assistant(mid: str, blocks: list[dict], **extra) -> dict:
    return {"type": "assistant", "parent_tool_use_id": None, "session_id": SESSION,
            "message": {"id": mid, "type": "message", "role": "assistant",
                        "model": extra.pop("model", "claude-sonnet-5"), "content": blocks,
                        "stop_reason": extra.pop("stop_reason", None),
                        "usage": {"input_tokens": 900, "output_tokens": 1}}, **extra}


# Returns a Claude Code stream user event carrying one tool result.
def _tool_result(tid: str, text: str) -> dict:
    return {"type": "user", "parent_tool_use_id": None, "session_id": SESSION,
            "message": {"role": "user", "content": [{"type": "tool_result", "tool_use_id": tid,
                                                      "content": text}]}}


CUT_NOTICE = _assistant("d0b1f80d-0000-4000-8000-000000000002",
                        [{"type": "text", "text": "API Error: Connection lost mid-response. "
                                                  "The response above may be incomplete."}],
                        model="<synthetic>", stop_reason="stop_sequence", error="server_error",
                        is_api_error_message=True)


# Returns a successful result event, with structured_output when structured is given.
def _success(structured=None, text="") -> dict:
    return {"type": "result", "subtype": "success", "is_error": False, "stop_reason": "tool_use",
            "terminal_reason": "completed", "num_turns": 3, "session_id": SESSION,
            "result": text, **({"structured_output": structured} if structured is not None else {})}


# Feeds events through ClaudeRuntime's own event handling and finishes the turn as
# run_turn does, with no process.
# Returns: The TurnResult.
def _replay(events: list[dict]) -> TurnResult:
    rt = cr.ClaudeRuntime(instructions="ROLE: the builder.")
    rt.model = "claude-sonnet-5"
    st, out = cr._Turn(), TurnResult(turn_id="t", status="inProgress")
    for ev in events:
        rt._event(ev, st, out)
    st.eof = True
    return rt._finish(out, st, SimpleNamespace(returncode=0))


# Returns one Haskap terminal call and its result followed by answer_events.
def _tool_then(answer_events: list[dict]) -> list[dict]:
    return [_assistant("msg_1", [{"type": "tool_use", "id": "toolu_1",
                                  "name": "mcp__haskap__terminal", "input": {"command": "true"}}]),
            _tool_result("toolu_1", "ok"), *answer_events]


# Checks that a success after the cut notice fails as claude_incomplete_response on both
# routes and keeps the earlier tool call as completed.
def test_a_success_after_claude_codes_cut_notice_is_a_connection_fault_never_the_answer():
    out = _replay(_tool_then([
        _assistant("msg_2", [{"type": "tool_use", "id": "toolu_2", "name": "StructuredOutput",
                              "input": {"what": "BROKEN"}}]),
        _tool_result("toolu_2", "Structured output provided successfully"),
        CUT_NOTICE, _success({"what": "BROKEN"}, '{"what":"BROKEN"}')]))
    assert out.status == "failed" and "BROKEN" not in out.text
    assert out.error["code"] == "claude_incomplete_response" and out.collection["incomplete"]
    f = cr.failure_of(out)
    assert f.kind == classify.AMBIGUOUS and f.transient, "a connection fault, asked again"
    assert cr.failure_of(out, "glm-coding").kind == classify.AMBIGUOUS
    # The tool call before it is kept as done, so the next turn does not repeat it.
    assert [i["status"] for i in out.items if i["type"] == "mcpToolCall"] == ["completed"]


# Checks that the 2.1.285 shape (an error result still holding the cut answer) is the
# same connection fault.
def test_the_earlier_runtimes_error_with_the_cut_answer_in_it_is_not_taken_either():
    res = {**_success({"what": "BROKEN"}, "API Error: Connection lost mid-response."),
           "is_error": True, "stop_reason": "stop_sequence", "api_error_status": None}
    out = _replay(_tool_then([
        _assistant("msg_2", [{"type": "tool_use", "id": "toolu_2", "name": "StructuredOutput",
                              "input": {"what": "BROKEN"}}]),
        _tool_result("toolu_2", "Structured output provided successfully"), CUT_NOTICE, res]))
    assert out.status == "failed" and "BROKEN" not in out.text
    assert cr.failure_of(out).kind == classify.AMBIGUOUS


# Checks that a cut with no answer, or a cut with an HTTP 429 status, is not classified
# as a cut answer.
def test_a_cut_before_any_answer_and_an_http_error_keep_their_classification():
    no_answer = {**_success(None, "API Error: Connection to the API was lost."), "is_error": True,
                 "terminal_reason": "api_error", "api_error_status": None}
    out = _replay(_tool_then([CUT_NOTICE, no_answer]))
    assert out.status == "failed" and out.error["code"] != "claude_incomplete_response"
    limited = {**_success(None, "API Error: 429"), "is_error": True, "terminal_reason": "api_error",
               "api_error_status": 429}
    out = _replay([_assistant("msg_1", [{"type": "text", "text": "partial"}]),
                   {**CUT_NOTICE, "error": "rate_limit"}, limited])
    assert out.status == "failed" and out.error["code"] != "claude_incomplete_response"
    assert cr.failure_of(out).kind != classify.AMBIGUOUS


# Checks that a cut plain-text answer is not taken and leaves no partial answer item.
def test_a_cut_text_answer_is_not_taken_either():
    out = _replay([_assistant("msg_1", [{"type": "text", "text": "The answer is 4"}]),
                   CUT_NOTICE, _success(text="The answer is 4")])
    assert out.status == "failed" and out.text == ""
    assert not [i for i in out.items if i["type"] == "agentMessage"], "no partial answer item"
    assert cr.failure_of(out).kind == classify.AMBIGUOUS


# Checks that a whole answer after the notice is taken: the rule applies to the turn's
# last response, not to any notice.
def test_a_sound_response_after_the_notice_is_the_answer():
    out = _replay(_tool_then([
        CUT_NOTICE,
        _assistant("msg_3", [{"type": "tool_use", "id": "toolu_3", "name": "StructuredOutput",
                              "input": {"what": "GOOD"}}]),
        _tool_result("toolu_3", "Structured output provided successfully"),
        _success({"what": "GOOD"}, '{"what":"GOOD"}')]))
    assert out.status == "completed" and out.text == '{"what": "GOOD"}'


# Checks that a notice followed by Claude Code's own failure keeps that failure (OUTAGE
# on 529).
def test_a_failed_turn_keeps_its_own_failure():
    res = {"type": "result", "subtype": "error_during_execution", "is_error": True,
           "terminal_reason": "api_error", "api_error_status": 529, "session_id": SESSION}
    notice = {**CUT_NOTICE, "error": "overloaded"}
    out = _replay([notice, res])
    assert out.status == "failed" and out.error["code"] == "error_during_execution"
    assert cr.failure_of(out).kind == classify.OUTAGE


# ------------------------------------------------------------------ the real binary

# Sets the stand-in to answer one tool call, then cut the first answer with cut, then
# answer GOOD.
# Side effects: Replaces world.reply.
def _cut_once(world, *, cut: dict, tool: str = "mcp__haskap__terminal") -> None:  # noqa: F811
    left = {"n": 1}

    # Stand-in reply for _cut_once.
    def reply(body, n):
        if not acted(body):
            return {"tool": tool, "input": {"command": "true"}}
        if left["n"]:
            left["n"] -= 1
            return {"structured": {"what": "BROKEN"}, **cut}
        return {"structured": {"what": "GOOD"}}

    world.reply = reply


# Asserts the turn did not yield the cut answer: either completed with the later GOOD
# answer or failed as claude_incomplete_response.
def _never_the_cut_answer(out: TurnResult, route: str) -> None:
    assert "BROKEN" not in out.text
    if out.status == "completed":                 # Claude Code asked again itself (2.1.285)
        assert out.text == '{"what": "GOOD"}'
    else:                                         # it went on from the cut (2.1.288 and later)
        assert out.error["code"] == "claude_incomplete_response", out.error
        assert cr.failure_of(out, route).kind == classify.AMBIGUOUS


# Checks with the pinned binary that a cut answer on the Claude subscription is never
# the result.
@REAL
def test_the_pinned_claude_code_never_gives_a_cut_answer_on_the_claude_subscription(world):  # noqa: F811
    _cut_once(world, cut={"fault": "cut_last"})
    _, _, out = _turn(schema=SCHEMA)
    _never_the_cut_answer(out, "claude-code")


# Checks with the pinned binary that an answer cut without a stop or mid-stream on the
# GLM Coding Plan is never the result.
@REAL
@pytest.mark.parametrize("cut", ["nostop", "mid"])
def test_the_pinned_claude_code_never_gives_a_cut_answer_on_the_glm_coding_plan(glm, cut):
    _cut_once(glm.world, cut={"cut": cut})
    _, _, out = glm.turn(schema=SCHEMA)
    _never_the_cut_answer(out, "glm-coding")
