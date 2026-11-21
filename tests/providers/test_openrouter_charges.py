# tests/providers/test_openrouter_charges.py
# Purpose: Checks OpenRouter requests that an entry's own tools make (scientific-writer's
#   research lookups and pictures, intercepted to Haskap's proxy): any model on OpenRouter's
#   pinned price list is priced and bounded, any other (and OpenRouter's routers) refused unsent
#   with a plain reason; per-request, input-picture and web-search charges reserved at their
#   worst case, web searches counted against the run's searches and recorded; picture output
#   (modalities ["image", "text"]) reserved whole at the picture rate; the answer charged at the
#   cost OpenRouter reports, else from its usage at the pinned prices.
# Used by: pytest (scripts/run_tests.py collects it).
#
# Nothing is called or billed: OpenRouter is a stand-in on loopback.

from __future__ import annotations

import json
import threading
import urllib.error
import urllib.request
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer

import pytest

from harness.providers import openrouter
from harness.record import prices
from harness.record.budget import Ledger

KEY = "sk-or-v1-standin-key-never-real-000000"
TOOL_MODELS = ("perplexity/sonar-reasoning-pro", "perplexity/sonar-pro-search",
               "google/gemini-3-pro-image-preview", "black-forest-labs/flux.2-pro")


def test_the_whole_published_list_is_pinned_and_prices_tool_models():
    doc = openrouter.pinned_list()
    assert doc["pinned"] == "2026-11-20" and len(doc["models"]) > 700
    for m in TOOL_MODELS:
        assert openrouter.price_of(m) is not None, m
        assert prices.price_of("openrouter/" + m) is not None, m
    assert "OpenRouter's published price list, pinned 2026-11-20" in \
        prices.price_of("openrouter/perplexity/sonar-pro-search").source
    flux = openrouter.price_of("black-forest-labs/flux.2-pro")
    assert flux.rates.input == 0 and flux.rates.output == 0
    # Routers choose the model themselves; a model the list does not have has no price.
    for m in ("openrouter/auto", "openrouter/free", "nobody/imaginary-model"):
        assert openrouter.price_of(m) is None
    # A routing suffix keeps the model's own price; a long-prompt override is its upper tier.
    assert openrouter.price_of("openai/gpt-5.5:nitro") == openrouter.price_of("openai/gpt-5.5")
    gpt = openrouter.price_of("openai/gpt-5.5")
    assert gpt.above == 271_999 and gpt.long_context.input == pytest.approx(10.0)


def test_unpriced_models_and_routers_are_refused_in_plain_words():
    with pytest.raises(ValueError, match="no price is pinned for nobody/imaginary"):
        openrouter.bound_request({"model": "nobody/imaginary"}, None)
    with pytest.raises(ValueError, match="routers, which choose the model"):
        openrouter.bound_request({"model": "openrouter/auto"},
                                 prices.price_of("openrouter/anthropic/claude-sonnet-5.5"))
    sonar = openrouter.price_of("perplexity/sonar-pro-search")
    with pytest.raises(ValueError, match="may not do"):
        openrouter.bound_request({"model": "perplexity/sonar-pro-search"}, sonar)
    sent = openrouter.bound_request({"model": "perplexity/sonar-pro-search",
                                     "web_search_options": {"search_context_size": "high"}},
                                    sonar, searches=True)
    assert sent["provider"]["max_price"]["prompt"] == pytest.approx(3.0)
    assert sent["web_search_options"] == {"search_context_size": "high"}
    with pytest.raises(ValueError, match="plugins moderation"):
        openrouter.bound_request({"model": "perplexity/sonar-pro-search",
                                  "plugins": [{"id": "moderation"}]}, sonar, searches=True)


def test_searches_are_planned_at_their_worst_price():
    doc, n, price, why = openrouter.plan_searches(
        {"model": "perplexity/sonar-pro-search", "web_search_options": {}}, 5)
    assert (n, price, why) == (1, 0.018, "")
    _, n, price, _ = openrouter.plan_searches(
        {"model": "openai/gpt-5.5", "plugins": [{"id": "web", "engine": "exa",
                                                  "max_results": 20}]}, 5)
    assert n == 1 and price == pytest.approx(0.015 + 0.010)
    doc, n, price, _ = openrouter.plan_searches(
        {"model": "openai/gpt-5.5",
         "tools": [{"type": "openrouter:web_search", "parameters": {"max_uses": 50}}]}, 3)
    assert n == 3 and doc["tools"][0]["parameters"]["max_uses"] == 3
    assert price == pytest.approx(max(0.01, 0.015))
    # A model that decides how many searches it makes is reserved at Haskap's stated ceiling.
    _, n, price, why = openrouter.plan_searches({"model": "perplexity/sonar-deep-research"}, 5)
    assert (n, price, why) == (openrouter.DEEP_RESEARCH_SEARCHES, 0.005, "")
    assert openrouter.plan_searches({"model": "perplexity/sonar-deep-research"}, 5, 7)[1] == 7


def test_picture_and_per_request_charges():
    pic = openrouter.charges({"model": "google/gemini-3-pro-image-preview",
                              "modalities": ["image", "text"]}, images=2)
    assert pic.whole and pic.output_rate == pytest.approx(1.2e-4)
    assert pic.extra_usd == pytest.approx(2 * 2e-6) and pic.max_output == 32768
    assert openrouter.charges({"model": "google/gemini-3-pro-image-preview"}).whole is False
    flux = openrouter.charges({"model": "black-forest-labs/flux.2-pro"})
    assert flux.whole and flux.output_rate == pytest.approx(7.32421875e-6)
    assert openrouter.charges({"model": "parallel/decisions-fast"}).extra_usd == 0.001
    sent = openrouter.bound_request({"model": "google/gemini-3-pro-image-preview",
                                     "modalities": ["image", "text"]},
                                    openrouter.price_of("google/gemini-3-pro-image-preview"))
    assert sent["provider"]["max_price"]["completion"] == pytest.approx(120.0)
    assert sent["provider"]["max_price"]["image"] == pytest.approx(2e-6)
    with pytest.raises(ValueError, match="does not list"):
        openrouter.bound_request({"model": "anthropic/claude-sonnet-5.5",
                                  "modalities": ["image", "text"]},
                                 openrouter.price_of("anthropic/claude-sonnet-5.5"))
    assert openrouter.reported_cost({"usage": {"cost": 0.02}}) == 0.02
    assert openrouter.reported_cost({"usage": {"cost": 0.0, "is_byok": True, "cost_details": {
        "upstream_inference_cost": 0.3}}}) == pytest.approx(0.3)
    assert openrouter.reported_cost({"usage": {"prompt_tokens": 3}}) is None


class _OpenRouter:
    def __init__(self, *, report_cost=True):
        seen = self.seen = []

        class H(BaseHTTPRequestHandler):
            def log_message(self, *a):
                pass

            def do_POST(self):
                body = json.loads(self.rfile.read(int(self.headers["Content-Length"])))
                seen.append((self.path, self.headers.get("Authorization"), body))
                searched = openrouter.asks_search(body)
                usage = {"prompt_tokens": 100, "completion_tokens": 1300 if body.get(
                    "modalities") else 50, "total_tokens": 1400}
                if report_cost:
                    usage["cost"] = 0.1234
                if searched and "deep-research" in body["model"]:
                    usage["num_search_queries"] = 63          # past its reservation
                elif searched:
                    usage["server_tool_use_details"] = {"web_search_requests": 1}
                msg = {"role": "assistant", "content": "haskap berries"}
                if searched:
                    msg["annotations"] = [{"type": "url_citation", "url_citation": {
                        "url": "https://example.org/haskap", "title": "Haskap"}}]
                out = json.dumps({"id": "x", "object": "chat.completion",
                                  "model": body["model"], "usage": usage,
                                  "choices": [{"index": 0, "message": msg,
                                               "finish_reason": "stop"}]}).encode()
                self.send_response(200)
                self.send_header("Content-Type", "application/json")
                self.send_header("Content-Length", str(len(out)))
                self.end_headers()
                self.wfile.write(out)

        self.server = ThreadingHTTPServer(("127.0.0.1", 0), H)
        threading.Thread(target=self.server.serve_forever, daemon=True).start()
        self.url = f"http://127.0.0.1:{self.server.server_address[1]}"

    def close(self):
        self.server.shutdown()
        self.server.server_close()


# A tool route's grant for scientific-writer, as harness.entries.run mints it for its
# intercepted openrouter.ai (its search recorded, so OpenRouter's searches may be asked for).
def _world(monkeypatch, tmp_path, up, *, search=True):
    from harness.runtime import proxy as proxy_mod

    monkeypatch.setitem(proxy_mod.UPSTREAM, "openrouter", up.url + "/api/v1")
    led = Ledger(run_usd_ceiling=10.0, stage_usd_ceilings={}, envelope_usd=10.5)
    led.prices = prices.snapshot_for(["openrouter/anthropic/claude-sonnet-5.5"])
    led.admit(call_id="call-o", stage="build", role="entry",
              model="openrouter/anthropic/claude-sonnet-5.5")
    p = proxy_mod.Proxy({"OPENROUTER_API_KEY": KEY}, log_path=tmp_path / "proxy.jsonl",
                        run_id="run-o", ledger=led).start()
    token, _ = p.state.mint(role="entry:scientific-writer", entry_id="scientific-writer",
                            call_id="call-o", adapter="openrouter",
                            hosted_tools=frozenset({"web_search"}) if search else frozenset())
    return p, led, token


def _post(base, token, doc):
    req = urllib.request.Request(base + "/chat/completions", data=json.dumps(doc).encode(),
                                 method="POST", headers={"Authorization": "Bearer " + token,
                                                         "Content-Type": "application/json"})
    try:
        with urllib.request.urlopen(req, timeout=20) as r:
            return r.status, json.loads(r.read())
    except urllib.error.HTTPError as e:
        return e.code, json.loads(e.read())


def _records(tmp_path):
    return [json.loads(x) for x in (tmp_path / "proxy.jsonl").read_text().splitlines()]


LOOKUP = {"model": "perplexity/sonar-pro-search", "max_tokens": 8000, "temperature": 0.1,
          "web_search_options": {"search_context_size": "high"},
          "messages": [{"role": "user", "content": "Find evidence on haskap"}]}


def test_a_research_lookup_is_sent_reserved_counted_and_charged(tmp_path, monkeypatch):
    up = _OpenRouter()
    p, led, token = _world(monkeypatch, tmp_path, up)
    try:
        code, out = _post(p.base_url, token, LOOKUP)
    finally:
        p.stop()
        up.close()
    assert code == 200 and out["choices"][0]["message"]["content"] == "haskap berries"
    path, auth, body = up.seen[0]
    assert path == "/api/v1/chat/completions" and auth == "Bearer " + KEY
    assert body["model"] == "perplexity/sonar-pro-search" and body["max_tokens"] == 8000
    assert body["provider"]["max_price"] == {"prompt": pytest.approx(3.0),
                                             "completion": pytest.approx(15.0),
                                             "request": 0.0, "image": 0.0}
    rec = next(r for r in _records(tmp_path) if r.get("route") == "/chat/completions")
    assert rec["model"] == "openrouter/perplexity/sonar-pro-search"
    assert rec["searches"] == 1 and rec["calculated_usd"] == pytest.approx(0.1234)
    # Its worst case: its input, 8000 output tokens and one search at $0.018.
    assert rec["reserved_usd"] >= 8000 * 15e-6 + 0.018
    assert led.outstanding["call-o"] == pytest.approx(0.1234)
    # Recorded with the run's searches (harness.entries.search_service).
    searched = [json.loads(x) for x in (tmp_path / "searches.jsonl").read_text().splitlines()]
    assert searched[0]["backend"] == "provider" and searched[0]["provider"] == "openrouter"
    assert searched[0]["searches"] == 1 and searched[0]["counted_as_taken"] is False
    assert searched[0]["queries"][0]["urls"] == ["https://example.org/haskap"]


def test_a_picture_is_reserved_whole_and_charged_from_its_usage(tmp_path, monkeypatch):
    up = _OpenRouter(report_cost=False)
    p, _led, token = _world(monkeypatch, tmp_path, up)
    try:
        code, _out = _post(p.base_url, token, {
            "model": "google/gemini-3-pro-image-preview", "modalities": ["image", "text"],
            "messages": [{"role": "user", "content": "A haskap flower, as a diagram"}]})
    finally:
        p.stop()
        up.close()
    assert code == 200
    body = up.seen[0][2]
    assert body["modalities"] == ["image", "text"] and body["max_tokens"] == 32768
    rec = next(r for r in _records(tmp_path) if r.get("route") == "/chat/completions")
    assert rec["reserved_usd"] >= 32768 * 1.2e-4
    price = openrouter.price_of("google/gemini-3-pro-image-preview")
    want = (100 * price.rates.input + 1300 * 120.0) / 1e6
    assert rec["calculated_usd"] == pytest.approx(want)


def test_deep_research_is_reserved_at_a_stated_ceiling_and_every_search_recorded(
        tmp_path, monkeypatch):
    up = _OpenRouter()
    p, led, token = _world(monkeypatch, tmp_path, up)
    try:
        code, _out = _post(p.base_url, token, {**LOOKUP,
                                              "model": "perplexity/sonar-deep-research"})
    finally:
        p.stop()
        up.close()
    assert code == 200 and len(up.seen) == 1
    rec = next(r for r in _records(tmp_path) if r.get("route") == "/chat/completions")
    assert rec["reserved_usd"] >= 50 * 0.005
    assert rec["searches"] == 63 and rec["calculated_usd"] == pytest.approx(0.1234)
    searched = [json.loads(x) for x in (tmp_path / "searches.jsonl").read_text().splitlines()]
    assert searched[0]["searches"] == 63
    assert led.outstanding["call-o"] == pytest.approx(0.1234)


@pytest.mark.parametrize("case", ["unpriced", "router", "search-not-allowed"])
def test_what_cannot_be_bounded_is_refused_unsent(tmp_path, monkeypatch, case):
    up = _OpenRouter()
    p, _led, token = _world(monkeypatch, tmp_path, up, search=case != "search-not-allowed")
    doc = {"unpriced": {**LOOKUP, "model": "nobody/imaginary", "web_search_options": None},
           "router": {**LOOKUP, "model": "openrouter/auto"},
           "search-not-allowed": LOOKUP}[case]
    doc = {k: v for k, v in doc.items() if v is not None}
    try:
        code, out = _post(p.base_url, token, doc)
    finally:
        p.stop()
        up.close()
    assert up.seen == [] and code in (400, 403)
    words = out["error"]["message"]
    assert {"unpriced": "no price is pinned for nobody/imaginary",
            "router": "choose the model themselves",
            "search-not-allowed": "provider-hosted tools are not allowed"}[case] in words
    # The record names the model asked for, refused or not.
    rec = next(r for r in _records(tmp_path) if r.get("route") == "/chat/completions")
    assert rec["model"] == {"unpriced": "openrouter/nobody/imaginary",
                            "router": "openrouter/auto",
                            "search-not-allowed": "openrouter/perplexity/sonar-pro-search"}[case]
