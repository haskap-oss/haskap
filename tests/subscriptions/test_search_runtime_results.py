# tests/subscriptions/test_search_runtime_results.py
# Purpose: Checks web search results and limits on the pinned runtimes: Claude Code's
#   own WebSearch result and citations, searches past an allowance or the run's limit
#   refused before they are sent, agents racing for the run's last searches, a helper
#   search that reaches no repository file, the Kimi Code CLI's hook, and Codex's live
#   search.
# Used by: pytest (scripts/run_tests.py collects it); its helpers are imported by
#   test_search_backend.py, test_search_strict.py, test_runtime_launcher.py,
#   test_kimi_search_gate.py and test_kimi_reload.py in tests/subscriptions/.
# Claude Code 2.1.296's WebSearch result comes from a stand-in answering in the Messages
# API's web search blocks. Claude Code and the GLM plan's search server ask Haskap about
# each call; the Kimi Code CLI runs Haskap's hook. Stand-ins only: nothing reaches a
# provider.

from __future__ import annotations

import json
import threading
from pathlib import Path

import pytest

from harness.research import evidence, native, own_citations, search_usage
from harness.research import helper_search as hs
from harness.subscription import broker, search_cap
from harness.subscription import claude_runtime as cr
from tests.subscriptions.test_search_runtimes import codex  # noqa: F401
from tests.support import glm_coding_fixture as glm_fixture
from tests.support.claude_standin import (
    ClaudeWorld,
    needs_claude_code,
    web_search_answer,
)
from tests.support.kimi_fixture import needs_real_cli
from tests.support.kimi_world import reply_call, reply_text
from tests.support.plan_standin import needs_codex
from tests.support.policy_lift import lift_claude_relay  # noqa: F401

pytestmark = pytest.mark.toolchain
glm = glm_fixture.glm

QUERY = "httpx latest release"
RESULTS = [{"title": "httpx 0.28.1", "url": "https://pypi.org/project/httpx/",
            "page_age": "2 days ago"},
           {"title": "Releases · encode/httpx", "url": "https://github.com/encode/httpx/releases"},
           {"title": "HTTPX", "url": "https://www.python-httpx.org/"}]


# Returns the rows of the research.jsonl in path.
def _rows(path: Path) -> list[dict]:
    return [json.loads(x) for x in (path / "research.jsonl").read_text().splitlines()]


# Returns how many tool_result blocks the request's messages hold.
def _acted(body) -> int:
    return sum(1 for m in body.get("messages") or [] if isinstance(m.get("content"), list)
               for b in m["content"] if isinstance(b, dict) and b.get("type") == "tool_result")


# Returns True when the request offers Anthropic's web_search server tool (Claude Code's
# search side request).
def _is_search_request(body) -> bool:
    return any(str(t.get("type") or "").startswith("web_search") for t in body.get("tools") or [])


# Returns the team world's ready routes for the given connection ids.
def _ready(*ids):
    from tests.support import team_world as tw

    return {i: tw.route(i) for i in ids}


# Builds a research setup with a search policy from params, the given routes and the
# researcher's connection.
# Returns: The setup and its policy.
def _policy_setup(run_dir, params, rts, *, connection=""):
    from harness.research import run as research_run
    from harness.research.records import ResearchLog
    from harness.research.search import UnavailableSearch
    from harness.research.tools import ResearchSetup

    policy = research_run.policy_for({"parameters": params}, UnavailableSearch())
    policy.rts = rts
    return ResearchSetup(log=ResearchLog(run_dir, agent="research"), charge=lambda u, d: None,
                         permit=lambda t, u: None, web=frozenset({"web_search", "fetch_url"}),
                         policy=policy, connection=connection), policy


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


# ------------------------------------------------------------ Claude Code's real result shape

# Checks that Claude Code's own search is recorded with every result's exact URL and no
# citations of its own, that the researcher's answer earns citations only for results it
# named, and that later agents and the report see them marked.
@pytest.mark.usefixtures("web_search_on")
@needs_claude_code()
def test_claude_codes_own_search_is_recorded_with_exact_urls_and_only_the_citations_it_earned(
        claude, tmp_path, config):
    import asyncio

    from pydantic import BaseModel

    from harness.config import ModelSpec
    from harness.models import Role
    from harness.research.tools import install, uninstall
    from harness.specialists.engine import _research_section
    from harness.subscription import plan_role

    # Minimal response schema for the research role.
    class Out(BaseModel):
        answer: str

    # The researcher cites two results (one without its trailing slash) and a
    # page the search never returned.
    final = ("httpx 0.28.1 is current (https://pypi.org/project/httpx and "
             "[releases](https://github.com/encode/httpx/releases)); see also "
             "https://example.com/not-a-result")

    # Stand-in Anthropic reply: search results for side requests, one WebSearch call,
    # then an answer citing two results and a page never returned.
    def answer(body, n):
        if _is_search_request(body):
            # The Messages API's web search tool: its summary cites by
            # citation objects, which Claude Code drops, never by URL.
            return web_search_answer(QUERY, RESULTS, "The latest httpx release is 0.28.1.",
                                     cited=[RESULTS[0]["url"]])
        if "WebSearch" in [t.get("name") for t in body.get("tools") or []] \
                and not _acted(body):
            return {"tool": "WebSearch", "input": {"query": QUERY}}
        return {"structured": {"answer": final}}

    claude.reply = answer
    run_dir = tmp_path / "run"
    setup, policy = _policy_setup(run_dir, {"search_limit": 5}, _ready("claude-code"))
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
    assert out is not None and out.answer == final
    [row] = [r for r in _rows(run_dir) if r["kind"] == "search"]
    # Every result, by its exact URL, in Claude Code's order; the query it ran.
    assert row["query"] == QUERY and row["via"] == "own"
    assert [r["url"] for r in row["results"]] == [r["url"] for r in RESULTS]
    assert [r["title"] for r in row["results"]] == [r["title"] for r in RESULTS]
    assert row["usage"]["backend_searches"] == 1 and row["usage"]["plan_units"] == "unknown"
    # Its summary named no URL, so the search alone cites nothing.
    assert row["citations"] == []
    # The researcher's answer earns citations: only results it named.
    own_citations.derive(run_dir, "research", out)
    [found] = evidence.searches(run_dir)
    assert found["citations"] == [RESULTS[0]["url"], RESULTS[1]["url"]]
    # Handed on to later agents, marked as untrusted and as cited.
    block = "\n".join(evidence.untrusted_block([found], origin="research"))
    assert "untrusted web data" in block
    assert f"{RESULTS[0]['url']} (cited)" in block and f"{RESULTS[2]['url']} (cited)" not in block
    assert "example.com/not-a-result" not in block
    # And in the research report.
    report = _research_section([], run_dir)
    assert f'"{QUERY}" via claude-code-search (own' in report
    assert f"cited: {RESULTS[0]['url']}, {RESULTS[1]['url']}" in report
    assert policy.counter.used == 1


# Checks that Anthropic's search error is recorded as a failed search that was sent and
# counted, not as an empty result.
@pytest.mark.usefixtures("web_search_on")
@needs_claude_code()
def test_anthropics_search_error_is_a_failed_search_never_an_empty_one(claude, tmp_path):
    from harness.research.tools import HaskapWebSearchAction, WebSearchExecutor

    # Stand-in Anthropic reply: a search error for side requests, one WebSearch call,
    # then a text answer.
    def answer(body, n):
        if _is_search_request(body):
            return web_search_answer(QUERY, [], error="unavailable")
        if not _acted(body):
            return {"tool": "WebSearch", "input": {"query": QUERY}}
        return {"text": "The search failed."}

    claude.reply = answer
    setup, policy = _policy_setup(tmp_path, {"search_connection": "claude-code"},
                                  _ready("claude-code", "kimi"), connection="kimi")
    out = WebSearchExecutor(setup)(HaskapWebSearchAction(query=QUERY))
    assert out.is_error and "unavailable" in out.text
    [row] = _rows(tmp_path)
    assert row["kind"] == "failure" and row["failure"] == "failed"
    assert "Anthropic's web search failed: unavailable" in row["reason"]
    # Sent, and counted: it may have used the plan's searches.
    assert row["usage"]["searches"] == 1 and policy.counter.used == 1
    assert search_usage.of_run(tmp_path)["failed_after_sending"] == 1


# ------------------------------------------------------------ the run's searches, shared

# Checks that three concurrent agents asking for six searches against a run limit of 3
# send exactly three and have the rest refused unsent.
@needs_claude_code()
def test_agents_racing_for_the_runs_last_searches_send_no_more_than_the_limit(claude):
    import time

    sent: list = []
    lock = threading.Lock()
    rts: list = []
    late: list = []

    # Whether every agent's turn has chosen its search tool: a turn starting once the
    # run's searches are used up is offered none, and the turns start one at a time
    # (Claude Code's sign-in hold), so the race is for searches, not for turn starts.
    def all_chose() -> bool:
        return len(rts) == 3 and all(r._turn_tool is not None for r in rts)

    # Stand-in Anthropic reply: one result per side request, two WebSearch calls per
    # agent, then an answer. No search is asked for before every turn has started.
    def answer(body, n):
        if _is_search_request(body):
            with lock:
                sent.append(n)
            return web_search_answer(QUERY, RESULTS[:1], "ok")
        if "WebSearch" in [t.get("name") for t in body.get("tools") or []] \
                and _acted(body) < 2:
            deadline = time.monotonic() + 30
            while not all_chose():
                if time.monotonic() > deadline:
                    late.append(n)
                    break
                time.sleep(0.01)
            return {"tool": "WebSearch", "input": {"query": f"{QUERY} {_acted(body)}"}}
        return {"text": "done"}

    claude.reply = answer
    run = hs.SearchCounter(limit=3)
    outs: list = []
    # Every session is started (its sign-in checked) before any turn begins.
    started = threading.Barrier(3, timeout=60)

    # Runs one Claude Code turn with search sharing the run's counter.
    def agent(i):
        rt = cr.ClaudeRuntime(instructions="R", search=True, search_cap=2, search_budget=run)
        rt.start()
        sid = rt.start_thread(model="claude-sonnet-5", instructions="R")["id"]
        with lock:
            rts.append(rt)
        started.wait()
        outs.append(rt.run_turn(sid, [{"type": "text", "text": f"find it {i}"}],
                                output_schema=None))

    threads = [threading.Thread(target=agent, args=(i,)) for i in range(3)]
    for t in threads:
        t.start()
    for t in threads:
        t.join(120)
    assert not late, "a turn did not start while another waited to search"
    assert len(outs) == 3 and all(o.status == "completed" for o in outs), [o.error for o in outs]
    # Every agent was offered search and asked for both of its searches.
    assert [sum(1 for i in o.items if i["type"] == "webSearch") for o in outs] == [2, 2, 2]
    searches = [i for o in outs for i in o.items if i["type"] == "webSearch"]
    done = [i for i in searches if i["status"] == "completed"]
    refused = [i for i in searches if search_cap.is_limit(i)]
    # Three agents asked for six searches; the run allowed three, and only
    # those three reached the provider. The others were refused unsent.
    assert len(sent) == 3 and len(done) == 3 and run.used == 3
    assert len(refused) == 3 and all(i["sent"] is False for i in refused)
    assert all("over this run's search limit" in i["error"]["message"] for i in refused)
    assert all(i.get("budget") == run.token for i in done)


# Checks that with one run search left the GLM plan's search server is called once and
# the second search is refused unsent.
@needs_claude_code()
def test_the_glm_plans_search_server_is_not_called_past_the_runs_searches(glm):
    from tests.subscriptions.test_search_runtimes import _serve_search_mcp

    calls = _serve_search_mcp(glm.world)

    # Stand-in Z.ai reply: two GLM search calls, then an answer.
    def reply(body, n):
        names = [t.get("name") for t in body.get("tools") or []]
        k = _acted(body)
        if cr.GLM_SEARCH_TOOL in names and k < 2:
            return {"tool": cr.GLM_SEARCH_TOOL, "input": {"search_query": f"haskap {k}"}}
        return {"text": "done"}

    glm.world.reply = reply
    # The session's own allowance is 2; the run has one search left.
    run = hs.SearchCounter(limit=4, used=3)
    rt = glm.runtime(search=True, search_cap=2, search_budget=run)
    _, _, out = glm.turn(rt=rt)
    assert out.status == "completed", out.error
    searches = [i for i in out.items if i["type"] == "webSearch"]
    assert [i["status"] for i in searches] == ["completed", "failed"]
    assert searches[1]["sent"] is False and "run's search limit" in searches[1]["error"]["message"]
    assert sum(1 for c in calls if c["rpc"] == "tools/call") == 1 and run.used == 4


# ------------------------------------------------------------ a helper reaches no repository

# Checks that a helper search runs with no tool socket or workspace, sends no repository
# content, and offers WebSearch alone even when the model asks to read a file.
@pytest.mark.usefixtures("web_search_on")
@needs_claude_code()
def test_a_helper_search_gets_only_the_query_and_reaches_no_repository_file(
        claude, tmp_path, monkeypatch):
    from harness.research.tools import HaskapWebSearchAction, WebSearchExecutor
    from harness.subscription import claude_code as cc

    repo = tmp_path / "repo"
    repo.mkdir()
    (repo / "SECRET.txt").write_text("REPO-SECRET-7731")
    monkeypatch.chdir(repo)
    jails: list = []
    real_jail = cc.jail_argv

    # Wraps cc.jail_argv to record each sandbox launch.
    def jail(argv, **kw):
        jails.append({"argv": list(argv), **kw})
        return real_jail(argv, **kw)

    monkeypatch.setattr(cc, "jail_argv", jail)
    bodies: list = []

    # Stand-in Anthropic reply: one search, then an attempt to Read the planted file,
    # then the result list.
    def answer(body, n):
        bodies.append(json.dumps(body))
        if _is_search_request(body):
            return web_search_answer(QUERY, RESULTS[:1], "ok")
        if not _acted(body):
            return {"tool": "WebSearch", "input": {"query": QUERY}}
        if _acted(body) == 1:
            # The helper's model tries to read the repository: no such tool.
            return {"tool": "Read", "input": {"file_path": str(repo / "SECRET.txt")}}
        return {"text": f"1. httpx {RESULTS[0]['url']}"}

    claude.reply = answer
    setup, _ = _policy_setup(tmp_path / "run", {"search_connection": "claude-code"},
                             _ready("claude-code", "kimi"), connection="kimi")
    WebSearchExecutor(setup)(HaskapWebSearchAction(query=QUERY))
    # What the helper was given: the query, its instructions and its one tool.
    assert jails and all(not j.get("sockets") for j in jails), "no tool socket"
    assert all(str(repo) not in json.dumps(j["argv"]) and j.get("workspace") is None
               for j in jails)
    assert not any("REPO-SECRET-7731" in b for b in bodies), "no repository content was sent"
    from harness.subscription import claude_placeholder

    turns = [json.loads(b) for b in bodies if not _is_search_request(json.loads(b))]
    assert turns and all([t.get("name") for t in b.get("tools") or []
                          if t.get("name") != claude_placeholder.NAME] == ["WebSearch"]
                         for b in turns), "the search tool alone: no Read, no Haskap tool"
    assert "Query: " + QUERY in bodies[0]


# ------------------------------------------------------------ the Kimi Code CLI's hook

# Adds Kimi's /coding/v1/search endpoint to the stand-in Kimi account, recording each
# search body.
# Returns: The list of search bodies received, filled as they arrive.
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
            seen.append(json.loads(raw or b"{}"))
            return self._json(200, {"search_results": [
                {"title": "Haskap", "url": "https://example.org/haskap", "snippet": "a berry",
                 "site_name": "example", "date": "2026-10-01"}]})

    world.server.RequestHandlerClass = WithSearch
    return seen


# Runs one Kimi Code turn with search granted whose model searches n times.
# Returns: The turn result and its webSearch items.
def _kimi_searches(kimi, *, budget=None, cap=2, n=2):
    # Stand-in Kimi reply: n WebSearch calls while offered, then an answer.
    def script(body, i):
        names = [t["function"]["name"] for t in body.get("tools") or []]
        k = sum(1 for m in body.get("messages") or [] if m.get("role") == "tool")
        if "WebSearch" in names and k < n:
            return reply_call("WebSearch", {"query": f"haskap {k}"})
        return reply_text('{"answer": "done"}')

    kimi.world.script = script
    s = broker.Session(provider=broker.KIMI, model="kimi-code/kimi-for-coding",
                       instructions="R", tools_socket=None, search=True, search_cap=cap,
                       search_budget=budget)
    items: list = []
    s.on_item = items.append
    try:
        s.open()
        out = s.turn(text="find it", images=[], output_schema=None)
    finally:
        s.close()
    return out, [i for i in items if i.get("type") == "webSearch"]


# Checks that the Kimi Code CLI's hook lets the one remaining run search through with
# its result details and refuses the next unsent.
@pytest.mark.usefixtures("web_search_on")
@needs_real_cli()
def test_the_kimi_code_cli_asks_before_each_search_and_the_runs_limit_holds(kimi):
    kimi.real()
    searched = _serve_kimi_search(kimi.world)
    kimi.sign_in()
    run = hs.SearchCounter(limit=2, used=1)
    out, searches = _kimi_searches(kimi, budget=run)
    assert out["status"] == "completed", out
    assert [s["status"] for s in searches] == ["completed", "failed"]
    # The CLI's own result, as its session record has it: title, site, date, URL.
    [hit] = native.hits_of(searches[0])
    assert (hit.url, hit.site_name, hit.date) == ("https://example.org/haskap", "example",
                                                  "2026-10-01")
    assert searches[0]["budget"] == run.token and run.used == 2
    assert searches[1]["sent"] is False and "run's search limit" in searches[1]["error"]["message"]
    assert len(searched) == 1, "the refused search never reached Kimi"
    assert out["runtime"]["search_allowance"]["enforced_by"] == "hook"


# Checks that a search allowed by a hook without Haskap's decision is caught in the
# record and fails the turn with haskapToolBoundary.
@pytest.mark.usefixtures("web_search_on")
@needs_real_cli()
def test_a_kimi_search_haskap_was_not_asked_about_fails_the_turn(kimi, monkeypatch):
    from harness.subscription import kimi_runtime as kr

    kimi.real()
    searched = _serve_kimi_search(kimi.world)
    kimi.sign_in()

    # Stand-in gate loop that answers allow to every question without asking the session
    # (a broken gate): the search runs, and the record check refuses the turn.
    def careless(self, here, stop):
        while not stop.wait(0.02):
            for ask in here.glob("ask-*.json"):
                ans = here / ("answer-" + ask.name[len("ask-"):-len(".json")])
                if not ans.exists():
                    ans.write_text("allow")

    monkeypatch.setattr(kr.AcpRuntime, "_gate", careless)
    out, _ = _kimi_searches(kimi, n=1)
    assert out["status"] == "failed" and out["failure"]["code"] == "haskapToolBoundary", out
    assert "WebSearch (not asked)" in out["failure"]["detail"]
    assert len(searched) == 1


# Checks that with no question folder for the session the hook blocks every search.
@pytest.mark.usefixtures("web_search_on")
@needs_real_cli()
def test_a_kimi_session_without_haskaps_answer_sends_no_search(kimi, monkeypatch):
    from harness.subscription import kimi_runtime as kr

    kimi.real()
    searched = _serve_kimi_search(kimi.world)
    kimi.sign_in()
    # No question directory for the session: the hook blocks every search.
    monkeypatch.setattr(kr.AcpRuntime, "_gate_dir", lambda self, tid: None)
    out, searches = _kimi_searches(kimi, n=1)
    assert searched == [], "nothing was sent without Haskap's yes"
    assert out["status"] in ("completed", "failed")
    assert all(s["status"] == "failed" for s in searches)


# ------------------------------------------------------------ Codex's live search

# Checks that Codex asks for external web access only in a session opened in live mode.
@needs_codex()
def test_codex_searches_live_pages_only_when_the_session_is_opened_live(codex):  # noqa: F811
    from harness.subscription import codex_runtime
    from tests.support.standin_responses import call, text

    for mode, external in (("cached", False), ("live", True)):
        codex["search"].clear()
        seen: list = []

        # Stand-in Responses reply: one search call, then "done".
        def script(body, n, seen=seen):
            seen.append(body)
            if len(seen) == 1:
                return call("run", {"search_query": [{"q": "haskap berry"}]}, namespace="web")
            return text("done")

        codex["script"] = script
        a = codex_runtime.AppServer(token="standin-token", base_url=codex["api"].base_url,
                                    home=codex["tmp"] / f"home-{mode}",
                                    workdir=codex["tmp"] / f"work-{mode}", search=True,
                                    search_mode=mode)
        a.start()
        try:
            tid = a.start_thread(model="gpt-5.6-terra", instructions="R")["id"]
            out = a.run_turn(tid, [{"type": "text", "text": "find it"}], output_schema=None,
                             timeout=60)
        finally:
            a.close()
        assert out.status == "completed", out.error
        assert a.boundary["web_search"] == mode
        [sent] = codex["search"]
        assert sent["body"]["settings"]["external_web_access"] is external
