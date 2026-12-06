# tests/providers/test_route_policy.py
# Purpose: Checks the provider rules Haskap's connections are held to
#   (docs/models/providers-policy.md, harness.providers.route_policy).
# Used by: pytest (scripts/run_tests.py collects it).
#
# A way into a connection that its provider's rules do not let Haskap use is
# restricted everywhere at once, from the same records, and nothing is sent on
# it:
# - the Kimi Code membership key alone (Haskap's own client): the connection is
#   Unavailable with "Not available in Haskap: ...", on its card, in every
#   model's answer, in the run snapshot and in the agent pickers (not offered);
#   the key, the saved agent profiles that name the connection and their order
#   are kept;
# - the Kimi sign-in (the Kimi Code CLI) is not restricted, saved key or not;
# - a whole connection restricted (the rule for any future verdict) is refused
#   by the broker before a runtime starts, and by the proxy before a byte is
#   sent;
# - the Claude sign-in relayed through Haskap's page: no Claude Code process
#   starts and no code is accepted; the card offers Claude Code's own terminal
#   sign-in instead, and the route stays usable once Claude Code is signed in;
# - the local-only lift that lets the dormant paths be tested against
#   stand-ins is ignored by any process that can reach a provider.

from __future__ import annotations

import json
import time
import urllib.error
import urllib.request

import pytest

from harness.agents import chain as chain_mod
from harness.providers import accounts, availability, connections, route_policy
from harness.runtime import agent_profiles as ap
from harness.runtime import provider_keys
from harness.runtime import proxy as proxy_mod
from harness.subscription import broker, claude_signin, kimi_server, kimi_signin
from tests.support import kimi_standin
from tests.support.limit_world import KIMI_KEY

KIMI_MODEL = "kimi-code/kimi-for-coding"


# Autouse fixture: removes HASKAP_POLICY_LIFT so every test sees the product's
# own rules (tests of the dormant paths lift them in their own modules,
# tests/support/policy_lift.py).
@pytest.fixture(autouse=True)
def _no_lift(monkeypatch):
    monkeypatch.delenv("HASKAP_POLICY_LIFT", raising=False)


# Marks the Kimi Code CLI as installed and saves a connected Kimi sign-in
# account.
def _kimi_signed_in(monkeypatch) -> None:
    monkeypatch.setattr(kimi_server, "installed", lambda: {"version": "t", "standin": True})
    kimi_signin._save_account({"version": 1, "state": "connected", "nickname": "Owner",
                               "level": "Andante", "region": "global", "account": "0123abcd",
                               "connected_at": time.time() - 60, "models": ["kimi-for-coding"]})


# Returns an OpenAI model from the known catalogue as a backup selection.
def _known_api_backup() -> dict:
    from harness.catalog.enforcement import known_models

    model = next(m for m in known_models() if m.startswith("openai/"))
    return {"route": "openai", "model": model}


# ------------------------------------------------------------------ Kimi Code membership key

# Boundary: the Kimi Code membership key alone. With only the key saved, the
# route is restricted and unusable with the rule's reason on every model, its
# card and the run snapshot; a run would not reach Kimi Code with it, and the
# key itself is kept.
def test_the_membership_key_alone_is_unavailable_everywhere_and_kept():
    provider_keys.save("kimi-code", KIMI_KEY)
    assert kimi_signin.account() is None
    r = accounts.routes()["kimi-code"]
    assert r.state == "restricted" and not r.usable and r.connected
    assert r.reason.startswith(route_policy.PREFIX)
    # Every model on it, with or without a role's needs.
    for needs in ((), ("tool_calls",)):
        a = availability.of({"route": "kimi-code", "model": KIMI_MODEL}, needs)
        assert (a["available"], a["kind"], a["reason"]) == (False, "restricted", r.reason)
    # The card: Unavailable with that reason, the key kept (masked), the rule named.
    card = next(e for c in connections.cards() for e in c["routes"] if e["id"] == "kimi-code")
    assert card["status"] == "Unavailable" and card["status_reason"] == r.reason
    # Kimi Code's one rule is named on its card: the key from Haskap's own client.
    assert card["masked"] and {p["mode"] for p in card["policy"]} == {route_policy.CLIENT}
    assert all(not m["available"] for m in card["models"])
    # The snapshot a sandboxed run reads, and the run's own decision on it.
    snap = chain_mod.snapshot(["kimi-code"])
    assert snap["kimi-code"]["state"] == "restricted"
    # How a run would reach Kimi Code: not with the key.
    assert kimi_signin.via() == ""
    # The key itself is untouched.
    assert provider_keys.effective_key("kimi-code")[0] == KIMI_KEY


# A profile saved on the membership key while the rule was lifted keeps its
# chain and order but its Kimi Code entry is ineligible, the backup is used,
# the pickers do not offer the route, and a new choice on it is refused with
# the rule's reason.
def test_the_pickers_do_not_offer_it_and_a_saved_profile_keeps_it_ineligible(monkeypatch):
    # Saved while the key was usable (the dormant path, lifted in this
    # local-only process), then the rule applies.
    backup = _known_api_backup()
    provider_keys.save("kimi-code", KIMI_KEY)
    provider_keys.save("openai", "sk-route-policy-test-openai-000000000000")
    monkeypatch.setenv("HASKAP_POLICY_LIFT", "kimi-code:client")
    ap.save("builder", {"route": "kimi-code", "model": KIMI_MODEL}, [backup])
    monkeypatch.delenv("HASKAP_POLICY_LIFT")

    opts = availability.options("builder")
    assert opts and not any(o["route"] == "kimi-code" for o in opts)
    cfg = ap.get("builder")
    assert [s["route"] for s in cfg.chain()] == ["kimi-code", "openai"], "kept, in order"
    view = ap.view("builder")
    first = view["chain"][0]
    assert (first["available"], first["kind"]) == (False, "restricted")
    assert first["reason"].startswith(route_policy.PREFIX)
    # The saved backup is what the agent would use.
    assert view["status"]["route"] == "openai"
    # Saving the profile again, as it is, keeps the entry.
    ap.save("builder", {"route": "kimi-code", "model": KIMI_MODEL}, [backup])
    assert [s["route"] for s in ap.get("builder").chain()] == ["kimi-code", "openai"]
    # A new choice on it is refused with the rule's reason.
    with pytest.raises(ap.SelectionRefused) as exc:
        ap.save("research", {"route": "kimi-code", "model": KIMI_MODEL})
    assert exc.value.problems[0]["message"].startswith(route_policy.PREFIX)


# With a Kimi Code sign-in, the route is ready and offered even though a
# membership key is also saved, and the sign-in is how it is reached.
def test_the_kimi_signin_is_not_restricted_and_a_saved_key_stays_unused(monkeypatch):
    provider_keys.save("kimi-code", KIMI_KEY)
    _kimi_signed_in(monkeypatch)
    # The sign-in is usable as it is: nothing to acknowledge, nothing lifted
    # (tests/providers/test_no_acknowledgement.py).
    r = accounts.routes()["kimi-code"]
    assert r.state == "ready", r.reason
    assert availability.of({"route": "kimi-code", "model": KIMI_MODEL}, ())["available"]
    assert kimi_signin.via() == "signin"
    assert any(o["route"] == "kimi-code" for o in availability.options("builder"))


# ------------------------------------------------------------------ a whole connection

# Boundary: a whole connection restricted by a rule. The broker refuses the
# session before any runtime starts (PlanSessionError with the policy code),
# the key is kept, and no other connection is affected.
def test_a_restricted_connection_starts_no_runtime_and_keeps_what_was_saved(monkeypatch):
    rule = route_policy.Restriction("glm-coding", "", route_policy.PROHIBITED,
                                    "a test rule.", "a test blocker")
    monkeypatch.setattr(route_policy, "RESTRICTIONS", (rule,))
    provider_keys.save("glm-coding", "0123456789abcdef0123456789abcdef.RoutePolicyTest")
    r = accounts.routes()["glm-coding"]
    assert (r.state, r.reason) == ("restricted", route_policy.PREFIX + "a test rule.")
    assert broker._route_refusal("glm-coding") == r.reason
    s = broker.Session(provider=broker.GLM, model="glm-5.3", instructions="x", tools_socket=None)
    with pytest.raises(broker.PlanSessionError) as exc:
        s.open()
    assert exc.value.failure.code == route_policy.CODE
    assert s.server is None, "no runtime was started"
    assert provider_keys.effective_key("glm-coding")[0], "the key is kept"
    # The other connections are untouched.
    assert all(r.state != "restricted" for k, r in accounts.routes().items() if k != "glm-coding")


# Boundary: a restricted API connection at the egress proxy. A request with a
# valid run token is refused with 403 and the Kimi Platform stand-in sees
# nothing.
def test_a_restricted_api_connection_is_refused_at_the_proxy(tmp_path, monkeypatch):
    srv = kimi_standin.start()
    monkeypatch.setitem(proxy_mod.UPSTREAM, "kimi", srv.base + "/v1")
    rule = route_policy.Restriction("kimi", "", route_policy.UNRESOLVED, "a test rule.", "b")
    monkeypatch.setattr(route_policy, "RESTRICTIONS", (rule,))
    p = proxy_mod.Proxy({"KIMI_API_KEY": "sk-test-kimi-platform-000000000000"},
                        log_path=tmp_path / "run-a" / "proxy.jsonl", run_id="run-a").start()
    try:
        token, _ = p.state.mint(role="spec", call_id="call-a", adapter="kimi")
        req = urllib.request.Request(p.base_url + "/chat/completions", method="POST",
                                     data=json.dumps({"model": "kimi-k2", "messages": []}).encode(),
                                     headers={"Content-Type": "application/json",
                                              "Authorization": f"Bearer {token}"})
        with pytest.raises(urllib.error.HTTPError) as exc:
            urllib.request.urlopen(req, timeout=20)
    finally:
        p.stop()
        srv.shutdown()
    assert exc.value.code == 403 and srv.seen == []


# ------------------------------------------------------------------ Claude sign-in relay

# Boundary: the Claude sign-in relay. The page starts no Claude Code process,
# returns Claude Code's own terminal command with the rule's reason, and a code
# submitted through the page is refused.
def test_the_claude_signin_is_claude_codes_own_in_a_terminal():
    from tests.support.claude_fixture import reset_state

    # As a fresh process has it: an earlier test in this worker may have left
    # its own finished sign-in process in the module.
    reset_state()
    out = claude_signin.start()
    rule = route_policy.restriction("claude-code", route_policy.SIGNIN_RELAY)
    assert out["status"] == "terminal" and out["error"] == rule.reason
    assert "auth login --claudeai" in out["terminal"] and "CLAUDE_CONFIG_DIR=" in out["terminal"]
    assert claude_signin._proc is None, "no Claude Code process was started by the page"
    assert claude_signin.view() == {"status": "none"}
    refused = claude_signin.submit("a-code-from-anthropics-page")
    assert refused["error"] == rule.reason
    flow = connections._signin("claude-code")
    assert flow["relay"] is False and flow["terminal"] == out["terminal"]


# A Claude Code signed in from a terminal is ready and its model available.
def test_a_claude_code_signed_in_from_a_terminal_is_still_usable(monkeypatch):
    from tests.support.limit_world import connect

    sel = connect(monkeypatch, "claude-code")
    assert accounts.routes()["claude-code"].state == "ready"
    assert availability.of(sel, ())["available"]


# ------------------------------------------------------------------ the lift

# Boundary: the policy lift. HASKAP_POLICY_LIFT removes a rule only in a
# local-only process; with HASKAP_LOCAL_ONLY=0 the rules apply again.
def test_the_lift_is_ignored_where_a_provider_can_be_reached(monkeypatch):
    provider_keys.save("kimi-code", KIMI_KEY)
    monkeypatch.setenv("HASKAP_POLICY_LIFT", "kimi-code:client,claude-code:signin_relay")
    assert route_policy.restriction("kimi-code", route_policy.CLIENT) is None
    monkeypatch.setenv("HASKAP_LOCAL_ONLY", "0")
    assert route_policy.restriction("kimi-code", route_policy.CLIENT) is not None
    assert route_policy.restriction("claude-code", route_policy.SIGNIN_RELAY) is not None
    assert route_policy.reason("kimi-code", route_policy.CLIENT).startswith(route_policy.PREFIX)
