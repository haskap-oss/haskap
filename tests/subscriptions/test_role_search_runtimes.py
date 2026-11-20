# tests/subscriptions/test_role_search_runtimes.py
# Purpose: Checks a builder's web search on its own runtime through the production plan
#   path, on the pinned Claude Code and Codex sandboxed against local stand-ins of
#   Anthropic and OpenAI.
# Used by: pytest (scripts/run_tests.py collects it).
# The builder's tools come from the real sdk_stages.run_traced_role (the run's kept
# permissions); its search is the runtime's own tool, within the run's limit, recorded
# with the builder's role. On Auto, a task that needs no search gets none. Nothing
# reaches a provider.

from __future__ import annotations

import asyncio
import json
from pathlib import Path

import pytest
from pydantic import BaseModel

from harness.agents import chain as chain_mod
from harness.agents import sdk_stages
from harness.config import ModelSpec, load_config
from harness.models import Role
from harness.research import run as research_run
from harness.research import search_policy as sp
from harness.research.search import UnavailableSearch
from harness.runtime import confine
from harness.runtime import search_settings as ss
from harness.subscription import openai_signin, plan_role
from harness.workflow import v4
from tests.support import team_world as tw
from tests.support.claude_standin import (
    ClaudeWorld,
    needs_claude_code,
    web_search_answer,
)
from tests.support.plan_standin import needs_codex
from tests.support.policy_lift import lift_claude_relay  # noqa: F401
from tests.support.standin_openai_auth import OpenAIAuth
from tests.support.standin_responses import Responses, call, text
from tests.support.team_world import CHATGPT, CLAUDE, CLAUDE2, CLAUDE_SUB, GPT, sel

ROOT = Path(__file__).resolve().parents[2]
CONFIG = ROOT / "config/pipeline.yaml"
pytestmark = [pytest.mark.toolchain,
              pytest.mark.skipif(confine.abi() < 1, reason="no Landlock on this kernel")]
SEARCH = {"search": {"use": True, "why": "A dependency compatibility question.",
                     "members": ["builder"]}}
NOT_NEEDED = {"search": {"use": False, "why": "Repository work only.", "members": []}}
QUERY = "httpx 0.28 python 3.13 compatibility"


# Minimal response schema for the builder.
class Out(BaseModel):
    answer: str


# Returns the run's research.jsonl rows, or [] when the file is missing.
def _rows(run_dir: Path) -> list[dict]:
    f = run_dir / "research.jsonl"
    return [json.loads(x) for x in f.read_text().splitlines()] if f.exists() else []


# Saves a team whose builder is on builder and builds the run's research for a focused
# change with the given planner search decision and a search limit of 5.
# Returns: The RunResearch for a scratch run folder.
def _research(monkeypatch, tmp, builder, planner):
    monkeypatch.setenv("XDG_CONFIG_HOME", str(tmp / "cfg"))
    monkeypatch.delenv(ss.ENV, raising=False)
    rts = tw.routes(monkeypatch)
    monkeypatch.setattr("harness.providers.chain.routes_now", lambda: rts)
    tw.save_team(rts, research=[sel(CLAUDE_SUB, CLAUDE)], builder=[builder])
    p = v4.build_parameters(tw.config())
    d = {"version": 4, "parameters": sp.attach({**p, "search_limit": 5},
                                               task_text="Make it work.", planner=planner)}
    pol = research_run.policy_for(d, UnavailableSearch("none"))
    pol.rts = rts
    run_dir = tmp / "run"
    run_dir.mkdir()
    return research_run.RunResearch(run_dir=run_dir, roles=research_run.web_tools_by_role(d),
                                    backend=UnavailableSearch("none"), policy=pol)


# Runs the builder through sdk_stages.run_traced_role with its chained call replaced by
# a plan call on provider and model.
# Returns: The role's result and conversation.
# Side effects: Replaces sdk_stages._chained_call for the call and restores it.
def _build(research, cfg, work, *, provider, model):
    # Plan-path stand-in for sdk_stages._chained_call: runs the builder on the plan.
    async def on_plan(**kw):
        return await plan_role.run_role_on_plan(
            role=Role.BUILDER, spec=ModelSpec(model=model, api_key_env="X_API_KEY"),
            message="Upgrade httpx where it is compatible.", response_schema=Out, config=cfg,
            config_path=CONFIG, workspace=work, provider=provider,
            research=kw.get("research"))

    # Runs the traced role with the research and current agent set, then resets them.
    async def go():
        tok = research_run.RESEARCH.set(research)
        atok = chain_mod.CURRENT_AGENT.set("builder-a")
        try:
            return await sdk_stages.run_traced_role(stage="build", tracer=None, ledger=None,
                                                   role=Role.BUILDER, message="m")
        finally:
            chain_mod.CURRENT_AGENT.reset(atok)
            research_run.RESEARCH.reset(tok)

    sdk_stages._chained_call, real = on_plan, sdk_stages._chained_call
    try:
        return asyncio.run(go())
    finally:
        sdk_stages._chained_call = real


# ------------------------------------------------------------------ Claude Code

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


# Runs the builder on Claude Code with the given planner decision.
# Returns: The result, the tool names offered per request, the search side requests and
# the run's research.
def _claude_builder(claude, tmp_path, monkeypatch, planner):
    offered: list = []
    searched: list = []

    # Stand-in Anthropic reply: answers search side requests, records offered tools,
    # calls WebSearch once when offered, then answers.
    def answer(body, n):
        tools = body.get("tools") or []
        if any(str(t.get("type") or "").startswith("web_search") for t in tools):
            searched.append(body)
            return web_search_answer(QUERY, [{"title": "httpx 0.28.1",
                                              "url": "https://pypi.org/project/httpx/"}],
                                     "httpx 0.28.1 supports Python 3.13.")
        names = [t.get("name") for t in tools]
        offered.append(names)
        acted = any(isinstance(m.get("content"), list) and any(
            isinstance(b, dict) and b.get("type") == "tool_result" for b in m["content"])
            for m in body.get("messages") or [])
        if "WebSearch" in names and not acted:
            return {"tool": "WebSearch", "input": {"query": QUERY}}
        return {"structured": {"answer": "done"}}

    claude.reply = answer
    r = _research(monkeypatch, tmp_path, sel(CLAUDE_SUB, CLAUDE2), planner)
    work = tmp_path / "work"
    work.mkdir()
    cfg = load_config(CONFIG).model_copy(update={"repo_path": tmp_path,
                                                 "runs_root": tmp_path / "runs"})
    out, _ = _build(r, cfg, work, provider="claude-code", model=CLAUDE2)
    return out, offered, searched, r


# Checks that a builder whose task needs search gets Claude Code's WebSearch and
# Haskap's fetch_url, searches once, and is recorded with its role against the run's
# limit.
@pytest.mark.usefixtures("web_search_on")
@needs_claude_code()
def test_a_builder_on_auto_searches_with_claude_codes_own_tool_when_the_task_needs_it(
        claude, tmp_path, monkeypatch):
    out, offered, searched, r = _claude_builder(claude, tmp_path, monkeypatch, SEARCH)
    assert out is not None and out.answer == "done"
    # Claude Code's WebSearch and Haskap's page reader; no Haskap web_search
    # beside the runtime's own, and no other tool was added for search.
    assert "WebSearch" in offered[0] and "mcp__haskap__fetch_url" in offered[0]
    assert "mcp__haskap__web_search" not in offered[0]
    assert len(searched) == 1
    [row] = [x for x in _rows(r.run_dir) if x["kind"] == "search"]
    assert (row["role"], row["via"], row["connection"], row["query"]) == (
        "builder", "own", "claude-code", QUERY)
    assert not row.get("independent")
    # One of the run's searches, from the same limit as every role's.
    assert r.policy.counter.used == 1 and r.policy.counter.limit == 5


# Checks that a builder whose task needs no search is offered no search or fetch tool.
@needs_claude_code()
def test_a_builder_on_auto_gets_no_search_when_the_task_does_not_need_it(
        claude, tmp_path, monkeypatch):
    # Search is on for every agent (no Auto now): the builder is offered Claude Code's own
    # WebSearch even when the planner said the task needs none; what it searched is counted.
    out, offered, searched, r = _claude_builder(claude, tmp_path, monkeypatch, NOT_NEEDED)
    assert out is not None
    assert offered and all("WebSearch" in o for o in offered)
    assert r.policy.counter.used == len(searched)


# ------------------------------------------------------------------ Codex

# Function-scoped fixture: stand-in OpenAI sign-in and Responses API whose /alpha/search
# answers one result and records each request body.
# Returns: The state dict with the replaceable script and the recorded searches
# (yielded); the stand-ins are closed afterwards.
@pytest.fixture
def codex(tmp_path, monkeypatch):
    auth = OpenAIAuth()
    state = {"script": lambda body, n: text('{"answer": "ok"}'), "search": []}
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
            state["search"].append(json.loads(raw or b"{}"))
            data = json.dumps({"output": "httpx https://pypi.org/project/httpx/",
                               "results": [{"title": "httpx", "snippet": "0.28.1",
                                            "url": "https://pypi.org/project/httpx/"}]}).encode()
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
    a = openai_signin.Attempt()
    import urllib.request

    urllib.request.urlopen(a.authorize_url, timeout=10).read()
    assert a.status == "done", a.message
    yield state
    api.close()
    auth.close()


# Returns every tool a Codex request offers, a namespace's tools as ns.name.
def _offered(body: dict) -> list[str]:
    names: list[str] = []

    # Adds the names of ts, prefixed by their namespace path.
    def walk(ts, pre=""):
        for t in ts:
            if t.get("type") == "namespace":
                walk(t.get("tools", []), pre + t["name"] + ".")
            else:
                names.append(pre + str(t.get("name") or t.get("type")))

    for it in body.get("input", []):
        if it.get("type") == "additional_tools":
            walk(it["tools"])
    walk(body.get("tools") or [])
    return names


# Checks that a builder on Codex gets web.run and fetch_url, searches once and is
# recorded when the task needs search, and gets no search tool when it does not.
@pytest.mark.usefixtures("web_search_on")
@needs_codex()
@pytest.mark.parametrize("planner", [SEARCH, NOT_NEEDED], ids=["search", "not-needed"])
def test_a_builder_on_auto_searches_with_codexs_own_tool_only_when_the_task_needs_it(
        codex, tmp_path, monkeypatch, planner):
    seen: list = []

    # Stand-in Responses reply: one search call first when search is needed, then the
    # answer.
    def script(body, n):
        seen.append(body)
        if len(seen) == 1 and planner is SEARCH:
            return call("run", {"search_query": [{"q": QUERY}]}, namespace="web")
        return text('{"answer": "done"}')

    codex["script"] = script
    r = _research(monkeypatch, tmp_path, sel(CHATGPT, GPT), planner)
    work = tmp_path / "work"
    work.mkdir()
    cfg = load_config(CONFIG).model_copy(update={"repo_path": tmp_path,
                                                 "runs_root": tmp_path / "runs"})
    out, _ = _build(r, cfg, work, provider="openai", model=GPT)
    assert out is not None and out.answer == "done"
    tools = _offered(seen[0])
    if planner is SEARCH:
        # Codex's own search (``web.run``) and Haskap's page reader; no
        # Haskap web_search beside it.
        assert "web.run" in tools and "mcp__haskap.fetch_url" in tools, tools
        assert "mcp__haskap.web_search" not in tools
        [sent] = codex["search"]
        assert sent["commands"]["search_query"] == [{"q": QUERY}]
        [row] = [x for x in _rows(r.run_dir) if x["kind"] == "search"]
        assert (row["role"], row["via"], row["connection"]) == ("builder", "own", "chatgpt")
        assert r.policy.counter.used == 1
    else:
        # Search is on for every agent (no Auto now): offered, and nothing sent unasked.
        assert "web.run" in tools and "mcp__haskap.fetch_url" in tools, tools
        assert codex["search"] == [] and r.policy.counter.used == 0
