# tests/providers/test_proxy_streaming.py
# Purpose: Checks a streamed answer through the egress proxy: delivery as sent,
#   accounting equal to the unstreamed answer, and broken streams.
# Used by: pytest (scripts/run_tests.py collects it).
#
# Everything is the real proxy and the real ledger, forwarding to a local
# stand-in that streams in the providers' documented shapes
# (tests/support/stream_standin.py, tests/support/kimi_standin.py). Nothing is
# called or billed. Checked: the answer reaches the client while the provider
# is still sending it (not buffered and replayed); it reaches the client byte
# for byte as sent; it is reserved before it is sent and costs, on the record
# and on the ledger, exactly what the same answer costs unstreamed; a Chat
# Completions stream is asked for its usage; a stream cut off before its usage
# arrived stays counted at its reservation, never at $0; a Kimi Code stream is
# one request on the membership and no dollars; an error answer to a stream
# request is classified as any error answer is.

from __future__ import annotations

import json
import threading
import urllib.error
import urllib.request

import pytest

from harness.record import prices
from harness.record.budget import Ledger
from harness.runtime import proxy as proxy_mod
from harness.subscription import classify
from tests.support import kimi_standin, stream_standin

# The dormant path the provider rules keep Haskap from using, exercised
# against stand-ins only (docs/models/providers-policy.md).
from tests.support.policy_lift import lift_kimi_key  # noqa: F401

SONNET = "anthropic/claude-sonnet-5"
TERRA = "openai/gpt-5.6-terra"
MODEL = {"anthropic": SONNET, "openai": TERRA}
ROUTES = {
    # adapter: (the path the client posts to, the model, the key's name)
    "anthropic": ("/v1/messages", "claude-sonnet-5", "ANTHROPIC_API_KEY"),
    "openai": ("/chat/completions", "gpt-5.6-terra", "OPENAI_API_KEY"),
}


# Provides the streaming stand-in as the Anthropic and OpenAI upstreams; shuts
# it down afterwards. Function scope.
@pytest.fixture
def upstream(monkeypatch):
    srv = stream_standin.start()
    monkeypatch.setitem(proxy_mod.UPSTREAM, "anthropic", srv.base)
    monkeypatch.setitem(proxy_mod.UPSTREAM, "openai", srv.base + "/v1")
    yield srv
    srv.shutdown()
    srv.server_close()


# Returns a ledger with $5 ceilings priced for the Sonnet and Terra models.
def _ledger() -> Ledger:
    led = Ledger(run_usd_ceiling=5.0, stage_usd_ceilings={},
                 envelope_usd=5.0)
    led.prices = prices.snapshot_for([SONNET, TERRA])
    return led


# Starts a proxy for run `name` with dummy Anthropic and OpenAI keys and the
# Kimi Code stand-in key, logging under tmp_path; returns it.
def _proxy(tmp_path, led, name="run-s"):
    return proxy_mod.Proxy({"ANTHROPIC_API_KEY": "sk-ant-k", "OPENAI_API_KEY": "sk-k",
                            "KIMI_CODE_API_KEY": kimi_standin.CODE_KEY},
                           log_path=tmp_path / name / "proxy.jsonl", run_id=name,
                           ledger=led).start()


# Posts `body` and reads the answer as it arrives; returns (status, bytes,
# content type). `on_first` is called once the first complete event is in.
def _request(base: str, path: str, token: str, body: dict, *, on_first=None):
    req = urllib.request.Request(base + path, data=json.dumps(body).encode(), method="POST",
                                 headers={"Content-Type": "application/json",
                                          "x-api-key": token,
                                          "Authorization": f"Bearer {token}"})
    try:
        resp = urllib.request.urlopen(req, timeout=20)
    except urllib.error.HTTPError as exc:
        return exc.code, exc.read(), exc.headers.get("Content-Type")
    got = b""
    with resp:
        while True:
            data = resp.read1(65536)
            if not data:
                break
            got += data
            if on_first is not None and b"\n\n" in got:
                on_first()
                on_first = None
    return resp.status, got, resp.headers.get("Content-Type")


# Returns the run's proxy log rows.
def _rows(tmp_path, name="run-s") -> list[dict]:
    return [json.loads(x) for x in (tmp_path / name / "proxy.jsonl").read_text().splitlines()]


# Returns a request body for the adapter's model, streamed or not, with
# `extra` fields.
def _body(adapter: str, stream: bool, **extra) -> dict:
    _, model, _ = ROUTES[adapter]
    return {"model": model, "max_tokens": 4000, "stream": stream,
            "messages": [{"role": "user", "content": "Which file paginates?"}], **extra}


# The stand-in holds its last event until the client has the first, so a
# proxy that buffered the whole answer would never deliver: the client gets an
# event stream, the gate opens, and the bytes are exactly those sent.
@pytest.mark.parametrize("adapter", sorted(ROUTES))
def test_the_answer_reaches_the_client_while_the_provider_is_still_sending(
        adapter, upstream, tmp_path):
    upstream.delay = 0.05
    upstream.gate = threading.Event()
    led = _ledger()
    led.admit(call_id="call-1", stage="spec", role="spec", model=MODEL[adapter])
    p = _proxy(tmp_path, led)
    try:
        token, _ = p.state.mint(role="spec", call_id="call-1", adapter=adapter)
        status, got, ctype = _request(p.base_url, ROUTES[adapter][0], token,
                                      _body(adapter, True), on_first=upstream.gate.set)
    finally:
        p.stop()
    assert status == 200 and ctype.startswith("text/event-stream")
    assert upstream.gate_opened is True, "the client had nothing until the provider finished"
    assert got == b"".join(upstream.sent), "the stream was not passed on as the provider sent it"


# Streamed and unstreamed, the same answer (with a tool call and reasoning)
# gives the same record fields, usage, cost and ledger account, with the
# reservation at the request's own worst case.
@pytest.mark.parametrize("adapter", sorted(ROUTES))
def test_a_streamed_answer_costs_what_the_same_answer_costs_whole(adapter, upstream, tmp_path):
    upstream.tool = ("finish", {"reply": "Which file?", "ready": False})
    upstream.reasoning = "The person has not said which module."
    rows, owed = {}, {}
    for stream in (False, True):
        name = "run-streamed" if stream else "run-whole"
        led = _ledger()
        led.admit(call_id="call-1", stage="spec", role="spec", model=MODEL[adapter])
        p = _proxy(tmp_path, led, name)
        try:
            token, _ = p.state.mint(role="spec", call_id="call-1", adapter=adapter)
            status, got, _ = _request(p.base_url, ROUTES[adapter][0], token,
                                      _body(adapter, stream))
        finally:
            p.stop()
        assert status == 200 and got
        [rows[stream]] = _rows(tmp_path, name)
        owed[stream] = (led.outstanding["call-1"], dict(led.inflight))
    whole, streamed = rows[False], rows[True]
    assert set(whole) == set(streamed)
    for field in ("status", "tokens", "usage", "calculated_usd", "model", "answered_model",
                  "truncated", "usage_unknown", "exceeded", "billing", "forwarded_output",
                  "failure", "reason"):
        assert streamed[field] == whole[field], field
    # Reserved alike, at the request's own worst case (the bodies differ by
    # the stream flag, so the bounds differ by as much).
    assert streamed["reserved_usd"] == pytest.approx(whole["reserved_usd"], rel=0.01)
    assert streamed["calculated_usd"] > 0 and not streamed["usage_unknown"]
    assert streamed["usage"]["output"] == (90 if adapter == "anthropic" else 70)
    assert owed[True] == owed[False] and owed[True][1] == {}, "the ledger saw the same cost"
    assert owed[True][0] == pytest.approx(streamed["calculated_usd"], abs=1e-6)


# A streamed Chat Completions request is sent with stream_options include_usage
# true (other options kept); an unstreamed one is not changed.
def test_a_chat_completions_stream_is_asked_for_its_usage(upstream, tmp_path):
    led = _ledger()
    led.admit(call_id="call-1", stage="spec", role="spec", model=TERRA)
    p = _proxy(tmp_path, led)
    try:
        token, _ = p.state.mint(role="spec", call_id="call-1", adapter="openai")
        _request(p.base_url, "/chat/completions", token, _body("openai", True))
        _request(p.base_url, "/chat/completions", token,
                 _body("openai", True, stream_options={"include_usage": False, "x": 1}))
        _request(p.base_url, "/chat/completions", token, _body("openai", False))
    finally:
        p.stop()
    sent = [s["body"] for s in upstream.seen]
    assert sent[0]["stream_options"] == {"include_usage": True}
    assert sent[1]["stream_options"] == {"include_usage": True, "x": 1}
    assert "stream_options" not in sent[2], "an unstreamed request is not changed"
    assert all(r["usage"] for r in _rows(tmp_path))


# A stream cut off before its usage is charged its reservation, never $0: what
# arrived is passed on, then an error event, and the record says
# stream_unfinished with unknown usage.
@pytest.mark.parametrize("adapter", sorted(ROUTES))
def test_a_stream_cut_off_before_its_usage_stays_counted_at_its_reservation(
        adapter, upstream, tmp_path):
    upstream.cut_after = 4
    led = _ledger()
    led.admit(call_id="call-1", stage="spec", role="spec", model=MODEL[adapter])
    p = _proxy(tmp_path, led)
    try:
        token, _ = p.state.mint(role="spec", call_id="call-1", adapter=adapter)
        status, got, _ = _request(p.base_url, ROUTES[adapter][0], token, _body(adapter, True))
    finally:
        p.stop()
    events = got.split(b"\n\n")[:-1]
    assert status == 200 and b"".join(e + b"\n\n" for e in events[:4]) == b"".join(
        upstream.sent), "what did arrive was passed on"
    # Then an error event the client raises on: the answer is not whole.
    [end] = events[4:]
    error = json.loads(end.split(b"data: ", 1)[1])["error"]
    assert error["message"]
    if adapter == "anthropic":
        assert end.startswith(b"event: error\n") and error["type"] == "api_error"
    [row] = _rows(tmp_path)
    assert row["usage_unknown"] is True and row["calculated_usd"] is None
    assert row["usage"] == {} and row["failure"]["code"] == "stream_unfinished"
    assert row["reserved_usd"] > 0
    assert led.outstanding["call-1"] == pytest.approx(row["reserved_usd"], abs=1e-6)
    assert led.inflight == {}


# An Anthropic overload error event inside a stream that had begun ends it at
# its reservation, with the reason recorded.
def test_an_anthropic_error_event_ends_the_stream_at_its_reservation(upstream, tmp_path):
    upstream.cut_after = 3
    real = upstream.anthropic

    # Stand-in Anthropic stream with an overloaded_error event after two events.
    def overloaded(body):
        events, whole = real(body)
        err = stream_standin._sse({"type": "error", "error": {
            "type": "overloaded_error", "message": "Overloaded"}}, "error")
        return [*events[:2], err, *events[2:]], whole

    upstream.anthropic = overloaded
    led = _ledger()
    led.admit(call_id="call-1", stage="spec", role="spec", model=SONNET)
    p = _proxy(tmp_path, led)
    try:
        token, _ = p.state.mint(role="spec", call_id="call-1", adapter="anthropic")
        _request(p.base_url, "/v1/messages", token, _body("anthropic", True))
    finally:
        p.stop()
    [row] = _rows(tmp_path)
    assert row["usage_unknown"] is True and "Overloaded" in row["reason"]
    assert led.outstanding["call-1"] == pytest.approx(row["reserved_usd"], abs=1e-6)


# wire.StreamTally yields whole events in order however the bytes are cut,
# with CRLF line ends, and reads a Responses stream's usage from its terminal
# event only.
def test_the_tally_reads_events_however_the_bytes_arrive():
    from harness.providers import wire

    completed = {"type": "response.completed", "response": {
        "id": "resp_1", "model": "gpt-5.6-terra", "status": "completed",
        "usage": {"input_tokens": 500, "input_tokens_details": {"cached_tokens": 100},
                  "output_tokens": 40, "total_tokens": 540}}}
    raw = ("event: response.created\r\ndata: "
           + json.dumps({"type": "response.created",
                         "response": {"id": "resp_1", "model": "gpt-5.6-terra"}})
           + "\r\n\r\ndata: " + json.dumps({"type": "response.output_text.delta", "delta": "Hi"})
           + "\r\n\r\nevent: response.completed\r\ndata: " + json.dumps(completed)
           + "\r\n\r\n").encode()
    for size in (1, 7, len(raw)):
        tally = wire.StreamTally(wire.OPENAI_RESPONSES)
        events = [e for i in range(0, len(raw), size) for e in tally.feed(raw[i:i + size])]
        assert b"".join(events) + tally.rest() == raw and len(events) == 3
        doc = tally.answer()
        assert wire.usage(wire.OPENAI_RESPONSES, doc) == wire.Counts(prompt=500, cache_read=100,
                                                                     output=40)
        assert wire.answered_model(doc) == "gpt-5.6-terra" and wire.total_tokens(doc) == 540
    cut = wire.StreamTally(wire.OPENAI_RESPONSES)
    cut.feed(raw[:raw.index(b"event: response.completed")])
    assert "usage" not in cut.answer(), "no usage until the terminal event"


# Provides the Kimi stand-in as the Kimi Code upstream; shuts it down
# afterwards. Function scope.
@pytest.fixture
def kimi(monkeypatch):
    srv = kimi_standin.start()
    monkeypatch.setitem(proxy_mod.UPSTREAM, "kimi-code", srv.base + "/coding/v1")
    yield srv
    srv.shutdown()


# A Kimi Code stream is one request on the membership, billed as subscription
# with no dollars, its usage read and include_usage asked for.
def test_a_kimi_code_stream_is_one_request_on_the_membership(kimi, tmp_path):
    kimi.replies = [{"content": "Which file holds the pagination code?"}]
    led = _ledger()
    p = _proxy(tmp_path, led)
    try:
        token, _ = p.state.mint(role="spec", call_id="call-k", adapter="kimi-code")
        status, got, _ = _request(p.base_url, "/chat/completions", token,
                                  {"model": "kimi-for-coding", "stream": True,
                                   "messages": [{"role": "user", "content": "hi"}]})
        requests = p.state.subscription_requests("call-k")
    finally:
        p.stop()
    assert status == 200 and b"Which fi" in got and got.rstrip().endswith(b"[DONE]")
    assert requests == 1
    [row] = _rows(tmp_path)
    assert row["billing"] == "subscription" and row["calculated_usd"] is None
    assert row["usage"] == {"prompt": 900, "cache_read": 0, "cache_write": 0, "output": 60}
    assert row["tokens"] == 960 and row["usage_unknown"] is False
    assert led.usd == 0.0 and dict(led.outstanding) == {}
    sent = [s["body"] for s in kimi.seen if s["method"] == "POST"]
    assert sent[0]["stream_options"] == {"include_usage": True}


# An error answer to a Kimi Code stream request (the 5-hour limit) comes back
# as JSON with 403 and is classified as exhausted, as any error answer is.
def test_an_error_answer_to_a_stream_request_is_classified_as_before(kimi, tmp_path):
    kimi.code_mode = "5h"
    p = _proxy(tmp_path, _ledger())
    try:
        token, _ = p.state.mint(role="spec", call_id="call-k", adapter="kimi-code")
        status, got, ctype = _request(p.base_url, "/chat/completions", token,
                                      {"model": "kimi-for-coding", "stream": True,
                                       "messages": [{"role": "user", "content": "hi"}]})
        failure = p.state.failure_for("call-k")
    finally:
        p.stop()
    assert status == 403 and ctype == "application/json" and b"5-hour" in got
    assert failure is not None and failure.kind == classify.EXHAUSTED
    [row] = _rows(tmp_path)
    assert row["failure"]["kind"] == classify.EXHAUSTED and row["status"] == 403


# Returns the data of each event the client got, in order ("[DONE]" as is);
# raises when a data line is not JSON.
def _events(got: bytes) -> list[dict]:
    out = []
    for raw in got.split(b"\n\n"):
        data = b"\n".join(ln[5:].strip() for ln in raw.splitlines() if ln.startswith(b"data:"))
        if data:
            out.append("[DONE]" if data == b"[DONE]" else json.loads(data))
    return out


# Only a stream that reaches its protocol's documented end (Anthropic
# message_stop; Chat Completions a finish_reason) reaches the client whole.
# One cut off before it, with an undocumented event in its place, or with a
# data line that is not JSON ends in one error event its client raises on,
# and nothing unreadable is passed on; a sound stream, or one with an extra
# undocumented event, passes unchanged. The ledger holds the usage when it
# arrived, else the reservation.
@pytest.mark.parametrize("adapter", sorted(ROUTES))
@pytest.mark.parametrize("fault", [None, "unknown_extra", "cut_last", "unknown_end",
                                   "garbage_end", "garbage"])
def test_only_a_stream_that_reaches_its_documented_end_reaches_the_client_whole(
        adapter, fault, upstream, tmp_path):
    upstream.tool = ("finish", {"reply": "Which file?", "ready": False})
    upstream.faults = [fault]
    led = _ledger()
    led.admit(call_id="call-1", stage="spec", role="spec", model=MODEL[adapter])
    p = _proxy(tmp_path, led)
    try:
        token, _ = p.state.mint(role="spec", call_id="call-1", adapter=adapter)
        status, got, _ = _request(p.base_url, ROUTES[adapter][0], token, _body(adapter, True))
    finally:
        p.stop()
    assert status == 200
    events = _events(got)  # raises if anything not JSON reached the client
    errors = [e for e in events if isinstance(e, dict) and e.get("error")]
    [row] = _rows(tmp_path)
    if fault in (None, "unknown_extra"):
        assert got == b"".join(upstream.sent) and errors == []
        assert row["failure"] is None and row["usage_unknown"] is False
        return
    assert len(errors) == 1 and events[-1] is errors[0], "the stream ends in one error"
    if adapter == "anthropic":
        assert errors[0]["type"] == "error" and errors[0]["error"]["type"] == "api_error"
        assert not any(isinstance(e, dict) and e.get("type") == "message_stop" for e in events)
    else:
        assert not any(isinstance(e, dict) and any(
            c.get("finish_reason") for c in e.get("choices") or []) for e in events)
    assert row["failure"]["kind"] == classify.OUTAGE
    assert row["failure"]["code"] == ("stream_garbled" if fault in ("garbage", "garbage_end")
                                      else "stream_unfinished")
    usage_arrived = fault == "garbage"
    assert row["usage_unknown"] is not usage_arrived
    owed = row["calculated_usd"] if usage_arrived else row["reserved_usd"]
    assert owed > 0 and led.outstanding["call-1"] == pytest.approx(owed, abs=1e-6)
    assert led.inflight == {}
    # What the proxy holds for the call is a failure its client may retry past.
    assert p.state.ended_failure("call-1").code == row["failure"]["code"]


# A Responses stream without its terminal event (response.completed), or with
# an event that is not JSON, ends in one error event; a sound one ends with
# response.completed.
@pytest.mark.parametrize("fault", [None, "cut", "garbage"])
def test_a_responses_stream_without_its_terminal_event_ends_in_an_error(
        fault, tmp_path, monkeypatch):
    from tests.support.standin_responses import Responses

    srv = Responses(lambda body, n: {"text": "ok", **({"fault": fault} if fault else {})})
    monkeypatch.setitem(proxy_mod.UPSTREAM, "openai", srv.base_url)
    led = _ledger()
    led.admit(call_id="call-1", stage="spec", role="spec", model=TERRA)
    p = _proxy(tmp_path, led)
    try:
        token, _ = p.state.mint(role="spec", call_id="call-1", adapter="openai")
        status, got, _ = _request(p.base_url, "/responses", token, {
            "model": "gpt-5.6-terra", "stream": True, "max_output_tokens": 4000,
            "input": "Which file paginates?"})
    finally:
        p.stop()
        srv.close()
    assert status == 200
    events = _events(got)
    errors = [e for e in events if e.get("error")]
    kinds = [e.get("type") for e in events]
    if fault is None:
        assert errors == [] and kinds[-1] == "response.completed"
        return
    assert len(errors) == 1 and events[-1] is errors[0] and errors[0]["type"] == "error"
    [row] = _rows(tmp_path)
    assert row["failure"]["code"] == ("stream_garbled" if fault == "garbage"
                                      else "stream_unfinished")
