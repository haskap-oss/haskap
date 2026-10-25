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

from harness.agents import chain
from harness.providers import accounts, api_limits, availability, connections
from harness.record.budget import BudgetExceeded
from harness.runtime import provider_keys
from tests.support import chain_world as cw
from tests.support import kimi_standin, provider_standin
from tests.support.chain_world import agent, entry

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


# Returns a ChainWorld for one research agent with the given chain entries;
# `allowance` goes to the definition, other keywords to ChainWorld.
def _run(tmp_path, config, monkeypatch, run_id, *chain_entries, **kw):
    return cw.ChainWorld(tmp_path, config, cw.definition({"research": agent(
        "research", *chain_entries)}, **{k: kw.pop(k) for k in ("allowance",) if k in kw}),
        monkeypatch, run_id=run_id, **kw)


# Returns the route's card and the card's entry for `model`.
def _card_model(route: str, model: str) -> dict:
    card = next(r for c in connections.cards() for r in c["routes"] if r["id"] == route)
    return card, next(m for m in card["models"] if m["ref"] == model)


# A balance refusal on OpenAI moves run 1 to Anthropic and is kept for the key
# (fingerprinted, no secret) with no reset time; run 2 skips OpenAI unsent;
# repeated refusals never pause Try again; Try again sends nothing itself; run
# 3's completed call ends the record and the model is Available again.
def test_a_balance_refusal_is_kept_skipped_by_the_next_run_and_ended_by_try_again_and_a_real_call(
        tmp_path, config, monkeypatch, apis, connected):
    # Run 1: OpenAI says the balance is used up; the chain moves to Anthropic.
    apis.fail["openai"] = cw.insufficient_quota()
    w1 = _run(tmp_path, config, monkeypatch, "run-1", entry("openai", GPT), entry("anthropic", SONNET))
    out, _ = w1.call("research")
    assert out is not None
    assert w1.route_calls() == [("openai", GPT), ("anthropic", SONNET)]
    sent_to_openai = len(apis.posts("openai"))
    assert sent_to_openai >= 1

    # Kept for the key, with no secret in the record, and read everywhere.
    raw = json.loads(api_limits.api_limits_path().read_text())
    assert provider_standin.GOOD["openai"] not in json.dumps(raw)
    rec = raw["routes"]["openai"]
    assert rec["key_fingerprint"] == api_limits.fingerprint("openai")
    assert rec["limit"]["problem"] == "balance" and rec["limit"]["code"] == "openai_insufficient_quota"
    route = accounts.routes()["openai"]
    assert route.state == "limited" and route.limit["persistent"] and route.limit["can_retry"]
    assert route.limit["reset_at"] is None, "no reset time is invented for a balance"
    a = availability.of({"route": "openai", "model": GPT})
    assert (a["state"], a["kind"]) == ("Unavailable", "limited")
    assert "OpenAI says the account's balance is used up" in a["reason"]
    card, gpt = _card_model("openai", GPT)
    assert gpt["state"] == "Unavailable" and "balance" in gpt["reason"]
    assert card["limit"]["unknown_reset"] and card["limit"]["can_retry"], "the card offers Try again"
    assert availability.of({"route": "anthropic", "model": SONNET})["available"], "only that key"

    # Run 2: the entry is skipped without a request; the chain goes on in order.
    apis.fail.clear()
    w2 = _run(tmp_path, config, monkeypatch, "run-2", entry("openai", GPT), entry("anthropic", SONNET))
    out, _ = w2.call("research")
    assert out is not None and w2.route_calls() == [("anthropic", SONNET)]
    assert len(apis.posts("openai")) == sent_to_openai, "nothing was sent to the refused key"
    [hop] = w2.transitions()
    assert (hop["from_route"], hop["to_route"], hop["outcome"]) == ("openai", "anthropic", "switched")
    assert hop["cause"]["code"] == "openai_insufficient_quota" and hop["cause"]["class"] == chain.LIMIT

    # Repeated refusals of a balance never pause Try again (the person tops up and says so).
    for _ in range(accounts.MAX_REFUSALS + 1):
        assert accounts.grant_retry("openai")["granted"]
        accounts.record_api_refusal("openai", kind="allowance_exhausted", label="x", model=GPT,
                                    code="openai_insufficient_quota")
    assert accounts.limit_of("openai")["cooldown_until"] is None
    assert accounts.limit_of("openai")["can_retry"]

    # Try again: one real attempt is allowed and nothing is sent to allow it.
    got = accounts.grant_retry("openai")
    assert got["ok"] and got["granted"]
    assert len(apis.posts("openai")) == sent_to_openai
    assert availability.of({"route": "openai", "model": GPT})["available"]

    # Run 3: the next real use succeeds, which ends the record: Available everywhere.
    w3 = _run(tmp_path, config, monkeypatch, "run-3", entry("openai", GPT), entry("anthropic", SONNET))
    out, _ = w3.call("research")
    assert out is not None and w3.route_calls() == [("openai", GPT)]
    assert len(apis.posts("openai")) == sent_to_openai + 1
    route = accounts.routes()["openai"]
    assert route.state == "ready" and route.limit is None and not route.model_limits
    assert not api_limits.api_limits_path().exists() or "openai" not in json.loads(
        api_limits.api_limits_path().read_text())["routes"]
    _card, gpt = _card_model("openai", GPT)
    assert gpt["state"] == "Available"


# A model the account is not given is kept for that model only: the key stays
# ready and its other model Available; the next run skips it, and Try again for
# that model lets one call through, which ends the record.
def test_a_model_the_account_is_not_given_is_kept_for_that_model_only(
        tmp_path, config, monkeypatch, apis, connected):
    apis.fail["openai/gpt-5.6-terra"] = model_not_found("gpt-5.6-terra")
    w = _run(tmp_path, config, monkeypatch, "run-1", entry("openai", GPT), entry("openai", GPT2))
    out, _ = w.call("research")
    assert out is not None and w.route_calls() == [("openai", GPT), ("openai", GPT2)]

    route = accounts.routes()["openai"]
    assert route.state == "ready" and route.limit is None, "the key itself is fine"
    assert set(route.model_limits) == {"gpt-5.6-terra"}
    a = availability.of({"route": "openai", "model": GPT})
    assert not a["available"] and "not available to the account" in a["reason"]
    assert availability.of({"route": "openai", "model": GPT2})["available"]
    _card, gpt2 = _card_model("openai", GPT2)
    assert gpt2["state"] == "Available"

    # The next run does not ask for it; Try again for that model lets one call through.
    apis.fail.clear()
    w2 = _run(tmp_path, config, monkeypatch, "run-2", entry("openai", GPT), entry("openai", GPT2))
    w2.call("research")
    assert w2.route_calls() == [("openai", GPT2)]
    got = accounts.grant_retry("openai", model=GPT)
    assert got["granted"] and availability.of({"route": "openai", "model": GPT})["available"]
    w3 = _run(tmp_path, config, monkeypatch, "run-3", entry("openai", GPT), entry("openai", GPT2))
    w3.call("research")
    assert w3.route_calls() == [("openai", GPT)]
    assert not accounts.routes()["openai"].model_limits


# Haskap's own allowance running out (no allowance for the paid backup, or a
# ledger that cannot admit the first call) sends nothing to Anthropic and records no
# refusal for it (the primary's own OpenAI refusal is not checked here).
def test_haskaps_own_allowance_running_out_writes_nothing(
        tmp_path, config, monkeypatch, apis, connected):
    # No allowance approved for the paid backup: it is skipped for spending, not refused.
    apis.fail["openai"] = cw.insufficient_quota()
    w = _run(tmp_path, config, monkeypatch, "run-1", entry("openai", GPT),
             entry("anthropic", SONNET), allowance=False)
    with pytest.raises(Exception):  # noqa: B017 - how the chain ends is not under test here
        w.call("research")
    assert apis.posts("anthropic") == []
    assert accounts.routes()["anthropic"].state == "ready"
    assert api_limits.record("anthropic") == {"key_fingerprint": api_limits.fingerprint("anthropic"),
                                              "limit": None, "models": {}}
    # A run whose ledger cannot admit even the first call: nothing is asked, nothing kept.
    apis.fail.clear()
    w2 = _run(tmp_path / "b", config, monkeypatch, "run-2", entry("anthropic", SONNET),
              ceiling=1e-7)
    with pytest.raises(BudgetExceeded):
        w2.call("research")
    assert apis.posts("anthropic") == []
    assert accounts.routes()["anthropic"].state == "ready"
    assert api_limits.record("anthropic")["limit"] is None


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
        api_limits.api_limits_path().read_text())["routes"]


# A sandboxed run reports a refusal through its broker, which keeps it only for
# the key the run began with; after a key replacement the outcome is not kept,
# and a wrong broker key is refused.
def test_a_sandboxed_run_reports_through_its_broker_for_the_key_it_started_with(
        tmp_path, monkeypatch, connected):
    from harness.subscription import broker as broker_mod
    from harness.subscription import classify

    fps = broker_mod._key_fingerprints("")
    assert fps["openai"] == api_limits.fingerprint("openai") and "kimi" in fps
    sock = tmp_path / "b.sock"
    b = broker_mod.Broker(sock, tmp_path, [tmp_path], key="k" * 20, models=set(),
                          key_fingerprints=fps)
    try:
        monkeypatch.setenv(broker_mod.SOCKET_ENV, str(sock))
        monkeypatch.setenv(broker_mod.KEY_ENV, "k" * 20)
        monkeypatch.setenv(chain.CHAIN_ROUTES_ENV, "{}")
        from harness.runtime.sandbox import MARKER

        monkeypatch.setenv(MARKER, "1")
        cause = chain.cause_of(classify.Failure(classify.EXHAUSTED, "no money", 429,
                                                "openai_insufficient_quota"))
        assert chain.remember_api_outcome("openai", GPT, cause)
        assert accounts.limit_of("openai")["problem"] == "balance"
        # A key replaced since the run began: its outcome is not the new key's.
        provider_keys.save("openai", OTHER_OPENAI_KEY)
        assert not chain.remember_api_outcome("openai", GPT, cause)
        assert accounts.limit_of("openai")["limited"] is False
        # A wrong broker key is refused.
        monkeypatch.setenv(broker_mod.KEY_ENV, "x" * 20)
        assert not broker_mod.report_key_outcome("kimi", "failed", {"kind": "allowance_exhausted"})
    finally:
        b.stop()


# The Task Planner's next_entry skips a key its provider refused, recording the
# balance reason, and picks the next entry.
def test_the_task_planner_does_not_ask_a_key_its_provider_refused(connected):
    from harness.agents import spec

    accounts.record_api_refusal("openai", kind="allowance_exhausted", label="b", model=GPT,
                                code="openai_insufficient_quota")
    gate = type("Gate", (), {"blocks": {}, "chains": {}, "allowance_usd": 1.0})()
    tried: list = []
    got = spec.next_entry([{"route": "openai", "model": GPT},
                           {"route": "anthropic", "model": SONNET}], 0, tried, gate)
    assert got == 1
    assert tried[0]["route"] == "openai" and "balance is used up" in tried[0]["reason"]
