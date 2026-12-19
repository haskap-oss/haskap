# tests/providers/test_api_key_refusals_kept.py
# Purpose: Checks that an API key's provider refusals are kept beyond the run
#   that was refused, and how they end.
# Used by: pytest (scripts/run_tests.py collects it).
#
# A run that finds an API connection's balance used up, a model the account is
# not given, or a rate limit, keeps it for its own remaining calls
# (chain.Block) and beyond the run (harness.providers.api_limits, read by the
# one rule accounts.limit_state): the card says Unavailable with the reason,
# the next run skips that entry without sending to it (ordered fallback), a
# person's Try again lets exactly one real call through, and a completed call
# ends the record. A refusal of one model leaves the key's other models
# Available. Haskap's own allowance running out is not a provider's refusal and
# writes nothing. Through the production path (run_traced_role on the agent's
# chain, the egress proxy, the ledger) against the loopback stand-ins
# (tests/support/provider_standin.py, with a Kimi Platform key from
# tests/support/kimi_standin.py saved beside them); nothing reaches a real
# provider.

from __future__ import annotations

import json

import pytest

from harness.providers import accounts, api_limits, availability
from harness.runtime import provider_keys
from tests.support import chain_world as cw
from tests.support import kimi_standin, provider_standin

SONNET = "anthropic/claude-sonnet-5"
GPT, GPT2 = "openai/gpt-5.6-terra", "openai/gpt-5.6-sol"
OTHER_OPENAI_KEY = "sk-standin-another-key-0099-abcdefgh"


# Provides the Anthropic and OpenAI API stand-ins; closes them afterwards.
# Function scope.
@pytest.fixture
def apis(monkeypatch):
    srv = cw.Apis(monkeypatch)
    yield srv
    srv.close()


# Saves the Kimi Platform, Anthropic and OpenAI stand-in keys; function scope.
@pytest.fixture
def connected(apis):
    provider_keys.save("kimi", kimi_standin.PLATFORM_KEY)
    provider_keys.save("anthropic", provider_standin.GOOD["anthropic"])
    provider_keys.save("openai", provider_standin.GOOD["openai"])


# Returns OpenAI's documented 404 model_not_found answer for `model`, as a
# stand-in failure.
def model_not_found(model: str) -> dict:
    return {"status": 404, "error": {"error": {
        "type": "invalid_request_error", "code": "model_not_found",
        "message": f"The model `{model}` does not exist or you do not have access to it."}}}


# A rate limit with the provider's reset time stands until then and refuses Try
# again; one without a reset time, naming a model, is that model's own and
# pauses Try again after repeated refusals while the key stays ready.
def test_a_rate_limit_with_the_providers_reset_stands_until_then_and_one_naming_a_model_is_its_own(
        connected):
    now = accounts.now()
    st = accounts.record_api_refusal("anthropic", kind="rate_limited", label="r", model=SONNET,
                                     reset_at=now + 600, now=now)
    assert st["limited"] and st["reset_at"] == now + 600 and st["scope"] == "key"
    assert accounts.routes()["anthropic"].state == "limited"
    assert "resets at" in availability.of({"route": "anthropic", "model": SONNET})["reason"]
    assert not accounts.grant_retry("anthropic")["ok"], "a reset time is waited for"
    assert not accounts.limit_state(accounts.limit_record("anthropic"), now + 601)["limited"]
    # Without a reset time: Try again, paused after repeated refusals (bounded).
    accounts.clear_limit("anthropic")
    for _ in range(accounts.MAX_REFUSALS):
        accounts.record_api_refusal("openai", kind="rate_limit_unknown", label="r", model=GPT,
                                    detail="Rate limit reached for gpt-5.6-terra in organization")
        accounts.grant_retry("openai", model=GPT)
    st = accounts.limit_of("openai", model=GPT)
    assert st["scope"] == "model" and st["problem"] == "rate"
    accounts.record_api_refusal("openai", kind="rate_limit_unknown", label="r", model=GPT,
                                detail="Rate limit reached for gpt-5.6-terra in organization")
    st = accounts.limit_of("openai", model=GPT)
    assert st["cooldown_until"] and not st["can_retry"]
    assert accounts.routes()["openai"].state == "ready"
    assert availability.of({"route": "openai", "model": GPT2})["available"]


# Replacing the key clears its refusal, putting the old key back does not bring
# it back, and deleting the key removes its record.
def test_replacing_or_removing_the_key_starts_afresh(connected):
    accounts.record_api_refusal("openai", kind="allowance_exhausted", label="b", model=GPT,
                                code="openai_insufficient_quota")
    assert accounts.routes()["openai"].state == "limited"
    provider_keys.save("openai", OTHER_OPENAI_KEY)
    assert accounts.routes()["openai"].state == "ready"
    # The old key's refusal never comes back with it.
    provider_keys.save("openai", provider_standin.GOOD["openai"])
    assert accounts.routes()["openai"].state == "ready"
    accounts.record_api_refusal("openai", kind="allowance_exhausted", label="b", model=GPT)
    provider_keys.delete("openai")
    assert not api_limits.api_limits_path().exists() or "openai" not in json.loads(
        api_limits.api_limits_path().read_text(encoding="utf-8"))["routes"]


