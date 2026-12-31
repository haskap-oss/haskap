# tests/providers/test_realtime.py
# Purpose: Checks OpenAI's Realtime API through Haskap's proxy (harness.runtime.realtime, the
#   proxy's _realtime): a websocket session on an OpenAI grant, opened to OpenAI with the key
#   (never the grant); a response the client asks for given an output limit within the bound,
#   reserved at its worst case before it runs and charged from its response.done usage, each
#   recorded; a response the spending limit cannot cover not started, the client told why; the
#   session refused unsent without the key or for a model with no pinned price; responses at once
#   held under the day's cap on keys; and the in-jail interception's request for a websocket kept
#   open for it.
# Used by: pytest (scripts/run_tests.py collects it).
#
# Nothing is called or billed: OpenAI is a stand-in websocket on loopback.

from __future__ import annotations

import contextlib
import json
import socket
import threading
import time

import pytest

from harness.record.budget import Ledger
from harness.runtime import realtime as rt

KEY = "sk-standin-openai-realtime-never-real-00"
USAGE = {"total_tokens": 1300, "input_tokens": 300, "output_tokens": 1000,
         "input_token_details": {"text_tokens": 300, "audio_tokens": 0, "cached_tokens": 0},
         "output_token_details": {"text_tokens": 40, "audio_tokens": 960}}


def test_framing_prices_and_the_meter():
    import io

    for n in (5, 300, 70000):
        data = bytes(range(256)) * (n // 256) + b"x" * (n % 256)
        fin, op, got = rt.read_frame(io.BytesIO(rt.frame(rt.TEXT, data, mask=True)))
        assert (fin, op, got) == (True, rt.TEXT, data)
    assert rt.accept_key("dGhlIHNhbXBsZSBub25jZQ==") == "s3pPLMBiTxaQ9kYGzzhZRbK+xOo="
    price = rt.price_of("gpt-realtime-2.1-mini-2026-10-01")
    assert price["audio_output"] == pytest.approx(20.0 / 1e6)
    assert rt.price_of("gpt-9-realtime") is None
    want = (300 * 0.60 + 40 * 2.40 + 960 * 20.00) / 1e6
    assert rt.cost(price, USAGE) == pytest.approx(want)
    m = rt.Meter("gpt-realtime-2.1-mini", price)
    m.client({"type": "conversation.item.create", "item": {"type": "message", "role": "user",
              "content": [{"type": "input_text", "text": "x" * 100}]}})
    doc = {"type": "response.create", "response": {"max_output_tokens": 99999}}
    assert m.client(doc) == 4096 and doc["response"]["max_output_tokens"] == 4096
    assert m.worst(4096) == pytest.approx((100 + 256) * 10.0 / 1e6 + 4096 * 20.0 / 1e6)


class _OpenAI:
    """A Realtime stand-in: answers response.create with created, a delta and done."""

    def __init__(self):
        self.seen = []
        self.srv = socket.socket()
        self.srv.bind(("127.0.0.1", 0))
        self.srv.listen(4)
        self.port = self.srv.getsockname()[1]
        threading.Thread(target=self._serve, daemon=True).start()

    def _serve(self):
        while True:
            try:
                conn, _ = self.srv.accept()
            except OSError:
                return
            threading.Thread(target=self._one, args=(conn,), daemon=True).start()

    def _one(self, conn):
        f = conn.makefile("rb")
        head = []
        while True:
            ln = f.readline().decode("latin-1").strip()
            if not ln:
                break
            head.append(ln)
        fields = {k.strip().lower(): v.strip() for k, _, v in (h.partition(":") for h in head[1:])}
        self.seen.append(("handshake", head[0], fields.get("authorization")))
        conn.sendall(("HTTP/1.1 101 Switching Protocols\r\nUpgrade: websocket\r\n"
                      "Connection: Upgrade\r\nSec-WebSocket-Accept: "
                      f"{rt.accept_key(fields['sec-websocket-key'])}\r\n\r\n").encode())
        conn.sendall(rt.frame(rt.TEXT, json.dumps({"type": "session.created"}).encode(), False))
        try:
            while True:
                op, data = rt.read_message(f)
                if op == rt.CLOSE:
                    conn.sendall(rt.frame(rt.CLOSE, data, False))
                    break
                ev = json.loads(data)
                self.seen.append(("event", ev))
                if ev.get("type") == "response.create":
                    for out in ({"type": "response.created", "response": {"id": "resp_1"}},
                                {"type": "response.output_audio.delta", "delta": "AAAA"},
                                {"type": "response.done", "response": {
                                    "id": "resp_1", "status": "completed", "usage": USAGE}}):
                        conn.sendall(rt.frame(rt.TEXT, json.dumps(out).encode(), False))
        except (EOFError, OSError):
            pass
        conn.close()

    def close(self):
        self.srv.close()


def _world(monkeypatch, tmp_path, up, *, keys=None, usd=5.0):
    from harness.runtime import proxy as proxy_mod

    monkeypatch.setitem(proxy_mod.UPSTREAM, "openai", f"http://127.0.0.1:{up.port}/v1")
    led = Ledger(run_usd_ceiling=usd, stage_usd_ceilings={}, envelope_usd=usd)
    led.admit(call_id="call-r", stage="build", role="entry", model="anthropic/claude-sonnet-5")
    p = proxy_mod.Proxy(keys if keys is not None else {"OPENAI_API_KEY": KEY},
                        log_path=tmp_path / "proxy.jsonl", run_id="run-r", ledger=led).start()
    token, _ = p.state.mint(role="entry:ppt-master", entry_id="ppt-master", call_id="call-r",
                            adapter="openai")
    return p, led, token


# Opens a websocket to the proxy as the intercepted client does. Returns: (socket, file, the
#   status line).
def _open(base, token, model="gpt-realtime-2.1-mini"):
    host, port = base.removeprefix("http://").split(":")
    s = socket.create_connection((host, int(port)), timeout=20)
    s.sendall((f"GET /realtime?model={model} HTTP/1.1\r\nHost: 127.0.0.1\r\n"
               f"Authorization: Bearer {token}\r\nUpgrade: websocket\r\nConnection: Upgrade\r\n"
               "Sec-WebSocket-Key: dGhlIHNhbXBsZSBub25jZQ==\r\nSec-WebSocket-Version: 13\r\n"
               "\r\n").encode())
    f = s.makefile("rb")
    status = f.readline().decode()
    while f.readline() not in (b"\r\n", b""):
        pass
    return s, f, status


def _send(s, doc):
    s.sendall(rt.frame(rt.TEXT, json.dumps(doc).encode(), mask=True))


def _until(f, kind):
    while True:
        _op, data = rt.read_message(f)
        ev = json.loads(data)
        if ev.get("type") == kind:
            return ev


def test_a_session_is_metered_response_by_response(tmp_path, monkeypatch):
    up = _OpenAI()
    p, led, token = _world(monkeypatch, tmp_path, up)
    try:
        s, f, status = _open(p.base_url, token)
        assert status.startswith("HTTP/1.1 101"), status
        assert _until(f, "session.created")
        _send(s, {"type": "conversation.item.create", "item": {
            "type": "message", "role": "user",
            "content": [{"type": "input_text", "text": "Read this aloud."}]}})
        _send(s, {"type": "response.create", "response": {"output_modalities": ["audio"]}})
        done = _until(f, "response.done")
        assert done["response"]["usage"] == USAGE
        s.sendall(rt.frame(rt.CLOSE, b"\x03\xe8", mask=True))
        s.close()
        # The session ends with its last response recorded.
        for _ in range(100):
            if '"/realtime"' in (tmp_path / "proxy.jsonl").read_text(encoding="utf-8"):
                break
            threading.Event().wait(0.05)
    finally:
        p.stop()
        up.close()
    handshake = up.seen[0]
    assert handshake[1].startswith("GET /v1/realtime?model=gpt-realtime-2.1-mini")
    assert handshake[2] == "Bearer " + KEY
    asked = next(x[1] for x in up.seen if x[0] == "event" and x[1]["type"] == "response.create")
    assert asked["response"]["max_output_tokens"] == 4096
    rec = next(json.loads(x) for x in (tmp_path / "proxy.jsonl").read_text(encoding="utf-8").splitlines()
               if '"/realtime"' in x)
    want = rt.cost(rt.price_of("gpt-realtime-2.1-mini"), USAGE)
    assert rec["model"] == "openai/gpt-realtime-2.1-mini" and rec["status"] == 200
    assert rec["calculated_usd"] == pytest.approx(want) and rec["reserved_usd"] >= want
    assert led.outstanding["call-r"] == pytest.approx(want)


def test_a_response_the_limit_cannot_cover_is_not_started(tmp_path, monkeypatch):
    up = _OpenAI()
    p, _led, token = _world(monkeypatch, tmp_path, up, usd=0.25)
    try:
        s, f, status = _open(p.base_url, token, "gpt-realtime-2.1")
        assert status.startswith("HTTP/1.1 101")
        _send(s, {"type": "response.create"})
        err = _until(f, "error")
        f.close()
        s.close()
    finally:
        p.stop()
        up.close()
    assert "not started" in err["error"]["message"]
    assert not any(x[0] == "event" and x[1]["type"] == "response.create" for x in up.seen)


# Two asked for at once, each held at the most it can cost, where the day's cap on keys has room for one: the
# second is sent once the first cost what it cost. One that OpenAI starts by itself runs already and cannot
# wait: it is cancelled.
def test_responses_at_once_do_not_pass_the_days_cap(tmp_path, monkeypatch):
    from harness.runtime import key_spend_cap

    done, together = threading.Event(), []

    class Slow(_OpenAI):
        def _one(self, conn):
            f = conn.makefile("rb")
            fields = {k.lower(): v.strip() for k, _, v in (
                ln.decode().partition(":") for ln in iter(f.readline, b"\r\n"))}
            conn.sendall(("HTTP/1.1 101 Switching Protocols\r\nSec-WebSocket-Accept: "
                          f"{rt.accept_key(fields['sec-websocket-key'])}\r\n\r\n").encode())

            def say(kind, rid, **more):
                conn.sendall(rt.frame(rt.TEXT, json.dumps(
                    {"type": kind, "response": {"id": rid, **more}}).encode(), False))

            def answer(n):
                say("response.created", f"resp_{n}")
                if n == 1:
                    say("response.created", "resp_own")
                    done.wait(20)
                say("response.done", f"resp_{n}", status="completed", usage=USAGE)

            n = 0
            with contextlib.suppress(EOFError, OSError):
                while True:
                    ev = json.loads(rt.read_message(f)[1])
                    self.seen.append(ev["type"])
                    if ev["type"] == "response.create":
                        n += 1
                        together.append(not done.is_set())
                        threading.Thread(target=answer, args=(n,), daemon=True).start()

    up = Slow()
    p, _led, token = _world(monkeypatch, tmp_path, up)
    price = rt.price_of("gpt-realtime-2.1-mini")
    worst, before = rt.Meter("gpt-realtime-2.1-mini", price).worst(4096), key_spend_cap.spent()
    try:
        assert key_spend_cap.save(round(before + worst * 1.4 + 0.005, 2))["ok"]
        s, f, _status = _open(p.base_url, token)
        _send(s, {"type": "response.create"})
        _send(s, {"type": "response.create"})
        assert "cancelled" in _until(f, "error")["error"]["message"]
        time.sleep(0.6)
        assert together == [True]
        done.set()
        _until(f, "response.done")
        _until(f, "response.done")
        f.close()
        s.close()
        cost = rt.cost(price, USAGE)
        assert together == [True, False] and "response.cancel" in up.seen
        assert key_spend_cap.spent() == pytest.approx(before + cost * 2, abs=1e-5)
    finally:
        done.set()
        p.stop()
        up.close()
        key_spend_cap.save(None)


@pytest.mark.parametrize("case", ["no-key", "no-price", "not-openai"])
def test_a_session_that_cannot_be_paid_or_priced_is_refused(tmp_path, monkeypatch, case):
    up = _OpenAI()
    p, _led, token = _world(monkeypatch, tmp_path, up,
                            keys={"ANTHROPIC_API_KEY": "sk-ant-x" * 4} if case == "no-key"
                            else None)
    if case == "not-openai":
        token, _ = p.state.mint(role="entry:x", entry_id="x", call_id="call-r",
                                adapter="anthropic")
    try:
        _s, f, status = _open(p.base_url, token,
                              "gpt-9-realtime" if case == "no-price" else "gpt-realtime-2.1-mini")
        body = f.read()
    finally:
        p.stop()
        up.close()
    assert not status.startswith("HTTP/1.1 101") and up.seen == []
    words = json.loads(body)["error"]["message"]
    assert {"no-key": rt.CONNECT, "no-price": "no price is pinned",
            "not-openai": "OpenAI grant"}[case] in words


def test_the_interception_keeps_a_websocket_open():
    from harness.platform.linux import netjail_forward as nf

    lines = ["GET /v1/realtime?model=gpt-realtime-2.1-mini HTTP/1.1", "Host: api.openai.com",
             "Authorization: Bearer hx-old", "Upgrade: websocket", "Connection: Upgrade",
             "Sec-WebSocket-Key: abc", "Sec-WebSocket-Version: 13",
             "Sec-WebSocket-Extensions: permessage-deflate"]
    out = nf._to_proxy(lines, b"", {"strip": "/v1", "token": "hx-grant"}).decode()
    assert out.startswith("GET /realtime?model=gpt-realtime-2.1-mini HTTP/1.1")
    assert "Connection: Upgrade" in out and "Upgrade: websocket" in out
    assert "Connection: close" not in out and "permessage-deflate" not in out
    assert "Authorization: Bearer hx-grant" in out and "hx-old" not in out
    assert "Sec-WebSocket-Key: abc" in out
