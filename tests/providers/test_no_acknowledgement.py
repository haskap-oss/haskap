# tests/providers/test_no_acknowledgement.py
# Purpose: Checks that no acknowledgement gates a connection
#   (harness.providers.route_policy, docs/models/providers-policy.md).
# Used by: pytest (scripts/run_tests.py collects it).
#
# Where a provider's rules leave Haskap's use open, the connection is usable and
# its card carries one compact Warning; where they do not permit it, it is
# restricted, and no click lifts that.
# - A Kimi Code sign-in (the Kimi Code CLI) and a GLM Coding Plan key are usable
#   as soon as they are there: ready, Available for their models, offered by
#   the pickers, with no acknowledgement on record and nothing lifted.
# - An acknowledgement an earlier version recorded in the providers file
#   changes nothing, whatever it names.
# - The endpoints that recorded one (POST /api/providers/<route>/acknowledge,
#   .../kimi-code/extra-usage/confirm) answer 404 and change no file.
# - The restrictions remain: the Kimi membership key alone is "Not available in
#   Haskap", the Claude sign-in is not relayed through Haskap's page, and a
#   run's egress proxy and the broker send nothing on a restricted way in.
# - The card: exactly one Warning per subscription, and no Acknowledge button,
#   no checkbox and no Extra Usage confirmation anywhere on the providers page.
# The suite lifts nothing for these (tests/conftest.py); each test also clears
# any lift a module may have left. The signed-in accounts are simulated in this
# process: no runtime is started and nothing is sent to any provider.

from __future__ import annotations

import hashlib
import json
import time
import urllib.error
import urllib.request
from pathlib import Path

import pytest

from harness.providers import accounts, availability, connections, route_policy
from harness.runtime import provider_keys
from harness.runtime import proxy as proxy_mod
from harness.subscription import broker, claude_signin, kimi_server, kimi_signin
from tests.support import kimi_standin
from tests.support.browser import CHROME
from tests.support.limit_world import KIMI_KEY

GLM_KEY = "0123456789abcdef0123456789abcdef.NoAcknowledgement"
GLM_MODEL = "glm-coding/glm-5.3"
KIMI_MODEL = "kimi-code/kimi-for-coding"
SUBSCRIPTIONS = ("claude-code", "chatgpt", "kimi-code", "glm-coding")
# What an earlier version wrote when a person acknowledged (route:mode, the
# assessment acknowledged, when), and, beyond what it ever wrote, the two
# restrictions that remain: neither may be lifted by such a record.
OLD_RECORD = {"glm-coding:runtime": {"assessed": "2026-10-10", "at": 1_760_000_000.0},
              "kimi-code:runtime": {"assessed": "2026-10-10", "at": 1_760_000_000.0},
              "kimi-code:client": {"assessed": "2026-10-10", "at": 1_760_000_000.0},
              "claude-code:signin_relay": {"assessed": "2026-10-10", "at": 1_760_000_000.0}}


# Autouse fixture: removes HASKAP_POLICY_LIFT so every test sees the product's
# own rules.
@pytest.fixture(autouse=True)
def _no_lift(monkeypatch):
    # The product's own rules: nothing lifted.
    monkeypatch.delenv("HASKAP_POLICY_LIFT", raising=False)


# Reports Claude Code as installed at `home` (the GLM Coding Plan runs through
# it), without starting it.
def _claude_installed(monkeypatch, home: Path) -> None:
    # The GLM Coding Plan runs through Claude Code: present (not started).
    from harness.subscription import claude_code

    monkeypatch.setattr(claude_code, "installed", lambda: {"version": "t", "home": home,
                                                           "binary": home / "claude"})


# Marks the Kimi Code CLI as installed and saves a connected Kimi sign-in
# account.
def _kimi_signed_in(monkeypatch) -> None:
    monkeypatch.setattr(kimi_server, "installed", lambda: {"version": "t", "standin": True})
    kimi_signin._save_account({"version": 1, "state": "connected", "nickname": "Owner",
                               "level": "Andante", "region": "global", "account": "0123abcd",
                               "connected_at": time.time() - 60, "models": ["kimi-for-coding"]})


# Writes OLD_RECORD as the providers file's "acknowledged" entry and asserts
# it is there.
def _write_old_record() -> None:
    with accounts._locked():
        data = accounts._read()
        data["acknowledged"] = dict(OLD_RECORD)
        accounts._write({k: v for k, v in data.items() if k != "version"})
    assert json.loads(accounts._permissions_path().read_text())["acknowledged"] == OLD_RECORD


# Returns what every page and run decides from: the routes, each model's
# answer, the pickers, the cards' status and rules, the policy refusal for each
# route and mode, and the Claude relay refusal.
def _everything() -> dict:
    cards = {e["id"]: {k: e.get(k) for k in ("state", "status", "status_reason", "policy",
                                             "usable", "warning", "warning_label")}
             for c in connections.cards() for e in c["routes"]}
    return {
        "routes": {k: r.view() for k, r in accounts.routes().items()},
        "of": {m: availability.of({"route": m.split("/")[0], "model": m}, ())
               for m in (GLM_MODEL, KIMI_MODEL)},
        "options": availability.options("builder"),
        "cards": cards,
        "refused": {f"{r}:{m}": route_policy.reason(r, m)
                    for r in ("glm-coding", "kimi-code", "claude-code")
                    for m in ("", route_policy.RUNTIME, route_policy.CLIENT,
                              route_policy.SIGNIN_RELAY)},
        "relay": claude_signin.relay_refusal(),
    }


# ------------------------------------------------------------------ (a) usable at once

# A Kimi Code sign-in and a GLM Coding Plan key are ready, Available and offered
# with no acknowledgement on record, no runtime rule on their cards, and using
# them records none.
def test_a_kimi_signin_and_a_glm_coding_plan_key_are_usable_with_no_acknowledgement(
        monkeypatch, tmp_path):
    _claude_installed(monkeypatch, tmp_path)
    provider_keys.save("glm-coding", GLM_KEY)
    _kimi_signed_in(monkeypatch)
    assert "acknowledged" not in accounts._read(), "no acknowledgement on record"

    routes = accounts.routes()
    for route in ("glm-coding", "kimi-code"):
        r = routes[route]
        assert (r.state, r.usable, r.reason) == ("ready", True, ""), (route, r.reason)
        assert route_policy.reason(route, route_policy.RUNTIME) == ""
        assert route_policy.failure(route, route_policy.RUNTIME) is None
    assert kimi_signin.via() == "signin"
    for sel in ({"route": "glm-coding", "model": GLM_MODEL},
                {"route": "kimi-code", "model": KIMI_MODEL}):
        a = availability.of(sel, ())
        assert a["available"], (sel, a)
    offered = {o["route"] for o in availability.options("builder")}
    assert {"glm-coding", "kimi-code"} <= offered, offered
    cards = {e["id"]: e for c in connections.cards() for e in c["routes"]}
    for route in ("glm-coding", "kimi-code"):
        assert cards[route]["status"] == "Available", cards[route]["status_reason"]
        assert all(p["mode"] != route_policy.RUNTIME for p in cards[route]["policy"])
    # Using them recorded nothing either.
    assert "acknowledged" not in accounts._read()


# ------------------------------------------------------------------ (b) an old record

# An acknowledgement record left by an earlier version changes nothing that
# any page or run decides, with Kimi signed in or with only its membership key
# (GLM ready, the key alone restricted, the Claude relay refused).
@pytest.mark.parametrize("kimi", ["signed-in", "membership-key-only"])
def test_an_acknowledgement_left_by_an_earlier_version_changes_nothing(monkeypatch, tmp_path,
                                                                       kimi):
    _claude_installed(monkeypatch, tmp_path)
    provider_keys.save("glm-coding", GLM_KEY)
    if kimi == "signed-in":
        _kimi_signed_in(monkeypatch)
    else:
        provider_keys.save("kimi-code", KIMI_KEY)
    without = _everything()
    _write_old_record()
    with_record = _everything()
    assert with_record == without
    # And what that is: GLM usable; the Kimi membership key alone still not.
    assert without["routes"]["glm-coding"]["state"] == "ready"
    assert without["routes"]["kimi-code"]["state"] == (
        "ready" if kimi == "signed-in" else "restricted")
    assert with_record["relay"], "the Claude page relay stays refused"


# ------------------------------------------------------------------ (c) the old endpoints

# Returns the sha256 of every non-lock file under the given roots, by path.
def _tree(*roots: Path) -> dict[str, str]:
    out = {}
    for root in roots:
        if root.exists():
            for p in sorted(root.rglob("*")):
                if p.is_file() and not p.name.endswith(".lock"):
                    out[str(p)] = hashlib.sha256(p.read_bytes()).hexdigest()
    return out


# The removed acknowledge and Extra Usage endpoints answer 404 to a signed-in
# owner session and change no file in the config, state, data, tickets or runs
# folders.
def test_the_acknowledge_and_extra_usage_endpoints_are_gone_and_change_no_file(tmp_path,
                                                                               monkeypatch):
    import threading

    from harness.config import load_config
    from harness.paths import config_dir, data_dir, state_dir
    from harness.ui import server
    from tests.support import signin

    config_path = Path(__file__).resolve().parents[2] / "config/pipeline.yaml"
    _claude_installed(monkeypatch, tmp_path)
    provider_keys.save("glm-coding", GLM_KEY)
    _kimi_signed_in(monkeypatch)
    config = load_config(config_path).model_copy(update={"runs_root": tmp_path / "runs"})
    srv = server.serve(config=config, config_path=config_path, tickets_root=tmp_path / "tickets",
                       port=0)
    threading.Thread(target=srv.serve_forever, daemon=True).start()
    base = f"http://127.0.0.1:{srv.server_address[1]}"
    try:
        session = signin.owner_session(base)
        # The owner's session works (the 404s below are not a refusal of it).
        status, listing, _ = signin.call(base, "/api/providers", session=session)
        assert status == 200 and listing["providers"]
        routes_before = {k: r.view() for k, r in accounts.routes().items()}
        roots = (config_dir(), state_dir(), data_dir(), tmp_path / "tickets", tmp_path / "runs")
        before = _tree(*roots)
        for path, body in (("/api/providers/glm-coding/acknowledge", {"acknowledged": True}),
                           ("/api/providers/kimi-code/acknowledge", {"acknowledged": True}),
                           ("/api/providers/kimi-code/extra-usage/confirm", {"confirmed": True})):
            status, out, _ = signin.call(base, path, method="POST", body=body,
                                         headers={"Origin": base}, session=session)
            assert status == 404, (path, status, out)
            assert "ok" not in out or out["ok"] is False, out
        after = _tree(*roots)
        changed = sorted(k for k in set(before) | set(after) if before.get(k) != after.get(k))
        assert changed == [], changed
        assert "acknowledged" not in accounts._read()
        assert {k: r.view() for k, r in accounts.routes().items()} == routes_before
    finally:
        srv.shutdown()
        srv.server_close()


# ------------------------------------------------------------------ (d)/(e) restrictions remain

# Boundary: the remaining restrictions, with an old acknowledgement record. The
# Kimi membership key alone is restricted ("Not available in Haskap: ..."),
# unavailable, not offered and not used, and the Claude sign-in relay is
# refused with the rule's reason.
def test_the_restrictions_remain_the_membership_key_alone_and_the_claude_relay(monkeypatch):
    provider_keys.save("kimi-code", KIMI_KEY)
    _write_old_record()
    r = accounts.routes()["kimi-code"]
    assert (r.state, r.usable, r.connected) == ("restricted", False, True)
    assert r.reason.startswith(route_policy.PREFIX) and r.reason.startswith("Not available in Haskap: ")
    a = availability.of({"route": "kimi-code", "model": KIMI_MODEL}, ())
    assert (a["available"], a["kind"]) == (False, "restricted")
    assert not any(o["route"] == "kimi-code" for o in availability.options("builder"))
    assert kimi_signin.via() == ""
    assert claude_signin.relay_refusal(), "the Claude sign-in is not relayed through the page"
    assert claude_signin.relay_refusal() == route_policy.restriction(
        "claude-code", route_policy.SIGNIN_RELAY).reason


# Boundary: the egress proxy. With an old acknowledgement record, a Kimi Code
# membership-key request with a valid run token is refused with 403, the
# stand-in sees nothing, and the failure is a route refusal (a chain moves past
# it), never a limit.
def test_a_run_proxy_still_sends_nothing_with_the_membership_key(tmp_path, monkeypatch):
    _write_old_record()
    srv = kimi_standin.start()
    monkeypatch.setitem(proxy_mod.UPSTREAM, "kimi-code", srv.base + "/coding/v1")
    p = proxy_mod.Proxy({"KIMI_CODE_API_KEY": kimi_standin.CODE_KEY},
                        log_path=tmp_path / "run-p" / "proxy.jsonl", run_id="run-p").start()
    try:
        token, _ = p.state.mint(role="spec", call_id="call-k", adapter="kimi-code")
        req = urllib.request.Request(p.base_url + "/chat/completions", method="POST",
                                     data=json.dumps({"model": "kimi-for-coding",
                                                      "messages": [{"role": "user",
                                                                    "content": "hi"}]}).encode(),
                                     headers={"Content-Type": "application/json",
                                              "Authorization": f"Bearer {token}"})
        with pytest.raises(urllib.error.HTTPError) as exc:
            urllib.request.urlopen(req, timeout=20)
        status = exc.value.code
        failure = p.state.failure_for("call-k")
    finally:
        p.stop()
        srv.shutdown()
    assert status == 403
    assert srv.seen == [], "nothing reached the provider's stand-in"
    assert failure is not None and failure.code == route_policy.CODE
    from harness.agents import chain as chain_mod

    assert failure.code in chain_mod.ROUTE_REFUSALS, "a chain moves past it, never a limit"


# Boundary: the broker. A connection restricted by a rule is refused before any
# runtime starts, even with an old acknowledgement record.
def test_the_broker_still_refuses_a_restricted_connection(monkeypatch, tmp_path):
    _claude_installed(monkeypatch, tmp_path)
    rule = route_policy.Restriction("glm-coding", "", route_policy.UNRESOLVED,
                                    "a test rule.", "a test blocker")
    monkeypatch.setattr(route_policy, "RESTRICTIONS", (rule,))
    provider_keys.save("glm-coding", GLM_KEY)
    _write_old_record()
    assert accounts.routes()["glm-coding"].state == "restricted"
    assert broker._route_refusal("glm-coding") == route_policy.PREFIX + "a test rule."
    s = broker.Session(provider=broker.GLM, model="glm-5.3", instructions="x", tools_socket=None)
    with pytest.raises(broker.PlanSessionError) as exc:
        s.open()
    assert exc.value.failure.code == route_policy.CODE
    assert s.server is None, "no runtime was started"


# ------------------------------------------------------------------ (f) the card

# Provides the journey UI with every subscription simulated as connected (no
# process started) and an old acknowledgement record written; function scope.
@pytest.fixture
def world(journey, monkeypatch):
    from harness.runtime import toolchains
    from harness.subscription import claude_code, codex_runtime, store

    # Stands in for a spawned process that has already exited.
    class Exited:
        # Returns exit status 1.
        def poll(self):
            return 1

    monkeypatch.setattr(journey["state"], "spawn", lambda argv, **kw: Exited())
    monkeypatch.setattr(claude_code, "installed", lambda: {
        "version": "2.1.285", "home": "/nonexistent", "binary": "/nonexistent/claude"})
    monkeypatch.setattr(kimi_server, "installed", lambda: {"version": "2.1.1"})
    monkeypatch.setattr(toolchains, "codex", lambda: Path("/nonexistent/codex"))
    monkeypatch.setattr(claude_signin, "account", lambda: {
        "state": "connected", "email": "owner@example.com", "subscription": "max"})
    real_public = store.public
    monkeypatch.setattr(store, "public", lambda provider, rec=None: (
        {"provider": "openai", "auth_state": "connected", "connected": True,
         "email": "owner@example.com", "plan": "plus"} if provider == "openai"
        else real_public(provider, rec)))
    monkeypatch.setattr(codex_runtime, "known_models", lambda home: {})
    monkeypatch.setattr(kimi_signin, "account", lambda: {
        "account": "k1", "nickname": "moonwalker", "level": "Allegretto", "state": "connected",
        "signin_region": "global", "region": "global"})
    provider_keys.save("glm-coding", GLM_KEY)
    _write_old_record()
    return journey


# On the providers page each subscription card has exactly one Warning, inside
# itself; GLM and the Kimi sign-in are Available; and there is no Acknowledge
# button or text, no checkbox and no Extra Usage control.
@pytest.mark.browser
@pytest.mark.skipif(CHROME is None, reason="no headless Chrome here")
def test_the_card_has_one_warning_per_subscription_and_nothing_to_acknowledge(world, tmp_path):
    from tests.support import signin
    from tests.support.browser import Page

    page = Page(tmp_path / "chrome", width=1280, height=900)
    try:
        signin.open_signed_in(page, world, "/#settings/providers")
        page.js("await until(() => document.getElementById('route-glm-coding')"
                " && document.getElementById('route-kimi-code'), 60000); return 1")
        seen = page.js("const subs = " + json.dumps(list(SUBSCRIPTIONS)) + ";" + """
            return {
              per_route: Object.fromEntries(subs.map(id => {
                const r = document.getElementById('route-' + id);
                return [id, {warnings: r ? r.querySelectorAll('[data-part=warning]').length : -1,
                             by_id: document.querySelectorAll('#warning-' + id).length,
                             inside: !!(r && r.querySelector('#warning-' + id)),
                             state: (document.getElementById('state-' + id) || {}).innerText}];
              })),
              all_warnings: [...document.querySelectorAll('[data-part=warning]')].map(e => e.id),
              acknowledge: [...document.querySelectorAll('button, a, label')]
                .filter(b => /Acknowledge|Withdraw/.test(b.innerText || '')).map(b => b.id || b.innerText),
              text_ack: /Acknowledge/.test(document.body.innerText),
              checkboxes: [...document.querySelectorAll('[data-part=provider-route] input[type=checkbox], [id^=provider-] input[type=checkbox]')]
                .map(c => c.id || c.name),
              gone: ['extra-usage-off', 'extra-usage-confirm', 'extra-usage-withdraw']
                .filter(i => document.getElementById(i)),
              policy_ack: [...document.querySelectorAll('[id^=policy-ack], [data-part=conditions]')].map(e => e.id),
            }""")
        assert not page.errors, page.errors
    finally:
        page.close()
    for route in SUBSCRIPTIONS:
        r = seen["per_route"][route]
        assert (r["warnings"], r["by_id"], r["inside"]) == (1, 1, True), (route, r)
    # One Warning per card, each on its own card (the API cards have theirs too).
    warned = seen["all_warnings"]
    assert {f"warning-{r}" for r in SUBSCRIPTIONS} <= set(warned) and len(warned) == len(set(warned)), warned
    # GLM and the Kimi sign-in are Available with nothing lifted or acknowledged
    # (an old record is in the providers file: it changes nothing).
    assert seen["per_route"]["glm-coding"]["state"] == "Available"
    assert seen["per_route"]["kimi-code"]["state"] == "Available"
    assert seen["acknowledge"] == [] and seen["text_ack"] is False, seen
    assert seen["checkboxes"] == [] and seen["gone"] == [] and seen["policy_ack"] == [], seen
