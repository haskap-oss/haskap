# tests/providers/test_catalogue_refresh.py
# Purpose: Checks the model catalogue as refreshed from the providers'
#   documentation, and what that refresh may and may not change.
# Used by: pytest (scripts/run_tests.py collects it).
#
# What it must hold, as behaviour:
# - The documented models are recorded with their documented capabilities, the
#   GPT-5.6 models stay usable, and every model an API route can run has a
#   configured price (a model with none is not admitted to an API allowance).
# - A model newer than the runtime Haskap pins for a subscription connection
#   (Claude Haiku 5.5 needs Claude Code 2.1.293) is Unavailable there with that
#   reason, and usable on the API; the current pins meet every minimum the
#   catalogue records. The pinned runtimes themselves, read offline, carry the
#   ids the catalogue offers on them.
# - The update changes no saved profile, fills no empty one and moves no
#   backup; a model the provider retires stays saved, says why, and nothing is
#   chosen in its place.
# - Account discovery is metadata only and only when asked: saving a key sends
#   nothing; Refresh model list sends exactly the documented list request and
#   no inference; a sign-in and its model list never record a successful
#   inference. Only a completed request does ("Last used successfully").
# Everything runs against loopback stand-ins; nothing reaches a provider.

from __future__ import annotations

import json
import os
import re
import subprocess

import pytest

from harness import providers
from harness.catalog.enforcement import known_models, model_info
from harness.providers import accounts, availability, connections, last_used
from harness.runtime import agent_profiles
from harness.runtime import provider_keys as pk
from harness.workflow import agents as wf_agents
from tests.support import kimi_standin, provider_standin, zai_standin
from tests.support.claude_fixture import needs_claude, real_claude
from tests.support.kimi_fixture import needs_real_cli, real_cli
from tests.support.plan_standin import needs_codex

NEW = ("anthropic/claude-opus-5-5", "anthropic/claude-sonnet-5-5", "anthropic/claude-haiku-5-5",
       "openai/gpt-6.1-sol", "openai/gpt-6-sol", "openai/gpt-6-luna", "openai/gpt-5.6-luna")


# Provides tmp_path as the working directory with the provider key variables
# unset; function scope.
@pytest.fixture
def here(tmp_path, monkeypatch):
    monkeypatch.chdir(tmp_path)
    for name in ("OPENAI_API_KEY", "ANTHROPIC_API_KEY", "KIMI_API_KEY", "ZAI_API_KEY",
                 "ZAI_CODING_API_KEY", "KIMI_CODE_API_KEY"):
        monkeypatch.delenv(name, raising=False)
    return tmp_path


# ------------------------------------------------------------------ the catalogue


# The new documented models (and GPT-6 Astra) are in the catalogue with tool
# calls and vision from the provider's documentation, the GPT-5.6 models stay
# available on the API and the ChatGPT plan, and an image role can use GPT-6
# Astra.
def test_documented_models_are_offered_with_documented_capabilities_on_both_routes():
    rts = wf_agents.static_routes()
    for ref in NEW + ("openai/gpt-6-astra",):
        assert ref in known_models(), ref
        assert {"tool_calls", "vision"} <= set(model_info(ref)["caps"]), ref
        assert model_info(ref)["source"] != "litellm", "read from the provider's documentation"
    # The GPT-5.6 models are still served on the API and on a ChatGPT plan.
    for ref in ("openai/gpt-5.6-sol", "openai/gpt-5.6-terra"):
        for route in ("openai", "chatgpt"):
            a = availability.of({"route": route, "model": ref}, ("tool_calls", "vision"), rts=rts)
            assert a["available"], (route, ref, a)
    # An image role can use GPT-6 Astra now (its page: image input, function calling).
    a = availability.of({"route": "openai", "model": "openai/gpt-6-astra"},
                        agent_profiles.BY_ID["visual-inspector"].needs,
                        profile="visual-inspector", rts=rts)
    assert a["available"], a


# Every model an API route can run has a configured price (so none falls back
# to litellm's table), an unlisted model is unpriced, and Haiku 5.5's
# long-prompt tier charges the higher rate above 100,000 prompt tokens.
def test_every_model_an_api_route_can_run_has_a_configured_price():
    from harness.record import prices

    table = prices.configured()
    api = [m for m in known_models()
           if (a := providers.adapter(providers.split(m)[0])) is not None and a.route == providers.API]
    assert api and all(m in table.models for m in api), [m for m in api if m not in table.models]
    assert prices.price_of("openai/gpt-6-nova") is None
    assert prices.snapshot_for(["openai/gpt-6-nova"]).unpriced == ("openai/gpt-6-nova",)
    # Haiku 5.5's long-prompt tier: a prompt above 100,000 tokens pays the higher rates.
    haiku = table.models["anthropic/claude-haiku-5-5"]
    assert haiku.cost(prices.Usage(prompt=100_001, output=0)) == pytest.approx(100_001 * 0.50 / 1e6)
    assert haiku.cost(prices.Usage(prompt=100_000, output=0)) == pytest.approx(100_000 * 0.10 / 1e6)


# With Claude Code pinned at 2.1.285 (older than Haiku 5.5's 2.1.293), Haiku
# 5.5 is Unavailable on the subscription for "runtime_version" naming both
# versions, usable on the API, incompatible in the pickers and refused when
# saved; with the real pins every recorded minimum is met.
def test_a_model_newer_than_the_pinned_runtime_is_unavailable_there_and_usable_on_the_api(
        monkeypatch):
    from harness.runtime import toolchains

    real = toolchains.declared()
    # The earlier pin, older than Claude Haiku 5.5 needs.
    monkeypatch.setattr(toolchains, "declared", lambda: {
        **real, "claude_code": {**real["claude_code"], "version": "2.1.285"}})
    availability._PINNED.clear()
    try:
        rts = wf_agents.static_routes()
        sel = {"route": "claude-code", "model": "anthropic/claude-haiku-5-5"}
        a = availability.of(sel, ("tool_calls",), rts=rts)
        pinned = availability.pinned_runtime("claude-code")
        assert pinned == "2.1.285" and (a["available"], a["kind"]) == (False, "runtime_version")
        assert "2.1.293" in a["reason"] and pinned in a["reason"]
        assert availability.of({"route": "anthropic", "model": "anthropic/claude-haiku-5-5"},
                               ("tool_calls",), rts=rts)["available"]
        # Not offered as a choice that can be saved on the subscription.
        opts = {(o["route"], o["model"]): o for o in availability.options("builder", rts)}
        assert opts[("claude-code", "anthropic/claude-haiku-5-5")]["incompatible"]
        with pytest.raises(agent_profiles.SelectionRefused):
            agent_profiles.save("builder", sel, [], rts=rts)
        assert agent_profiles.get("builder") is None
    finally:
        availability._PINNED.clear()
    # The real pins: every runtime minimum the catalogue records is met.
    monkeypatch.setattr(toolchains, "declared", lambda: real)
    for ref in known_models():
        for route in (model_info(ref).get("runtime_min") or {}):
            assert availability.catalogue_refusal(route, ref) is None, (route, ref)


# A newer pinned Claude Code (2.1.293) makes Haiku 5.5 usable on the
# subscription: the answer comes from the toolchain declaration.
def test_the_version_rule_follows_the_pinned_runtime(monkeypatch):
    from harness.runtime import toolchains

    real = toolchains.declared()
    monkeypatch.setattr(toolchains, "declared", lambda: {
        **real, "claude_code": {**real["claude_code"], "version": "2.1.293"}})
    availability._PINNED.clear()
    try:
        assert availability.catalogue_refusal("claude-code", "anthropic/claude-haiku-5-5") is None
    finally:
        availability._PINNED.clear()


# Read offline from the pinned Codex binary (as Haskap gives Codex its
# catalogue), every OpenAI model offered on the ChatGPT plan is listed and takes
# images.
@needs_codex()
def test_the_pinned_codex_lists_every_openai_model_offered_on_the_plan(tmp_path):
    from harness.subscription import codex_runtime

    bundled = codex_runtime.known_models(tmp_path / "codex-home")
    for ref in availability.route_models("chatgpt"):
        slug = providers.split(ref)[1]
        assert slug in bundled and bundled[slug]["visibility"] == "list", slug
        assert "image" in bundled[slug]["input_modalities"], slug


# Read offline from the pinned Claude Code binary, every model id offered on
# the subscription (Haiku 5.5 among them) is present.
@needs_claude()
def test_the_pinned_claude_code_carries_the_ids_it_is_offered_haiku_5_5_among_them():
    blob = real_claude()["binary"].read_bytes()
    for ref in availability.route_models("claude-code"):
        slug = providers.split(ref)[1].encode()
        if availability.catalogue_refusal("claude-code", ref) is None:
            assert re.search(re.escape(slug) + rb"(?![-0-9])", blob), slug
    assert availability.catalogue_refusal("claude-code", "anthropic/claude-haiku-5-5") is None
    assert re.search(rb"claude-haiku-5-5(?![-0-9])", blob)


# The pinned Kimi Code CLI's bundle carries every membership alias offered on
# Kimi Code, but those Kimi released after it (K3.1 Pro), which the CLI takes from
# Kimi's model list for the account (test_capability_registry.AFTER_THE_PIN).
@needs_real_cli()
def test_the_pinned_kimi_code_cli_carries_the_membership_aliases():
    from tests.providers.test_capability_registry import AFTER_THE_PIN

    entry = real_cli()["entry"]
    text = entry.read_text(encoding="utf-8", errors="replace")
    for ref in availability.route_models("kimi-code"):
        if ref in AFTER_THE_PIN:
            continue
        alias = providers.split(ref)[1]
        assert f'\\"{alias}\\":{{\\"id\\":\\"{alias}\\"' in text or f'"{alias}":{{"id":"{alias}"' in text, alias


# ------------------------------------------------------------------ saved profiles


SAVED = {
    "builder": {"primary": {"route": "openai", "model": "openai/gpt-5.6-sol"},
                "backups": [{"route": "claude-code", "model": "anthropic/claude-sonnet-5"},
                            {"route": "glm", "model": "glm/glm-5.3"},
                            {"route": "chatgpt", "model": "openai/gpt-5.6-terra"}],
                "saved_at": 1760000000.0},
    "spec": {"primary": {"route": "chatgpt", "model": "openai/gpt-5.6-terra"},
             "backups": [{"route": "anthropic", "model": "anthropic/claude-opus-5"}],
             "saved_at": 1760000001.0},
    "reviewer-security": {"primary": {"route": "anthropic", "model": "anthropic/claude-sonnet-4-6"},
                          "backups": [], "saved_at": 1760000002.0},
}


# Writes SAVED as the saved agent profiles and returns the file's bytes.
def _write_saved() -> bytes:
    agent_profiles._write(json.loads(json.dumps(SAVED)))
    return agent_profiles._path().read_bytes()


# Every page, picker, the providers listing, the routing decision and the
# CLI's status read the saved profiles without rewriting them: saved chains are
# unchanged, empty profiles stay empty, and the new models are offered as
# choices.
def test_the_update_changes_no_saved_profile_fills_none_and_moves_no_backup(journey):
    import urllib.request

    from harness.providers import check_command
    from tests.support import signin

    for p in agent_profiles.PROFILES:
        agent_profiles.clear(p.id)
    before = _write_saved()

    # Gets `path` from the journey UI with its session and returns the JSON
    # answer.
    def get(path):
        req = urllib.request.Request(journey["base"] + path,
                                     headers=signin.headers(journey["session"]))
        with urllib.request.urlopen(req, timeout=30) as r:
            return json.loads(r.read())

    # Everything that reads profiles and the catalogue: the pages, every
    # picker, the providers page, the routing decision and the CLI's status.
    listing = get("/api/agent-profiles")
    offered = set()
    for p in agent_profiles.PROFILES:
        offered |= {o["model"] for o in get(f"/api/agent-profiles/{p.id}/options")["options"]}
    get("/api/providers")
    for p in agent_profiles.PROFILES:
        cfg = agent_profiles.get(p.id)
        st = availability.agent_status(p.id, cfg.chain() if cfg else [],
                                       availability.Context("planner"))
        assert cfg is not None or not st["available"], "nothing is chosen for an empty profile"
    check_command.status()

    assert set(NEW) <= offered, "the new models are offered as choices"
    assert agent_profiles._path().read_bytes() == before, "nothing rewrote the saved profiles"
    for pid, want in SAVED.items():
        got = agent_profiles.get(pid)
        assert (got.primary, got.backups) == (want["primary"], want["backups"]), pid
    empty = [p.id for p in agent_profiles.PROFILES if p.id not in SAVED]
    assert empty and all(agent_profiles.get(pid) is None for pid in empty), "empty stays empty"
    shown = {v["id"]: v for v in listing["profiles"]}
    assert all(shown[pid]["saved"] is None for pid in empty)
    assert [(e["route"], e["model"]) for e in shown["builder"]["chain"]] == [
        (e["route"], e["model"]) for e in [SAVED["builder"]["primary"], *SAVED["builder"]["backups"]]]


# A model retired on the OpenAI API (a stand-in date) stays saved as the
# primary, Unavailable with the reason, and the person's first backup is used;
# saving the profile again keeps it, a new choice of it is refused, the ChatGPT
# plan still serves it, and before that date it is not retired.
def test_a_retired_model_stays_saved_says_why_and_is_never_swapped(here, monkeypatch):
    agent_profiles._write(json.loads(json.dumps(SAVED)))
    before = agent_profiles._path().read_bytes()
    ref = "openai/gpt-5.6-sol"
    monkeypatch.setitem(__import__("harness.catalog.enforcement", fromlist=["_INFO"])._INFO, ref,
                        {**model_info(ref), "retired": {"openai": "2026-01-01"}})
    rts = wf_agents.static_routes()

    view = agent_profiles.view("builder", rts=rts)
    primary = view["chain"][0]
    assert (primary["model"], primary["available"], primary["kind"]) == (ref, False, "retired")
    assert "retired" in primary["reason"] and "2026" in primary["reason"]
    assert view["effective"]["index"] == 1 and view["effective"]["model"] == "anthropic/claude-sonnet-5"
    assert agent_profiles._path().read_bytes() == before, "reading it changed nothing"

    # Saved again as it is: kept. A new profile choosing it: refused, with the reason.
    cfg = SAVED["builder"]
    agent_profiles.save("builder", cfg["primary"], cfg["backups"], rts=rts)
    assert agent_profiles.get("builder").primary == cfg["primary"]
    with pytest.raises(agent_profiles.SelectionRefused) as err:
        agent_profiles.save("research", {"route": "openai", "model": ref}, [], rts=rts)
    assert "retired" in err.value.problems[0]["message"]
    assert agent_profiles.get("research") is None
    assert availability.of({"route": "chatgpt", "model": ref}, ("tool_calls",), rts=rts)["available"]
    # Before the day it is not retired.
    import datetime

    assert availability.catalogue_refusal("openai", ref, today=datetime.date(2025, 12, 31)) is None


# ------------------------------------------------------------------ discovery


# Provides the provider, Kimi and Z.ai stand-ins named in the endpoints
# override; shuts them down afterwards. Function scope.
@pytest.fixture
def sites(here, monkeypatch):
    apis, kimi, zai = provider_standin.start(), kimi_standin.start(), zai_standin.start()
    monkeypatch.setenv(pk.ENDPOINTS_ENV, json.dumps({
        "anthropic": apis.base, "openai": apis.base, "kimi": kimi.base, "glm": zai.base,
        "glm-coding": zai.base}))
    yield apis, kimi, zai
    for s in (apis, kimi, zai):
        getattr(s, "release", None) and s.release.set()
        s.shutdown()
        s.server_close()


# Saving keys sends nothing and records no successful request; Refresh model
# list sends one GET /v1/models per route that has a list and no inference
# (none for the GLM Coding Plan), accepts the keys without recording use, and
# the account's list then decides what is offered.
def test_saving_a_key_sends_nothing_and_refresh_reads_only_the_documented_list(sites):
    apis, kimi, zai = sites
    pk.save("openai", provider_standin.GOOD["openai"])
    pk.save("anthropic", provider_standin.GOOD["anthropic"])
    pk.save("kimi", kimi_standin.PLATFORM_KEY)
    pk.save("glm-coding", zai_standin.CODING_KEY)
    assert (apis.seen, apis.posts, kimi.seen, zai.requests) == ([], [], [], []), "saving sent nothing"
    rts = accounts.routes()
    for rid in ("openai", "anthropic", "kimi", "glm-coding"):
        entry = connections.route_entry(rts[rid], rts)
        assert entry["last_used"] is None, "a saved key is not a successful request"
        assert entry["lists_models"] is (rid != "glm-coding"), rid

    # Refresh model list (what the card's button posts: accounts.refresh_models).
    for rid in ("openai", "anthropic", "kimi"):
        accounts.refresh_models(rid)
    got = sorted((s["path"], "GET") for s in apis.seen) + sorted(
        (s["path"], s["method"]) for s in kimi.seen)
    assert got == [("/v1/models", "GET")] * 3, got
    assert apis.posts == [] and zai.requests == [], "no inference"
    assert accounts.refresh_models("glm-coding") == {"supported": False}
    assert zai.requests == [] and zai.gets == []
    rts = accounts.routes()
    for rid in ("openai", "anthropic", "kimi"):
        assert pk.status(rid)["state"] == "accepted"
        assert last_used.of(rid) is None and connections.route_entry(rts[rid], rts)["last_used"] is None
    # The account's list now decides what is offered there (Available or not).
    assert rts["openai"].offered == frozenset(provider_standin.MODELS["openai"])
    not_listed = availability.of({"route": "openai", "model": "openai/gpt-6-sol"}, (), rts=rts)
    assert (not_listed["available"], not_listed["kind"]) == (False, "not_offered")


# Only a completed request reported by the run records "last used", for the
# key it used: a proxied answer alone records nothing, another key or a
# Disconnect starts again, and the card shows the model and time.
def test_only_a_completed_request_is_last_used_and_it_is_the_keys_own(sites, tmp_path):
    from harness.agents import chain
    from harness.runtime.proxy import Proxy
    from tests.providers.test_api_credentials import RESPONSES, _post

    apis, _kimi, _zai = sites
    key = provider_standin.GOOD["openai"]
    pk.save("openai", key)
    chain._LAST_TOLD.clear()
    # A real request through a run's egress proxy, answered by the stand-in.
    from harness.runtime import proxy as proxy_mod

    old = proxy_mod.UPSTREAM.get("openai")
    proxy_mod.UPSTREAM["openai"] = apis.base + "/v1"
    p = Proxy({"OPENAI_API_KEY": key}, log_path=tmp_path / "proxy.jsonl", run_id="run-lu").start()
    try:
        token, _ = p.state.mint(role="builder", adapter="openai", call_id="call-1")
        status, _ = _post(p.base_url, RESPONSES[0], token, RESPONSES[1])
    finally:
        p.stop()
        proxy_mod.UPSTREAM["openai"] = old
    assert status == 200 and len(apis.posts) == 1
    assert last_used.of("openai") is None, "the proxy's answer alone records nothing"
    # The run's own report that the call completed (sdk_stages / spec).
    chain.remember_api_outcome("openai", "openai/gpt-5.6-terra")
    rec = last_used.of("openai")
    assert rec is not None and rec["model"] == "openai/gpt-5.6-terra"
    rts = accounts.routes()
    shown = connections.route_entry(rts["openai"], rts)["last_used"]
    assert shown["name"] == "GPT-5.6 Terra" and shown["at"] == rec["at"]
    # A failed call records nothing; another key, or a Disconnect, starts again.
    assert last_used.of("anthropic") is None
    pk.save("openai", "sk-standin-another-key-0000000009")
    assert last_used.of("openai") is None
    pk.save("openai", key)
    assert last_used.of("openai") is not None
    accounts.disconnect("openai")
    pk.save("openai", key)
    assert last_used.of("openai") is None, "a Disconnect ends what the old connection showed"


# The ChatGPT sign-in and its model list, and Refresh model list, record no
# successful request; only a turn the runtime completed does.
def test_a_sign_in_and_its_model_list_never_record_a_successful_request(tmp_path, monkeypatch):
    from harness.subscription import broker, codex_runtime, openai_signin
    from tests.support.standin_openai_auth import OpenAIAuth

    auth = OpenAIAuth()
    try:
        for k, v in auth.env().items():
            monkeypatch.setenv(k, v)
        monkeypatch.setenv("HASKAP_SUBSCRIPTIONS", str(tmp_path / "subs"))
        monkeypatch.setenv("HASKAP_LOCAL_ONLY", "1")
        a = openai_signin.Attempt()
        import urllib.request

        urllib.request.urlopen(a.authorize_url, timeout=10).read()
        assert a.status == "done", a.message
        accounts.refresh_models("chatgpt")
        paths = [r["path"] for r in auth.requests]
        assert paths.count("/v1/models") == 2, "once on sign-in, once on Refresh"
        assert not any("responses" in p or "chat" in p for p in paths), paths
        rts = accounts.routes()
        entry = connections.route_entry(rts["chatgpt"], rts)
        assert entry["connected"] and entry["lists_models"] and entry["last_used"] is None
        assert last_used.of("chatgpt") is None

        s = broker.Session(provider="openai", model="gpt-5.6-terra", instructions="x",
                           tools_socket=None)
        s._remember(codex_runtime.TurnResult(status="failed"), None)
        assert last_used.of("chatgpt") is None, "a turn that did not complete records nothing"
        s._remember(codex_runtime.TurnResult(status="completed", requests=1), None)
        rec = last_used.of("chatgpt")
        assert rec is not None and rec["model"] == "openai/gpt-5.6-terra"
    finally:
        auth.close()


# The last-used record holds no key and is written 0600.
def test_no_key_or_sign_in_value_is_written_with_last_used(sites, tmp_path):
    from harness.agents import chain

    key = provider_standin.GOOD["anthropic"]
    pk.save("anthropic", key)
    chain._LAST_TOLD.clear()
    accounts.api_outcome("anthropic", "anthropic/claude-sonnet-5", completed=True)
    raw = last_used._path().read_text()
    assert key not in raw and oct(os.stat(last_used._path()).st_mode & 0o777) == "0o600"
    assert last_used.of("anthropic")["model"] == "anthropic/claude-sonnet-5"


# The providers page's data never claims "verified", "working" or "tested"
# (only "not verified" for a setting Haskap cannot read), and the last-used
# line is absent until a request completes.
def test_the_card_says_not_yet_used_or_when_it_was(sites):
    pk.save("openai", provider_standin.GOOD["openai"])
    rts = accounts.routes()
    cards = connections.cards(rts)
    blob = json.dumps(cards).lower()
    claim = r"(?<!\bnot )\b(verified|working|tested)\b"
    assert not re.search(claim, blob), re.findall(r".{40}" + claim + r".{40}", blob)
    assert "not verified" in blob, "a setting Haskap cannot read is said to be not verified"
    entry = connections.route_entry(rts["openai"], rts)
    assert entry["connected"] and entry["last_used"] is None
    assert connections.route_entry(rts["anthropic"], rts)["last_used"] is None


# The pinned Codex runtime's bundled model list can be read with no network
# (in a network namespace with none) and covers the ChatGPT plan's models.
def test_the_offline_checks_need_no_network(monkeypatch, tmp_path):
    from harness.runtime import toolchains

    found = toolchains.codex()
    if found is None or not os.path.exists("/usr/bin/unshare"):
        pytest.skip("the pinned Codex runtime or unshare is not here")
    env = {"PATH": "/usr/bin:/bin", "HOME": str(tmp_path), "CODEX_HOME": str(tmp_path / "c")}
    done = subprocess.run(["unshare", "-rn", str(found["binary"]), "debug", "models", "--bundled"],
                          env=env, capture_output=True, text=True, timeout=60, check=False)
    if done.returncode != 0 and "unshare" in done.stderr:
        pytest.skip("user namespaces are not available here")
    slugs = {m["slug"] for m in json.loads(done.stdout)["models"]}
    assert {providers.split(r)[1] for r in availability.route_models("chatgpt")} <= slugs
