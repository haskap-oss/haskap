# tests/subscriptions/test_subscription_policy.py
# Purpose: Checks a run's billing record, the classification of plan failures, and the
#   continuation of runs paused at a plan limit (scheduler, decisions and resume
#   requests).
# Used by: pytest (scripts/run_tests.py collects it).
# Deterministic: no runtime, no network. The account is a value; the run folders are
# written here the way a paused run writes them.

from __future__ import annotations

import json
import time

import pytest

from harness.subscription import classify, policy


# Autouse fixture: declares the pinned Codex runtime present, since these tests are
# about routing and billing (whether it is installed is checked in
# tests/subscriptions/test_subscription_codex.py).
@pytest.fixture(autouse=True)
def codex_installed(monkeypatch, tmp_path):
    from harness.runtime import toolchains

    monkeypatch.setattr(toolchains, "codex", lambda: {"version": "test", "home": tmp_path,
                                                      "binary": tmp_path / "codex"})

KNOWN = {m: {"input_modalities": ["text", "image"]} for m in ("gpt-5.6-terra", "gpt-5.6-luna")}


# Returns a connected policy.Account with two known models, with kw overriding fields.
def account(**kw) -> policy.Account:
    base = {"auth_state": "connected", "models": ["gpt-5.6-terra", "gpt-5.6-luna"],
            "known": KNOWN}
    return policy.Account(**{**base, **kw})


# Checks that a limit whose reset has passed is over, and one with a future or no reset
# is not.
def test_a_limit_with_a_reset_time_in_the_past_is_over():
    acc = account(limit={"kind": "allowance_exhausted", "reset_at": time.time() - 5})
    assert acc.limited_now() is False
    assert account(limit={"kind": "allowance_exhausted", "reset_at": time.time() + 60}).limited_now()
    assert account(limit={"kind": "allowance_exhausted", "reset_at": None}).limited_now()


# ------------------------------------------------------------------ in the run


# ------------------------------------------------------------------ failures

# Checks that a 429 with no kind is RATE_UNKNOWN, unconfirmed, with no reset and an
# explanation.
def test_a_429_whose_kind_was_lost_is_unknown_and_explained():
    f = classify.classify({"codexErrorInfo": {"responseTooManyFailedAttempts": {"httpStatusCode": 429}},
                           "message": "exceeded retry limit, last status: 429 Too Many Requests"})
    assert f.kind == classify.RATE_UNKNOWN and not f.confirmed and f.reset_at is None
    assert f.view()["explained"] == classify.EXPLAINED[classify.RATE_UNKNOWN]


# Checks that the subscription sharing limit is a confirmed EXHAUSTED failure labelled
# as the apps' allowance.
def test_the_sharing_limit_is_a_confirmed_limit_labelled_as_the_apps_allowance():
    f = classify.classify({"codexErrorInfo": "other", "message": json.dumps(
        {"error": {"code": "subscription_sharing_usage_limit_exceeded"}})})
    assert f.kind == classify.EXHAUSTED and f.confirmed
    assert f.label == "Usage limit for apps on this plan reached"
    assert "rather than your whole ChatGPT plan" in f.view()["explained"]


# Checks the failure kind classify derives from each structured Codex error and rate
# limit snapshot.
@pytest.mark.parametrize("error,limits,kind", [
    ({"codexErrorInfo": "usageLimitExceeded"}, {}, classify.EXHAUSTED),
    ({"codexErrorInfo": {"responseTooManyFailedAttempts": {"httpStatusCode": 429}}}, {},
     classify.RATE_UNKNOWN),
    ({"codexErrorInfo": "rateLimitExceeded"}, {}, classify.LIMITED),
    ({"codexErrorInfo": {"httpConnectionFailed": {"httpStatusCode": 401}}}, {}, classify.AUTH),
    ({"codexErrorInfo": "unauthorized"}, {}, classify.AUTH),
    ({"codexErrorInfo": {"httpConnectionFailed": {"httpStatusCode": 403}}}, {}, classify.REFUSED),
    ({"codexErrorInfo": {"httpConnectionFailed": {"httpStatusCode": 503}}}, {}, classify.OUTAGE),
    ({"codexErrorInfo": "serverOverloaded"}, {}, classify.OUTAGE),
    ({"codexErrorInfo": {"responseStreamDisconnected": {"httpStatusCode": None}}}, {},
     classify.AMBIGUOUS),
    ({"codexErrorInfo": "contextWindowExceeded"}, {}, classify.ROLE),
    ({"codexErrorInfo": "other", "message": json.dumps({"error": {
        "code": "subscription_sharing_unsupported_capability"}})}, {}, classify.UNSUPPORTED),
    ({"codexErrorInfo": "other", "message": json.dumps({"error": {
        "code": "subscription_sharing_usage_limit_exceeded"}})}, {}, classify.EXHAUSTED),
    ({"codexErrorInfo": "other", "message": json.dumps({"error": {
        "code": "subscription_sharing_user_not_eligible"}})}, {}, classify.REFUSED),
    # Far ahead: the parameters are made when the suite is collected.
    ({"codexErrorInfo": {"responseTooManyFailedAttempts": {"httpStatusCode": 429}}},
     {"primary": {"usedPercent": 100, "resetsAt": time.time() + 10 ** 8}}, classify.EXHAUSTED),
])
def test_failures_are_classified_from_structured_signals(error, limits, kind):
    assert classify.classify(error, limits).kind == kind


# Checks that the reset time comes only from the provider's snapshot, never from message
# text.
def test_a_reset_time_is_only_ever_the_provider_s():
    later = time.time() + 900
    f = classify.classify({"codexErrorInfo": "usageLimitExceeded"},
                          {"primary": {"usedPercent": 100, "resetsAt": later},
                           "secondary": {"usedPercent": 40, "resetsAt": later + 9999}})
    assert f.reset_at == later
    assert classify.classify({"codexErrorInfo": "usageLimitExceeded"}, {}).reset_at is None
    # Message text is shown, never read for a decision.
    assert classify.classify({"codexErrorInfo": "usageLimitExceeded",
                              "message": "try again at 4:33 AM"}, {}).reset_at is None


# ------------------------------------------------------------------ continuation


# Checks that haskapTimeout is classified alike on Codex, Claude Code and the Kimi Code
# CLI: the role's failure, not a pause.
def test_a_turn_ended_by_its_time_limit_is_the_role_s_on_every_plan_runtime():
    from harness.subscription import claude_runtime, kimi_runtime

    codex = classify.classify({"codexErrorInfo": "haskapTimeout",
                               "message": "the turn exceeded its time limit"})
    claude = claude_runtime.failure_of(claude_runtime.TurnResult(
        status="failed", error={"code": "haskapTimeout", "message": "time limit"}))
    kimi = kimi_runtime.failure_of(kimi_runtime.TurnResult(
        status="failed", error={"code": "haskapTimeout", "message": "time limit"}))
    assert codex.kind == claude.kind == kimi.kind == classify.ROLE
    assert codex.code == claude.code == kimi.code == "haskapTimeout"
    assert codex.kind not in classify.PAUSES


