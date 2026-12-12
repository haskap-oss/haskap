# tests/providers/test_catalog_refresh.py
# Purpose: Checks the controlled catalogue refresh (harness.providers.catalog_refresh): discovery
#   only, never inference, never an invented or unsupported model as an option.
# Used by: pytest (scripts/run_tests.py collects it).
# What it must hold, as behaviour, against loopback stand-ins (nothing reaches a provider):
# - a refresh sends only the documented model-list GETs (one per API key connection, none for the
#   GLM Coding Plan or the Claude subscription), zero inference requests, and says how many;
# - a model a provider lists that Haskap's catalogue lacks is "not supported yet": recorded and
#   shown, never an option in a picker or a proposal, and the catalogue itself is unchanged;
# - a connection that is turned off or not connected is skipped: nothing is sent for it;
# - a second refresh within the interval answers from the cache; a saved key (a configuration
#   change) or the interval passing reads again; nothing polls on its own;
# - a change of the pinned runtime makes the connection due and its compatibility is checked
#   again (a model newer than the pin is refused there).

from __future__ import annotations

import json
import os
import time

import pytest

from harness.catalog.enforcement import known_models
from harness.providers import accounts, availability, catalog_refresh
from harness.runtime import profile_defaults as pd
from harness.runtime import provider_keys as pk
from tests.support import kimi_standin, provider_standin, zai_standin
from tests.support import limit_world as lw


# Provides tmp_path as the working directory with every provider key variable unset; function
# scope.
@pytest.fixture
def here(tmp_path, monkeypatch):
    monkeypatch.chdir(tmp_path)
    for name in ("OPENAI_API_KEY", "ANTHROPIC_API_KEY", "KIMI_API_KEY", "ZAI_API_KEY",
                 "ZAI_CODING_API_KEY", "KIMI_CODE_API_KEY"):
        monkeypatch.delenv(name, raising=False)
    return tmp_path


# Provides the API, Kimi Platform and Z.ai stand-ins named in the endpoints override, with the
# Anthropic, OpenAI, Kimi Platform and GLM Coding Plan keys saved; shuts them down afterwards.
@pytest.fixture
def sites(here, monkeypatch):
    apis, kimi, zai = provider_standin.start(), kimi_standin.start(), zai_standin.start()
    monkeypatch.setenv(pk.ENDPOINTS_ENV, json.dumps({
        "anthropic": apis.base, "openai": apis.base, "kimi": kimi.base, "glm": zai.base,
        "glm-coding": zai.base}))
    pk.save("openai", provider_standin.GOOD["openai"])
    pk.save("anthropic", provider_standin.GOOD["anthropic"])
    pk.save("kimi", kimi_standin.PLATFORM_KEY)
    pk.save("glm-coding", zai_standin.CODING_KEY)
    yield apis, kimi, zai
    for s in (apis, kimi, zai):
        getattr(s, "release", None) and s.release.set()
        s.shutdown()
        s.server_close()


# Returns every request the stand-ins saw as (site, method, path).
def seen(apis, kimi, zai) -> list[tuple[str, str, str]]:
    return ([("apis", "GET", s["path"]) for s in apis.seen]
            + [("apis", "POST", p["path"]) for p in apis.posts]
            + [("kimi", s["method"], s["path"]) for s in kimi.seen]
            + [("zai", "GET", g["path"]) for g in zai.gets]
            + [("zai", "POST", "chat") for _ in zai.requests])


# A refresh asked by the person reads one model list per API key connection and nothing else:
# no inference anywhere, none for the GLM Coding Plan, and the answer counts exactly that.
def test_a_refresh_sends_only_the_documented_model_list_reads_and_no_inference(sites):
    apis, kimi, zai = sites
    assert seen(apis, kimi, zai) == [], "saving keys sent nothing"
    out = catalog_refresh.refresh(why="user")
    got = seen(apis, kimi, zai)
    assert sorted(got) == [("apis", "GET", "/v1/models")] * 2 + [("kimi", "GET", "/v1/models")]
    assert out["inference_requests"] == 0 and out["requests"] == 3
    r = out["routes"]
    assert {k: r[k]["state"] for k in ("openai", "anthropic", "kimi", "glm-coding")} == {
        "openai": "refreshed", "anthropic": "refreshed", "kimi": "refreshed",
        "glm-coding": "unsupported"}
    assert [r[k]["requests"] for k in ("openai", "anthropic", "kimi", "glm-coding")] == [1, 1, 1, 0]
    for k in ("claude-code", "chatgpt", "kimi-code"):
        assert r[k]["state"] == "skipped" and r[k]["requests"] == 0, k
    assert r["openai"]["line"] == (f"{r['openai']['name']}: "
                                   f"{len(provider_standin.MODELS['openai'])} models listed.")
    assert "no model list" in r["glm-coding"]["line"]


# A model the provider lists that Haskap's catalogue does not have is recorded as not supported
# yet, said in the profile summary, and never offered: not in a picker, not in a proposal; the
# catalogue is unchanged.
def test_a_listed_model_haskap_lacks_is_not_supported_and_never_an_option(sites):
    apis, _kimi, _zai = sites
    apis.models["openai"] = [*apis.models["openai"], "gpt-9-imaginary"]
    before = list(known_models())
    out = catalog_refresh.refresh(["openai"], why="user")
    assert out["routes"]["openai"]["listed_not_supported"] == ["gpt-9-imaginary"]
    assert "not supported by Haskap yet" in out["routes"]["openai"]["line"]
    cat = catalog_refresh.view()
    assert catalog_refresh.not_supported(cat) == [
        {"route": "openai", "name": accounts.routes()["openai"].adapter.name,
         "ids": ["gpt-9-imaginary"]}]
    assert list(known_models()) == before, "discovery never adds to the catalogue"
    picks = [o["model"] for o in availability.options("builder")]
    assert not any("gpt-9-imaginary" in m for m in picks)
    prop = pd.for_profiles(saved={})
    chains = [e["model"] for a in prop["agents"] for e in a["proposed"] or ()]
    assert chains and not any("gpt-9-imaginary" in m for m in chains)


# A turned-off connection is skipped (its key is never used to list models); turned on again it
# is read.
def test_a_turned_off_connection_is_not_read(sites):
    apis, kimi, zai = sites
    accounts.set_permitted("anthropic", False)
    accounts.set_permitted("openai", False)
    out = catalog_refresh.refresh(["anthropic", "openai"], why="user")
    assert [out["routes"][k]["state"] for k in ("anthropic", "openai")] == ["skipped", "skipped"]
    assert "Turned off" in out["routes"]["anthropic"]["line"]
    assert seen(apis, kimi, zai) == [] and out["requests"] == 0
    assert "anthropic" not in catalog_refresh.due() and "openai" not in catalog_refresh.due()
    accounts.set_permitted("anthropic", True)
    assert catalog_refresh.refresh(["anthropic"], why="user")["requests"] == 1


# Within MIN_INTERVAL_S a second refresh answers from the cache (nothing sent); after it, or when
# a key is saved again (a configuration change), the list is read again. "expiry" reads only what
# is due.
def test_refreshes_are_deduplicated_and_a_saved_key_or_expiry_reads_again(sites):
    apis, _kimi, _zai = sites
    t0 = 1_900_000_000.0
    catalog_refresh.refresh(["openai"], why="user", now=t0)
    n = len(apis.seen)
    again = catalog_refresh.refresh(["openai"], why="user", now=t0 + 60)
    assert again["routes"]["openai"]["state"] == "deduplicated" and again["requests"] == 0
    assert len(apis.seen) == n
    assert "openai" not in catalog_refresh.due(now=t0 + 60)
    # Nothing is due before EXPIRY_S: an "expiry" refresh then sends nothing.
    assert catalog_refresh.refresh(["openai"], why="expiry", now=t0 + 600)["requests"] == 0
    assert "openai" in catalog_refresh.due(now=t0 + catalog_refresh.EXPIRY_S + 1)
    late = catalog_refresh.refresh(["openai"], why="expiry", now=t0 + catalog_refresh.EXPIRY_S + 1)
    assert late["routes"]["openai"]["state"] == "refreshed" and len(apis.seen) == n + 1
    # A key saved again: the cache is forgotten, the next refresh reads it.
    pk.save("openai", provider_standin.GOOD["openai"])
    assert "openai" in catalog_refresh.due(now=t0 + catalog_refresh.EXPIRY_S + 2)
    out = catalog_refresh.refresh(["openai"], why="user", now=t0 + catalog_refresh.EXPIRY_S + 2)
    assert out["routes"]["openai"]["state"] == "refreshed" and len(apis.seen) == n + 2


# A different pinned runtime makes the connection due, and its compatibility is checked again:
# Claude Haiku 5.5 needs a newer Claude Code than an older pin, so it is refused there; with the
# real pin it is not. The Claude subscription has no model list: nothing is sent.
def test_a_runtime_change_makes_the_connection_due_and_rechecks_compatibility(here, monkeypatch):
    from harness.runtime import toolchains

    lw.connect(monkeypatch, "claude-code")
    real = toolchains.declared()
    availability._PINNED.clear()
    try:
        first = catalog_refresh.refresh(["claude-code"], why="user")
        e = first["routes"]["claude-code"]
        assert (e["state"], e["requests"]) == ("unsupported", 0)
        assert e["compat"]["runtime"] == real["claude_code"]["version"]
        assert not [x for x in e["compat"]["refused"] if x["kind"] == "runtime_version"]
        assert "claude-code" not in catalog_refresh.due()
        monkeypatch.setattr(toolchains, "declared", lambda: {
            **real, "claude_code": {**real["claude_code"], "version": "2.1.285"}})
        availability._PINNED.clear()
        assert "claude-code" in catalog_refresh.due(), "a new pin makes the connection due"
        out = catalog_refresh.refresh(["claude-code"], why="runtime")
        refused = {x["model"]: x["kind"] for x in out["routes"]["claude-code"]["compat"]["refused"]}
        assert refused.get("anthropic/claude-haiku-5-5") == "runtime_version"
        assert out["requests"] == 0 and out["inference_requests"] == 0
    finally:
        availability._PINNED.clear()


# An unknown reason is refused; the cache file holds ids and numbers only.
def test_the_cache_holds_no_secret_and_an_unknown_reason_is_refused(sites):
    with pytest.raises(ValueError):
        catalog_refresh.refresh(why="sometimes")
    catalog_refresh.refresh(why="user")
    text = catalog_refresh._path().read_text(encoding="utf-8")
    for key in (provider_standin.GOOD["openai"], provider_standin.GOOD["anthropic"],
                kimi_standin.PLATFORM_KEY, zai_standin.CODING_KEY):
        assert key not in text
    if os.name != "nt":  # Windows has no permission bits: its access lists decide
        assert oct(catalog_refresh._path().stat().st_mode & 0o777) == "0o600"


# ------------------------------------------------------------------ the two subscription lists

# Provides the ChatGPT plan's sign-in stand-in (tests/support/standin_openai_auth.py, which also
# serves /v1/models for the tokens it issued) in a local-only process, signed in as a person
# does; closed afterwards.
@pytest.fixture
def chatgpt(here, monkeypatch):
    import urllib.request

    from harness.subscription import openai_signin
    from tests.support.standin_openai_auth import OpenAIAuth

    auth = OpenAIAuth(models=("gpt-6.1-sol", "gpt-6-luna", "gpt-9-imaginary"))
    for k, v in auth.env().items():
        monkeypatch.setenv(k, v)
    monkeypatch.setenv("HASKAP_LOCAL_ONLY", "1")
    a = openai_signin.Attempt()
    urllib.request.urlopen(a.authorize_url, timeout=10).read()
    assert a.status == "done", a.message
    assert accounts.routes()["chatgpt"].usable
    yield auth
    auth.close()


# Returns the stand-in's requests after the first n, as (method, path).
def since(auth, n: int) -> list[tuple[str, str]]:
    return [(r["method"], r["path"]) for r in auth.requests[n:]]


# The ChatGPT plan: one model-list GET per refresh, nothing else. A renewal of the sign-in during
# the read adds exactly the token request, the sign-in configuration and the keys; after a refused
# token the list is read once more. The answer counts each request; never an inference request.
RENEWAL = [("POST", "/api/accounts/oauth/token"), ("GET", "/.well-known/openid-configuration"),
           ("GET", "/jwks")]


def test_the_chatgpt_plan_refresh_reads_its_model_list_once_and_counts_a_renewal(chatgpt):
    from harness.subscription import openai_signin, store

    n = len(chatgpt.requests)
    out = catalog_refresh.refresh(["chatgpt"], why="user")
    e = out["routes"]["chatgpt"]
    assert since(chatgpt, n) == [("GET", "/v1/models")]
    assert (e["state"], e["requests"], out["requests"], out["inference_requests"]) == (
        "refreshed", 1, 1, 0)
    assert e["listed_not_supported"] == ["gpt-9-imaginary"]
    # The access token is refused: renewed once, then the list read again.
    chatgpt.access_tokens.clear()
    n = len(chatgpt.requests)
    out = catalog_refresh.refresh(["chatgpt"], why="connect")
    assert since(chatgpt, n) == [("GET", "/v1/models"), *RENEWAL, ("GET", "/v1/models")]
    assert (out["routes"]["chatgpt"]["requests"], out["requests"]) == (5, 5)
    # The token is due for early renewal: renewed before the one list read.
    rec = store.load("openai")
    store.update("openai", expires_at=time.time() + openai_signin.REFRESH_MARGIN / 2)
    assert store.load("openai")["access_token"] == rec["access_token"]
    n = len(chatgpt.requests)
    out = catalog_refresh.refresh(["chatgpt"], why="connect")
    assert since(chatgpt, n) == [*RENEWAL, ("GET", "/v1/models")]
    assert (out["routes"]["chatgpt"]["requests"], out["inference_requests"]) == (4, 0)
    assert not [r for r in chatgpt.requests if "responses" in r["path"] or "chat" in r["path"]]


# Kimi Code: one model-list read and one tier read, each a GET to the Kimi Code CLI's local
# server; the account sees no chat request.
def test_kimi_code_refresh_reads_its_list_and_tier_through_the_cli_and_nothing_else(
        here, kimi, monkeypatch):
    from harness.subscription import kimi_server

    kimi.sign_in()
    sent: list[tuple[str, str]] = []
    real = kimi_server._call

    # Records each request Haskap makes to the CLI's server, then makes it.
    def call(rec, method, path, body=None, **kw):
        sent.append((method, path.split("?", 1)[0]))
        return real(rec, method, path, body, **kw)

    monkeypatch.setattr(kimi_server, "_call", call)
    chats = len(kimi.world.chat_requests())
    out = catalog_refresh.refresh(["kimi-code"], why="user")
    e = out["routes"]["kimi-code"]
    assert sent == [("GET", "/api/v1/models"), ("GET", "/api/v1/oauth/userinfo")], sent
    assert (e["state"], e["requests"], out["requests"], out["inference_requests"]) == (
        "refreshed", 2, 2, 0)
    assert len(kimi.world.chat_requests()) == chats == 0
    assert e["offered_count"] and e["offered_count"] >= 1
