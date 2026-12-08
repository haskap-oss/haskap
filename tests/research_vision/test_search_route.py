# tests/research_vision/test_search_route.py
# Purpose: Checks web search routing and limits: agents searching at once never pass the
#   limit together; provider refusals per sign-in and runtime version; the sign-in's words;
#   Automatic never falls back to paid search; Claude Code's own searches.
# Used by: pytest (scripts/run_tests.py collects it).
#
# Stand-ins only: nothing leaves the machine. The pinned runtimes are tested in
# tests/subscriptions/test_search_runtime_results.py.

from __future__ import annotations

import threading

from harness.providers.search import helper_search as hs
from harness.providers.search import refusals, routes
from harness.subscription import search_cap
from tests.research_vision.test_search_routes import (
    ITEM,
    rts_of,
)

ANSWER = {"status": "completed", "usage": {"inputTokens": 50, "outputTokens": 9},
          "requests": 2, "text": "1. Haskap https://example.org/haskap"}


# ------------------------------------------------------------------ one run limit, shared

# 32 searches started at once from eight sessions take exactly the run's five, and every
# stopped session says it was the run's limit.
def test_agents_searching_at_once_never_pass_the_runs_limit_together():
    counter = hs.SearchCounter(limit=5)
    sessions = [search_cap.Allowance(None, counter) for _ in range(8)]
    go = threading.Barrier(8 * 4)
    got: list[bool] = []
    lock = threading.Lock()

    # Waits at the barrier, then starts one search and records whether it was allowed.
    def search(a, i):
        go.wait()
        ok = a.start(f"call-{id(a)}-{i}")
        with lock:
            got.append(ok)

    threads = [threading.Thread(target=search, args=(a, i)) for a in sessions for i in range(4)]
    for t in threads:
        t.start()
    for t in threads:
        t.join()
    assert got.count(True) == 5 and counter.used == 5 and counter.left == 0
    # Each refusal says it was the run's searches, not the session's own cap.
    stopped = [a for a in sessions if a.stopped]
    assert stopped and all(a.why == "run" for a in stopped)
    assert sum(len(a.taken) for a in sessions) == 5


# ------------------------------------------------------------------ paid search (stand-in)


# ------------------------------------------------------------------ provider refusals

# A refusal applies to the sign-in and runtime version it was recorded for; another
# account or a new version is available, and a confirmed search is confirmed for that
# sign-in only.
def test_a_refusal_is_kept_for_its_sign_in_and_runtime_version_only(monkeypatch, tmp_path):
    monkeypatch.setenv("XDG_STATE_HOME", str(tmp_path / "state"))
    who = {"id": "account-one"}
    monkeypatch.setattr(refusals, "signin_of", lambda c: who["id"])
    rts = rts_of(monkeypatch)
    assert routes.route_for("chatgpt", rts).status == routes.AVAILABLE
    # Offered by its runtime, never confirmed: not said to work.
    assert routes.route_for("chatgpt", rts).view()["confirmed"] is False
    refusals.record("chatgpt", "http 401 Unauthorized: not authorized for the requested operation")
    r = routes.route_for("chatgpt", rts)
    assert r.status == routes.REFUSED and "not authorized" in r.reason and r.view()["check_again"]
    # Another account, or the same one signed in again under another plan:
    # the refusal was for the earlier authorization only.
    who["id"] = "account-two"
    assert routes.route_for("chatgpt", rts).status == routes.AVAILABLE
    who["id"] = "account-one"
    assert routes.route_for("chatgpt", rts).status == routes.REFUSED
    # A new pinned runtime version: not assumed either.
    monkeypatch.setattr(refusals, "runtime_of", lambda c: ("Codex", "0.161.0"))
    assert routes.route_for("chatgpt", rts).status == routes.AVAILABLE
    # A search that went through: confirmed for this sign-in and version.
    refusals.confirm("chatgpt")
    assert routes.route_for("chatgpt", rts).view()["confirmed"] is True
    who["id"] = "account-three"
    assert routes.route_for("chatgpt", rts).view()["confirmed"] is False


# signin_of gives a 16-character identity that changes with the plan, and nothing when
# not connected.
def test_signin_of_names_the_account_and_plan_and_never_a_secret(monkeypatch):
    from harness.subscription import store

    monkeypatch.setattr(store, "public", lambda p: {
        "connected": True, "email": "a@example.org", "plan": "plus", "connected_at": 1.0})
    one = refusals.signin_of("chatgpt")
    monkeypatch.setattr(store, "public", lambda p: {
        "connected": True, "email": "a@example.org", "plan": "pro", "connected_at": 1.0})
    two = refusals.signin_of("chatgpt")
    assert one and two and one != two and len(one) == 16
    monkeypatch.setattr(store, "public", lambda p: {"connected": False})
    assert refusals.signin_of("chatgpt") == ""


# ------------------------------------------------------------------ cached and live (Codex)


# ------------------------------------------------------------------ provenance


# ------------------------------------------------------------------ the run's permissions


# ------------------------------------------------------------------ Automatic routing

# Automatic routing uses the agent's own subscription search, else a saved fallback,
# else (with none saved) the first subscription that can search (skipping refused or
# turned-off ones), and never paid search.
def test_automatic_uses_the_agents_own_search_then_a_subscription_and_never_paid(monkeypatch):
    from harness import providers
    from harness.providers import accounts

    rts = rts_of(monkeypatch)
    # Its own subscription searches: no helper turn for it.
    r = routes.resolve("glm-coding", rts=rts)
    assert (r.via, r.route.connection) == (routes.OWN, "glm-coding")
    # An API model: the first subscription that can search now serves it.
    r = routes.resolve("openai", paid_approved=True, cap_usd=9.0, rts=rts)
    assert (r.via, r.route.connection, r.route.billing) == (routes.HELPER, "chatgpt", "included")
    # One refused or turned off is passed over.
    refusals.record("chatgpt", "http 401 Unauthorized: not authorized")
    off = {**rts, "claude-code": accounts._off(providers.adapter("claude-code"))}
    r = routes.resolve("openai", rts=off)
    assert (r.via, r.route.connection) == (routes.HELPER, "kimi-code")
    # A saved fallback is used instead, and only for an agent that cannot search.
    r = routes.resolve("openai", rts=rts, default="glm-coding")
    assert r.route.connection == "glm-coding"
    # None left: refused, never the paid search, approved or not.
    bare = rts_of(monkeypatch, connected=("openai", "kimi"))
    r = routes.resolve("openai", paid_approved=True, cap_usd=9.0, rts=bare)
    assert not r.ok and r.route is None


# A Claude Code WebSearch that did not ask Haskap first is marked as breaking the
# session's boundary.
def test_a_claude_code_search_haskap_was_not_asked_about_is_outside_the_sessions_limits():
    from harness.subscription import claude_runtime as cr
    from harness.subscription.codex_runtime import TurnResult

    rt = cr.ClaudeRuntime(instructions="i", search=True, search_cap=2)
    st, out = cr._Turn(), TurnResult(turn_id="t", status="inProgress")
    rt._event({"type": "system", "subtype": "init", "tools": ["WebSearch"],
               "apiKeySource": "none", "mcp_servers": []}, st, out)
    rt._event({"type": "assistant", "message": {"id": "m1", "model": "x", "content": [
        {"type": "tool_use", "id": "tu1", "name": "WebSearch", "input": {"query": "q"}}]}},
        st, out)
    rt._event({"type": "user", "message": {"content": [
        {"type": "tool_result", "tool_use_id": "tu1", "content": ITEM["text"]}]}}, st, out)
    assert st.boundary_broken and "without asking Haskap" in st.boundary_detail
