# tests/planning/test_agent_profiles_api.py
# Purpose: Checks the agent-profile API: the models each agent role uses, chosen only by the person.
# Used by: pytest (scripts/run_tests.py collects it).
# Runs the real UI server on the stand-ins (the journey fixture), over HTTP with the owner's
# session. What is asserted is state and what the server answered: every profile starts empty and
# nothing fills one; a saved profile survives a restart; a choice that cannot work for the role is
# refused with one short reason and nothing is written; backups are limited and ordered; a saved
# choice that later becomes unavailable is kept and explained, never replaced; and every one of
# these routes needs the owner's session.

from __future__ import annotations

import importlib
import json
import os
import stat
import urllib.error
import urllib.request
from pathlib import Path

import pytest

from harness.providers import availability
from harness.runtime import agent_profiles
from tests.support import signin

KEY_Z = "z" * 40


# Provides the real UI (the conftest journey fixture) with every agent profile cleared: the
# journey stand-in seeds the profiles a demo person would have saved, and these tests start from
# none.
@pytest.fixture
def journey(journey):
    for p in agent_profiles.PROFILES:
        agent_profiles.clear(p.id)
    assert agent_profiles.saved() == {}
    return journey


# Sends an HTTP request to the UI, with the owner's session header unless session is False.
# Returns: The status code and the parsed JSON body (also for an HTTP error).
def call(journey, method, path, body=None, *, session=True, headers=None):
    req = urllib.request.Request(journey["base"] + path, method=method,
                                 data=json.dumps(body).encode() if body is not None else None)
    if session:
        req.add_header(signin.HEADER, journey["session"])
    if body is not None:
        req.add_header("Content-Type", "application/json")
    for k, v in (headers or {}).items():
        req.add_header(k, v)
    try:
        with urllib.request.urlopen(req, timeout=20) as r:
            return r.status, json.loads(r.read())
    except urllib.error.HTTPError as e:
        return e.code, json.loads(e.read())


# Returns: The path of agent-profiles.json under the test's XDG_CONFIG_HOME.
def store_file():
    # The test's own XDG_CONFIG_HOME: tests/conftest.py sets it for every test.
    return Path(os.environ["XDG_CONFIG_HOME"]) / "haskap" / "agent-profiles.json"


# Returns: A chain entry for route and model.
def sel(route, model):
    return {"route": route, "model": model}


SONNET = sel("anthropic", "anthropic/claude-sonnet-5")
OPUS = sel("anthropic", "anthropic/claude-opus-5")
FABLE = sel("anthropic", "anthropic/claude-fable-5-1")
SONNET46 = sel("anthropic", "anthropic/claude-sonnet-4-6")
GPT = sel("openai", "openai/gpt-5.6-terra")
GLM_PLAN = sel("glm-coding", "glm-coding/glm-5.3")    # reads no images


# Returns: Profile pid as GET /api/agent-profiles lists it.
def profile(journey, pid):
    status, out = call(journey, "GET", "/api/agent-profiles")
    assert status == 200
    return next(p for p in out["profiles"] if p["id"] == pid)


# ------------------------------------------------------------------ empty start

# Every profile starts with no selection although connections exist, the listing has groups and
# connection fields, and reading options, providers or setup saves nothing.
def test_every_profile_starts_empty_and_nothing_fills_one(journey):
    status, out = call(journey, "GET", "/api/agent-profiles")
    assert status == 200
    ids = [p["id"] for p in out["profiles"]]
    assert ids == [p.id for p in agent_profiles.PROFILES]
    assert "documentation" in ids
    assert "evaluator" in ids
    # Connections exist (the journey has an Anthropic and an OpenAI key), and
    # still no profile has a selection: not a first catalogue entry, not a
    # recommendation, not a default.
    assert any(c["connected"] for c in out["connections"])
    assert all(p["saved"] is None and p["chain"] == [] for p in out["profiles"]), out["profiles"]
    assert out["groups"] and all(p["group"] in out["groups"] for p in out["profiles"])
    for c in out["connections"]:
        assert set(c) >= {"id", "name", "kind", "connected", "usable", "status"}
        assert c["kind"] in ("subscription", "api")
    # Reading the options, the providers or the setup saves nothing.
    availability.options("builder")
    call(journey, "GET", "/api/providers")
    assert agent_profiles.saved() == {}


# Every profile stays empty after the module is reloaded, as a new process would read the file.
def test_empty_stays_empty_across_a_restart_like_reread(journey):
    importlib.reload(agent_profiles)      # a new process reads the same file
    _, out = call(journey, "GET", "/api/agent-profiles")
    assert all(p["saved"] is None for p in out["profiles"])


# ------------------------------------------------------------------ save and load

# A saved chain keeps its order, survives a reload, is the only profile saved, sits in a 0600
# file with no credential, and a second save replaces it.
def test_a_saved_profile_persists_in_order_and_survives_a_restart(journey):
    status, out = call(journey, "PUT", "/api/agent-profiles/builder",
                       {"primary": SONNET, "backups": [GPT, OPUS]})
    assert status == 200 and out["ok"] is True, out
    saved = out["profile"]["saved"]
    assert saved["primary"] == SONNET and saved["backups"] == [GPT, OPUS] and saved["saved_at"] > 0
    assert [e["slot"] for e in out["profile"]["chain"]] == ["primary", "backup 1", "backup 2"]
    assert all(e["available"] for e in out["profile"]["chain"])
    # Only that profile: every other one is still empty.
    status, listing = call(journey, "GET", "/api/agent-profiles")
    assert [p["id"] for p in listing["profiles"] if p["saved"]] == ["builder"]
    # A restart: the module is read afresh from the file, which holds the
    # choices and no credential and is private.
    importlib.reload(agent_profiles)
    again = agent_profiles.get("builder")
    assert again.primary == SONNET and again.backups == [GPT, OPUS]
    assert profile(journey, "builder")["saved"]["backups"] == [GPT, OPUS]
    f = store_file()
    assert stat.S_IMODE(f.stat().st_mode) == 0o600
    text = f.read_text()
    assert "sk-" not in text and "key" not in text.lower().replace("keys", "")
    # Saving again replaces that profile's chain only.
    status, out = call(journey, "PUT", "/api/agent-profiles/builder", {"primary": OPUS, "backups": []})
    assert status == 200 and out["profile"]["saved"]["backups"] == []
    assert profile(journey, "builder")["saved"]["primary"] == OPUS


# The spread-reviewers switch round-trips through the API: GET /api/agent-profiles reports it,
# POST /api/agent-profiles/spread-reviewers sets it, and the next GET reflects the new value.
def test_spread_reviewers_api_round_trips(journey):
    _, out = call(journey, "GET", "/api/agent-profiles")
    assert out["spread_reviewers"] is False, out
    status, saved = call(journey, "POST", "/api/agent-profiles/spread-reviewers", {"on": True})
    assert status == 200 and saved == {"ok": True, "spread_reviewers": True}, saved
    _, again = call(journey, "GET", "/api/agent-profiles")
    assert again["spread_reviewers"] is True, again
    assert agent_profiles.spread_reviewers() is True
    call(journey, "POST", "/api/agent-profiles/spread-reviewers", {"on": False})
    _, off = call(journey, "GET", "/api/agent-profiles")
    assert off["spread_reviewers"] is False, off


# The spread-reviewers choice defaults off, persists, survives a profile save (which rewrites the
# file) and a restart-like reread, and can be turned back off.
def test_spread_reviewers_choice_persists_and_survives_a_save(journey):
    assert agent_profiles.spread_reviewers() is False
    agent_profiles.set_spread_reviewers(True)
    assert agent_profiles.spread_reviewers() is True
    status, out = call(journey, "PUT", "/api/agent-profiles/builder",
                       {"primary": SONNET, "backups": []})
    assert status == 200 and out["ok"] is True, out
    assert agent_profiles.spread_reviewers() is True, "a profile save dropped the choice"
    importlib.reload(agent_profiles)      # a new process reads the same file
    assert agent_profiles.spread_reviewers() is True
    agent_profiles.set_spread_reviewers(False)
    assert agent_profiles.spread_reviewers() is False


def test_spread_reviewers_handoff_preserves_the_reviewed_setting(journey, monkeypatch):
    agent_profiles.set_spread_reviewers(True)
    monkeypatch.setenv(agent_profiles.SPREAD_REVIEWERS_ENV, agent_profiles.spread_reviewers_handoff())
    agent_profiles.set_spread_reviewers(False)
    assert agent_profiles.spread_reviewers() is True
    from harness.config import _spread_reviewers_setting

    assert _spread_reviewers_setting() is True
    monkeypatch.setenv(agent_profiles.SPREAD_REVIEWERS_ENV, "0")
    assert agent_profiles.spread_reviewers() is False


# Clearing a profile (the store's clear: Delete permanently of an agent of the person's) empties it
# and leaves the others; clearing twice succeeds. No route clears one: the editor's Clear profile
# is gone, and DELETE on a profile is not found.
def test_clearing_a_profile_empties_it_and_touches_no_other(journey):
    call(journey, "PUT", "/api/agent-profiles/builder", {"primary": SONNET, "backups": []})
    call(journey, "PUT", "/api/agent-profiles/research", {"primary": OPUS, "backups": []})
    assert call(journey, "DELETE", "/api/agent-profiles/builder")[0] == 404
    assert profile(journey, "builder")["saved"]["primary"] == SONNET
    agent_profiles.clear("builder")
    assert profile(journey, "builder")["saved"] is None
    assert profile(journey, "research")["saved"]["primary"] == OPUS
    agent_profiles.clear("builder")


# ------------------------------------------------------------------ refusals

# A model without image input is refused for the Visual inspector with one reason naming its slot
# (primary or backup) and nothing written; models that read images are accepted.
def test_an_incompatible_choice_is_refused_with_one_reason_and_writes_nothing(journey):
    call(journey, "PUT", "/api/agent-profiles/visual-inspector", {"primary": SONNET, "backups": []})
    before = store_file().read_text()
    status, out = call(journey, "PUT", "/api/agent-profiles/visual-inspector",
                       {"primary": GLM_PLAN, "backups": []})
    assert status == 422 and out["ok"] is False
    assert out["problems"] == [{"slot": "primary", "message": "Visual inspector needs image input; this model does not offer it."}]
    assert store_file().read_text() == before, "a refusal never writes"
    # The same for a backup, naming its slot; the primary is fine.
    status, out = call(journey, "PUT", "/api/agent-profiles/visual-inspector",
                       {"primary": SONNET, "backups": [GPT, GLM_PLAN]})
    assert status == 422
    assert out["problems"] == [{"slot": "backup 2", "message": "Visual inspector needs image input; this model does not offer it."}]
    assert store_file().read_text() == before
    # An image role can use any model that reads images.
    status, out = call(journey, "PUT", "/api/agent-profiles/visual-inspector",
                       {"primary": GPT, "backups": [SONNET]})
    assert status == 200


# A model whose catalogue entry lacks tool calls is refused for the builder with the picker's own
# reason, and nothing is saved.
def test_a_model_without_tool_calls_is_refused_for_a_role_that_needs_them(journey, monkeypatch):
    from tests.support.catalogue import without_caps

    # Every catalogued model records tool calls now: one has them taken away.
    without_caps(monkeypatch, "openai/gpt-6-astra", keep=("vision",))
    status, out = call(journey, "PUT", "/api/agent-profiles/builder",
                       {"primary": sel("openai", "openai/gpt-6-astra"), "backups": []})
    # Refused for what the model lacks (the picker's own reason for that choice), nothing saved.
    opts = availability.options("builder")
    [astra] = [o for o in opts if (o["route"], o["model"]) == ("openai", "openai/gpt-6-astra")]
    assert astra["kind"] == "capability" and astra["incompatible"], astra
    assert status == 422 and out["problems"] == [{"slot": "primary", "message": astra["reason"]}]
    assert agent_profiles.saved() == {}


# A connection that is not connected, or a model another connection serves, cannot be chosen; the
# refusal gives the availability reason.
def test_a_connection_that_is_not_connected_cannot_be_chosen(journey):
    # The journey has no Kimi Platform key.
    status, out = call(journey, "PUT", "/api/agent-profiles/builder",
                       {"primary": sel("kimi", "kimi/kimi-k3"), "backups": []})
    assert status == 422 and out["problems"][0]["slot"] == "primary"
    assert "Kimi Platform" in out["problems"][0]["message"]
    assert agent_profiles.saved() == {}
    # A model another connection serves is not served by this one.
    status, out = call(journey, "PUT", "/api/agent-profiles/builder",
                       {"primary": sel("openai", "anthropic/claude-sonnet-5"), "backups": []})
    from harness.providers import availability

    mismatch = availability.of(sel("openai", "anthropic/claude-sonnet-5"),
                               agent_profiles.BY_ID["builder"].needs, profile="builder")
    assert mismatch["kind"] == "route_mismatch", mismatch
    assert status == 422 and out["problems"] == [{"slot": "primary", "message": mismatch["reason"]}]


# Haskap may use a subscription: it is refused only while the connection is not signed
# in (its models still listed with that state), and an API choice is saved.
def test_the_task_planner_takes_a_subscription_once_it_is_connected(journey):
    status, out = call(journey, "PUT", "/api/agent-profiles/spec",
                       {"primary": sel("claude-code", "anthropic/claude-sonnet-5"), "backups": []})
    assert status == 422 and out["problems"] == [
        {"slot": "primary", "message": "Sign in with Claude in Settings, Model providers."}]
    assert [o for o in availability.options("spec")
            if o["route"] == "claude-code"], "its models are listed, each with the connection's state"
    status, out = call(journey, "PUT", "/api/agent-profiles/spec", {"primary": SONNET, "backups": []})
    assert status == 200


# A chain holds at most five backups, a choice repeated as primary or backup is refused at the
# repeat's slot, and the same model on another connection is a different choice.
def test_at_most_five_backups_and_no_choice_twice(journey):
    _, listing = call(journey, "GET", "/api/agent-profiles")
    assert listing["positions"] == 6
    opts = availability.options("builder")
    free = [{"route": o["route"], "model": o["model"]} for o in opts if o["available"]
            and {"route": o["route"], "model": o["model"]} != SONNET]
    six = free[:6]
    assert len(six) == 6, free
    status, out = call(journey, "PUT", "/api/agent-profiles/builder",
                       {"primary": SONNET, "backups": six})
    assert status == 422
    assert {"slot": "backups", "message": "At most 5 backups."} in out["problems"]
    assert agent_profiles.saved() == {}
    status, out = call(journey, "PUT", "/api/agent-profiles/builder",
                       {"primary": SONNET, "backups": six[:5]})
    assert status == 200 and out["profile"]["saved"]["backups"] == six[:5]
    # A choice already in the chain, as the primary or as an earlier backup.
    status, out = call(journey, "PUT", "/api/agent-profiles/research",
                       {"primary": SONNET, "backups": [OPUS, SONNET]})
    # Refused on the repeat only (SONNET is fine as the primary, OPUS as backup 1 below).
    assert status == 422 and [p["slot"] for p in out["problems"]] == ["backup 2"], out
    repeat = out["problems"][0]["message"]
    status, out = call(journey, "PUT", "/api/agent-profiles/research",
                       {"primary": SONNET, "backups": [OPUS, OPUS]})
    assert status == 422 and out["problems"] == [{"slot": "backup 2", "message": repeat}], out
    assert agent_profiles.get("research") is None, "nothing was saved"
    # The same model on another connection is another choice.
    status, out = call(journey, "PUT", "/api/agent-profiles/research",
                       {"primary": SONNET, "backups": [OPUS]})
    assert status == 200


# A malformed save body is refused with 422 and writes nothing.
@pytest.mark.parametrize("body", [{}, {"primary": None}, {"primary": "x"},
                                  {"primary": {"model": ""}}, {"primary": SONNET, "backups": "x"},
                                  {"primary": SONNET, "backups": [None]},
                                  {"primary": SONNET, "backups": [{"model": ""}]}])
def test_a_malformed_save_is_refused_and_writes_nothing(journey, body):
    status, out = call(journey, "PUT", "/api/agent-profiles/builder", body)
    assert status == 422 and out["ok"] is False and out["problems"]
    assert agent_profiles.saved() == {}


# An unknown profile, or an extra path segment, is answered 404; so are the editor's own routes,
# gone with it (its options, Clear profile and a built-in's Duplicate).
def test_an_unknown_profile_is_not_found(journey):
    status, out = call(journey, "PUT", "/api/agent-profiles/nope", {"primary": SONNET})
    assert status == 404 and out["ok"] is False
    for method, path in (("DELETE", "/api/agent-profiles/nope"), ("DELETE", "/api/agent-profiles/builder"),
                         ("GET", "/api/agent-profiles/builder/options"),
                         ("POST", "/api/agent-profiles/builder/duplicate"),
                         ("POST", "/api/agent-settings/profile"), ("POST", "/api/web-search/profile"),
                         ("POST", "/api/context-management/profile"),
                         ("POST", "/api/context-management/preview")):
        assert call(journey, method, path, {} if method == "POST" else None)[0] == 404, (method, path)
    assert call(journey, "PUT", "/api/agent-profiles/builder/extra", {"primary": SONNET})[0] == 404


# ------------------------------------------------------------------ options

# The options list every catalogued model on every offered connection (not the GLM API), say
# why each unavailable one is not usable in one sentence, and are ordered subscriptions first,
# then usable, unavailable and incompatible within each kind.
def test_options_list_every_model_on_every_connection_and_say_why_not(journey):
    options = availability.options("visual-inspector")
    from harness.catalog.enforcement import known_models

    assert {(o["route"], o["model"]) for o in options} >= {
        ("anthropic", "anthropic/claude-sonnet-5"), ("openai", "openai/gpt-5.6-terra"),
        ("glm-coding", "glm-coding/glm-5.3"), ("kimi", "kimi/kimi-k3"),
        ("claude-code", "anthropic/claude-sonnet-5"), ("chatgpt", "openai/gpt-5.6-terra")}
    # Every catalogued model but the GLM API's, which stay catalogued only so
    # that old records still read: that connection is no longer offered.
    assert {o["model"] for o in options} == {m for m in known_models() if not m.startswith("glm/")}
    assert "glm" not in {o["route"] for o in options}
    flat = {(o["route"], o["model"]): o for o in options}
    glm = flat[("glm-coding", "glm-coding/glm-5.3")]
    assert glm["available"] is False and glm["state"] == "Unavailable" and glm["incompatible"]
    assert glm["kind"] == "capability" and glm["reason"], glm   # what the role needs and this model lacks
    ok = flat[("anthropic", "anthropic/claude-sonnet-5")]
    assert ok["available"] is True and ok["state"] == "Available" and ok["reason"] == ""
    # Not connected is not incompatible: it says what to do.
    sub = flat[("chatgpt", "openai/gpt-5.6-terra")]
    assert sub["available"] is False and not sub["incompatible"] and sub["reason"]
    # Subscriptions first and APIs last, never alternating; within each, the
    # usable ones first, then the unavailable, then the incompatible
    # (harness.providers.availability.pick_order).
    kinds = [o["kind_label"] for o in options]
    assert kinds == sorted(kinds, key=lambda k: k != "Subscription") and set(kinds) == {
        "Subscription", "API"}
    for kind in ("Subscription", "API"):
        ranks = [0 if o["available"] else 2 if o["incompatible"] else 1
                 for o in options if o["kind_label"] == kind]
        assert ranks == sorted(ranks), kind
    for o in options:
        assert o["state"] in ("Available", "Unavailable")
        assert o["reason"].count(". ") == 0, "one short sentence"


# ------------------------------------------------------------------ availability moves, choices stay

# A saved choice whose connection is disconnected stays saved and is explained as not connected;
# its backup elsewhere stays available, and a new key makes it available again.
def test_a_saved_choice_that_becomes_unavailable_is_kept_and_explained(journey):
    from harness.providers import accounts

    status, _ = call(journey, "PUT", "/api/agent-profiles/builder",
                     {"primary": GPT, "backups": [SONNET]})
    assert status == 200
    call(journey, "PUT", "/api/agent-profiles/research", {"primary": OPUS, "backups": []})
    status, out = call(journey, "POST", "/api/providers/openai/disconnect", {})
    assert status == 200 and out["ok"] and out["route"]["status"] == "Unavailable"
    assert out["route"]["detail"] == "Disconnected" and out["route"]["status_reason"] == "Disconnected."
    p = profile(journey, "builder")
    # The saved chain is exactly as the person saved it.
    assert p["saved"]["primary"] == GPT and p["saved"]["backups"] == [SONNET]
    first, second = p["chain"]
    assert first["available"] is False and first["reason"] and first["kind"] == "not_connected"
    assert "OpenAI" in first["reason"] and first["reason"].count(".") == 1
    assert second["available"] is True, "the backup on another connection is unaffected"
    assert profile(journey, "research")["chain"][0]["available"] is True
    # Nothing replaced the choice; reconnecting makes it available again.
    assert agent_profiles.get("builder").primary == GPT
    assert accounts.routes()["openai"].disconnected
    call(journey, "POST", "/api/providers/openai/key", {"key": "sk-standin-new-key-000000000000"})
    assert profile(journey, "builder")["chain"][0]["available"] is True


# A usage limit on the GLM Coding Plan makes the saved primary unavailable (kept, with the limit
# as its reason) until the limit is cleared.
def test_a_usage_limit_makes_a_saved_choice_unavailable_until_it_resets(journey, monkeypatch):
    from harness.subscription import claude_code, glm_coding

    monkeypatch.setattr(claude_code, "installed", lambda: {"version": "x", "binary": "claude"})
    assert call(journey, "POST", "/api/providers/glm-coding/key", {"key": KEY_Z})[0] == 200
    glm_sel = sel("glm-coding", "glm-coding/glm-5.3")
    status, out = call(journey, "PUT", "/api/agent-profiles/builder",
                       {"primary": glm_sel, "backups": [SONNET]})
    assert status == 200, out
    assert profile(journey, "builder")["chain"][0]["available"] is True
    import time

    glm_coding.update_account(limit={"kind": "exhausted", "label": "limit", "at": time.time(),
                                     "reset_at": time.time() + 3600})
    first = profile(journey, "builder")["chain"][0]
    assert first["available"] is False and first["kind"] == "limited"
    assert "usage limit" in first["reason"]
    assert agent_profiles.get("builder").primary == glm_sel
    glm_coding.update_account(limit=None)
    assert profile(journey, "builder")["chain"][0]["available"] is True


# ------------------------------------------------------------------ the owner's session

# Every agent-profile route answers 401 locked without a valid owner session, including through a
# forwarding header, and nothing is written.
def test_every_profile_route_needs_the_owner_session(journey):
    call(journey, "PUT", "/api/agent-profiles/builder", {"primary": SONNET, "backups": []})
    before = store_file().read_text()
    locked = {"error": "Sign in to use Haskap.", "locked": True}
    for method, path, body in (
            ("GET", "/api/agent-profiles", None),
            ("GET", "/api/agent-profiles/builder/options", None),
            ("PUT", "/api/agent-profiles/builder", {"primary": OPUS, "backups": []}),
            ("PUT", "/api/agent-profiles/research", {"primary": OPUS, "backups": []}),
            ("DELETE", "/api/agent-profiles/builder", None),
            ("DELETE", "/api/agent-profiles/nope", None)):
        for session in (None, "not-a-session"):
            headers = {signin.HEADER: session} if session else {}
            status, out = call(journey, method, path, body, session=False, headers=headers)
            assert (status, out) == (401, locked), (method, path, session, status, out)
    assert store_file().read_text() == before, "nothing a locked request asked for happened"
    # No access through a forwarding header or a proxied request either.
    status, out = call(journey, "DELETE", "/api/agent-profiles/builder", session=False,
                       headers={"X-Forwarded-For": "127.0.0.1"})
    assert (status, out) == (401, locked)
    assert store_file().read_text() == before


# A write from another origin (another loopback port included), with a non-JSON content type or
# with another Host header is refused with 403.
def test_a_write_from_another_site_or_in_another_form_is_refused(journey):
    ok = {"primary": SONNET, "backups": []}
    status, _ = call(journey, "PUT", "/api/agent-profiles/builder", ok,
                     headers={"Origin": "http://evil.example"})
    assert status == 403
    status, _ = call(journey, "DELETE", "/api/agent-profiles/builder",
                     headers={"Origin": "http://evil.example"})
    assert status == 403
    status, _ = call(journey, "PUT", "/api/agent-profiles/builder", ok,
                     headers={"Origin": "http://127.0.0.1:1"})
    assert status == 403, "another loopback port is another site"
    req = urllib.request.Request(journey["base"] + "/api/agent-profiles/builder", method="PUT",
                                 data=json.dumps(ok).encode())
    req.add_header(signin.HEADER, journey["session"])
    req.add_header("Content-Type", "text/plain")
    with pytest.raises(urllib.error.HTTPError) as err:
        urllib.request.urlopen(req, timeout=20)
    assert err.value.code == 403
    assert agent_profiles.saved() == {}
    # Another Host header (a rebinding page) is refused before anything.
    status, _ = call(journey, "PUT", "/api/agent-profiles/builder", ok,
                     headers={"Host": "evil.example"})
    assert status == 403


# ------------------------------------------------------- editing, races, damage

# A profile holding a choice on a disconnected connection can still be edited around it; only a
# choice new to the profile must be usable.
def test_a_profile_holding_a_disconnected_choice_can_still_be_edited(journey):
    assert call(journey, "PUT", "/api/agent-profiles/builder",
                {"primary": GPT, "backups": [SONNET]})[0] == 200
    assert call(journey, "POST", "/api/providers/openai/disconnect", {})[0] == 200
    # A backup added and the order changed, the unavailable primary kept.
    status, out = call(journey, "PUT", "/api/agent-profiles/builder",
                       {"primary": GPT, "backups": [SONNET, OPUS]})
    assert status == 200, out
    assert agent_profiles.get("builder").chain() == [GPT, SONNET, OPUS]
    # Dropping it for a working one is allowed too.
    assert call(journey, "PUT", "/api/agent-profiles/builder",
                {"primary": SONNET, "backups": [GPT]})[0] == 200
    # A choice new to the profile on the disconnected connection is still refused.
    status, out = call(journey, "PUT", "/api/agent-profiles/research",
                       {"primary": OPUS, "backups": [GPT]})
    assert status == 422 and "OpenAI" in json.dumps(out), out
    assert agent_profiles.get("research") is None


# Twelve saves to different profiles at the same time are all kept.
def test_saves_made_at_the_same_time_are_all_kept(journey):
    from concurrent.futures import ThreadPoolExecutor

    ids = [p.id for p in agent_profiles.PROFILES if "vision" not in p.needs][:12]

    # Saves SONNET as profile pid's primary. Returns: The status code.
    def put(pid):
        return call(journey, "PUT", f"/api/agent-profiles/{pid}", {"primary": SONNET})[0]

    with ThreadPoolExecutor(max_workers=12) as pool:
        assert list(pool.map(put, ids)) == [200] * len(ids)
    assert set(agent_profiles.saved()) == set(ids), "a save raced another and was lost"


# An unreadable profile file reads as nothing saved and is kept aside (0600) before a save
# replaces it; a healthy file is never copied.
def test_an_unreadable_file_is_kept_aside_before_a_save_replaces_it(journey):
    path = store_file()
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text('{"version": 1, "profiles": {"builder": {"primary":')   # cut off
    assert agent_profiles.saved() == {}, "read as nothing saved, not as an error"
    assert call(journey, "PUT", "/api/agent-profiles/research", {"primary": OPUS})[0] == 200
    aside = list(path.parent.glob("agent-profiles.json.damaged-*"))
    assert len(aside) == 1 and "builder" in aside[0].read_text()
    assert stat.S_IMODE(aside[0].stat().st_mode) == 0o600
    assert set(agent_profiles.saved()) == {"research"}
    # A healthy file is never copied.
    assert call(journey, "PUT", "/api/agent-profiles/builder", {"primary": SONNET})[0] == 200
    assert len(list(path.parent.glob("agent-profiles.json.damaged-*"))) == 1


# ------------------------------------------------------------------ page order

# A lead sits with its own helper, right after the role it leads (agent_profiles.ORDER); there
# is no Designer profile: agents and workflows are made through Haskap.
def test_a_lead_sits_with_its_helper_and_there_is_no_designer():
    ids = [p.id for p in agent_profiles.PROFILES]
    assert "designer" not in ids and "designer" not in agent_profiles.BY_ID
    pos = {pid: ids.index(pid) for pid in (
        "spec", "planner", "research", "lead-researcher", "research-helper",
        "builder", "lead-builder", "builder-helper", "reviewer-security", "reviewer-architecture",
        "lead-reviewer", "reviewer-helper")}
    # Each lead group is three (or four, for review) consecutive positions, in this order.
    assert pos["research"] + 1 == pos["lead-researcher"] and \
        pos["lead-researcher"] + 1 == pos["research-helper"], pos
    assert pos["builder"] + 1 == pos["lead-builder"] and \
        pos["lead-builder"] + 1 == pos["builder-helper"], pos
    assert pos["reviewer-security"] + 1 == pos["reviewer-architecture"] and \
        pos["reviewer-architecture"] + 1 == pos["lead-reviewer"] and \
        pos["lead-reviewer"] + 1 == pos["reviewer-helper"], pos
    assert pos["spec"] < pos["planner"] < pos["research"], pos


# Architecture reviewer is reviewer-architecture's display name now ("Design reviewer" read as
# if it reviewed visual design, not code structure); the role id is unchanged, since saved
# custom agents, workflows and run records name it by id.
def test_reviewer_architecture_is_now_called_architecture_reviewer():
    d = agent_profiles.BY_ID["reviewer-architecture"]
    assert d.id == "reviewer-architecture", "the id never changes, only the display name"
    assert d.name == "Architecture reviewer"
