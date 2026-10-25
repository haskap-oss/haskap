# tests/subscriptions/test_token_limit_in_flight.py
# Purpose: Checks that the task token limit stays hard on API keys when requests are sent at
#   the same time: only the requests that fit are sent, and the run's ledger never holds more
#   than the limit.
# Used by: pytest (scripts/run_tests.py collects it).
#
# The egress proxy serves each request on a thread of its own. Each request's measured input
# is held in the run's request ledger (request_limit.hold_tokens) before it is sent, in the
# same held change as the check, and settled by the tokens its answer reported (or given back
# when nothing settled it). Here the stand-in upstream keeps every request it receives open
# until all were decided, so the requests are in flight together exactly when the limit is
# checked. The ledger is the run's file, shared by every process of the run.

from __future__ import annotations

import threading
import time

import pytest

from harness.subscription import request_ledger, request_limit, token_enforcement
from tests.spending.test_spending_admission import _post, _Upstream
from tests.subscriptions.test_task_token_limit import _limit

LIMIT = 500_000
EARLIER = 150_000
CHARS = 400_000            # about 100,000 input tokens each, at four characters a token
SENT_AT_ONCE = 6


# Autouse fixture: a fresh request limit and token stops before and after each test.
@pytest.fixture(autouse=True)
def _fresh():
    request_limit.reset()
    token_enforcement._STOPS.clear()
    yield
    request_limit.reset()
    token_enforcement._STOPS.clear()


# Six requests of about 100,000 input tokens each, sent at once with 350,000 left: the
# three that fit are sent and the others refused unsent, while all are in flight; the
# ledger holds at most the limit throughout and, settled, exactly what was sent.
def test_requests_sent_at_once_cannot_pass_the_task_token_limit_together(tmp_path,
                                                                         monkeypatch):
    from harness.record import prices
    from harness.runtime import proxy as proxy_mod
    from tests.spending.test_spending_admission import SONNET

    _limit(monkeypatch, LIMIT)
    request_limit.configure(limit=None, run_dir=tmp_path / "run")
    request_limit.note_tokens("earlier-turn", input=EARLIER)
    hang = threading.Event()
    up = _Upstream({"input_tokens": 100_000, "output_tokens": 10}, hang=hang)
    monkeypatch.setitem(proxy_mod.UPSTREAM, "anthropic", up.url)
    from harness.record.budget import Ledger

    led = Ledger(run_usd_ceiling=500.0, envelope_usd=550.0)
    led.prices = prices.snapshot_for([SONNET])
    led.admit(call_id="call-t", stage="build", role="builder", model=SONNET)
    p = proxy_mod.Proxy({"ANTHROPIC_API_KEY": "k"}, log_path=tmp_path / "proxy.jsonl",
                        run_id="run-t", ledger=led).start()
    token, _ = p.state.mint(role="builder", call_id="call-t")
    codes: list[int] = []
    lock = threading.Lock()

    # Sends one request of about 100,000 input tokens and keeps its status.
    def send():
        code, _ = _post(p.base_url, token, {"model": "claude-sonnet-5", "max_tokens": 1000,
                                            "messages": [{"role": "user", "content": "x" * CHARS}]})
        with lock:
            codes.append(code)

    threads = [threading.Thread(target=send) for _ in range(SENT_AT_ONCE)]
    in_flight = None
    try:
        for t in threads:
            t.start()
        # Every request decided: sent ones wait at the upstream, refused ones answered.
        deadline = time.monotonic() + 30
        while time.monotonic() < deadline and len(up.seen) + len(codes) < SENT_AT_ONCE:
            time.sleep(0.02)
        in_flight = request_limit.tokens_used()
        seen_while_held = len(up.seen)
    finally:
        hang.set()
        for t in threads:
            t.join(30)
        p.stop()
        up.close()
    assert seen_while_held == 3, f"{seen_while_held} requests were sent past the limit together"
    assert sorted(codes) == [200, 200, 200, 400, 400, 400]
    assert in_flight["input"] + in_flight["held"] <= LIMIT, in_flight
    settled = request_limit.tokens_used()
    assert (settled["input"], settled["held"]) == (EARLIER + 3 * 100_000, 0), settled
    # The run's ledger file, read afresh as another process of the run reads it.
    book = request_ledger.read(tmp_path / "run")
    assert book.tokens["input"] == EARLIER + 3 * 100_000 and book.held_tokens == 0


# A hold is the ledger's: another process of the run sees it before the request is
# answered, the request's tokens settle it once, a refused request's hold is given back,
# and a hold no answer settled stays counted.
def test_a_hold_is_shared_by_the_runs_processes_and_settled_once(tmp_path):
    request_limit.configure(limit=None, run_dir=tmp_path)
    assert request_limit.hold_tokens("req-a", 300, allowed=1_000) is None
    other = request_ledger.read(tmp_path)
    assert other.held_tokens == 300, "another process sees the hold"
    refused = request_limit.hold_tokens("req-b", 800, allowed=1_000)
    assert refused is not None and (refused["input"], refused["held"]) == (0, 300)
    request_limit.note_tokens("req-a", input=280)
    request_limit.note_tokens("req-a", input=280)          # counted once
    assert request_limit.hold_tokens("req-c", 700, allowed=1_000) is None
    request_limit.release_tokens("req-c")
    assert request_limit.hold_tokens("req-d", 600, allowed=1_000) is None
    got = request_limit.tokens_used()
    assert (got["input"], got["held"]) == (280, 600)
    assert request_ledger.read(tmp_path).held_tokens == 600, "unanswered: still held"
