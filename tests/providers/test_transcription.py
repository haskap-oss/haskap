# tests/providers/test_transcription.py
# Purpose: Checks Haskap's transcription route (harness.runtime.transcription, the proxy's
#   _transcription): an entry's OpenRouter speech-to-text request (/audio/transcriptions, its
#   audio inline as input_audio) on its grant, paid by an OpenRouter API key whatever the run's
#   own connection; its audio measured from the request (WAV, MP3), reserved at its worst case
#   from the pinned price per hour and charged at the usage.cost OpenRouter reports (else its
#   length at that price); refused unsent for an entry that does not declare
#   network.transcription, a model with no pinned price, audio that cannot be measured, or no
#   OpenRouter key (saying what to connect).
# Used by: pytest (scripts/run_tests.py collects it).
#
# Nothing is called or billed: OpenRouter is a stand-in on loopback.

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
from harness.runtime import transcription as tr

KEY = "sk-or-standin-openrouter-key-never-real-0000"
MODEL = "microsoft/mai-transcribe-2"


def _wav(seconds: float, rate: int = 16000, streamed: bool = False) -> bytes:
    data = b"\x00\x00" * int(rate * seconds)
    fmt = struct.pack("<HHIIHH", 1, 1, rate, rate * 2, 2, 16)
    # FFmpeg writing to a pipe (VideoLingo's audio_slice_wav) gives its sizes as unknown, and a
    # LIST chunk before its data.
    info = b"LIST" + struct.pack("<I", 26) + b"INFOISFT" + struct.pack("<I", 14) \
        + b"Lavf61.7.100\x00\x00"
    size = 0xFFFFFFFF if streamed else len(data)
    return (b"RIFF" + struct.pack("<I", size if streamed else 36 + len(info) + len(data))
            + b"WAVE" + b"fmt " + struct.pack("<I", 16) + fmt + info + b"data"
            + struct.pack("<I", size) + data)


def _body(audio: bytes, fmt: str = "wav", model: str = MODEL, **more) -> dict:
    return {"model": model, "input_audio": {"data": base64.b64encode(audio).decode(),
                                            "format": fmt},
            "response_format": "verbose_json", "timestamp_granularities": ["word"], **more}


def test_its_price_is_pinned_per_hour():
    assert tr.price_of(MODEL).per_hour == 0.10
    assert tr.price_of("microsoft/mai-transcribe-9") is None
    assert tr.table()["pinned"] == "2026-11-26"


def test_its_audio_is_measured_from_the_request_and_reserved_at_its_length():
    for streamed in (False, True):
        req = tr.read(json.dumps(_body(_wav(120.0, streamed=streamed))).encode())
        assert (req.model, req.fmt) == (MODEL, "wav")
        assert req.seconds == pytest.approx(120.0)
    price = tr.price_of(MODEL)
    assert tr.worst_usd(price, req) == pytest.approx(120 * 0.10 / 3600)
    # Rounded up to the whole second, never under one.
    short = tr.read(json.dumps(_body(_wav(0.25))).encode())
    assert tr.billed_seconds(short.seconds) == 1
    assert tr.billed_seconds(2.01) == 3
    # Stereo at 48 kHz: its own format, not the byte rate its header claims.
    data = b"\x00" * (48000 * 2 * 2 * 3)
    fmt = struct.pack("<HHIIHH", 1, 2, 48000, 1, 4, 16)
    stereo = (b"RIFF" + struct.pack("<I", 36 + len(data)) + b"WAVE" + b"fmt "
              + struct.pack("<I", 16) + fmt + b"data" + struct.pack("<I", len(data)) + data)
    assert tr.wav_seconds(stereo) == pytest.approx(3.0)
    # MP3, frame by frame (MPEG-1 layer III, 128 kbit/s, 44.1 kHz).
    mp3 = b"ID3\x03\x00\x00\x00\x00\x00\x00" + (bytes.fromhex("FFFB9004") + b"\x00" * 413) * 100
    assert tr.read(json.dumps(_body(mp3, "mp3")).encode()).seconds == pytest.approx(
        100 * 1152 / 44100)


@pytest.mark.parametrize("doc,why", [
    ({"model": MODEL}, "names a model and its input_audio"),
    ({"model": MODEL, "input_audio": {"url": "https://example.org/a.wav", "format": "wav"}},
     "fetches from an address"),
    ({"model": MODEL, "source_url": "https://example.org/a.wav",
      "input_audio": {"data": "AA==", "format": "wav"}}, "fetches from an address"),
    ({"model": MODEL, "input_audio": {"data": "not base64!", "format": "wav"}}, "not base64"),
    ({"model": MODEL, "input_audio": {"data": base64.b64encode(b"x" * 99).decode(),
                                      "format": "flac"}}, "cannot be measured"),
    ({"model": MODEL, "input_audio": {"data": base64.b64encode(b"RIFF....WAVEjunk").decode(),
                                      "format": "wav"}}, "cannot be measured"),
])
def test_a_request_it_cannot_bound_is_refused(doc, why):
    with pytest.raises(tr.TranscriptionError, match=why):
        tr.read(json.dumps(doc).encode())
    with pytest.raises(tr.TranscriptionError, match="multipart"):
        tr.read(b"--x\r\n", "multipart/form-data; boundary=x")


def test_its_cost_is_the_one_openrouter_reports_else_its_length():
    price = tr.price_of(MODEL)
    req = tr.read(json.dumps(_body(_wav(6.4))).encode())
    assert tr.cost(price, req, json.dumps({"text": "hi", "usage": {
        "seconds": 6.4, "cost": 0.000178}}).encode()) == (0.000178, 6.4)
    spent, secs = tr.cost(price, req, b'{"text": "hi"}')
    assert spent == pytest.approx(7 * 0.10 / 3600) and secs == pytest.approx(6.4)
    assert tr.cost(price, req, b"<html>")[0] is None


class _OpenRouter:
    def __init__(self):
        seen = self.seen = []

        class H(BaseHTTPRequestHandler):
            def log_message(self, *a):
                pass

            def do_POST(self):
                body = json.loads(self.rfile.read(int(self.headers["Content-Length"])))
                seen.append((self.path, self.headers.get("Authorization"), body))
                out = json.dumps({
                    "text": "Haskap berries.", "language": "en", "duration": 3.0,
                    "words": [{"word": "Haskap", "start": 0.1, "end": 0.6},
                              {"word": "berries.", "start": 0.7, "end": 1.2}],
                    "usage": {"seconds": 3.0, "cost": 0.0000833}}).encode()
                self.send_response(200)
                self.send_header("Content-Type", "application/json")
                self.send_header("Content-Length", str(len(out)))
                self.end_headers()
                self.wfile.write(out)

        self.server = ThreadingHTTPServer(("127.0.0.1", 0), H)
        threading.Thread(target=self.server.serve_forever, daemon=True).start()
        self.url = f"http://127.0.0.1:{self.server.server_address[1]}"

    def close(self):
        self.server.shutdown()
        self.server.server_close()


def _world(monkeypatch, tmp_path, up, *, keys=None, transcribes=True, adapter="openai"):
    from harness.runtime import proxy as proxy_mod

    monkeypatch.setitem(proxy_mod.UPSTREAM, "openrouter", up.url + "/api/v1")
    led = Ledger(run_usd_ceiling=5.0, stage_usd_ceilings={}, envelope_usd=5.5)
    led.prices = prices.snapshot_for(["openai/gpt-4.1-mini"])
    led.admit(call_id="call-t", stage="build", role="entry", model="openai/gpt-4.1-mini")
    p = proxy_mod.Proxy(keys if keys is not None else {"OPENAI_API_KEY": "sk-openai-x" * 3,
                                                       "OPENROUTER_API_KEY": KEY},
                        log_path=tmp_path / "proxy.jsonl", run_id="run-t", ledger=led).start()
    token, _ = p.state.mint(role="entry:videolingo", entry_id="videolingo", call_id="call-t",
                            adapter=adapter, transcription=transcribes)
    return p, led, token


def _post(base, token, doc):
    req = urllib.request.Request(base + "/audio/transcriptions", data=json.dumps(doc).encode(),
                                 method="POST", headers={"Authorization": "Bearer " + token,
                                                         "Content-Type": "application/json"})
    try:
        with urllib.request.urlopen(req, timeout=20) as r:
            return r.status, r.read()
    except urllib.error.HTTPError as e:
        return e.code, e.read()


def _records(tmp_path):
    return [json.loads(x) for x in (tmp_path / "proxy.jsonl").read_text().splitlines()]


# On the run's OpenRouter grant, and on a grant of another connection (OpenAI's) where an
# OpenRouter key is connected: either way paid by that key.
@pytest.mark.parametrize("adapter", ["openrouter", "openai"])
def test_transcription_is_paid_by_the_openrouter_key_and_metered(tmp_path, monkeypatch,
                                                                 adapter):
    up = _OpenRouter()
    p, led, token = _world(monkeypatch, tmp_path, up, adapter=adapter)
    try:
        code, out = _post(p.base_url, token, _body(_wav(3.0, streamed=True), language="en"))
    finally:
        p.stop()
        up.close()
    assert code == 200 and json.loads(out)["words"][0]["word"] == "Haskap"
    path, auth, body = up.seen[0]
    assert path == "/api/v1/audio/transcriptions" and auth == "Bearer " + KEY
    assert body["model"] == MODEL and body["language"] == "en"
    assert token not in json.dumps(up.seen)
    rec = next(r for r in _records(tmp_path) if r.get("route") == "/audio/transcriptions")
    assert rec["provider"] == "openrouter" and rec["model"] == f"openrouter/{MODEL}"
    assert rec["calculated_usd"] == pytest.approx(0.0000833, abs=1e-7)
    assert rec["reserved_usd"] == pytest.approx(3 * 0.10 / 3600, abs=1e-6)
    assert rec["usage"]["prompt"] == 3 and rec["billing"] == "api"
    assert led.outstanding["call-t"] == pytest.approx(0.0000833, abs=1e-7)


@pytest.mark.parametrize("case", ["not-declared", "no-price", "no-key", "unmeasured"])
def test_what_may_not_be_sent_is_refused_unsent(tmp_path, monkeypatch, case):
    up = _OpenRouter()
    p, led, token = _world(monkeypatch, tmp_path, up, transcribes=case != "not-declared",
                           keys={"OPENAI_API_KEY": "sk-openai-x" * 3}
                           if case == "no-key" else None)
    doc = (_body(_wav(1.0), model="microsoft/mai-transcribe-9") if case == "no-price"
           else _body(b"fLaC" + b"\x00" * 64, "flac") if case == "unmeasured"
           else _body(_wav(1.0)))
    try:
        code, out = _post(p.base_url, token, doc)
    finally:
        p.stop()
        up.close()
    assert up.seen == [] and code in (400, 403)
    words = json.loads(out)["error"]["message"]
    assert {"not-declared": "network.transcription", "no-price": "no price is pinned",
            "no-key": tr.CONNECT, "unmeasured": "cannot be measured"}[case] in words
    assert led.outstanding.get("call-t", 0.0) == 0.0


# The run's spending limit holds: a request whose worst case does not fit is refused unsent.
def test_a_request_past_the_runs_limit_is_refused_unsent(tmp_path, monkeypatch):
    up = _OpenRouter()
    p, led, token = _world(monkeypatch, tmp_path, up)
    led.run_usd_ceiling = led.envelope_usd = 0.00001
    try:
        code, _out = _post(p.base_url, token, _body(_wav(60.0)))
    finally:
        p.stop()
        up.close()
    assert code == 400 and up.seen == []


def test_a_grant_minted_outside_an_entry_never_transcribes():
    from harness.runtime import proxy as proxy_mod

    state = proxy_mod.ProxyState({}, generations={})
    token, _ = state.mint(role="builder", transcription=True)
    assert state.grant_for(token).transcription is False
