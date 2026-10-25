# tests/spending/test_disabled_routes_not_dispatched.py
# Purpose: Checks that a turned-off connection and an unauthorized paid API route are never
#   dispatched, whatever a saved chain or a recommendation says, and that recommending changes no
#   switch and no spending authorization.
# Used by: pytest (scripts/run_tests.py collects it).
# What it must hold, as behaviour (stand-in providers behind the egress proxy; nothing reaches a
# provider):
# - a saved chain whose primary is a subscription turned off and whose backup is a paid API with
#   no approved allowance makes no request at all: the subscription's runtime is never started,
#   the API stand-in receives nothing, and each entry is recorded as passed over for its reason
#   (turned off: permission; the paid backup: spending);
# - the one eligibility rule (harness.providers.eligibility.entry) gives the same answer as the
#   send-point decision (dispatch_gate.decide) for every switch state, position and allowance;
# - Apply recommended setup, the run suggestion and a catalogue refresh never set a switch, never
#   enable paid web search, and never write a spending approval.

from __future__ import annotations

import hashlib

import pytest

from harness.agents import chain
from harness.providers import accounts, catalog_refresh, eligibility
from harness.runtime import agent_profiles as ap
from harness.runtime import dispatch_gate, provider_keys, search_settings
from harness.runtime import profile_defaults as pd
from tests.support import chain_world as cw
from tests.support import kimi_standin, provider_standin
from tests.support import limit_world as lw
from tests.support.chain_world import agent, definition, entry

SONNET = "anthropic/claude-sonnet-5-5"


# The Anthropic and OpenAI API stand-in behind the egress proxy, with the API keys saved the way
# a person saves them; closed after the test.
@pytest.fixture
def apis(tmp_path, monkeypatch):
    monkeypatch.chdir(tmp_path)
    for name in ("ANTHROPIC_API_KEY", "OPENAI_API_KEY", "KIMI_API_KEY"):
        monkeypatch.delenv(name, raising=False)
    srv = cw.Apis(monkeypatch)
    provider_keys.save("anthropic", provider_standin.GOOD["anthropic"])
    provider_keys.save("openai", provider_standin.GOOD["openai"])
    yield srv
    srv.close()


# Returns the SHA-256 of a file's bytes, or "" when it does not exist.
def digest(path) -> str:
    return hashlib.sha256(path.read_bytes()).hexdigest() if path.exists() else ""


# A saved chain: the Claude subscription (turned off) then the Anthropic API (paid, no allowance
# approved for the run). The call stops without a single request; both entries are recorded as
# passed over, for permission and for spending.
def test_a_turned_off_primary_and_an_unapproved_paid_backup_send_nothing(
        tmp_path, config, monkeypatch, apis):
    lw.connect(monkeypatch, "claude-code")
    accounts.set_permitted("claude-code", False)
    started: list = []
    from harness.subscription import claude_code

    monkeypatch.setattr(claude_code, "run", lambda *a, **k: started.append(a) or (_ for _ in ())
                        .throw(AssertionError("Claude Code started for a turned-off connection")))
    w = cw.ChainWorld(tmp_path, config, definition(
        {"research": agent("research", entry("claude-code", SONNET), entry("anthropic", SONNET))},
        allowance=False), monkeypatch)
    with pytest.raises(chain.paused_class()) as stop:
        w.call("research")
    assert stop.value.reason == "credentials", "a pause for the person, not a model failure"
    assert apis.posts() == [] and started == [], "no request on either entry"
    assert w.route_calls() == []
    [hop] = w.transitions()
    assert (hop["from_route"], hop["to_route"], hop["outcome"]) == ("claude-code", "anthropic",
                                                                    "skipped")
    assert hop["cause"]["code"] == "permitted"
    assert hop["constraints"]["spending"]["ok"] is False
    [ex] = w.events("chain_exhausted")
    assert [(e["route"], e["outcome"], e["failed_checks"]) for e in ex["entries"]] == [
        ("claude-code", "skipped", ["permitted"]), ("anthropic", "skipped", ["spending"])]
    rts = accounts.routes()
    for i, sel in enumerate(({"route": "claude-code", "model": SONNET},
                             {"route": "anthropic", "model": SONNET})):
        got = eligibility.entry(sel, profile="research", rts=rts, where="run", approved_usd=0.0,
                                position=i)
        assert not got["eligible"], sel
    assert eligibility.entry({"route": "anthropic", "model": SONNET}, profile="research",
                             rts=rts, where="run", approved_usd=0.0, position=1)["kind"] == \
        "spending"


# The eligibility rule and the send-point decision agree for every switch state, position and
# allowance on a paid API and a subscription.
def test_eligibility_agrees_with_the_send_point_decision(tmp_path, monkeypatch, apis):
    lw.connect(monkeypatch, "claude-code")
    cases = []
    for route in ("anthropic", "claude-code"):
        for on in (True, False):
            accounts.set_permitted(route, on)
            rts = accounts.routes()
            for position in (0, 1):
                for usd in (0.0, 2.5):
                    sel = {"route": route, "model": SONNET}
                    got = eligibility.entry(sel, profile="research", rts=rts, where="run",
                                            approved_usd=usd, position=position)
                    d = dispatch_gate.decide(route, auth=dispatch_gate.Authorization(
                        position=position, approved_usd=usd, where="run", in_run=True))
                    cases.append((route, on, position, usd, got["eligible"], d.ok))
                    assert got["eligible"] == d.ok, cases[-1]
            accounts.set_permitted(route, True)
    # A paid API is eligible in a run only with an approved allowance above 0.
    assert [c[4] for c in cases if c[0] == "anthropic" and c[1]] == [False, True, False, True]
    assert not any(c[4] for c in cases if not c[1]), "a turned-off connection never"


# Apply recommended setup, the run suggestion and a catalogue refresh change no switch, enable no
# paid web search and write no spending approval; a turned-off connection stays off and out of
# every proposal.
def test_recommending_never_sets_a_switch_or_an_authorization(tmp_path, monkeypatch, apis):
    kimi = cw.KimiApi(monkeypatch)
    try:
        provider_keys.save("kimi", kimi_standin.PLATFORM_KEY)
        lw.connect(monkeypatch, "claude-code")
        accounts.set_permitted("openai", False)
        perms = accounts.permissions()
        switches = digest(accounts._permissions_path())
        search = search_settings.saved()
        out = pd.apply(by="ui")
        assert out["changes"], "something was applied"
        pd.suggest_for_run([{"id": "builder", "profile": "builder",
                             "chain": [{"route": "anthropic", "model": SONNET}]}],
                           {"work": ["scientific_analysis"]}, allow_api=False)
        catalog_refresh.refresh(why="user")
        assert accounts.permissions() == perms and digest(accounts._permissions_path()) == switches
        assert search_settings.saved() == search
        from harness.paths import config_dir, state_dir

        for root in (config_dir(), state_dir()):
            for f in root.rglob("*.json"):
                assert "allowance_approved" not in f.read_text(errors="replace"), f
        for pid in [p.id for p in ap.PROFILES]:
            got = ap.get(pid)
            for sel in got.chain() if got else ():
                assert sel["route"] != "openai", (pid, "a turned-off connection is never proposed")
        assert chain.kind_of("anthropic") == "api"
    finally:
        kimi.close()
