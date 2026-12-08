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

import pytest

from tests.support import glm_coding_fixture as glm_fixture
from tests.support.claude_standin import ClaudeWorld
from tests.support.kimi_world import reply_call, reply_text
from tests.support.policy_lift import lift_claude_relay  # noqa: F401
from tests.support.standin_openai_auth import OpenAIAuth
from tests.support.standin_responses import Responses, text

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


# ------------------------------------------------------------------ GLM Coding Plan (Z.ai MCP)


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


# ------------------------------------------------------------------ through the plan path


# Returns the team world's ready routes for the given connection ids.
def _ready(*ids):
    from tests.support import team_world as tw

    return {i: tw.route(i) for i in ids}


