# tests/entries/test_proxy_grants.py
# Purpose: Pins how the proxy's grants behave today (minted tokens resolve to their grant,
#   tokens are unique, unknown tokens resolve to nothing), as the baseline that grant
#   expiry and revocation for catalog entries are added on top of.
# Used by: pytest (scripts/run_tests.py collects it).

from __future__ import annotations

from harness.runtime import proxy


def _state() -> proxy.ProxyState:
    return proxy.ProxyState({}, generations={})


def test_minted_token_resolves_to_its_grant():
    s = _state()
    token, grant_id = s.mint(role="builder", builder_id="b1", call_id="c1", adapter="openai")
    g = s.grant_for(token)
    assert g is not None
    assert (g.grant_id, g.role, g.builder_id, g.call_id, g.adapter) == (
        grant_id, "builder", "b1", "c1", "openai")
    assert token.startswith("hx-") and grant_id.startswith("grant-")


def test_tokens_and_grant_ids_are_unique():
    s = _state()
    minted = [s.mint(role="r") for _ in range(50)]
    assert len({t for t, _ in minted}) == 50
    assert len({g for _, g in minted}) == 50


def test_unknown_token_resolves_to_nothing():
    s = _state()
    s.mint(role="r")
    assert s.grant_for("hx-not-a-token") is None
    assert s.grant_for("") is None
