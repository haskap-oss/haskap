# tests/providers/test_native_media.py
# Purpose: Checks pictures and speech on a provider's own API through Haskap's proxy
#   (harness.runtime.native_media, the proxy's _native_media): Z.ai's image generation on a GLM
#   API grant, and DashScope's Qwen-Image, Qwen-TTS and CosyVoice (its server-sent events too) on a
#   Qwen API grant; each sent to the provider's own endpoint with its key (never the grant),
#   reserved at its worst case from the pinned prices (by region), charged from its answer
#   (pictures made, characters read: an ideograph counted as 2), recorded; refused unsent for a
#   model with no pinned price, and without the provider's key.
# Used by: pytest (scripts/run_tests.py collects it).
#
# Nothing is called or billed: Z.ai and DashScope are stand-ins on loopback.

from __future__ import annotations

import json
import threading
import urllib.error
import urllib.request
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer

import pytest

from harness.record import prices
from harness.record.budget import Ledger
from harness.runtime import native_media as nm

GLM_KEY = "zai-standin-key-never-real-0000000000"
QWEN_KEY = "sk-standin-dashscope-never-real-0000"


def test_requests_are_read_and_priced():
    assert nm.billed_chars("Hi 你好") == 3 + 4
    assert nm.billed_chars("<speak>ab</speak>") == 2
    g = nm.read("glm", "image", json.dumps({"model": "glm-image", "prompt": "a"}).encode())
    assert (g.kind, g.worst) == ("image", 0.015)
    q = nm.read("qwen", "multimodal", json.dumps({
        "model": "qwen-image-2.0-pro", "input": {"messages": [
            {"role": "user", "content": [{"text": "a haskap"}]}]},
        "parameters": {"n": 2}}).encode())
    assert (q.kind, q.images, q.worst) == ("image", 2, pytest.approx(0.15))
    cn = nm.read("qwen", "multimodal", json.dumps({
        "model": "qwen-image-2.0-pro", "input": {"messages": []}}).encode(), "cn")
    assert cn.worst == pytest.approx(0.071676)
    t = nm.read("qwen", "multimodal", json.dumps({
        "model": "qwen3-tts-flash", "input": {"text": "Hello", "voice": "Cherry"}}).encode())
    assert (t.kind, t.chars, t.worst) == ("speech", 5, pytest.approx(5 * 0.10 / 10_000))
    c = nm.read("qwen", "speech", json.dumps({
        "model": "cosyvoice-v3-flash", "input": {"text": "你好"}}).encode())
    assert c.chars == 4 and c.worst == pytest.approx(4 * 0.13 / 10_000)
    for provider, kind, doc in (("glm", "image", {"model": "dall-e"}),
                                ("qwen", "multimodal", {"model": "qwen-image-9"}),
                                ("qwen", "speech", {"model": "cosyvoice-v9",
                                                    "input": {"text": "x"}})):
        with pytest.raises(nm.MediaError, match="no price is pinned"):
            nm.read(provider, kind, json.dumps(doc).encode())


class _Vendor:
    def __init__(self):
        seen = self.seen = []

        class H(BaseHTTPRequestHandler):
            def log_message(self, *a):
                pass

            def do_POST(self):
                body = json.loads(self.rfile.read(int(self.headers["Content-Length"])))
                seen.append((self.path, self.headers.get("Authorization"),
                             self.headers.get("X-DashScope-SSE"), body))
                kind = "application/json"
                if self.path.endswith("/images/generations"):
                    doc = {"created": 1, "data": [{"url": "https://cdn.example/a.png"}]}
                elif self.path.endswith("/SpeechSynthesizer"):
                    doc = {"output": {"audio": {"url": "https://oss.example/a.mp3"}},
                           "usage": {"characters": 4}}
                elif body["model"].startswith("qwen-image"):
                    doc = {"output": {"choices": [{"message": {"content": [
                        {"image": "https://oss.example/1.png"}]}}]},
                           "usage": {"image_count": 1}}
                else:
                    doc = {"output": {"audio": {"url": "https://oss.example/t.wav"}}}
                out = json.dumps(doc).encode()
                if self.headers.get("X-DashScope-SSE") == "enable":
                    out = b"id:1\nevent:result\ndata:" + out + b"\n\n"
                    kind = "text/event-stream"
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


def _world(monkeypatch, tmp_path, up, adapter, *, keys=None):
    from harness.runtime import proxy as proxy_mod

    monkeypatch.setitem(proxy_mod.UPSTREAM, "glm", up.url + "/api/paas/v4")
    monkeypatch.setitem(proxy_mod.UPSTREAM, "qwen", up.url + "/compatible-mode/v1")
    led = Ledger(run_usd_ceiling=5.0, stage_usd_ceilings={}, envelope_usd=5.5)
    led.prices = prices.snapshot_for(["anthropic/claude-sonnet-5"])
    led.admit(call_id="call-n", stage="build", role="entry", model="anthropic/claude-sonnet-5")
    p = proxy_mod.Proxy(keys if keys is not None else {"ZAI_API_KEY": GLM_KEY,
                                                       "DASHSCOPE_API_KEY": QWEN_KEY},
                        log_path=tmp_path / "proxy.jsonl", run_id="run-n", ledger=led).start()
    token, _ = p.state.mint(role="entry:ppt-master", entry_id="ppt-master", call_id="call-n",
                            adapter=adapter)
    return p, led, token


def _post(base, token, path, doc, sse=False):
    headers = {"Authorization": "Bearer " + token, "Content-Type": "application/json",
               **({"X-DashScope-SSE": "enable"} if sse else {})}
    req = urllib.request.Request(base + path, data=json.dumps(doc).encode(), method="POST",
                                 headers=headers)
    try:
        with urllib.request.urlopen(req, timeout=20) as r:
            return r.status, r.read()
    except urllib.error.HTTPError as e:
        return e.code, e.read()


def _records(tmp_path, route):
    return [r for r in (json.loads(x) for x in (tmp_path / "proxy.jsonl").read_text()
                        .splitlines()) if r.get("route") == route]


CASES = [
    ("glm", "/api/paas/v4/images/generations", {"model": "glm-image", "prompt": "a haskap"},
     False, "/api/paas/v4/images/generations", GLM_KEY, 0.015),
    ("qwen", "/api/v1/services/aigc/multimodal-generation/generation",
     {"model": "qwen-image-2.0-pro", "input": {"messages": [
         {"role": "user", "content": [{"text": "a haskap"}]}]}}, False,
     "/api/v1/services/aigc/multimodal-generation/generation", QWEN_KEY, 0.075),
    ("qwen", "/api/v1/services/aigc/multimodal-generation/generation",
     {"model": "qwen3-tts-flash", "input": {"text": "Hello there", "voice": "Cherry"}}, False,
     "/api/v1/services/aigc/multimodal-generation/generation", QWEN_KEY, 11 * 0.10 / 10_000),
    ("qwen", "/api/v1/services/audio/tts/SpeechSynthesizer",
     {"model": "cosyvoice-v3-flash", "input": {"text": "你好", "voice": "longanyang"}}, True,
     "/api/v1/services/audio/tts/SpeechSynthesizer", QWEN_KEY, 4 * 0.13 / 10_000),
]


@pytest.mark.parametrize("adapter,path,doc,sse,upstream,key,want", CASES)
def test_pictures_and_speech_go_on_the_providers_key_and_are_charged(
        tmp_path, monkeypatch, adapter, path, doc, sse, upstream, key, want):
    up = _Vendor()
    p, led, token = _world(monkeypatch, tmp_path, up, adapter)
    try:
        code, out = _post(p.base_url, token, path, doc, sse)
    finally:
        p.stop()
        up.close()
    assert code == 200 and out
    seen_path, auth, sse_header, body = up.seen[0]
    assert seen_path == upstream and auth == "Bearer " + key and body == doc
    assert sse_header == ("enable" if sse else None)
    rec = _records(tmp_path, path)[0]
    assert rec["provider"] == adapter and rec["model"] == f"{adapter}/{doc['model']}"
    assert rec["calculated_usd"] == pytest.approx(want, abs=1e-7)
    assert led.outstanding["call-n"] == pytest.approx(want, abs=1e-7)


@pytest.mark.parametrize("case", ["no-price", "no-key"])
def test_what_cannot_be_priced_or_paid_is_refused_unsent(tmp_path, monkeypatch, case):
    up = _Vendor()
    p, _led, token = _world(monkeypatch, tmp_path, up, "glm",
                            keys={"DASHSCOPE_API_KEY": QWEN_KEY} if case == "no-key" else None)
    try:
        code, out = _post(p.base_url, token, "/api/paas/v4/images/generations",
                          {"model": "dall-e" if case == "no-price" else "glm-image",
                           "prompt": "x"})
    finally:
        p.stop()
        up.close()
    assert up.seen == [] and code in (400, 403, 502)
    assert {"no-price": "no price is pinned", "no-key": "no upstream key for glm"}[case] in \
        json.loads(out)["error"]["message"]


def test_a_media_request_nested_past_the_parser_is_refused_as_not_json():
    deep = b"[" * 100000 + b"]" * 100000
    with pytest.raises(nm.MediaError):
        nm.read("dashscope", "image", deep)
