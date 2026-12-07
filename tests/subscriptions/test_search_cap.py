# tests/subscriptions/test_search_cap.py
# Purpose: Checks that a session granted web search starts no more searches than its
#   allowance (harness.subscription.search_cap), on each plan runtime.
# Used by: pytest (scripts/run_tests.py collects it).
# Codex (a stand-in app-server over pipes, and the pinned Codex 0.160.0 against a
# stand-in Responses API) has no per-session cap of its own here: the turn is
# interrupted at the first search past the allowance; that search is a limit failure
# with no results (whether it was sent is unknown), the searches before it keep theirs,
# and the call ends with them. This holds per call (a helper turn's one search) and per
# run (a role's own runtime granted the run's searches left). Claude Code (pinned,
# stand-in Anthropic) asks Haskap before each search through its permission prompt: each
# turn is given what the session has left, a search past it is refused unsent as a limit
# failure, and a turn with none left is offered no search tool. The GLM plan's search
# server is held the same way through Claude Code's permission prompt. The Kimi Code CLI
# (pinned, stand-in account) asks Haskap's hook before each WebSearch, and searches past
# the allowance are refused unsent. Synthetic stand-ins only; nothing leaves 127.0.0.1.

from __future__ import annotations

import json
import os
import threading
import time
import urllib.request
from types import SimpleNamespace

import pytest

from harness.subscription.codex_runtime import AppServer
from tests.support import glm_coding_fixture as glm_fixture
from tests.support.claude_standin import ClaudeWorld
from tests.support.policy_lift import lift_claude_relay  # noqa: F401
from tests.support.standin_openai_auth import OpenAIAuth
from tests.support.standin_responses import Responses, call, text

glm = glm_fixture.glm
TID = "thread-1"
FOUND = [{"title": "Haskap", "url": "https://example.org/haskap", "snippet": "a berry"}]


# ------------------------------------------------------------ a stand-in app-server

# Returns a Codex webSearch item: started (no query yet) or, with done, completed with
# its query and results.
def _search(sid: str, q: str, results=None, *, done: bool = False) -> dict:
    item = {"type": "webSearch", "id": sid, "query": q if done else "",
            "action": {"type": "search", "query": q} if done else None}
    if done:
        item["results"] = results
    return item


# In-process stand-in for the Codex app-server over two pipes. A turn plays script
# (("send", method, params) steps; ("end",) completes it) and otherwise waits for an
# interrupt, answered with the on_interrupt steps and then the turn's end. Records the
# time of every interrupt and notification.
class PipeServer:
    # Opens the pipes, exposes a process-like object for the runtime and starts the
    # serving thread.
    def __init__(self, script, on_interrupt=()):
        a_r, a_w = os.pipe()
        b_r, b_w = os.pipe()
        self.proc = SimpleNamespace(stdin=os.fdopen(a_w, "w", buffering=1),
                                    stdout=os.fdopen(b_r, "r"), pid=0, poll=lambda: None)
        self._in, self._out = os.fdopen(a_r, "r"), os.fdopen(b_w, "w")
        self.script, self.on_interrupt = script, on_interrupt
        self.interrupts: list[float] = []
        self.sent: list[tuple[float, str, dict]] = []
        self._lock = threading.Lock()
        threading.Thread(target=self._serve, daemon=True).start()

    # Records and writes one JSON-RPC notification.
    def send(self, method: str, **params) -> None:
        with self._lock:
            self.sent.append((time.monotonic(), method, params))
            self._out.write(json.dumps({"jsonrpc": "2.0", "method": method, "params": params}) + "\n")
            self._out.flush()

    # Writes one JSON-RPC result for request rid.
    def _answer(self, rid, result) -> None:
        with self._lock:
            self._out.write(json.dumps({"jsonrpc": "2.0", "id": rid, "result": result}) + "\n")
            self._out.flush()

    # Sends the script's steps for turn, completing it at an ("end",) step.
    def _play(self, turn: str) -> None:
        for step in self.script:
            if step[0] == "end":
                self.send("turn/completed", threadId=TID,
                          turn={"id": turn, "status": "completed", "error": None})
                return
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
                for step in self.on_interrupt:
                    self.send(step[1], threadId=TID, turnId="turn-1", **step[2])
                self.send("turn/completed", threadId=TID,
                          turn={"id": msg["params"]["turnId"], "status": "interrupted",
                                "error": None})

    # Returns when the item/started notification for item_id was sent.
    # Errors: StopIteration when it was never sent.
    def started_at(self, item_id: str) -> float:
        return next(t for t, m, p in self.sent
                    if m == "item/started" and (p.get("item") or {}).get("id") == item_id)

    # Closes the runtime's stdout pipe.
    def close(self) -> None:
        self._out.close()


# Builds an AppServer with search granted, wired to server's pipes and reading them.
# Returns: The AppServer.
def _runtime(tmp_path, server, **kw) -> AppServer:
    rt = AppServer(token="t", base_url="http://127.0.0.1:9", home=tmp_path, workdir=tmp_path,
                   search=True, **kw)
    rt.proc = server.proc
    threading.Thread(target=rt._read, daemon=True).start()
    return rt


# Two searches in one turn, the second reported by the runtime even after the
# stop (as a search already sent may be).
TWO = [("send", "item/started", {"item": _search("ws1", "haskap berry")}),
       ("send", "item/completed", {"item": _search("ws1", "haskap berry", FOUND, done=True)}),
       ("send", "item/started", {"item": _search("ws2", "haskap again")})]


# Checks that searches within the allowance are not interrupted.
def test_searches_within_the_allowance_are_not_stopped(tmp_path):
    server = PipeServer([*TWO, ("send", "item/completed", {"item": _search(
        "ws2", "haskap again", FOUND, done=True)}), ("end",)])
    rt = _runtime(tmp_path, server, search_cap=2)
    try:
        out = rt.run_turn(TID, [{"type": "text", "text": "go"}], output_schema=None, timeout=30)
    finally:
        server.close()
    assert server.interrupts == [] and out.status == "completed", out.error
    assert [i["status"] for i in out.items if i["type"] == "webSearch"] == ["completed"] * 2


# ------------------------------------------------------------ the pinned Codex

# Function-scoped fixture: a signed-in ChatGPT plan on the stand-in whose model searches
# twice (one web call per response) and then answers; /alpha/search answers FOUND and
# records each request.
# Returns: The state dict with sent and tmp (yielded); the stand-ins are closed
# afterwards.
@pytest.fixture
def plan(tmp_path, monkeypatch):
    from harness.subscription import openai_signin

    auth = OpenAIAuth()
    state = {"sent": []}

    # Stand-in Responses reply: up to two search calls when the web tool is offered,
    # then a structured or text answer.
    def script(body, n):
        tools = [t.get("name") for it in body.get("input", [])
                 if it.get("type") == "additional_tools" for t in it["tools"]]
        calls = sum(1 for it in body.get("input", []) if it.get("type") == "function_call")
        if "web" in tools and calls < 2:
            return call("run", {"search_query": [{"q": f"haskap {calls}"}]}, namespace="web")
        if ((body.get("text") or {}).get("format") or {}).get("schema"):
            return text(json.dumps({"answer": "with what was found"}))
        return text("1. Haskap https://example.org/haskap a berry")

    api = Responses(script)
    base = api.server.RequestHandlerClass

    # Request handler that answers /alpha/search and passes every other POST on.
    class WithSearch(base):
        # Answers one POST: FOUND for /alpha/search, the stand-in otherwise.
        def do_POST(self):
            if "/alpha/search" not in self.path:
                return super().do_POST()
            raw = self.rfile.read(int(self.headers.get("Content-Length") or 0))
            state["sent"].append(json.loads(raw or b"{}"))
            data = json.dumps({"output": "Haskap https://example.org/haskap",
                               "results": FOUND}).encode()
            self.send_response(200)
            self.send_header("Content-Type", "application/json")
            self.send_header("Content-Length", str(len(data)))
            self.end_headers()
            self.wfile.write(data)

    api.server.RequestHandlerClass = WithSearch
    for k, v in {"HASKAP_SUBSCRIPTIONS": tmp_path / "subs",
                 "HASKAP_OPENAI_AUTH_BASE": auth.base, "HASKAP_OPENAI_API_BASE": api.base_url,
                 "HASKAP_LOCAL_ONLY": "1"}.items():
        monkeypatch.setenv(k, str(v))
    a = openai_signin.Attempt()
    urllib.request.urlopen(a.authorize_url, timeout=10).read()
    assert a.status == "done", a.message
    state["tmp"] = tmp_path
    yield state
    api.close()
    auth.close()


# ------------------------------------------------------------ Claude Code


# Function-scoped fixture: a stand-in Anthropic signed in through Claude Code with
# scratch state; cancels the sign-in and closes it afterwards.
@pytest.fixture
def claude(tmp_path, monkeypatch):
    from harness.subscription import claude_signin

    w = ClaudeWorld(tmp_path / "world")
    for k, v in w.env().items():
        monkeypatch.setenv(k, v)
    monkeypatch.setenv("XDG_STATE_HOME", str(tmp_path / "state"))
    monkeypatch.setenv("HASKAP_CLAUDE_CODE_HOME", str(tmp_path / "claude-code"))
    monkeypatch.setenv("HASKAP_LOCAL_ONLY", "1")
    view = claude_signin.start()
    claude_signin.submit(w.approve(view["url"]))
    yield w
    claude_signin.cancel()
    w.close()


# ------------------------------------------------------------ the Kimi Code CLI

# Adds Kimi's /coding/v1/search endpoint to the stand-in Kimi account, answering FOUND
# and recording each search body.
# Returns: The list of search bodies, filled as they arrive.
# Side effects: Replaces the world's request handler class.
def _serve_kimi_search(world) -> list:
    seen: list = []
    base = world.server.RequestHandlerClass

    # Request handler that answers /coding/v1/search and passes every other POST on.
    class WithSearch(base):
        # Answers one POST: FOUND for /coding/v1/search, the stand-in otherwise.
        def do_POST(self):
            if self.path.split("?", 1)[0] != "/coding/v1/search":
                return super().do_POST()
            raw = self.rfile.read(int(self.headers.get("Content-Length") or 0))
            seen.append(json.loads(raw or b"{}"))
            return self._json(200, {"search_results": FOUND})

    world.server.RequestHandlerClass = WithSearch
    return seen


