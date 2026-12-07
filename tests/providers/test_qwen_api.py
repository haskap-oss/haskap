# tests/providers/test_qwen_api.py
# Purpose: Checks the Qwen API connection (Alibaba Cloud Model Studio, pay per use): its two
#   regions' endpoints as Model Studio documents them, its model list read from the provider for
#   the key's own region (Qwen's models, their windows and prices), each listed model priced from
#   that list so the spending cap can price it, and what its Connect pop-up says.
# Used by: pytest (scripts/run_tests.py collects it).
# A stand-in for Model Studio's List models answer (alibabacloud.com/help/en/model-studio/
# list-models) on 127.0.0.1; dummy keys only. No request leaves this machine.

from __future__ import annotations

import json
import threading
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer

import pytest

from harness import providers
from harness.runtime import provider_keys as pk

KEY = "sk-standin-qwen-key-000000000001"
# Model Studio's answer shape: output.models, each with its id ("model"), its prices per range
# and model_info's window and output limit.
LISTING = {"code": None, "message": None, "success": True, "output": {
    "total": 2, "page_no": 1, "page_size": 100, "models": [
        {"model": "qwen3.8-max", "name": "Qwen3.8-Max",
         "prices": [{"range_name": "0<Token<=128K", "prices": [
             {"type": "input_token", "price": "2", "price_unit": "per million tokens"},
             {"type": "output_token", "price": "8", "price_unit": "per million tokens"}]},
            {"range_name": "128K<Token<=1M", "prices": [
                {"type": "input_token", "price": "4", "price_unit": "per million tokens"},
                {"type": "output_token", "price": "16", "price_unit": "per million tokens"}]}],
         "model_info": {"context_window": 1000000, "max_output_tokens": 65536}},
        {"model": "qwen3.7-flash", "name": "Qwen3.7-Flash",
         "prices": [{"range_name": "Default", "prices": [
             {"type": "input_token", "price": "0.05", "price_unit": "per million tokens"},
             {"type": "output_token", "price": "0.4", "price_unit": "per million tokens"}]}],
         "model_info": {"context_window": 131072, "max_output_tokens": 16384}}]}}


# A stand-in for one region's Model Studio: GET /api/v1/models answers LISTING for KEY and 401
# for any other key; each request's path and query is kept in ``seen``.
@pytest.fixture
def studio(monkeypatch):
    seen: list = []

    class H(BaseHTTPRequestHandler):
        def log_message(self, *a):
            pass

        def do_GET(self):
            seen.append(self.path)
            ok = self.headers.get("Authorization") == f"Bearer {KEY}"
            body = json.dumps(LISTING if ok else {"code": "InvalidApiKey"}).encode()
            self.send_response(200 if ok else 401)
            self.send_header("Content-Type", "application/json")
            self.send_header("Content-Length", str(len(body)))
            self.end_headers()
            self.wfile.write(body)

    srv = ThreadingHTTPServer(("127.0.0.1", 0), H)
    threading.Thread(target=srv.serve_forever, daemon=True).start()
    base = f"http://127.0.0.1:{srv.server_address[1]}"
    monkeypatch.setenv(pk.ENDPOINTS_ENV, json.dumps(
        {"qwen": base, "qwen:global": base, "qwen:cn": base}))
    monkeypatch.delenv("DASHSCOPE_API_KEY", raising=False)
    yield seen
    srv.shutdown()


# The two regions, each its own DashScope domain for chat and for the model list.
def test_its_regions_are_model_studios_own_endpoints():
    a = providers.adapter("qwen")
    assert a is not None and a.route == providers.API and a.env == "DASHSCOPE_API_KEY"
    assert a.endpoint("global") == "https://dashscope-intl.aliyuncs.com/compatible-mode/v1"
    assert a.endpoint("cn") == "https://dashscope.aliyuncs.com/compatible-mode/v1"
    assert a.model_list_url("cn") == (
        "https://dashscope.aliyuncs.com/api/v1/models?providers=qwen&page_size=100")
    assert a.endpoint("us") == "", "an unknown region gets no endpoint"
    assert a.output_limit_field == "max_tokens" and a.family == "qwen"


# The key's region's list is read, with Model Studio's documented query; its Qwen models are
# offered with their windows and output limits, priced from the list at each model's highest
# range; a model the list prices is priced for the spending cap from it.
@pytest.mark.parametrize("region", ["global", "cn"])
def test_the_model_list_is_read_for_the_keys_region(studio, region):
    from harness.record import prices

    pk.save("qwen", KEY, region=region)
    st = pk.refresh_models("qwen")
    assert st["state"] == "accepted", st
    assert studio == ["/api/v1/models?providers=qwen&page_size=100"]
    assert pk.offered("qwen") == frozenset({"qwen3.8-max", "qwen3.7-flash"})
    assert pk.offered_limits("qwen")["qwen3.8-max"] == {"context": 1000000, "max_output": 65536}
    assert pk.offered_prices("qwen") == {"qwen3.8-max": {"input": 4.0, "output": 16.0},
                                         "qwen3.7-flash": {"input": 0.05, "output": 0.4}}
    p = prices.price_of("qwen/qwen3.8-max")
    assert p is not None and "model list" in p.source
    assert json.dumps([pk.status(p) for p in pk.PROVIDERS]).count(KEY) == 0, "the key is never returned"


# A key the region refuses is rejected; nothing is offered or priced.
def test_a_refused_key_lists_nothing(studio):
    from harness.record import prices

    pk.save("qwen", "sk-standin-qwen-wrong-0000000009", region="global")
    st = pk.refresh_models("qwen")
    assert st["state"] == "rejected", st
    assert pk.offered("qwen") is None and pk.offered_prices("qwen") == {}
    assert prices.price_of("qwen/qwen3.8-max") is None


# The listed models join the catalogue on this connection, each priced, named as the provider
# names them, with the window the provider reported.
def test_listed_models_are_offered_on_the_connection(studio):
    from harness.providers import client_models

    pk.save("qwen", KEY, region="global")
    pk.refresh_models("qwen")
    got = client_models.listing("qwen", refresh=True)
    rows = {r["id"]: r for r in got["models"]}
    assert set(rows) == {"qwen3.8-max", "qwen3.7-flash"}, got
    assert rows["qwen3.8-max"]["model"] == "qwen/qwen3.8-max"
    assert rows["qwen3.8-max"]["client_context"] == 1000000
    added = client_models.additions()
    assert "qwen" in added["qwen/qwen3.8-max"]["served_on"]


# The Connect pop-up's words: what it is, the steps naming both regions' consoles, the billing
# warning (past the free quota), and the region choice with both regions.
def test_its_connect_pop_up_says_what_it_costs_and_where_keys_are_made():
    from harness.providers import accounts, connections

    rts = accounts.routes()
    e = connections.route_entry(rts["qwen"], rts)
    assert "Alibaba Cloud Model Studio" in e["connect"]["what"]
    assert "billed" in e["connect"]["what"] and "spending cap" in e["connect"]["what"]
    steps = " ".join(e["connect"]["steps"])
    assert "modelstudio.console.alibabacloud.com" in steps and "bailian.console.aliyun.com" in steps
    assert "Billed per token" in e["warning"] and "free quota" in e["warning"]
    regions = [g["id"] for g in (e.get("key_options") or {}).get("regions") or []]
    assert regions == ["global", "cn"], e.get("key_options")
