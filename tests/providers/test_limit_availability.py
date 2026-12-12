# tests/providers/test_limit_availability.py
# Purpose: Checks usage limits: the one rule over a connection's limit record,
#   and every place that reads it.
# Used by: pytest (scripts/run_tests.py collects it).
#
# A subscription connection that its provider refused at a usage limit keeps a
# `limit` record beside its sign-in or key. accounts.limit_state is the one
# rule over that record, and every consumer (the Model providers cards, the
# profile pickers, Haskap, run setup, execution, the paused-run
# panel) reads it through accounts.routes and availability.of; none derives it
# again. These tests hold that, and the bounded way out of a limit that came
# with no reset time:
# - a recorded limit makes the connection Unavailable everywhere, the same
#   sentence everywhere, for each of the four subscription connections (the
#   real records, written by the same path the broker uses);
# - a limit with a reset time holds until that time and no longer; one without
#   is unknown_reset: a person's Try again lets exactly one real attempt
#   through (the click sends nothing); that attempt's refusal is counted, and
#   three in a row pause Try again for a documented time, kept where a client
#   cannot reset it;
# - a rejected key, an ended sign-in, an expired plan or a missing runtime is
#   never a limit, and is never retried here;
# - Try again re-enables one connection for one attempt and nothing else: the
#   saved chain's order, reviewer independence and the approved allowance are
#   as they were, and a connection outside the agent's chain is not touched.
# The end-to-end versions against the pinned runtimes and the stand-in
# providers are in tests/providers/test_limit_retry_world.py. Nothing here
# reaches a provider.

from __future__ import annotations

import os
import time
from pathlib import Path

import pytest

from harness.providers import accounts, availability
from harness.runtime import agent_profiles as ap
from harness.subscription import (
    classify,
    claude_code,
    claude_signin,
    glm_coding,
    kimi_signin,
    store,
)
from tests.support import signin
from tests.support.limit_world import (
    KIMI_KEY,
    MODELS,
    SLUG,
    at,
    connect,
    hit_limit,
    rid,
)
from tests.support.planner_world import api

# The dormant path the provider rules keep Haskap from using, exercised
# against stand-ins only (docs/models/providers-policy.md).
from tests.support.policy_lift import lift_kimi_key  # noqa: F401

# ------------------------------------------------------------------ the rule

# limit_state reads any record the same way: a reset time holds until it
# passes and is never invented; no reset time is unknown_reset with Try again
# offered; an allowed attempt is ready until a later refusal uses it up; three
# refusals pause Try again until the cooldown passes; a damaged record gives no
# reset time.
def test_the_rule_reads_a_record_the_same_way_whoever_asks():
    now = 1_000_000.0
    state = accounts.limit_state
    assert state(None, now)["limited"] is False and state({}, now)["unknown_reset"] is False
    # A reset time: unavailable until it passes, available after, and never invented.
    ahead = state({"at": now - 60, "reset_at": now + 600}, now)
    assert (ahead["limited"], ahead["reset_at"], ahead["unknown_reset"], ahead["can_retry"]) == (
        True, now + 600, False, False)
    passed = state({"at": now - 7200, "reset_at": now - 1}, now)
    assert (passed["limited"], passed["reset_at"], passed["unknown_reset"]) == (False, None, False)
    # No reset time: unknown_reset; unavailable; Try again can be offered.
    none = state({"at": now - 60, "reset_at": None}, now)
    assert (none["limited"], none["reset_at"], none["unknown_reset"], none["can_retry"]) == (
        True, None, True, True)
    assert none["attempts"] == 1 and none["since"] == now - 60, "a record from before attempts were counted is one"
    # Try again allowed: ready for the one attempt; used up when a call ends.
    allowed = state({"at": now - 60, "reset_at": None, "retry_granted_at": now - 1}, now)
    assert (allowed["limited"], allowed["retry_granted"], allowed["can_retry"]) == (False, True, False)
    used = state({"at": now - 60, "reset_at": None, "last_refused_at": now, "attempts": 2,
                  "retry_granted_at": now - 1}, now)
    assert (used["limited"], used["retry_granted"], used["attempts"]) == (True, False, 2), \
        "an allowance older than the last refusal is used up"
    # Three refused tries: Try again pauses, shown with when it returns; then it can be offered again.
    last = now - 60
    cooling = state({"at": now - 3000, "reset_at": None, "attempts": accounts.MAX_REFUSALS,
                     "last_refused_at": last}, now)
    assert cooling["limited"] and not cooling["can_retry"]
    assert cooling["cooldown_until"] == last + accounts.COOLDOWN_SECONDS
    later = state({"at": now - 3000, "reset_at": None, "attempts": accounts.MAX_REFUSALS,
                   "last_refused_at": now - accounts.COOLDOWN_SECONDS - 1}, now)
    assert later["limited"] and later["can_retry"] and later["cooldown_until"] is None
    # A damaged record says nothing rather than something wrong.
    for junk in ("x", 3, [], {"reset_at": "soon", "attempts": "many", "at": True}):
        got = state(junk, now)
        assert got["reset_at"] is None


# The documented bounds: three refused tries, then a 15-minute pause.
def test_the_documented_bounds_are_three_refusals_and_fifteen_minutes():
    assert accounts.MAX_REFUSALS == 3 and accounts.COOLDOWN_SECONDS == 15 * 60


# next_limit counts only tries a person allowed: a call already under way when
# the limit was recorded adds none, a refusal after Try again adds one and uses
# the allowance up, and a reset time the provider names replaces the count.
def test_a_refusal_counts_only_the_tries_a_person_allowed():
    now = 5_000.0
    first = accounts.next_limit(None, kind="x", label="l", reset_at=None, model="m", now=now)
    assert (first["attempts"], first["last_refused_at"], first["at"]) == (1, now, now)
    # A call already under way when the limit was recorded is refused too: it is no new try.
    again = accounts.next_limit(first, kind="x", label="l", reset_at=None, model="m", now=now + 5)
    assert again["attempts"] == 1 and again["last_refused_at"] == now + 5 and again["at"] == now
    # A person's Try again, then a refusal: one more try, and the allowance is used up.
    allowed = {**again, "retry_granted_at": now + 10}
    second = accounts.next_limit(allowed, kind="x", label="l", reset_at=None, model="m", now=now + 20)
    assert second["attempts"] == 2 and "retry_granted_at" not in second
    # The provider names a time: nothing is counted, and the time is its own.
    named = accounts.next_limit(second, kind="x", label="l", reset_at=now + 900, model="m", now=now + 30)
    assert "attempts" not in named and named["reset_at"] == now + 900


# ------------------------------------------------------------------ every connection, every consumer


# ------------------------------------------------------------------ rejected, expired: never a limit

# Puts each subscription connection into a non-limit problem (expired or
# rejected) with a usage limit recorded beside it; returns the expected state
# per route.
def _credential_problems(monkeypatch):
    out = {}
    connect(monkeypatch, "chatgpt")
    hit_limit("chatgpt")
    store.update("openai", state="expired")
    out["chatgpt"] = "expired"
    connect(monkeypatch, "claude-code")
    hit_limit("claude-code")
    claude_signin.update_account(state="expired")
    out["claude-code"] = "expired"
    connect(monkeypatch, "glm-coding")
    hit_limit("glm-coding")
    glm_coding.update_account(state="rejected")
    out["glm-coding"] = "rejected"
    connect(monkeypatch, "kimi-code")
    hit_limit("kimi-code")
    kimi_signin.update_account(state="expired")
    out["kimi-code"] = "expired"
    return out


# A refused credential or ended sign-in is never read as a limit and never
# retried (its card is the way on); an expired plan and a missing runtime are
# not limits either.
def test_a_refused_credential_or_an_ended_sign_in_is_never_read_as_a_limit_and_never_retried(monkeypatch):
    expected = _credential_problems(monkeypatch)
    for route, state in expected.items():
        r = at(route)
        assert r.state == state and r.state != "limited", (route, r.state)
        assert r.limit is None, "no limit is offered for a connection that needs its credentials"
        a = availability.of({"route": route, "model": MODELS[route]}, ("tool_calls",))
        assert a["kind"] == state and "limit" not in a
        got = accounts.grant_retry(route)
        assert got["ok"] is False and got["granted"] is False
        assert "usage limit" not in got["error"], "the way on is the connection's own card, not Try again"
        assert accounts.limit_record(route).get("retry_granted_at") is None, "nothing was allowed"
    # An expired plan is the same: not a limit.
    glm_coding.update_account(state="plan_expired", limit=None)
    assert at("glm-coding").state == "expired" and at("glm-coding").limit is None
    # A runtime that is not installed is not a limit either.
    monkeypatch.setattr(claude_code, "installed", lambda: None)
    glm_coding.update_account(state="connected", limit={"kind": classify.EXHAUSTED, "at": time.time(),
                                                        "reset_at": None})
    assert at("glm-coding").limit is None
    assert at("glm-coding").state == "not_installed"
    assert accounts.grant_retry("glm-coding")["granted"] is False


# An authentication failure during a call sets the connection's state
# (expired), writes no new refused try, and uses up the allowed attempt.
def test_a_refusal_of_the_credential_during_a_call_is_recorded_as_a_state_not_as_a_limit(monkeypatch):
    from types import SimpleNamespace

    from harness.subscription import broker

    result = SimpleNamespace(status="failed", usage={}, requests=0, rate_limits={})

    connect(monkeypatch, "claude-code")
    hit_limit("claude-code")
    assert accounts.grant_retry("claude-code")["granted"] is True
    session = broker.Session.__new__(broker.Session)
    session.model = SLUG["claude-code"]
    session._remember_claude(result, classify.Failure(classify.AUTH, "sign in again", 401, "claude_auth"))
    assert claude_signin.account()["state"] == "expired"
    limit = claude_signin.account()["limit"]
    assert limit.get("retry_granted_at") is None, "the one attempt was used"
    assert limit["attempts"] == 1, "a refused sign-in is no refused try at the limit"
    assert at("claude-code").state == "expired"


# ------------------------------------------------------------------ the bounded way out

# For each subscription: Try again allows exactly one attempt (asking again
# changes nothing), each refusal is counted, three in a row pause Try again with
# its end time in the reason, further requests are denied, the pause passes and
# allows one more try, and a completed call ends the record.
@pytest.mark.parametrize("route", list(MODELS))
def test_try_again_allows_one_attempt_and_three_refusals_pause_it(monkeypatch, route):
    name, route = route, rid(route)
    connect(monkeypatch, name)
    hit_limit(name)
    r = at(route)
    assert r.state == "limited" and r.limit["can_retry"] and r.limit["attempts"] == 1
    # The click: nothing is sent (no process or request is made by the rule), the route can take one call.
    first = accounts.grant_retry(route)
    assert first["ok"] and first["granted"] and at(route).state == "ready"
    assert at(route).limit["retry_granted"] is True
    again = accounts.grant_retry(route)
    assert again["ok"] and again["granted"] is False, "asking again changes nothing: it is the same one attempt"
    # The call is refused again: the route is limited again and the try is counted.
    for tries in (2, 3):
        hit_limit(route)
        r = at(route)
        assert (r.state, r.limit["attempts"]) == ("limited", tries), "the refused try is counted"
        assert accounts.limit_record(route).get("retry_granted_at") is None
        if tries < accounts.MAX_REFUSALS:
            assert r.limit["can_retry"] is True
            assert accounts.grant_retry(route)["granted"] is True
    # Three refused tries in a row: Try again is replaced by a pause, with when it ends.
    r = at(route)
    assert r.limit["attempts"] == accounts.MAX_REFUSALS and r.limit["can_retry"] is False
    until = r.limit["cooldown_until"]
    last = accounts.limit_record(route)["last_refused_at"]
    assert until == pytest.approx(last + accounts.COOLDOWN_SECONDS)
    assert time.strftime("%H:%M", time.localtime(until)) in r.reason and "3 tries were refused" in r.reason
    for _ in range(3):
        denied = accounts.grant_retry(route)
        assert denied["ok"] is False and denied["granted"] is False
        assert denied["error"] == r.reason
    assert accounts.limit_record(route).get("retry_granted_at") is None
    # The pause passes (the last refusal is now older than the pause): one more try can be offered,
    # and a refusal of it pauses again at once.
    rec = accounts.limit_record(route)
    old = time.time() - accounts.COOLDOWN_SECONDS - 5
    accounts._write_limit(route, {**rec, "last_refused_at": old, "at": old})
    assert at(route).limit["can_retry"] is True and at(route).limit["cooldown_until"] is None
    assert accounts.grant_retry(route)["granted"] is True
    hit_limit(route)
    assert at(route).limit["attempts"] == accounts.MAX_REFUSALS + 1 and not at(route).limit["can_retry"]
    # A completed call ends it all, for every consumer.
    accounts._write_limit(route, None)
    assert (at(route).state, at(route).limit) == ("ready", None)


# Returns each runtime's usage-limit refusal that names no reset time, as that
# runtime's own reader classifies it (end-to-end versions:
# tests/providers/test_limit_retry_world.py).
def _no_reset_refusal(name: str) -> classify.Failure:
    from harness.providers import limits
    from harness.subscription import claude_runtime as cr
    from harness.subscription import kimi_runtime
    from harness.subscription.codex_runtime import TurnResult

    kimi_5h = "You've reached your 5-hour usage limit"
    if name == "chatgpt":
        return classify.classify({"codexErrorInfo": "usageLimitExceeded",
                                  "message": "You've hit your usage limit."}, {})
    if name == "claude-code":
        return cr.failure_of(TurnResult(status="failed", error={"message": "limit"},
                                        rate_limits={"status": "rejected", "rateLimitType": "five_hour"}))
    if name == "glm-coding":
        return cr.failure_of(TurnResult(status="failed", error={
            "http_status": 429, "message": 'API Error: Request rejected (429) · '
            '{"error":{"code":"1308","message":"Usage limit reached for 5 hour."}}'}), "glm-coding")
    if name == "kimi-code":
        return kimi_runtime.classify_turn({"name": "APIStatusError", "details": {"statusCode": 403},
                                           "message": kimi_5h})
    return limits.classify_http("kimi-code", 403, {"error": {"message": kimi_5h}})


# For each runtime, what a run's supervisor keeps of that refusal
# (broker.remember_refusal) is the connection's own record with no reset time
# invented, one refused try, and Try again offered.
@pytest.mark.parametrize("route", list(MODELS))
def test_each_runtime_s_limit_with_no_reset_time_is_kept_as_one_refused_try_that_can_be_tried_again(
        monkeypatch, route):
    from harness.subscription import broker

    name, route = route, rid(route)
    connect(monkeypatch, name)
    f = _no_reset_refusal(name)
    assert f is not None and f.kind == classify.EXHAUSTED and f.reset_at is None, f
    broker.remember_refusal(route, f, MODELS[name], key_mode=True if name == "kimi-code:key" else None)
    state = accounts.limit_of(route)
    assert (state["limited"], state["unknown_reset"], state["reset_at"]) == (True, True, None), state
    assert state["attempts"] == 1 and state["can_retry"] is True, state
    assert at(route).state == "limited"


# A reset time the provider gives after a Try again replaces the count and is
# waited for: Try again is then denied as having nothing to try again.
def test_a_reset_time_the_provider_gives_replaces_the_count_and_is_waited_for(monkeypatch):
    connect(monkeypatch, "kimi-code")
    hit_limit("kimi-code")
    assert accounts.grant_retry("kimi-code")["granted"]
    reset = time.time() + 1800
    hit_limit("kimi-code", reset)
    r = at("kimi-code")
    assert (r.state, r.limit["reset_at"], r.limit["unknown_reset"], r.limit["attempts"]) == (
        "limited", reset, False, 0)
    denied = accounts.grant_retry("kimi-code")
    assert denied["ok"] is False and "nothing to try again" in denied["error"].lower()
    assert availability.limit_reset("kimi-code") == reset


# A call that ends any other way uses up the allowed attempt without counting
# a refusal; ending again changes nothing.
def test_a_call_that_ends_any_other_way_uses_up_the_allowed_attempt(monkeypatch):
    connect(monkeypatch, "glm-coding")
    hit_limit("glm-coding")
    assert accounts.grant_retry("glm-coding")["granted"]
    accounts.end_attempt("glm-coding")
    r = at("glm-coding")
    assert r.state == "limited" and r.limit["attempts"] == 1 and r.limit["can_retry"]
    accounts.end_attempt("glm-coding")          # nothing to use up: no change, no error
    assert at("glm-coding").limit["attempts"] == 1


# ------------------------------------------------------------------ the endpoint: one route, one chain

# Boundary: the Try again endpoint. It refuses a request without an owner
# session (401), from another site (403) or with a form-shaped body (403); the
# owner's own request allows one attempt; after three refusals no body a client
# sends can reset the count or shorten the pause.
def test_try_again_is_an_owner_only_same_site_write_the_client_cannot_use_to_reset_the_count(journey, monkeypatch):
    import urllib.error
    import urllib.request

    connect(monkeypatch, "kimi-code")
    ap.save("spec", {"route": "kimi-code", "model": MODELS["kimi-code"]}, [])
    hit_limit("kimi-code")
    url = journey["base"] + "/api/providers/kimi-code/try-again"
    # No owner session: refused, and nothing allowed.
    req = urllib.request.Request(url, method="POST", data=b"{}", headers={"Content-Type": "application/json"})
    with pytest.raises(urllib.error.HTTPError) as e:
        urllib.request.urlopen(req, timeout=20)
    assert e.value.code == 401
    # From another site (the browser's own Origin): refused, and nothing allowed.
    req = urllib.request.Request(url, method="POST", data=b"{}", headers={
        "Content-Type": "application/json", signin.HEADER: journey["session"], "Origin": "http://evil.example"})
    with pytest.raises(urllib.error.HTTPError) as e:
        urllib.request.urlopen(req, timeout=20)
    assert e.value.code == 403
    # A form-shaped body (a request a page elsewhere can send without asking): refused.
    req = urllib.request.Request(url, method="POST", data=b"x=1", headers={
        "Content-Type": "text/plain", signin.HEADER: journey["session"]})
    with pytest.raises(urllib.error.HTTPError) as e:
        urllib.request.urlopen(req, timeout=20)
    assert e.value.code == 403
    assert accounts.limit_record("kimi-code").get("retry_granted_at") is None
    # The owner's own request: allowed, once.
    status, got = api(journey, "POST", "/api/providers/kimi-code/try-again", {})
    assert status == 200 and got["ok"] and got["granted"] and got["route"]["state"] == "ready"
    assert got["route"]["limit"]["retry_granted"] is True
    # Three refused tries, then the pause. A client cannot make the count smaller or the pause shorter:
    # whatever it sends is not read.
    hit_limit("kimi-code")
    assert api(journey, "POST", "/api/providers/kimi-code/try-again", {})[1]["granted"]
    hit_limit("kimi-code")
    before = accounts.limit_record("kimi-code")
    assert before["attempts"] == 3
    for body in ({}, {"attempts": 0}, {"cooldown_until": 0, "last_refused_at": 0, "limit": None},
                 {"profile": "spec"}, {"session": "x"}):
        status, got = api(journey, "POST", "/api/providers/kimi-code/try-again", body)
        assert status in (404, 409) and got["ok"] is False and got.get("granted") is not True, (body, got)
    assert accounts.limit_record("kimi-code") == before, "the record is exactly as the last refusal left it"
    assert at("kimi-code").limit["cooldown_until"] is not None


# Boundary: Try again outside the agent's chain. For a profile whose chain does not include the
# connection it is refused (409) and nothing changes; inside the chain only that connection is
# allowed; unknown or unlimited connections are refused.
def test_try_again_for_a_connection_outside_the_agent_s_chain_does_nothing(journey, monkeypatch, tmp_path):
    connect(monkeypatch, "claude-code")
    connect(monkeypatch, "kimi-code")
    ap.save("spec", {"route": "kimi-code", "model": MODELS["kimi-code"]}, [])
    hit_limit("claude-code")
    before = accounts.limit_record("claude-code")
    # Haskap's saved chain is Kimi Code alone: the Claude subscription is not in it.
    status, got = api(journey, "POST", "/api/providers/claude-code/try-again", {"profile": "spec"})
    assert status == 409 and got["granted"] is False and "not in this agent's chain" in got["error"]
    assert accounts.limit_record("claude-code") == before and at("claude-code").state == "limited"
    # Inside its own chain it is allowed (and only that connection).
    hit_limit("kimi-code")
    status, got = api(journey, "POST", "/api/providers/kimi-code/try-again", {"profile": "spec"})
    assert status == 200 and got["granted"] is True
    assert accounts.limit_record("claude-code") == before, "no other connection was touched"
    # A connection that has no limit to try again, and one that does not exist.
    assert api(journey, "POST", "/api/providers/anthropic/try-again", {})[0] == 409
    assert api(journey, "POST", "/api/providers/nonesuch/try-again", {})[0] == 409
    assert api(journey, "POST", "/api/agent-profiles/nope/try-again", {})[0] in (404, 409)


# ------------------------------------------------------------------ the chain, the order, the spending


# ------------------------------------------------------------------ Kimi Code reached with its membership key

# Returns the path of the Kimi Code membership key's account record.
def _key_account_file() -> Path:
    from harness.paths import kimi_code_key_account_path

    return kimi_code_key_account_path()


# The membership key keeps its own limit record by fingerprint (0600, apart
# from the sign-in's, no secret in it): another key starts fresh, saving the
# same key again is not a Try again, and removing the key forgets the record.
def test_the_membership_key_keeps_its_own_limit_record_by_fingerprint_beside_the_signin(monkeypatch):
    import stat

    from harness.runtime import provider_keys

    connect(monkeypatch, "kimi-code:key")
    hit_limit("kimi-code:key")
    path = _key_account_file()
    if os.name != "nt":  # Windows has no permission bits: its access lists decide
        assert path.exists() and stat.S_IMODE(path.stat().st_mode) == 0o600
    assert path != kimi_signin._account_path() and not kimi_signin._account_path().exists()
    text = path.read_text(encoding="utf-8")
    assert KIMI_KEY not in text and provider_keys.fingerprint(KIMI_KEY) in text
    assert at("kimi-code:key").state == "limited" and at("kimi-code:key").limit["unknown_reset"]
    # Another key is not this one's: fresh, and the old key's limit does not come back with the old key.
    other = "sk-another-kimi-membership-key-0000000"
    provider_keys.save("kimi-code", other)
    assert (at("kimi-code").state, at("kimi-code").limit) == ("ready", None)
    assert not path.exists(), "replacing the key dropped what was kept for the old one"
    provider_keys.save("kimi-code", KIMI_KEY)
    assert at("kimi-code").state == "ready" and accounts.limit_of("kimi-code")["limited"] is False
    # Saving the same key again is not a Try again: the limit and its count stand.
    hit_limit("kimi-code:key")
    provider_keys.save("kimi-code", KIMI_KEY)
    assert at("kimi-code").state == "limited" and at("kimi-code").limit["attempts"] == 1
    # Removing the key forgets the record; connecting it again does not revive it.
    accounts.disconnect("kimi-code")
    assert not path.exists() and at("kimi-code").state == "not_connected"
    provider_keys.save("kimi-code", KIMI_KEY)
    assert at("kimi-code").state == "ready" and at("kimi-code").limit is None


# A signed-in Kimi account takes precedence over the key record; each keeps its
# own limit, Try again goes to the sign-in's, and after signing out the key's
# limit stands.
def test_a_signed_in_kimi_account_takes_precedence_over_the_key_record_and_each_keeps_its_own(monkeypatch):
    connect(monkeypatch, "kimi-code:key")
    hit_limit("kimi-code:key")
    key_record = accounts.limit_record("kimi-code")
    assert at("kimi-code").state == "limited"
    connect(monkeypatch, "kimi-code")                 # Continue with Kimi: the sign-in is what Kimi Code runs on
    assert at("kimi-code").state == "ready" and accounts.limit_record("kimi-code") is None
    hit_limit("kimi-code")                            # the sign-in's own limit, in its own record
    assert kimi_signin.account()["limit"]["attempts"] == 1 and accounts.limit_record("kimi-code")["attempts"] == 1
    import json as _json

    from harness.paths import kimi_code_key_account_path

    assert _json.loads(kimi_code_key_account_path().read_text(encoding="utf-8"))["limit"] == key_record, "the key's was not touched"
    assert accounts.grant_retry("kimi-code")["granted"] is True
    assert "retry_granted_at" in kimi_signin.account()["limit"]
    assert "retry_granted_at" not in _json.loads(kimi_code_key_account_path().read_text(encoding="utf-8"))["limit"]
    kimi_signin._save_account(None)                   # signed out: the key is what is left, and its limit stands
    assert at("kimi-code").state == "limited" and at("kimi-code").limit["attempts"] == 1


# A rejected membership key is a state, not a limit, with no Try again; a
# replacement key starts ready.
def test_a_rejected_membership_key_is_a_state_not_a_limit_and_has_no_try_again(monkeypatch):
    from harness.runtime import provider_keys

    connect(monkeypatch, "kimi-code:key")
    hit_limit("kimi-code:key")
    provider_keys.record_rejection("kimi-code", "in a run")
    r = at("kimi-code")
    assert (r.state, r.limit) == ("rejected", None) and "rejected" in r.reason
    a = availability.of({"route": "kimi-code", "model": MODELS["kimi-code"]}, ("tool_calls",))
    assert a["kind"] == "rejected" and "limit" not in a
    got = accounts.grant_retry("kimi-code")
    assert got["ok"] is False and got["granted"] is False and "usage limit" not in got["error"]
    provider_keys.save("kimi-code", "sk-replacement-kimi-membership-key-00")
    assert (at("kimi-code").state, at("kimi-code").limit) == ("ready", None)
