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

import pytest

from harness.providers import accounts, eligibility
from harness.runtime import dispatch_gate, provider_keys
from tests.support import chain_world as cw
from tests.support import limit_world as lw
from tests.support import provider_standin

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


