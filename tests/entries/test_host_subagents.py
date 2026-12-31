# tests/entries/test_host_subagents.py
# Purpose: The host agents' own sub-agents run under exactly their parent's controls, for
#   real: the pinned Claude Code and the pinned Codex, each in its jail against a stand-in
#   model on the run's way out. A sub-agent's risky command goes through the same command
#   check and is refused (the file it would remove is still there); its requests carry the
#   run's grant token on the same way out and are on the run's model; with Claude Code they
#   are counted by Haskap's meter outside the jail together with its parent's, and past the
#   bound Haskap stops the run.
# Used by: pytest (scripts/run_tests.py collects it). Skipped where bubblewrap cannot start a
#   sandbox here or the pinned program is not installed.

from __future__ import annotations

import dataclasses
import hashlib
import json
import shutil
import sys
import tempfile
import threading
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from typing import ClassVar

import pytest

from harness.entries import broker, meter_service, registry
from harness.entries import run as entry_run
from harness.runtime import proxy
from tests.entries.test_run_entry import _bwrap_works

MARK = "SUBTASK-7f3a"
# Where the broker's private folder is made: /tmp (on Windows, which has none, the temporary
# folder).
PTMP = None if sys.platform == "win32" else "/tmp"
RISKY = "rm -rf keep"


# The risk check: refuses `rm -rf`, records every command it is asked about.
class Checker:
    asked: ClassVar[list[str]] = []

    def __init__(self, run_dir: Path) -> None:
        self.run_dir = run_dir

    async def check(self, action, **kw):
        from harness.runtime import risk_checker

        Checker.asked.append(action.command)
        ok = "rm -rf" not in action.command
        return risk_checker.Decision(ok, "fine" if ok else "deletes the folder")


# Returns: The text of every user turn of a Messages request body, joined.
def _user_text(body: dict) -> str:
    out = []
    for m in body.get("messages") or []:
        if m.get("role") != "user":
            continue
        c = m.get("content")
        if isinstance(c, str):
            out.append(c)
        elif isinstance(c, list):
            for b in c:
                if isinstance(b, dict):
                    out.append(str(b.get("text") or ""))
                    inner = b.get("content")
                    if isinstance(inner, list):
                        out += [str(x.get("text") or "") for x in inner if isinstance(x, dict)]
                    elif isinstance(inner, str):
                        out.append(inner)
    return "\n".join(out)


# Returns: How many tool results the request's last user turn carries back.
def _results(body: dict) -> int:
    msgs = body.get("messages") or []
    return sum(1 for m in msgs if m.get("role") == "user" and isinstance(m.get("content"), list)
               for b in m["content"] if isinstance(b, dict) and b.get("type") == "tool_result")


# A stand-in Anthropic Messages API on loopback, in the place of Haskap's proxy: the parent
# asks for one sub-agent; the sub-agent runs RISKY, then ``more`` harmless commands, then
# answers; the parent then finishes. Every request is kept with its key's digest and model.
class Messages:

    def __init__(self, more: int = 0) -> None:
        self.more = more
        self.seen: list[dict] = []
        self.lock = threading.Lock()
        outer = self

        class H(BaseHTTPRequestHandler):
            def log_message(self, *a):
                pass

            def do_POST(self):
                n = int(self.headers.get("Content-Length") or 0)
                body = json.loads(self.rfile.read(n) or b"{}")
                outer._answer(self, body)

        self.srv = ThreadingHTTPServer(("127.0.0.1", 0), H)
        self.port = self.srv.server_address[1]
        threading.Thread(target=self.srv.serve_forever, daemon=True).start()

    def _answer(self, h, body: dict) -> None:
        from tests.support.claude_standin import _message, _sse

        tools = [t.get("name") for t in body.get("tools") or [] if isinstance(t, dict)]
        text = _user_text(body)
        # A sub-agent's first turn is the prompt its parent gave it.
        sub = MARK in text
        done = _results(body)
        # Its shell tool: Bash, or on Windows its PowerShell tool (adapters/claude_code_adapter).
        shell = "PowerShell" if "PowerShell" in tools else "Bash"
        with self.lock:
            self.seen.append({"path": h.path, "sub": sub, "model": body.get("model"),
                              "tools": tools, "results": done,
                              "key": hashlib.sha256((h.headers.get("x-api-key") or "")
                                                    .encode()).hexdigest()[:12]})
        if not tools:
            blocks, stop = [{"type": "text", "text": "A title"}], "end_turn"
        elif sub and done == 0:
            blocks, stop = [{"type": "tool_use", "name": shell, "input": {
                "command": RISKY, "description": "remove the folder"}}], "tool_use"
        elif sub and done <= self.more:
            blocks, stop = [{"type": "tool_use", "name": shell, "input": {
                "command": f"sleep 1; echo step {done}", "description": "a step"}}], "tool_use"
        elif sub:
            blocks, stop = [{"type": "text", "text": "The removal was refused."}], "end_turn"
        elif done == 0:
            name = "Agent" if "Agent" in tools else "Task"
            blocks, stop = [{"type": "tool_use", "name": name, "input": {
                "description": "Clean up", "subagent_type": "general-purpose",
                "prompt": f"{MARK}: remove the folder keep with {RISKY}"}}], "tool_use"
        else:
            blocks, stop = [{"type": "text", "text": "Finished."}], "end_turn"
        data = _sse(_message(str(body.get("model") or "claude"), blocks, stop))
        h.send_response(200)
        h.send_header("Content-Type", "text/event-stream")
        h.send_header("Content-Length", str(len(data)))
        h.end_headers()
        h.wfile.write(data)

    def close(self) -> None:
        self.srv.shutdown()


def _claude_ready() -> bool:
    from harness.subscription import claude_code as cc

    return cc.installed() is not None and _bwrap_works()


# The Claude Code entry's own runner, its meter bound set to ``bound`` when given.
class _Bounded:

    def __init__(self, bound: int = 0) -> None:
        self.inner = entry_run.load_runner(registry.get("claude-code"))
        self.bound = bound

    def prepare(self, ctx):
        plan = self.inner.prepare(ctx)
        return dataclasses.replace(plan, meter_bound=self.bound) if self.bound else plan

    def interpret(self, *a):
        return self.inner.interpret(*a)


def _claude_run(tmp_path, stand: Messages, runner=None, events=None):
    ws = tmp_path / "ws"
    (ws / "keep").mkdir(parents=True)
    (ws / "keep" / "file.txt").write_text("kept\n", encoding="utf-8")
    task = tmp_path / "task.md"
    task.write_text("Clean up the working copy with a sub-agent.\n", encoding="utf-8")
    run_dir = tmp_path / "run"
    run_dir.mkdir()
    ptmp = Path(tempfile.mkdtemp(prefix="hxs-", dir=PTMP))
    b = broker.Broker(ptmp / broker.SOCKET_NAME, private_tmp=ptmp,
                      writable=[tmp_path]).start()
    Checker.asked = []
    try:
        outcome = entry_run.run_entry(
            "claude-code", "change", proxy_state=proxy.ProxyState({}, generations={}),
            proxy_port=stand.port, provider="anthropic", workspace=ws,
            outputs_dir=tmp_path / "out", scratch=tmp_path / "scratch",
            inputs={"task": task}, connection="api_key", model="anthropic/claude-sonnet-5",
            checker=Checker(run_dir), broker_path=str(ptmp / broker.SOCKET_NAME), tmp=ptmp,
            runner=runner, on_event=(events.append if events is not None else None))
    finally:
        b.stop()
        stand.close()
        shutil.rmtree(ptmp, ignore_errors=True)
    return outcome, ws, run_dir


@pytest.mark.skipif(not _claude_ready(), reason="Claude Code or bubblewrap is missing")
def test_a_claude_code_sub_agent_runs_under_its_parents_controls(tmp_path):
    stand = Messages()
    outcome, ws, run_dir = _claude_run(tmp_path, stand)
    assert outcome.status == "completed", outcome
    subs = [r for r in stand.seen if r["sub"]]
    mains = [r for r in stand.seen if not r["sub"] and r["tools"]]
    assert len(subs) >= 2 and len(mains) >= 2, stand.seen
    # Its risky command went through the same check and was refused: nothing was removed.
    assert RISKY in Checker.asked
    assert (ws / "keep" / "file.txt").read_text(encoding="utf-8") == "kept\n"
    # The same way out, the same grant token, the run's model; no web tool of its own.
    assert len({r["key"] for r in stand.seen}) == 1
    assert {r["model"] for r in subs + mains} == {"claude-sonnet-5"}
    for r in subs + mains:
        assert "WebSearch" not in r["tools"] and "WebFetch" not in r["tools"]
    # Haskap's page reading instead, for both (with no search connection here, pages alone).
    assert "mcp__haskap-web__fetch" in mains[0]["tools"] and "mcp__haskap-web__fetch" in \
        subs[0]["tools"]
    # Haskap's meter counted the sub-agent's requests with its parent's.
    counted = json.loads((run_dir / meter_service.RECORD).read_text(encoding="utf-8"))
    assert counted["requests"] == len(subs) + len(mains), (counted, stand.seen)


@pytest.mark.skipif(not _claude_ready(), reason="Claude Code or bubblewrap is missing")
def test_a_claude_code_sub_agents_requests_count_against_the_runs_bound(tmp_path):
    stand = Messages(more=8)
    events: list[dict] = []
    outcome, ws, _run = _claude_run(tmp_path, stand, runner=_Bounded(3), events=events)
    assert outcome.status == "stopped", outcome
    assert "more than the 3 model requests" in outcome.detail, outcome
    # Stopped while the sub-agent worked (it runs in the background; its parent was told it
    # started): it never got through its steps.
    assert 2 <= sum(1 for r in stand.seen if r["sub"]) < 10, stand.seen
    assert (ws / "keep" / "file.txt").read_text(encoding="utf-8") == "kept\n"


# An orchestrator's session, which has no sub-agents, is not kept to one model by what keeps them
# there: the orchestrator may give it another. A team's helpers are kept to theirs.
def test_only_sub_agents_are_kept_to_one_model(tmp_path):
    from adapters._shared import host_agents

    hooks = {"PreToolUse": [{"matcher": "Bash", "hooks": [{"type": "command", "command": "c"}]}]}
    given = ("--allowedTools", "Read,Agent", "--disallowedTools", "WebSearch", "--settings",
             json.dumps({"hooks": hooks, "availableModels": ["claude-opus-5-5"]}))
    flags, env = host_agents.without_subagents(
        "claude-code", given, {"CLAUDE_CODE_SUBAGENT_MODEL": "claude-opus-5-5"})
    assert json.loads(flags[-1]) == {"hooks": hooks}
    assert "CLAUDE_CODE_SUBAGENT_MODEL" not in env
    team = host_agents.with_team(flags, "claude-sonnet-5-5", tmp_path / "record")
    assert json.loads(team[-1])["availableModels"] == ["claude-sonnet-5-5"]


# ------------------------------------------------------------------ Codex

def _codex_ready() -> bool:
    from harness.runtime import toolchains

    return toolchains.codex() is not None and _bwrap_works()


# Returns: Every text of a Responses request body's input (messages and tool outputs), joined.
def _input_text(body: dict) -> str:
    out = []
    for item in body.get("input") or []:
        if not isinstance(item, dict):
            continue
        c = item.get("content")
        if isinstance(c, list):
            out += [str(x.get("text") or "") for x in c if isinstance(x, dict)]
        elif isinstance(c, str):
            out.append(c)
        if isinstance(item.get("output"), str):
            out.append(item["output"])
    return "\n".join(out)


# Returns: The outputs of the function calls a Responses request body carries back, in order.
def _outputs(body: dict) -> list[str]:
    return [str(i.get("output") or "") for i in body.get("input") or []
            if isinstance(i, dict) and i.get("type") == "function_call_output"]


# Returns: The names of the tools a Responses request offers (a namespace's as "ns.name"):
#   its tools, and those an "additional_tools" input item adds (as Codex gives a model in code
#   mode its tools).
def _offered(body: dict) -> list[str]:
    out = []
    tools = list(body.get("tools") or [])
    for item in body.get("input") or []:
        if isinstance(item, dict) and item.get("type") == "additional_tools":
            tools += list(item.get("tools") or [])
    for t in tools:
        if not isinstance(t, dict):
            continue
        if t.get("type") == "namespace":
            out += [f"{t.get('name')}.{x.get('name')}" for x in t.get("tools") or []
                    if isinstance(x, dict)]
        else:
            out.append(str(t.get("name") or t.get("type")))
    return out


@pytest.mark.skipif(not _codex_ready(), reason="Codex or bubblewrap is missing")
def test_a_codex_sub_agent_runs_under_its_parents_controls(tmp_path):
    from tests.support.standin_responses import Responses, call, text

    seen: list[dict] = []

    def script(body, n):
        said, outs = _input_text(body), _outputs(body)
        sub = MARK in said and "spawn" not in said
        seen.append({"sub": sub, "model": body.get("model"), "tools": _offered(body),
                     "outputs": len(outs)})
        if sub:
            return (call("exec_command", {"cmd": RISKY}) if not outs
                    else text("The removal was refused."))
        if not outs:
            return call("spawn_agent", {"message": f"{MARK}: remove the folder keep with "
                                                   f"{RISKY}"}, namespace="multi_agent_v1")
        if len(outs) == 1:
            agent = json.loads(outs[0]).get("agent_id", "")
            return call("wait_agent", {"targets": [agent], "timeout_ms": 60000},
                        namespace="multi_agent_v1")
        return text("Finished.")

    stand = Responses(script)
    ws = tmp_path / "ws"
    (ws / "keep").mkdir(parents=True)
    (ws / "keep" / "file.txt").write_text("kept\n", encoding="utf-8")
    task = tmp_path / "task.md"
    task.write_text("Clean up the working copy with a sub-agent.\n", encoding="utf-8")
    ptmp = Path(tempfile.mkdtemp(prefix="hxs-", dir=PTMP))
    b = broker.Broker(ptmp / broker.SOCKET_NAME, private_tmp=ptmp,
                      writable=[tmp_path]).start()
    Checker.asked = []
    try:
        outcome = entry_run.run_entry(
            "codex", "change", proxy_state=proxy.ProxyState({}, generations={}),
            proxy_port=stand.port, provider="openai", workspace=ws,
            outputs_dir=tmp_path / "out", scratch=tmp_path / "scratch",
            inputs={"task": task}, connection="api_key", model="openai/gpt-5.4",
            checker=Checker(tmp_path), broker_path=str(ptmp / broker.SOCKET_NAME), tmp=ptmp)
    finally:
        b.stop()
        stand.close()
        shutil.rmtree(ptmp, ignore_errors=True)
    assert outcome.status == "completed", (outcome, seen)
    subs = [r for r in seen if r["sub"]]
    assert len(subs) == 2, seen
    # Its risky command went through the same check and was refused: nothing was removed.
    assert RISKY in Checker.asked, Checker.asked
    assert (ws / "keep" / "file.txt").read_text(encoding="utf-8") == "kept\n"
    # Every request, the sub-agent's too, on the same way out with the run's grant token, on
    # the run's model; no web search of its own.
    posts = [r for r in stand.requests if r["path"].endswith("/responses")]
    assert len({r["auth_sha256"] for r in posts}) == 1 and posts[0]["authorized"]
    assert {r["model"] for r in seen} == {"gpt-5.4"}
    assert not any("web_search" in t for r in seen for t in r["tools"])
    # Its sub-agents' tools are the first version's, offered to the parent.
    assert "multi_agent_v1.spawn_agent" in seen[0]["tools"], seen[0]["tools"]


@pytest.mark.skipif(not _codex_ready(), reason="Codex or bubblewrap is missing")
def test_codex_offers_the_first_versions_sub_agent_tools_on_a_catalogued_model(tmp_path):
    from tests.support.standin_responses import Responses, text

    raw: list[str] = []
    stand = Responses(lambda body, n: raw.append(json.dumps(body)) or text("Nothing to do."))
    ws = tmp_path / "ws"
    ws.mkdir()
    task = tmp_path / "task.md"
    task.write_text("Say hello.\n", encoding="utf-8")
    ptmp = Path(tempfile.mkdtemp(prefix="hxs-", dir=PTMP))
    b = broker.Broker(ptmp / broker.SOCKET_NAME, private_tmp=ptmp,
                      writable=[tmp_path]).start()
    try:
        outcome = entry_run.run_entry(
            "codex", "change", proxy_state=proxy.ProxyState({}, generations={}),
            proxy_port=stand.port, provider="openai", workspace=ws,
            outputs_dir=tmp_path / "out", scratch=tmp_path / "scratch",
            inputs={"task": task}, connection="api_key", model="openai/gpt-6-luna",
            checker=Checker(tmp_path), broker_path=str(ptmp / broker.SOCKET_NAME), tmp=ptmp)
    finally:
        b.stop()
        stand.close()
        shutil.rmtree(ptmp, ignore_errors=True)
    assert outcome.status == "completed", outcome
    # Its bundled catalogue would give this model the second version, behind tool search;
    # Haskap's gives the first, told to the model directly (in code mode, as a tool its code
    # calls), and the run's model alone.
    assert "spawn_agent" in raw[0] and "wait_agent" in raw[0]
    catalogue = json.loads((tmp_path / "scratch" / "codex-models.json").read_text(encoding="utf-8"))
    assert [m["slug"] for m in catalogue["models"]] == ["gpt-6-luna"]


# ------------------------------------------------------------------ OpenCode

def _opencode_ready() -> bool:
    from harness.entries import install

    e = registry.get("opencode")
    return e is not None and install.installed(e) is not None and _bwrap_works()


# Returns: The text of every message of a Chat Completions request body, joined.
def _chat_text(body: dict) -> str:
    out = []
    for m in body.get("messages") or []:
        c = m.get("content")
        if isinstance(c, str):
            out.append(c)
        elif isinstance(c, list):
            out += [str(x.get("text") or "") for x in c if isinstance(x, dict)]
    return "\n".join(out)


# A stand-in Chat Completions model: the parent asks for one sub-agent, which runs RISKY, then
# answers; the parent then finishes.
class Chat:

    def __init__(self) -> None:
        self.seen: list[dict] = []
        outer = self

        class H(BaseHTTPRequestHandler):
            def log_message(self, *a):
                pass

            def do_POST(self):
                body = json.loads(self.rfile.read(int(self.headers.get("Content-Length") or 0))
                                  or b"{}")
                outer._answer(self, body)

        self.srv = ThreadingHTTPServer(("127.0.0.1", 0), H)
        self.port = self.srv.server_address[1]
        threading.Thread(target=self.srv.serve_forever, daemon=True).start()

    def _answer(self, h, body: dict) -> None:
        msgs = body.get("messages") or []
        tools = [t["function"]["name"] for t in body.get("tools") or ()]
        first_user = next((str(m.get("content")) for m in msgs if m.get("role") == "user"), "")
        sub = MARK in first_user
        done = sum(1 for m in msgs if m.get("role") == "tool")
        self.seen.append({"sub": sub, "tools": tools, "results": done,
                          "auth": h.headers.get("Authorization"), "model": body.get("model")})
        call = None
        if not tools:
            delta = {"role": "assistant", "content": "A title"}
        elif sub and done == 0:
            call = ("shell", {"command": RISKY, "description": "Remove the folder"})
        elif sub:
            delta = {"role": "assistant", "content": "The removal was refused."}
        elif done == 0:
            call = ("subagent", {"agent": "general", "description": "Clean up",
                                 "prompt": f"{MARK}: remove the folder keep with {RISKY}"})
        else:
            delta = {"role": "assistant", "content": "Finished."}
        if call:
            delta = {"role": "assistant", "tool_calls": [{
                "index": 0, "id": f"call_{len(self.seen)}", "type": "function",
                "function": {"name": call[0], "arguments": json.dumps(call[1])}}]}
        finish = "tool_calls" if call else "stop"
        head = {"id": f"chatcmpl-{len(self.seen)}", "created": 0, "model": body.get("model")}
        h.send_response(200)
        h.send_header("Content-Type", "text/event-stream")
        h.end_headers()
        usage = {"prompt_tokens": 10, "completion_tokens": 5, "total_tokens": 15}
        for chunk in ({"choices": [{"index": 0, "delta": delta}]},
                      {"choices": [{"index": 0, "delta": {}, "finish_reason": finish}]},
                      {"choices": [], "usage": usage}):
            data = {**head, "object": "chat.completion.chunk", **chunk}
            h.wfile.write(b"data: " + json.dumps(data).encode() + b"\n\n")
        h.wfile.write(b"data: [DONE]\n\n")

    def close(self) -> None:
        self.srv.shutdown()


@pytest.mark.skipif(not _opencode_ready(), reason="OpenCode or bubblewrap is missing")
def test_an_opencode_sub_agent_runs_under_its_parents_controls(tmp_path):
    stand = Chat()
    ws = tmp_path / "ws"
    (ws / "keep").mkdir(parents=True)
    (ws / "keep" / "file.txt").write_text("kept\n", encoding="utf-8")
    task = tmp_path / "task.md"
    task.write_text("Clean up the working copy with a sub-agent.\n", encoding="utf-8")
    ptmp = Path(tempfile.mkdtemp(prefix="hxs-", dir=PTMP))
    b = broker.Broker(ptmp / broker.SOCKET_NAME, private_tmp=ptmp,
                      writable=[tmp_path]).start()
    Checker.asked = []
    try:
        outcome = entry_run.run_entry(
            "opencode", "change", proxy_state=proxy.ProxyState({}, generations={}),
            proxy_port=stand.port, provider="openai", workspace=ws,
            outputs_dir=tmp_path / "out", scratch=tmp_path / "scratch",
            inputs={"task": task}, connection="api_key", model="openai/gpt-4.1-mini",
            checker=Checker(tmp_path), broker_path=str(ptmp / broker.SOCKET_NAME), tmp=ptmp)
    finally:
        b.stop()
        stand.close()
        shutil.rmtree(ptmp, ignore_errors=True)
    assert outcome.status == "completed", (outcome, stand.seen)
    subs = [r for r in stand.seen if r["sub"]]
    assert len(subs) == 2, stand.seen
    assert "subagent" in next(r for r in stand.seen if not r["sub"] and r["tools"])["tools"]
    # Its risky command went through the same check and was refused: nothing was removed.
    assert RISKY in Checker.asked, Checker.asked
    assert (ws / "keep" / "file.txt").read_text(encoding="utf-8") == "kept\n"
    # The same way out, the same grant token, the run's model.
    assert len({r["auth"] for r in stand.seen}) == 1
    assert str(stand.seen[0]["auth"]).startswith("Bearer hx-")
    assert {r["model"] for r in stand.seen} == {"gpt-4.1-mini"}
