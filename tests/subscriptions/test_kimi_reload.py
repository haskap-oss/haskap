# tests/subscriptions/test_kimi_reload.py
# Purpose: Checks that a Kimi Code session loaded into a new CLI process keeps Haskap's
#   tools, and only those.
# Used by: pytest (scripts/run_tests.py collects it).
# The pinned Kimi Code CLI 2.1.1 loads a session (session/load) in the working directory
# it recorded when the session was made, whatever cwd the request names, and starts the
# session's MCP servers there. Haskap gives each CLI process a working directory of its
# own and removes it with the process, so without kimi_runtime._recorded_workdir, which
# makes that directory again before the load, the loaded session would be offered no
# tools. This matters for every resume in a new process, for the strict-search
# withdrawal (the CLI started again without search and the session loaded) and for
# restarting a later turn with its exact step limit. These run the pinned CLI against
# the stand-in account (the stand-in keeps no working directory); nothing leaves
# 127.0.0.1.

from __future__ import annotations

import json

import pytest

from harness.subscription import broker, request_limit, search_cap
from harness.subscription import kimi_server as ks
from tests.subscriptions.test_kimi_runtime import MODEL, ROLE, Tools
from tests.support.kimi_fixture import needs_real_cli, reset_state
from tests.support.kimi_world import reply_call, reply_text

pytestmark = [pytest.mark.toolchain, needs_real_cli()]


# Function-scoped fixture: a Haskap tool server stand-in (test_kimi_runtime.Tools) on a
# scratch socket; closed afterwards.
@pytest.fixture
def tools(tmp_path):
    t = Tools(tmp_path)
    yield t
    t.close()


# Returns the sorted tool names a chat request offers.
def _names(body) -> list[str]:
    return sorted(t["function"]["name"] for t in body.get("tools") or [])


# Stand-in Kimi reply: calls Haskap's check tool once after each user prompt, then
# answers.
def _check_each_turn(body, n):
    msgs = body.get("messages") or []
    last_user = max(i for i, m in enumerate(msgs) if m.get("role") == "user")
    if not any(m.get("role") == "tool" for m in msgs[last_user:]):
        return reply_call("mcp__haskap__check", {"note": str(n)})
    return reply_text(json.dumps({"answer": "CODE-XYZ"}))


# Returns a broker Session on Kimi Code wired to the tools socket.
def _session(tools, **kw):
    return broker.Session(provider=broker.KIMI, model=MODEL, instructions=ROLE,
                          tools_socket=tools.path, **kw)


# Runs one session turn with a small object schema.
def _turn(s, text, **kw):
    return s.turn(text=text, images=[], output_schema={"type": "object", "properties": {
        "answer": {"type": "string"}}}, **kw)


# Checks that a session resumed in a new process, with the first process's directory
# gone, is offered exactly the same tools, runs Haskap's tool and keeps its history.
def test_a_session_resumed_in_a_new_process_has_the_same_haskap_tools_and_only_those(
        kimi, tools):
    kimi.real()
    kimi.world.script = _check_each_turn
    kimi.sign_in()
    s = _session(tools)
    try:
        tid = s.open()["thread_id"]
        first = _turn(s, "first")
        made_in = s.server.workdir
    finally:
        s.close()
    assert first["status"] == "completed" and len(tools.calls) == 1
    new = [_names(r["body"]) for r in kimi.world.chat_requests()]
    assert new == [["mcp__haskap__check"]] * 2
    assert not made_in.exists(), "the first process's directory went with it"
    # As a fresh app process has it: nothing of the first session in memory.
    reset_state()
    s2 = _session(tools)
    try:
        opened = s2.open(resume_thread=tid)
        assert (opened["thread_id"], opened["resumed"]) == (tid, True)
        assert s2.server.workdir != made_in
        out = _turn(s2, "second")
    finally:
        s2.close()
    assert out["status"] == "completed", out.get("failure")
    loaded = [_names(r["body"]) for r in kimi.world.chat_requests()[2:]]
    # (The CLI records its tool list again only when it changed: the
    # requests themselves are the evidence.)
    assert loaded == new, "the loaded session is offered exactly the new one's tools"
    # The tool ran in the new process, through Haskap's permission answer,
    # and the conversation went on (the first turn is in its history).
    assert len(tools.calls) == 2 and tools.calls[-1]["name"] == "check"
    assert "first" in json.dumps(kimi.world.chat_requests()[-1]["body"]["messages"])
    assert not made_in.exists(), "the directory made again is removed with the process"


# Checks that a record naming a directory outside Haskap's Kimi home is not loaded and
# nothing is made there: a new session with its tools is opened instead.
def test_a_session_recorded_outside_haskaps_kimi_sessions_is_not_loaded_without_its_tools(
        kimi, tools):
    kimi.real()
    kimi.world.script = _check_each_turn
    kimi.sign_in()
    s = _session(tools)
    try:
        tid = s.open()["thread_id"]
        _turn(s, "first")
        state = s.server.journal(tid).parents[2] / "state.json"
    finally:
        s.close()
    record = json.loads(state.read_text())
    record["cwd"] = str(ks.kimi_code_home() / "elsewhere" / "work")
    state.write_text(json.dumps(record))
    s2 = _session(tools)
    try:
        opened = s2.open(resume_thread=tid)
        out = _turn(s2, "second")
        offered = s2.server.boundary.get("tools_offered")
    finally:
        s2.close()
    assert not opened["resumed"] and opened["thread_id"] != tid
    assert not (ks.kimi_code_home() / "elsewhere").exists()
    assert out["status"] == "completed" and offered == ["mcp__haskap__check"]


# Checks that each later turn restarts the CLI with its grant as the step limit, loads
# the same session with its tools, and sends exactly the granted requests.
def test_every_later_turn_runs_with_its_grant_as_the_clis_step_limit_and_keeps_the_tools(
        kimi, tools):
    kimi.real()
    kimi.sign_in()
    request_limit.reset()
    s = _session(tools, max_steps=10)
    s.open()
    try:
        kimi.world.script = lambda body, n: reply_text("ok")
        assert _turn(s, "TASK", max_requests=10)["status"] == "completed"
        tid, pid = s.thread_id, s.server.proc.pid
        for grant, tool in ((3, "terminal"), (1, "mcp__haskap__check"), (2, "terminal"),
                            (2, "mcp__haskap__check")):
            kimi.world.script = lambda body, n, tool=tool: reply_call(tool, {"command": str(n)})
            before, calls = len(kimi.world.chat_requests()), len(tools.calls)
            out = _turn(s, "MORE", max_requests=grant)
            sent = kimi.world.chat_requests()[before:]
            assert out["failure"]["code"] == "haskapRequestBound", out["failure"]
            assert len(sent) == out["requests"] == grant, (grant, tool, len(sent))
            assert s.server.steps == grant
            assert all(_names(r["body"]) == ["mcp__haskap__check"] for r in sent)
            if tool.startswith("mcp__"):
                assert len(tools.calls) - calls == grant - 1, "Haskap's tool ran after the reload"
        assert s.thread_id == tid, "the same session, loaded: nothing replaced it"
        assert s.server.proc.pid != pid
    finally:
        s.close()


# Checks that after a strict search stop the reloaded session is offered Haskap's tool
# but not WebSearch, and uses it.
@pytest.mark.usefixtures("web_search_on")
def test_strict_search_withdrawal_loads_the_session_with_haskaps_tools_and_without_search(
        kimi, tools, monkeypatch):
    from harness.subscription import kimi_runtime as kr
    from tests.subscriptions.test_search_runtime_results import _serve_kimi_search

    kimi.real()
    searched = _serve_kimi_search(kimi.world)
    kimi.sign_in()
    monkeypatch.setattr(ks, "GATE_HOOK_TIMEOUT", 1)
    monkeypatch.setattr(kr.AcpRuntime, "_gate", lambda self, here, stop: None)

    # Stand-in Kimi reply: searches when WebSearch is offered, otherwise calls Haskap's
    # check tool, and answers once a tool result follows the last prompt.
    def script(body, n):
        names = _names(body)
        msgs = body.get("messages") or []
        last_user = max(i for i, m in enumerate(msgs) if m.get("role") == "user")
        if any(m.get("role") == "tool" for m in msgs[last_user:]):
            return reply_text('{"answer": "done"}')
        if "WebSearch" in names:
            return reply_call("WebSearch", {"query": "haskap"})
        return reply_call("mcp__haskap__check", {"note": "after"})

    kimi.world.script = script
    s = _session(tools, search=True, search_cap=3, search_strict=True)
    try:
        opened = s.open()
        assert not opened.get("search_withdrawn")
        tid = s.thread_id
        out = _turn(s, "find it")
        assert out["failure"]["code"] == search_cap.CODE, out
        before = len(kimi.world.chat_requests())
        out2 = _turn(s, "go on")
        offered = s.server.boundary.get("tools_offered")
    finally:
        s.close()
    assert len(searched) == 1
    after = [_names(r["body"]) for r in kimi.world.chat_requests()[before:]]
    assert after and all(n == ["mcp__haskap__check"] for n in after), after
    assert out2["status"] == "completed", out2.get("failure")
    assert out2["runtime"]["search_withdrawn"].startswith("a search ran without asking")
    assert offered == ["mcp__haskap__check"]
    assert [c["name"] for c in tools.calls] == ["check"], "Haskap's tool ran after the reload"
    assert s.thread_id == tid
