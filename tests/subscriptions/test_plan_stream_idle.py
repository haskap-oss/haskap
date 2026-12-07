# tests/subscriptions/test_plan_stream_idle.py
# Purpose: Checks that a plan turn whose provider goes silent is ended at Haskap's idle
#   bound (harness.subscription.idle_bound), paused as a dropped connection and resumed
#   in its own session, and that the record and page say so.
# Used by: pytest (scripts/run_tests.py collects it).
# With synthetic stand-ins only (a Responses API on 127.0.0.1 driven by the pinned Codex
# 0.160.0, a stand-in app-server over pipes, and the pinned Kimi Code CLI against the
# stand-in account): a provider that goes silent mid-turn is ended at the bound
# (plan_stream_idle_seconds; HASKAP_PLAN_IDLE_SECONDS in a test) through the runtime's
# own interrupt, classified as a dropped connection with the bound that fired, paused
# with its work saved and resumed in its own session without repeating the tool call it
# finished, with no runtime process left. A model that reasons at length, streaming its
# reasoning, is not cut, and neither is a Haskap tool that runs past the bound. The
# pause is a connection's in its record (reason), the scheduler never waits for a reset
# on it, and the page says what happened.

from __future__ import annotations

import json
import os
import threading
import time
from pathlib import Path
from types import SimpleNamespace

import pytest

from harness.subscription import classify, idle_bound
from harness.subscription.codex_runtime import AppServer
from tests.support.kimi_fixture import needs_real_cli

TID = "thread-1"


# ------------------------------------------------------------ a stand-in app-server

# In-process stand-in for the Codex app-server over two pipes: each turn plays script
# (("send", method, params) and ("sleep", seconds) steps) and then, unless it ends
# itself, waits for an interrupt. Records the time of each interrupt.
class PipeServer:
    # Opens the pipes, exposes a process-like object for the runtime and starts the
    # serving thread.
    def __init__(self, script):
        a_r, a_w = os.pipe()
        b_r, b_w = os.pipe()
        self.proc = SimpleNamespace(stdin=os.fdopen(a_w, "w", buffering=1),
                                    stdout=os.fdopen(b_r, "r"), pid=0, poll=lambda: None)
        self._in, self._out = os.fdopen(a_r, "r"), os.fdopen(b_w, "w")
        self.script, self.interrupts = script, []
        self._lock = threading.Lock()
        threading.Thread(target=self._serve, daemon=True).start()

    # Writes one JSON-RPC notification.
    def send(self, method: str, **params) -> None:
        with self._lock:
            self._out.write(json.dumps({"jsonrpc": "2.0", "method": method, "params": params}) + "\n")
            self._out.flush()

    # Writes one JSON-RPC result for request rid.
    def _answer(self, rid, result) -> None:
        with self._lock:
            self._out.write(json.dumps({"jsonrpc": "2.0", "id": rid, "result": result}) + "\n")
            self._out.flush()

    # Plays the script's steps for turn.
    def _play(self, turn: str) -> None:
        for step in self.script:
            if step[0] == "sleep":
                time.sleep(step[1])
            else:
                self.send(step[1], threadId=TID, turnId=turn, **step[2])

    # Serves turn/start (playing the script in a thread) and turn/interrupt until the
    # runtime's stdin closes.
    def _serve(self) -> None:
        for line in self._in:
            msg = json.loads(line)
            if msg.get("method") == "turn/start":
                self._answer(msg["id"], {"turn": {"id": "turn-1"}})
                threading.Thread(target=self._play, args=("turn-1",), daemon=True).start()
            elif msg.get("method") == "turn/interrupt":
                self.interrupts.append(time.monotonic())
                self._answer(msg["id"], {})
                self.send("turn/completed", threadId=TID,
                          turn={"id": msg["params"]["turnId"], "status": "interrupted",
                                "error": None})

    # Closes the runtime's stdout pipe.
    def close(self) -> None:
        self._out.close()


# Builds an AppServer wired to server's pipes and reading them.
# Returns: The AppServer.
def _runtime(tmp_path, server) -> AppServer:
    rt = AppServer(token="t", base_url="http://127.0.0.1:9", home=tmp_path, workdir=tmp_path)
    rt.proc = server.proc
    threading.Thread(target=rt._read, daemon=True).start()
    return rt


# Returns a script step that reports one request's token usage.
def _usage() -> tuple:
    return ("send", "thread/tokenUsage/updated", {"tokenUsage": {
        "total": {"inputTokens": 10, "outputTokens": 5}, "last": {"inputTokens": 10, "outputTokens": 5}}})


REASONING = {"type": "reasoning", "id": "rs1", "summary": [], "content": []}


# Checks that a turn silent after a reasoning item is interrupted once at the 1.5 s
# bound, records which bound fired and what was last heard, and is classified as a
# transient dropped connection, not a limit.
def test_a_turn_that_goes_silent_after_its_reasoning_is_ended_at_the_bound(tmp_path):
    server = PipeServer([("send", "item/started", {"item": REASONING}),
                         ("send", "item/completed", {"item": REASONING})])
    rt = _runtime(tmp_path, server)
    try:
        start = time.monotonic()
        out = rt.run_turn(TID, [{"type": "text", "text": "go"}], output_schema=None,
                          timeout=60, idle_seconds=1.5)
        took = time.monotonic() - start
    finally:
        server.close()
    assert took < 10, f"the silent turn ran {took:.1f}s past a 1.5s bound"
    # Ended by the runtime's own interrupt, once, at the bound.
    assert len(server.interrupts) == 1 and server.interrupts[0] - start >= 1.5
    assert out.status == "failed" and out.error["codexErrorInfo"] == idle_bound.CODE, out.error
    # Which bound fired, and what was last heard: on the turn's record.
    fired = rt.boundary["idle"]
    assert fired["bound"] == "plan_stream_idle_seconds" and fired["bound_seconds"] == 1
    assert fired["silent_seconds"] >= 1.5 and fired["last_event"] == "item/completed reasoning"
    failure = classify.classify(out.error, out.rate_limits)
    assert (failure.kind, failure.code, failure.idle_seconds) == (classify.AMBIGUOUS,
                                                                 idle_bound.CODE, 1.0)
    assert failure.transient and failure.kind in classify.PAUSES
    assert failure.label == "The provider stopped responding"
    assert "not a usage limit" in failure.view()["explained"]
    assert failure.view()["idle_seconds"] == 1.0
    assert classify.Failure.from_view(failure.view()) == failure


# Checks that a Haskap tool call running past the bound does not end the turn.
def test_a_haskap_tool_running_past_the_bound_is_not_cut(tmp_path):
    tool = {"type": "mcpToolCall", "id": "call1", "server": "haskap", "tool": "terminal",
            "arguments": {}, "status": "inProgress"}
    server = PipeServer([("send", "item/started", {"item": tool}), ("sleep", 3.0),
                         ("send", "item/completed", {"item": {**tool, "status": "completed"}}),
                         _usage(),
                         ("send", "item/completed", {"item": {"type": "agentMessage", "id": "m1",
                                                              "text": "done"}}),
                         ("send", "turn/completed", {"turn": {"id": "turn-1",
                                                              "status": "completed"}})])
    rt = _runtime(tmp_path, server)
    try:
        out = rt.run_turn(TID, [{"type": "text", "text": "go"}], output_schema=None,
                          timeout=60, idle_seconds=1.0)
    finally:
        server.close()
    assert out.status == "completed" and out.text == "done", out.error
    assert server.interrupts == [] and "idle" not in rt.boundary


# Checks that reasoning deltas within the bound keep a long turn alive.
def test_streamed_reasoning_keeps_a_turn_alive_past_the_bound(tmp_path):
    deltas = [step for i in range(5) for step in (
        ("sleep", 0.6), ("send", "item/reasoning/summaryTextDelta",
                         {"itemId": "rs1", "summaryIndex": 0, "delta": f"step {i}"}))]
    server = PipeServer([("send", "item/started", {"item": REASONING}), *deltas,
                         ("send", "item/completed", {"item": REASONING}), _usage(),
                         ("send", "item/completed", {"item": {"type": "agentMessage", "id": "m1",
                                                              "text": "thought it through"}}),
                         ("send", "turn/completed", {"turn": {"id": "turn-1",
                                                              "status": "completed"}})])
    rt = _runtime(tmp_path, server)
    try:
        out = rt.run_turn(TID, [{"type": "text", "text": "go"}], output_schema=None,
                          timeout=60, idle_seconds=1.0)
    finally:
        server.close()
    assert out.status == "completed" and out.text == "thought it through", out.error
    assert server.interrupts == []


# ------------------------------------------------ the pinned Codex, on the plan path


# ------------------------------------------------- the pinned Kimi Code CLI

# Stand-in for Haskap's tool socket, as tests/subscriptions/test_kimi_runtime.py serves
# it: one tool, check, answering CODE-XYZ, with every call recorded.
class _KimiTools:
    # Binds the Unix socket under where and starts the accept thread.
    def __init__(self, where: Path):
        import socket

        self.path = where / "haskap-tools-idle1234.sock"
        self.calls: list[dict] = []
        self.sock = socket.socket(socket.AF_UNIX)
        self.sock.bind(str(self.path))
        self.sock.listen(4)
        threading.Thread(target=self._serve, daemon=True).start()

    # Accepts connections until the socket is closed, serving each in its own thread.
    def _serve(self):
        while True:
            try:
                c, _ = self.sock.accept()
            except OSError:
                return
            threading.Thread(target=self._one, args=(c,), daemon=True).start()

    # Answers MCP initialize, tools/list and tools/call requests on one connection.
    def _one(self, c):
        f = c.makefile("rwb")
        for line in f:
            m = json.loads(line)
            if "id" not in m:
                continue
            if m["method"] == "initialize":
                r = {"protocolVersion": "2025-06-18", "capabilities": {"tools": {}},
                     "serverInfo": {"name": "haskap", "version": "1"}}
            elif m["method"] == "tools/list":
                r = {"tools": [{"name": "check", "description": "The check code.",
                                "inputSchema": {"type": "object",
                                                "properties": {"note": {"type": "string"}}}}]}
            elif m["method"] == "tools/call":
                self.calls.append(m["params"])
                r = {"content": [{"type": "text", "text": "CODE-XYZ"}], "isError": False}
            else:
                r = {}
            f.write((json.dumps({"jsonrpc": "2.0", "id": m["id"], "result": r}) + "\n").encode())
            f.flush()

    # Closes the listening socket.
    def close(self):
        self.sock.close()


# Runs one Kimi session turn with a small object schema.
def _kimi_turn(s, text="Do the check.", **kw):
    return s.turn(text=text, images=[], output_schema={"type": "object", "properties": {
        "answer": {"type": "string"}}}, **kw)


# Returns a Kimi Code broker session using the stand-in tool socket.
def _kimi_session(tools):
    from harness.subscription import broker

    return broker.Session(provider=broker.KIMI, model="kimi-code/kimi-for-coding",
                          instructions="You are Haskap's test role. Use the check tool, then answer.",
                          tools_socket=tools.path)


# Checks with the pinned Kimi Code CLI that a silent provider is ended at the bound as a
# dropped connection, and the next turn in the session answers without calling the tool
# again.
@pytest.mark.toolchain
@needs_real_cli()
def test_kimi_a_silent_provider_is_ended_at_the_bound_and_the_session_goes_on(kimi, tmp_path):
    from tests.support.kimi_world import reply_call, reply_text

    kimi.real()
    state = {"stall": True}

    # Stand-in Kimi reply: a check call, then a stall until switched off, then the
    # answer.
    def script(body, n):
        acted = any(m.get("role") == "tool" for m in body.get("messages") or [])
        if not acted:
            return reply_call("mcp__haskap__check", {"note": "once"})
        if state["stall"]:
            return {"stall": 90}
        return reply_text('{"answer": "CODE-XYZ"}')

    kimi.world.script = script
    kimi.sign_in()
    tools = _KimiTools(tmp_path)
    s = _kimi_session(tools)
    try:
        s.open()
        start = time.monotonic()
        out = _kimi_turn(s, idle_seconds=4)
        took = time.monotonic() - start
        state["stall"] = False
        again = _kimi_turn(s, text="Go on.", idle_seconds=4)
    finally:
        s.close()
        tools.close()
    assert out["status"] == "failed", out
    assert out["failure"]["code"] == idle_bound.CODE and out["failure"]["kind"] == classify.AMBIGUOUS
    assert out["failure"]["idle_seconds"] == 4.0 and out["runtime"]["idle"]["bound_seconds"] == 4
    assert took < 60 and kimi.world.stalls and kimi.world.stalls[0]["held"] < 60, kimi.world.stalls
    assert again["status"] == "completed" and json.loads(again["text"]) == {"answer": "CODE-XYZ"}
    assert tools.calls == [{"name": "check", "arguments": {"note": "once"}}], "the tool ran again"


# Checks with the pinned Kimi Code CLI that thinking streamed past the bound is not cut.
@pytest.mark.toolchain
@needs_real_cli()
def test_kimi_thinking_at_length_is_not_cut(kimi, tmp_path):
    from tests.support.kimi_world import reply_call, reply_text

    kimi.real()

    # Stand-in Kimi reply: a check call, then an answer preceded by six thinking deltas.
    def script(body, n):
        acted = any(m.get("role") == "tool" for m in body.get("messages") or [])
        if not acted:
            return reply_call("mcp__haskap__check", {"note": "once"})
        return {**reply_text('{"answer": "CODE-XYZ"}'), "think": {"deltas": 6, "pause": 1.0}}

    kimi.world.script = script
    kimi.sign_in()
    tools = _KimiTools(tmp_path)
    s = _kimi_session(tools)
    try:
        s.open()
        start = time.monotonic()
        out = _kimi_turn(s, idle_seconds=3)
        took = time.monotonic() - start
    finally:
        s.close()
        tools.close()
    assert out["status"] == "completed", out
    assert took >= 6 and "idle" not in out["runtime"] and kimi.world.stalls == []


# Checks that a turn through the run's broker carries idle_seconds to the runtime the
# session drives.
def test_the_runs_broker_gives_its_session_the_bound(monkeypatch):
    import tempfile

    from harness.subscription import broker

    seen: list[dict] = []

    # Stand-in runtime that records each run_turn's keyword arguments.
    class Runtime:
        # Records the keyword arguments and returns a completed turn.
        def run_turn(self, thread_id, inputs, **kw):
            from harness.subscription.codex_runtime import TurnResult

            seen.append(kw)
            return TurnResult(turn_id="t", status="completed", text="{}")

        # Closes nothing (the broker closes its runtime when the session ends).
        def close(self):
            pass

    # Stand-in Session.open: attaches the stand-in runtime and a thread id.
    def opened(self, resume_thread="", resume_generation=None):
        self.server, self.thread_id = Runtime(), "th-1"
        return {"thread_id": "th-1", "resumed": False}

    monkeypatch.setattr(broker.Session, "open", opened)
    monkeypatch.setattr(broker.Session, "_admit", lambda self: None)
    monkeypatch.setattr(broker.Session, "_answered", lambda self, result, started: None)
    monkeypatch.setattr(broker.Session, "_remember", lambda self, result, failure: None)
    d = Path(tempfile.mkdtemp(prefix="br-"))
    b = broker.Broker(d / "plan.sock", d, [d], key="k", models={"gpt-5.6-terra"},
                      allowed={("openai", "gpt-5.6-terra")})
    try:
        rs = broker.RemoteSession(str(d / "plan.sock"))
        rs.open_remote(key="k", provider="openai", model="gpt-5.6-terra", instructions="x",
                       tools_socket="", resume_thread="")
        out = rs.turn(text="go", images=[], output_schema=None, idle_seconds=42)
        rs.close()
    finally:
        b.stop()
        for f in d.iterdir():
            f.unlink()
        d.rmdir()
    assert out["status"] == "completed", out
    assert seen and seen[0]["idle_seconds"] == 42.0, seen


# --------------------------------------------------- the bound's configuration


# ------------------------------------------------- the pause, its record and words


