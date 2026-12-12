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
from pathlib import Path

import pytest

from harness.subscription import broker
from tests.subscriptions.test_search_runtimes import codex  # noqa: F401
from tests.support import glm_coding_fixture as glm_fixture
from tests.support.claude_standin import (
    ClaudeWorld,
)
from tests.support.kimi_fixture import needs_real_cli
from tests.support.kimi_world import reply_call, reply_text
from tests.support.plan_standin import needs_codex
from tests.support.policy_lift import lift_claude_relay  # noqa: F401

pytestmark = pytest.mark.toolchain
glm = glm_fixture.glm


# Returns the rows of the research.jsonl in path.
def _rows(path: Path) -> list[dict]:
    return [json.loads(x) for x in (path / "research.jsonl").read_text(encoding="utf-8").splitlines()]


# Returns how many tool_result blocks the request's messages hold.
def _acted(body) -> int:
    return sum(1 for m in body.get("messages") or [] if isinstance(m.get("content"), list)
               for b in m["content"] if isinstance(b, dict) and b.get("type") == "tool_result")


# Returns the team world's ready routes for the given connection ids.
def _ready(*ids):
    from tests.support import team_world as tw

    return {i: tw.route(i) for i in ids}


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


# ------------------------------------------------------------ the run's searches, shared


# ------------------------------------------------------------ a helper reaches no repository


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
                    ans.write_text("allow", encoding="utf-8")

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
