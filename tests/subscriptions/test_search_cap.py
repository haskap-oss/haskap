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

from harness.research import native
from harness.research.tools import HaskapWebSearchAction, WebSearchExecutor
from harness.subscription import broker, classify, search_cap
from harness.subscription import claude_runtime as cr
from harness.subscription.codex_runtime import AppServer
from tests.support import glm_coding_fixture as glm_fixture
from tests.support.claude_standin import ClaudeWorld, needs_claude_code
from tests.support.kimi_fixture import needs_real_cli
from tests.support.kimi_world import reply_call, reply_text
from tests.support.plan_standin import needs_codex
from tests.support.policy_lift import lift_claude_relay  # noqa: F401
from tests.support.standin_openai_auth import OpenAIAuth
from tests.support.standin_responses import Responses, call, text

glm = glm_fixture.glm
TID = "thread-1"
FOUND = [{"title": "Haskap", "url": "https://example.org/haskap", "snippet": "a berry"}]
LATE = [{"title": "Late", "url": "https://example.org/late", "snippet": "after the stop"}]


# Returns the rows of the research.jsonl in path.
def _rows(path):
    return [json.loads(x) for x in (path / "research.jsonl").read_text().splitlines()]


# Builds a research setup with a search policy from params and ready chatgpt, kimi and
# claude-code routes, for a researcher on connection.
# Returns: The ResearchSetup.
def _researcher(tmp_path, params, *, connection="kimi"):
    from harness.research import run as research_run
    from harness.research.records import ResearchLog
    from harness.research.search import UnavailableSearch
    from harness.research.tools import ResearchSetup
    from tests.support import team_world as tw

    rts = {i: tw.route(i) for i in ("chatgpt", "kimi", "claude-code")}
    policy = research_run.policy_for({"parameters": params}, UnavailableSearch())
    policy.rts = rts
    return ResearchSetup(log=ResearchLog(tmp_path, agent="research"), charge=lambda u, d: None,
                         permit=lambda t, u: None, web=frozenset({"web_search", "fetch_url"}),
                         policy=policy, connection=connection)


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
LATE_DONE = [("send", "item/completed", {"item": _search("ws2", "haskap again", LATE,
                                                         done=True)})]


# Checks that with an allowance of 1 the turn is interrupted once the second search
# starts, fails as the role's search limit, keeps the first search's results, and takes
# none of the stopped search's, even reported after the stop.
def test_a_codex_turn_is_interrupted_at_the_first_search_past_its_allowance(tmp_path):
    server = PipeServer(TWO, on_interrupt=LATE_DONE)
    seen: list = []
    rt = _runtime(tmp_path, server, search_cap=1)
    rt.on_item = seen.append
    try:
        out = rt.run_turn(TID, [{"type": "text", "text": "go"}], output_schema=None, timeout=30)
    finally:
        server.close()
    # Stopped once, by the runtime's own interrupt, when the second started.
    assert len(server.interrupts) == 1
    assert server.interrupts[0] >= server.started_at("ws2")
    assert out.status == "failed" and out.error["codexErrorInfo"] == search_cap.CODE
    failure = classify.classify(out.error, out.rate_limits)
    assert (failure.kind, failure.code) == (classify.ROLE, search_cap.CODE)
    # The first search keeps its results; the second is a limit, none taken,
    # even the ones the runtime reported after the stop.
    searches = [i for i in out.items if i["type"] == "webSearch"]
    assert [i["id"] for i in searches] == ["ws1", "ws2"]
    assert searches[0]["status"] == "completed"
    assert [h.url for h in native.hits_of(searches[0])] == ["https://example.org/haskap"]
    assert search_cap.is_limit(searches[1]) and searches[1]["results"] is None
    assert native.hits_of(searches[1]) == []
    assert "example.org/late" not in json.dumps(out.items) + json.dumps(seen)
    assert [i["id"] for i in seen if i["type"] == "webSearch"] == ["ws1", "ws2"]
    assert rt.boundary["search_allowance"] == {"cap": 1, "started": 1, "stopped": 1,
                                               "reported_after_stop": 1,
                                               "enforced_by": "interrupt"}
    # Codex asks nothing first: whether the stopped search was sent is unknown.
    assert searches[1]["sent"] == "unknown"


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


# Stand-in for broker.session on a helper turn, running the Codex path of
# broker.Session.turn against a PipeServer. Records each open's arguments.
class _Session:
    # Keeps the folder, script, interrupt steps and the list of opens.
    def __init__(self, tmp_path, script, on_interrupt, opened: list):
        self.tmp, self.script, self.on_interrupt, self.opened = (tmp_path, script, on_interrupt,
                                                                 opened)
        self.on_item = None

    # Opens a session: starts a PipeServer and an AppServer with the granted cap.
    # Returns: Itself and the thread info.
    def __call__(self, **kw):
        self.opened.append(kw)
        self.server = PipeServer(self.script, self.on_interrupt)
        self.rt = _runtime(self.tmp, self.server, search_cap=kw.get("search_cap"))
        return self, {"thread_id": TID}

    # Runs one turn and returns it as broker.Session.turn does.
    def turn(self, **kw) -> dict:
        self.rt.on_item = self.on_item
        r = self.rt.run_turn(TID, [{"type": "text", "text": kw["text"]}], output_schema=None,
                             timeout=30)
        failure = classify.classify(r.error, r.rate_limits) if r.status != "completed" else None
        return {"status": r.status, "text": r.text, "usage": r.usage, "requests": r.requests,
                "failure": failure.view() if failure else None, "runtime": dict(self.rt.boundary)}

    # Closes the stand-in app-server.
    def close(self) -> None:
        self.server.close()


# Checks that a helper session granted one search keeps its first result, records the
# second as a limit failure without results, and counts one run search.
@pytest.mark.usefixtures("web_search_on")
def test_a_helper_search_keeps_its_first_result_and_records_the_excess_as_a_limit(tmp_path):
    opened: list = []
    setup = _researcher(tmp_path, {"search_connection": "chatgpt"})
    setup.policy.session = _Session(tmp_path / "rt", TWO, LATE_DONE, opened)
    out = WebSearchExecutor(setup)(HaskapWebSearchAction(query="haskap berry", limit=3))
    assert not out.is_error, out.text
    assert "example.org/haskap" in out.text and "example.org/late" not in out.text
    # The helper session was granted one search.
    assert [(o["search"], o["search_cap"]) for o in opened] == [(True, 1)]
    search, limit = _rows(tmp_path)
    assert (search["kind"], search["via"], search["connection"]) == ("search", "helper", "chatgpt")
    assert search["result_count"] == 1 and not search.get("over_limit")
    assert search["usage"]["searches"] == 1 and search["usage"]["searches_stopped"] == 1
    assert (limit["kind"], limit["failure"], limit["target"]) == ("failure", "limit",
                                                                  "haskap again")
    assert limit["refused"] is False and "allowance" in limit["reason"]
    assert limit["connection"] == "chatgpt" and "example.org" not in json.dumps(limit)
    # One of the run's searches (the call's), not two.
    assert setup.policy.counter.used == 1


# Checks that a role's own Codex granted the run's one remaining search is stopped at
# the second and the run's limit of 3 is kept.
@pytest.mark.usefixtures("web_search_on")
def test_a_roles_own_codex_search_past_the_runs_searches_left_is_stopped_and_not_counted(
        tmp_path):
    from harness.research import tools as research_tools

    setup = _researcher(tmp_path, {"search_limit": 3}, connection="chatgpt")
    setup.policy.counter.count(2)       # another role's two searches
    handle = research_tools.install(setup)
    try:
        own, cap = research_tools.native_grant(handle, "chatgpt")
        assert cap == 1, "the run's searches left"
        server = PipeServer(TWO, on_interrupt=LATE_DONE)
        rt = _runtime(tmp_path / "rt", server, search_cap=cap)
        rt.on_item = lambda item: research_tools.note_native(own, item, "chatgpt")
        try:
            out = rt.run_turn(TID, [{"type": "text", "text": "go"}], output_schema=None,
                              timeout=30)
        finally:
            server.close()
            research_tools.uninstall(own)
    finally:
        research_tools.uninstall(handle)
    assert len(server.interrupts) == 1 and out.error["codexErrorInfo"] == search_cap.CODE
    search, limit = _rows(tmp_path)
    assert (search["kind"], search["via"], search["result_count"]) == ("search", "own", 1)
    assert not search.get("over_limit")
    assert (limit["kind"], limit["failure"], limit["via"]) == ("failure", "limit", "own")
    assert limit["usage"]["searches"] == 0 and limit["usage"]["stopped"] == 1
    # The run's limit is kept: three searches, never four.
    assert setup.policy.counter.used == 3 and setup.policy.counter.left == 0


# Checks that a search Haskap stopped at the allowance is not recorded as the provider
# refusing the sign-in, whatever its message says.
def test_a_search_stopped_at_the_allowance_is_never_kept_as_the_providers_refusal():
    from harness.research import refusals

    item = search_cap.limit_item({"id": "ws2"}, 1, refused=True)
    item["error"]["message"] += " (http 403 Forbidden)"
    assert refusals.kind_of(item["error"]["message"]) == "refused"
    assert refusals.note_item("chatgpt", item) is None
    assert refusals.current("chatgpt") is None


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


# Checks with the pinned Codex that a helper turn is stopped at its second search,
# recording one search and one limit failure; prints what was sent for inspection.
@pytest.mark.usefixtures("web_search_on")
@needs_codex()
@pytest.mark.toolchain
def test_the_pinned_codex_helper_turn_is_stopped_at_its_second_search(plan):
    setup = _researcher(plan["tmp"], {"search_connection": "chatgpt"})
    out = WebSearchExecutor(setup)(HaskapWebSearchAction(query="haskap berry", limit=3))
    assert not out.is_error, out.text
    rows = _rows(plan["tmp"])
    assert [(r["kind"], r.get("failure")) for r in rows] == [("search", None),
                                                            ("failure", "limit")]
    assert rows[0]["result_count"] == 1 and rows[0]["usage"]["searches"] == 1
    # Its query, when Codex reported it after the stop; never the call's own.
    assert rows[1]["target"] in ("haskap 1", "")
    print("PINNED_CODEX_LIMIT_TARGET", repr(rows[1]["target"]))
    print("PINNED_CODEX_SENT", len(plan["sent"]))


# Checks with the pinned Codex that a researcher granted the run's one search is stopped
# at its second, continues in its session and answers.
@pytest.mark.usefixtures("web_search_on")
@needs_codex()
@pytest.mark.toolchain
def test_a_researcher_on_codex_past_the_runs_limit_is_stopped_and_finishes_its_work(
        plan, config):
    import asyncio
    from pathlib import Path

    from pydantic import BaseModel

    from harness.config import ModelSpec
    from harness.models import Role
    from harness.research.tools import install, uninstall
    from harness.subscription import plan_role

    # Minimal response schema for the research role.
    class Out(BaseModel):
        answer: str

    setup = _researcher(plan["tmp"] / "run", {"search_limit": 1}, connection="chatgpt")
    handle = install(setup)
    cfg = config.model_copy(update={"repo_path": plan["tmp"], "runs_root": plan["tmp"] / "runs"})
    try:
        out, conv = asyncio.run(plan_role.run_role_on_plan(
            role=Role.RND_COMPARE, spec=ModelSpec(model="openai/gpt-6-luna",
                                                  api_key_env="OPENAI_API_KEY"),
            message="research it", response_schema=Out, config=cfg,
            config_path=Path(__file__).resolve().parents[2] / "config/pipeline.yaml",
            provider="openai", research=handle))
    finally:
        uninstall(handle)
    assert out is not None and out.answer == "with what was found"
    rows = _rows(plan["tmp"] / "run")
    assert [(r["kind"], r.get("failure"), r["via"]) for r in rows] == [
        ("search", None, "own"), ("failure", "limit", "own")]
    assert not rows[0].get("over_limit") and setup.policy.counter.used == 1
    assert conv.runtime.get("search_allowance", {}).get("stopped") == 1
    print("PINNED_CODEX_OWN_SENT", len(plan["sent"]))


# ------------------------------------------------------------ Claude Code

# Returns how many tool_result blocks the request's messages hold.
def _tool_results(body) -> int:
    return sum(1 for m in body.get("messages") or [] if isinstance(m.get("content"), list)
               for b in m["content"] if isinstance(b, dict) and b.get("type") == "tool_result")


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


# Checks that Claude Code's allowance of 2 holds across the session's turns: the excess
# search is refused unsent as a limit, and a turn with none left is offered no search
# tool.
@needs_claude_code()
@pytest.mark.toolchain
def test_claude_codes_cap_is_kept_across_the_sessions_turns_and_its_refusals_are_limits(claude):
    sent: list = []
    offered: list = []
    # The model searches until the session's results number ``upto``.
    upto = {"n": 1}

    # Stand-in Anthropic reply: searches until the session's tool results reach upto,
    # then answers; records sent searches and whether WebSearch was offered.
    def answer(body, n):
        tools = body.get("tools") or []
        if any(str(t.get("type") or "").startswith("web_search") for t in tools):
            sent.append(n)
            return {"text": "Haskap (https://example.org/haskap) is a berry."}
        names = [t.get("name") for t in tools]
        offered.append("WebSearch" in names)
        k = _tool_results(body)
        if "WebSearch" in names and k < upto["n"]:
            return {"tool": "WebSearch", "input": {"query": f"haskap {k}"}}
        return {"text": "done"}

    claude.reply = answer
    rt = cr.ClaudeRuntime(instructions="R", search=True, search_cap=2)
    rt.start()
    sid = rt.start_thread(model="claude-sonnet-5", instructions="R")["id"]
    out = rt.run_turn(sid, [{"type": "text", "text": "find it"}], output_schema=None)
    assert out.status == "completed", out.error
    assert len(sent) == 1
    # The next turn asks for two more, with one left: Claude Code's own cap
    # (this turn's, what the session has left) sent one and did not run the
    # other; the turn goes on and answers.
    upto["n"] = 3
    out = rt.run_turn(sid, [{"type": "text", "text": "find more"}], output_schema=None)
    assert out.status == "completed", out.error
    assert len(sent) == 2
    searches = [i for i in out.items if i["type"] == "webSearch"]
    assert [i["status"] for i in searches] == ["completed", "failed"]
    assert search_cap.is_limit(searches[1]) and "was not sent" in searches[1]["error"]["message"]
    assert "text" not in searches[1] and native.hits_of(searches[1]) == []
    # Refused when Claude Code asked to run it, before anything was sent.
    assert rt.boundary["search_allowance"]["enforced_by"] == "permission"
    # A turn with none left has no search tool at all.
    offered.clear()
    upto["n"] = 9
    out = rt.run_turn(sid, [{"type": "text", "text": "and again"}], output_schema=None)
    assert out.status == "completed", out.error
    assert offered and not any(offered) and len(sent) == 2
    assert rt.boundary["tools_offered"] == []


# Checks that a Claude helper turn searching twice keeps the first result, records the
# second as an unsent limit, and is not kept as a provider refusal.
@pytest.mark.usefixtures("web_search_on")
@needs_claude_code()
@pytest.mark.toolchain
def test_a_claude_helper_turn_that_searches_twice_keeps_the_first_and_records_a_limit(
        claude, tmp_path):
    sent: list = []

    # Stand-in Anthropic reply: two WebSearch calls, then the result list.
    def answer(body, n):
        tools = body.get("tools") or []
        if any(str(t.get("type") or "").startswith("web_search") for t in tools):
            sent.append(n)
            return {"text": "Haskap (https://example.org/haskap) is a berry."}
        k = _tool_results(body)
        if "WebSearch" in [t.get("name") for t in tools] and k < 2:
            return {"tool": "WebSearch", "input": {"query": f"haskap {k}"}}
        return {"text": "1. Haskap https://example.org/haskap"}

    claude.reply = answer
    setup = _researcher(tmp_path, {"search_connection": "claude-code"})
    out = WebSearchExecutor(setup)(HaskapWebSearchAction(query="haskap berry"))
    assert not out.is_error, out.text
    assert len(sent) == 1
    search, limit = _rows(tmp_path)
    assert search["kind"] == "search" and search["result_count"] == 1
    assert (limit["failure"], limit["target"]) == ("limit", "haskap 1")
    assert "was not sent" in limit["reason"]
    assert setup.policy.counter.used == 1
    # Claude Code's own cap is not the provider refusing the sign-in.
    from harness.research import refusals

    assert refusals.current("claude-code") is None


# Checks that on the GLM plan the search past the allowance is refused at Claude Code's
# permission prompt, so Z.ai's server is called once.
@needs_claude_code()
@pytest.mark.toolchain
def test_the_glm_plans_search_past_the_allowance_is_refused_before_it_is_sent(glm):
    from tests.subscriptions.test_search_runtimes import _serve_search_mcp

    calls = _serve_search_mcp(glm.world)

    # Stand-in Z.ai reply: two GLM search calls, then an answer.
    def reply(body, n):
        names = [t.get("name") for t in body.get("tools") or []]
        k = _tool_results(body)
        if cr.GLM_SEARCH_TOOL in names and k < 2:
            return {"tool": cr.GLM_SEARCH_TOOL, "input": {"search_query": f"haskap {k}"}}
        return {"text": "done"}

    glm.world.reply = reply
    rt = glm.runtime(search=True, search_cap=1)
    _, _, out = glm.turn(rt=rt)
    # Claude Code asks Haskap before each call of the search server
    # (``--permission-prompt-tool stdio``); the one past the allowance is
    # refused there and the turn goes on to its answer.
    assert out.status == "completed", out.error
    searches = [i for i in out.items if i["type"] == "webSearch"]
    assert [i["status"] for i in searches] == ["completed", "failed"]
    assert [h.url for h in native.hits_of(searches[0])] == ["https://example.org/haskap"]
    assert search_cap.is_limit(searches[1]) and searches[1]["sent"] is False
    assert "was not sent" in searches[1]["error"]["message"]
    assert rt.boundary["search_allowance"]["enforced_by"] == "permission"
    # Z.ai's server was called once: the refused search never reached it.
    assert sum(1 for c in calls if c["rpc"] == "tools/call") == 1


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


# Checks with the pinned Kimi Code CLI that with an allowance of 1 the hook lets one
# search through and refuses the next two unsent.
@pytest.mark.usefixtures("web_search_on")
@needs_real_cli()
@pytest.mark.toolchain
def test_the_kimi_code_cli_search_past_its_allowance_is_refused_before_it_is_sent(kimi):
    kimi.real()
    searched = _serve_kimi_search(kimi.world)

    # Stand-in Kimi reply: three WebSearch calls while offered, then an answer.
    def script(body, n):
        names = [t["function"]["name"] for t in body.get("tools") or []]
        k = sum(1 for m in body.get("messages") or [] if m.get("role") == "tool")
        if "WebSearch" in names and k < 3:
            return reply_call("WebSearch", {"query": f"haskap {k}"})
        return reply_text('{"answer": "done"}')

    kimi.world.script = script
    kimi.sign_in()
    s = broker.Session(provider=broker.KIMI, model="kimi-code/kimi-for-coding",
                       instructions="R", tools_socket=None, search=True, search_cap=1)
    items: list = []
    s.on_item = items.append
    try:
        s.open()
        out = s.turn(text="find it", images=[], output_schema=None)
    finally:
        s.close()
    print("KIMI_OUT", json.dumps({k: out.get(k) for k in ("status", "failure", "runtime")})[:3000])
    # The CLI asks before each WebSearch (Haskap's ``ask`` rule);
    # the ones past the allowance are refused there and the turn answers.
    assert out["status"] == "completed", out
    searches = [i for i in items if i.get("type") == "webSearch"]
    assert searches[0]["status"] == "completed"
    assert [h.url for h in native.hits_of(searches[0])] == ["https://example.org/haskap"]
    assert len(searches) == 3 and all(search_cap.is_limit(x) for x in searches[1:])
    assert [x["query"] for x in searches[1:]] == ["haskap 1", "haskap 2"]
    assert all(x["sent"] is False and native.hits_of(x) == [] for x in searches[1:])
    # Only the allowed search reached the provider.
    assert len(searched) == 1
    assert out["runtime"]["search_allowance"]["enforced_by"] == "hook"
