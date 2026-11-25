# tests/providers/test_cloud_tts.py
# Purpose: Checks Haskap's Google Cloud Text-to-Speech route (harness.runtime.cloud_tts, the
#   proxy's _cloud_tts): a request from an entry's intercepted texttospeech.googleapis.com on its
#   grant, paid by the Gemini API key sent as x-goog-api-key (never the grant), reserved at its
#   worst case and charged per character by its voice's family (Journey and Chirp HD, Studio,
#   Standard...), or per token and second for a Gemini-TTS model; refused unsent for an entry that
#   does not use Google's services or without a Gemini key (saying what to connect).
# Used by: pytest (scripts/run_tests.py collects it).
#
# Nothing is called or billed: Google is a stand-in on loopback.

from __future__ import annotations

import base64
import json
import threading
import urllib.error
import urllib.request
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer

import pytest

from harness.record import prices
from harness.record.budget import Ledger
from harness.runtime import cloud_tts as ct
from tests.providers.test_speech import _wav

KEY = "AIzaStandinKeyNeverReal000000000000000"
TEXT = "Welcome to the haskap podcast. " * 8


def test_requests_are_read_and_priced_by_voice_family():
    one = ct.read(json.dumps({"input": {"text": TEXT},
                              "voice": {"languageCode": "en-US", "name": "en-US-Journey-D"},
                              "audioConfig": {"audioEncoding": "MP3"}}).encode())
    assert (one.chars, one.voice, one.model) == (len(TEXT), "en-US-Journey-D", "")
    assert ct.worst_usd(one) == pytest.approx(len(TEXT) * 30e-6)
    multi = ct.read(json.dumps({"input": {"multiSpeakerMarkup": {"turns": [
        {"speaker": "R", "text": "Hello"}, {"speaker": "S", "text": "Hi there"}]}},
        "voice": {"name": "en-US-Studio-MultiSpeaker"}}).encode())
    assert multi.chars == len("Hello") + len("Hi there")
    assert ct.per_char("en-US-Studio-MultiSpeaker") == pytest.approx(160e-6)
    assert ct.per_char("en-US-Chirp3-HD-Achernar") == pytest.approx(30e-6)
    assert ct.per_char("en-US-Standard-A") == pytest.approx(4e-6)
    assert ct.per_char("en-US-Mystery-A") == pytest.approx(160e-6)   # the highest listed
    gem = ct.read(json.dumps({"input": {"text": "hi there"}, "voice": {
        "name": "Kore", "modelName": "gemini-2.5-flash-tts"},
        "audioConfig": {"audioEncoding": "LINEAR16"}}).encode())
    out = json.dumps({"audioContent": base64.b64encode(_wav(2.0)).decode()}).encode()
    assert ct.cost(gem, out) == pytest.approx((8 * 0.5 + 2.0 * 25 * 10.0) / 1e6)
    # google-api-core's REST transport sends enums as numbers (LINEAR16 is 1).
    numbered = ct.read(json.dumps({"input": {"text": "hi there"}, "voice": {
        "name": "Kore", "modelName": "gemini-2.5-flash-tts"},
        "audioConfig": {"audioEncoding": 1}}).encode())
    assert ct.cost(numbered, out) == ct.cost(gem, out)
    with pytest.raises(ct.TTSError):
        ct.read(b'{"input": {}}')


class _Google:
    def __init__(self):
        seen = self.seen = []

        class H(BaseHTTPRequestHandler):
            def log_message(self, *a):
                pass

            def do_POST(self):
                body = json.loads(self.rfile.read(int(self.headers["Content-Length"])))
                seen.append((self.path, self.headers.get("x-goog-api-key"),
                             self.headers.get("Authorization"), body))
                out = json.dumps({"audioContent": base64.b64encode(b"ID3").decode()}).encode()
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


def _world(monkeypatch, tmp_path, up, *, keys=None, google=True):
    from harness.runtime import proxy as proxy_mod

    monkeypatch.setattr(proxy_mod, "CLOUD_TTS_BASE", up.url)
    led = Ledger(run_usd_ceiling=5.0, stage_usd_ceilings={}, envelope_usd=5.5)
    led.prices = prices.snapshot_for(["anthropic/claude-sonnet-5"])
    led.admit(call_id="call-c", stage="build", role="entry", model="anthropic/claude-sonnet-5")
    p = proxy_mod.Proxy(keys if keys is not None else {"ANTHROPIC_API_KEY": "sk-ant-x" * 4,
                                                       "GEMINI_API_KEY": KEY},
                        log_path=tmp_path / "proxy.jsonl", run_id="run-c", ledger=led).start()
    token, _ = p.state.mint(role="entry:gemini-tts", entry_id="gemini-tts", call_id="call-c",
                            adapter="anthropic", gemini=google)
    return p, led, token


ASK = {"input": {"text": TEXT}, "voice": {"languageCode": "en-US", "name": "en-US-Journey-D"},
       "audioConfig": {"audioEncoding": "MP3"}}


def _post(base, token, doc, path="/v1beta1/text:synthesize"):
    # As google-api-core's REST transport sends it once intercepted: the grant as the bearer.
    req = urllib.request.Request(base + path, data=json.dumps(doc).encode(), method="POST",
                                 headers={"Authorization": "Bearer " + token,
                                          "Content-Type": "application/json"})
    try:
        with urllib.request.urlopen(req, timeout=20) as r:
            return r.status, json.loads(r.read())
    except urllib.error.HTTPError as e:
        return e.code, json.loads(e.read())


def test_speech_is_paid_by_the_gemini_key_per_character(tmp_path, monkeypatch):
    up = _Google()
    p, led, token = _world(monkeypatch, tmp_path, up)
    try:
        code, out = _post(p.base_url, token, ASK)
    finally:
        p.stop()
        up.close()
    assert code == 200 and out["audioContent"]
    path, goog, auth, body = up.seen[0]
    assert path == "/v1beta1/text:synthesize" and goog == KEY and auth is None
    assert body == ASK
    rec = next(json.loads(x) for x in (tmp_path / "proxy.jsonl").read_text().splitlines()
               if '"/v1beta1/text:synthesize"' in x)
    assert rec["provider"] == "gemini" and rec["model"] == "google-cloud-tts/en-US-Journey-D"
    assert rec["calculated_usd"] == pytest.approx(len(TEXT) * 30e-6)
    assert led.outstanding["call-c"] == pytest.approx(len(TEXT) * 30e-6)


@pytest.mark.parametrize("case", ["not-google", "no-key"])
def test_what_may_not_be_sent_is_refused_unsent(tmp_path, monkeypatch, case):
    up = _Google()
    p, _led, token = _world(monkeypatch, tmp_path, up, google=case != "not-google",
                            keys={"ANTHROPIC_API_KEY": "sk-ant-x" * 4}
                            if case == "no-key" else None)
    try:
        code, out = _post(p.base_url, token, ASK)
    finally:
        p.stop()
        up.close()
    assert up.seen == [] and code in (400, 403)
    assert {"not-google": "does not use Google's services",
            "no-key": ct.CONNECT}[case] in out["error"]["message"]


def test_a_speech_request_nested_past_the_parser_is_refused_as_not_json():
    deep = b"[" * 100000 + b"]" * 100000
    with pytest.raises(ct.TTSError):
        ct.read(deep)
