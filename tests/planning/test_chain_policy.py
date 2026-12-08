# tests/planning/test_chain_policy.py
# Purpose: Checks how a provider's own error words are classified (harness.providers.limits): a
#   balance used up, a missing model, an outage, and an undocumented 429 that is no balance.
# Used by: pytest (scripts/run_tests.py collects it).

from __future__ import annotations

from harness.providers import limits
from harness.subscription import classify


# OpenAI and Anthropic balances, missing models and outages are classified from their own error
# words; an undocumented 429 is not a balance and a plain bad request stays the task's.
def test_the_other_providers_balances_and_missing_models_are_read_from_their_own_words():
    openai = limits.classify_http("openai", 429, {"error": {
        "type": "insufficient_quota", "code": "insufficient_quota", "message": "quota"}})
    assert openai.kind == classify.EXHAUSTED and openai.label == "OpenAI balance used up"
    plain = limits.classify_http("openai", 429, {"error": {"message": "slow down"}})
    assert plain.kind == classify.RATE_UNKNOWN, "an undocumented 429 is not a balance"
    anthropic = limits.classify_http("anthropic", 400, {"type": "error", "error": {
        "type": "invalid_request_error",
        "message": "Your credit balance is too low to access the Anthropic API."}})
    assert anthropic.kind == classify.EXHAUSTED and anthropic.code == "anthropic_credit_balance"
    other_400 = limits.classify_http("anthropic", 400, {"type": "error", "error": {
        "type": "invalid_request_error", "message": "messages: roles must alternate"}})
    assert other_400 is None or other_400.kind not in (classify.EXHAUSTED, classify.OUTAGE), \
        "a bad request is the task's"
    assert limits.classify_http("anthropic", 404, {"error": {
        "type": "not_found_error", "message": "model: x"}}).kind == classify.UNSUPPORTED
    assert limits.classify_http("anthropic", 529, {"error": {
        "type": "overloaded_error", "message": "Overloaded"}}).kind == classify.OUTAGE
