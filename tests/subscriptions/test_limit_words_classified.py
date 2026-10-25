# tests/subscriptions/test_limit_words_classified.py
# Purpose: Checks that a plan limit a runtime reports in words, or as OpenAI's JSON
#   after its own prefix, is classified as the plan's limit, and that a disconnect
#   naming no limit stays an interrupted connection.
# Used by: pytest (scripts/run_tests.py collects it).
# A plan limit moves an agent's chain to its next entry; an interrupted connection does
# not. The pinned Codex's own wordings are taken from its binary's strings (0.160.0);
# the plain-text sharing limit is OpenAI's own wording.

from __future__ import annotations

import json

import pytest

from harness.agents import chain
from harness.subscription import classify

PREFIX = "stream disconnected before completion: "
SHARING = ("The ChatGPT user has reached their Subscription Sharing usage limit. Ask the user "
           "to try again after their usage limit resets or use an API key instead.")


# Checks that each limit wording is a confirmed EXHAUSTED failure with its code, no
# invented reset time, and a LIMIT cause for the chain.
@pytest.mark.parametrize("message,code", [
    (PREFIX + SHARING, classify.SHARING_LIMIT),
    (SHARING, classify.SHARING_LIMIT),
    (PREFIX + json.dumps({"error": {"code": classify.SHARING_LIMIT, "message": SHARING}}),
     classify.SHARING_LIMIT),
    (PREFIX + "error code: " + classify.SHARING_LIMIT, classify.SHARING_LIMIT),
    (("You've hit your usage limit. Upgrade to Plus to continue using Codex "
      "(https://chatgpt.com/explore/plus), or try again at 4:02 PM."), "usageLimitExceeded"),
    (("You’ve hit your usage limit. Visit https://chatgpt.com/codex/settings/usage to "
      "purchase more credits"), "usageLimitExceeded"),
])
def test_a_plan_limit_in_words_is_the_plan_s_limit_and_moves_the_chain(message, code):
    f = classify.classify({"codexErrorInfo": "other", "message": message})
    assert (f.kind, f.code) == (classify.EXHAUSTED, code) and f.confirmed
    assert f.reset_at is None, "no reset time is invented"
    assert chain.cause_of(f).klass == chain.LIMIT


# Checks that the reset time comes from the runtime's rate-limit snapshot when it
# reports one.
def test_its_reset_is_the_provider_s_own_when_the_runtime_reported_one():
    import time

    reset = time.time() + 3600
    f = classify.classify({"codexErrorInfo": "other", "message": PREFIX + SHARING},
                          {"primary": {"usedPercent": 100, "resetsAt": reset}})
    assert f.kind == classify.EXHAUSTED and f.reset_at == reset


# Checks that a disconnect without a limit (including look-alike words) is an
# unconfirmed AMBIGUOUS failure that never moves the chain.
@pytest.mark.parametrize("message", [
    PREFIX + "error sending request for url (https://chatgpt.com/backend-api/codex/responses)",
    PREFIX + "connection reset by peer",
    "stream disconnected before completion: idle timeout waiting for SSE",
    # Words about a limit that are not a plan at its limit.
    PREFIX + "Your usage limit settings were updated.",
    PREFIX + "a_subscription_sharing_usage_limit_exceeded_b",
])
def test_a_disconnect_that_names_no_limit_stays_an_interrupted_connection(message):
    f = classify.classify({"codexErrorInfo": "other", "message": message})
    assert f.kind == classify.AMBIGUOUS and not f.confirmed
    assert chain.cause_of(f) is None, "an unclassified disconnect never moves the chain"
