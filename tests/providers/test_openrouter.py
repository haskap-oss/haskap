"""OpenRouter against local stand-ins only; no real key or inference charge."""

import json
import threading
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from urllib.request import Request, urlopen

import pytest

from harness import providers
from harness.catalog import capabilities
from harness.providers.openrouter import bound_request
from harness.record import prices
from harness.review.families import (
    FamilySeparationError,
    assert_reviewer_separation,
    model_family,
)
from harness.runtime import profile_defaults as pd
from harness.runtime import provider_keys as pk

REF = "openrouter/anthropic/claude-sonnet-5.5"
GOOD = "sk-or-v1-fixture-key-never-real-1234"


@pytest.fixture
def service(monkeypatch):
    seen = []

    class Handler(BaseHTTPRequestHandler):
        def log_message(self, *args):
            pass

        def do_GET(self):
            seen.append((self.path, self.headers.get("Authorization")))
            ok = self.headers.get("Authorization") == "Bearer " + GOOD
            code = 200 if self.path.endswith("/models") or ok else 401
            doc = (
                {"data": [{"id": "anthropic/claude-sonnet-5.5"}]}
                if self.path.endswith("/models")
                else {"data": {"label": "fixture"}}
            )
            self.send_response(code)
            self.end_headers()
            self.wfile.write(json.dumps(doc).encode())

        def do_POST(self):
            body = json.loads(self.rfile.read(int(self.headers["Content-Length"])))
            seen.append((self.path, dict(self.headers), body))
            reply = {
                "id": "fixture",
                "object": "chat.completion",
                "model": body["model"],
                "choices": [
                    {
                        "index": 0,
                        "message": {"role": "assistant", "content": "fixture-ok"},
                        "finish_reason": "stop",
                    }
                ],
                "usage": {
                    "prompt_tokens": 10,
                    "completion_tokens": 2,
                    "total_tokens": 12,
                },
            }
            self.send_response(200)
            self.send_header("Content-Type", "application/json")
            self.end_headers()
            self.wfile.write(json.dumps(reply).encode())

    srv = ThreadingHTTPServer(("127.0.0.1", 0), Handler)
    threading.Thread(target=srv.serve_forever, daemon=True).start()
    monkeypatch.setenv(
        pk.ENDPOINTS_ENV,
        json.dumps({"openrouter": f"http://127.0.0.1:{srv.server_port}"}),
    )
    yield seen
    srv.shutdown()
    srv.server_close()


def test_public_model_list_cannot_validate_a_bad_key(service):
    pk.save("openrouter", "sk-or-v1-fixture-invalid-123456")
    assert pk.refresh_models("openrouter")["state"] == "rejected"
    assert [path for path, _ in service] == ["/api/v1/key"]
    pk.save("openrouter", GOOD)
    got = pk.refresh_models("openrouter", models=[REF])
    assert got["state"] == "accepted" and REF in got["check"]["listed"]
    assert [path for path, _ in service][-2:] == ["/api/v1/key", "/api/v1/models"]
    assert GOOD not in json.dumps(got)


def test_curated_models_have_prices_tools_and_actual_training_families():
    refs = capabilities.models_on("openrouter")
    assert len(refs) >= 10
    for ref in refs:
        assert prices.price_of(ref) is not None
        assert providers.client_model(ref) == "openai/" + ref.removeprefix(
            "openrouter/"
        )
        assert providers.family_of(ref) in {"openai", "anthropic", "moonshot", "zai"}
        assert capabilities.capability("openrouter", ref).family == providers.family_of(ref)
    assert model_family("openrouter/unknown/gpt-fake") == "unknown"
    with pytest.raises(FamilySeparationError):
        assert_reviewer_separation(
            builder_model=REF,
            reviewer_models={"reviewer": "anthropic/claude-opus-5-5"},
            branch="fixture",
        )


def test_request_pins_price_and_model_identity():
    price = prices.price_of(REF)
    doc = bound_request(
        {
            "model": "anthropic/claude-sonnet-5.5",
            "provider": {"max_price": {"prompt": 999}},
            "messages": [],
        },
        price,
    )
    assert doc["provider"]["require_parameters"] is True
    assert doc["provider"]["max_price"]["prompt"] == price.rates.input
    assert doc["provider"]["max_price"]["completion"] == price.rates.output
    for extra in (
        {"model": "openrouter/auto"},
        {"models": ["openai/gpt-6-sol"]},
        {"plugins": [{"id": "web"}]},
        {"web_search_options": {"search_context_size": "high"}},
        {"messages": [{"content": [{"type": "input_audio", "data": "x"}]}]},
    ):
        with pytest.raises(ValueError):
            bound_request({"model": "anthropic/claude-sonnet-5.5", **extra}, price)


def test_openrouter_only_recommends_independent_families_and_no_unapproved_api():
    from tests.planning.test_profile_defaults import (
        CONTRIBUTORS,
        REVIEWERS,
        chains,
        world,
    )

    rts = world(("openrouter",))
    out = pd.for_profiles(rts, saved={})
    chosen = chains(out)
    writer = {
        model_family(chosen[pid][0]["model"]) for pid in CONTRIBUTORS if pid in chosen
    }
    reviewer = {
        model_family(chosen[pid][0]["model"]) for pid in REVIEWERS if pid in chosen
    }
    assert writer and reviewer and writer.isdisjoint(reviewer)
    assert all(e["route"] == "openrouter" for chain in chosen.values() for e in chain)
    assert not chains(pd.for_profiles(rts, saved={}, allow_api=False))
    assert pd._connected(rts) == {"openrouter"}


def test_new_api_connection_fills_empty_profiles_and_keeps_manual_choices(monkeypatch):
    from harness.runtime import agent_profiles as ap
    from tests.planning.test_profile_defaults import world

    manual = {"route": "openrouter", "model": "openrouter/openai/gpt-6-luna"}
    ap._write({"spec": {"primary": manual, "backups": [], "saved_at": 1.0}})
    rts = world(("openrouter",))
    monkeypatch.setattr("harness.providers.accounts.routes", lambda: rts)
    event = pd.fill_new_connections(rts)
    assert event and "builder" in event["filled"]
    assert "spec" not in event["filled"]
    assert ap.get("spec").primary["model"] == manual["model"]


def test_real_proxy_forwards_only_its_key_and_bounded_parameters(
    service, monkeypatch, tmp_path
):
    from harness.runtime import proxy

    base = json.loads(__import__("os").environ[pk.ENDPOINTS_ENV])["openrouter"]
    monkeypatch.setitem(proxy.UPSTREAM, "openrouter", base + "/api/v1")
    log = tmp_path / "proxy.jsonl"
    p = proxy.Proxy(
        {"OPENROUTER_API_KEY": GOOD, "OPENAI_API_KEY": "unrelated-secret"}, log_path=log
    ).start()
    try:
        token, _ = p.state.mint(role="builder", adapter="openrouter")
        request = Request(
            p.base_url + "/chat/completions",
            method="POST",
            data=json.dumps(
                {
                    "model": REF.removeprefix("openrouter/"),
                    "messages": [{"role": "user", "content": "hi"}],
                    "max_completion_tokens": 64,
                }
            ).encode(),
            headers={
                "Authorization": "Bearer " + token,
                "Content-Type": "application/json",
            },
        )
        with urlopen(request, timeout=10) as response:
            assert (
                json.load(response)["choices"][0]["message"]["content"] == "fixture-ok"
            )
    finally:
        p.stop()
    assert len(service) == 1
    path, headers, doc = service[0]
    assert path == "/api/v1/chat/completions"
    assert headers["Authorization"] == "Bearer " + GOOD
    assert doc["max_tokens"] == 64 and "max_completion_tokens" not in doc
    assert doc["provider"]["max_price"]["request"] == 0
    assert doc["provider"]["require_parameters"] is True
    assert GOOD not in log.read_text() and "unrelated-secret" not in log.read_text()


def test_insufficient_openrouter_credits_are_a_balance_limit():
    from harness.providers import api_limits, limits

    failure = limits.classify_http(
        "openrouter", 402, {"error": {"code": 402, "message": "Insufficient credits"}}
    )
    assert api_limits.problem_of(failure.kind) == api_limits.BALANCE


def test_provider_ceiling_matches_the_actual_reservation_tier():
    low = prices.Rates(
        input=1, output=2, cache_read=0.1, cache_write_5m=1.25, cache_write_1h=2
    )
    high = prices.Rates(
        input=10, output=20, cache_read=1, cache_write_5m=12.5, cache_write_1h=20
    )
    price = prices.Price(low, "fixture", long_context=high, above=100000)
    short = bound_request(
        {"model": "anthropic/claude-sonnet-5.5"}, price, input_tokens=100
    )
    long = bound_request(
        {"model": "anthropic/claude-sonnet-5.5"},
        price,
        input_tokens=200000,
        one_hour=True,
    )
    assert short["provider"]["max_price"] == {
        "prompt": 1.25,
        "completion": 2,
        "request": 0,
        "image": 0,
    }
    assert long["provider"]["max_price"] == {
        "prompt": 20,
        "completion": 20,
        "request": 0,
        "image": 0,
    }


def test_vision_budget_uses_underlying_model_image_tokens(monkeypatch):
    monkeypatch.setattr(prices, "_image_size", lambda data: (1470, 1470))
    image = {"type": "image_url", "image_url": {"url": "data:image/png;base64,fixture"}}
    doc = {"model": "anthropic/claude-sonnet-5.5", "messages": [{"role": "user", "content": [image] * 100}]}
    aggregated = prices.measure("openrouter", doc)
    direct = prices.measure("anthropic", doc)
    assert aggregated.image_tokens == direct.image_tokens == 280900
    assert aggregated.bound_tokens >= direct.image_tokens
