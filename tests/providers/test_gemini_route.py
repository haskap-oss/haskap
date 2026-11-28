# tests/providers/test_gemini_route.py
# Purpose: Checks Haskap's Gemini route (harness.runtime.gemini, the proxy's _gemini): an
#   entry's own Gemini client's generateContent and streamGenerateContent requests on the run's
#   grant (whatever the run's own connection), paid by the Gemini API key sent as
#   x-goog-api-key; its output limit set to what the reservation covers; its usage priced from
#   the pinned prices (pictures and audio in, pictures out, thinking, the long-context tier);
#   its Google Search grounding counted against the run's search limit and charged per search;
#   streamed answers passed on as they arrive and metered from their last usage; refused unsent
#   for an entry that does not use Gemini, a model with no pinned price, or no Gemini key
#   (saying what to connect).
# Used by: pytest (scripts/run_tests.py collects it).
#
# Nothing is called or billed: Gemini is a stand-in on loopback.

from __future__ import annotations

import json
import threading
import urllib.error
import urllib.request
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer

import pytest

from harness.record import prices
from harness.record.budget import Ledger
from harness.runtime import gemini

KEY = "AIzaStandinKeyNeverReal000000000000000"
USAGE = {"promptTokenCount": 1200, "candidatesTokenCount": 300, "thoughtsTokenCount": 100,
         "cachedContentTokenCount": 200,
         "promptTokensDetails": [{"modality": "TEXT", "tokenCount": 1000},
                                 {"modality": "IMAGE", "tokenCount": 200}]}


def test_a_request_is_read_and_bounded():
    body = json.dumps({
        "contents": [{"role": "user", "parts": [
            {"text": "x" * 100}, {"inlineData": {"mimeType": "image/png", "data": "iV"}},
            {"inlineData": {"mimeType": "audio/wav", "data": "UklG"}}]}],
        "tools": [{"googleSearch": {}}],
        "generationConfig": {"maxOutputTokens": 512}}).encode()
    req = gemini.read("gemini-3-flash-preview", body)
    assert (req.images, req.audio_parts, req.max_output, req.grounded) == (1, 1, 512, True)
    price = gemini.price_of("gemini-3-flash-preview")
    tokens, rate_in, rate_out, search, n = gemini.bounds(price, req)
    assert tokens >= 100 + 2 * gemini.extras()["max_tokens_per_image"]
    assert rate_in == pytest.approx(1.00 / 1e6)          # its audio rate, the higher
    assert rate_out == pytest.approx(3.00 / 1e6) and search == 0.014 and n == 5
    sent = json.loads(gemini.with_output_limit(req, 256))
    assert sent["generationConfig"]["maxOutputTokens"] == 256
    assert gemini.price_of("gemini-4-carbon") is not None
    assert gemini.price_of("no-such-model") is None
    assert gemini.parse_path("/v1beta/models/gemini-3-flash-preview:streamGenerateContent") \
        == ("v1beta", "gemini-3-flash-preview", "streamGenerateContent", True)
    assert gemini.parse_path("/v1beta/models/x:countTokens") is None


def test_its_cost_and_searches_come_from_its_usage():
    price = gemini.price_of("gemini-3-flash-preview")
    want = ((1000 - 200) * 0.50 + 200 * 0.05 + 0 + (300 + 100) * 3.00) / 1e6
    got = gemini.cost(price, "gemini-3-flash-preview", {**USAGE, "promptTokensDetails": [
        {"modality": "TEXT", "tokenCount": 1000}]})
    assert got == pytest.approx(want + 200 * 0.50 / 1e6)
    pic = gemini.price_of("gemini-3.1-flash-image")
    made = gemini.cost(pic, "gemini-3.1-flash-image", {
        "promptTokenCount": 10, "candidatesTokenCount": 1300,
        "candidatesTokensDetails": [{"modality": "IMAGE", "tokenCount": 1290},
                                    {"modality": "TEXT", "tokenCount": 10}]})
    assert made == pytest.approx((10 * 0.50 + 10 * 3.00 + 1290 * 60.00) / 1e6)
    doc = {"candidates": [{"groundingMetadata": {"webSearchQueries": ["a", "b", "a"]}}]}
    assert gemini.searches_of(doc, "gemini-3-flash-preview") == (
        2, [{"query": "a", "urls": []}, {"query": "b", "urls": []}])
    assert gemini.searches_of(doc, "gemini-2.5-flash")[0] == 1
    s = gemini.StreamRead()
    s.feed(b'data: {"candidates":[{"content":{"parts":[{"text":"hi"}]}}]}\r\n\r\n')
    s.feed(b'data: {"candidates":[{"finishReason":"STOP"}],"usageMetadata":'
           + json.dumps(USAGE).encode() + b"}\r\n\r\n")
    assert s.ended and gemini.usage_of(s.answer()) == USAGE


class _Gemini:
    def __init__(self):
        seen = self.seen = []

        class H(BaseHTTPRequestHandler):
            def log_message(self, *a):
                pass

            def do_POST(self):
                body = json.loads(self.rfile.read(int(self.headers["Content-Length"])))
                seen.append((self.path, self.headers.get("x-goog-api-key"),
                             self.headers.get("Authorization"), body))
                grounded = any("googleSearch" in t for t in body.get("tools") or [])
                answer = {"candidates": [{"content": {"parts": [{"text": "berries"}]},
                                          "finishReason": "STOP",
                                          **({"groundingMetadata": {
                                              "webSearchQueries": ["haskap"]}}
                                             if grounded else {})}],
                          "usageMetadata": USAGE, "modelVersion": "gemini-3-flash-preview"}
                if "streamGenerateContent" in self.path:
                    chunks = [{"candidates": [{"content": {"parts": [{"text": "ber"}]}}]},
                              answer]
                    out = b"".join(b"data: " + json.dumps(c).encode() + b"\r\n\r\n"
                                   for c in chunks)
                    kind = "text/event-stream"
                else:
                    out, kind = json.dumps(answer).encode(), "application/json"
                self.send_response(200)
                self.send_header("Content-Type", kind)
                self.send_header("Content-Length", str(len(out)))
                self.end_headers()
                self.wfile.write(out)

        self.server = ThreadingHTTPServer(("127.0.0.1", 0), H)
        threading.Thread(target=self.server.serve_forever, daemon=True).start()
        self.url = f"http://127.0.0.1:{self.server.server_address[1]}"

    def close(self):
        self.server.shutdown()
        self.server.server_close()


def _world(monkeypatch, tmp_path, up, *, keys=None, uses_gemini=True):
    from harness.runtime import proxy as proxy_mod

    monkeypatch.setitem(proxy_mod.UPSTREAM, "gemini", up.url + "/v1beta/openai")
    led = Ledger(run_usd_ceiling=5.0, stage_usd_ceilings={}, envelope_usd=5.5)
    led.prices = prices.snapshot_for(["anthropic/claude-sonnet-5"])
    led.admit(call_id="call-g", stage="build", role="entry", model="anthropic/claude-sonnet-5")
    p = proxy_mod.Proxy(keys if keys is not None else {"ANTHROPIC_API_KEY": "sk-ant-x" * 4,
                                                       "GEMINI_API_KEY": KEY},
                        log_path=tmp_path / "proxy.jsonl", run_id="run-g", ledger=led).start()
    token, _ = p.state.mint(role="entry:scientific-skills", entry_id="scientific-skills", call_id="call-g",
                            adapter="anthropic", gemini=uses_gemini)
    return p, led, token


def _post(base, token, path, doc):
    req = urllib.request.Request(base + path, data=json.dumps(doc).encode(), method="POST",
                                 headers={"x-goog-api-key": token,
                                          "Content-Type": "application/json"})
    try:
        with urllib.request.urlopen(req, timeout=20) as r:
            return r.status, r.read()
    except urllib.error.HTTPError as e:
        return e.code, e.read()


def _records(tmp_path):
    return [json.loads(x) for x in (tmp_path / "proxy.jsonl").read_text().splitlines()]


ASK = {"contents": [{"role": "user", "parts": [{"text": "Tell me about haskap"}]}],
       "tools": [{"googleSearch": {}}]}


def test_a_grounded_request_is_paid_by_the_gemini_key_and_metered(tmp_path, monkeypatch):
    up = _Gemini()
    p, led, token = _world(monkeypatch, tmp_path, up)
    try:
        code, out = _post(p.base_url, token,
                          "/v1beta/models/gemini-3-flash-preview:generateContent", ASK)
    finally:
        p.stop()
        up.close()
    assert code == 200 and json.loads(out)["candidates"][0]["content"]["parts"][0]["text"] \
        == "berries"
    path, goog, auth, body = up.seen[0]
    assert path == "/v1beta/models/gemini-3-flash-preview:generateContent"
    assert goog == KEY and auth is None and token not in json.dumps(body)
    assert 0 < body["generationConfig"]["maxOutputTokens"] <= 65536
    rec = _records(tmp_path)[0]
    price = gemini.price_of("gemini-3-flash-preview")
    want = gemini.cost(price, "gemini-3-flash-preview", USAGE) + 1 * 0.014
    assert rec["provider"] == "gemini" and rec["model"] == "gemini/gemini-3-flash-preview"
    assert rec["searches"] == 1 and rec["calculated_usd"] == pytest.approx(want)
    assert led.outstanding["call-g"] == pytest.approx(want)


def test_a_streamed_request_is_passed_on_and_metered_from_its_last_usage(tmp_path,
                                                                          monkeypatch):
    up = _Gemini()
    p, _led, token = _world(monkeypatch, tmp_path, up)
    try:
        code, out = _post(p.base_url, token,
                          "/v1beta/models/gemini-3-flash-preview:streamGenerateContent?alt=sse",
                          {"contents": ASK["contents"]})
    finally:
        p.stop()
        up.close()
    assert code == 200 and out.count(b"data: ") == 2 and b"berries" in out
    assert up.seen[0][0].endswith("?alt=sse")
    rec = _records(tmp_path)[0]
    assert rec["calculated_usd"] == pytest.approx(gemini.cost(
        gemini.price_of("gemini-3-flash-preview"), "gemini-3-flash-preview", USAGE))


@pytest.mark.parametrize("case", ["not-gemini", "no-price", "no-key"])
def test_what_may_not_be_sent_is_refused_unsent(tmp_path, monkeypatch, case):
    up = _Gemini()
    p, _led, token = _world(monkeypatch, tmp_path, up, uses_gemini=case != "not-gemini",
                            keys={"ANTHROPIC_API_KEY": "sk-ant-x" * 4}
                            if case == "no-key" else None)
    model = "gemini-9-imaginary" if case == "no-price" else "gemini-3-flash-preview"
    try:
        code, out = _post(p.base_url, token, f"/v1beta/models/{model}:generateContent", ASK)
    finally:
        p.stop()
        up.close()
    assert up.seen == [] and code in (400, 403)
    words = json.loads(out)["error"]["message"]
    assert {"not-gemini": "does not use Gemini", "no-price": "no price is pinned",
            "no-key": gemini.CONNECT}[case] in words


# A client that sends its key as a key= query (google-genai's REST form) is read by it, and the
# key never reaches Gemini.
def test_a_key_in_the_query_is_the_grant_and_is_never_sent_on(tmp_path, monkeypatch):
    up = _Gemini()
    p, _led, token = _world(monkeypatch, tmp_path, up)
    try:
        req = urllib.request.Request(
            p.base_url + f"/v1beta/models/gemini-3-flash-preview:generateContent?key={token}",
            data=json.dumps({"contents": ASK["contents"]}).encode(), method="POST",
            headers={"Content-Type": "application/json"})
        with urllib.request.urlopen(req, timeout=20) as r:
            assert r.status == 200
    finally:
        p.stop()
        up.close()
    assert up.seen[0][0] == "/v1beta/models/gemini-3-flash-preview:generateContent"
    assert up.seen[0][1] == KEY


def test_a_gemini_request_nested_past_the_parser_is_refused_as_not_json():
    deep = b"[" * 100000 + b"]" * 100000
    with pytest.raises(gemini.GeminiError):
        gemini.read("gemini-2.5-flash", deep)


# Google's Interactions API (godogen's speech: client.interactions.create with an audio
# response) and Voices API (its voice design and listing), on the Gemini API key: making one
# reserved and charged from the usage it reports; listing voices passed on, costing nothing.
class _GeminiResources:
    def __init__(self):
        seen = self.seen = []

        class H(BaseHTTPRequestHandler):
            def log_message(self, *a):
                pass

            def _send(self, doc):
                out = json.dumps(doc).encode()
                self.send_response(200)
                self.send_header("Content-Type", "application/json")
                self.send_header("Content-Length", str(len(out)))
                self.end_headers()
                self.wfile.write(out)

            def do_POST(self):
                body = json.loads(self.rfile.read(int(self.headers["Content-Length"])))
                seen.append(("POST", self.path, self.headers.get("x-goog-api-key"), body))
                usage = {"total_input_tokens": 20, "total_output_tokens": 300,
                         "total_thought_tokens": 0}
                if "/voices" in self.path:
                    self._send({"id": "voice_abc", "sample_audio": {"data": "UklGRg=="},
                                "usage": usage})
                else:
                    self._send({"id": "int-1", "status": "completed",
                                "output_audio": {"data": "UklGRg=="}, "usage": usage})

            def do_GET(self):
                seen.append(("GET", self.path, self.headers.get("x-goog-api-key"), None))
                self._send({"voices": [{"id": "voice_abc", "display_name": "Goblin"}]})

        self.server = ThreadingHTTPServer(("127.0.0.1", 0), H)
        threading.Thread(target=self.server.serve_forever, daemon=True).start()
        self.url = f"http://127.0.0.1:{self.server.server_address[1]}"

    def close(self):
        self.server.shutdown()
        self.server.server_close()


def test_its_speech_and_voices_are_paid_by_the_gemini_key_and_metered(tmp_path, monkeypatch):
    up = _GeminiResources()
    p, led, token = _world(monkeypatch, tmp_path, up)
    speech = {"model": "gemini-3.8-flash-tts",
              "input": [{"type": "user_input", "content": [{"type": "text", "text": "Hello."}]}],
              "response_format": {"type": "audio"},
              "generation_config": {"speech_config": [{"voice": "Puck"}]}}
    voice = {"voice": {"model": "gemini-3.8-flash-tts", "type": "prompted",
                       "display_name": "Goblin", "prompted": {"input": "a gruff goblin"}}}
    try:
        code, out = _post(p.base_url, token, "/v1beta/interactions", speech)
        code2, out2 = _post(p.base_url, token, "/v1beta/voices?store=true", voice)
        req = urllib.request.Request(p.base_url + "/v1beta/voices?page_size=5",
                                     headers={"x-goog-api-key": token})
        with urllib.request.urlopen(req, timeout=20) as r:
            listed = json.loads(r.read())
    finally:
        p.stop()
        up.close()
    assert (code, code2) == (200, 200), (out, out2)
    assert json.loads(out)["output_audio"]["data"] and json.loads(out2)["id"] == "voice_abc"
    assert listed["voices"][0]["id"] == "voice_abc"
    assert [(m, path.split("?")[0]) for m, path, *_ in up.seen] == [
        ("POST", "/v1beta/interactions"), ("POST", "/v1beta/voices"), ("GET", "/v1beta/voices")]
    assert all(k == KEY for _m, _p, k, _b in up.seen) and "store=true" in up.seen[1][1]
    rows = [r for r in _records(tmp_path) if r.get("model")]
    price = gemini.price_of("gemini-3.8-flash-tts")
    each = (20 * price.rates_for(0).input + 300 * price.rates_for(0).output) / 1e6
    assert [r["calculated_usd"] for r in rows] == [pytest.approx(each), pytest.approx(each)]
    assert led.outstanding["call-g"] == pytest.approx(2 * each)


def test_its_speech_without_gemini_for_the_entry_is_refused_unsent(tmp_path, monkeypatch):
    up = _GeminiResources()
    p, _led, token = _world(monkeypatch, tmp_path, up, uses_gemini=False)
    try:
        code, out = _post(p.base_url, token, "/v1beta/interactions",
                          {"model": "gemini-3.8-flash-tts", "input": "Hi"})
    finally:
        p.stop()
        up.close()
    assert code == 403 and b"does not use Gemini" in out and up.seen == []


# A step's request cap holds for a paid Interactions/Voices request as it does for generateContent.
def test_the_step_request_cap_refuses_a_paid_interaction_unsent(tmp_path, monkeypatch):
    up = _GeminiResources()
    p, _led, token = _world(monkeypatch, tmp_path, up)
    speech = {"model": "gemini-3.8-flash-tts",
              "input": [{"type": "user_input", "content": [{"type": "text", "text": "Hello."}]}],
              "response_format": {"type": "audio"}}
    p.state.cap([p.state.grant_for(token).grant_id], max_requests=0)
    try:
        code, _ = _post(p.base_url, token, "/v1beta/interactions", speech)
    finally:
        p.stop()
        up.close()
    assert code == 400 and up.seen == []


# Video Gemini makes (Gemini Omni, Genie 4: the Gemini API's video models, as its pricing page
# lists them) charged at its video rate: ten seconds of 720p Omni 1.2 Flash about $0.70.
def test_video_it_makes_is_charged_at_its_video_rate():
    price = gemini.price_of("gemini-omni-1.2-flash")
    usage = {"promptTokenCount": 100, "candidatesTokenCount": 57920,
             "candidatesTokensDetails": [{"modality": "VIDEO", "tokenCount": 57920}]}
    assert gemini.cost(price, "gemini-omni-1.2-flash", usage) == pytest.approx(0.6952, abs=1e-3)
    assert gemini.price_of("genie-4") is not None


# What is not text counts by its size in an interaction's reservation (a token is never shorter
# than a byte), so inline media cannot be reserved at a few hundred tokens.
def test_an_interactions_inline_media_is_reserved_by_its_size():
    plain = {"model": "gemini-3.8-flash-tts", "input": "Hi"}
    image = {"model": "gemini-3.8-flash-tts", "input": [
        {"type": "image", "mime_type": "image/png", "data": "A" * 20_000_000},
        {"type": "text", "text": "Hi"}]}
    assert gemini.made_bounds("interactions", plain)[1] < 100
    assert gemini.made_bounds("interactions", image)[1] >= 20_000_000


@pytest.mark.parametrize("extra", [{"previous_interaction_id": "int-0"},
                                   {"tools": [{"type": "google_search"}]},
                                   {"background": True}])
def test_an_interaction_whose_cost_cannot_be_bounded_is_refused_unsent(tmp_path, monkeypatch,
                                                                        extra):
    up = _GeminiResources()
    p, _led, token = _world(monkeypatch, tmp_path, up)
    try:
        code, out = _post(p.base_url, token, "/v1beta/interactions",
                          {"model": "gemini-3.8-flash-tts", "input": "Hi", **extra})
    finally:
        p.stop()
        up.close()
    assert code == 403 and b"cannot be bounded" in out and up.seen == []
