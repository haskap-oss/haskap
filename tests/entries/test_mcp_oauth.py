# tests/entries/test_mcp_oauth.py
# Purpose: Signing in to a remote MCP server with OAuth (harness.entries.mcp_oauth): discovery of
#   the server's authorization server, a client registered for Haskap (or the person's own,
#   Google's), the authorization code flow with PKCE (S256), a one-time state and the server as
#   the resource; the access token kept as the account's token field and given to a run, the
#   refresh token never; a token near its end refreshed before a run; a token never pasted, and
#   never shown in the account's status. The service is stood in for by the module's own HTTP
#   calls (no network).
# Used by: pytest (scripts/run_tests.py collects it).

from __future__ import annotations

import base64
import hashlib
import time
import urllib.parse
from types import SimpleNamespace

import pytest

from harness.entries import accounts, mcp_oauth

CB = "http://127.0.0.1:8765/api/entry-accounts/oauth/callback"


@pytest.fixture
def service(monkeypatch, tmp_path):
    monkeypatch.setattr(accounts, "store_path", lambda: tmp_path / "entry-accounts.json")
    calls = {"posts": []}

    def get_json(url, headers=None):
        if "oauth-protected-resource" in url:
            return {"authorization_servers": ["https://auth.example"],
                    "scopes_supported": ["read", "write"]}
        if url == "https://auth.example/.well-known/oauth-authorization-server":
            return {"authorization_endpoint": "https://auth.example/authorize",
                    "token_endpoint": "https://auth.example/token",
                    "registration_endpoint": "https://auth.example/register"}
        raise OSError("not found")

    def post(url, data, as_json=False):
        calls["posts"].append((url, dict(data)))
        if url.endswith("/register"):
            return {"client_id": "haskap-client"}
        if data.get("grant_type") == "authorization_code":
            return {"access_token": "AT-1", "refresh_token": "RT-1", "expires_in": 3600}
        if data.get("grant_type") == "refresh_token":
            return {"access_token": "AT-2", "expires_in": 3600}
        raise AssertionError(url)

    monkeypatch.setattr(mcp_oauth, "_get_json", get_json)
    monkeypatch.setattr(mcp_oauth, "_post", post)
    monkeypatch.setattr(mcp_oauth, "urlopen", lambda *a, **k: (_ for _ in ()).throw(OSError()))
    return calls


def test_sign_in_registers_haskap_and_uses_pkce(service):
    url = mcp_oauth.start("atlassian", CB)
    q = dict(urllib.parse.parse_qsl(urllib.parse.urlsplit(url).query))
    assert url.startswith("https://auth.example/authorize?")
    assert q["client_id"] == "haskap-client" and q["redirect_uri"] == CB
    assert q["code_challenge_method"] == "S256" and q["resource"] == "https://mcp.atlassian.com/v1/mcp"
    assert q["scope"] == "read write"
    pending = mcp_oauth._PENDING[q["state"]]
    want = base64.urlsafe_b64encode(hashlib.sha256(pending["verifier"].encode()).digest()) \
        .decode().rstrip("=")
    assert q["code_challenge"] == want
    assert mcp_oauth.finish(q["state"], "the-code") == "atlassian"
    _url, sent = service["posts"][-1]
    assert sent["code_verifier"] == pending["verifier"] and sent["code"] == "the-code"
    # The state is spent.
    with pytest.raises(mcp_oauth.OAuthError):
        mcp_oauth.finish(q["state"], "again")
    # Its access token is given to a run; its refresh token never.
    env = accounts.env_for(SimpleNamespace(accounts=("atlassian",)))
    assert env == {"ATLASSIAN_MCP_TOKEN": "AT-1"}
    st = accounts.status(["atlassian"])[0]
    assert st["connected"] and st["oauth"] and st["fields"] == []
    # When its sign-in ended, for its Setup's "Sign in again" to wait for a newer one.
    assert 0 < st["signed_in_at"] <= time.time()


def test_a_token_near_its_end_is_refreshed_before_a_run(service):
    url = mcp_oauth.start("hex", CB)
    state = dict(urllib.parse.parse_qsl(urllib.parse.urlsplit(url).query))["state"]
    mcp_oauth.finish(state, "c")
    data = accounts._read()
    data["hex"]["_oauth_expires"] = str(int(time.time()) + 10)
    accounts._write(data)
    signed = accounts.status(["hex"])[0]["signed_in_at"]
    env = accounts.env_for(SimpleNamespace(accounts=("hex",)))
    assert env == {"HEX_MCP_TOKEN": "AT-2"}
    # A refresh is not a sign-in: its Setup keeps waiting for the person's own.
    assert accounts.status(["hex"])[0]["signed_in_at"] == signed > 0
    # The refresh token it had is kept when the service sends no new one.
    assert accounts._read()["hex"]["_oauth_refresh"] == "RT-1"


def test_a_token_is_never_pasted():
    with pytest.raises(ValueError, match="no field"):
        accounts.save("atlassian", {"ATLASSIAN_MCP_TOKEN": "pasted"})


def test_googles_needs_the_persons_own_client_first(service):
    with pytest.raises(mcp_oauth.OAuthError, match="OAuth client"):
        mcp_oauth.start("bigquery", CB)
    accounts.save("bigquery", {"BIGQUERY_OAUTH_CLIENT_ID": "mine.apps.googleusercontent.com",
                               "BIGQUERY_OAUTH_CLIENT_SECRET": "s"})
    url = mcp_oauth.start("bigquery", CB)
    q = dict(urllib.parse.parse_qsl(urllib.parse.urlsplit(url).query))
    assert q["client_id"] == "mine.apps.googleusercontent.com"
    assert q["scope"] == "https://www.googleapis.com/auth/bigquery"
    assert not any(u.endswith("/register") for u, _ in service["posts"])
    mcp_oauth.finish(q["state"], "c")
    assert service["posts"][-1][1]["client_secret"] == "s"


# Google gives a refresh token only to a sign-in that asks for one (access_type=offline), and to a second
# one only with prompt=consent. Without it the sign-in is over when its access token is, in an hour.
@pytest.mark.parametrize("name", ["bigquery", "gmail", "google-calendar", "google-drive", "jcode-google"])
def test_a_google_sign_in_lasts_past_its_first_hour(service, monkeypatch, name):
    given = mcp_oauth._post

    def post(url, data, as_json=False):
        tok = given(url, data, as_json=as_json)
        if data.get("grant_type") == "authorization_code" and not offline:
            tok.pop("refresh_token")
        return tok

    monkeypatch.setattr(mcp_oauth, "_post", post)
    monkeypatch.setattr(mcp_oauth, "_server_metadata", lambda issuer: {
        "authorization_endpoint": "https://auth.example/authorize",
        "token_endpoint": "https://auth.example/token"})
    o = accounts.ACCOUNTS[name].oauth
    accounts.save(name, {o.client_id_env: "mine", o.client_secret_env: "s"})
    q = dict(urllib.parse.parse_qsl(urllib.parse.urlsplit(mcp_oauth.start(name, CB)).query))
    offline = q.get("access_type") == "offline" and q.get("prompt") == "consent"
    mcp_oauth.finish(q["state"], "c")
    now = time.time()
    monkeypatch.setattr(mcp_oauth.time, "time", lambda: now + 4000)
    assert mcp_oauth.fresh(name)
    assert accounts._read()[name][o.token_env] == "AT-2"


def test_a_started_sign_in_older_than_its_expiry_is_dropped_when_another_starts(service):
    mcp_oauth._PENDING.clear()
    mcp_oauth._PENDING["old"] = {"at": time.time() - mcp_oauth.PENDING_S - 5}
    mcp_oauth.start("atlassian", CB)
    assert "old" not in mcp_oauth._PENDING and len(mcp_oauth._PENDING) == 1
