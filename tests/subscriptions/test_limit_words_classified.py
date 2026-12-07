# tests/subscriptions/test_limit_words_classified.py
# Purpose: Checks that a plan limit a runtime reports in words, or as OpenAI's JSON
#   after its own prefix, is classified as the plan's limit, and that a disconnect
#   naming no limit stays an interrupted connection.
# Used by: pytest (scripts/run_tests.py collects it).
# A plan limit moves an agent's chain to its next entry; an interrupted connection does
# not. The pinned Codex's own wordings are taken from its binary's strings (0.160.0);
# the plain-text sharing limit is OpenAI's own wording.

from __future__ import annotations

from harness.subscription import classify

PREFIX = "stream disconnected before completion: "
SHARING = ("The ChatGPT user has reached their Subscription Sharing usage limit. Ask the user "
           "to try again after their usage limit resets or use an API key instead.")


# Checks that the reset time comes from the runtime's rate-limit snapshot when it
# reports one.
def test_its_reset_is_the_provider_s_own_when_the_runtime_reported_one():
    import time

    reset = time.time() + 3600
    f = classify.classify({"codexErrorInfo": "other", "message": PREFIX + SHARING},
                          {"primary": {"usedPercent": 100, "resetsAt": reset}})
    assert f.kind == classify.EXHAUSTED and f.reset_at == reset


