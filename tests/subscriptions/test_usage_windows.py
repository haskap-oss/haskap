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

import asyncio
import subprocess
import time
from pathlib import Path

import pytest
from pydantic import BaseModel

from harness.config import ModelSpec, load_config
from harness.models import Role
from harness.providers import accounts, connections, usage_windows
from harness.subscription import plan_role
from tests.support.claude_standin import needs_claude_code
from tests.support.plan_standin import needs_codex

# Claude sign-in through the page is the dormant path the provider rules keep
# Haskap from using, exercised against stand-ins only (docs/models/providers-policy.md).
from tests.support.policy_lift import lift_claude_relay  # noqa: F401

ROOT = Path(__file__).resolve().parents[2]
CONFIG = ROOT / "config/pipeline.yaml"


# Returns the Model providers card entry for route.
def _card(route: str) -> dict:
    rts = accounts.routes()
    return connections.route_entry(rts[route], rts)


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


# Runs a builder call on the claude-code route.
# Returns: The result and the conversation.
def _claude_run(tmp_path):
    from harness.agents import schemas

    config = load_config(CONFIG).model_copy(update={"runs_root": tmp_path / "runs",
                                                    "repo_path": tmp_path})
    (tmp_path / "ws").mkdir(exist_ok=True)
    return asyncio.run(plan_role.run_role_on_plan(
        role=Role.BUILDER, spec=ModelSpec(model="anthropic/claude-sonnet-5",
                                          api_key_env="ANTHROPIC_API_KEY"),
        message="Do the task.", response_schema=schemas.BuilderOut, config=config,
        config_path=CONFIG, workspace=tmp_path / "ws", hook_log=tmp_path / "hooks.jsonl",
        provider="claude-code", resume_dir=tmp_path / "store"))


# Checks that Claude's reported 5-hour and 7-day windows appear on the card with their
# reset, that Haskap's own count equals the requests sent, and that reading the card
# sends nothing.
@pytest.mark.toolchain
@needs_claude_code()
def test_claude_s_reported_windows_and_haskap_s_own_count_are_shown_apart(claude, tmp_path):
    from tests.support.claude_standin import answer_schema, minimal

    reset5, reset7 = int(time.time()) + 3600, int(time.time()) + 5 * 86400
    claude.reply = lambda body, n: {"structured": minimal(answer_schema(body)), "headers": {
        "anthropic-ratelimit-unified-5h-utilization": "0.63",
        "anthropic-ratelimit-unified-5h-reset": str(reset5),
        "anthropic-ratelimit-unified-7d-utilization": "0.21",
        "anthropic-ratelimit-unified-7d-reset": str(reset7),
        "anthropic-ratelimit-unified-reset": str(reset5),
        "anthropic-ratelimit-unified-representative-claim": "five_hour"}}
    before = _card("claude-code")["usage_windows"]
    assert before["reported"]["source"] == "none" and before["reported"]["unknown"]
    result, conv = _claude_run(tmp_path)
    assert result is not None
    sent = len(claude.messages)

    uw = _card("claude-code")["usage_windows"]
    rep = uw["reported"]
    assert rep["source"] == "provider" and rep["by"] == "Claude" and not rep["stale"]
    windows = {w["id"]: w for w in rep["windows"]}
    assert windows["five_hour"]["used_percent"] == 63.0
    assert windows["seven_day"]["used_percent"] == 21.0
    assert windows["five_hour"]["resets_at"].startswith(
        time.strftime("%Y-%m-%dT%H:%M", time.gmtime(reset5)))
    # Haskap's own count is its own requests, separate from Claude's share.
    local = {w["id"]: w["requests"] for w in uw["local"]["windows"]}
    assert local["5h"] == local["7d"] == conv.usage["requests"] == sent >= 1
    assert uw["local"]["provider_quota"] is False
    # Reading the card sent nothing.
    _card("claude-code")
    assert len(claude.messages) == sent, "showing usage sent no request"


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

# Small answer schema for the ChatGPT builder call.
class Out(BaseModel):
    answer: str
    note: str = ""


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


# Checks that ChatGPT's windows reported through Codex appear on the card by name and
# percent, Haskap's count matches the call, and no extra usage request was sent.
@pytest.mark.toolchain
@needs_codex()
def test_chatgpt_s_reported_windows_come_from_codex_and_nothing_else_is_asked(chatgpt, tmp_path):
    from harness.runtime import confine
    from tests.support.standin_responses import text

    if confine.abi() < 1:
        pytest.skip("no Landlock on this kernel")
    reset = int(time.time()) + 4000
    chatgpt["script"] = lambda body, n: text('{"answer": "ok", "note": null}', headers={
        "x-codex-primary-used-percent": "42", "x-codex-primary-window-minutes": "300",
        "x-codex-primary-reset-at": str(reset),
        "x-codex-secondary-used-percent": "7", "x-codex-secondary-window-minutes": "10080",
        "x-codex-secondary-reset-at": str(reset + 6 * 86400)})
    repo = tmp_path / "repo"
    repo.mkdir()
    subprocess.run(["git", "init", "-q", str(repo)], check=True)
    (repo / "app.py").write_text("VALUE = 1\n")
    subprocess.run(["git", "-C", str(repo), "add", "-A"], check=True)
    subprocess.run(["git", "-C", str(repo), "commit", "-qm", "base"], check=True)
    cfg = load_config(CONFIG).model_copy(update={"repo_path": repo, "runs_root": tmp_path / "runs"})
    result, conv = asyncio.run(plan_role.run_role_on_plan(
        role=Role.BUILDER, spec=ModelSpec(model="openai/gpt-5.6-terra", api_key_env="OPENAI_API_KEY"),
        message="say ok", response_schema=Out, config=cfg, config_path=CONFIG, workspace=repo,
        hook_log=tmp_path / "hooks.jsonl"))
    assert result is not None
    asked = [r["path"] for r in chatgpt["api"].requests]
    uw = _card("chatgpt")["usage_windows"]
    rep = uw["reported"]
    assert rep["source"] == "provider" and rep["by"] == "ChatGPT"
    windows = {w["id"]: w for w in rep["windows"]}
    assert (windows["primary"]["name"], windows["primary"]["used_percent"]) == ("5-hour window", 42.0)
    assert (windows["secondary"]["name"], windows["secondary"]["used_percent"]) == ("Weekly window", 7.0)
    assert {w["id"]: w["requests"] for w in uw["local"]["windows"]}["5h"] == conv.usage["requests"] >= 1
    assert all("usage" not in p and "rate" not in p.lower() for p in asked), (
        "only the turn's own requests reached the provider", asked)


# Checks the ChatGPT card when OpenAI sends Codex no rate-limit headers, as it did live on the
# owner's Sign in with ChatGPT (2026-11-19: Codex's snapshot null in every field, planType too):
# no reading is shown and none is made up, the plan stays the sign-in's (the null planType
# changes nothing), the card's sentence promises no windows "with each answer", and Haskap's
# own count still holds the turn's requests.
@pytest.mark.toolchain
@needs_codex()
def test_chatgpt_with_no_windows_from_openai_shows_none_and_keeps_no_plan(chatgpt, tmp_path):
    from harness.providers import plan_names
    from harness.runtime import confine
    from harness.subscription import store

    if confine.abi() < 1:
        pytest.skip("no Landlock on this kernel")
    repo = tmp_path / "repo"
    repo.mkdir()
    subprocess.run(["git", "init", "-q", str(repo)], check=True)
    plan_before, name_before = store.public("openai").get("plan"), plan_names.plan("chatgpt")["name"]
    cfg = load_config(CONFIG).model_copy(update={"repo_path": repo, "runs_root": tmp_path / "runs"})
    result, conv = asyncio.run(plan_role.run_role_on_plan(
        role=Role.BUILDER, spec=ModelSpec(model="openai/gpt-5.6-terra", api_key_env="OPENAI_API_KEY"),
        message="say ok", response_schema=Out, config=cfg, config_path=CONFIG, workspace=repo,
        hook_log=tmp_path / "hooks.jsonl"))
    # The fixture's script answers with no headers of its own: no x-codex-* rate-limit headers.
    assert result is not None
    uw = _card("chatgpt")["usage_windows"]
    rep = uw["reported"]
    assert rep["source"] == "none" and rep["windows"] == []
    assert rep["unknown"] == usage_windows.UNKNOWN["chatgpt"]
    assert "with each answer" not in rep["unknown"] and "none came" in rep["unknown"]
    assert store.public("openai").get("plan") == plan_before, "a null planType changes no plan"
    assert plan_names.plan("chatgpt")["name"] == name_before
    assert {w["id"]: w["requests"] for w in uw["local"]["windows"]}["5h"] \
        == conv.usage["requests"] >= 1
