# tests/subscriptions/test_openai_signin_renewal_bounds.py
# Purpose: Checks that listing ChatGPT models renews the sign-in at most once on a 401, and
#   that a renewal whose ID token cannot be verified for a network error still renews.
# Used by: pytest (scripts/run_tests.py collects it).
# No request leaves this machine: the HTTP helper and the token verifier are stand-ins.

from __future__ import annotations

import urllib.error

import pytest

from harness.subscription import openai_signin as oa


# The model list answers 401 every time: one renewal, then AuthUnavailable (no recursion).
def test_a_401_after_the_renewal_is_reported_not_retried(monkeypatch):
    renewals = []
    monkeypatch.setattr(oa, "access_token", lambda **k: "tok")
    monkeypatch.setattr(oa, "force_refresh", lambda: renewals.append(1))
    monkeypatch.setattr(oa, "_http_json", lambda *a, **k: (401, {}))
    with pytest.raises(oa.AuthUnavailable, match="401"):
        oa.refresh_models()
    assert renewals == [1]


# The ID token's keys cannot be fetched (URLError): the renewed access token is saved and
# returned; no URLError escapes.
def test_an_unreachable_id_token_check_keeps_the_renewed_token(monkeypatch):
    saved = []
    monkeypatch.setattr(oa, "_http_json", lambda *a, **k: (
        200, {"access_token": "new", "id_token": "x.y.z", "expires_in": 60}))

    # Stands in for the verifier when the key set cannot be reached.
    def unreachable(*a, **k):
        raise urllib.error.URLError("no network")

    monkeypatch.setattr(oa, "validate_id_token", unreachable)
    monkeypatch.setattr(oa.store, "save", lambda provider, rec: saved.append(dict(rec)))
    rec = {"client_id": "c", "refresh_token": "r", "access_token": "old"}
    out = oa._refresh_locked(rec)
    assert out["access_token"] == "new" and out["state"] == "connected"
    assert saved and saved[-1]["access_token"] == "new"
    assert "id_token" not in out
