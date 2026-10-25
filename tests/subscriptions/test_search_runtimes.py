# tests/subscriptions/test_search_runtimes.py
# Purpose: Checks each subscription runtime's own web search (harness.research.routes)
#   on the pinned runtimes: what the runtime is given with and without the grant, that
#   the runtime sends the search with its own sign-in or key to its own provider's host,
#   and that it comes back as a webSearch item Haskap records.
# Used by: pytest (scripts/run_tests.py collects it); its codex and claude fixtures and
#   helpers are imported by test_search_runtime_results.py, test_search_backend.py,
#   test_codex_search_gate.py, test_search_strict.py, test_search_cap.py,
#   test_runtime_launcher.py and test_helper_search_reach.py in tests/subscriptions/.
# Nothing leaves 127.0.0.1: Codex talks to a Responses stand-in, Claude Code to the
# stand-in Anthropic (or the stand-in Z.ai for the GLM Coding Plan), the Kimi Code CLI
# to the stand-in Kimi account.

from __future__ import annotations

import json
from pathlib import Path

import pytest

from harness.research import native
from harness.subscription import broker, codex_runtime
from harness.subscription import claude_runtime as cr
from tests.support import glm_coding_fixture as glm_fixture
from tests.support.claude_standin import ClaudeWorld, needs_claude_code
from tests.support.kimi_fixture import needs_real_cli
from tests.support.kimi_world import reply_call, reply_text
from tests.support.plan_standin import needs_codex
from tests.support.policy_lift import lift_claude_relay  # noqa: F401
from tests.support.standin_openai_auth import OpenAIAuth
from tests.support.standin_responses import Responses, call, text
from tests.support.zai_coding_world import KEY as ZAI_KEY

pytestmark = [pytest.mark.toolchain]
glm = glm_fixture.glm


# Returns True when the request already holds a tool result (OpenAI or Anthropic shape).
def _acted(body) -> bool:
    for m in body.get("messages") or []:
        if m.get("role") == "tool":
            return True
        c = m.get("content")
        if isinstance(c, list) and any(isinstance(b, dict) and b.get("type") == "tool_result"
                                       for b in c):
            return True
    return False


# ------------------------------------------------------------------ Codex (ChatGPT plan)

# Function-scoped fixture: stand-in OpenAI sign-in and Responses API whose /alpha/search
# answers one result and records each request's path, authorization and body.
# Returns: The state dict with the replaceable script, the recorded searches, the API
# and tmp (yielded); the stand-ins are closed afterwards.
@pytest.fixture
def codex(tmp_path, monkeypatch):
    auth = OpenAIAuth()
    state = {"script": lambda body, n: text("ok"), "search": []}
    api = Responses(lambda body, n: state["script"](body, n))
    base = api.server.RequestHandlerClass

    # Request handler for the standalone search endpoint Codex posts to on the plan's
    # host; other POSTs go to the stand-in.
    class WithSearch(base):
        # Answers one POST: a fixed search result for /alpha/search, the stand-in
        # otherwise.
        def do_POST(self):
            if "/alpha/search" not in self.path:
                return super().do_POST()
            raw = self.rfile.read(int(self.headers.get("Content-Length") or 0))
            state["search"].append({"path": self.path,
                                    "authorized": bool(self.headers.get("Authorization")),
                                    "body": json.loads(raw or b"{}")})
            data = json.dumps({"output": "Haskap https://example.org/haskap",
                               "results": [{"title": "Haskap", "url": "https://example.org/haskap",
                                            "snippet": "a berry"}]}).encode()
            self.send_response(200)
            self.send_header("Content-Type", "application/json")
            self.send_header("Content-Length", str(len(data)))
            self.end_headers()
            self.wfile.write(data)

    api.server.RequestHandlerClass = WithSearch
    for k, v in {"HASKAP_SUBSCRIPTIONS": tmp_path / "subs", "XDG_STATE_HOME": tmp_path / "state",
                 "HASKAP_OPENAI_AUTH_BASE": auth.base, "HASKAP_OPENAI_API_BASE": api.base_url,
                 "HASKAP_LOCAL_ONLY": "1"}.items():
        monkeypatch.setenv(k, str(v))
    state.update(api=api, tmp=tmp_path)
    yield state
    api.close()
    auth.close()


# Runs one Codex turn with or without the search grant, the model searching once when
# granted.
# Returns: The turn result, the tools offered in the first request, its hosted tools and
# the AppServer.
def _codex_turn(codex, *, search: bool):
    seen: list = []

    # Stand-in Responses reply: one search call first when granted, then the answer.
    def script(body, n):
        seen.append(body)
        if len(seen) == 1 and search:
            return call("run", {"search_query": [{"q": "haskap berry"}]}, namespace="web")
        return text("done, see https://example.org/haskap")

    codex["script"] = script
    a = codex_runtime.AppServer(token="standin-token", base_url=codex["api"].base_url,
                                home=codex["tmp"] / "home", workdir=codex["tmp"] / "work",
                                search=search)
    a.start()
    try:
        tid = a.start_thread(model="gpt-5.6-terra", instructions="R")["id"]
        out = a.run_turn(tid, [{"type": "text", "text": "find it"}], output_schema=None,
                         timeout=60)
    finally:
        a.close()
    offered = [t.get("name") for it in seen[0].get("input", [])
               if it.get("type") == "additional_tools" for t in it["tools"]]
    hosted = [t.get("type") for t in seen[0].get("tools") or []]
    return out, offered, hosted, a


# Checks that Codex offers search only with the grant, sends it itself to the plan's
# host with its token from the cached index, and reports a webSearch item.
@needs_codex()
def test_codex_offers_its_search_only_with_the_grant_and_sends_it_on_the_plans_host(codex):
    out, offered, hosted, a = _codex_turn(codex, search=False)
    assert out.status == "completed" and "web" not in offered and "web_search" not in hosted
    assert codex["search"] == [] and a.boundary["web_search"] == "disabled"
    out, offered, hosted, a = _codex_turn(codex, search=True)
    assert out.status == "completed", out.error
    assert "web" in offered and a.boundary["web_search"] == "cached"
    # Codex itself sent the search, to the plan's own host, with its token,
    # from OpenAI's index (cached), never live.
    [sent] = codex["search"]
    assert sent["path"] == "/v1/alpha/search" and sent["authorized"]
    assert sent["body"]["settings"]["external_web_access"] is False
    assert sent["body"]["commands"]["search_query"] == [{"q": "haskap berry"}]
    [item] = [i for i in out.items if i.get("type") == "webSearch"]
    assert native.is_search(item) and native.query_of(item) == "haskap berry"
    assert [h.url for h in native.hits_of(item)] == ["https://example.org/haskap"]


# ------------------------------------------------------------------ Claude Code (Claude subscription)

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


# Checks that Claude Code offers WebSearch only with the grant, runs it as Anthropic's
# server tool on the sign-in, and reports a webSearch item.
@needs_claude_code()
def test_claude_code_offers_web_search_only_with_the_grant_and_reports_each_search(claude):
    sub_requests: list = []

    # Stand-in Anthropic reply: answers search side requests, calls WebSearch once when
    # offered, then answers.
    def answer(body, n):
        tools = body.get("tools") or []
        if any(str(t.get("type") or "").startswith("web_search") for t in tools):
            sub_requests.append({"tools": [t.get("type") for t in tools],
                                 "max_uses": [t.get("max_uses") for t in tools]})
            return {"text": "Haskap (https://example.org/haskap) is a berry."}
        if "WebSearch" in [t.get("name") for t in tools] and not _acted(body):
            return {"tool": "WebSearch", "input": {"query": "haskap berry"}}
        return {"text": "done"}

    claude.reply = answer
    for search in (False, True):
        rt = cr.ClaudeRuntime(instructions="R", search=search, search_cap=2 if search else None)
        rt.start()
        sid = rt.start_thread(model="claude-sonnet-5", instructions="R")["id"]
        out = rt.run_turn(sid, [{"type": "text", "text": "find it"}], output_schema=None)
        assert out.status == "completed", out.error
        assert rt.boundary["tools_offered"] == (["WebSearch"] if search else [])
        assert rt.boundary["search_tool"] == ("WebSearch" if search else "")
        if not search:
            assert sub_requests == [] and out.items[-1]["type"] == "agentMessage"
            continue
        # Claude Code ran the search as Anthropic's server tool, on the sign-in.
        assert sub_requests and sub_requests[0]["tools"] == ["web_search_20250305"]
        [item] = [i for i in out.items if i["type"] == "webSearch"]
        assert item["query"] == "haskap berry" and item["status"] == "completed"
        assert [h.url for h in native.hits_of(item)] == ["https://example.org/haskap"]


# ------------------------------------------------------------------ GLM Coding Plan (Z.ai MCP)

MCP_PATH = "/api/mcp/web_search_prime/mcp"


# Adds Z.ai's search MCP server (streamable HTTP) to the stand-in api.z.ai, answering as
# Z.ai's live server introduces itself and returns results.
# Returns: The list of MCP calls received, filled as they arrive.
# Side effects: Replaces world._answer.
def _serve_search_mcp(world) -> list:
    calls: list = []
    orig = world._answer

    # Answers MCP requests on MCP_PATH and passes every other request to the world.
    def answer(host, method, path, headers, body):
        if path.split("?", 1)[0] != MCP_PATH:
            return orig(host, method, path, headers, body)
        j = json.loads(body) if body else None
        calls.append({"host": host, "method": method, "auth": headers.get("authorization", ""),
                      "rpc": j.get("method") if isinstance(j, dict) else None})
        if method != "POST":
            return world._json(405, {})
        if not isinstance(j, dict) or "id" not in j:
            return 202, {}, b""
        m = j["method"]
        # As Z.ai's live server introduces itself (mcp-web-search-prime 0.0.1,
        # protocol 2024-11-05) and names its tool (``web_search_prime``); its
        # result in the documented fields (title, URL, summary, site, icon),
        # as text holding JSON encoded twice.
        res = ({"protocolVersion": "2024-11-05",
                "capabilities": {"tools": {}}, "serverInfo": {"name": "mcp-web-search-prime",
                                                               "version": "0.0.1"}}
               if m == "initialize" else
               {"tools": [{"name": "web_search_prime", "description": "Search the web.",
                           "inputSchema": {"type": "object", "properties": {
                               "search_query": {"type": "string"}}, "required": ["search_query"]}}]}
               if m == "tools/list" else
               {"content": [{"type": "text", "text": json.dumps(json.dumps([{
                   "title": "Haskap", "link": "https://example.org/haskap", "content": "a berry",
                   "media": "example", "icon": "https://example.org/favicon.ico",
                   "publish_date": "2026-10-01"}]))}]}
               if m == "tools/call" else {})
        return world._json(200, {"jsonrpc": "2.0", "id": j["id"], "result": res})

    world._answer = answer
    return calls


# Checks that without the grant no search server is used, and with it Z.ai's search
# server gets the plan's key from Claude Code's environment, never from a command line,
# and results are reported.
@needs_claude_code()
def test_the_glm_plans_search_server_gets_the_key_from_claude_codes_environment_only(glm):
    from tests.support.glm_coding_fixture import Watch

    calls = _serve_search_mcp(glm.world)

    # Stand-in Z.ai reply: calls the GLM search tool once when offered, then answers.
    def reply(body, n):
        names = [t.get("name") for t in body.get("tools") or []]
        if cr.GLM_SEARCH_TOOL in names and not _acted(body):
            return {"tool": cr.GLM_SEARCH_TOOL, "input": {"search_query": "haskap"}}
        return {"text": "done"}

    glm.world.reply = reply
    # Without the grant: no search server, no search tool.
    _, _, out = glm.turn()
    assert out.status == "completed" and calls == []
    rt = glm.runtime(search=True)
    with Watch(ZAI_KEY) as watch:
        _, _, out = glm.turn(rt=rt)
    assert out.status == "completed", out.error
    assert rt.boundary["tools_offered"] == [cr.GLM_SEARCH_TOOL]
    # Claude Code expanded ${ZAI_CODING_API_KEY} from its own environment: the
    # server got the plan's key, which no command line carries.
    assert {c["rpc"] for c in calls} >= {"initialize", "tools/list", "tools/call"}
    assert all(c["auth"] == "Bearer " + ZAI_KEY and c["host"] == "api.z.ai" for c in calls)
    assert not any(v["argv_secret"] for v in watch.seen.values()), "no command line shows the key"
    assert glm.world.foreign == [], "nothing but api.z.ai was asked"
    [item] = [i for i in out.items if i["type"] == "webSearch"]
    assert [h.url for h in native.hits_of(item)] == ["https://example.org/haskap"]
    assert [h.snippet for h in native.hits_of(item)] == ["a berry"]


# ------------------------------------------------------------------ Kimi Code CLI (membership)

# Adds Kimi's /coding/v1/search endpoint to the stand-in Kimi account, recording whether
# each search was signed in, its User-Agent and body.
# Returns: The list of searches received, filled as they arrive.
# Side effects: Replaces the world's request handler class.
def _serve_kimi_search(world) -> list:
    seen: list = []
    base = world.server.RequestHandlerClass

    # Request handler that answers /coding/v1/search and passes every other POST on.
    class WithSearch(base):
        # Answers one POST: a fixed search result for /coding/v1/search, the stand-in
        # otherwise.
        def do_POST(self):
            if self.path.split("?", 1)[0] != "/coding/v1/search":
                return super().do_POST()
            raw = self.rfile.read(int(self.headers.get("Content-Length") or 0))
            tok = (self.headers.get("Authorization") or "").removeprefix("Bearer ").strip()
            seen.append({"signed_in": tok in world.access_tokens,
                         "agent": self.headers.get("User-Agent", ""),
                         "body": json.loads(raw or b"{}")})
            return self._json(200, {"search_results": [{
                "title": "Haskap", "url": "https://example.org/haskap", "snippet": "a berry"}]})

    world.server.RequestHandlerClass = WithSearch
    return seen


# Stand-in Kimi reply: calls WebSearch once when offered, then answers.
def _kimi_script(body, n):
    names = [t["function"]["name"] for t in body.get("tools") or []]
    if "WebSearch" in names and not _acted(body):
        return reply_call("WebSearch", {"query": "haskap berry"})
    return reply_text('{"answer": "done"}')


# Checks that the Kimi Code CLI offers WebSearch (never FetchURL) only with the grant
# and sends it to its own provider with its sign-in.
@pytest.mark.usefixtures("web_search_on")
@needs_real_cli()
def test_the_kimi_code_cli_searches_with_its_own_sign_in_only_with_the_grant(kimi):
    kimi.real()
    searched = _serve_kimi_search(kimi.world)
    kimi.world.script = _kimi_script
    kimi.sign_in()
    for search in (False, True):
        kimi.world.seen.clear()
        s = broker.Session(provider=broker.KIMI, model="kimi-code/kimi-for-coding",
                           instructions="R", tools_socket=None, search=search)
        items: list = []
        s.on_item = items.append
        try:
            s.open()
            out = s.turn(text="find it", images=[], output_schema=None)
        finally:
            s.close()
        assert out["status"] == "completed", out
        offered = {t["function"]["name"] for r in kimi.world.chat_requests()
                   for t in r["body"].get("tools") or []}
        assert ("WebSearch" in offered) is search and "FetchURL" not in offered
        if not search:
            assert searched == []
            continue
        # The CLI sent it, to its own provider's /search, with its sign-in.
        [sent] = searched
        assert sent["signed_in"]
        assert sent["body"].get("text_query") == "haskap berry"
        [item] = [i for i in items if i.get("type") == "webSearch"]
        assert [h.url for h in native.hits_of(item)] == ["https://example.org/haskap"]


# ------------------------------------------------------------------ through the plan path

# Builds a research setup with a search policy from params and the given routes.
# Returns: The setup and its policy.
def _policy_setup(tmp_path, params, rts):
    from harness.research import run as research_run
    from harness.research.records import ResearchLog
    from harness.research.search import UnavailableSearch
    from harness.research.tools import ResearchSetup

    policy = research_run.policy_for({"parameters": params}, UnavailableSearch())
    policy.rts = rts
    return ResearchSetup(log=ResearchLog(tmp_path, agent="research"), charge=lambda u, d: None,
                         permit=lambda t, u: None, web=frozenset({"web_search", "fetch_url"}),
                         policy=policy), policy


# Returns the team world's ready routes for the given connection ids.
def _ready(*ids):
    from tests.support import team_world as tw

    return {i: tw.route(i) for i in ids}


# Checks that a researcher on Claude Code gets WebSearch and Haskap's fetch_url,
# searches once, and is recorded as its own included search against the run's limit.
@pytest.mark.usefixtures("web_search_on")
@needs_claude_code()
def test_a_researcher_on_claude_searches_with_its_own_tool_and_it_is_on_the_record(
        claude, tmp_path, config):
    import asyncio

    from pydantic import BaseModel

    from harness.config import ModelSpec
    from harness.models import Role
    from harness.research.tools import install, uninstall
    from harness.subscription import plan_role

    # Minimal response schema for the research role.
    class Out(BaseModel):
        answer: str

    seen: list = []

    # Stand-in Anthropic reply: answers search side requests, records offered tools,
    # calls WebSearch once, then answers.
    def answer(body, n):
        tools = body.get("tools") or []
        names = [t.get("name") for t in tools]
        if any(str(t.get("type") or "").startswith("web_search") for t in tools):
            return {"text": "Haskap (https://example.org/haskap) is a berry."}
        seen.append(names)
        if "WebSearch" in names and not _acted(body):
            return {"tool": "WebSearch", "input": {"query": "haskap berry"}}
        return {"structured": {"answer": "https://example.org/haskap"}}

    claude.reply = answer
    setup, policy = _policy_setup(tmp_path / "run", {"search_limit": 5},
                                  _ready("claude-code", "chatgpt"))
    handle = install(setup)
    cfg = config.model_copy(update={"repo_path": tmp_path, "runs_root": tmp_path / "runs"})
    try:
        out, _ = asyncio.run(plan_role.run_role_on_plan(
            role=Role.RND_COMPARE, spec=ModelSpec(model="anthropic/claude-sonnet-5",
                                                  api_key_env="ANTHROPIC_API_KEY"),
            message="research it", response_schema=Out, config=cfg,
            config_path=Path(__file__).resolve().parents[2] / "config/pipeline.yaml",
            provider="claude-code", research=handle))
    finally:
        uninstall(handle)
    assert out is not None and out.answer
    # The model had Claude Code's WebSearch and Haskap's fetch_url, not
    # Haskap's web_search beside it.
    assert "WebSearch" in seen[0] and "mcp__haskap__fetch_url" in seen[0]
    assert "mcp__haskap__web_search" not in seen[0]
    rows = [json.loads(x) for x in (tmp_path / "run" / "research.jsonl").read_text().splitlines()]
    [row] = [r for r in rows if r["kind"] == "search"]
    assert (row["via"], row["connection"], row["engine"], row["billing"]) == (
        "own", "claude-code", "claude-websearch", "included")
    assert row["query"] == "haskap berry" and row["result_count"] == 1
    assert policy.counter.used == 1


# Checks that a selected search connection runs a helper turn with WebSearch alone and a
# one-search instruction, recorded as a helper search with usage.
@pytest.mark.usefixtures("web_search_on")
@needs_claude_code()
def test_a_selected_search_connection_runs_a_bounded_helper_turn_with_its_search_tool_only(
        claude, tmp_path):
    from harness.research.tools import HaskapWebSearchAction, WebSearchExecutor

    requests: list = []

    # Stand-in Anthropic reply: answers search side requests, records each request's
    # tools and system prompt, calls WebSearch once, then answers.
    def answer(body, n):
        tools = body.get("tools") or []
        if any(str(t.get("type") or "").startswith("web_search") for t in tools):
            return {"text": "Haskap (https://example.org/haskap) is a berry."}
        requests.append({"tools": [t.get("name") for t in tools],
                         "system": json.dumps(body.get("system"))})
        if not _acted(body):
            return {"tool": "WebSearch", "input": {"query": "haskap berry"}}
        return {"text": "1. Haskap https://example.org/haskap"}

    claude.reply = answer
    # A Kimi Platform researcher, Claude selected as the search connection.
    setup, _policy = _policy_setup(tmp_path, {"search_connection": "claude-code"},
                                  _ready("claude-code", "kimi"))
    setup.connection = "kimi"
    out = WebSearchExecutor(setup)(HaskapWebSearchAction(query="haskap berry"))
    assert not out.is_error, out.text
    # The helper turn had the search tool alone: no Haskap tool, nothing else
    # (beside Claude Code's inert deferred-tool placeholder, which it refuses itself).
    from harness.subscription import claude_placeholder

    assert requests and all([t for t in r["tools"] if t != claude_placeholder.NAME]
                            == ["WebSearch"] for r in requests)
    assert "one web search" in requests[0]["system"]
    rows = [json.loads(x) for x in (tmp_path / "research.jsonl").read_text().splitlines()]
    [row] = rows
    assert (row["via"], row["connection"], row["result_count"]) == ("helper", "claude-code", 1)
    assert row["citations"] == ["https://example.org/haskap"]
    assert row["usage"]["confirmed"] and row["usage"]["requests"] >= 2
