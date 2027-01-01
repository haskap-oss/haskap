# tests/entries/test_paid_search.py
# Purpose: Checks web search on the person's API keys (harness.providers.search.key_search, Settings,
#   Models, Paid web search) through a real Proxy and scripted stand-ins of every vendor
#   (tests/support/search_vendors.py): each vendor's documented request and answer; results only
#   from its structured results, never a model's words; one search a request and one request a
#   search, never sent again; no results, partial, cut off, malformed, rate limited, rejected key,
#   search not enabled, timeout and stopped answers; what each is charged, inside the run's
#   spending limit and the day's cap on keys, at the limit exactly and at once; off until turned
#   on, a plan always before a key, whichever connection a run is on; the key never in a jail's
#   environment, a log or a record; and Settings' own words and prices.
# Used by: pytest (scripts/run_tests.py collects it).

from __future__ import annotations

import json
import threading
import urllib.error
import urllib.request
from dataclasses import replace
from types import SimpleNamespace

import pytest

from harness.entries import search_service
from harness.providers.search import key_search, refusals, routes
from harness.providers.search.helper_search import (
    SearchCancelled,
    SearchLimitReached,
    SearchTimedOut,
)
from harness.providers.search.search import (
    SearchError,
    SearchRateLimited,
    SearchUnavailable,
)
from harness.record.budget import Ledger
from harness.runtime import key_spend_cap, proxy, search_settings
from tests.support import search_vendors as sv

VENDORS = ("kimi", "glm", "openrouter", "openai", "anthropic")
MODEL = ("openrouter", "openai", "anthropic")
CONNECTIONS = ("claude-code", "chatgpt", "kimi-code", "glm-coding", "copilot", "anthropic",
               "openai", "gemini", "openrouter", "kimi", "glm", "qwen")


def _rec(connected=True, offered=None, state="ready"):
    return SimpleNamespace(disconnected=False, connected=connected, on=True, state=state,
                           reason="", offered=offered)


# Returns: The connection records of a computer where only ``conns`` are connected.
def _rts(*conns):
    return {c: _rec(c in conns, state="ready" if c in conns else "not_connected")
            for c in (*CONNECTIONS, "local")}


# Each test starts with nothing spent today, no search setting and no refusal remembered.
@pytest.fixture(autouse=True)
def _clean():
    import shutil

    def clean():
        shutil.rmtree(key_spend_cap._day_dir(), ignore_errors=True)
        key_spend_cap.save(None)
        search_settings._path().unlink(missing_ok=True)
        for c in VENDORS:
            refusals.clear(c)

    clean()                      # (other tests' spending of the same worker)
    yield
    clean()


@pytest.fixture
def vendors(monkeypatch):
    v = sv.Vendors()
    v.point(monkeypatch)
    yield v
    v.close()


# A run on a proxy that holds every vendor's key: ``go(conn)`` is a search backend on that key.
@pytest.fixture
def world(tmp_path, monkeypatch, vendors):
    from harness.providers import accounts
    from harness.runtime import provider_keys

    for c in VENDORS:
        provider_keys.save(c, sv.KEYS[c])
    assert search_settings.save_paid(on=True, confirm=True)["ok"]
    monkeypatch.setattr(accounts, "routes", lambda *a, **k: _rts(*VENDORS))
    for c in VENDORS:
        refusals.clear(c)
    made = []

    def start(limit=5.0, searches=None):
        ledger = Ledger(run_usd_ceiling=limit)
        p = proxy.Proxy({sv.ENV[c]: sv.KEYS[c] for c in VENDORS},
                        log_path=tmp_path / "run" / "proxy.jsonl", run_id="r", ledger=ledger)
        p.start()
        if searches is not None:
            p.state.search_limit = searches
        made.append(p)
        return p, ledger

    def go(conn, p):
        r = routes.route_for(conn)
        assert r.available, r
        b, why = search_service._key_backend(p.state, r)
        assert b is not None, why
        b.via.call_id = "call-1"
        return b

    yield SimpleNamespace(start=start, go=go, v=vendors, dir=tmp_path / "run")
    for p in made:
        p.stop()


# ------------------------------------------------------------------ each vendor, as documented

@pytest.mark.parametrize("conn", VENDORS)
def test_one_search_is_one_documented_request_and_its_structured_results(world, conn):
    p, ledger = world.start()
    world.v.script = [sv.found(conn)]
    b = world.go(conn, p)
    got = b.search("how hardy  is haskap", 5)
    assert [h.url for h in got.hits] == [sv.A, sv.B]
    assert got.hits[0].title == "Haskap - Wikipedia"
    # Never what the model only wrote.
    assert sv.PROSE not in json.dumps([h.__dict__ for h in got.hits])
    (sent,) = world.v.seen
    assert sent["path"] == sv.BASE[conn] + sv.PATHS[conn]
    body = sent["body"]
    assert "how hardy is haskap" in json.dumps(body)
    if conn == "kimi":
        assert body == {"text_query": "how hardy is haskap", "limit": 5, "include_content": False}
    elif conn == "glm":
        assert body == {"search_engine": "search-prime", "search_query": "how hardy is haskap",
                        "count": 5}
    elif conn == "anthropic":
        assert body["tools"] == [{"type": "web_search_20250305", "name": "web_search",
                                  "max_uses": 1}]
        assert body["model"] == "claude-haiku-5-5"
        assert got.hits[0].snippet.startswith("Lonicera") and got.hits[0].date
    elif conn == "openai":
        assert body["max_tool_calls"] == 1 and body["tool_choice"] == "required"
        assert body["tools"][0]["type"] == "web_search" and body["model"] == "gpt-6-luna"
        assert body["include"] == ["web_search_call.action.sources"]
    else:
        (tool,) = body["tools"]
        assert tool["type"] == "openrouter:web_search"
        assert tool["parameters"]["max_uses"] == 1 and tool["parameters"]["engine"] == "exa"
        # The deprecated ways, and any provider's own search, are never used.
        assert "plugins" not in body and ":online" not in body["model"]
    auth = sent["headers"].get("Authorization", "") or sent["headers"].get("X-Api-Key", "") \
        or sent["headers"].get("x-api-key", "")
    assert sv.KEYS[conn] in auth
    # Charged exactly what it cost, on the run and on the day.
    cost = b.last["cost_usd"]
    assert cost == got.cost_usd and cost > 0
    assert ledger.spent() == pytest.approx(cost, abs=1e-6)
    assert key_spend_cap.spent() == pytest.approx(cost, abs=1e-6)
    if conn in key_search.FIXED_PATHS:
        assert cost == key_search.price(conn).per_search
    elif conn == "openrouter":
        assert cost == pytest.approx(0.0079)        # what OpenRouter says it charged
    else:
        assert cost > key_search.price(conn).per_search       # its tokens too
    assert b.last["searches"] == 1
    assert not ledger.inflight
    assert search_service.counter_of(p.state).used == 1


@pytest.mark.parametrize("conn", VENDORS)
def test_no_results_is_an_empty_answer_and_what_the_vendor_bills_for_it(world, conn):
    p, ledger = world.start()
    world.v.script = [sv.found(conn, [])]
    b = world.go(conn, p)
    got = b.search("nothing at all", 5)
    assert got.hits == ()
    if conn == "kimi":
        assert got.cost_usd == 0 and ledger.spent() == 0      # "empty results are not billed"
    else:
        assert got.cost_usd > 0


@pytest.mark.parametrize("conn", MODEL)
def test_a_model_that_only_wrote_gives_no_results_and_is_charged_its_tokens(world, conn):
    p, ledger = world.start()
    world.v.script = [sv.prose_only(conn)]
    b = world.go(conn, p)
    with pytest.raises(SearchError, match="ran no search"):
        b.search("haskap", 5)
    assert len(world.v.seen) == 1 and ledger.spent() > 0
    assert search_service.counter_of(p.state).used == 0       # none was run


def test_partial_results_and_links_that_are_not_links(world):
    p, _ = world.start()
    world.v.script = [{"search_results": [{"title": "no url"}, "x", {"url": "javascript:alert(1)"},
                                          {"url": sv.A}, {"url": sv.A, "title": "again"}]}]
    got = world.go("kimi", p).search("haskap", 5)
    assert [(h.url, h.title) for h in got.hits] == [(sv.A, "again")]


def test_anthropic_a_failed_search_is_not_billed_and_a_second_try_of_its_model_changes_nothing(world):
    p, ledger = world.start()
    doc = sv.found("anthropic")
    doc["content"][2]["content"] = {"type": "web_search_tool_result_error",
                                    "error_code": "too_many_requests"}
    doc["usage"]["server_tool_use"]["web_search_requests"] = 0
    world.v.script = [doc]
    with pytest.raises(SearchError, match="too_many_requests"):
        world.go("anthropic", p).search("haskap", 5)
    assert 0 < ledger.spent() < 0.01                           # its tokens, no search
    # A model that asks again after its one search is told no by the vendor: the first stands.
    doc = sv.found("anthropic")
    doc["content"].append({"type": "web_search_tool_result", "tool_use_id": "s2", "content": {
        "type": "web_search_tool_result_error", "error_code": "max_uses_exceeded"}})
    world.v.script = [doc]
    assert len(world.go("anthropic", p).search("haskap", 5).hits) == 2


@pytest.mark.parametrize("conn", MODEL)
def test_several_searches_in_one_request_are_counted_and_charged_as_reported(world, conn):
    p, ledger = world.start()
    world.v.script = [sv.found(conn, searches=3)]
    b = world.go(conn, p)
    b.search("haskap", 5)
    assert b.last["searches"] == 3 and search_service.counter_of(p.state).used == 3
    if conn != "openrouter":
        assert ledger.spent() > 3 * key_search.price(conn).per_search


def test_an_answer_cut_at_its_output_limit_keeps_its_results(world):
    p, _ = world.start()
    doc = sv.found("openai")
    doc["status"] = "incomplete"
    doc["incomplete_details"] = {"reason": "max_output_tokens"}
    world.v.script = [doc]
    b = world.go("openai", p)
    assert len(b.search("haskap", 5).hits) == 2 and "cut off" in b.last["note"]


# ------------------------------------------------------------------ errors: never sent again

@pytest.mark.parametrize("conn", VENDORS)
def test_a_rate_limit_is_said_and_costs_nothing(world, conn):
    p, ledger = world.start()
    world.v.script = [(429, sv.error(conn, "rate_limit_error", "slow down"),
                       {"Retry-After": "9"})]
    with pytest.raises(SearchRateLimited, match="429"):
        world.go(conn, p).search("haskap", 5)
    assert len(world.v.seen) == 1 and ledger.spent() == 0 and not ledger.inflight
    assert search_service.counter_of(p.state).used == 0


@pytest.mark.parametrize("conn", VENDORS)
def test_a_rejected_key_is_said_and_costs_nothing(world, conn):
    p, ledger = world.start()
    world.v.script = [(401, sv.error(conn, "authentication_error", "bad key"))]
    with pytest.raises(SearchError, match="rejected the key"):
        world.go(conn, p).search("haskap", 5)
    assert len(world.v.seen) == 1 and ledger.spent() == 0
    assert refusals.current(conn) is None


@pytest.mark.parametrize(("conn", "status", "message"), [
    ("anthropic", 400, "web search is not enabled for this organization"),
    ("openai", 400, "Hosted tool 'web_search' is not supported with gpt-6-luna."),
    ("openrouter", 403, "this engine is locked by the workspace"),
    ("glm", 403, "You do not have permission to access web_search"),
    ("kimi", 403, "account suspended")])
def test_search_not_enabled_is_remembered_until_the_person_chooses_it_again(world, conn, status,
                                                                            message):
    p, ledger = world.start()
    world.v.script = [(status, sv.error(conn, "invalid_request_error", message))]
    b = world.go(conn, p)
    with pytest.raises(SearchUnavailable, match="does not allow web search"):
        b.search("haskap", 5)
    assert ledger.spent() == 0
    r = routes.route_for(conn)
    assert r.status == routes.REFUSED and message[:20] in r.reason
    # Nothing more is sent on it, and Automatic takes the next key that can.
    with pytest.raises(SearchUnavailable):
        b.search("haskap", 5)
    assert len(world.v.seen) == 1
    other, _why = routes.paid_choice(_rts(*VENDORS))
    assert other.connection != conn
    assert search_settings.save_paid(connection=conn)["ok"]
    assert routes.route_for(conn).available


def test_a_request_refused_for_another_reason_is_not_a_refusal_of_search(world):
    p, _ = world.start()
    world.v.script = [(400, sv.error("openai", "invalid_request_error", "bad input"))]
    with pytest.raises(SearchError, match="HTTP 400"):
        world.go("openai", p).search("haskap", 5)
    assert refusals.current("openai") is None


@pytest.mark.parametrize("conn", VENDORS)
def test_a_malformed_answer_is_charged_and_not_sent_again(world, conn):
    p, ledger = world.start()
    world.v.script = [b"<html>not json</html>"]
    b = world.go(conn, p)
    with pytest.raises(SearchError, match="not a search result"):
        b.search("haskap", 5)
    assert len(world.v.seen) == 1
    assert ledger.spent() + ledger.reserved() >= key_search.price(conn).per_search
    assert key_spend_cap.spent() >= key_search.price(conn).per_search
    assert b.last["cost_usd"] >= key_search.price(conn).per_search


# Nor does an answer no reader can take in: a count past every whole number of 64 bits, or lists in lists without end.
@pytest.mark.parametrize("odd", [str(2 ** 64), "-" + str(2 ** 64), "[" * 900 + "]" * 900])
def test_an_answer_that_cannot_be_read_is_no_search_result(world, odd):
    p, ledger = world.start()
    doc = sv.found("openrouter")
    doc["usage"]["server_tool_use_details"] = {"web_search_requests": "ODD"}
    world.v.script = [json.dumps(doc).replace('"ODD"', odd).encode()]
    with pytest.raises(SearchError, match="not a search result"):
        world.go("openrouter", p).search("haskap", 5)
    assert len(world.v.seen) == 1 and ledger.spent() + ledger.reserved() > 0


@pytest.mark.parametrize("conn", ("kimi", "anthropic"))
def test_an_answer_cut_off_on_the_wire_stays_charged_at_its_estimate(world, conn):
    p, _ledger = world.start()
    world.v.script = ["cut"]
    b = world.go(conn, p)
    with pytest.raises(SearchError, match=r"not sent again|not a search result|not answered"):
        b.search("haskap", 5)
    assert len(world.v.seen) == 1
    assert b.last["cost_usd"] >= key_search.price(conn).per_search
    assert key_spend_cap.spent() >= key_search.price(conn).per_search


@pytest.mark.parametrize("conn", ("glm", "openai"))
def test_a_search_that_takes_too_long_is_not_sent_again(world, monkeypatch, conn):
    monkeypatch.setattr(key_search, "TIMEOUT_FIXED", 0.6)
    monkeypatch.setattr(key_search, "TIMEOUT_MODEL", 0.6)
    p, ledger = world.start()
    world.v.script, world.v.hang = ["hang"], 2.5
    b = world.go(conn, p)
    with pytest.raises(SearchTimedOut, match="not sent again"):
        b.search("haskap", 5)
    # Not known yet: held, and said, at its estimate.
    assert b.last["cost_estimated"] and b.last["cost_usd"] == pytest.approx(b.max_cost_usd)
    assert len(world.v.seen) == 1 and ledger.reserved() > 0    # still held


def test_a_search_stopped_before_it_is_sent_sends_nothing(world):
    p, _ = world.start()
    world.v.script = [sv.found("kimi")]
    b = world.go("kimi", p)
    b.via.stopped = lambda: True
    with pytest.raises(SearchCancelled):
        b.search("haskap", 5)
    assert world.v.seen == []


def test_a_search_stopped_on_its_way_is_not_sent_again(world):
    p, _ = world.start()
    world.v.script, world.v.hang = ["hang"], 2.0
    b = world.go("glm", p)
    stopped = []
    b.via.stopped = lambda: bool(stopped)
    threading.Timer(0.5, lambda: (stopped.append(1), p.state.cut_upstream(0.1))).start()
    with pytest.raises(SearchError, match="not sent again"):
        b.search("haskap", 5)
    assert len(world.v.seen) == 1


# ------------------------------------------------------------------ the limits

@pytest.mark.parametrize("conn", VENDORS)
def test_a_limit_that_does_not_cover_a_searchs_estimate_sends_nothing(world, conn):
    estimate = key_search.estimate_usd(conn, key_search.model_for(conn))
    p, ledger = world.start(limit=estimate * 0.4)
    world.v.script = [sv.found(conn)]
    with pytest.raises(SearchUnavailable, match="spending limit"):
        world.go(conn, p).search("haskap", 5)
    assert world.v.seen == [] and ledger.spent() == 0
    assert search_service.counter_of(p.state).used == 0


def test_a_limit_reached_exactly_is_used_and_not_passed(world):
    p, ledger = world.start(limit=0.004)
    world.v.script = [sv.found("kimi")]
    b = world.go("kimi", p)
    b.search("one", 5)
    b.search("two", 5)
    assert ledger.spent() == pytest.approx(0.004)
    with pytest.raises(SearchUnavailable):
        b.search("three", 5)
    assert len(world.v.seen) == 2


# Runs ``n`` searches at once on ``conn``. Returns: how many were sent and answered.
def _at_once(world, p, conn, n, for_grant=""):
    world.v.script = [sv.found(conn)]
    out = []

    def one(b):
        b.via.for_grant = for_grant
        try:
            b.search("haskap", 5)
            out.append("ok")
        except SearchUnavailable as exc:
            out.append(str(exc))

    ts = [threading.Thread(target=one, args=(world.go(conn, p),)) for _ in range(n)]
    [t.start() for t in ts]
    [t.join(90) for t in ts]
    assert len(out) == n
    return out.count("ok")


def test_searches_at_once_each_hold_their_estimate_of_the_runs_limit(world):
    p, ledger = world.start(limit=0.05)
    assert _at_once(world, p, "glm", 12) == 5 and len(world.v.seen) == 5
    assert ledger.spent() == pytest.approx(0.05)


def test_searches_at_once_in_different_runs_each_hold_their_estimate_of_the_days_cap(world):
    key_spend_cap.save(0.03)
    runs = [world.start()[0] for _ in range(3)]
    world.v.script = [sv.found("glm")]
    out = []

    def one(b):
        try:
            b.search("haskap", 5)
            out.append("ok")
        except SearchUnavailable as exc:
            out.append(str(exc))

    ts = [threading.Thread(target=one, args=(world.go("glm", p),)) for p in runs * 4]
    [t.start() for t in ts]
    [t.join(90) for t in ts]
    assert out.count("ok") == 3 and len(world.v.seen) == 3
    assert key_spend_cap.spent() == pytest.approx(0.03)
    assert all("expected to cost about" in x for x in out if x != "ok")


@pytest.mark.parametrize("conn", MODEL)
def test_a_search_that_costs_more_than_its_estimate_is_charged_it_and_the_next_is_not_sent(
        world, conn):
    estimate = key_search.estimate_usd(conn, key_search.model_for(conn))
    p, ledger = world.start(limit=estimate * 1.5)
    key_spend_cap.save(1.0)
    doc = sv.found(conn)
    if conn == "openrouter":
        doc["usage"]["cost"] = estimate * 2
    else:
        doc["usage"]["input_tokens"] = 90_000 if conn == "anthropic" else 250_000
        doc["usage"]["server_tool_use" if conn == "anthropic" else "x"] = {
            "web_search_requests": 3}
        if conn == "openai":
            doc["output"] = [doc["output"][0]] * 4 + doc["output"][1:]
        else:
            doc["usage"]["server_tool_use"] = {"web_search_requests": 9}
    world.v.script = [doc]
    b = world.go(conn, p)
    b.search("one", 5)
    real = b.last["cost_usd"]
    assert real > estimate and not b.last.get("cost_estimated")
    # Charged in full, at once, on the run and the day: the one search ended over the limit.
    assert ledger.spent() == pytest.approx(real, abs=1e-5) and ledger.spent() > estimate * 1.5
    assert key_spend_cap.spent() == pytest.approx(real, abs=1e-5)
    with pytest.raises(SearchUnavailable, match="spending limit"):
        b.search("two", 5)
    assert len(world.v.seen) == 1


def test_an_answer_that_reports_no_cost_is_charged_the_estimate(world):
    p, ledger = world.start()
    doc = sv.found("anthropic")
    del doc["usage"]
    world.v.script = [doc]
    b = world.go("anthropic", p)
    assert len(b.search("haskap", 5).hits) == 2
    estimate = key_search.estimate_usd("anthropic", b.model)
    assert b.last["cost_estimated"] and b.last["cost_usd"] == pytest.approx(estimate, rel=0.15)
    assert ledger.spent() + ledger.reserved() == pytest.approx(b.last["cost_usd"], abs=1e-5)
    assert key_spend_cap.spent() == pytest.approx(b.last["cost_usd"], abs=1e-5)


def test_the_estimates_are_realistic_and_a_chat_at_most_of_its_limit_still_searches(world):
    each = {c: key_search.estimate_usd(c, key_search.model_for(c)) for c in VENDORS}
    assert each["anthropic"] == pytest.approx(0.05, abs=0.005)
    assert all(e <= 0.055 for e in each.values()), each
    assert all(e >= key_search.price(c).per_search for c, e in each.items())
    for c in MODEL:
        row = key_search.table()["routes"][c]
        assert row["estimate_tokens"] > 0 and len(row["estimate_why"]) > 60
    p, ledger = world.start(limit=2.0)
    ledger.outstanding["earlier"] = 1.90
    world.v.script = [sv.found("anthropic")]
    assert world.go("anthropic", p).search("haskap", 5).hits


def test_the_days_cap_on_keys_holds_a_search_back(world):
    key_spend_cap.save(0.01)
    p, _ = world.start()
    world.v.script = [sv.found("glm")]
    b = world.go("glm", p)
    b.search("one", 5)
    with pytest.raises(SearchUnavailable, match="spending cap"):
        b.search("two", 5)
    assert len(world.v.seen) == 1


def test_a_model_search_that_could_pass_the_days_cap_is_not_sent(world):
    key_spend_cap.save(0.011)
    p, _ = world.start()
    world.v.script = [sv.found("openai")]
    with pytest.raises(SearchUnavailable, match="spending cap"):
        world.go("openai", p).search("one", 5)
    assert world.v.seen == []


def test_a_runs_search_limit_and_a_steps_cap_hold_paid_searches(world):
    p, _ = world.start(searches=1)
    world.v.script = [sv.found("kimi")]
    b = world.go("kimi", p)
    b.search("one", 5)
    with pytest.raises(SearchLimitReached):
        b.search("two", 5)
    p2, _ = world.start()
    b = world.go("glm", p2)
    world.v.script = [sv.found("glm")]
    _tok, gid = p2.state.mint(role="entry:x", entry_id="x", adapter="haskap-search")
    p2.state.cap([gid], max_usd=0.015)
    b.via.for_grant = gid
    b.search("one", 5)
    with pytest.raises(SearchUnavailable, match="spending cap"):
        b.search("two", 5)
    # At once too: each holds its estimate of the step's cap.
    p3, _ = world.start()
    _tok, gid = p3.state.mint(role="entry:x", entry_id="x", adapter="haskap-search")
    p3.state.cap([gid], max_usd=0.03)
    assert _at_once(world, p3, "glm", 8, for_grant=gid) == 3


def test_a_search_with_no_known_price_or_no_limit_is_never_sent(world, monkeypatch):
    p, _ = world.start()
    b = {c: world.go(c, p) for c in ("kimi", "openai")}
    real = key_search.table()
    monkeypatch.setattr(key_search, "table", lambda: {**real, "routes": {}})
    for x in b.values():
        with pytest.raises(SearchUnavailable):
            x._send(x.route.connection, *key_search.request(
                x.route.connection, x.model, "q", 3), "q", 3)
    assert world.v.seen == []
    assert key_search.words("openai") == "price not published"
    assert routes.route_for("openai").status == routes.UNSUPPORTED
    # A run with no spending limit has nothing to hold a search to.
    s = SimpleNamespace(ledger=Ledger(run_usd_ceiling=0.0), base_url="")
    r = routes.route_for("kimi")
    got, why = search_service._key_backend(s, r)
    assert got is None and "spending limit" in why


def test_turned_off_or_its_key_removed_mid_run_sends_nothing_more(world):
    p, _ = world.start()
    world.v.script = [sv.found("glm")]
    b = world.go("glm", p)
    b.search("one", 5)
    search_settings.save_paid(on=False)
    with pytest.raises(SearchUnavailable, match="off"):
        b.search("two", 5)
    # Also when it is turned off between the check here and the bytes going: the gate decides.
    b._status = lambda: routes.route_for("glm")
    with pytest.raises(SearchUnavailable):
        b.search("three", 5)
    search_settings.save_paid(on=True, confirm=True)
    b.search("four", 5)
    p.state.drop_route("glm")
    with pytest.raises(SearchError):
        b.search("five", 5)
    assert len(world.v.seen) == 2


def test_a_query_that_looks_like_a_secret_is_not_sent(world):
    p, _ = world.start()
    with pytest.raises(SearchUnavailable):
        world.go("kimi", p).search("why is sk-ant-api03-AbCdEfGhIjKlMnOpQrStUvWxYz0123456789 bad", 5)
    assert world.v.seen == []


# ------------------------------------------------------------------ which route a search takes

@pytest.mark.parametrize("own", (*CONNECTIONS, "local"))
def test_a_plan_that_can_search_is_always_before_a_key(world, own):
    plans = ("claude-code",)
    r, why = search_service.route_for(own, _rts(*VENDORS, *plans, own))
    assert r is not None and r.billing == routes.INCLUDED, (r, why)
    from harness.runtime import search_default

    # A saved fallback that cannot search now does not make a key pay while a plan can.
    with pytest.MonkeyPatch.context() as m:
        m.setattr(search_default, "current", lambda: "kimi-code")
        r, _why = search_service.route_for(own, _rts(*VENDORS, "claude-code"))
        assert r.billing == routes.INCLUDED


@pytest.mark.parametrize("own", (*CONNECTIONS, "local"))
def test_with_no_plan_every_connection_searches_on_the_key_once_it_is_on(world, own):
    here = (*VENDORS, "gemini", "qwen", "local")
    r, why = search_service.route_for(own, _rts(*here))
    if own in routes.SUBSCRIPTION_ROUTES:
        assert own not in here           # (a plan that is not connected)
    assert r is not None and (r.connection, r.billing) == ("kimi", routes.API), why
    search_settings.save_paid(connection="anthropic")
    r, _why = search_service.route_for(own, _rts(*here))
    assert r.connection == "anthropic"
    search_settings.save_paid(on=False)
    r, why = search_service.route_for(own, _rts(*here))
    assert r is None and "turn on Paid web search" in why and "$10 per 1,000" in why


def test_the_chosen_key_is_never_replaced_by_another(world):
    search_settings.save_paid(connection="openai")
    r, why = search_service.route_for("local", _rts("kimi", "glm", "local"))
    assert r is None and "OpenAI API" in why


def test_keys_that_cannot_be_used_say_why_and_are_never_chosen(world):
    rts = _rts("gemini", "qwen", "local")
    r, _why = search_service.route_for("gemini", rts)
    assert r is None
    assert "Google's terms" in routes.route_for("gemini", rts).reason
    assert "documents no limit" in routes.route_for("qwen", rts).reason
    w = search_service.ways(rts)
    assert w["using"] is None and not w["bills"]
    assert {k["id"] for k in w["keys"]} == {"gemini", "qwen"}
    assert all(not k["available"] and k["why"] for k in w["keys"])


def test_a_china_glm_key_and_a_key_whose_models_cannot_search_are_not_used(world, monkeypatch):
    from harness.runtime import provider_keys

    monkeypatch.setattr(provider_keys, "settings", lambda pid: {"region": "cn"})
    assert routes.route_for("glm", _rts("glm")).status == routes.UNSUPPORTED
    rts = _rts("openai")
    rts["openai"] = _rec(offered=frozenset({"gpt-4o-mini"}))
    assert routes.route_for("openai", rts).status == routes.UNSUPPORTED
    rts["openai"] = _rec(offered=frozenset({"gpt-6-luna"}))
    assert routes.route_for("openai", rts).available


def test_the_model_is_a_cheap_one_the_key_offers():
    assert key_search.model_for("anthropic") == "anthropic/claude-haiku-5-5"
    assert key_search.model_for("openai") == "openai/gpt-6-luna"
    assert key_search.model_for("openai", frozenset({"gpt-6-sol"})) == "openai/gpt-6-sol"
    assert key_search.model_for("openrouter").startswith("openrouter/")
    assert key_search.model_for("openai", frozenset()) == ""


# ------------------------------------------------------------------ the setting

def test_it_is_off_until_the_person_turns_it_on_and_an_old_choice_never_is_that():
    assert not search_settings.saved().paid_on
    search_settings.save({"paid_enabled": True})           # an older page's per-run allowance
    s = search_settings.saved()
    assert s.paid_enabled and not s.paid_on
    assert routes.paid_choice({c: _rec() for c in CONNECTIONS}, s)[0] is None
    assert not search_settings.save_paid(on=True)["ok"]     # not confirmed
    assert not search_settings.saved().paid_on
    assert search_settings.save_paid(on=True, confirm=True)["ok"]
    assert search_settings.saved().paid_on
    assert not search_settings.save_paid(connection="gemini")["ok"]
    assert search_settings.save_paid(on=False)["ok"]
    s = search_settings.saved()
    assert not s.paid_on and not s.paid_enabled


def test_a_hand_edited_key_turns_it_off_rather_than_billing_another():
    from harness.runtime import private_json

    private_json.write_json(search_settings._path(), {"version": 1, "paid": {
        "enabled": True, "confirmed": True, "connection": "qwen"}})
    s = search_settings.saved()
    assert not s.paid_on and s.problems


def test_every_price_names_its_page_and_day_and_is_the_routes():
    for c in routes.PAID_ROUTES:
        p = key_search.price(c)
        assert p.per_search and p.source.startswith("https://") and p.read == "2026-11-24"
        assert routes._FACTS[c][6] == p.per_search
        assert routes.enforcement(c).backend_capped
        assert key_search.estimate_usd(c, key_search.model_for(c)) >= p.per_search
    ranked = [(key_search.price(c).per_search, key_search.price(c).tokens,
               key_search.estimate_usd(c, key_search.model_for(c))) for c in routes.PAID_ROUTES]
    assert ranked == sorted(ranked)                  # Automatic: the lowest known price first
    for row in key_search.table()["unusable"].values():
        assert row["source"].startswith("https://") and row["read"] and row["why"]


# ------------------------------------------------------------------ through an entry's grant

def _ask(p, token, query="haskap hardiness"):
    req = urllib.request.Request(p.base_url + search_service.PATH, data=json.dumps(
        {"query": query, "max_results": 5}).encode(), method="POST", headers={
            "Authorization": f"Bearer {token}", "Content-Type": "application/json"})
    try:
        with urllib.request.urlopen(req, timeout=30) as r:
            return r.status, json.loads(r.read())
    except urllib.error.HTTPError as e:
        return e.code, json.loads(e.read() or b"{}")


@pytest.mark.parametrize("conn", VENDORS)
def test_a_local_models_entry_searches_on_the_key_recorded_and_the_key_is_nowhere(world, conn):
    search_settings.save_paid(connection=conn)
    p, ledger = world.start()
    world.v.script = [sv.found(conn)]
    token, gid, why = search_service.mint(p.state, "gpt-researcher", "local", "call-1", 600)
    assert token and not why
    status, doc = _ask(p, token)
    assert status == 200 and [r["url"] for r in doc["results"]] == [sv.A, sv.B]
    p.stop()
    rows = search_service.searches(world.dir)
    (row,) = rows
    assert row["status"] == "searched" and row["billing"] == "key" and row["connection"] == conn
    assert row["query"] == "haskap hardiness" and row["searches"] == 1
    assert row["cost_usd"] == pytest.approx(ledger.spent(), abs=1e-6) and row["cost_usd"] > 0
    total = search_service.paid_total(rows)
    assert total["searches"] == 1 and total["usd"] == pytest.approx(row["cost_usd"], abs=1e-4)
    calls = [json.loads(x) for x in (world.dir / "proxy.jsonl").read_text(encoding="utf-8").splitlines()]
    billed = [c for c in calls if c.get("calculated_usd")]
    assert len(billed) == 1 and billed[0]["provider"] == conn and billed[0]["searches"] == 1
    asked = next(c for c in calls if c["route"] == search_service.PATH)
    assert asked["grant_id"] == gid and asked["billing"] == "api" and not asked["calculated_usd"]
    # The query is on the search's own record only, and no key is on any record or in any answer.
    everything = {f.name: f.read_text(encoding="utf-8") for f in world.dir.rglob("*") if f.is_file()}
    for c in VENDORS:
        assert all(sv.KEYS[c] not in t for t in everything.values())
        assert sv.KEYS[c] not in json.dumps(doc)
    assert "haskap hardiness" not in everything["proxy.jsonl"]
    assert "haskap hardiness" not in everything.get("requests.jsonl", "")
    # Every grant the search used ended with it.
    assert [g for g in p.state._grants.values() if g.purpose == "search" and not g.revoked] == []


def test_a_search_grant_can_only_search_and_a_models_grant_is_never_one(world):
    p, _ = world.start()
    world.v.script = [sv.found("kimi")]
    # The fixed path on an ordinary grant of that connection is not a route of it.
    token, _ = p.state.mint(role="entry:x", entry_id="x", adapter="kimi", ttl=60)
    req = urllib.request.Request(p.base_url + "/tools/search", data=b'{"text_query": "x"}',
                                 method="POST", headers={"Authorization": f"Bearer {token}"})
    with pytest.raises(urllib.error.HTTPError) as e:
        urllib.request.urlopen(req, timeout=10)
    assert e.value.code == 403 and world.v.seen == []


def test_a_failed_paid_search_is_on_the_record_with_what_it_may_have_cost(world):
    search_settings.save_paid(connection="glm")
    p, _ = world.start()
    world.v.script = [(500, sv.error("glm", "1200", "API Call Error"))]
    token, _gid, _ = search_service.mint(p.state, "e", "local", "call-1", 600)
    status, _doc = _ask(p, token)
    assert status == 502
    (row,) = search_service.searches(world.dir)
    assert row["status"] == "failed" and row["cost_usd"] == 0.01 and "key" in row
    # What a run's record adds up to is its rows, a failed attempt said as one.
    total = search_service.paid_total([row, {**row, "status": "searched", "searches": 1,
                                             "cost_estimated": False, "cost_usd": 0.0106639}, {**row, "cost_usd": 0.0}])
    assert total == {"searches": 1, "failed": 1, "usd": 0.0207, "confirmed": 0.0107, "keys": [
        "GLM API"], "unknown": False, "estimated": True}
    assert search_service.shown_usd(0.00001) == 0.0001 and search_service.shown_usd(None) is None


def test_the_run_is_told_why_it_cannot_search(world):
    from harness.providers import accounts

    search_settings.save_paid(on=False)
    p, _ = world.start()
    token, _gid, why = search_service.mint(p.state, "e", "local", "call-1", 600)
    assert not token and "turn on Paid web search in Settings, Models" in why
    assert accounts.routes()["kimi"].connected


# ------------------------------------------------------------------ what is said

def test_the_search_line_says_each_state_from_the_routes(world, monkeypatch):
    from harness.providers import accounts
    from harness.ui import catalog_needs

    def line(*conns, required=False):
        monkeypatch.setattr(accounts, "routes", lambda *a, **k: _rts(*conns))
        w = search_service.ways()
        return catalog_needs.search_need("Researcher", w["plans"], paid=w, required=required)

    assert line("claude-code", *VENDORS)["done"] == "✓ Web search: uses your Claude plan"
    got = line("openai")
    assert got["bills"] and not got["met"] and got["setup"] == "paid"
    assert got["text"] == ("Web search bills your OpenAI API key: $10 per 1,000 searches, plus "
                           "tokens")
    search_settings.save_paid(on=False)
    got = line("openai")
    assert got["setup"] == "paid" and not got["met"] and "turned on" in got["text"]
    assert "$10 per 1,000 searches, plus tokens" in got["text"]
    got = line()
    assert got["setup"] == "plan" and \
        "ChatGPT, Claude, Kimi Code, GLM Coding or GitHub Copilot plan" in got["text"]
    for c in routes.PAID_ROUTES:
        assert key_search.key_name(c).removesuffix(" API") in got["text"]
    # A key that cannot search is never offered.
    assert "Gemini" not in line("gemini")["text"]


def test_dispatch_needs_the_setting_the_approval_and_a_spending_limit(world):
    from harness.runtime import dispatch_gate as dg

    ok = dg.Authorization(paid_search=True, approved_usd=1.0, in_run=True, where="run")
    assert dg.decide("openai", purpose=dg.SEARCH, auth=ok).ok
    assert dg.decide("openai", purpose=dg.SEARCH, auth=replace(ok, approved_usd=0.0)).code \
        == dg.NOT_APPROVED
    assert dg.decide("openai", purpose=dg.SEARCH, auth=replace(ok, paid_search=False)).code \
        == dg.PAID_SEARCH
    assert dg.decide("openai", purpose=dg.SEARCH, auth=replace(ok, search=False)).code \
        == dg.SEARCH_PROHIBITED
    search_settings.save_paid(on=False)
    assert dg.decide("openai", purpose=dg.SEARCH, auth=ok).code == dg.PAID_SEARCH
