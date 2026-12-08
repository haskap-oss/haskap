# tests/subscriptions/test_usage_windows.py
# Purpose: Checks the subscription usage windows on the Model providers cards
#   (harness.providers.usage_windows): what the provider reported with a request Haskap
#   made anyway, and Haskap's own count of its requests, kept apart.
# Used by: pytest (scripts/run_tests.py collects it).
# Through the real pinned runtimes against the stand-ins: Claude Code reports its
# rate_limit_event from Anthropic's anthropic-ratelimit-unified-* answer headers
# (tests/support/claude_standin.py), and Codex its account/rateLimits/updated from the
# x-codex-* headers (tests/support/standin_responses.py). The card says what the
# provider reported, for the account it was reported for, with its reset time; Haskap's
# own count is separate and never the provider's; nothing extra is sent to read any of
# it; a connection whose provider reports nothing (the GLM Coding Plan) says so.

from __future__ import annotations

import time

import pytest

from harness.providers import usage_windows

# Claude sign-in through the page is the dormant path the provider rules keep
# Haskap from using, exercised against stand-ins only (docs/models/providers-policy.md).
from tests.support.policy_lift import lift_claude_relay  # noqa: F401

# ------------------------------------------------------------------ Claude, through the pinned Claude Code

# Function-scoped fixture: a stand-in Anthropic signed in through Claude Code with
# scratch state; cancels the sign-in and closes it afterwards.
@pytest.fixture
def claude(tmp_path, monkeypatch):
    from harness.subscription import claude_signin
    from tests.support.claude_standin import ClaudeWorld

    w = ClaudeWorld(tmp_path / "world")
    for k, v in w.env().items():
        monkeypatch.setenv(k, v)
    monkeypatch.setenv("XDG_STATE_HOME", str(tmp_path / "state"))
    monkeypatch.setenv("HASKAP_CLAUDE_CODE_HOME", str(tmp_path / "claude-code"))
    monkeypatch.setenv("HASKAP_LOCAL_ONLY", "1")
    view = claude_signin.start()
    claude_signin.submit(w.approve(view["url"]))
    assert claude_signin.account()["state"] == "connected"
    yield w
    claude_signin.cancel()
    w.close()


# Function-scoped fixture: points XDG_STATE_HOME at a scratch folder.
@pytest.fixture
def state(tmp_path, monkeypatch):
    monkeypatch.setenv("XDG_STATE_HOME", str(tmp_path / "state"))


# Checks that a reported reading is hidden once another account is signed in, while
# Haskap's own count stays with the connection.
def test_a_reading_is_shown_only_for_the_account_it_was_read_for(state, monkeypatch):
    from harness.subscription import claude_signin

    who = {"email": "a@example.com"}
    monkeypatch.setattr(claude_signin, "account", lambda: {"state": "connected", **who})
    usage_windows.note("claude-code", {"status": "allowed", "rateLimitType": "five_hour",
                                       "unifiedWindows": {"five_hour": {
                                           "utilization": 0.5,
                                           "resetsAt": time.time() + 600}}}, requests=2)
    assert usage_windows.reported("claude-code")["windows"][0]["used_percent"] == 50.0
    who["email"] = "b@example.com"
    rep = usage_windows.reported("claude-code")
    assert rep["source"] == "none" and rep["windows"] == [], "another account's reading is not shown"
    # Haskap's own count belongs to the connection on this computer, whoever is signed in.
    assert {w["id"]: w["requests"] for w in usage_windows.local_count("claude-code")["windows"]} \
        == {"5h": 2, "7d": 2}


# Checks that a reading whose reset has passed is marked stale.
def test_an_old_reading_or_a_passed_reset_is_marked_stale(state, monkeypatch):
    from harness.subscription import claude_signin

    monkeypatch.setattr(claude_signin, "account", lambda: {"state": "connected",
                                                           "email": "a@example.com"})
    t0 = time.time()
    usage_windows.note("claude-code", {"unifiedWindows": {"five_hour": {
        "utilization": 0.9, "resetsAt": t0 + 60}}}, at=t0)
    assert usage_windows.reported("claude-code", now=t0 + 30)["stale"] is False
    late = usage_windows.reported("claude-code", now=t0 + 120)
    assert late["stale"] and "reset_passed" in late["stale_reasons"]
    assert late["windows"][0]["reset_passed"] is True


# Checks over random turns that each route's 5-hour and 7-day windows hold exactly the
# requests noted inside them, tokens only where reported (the rest without_usage), with
# no route counting another's, and that the GLM Coding Plan reports nothing.
@pytest.mark.parametrize("seed", range(6))
def test_haskap_s_own_count_is_one_count_for_every_subscription_route(state, seed):
    import random

    rng = random.Random(seed)
    now = time.time()
    routes = ("claude-code", "chatgpt", "glm-coding", "kimi-code")
    noted = []
    for _ in range(rng.randint(1, 40)):
        route, age = rng.choice(routes), rng.uniform(0, 9 * 86400)
        n = rng.randint(0, 4)
        tin = rng.choice([None, rng.randint(0, 5000)])
        tout = None if tin is None else rng.randint(0, 900)
        usage_windows.note(route, None, requests=n, input_tokens=tin, output_tokens=tout,
                           at=now - age)
        if n:
            noted.append((route, age, n, tin, tout))
    for route in routes:
        for w in usage_windows.local_count(route, now=now)["windows"]:
            span = {"5h": 5 * 3600, "7d": 7 * 86400}[w["id"]]
            mine = [x for x in noted if x[0] == route and x[1] <= span]
            assert w["requests"] == sum(x[2] for x in mine), (route, w)
            assert w["without_usage"] == sum(x[2] for x in mine if x[3] is None), (route, w)
            assert w["input_tokens"] == sum(x[3] for x in mine if x[3] is not None)
            assert w["output_tokens"] == sum(x[4] for x in mine if x[4] is not None)
    # Z.ai's quota comes from a Refresh (harness.providers.quota_zai), never
    # with a request: the route's own sentence says so.
    uw = usage_windows.route_view("glm-coding", now=now)
    assert uw["reported"]["source"] == "none" and uw["reported"]["windows"] == []
    assert uw["reported"]["unknown"] == usage_windows.UNKNOWN["glm-coding"]


# ------------------------------------------------------------------ ChatGPT, through the pinned Codex


# Function-scoped fixture: stand-in OpenAI sign-in and Responses API with a completed
# sign-in and a short backoff.
# Returns: A dict holding the replaceable script and the API (yielded); both stand-ins
# are closed afterwards.
@pytest.fixture
def chatgpt(tmp_path, monkeypatch):
    from harness.subscription import classify, openai_signin
    from tests.support.standin_openai_auth import OpenAIAuth
    from tests.support.standin_responses import Responses, text

    auth = OpenAIAuth()
    state = {"script": lambda body, n: text('{"answer": "ok", "note": null}')}
    api = Responses(lambda body, n: state["script"](body, n))
    monkeypatch.setenv("HASKAP_SUBSCRIPTIONS", str(tmp_path / "subs"))
    monkeypatch.setenv("XDG_STATE_HOME", str(tmp_path / "state"))
    monkeypatch.setenv("HASKAP_OPENAI_AUTH_BASE", auth.base)
    monkeypatch.setenv("HASKAP_OPENAI_API_BASE", api.base_url)
    monkeypatch.setenv("HASKAP_LOCAL_ONLY", "1")
    monkeypatch.setattr(classify, "BACKOFF_SECONDS", (0.2,))
    import urllib.request

    a = openai_signin.Attempt()
    urllib.request.urlopen(a.authorize_url, timeout=10).read()
    assert a.status == "done", a.message
    state.update(api=api)
    yield state
    api.close()
    auth.close()


