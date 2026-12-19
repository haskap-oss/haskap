# tests/providers/test_local_models.py
# Purpose: The Local model connection (harness.providers.local_models) against a stand-in
#   OpenAI-compatible server (the shape llama.cpp's server, Ollama and vLLM serve): its setup
#   in Settings (address and model names, a key only when the server needs one), the check of
#   its model list, the connection's state, and a request through Haskap's real proxy on an
#   entry's grant: sent to the saved address with no key (or the saved one), counted, recorded
#   with its model and family, priced at $0, refused unsent when not set up. Also each local
#   model's family (the weights', read from its name; never "local"), and the names a client
#   is given for the run's model (Grant.model_names), read back by the proxy.
# Used by: pytest (scripts/run_tests.py collects it).

from __future__ import annotations

import json
import threading
import urllib.error
import urllib.request
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from types import SimpleNamespace
from typing import ClassVar

import pytest

from harness import providers
from harness.providers import local_models, wire
from harness.review.families import UNKNOWN_FAMILY, model_family
from harness.runtime import proxy


# A stand-in OpenAI-compatible server: /v1/models and /v1/chat/completions; with ``key`` set
# it refuses a request without "Authorization: Bearer <key>", as llama.cpp's --api-key does.
class Server(BaseHTTPRequestHandler):
    seen: ClassVar[list[dict]] = []
    key: ClassVar[str] = ""
    served: ClassVar[tuple[str, ...]] = ("qwen3-coder:30b", "gpt-oss-20b")

    def _allowed(self) -> bool:
        if not Server.key:
            return True
        return self.headers.get("Authorization") == f"Bearer {Server.key}"

    def _send(self, status: int, doc: dict) -> None:
        out = json.dumps(doc).encode()
        self.send_response(status)
        self.send_header("Content-Type", "application/json")
        self.send_header("Content-Length", str(len(out)))
        self.end_headers()
        self.wfile.write(out)

    def do_GET(self):
        Server.seen.append({"method": "GET", "path": self.path,
                            "auth": self.headers.get("Authorization")})
        if not self._allowed():
            return self._send(401, {"error": {"message": "Invalid API Key"}})
        if self.path != "/v1/models":
            return self._send(404, {"error": {"message": "not found"}})
        self._send(200, {"object": "list", "data": [{"id": m, "object": "model"}
                                                    for m in Server.served]})

    def do_POST(self):
        body = json.loads(self.rfile.read(int(self.headers.get("Content-Length") or 0)) or b"{}")
        Server.seen.append({"method": "POST", "path": self.path, "body": body,
                            "auth": self.headers.get("Authorization")})
        if not self._allowed():
            return self._send(401, {"error": {"message": "Invalid API Key"}})
        self._send(200, {"id": "c1", "object": "chat.completion", "created": 1,
                         "model": body.get("model"),
                         "choices": [{"index": 0, "finish_reason": "stop",
                                      "message": {"role": "assistant", "content": "hello"}}],
                         "usage": {"prompt_tokens": 7, "completion_tokens": 2,
                                   "total_tokens": 9}})

    def log_message(self, *a):
        pass


@pytest.fixture
def server():
    Server.seen, Server.key = [], ""
    srv = ThreadingHTTPServer(("127.0.0.1", 0), Server)
    threading.Thread(target=srv.serve_forever, daemon=True).start()
    yield f"http://127.0.0.1:{srv.server_address[1]}/v1"
    srv.shutdown()
    srv.server_close()


# ------------------------------------------------------------------ setup and check

@pytest.mark.parametrize("address,said", [
    ("ftp://127.0.0.1/v1", "http:// or https://"),
    ("127.0.0.1:8080", "http:// or https://"),
    ("http://user:pw@127.0.0.1:8080/v1", "user name or password"),
    ("http://127.0.0.1:8080/v1?x=1", "query"),
    ("http://127.0.0.1:notaport/v1", "not a URL"),
])
def test_an_address_that_is_not_a_servers_is_refused(address, said):
    with pytest.raises(local_models.LocalModelError, match=said):
        local_models.clean_address(address)


def test_the_setup_is_saved_read_and_cleared_without_a_key(server):
    assert local_models.load() is None and local_models.base_url() == ""
    setup = local_models.save(server + "/", ["qwen3-coder:30b", "qwen3-coder:30b",
                                              "gpt-oss-20b"])
    assert setup.address == server and setup.models == ("qwen3-coder:30b", "gpt-oss-20b")
    assert local_models.load() == setup
    assert local_models.refs() == ["local/qwen3-coder:30b", "local/gpt-oss-20b"]
    # The file holds the address and the models: nothing secret.
    assert set(json.loads(local_models._path().read_text(encoding="utf-8"))) == {"address", "models"}
    with pytest.raises(local_models.LocalModelError, match="at least one model"):
        local_models.save(server, [])
    local_models.clear()
    assert local_models.load() is None


def test_the_check_reads_the_servers_model_list_and_sends_a_key_only_when_saved(server):
    local_models.save(server, ["qwen3-coder:30b"])
    got = local_models.check(key="")
    assert got == {"ok": True, "served": ["gpt-oss-20b", "qwen3-coder:30b"], "missing": [],
                   "reason": ""}
    assert Server.seen[-1] == {"method": "GET", "path": "/v1/models", "auth": None}
    missing = local_models.check(names=["llama3.1:8b"], key="")
    assert not missing["ok"] and missing["missing"] == ["llama3.1:8b"]
    # A server started with a key: refused without it, read with it.
    Server.key = "sk-local-0123456789abcdef"
    assert "asks for a key" in local_models.check(key="")["reason"]
    assert local_models.check(key=Server.key)["ok"]
    assert Server.seen[-1]["auth"] == f"Bearer {Server.key}"


def test_an_unreachable_server_is_said_plainly():
    got = local_models.check("http://127.0.0.1:9/v1", ["m"], key="")
    assert not got["ok"] and "could not be reached" in got["reason"]


def test_the_connection_is_set_up_by_its_address_and_models(server):
    from harness.providers import accounts

    r = accounts.routes()["local"]
    # Nothing saved: the card starts on Haskap's way, so it says to download a model.
    assert not r.connected and "Download a local model" in r.reason
    # A saved server of one's own is the way then.
    local_models.save(server, ["qwen3-coder:30b"])
    r = accounts.routes()["local"]
    assert r.connected and r.usable and r.offered == frozenset({"qwen3-coder:30b"})
    from harness.providers import availability

    assert availability.route_models("local") == ["local/qwen3-coder:30b"]
    # Disconnect forgets the server.
    accounts.disconnect("local")
    assert local_models.load() is None
    assert not accounts.routes()["local"].connected


def test_its_card_and_adapter():
    a = providers.adapter("local")
    assert a is not None and a.protocols == (wire.OPENAI_CHAT,) and a.env == local_models.KEY_ENV
    assert a.base_url == "" and a.route == providers.API
    # No key, no Authorization header.
    assert "Authorization" not in a.headers("")
    assert a.headers("sk-x")["Authorization"] == "Bearer sk-x"
    assert any(c["id"] == "local" for c in providers.cards())


# ------------------------------------------------------------------ family

@pytest.mark.parametrize("model,family", [
    ("local/gpt-oss-20b", "openai"), ("local/glm-4.7-flash", "zai"),
    ("local/kimi-k2", "moonshot"), ("local/qwen3-coder:30b", "alibaba"),
    ("local/Qwen/Qwen3-Coder-30B-A3B-Instruct", "alibaba"), ("local/llama3.1:8b", "meta"),
    ("local/devstral-small-2", "mistral"), ("local/gemma3:12b", "google"),
    ("local/deepseek-r1:14b", "deepseek"), ("local/phi4-mini", "microsoft"),
    ("local/my-finetune", UNKNOWN_FAMILY), ("local/gpt-4o-mirror", UNKNOWN_FAMILY),
])
def test_a_local_models_family_is_its_weights_never_local(model, family):
    assert model_family(model) == family
    assert providers.family_of(model) == family
    assert model_family(model) != "local"


# ------------------------------------------------------------------ through the proxy

def _post(base: str, token: str, model: str) -> tuple[int, dict]:
    req = urllib.request.Request(base + "/chat/completions", data=json.dumps({
        "model": model, "max_tokens": 50,
        "messages": [{"role": "user", "content": "hi"}]}).encode(),
        headers={"Authorization": f"Bearer {token}", "Content-Type": "application/json"})
    try:
        with urllib.request.urlopen(req, timeout=20) as r:
            return r.status, json.loads(r.read())
    except urllib.error.HTTPError as e:
        return e.code, json.loads(e.read() or b"{}")


@pytest.fixture
def allowed(monkeypatch):
    # The connection's switch and the provider's rules allow the request.
    from harness.runtime import dispatch_gate

    monkeypatch.setattr(dispatch_gate, "decide", lambda *a, **k: SimpleNamespace(
        ok=True, billing="api", state="on", reason="", code=""))


def test_an_entrys_request_goes_to_the_saved_address_counted_and_free(server, allowed):
    from harness.record import prices

    local_models.save(server, ["qwen3-coder:30b"])
    with proxy.Proxy({}, generations={}) as p:
        token, _gid = p.state.mint(role="entry:mini-swe-agent", entry_id="mini-swe-agent",
                                  ttl=60, adapter="local")
        status, doc = _post(p.base_url, token, "qwen3-coder:30b")
        assert status == 200, doc
        assert doc["choices"][0]["message"]["content"] == "hello"
        call = p.state.calls[-1]
    sent = [s for s in Server.seen if s["method"] == "POST"]
    # At the saved address, Chat Completions, with no key at all (none is saved).
    assert [s["path"] for s in sent] == ["/v1/chat/completions"] and sent[0]["auth"] is None
    assert sent[0]["body"]["model"] == "qwen3-coder:30b"
    # Recorded with its model and family, priced at $0.
    assert (call.provider, call.model, call.status) == ("local", "local/qwen3-coder:30b", 200)
    assert call.family == "alibaba"
    assert call.calculated_usd == 0.0 and not call.usage_unknown
    assert prices.OWN_SERVER.cost(prices.Usage(prompt=7, output=2)) == 0.0


def test_a_saved_key_is_sent_and_never_reaches_the_entry(server, allowed):
    Server.key = "sk-local-0123456789abcdef"
    local_models.save(server, ["qwen3-coder:30b"])
    with proxy.Proxy({local_models.KEY_ENV: Server.key}, generations={}) as p:
        token, _ = p.state.mint(role="entry:e", entry_id="e", ttl=60, adapter="local")
        status, _doc = _post(p.base_url, token, "qwen3-coder:30b")
    assert status == 200
    post = [s for s in Server.seen if s["method"] == "POST"][-1]
    assert post["auth"] == f"Bearer {Server.key}" and token not in json.dumps(post)


def test_a_local_model_that_is_not_set_up_is_refused_unsent(allowed):
    with proxy.Proxy({}, generations={}) as p:
        token, _ = p.state.mint(role="entry:e", entry_id="e", ttl=60, adapter="local")
        status, doc = _post(p.base_url, token, "qwen3-coder:30b")
    assert status == 502 and "not set up" in json.dumps(doc)


def test_the_runs_request_limit_holds_on_a_local_model(server, allowed, monkeypatch):
    from harness.subscription import request_limit

    local_models.save(server, ["qwen3-coder:30b"])
    taken = []
    monkeypatch.setattr(request_limit, "take_one", lambda rid, note=None: (
        taken.append(rid) or ("this run reached its limit of 1 model request; not sent"
                              if len(taken) > 1 else "")))
    with proxy.Proxy({}, generations={}) as p:
        token, _ = p.state.mint(role="entry:e", entry_id="e", ttl=60, adapter="local")
        assert _post(p.base_url, token, "qwen3-coder:30b")[0] == 200
        status, doc = _post(p.base_url, token, "qwen3-coder:30b")
    assert status == 400 and "limit" in json.dumps(doc)
    assert len([s for s in Server.seen if s["method"] == "POST"]) == 1


def test_a_name_given_for_the_runs_model_is_read_back_as_it(server, allowed):
    # AIDE is given "haskap-run-model" for a model whose own name its rule would send to
    # OpenAI's address; the proxy reads it back as the run's model on this grant alone.
    local_models.save(server, ["gpt-oss-20b"])
    with proxy.Proxy({}, generations={}) as p:
        token, gid = p.state.mint(role="entry:aide", entry_id="aide", ttl=60, adapter="local")
        with pytest.raises(ValueError, match="must stand for"):
            p.state.name_models(gid, {"haskap-run-model": "another-model"}, "gpt-oss-20b")
        assert p.state.name_models(gid, {"haskap-run-model": "gpt-oss-20b"}, "gpt-oss-20b")
        assert _post(p.base_url, token, "haskap-run-model")[0] == 200
        other, _ = p.state.mint(role="entry:e", entry_id="e", ttl=60, adapter="local")
        _post(p.base_url, other, "haskap-run-model")
        assert p.state.calls[-2].model == "local/gpt-oss-20b"
    sent = [s["body"]["model"] for s in Server.seen if s["method"] == "POST"]
    # Another grant's request keeps its name as sent.
    assert sent == ["gpt-oss-20b", "haskap-run-model"]
