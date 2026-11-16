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

import asyncio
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
from tests.support.plan_standin import needs_codex
from tests.support.shots import shots_dir

ROOT = Path(__file__).resolve().parents[2]
CONFIG = ROOT / "config/pipeline.yaml"
NS = "mcp__haskap"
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

# Starts stand-in OpenAI sign-in and Responses servers with script, signs in, and points
# this process at them in local-only mode.
# Returns: The auth and API stand-ins (the caller closes them).
def _codex_world(tmp_path, monkeypatch, script):
    from harness.subscription import openai_signin
    from tests.support.standin_openai_auth import OpenAIAuth
    from tests.support.standin_responses import Responses

    auth, api = OpenAIAuth(), Responses(script)
    monkeypatch.setenv("HASKAP_SUBSCRIPTIONS", str(tmp_path / "subs"))
    monkeypatch.setenv("XDG_STATE_HOME", str(tmp_path / "state"))
    monkeypatch.setenv("HASKAP_OPENAI_AUTH_BASE", auth.base)
    monkeypatch.setenv("HASKAP_OPENAI_API_BASE", api.base_url)
    monkeypatch.setenv("HASKAP_LOCAL_ONLY", "1")
    import urllib.request

    a = openai_signin.Attempt()
    urllib.request.urlopen(a.authorize_url, timeout=10).read()
    return auth, api


# Runs one role call on the ChatGPT plan in work with the given resume and replay
# folders.
# Returns: The result and the conversation.
def _role(role, schema_cls, config, *, work, resume_dir, replay_from=None):
    from harness.config import ModelSpec
    from harness.subscription import plan_role

    spec = ModelSpec(model="openai/gpt-5.6-terra", api_key_env="OPENAI_API_KEY")
    return asyncio.run(plan_role.run_role_on_plan(
        role=role, spec=spec, message="TASK: record that the step ran, then report.",
        response_schema=schema_cls, config=config, config_path=CONFIG, workspace=work,
        resume_dir=resume_dir, replay_from=replay_from, hook_log=work.parent / "hooks.jsonl"))


# Returns the processes (other than pytest) whose command line names path.
def _processes_under(path: Path) -> list[str]:
    found = []
    for d in Path("/proc").iterdir():
        if not d.name.isdigit():
            continue
        try:
            cmd = (d / "cmdline").read_bytes().replace(b"\0", b" ").decode("utf-8", "replace")
        except OSError:
            continue
        if str(path) in cmd and "pytest" not in cmd:
            found.append(f"{d.name}: {cmd[:200]}")
    return found


# Returns the plan.json records directly under store's conversation folders.
def _plan_records(store: Path) -> list[dict]:
    return [json.loads(p.read_text()) for p in store.glob("*/plan.json")]


# Checks end to end with the pinned Codex that a stream silent after a tool call is
# ended at the bound by Codex's own interrupt, pauses as a connection with the work
# saved and no process left, and resumes in the same thread without rerunning the tool.
@pytest.mark.toolchain
@needs_codex()
def test_a_silent_provider_pauses_as_a_connection_and_resumes_in_its_session(tmp_path, monkeypatch):
    from harness.agents import schemas
    from harness.config import load_config
    from harness.models import Role
    from harness.runtime import confine
    from harness.subscription import plan_role
    from tests.support.plan_standin import fill
    from tests.support.standin_responses import call, text

    if confine.abi() < 1:
        pytest.skip("no Landlock on this kernel")
    state = {"resumed": False}

    # Stand-in Responses reply: a terminal call, then a 90 s stall until resumed, then
    # the answer.
    def script(body, n):
        done = [it for it in body.get("input", []) if it.get("type") == "function_call_output"]
        if not done:
            return call("terminal", {"command": "echo ran >> calls.log && cat calls.log"},
                        namespace=NS)
        if not state["resumed"]:
            return {"stall": 90}
        schema = ((body.get("text") or {}).get("format") or {}).get("schema") or {}
        return text(json.dumps(fill({"implemented": True, "what_changed": "recorded the step",
                                     "test_added": "none"}, schema)))

    auth, api = _codex_world(tmp_path, monkeypatch, script)
    monkeypatch.setenv("HASKAP_PLAN_IDLE_SECONDS", "4")
    monkeypatch.setenv("HASKAP_PLAN_RETRIES", "0")
    config = load_config(CONFIG).model_copy(update={"runs_root": tmp_path / "runs",
                                                    "repo_path": tmp_path})
    work = tmp_path / "work"
    work.mkdir()
    first, second = tmp_path / "calls-1", tmp_path / "calls-2"
    try:
        start = time.monotonic()
        with pytest.raises(plan_role.PlanPaused) as paused:
            _role(Role.BUILDER, schemas.BuilderOut, config, work=work, resume_dir=first)
        took = time.monotonic() - start
        # Ended at the bound: Codex dropped the provider's connection (its own
        # interrupt), long before the stand-in would have closed it.
        assert api.stalls and api.stalls[0]["closed_by_client"], api.stalls
        assert api.stalls[0]["held"] < 30 and took < 60, (api.stalls, took)
        stop = paused.value
        assert (stop.failure.kind, stop.failure.code) == (classify.AMBIGUOUS, idle_bound.CODE)
        assert stop.failure.idle_seconds == 4.0
        assert stop.detail.startswith("The provider stopped responding (")
        extra = stop.checkpoint_extra()
        # The internal kind every resume path reads; the reason says what it was.
        assert extra["kind"] == "plan_limit" and extra["reason"] == "connection"
        assert extra["failure"]["code"] == idle_bound.CODE and extra["reset_at"] is None
        rec = _plan_records(first)
        assert len(rec) == 1 and rec[0]["status"] == "paused" and rec[0]["thread_id"]
        assert rec[0]["failure"]["code"] == idle_bound.CODE
        assert rec[0]["turns"][-1]["idle"]["bound_seconds"] == 4
        assert rec[0]["started_items"] == [], "the finished tool call is not left open"
        # No runtime process stays behind once the call has paused.
        time.sleep(1)
        assert _processes_under(tmp_path / "state") == []
        assert (work / "calls.log").read_text() == "ran\n"

        state["resumed"] = True
        n = len(api.responses())
        result, conv = _role(Role.BUILDER, schemas.BuilderOut, config, work=work,
                             resume_dir=second, replay_from=first)
        assert result is not None and result.implemented
        assert conv.resumed and conv.thread_id == rec[0]["thread_id"]
        later = api.responses()[n:]
        assert len(later) == 1, "the resumed turn answered in one request"
        sent = json.dumps(later[0]["body"]["input"])
        # In its own session: the finished tool call and its result are there,
        # and the agent is told the connection dropped, not that a limit stopped it.
        assert "function_call_output" in sent and "ran" in sent
        assert "connection to the model provider dropped" in sent
        assert "plan limit" not in sent
        assert (work / "calls.log").read_text() == "ran\n", "the finished tool call ran again"
    finally:
        api.close()
        auth.close()


# Checks with the pinned Codex that reasoning streamed for longer than the bound is not
# cut.
@pytest.mark.toolchain
@needs_codex()
def test_a_model_reasoning_at_length_is_not_cut(tmp_path, monkeypatch):
    from harness.agents import schemas
    from harness.config import load_config
    from harness.models import Role
    from tests.support.plan_standin import fill
    from tests.support.standin_responses import text

    # Stand-in Responses reply: an answer preceded by six reasoning deltas one second
    # apart.
    def script(body, n):
        schema = ((body.get("text") or {}).get("format") or {}).get("schema") or {}
        return text(json.dumps(fill({"narrative": "n", "blocking_issue": "b",
                                     "decision_needed": "d"}, schema)),
                    think={"deltas": 6, "pause": 1.0})

    auth, api = _codex_world(tmp_path, monkeypatch, script)
    monkeypatch.setenv("HASKAP_PLAN_IDLE_SECONDS", "3")
    monkeypatch.setenv("HASKAP_PLAN_RETRIES", "0")
    config = load_config(CONFIG).model_copy(update={"runs_root": tmp_path / "runs",
                                                    "repo_path": tmp_path})
    work = tmp_path / "work"
    work.mkdir()
    try:
        start = time.monotonic()
        result, _conv = _role(Role.ESCALATION, schemas.EscalationOut, config, work=work,
                             resume_dir=tmp_path / "calls")
        took = time.monotonic() - start
    finally:
        api.close()
        auth.close()
    assert result is not None and result.decision_needed == "d"
    assert took >= 6, "the stand-in's reasoning did not stream"
    assert len(api.responses()) == 1 and api.stalls == []
    rec = _plan_records(tmp_path / "calls")
    assert rec[0]["status"] == "completed"
    assert all("idle" not in t for t in rec[0].get("turns") or [])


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

# Checks the bound's default of 600 s, that values outside its range are refused, that
# it is part of the config dump, and that the variable is capped at the maximum.
def test_the_bound_is_configured_with_a_hard_maximum(monkeypatch):
    from pydantic import ValidationError

    from harness.config import load_config

    monkeypatch.delenv("HASKAP_PLAN_IDLE_SECONDS", raising=False)
    cfg = load_config(CONFIG)
    assert cfg.plan_stream_idle_seconds == idle_bound.DEFAULT_SECONDS == 600
    assert idle_bound.seconds_of(cfg) == 600.0
    for bad in (idle_bound.MAX_SECONDS + 1, idle_bound.MIN_SECONDS - 1):
        with pytest.raises(ValidationError):
            cfg.model_validate({**cfg.model_dump(), "plan_stream_idle_seconds": bad})
    # The digest a saved definition binds binds the setting.
    changed = cfg.model_copy(update={"plan_stream_idle_seconds": 300})
    assert changed.model_dump(mode="json")["plan_stream_idle_seconds"] == 300
    assert idle_bound.seconds_of(changed) == 300.0
    monkeypatch.setenv("HASKAP_PLAN_IDLE_SECONDS", "99999")
    assert idle_bound.seconds_of(cfg) == idle_bound.MAX_SECONDS


# ------------------------------------------------- the pause, its record and words

# Writes a run folder paused at a plan checkpoint with failure and, when given, reason,
# with the audit events a pause records.
# Returns: The run folder.
def _pause_run(tmp_path: Path, *, reason: str | None, failure: dict, reset_at=None) -> Path:
    from datetime import UTC, datetime

    run = tmp_path / "runs" / "run-idle"
    (run / "checkpoints").mkdir(parents=True)
    content = {"kind": "plan_limit", "failure": failure, "provider": "openai",
               "model": "gpt-6-sol", "role": "browser_acceptance", "thread_id": "th-1",
               "reset_at": reset_at, "on_limit": "resume_automatically",
               "policy": "subscription_only", "fallback_usd": 0.0}
    if reason is not None:
        content["reason"] = reason
    body = json.dumps(content, sort_keys=True)
    (run / "checkpoints" / "1.json").write_text(body)
    import hashlib

    sha = hashlib.sha256(body.encode()).hexdigest()
    ts = datetime.now(UTC).isoformat()
    events = [
        {"ts": ts, "run_id": run.name, "event": "billing_transition", "billed_from": "plan",
         "billed_to": "paused", "reason": failure["kind"], "role": "browser_acceptance",
         "model": "openai/gpt-6-sol", "policy": "subscription_only", "allowance_usd": 0.0,
         "detail": "The provider stopped responding (ChatGPT plan, gpt-6-sol)"},
        {"ts": ts, "run_id": run.name, "event": "budget_checkpoint", "ticket_id": "T-1",
         "round": 1, "stage": "acceptance", "checkpoint_id": "cp1-x", "sha256": sha,
         "path": "checkpoints/1.json", "detail": "The provider stopped responding",
         "recorded_usd": 0.0, "envelope_usd": 40.0, "working_usd": 36.0,
         "workflow_sha256": ""},
        {"ts": ts, "run_id": run.name, "event": "budget_exceeded", "ticket_id": "T-1",
         "stage": "acceptance", "detail": "The provider stopped responding (ChatGPT plan, gpt-6-sol)",
         "round": 0},
        {"ts": ts, "run_id": run.name, "event": "ticket_outcome", "ticket_id": "T-1",
         "status": "paused_limit", "rounds_used": 1},
    ]
    from tests.support import audit_fixture as af

    head = af.run_start().to_record(run.name)
    (run / "audit.jsonl").write_text("".join(json.dumps(e) + "\n" for e in [head, *events]))
    return run


IDLE = classify.Failure(classify.AMBIGUOUS, idle_bound.message(600), None, idle_bound.CODE,
                        None, 600.0).view()


# Checks that a connection pause, recorded with or without its reason, is never due at a
# reset and waits for the person, while a limit pause still is.
@pytest.mark.parametrize("reason", ["connection", None], ids=["recorded", "older-record"])
def test_the_scheduler_never_waits_for_a_reset_on_a_connection_pause(tmp_path, reason):
    from harness.subscription import continuation

    # Set to resume by itself, with a reset time on the record (a stale one, or a
    # route's): a connection pause still waits for the person.
    run = _pause_run(tmp_path, reason=reason, failure=IDLE, reset_at=time.time() - 3600)
    due, why = continuation.due(run, account_state="connected")
    assert due is False and "not a usage limit" in why and "connection" in why, why
    view = continuation.view(run, account_state="connected")
    assert view["reason"] == "connection" and view["next"] == "your_choice"
    assert view["failure"]["code"] == idle_bound.CODE and view["failure"]["idle_seconds"] == 600
    # A limit's pause is still due at its reset.
    limit = classify.Failure(classify.EXHAUSTED, "used up", 429, "usageLimitExceeded",
                             time.time() - 3600).view()
    other = _pause_run(tmp_path / "limit", reason=None, failure=limit, reset_at=time.time() - 3600)
    assert continuation.view(other, account_state="connected")["reason"] == ""
    assert continuation.due(other, account_state="connected")[1] != why


# Checks that the activity, outcome, troubleshooting summary, post-run account and story
# all describe a dropped connection, not a limit.
def test_the_run_record_and_page_say_connection_not_limit(tmp_path):
    from harness.decide import postrun
    from harness.record.jsonl import read_jsonl
    from harness.ui import reader, run_troubleshooting

    run = _pause_run(tmp_path, reason="connection", failure=IDLE)
    audit = list(read_jsonl(run / "audit.jsonl"))
    view = reader.live_view(run)
    said = [a["what"] for a in view.get("activity") or [] if a.get("event") == "budget_exceeded"]
    assert said and all("connection to the provider dropped" in w and "usage limit" not in w.replace(
        "not a usage limit", "") for w in said), said
    assert "dropped" in view["outcome"]["meaning"]
    report = run_troubleshooting.build_run(run)
    summary = report["summary"]
    labels = [p["label"] for p in summary.get("what_failed") or [] if p.get("kind") == "plan_limit"]
    assert labels == ["The provider stopped responding; the run paused with its work saved"], labels
    assert "limit" not in summary["headline"].lower(), summary["headline"]
    assert "10 minutes" in summary["headline"], summary["headline"]
    assert "connection to the provider dropped" in summary["integrity"]["validation"]["reason"]
    del audit
    # Post-run validation's account of the stages a pause left unreached.
    paused_in_build = [{"event": "plan", "tickets": [{"id": "T-1"}]}, {"event": "round_start"},
                       {"event": "build"}, {"event": "budget_checkpoint", "stage": "build"},
                       {"event": "billing_transition", "billed_to": "paused",
                        "reason": classify.AMBIGUOUS},
                       {"event": "ticket_outcome", "status": "paused_limit"}, {"event": "run_end"}]
    na = postrun.not_applicable(paused_in_build)
    assert "the run paused when the connection to the provider dropped in its build stage" \
        in na["review"], na
    from harness.ui import story

    entries = [e for e in story.timeline(reader.read_audit(run), {}, {}, {})
               if e.get("event") == "budget"]
    assert entries and all(e.get("connection") and e.get("plan") for e in entries), entries


# The run page's pause panels (index.html), rendered in Chrome from the page's
# own source with the few page helpers they call stubbed.
_STUBS = """
const el = (tag, cls, text) => { const e = document.createElement(tag); if (cls) e.className = cls;
  if (text != null) e.textContent = text; return e; };
const atTime = t => 'at ' + t, roleName = r => r, modelName = m => m, money = x => '$' + x;
const requestId = () => 'k';
const contRefused = new Map();
"""


# Checks in Chrome that the page's own pausePanel renders "The provider stopped
# responding" and says it is not a usage limit; saves a preview when a shots folder is
# set.
@pytest.mark.browser
def test_the_pause_panel_says_the_provider_stopped_responding(tmp_path):
    import re as _re

    from harness.ui import reader
    from tests.support.browser import CHROME, Page

    if CHROME is None:
        pytest.skip("no headless Chrome here")
    src = (Path(reader.__file__).parent / "index.html").read_text()
    fns = "".join(_re.search(r"\nfunction " + name + r"\(.*?\n\}\n", src, _re.DOTALL).group(0)
                  for name in ("planWho", "dropSentence", "searchSwitch", "contRefusal", "pausePanel"))
    lv = {"run_id": "run-x", "continuation": {
        "next": "your_choice", "reset_at": None, "role": "browser_acceptance", "model": "gpt-6-sol",
        "provider": "openai", "reason": "connection", "failure": IDLE,
        "intent": {"mode": "manual", "set_by": "setup"}, "saved": {"thread": True},
        "policy": "subscription_only"}}
    page = Page(tmp_path / "profile")
    try:
        got = page.js(_STUBS + fns + f"""
          const sec = pausePanel({json.dumps(lv)}); document.body.append(sec);
          return {{text: sec.innerText, head: sec.querySelector('h3').textContent,
                  buttons: [...sec.querySelectorAll('button')].map(b => b.id)}};""")
        shots = shots_dir("plan-stream-idle")
        if shots:
            # The panel with the page's own styles, for a person to look at.
            css = "\n".join(_re.findall(r"<style[^>]*>(.*?)</style>", src, _re.DOTALL))
            page.js(f"const st = document.createElement('style'); st.textContent = {json.dumps(css)};"
                    " document.head.append(st); document.body.style.padding = '24px'; return 1")
            page.size(900, 640)
            Path(shots).mkdir(parents=True, exist_ok=True)
            page.shot(Path(shots) / "idle-pause-panel-preview.png")
    finally:
        page.quit()
    assert got["head"] == "The provider stopped responding", got
    assert ("OpenAI stopped responding for 10 minutes; Haskap paused with the work saved. "
            "This is not a usage limit. Resume when you choose.") in got["text"], got
    assert "OpenAI said" not in got["text"] and "Haskap: the provider sent nothing" in got["text"]
    assert "limit resets" not in got["text"].lower() and "cont-mode" not in got["buttons"]
