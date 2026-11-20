# tests/research_vision/test_research_search.py
# Purpose: Checks web search against Kimi Platform's documented search on a local
#   stand-in (tests/support/research_standin.py): what each call costs, how a refused
#   key and a rate limit look, and what search says when it cannot run.
# Used by: pytest (scripts/run_tests.py collects it).

from __future__ import annotations

import json

import pytest

from harness.research import search as S
from harness.research.search import (
    KimiSearch,
    SearchError,
    SearchRateLimited,
    SearchUnavailable,
    UnavailableSearch,
    choose_backend,
)
from tests.support import research_standin as W
from tests.support.paid_search import approve
from tests.support.product import USER_AGENT


# Module-scoped fixture: the research stand-in server; shut down after the module.
@pytest.fixture(scope="module")
def kimi():
    srv = W.start()
    yield srv
    srv.shutdown()
    srv.server_close()


# Function-scoped fixture: an approved KimiSearch against the stand-in in results mode,
# its request log cleared.
@pytest.fixture
def engine(kimi):
    kimi.search_mode = "results"
    kimi.seen.clear()
    return approve(KimiSearch(W.KEY, base_url=kimi.base + "/v1"))


# A normalised query returns parsed hits with title, URL, snippet, date and site, and
# costs one call ($0.002).
@pytest.mark.usefixtures("web_search_on")
def test_results_are_parsed_and_a_non_empty_answer_costs_a_call(engine, kimi):
    result = engine.search("  haskap   install ", limit=3)
    assert result.backend == "kimi" and result.status == 200
    assert result.query == "haskap install"
    assert result.cost_usd == S.KIMI_PRICE_USD == 0.002
    first = result.hits[0]
    assert first.title == "Haskap install"
    assert first.url == f"http://127.0.0.1:{kimi.port}/page"
    assert (first.snippet, first.date, first.site_name) == (
        "Run make setup first.", "2026-09-30", "Haskap")
    assert len(result.hits) == 2


# The request is the documented POST to /v1/tools/search with the key, the product
# User-Agent and JSON.
@pytest.mark.usefixtures("web_search_on")
def test_the_request_is_the_documented_one(engine, kimi):
    engine.search("haskap install", limit=3)
    sent = kimi.seen[-1]
    assert sent["method"] == "POST" and sent["path"] == "/v1/tools/search"
    assert json.loads(sent["body"]) == {"text_query": "haskap install", "limit": 3,
                                        "include_content": False}
    assert sent["headers"]["Authorization"] == f"Bearer {W.KEY}"
    assert sent["headers"]["User-Agent"] == USER_AGENT
    assert sent["headers"]["Content-Type"] == "application/json"


# A requested limit above the maximum is sent as MAX_LIMIT.
@pytest.mark.usefixtures("web_search_on")
def test_the_limit_is_kept_within_range(engine, kimi):
    engine.search("q", limit=500)
    assert json.loads(kimi.seen[-1]["body"])["limit"] == S.MAX_LIMIT


# An empty answer has no hits and costs nothing.
@pytest.mark.usefixtures("web_search_on")
def test_an_empty_answer_is_free(engine, kimi):
    kimi.search_mode = "empty"
    result = engine.search("nothing matches this")
    assert result.hits == () and result.cost_usd == 0.0


# A rejected key raises SearchError with HTTP 401 and the provider's reason, at no cost.
@pytest.mark.usefixtures("web_search_on")
def test_a_refused_key_is_a_free_error(kimi):
    kimi.search_mode = "results"
    with pytest.raises(SearchError, match=r"rejected the API key \(HTTP 401\)") as err:
        approve(KimiSearch("sk-wrong-key", base_url=kimi.base + "/v1")).search("x")
    assert err.value.status == 401 and err.value.cost_usd == 0.0
    assert "Invalid Authentication" in err.value.reason


# A rate limit raises SearchRateLimited at no cost, naming its reset time.
@pytest.mark.usefixtures("web_search_on")
def test_a_rate_limit_says_when_it_resets(engine, kimi):
    kimi.search_mode = "rate"
    with pytest.raises(SearchRateLimited) as err:
        engine.search("x")
    assert err.value.status == 429 and err.value.cost_usd == 0.0
    assert err.value.reset_at == "2030-03-17T17:46:40+00:00"
    assert "resets at 2030-03-17T17:46:40+00:00" in err.value.reason


# A server error raises SearchError at no cost.
@pytest.mark.usefixtures("web_search_on")
def test_a_server_error_is_free(engine, kimi):
    kimi.search_mode = "server"
    with pytest.raises(SearchError, match="HTTP 500") as err:
        engine.search("x")
    assert err.value.cost_usd == 0.0


# An answer that is not a search result is charged as a billed call, since it cannot be
# shown to be free.
@pytest.mark.usefixtures("web_search_on")
def test_an_unreadable_answer_is_charged_as_a_billed_call(engine, kimi):
    kimi.search_mode = "garbage"
    with pytest.raises(SearchError, match="not a search result") as err:
        engine.search("x")
    assert err.value.cost_usd == S.KIMI_PRICE_USD


# An empty query raises SearchError and nothing is sent.
def test_an_empty_query_is_not_sent(engine, kimi):
    with pytest.raises(SearchError, match="empty"):
        engine.search("   ")
    assert kimi.seen == []


# The reset header is read as epoch seconds, epoch milliseconds, seconds from now, or an
# HTTP date.
@pytest.mark.parametrize("value,expected", [
    ("1900000000", "2030-03-17T17:46:40+00:00"),
    ("1900000000000", "2030-03-17T17:46:40+00:00"),
    ("30", "2026-01-01T00:00:30+00:00"),
    ("Wed, 01 Jan 2031 00:00:00 GMT", "Wed, 01 Jan 2031 00:00:00 GMT"),
    ("", ""),
])
def test_the_reset_header_is_read_as_a_time(value, expected):
    now = 1_767_225_600.0     # 2026-01-01T00:00:00Z
    assert S.reset_time(value, now=now) == expected


# ------------------------------------------------------------------ where it goes

# The default endpoint is the Kimi adapter's base URL plus /tools/search.
def test_the_endpoint_comes_from_the_provider_registry():
    from harness import providers

    official = providers.adapter("kimi").base_url
    assert KimiSearch(W.KEY).endpoint == official.rstrip("/") + "/tools/search"
    assert KimiSearch(W.KEY).endpoint == "https://api.moonshot.ai/v1/tools/search"


# A base URL override that is not loopback is refused.
def test_an_override_must_be_a_loopback_stand_in():
    with pytest.raises(ValueError, match="loopback"):
        KimiSearch(W.KEY, base_url="https://search.evil.example/v1")


# In a local-only process a search to the real endpoint is refused at no cost without a
# connection.
def test_a_local_only_process_does_not_send_to_kimi(monkeypatch):
    import socket

    # Refuses every connection with AssertionError.
    def connect(self, address):
        raise AssertionError(f"a connection to {address!r} was attempted")

    monkeypatch.setattr(socket.socket, "connect", connect)
    with pytest.raises(SearchError, match="only reaches local stand-ins") as err:
        approve(KimiSearch(W.KEY)).search("x")
    assert err.value.cost_usd == 0.0


# The backend's repr does not show the key.
def test_the_key_is_not_in_the_backend_s_repr():
    assert W.KEY not in repr(KimiSearch(W.KEY))


# ------------------------------------------------------------------ no engine

# The unavailable backend names a Kimi Platform key and fetching a known URL, and its
# search raises SearchUnavailable at no cost.
def test_the_unavailable_backend_says_what_is_needed_and_costs_nothing():
    backend = UnavailableSearch()
    assert backend.reason == S.UNAVAILABLE
    # What it asks for is the one engine Haskap still uses: a Kimi Platform key.
    assert "Kimi Platform key" in backend.reason and "fetching a known URL" in backend.reason
    assert backend.max_cost_usd == 0.0
    with pytest.raises(SearchUnavailable) as err:
        backend.search("anything")
    assert err.value.reason == backend.reason and err.value.cost_usd == 0.0


# With a GLM API key, the Coding Plan's key or both, under any permissions, no search
# engine is chosen and nothing is sent; beside a Kimi Platform key, the Kimi key alone
# decides.
def test_neither_a_glm_api_key_nor_the_coding_plans_key_is_used_for_search(kimi):
    from harness import providers
    from harness.research import run as research_run

    kimi.seen.clear()
    zai, plan = "zai-key-123", "zai-plan-456"
    for keys in ({"ZAI_API_KEY": zai}, {"ZAI_CODING_API_KEY": plan},
                 {"ZAI_API_KEY": zai, "ZAI_CODING_API_KEY": plan}):
        for permitted in ({"glm"}, {"glm-coding"}, {"glm", "glm-coding"}, {"glm", "kimi"},
                          {"anthropic"}, set()):
            for backend in (choose_backend(keys, permitted, base_url=kimi.base + "/v1"),
                            research_run.backend_for_run(keys, permitted)):
                assert isinstance(backend, UnavailableSearch), (keys, permitted)
                assert backend.reason == S.UNAVAILABLE and backend.max_cost_usd == 0.0
                assert "GLM API key (" not in backend.reason
                assert zai not in repr(backend) and plan not in repr(backend)
                with pytest.raises(SearchUnavailable) as err:
                    backend.search("anything")
                assert err.value.cost_usd == 0.0
    # Beside a GLM API key the Kimi Platform key searches where the run may
    # spend on it; where it may not, the reason is the Kimi Platform's, the same
    # as with the Kimi key alone, and the GLM key is not used instead.
    keys = {"KIMI_API_KEY": W.KEY, "ZAI_API_KEY": zai, "ZAI_CODING_API_KEY": plan}
    assert isinstance(choose_backend(keys, {"kimi", "glm"}), KimiSearch)
    assert isinstance(research_run.backend_for_run(keys, {"kimi", "glm"}), KimiSearch)
    held = choose_backend(keys, {"glm"})
    assert isinstance(held, UnavailableSearch) and "may not spend" in held.reason
    assert held.reason == choose_backend({"KIMI_API_KEY": W.KEY}, {"glm"}).reason
    assert zai not in repr(held)
    # The GLM API is a connection Haskap offers; its key still never searches.
    assert providers.supported("glm")
    assert kimi.seen == []


# Without a usable Kimi key, or with one the run may not spend on, the backend is
# unavailable with the reason; with a permitted key it is KimiSearch.
def test_the_backend_is_chosen_from_the_keys_present_and_permitted(kimi):
    assert isinstance(choose_backend({}, {"kimi"}), UnavailableSearch)
    assert isinstance(choose_backend({"KIMI_API_KEY": "  "}, {"kimi"}), UnavailableSearch)
    held = choose_backend({"KIMI_API_KEY": W.KEY}, {"anthropic"})
    assert isinstance(held, UnavailableSearch)
    assert held.reason.startswith(S.UNAVAILABLE) and "may not spend" in held.reason
    chosen = choose_backend({"KIMI_API_KEY": W.KEY}, {"kimi"}, base_url=kimi.base + "/v1")
    assert isinstance(chosen, KimiSearch)
    assert chosen.endpoint == kimi.base + "/v1/tools/search"
