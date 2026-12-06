# tests/providers/test_provider_disconnect.py
# Purpose: Checks that disconnecting a connection moves availability at once
#   and that nothing left over revives it.
# Used by: pytest (scripts/run_tests.py collects it).
#
# Sign-out, disconnection, key replacement and removal and a recorded usage
# limit change what is Available everywhere at once
# (harness.providers.availability reads the same local records every time).
# Disconnecting one connection never disconnects another, and a key exported
# in a shell does not make a disconnected route usable again, here or in what
# a run is handed, until the person saves a key or signs in again. Everything
# is local records and stand-ins; no request leaves this computer.

from __future__ import annotations

import json
import os
import time

import pytest

from harness.providers import accounts, availability
from harness.runtime import credentials
from harness.runtime import provider_keys as pk
from tests.support import provider_standin
from tests.support.claude_fixture import needs_claude

# The dormant path the provider rules keep Haskap from using, exercised
# against stand-ins only (docs/models/providers-policy.md).
from tests.support.policy_lift import lift_kimi_key  # noqa: F401

SONNET = {"route": "anthropic", "model": "anthropic/claude-sonnet-5"}
GPT = {"route": "openai", "model": "openai/gpt-5.6-terra"}
KIMI_API = {"route": "kimi", "model": "kimi/kimi-k3"}
GLM_PLAN = {"route": "glm-coding", "model": "glm-coding/glm-5.3"}
KEYS = {"ANTHROPIC_API_KEY": provider_standin.GOOD["anthropic"],
        "OPENAI_API_KEY": provider_standin.GOOD["openai"],
        "KIMI_API_KEY": "z" * 40, "ZAI_CODING_API_KEY": "c" * 40}


# Provides tmp_path as the working directory with the provider key variables
# unset; function scope.
@pytest.fixture
def here(tmp_path, monkeypatch):
    monkeypatch.chdir(tmp_path)
    for name in KEYS:
        monkeypatch.delenv(name, raising=False)
    return tmp_path


# Reports the pinned Claude Code (which the GLM Coding Plan needs) as
# installed; function scope.
@pytest.fixture
def claude_code_installed(monkeypatch):
    from harness.subscription import claude_code

    monkeypatch.setattr(claude_code, "installed", lambda: {"version": "x", "home": "/x",
                                                           "binary": "/x/claude"})


# Returns the selection's availability state, reason and kind for a role that
# needs tool calls.
def state(selection):
    a = availability.of(selection, ("tool_calls",))
    return a["state"], a["reason"], a["kind"]


# Saves keys for Anthropic, OpenAI, Kimi Platform and the GLM Coding Plan.
def connect_all():
    for pid, env in (("anthropic", "ANTHROPIC_API_KEY"), ("openai", "OPENAI_API_KEY"),
                     ("kimi", "KIMI_API_KEY"), ("glm-coding", "ZAI_CODING_API_KEY")):
        pk.save(pid, KEYS[env])


# Disconnecting the Anthropic API makes its models Unavailable with one short
# sentence naming it, removes its key, and leaves every other connection and
# key untouched.
def test_disconnecting_one_key_route_makes_its_models_unavailable_and_no_other(
        here, claude_code_installed):
    connect_all()
    assert [state(s)[0] for s in (SONNET, GPT, KIMI_API, GLM_PLAN)] == ["Available"] * 4
    out = accounts.disconnect("anthropic")
    assert out["removed"] and out["error"] == ""
    st, reason, kind = state(SONNET)
    assert st == "Unavailable" and kind == "not_connected"
    # One short, actionable sentence naming the connection.
    assert "Anthropic" in reason and reason.endswith(".") and reason.count(". ") == 0
    assert [state(s)[0] for s in (GPT, KIMI_API, GLM_PLAN)] == ["Available"] * 3
    rts = accounts.routes()
    assert rts["anthropic"].disconnected and not rts["anthropic"].connected
    assert not any(r.disconnected for k, r in rts.items() if k != "anthropic")
    assert pk.saved_key("ANTHROPIC_API_KEY") is None
    for other in ("OPENAI_API_KEY", "KIMI_API_KEY", "ZAI_CODING_API_KEY"):
        assert pk.saved_key(other) == KEYS[other], "another connection's key is untouched"


# Two connections of one company (Kimi Platform and Kimi Code, each way round), or of two
# companies, disconnect separately: the other stays connected with its key.
@pytest.mark.parametrize("a,b", [("kimi", "kimi-code"), ("kimi-code", "kimi"),
                                 ("anthropic", "openai")])
def test_two_connections_of_one_company_disconnect_separately(here, a, b):
    pk.save(a, "a" * 40)
    pk.save(b, "b" * 40)
    accounts.disconnect(a)
    rts = accounts.routes()
    assert rts[a].disconnected and not rts[a].connected
    assert rts[b].connected and not rts[b].disconnected
    assert pk.effective_key(b)[0] == "b" * 40


# A key exported in the shell does not revive a disconnected route, in a
# command-line run either, and the other connection stays Available.
def test_an_exported_key_does_not_revive_a_disconnected_route(here, monkeypatch):
    pk.save("anthropic", KEYS["ANTHROPIC_API_KEY"])
    pk.save("openai", KEYS["OPENAI_API_KEY"])
    assert state(SONNET)[0] == "Available" and state(GPT)[0] == "Available"
    accounts.disconnect("anthropic")
    assert state(SONNET)[0] == "Unavailable"
    assert pk.effective_key("anthropic") == (None, "none")
    assert state(GPT)[0] == "Available", "the other connection is unaffected"
    # An exported variable does not revive it, in a command-line run either.
    monkeypatch.setenv("ANTHROPIC_API_KEY", "sk-ant-exported-in-the-shell-0009")
    monkeypatch.setattr(pk, "_COMMAND_LINE", [True])
    assert state(SONNET)[0] == "Unavailable"
    assert pk.effective_key("anthropic") == (None, "none")


# Saving a key connects a disconnected route again with the new key, and
# disconnecting removes it again.
def test_saving_a_key_connects_a_disconnected_route_again(here):
    pk.save("anthropic", "sk-ant-first-key-0000000000000")
    accounts.disconnect("anthropic")
    assert state(SONNET)[0] == "Unavailable"
    pk.save("anthropic", "sk-ant-second-key-000000000000")
    assert state(SONNET)[0] == "Available"
    assert "anthropic" not in accounts.disconnected()
    assert pk.effective_key("anthropic") == ("sk-ant-second-key-000000000000", "saved")
    # Removing the new key disconnects again.
    accounts.disconnect("anthropic")
    assert state(SONNET)[0] == "Unavailable" and pk.effective_key("anthropic")[0] is None


# A recorded rejection makes the route Unavailable as "rejected", and a
# replaced key starts clean.
def test_a_replaced_key_is_judged_afresh_and_a_rejected_one_makes_the_route_unavailable(here):
    pk.save("anthropic", "sk-ant-first-key-0000000000000")
    assert state(SONNET)[0] == "Available"
    pk.record_rejection("anthropic", "during a conversation turn")
    st, reason, kind = state(SONNET)
    assert st == "Unavailable" and kind == "rejected" and "rejected" in reason
    pk.save("anthropic", "sk-ant-second-key-000000000000")
    assert state(SONNET)[0] == "Available", "a replaced key starts clean"


# A recorded usage limit makes the GLM Coding Plan Unavailable until its reset
# time passes; it does not affect another connection, and connecting another
# does not lift it.
def test_a_recorded_usage_limit_makes_the_route_unavailable_until_it_resets(
        here, claude_code_installed):
    from harness.subscription import glm_coding

    pk.save("glm-coding", KEYS["ZAI_CODING_API_KEY"])
    assert state(GLM_PLAN)[0] == "Available"
    glm_coding.update_account(limit={"kind": "exhausted", "label": "limit", "at": time.time(),
                                     "reset_at": time.time() + 3600})
    st, reason, kind = state(GLM_PLAN)
    assert st == "Unavailable" and kind == "limited" and "usage limit" in reason
    assert state(KIMI_API)[0] == "Unavailable", "Kimi Platform is not connected here"
    pk.save("kimi", KEYS["KIMI_API_KEY"])
    assert state(KIMI_API)[0] == "Available", "a limit on the plan is not a limit on another connection"
    assert state(GLM_PLAN)[1:] == (reason, kind), "nor does connecting another lift the plan's limit"
    glm_coding.update_account(limit={"kind": "exhausted", "label": "limit", "at": 1.0,
                                     "reset_at": time.time() - 5})
    assert state(GLM_PLAN)[0] == "Available", "the limit has reset"


# Turning a route off for new runs makes it Unavailable as "not_permitted"
# without disconnecting it, and a later permission change keeps an existing
# disconnection.
def test_turning_a_route_off_for_new_runs_is_not_a_disconnection(here):
    pk.save("anthropic", provider_standin.GOOD["anthropic"])
    accounts.set_permitted("anthropic", False)
    st, _, kind = state(SONNET)
    assert st == "Unavailable" and kind == "not_permitted"
    assert accounts.routes()["anthropic"].connected and "anthropic" not in accounts.disconnected()
    accounts.set_permitted("anthropic", True)
    assert state(SONNET)[0] == "Available"
    # And a permission change keeps a disconnection.
    accounts.disconnect("anthropic")
    accounts.set_permitted("openai", False)
    assert "anthropic" in accounts.disconnected()


# The disconnection marker holds only route names and times, no key, and an
# unknown route raises ValueError.
def test_the_marker_holds_no_secret(here):
    pk.save("anthropic", provider_standin.GOOD["anthropic"])
    accounts.disconnect("anthropic")
    text = accounts._permissions_path().read_text()
    assert provider_standin.GOOD["anthropic"] not in text and "sk-" not in text
    data = json.loads(text)
    assert set(data["disconnected"]) == {"anthropic"} and data["disconnected"]["anthropic"] > 0
    with pytest.raises(ValueError):
        accounts.disconnect("nope")


# ------------------------------------------------------------------ what a run is handed

# Simulates what cli.main does at a process start (with `exported` variables
# set): resets the credential store, loads credentials and hardens the
# environment.
def _new_process(monkeypatch, here, exported=None):
    from harness import cli

    monkeypatch.setattr(credentials, "_SECRETS", {})
    monkeypatch.setattr(credentials, "_EXPORTED", set())
    monkeypatch.setattr(credentials, "_SOURCES", {})
    for name in KEYS:
        monkeypatch.delenv(name, raising=False)
    for name, value in (exported or {}).items():
        monkeypatch.setenv(name, value)
    cli.load_credentials()
    credentials.harden_environment(sorted(KEYS))


# Returns the keys the supervisor would pass into a run's sandbox
# (cli._enter_sandbox), by variable name.
def _handed_to_a_run() -> dict[str, str]:
    return {n: v for n in sorted(KEYS) if (v := credentials.secret_for(n))}


# Boundary: keys handed to a run. After disconnecting three routes a new
# process hands a run only the still-connected key, and none of the others is
# in the proxy's snapshot or os.environ. After reconnecting, the new key is
# handed even when the shell still exports the old revoked one, while a key
# exported after the Disconnect still comes first.
def test_run_start_does_not_hand_a_disconnected_routes_key_to_a_run(here, monkeypatch):
    for name, value in KEYS.items():
        pk.save(pk.BY_ENV[name].id, value)
    exported = {"OPENAI_API_KEY": "sk-exported-in-the-shell-00000000"}
    _new_process(monkeypatch, here, exported)
    assert set(_handed_to_a_run()) == set(KEYS)
    accounts.disconnect("anthropic")
    accounts.disconnect("openai")
    accounts.disconnect("glm-coding")
    _new_process(monkeypatch, here, exported)
    handed = _handed_to_a_run()
    assert set(handed) == {"KIMI_API_KEY"}, "only the connection that is still connected"
    assert handed["KIMI_API_KEY"] == KEYS["KIMI_API_KEY"]
    snap = credentials.snapshot()
    for gone in ("ANTHROPIC_API_KEY", "OPENAI_API_KEY", "ZAI_CODING_API_KEY"):
        assert gone not in snap, "not in what the run's egress proxy would hold"
        assert gone not in os.environ, "still moved out of the environment"
    # Connect again: the next run is handed the new key. The key exported in an
    # old shell was revoked by the Disconnect, so it no longer comes first: the
    # new key does (harness.providers.accounts.revoked). A key exported that the
    # Disconnect did not revoke still comes first, as ever.
    pk.save("openai", "sk-new-key-0000000000000000")
    _new_process(monkeypatch, here)
    assert _handed_to_a_run()["OPENAI_API_KEY"] == "sk-new-key-0000000000000000"
    _new_process(monkeypatch, here, exported)
    assert _handed_to_a_run()["OPENAI_API_KEY"] == "sk-new-key-0000000000000000"
    _new_process(monkeypatch, here, {"OPENAI_API_KEY": "sk-exported-after-it-000000000"})
    assert _handed_to_a_run()["OPENAI_API_KEY"] == "sk-exported-after-it-000000000"


# A supervisor that loaded a key hands out nothing for that route once it is
# disconnected (the marker is read at every use), and the key again once saved.
def test_a_key_removed_while_a_process_runs_is_not_handed_on_after_that(here, monkeypatch):
    pk.save("anthropic", provider_standin.GOOD["anthropic"])
    _new_process(monkeypatch, here)
    assert credentials.secret_for("ANTHROPIC_API_KEY") == provider_standin.GOOD["anthropic"]
    accounts.disconnect("anthropic")
    assert credentials.secret_for("ANTHROPIC_API_KEY") is None
    pk.save("anthropic", provider_standin.GOOD["anthropic"])
    assert credentials.secret_for("ANTHROPIC_API_KEY") == provider_standin.GOOD["anthropic"]


# A run still names the key it needs: with that route disconnected the key is
# missing, so the run refuses to start rather than using another.
def test_the_required_key_names_of_a_run_are_unchanged_but_nothing_is_supplied(here, monkeypatch):
    from pathlib import Path

    from harness.agents.roles import env_is_ready, required_key_names
    from harness.config import load_config

    config = load_config(Path(__file__).resolve().parents[2] / "config/pipeline.yaml")
    names = required_key_names(config)
    assert names, "the default team uses at least one key"
    needed = names[0]
    adapter = next(a for a in pk.PROVIDERS.values() if a.env == needed)
    _new_process(monkeypatch, here, {needed: "sk-key-exported-in-the-shell-00"})
    assert needed not in env_is_ready(config)
    accounts.disconnect(adapter.id)
    assert needed in env_is_ready(config)


# ------------------------------------------------------------------ the page's endpoint

# Calls the journey UI's API through test_provider_keys._call, with {} as the
# body of a POST without one.
def _call(journey, method, path, body=None):
    from tests.providers.test_provider_keys import _call as call

    return call(journey, method, path, body if body is not None else ({} if method == "POST" else None))


# The disconnect endpoint flips only the Anthropic route (Unavailable,
# Disconnected, no models) in the providers payload; the old /delete route does
# the same, and an unknown route answers ok false.
def test_the_disconnect_endpoint_flips_one_route_and_the_providers_payload(journey):
    status, before = _call(journey, "GET", "/api/providers")
    routes = {r["id"]: r for r in before["providers"]}
    assert routes["anthropic"]["connected"] and routes["openai"]["connected"]
    assert routes["anthropic"]["can_disconnect"]
    status, out = _call(journey, "POST", "/api/providers/anthropic/disconnect")
    assert status == 200 and out["ok"] and out["removed"]
    assert out["route"]["connected"] is False and out["route"]["disconnected"] is True
    assert out["route"]["status"] == "Unavailable" and out["route"]["detail"] == "Disconnected"
    assert out["route"]["models"] == []
    status, after = _call(journey, "GET", "/api/providers")
    routes = {r["id"]: r for r in after["providers"]}
    assert not routes["anthropic"]["connected"] and routes["openai"]["connected"]
    assert routes["openai"]["models"], "the other connection still lists its models"
    # The old removal route does the same.
    status, out = _call(journey, "POST", "/api/providers/openai/delete")
    assert out["ok"] and out["route"]["disconnected"]
    assert _call(journey, "POST", "/api/providers/nope/disconnect")[1]["ok"] is False


# ------------------------------------------------------------------ subscriptions

# Provides the OpenAI sign-in stand-in in a local-only process with its own
# subscriptions folder; closes it afterwards. Function scope.
@pytest.fixture
def chatgpt(tmp_path, monkeypatch):
    from tests.support.standin_openai_auth import OpenAIAuth

    s = OpenAIAuth()
    for k, v in s.env().items():
        monkeypatch.setenv(k, v)
    monkeypatch.setenv("HASKAP_SUBSCRIPTIONS", str(tmp_path / "subs"))
    monkeypatch.setenv("HASKAP_LOCAL_ONLY", "1")
    yield s
    s.close()


# Completes a ChatGPT sign-in against the stand-in and asserts it finished.
def _sign_in_chatgpt():
    import urllib.request

    from harness.subscription import openai_signin

    a = openai_signin.Attempt()
    with urllib.request.urlopen(a.authorize_url, timeout=10) as r:
        r.read()
    assert a.status == "done", a.message


# Signing out of ChatGPT revokes the session with OpenAI and disconnects only
# that route (the OpenAI API stays Available), the card keeps the account's
# email, signing in again connects it, and nothing but the sign-in, the model
# list and the revocation was sent.
def test_signing_out_of_chatgpt_revokes_with_openai_and_only_that_route_goes(chatgpt, here):
    from harness.subscription import store

    pk.save("openai", provider_standin.GOOD["openai"])
    _sign_in_chatgpt()
    chat = {"route": "chatgpt", "model": "openai/gpt-5.6-terra"}
    assert state(chat)[0] == "Available" and state(GPT)[0] == "Available"
    out = accounts.disconnect("chatgpt")
    assert out["removed"] and out["revoked"] is True, "OpenAI confirmed the revocation"
    assert chatgpt.revoked, "the renewable session was revoked with OpenAI"
    assert store.public("openai")["auth_state"] == "not_connected"
    st, reason, kind = state(chat)
    assert st == "Unavailable" and kind == "not_connected" and "ChatGPT" in reason
    assert state(GPT)[0] == "Available", "the OpenAI API key is a different connection"
    assert accounts.routes()["chatgpt"].disconnected and not accounts.routes()["openai"].disconnected
    from harness.providers import connections

    rts = accounts.routes()
    entry = connections.route_entry(rts["chatgpt"], rts)
    assert entry["registered_email"] == "owner@example.test", "the signed-out account is kept"
    assert entry["connected"] is False and entry["models"] == []
    # Signing in again connects it again.
    _sign_in_chatgpt()
    assert "chatgpt" not in accounts.disconnected() and state(chat)[0] == "Available"
    # Everything sent was the sign-in, the free model list and the revocation:
    # no inference request, no quota.
    seen = {(r["method"], r["path"]) for r in chatgpt.requests}
    assert seen <= {("GET", "/.well-known/openid-configuration"), ("GET", "/jwks"),
                    ("GET", "/api/accounts/authorize"), ("POST", "/api/accounts/oauth/token"),
                    ("GET", "/v1/models"), ("POST", "/oauth/revoke")}, seen


# Signing out of Claude uses Claude Code's own sign-out (which asks Anthropic
# to revoke the sign-in), disconnects only that route, and signing in again
# connects it; no model request is sent.
@needs_claude()
@pytest.mark.toolchain
def test_signing_out_of_claude_uses_claude_codes_own_sign_out_and_only_that_route_goes(claude, here):
    from harness.subscription import claude_code as cc
    from harness.subscription import claude_signin as si

    pk.save("anthropic", provider_standin.GOOD["anthropic"])
    claude.sign_in()
    sub = {"route": "claude-code", "model": "anthropic/claude-sonnet-5"}
    assert state(sub)[0] == "Available" and state(SONNET)[0] == "Available"
    assert claude.world.messages == [], "signing in sent no model request and used no quota"
    issued = set(claude.world.refresh) | set(claude.world.access)
    out = accounts.disconnect("claude-code")
    assert out["removed"] and out["error"] == ""
    assert claude.world.revoked & issued, "Claude Code asked Anthropic to revoke the sign-in"
    assert si.account() is None and not cc.auth_status()["loggedIn"]
    assert state(sub)[0] == "Unavailable" and state(SONNET)[0] == "Available"
    assert accounts.routes()["claude-code"].disconnected
    claude.sign_in()
    assert "claude-code" not in accounts.disconnected() and state(sub)[0] == "Available"
    assert claude.world.messages == [], "nor did signing out and in again"


# A sign-out that does not complete reports why and marks nothing as
# disconnected.
def test_a_sign_out_that_does_not_complete_changes_nothing_and_says_why(here, monkeypatch):
    from harness.subscription import claude_signin as si

    monkeypatch.setattr(si, "disconnect", lambda: {"removed": False, "error": "Claude Code did "
                                                   "not sign out", "account": {}})
    out = accounts.disconnect("claude-code")
    assert out["removed"] is False and out["error"] == "Claude Code did not sign out"
    assert "claude-code" not in accounts.disconnected(), "nothing is marked when nothing was removed"


# Signing out of Kimi Code removes the sign-in and its key together while Kimi
# Platform stays connected, and an exported key for a command-line run does not
# stand in for the removed sign-in.
def test_kimi_code_sign_out_and_its_key_go_together_but_the_platform_stays(kimi, here, monkeypatch):
    from harness.subscription import kimi_signin as si

    pk.save("kimi", "p" * 40)
    pk.save("kimi-code", "k" * 40)
    kimi.sign_in()
    assert si.account() is not None and accounts.routes()["kimi-code"].connected
    out = accounts.disconnect("kimi-code")
    assert out["removed"], out
    assert kimi.world.chat_requests() == [], "signing in and out sent no model request"
    assert si.account() is None and pk.saved_key("KIMI_CODE_API_KEY") is None
    rts = accounts.routes()
    assert rts["kimi-code"].disconnected and not rts["kimi-code"].connected
    assert rts["kimi"].connected and pk.saved_key("KIMI_API_KEY") == "p" * 40
    # A key exported for a command-line run does not stand in for the sign-in
    # that was removed.
    monkeypatch.setenv("KIMI_CODE_API_KEY", "f" * 40)
    monkeypatch.setattr(pk, "_COMMAND_LINE", [True])
    assert not accounts.routes()["kimi-code"].connected


# An unreadable or damaged revocation record fails closed: a key the person
# Disconnected is still refused (credentials._revoked True) when the permissions
# file exists but does not parse, so a key exported in the shell is not handed
# back out because the record of its Disconnect could not be read.
def test_an_unreadable_revocation_record_still_refuses_a_disconnected_key(here):
    key = KEYS["ANTHROPIC_API_KEY"]
    # No record yet: an empty value or a key with no route is never revoked.
    assert credentials._revoked("ANTHROPIC_API_KEY", key) is False
    assert credentials._revoked("ANTHROPIC_API_KEY", "") is False
    pk.save("anthropic", key)
    accounts.disconnect("anthropic")
    # While the record reads cleanly, the revoked key is recognised.
    assert credentials._revoked("ANTHROPIC_API_KEY", key) is True
    # The record exists but no longer parses: its revocations cannot be read, so
    # the key is treated as revoked (fail closed), not open.
    accounts._permissions_path().write_text("{ this is not json")
    assert credentials._revoked("ANTHROPIC_API_KEY", key) is True
