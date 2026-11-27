# tests/providers/test_embeddings_route.py
# Purpose: Checks Haskap's embeddings route (harness.runtime.embeddings, the proxy's
#   _embeddings): an entry's OpenAI embeddings request (/embeddings) on its grant. One of
#   OpenAI's own embedding models with an OpenAI API key connected is sent to OpenAI on that key
#   (token ids too), reserved at its worst case and charged from its usage; anything else (a
#   plan's run, no OpenAI key, another model) is answered by Haskap's own embedding model on
#   this computer at $0, nothing sent, in floats or base64 and cut to the dimensions asked;
#   token ids with no OpenAI key, and requests it cannot read, are refused unsent.
# Used by: pytest (scripts/run_tests.py collects it).
#
# Nothing is called or billed: OpenAI is a stand-in on loopback, and Haskap's embedding model's
# worker is a stand-in (tests/tool_search covers the real one) unless it is installed, when
# the last test uses it.

from __future__ import annotations

import array
import base64
import json
import math
import struct
import threading
import urllib.error
import urllib.request
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path

import pytest

from harness.record import prices
from harness.record.budget import Ledger
from harness.runtime import embeddings
from harness.tool_search import runtime as ts_runtime
from harness.tool_search import worker as ts_worker

KEY = "sk-standin-openai-key-never-real-0000"
TEXTS = ["Haskap berries ripen in early summer.", "Honeysuckle is a close relative."]


def test_requests_prices_and_bounds():
    req = embeddings.read(json.dumps({"model": "text-embedding-3-small",
                                      "input": TEXTS}).encode())
    assert req.texts == tuple(TEXTS) and req.encoding == "float" and req.count == 2
    raw = json.dumps({"model": "text-embedding-3-small", "input": [[1, 2, 3], [4]]}).encode()
    tok = embeddings.read(raw)
    assert tok.texts == () and tok.token_inputs == 2
    assert embeddings.worst_usd(0.02, raw, tok) == pytest.approx(4 * 0.02 / 1e6)
    assert embeddings.price_of("text-embedding-3-large") == 0.13
    assert embeddings.price_of("nomic-embed-text") is None
    assert embeddings.shortened([3.0, 4.0, 12.0], 2) == pytest.approx([0.6, 0.8])
    for bad in ({"input": "x"}, {"model": "m", "input": 3}, {"model": "m", "input": []},
                {"model": "m", "input": "x", "encoding_format": "hex"},
                {"model": "m", "input": "x", "dimensions": 0}):
        with pytest.raises(embeddings.EmbeddingError):
            embeddings.read(json.dumps(bad).encode())


class _OpenAI:
    def __init__(self):
        seen = self.seen = []

        class H(BaseHTTPRequestHandler):
            def log_message(self, *a):
                pass

            def do_POST(self):
                body = json.loads(self.rfile.read(int(self.headers["Content-Length"])))
                seen.append((self.path, self.headers.get("Authorization"), body))
                n = len(body["input"]) if isinstance(body["input"], list) else 1
                out = json.dumps({"object": "list", "model": body["model"],
                                  "data": [{"object": "embedding", "index": i,
                                            "embedding": [0.1, 0.2]} for i in range(n)],
                                  "usage": {"prompt_tokens": 17, "total_tokens": 17}}).encode()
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


def _world(monkeypatch, tmp_path, up, *, keys=None, adapter="anthropic", makes=True):
    from harness.runtime import proxy as proxy_mod

    monkeypatch.setitem(proxy_mod.UPSTREAM, "openai", up.url + "/v1")
    led = Ledger(run_usd_ceiling=5.0, stage_usd_ceilings={}, envelope_usd=5.5)
    led.prices = prices.snapshot_for(["anthropic/claude-sonnet-5"])
    led.admit(call_id="call-e", stage="build", role="entry", model="anthropic/claude-sonnet-5")
    p = proxy_mod.Proxy(keys if keys is not None else {"ANTHROPIC_API_KEY": "sk-ant-x" * 4,
                                                       "OPENAI_API_KEY": KEY},
                        log_path=tmp_path / "proxy.jsonl", run_id="run-e", ledger=led).start()
    token, _ = p.state.mint(role="entry:paper-qa", entry_id="paper-qa", call_id="call-e",
                            adapter=adapter, embeddings=makes)
    return p, led, token


def _post(base, token, doc, path="/embeddings"):
    req = urllib.request.Request(base + path, data=json.dumps(doc).encode(), method="POST",
                                 headers={"Authorization": "Bearer " + token,
                                          "Content-Type": "application/json"})
    try:
        with urllib.request.urlopen(req, timeout=30) as r:
            return r.status, r.read()
    except urllib.error.HTTPError as e:
        return e.code, e.read()


def _records(tmp_path):
    return [json.loads(x) for x in (tmp_path / "proxy.jsonl").read_text().splitlines()]


# Haskap's embedding model, stood in: a unit vector of 8 values per text, from its length.
@pytest.fixture
def local_model(monkeypatch, tmp_path):
    rt = ts_runtime.Runtime(home=tmp_path / "ts", engine=tmp_path / "ts" / "engine",
                            model=tmp_path / "ts" / "model", revision="r", query_prompt="")
    asked = []

    def fake(rt_, texts, *, query, seconds=120.0):
        asked.append((list(texts), query))
        out = []
        for t in texts:
            v = [float(len(t) % (i + 2) + 1) for i in range(8)]
            n = math.sqrt(sum(x * x for x in v))
            out.append(array.array("f", [x / n for x in v]))
        return out

    monkeypatch.setattr(ts_runtime, "find", lambda: rt)
    monkeypatch.setattr(ts_worker, "embed", fake)
    return asked


def test_openai_models_are_paid_by_the_openai_key_and_metered(tmp_path, monkeypatch):
    up = _OpenAI()
    p, led, token = _world(monkeypatch, tmp_path, up)
    try:
        code, out = _post(p.base_url, token, {"model": "text-embedding-3-small",
                                              "input": TEXTS})
        code2, _ = _post(p.base_url, token, {"model": "text-embedding-3-small",
                                             "input": [[1, 2, 3]]}, path="/v1/embeddings")
    finally:
        p.stop()
        up.close()
    assert code == 200 and code2 == 200 and len(json.loads(out)["data"]) == 2
    path, auth, body = up.seen[0]
    assert path == "/v1/embeddings" and auth == "Bearer " + KEY and body["input"] == TEXTS
    assert up.seen[1][2]["input"] == [[1, 2, 3]]
    recs = [r for r in _records(tmp_path) if r.get("route") in embeddings.ROUTES]
    assert recs and all(r["provider"] == "openai" for r in recs)
    assert recs[0]["model"] == "openai/text-embedding-3-small"
    assert recs[0]["calculated_usd"] == pytest.approx(17 * 0.02 / 1e6, abs=1e-9)
    assert led.outstanding["call-e"] == pytest.approx(2 * 17 * 0.02 / 1e6, abs=1e-9)


@pytest.mark.parametrize("case", ["no-key", "other-model"])
def test_anything_else_is_answered_by_haskaps_own_model_unsent(tmp_path, monkeypatch,
                                                                local_model, case):
    up = _OpenAI()
    keys = {"ANTHROPIC_API_KEY": "sk-ant-x" * 4} if case == "no-key" else None
    p, _led, token = _world(monkeypatch, tmp_path, up, keys=keys)
    model = "nomic-embed-text" if case == "other-model" else "text-embedding-3-small"
    try:
        code, out = _post(p.base_url, token, {"model": model, "input": TEXTS,
                                              "dimensions": 4})
        code64, out64 = _post(p.base_url, token, {"model": model, "input": TEXTS[0],
                                                  "encoding_format": "base64"})
    finally:
        p.stop()
        up.close()
    assert up.seen == []
    assert code == 200, out
    got = json.loads(out)
    assert got["model"] == "Qwen3-Embedding-0.6B" and len(got["data"]) == 2
    vec = got["data"][0]["embedding"]
    assert len(vec) == 4 and sum(x * x for x in vec) == pytest.approx(1.0, abs=1e-5)
    assert local_model[0] == (TEXTS, False)
    b64 = json.loads(out64)["data"][0]["embedding"]
    values = struct.unpack("<8f", base64.b64decode(b64))
    assert sum(x * x for x in values) == pytest.approx(1.0, abs=1e-5)
    recs = [r for r in _records(tmp_path) if r.get("route") == "/embeddings"
            and r.get("provider") == "local"]
    assert len(recs) == 2 and {r["calculated_usd"] for r in recs} == {0.0}
    assert recs[0]["model"] == "local/Qwen3-Embedding-0.6B"


def test_token_ids_without_an_openai_key_and_no_model_are_refused_unsent(tmp_path, monkeypatch,
                                                                          local_model):
    up = _OpenAI()
    p, _led, token = _world(monkeypatch, tmp_path, up, keys={"ANTHROPIC_API_KEY": "sk-ant-x" * 4})
    try:
        code, out = _post(p.base_url, token, {"model": "text-embedding-3-small",
                                              "input": [[1, 2]]})
        monkeypatch.setattr(ts_runtime, "find", lambda: None)
        code2, out2 = _post(p.base_url, token, {"model": "x", "input": "hi"})
        code3, _ = _post(p.base_url, "hx-not-a-grant", {"model": "x", "input": "hi"})
    finally:
        p.stop()
        up.close()
    assert up.seen == [] and local_model == []
    assert code == 400 and "token ids" in json.loads(out)["error"]["message"]
    assert code2 == 400 and "not installed" in json.loads(out2)["error"]["message"]
    assert code3 == 403


@pytest.mark.skipif(ts_runtime.find() is None, reason="Haskap's embedding model is not "
                                                       "installed here")
def test_haskaps_installed_model_answers_with_its_real_vectors():
    req = embeddings.read(json.dumps({"model": "x", "input": TEXTS}).encode())
    out, tokens = embeddings.answer_locally(req)
    got = json.loads(out)
    a, b = (d["embedding"] for d in got["data"])
    assert len(a) == 1024 and tokens > 0
    assert sum(x * y for x, y in zip(a, b, strict=True)) < 0.99
    assert Path(ts_runtime.find().model).is_dir()


def test_an_entry_that_does_not_make_embeddings_is_refused_unsent(tmp_path, monkeypatch,
                                                                   local_model):
    up = _OpenAI()
    p, _led, token = _world(monkeypatch, tmp_path, up, makes=False)
    try:
        code, out = _post(p.base_url, token, {"model": "text-embedding-3-small", "input": "x"})
    finally:
        p.stop()
        up.close()
    assert code == 403 and up.seen == [] and local_model == []
    assert "network.embeddings" in json.loads(out)["error"]["message"]
