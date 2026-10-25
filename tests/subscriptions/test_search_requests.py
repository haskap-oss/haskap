# tests/subscriptions/test_search_requests.py
# Purpose: Checks that Claude Code's own WebSearch is counted as a model request of the
#   turn, recorded apart as the search's, and held within the turn's request bound.
# Used by: pytest (scripts/run_tests.py collects it).
# On the Claude subscription WebSearch runs inside a Messages request Claude Code sends
# beside its loop, so the run's request limit and the call's bound must see it. On the
# GLM Coding Plan the search goes to a search server instead and is not a model request.
# The tests drive ClaudeRuntime's event handling directly; no binary runs.

from __future__ import annotations

from types import SimpleNamespace

from harness.subscription import claude_code as cc
from harness.subscription import claude_runtime as cr
from harness.subscription.codex_runtime import TurnResult


# Builds a ClaudeRuntime with search on whose outgoing control messages are collected in
# a list instead of sent.
# Returns: The runtime and that list.
def _runtime(**kw):
    rt = cr.ClaudeRuntime(instructions="i", search=True, **kw)
    rt.sent = []
    rt._send = rt.sent.append
    return rt, rt.sent


# Feeds the runtime the init event (Haskap's tool, the search tool and the MCP servers)
# and returns a fresh turn state and result.
def _init(rt):
    st, out = cr._Turn(), TurnResult(turn_id="t", status="inProgress")
    tools = ["mcp__haskap__x", rt.search_tool]
    servers = ["haskap", *([cr.GLM_SEARCH_SERVER] if rt.glm else [])]
    rt._event({"type": "system", "subtype": "init", "tools": tools, "apiKeySource": "none",
               "mcp_servers": [{"name": n, "status": "connected"} for n in servers]}, st, out)
    return st, out


# Feeds an assistant event that calls tool with id tid, and returns the event.
def _ask(rt, st, out, mid: str, tool: str, tid: str):
    ev = {"type": "assistant", "message": {"id": mid, "model": "x", "content": [
        {"type": "tool_use", "id": tid, "name": tool, "input": {"query": "haskap"}}]}}
    rt._event(ev, st, out)
    return ev


# Feeds one complete search: the call, Claude Code's can_use_tool control request and
# the tool result.
# Returns: The runtime's answer to the control request (its behavior is allow or deny).
def _search(rt, st, out, mid: str, tid: str) -> dict:
    _ask(rt, st, out, mid, rt.search_tool, tid)
    rt._event({"type": "control_request", "request_id": f"r-{tid}", "request": {
        "subtype": "can_use_tool", "tool_name": rt.search_tool, "input": {"query": "haskap"},
        "tool_use_id": tid}}, st, out)
    rt._event({"type": "user", "message": {"content": [
        {"type": "tool_result", "tool_use_id": tid, "content": "1. Haskap https://e.org"}]}},
        st, out)
    return rt.sent[-1]["response"]["response"]


# Feeds a final text answer and sets a successful result on the turn state.
def _answer(rt, st, out, mid: str):
    rt._event({"type": "assistant", "message": {"id": mid, "model": "x", "content": [
        {"type": "text", "text": "done"}]}}, st, out)
    st.result = {"type": "result", "subtype": "success", "result": "done", "is_error": False}


# Finishes the turn as if Claude Code exited with code 0; returns the runtime's result.
def _finish(rt, st, out):
    return rt._finish(out, st, SimpleNamespace(returncode=0))


# Checks that an allowed search adds one request to the turn and is recorded as
# search_requests, a field the record keeps.
def test_a_websearch_is_counted_with_the_turns_requests_and_labelled_as_the_searchs():
    rt, _ = _runtime()
    st, out = _init(rt)
    assert _search(rt, st, out, "m1", "ws1")["behavior"] == "allow"
    _answer(rt, st, out, "m2")
    done = _finish(rt, st, out)
    # Two loop requests and the search's own.
    assert done.requests == 3
    assert rt.boundary["search_requests"] == 1
    # The record keeps it (sdk_stages.CLAUDE_EVIDENCE).
    from harness.agents import sdk_stages

    assert "search_requests" in sdk_stages.CLAUDE_EVIDENCE


# Checks that on the GLM Coding Plan a search is not counted as a model request.
def test_on_the_glm_plan_the_search_servers_call_is_not_a_model_request():
    rt, _ = _runtime(profile=cc.GLM_CODING)
    st, out = _init(rt)
    assert _search(rt, st, out, "m1", "ws1")["behavior"] == "allow"
    _answer(rt, st, out, "m2")
    assert _finish(rt, st, out).requests == 2
    assert "search_requests" not in rt.boundary


# Checks that a search and the loop's requests share the bound: a tool call that would
# pass it stops the turn with haskapRequestBound, and an answer at the bound does not.
def test_searches_share_the_turns_bound_with_its_loop():
    # A bound of 3: one search fits (it and the request that reads it).
    rt, _ = _runtime()
    st, out = _init(rt)
    st.bound = 3
    assert _search(rt, st, out, "m1", "ws1")["behavior"] == "allow"
    # Its loop asking for another tool at 2 + 1 requests would pass the
    # bound with its next request: stopped there.
    ev = _ask(rt, st, out, "m2", "mcp__haskap__x", "t2")
    assert cr._at_bound(st, ev)
    st.stop = "bound"
    st.result = None
    done = _finish(rt, st, out)
    assert done.status == "failed" and done.error["code"] == "haskapRequestBound"
    assert done.requests == 3
    # An answer at the bound is not stopped: no request follows it.
    st2, _ = _init(rt)
    st2.bound, st2.search_requests, st2.ids = 3, 1, ["a", "b"]
    assert not cr._at_bound(st2, {"type": "assistant", "message": {"id": "m", "content": [
        {"type": "text", "text": "x"}]}})


# Checks that a search is denied when the bound leaves no room for it and its follow-up
# request, and allowed when the turn is unbounded.
def test_a_search_with_no_room_left_in_the_bound_is_refused_before_it_is_sent():
    rt, _ = _runtime()
    st, out = _init(rt)
    st.bound = 2
    assert _search(rt, st, out, "m1", "ws1")["behavior"] == "deny"
    assert st.search_requests == 0
    # Unbounded: allowed.
    st2, out2 = _init(rt)
    assert _search(rt, st2, out2, "m1", "ws2")["behavior"] == "allow"
