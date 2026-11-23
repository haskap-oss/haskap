# tests/providers/test_images.py
# Purpose: Checks an entry's images through Haskap's proxy (harness.runtime.images): a request
#   to OpenAI's Images API (generations as JSON, edits as multipart with its pictures) read for
#   its model and counts, the default model named in one that names none, its worst case from
#   the pinned prices, its cost from OpenAI's usage (a whole answer's or a stream's); and,
#   through the real proxy and ledger against a local OpenAI stand-in, that an entry grant on
#   another provider's route (Anthropic) has its images sent with the OpenAI key, reserved,
#   charged and recorded; that a grant whose entry does not make images, a model with no pinned
#   price and a request past the spending limit are refused unsent; that with no OpenAI key the
#   client is told to connect one; and that the provider's own image tool is let through for an
#   entry that makes images and refused for one that does not.
# Used by: pytest (scripts/run_tests.py collects it).
#
# Nothing is called or billed: the provider is a stand-in on loopback.

from __future__ import annotations

import json
import threading
import urllib.error
import urllib.request
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer

import pytest

from harness.record import prices
from harness.record.budget import Ledger
from harness.runtime import images

USAGE = {"input_tokens": 120, "output_tokens": 4000,
         "input_tokens_details": {"text_tokens": 20, "image_tokens": 100}}
OPENAI_KEY = "sk-standin-openai-key-xxxxxxxxxxxx"
BOUNDARY = "----standin1234"


def _multipart(fields: dict, files: list[tuple[str, str, bytes]]) -> bytes:
    out = b""
    for k, v in fields.items():
        out += (f"--{BOUNDARY}\r\nContent-Disposition: form-data; name=\"{k}\"\r\n\r\n{v}\r\n"
                .encode())
    for name, filename, data in files:
        out += (f"--{BOUNDARY}\r\nContent-Disposition: form-data; name=\"{name}\"; "
                f"filename=\"{filename}\"\r\nContent-Type: image/png\r\n\r\n").encode()
        out += data + b"\r\n"
    return out + f"--{BOUNDARY}--\r\n".encode()


# ------------------------------------------------------------------ reading and pricing

def test_a_json_request_is_read_and_given_the_default_model():
    req = images.read(json.dumps({"prompt": "a red barn", "n": 2}).encode(),
                      "application/json")
    assert (req.model, req.n, req.given, req.prompt_chars, req.stream) == (
        images.table()["default_model"], 2, 0, 10, False)
    assert json.loads(req.body)["model"] == images.table()["default_model"]


def test_a_multipart_edit_is_read_with_its_pictures_and_given_the_default_model():
    body = _multipart({"prompt": "make it blue", "size": "1024x1024"},
                      [("image[]", "a.png", b"\x89PNG1"), ("image[]", "b.png", b"\x89PNG2"),
                       ("mask", "m.png", b"\x89PNG3")])
    kind = f"multipart/form-data; boundary={BOUNDARY}"
    req = images.read(body, kind)
    assert (req.n, req.given, req.prompt_chars) == (1, 2, 12)
    assert req.content_type == kind
    again = images.read(req.body, kind)
    assert again.model == images.table()["default_model"] and again.given == 2


@pytest.mark.parametrize("body, kind", [
    (b"not json", "application/json"),
    (json.dumps({"prompt": "x", "n": 99}).encode(), "application/json"),
    (b"--x\r\n", "multipart/form-data"),
])
def test_what_cannot_be_bounded_is_refused(body, kind):
    with pytest.raises(images.ImageError):
        images.read(body, kind)


def test_its_worst_case_and_its_cost_come_from_the_pinned_prices():
    p = images.price_of("openai", "gpt-image-2")
    assert p is not None and images.price_of("openai", "no-such-model") is None
    req = images.read(json.dumps({"model": "gpt-image-2", "prompt": "x" * 100, "n": 2,
                                  "images": [{"image_url": "data:,"}]}).encode(),
                      "application/json")
    t = images.table()
    want = (100 * p.text_input + 1 * t["max_input_tokens_per_image"] * p.image_input
            + 2 * t["max_output_tokens_per_image"] * p.image_output) / 1e6
    assert images.worst_usd(p, req) == pytest.approx(want)
    assert images.cost(p, USAGE) == pytest.approx(
        (20 * p.text_input + 100 * p.image_input + 4000 * p.image_output) / 1e6)
    stream = (b"event: image_generation.partial_image\ndata: {\"b64_json\": \"x\"}\n\n"
              b"event: image_generation.completed\ndata: " + json.dumps(
                  {"type": "image_generation.completed", "usage": USAGE}).encode() + b"\n\n")
    assert images.usage_of(stream, True) == USAGE
    assert images.usage_of(json.dumps({"data": [], "usage": USAGE}).encode(), False) == USAGE
    assert images.hosted_made({"output": [{"type": "image_generation_call"},
                                          {"type": "message"}]}) == 1
    assert images.hosted_made({"type": "message"}) is None


def test_the_words_say_who_pays_or_what_to_connect():
    assert "OpenAI API key" in images.payer_words("openai")
    assert images.payer_words("") == images.CONNECT and "connect one" in images.CONNECT


# ------------------------------------------------------------------ through the proxy

class _OpenAI:
    def __init__(self):
        seen = self.seen = []

        class H(BaseHTTPRequestHandler):
            def log_message(self, *a):
                pass

            def do_POST(self):
                body = self.rfile.read(int(self.headers["Content-Length"]))
                seen.append((self.path, {k.lower(): v for k, v in self.headers.items()}, body))
                out = json.dumps({"created": 1, "data": [{"b64_json": "aW1n"}],
                                  "usage": USAGE}).encode()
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


def _world(monkeypatch, tmp_path, up, *, keys=None, run=5.0, makes_images=True):
    from harness.runtime import proxy as proxy_mod

    monkeypatch.setitem(proxy_mod.UPSTREAM, "openai", up.url)
    led = Ledger(run_usd_ceiling=run, stage_usd_ceilings={}, envelope_usd=run * 1.1)
    led.prices = prices.snapshot_for(["anthropic/claude-sonnet-5"])
    led.admit(call_id="call-i", stage="build", role="entry",
              model="anthropic/claude-sonnet-5")
    secrets_map = keys if keys is not None else {"ANTHROPIC_API_KEY": "sk-ant-x" * 4,
                                                 "OPENAI_API_KEY": OPENAI_KEY}
    p = proxy_mod.Proxy(secrets_map, log_path=tmp_path / "proxy.jsonl", run_id="run-i",
                        ledger=led).start()
    token, _ = p.state.mint(role="entry:impeccable", entry_id="impeccable",
                            call_id="call-i", adapter="anthropic", images=makes_images)
    return p, led, token


def _post(base, token, path, body: bytes, kind="application/json"):
    req = urllib.request.Request(base + path, data=body, method="POST",
                                 headers={"Authorization": f"Bearer {token}",
                                          "Content-Type": kind})
    try:
        with urllib.request.urlopen(req, timeout=20) as r:
            return r.status, r.read()
    except urllib.error.HTTPError as e:
        return e.code, e.read()


def _records(tmp_path):
    return [json.loads(x) for x in (tmp_path / "proxy.jsonl").read_text().splitlines()]


def test_an_entrys_images_are_paid_by_the_openai_key_and_metered(tmp_path, monkeypatch):
    up = _OpenAI()
    p, led, token = _world(monkeypatch, tmp_path, up)
    try:
        code, out = _post(p.base_url, token, "/images/generations",
                          json.dumps({"model": "gpt-image-2", "prompt": "a barn"}).encode())
    finally:
        p.stop()
        up.close()
    assert code == 200 and json.loads(out)["data"][0]["b64_json"] == "aW1n"
    path, headers, body = up.seen[0]
    assert path == "/images/generations"
    assert headers["authorization"] == f"Bearer {OPENAI_KEY}" and token not in str(headers)
    assert json.loads(body)["model"] == "gpt-image-2"
    rec = _records(tmp_path)[0]
    price = images.price_of("openai", "gpt-image-2")
    assert rec["provider"] == "openai" and rec["model"] == "openai/gpt-image-2"
    assert rec["calculated_usd"] == pytest.approx(images.cost(price, USAGE))
    assert rec["reserved_usd"] >= rec["calculated_usd"]
    assert led.outstanding["call-i"] == pytest.approx(images.cost(price, USAGE))


def test_a_multipart_edit_reaches_openai_whole(tmp_path, monkeypatch):
    up = _OpenAI()
    p, _led, token = _world(monkeypatch, tmp_path, up)
    body = _multipart({"model": "gpt-image-1.5", "prompt": "blue"},
                      [("image[]", "a.png", b"\x89PNG\x00\x01binary")])
    kind = f"multipart/form-data; boundary={BOUNDARY}"
    try:
        code, _out = _post(p.base_url, token, "/images/edits", body, kind)
    finally:
        p.stop()
        up.close()
    assert code == 200
    path, headers, sent = up.seen[0]
    assert path == "/images/edits" and headers["content-type"] == kind and sent == body
    assert _records(tmp_path)[0]["model"] == "openai/gpt-image-1.5"


@pytest.mark.parametrize("case", ["not-images", "no-price", "no-key", "spent"])
def test_what_may_not_be_sent_is_refused_unsent(tmp_path, monkeypatch, case):
    up = _OpenAI()
    kw = {"makes_images": case != "not-images",
          "keys": {"ANTHROPIC_API_KEY": "sk-ant-x" * 4} if case == "no-key" else None,
          "run": 1.0 if case == "spent" else 5.0}
    p, led, token = _world(monkeypatch, tmp_path, up, **kw)
    if case == "spent":
        led.usd = 1.05
    model = "dall-e-9" if case == "no-price" else "gpt-image-2"
    try:
        code, out = _post(p.base_url, token, "/images/generations",
                          json.dumps({"model": model, "prompt": "a barn"}).encode())
    finally:
        p.stop()
        up.close()
    assert up.seen == []
    assert code in (400, 403)
    words = json.loads(out)["error"]["message"]
    if case == "no-key":
        assert images.CONNECT in words
    elif case == "not-images":
        assert "does not make images" in words
    elif case == "no-price":
        assert "no price is pinned" in words


def test_the_providers_own_image_tool_is_only_for_an_entry_that_makes_images():
    from types import SimpleNamespace

    from harness.entries import run as entry_run
    from harness.runtime import proxy as proxy_mod

    state = proxy_mod.ProxyState({}, generations={})
    M = SimpleNamespace(network=SimpleNamespace(hosted_search=False),
                        models=SimpleNamespace(connections={"api_key": "proxy"}))
    tok, _ = entry_run._model_grant(M, state, "codex", "openai", "api_key", "c", images=True)
    assert "image_generation" in state.grant_for(tok).hosted_tools
    assert state.grant_for(tok).images is True
    tok2, _ = entry_run._model_grant(M, state, "codex", "openai", "api_key", "c")
    assert "image_generation" not in state.grant_for(tok2).hosted_tools
    assert images.hosted_bound()["taken"] == images.table()["max_images_per_request"]


def test_an_image_request_nested_past_the_parser_is_refused_as_not_json():
    deep = b"[" * 100000 + b"]" * 100000
    with pytest.raises(images.ImageError):
        images.read(deep, "application/json")
