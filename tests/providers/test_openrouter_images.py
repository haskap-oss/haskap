# tests/providers/test_openrouter_images.py
# Purpose: Checks pictures paid by an OpenRouter key (harness.runtime.openrouter_images, the
#   proxy's _image): an entry's OpenAI Images API request, with no OpenAI key but an OpenRouter
#   one, sent as one OpenRouter chat request per picture (its size as an aspect ratio, the
#   pictures it gives as image parts) and answered in the Images API's shape; OpenRouter's own
#   Image API (POST /images, from a tool's intercepted openrouter.ai) passed on; both reserved at
#   their worst case and charged at the cost OpenRouter reports; what OpenRouter cannot do (a
#   mask) refused unsent in plain words, and with neither key, what to connect.
# Used by: pytest (scripts/run_tests.py collects it).
#
# Nothing is called or billed: OpenRouter is a stand-in on loopback.

from __future__ import annotations

import json
import threading
import urllib.error
import urllib.request
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer

import pytest

from harness.record import prices
from harness.record.budget import Ledger
from harness.runtime import images as images_mod
from harness.runtime import openrouter_images as ori

KEY = "sk-or-v1-standin-key-never-real-000000"
PICTURE = "iVBORw0KGgoAAAANSUhEUgAAAAEAAAABCAYAAAAfFcSJAAAADUlEQVR42mP8z8BQDwAEhQGAhKmMIQAAAABJRU5ErkJggg=="


def test_images_api_models_are_found_on_openrouter():
    assert ori.model_for("gpt-image-2") == "openai/gpt-image-2"
    assert ori.model_for("black-forest-labs/flux.2-pro") == "black-forest-labs/flux.2-pro"
    assert ori.model_for("anthropic/claude-sonnet-5.5") == ""      # makes no pictures
    assert ori.model_for("dall-e-9") == ""


def test_a_request_is_planned_one_chat_request_a_picture():
    raw = json.dumps({"model": "gpt-image-2", "prompt": "a haskap", "n": 2,
                      "size": "1536x1024"}).encode()
    req = images_mod.read(raw, "application/json")
    got = ori.plan(req, raw, "application/json", "openai/gpt-image-2")
    assert len(got.requests) == 2
    chat = json.loads(got.requests[0])
    assert chat["modalities"] == ["image"] and chat["image_config"] == {"aspect_ratio": "3:2"}
    assert chat["messages"][0]["content"] == [{"type": "text", "text": "a haskap"}]
    assert chat["max_tokens"] == images_mod.table()["max_output_tokens_per_image"]
    assert chat["provider"]["require_parameters"] is True
    assert got.worst_each >= 16384 * 3e-5
    # An edit's pictures go as image parts; a mask cannot be applied by OpenRouter.
    boundary = "b0und"
    body = (f"--{boundary}\r\nContent-Disposition: form-data; name=\"prompt\"\r\n\r\nredraw\r\n"
            f"--{boundary}\r\nContent-Disposition: form-data; name=\"image\"; "
            f"filename=\"a.png\"\r\nContent-Type: image/png\r\n\r\n").encode() + b"\x89PNG" + (
            f"\r\n--{boundary}--\r\n").encode()
    kind = f"multipart/form-data; boundary={boundary}"
    req = images_mod.read(body, kind)
    chat = json.loads(ori.plan(req, req.body, kind, "openai/gpt-image-2").requests[0])
    part = chat["messages"][0]["content"][1]
    assert part["image_url"]["url"].startswith("data:image/png;base64,")
    masked = json.dumps({"model": "gpt-image-2", "prompt": "x", "mask": "data:image/png;base64,"
                         "AA", "images": [{"image_url": "data:image/png;base64,AA"}]}).encode()
    with pytest.raises(ori.ImageError, match="mask"):
        ori.plan(images_mod.read(masked, "application/json"), masked, "application/json",
                 "openai/gpt-image-2")


def test_answers_are_given_back_in_the_images_api_shape():
    docs = [{"usage": {"prompt_tokens": 10, "completion_tokens": 4000},
             "choices": [{"message": {"images": [{"type": "image_url", "image_url": {
                 "url": "data:image/png;base64," + PICTURE}}]}}]}] * 2
    out = json.loads(ori.answer(docs, stream=False))
    assert [d["b64_json"] for d in out["data"]] == [PICTURE, PICTURE]
    assert out["usage"] == {"input_tokens": 20, "output_tokens": 8000, "total_tokens": 8020}
    streamed = ori.answer(docs, stream=True)
    assert streamed.count(b"event: image_generation.completed") == 2


class _OpenRouter:
    def __init__(self):
        seen = self.seen = []

        class H(BaseHTTPRequestHandler):
            def log_message(self, *a):
                pass

            def do_GET(self):
                seen.append((self.path, self.headers.get("Authorization"), None))
                out = json.dumps({"data": [{"id": "black-forest-labs/flux.2-pro"}]}).encode()
                self.send_response(200)
                self.send_header("Content-Type", "application/json")
                self.send_header("Content-Length", str(len(out)))
                self.end_headers()
                self.wfile.write(out)

            def do_POST(self):
                body = json.loads(self.rfile.read(int(self.headers["Content-Length"])))
                seen.append((self.path, self.headers.get("Authorization"), body))
                if self.path.endswith("/images"):
                    doc = {"data": [{"b64_json": PICTURE}], "usage": {"cost": 0.03}}
                else:
                    doc = {"id": "x", "model": body["model"],
                           "usage": {"prompt_tokens": 12, "completion_tokens": 4000,
                                     "cost": 0.12},
                           "choices": [{"index": 0, "finish_reason": "stop", "message": {
                               "role": "assistant", "content": "", "images": [{
                                   "type": "image_url",
                                   "image_url": {"url": "data:image/png;base64," + PICTURE}}]}}]}
                out = json.dumps(doc).encode()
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


def _world(monkeypatch, tmp_path, up, *, keys=None, adapter="anthropic"):
    from harness.runtime import proxy as proxy_mod

    monkeypatch.setitem(proxy_mod.UPSTREAM, "openrouter", up.url + "/api/v1")
    led = Ledger(run_usd_ceiling=10.0, stage_usd_ceilings={}, envelope_usd=10.5)
    led.prices = prices.snapshot_for(["anthropic/claude-sonnet-5"])
    led.admit(call_id="call-i", stage="build", role="entry", model="anthropic/claude-sonnet-5")
    p = proxy_mod.Proxy(keys if keys is not None else {"ANTHROPIC_API_KEY": "sk-ant-x" * 4,
                                                       "OPENROUTER_API_KEY": KEY},
                        log_path=tmp_path / "proxy.jsonl", run_id="run-i", ledger=led).start()
    token, _ = p.state.mint(role="entry:moneyprinter", entry_id="moneyprinter",
                            call_id="call-i", adapter=adapter, images=True)
    return p, led, token


def _post(base, token, path, doc):
    req = urllib.request.Request(base + path, data=json.dumps(doc).encode(), method="POST",
                                 headers={"Authorization": "Bearer " + token,
                                          "Content-Type": "application/json"})
    try:
        with urllib.request.urlopen(req, timeout=20) as r:
            return r.status, json.loads(r.read())
    except urllib.error.HTTPError as e:
        return e.code, json.loads(e.read())


def _records(tmp_path):
    return [json.loads(x) for x in (tmp_path / "proxy.jsonl").read_text().splitlines()]


def test_images_api_on_an_openrouter_key(tmp_path, monkeypatch):
    up = _OpenRouter()
    p, led, token = _world(monkeypatch, tmp_path, up)
    try:
        code, out = _post(p.base_url, token, "/images/generations",
                          {"model": "gpt-image-2", "prompt": "a haskap", "n": 2,
                           "size": "1024x1024"})
    finally:
        p.stop()
        up.close()
    assert code == 200 and [d["b64_json"] for d in out["data"]] == [PICTURE, PICTURE]
    assert [s[0] for s in up.seen] == ["/api/v1/chat/completions"] * 2
    assert all(s[1] == "Bearer " + KEY for s in up.seen)
    assert up.seen[0][2]["model"] == "openai/gpt-image-2"
    rec = next(r for r in _records(tmp_path) if r.get("route") == "/images/generations")
    assert rec["provider"] == "openrouter" and rec["model"] == "openrouter/openai/gpt-image-2"
    assert rec["calculated_usd"] == pytest.approx(0.24)
    assert rec["reserved_usd"] >= 2 * 16384 * 3e-5
    assert led.outstanding["call-i"] == pytest.approx(0.24)


def test_openrouter_s_own_image_api_is_passed_on(tmp_path, monkeypatch):
    up = _OpenRouter()
    p, led, token = _world(monkeypatch, tmp_path, up, adapter="openrouter")
    try:
        code, out = _post(p.base_url, token, "/images",
                          {"model": "black-forest-labs/flux.2-pro", "prompt": "a schematic",
                           "n": 1, "aspect_ratio": "16:9"})
    finally:
        p.stop()
        up.close()
    assert code == 200 and out["data"][0]["b64_json"] == PICTURE
    path, auth, body = up.seen[0]
    assert path == "/api/v1/images" and auth == "Bearer " + KEY
    assert body["aspect_ratio"] == "16:9"
    rec = next(r for r in _records(tmp_path) if r.get("route") == "/images")
    assert rec["calculated_usd"] == pytest.approx(0.03)
    assert led.outstanding["call-i"] == pytest.approx(0.03)


@pytest.mark.parametrize("case", ["mask", "no-key", "unpriced"])
def test_what_cannot_be_made_is_refused_unsent(tmp_path, monkeypatch, case):
    up = _OpenRouter()
    p, _led, token = _world(monkeypatch, tmp_path, up, keys={
        "ANTHROPIC_API_KEY": "sk-ant-x" * 4} if case == "no-key" else None)
    doc = {"model": "gpt-image-2", "prompt": "x"}
    if case == "mask":
        doc.update(mask="data:image/png;base64,AA", images=[{"image_url": "data:image/png;"
                                                                         "base64,AA"}])
    if case == "unpriced":
        doc["model"] = "dall-e-9"
    try:
        code, out = _post(p.base_url, token, "/images/edits" if case == "mask"
                          else "/images/generations", doc)
    finally:
        p.stop()
        up.close()
    assert up.seen == [] and code in (400, 403)
    words = out["error"]["message"]
    assert {"mask": "a mask is not something", "no-key": "OpenRouter key",
            "unpriced": "no price is pinned"}[case] in words


# The public listings a picture tool reads first (generate_image's preflight) are fetched with
# no key, on an OpenRouter grant only.
def test_openrouter_s_public_listings_are_read_without_a_key(tmp_path, monkeypatch):
    up = _OpenRouter()
    p, _led, token = _world(monkeypatch, tmp_path, up, adapter="openrouter")
    other, _ = p.state.mint(role="entry:x", entry_id="x", call_id="call-i", adapter="anthropic")

    def get(tok, path):
        req = urllib.request.Request(p.base_url + path,
                                     headers={"Authorization": "Bearer " + tok})
        try:
            with urllib.request.urlopen(req, timeout=20) as r:
                return r.status, json.loads(r.read())
        except urllib.error.HTTPError as e:
            return e.code, None

    try:
        code, doc = get(token, "/images/models")
        code2, _ = get(token, "/images/models/black-forest-labs/flux.2-pro/endpoints")
        refused, _ = get(other, "/images/models")
        outside, _ = get(token, "/key")
    finally:
        p.stop()
        up.close()
    assert code == code2 == 200 and doc["data"][0]["id"] == "black-forest-labs/flux.2-pro"
    assert [s[:2] for s in up.seen] == [
        ("/api/v1/images/models", None),
        ("/api/v1/images/models/black-forest-labs/flux.2-pro/endpoints", None)]
    assert refused == 404 and outside == 404


def test_an_openrouter_picture_request_nested_past_the_parser_is_refused_as_not_json():
    deep = b"[" * 100000 + b"]" * 100000
    with pytest.raises(ori.ImageError):
        ori.read_native(deep)
    with pytest.raises(ori.ImageError):
        ori.plan(None, deep, "application/json", "openai/gpt-image-1")
