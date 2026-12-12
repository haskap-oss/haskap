# tests/providers/test_quota_codex.py
# Purpose: Checks the ChatGPT plan's tier and usage reading
#   (harness.providers.quota_codex): only what OpenAI documents for an app that
#   uses Sign in with ChatGPT.
# Used by: pytest (scripts/run_tests.py collects it).
#
# Refresh renews the sign-in at OpenAI's sign-in service (the stand-in,
# tests/support/standin_openai_auth.py) and takes the plan from the renewed,
# verified ID token, so a plan changed since the sign-in shows at once. Nothing
# reaches the Responses API (no model request) or any usage endpoint. No usage
# windows are invented; the limitation is shown with ChatGPT's usage page.
# The pinned Codex runtime's own `account/rateLimits/read`, with the provider
# Haskap configures, needs a ChatGPT login inside Codex that only Codex's
# internal-use `chatgptAuthTokens` could give: it refuses and sends nothing,
# which is why Haskap does not use it (source:
# codex-rs/app-server/src/request_processors/account_processor.rs:1119-1125 at
# rust-v0.160.0).

from __future__ import annotations

import urllib.request

import pytest

from harness.providers import accounts, quota
from harness.subscription import store
from tests.support.plan_standin import needs_codex


# Signs in against the OpenAI sign-in and Responses stand-ins in a local-only
# process, the ID token carrying ``plan`` as chatgpt_plan_type ("" for none).
# Returns: (auth, api); the caller closes both.
def _sign_in(tmp_path, monkeypatch, plan):
    from harness.subscription import openai_signin
    from tests.support.standin_openai_auth import OpenAIAuth
    from tests.support.standin_responses import Responses, text

    auth = OpenAIAuth(plan=plan)
    api = Responses(lambda body, n: text('{"answer": "ok"}'))
    monkeypatch.setenv("HASKAP_SUBSCRIPTIONS", str(tmp_path / "subs"))
    monkeypatch.setenv("HASKAP_OPENAI_AUTH_BASE", auth.base)
    monkeypatch.setenv("HASKAP_OPENAI_API_BASE", api.base_url)
    monkeypatch.setenv("HASKAP_LOCAL_ONLY", "1")
    a = openai_signin.Attempt()
    urllib.request.urlopen(a.authorize_url, timeout=10).read()
    assert a.status == "done", a.message
    return auth, api


# Provides a ChatGPT "plus" sign-in (``_sign_in``); yields (auth, api) and
# closes both afterwards. Function scope.
@pytest.fixture
def chatgpt(tmp_path, monkeypatch):
    auth, api = _sign_in(tmp_path, monkeypatch, "plus")
    yield auth, api
    api.close()
    auth.close()


# The same with an ID token that names no plan, as the owner's live sign-in's
# did (2026-11-19).
@pytest.fixture
def chatgpt_unnamed(tmp_path, monkeypatch):
    auth, api = _sign_in(tmp_path, monkeypatch, "")
    yield auth, api
    api.close()
    auth.close()


# The picker's ChatGPT section (harness.ui.model_picker), from the last lists only.
def _picker_section():
    from harness.ui import model_picker

    rts = accounts.routes()
    return model_picker._section({"route": "chatgpt", "kind": "plan",
                                  "status": model_picker._status(rts["chatgpt"])},
                                 rts, cached=True, refresh=False)


# OpenAI documents no plan claim, userinfo field or account read for Sign in
# with ChatGPT, so a token that names no plan leaves the plan unnamed after a
# Refresh (nothing invented); the card offers the choice though no model
# depends on it, the picker's section says "Which ChatGPT plan?" pointing at
# the card, and the owner's choice names the plan ("ChatGPT Plus") and outlasts
# a Refresh that still names none. No model request is sent.
def test_a_sign_in_that_names_no_plan_is_named_by_the_owner_s_choice(chatgpt_unnamed):
    from harness.providers import connections, plan_names

    _, api = chatgpt_unnamed
    before = len(api.requests)
    assert (store.load("openai") or {}).get("plan") == ""
    v = quota.refresh("chatgpt")
    assert v["tier"] is None and v["windows"] == []
    t = accounts.plan_tier("chatgpt")
    assert (t["name"], t["source"]) == ("", "") and "plus" in t["choices"], t
    assert connections.plan_choice_offered("chatgpt") and not connections.plan_matters("chatgpt")
    sec = _picker_section()
    assert sec["name"] == "ChatGPT" and sec["plan_choice"] == {
        "label": "Which ChatGPT plan?", "href": "#settings/models/chatgpt"}, sec
    quota.set_tier("chatgpt", "plus")
    assert plan_names.plan("chatgpt")["name"] == "ChatGPT Plus"
    assert "plan_choice" not in _picker_section()
    quota.refresh("chatgpt")
    assert accounts.plan_tier("chatgpt")["source"] == "owner"
    assert plan_names.plan("chatgpt")["name"] == "ChatGPT Plus"
    assert len(api.requests) == before, "nothing reached the Responses API"


# A token that names the plan: the provider's word, no choice and no link.
def test_a_named_plan_needs_no_choice_in_the_picker(chatgpt):
    from harness.providers import plan_names

    assert plan_names.plan("chatgpt")["name"] == "ChatGPT Plus"
    assert "plan_choice" not in _picker_section()


# After the plan changes to "pro" at the provider, quota.refresh renews the
# sign-in (an /oauth/token request), reports and stores the new tier, sends
# nothing to the Responses API or a usage endpoint, shows no windows with the
# usage page as the limitation, and writes no token into the quota record.
def test_refresh_renews_the_sign_in_for_the_plan_and_sends_no_model_request(chatgpt):
    auth, api = chatgpt
    assert accounts.plan_tier("chatgpt")["name"] == "plus"
    before_api, before_auth = len(api.requests), len(auth.requests)
    # The account upgrades at OpenAI; the next renewal's ID token says so.
    auth.plan = "pro"
    v = quota.refresh("chatgpt")
    assert v["tier"] == {"name": "pro", "raw": "pro"}
    assert accounts.plan_tier("chatgpt") == {"name": "pro", "source": "provider", "choices": []}
    asked = [r["path"] for r in auth.requests[before_auth:]]
    assert any(p.endswith("/oauth/token") for p in asked), asked
    assert len(api.requests) == before_api, "nothing reached the Responses API"
    assert not any("usage" in p or "wham" in p for p in asked)
    # No windows are invented: the limitation and ChatGPT's own usage page.
    assert v["windows"] == [] and v["with_last_request"] is None
    assert v["limitation"]["url"] == "https://chatgpt.com/settings/usage"
    # Never a token in what is kept or shown.
    rec = store.load("openai") or {}
    text = quota._path("chatgpt").read_text(encoding="utf-8")
    assert rec["access_token"] not in text and rec["refresh_token"] not in text


# After a sign-out, quota.refresh raises QuotaError and sends nothing to the
# sign-in service.
def test_a_signed_out_plan_is_not_read(chatgpt):
    from harness.subscription import openai_signin

    auth, _ = chatgpt
    openai_signin.disconnect()
    n = len(auth.requests)
    with pytest.raises(quota.QuotaError):
        quota.refresh("chatgpt")
    assert len(auth.requests) == n


# The pinned Codex runtime reports no account and refuses
# `account/rateLimits/read` with "authentication required", and no request
# reaches the Responses stand-in.
@pytest.mark.toolchain
@needs_codex()
def test_the_pinned_codex_rate_limit_read_needs_an_internal_login_and_sends_nothing(tmp_path):
    from harness.subscription import codex_runtime as cr
    from tests.support.standin_responses import Responses, text

    api = Responses(lambda body, n: text('{"answer": "ok"}'))
    srv = cr.AppServer(token="standin-access-token", base_url=api.base_url,
                       home=tmp_path / "codex-home", workdir=tmp_path / "work")
    try:
        srv.start()
        acc = srv.request("account/read", {"refreshToken": False}, timeout=60)
        assert acc["account"] is None and acc["requiresOpenaiAuth"] is False
        with pytest.raises(cr.RpcError) as e:
            srv.request("account/rateLimits/read", {"excludeResetCreditDetails": True},
                        timeout=60)
        assert "authentication required" in str(e.value)
    finally:
        srv.close()
        api.close()
    assert api.requests == [], "no request left the runtime"
