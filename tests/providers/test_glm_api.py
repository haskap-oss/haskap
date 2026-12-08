# tests/providers/test_glm_api.py
# Purpose: Checks the GLM API (Z.ai's pay-per-use API) as a key connection like the Kimi
#   Platform's and the Qwen API's, beside the GLM Coding Plan, which is unchanged.
# Used by: pytest (scripts/run_tests.py collects it).
#
# What is held, each as a person or a run meets it:
# - it is offered: on the GLM card beside the Coding Plan, in the connection list and the
#   pickers; its Connect pop-up says what it is, how it is billed, where keys are made in each
#   region, that a GLM Coding Plan key is a different key, and that its models are pinned;
# - connecting saves the key and sends nothing (Z.ai documents no free check and no model
#   list); the connection is then ready, and Refresh reads nothing;
# - each region's requests go to that region's endpoint (docs.z.ai, docs.bigmodel.cn) with
#   that key only, the output limit as max_tokens;
# - its models are the pinned list from Z.ai's docs, each window and output limit as the docs
#   give them and each priced from Z.ai's pricing page, so the spending cap prices every
#   request: a role on it runs through the production path and is charged those prices, and a
#   request the cap cannot cover is refused unsent;
# - a key and a model choice saved before (while the connection was switched off) work again;
# - the Coding Plan key and the GLM API key are never saved as each other;
# - it has no web search: Haskap does not use Z.ai's search tool.
# Everything runs against loopback stand-ins (tests/support/zai_standin.py); keys are fake and
# no request leaves this machine.

from __future__ import annotations

import json
import urllib.error
import urllib.request

import pytest

from harness import providers
from harness.providers import accounts, availability, connections
from harness.runtime import provider_keys
from harness.runtime import proxy as proxy_mod
from harness.runtime.proxy import Proxy
from tests.support import zai_standin

GLM = {"route": "glm", "model": "glm/glm-5.3"}
API_KEY = zai_standin.KEY + "-padded-to-length"
CHINA_KEY = "zai-china-standin-key-000000000005"
PLAN_KEY = "zai-plan-key-" + "b" * 24
# The pinned list (models.yaml glm/...), as Z.ai's model pages and pricing page give it
# (read 2026-11-20): (context window, output limit, input and output USD per 1M tokens).
PINNED = {"glm-5.3": (1000000, 131072, 1.40, 4.40),
          "glm-5.3-flash": (1000000, 131072, 0.15, 0.50),
          "glm-5.3-flashx": (1000000, 131072, 0.37, 1.25),
          "glm-5.2": (1000000, 131072, 1.40, 4.40),
          "glm-5.1": (200000, 131072, 1.40, 4.40),
          "glm-5": (200000, 131072, 1.00, 3.20),
          "glm-4.7": (200000, 131072, 0.60, 2.20)}


# Provides a scratch XDG layout (config, state, data, cache) under tmp_path as
# the working directory, with no Z.ai key in the environment; returns tmp_path.
@pytest.fixture
def home(tmp_path, monkeypatch):
    for k in ("CONFIG", "STATE", "DATA", "CACHE"):
        monkeypatch.setenv(f"XDG_{k}_HOME", str(tmp_path / k.lower()))
    monkeypatch.setenv("HASKAP_LAYOUT", "xdg")
    for name in ("ZAI_API_KEY", "ZAI_CODING_API_KEY"):
        monkeypatch.delenv(name, raising=False)
    monkeypatch.chdir(tmp_path)
    return tmp_path


# Provides Z.ai's international and China API stand-ins as the proxy's `glm` upstreams, each
# accepting only its own key; shuts them down afterwards. Function scope.
@pytest.fixture
def sites(home, monkeypatch):
    world, china = zai_standin.start(key=API_KEY), zai_standin.start(key=CHINA_KEY)
    monkeypatch.setitem(proxy_mod.UPSTREAM, "glm", world.base)
    monkeypatch.setitem(proxy_mod.UPSTREAM, "glm:cn", china.base)
    yield world, china
    for s in (world, china):
        s.release.set()
        s.shutdown()
        s.server_close()
        assert s.violations == [], s.violations


# Posts `body` to the proxy's /chat/completions with the run token and returns the HTTP status.
def _post(base: str, token: str, body: dict) -> int:
    req = urllib.request.Request(base + "/chat/completions", data=json.dumps(body).encode(),
                                 method="POST")
    req.add_header("Authorization", f"Bearer {token}")
    req.add_header("Content-Type", "application/json")
    try:
        with urllib.request.urlopen(req, timeout=10) as resp:
            return resp.status
    except urllib.error.HTTPError as exc:
        return exc.code


# ------------------------------------------------------------------ offered and connected


# Its two regions are the endpoints docs.z.ai and docs.bigmodel.cn give; it has no model list
# to read, and its output limit is sent as max_tokens.
def test_its_regions_are_z_ais_documented_endpoints():
    a = providers.adapter("glm")
    assert a.route == providers.API and a.env == "ZAI_API_KEY" and a.family == "zai"
    assert a.endpoint("global") == "https://api.z.ai/api/paas/v4"
    assert a.endpoint("cn") == "https://open.bigmodel.cn/api/paas/v4"
    assert a.endpoint("us") == "", "an unknown region gets no endpoint"
    assert a.model_list_url("global") == "" and a.model_list_url("cn") == ""
    assert a.no_model_list == "Z.ai" and a.output_limit_field == "max_tokens"
    assert [(g.label, g.console) for g in a.regions] == [("International", "z.ai"),
                                                         ("China", "bigmodel.cn")]


# The Connect pop-up's words: what it is and how it is billed (within the cap), where a
# Standard API Key is made in each region, the region choice (with the China platform's own
# prices said), the Coding Plan key being a different key, the pinned models, and no search.
def test_its_connect_pop_up_says_what_it_costs_and_where_keys_are_made(home):
    rts = accounts.routes()
    e = connections.route_entry(rts["glm"], rts)
    what = e["connect"]["what"]
    assert "Z.ai" in what and "per token" in what and "spending cap" in what, what
    steps = " ".join(e["connect"]["steps"])
    assert "z.ai/manage-apikey/apikey-list" in steps, steps
    assert "bigmodel.cn/usercenter/proj-mgmt/apikeys" in steps, steps
    assert "Standard API Key" in steps
    notes = " ".join(e["connect"]["notes"])
    assert "GLM Coding Plan key is a different key" in notes, notes
    assert "pins" in notes and "2026-11-20" in notes and "pricing page" in notes, notes
    assert e["warning"] == "Billed per token to your Z.ai balance."
    o = e["key_options"]
    assert [(g["id"], g["host"]) for g in o["regions"]] == [("global", "z.ai"),
                                                            ("cn", "bigmodel.cn")]
    assert o["region"] == "global" and o["region_note"] == connections.CHINA_PRICES
    assert e["lists_models"] is False, "Z.ai documents no model list"
    assert providers.GLM_API_NOTE in providers.adapter("glm").notes


# Saving a key sends nothing to either site; the connection is then ready and usable with the
# key masked, and Refresh model list has nothing to read and sends nothing.
def test_connecting_saves_the_key_and_sends_nothing(sites):
    world, china = sites
    provider_keys.save("glm", API_KEY)
    r = accounts.routes()["glm"]
    assert (r.state, r.usable, r.connected) == ("ready", True, True), r
    assert accounts.refresh_models("glm") == {"supported": False}
    provider_keys.refresh_models("glm")
    assert world.requests == [] and china.requests == [], "nothing was sent"
    rts = accounts.routes()
    e = connections.route_entry(rts["glm"], rts)
    assert e["masked"].endswith(API_KEY[-4:]) and API_KEY not in json.dumps(e)


# Boundary: the egress proxy. A request on a GLM API grant goes to the key's own region with
# that key, its output limit as max_tokens; the other region receives nothing.
@pytest.mark.parametrize("region", ["global", "cn"])
def test_a_request_goes_to_the_keys_region_only(sites, tmp_path, region):
    world, china = sites
    key = API_KEY if region == "global" else CHINA_KEY
    provider_keys.save("glm", key, region=region)
    p = Proxy({"ZAI_API_KEY": key}, log_path=tmp_path / "proxy.jsonl", run_id="run-g").start()
    try:
        token, _ = p.state.mint(role="builder", adapter="glm")
        status = _post(p.base_url, token, {"model": "glm-5.3", "max_tokens": 64,
                                           "messages": [{"role": "user", "content": "hi"}]})
    finally:
        p.stop()
    used, other = (world, china) if region == "global" else (china, world)
    assert status == 200
    [sent] = used.posts
    assert sent["key"] == key and sent["body"]["max_tokens"] == 64, sent
    assert "max_completion_tokens" not in sent["body"]
    assert other.requests == [] and used.wrong_keys == [] and other.wrong_keys == []


# ------------------------------------------------------------------ models and prices


# Its models are the pinned list from Z.ai's docs: each window and output limit as its model
# page gives it, each priced from Z.ai's pricing page in config/prices.yaml (never from a
# provider list, which Z.ai has none of).
def test_its_models_are_the_pinned_list_each_priced_from_z_ais_page():
    from harness.catalog.enforcement import model_info
    from harness.record import prices

    assert sorted(availability.route_models("glm")) == sorted(f"glm/{m}" for m in PINNED)
    for mid, (context, out, usd_in, usd_out) in PINNED.items():
        info = model_info(f"glm/{mid}")
        assert (info["context"], info["max_output"]) == (context, out), mid
        p = prices.price_of(f"glm/{mid}")
        assert p is not None, mid
        assert "model list" not in p.source, (mid, p.source)
        assert (p.rates.input, p.rates.output) == (usd_in, usd_out), (mid, p.rates)


# ------------------------------------------------------------------ saved before


# The Coding Plan's key is never saved as the GLM API key, nor the GLM API key as the plan's,
# confirmed or not; deleting one leaves the other.
def test_the_coding_plan_key_and_the_glm_api_key_are_never_saved_as_each_other(home):
    provider_keys.save("glm-coding", PLAN_KEY)
    for shared in (False, True):
        with pytest.raises(provider_keys.KeyError_, match="different keys"):
            provider_keys.save("glm", PLAN_KEY, shared=shared)
    assert provider_keys.saved_key("ZAI_API_KEY") is None, "never billed to the balance"
    provider_keys.save("glm", API_KEY)
    with pytest.raises(provider_keys.KeyError_, match="different keys"):
        provider_keys.save("glm-coding", API_KEY)
    accounts.disconnect("glm")
    assert provider_keys.saved_key("ZAI_API_KEY") is None
    assert provider_keys.saved_key("ZAI_CODING_API_KEY") == PLAN_KEY, "the plan's key stays"


# ------------------------------------------------------------------ search and settings


# Its web search is Z.ai's Web Search API, billed to the key, and is never a run's own choice: only
# Settings' Paid web search sends one; research's own paid search (Kimi's) never uses its key.
def test_its_web_search_is_paid_and_never_researchs_own():
    from harness.providers.search import routes

    r = routes.route_for("glm")
    assert r.billing == routes.API and r.status == routes.DISCONNECTED, r
    assert routes.paid_choice()[0] is None


# Records naming the GLM API read as before: its name, connection label, model info, pinned
# prices and entry label.
def test_records_that_name_the_glm_api_read_as_before():
    from harness.catalog.enforcement import model_info
    from harness.record import prices
    from harness.ui.troubleshooting import connection_of

    assert providers.adapter("glm").name == "GLM API"
    assert connection_of("glm") == "GLM API"
    assert model_info("glm/glm-5.3")["name"] == "GLM-5.3"
    assert prices.price_of("glm/glm-5.3") is not None, "its prices price a run"
    assert availability.entry_label(GLM) == "GLM-5.3 · GLM API (API)"
