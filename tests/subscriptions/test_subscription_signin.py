# tests/subscriptions/test_subscription_signin.py
# Purpose: Checks Sign in with ChatGPT (harness.subscription.openai_signin) against a
#   local stand-in of OpenAI's sign-in server.
# Used by: pytest (scripts/run_tests.py collects it).
# The flow is the documented one: a 127.0.0.1 callback started before the browser opens,
# registration with dynamic_agent_client then the issued client id, PKCE, the ID token
# checked against the published keys, ChatGPT plan usage granted, tokens kept 0600 apart
# from API keys, refreshes serialised and rotated, and revocation on sign-out with the
# registration kept. The stand-in refuses what OpenAI's authorization page refuses,
# including an ext_agent_host_id outside the documented formats. Nothing here reaches
# OpenAI.

from __future__ import annotations

import json
import os
import re
import secrets
import stat
import threading
import time
import urllib.error
import urllib.parse
import urllib.request

import pytest

from harness.subscription import openai_signin, store
from tests.support.standin_openai_auth import OpenAIAuth


# Function-scoped fixture: a running stand-in OpenAI sign-in server with its
# environment, a scratch subscriptions folder and local-only mode; closed afterwards.
@pytest.fixture
def auth(tmp_path, monkeypatch):
    s = OpenAIAuth()
    for k, v in s.env().items():
        monkeypatch.setenv(k, v)
    monkeypatch.setenv("HASKAP_SUBSCRIPTIONS", str(tmp_path / "subs"))
    monkeypatch.setenv("HASKAP_LOCAL_ONLY", "1")
    yield s
    s.close()


# Opens url as the user's browser would and follows it back to the callback.
# Returns: The final status code and page text (also for HTTP errors).
def _follow(url: str) -> tuple[int, str]:
    try:
        with urllib.request.urlopen(url, timeout=10) as r:
            return r.status, r.read().decode()
    except urllib.error.HTTPError as e:
        return e.code, e.read().decode()


# Runs one complete sign-in attempt through the stand-in.
# Returns: The finished Attempt.
# Errors: AssertionError when the page or the attempt does not succeed.
def _sign_in(auth, **kw) -> openai_signin.Attempt:
    a = openai_signin.Attempt(**kw)
    code, page = _follow(a.authorize_url)
    assert code == 200, page
    assert a.status == "done", a.message
    return a


# Checks the first authorize URL's parameters and encoding, that the issued client is
# stored with mode 0600 in a 0700 folder apart from API keys, that the public view holds
# no secret, and that the callback listener closes after one answer.
def test_first_sign_in_registers_and_keeps_the_issued_client(auth):
    a = openai_signin.Attempt()
    q = dict(urllib.parse.parse_qsl(urllib.parse.urlsplit(a.authorize_url).query))
    assert q["client_id"] == "dynamic_agent_client" and q["agent_name_hint"] == "Haskap OSS"
    assert re.fullmatch(r"http://127\.0\.0\.1:\d+/auth/callback", q["redirect_uri"])
    assert re.fullmatch(r"urn:uuid:[0-9a-f]{8}-[0-9a-f]{4}-4[0-9a-f]{3}-[89ab][0-9a-f]{3}-[0-9a-f]{12}",
                        q["ext_agent_host_id"])
    # Each value percent-encoded: spaces in the scope as %20, not "+".
    assert "scope=openid%20profile%20" in a.authorize_url
    assert q["code_challenge_method"] == "S256" and q["resource"] == "https://api.openai.com/v1"
    assert q["scope"] == ("openid profile email offline_access resource.invoke "
                          "chatgpt.tokens.use.direct")
    code, page = _follow(a.authorize_url)
    assert code == 200 and "Signed in" in page and a.status == "done"
    rec = store.load("openai")
    assert rec["client_id"] == auth.client_id != "dynamic_agent_client"
    assert rec["email"] == "owner@example.test" and rec["plan"] == "plus"
    # Owner-only, in an owner-only directory, apart from the API keys.
    p = store._path("openai")
    if os.name != "nt":  # Windows has no permission bits: its access lists decide
        assert stat.S_IMODE(p.stat().st_mode) == 0o600
    if os.name != "nt":  # Windows has no permission bits: its access lists decide
        assert stat.S_IMODE(p.parent.stat().st_mode) == 0o700
    pub = store.public("openai")
    assert pub["auth_state"] == "connected" and pub["models"] == ["gpt-5.6-mini", "gpt-5.6-terra"]
    assert not set(pub) & store.SECRET_FIELDS
    assert all(rec[k] not in json.dumps(pub) for k in ("access_token", "refresh_token", "id_token"))
    # A listener that answered once is gone.
    with pytest.raises(OSError):
        urllib.request.urlopen(f"http://127.0.0.1:{a.port}/auth/callback?state=x", timeout=2)


# Checks that a returning sign-in uses the issued client, the same host id, an ID token
# hint, no name hint and a new state.
def test_a_returning_sign_in_uses_the_issued_client_the_same_host_and_a_hint(auth):
    first = _sign_in(auth)
    again = openai_signin.Attempt()
    q = dict(urllib.parse.parse_qsl(urllib.parse.urlsplit(again.authorize_url).query))
    assert q["client_id"] == auth.client_id and "agent_name_hint" not in q
    assert q["ext_agent_host_id"] == first.host and q.get("id_token_hint")
    assert q["state"] != dict(urllib.parse.parse_qsl(
        urllib.parse.urlsplit(first.authorize_url).query))["state"]
    _follow(again.authorize_url)
    assert again.status == "done"


# Checks that a callback with a forged state is refused with 400, stores nothing, and
# leaves the attempt pending.
def test_a_callback_with_another_state_is_refused_and_the_attempt_goes_on(auth):
    a = openai_signin.Attempt()
    code, page = _follow(f"http://127.0.0.1:{a.port}/auth/callback?code=x&state=forged&client_id=oaiapp_x")
    assert code == 400 and "does not match" in page
    assert a.status == "pending" and store.load("openai") is None
    a.close()


# Checks that declining ChatGPT plan usage fails the attempt with a plain message and
# stores nothing.
def test_declining_plan_usage_says_so_and_stores_nothing(auth):
    auth.deny = True
    a = openai_signin.Attempt()
    code, _page = _follow(a.authorize_url)
    assert code == 400 and a.status == "failed"
    assert "ChatGPT plan usage was not allowed" in a.message
    assert store.load("openai") is None


# Checks that an ID token for another client or nonce is refused and the right one is
# accepted.
def test_an_id_token_for_another_client_or_nonce_is_refused(auth):
    tok = auth._issue(auth.client_id, "the-nonce")
    with pytest.raises(openai_signin.SignInError):
        openai_signin.validate_id_token(tok["id_token"], client_id="oaiapp_other", nonce="the-nonce")
    with pytest.raises(openai_signin.SignInError, match="nonce"):
        openai_signin.validate_id_token(tok["id_token"], client_id=auth.client_id, nonce="another")
    assert openai_signin.validate_id_token(tok["id_token"], client_id=auth.client_id,
                                           nonce="the-nonce")["sub"] == "user-standin-1"


# Checks that four concurrent requests for an expired token cause one refresh, share the
# rotated tokens, and send only the documented fields.
def test_a_due_token_is_renewed_once_even_when_asked_for_concurrently(auth):
    _sign_in(auth)
    old = store.load("openai")
    store.update("openai", expires_at=time.time() - 1)
    got: list[str] = []
    threads = [threading.Thread(target=lambda: got.append(openai_signin.access_token()))
               for _ in range(4)]
    for t in threads:
        t.start()
    for t in threads:
        t.join()
    refreshes = [r for r in auth.requests if r.get("grant_type") == "refresh_token"]
    assert len(refreshes) == 1, "one refresh: the rotated token is shared, not raced"
    rec = store.load("openai")
    assert set(got) == {rec["access_token"]} and rec["access_token"] != old["access_token"]
    assert rec["refresh_token"] != old["refresh_token"]
    assert refreshes[0]["fields"] == ["client_id", "grant_type", "refresh_token", "resource"]


# Checks that a refused refresh marks the sign-in expired but keeps the account, and
# that signing in again recovers it.
def test_a_refused_refresh_marks_the_sign_in_expired_without_removing_it(auth):
    _sign_in(auth)
    store.update("openai", expires_at=time.time() - 1)
    auth.refresh_fails = True
    with pytest.raises(openai_signin.AuthExpired):
        openai_signin.access_token()
    assert store.public("openai")["auth_state"] == "expired"
    assert store.load("openai")["email"] == "owner@example.test"
    # Signing in again recovers the same account.
    auth.refresh_fails = False
    _sign_in(auth)
    assert store.public("openai")["auth_state"] == "connected"
    assert store.load("openai")["email"] == "owner@example.test"


# Checks that sign-out revokes the refresh token, clears every token, keeps the
# registration and host id, and that signing in again reuses them without hints.
def test_sign_out_revokes_clears_the_tokens_and_keeps_the_registration(auth):
    first = _sign_in(auth)
    rec = store.load("openai")
    out = openai_signin.disconnect()
    assert out == {"removed": True, "revoked": True, "detail": ""}
    assert auth.revoked == [rec["refresh_token"]]
    kept = store.load("openai")
    assert kept["state"] == "signed_out" and kept["client_id"] == auth.client_id
    assert kept["ext_agent_host_id"] == first.host and kept["subject"] == "user-standin-1"
    assert not {"access_token", "refresh_token", "id_token"} & set(kept)
    pub = store.public("openai")
    assert pub["auth_state"] == "not_connected" and not pub["connected"]
    assert pub["registered_email"] == "owner@example.test" and "models" not in pub
    with pytest.raises(openai_signin.AuthExpired):
        openai_signin.access_token()
    assert openai_signin.disconnect()["removed"] is False
    # Signing in again reuses the registration: the issued client, this
    # host's ID, no name hint, and no ID token hint (it was cleared).
    again = openai_signin.Attempt()
    q = dict(urllib.parse.parse_qsl(urllib.parse.urlsplit(again.authorize_url).query))
    assert q["client_id"] == auth.client_id and q["ext_agent_host_id"] == first.host
    assert "agent_name_hint" not in q and "id_token_hint" not in q
    _follow(again.authorize_url)
    assert again.status == "done", again.message
    assert store.public("openai")["auth_state"] == "connected"


# Checks that a failing revocation is tried three times, the tokens are still cleared,
# and the result says revocation was not confirmed.
def test_sign_out_retries_a_failed_revocation_then_says_it_was_not_confirmed(auth, monkeypatch):
    _sign_in(auth)
    monkeypatch.setattr(openai_signin.time, "sleep", lambda s: None)
    auth.revoke_status = 503
    out = openai_signin.disconnect()
    assert out["removed"] and not out["revoked"] and "503" in out["detail"]
    assert len(auth.revoked) == 3
    assert store.load("openai")["state"] == "signed_out"
    assert "refresh_token" not in store.load("openai")


# ------------------------------------------------ what the real page refuses

# Calls the stand-in's authorization page directly with default parameters overridden by
# params, without following redirects.
# Returns: The status code and the body (parsed JSON for error answers when possible).
def _authorize(auth, **params) -> tuple[int, dict | str]:
    q = {"response_type": "code", "redirect_uri": "http://127.0.0.1:1455/auth/callback",
         "scope": openai_signin.SCOPES, "resource": openai_signin.RESOURCE,
         "state": "s", "nonce": "n", "code_challenge": "c" * 43,
         "code_challenge_method": "S256", "client_id": "dynamic_agent_client",
         "agent_name_hint": "Haskap OSS", **params}
    req = urllib.request.Request(auth.base + "/api/accounts/authorize?" + urllib.parse.urlencode(q))
    opener = urllib.request.build_opener(type("NoRedirect", (urllib.request.HTTPRedirectHandler,),
                                              {"redirect_request": lambda *a: None}))
    try:
        with opener.open(req, timeout=5) as r:
            return r.status, r.read().decode()
    except urllib.error.HTTPError as e:
        body = e.read().decode()
        try:
            return e.code, json.loads(body)
        except ValueError:
            return e.code, body


REFUSED_HOST = {"error": {"message": "Invalid authorize request", "type": "invalid_request_error",
                          "param": "ext_agent_host_id", "code": "invalid_authorize_request"}}


# Checks that host ids outside the documented formats are refused with OpenAI's error
# and the documented formats are accepted and valid.
def test_a_host_id_outside_the_documented_formats_is_refused_as_openai_refused_it(auth):
    for bad in ("haskap-" + secrets.token_hex(16), "", "urn:uuid:not-a-uuid",
                "did:web:example.test", "URN:UUID:" + "0" * 32):
        assert _authorize(auth, ext_agent_host_id=bad) == (400, REFUSED_HOST), bad
    for good in ("urn:uuid:3f1c2a4e-9b7d-4c1e-8a2f-5d6b7c8e9f01",
                 "urn:ietf:params:oauth:jwk-thumbprint:sha-256:NzbLsXh8uDCcd-6MNwXF4W_7noWXFZAfHkxZsRGC9Xs",
                 "did:key:z6MkhaXgBZDvotDkL5257faiztiGiC2QtKLGpbnnEGta2doK"):
        code, _ = _authorize(auth, ext_agent_host_id=good)
        assert code == 302, good
        assert openai_signin.valid_host_id(good)


# Checks that a stored host id in an invalid format is replaced by a urn:uuid id, saved
# with mode 0600, and then kept.
def test_a_stored_host_id_openai_refuses_is_replaced_once_and_then_kept(auth):
    legacy = store._dir() / "host-id"
    legacy.write_text("haskap-" + secrets.token_hex(16) + "\n", encoding="utf-8")
    a = _sign_in(auth)
    assert openai_signin.valid_host_id(a.host) and a.host.startswith("urn:uuid:")
    assert legacy.read_text(encoding="utf-8").strip() == a.host
    if os.name != "nt":  # Windows has no permission bits: its access lists decide
        assert stat.S_IMODE(legacy.stat().st_mode) == 0o600
    assert store.load("openai")["ext_agent_host_id"] == a.host
    assert openai_signin.Attempt().host == a.host == openai_signin.host_id()


# Checks that a returning sign-in must keep the registered callback path and send no
# name hint.
def test_a_returning_sign_in_keeps_the_registered_path_and_sends_no_name_hint(auth):
    first = _sign_in(auth)
    common = {"client_id": auth.client_id, "ext_agent_host_id": first.host}
    assert _authorize(auth, redirect_uri="http://127.0.0.1:54321/auth/callback",
                      agent_name_hint="", **common)[0] == 302
    for bad, param in (({"redirect_uri": "http://127.0.0.1:54321/callback", "agent_name_hint": ""},
                        "redirect_uri"),
                       ({"agent_name_hint": "Haskap OSS"}, "agent_name_hint")):
        code, body = _authorize(auth, **{**common, **bad})
        assert code == 400 and body["error"]["param"] == param


# Checks that a token without the plan usage scope fails the attempt and stores nothing.
def test_plan_usage_missing_from_the_granted_scopes_stores_nothing(auth):
    auth.grant_plan = False
    a = openai_signin.Attempt()
    code, _page = _follow(a.authorize_url)
    assert code == 400 and a.status == "failed"
    assert "ChatGPT plan usage was not granted" in a.message
    assert store.load("openai") is None


# Checks that a returning callback without client_id still completes with the stored
# client.
def test_a_returning_callback_may_leave_out_the_client(auth):
    _sign_in(auth)
    auth.omit_client = True
    _sign_in(auth)
    assert store.load("openai")["client_id"] == auth.client_id


# Checks that a callback naming another app registration is refused and changes nothing.
def test_a_returning_callback_naming_another_client_changes_nothing(auth):
    _sign_in(auth)
    before = store.load("openai")
    a = openai_signin.Attempt()
    ok, text = a._complete({"state": a.state, "code": "x", "client_id": "oaiapp_" + "f" * 12})
    a.close()
    assert not ok and "another app registration" in text
    assert store.load("openai") == before


# Checks that signing in to another account through the existing registration fails and
# changes nothing.
def test_another_account_through_this_registration_changes_nothing(auth):
    _sign_in(auth)
    before = store.load("openai")
    auth.subject, auth.email = "user-standin-2", "other@example.test"
    a = openai_signin.Attempt()
    _follow(a.authorize_url)
    assert a.status == "failed" and "another account" in a.message
    assert store.load("openai") == before


# Checks that another_account=True registers a new client on the same host id and stores
# the new account.
def test_another_account_registers_anew_on_the_same_host(auth):
    first = _sign_in(auth)
    old_client = auth.client_id
    auth.subject, auth.email = "user-standin-2", "other@example.test"
    auth.client_id = "oaiapp_" + secrets.token_hex(6)
    a = openai_signin.Attempt(another_account=True)
    q = dict(urllib.parse.parse_qsl(urllib.parse.urlsplit(a.authorize_url).query))
    assert q["client_id"] == "dynamic_agent_client" and q["agent_name_hint"] == "Haskap OSS"
    assert q["ext_agent_host_id"] == first.host and "id_token_hint" not in q
    _follow(a.authorize_url)
    assert a.status == "done", a.message
    rec = store.load("openai")
    assert rec["client_id"] == auth.client_id != old_client
    assert rec["email"] == "other@example.test"


# Checks that a local-only process refuses to reach the real sign-in server.
def test_a_local_only_process_refuses_the_real_sign_in_server(tmp_path, monkeypatch):
    monkeypatch.setenv("HASKAP_SUBSCRIPTIONS", str(tmp_path / "subs"))
    monkeypatch.setenv("HASKAP_LOCAL_ONLY", "1")
    monkeypatch.delenv("HASKAP_OPENAI_AUTH_BASE", raising=False)
    with pytest.raises(OSError, match="refused"):
        openai_signin.discovery()


# Checks that the subscriptions store is among the sandbox's secret paths.
def test_the_sign_in_store_is_out_of_every_sandbox():
    from harness.runtime import sandbox

    assert store.subscriptions_path() in sandbox.secret_paths()


# Checks that sign-in and a model list refresh reach only discovery, keys, authorize,
# token and model list endpoints, never a model.
def test_connecting_and_refreshing_models_send_no_inference_request(auth):
    _sign_in(auth)
    openai_signin.refresh_models()
    paths = {r["path"] for r in auth.requests}
    assert paths <= {"/.well-known/openid-configuration", "/jwks", "/api/accounts/authorize",
                     "/api/accounts/oauth/token", "/v1/models"}, paths
    assert not any("responses" in p or "chat" in p for p in paths)


# Checks that both model list shapes are read with hidden models left out, and that an
# unknown shape is reported while the stored list is kept.
def test_the_model_list_is_read_in_the_shape_openai_answers(auth):
    _sign_in(auth)
    assert openai_signin.refresh_models() == ["gpt-5.6-mini", "gpt-5.6-terra"]
    auth.model_shape = "api"
    assert openai_signin.refresh_models() == ["gpt-5.6-mini", "gpt-5.6-terra"]
    import tests.support.standin_openai_auth as standin

    real = standin.model_list
    standin.model_list = lambda models, shape="plan": {"results": models}
    try:
        with pytest.raises(openai_signin.AuthUnavailable, match="not in a form"):
            openai_signin.refresh_models()
    finally:
        standin.model_list = real
    assert store.public("openai")["models"] == ["gpt-5.6-mini", "gpt-5.6-terra"]
