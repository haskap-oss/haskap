# tests/spending/test_spending_admission.py
# Purpose: Checks spending admission: holds before dispatch, per-request
#   reservations in the proxy, reconciliation, unresolved calls, round admission,
#   the pinned price table and the carried-over deadline.
# Used by: pytest (scripts/run_tests.py collects it);
#   tests/subscriptions/test_task_token_limit.py imports its helpers.
#
# Everything runs on the real ledger, the real egress proxy and a local upstream;
# nothing is called or billed.

from __future__ import annotations

import json
import threading
import typing
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path

import pytest

from harness.record.budget import BudgetExceeded, Ledger

ROOT = Path(__file__).resolve().parents[2]
SONNET = "anthropic/claude-sonnet-5"


# Returns a ledger with the given run ceiling and stage ceilings and the Sonnet and
# Terra prices; keyword arguments go to Ledger.
def _ledger(run=1.0, stages=None, **kw) -> Ledger:
    led = Ledger(run_usd_ceiling=run,
                 stage_usd_ceilings=dict(stages or {}), **kw)
    return led


# ------------------------------------------------------------------ routes side by side


# Runs ``work`` with calls counting against ``share``.
def _in(share, work):
    from harness.record import budget

    tok = budget.current_share.set(share)
    try:
        return work()
    finally:
        budget.current_share.reset(tok)


# Three routes share what is left: the first cannot use up what the others count on, a request it
# makes past its share waits and is refused naming why, and what one leaves is the others'.
def test_a_route_cannot_use_up_anothers_share(monkeypatch):
    from harness.record import budget

    monkeypatch.setattr(budget, "SHARE_WAIT", 0.05)
    led = _ledger(run=9.0)
    a, b, c = led.open_shares(3)
    assert [round(s.amount, 6) for s in (a, b, c)] == [3.0] * 3
    first = _in(a, lambda: led.admit(call_id="a1", stage="build", role="builder", model=SONNET))
    assert first.amount == pytest.approx(3.0)
    # The others' admission is not made smaller by it.
    assert _in(b, lambda: led.admit(call_id="b1", stage="build", role="builder",
                                    model=SONNET)).amount == pytest.approx(3.0)
    ask = {"input_usd": 2.0, "output_rate": 0.001, "requested": 500, "minimum": 100, "wait": 0.0}
    limit, amount, why, _ = led.reserve_request(call_id="a1", request_id="r1", **ask)
    assert limit == 500 and not why
    led.request_done("a1", "r1", amount)
    limit, _amount, why, _ = led.reserve_request(call_id="a1", request_id="r2", **ask)
    assert limit == 0 and "kept for the routes beside it" in why
    # A call that bills nobody is held to no share.
    assert led.reserve_request(call_id="a1", request_id="r3", input_usd=0, output_rate=0,
                               requested=500, minimum=100, wait=0.0)[0] == 500
    led.request_done("a1", "r3", 0.0)
    had = led.open_to(a)
    led.close_share(c)
    assert led.open_to(a) == pytest.approx(had + 3.0)
    assert led.reserve_request(call_id="a1", request_id="r4", **ask)[0] == 500


# Routes on a plan or a local model, which bill nobody, all start at once, and leave a paid route
# beside them its whole share; once the allowance is really spent, none starts.
@pytest.mark.parametrize("model", ["claude-code/claude-opus-5-6", "chatgpt/gpt-6-luna", "local/qwen3.5-4b"])
def test_routes_that_bill_nobody_do_not_wait_for_each_other(model):
    led = Ledger(run_usd_ceiling=3.0)
    a, b, c = led.open_shares(3)
    for name, share in (("a", a), ("b", b)):
        _in(share, lambda name=name: led.admit(call_id=name, stage="s", role="builder", model=model))
    assert led.open_to(c) == pytest.approx(1.0)
    paid = _in(c, lambda: led.admit(call_id="c", stage="s", role="builder",
                                    model="anthropic/claude-haiku-5-5"))
    assert paid.amount == pytest.approx(1.0)
    led.usd = 3.0
    with pytest.raises(BudgetExceeded):
        led.admit(call_id="d", stage="s", role="builder", model=model)


# A request in the way of a share goes on as soon as another route ends, without being refused.
def test_a_request_waits_for_a_route_to_end():
    led = _ledger(run=4.0)
    a, b = led.open_shares(2)
    _in(a, lambda: led.admit(call_id="a1", stage="build", role="builder", model=SONNET))
    threading.Timer(0.3, led.close_share, (b,)).start()
    limit, _, why, waited = led.reserve_request(call_id="a1", request_id="r", input_usd=3.0,
                                                output_rate=0.0, requested=100, minimum=10,
                                                wait=0.0)
    assert limit == 100 and not why and 0.2 < waited < 20


# Routes inside a route divide its share, and what they spend counts against it.
def test_routes_inside_a_route_divide_its_share():
    led = _ledger(run=8.0)
    a, b = led.open_shares(2)
    x, y = _in(a, lambda: led.open_shares(2))
    assert [x.amount, y.amount] == [2.0, 2.0]
    _in(x, lambda: led.admit(call_id="x1", stage="build", role="builder", model=SONNET))
    led.settle("x1", cost=2.0, tokens=10, outcome="ok")
    assert a.spent == x.spent == 2.0 and b.spent == 0.0
    assert led.open_to(y) == pytest.approx(2.0) and led.open_to(b) == pytest.approx(4.0)


# ------------------------------------------------------------------ holds


# Proves fifty calls admitted from fifty threads at once never hold more than the
# allowance together.
def test_admission_is_atomic_across_threads():
    led = _ledger(run=2.0)
    admitted, refused = [], []
    gate = threading.Barrier(50)

    # Thread body: admits one call after the barrier, recording it as admitted or
    # refused.
    def one(i):
        gate.wait()
        try:
            admitted.append(led.admit(call_id=f"t{i}", stage="review",
                                      role="security_reviewer", model=SONNET))
        except BudgetExceeded:
            refused.append(i)

    threads = [threading.Thread(target=one, args=(i,)) for i in range(50)]
    for t in threads:
        t.start()
    for t in threads:
        t.join()
    assert admitted and refused
    assert sum(h.amount for h in admitted) <= 2.0 + 1e-9
    assert led.committed() <= 2.0 + 1e-9


# A model reachable only through a subscription plan (never billed per token:
# the ledger's own exemption) is never a reason a call's admission
# fails for "no price is known".
def test_a_subscription_only_model_never_fails_admission_for_lack_of_a_price():
    from harness.record import prices as prices_mod

    plan_model = "glm-coding/glm-5.3"              # route: subscription, serves == id
    assert prices_mod.price_of(plan_model) is None, "fixture assumption: genuinely unpriced"
    led = _ledger(run=1.0)
    over, basis = led.overshoot_for("builder", plan_model)
    assert over == 0.0 and "subscription" in basis
    # Admission goes through too, at no cost: nothing is billed for it.
    hold = led.admit(call_id="c1", stage="build", role="builder", model=plan_model)
    assert hold.overshoot == 0.0


# The real protection stays: an API-reachable model still refuses admission when no price is
# known for it anywhere (the pinned snapshot's gap is not a license to admit API spending
# blind).
def test_an_api_model_still_refuses_admission_with_no_known_price(monkeypatch):
    from harness.record import prices as prices_mod

    monkeypatch.setattr(prices_mod, "price_of", lambda m: None)
    led = Ledger(run_usd_ceiling=1.0, stage_usd_ceilings={})
    led.prices = None               # today's table, through the patched price_of
    with pytest.raises(BudgetExceeded, match="no price is known"):
        led.overshoot_for("builder", SONNET)


RATE_OUT = 10.0 / 1e6        # claude-sonnet-5 output, USD a token


# Checks that a call's hold and request reservation are released when it settles,
# leaving the calculated cost, and the request becomes the role's overshoot basis.
def test_a_hold_is_released_and_replaced_by_the_calculated_cost():
    led = _ledger(run=5.0)
    hold = led.admit(call_id="c1", stage="plan", role="planner", model=SONNET)
    assert led.committed() == pytest.approx(hold.amount)
    limit, reserved, why, _ = led.reserve_request(call_id="c1", request_id="r1", input_usd=0.01,
                                                  output_rate=RATE_OUT, requested=8000,
                                                  minimum=4096)
    assert (limit, why) == (8000, "") and reserved == pytest.approx(0.01 + 0.08)
    assert led.reserved() == pytest.approx(0.09)
    led.request_done("c1", "r1", 0.015, "planner", SONNET)
    assert led.reserved() == 0.0 and led.summary()["outstanding_usd"] == pytest.approx(0.015)
    charged = led.settle("c1", cost=0.015, tokens=900, outcome="ok", request_costs=[0.015])
    assert charged == pytest.approx(0.015)
    assert led.holds == {} and led.summary()["reserved_usd"] == 0.0
    assert led.usd == pytest.approx(0.015) and led.committed() == pytest.approx(0.015)
    over, basis = led.overshoot_for("planner", SONNET)
    assert over == pytest.approx(0.015) and "largest planner request" in basis


# Proves a request that never answered, and one still in flight when the call ends,
# are charged at their reservations, above what the SDK saw.
def test_a_request_with_no_answer_is_counted_at_its_reservation():
    led = _ledger(run=5.0)
    led.admit(call_id="c1", stage="build", role="builder", model=SONNET)
    _, a, _, _ = led.reserve_request(call_id="c1", request_id="r1", input_usd=0.01,
                                     output_rate=RATE_OUT, requested=5000, minimum=4096)
    led.request_done("c1", "r1", None)                      # the upstream never answered
    _, b, _, _ = led.reserve_request(call_id="c1", request_id="r2", input_usd=0.01,
                                     output_rate=RATE_OUT, requested=6000, minimum=4096)
    charged = led.settle("c1", cost=0.02, tokens=1000, outcome="error")
    assert charged == pytest.approx(a + b) and a + b > 0.02


# Proves each request is reserved at its worst case first: its output limit is cut
# to what is left of the envelope, and below the minimum it is refused.
def test_no_request_is_sent_past_the_envelope_and_its_limit_is_cut_to_fit():
    led = _ledger(run=0.9, envelope_usd=1.0)
    led.admit(call_id="c1", stage="build", role="builder", model=SONNET)
    led.usd = 0.90
    limit, reserved, why, _ = led.reserve_request(call_id="c1", request_id="r1", input_usd=0.02,
                                                  output_rate=RATE_OUT, requested=128000,
                                                  minimum=4096)
    assert why == "" and limit == 8000 and reserved == pytest.approx(0.10)
    led.request_done("c1", "r1", 0.10, "builder", SONNET)    # it used all of it
    limit, _, why, _ = led.reserve_request(call_id="c1", request_id="r2", input_usd=0.02,
                                           output_rate=RATE_OUT, requested=128000,
                                           minimum=4096, wait=0.1)
    assert limit == 0 and "of the $1.00 allowance including the reserve is left" in why
    assert led.spent() == pytest.approx(1.0) and led.reserved() == 0.0


# Proves a ledger with no ceiling and no envelope left refuses a request and
# reserves nothing.
def test_a_ledger_with_no_allowance_left_refuses_a_request_instead_of_leaving_it_unbounded():
    led = _ledger(run=0.0, envelope_usd=0.0)
    limit, reserved, why, _ = led.reserve_request(call_id="c1", request_id="r1", input_usd=0.02,
                                                  output_rate=RATE_OUT, requested=128000,
                                                  minimum=4096, wait=0.1)
    assert limit == 0 and reserved == 0.0 and "of the $0.00 allowance" in why
    assert led.reserved() == 0.0 and led.inflight == {}


# Proves a request with no output rate is refused when its input does not fit and
# sent unchanged when it does.
def test_a_request_priced_only_on_its_input_is_refused_when_its_input_does_not_fit():
    led = _ledger(run=1.0, envelope_usd=1.0)
    led.usd = 0.99
    limit, reserved, why, _ = led.reserve_request(call_id="c1", request_id="r1", input_usd=0.02,
                                                  output_rate=0.0, requested=128000,
                                                  minimum=4096, wait=0.1)
    assert limit == 0 and reserved == 0.0 and why
    limit, reserved, why, _ = led.reserve_request(call_id="c1", request_id="r2", input_usd=0.01,
                                                  output_rate=0.0, requested=128000,
                                                  minimum=4096, wait=0.1)
    assert why == "" and limit == 128000 and reserved == pytest.approx(0.01)


# Proves parallel requests are reserved one at a time: one that does not fit waits
# for a request in flight to finish and is then cut to fit, never passing the
# envelope.
def test_a_request_waits_for_one_in_flight_and_reservations_never_pass_the_envelope():
    led = _ledger(run=5.4, envelope_usd=6.0)
    led.usd = 4.68
    first, _a, _, _ = led.reserve_request(call_id="a", request_id="ra", input_usd=0.02,
                                         output_rate=RATE_OUT, requested=128000, minimum=4096)
    assert first == 128000 and led.spent() + led.reserved() <= 6.0
    got = {}

    # Thread body: reserves the second request, waiting up to 10 seconds.
    def second():
        got["r"] = led.reserve_request(call_id="b", request_id="rb", input_usd=0.02,
                                       output_rate=RATE_OUT, requested=128000, minimum=4096,
                                       wait=10)

    t = threading.Thread(target=second)
    t.start()
    t.join(0.3)
    assert t.is_alive(), "it waits while the first holds what is left"
    led.request_done("a", "ra", 0.30, "builder", SONNET)     # the first cost far less
    t.join(5)
    limit, _b, why, waited = got["r"]
    assert why == "" and waited > 0.2
    assert led.spent() + led.reserved() <= 6.0 + 1e-9
    assert limit == pytest.approx((6.0 - 4.98 - 0.02) / RATE_OUT, abs=1)


# ------------------------------------------------------------------ the proxy

# Stand-in Anthropic Messages API on 127.0.0.1 that answers with fixed usage,
# optionally holding each request until `hang` is set; `seen` keeps the bodies.
class _Upstream:
    # Builds the handler and starts the server in a daemon thread; `url` is its base.
    def __init__(self, usage: dict, hang: threading.Event | None = None):
        seen = self.seen = []

        # Request handler recording each body and answering with the fixed usage.
        class H(BaseHTTPRequestHandler):
            # Silences the request log.
            def log_message(self, *a):
                pass

            # Records the body, waits on `hang` when given, and answers with a message.
            def do_POST(self):
                body = json.loads(self.rfile.read(int(self.headers["Content-Length"])))
                seen.append(body)
                if hang is not None:
                    hang.wait(10)
                out = json.dumps({"id": "msg_1", "type": "message", "role": "assistant",
                                  "model": body["model"], "stop_reason": "end_turn",
                                  "content": [{"type": "text", "text": "ok"}],
                                  "usage": usage}).encode()
                self.send_response(200)
                self.send_header("Content-Type", "application/json")
                self.send_header("Content-Length", str(len(out)))
                self.end_headers()
                self.wfile.write(out)

        self.server = ThreadingHTTPServer(("127.0.0.1", 0), H)
        threading.Thread(target=self.server.serve_forever, daemon=True).start()
        self.url = f"http://127.0.0.1:{self.server.server_address[1]}"

    # Shuts the server down and closes its socket.
    def close(self):
        self.server.shutdown()
        self.server.server_close()


# Fixture (per test): unsets HASKAP_MAX_OUTPUT_TOKENS, so requests asking for the
# whole 128,000-token output are forwarded as asked and the envelope sees each at
# its worst.
@pytest.fixture
def full_output(monkeypatch):
    monkeypatch.delenv("HASKAP_MAX_OUTPUT_TOKENS", raising=False)


# Posts a Messages request through the proxy with `token`.
# Returns: (status, decoded body), also for HTTP errors.
def _post(base: str, token: str, body: dict) -> tuple[int, dict]:
    import urllib.error
    import urllib.request

    req = urllib.request.Request(base + "/v1/messages", data=json.dumps(body).encode(),
                                 method="POST", headers={"x-api-key": token,
                                                         "Content-Type": "application/json"})
    try:
        with urllib.request.urlopen(req, timeout=20) as r:
            return r.status, json.loads(r.read())
    except urllib.error.HTTPError as e:
        return e.code, json.loads(e.read())


# Checks that the proxy records each request (call, model, input estimate and
# bound, output limit) before sending it, and prices the answer per category,
# visible to the ledger while the call runs.
def test_the_proxy_records_each_request_before_sending_and_prices_its_answer(tmp_path,
                                                                             monkeypatch,
                                                                             full_output):
    from harness.runtime import proxy as proxy_mod

    up = _Upstream({"input_tokens": 1000, "cache_read_input_tokens": 50_000,
                    "cache_creation_input_tokens": 2000, "output_tokens": 500})
    monkeypatch.setitem(proxy_mod.UPSTREAM, "anthropic", up.url)
    led = _ledger(run=5.0, envelope_usd=5.5)
    hold = led.admit(call_id="call-x", stage="build", role="builder", model=SONNET)
    p = proxy_mod.Proxy({"ANTHROPIC_API_KEY": "k"}, log_path=tmp_path / "proxy.jsonl",
                        run_id="run-x", ledger=led).start()
    try:
        token, _ = p.state.mint(role="builder", call_id="call-x")
        code, _ = _post(p.base_url, token, {"model": "claude-sonnet-5", "max_tokens": 128000,
                                            "messages": [{"role": "user", "content": "x" * 2500}]})
    finally:
        p.stop()
        up.close()
    assert code == 200
    sent = [json.loads(x) for x in (tmp_path / "requests.jsonl").read_text(encoding="utf-8").splitlines()]
    done = [json.loads(x) for x in (tmp_path / "proxy.jsonl").read_text(encoding="utf-8").splitlines()]
    assert sent[0]["call_id"] == "call-x" and sent[0]["model"] in (SONNET, "claude-sonnet-5")
    assert sent[0]["input_tokens_est"] >= 1000 and sent[0]["max_output_tokens"] == 128000
    assert sent[0]["input_tokens_bound"] >= 2500, "one token per byte of its text, at most"
    assert sent[0]["bound_usd"] > 0 and sent[0]["forwarded_output"] == 128000
    assert not sent[0]["refused"]
    assert done[0]["request_id"] == sent[0]["request_id"]
    # Each category at its own rate: uncached input, a 5-minute cache write,
    # cache reads, output.
    want = (1000 * 2.00 + 2000 * 2.50 + 50_000 * 0.20 + 500 * 10.00) / 1e6
    assert done[0]["calculated_usd"] == pytest.approx(want)
    assert done[0]["usage"] == {"prompt": 53_000, "cache_read": 50_000, "cache_write": 2000,
                                "output": 500}
    assert led.outstanding["call-x"] == pytest.approx(want), "the ledger saw it while running"
    assert hold.call_id in led.holds


# Stand-in Anthropic API answering every request with all the output its
# max_tokens allows, after a delay so parallel requests overlap; the first `fail`
# requests get an overload error, or a hang-up in "hangup" mode.
class _Worst(BaseHTTPRequestHandler):
    seen: typing.ClassVar[list] = []
    fail = 0
    mode = "overloaded"

    # Silences the request log.
    def log_message(self, *a):
        pass

    # Records the body and answers with an overload, a hang-up or a full-output
    # finish tool call.
    def do_POST(self):
        body = json.loads(self.rfile.read(int(self.headers["Content-Length"])))
        type(self).seen.append(body)
        if len(type(self).seen) <= type(self).fail:
            if type(self).mode == "hangup":
                self.connection.close()
                return
            out = json.dumps({"type": "error", "error": {"type": "overloaded_error",
                                                         "message": "Overloaded"}}).encode()
            self.send_response(529)
        else:
            import time as _t
            _t.sleep(0.3)
            tool = [{"type": "tool_use", "id": f"toolu_{len(type(self).seen)}", "name": "finish",
                     "input": {"message": "done", "approaches": [
                         {"id": "A1", "overview": "o", "tradeoffs": "t"}]}}]
            out = json.dumps({"id": "m", "type": "message", "role": "assistant",
                              "model": body.get("model"), "stop_reason": "tool_use",
                              "content": tool, "usage": {"input_tokens": 2000,
                                                         "output_tokens": int(body["max_tokens"])}}
                             ).encode()
            self.send_response(200)
        self.send_header("Content-Type", "application/json")
        self.send_header("Content-Length", str(len(out)))
        self.end_headers()
        self.wfile.write(out)


# Provides, per test, a running _Worst server as the proxy's Anthropic upstream,
# reset to no failures; shut down afterwards.
@pytest.fixture
def worst(monkeypatch):
    from harness.runtime import proxy as proxy_mod

    _Worst.seen, _Worst.fail, _Worst.mode = [], 0, "overloaded"
    srv = ThreadingHTTPServer(("127.0.0.1", 0), _Worst)
    threading.Thread(target=srv.serve_forever, daemon=True).start()
    monkeypatch.setitem(proxy_mod.UPSTREAM, "anthropic", f"http://127.0.0.1:{srv.server_address[1]}")
    yield _Worst
    srv.shutdown()
    srv.server_close()


# Proves four parallel requests near the end of an allowance stay within the
# envelope: with
# $4.80 of $6.00 recorded and four requests at once each answered with all its
# output, the first is reserved at its worst case with its limit cut to fit and the
# others are refused.
def test_four_parallel_requests_at_their_worst_cannot_pass_the_envelope(tmp_path, worst,
                                                                        full_output):
    from harness.runtime import proxy as proxy_mod

    led = _ledger(run=5.4, envelope_usd=6.0)
    led.usd = 4.80
    p = proxy_mod.Proxy({"ANTHROPIC_API_KEY": "k" * 30}, log_path=tmp_path / "proxy.jsonl",
                        run_id="run-w", ledger=led).start()
    codes = []
    try:
        # Thread body: sends one full-output request through the proxy and records its
        # status.
        def send(i):
            token, _ = p.state.mint(role="security_reviewer", call_id=f"call-{i}")
            codes.append(_post(p.base_url, token, {
                "model": "claude-sonnet-5", "max_tokens": 128000,
                "messages": [{"role": "user", "content": "x" * 6000}]})[0])
        ts = [threading.Thread(target=send, args=(i,)) for i in range(4)]
        for t in ts:
            t.start()
        for t in ts:
            t.join()
    finally:
        p.stop()
    rows = [json.loads(x) for x in (tmp_path / "proxy.jsonl").read_text(encoding="utf-8").splitlines()]
    calculated = sum(r.get("calculated_usd") or 0.0 for r in rows)
    assert 4.80 + calculated <= 6.0 + 1e-9, calculated
    assert sorted(codes) == [200, 400, 400, 400]
    assert [b["max_tokens"] for b in worst.seen] == [118100], "the one sent was cut to fit"
    assert all(r["calculated_usd"] <= r["reserved_usd"] for r in rows if r["status"] == 200)
    assert led.spent() <= 6.0 + 1e-9 and led.reserved() == 0.0


# Proves an OpenAI Responses request with no output limit is forwarded with the
# limit its reservation covers.
def test_a_request_without_an_output_limit_is_given_one(tmp_path, monkeypatch):
    from harness.runtime import proxy as proxy_mod

    seen = []

    # Stand-in Responses API recording each body.
    class H(BaseHTTPRequestHandler):
        # Silences the request log.
        def log_message(self, *a):
            pass

        # Records the body and answers a completed response.
        def do_POST(self):
            seen.append(json.loads(self.rfile.read(int(self.headers["Content-Length"]))))
            out = json.dumps({"id": "r", "object": "response", "status": "completed", "output": [],
                              "usage": {"input_tokens": 10, "output_tokens": 10}}).encode()
            self.send_response(200)
            self.send_header("Content-Length", str(len(out)))
            self.end_headers()
            self.wfile.write(out)

    srv = ThreadingHTTPServer(("127.0.0.1", 0), H)
    threading.Thread(target=srv.serve_forever, daemon=True).start()
    monkeypatch.setitem(proxy_mod.UPSTREAM, "openai", f"http://127.0.0.1:{srv.server_address[1]}/v1")
    led = _ledger(run=0.5, envelope_usd=0.5)
    p = proxy_mod.Proxy({"OPENAI_API_KEY": "k" * 30}, log_path=tmp_path / "proxy.jsonl",
                        run_id="run-o", ledger=led).start()
    try:
        import urllib.request
        token, _ = p.state.mint(role="rnd_compare", call_id="call-o")
        req = urllib.request.Request(p.base_url + "/responses", method="POST",
                                     data=json.dumps({"model": "gpt-5.6-terra", "input": "hi"}).encode(),
                                     headers={"Authorization": f"Bearer {token}",
                                              "Content-Type": "application/json"})
        urllib.request.urlopen(req, timeout=20).read()
    finally:
        p.stop()
        srv.shutdown()
    limit = seen[0]["max_output_tokens"]
    assert 4096 <= limit < 128000, "cut to what $0.50 covers at $12 a million output tokens"
    assert limit * 12.0 / 1e6 <= 0.5


# Proves a request using pricing the table does not model (Anthropic "fast"
# speed) is refused and never sent.
def test_pricing_the_table_does_not_model_is_not_sent(tmp_path, worst):
    from harness.runtime import proxy as proxy_mod

    led = _ledger(run=5.0, envelope_usd=5.0)
    p = proxy_mod.Proxy({"ANTHROPIC_API_KEY": "k" * 30}, log_path=tmp_path / "proxy.jsonl",
                        run_id="run-f", ledger=led).start()
    try:
        token, _ = p.state.mint(role="builder", call_id="call-f")
        code, body = _post(p.base_url, token, {"model": "claude-sonnet-5", "max_tokens": 1000,
                                               "speed": "fast", "messages": [{"role": "user",
                                                                             "content": "x"}]})
    finally:
        p.stop()
    assert code == 400 and "does not model" in body["error"]["message"]
    assert worst.seen == []


# Stand-in Anthropic API answering every request with one set status and body.
class _Answer(BaseHTTPRequestHandler):
    status, body = 200, {}

    # Silences the request log.
    def log_message(self, *a):
        pass

    # Reads the request and answers with the class's status and body.
    def do_POST(self):
        self.rfile.read(int(self.headers["Content-Length"]))
        out = json.dumps(type(self).body).encode()
        self.send_response(type(self).status)
        self.send_header("Content-Type", "application/json")
        self.send_header("Content-Length", str(len(out)))
        self.end_headers()
        self.wfile.write(out)


USAGE = {"input_tokens": 1000, "output_tokens": 500}
ANSWER = {"id": "m", "type": "message", "role": "assistant", "model": "claude-sonnet-5",
          "content": [{"type": "text", "text": "hi"}], "stop_reason": "end_turn"}


# Checks that an answer stopped at max_tokens is recorded as truncated with known
# usage, and OpenAI's incomplete status is read the same way.
def test_an_answer_cut_off_at_its_output_limit_is_recorded_as_truncated(tmp_path, monkeypatch):
    from harness.runtime import proxy as proxy_mod

    _Answer.status = 200
    _Answer.body = {**ANSWER, "stop_reason": "max_tokens", "usage": USAGE}
    srv = ThreadingHTTPServer(("127.0.0.1", 0), _Answer)
    threading.Thread(target=srv.serve_forever, daemon=True).start()
    monkeypatch.setitem(proxy_mod.UPSTREAM, "anthropic", f"http://127.0.0.1:{srv.server_address[1]}")
    p = proxy_mod.Proxy({"ANTHROPIC_API_KEY": "k" * 30}, log_path=tmp_path / "proxy.jsonl",
                        run_id="run-t", ledger=_ledger(run=5.0, envelope_usd=5.0)).start()
    try:
        token, _ = p.state.mint(role="builder", call_id="call-t")
        _post(p.base_url, token, {"model": "claude-sonnet-5", "max_tokens": 500,
                                  "messages": [{"role": "user", "content": "x"}]})
    finally:
        p.stop()
        srv.shutdown()
        srv.server_close()
    [row] = [json.loads(x) for x in (tmp_path / "proxy.jsonl").read_text(encoding="utf-8").splitlines()]
    assert row["truncated"] and not row["usage_unknown"]
    assert proxy_mod.truncated("openai", {"status": "incomplete",
                                          "incomplete_details": {"reason": "max_output_tokens"}})


# ------------------------------------------------------------------ unresolved


# ------------------------------------------------------------------ rounds


# ------------------------------------------------------------------ prices

# Checks that usage_from_response reads each supported API's token counts into the
# price table's categories (cached apart from fresh input, Anthropic's 5-minute and
# 1-hour cache writes apart, reasoning inside output).
@pytest.mark.parametrize("provider,doc,want", [
    ("anthropic", {"usage": {"input_tokens": 100, "cache_creation_input_tokens": 3000,
                             "cache_read_input_tokens": 20000, "output_tokens": 500,
                             "cache_creation": {"ephemeral_1h_input_tokens": 1000}}},
     {"prompt": 23100, "cache_read": 20000, "cache_write": 2000, "cache_write_1h": 1000, "output": 500}),
    ("openai", {"usage": {"input_tokens": 30000, "input_tokens_details": {"cached_tokens": 25000},
                          "output_tokens": 800, "output_tokens_details": {"reasoning_tokens": 600},
                          "total_tokens": 30800}},
     {"prompt": 30000, "cache_read": 25000, "output": 800}),
    ("openai", {"usage": {"prompt_tokens": 4000, "prompt_tokens_details": {"cached_tokens": 1000},
                          "completion_tokens": 300, "total_tokens": 4300}},
     {"prompt": 4000, "cache_read": 1000, "output": 300}),
], ids=["anthropic-messages", "openai-responses", "openai-chat"])
def test_each_supported_api_s_usage_is_read_by_category(provider, doc, want):
    from harness.record.prices import Usage, usage_from_response

    assert usage_from_response(provider, doc) == Usage(**want)


# ------------------------------------------------------------------ time


# ------------------------------------------------------------------ a real interruption

