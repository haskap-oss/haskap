# tests/subscriptions/test_codex_search_refusal.py
# Purpose: Checks how a ChatGPT plan's search refused by OpenAI for its sign-in is
#   recorded and kept, on the pinned Codex against local stand-ins.
# Used by: pytest (scripts/run_tests.py collects it).
# Codex 0.171 starts its webSearch item, the standalone search request is refused (http
# 401 Unauthorized ... rejected_by_hardened_oauth_boundary), and Codex completes the item
# with no results, the reason given only to the model as the call's output, which it keeps
# in the thread's record (codex_runtime.AppServer._settle). (Codex 0.160 wrote it to stderr
# and never completed the item.) Haskap must record that as a refused search with the
# provider's reason and what the turn used, keep the route unavailable until the runtime's
# version changes or the person chooses Check again, and never call it "no search" or an
# empty success. Nothing leaves 127.0.0.1: Codex talks to the Responses stand-in, whose
# /alpha/search answers as the test sets.

from __future__ import annotations

import json
import urllib.request

import pytest

from harness.research import refusals, routes
from harness.research.tools import HaskapWebSearchAction, WebSearchExecutor
from tests.support.plan_standin import needs_codex
from tests.support.standin_openai_auth import OpenAIAuth
from tests.support.standin_responses import Responses, call, text

pytestmark = [pytest.mark.toolchain]

# The provider's generic error, as the live check saw it (no account data).
REFUSAL = {"error": {"message": "This ChatPass credential is not authorized for the requested "
                                "operation.", "type": "rejected_by_hardened_oauth_boundary",
                     "code": "hardened_oauth_rule_missing", "param": None}}
LIMIT = {"error": {"message": "Too many requests", "type": "rate_limit_exceeded"}}
FOUND = {"output": "Haskap https://example.org/haskap",
         "results": [{"title": "Haskap", "url": "https://example.org/haskap",
                      "snippet": "a berry"}]}


# Function-scoped fixture: a signed-in ChatGPT plan on the stand-in, whose /alpha/search
# answers state["search"] (status, body) and records each path in state["sent"].
# Returns: The state dict, with tmp set (yielded); the stand-ins are closed afterwards.
@pytest.fixture
def plan(tmp_path, monkeypatch):
    from harness.subscription import openai_signin

    auth = OpenAIAuth()
    state = {"search": (200, FOUND), "sent": []}

    # Stand-in Responses reply: one search call when the web tool is offered, a
    # structured answer when a schema is set, otherwise a text result.
    def script(body, n):
        tools = [t.get("name") for it in body.get("input", [])
                 if it.get("type") == "additional_tools" for t in it["tools"]]
        acted = any(it.get("type") == "function_call_output" for it in body.get("input", []))
        if "web" in tools and not acted and not any(
                it.get("type") == "function_call" for it in body.get("input", [])):
            return call("run", {"search_query": [{"q": "haskap berry"}]}, namespace="web")
        if ((body.get("text") or {}).get("format") or {}).get("schema"):
            return text(json.dumps({"answer": "from the repository"}))
        return text("1. Haskap https://example.org/haskap a berry")

    api = Responses(script)
    base = api.server.RequestHandlerClass

    # Request handler that answers /alpha/search from state and passes every other POST
    # to the stand-in.
    class WithSearch(base):
        # Answers one POST: the scripted search answer, or the stand-in's own handling.
        def do_POST(self):
            if "/alpha/search" not in self.path:
                return super().do_POST()
            self.rfile.read(int(self.headers.get("Content-Length") or 0))
            state["sent"].append(self.path)
            code, body = state["search"]
            data = json.dumps(body).encode()
            self.send_response(code)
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


# Builds a research setup for a Kimi Platform researcher whose search goes through the
# selected connection in params (a helper turn).
# Returns: The setup and the routes it sees.
def _researcher(tmp_path, params):
    from harness.research import run as research_run
    from harness.research.records import ResearchLog
    from harness.research.search import UnavailableSearch
    from harness.research.tools import ResearchSetup
    from tests.support import team_world as tw

    rts = {i: tw.route(i) for i in ("chatgpt", "kimi", "claude-code")}
    policy = research_run.policy_for({"parameters": params}, UnavailableSearch())
    policy.rts = rts
    setup = ResearchSetup(log=ResearchLog(tmp_path, agent="research"), charge=lambda u, d: None,
                          permit=lambda t, u: None, web=frozenset({"web_search", "fetch_url"}),
                          policy=policy, connection="kimi")
    return setup, rts


# Returns the rows of the research.jsonl in tmp_path.
def _rows(tmp_path):
    return [json.loads(x) for x in (tmp_path / "research.jsonl").read_text().splitlines()]


# Checks that a refused helper search is recorded as refused with OpenAI's reason, the
# Codex version and the turn's usage, no secret or invented text, and that the route
# then stays refused and the next search sends nothing.
@pytest.mark.usefixtures("web_search_on")
@needs_codex()
def test_a_search_codex_started_and_openai_refused_is_recorded_as_refused_with_its_usage(plan):
    from harness.subscription import codex_runtime

    plan["search"] = (401, REFUSAL)
    setup, rts = _researcher(plan["tmp"], {"search_connection": "chatgpt"})
    out = WebSearchExecutor(setup)(HaskapWebSearchAction(query="haskap berry", limit=3))
    assert out.is_error and "OpenAI refused search" in out.text
    assert plan["sent"], "Codex sent the search; the provider refused it"
    [row] = _rows(plan["tmp"])
    assert row["kind"] == "failure" and row["failure"] == "refused" and row["refused"] is True
    assert row["connection"] == "chatgpt" and row["via"] == "helper"
    # The provider's own reason, from Codex's stderr: no token, no model text.
    assert "rejected_by_hardened_oauth_boundary" in row["reason"]
    assert "not authorized for the requested operation" in row["reason"]
    assert f"on Codex {codex_runtime.version()}" in row["reason"]
    assert "standin-token" not in json.dumps(row) and "Bearer" not in row["reason"]
    assert "ran no search" not in row["reason"]
    assert "example.org" not in json.dumps(row), "nothing invented from the model's text"
    # What the helper turn used, as Codex reported it.
    assert row["usage"]["confirmed"] is True and row["usage"]["requests"] == 2
    assert row["usage"]["input_tokens"] > 0 and row["usage"]["plan_units"] == "unknown"
    # Kept: the route is unavailable, with the reason, and the next search
    # sends nothing.
    entry = refusals.current("chatgpt")
    assert entry["runtime"] == "Codex" and entry["runtime_version"] == codex_runtime.version()
    r = routes.route_for("chatgpt", rts)
    assert r.status == routes.REFUSED and not r.selectable and r.view()["check_again"]
    assert r.reason.startswith("OpenAI refused search for this ChatGPT sign-in on Codex")
    sent = len(plan["sent"])
    again = WebSearchExecutor(setup)(HaskapWebSearchAction(query="haskap berry"))
    assert again.is_error and len(plan["sent"]) == sent
    assert _rows(plan["tmp"])[-1]["failure"] == "refused"


# Checks that an HTTP 429 on the search is recorded as quota and does not keep the route
# refused.
@pytest.mark.usefixtures("web_search_on")
@needs_codex()
def test_a_search_codex_started_and_the_provider_rate_limited_is_quota_and_not_kept(plan):
    plan["search"] = (429, LIMIT)
    setup, rts = _researcher(plan["tmp"], {"search_connection": "chatgpt"})
    out = WebSearchExecutor(setup)(HaskapWebSearchAction(query="haskap berry"))
    assert out.is_error
    [row] = _rows(plan["tmp"])
    assert row["failure"] == "quota" and "429" in row["reason"]
    assert row["usage"]["requests"] == 2
    assert refusals.current("chatgpt") is None
    assert routes.route_for("chatgpt", rts).status == routes.AVAILABLE


# Checks that a completed search is recorded with its result and citation.
@pytest.mark.usefixtures("web_search_on")
@needs_codex()
def test_a_search_codex_completed_is_a_search_with_its_results(plan):
    setup, _rts = _researcher(plan["tmp"], {"search_connection": "chatgpt"})
    out = WebSearchExecutor(setup)(HaskapWebSearchAction(query="haskap berry"))
    assert not out.is_error, out.text
    [row] = _rows(plan["tmp"])
    assert row["kind"] == "search" and row["result_count"] == 1
    assert row["citations"] == ["https://example.org/haskap"]


# Checks that a search that ran and found nothing (no results in Codex's item, the
# provider's text given to the model) is a search, not a failure: Codex 0.171 reports it
# exactly as it reports a refused one, and only its record tells them apart.
@pytest.mark.usefixtures("web_search_on")
@needs_codex()
def test_a_search_that_ran_with_no_results_is_a_search_not_a_failure(plan):
    plan["search"] = (200, {"output": "no pages matched"})
    setup, _rts = _researcher(plan["tmp"], {"search_connection": "chatgpt"})
    out = WebSearchExecutor(setup)(HaskapWebSearchAction(query="haskap berry"))
    assert not out.is_error, out.text
    [row] = _rows(plan["tmp"])
    assert row["kind"] == "search"
    assert refusals.current("chatgpt") is None


# Checks that a search that failed for another reason (a server error) is recorded as
# failed, not refused and not an empty success, and does not keep the route refused.
@pytest.mark.usefixtures("web_search_on")
@needs_codex()
def test_a_search_codex_completed_empty_after_a_server_error_is_failed(plan):
    plan["search"] = (500, {"error": {"message": "upstream broke", "type": "server_error"}})
    setup, rts = _researcher(plan["tmp"], {"search_connection": "chatgpt"})
    out = WebSearchExecutor(setup)(HaskapWebSearchAction(query="haskap berry"))
    assert out.is_error
    [row] = _rows(plan["tmp"])
    assert row["kind"] == "failure" and row["failure"] == "failed" and "500" in row["reason"]
    assert refusals.current("chatgpt") is None
    assert routes.route_for("chatgpt", rts).status == routes.AVAILABLE


# Checks that Check again sends one search, keeps the provider's own words as a check
# while refused, and clears the refusal once a search goes through.
@pytest.mark.usefixtures("web_search_on")
@needs_codex()
def test_check_again_is_one_search_that_clears_or_keeps_the_refusal(plan):
    plan["search"] = (401, REFUSAL)
    refusals.record("chatgpt", "http 401 Unauthorized: earlier")
    from tests.support import team_world as tw

    rts = {i: tw.route(i) for i in ("chatgpt",)}
    assert routes.route_for("chatgpt", rts).status == routes.REFUSED
    out = refusals.check_again("chatgpt", rts=rts)
    assert out["outcome"] == "refused" and len(plan["sent"]) == 1
    assert "rejected_by_hardened_oauth_boundary" in refusals.current("chatgpt")["reason"]
    # Kept as the person's check, not as a run's search.
    assert refusals.current("chatgpt")["source"] == "check"
    # The provider's own words are kept, never the sentence shown about them.
    assert not refusals.current("chatgpt")["reason"].startswith("OpenAI refused")
    plan["search"] = (200, FOUND)
    out = refusals.check_again("chatgpt", rts=rts)
    assert out["ok"] and out["outcome"] == "searched" and len(plan["sent"]) == 2
    assert refusals.current("chatgpt") is None
    assert routes.route_for("chatgpt", rts).status == routes.AVAILABLE


# Runs a research role on the ChatGPT plan itself, whose own Codex searches, with the
# given search parameters.
# Returns: The role's result and conversation.
# Errors: plan_role.SearchPaused through the role when required search is refused.
def _own_search_call(plan, params, config):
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

    setup, _rts = _researcher(plan["tmp"] / "run", params)
    setup.connection = "chatgpt"
    handle = install(setup)
    cfg = config.model_copy(update={"repo_path": plan["tmp"], "runs_root": plan["tmp"] / "runs"})
    try:
        return asyncio.run(plan_role.run_role_on_plan(
            role=Role.RND_COMPARE, spec=ModelSpec(model="openai/gpt-6-luna",
                                                  api_key_env="OPENAI_API_KEY"),
            message="research it", response_schema=Out, config=cfg,
            config_path=Path(__file__).resolve().parents[2] / "config/pipeline.yaml",
            provider="openai", research=handle))
    finally:
        uninstall(handle)


# Checks that a required search refused on the role's own runtime pauses for the person
# with the connections that can search now, and does not move the chain.
@pytest.mark.usefixtures("web_search_on")
@needs_codex()
def test_required_search_refused_on_the_roles_own_runtime_pauses_for_the_person(plan, config):
    from harness.subscription import plan_role

    plan["search"] = (401, REFUSAL)
    with pytest.raises(plan_role.SearchPaused) as got:
        _own_search_call(plan, {"search_required": True}, config)
    stop = got.value
    extra = stop.checkpoint_extra()
    assert extra["reason"] == "search" and extra["search"]["connection"] == "chatgpt"
    assert "OpenAI refused search" in extra["search"]["reason"]
    # The choices it offers: the connections that can search now, none taken.
    # (subscriptions first; the paid search only as a choice, said to be paid).
    alts = extra["search"]["alternatives"]
    assert [(a["connection"], a["billing"]) for a in alts] == [("claude-code", "included"),
                                                               ("kimi", "api")]
    # Not a reason to move along the chain: the person decides.
    from harness.agents import sdk_stages

    assert sdk_stages._cause_of_exception(stop, [], None) is None
    rows = _rows(plan["tmp"] / "run")
    assert [r["failure"] for r in rows if r["kind"] == "failure"] == ["refused"]
    assert rows[0]["via"] == "own" and rows[0]["usage"]["confirmed"] is True
    assert routes.route_for("chatgpt", {"chatgpt": _ready_route()}).status == routes.REFUSED


# Checks that a refused optional search is recorded and kept while the role still
# answers from the repository.
@pytest.mark.usefixtures("web_search_on")
@needs_codex()
def test_search_refused_on_the_roles_own_runtime_when_not_required_is_said_and_work_goes_on(
        plan, config):
    plan["search"] = (401, REFUSAL)
    out, _conv = _own_search_call(plan, {}, config)
    assert out is not None and out.answer == "from the repository"
    [row] = [r for r in _rows(plan["tmp"] / "run") if r["kind"] == "failure"]
    assert row["failure"] == "refused" and "OpenAI refused search" in row["reason"]
    assert refusals.current("chatgpt") is not None


# Returns the team world's ready chatgpt route.
def _ready_route():
    from tests.support import team_world as tw

    return tw.route("chatgpt")
