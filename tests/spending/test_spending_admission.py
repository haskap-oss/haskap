# tests/spending/test_spending_admission.py
# Purpose: Checks spending admission: holds before dispatch, per-request
#   reservations in the proxy, reconciliation, unresolved calls, round admission,
#   the pinned price table and the carried-over deadline.
# Used by: pytest (scripts/run_tests.py collects it);
#   tests/subscriptions/test_task_token_limit.py and
#   tests/subscriptions/test_token_limit_in_flight.py import its helpers.
#
# Everything runs on the real ledger, the real egress proxy and a local upstream;
# nothing is called or billed.

from __future__ import annotations

import argparse
import json
import random
import re
import threading
import typing
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path

import pytest

from harness.record import calls, events, prices
from harness.record.budget import BudgetExceeded, Ledger, current_batch
from harness.record.deadline import Deadline
from harness.workflow import stack
from tests.support import audit_fixture as af

ROOT = Path(__file__).resolve().parents[2]
SONNET = "anthropic/claude-sonnet-5"
TERRA = "openai/gpt-5.6-terra"


# Returns a ledger with the given run ceiling and stage ceilings and the Sonnet and
# Terra prices; keyword arguments go to Ledger.
def _ledger(run=1.0, stages=None, **kw) -> Ledger:
    led = Ledger(run_usd_ceiling=run,
                 stage_usd_ceilings=dict(stages or {}), **kw)
    led.prices = prices.snapshot_for([SONNET, TERRA])
    return led


# ------------------------------------------------------------------ holds

# Proves three builders admitted in one batch with $1.00 left hold at most $1.00
# together, with SDK ceilings of what is left less each overshoot, on an estimate,
# and a fourth call is refused.
def test_parallel_builders_hold_no_more_than_is_left_and_a_fourth_is_refused():
    led = _ledger(run=1.0)
    batch = led.open_batch(stage="build", roles=("builder",), models=[SONNET], size=3,
                           shrinkable=True)
    token = current_batch.set(batch)
    try:
        holds = [led.admit(call_id=f"c{i}", stage="build", role="builder", model=SONNET)
                 for i in range(3)]
    finally:
        current_batch.reset(token)
    assert sum(h.amount for h in holds) <= 1.0 + 1e-9
    assert sum(h.ceiling for h in holds) == pytest.approx(1.0 - sum(h.overshoot for h in holds))
    assert all("estimated" in h.basis for h in holds), "no request recorded yet: an estimate"
    with pytest.raises(BudgetExceeded, match="cannot start"):
        led.admit(call_id="c4", stage="build", role="builder", model=SONNET)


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


# Checks that when the cheapest builder call cost more than an equal share, the
# batch shrinks to one builder with all of it and records the basis.
def test_fewer_builders_start_when_not_all_can_do_useful_work():
    led = _ledger(run=10.0, stages={"build": 2.0})
    led.call_min["builder"] = 0.80
    led.usd_by_stage["build"] = 0.80
    batch = led.open_batch(stage="build", roles=("builder",), models=[SONNET, TERRA], size=2,
                           shrinkable=True)
    assert (batch.size, batch.wanted) == (1, 2)
    assert batch.share == pytest.approx(1.20)
    assert "cheapest builder call" in batch.minimum_basis


# Proves a review batch that cannot fit all its reviewers is refused whole and
# holds nothing.
def test_a_candidate_s_reviewers_run_together_or_not_at_all():
    led = _ledger(run=10.0, stages={"review": 0.5})
    led.call_min["security_reviewer"] = 0.30
    with pytest.raises(BudgetExceeded, match="cannot start") as stop:
        led.open_batch(stage="review", roles=("security_reviewer", "architecture_reviewer"),
                       models=[SONNET, TERRA], size=4, shrinkable=False)
    assert stop.value.stage == "review"
    assert led.committed() == 0.0, "a refused batch holds nothing"


# Proves over random ledgers, shares and concurrency that admit() admits a call
# exactly when its batch has a place for it or what is free (the run's or the
# stage's, whichever is less) is at least admission_need, which is also the figure
# chain.allowance_view records; at the line itself, a ceiling of exactly the useful
# minimum starts and a minimum of 0 does not.
@pytest.mark.parametrize("seed", range(4))
def test_a_call_is_admitted_exactly_when_what_is_free_covers_its_admission_need(seed):
    from contextlib import suppress

    from harness.agents import chain as chain_mod
    from harness.record.budget import concurrent_calls

    rng = random.Random(seed)
    stages, roles = ("build", "review"), ("builder", "security_reviewer")
    seen = {"batch": 0, "admitted": 0, "refused": 0}
    for _ in range(150):
        stage, role, model = rng.choice(stages), rng.choice(roles), rng.choice([SONNET, TERRA])
        led = _ledger(run=rng.uniform(0.01, 3.0),
                      stages={s: rng.uniform(0.01, 2.0) for s in stages if rng.random() < 0.5})
        led.charge(stage=rng.choice(stages), role=rng.choice(roles), cost_usd=rng.uniform(0, 0.8))
        if rng.random() < 0.3:
            led.unresolved["earlier"] = rng.uniform(0, 0.4)
        if rng.random() < 0.5:
            led.request_max[f"{role}|{model}"] = rng.uniform(0.001, 0.3)
        if rng.random() < 0.3:
            led.model_request_max[model] = rng.uniform(0.001, 0.3)
        if rng.random() < 0.5:
            led.call_min[role] = rng.choice([0.0, rng.uniform(0.001, 0.8)])
        if rng.random() < 0.3:
            led.censored[role] = rng.uniform(0.001, 0.8)
        for i in range(rng.randrange(3)):
            with suppress(BudgetExceeded):
                led.admit(call_id=f"other-{i}", stage=rng.choice(stages), role=rng.choice(roles),
                          model=SONNET)
        batch = None
        if rng.random() < 0.4:
            with suppress(BudgetExceeded):
                batch = led.open_batch(stage=rng.choice(stages), roles=(rng.choice(roles),),
                                       models=[model], size=rng.randint(1, 3), shrinkable=True)
                if rng.random() < 0.3:
                    batch.pending = 0
        share, conc = rng.randint(1, 4), rng.randint(1, 4)
        tokens = current_batch.set(batch), concurrent_calls.set(conc)
        try:
            need = led.admission_need(stage=stage, role=role, model=model, share=share)
            c = chain_mod.AgentChain("a", role, role, (chain_mod.Entry("anthropic", model),))
            assert chain_mod.allowance_view(led, c, role, stage=stage, share=share)[
                "needed_usd"] == {f"anthropic|{model}": round(need, 6)}
            limits = [led.run_usd_ceiling - led.committed()]
            if stage in led.stage_usd_ceilings:
                limits.append(led.stage_usd_ceilings[stage] - led.committed(stage))
            free = min(limits)
            in_batch = (batch is not None and batch.stage == stage and role in batch.roles
                        and batch.pending > 0)
            own, _ = led.overshoot_for(role, model)
            minimum, _ = led.useful_minimum(role, own)
            each = free / max(share, conc)
            if not in_batch and min(abs(each - own - minimum), abs(each - own)) < 1e-9:
                continue                 # on the line itself: a matter of rounding
            try:
                hold = led.admit(call_id="this", stage=stage, role=role, model=model, share=share)
            except BudgetExceeded:
                hold = None
        finally:
            current_batch.reset(tokens[0])
            concurrent_calls.reset(tokens[1])
        assert (hold is not None) == (in_batch or free >= need), (free, need, in_batch)
        if in_batch:
            assert need == 0.0 and hold.amount == pytest.approx(batch.share)
            seen["batch"] += 1
            continue
        assert (hold is not None) == (each - own >= minimum and each > own)
        if hold is not None:
            assert hold.amount == pytest.approx(each) and hold.ceiling >= minimum - 1e-9
        seen["admitted" if hold is not None else "refused"] += 1
    assert all(seen.values()), seen
    # On the line itself: a ceiling of exactly the useful minimum starts; a
    # ceiling of 0 (no call of the role cost anything yet) does not.
    for cheapest, run, admitted in ((0.5, 1.5, True), (0.0, 0.5, False)):
        led = _ledger(run=run)
        led.request_max[f"builder|{SONNET}"], led.call_min["builder"] = 0.25, cheapest
        need = led.admission_need(stage="build", role="builder", model=SONNET, share=2)
        assert (need <= run) == admitted
        try:
            assert led.admit(call_id="c", stage="build", role="builder", model=SONNET, share=2)
        except BudgetExceeded:
            assert not admitted
        else:
            assert admitted


# A model reachable only through a subscription plan (never billed per token:
# harness.loop.calls.SdkAgents.batch's own exemption) is never a reason a call's admission
# fails for "no price is known", whether or not its round-0 pinned snapshot happens to cover
# it -- a real-run gap (routable() missing a role the definition's own parameters left unset:
# see test_priced_models_covers_a_role_the_definitions_own_parameters_leave_unset) can leave
# a pinned snapshot incomplete for a model that was never going to need a price anyway.
def test_a_subscription_only_model_never_fails_admission_for_lack_of_a_price():
    from harness.record import prices as prices_mod

    plan_model = "glm-coding/glm-5.3"              # route: subscription, serves == id
    assert prices_mod.price_of(plan_model) is None, "fixture assumption: genuinely unpriced"
    led = _ledger(run=1.0)
    assert led.prices is not None and led.prices.price(plan_model) is None, (
        "fixture assumption: missing from the pinned snapshot too")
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
    sent = [json.loads(x) for x in (tmp_path / "requests.jsonl").read_text().splitlines()]
    done = [json.loads(x) for x in (tmp_path / "proxy.jsonl").read_text().splitlines()]
    assert sent[0]["call_id"] == "call-x" and sent[0]["model"] == SONNET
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


# Proves a request that would pass the envelope is refused by the proxy with 400,
# never reaches the provider, and the call reads as an envelope budget stop.
def test_the_proxy_refuses_past_the_envelope_and_the_call_reads_as_a_budget_stop(
        tmp_path, monkeypatch):
    from harness.agents.sdk_stages import _refused
    from harness.runtime import proxy as proxy_mod

    # Its request is large enough to pass the envelope, and well inside its
    # model's window.
    up = _Upstream({"input_tokens": 10, "output_tokens": 10})
    monkeypatch.setitem(proxy_mod.UPSTREAM, "anthropic", up.url)
    led = _ledger(run=0.9, envelope_usd=1.0)
    hold = led.admit(call_id="call-y", stage="build", role="builder", model=SONNET)
    led.usd = 0.99
    p = proxy_mod.Proxy({"ANTHROPIC_API_KEY": "k"}, log_path=tmp_path / "proxy.jsonl",
                        run_id="run-y", ledger=led).start()
    try:
        token, _ = p.state.mint(role="builder", call_id="call-y")
        code, body = _post(p.base_url, token, {"model": "claude-sonnet-5", "max_tokens": 1000,
                                               "messages": [{"role": "user", "content": "x" * 400_000}]})
    finally:
        p.stop()
        up.close()
    assert code == 400 and "allowance including the reserve is left" in body["error"]["message"]
    assert up.seen == [], "a refused request never reaches the provider"
    stop = _refused(led, hold)
    assert isinstance(stop, BudgetExceeded) and stop.scope == "envelope"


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
    rows = [json.loads(x) for x in (tmp_path / "proxy.jsonl").read_text().splitlines()]
    calculated = sum(r.get("calculated_usd") or 0.0 for r in rows)
    assert 4.80 + calculated <= 6.0 + 1e-9, calculated
    assert sorted(codes) == [200, 400, 400, 400]
    assert [b["max_tokens"] for b in worst.seen] == [118100], "the one sent was cut to fit"
    assert all(r["calculated_usd"] <= r["reserved_usd"] for r in rows if r["status"] == 200)
    assert led.spent() <= 6.0 + 1e-9 and led.reserved() == 0.0


# Makes one real run_traced_role compare call through the SDK, litellm and the
# proxy, with `retries` SDK retries.
# Returns: run_traced_role's (result, conversation).
def _compare_call(tmp_path, led, *, retries=0):
    import asyncio

    from harness.agents import schemas
    from harness.agents.sdk_stages import run_traced_role
    from harness.config import load_config
    from harness.models import Role
    from harness.runtime import credentials
    from harness.runtime import proxy as proxy_mod

    cfg = load_config(ROOT / "config/pipeline.yaml").model_copy(update={"runs_root": tmp_path})
    spec = next(s for s in cfg.all_specs() if s.model == SONNET).model_copy(update={
        "num_retries": retries, "retry_min_wait": 0, "retry_max_wait": 1, "timeout": 30})
    credentials._SECRETS["ANTHROPIC_API_KEY"] = "sk-ant-stand-in-key-000000000"

    # Runs the call inside the egress proxy.
    async def go():
        with proxy_mod.egress(runs_root=tmp_path, run_id="run-c", ledger=led):
            return await run_traced_role(stage="compare", tracer=None, ledger=led,
                                         role=Role.RND_COMPARE, spec=spec, message="m",
                                         response_schema=schemas.CompareOut, config=cfg,
                                         config_path=ROOT / "config/pipeline.yaml")
    return asyncio.run(go())


# Proves each upstream attempt, the SDK's retries included, is reserved before it
# is sent; the overload answers cost nothing and the call is charged its one
# answered request.
def test_every_upstream_attempt_is_reserved_the_sdk_s_retries_included(tmp_path, worst):
    worst.fail = 2
    led = _ledger(run=20.0, envelope_usd=20.0)
    out, _ = _compare_call(tmp_path, led, retries=3)
    assert out is not None
    sent = [json.loads(x) for x in (tmp_path / "run-c" / "requests.jsonl").read_text().splitlines()]
    done = [json.loads(x) for x in (tmp_path / "run-c" / "proxy.jsonl").read_text().splitlines()]
    assert len(worst.seen) == len(sent) == len(done) >= 3, "every attempt went through admission"
    assert all(r["bound_usd"] > 0 and r["call_id"] == sent[0]["call_id"] for r in sent)
    assert [d["status"] for d in done][:2] == [529, 529] and done[-1]["status"] == 200
    assert led.usd == pytest.approx(done[-1]["calculated_usd"])
    assert led.reserved() == 0.0


# Proves a request whose connection drops after it went out is charged at its
# reservation, since whether it was billed is unknown.
def test_a_request_the_upstream_never_answers_stays_counted_at_its_bound(tmp_path, worst,
                                                                          full_output):
    worst.fail, worst.mode = 1, "hangup"
    led = _ledger(run=20.0, envelope_usd=20.0)
    with pytest.raises(Exception, match="upstream unreachable"):
        _compare_call(tmp_path, led, retries=0)
    [sent] = [json.loads(x) for x in (tmp_path / "run-c" / "requests.jsonl").read_text().splitlines()]
    assert led.usd == pytest.approx(sent["bound_usd"]) and sent["bound_usd"] > 1.0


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


ERROR = {"type": "error", "error": {"type": "api_error", "message": "Internal server error"}}
USAGE = {"input_tokens": 1000, "output_tokens": 500}
ANSWER = {"id": "m", "type": "message", "role": "assistant", "model": "claude-sonnet-5",
          "content": [{"type": "text", "text": "hi"}], "stop_reason": "end_turn"}


# Checks per status and body that an error is free only when documented as
# unprocessed (529, 429, 400), charged from its usage when reported, and otherwise
# counted at its reservation, the same by the ledger and by the record of a run
# killed before the call was charged.
@pytest.mark.parametrize("status,body,expect", [
    (529, ERROR, "free"),          # overloaded: refused before any work
    (429, ERROR, "free"),          # rate limited
    (400, ERROR, "free"),          # invalid request
    (500, ERROR, "reserved"),      # may have been processed: unknown
    (502, ERROR, "reserved"),
    (503, ERROR, "reserved"),
    (500, {**ERROR, "usage": USAGE}, "usage"),
    (400, {**ERROR, "usage": USAGE}, "usage"),
    (200, {**ERROR, "response": {"usage": USAGE}}, "usage"),
    (200, ANSWER, "reserved"),     # an answer with no usage
], ids=["529", "429", "400", "500", "502", "503", "500+usage", "400+usage", "nested",
        "200-no-usage"])
def test_an_error_is_charged_from_its_usage_and_free_only_when_documented_unprocessed(
        tmp_path, monkeypatch, status, body, expect):
    from harness.record import calls as calls_mod
    from harness.record.prices import Usage
    from harness.runtime import proxy as proxy_mod

    _Answer.status, _Answer.body = status, body
    srv = ThreadingHTTPServer(("127.0.0.1", 0), _Answer)
    threading.Thread(target=srv.serve_forever, daemon=True).start()
    monkeypatch.setitem(proxy_mod.UPSTREAM, "anthropic", f"http://127.0.0.1:{srv.server_address[1]}")
    led = _ledger(run=5.0, envelope_usd=5.0)
    led.admit(call_id="call-e", stage="build", role="builder", model=SONNET)
    run = af.write(tmp_path / "runs" / "run-e", af.run_start(), _dispatched("call-e", 0.5))
    p = proxy_mod.Proxy({"ANTHROPIC_API_KEY": "k" * 30}, log_path=run / "proxy.jsonl",
                        run_id="run-e", ledger=led).start()
    try:
        token, _ = p.state.mint(role="builder", call_id="call-e")
        code, _ = _post(p.base_url, token, {"model": "claude-sonnet-5", "max_tokens": 4096,
                                            "messages": [{"role": "user", "content": "x"}]})
    finally:
        p.stop()
        srv.shutdown()
        srv.server_close()
    assert code == status
    [row] = [json.loads(x) for x in (run / "proxy.jsonl").read_text().splitlines()]
    reserved = row["reserved_usd"]
    want = {"free": 0.0, "reserved": reserved,
            "usage": led.prices.price("claude-sonnet-5", "anthropic").cost(
                Usage(prompt=1000, output=500))}[expect]
    assert led.spent() == pytest.approx(want), "while the call is open"
    assert row["usage_unknown"] is (expect == "reserved")
    # The run killed before the call was charged: the record counts it the same.
    [c] = calls_mod.unresolved(run)
    assert c["counted_usd"] == pytest.approx(want)
    assert ("answered without usage at its reservation" in c["basis"]) is (expect == "reserved")
    assert led.settle("call-e", cost=0.0, tokens=0, outcome="error") == pytest.approx(want)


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
    [row] = [json.loads(x) for x in (tmp_path / "proxy.jsonl").read_text().splitlines()]
    assert row["truncated"] and not row["usage_unknown"]
    assert proxy_mod.truncated("openai", {"status": "incomplete",
                                          "incomplete_details": {"reason": "max_output_tokens"}})


# Checks that a Task Planner turn's envelope is the spec stage ceiling less what
# the conversation already spent.
def test_a_conversation_turn_is_bounded_by_the_conversation_s_allowance():
    from types import SimpleNamespace

    from harness.agents.spec import spec_ledger
    from harness.config import load_config

    cfg = load_config(ROOT / "config/pipeline.yaml", mode="trial")
    led = spec_ledger(cfg, SimpleNamespace(spend_usd=0.25))
    assert led.envelope_usd == pytest.approx(cfg.budget.stage_usd["spec"] - 0.25)


# ------------------------------------------------------------------ unresolved

# Returns a CallDispatched event for a builder call holding `hold`.
def _dispatched(call_id: str, hold: float = 0.5) -> events.CallDispatched:
    return events.CallDispatched(call_id=call_id, stage="build", role="builder", model=SONNET,
                                 ceiling_usd=hold - 0.1, overshoot_usd=0.1, hold_usd=hold,
                                 basis="estimated")


# Appends one JSON line with the keyword fields to `path`.
def _row(path: Path, **kw) -> None:
    with open(path, "a") as fh:
        fh.write(json.dumps(kw) + "\n")


# Checks that an open call with no proxy record is counted at its hold, as an
# estimate.
def test_a_call_cut_off_with_no_proxy_record_is_counted_at_its_hold(tmp_path):
    run = af.write(tmp_path / "runs" / "run-a", af.run_start(), _dispatched("call-1", 0.5))
    [c] = calls.unresolved(run)
    assert (c["counted_usd"], c["estimated"]) == (0.5, True)
    assert "its hold" in c["basis"]


# Checks that open calls are counted from the proxy's records (answered requests at
# cost, unanswered at their reservation, none sent as 0) and a charged call is
# resolved.
def test_a_call_cut_off_is_resolved_from_the_proxy_s_record(tmp_path):
    run = af.write(tmp_path / "runs" / "run-b", af.run_start(), _dispatched("call-1", 0.5),
                   _dispatched("call-2", 0.4), _dispatched("call-3", 0.3),
                   events.CallCharged(call_id="call-3", stage="build", role="builder",
                                      calculated_usd=0.2, tokens=10, requests=1, outcome="ok"))
    _row(run / "requests.jsonl", request_id="r1", call_id="call-1", bound_usd=0.03, refused="")
    _row(run / "requests.jsonl", request_id="r2", call_id="call-1", bound_usd=0.04, refused="")
    _row(run / "proxy.jsonl", request_id="r1", call_id="call-1", calculated_usd=0.011)
    got = {c["call_id"]: c for c in calls.unresolved(run)}
    assert set(got) == {"call-1", "call-2"}, "a charged call is resolved"
    assert got["call-1"]["counted_usd"] == pytest.approx(0.011 + 0.04)
    assert "1 without an answer at its reservation" in got["call-1"]["basis"]
    assert got["call-2"]["counted_usd"] == 0.0, "it sent nothing before the run ended"


# Checks that a resume passes the origin's unresolved calls, which then count
# against the new ledger's allowance.
def test_a_resume_carries_unresolved_calls_against_its_allowance(tmp_path, monkeypatch):
    from tests.spending.test_spend_limits import _resume

    run = af.write(tmp_path / "runs" / "run-c", af.run_start(), _dispatched("call-1", 0.5),
                   af.outcome("interrupted"))
    (run / "conversations").mkdir()
    code, args = _resume(tmp_path, "run-c", monkeypatch)
    assert code == 0
    assert args.prior_spend["unresolved"] == {"call-1": 0.5}
    led = _ledger(run=1.0)
    led.carry(args.prior_spend)
    assert led.committed() == pytest.approx(0.5) and led.left() == pytest.approx(0.5)


# Checks that calls still holding at the end of a run are recorded as unresolved
# in run_end.
def test_calls_still_holding_at_the_end_of_a_run_are_recorded_unresolved(tmp_path):
    from harness.lifecycle import Metered

    led = _ledger(run=3.0)
    led.admit(call_id="call-z", stage="build", role="builder", model=SONNET)
    m = Metered(runs_root=tmp_path, run_id="run-z", ledger=led)
    m.end()
    end = [json.loads(x) for x in (tmp_path / "run-z" / "audit.jsonl").read_text().splitlines()][-1]
    assert end["event"] == "run_end"
    assert end["spend"]["unresolved_usd"] > 0 and "call-z" in end["spend"]["unresolved"]
    assert end["active_seconds"] >= 0


# ------------------------------------------------------------------ rounds

# Proves a single-round run starts: a $1.00 limit leaves a $0.90 working allowance after
# the keep-back, and its first round is planned at what is left of that same allowance
# (less what research spent before it), so it is admitted and nothing pauses.
@pytest.mark.parametrize("before", [0.0, 0.05], ids=["nothing-spent", "research-spent"])
def test_a_single_round_run_is_admitted_on_its_working_allowance(tmp_path, before):
    from harness.pipeline import _admit_round
    from harness.record.audit import AuditLog

    led = _ledger(run=0.9)
    led.envelope_usd = 1.0
    led.usd = before
    audit = AuditLog(tmp_path, "run-one")
    _admit_round(led, audit, argparse.Namespace(id="T-1"), 1, argparse.Namespace(max_rounds=1))
    [rec] = [e for e in audit.entries() if e["event"] == "round_admission"]
    assert rec["admitted"] is True, rec
    assert rec["estimate_usd"] == pytest.approx(0.9 - before) == rec["left_usd"]
    assert rec["basis"].startswith("no completed round to measure yet")


# Checks that a round with nothing measured yet is planned at an equal share of what is
# left for the rounds still allowed.
def test_an_unmeasured_round_is_planned_at_its_share_of_what_is_left():
    led = _ledger(run=5.4)
    usd, basis = led.round_estimate(key="T-1/1", rounds_left=2)
    assert usd == pytest.approx(2.7)
    assert "$5.40 left of the working allowance shared by the 2 rounds" in basis


# Checks that a later round is estimated at the most expensive completed round.
def test_a_later_round_is_planned_at_the_most_expensive_completed_round():
    led = _ledger(run=5.4)
    led.start_round("T-1/1")
    led.usd = 2.31
    led.start_round("T-1/2")
    usd, basis = led.round_estimate(key="T-1/2", rounds_left=2)
    assert usd == pytest.approx(2.31) and "round 1" in basis


# Proves a round whose estimate exceeds what is left is refused with BudgetExceeded
# and recorded as not admitted.
def test_a_round_that_cannot_be_finished_is_not_begun(tmp_path):
    from harness.pipeline import _admit_round
    from harness.record.audit import AuditLog

    led = _ledger(run=5.4)
    led.start_round("T-1/1")
    led.usd = 3.0
    audit = AuditLog(tmp_path, "run-r")
    config = argparse.Namespace(max_rounds=3)
    ticket = argparse.Namespace(id="T-1")
    with pytest.raises(BudgetExceeded, match=r"round 2 is expected to cost \$3.00"):
        _admit_round(led, audit, ticket, 2, config)
    [rec] = [e for e in audit.entries() if e["event"] == "round_admission"]
    assert rec["admitted"] is False and rec["estimate_usd"] == 3.0
    assert rec["left_usd"] == pytest.approx(2.4)


# Checks that a round the origin completed is admitted at no cost as a replay and
# keeps its real cost.
def test_a_round_the_origin_completed_is_admitted_at_no_cost():
    led = _ledger(run=0.5)
    led.carry({"usd": 4.9, "history": {"round_usd": {"T-1/1": 2.31}}})
    usd, basis = led.round_estimate(key="T-1/1", rounds_left=2)
    assert usd == 0.0 and "replay" in basis
    led.start_round("T-1/1")
    led.start_round("T-1/2")
    assert led.round_usd["T-1/1"] == 2.31, "a replayed round keeps its real cost"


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


# Checks the cost of sample usage at each category's rate, and the long-context
# rates above 272K input.
def test_supported_usage_is_charged_at_each_category_s_rate():
    from harness.record.prices import Usage, snapshot_for

    snap = snapshot_for(["anthropic/claude-sonnet-5", "openai/gpt-5.6-terra"])
    a, o = snap.price("claude-sonnet-5", "anthropic"), snap.price("gpt-5.6-terra", "openai")
    # 100 fresh at $2, 20,000 cached at $0.20, 2,000 5-minute writes at $2.50,
    # 1,000 1-hour writes at $4, 500 output at $10, per million.
    assert a.cost(Usage(prompt=23100, cache_read=20000, cache_write=2000, cache_write_1h=1000,
                        output=500)) == pytest.approx(0.0182)
    # 5,000 fresh at $2, 25,000 cached at $0.20, 800 output at $12.
    assert o.cost(Usage(prompt=30000, cache_read=25000, output=800)) == pytest.approx(0.0246)
    # Above 272K input the whole request is at the long-context rates.
    assert o.cost(Usage(prompt=300000, output=1000)) == pytest.approx(1.218)


# Checks the configured price table: dated and sourced, sample rates and the
# long-context tier, and a checked price for every model an API connection serves.
def test_the_table_has_every_category_the_providers_bill_these_requests_by():
    t = prices.configured()
    # Dated, and sourced for each provider whose rates are pinned below (the
    # date changes with every refresh; that is not what this checks).
    assert re.fullmatch(r"\d{4}-\d{2}-\d{2}", t.version), t.version
    assert {"anthropic", "openai", "zai"} <= set(t.sources), t.sources
    opus = t.models["anthropic/claude-opus-5"].rates
    assert (opus.input, opus.cache_write_5m, opus.cache_write_1h, opus.cache_read, opus.output) \
        == (5.0, 6.25, 10.0, 0.5, 25.0)
    sol = t.models["openai/gpt-5.6-sol"]
    assert (sol.rates.input, sol.rates.cache_read, sol.rates.output) == (4.0, 0.4, 20.0)
    assert sol.above == 272_000 and sol.long_context.input == 8.0
    # Above the threshold, the whole request is at the long-context rates.
    long = sol.cost(prices.Usage(prompt=300_000, output=1000))
    assert long == pytest.approx((300_000 * 8.0 + 1000 * 30.0) / 1e6)
    # Every model an API connection serves (any of them can be in a chain)
    # has a checked price; a plan's own models are not billed per token.
    from harness import providers
    from harness.providers import availability
    from harness.workflow import agents

    api = [m for rid, r in agents.static_routes().items() if r.adapter.route == providers.API
           for m in availability.route_models(rid)]
    missing = [m for m in api if m not in t.models]
    assert api and not missing, f"API models without a checked price: {missing}"


# Proves a pinned price table reads back by its sha256 and an edited file is not
# accepted as it.
def test_a_run_s_table_is_pinned_and_a_changed_file_is_not_it(tmp_path):
    snap = prices.snapshot_for([SONNET, TERRA])
    sha = prices.pin(tmp_path, snap)
    again = prices.pinned(tmp_path, sha)
    assert again is not None and again.sha256 == sha and again.price(SONNET).rates.output == 10.0
    (tmp_path / prices.FILE_NAME).write_text((tmp_path / prices.FILE_NAME).read_text()
                                             .replace('"output": 10.0', '"output": 1.0'))
    assert prices.pinned(tmp_path, sha) is None


# Proves a resume uses its origin's pinned price table, not today's changed one.
def test_a_resumed_run_charges_at_its_origin_s_table_after_the_file_changed(tmp_path,
                                                                           monkeypatch):
    from tests.spending.test_spend_limits import _resume

    run = tmp_path / "runs" / "run-p"
    snap = prices.snapshot_for([SONNET, TERRA])
    sha = prices.pin(run, snap)
    af.write(run, af.run_start(), events.PricesPinned(
        version=snap.version, checked=snap.checked, sha256=sha, path=prices.FILE_NAME,
        taken_from="config/prices.yaml today", models=sorted(snap.models)),
        af.outcome("interrupted"))
    (run / "conversations").mkdir()
    # Today's table prices the same model differently.
    real = prices.configured()
    changed = prices.Table(real.version + "-b", real.checked, real.sources, {
        **real.models, SONNET: prices.Price(prices.Rates(3.0, 15.0, 0.3, 3.75, 6.0), "x")})
    monkeypatch.setattr(prices, "configured", lambda: changed)
    code, args = _resume(tmp_path, "run-p", monkeypatch)
    assert code == 0
    assert args.origin_prices_sha == sha
    assert args.origin_prices.price(SONNET).rates.output == 10.0, "not today's $15"


# Proves a resume whose pinned table is missing is refused (exit 2) rather than run
# with other prices.
def test_a_resume_whose_pinned_table_is_gone_is_refused(tmp_path, monkeypatch, capsys):
    from tests.spending.test_spend_limits import _resume

    run = af.write(tmp_path / "runs" / "run-q", af.run_start(), events.PricesPinned(
        version="v", checked="c", sha256="0" * 64, path=prices.FILE_NAME,
        taken_from="config/prices.yaml today", models=[SONNET]), af.outcome("interrupted"))
    (run / "conversations").mkdir()
    code, args = _resume(tmp_path, "run-q", monkeypatch)
    assert code == 2 and args is None
    assert "not resuming with other prices" in capsys.readouterr().err


# Checks, in a child process with litellm's local cost map, that after use_prices
# the cost the SDK compares with a call's ceiling is the pinned one (cache reads
# and the long-context tier included; a router's model at the rates its client
# carries, never the direct provider's) and model capabilities are unchanged or as
# the catalogue documents.
def test_the_sdk_s_own_call_cost_comes_from_the_pinned_table(tmp_path):
    import os
    import subprocess
    import sys

    from harness.runtime.run_env import subprocess_env

    code = """
import json, litellm
from harness import providers
from harness.catalog.enforcement import model_info
from tests.support.probes import model_capabilities
from harness.record import prices
from harness.agents.roles import client_costs, use_prices
from litellm.types.utils import CostPerToken, Usage
snap = prices.snapshot_for(prices.configured().models)
# The name the model client is given: Kimi's models are called through the
# OpenAI client (openai/kimi-k3), the name litellm must price and describe.
name = {m: providers.client_model(m) for m in snap.models}
native = {m: name[m] == m for m in snap.models}
caps = {m: (litellm.supports_vision(m), litellm.supports_function_calling(m)) for m in snap.models}
before = litellm.cost_per_token(model="anthropic/claude-opus-5", prompt_tokens=1000, completion_tokens=0)
left = use_prices(snap)
out = {"before_opus": sum(before), "left": left, "rows": []}
for m, p in snap.models.items():
    # A router's model is priced by the rates its client is built with (client_costs),
    # from usage as Chat Completions reports it (cache reads inside prompt_tokens).
    own = client_costs(m)
    if own:
        usage = Usage(prompt_tokens=300000, completion_tokens=1000, total_tokens=301000,
                      prompt_tokens_details={"cached_tokens": 200000})
        a, b = litellm.cost_per_token(model=name[m], prompt_tokens=300000, completion_tokens=1000,
                                      usage_object=usage, custom_cost_per_token=CostPerToken(**own))
    else:
        a, b = litellm.cost_per_token(model=name[m], prompt_tokens=300000, completion_tokens=1000,
                                      cache_read_input_tokens=200000)
    after = (litellm.supports_vision(name[m]), litellm.supports_function_calling(name[m]))
    # A model litellm knows keeps the capabilities it read; one it does not
    # gets the ones the catalogue records from the provider's documentation.
    # (A model the catalogue records from the provider's documentation gets
    # those, whether litellm knows it or not: GPT-6, which litellm does not.)
    documented = bool(model_info(m)) and model_info(m).get("source") != "litellm"
    want = caps[m] if native[m] and not documented else (
        "vision" in model_capabilities(m), "tool_calls" in model_capabilities(m))
    out["rows"].append([m, a + b, p.cost(prices.Usage(prompt=300000, output=1000, cache_read=200000)),
                        tuple(after) == tuple(want)])
print(json.dumps(out))
"""
    env = subprocess_env(base={**os.environ, "LITELLM_LOCAL_MODEL_COST_MAP": "True",
                               "OPENHANDS_SUPPRESS_BANNER": "1"})
    done = subprocess.run([sys.executable, "-c", code], cwd=ROOT, env=env, capture_output=True,
                          text=True, timeout=300, check=True)
    out = json.loads(done.stdout.strip().splitlines()[-1])
    assert out["before_opus"] == 0.0, "the installed table has no price for claude-opus-5"
    assert out["left"] == []
    for model, got, want, same in out["rows"]:
        assert got == pytest.approx(want), model
        assert same, f"{model}'s capabilities changed"


# ------------------------------------------------------------------ time

# Checks that a deadline counts the time the runs it continues already used.
def test_the_deadline_continues_the_time_already_used():
    t = [100.0]
    d = Deadline(3600, clock=lambda: t[0], used=3000)
    assert d.elapsed() == 3000 and not d.expired()
    t[0] += 601
    assert d.expired() and "3000s of it in the runs this one continues" in d.detail()


# Writes a run record with a deadline, used time, an outcome and its active
# seconds, ready to resume.
# Returns: the run folder.
def _timed_run(tmp_path, name, status, *, used=0.0, seconds=3600.0, active=1000.0):
    run = af.write(tmp_path / "runs" / name,
                   af.run_start(deadline_seconds=seconds, deadline_used_seconds=used),
                   af.outcome(status),
                   events.RunEnd(spend=af.spend(), active_seconds=active))
    (run / "conversations").mkdir()
    return run


# Checks that a resume passes the deadline and the time its origins used.
def test_a_resume_starts_with_the_time_its_origins_used(tmp_path, monkeypatch):
    from tests.spending.test_spend_limits import _resume

    _timed_run(tmp_path, "run-t", "interrupted", used=500.0, active=1000.0)
    code, args = _resume(tmp_path, "run-t", monkeypatch)
    assert code == 0
    assert args.prior_time == {"seconds": 3600.0, "used": 1500.0}


# Checks that a run that ran out of time resumes only with --extend-minutes, and
# the extension is added and recorded as given on the command line.
def test_a_run_out_of_time_resumes_only_with_more_time_recorded(tmp_path, monkeypatch, capsys):
    from tests.spending.test_spend_limits import _resume

    _timed_run(tmp_path, "run-d", "escalated_deadline", active=3600.0)
    code, args = _resume(tmp_path, "run-d", monkeypatch)
    assert code == 2 and args is None
    assert "--extend-minutes" in capsys.readouterr().err
    monkeypatch.setattr("sys.argv", ["harness"])
    from harness import cli
    from harness.config import load_config

    config = load_config(ROOT / "config/pipeline.yaml").model_copy(
        update={"runs_root": tmp_path / "runs"})
    seen = {}
    monkeypatch.setattr(cli, "_config_for", lambda _a: config)
    monkeypatch.setattr(cli, "cmd_run", lambda a: seen.setdefault("args", a) and 0)
    monkeypatch.setattr(cli, "SANDBOXED_COMMANDS", frozenset())
    assert cli.main(["resume", "run-d", "--extend-minutes", "30"]) == 0
    timing = seen["args"].prior_time
    assert timing["seconds"] == 3600.0 + 1800.0 and timing["used"] == 3600.0
    assert timing["extension"] == {"seconds": 1800.0, "by": "the command line"}


# ------------------------------------------------------------------ a real interruption

# Checks a sandboxed run killed with SIGKILL while a builder's call is open: no
# call_charged or run_end is written, the call is counted from the proxy's record
# (nothing sent, so 0), shown on the run page once the run reads as gone, and
# carried into what a resume would start from.
@pytest.mark.slow
def test_a_run_killed_mid_call_leaves_the_call_visible_and_counted(journey, monkeypatch):
    import signal
    import time

    from harness.cli import _spent_by
    from harness.decide import spec_session
    from harness.github import auth
    from harness.record import operations
    from harness.record.jsonl import read_jsonl
    from harness.ui import reader
    from tests.support import standin

    st = journey["state"]
    auth.save_token(standin.TOKEN)
    assert st.github_select(standin.FULL)["ok"]
    _, s = st.open_conversation("Pagination drops the last partial page. An empty list has no pages.",
                                "trial", "req-kill")
    sid = s["session_id"]
    for _ in range(600):
        v = st.session_view(spec_session.load(st.tickets_root, sid))
        if not v["in_flight"] and v["turns"] and v["turns"][-1]["who"] != "human":
            break
        time.sleep(0.5)
    assert v["status"] == "ready", v["turns"]
    journey["hold"].parent.mkdir(parents=True, exist_ok=True)
    journey["hold"].write_text("hold the builders")
    params = st.setup(stack=list(stack.DEFAULT))["parameters"]
    # Every saved profile on an API key: the allowance approved, as the setup
    # page asks before Start; the run allowance within the trial's ceiling.
    params.update(allowance_approved=True, run_usd=6.0)
    checked = st.workflow_check(parameters=params, mode="trial", version=4)
    assert checked["ok"], [(p["path"], p["message"]) for p in checked["problems"]]
    run = st.start_run(ticket_path=Path(v["ticket_path"]).name, mode="trial",
                       workflow=checked["definition"], request_id="req-kill-run")
    run_dir = st.runs_root / run["run_id"]
    try:
        builder = None
        for _ in range(600):
            log = read_jsonl(run_dir / "audit.jsonl") if (run_dir / "audit.jsonl").exists() else []
            builder = next((e for e in log if e.get("event") == "call_dispatched"
                            and e.get("role") == "builder"), None)
            if builder is not None:
                break
            time.sleep(0.5)
        assert builder is not None, "a builder's call was dispatched"
        from tests.support import testroot

        assert testroot.signal_child(st.started[run["run_id"]].process, signal.SIGKILL)
        st.started[run["run_id"]].process.wait(timeout=30)
    finally:
        journey["hold"].unlink(missing_ok=True)
    log = read_jsonl(run_dir / "audit.jsonl")
    assert not any(e.get("event") == "call_charged" and e["call_id"] == builder["call_id"] for e in log)
    assert not any(e.get("event") == "run_end" for e in log), "killed: no ending was written"
    [open_call] = [c for c in calls.unresolved(run_dir) if c["call_id"] == builder["call_id"]]
    assert (open_call["counted_usd"], open_call["estimated"]) == (0.0, False)
    assert open_call["basis"] == "the proxy recorded no request for it"
    # Once its heartbeat is stale the run reads as gone, and the page counts the call.
    monkeypatch.setattr(operations, "LOST_AFTER_SECONDS", 0.5)
    time.sleep(1.5)
    lv = reader.live_view(run_dir)
    assert not lv["running"]
    assert builder["call_id"] in {c["call_id"] for c in lv["spend"]["unresolved"]}
    # A resume starts from it: the open call is carried, at what it cost.
    prior = _spent_by(run_dir, log)
    assert prior["unresolved"][builder["call_id"]] == pytest.approx(0.0)
