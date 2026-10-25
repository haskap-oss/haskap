# tests/spending/test_spending_limit_aggregate.py
# Purpose: Checks that a run's one API spending limit bounds all its paid work
#   together, model requests and paid web searches alike, under concurrency.
# Used by: pytest (scripts/run_tests.py collects it).
#
# The ledger (harness.record.budget) keeps a run within its limit: every model
# request reserves its worst case before the proxy forwards it (a helper's, a
# retry's, a reviewer's and an image read through an API model are all requests),
# and every paid web search must fit what the limit has left. These tests drive
# the real ledger and the real research tool path (RunResearch.install and the
# web_search executor) from many threads at once, with every request costing its
# full reservation, and check that the calculated spend never passes the limit.
# Nothing is sent to a provider.

from __future__ import annotations

import random
import threading
import time

import pytest

from harness.record import prices
from harness.record.budget import BudgetExceeded, Ledger
from harness.research import tools as rtools
from harness.research.run import RunResearch
from harness.research.search import SearchResult

SONNET = "anthropic/claude-sonnet-5"
LIMIT = 2.00
SEARCH_USD = 0.05


# Stand-in search service that charges SEARCH_USD for every query and counts what
# it sent. Optional events let a test hold it mid-request (`gate`) and know it was
# entered (`entered`); `jitter` adds a random delay.
class _PaidSearch:
    name = "standin"
    label = "stand-in web search"
    max_cost_usd = SEARCH_USD

    # Stores the optional events and jitter and starts the sent count at zero.
    def __init__(self, gate: threading.Event | None = None, entered: threading.Event | None = None,
                 jitter: float = 0.0) -> None:
        self.gate, self.entered, self.jitter, self.sent = gate, entered, jitter, 0
        self._lock = threading.Lock()

    # Answers one query at full price after the optional entered signal, gate wait
    # and jitter.
    # Returns: a SearchResult with no hits and cost SEARCH_USD.
    def search(self, query: str, limit: int = 5) -> SearchResult:
        if self.entered is not None:
            self.entered.set()
        if self.gate is not None:
            self.gate.wait(10)
        if self.jitter:
            time.sleep(random.random() * self.jitter)
        with self._lock:
            self.sent += 1
        return SearchResult(query=query, backend=self.name, hits=(), cost_usd=SEARCH_USD,
                            status=200)


# Returns a ledger for a run approved for LIMIT, as harness.cli makes it: a
# working allowance of 90% below an envelope equal to the limit the proxy guards,
# with Sonnet prices.
def _ledger() -> Ledger:
    led = Ledger(run_usd_ceiling=LIMIT * 0.9)
    led.envelope_usd = LIMIT
    led.prices = prices.snapshot_for([SONNET])
    return led


# Installs the run's research tools for one researcher call against `led` and
# `backend`.
# Returns: a WebSearchExecutor for that call.
def _searcher(tmp_path, led: Ledger, backend, call_id: str):
    rr = RunResearch(run_dir=tmp_path, roles={"researcher": frozenset({"web_search"})},
                     backend=backend)
    handle, ctx = rr.install(web=frozenset({"web_search"}), label=f"research-{call_id}",
                             stage="research", role="researcher", ledger=led)
    ctx["call_id"] = call_id
    return rtools.WebSearchExecutor(rtools._setup(handle))


# Makes one model request at its worst case: reserves it and charges every cent
# reserved, or settles it unanswered (as a retried attempt) at its reservation.
# Returns: False when the ledger refused the reservation, True otherwise.
def _request(led: Ledger, call_id: str, n: int, *, answered: bool = True) -> bool:
    _limit, reserved, why, _ = led.reserve_request(
        call_id=call_id, request_id=f"{call_id}-{n}", input_usd=0.04, output_rate=0.00002,
        requested=4000, minimum=500, wait=0.2)
    if why:
        return False
    led.request_done(call_id, f"{call_id}-{n}", reserved if answered else None,
                     role="builder", model=SONNET)
    return True


# Proves the search-then-request race stays within the limit: a search cleared to
# run is held while a helper spends everything left; the search's charge was held
# first, so the requests are cut to fit, spend stays within the limit and nothing
# stays reserved.
def test_a_search_cleared_before_a_request_takes_the_rest_cannot_push_spend_past_the_limit(
        tmp_path):
    led = _ledger()
    gate, entered = threading.Event(), threading.Event()
    search = _searcher(tmp_path, led, _PaidSearch(gate, entered), "research-1")
    out: dict = {}
    t = threading.Thread(target=lambda: out.setdefault("r", search(
        rtools.HaskapWebSearchAction(query="cad defect taxonomy"))))
    t.start()
    assert entered.wait(5), "the search was not cleared to run"
    # A helper spends everything the limit has left while the search is in flight.
    n = 0
    while _request(led, "helper-1", n):
        n += 1
    gate.set()
    t.join(10)
    assert not out["r"].is_error, "the search that was cleared ran"
    assert led.spent() <= LIMIT + 1e-9, f"spent ${led.spent():.4f} of a ${LIMIT:.2f} limit"
    assert led.reserved() == pytest.approx(0.0)


# Checks that a search the service refused without billing leaves nothing
# reserved or spent, so the whole limit stays available to model requests.
def test_a_search_that_costs_nothing_or_fails_gives_back_what_it_held(tmp_path):
    from harness.research.search import SearchError

    # Stand-in search service that always raises an unbilled SearchError (503).
    class _Refusing(_PaidSearch):
        # Raises SearchError with status 503 and cost 0.
        def search(self, query, limit=5):
            raise SearchError("the service is down", status=503, cost_usd=0.0)

    led = _ledger()
    search = _searcher(tmp_path, led, _Refusing(), "research-1")
    assert search(rtools.HaskapWebSearchAction(query="x")).is_error
    assert led.reserved() == pytest.approx(0.0)
    assert led.spent() == pytest.approx(0.0)
    # The whole limit is still there for model requests.
    _, reserved, why, _ = led.reserve_request(call_id="b", request_id="r", input_usd=LIMIT - 0.01,
                                              output_rate=0.0, requested=1, minimum=1, wait=0)
    assert not why and reserved == pytest.approx(LIMIT - 0.01)


# Proves the limit holds under concurrency: a lead builder, two delegated helpers,
# a reviewer, an image read and two researchers run at once, every request at its
# worst case and some unanswered; spend never passes LIMIT but uses over 80% of
# it, both kinds of work are refused at the end, and later admission raises
# BudgetExceeded.
def test_concurrent_helpers_retries_and_searches_never_spend_past_the_run_s_limit(tmp_path):
    led = _ledger()
    lead = led.admit(call_id="lead", stage="build", role="builder", model=SONNET, share=2)
    helpers = [led.admit_child(call_id=f"helper-{i}", parent_call="lead", stage="build",
                               role="builder", model=SONNET) for i in range(2)]
    others = [led.admit(call_id=c, stage=s, role=r, model=SONNET, share=3)
              for c, s, r in (("reviewer", "review", "reviewer"),
                              ("vision", "review", "reviewer"))]
    assert lead and helpers and others
    backend = _PaidSearch(jitter=0.003)
    for i in range(2):
        (tmp_path / f"r{i}").mkdir(exist_ok=True)
    searchers = [_searcher(tmp_path / f"r{i}", led, backend, f"research-{i}") for i in range(2)]
    refused = {"requests": 0, "searches": 0}
    lock = threading.Lock()

    go = threading.Barrier(7)

    # Thread body: makes up to 400 model requests for `call_id` (every fifth
    # unanswered) until the ledger refuses one, counting the refusal.
    def model_calls(call_id: str) -> None:
        go.wait(10)
        for n in range(400):
            time.sleep(random.random() * 0.003)
            if not _request(led, call_id, n, answered=(n % 5 != 4)):
                with lock:
                    refused["requests"] += 1
                return

    # Thread body: makes up to 400 searches through `ex` until one is refused, counting
    # the refusal.
    def search_calls(ex) -> None:
        go.wait(10)
        for n in range(400):
            if ex(rtools.HaskapWebSearchAction(query=f"q{n}")).is_error:
                with lock:
                    refused["searches"] += 1
                return

    threads = [threading.Thread(target=model_calls, args=(c,))
               for c in ("lead", "helper-0", "helper-1", "reviewer", "vision")]
    threads += [threading.Thread(target=search_calls, args=(ex,)) for ex in searchers]
    for t in threads:
        t.start()
    for t in threads:
        t.join(60)
    assert not any(t.is_alive() for t in threads)
    assert backend.sent > 0, "searches ran"
    assert refused["requests"] and refused["searches"], "the limit stopped both kinds of work"
    assert led.spent() <= LIMIT + 1e-9, f"spent ${led.spent():.4f} of a ${LIMIT:.2f} limit"
    assert led.spent() > LIMIT * 0.8, "the limit was used, not refused early"
    with pytest.raises(BudgetExceeded):
        led.admit(call_id="late", stage="build", role="builder", model=SONNET)
