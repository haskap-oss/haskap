# tests/providers/test_speech.py
# Purpose: Checks Haskap's speech route (harness.runtime.speech, the proxy's _speech): an
#   entry's OpenAI speech request (/audio/speech) on its grant, paid by an OpenAI API key
#   whatever the run's own connection; reserved at its worst case from the pinned prices and
#   charged per character (tts-1, tts-1-hd), or from its usage or its audio's length
#   (gpt-4o-mini-tts: WAV, PCM and MP3 measured); refused unsent for an entry that does not make
#   speech, a model with no pinned price, or no OpenAI key (saying what to connect).
# Used by: pytest (scripts/run_tests.py collects it).
#
# Nothing is called or billed: OpenAI is a stand-in on loopback.

from __future__ import annotations

import base64
import json
import struct
import threading
import urllib.error
import urllib.request
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer

import pytest

from harness.record import prices
from harness.record.budget import Ledger
from harness.runtime import speech

KEY = "sk-standin-openai-key-never-real-0000"
TEXT = "Haskap berries ripen in early summer. " * 10


def _wav(seconds: float, rate: int = 24000) -> bytes:
    data = b"\x00\x00" * int(rate * seconds)
    fmt = struct.pack("<HHIIHH", 1, 1, rate, rate * 2, 2, 16)
    return (b"RIFF" + struct.pack("<I", 36 + len(data)) + b"WAVE" + b"fmt "
            + struct.pack("<I", 16) + fmt + b"data" + struct.pack("<I", len(data)) + data)


def _mp3(frames: int) -> bytes:
    # MPEG-1 layer III, 128 kbit/s, 44.1 kHz, no padding: 417 bytes and 1152 samples a frame.
    header = bytes.fromhex("FFFB9004")
    return b"ID3\x03\x00\x00\x00\x00\x00\x00" + (header + b"\x00" * 413) * frames


def test_prices_requests_and_bounds():
    assert speech.price_of("tts-1-hd").per_million_chars == 30.0
    mini = speech.price_of("gpt-4o-mini-tts-2025-12-15")
    assert (mini.text_input, mini.audio_output) == (0.60, 12.00)
    assert speech.price_of("tts-9") is None
    req = speech.read(json.dumps({"model": "tts-1", "input": TEXT, "voice": "echo",
                                  "speed": 0.5}).encode())
    assert (req.chars, req.speed, req.fmt, req.sse) == (len(TEXT), 0.5, "mp3", False)
    assert speech.worst_usd(speech.price_of("tts-1"), req) == pytest.approx(len(TEXT) * 15e-6)
    worst = speech.worst_usd(mini, req)
    assert worst == pytest.approx((len(TEXT) * 0.6 + len(TEXT) / 8 / 0.5 * 20.84 * 12) / 1e6)
    for bad in ({"model": "tts-1"}, {"model": "tts-1", "input": "x" * 5000},
                {"model": "tts-1", "input": "x", "speed": 9}):
        with pytest.raises(speech.SpeechError):
            speech.read(json.dumps(bad).encode())


def test_audio_is_measured():
    assert speech.seconds_of(_wav(2.5), "wav") == pytest.approx(2.5)
    assert speech.seconds_of(b"\x00" * 48000, "pcm") == pytest.approx(1.0)
    assert speech.seconds_of(_mp3(100), "mp3") == pytest.approx(100 * 1152 / 44100)
    assert speech.seconds_of(b"opus...", "opus") is None
    sse = (b'data: {"type":"speech.audio.delta","audio":"' + base64.b64encode(b"\x00" * 10)
           + b'"}\n\ndata: {"type":"speech.audio.done","usage":{"input_tokens":20,'
           b'"output_tokens":400}}\n\n')
    usage, audio = speech.sse_usage(sse)
    assert usage["output_tokens"] == 400 and audio == b"\x00" * 10
    mini = speech.price_of("gpt-4o-mini-tts")
    req = speech.read(json.dumps({"model": "gpt-4o-mini-tts", "input": "hi",
                                  "stream_format": "sse"}).encode())
    assert speech.cost(mini, req, sse)[0] == pytest.approx((20 * 0.6 + 400 * 12) / 1e6)


class _OpenAI:
    def __init__(self):
        seen = self.seen = []

        class H(BaseHTTPRequestHandler):
            def log_message(self, *a):
                pass

            def do_POST(self):
                body = json.loads(self.rfile.read(int(self.headers["Content-Length"])))
                seen.append((self.path, self.headers.get("Authorization"), body))
                out = _wav(3.0) if body.get("response_format") == "wav" else _mp3(50)
                self.send_response(200)
                self.send_header("Content-Type", "audio/wav" if body.get(
                    "response_format") == "wav" else "audio/mpeg")
                self.send_header("Content-Length", str(len(out)))
                self.end_headers()
                self.wfile.write(out)

        self.server = ThreadingHTTPServer(("127.0.0.1", 0), H)
        threading.Thread(target=self.server.serve_forever, daemon=True).start()
        self.url = f"http://127.0.0.1:{self.server.server_address[1]}"

    def close(self):
        self.server.shutdown()
        self.server.server_close()


def _world(monkeypatch, tmp_path, up, *, keys=None, speaks=True):
    from harness.runtime import proxy as proxy_mod

    monkeypatch.setitem(proxy_mod.UPSTREAM, "openai", up.url + "/v1")
    led = Ledger(run_usd_ceiling=5.0, stage_usd_ceilings={}, envelope_usd=5.5)
    led.prices = prices.snapshot_for(["anthropic/claude-sonnet-5"])
    led.admit(call_id="call-s", stage="build", role="entry", model="anthropic/claude-sonnet-5")
    p = proxy_mod.Proxy(keys if keys is not None else {"ANTHROPIC_API_KEY": "sk-ant-x" * 4,
                                                       "OPENAI_API_KEY": KEY},
                        log_path=tmp_path / "proxy.jsonl", run_id="run-s", ledger=led).start()
    token, _ = p.state.mint(role="entry:ppt-master", entry_id="ppt-master", call_id="call-s",
                            adapter="anthropic", speech=speaks)
    return p, led, token


def _post(base, token, doc):
    req = urllib.request.Request(base + "/audio/speech", data=json.dumps(doc).encode(),
                                 method="POST", headers={"Authorization": "Bearer " + token,
                                                         "Content-Type": "application/json"})
    try:
        with urllib.request.urlopen(req, timeout=20) as r:
            return r.status, r.read()
    except urllib.error.HTTPError as e:
        return e.code, e.read()


def _records(tmp_path):
    return [json.loads(x) for x in (tmp_path / "proxy.jsonl").read_text().splitlines()]


@pytest.mark.parametrize("model,fmt", [("tts-1-hd", "mp3"), ("gpt-4o-mini-tts", "wav")])
def test_speech_is_paid_by_the_openai_key_and_metered(tmp_path, monkeypatch, model, fmt):
    up = _OpenAI()
    p, led, token = _world(monkeypatch, tmp_path, up)
    try:
        code, out = _post(p.base_url, token, {"model": model, "input": TEXT, "voice": "echo",
                                              "response_format": fmt})
    finally:
        p.stop()
        up.close()
    assert code == 200 and out[:4] in (b"RIFF", b"ID3\x03")
    path, auth, body = up.seen[0]
    assert path == "/v1/audio/speech" and auth == "Bearer " + KEY and body["input"] == TEXT
    rec = next(r for r in _records(tmp_path) if r.get("route") == "/audio/speech")
    assert rec["provider"] == "openai" and rec["model"] == f"openai/{model}"
    want = (len(TEXT) * 30e-6 if model == "tts-1-hd"
            else (len(TEXT) * 0.6 + round(3.0 * 20.84) * 12) / 1e6)
    assert rec["calculated_usd"] == pytest.approx(want, abs=1e-6)
    assert rec["reserved_usd"] >= want - 1e-9
    assert led.outstanding["call-s"] == pytest.approx(want, abs=1e-6)


@pytest.mark.parametrize("case", ["not-speech", "no-price", "no-key"])
def test_what_may_not_be_sent_is_refused_unsent(tmp_path, monkeypatch, case):
    up = _OpenAI()
    p, _led, token = _world(monkeypatch, tmp_path, up, speaks=case != "not-speech",
                            keys={"ANTHROPIC_API_KEY": "sk-ant-x" * 4}
                            if case == "no-key" else None)
    try:
        code, out = _post(p.base_url, token, {"model": "tts-9" if case == "no-price"
                                              else "tts-1", "input": TEXT, "voice": "echo"})
    finally:
        p.stop()
        up.close()
    assert up.seen == [] and code in (400, 403)
    words = json.loads(out)["error"]["message"]
    assert {"not-speech": "does not make speech", "no-price": "no price is pinned",
            "no-key": speech.CONNECT}[case] in words


def test_a_speech_request_nested_past_the_parser_is_refused_as_not_json():
    deep = b"[" * 100000 + b"]" * 100000
    with pytest.raises(speech.SpeechError):
        speech.read(deep)
