# tests/providers/test_local_params.py
# Purpose: The Local model connection's per-model advanced generation settings
#   (harness.providers.local_models: clean_params, save_params/load_params/params_for,
#   runtime_kind, param_support, params_view) and how the proxy applies them on the local chat
#   path only (harness.runtime.proxy._local_sampling / _sampling_record): each set field to the
#   right wire name per runtime, a set field overriding the caller, Auto injecting nothing (so the
#   existing thinking guard still runs), Off disabling thinking, range validation, every value
#   recorded in the run's proxy record, and non-local connections left byte-for-byte untouched.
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

from harness.providers import local_models
from harness.runtime import proxy


# A stand-in OpenAI-compatible server that echoes each request body back (so a test can read the
# fields the proxy wrote), and whose /v1/models owned_by names a runtime for runtime_kind().
class Echo(BaseHTTPRequestHandler):
    seen: ClassVar[list[dict]] = []
    owned_by: ClassVar[str] = ""

    def _send(self, status, doc):
        out = json.dumps(doc).encode()
        self.send_response(status)
        self.send_header("Content-Type", "application/json")
        self.send_header("Content-Length", str(len(out)))
        self.end_headers()
        self.wfile.write(out)

    def do_GET(self):
        row = {"id": "qwen3-coder:30b", "object": "model"}
        if Echo.owned_by:
            row["owned_by"] = Echo.owned_by
        self._send(200, {"object": "list", "data": [row]})

    def do_POST(self):
        body = json.loads(self.rfile.read(int(self.headers.get("Content-Length") or 0)) or b"{}")
        Echo.seen.append(body)
        self._send(200, {"id": "c1", "object": "chat.completion", "created": 1,
                         "model": body.get("model"),
                         "choices": [{"index": 0, "finish_reason": "stop",
                                      "message": {"role": "assistant", "content": "hi"}}],
                         "usage": {"prompt_tokens": 5, "completion_tokens": 2, "total_tokens": 7}})

    def log_message(self, *a):
        pass


@pytest.fixture
def server():
    Echo.seen, Echo.owned_by = [], ""
    srv = ThreadingHTTPServer(("127.0.0.1", 0), Echo)
    threading.Thread(target=srv.serve_forever, daemon=True).start()
    yield f"http://127.0.0.1:{srv.server_address[1]}/v1"
    srv.shutdown()
    srv.server_close()


@pytest.fixture(autouse=True)
def _fresh_caches():
    # The own-server runtime/budget reads are cached; start each test clean.
    local_models._RUNTIME_KIND_SEEN.clear()
    local_models._BUDGET_SEEN.clear()
    yield


# ------------------------------------------------------------------ validation and storage

@pytest.mark.parametrize("values,said", [
    ({"temperature": 3}, "temperature must be between 0"),
    ({"top_p": 2}, "top p must be between 0"),
    ({"min_p": -0.1}, "min p must be between 0"),
    ({"top_k": -1}, "top k must be between 0"),
    ({"max_output_tokens": 0}, "max output tokens must be between 1"),
    ({"temperature": "warm"}, "temperature must be a number"),
    ({"thinking": "loads"}, "thinking budget must be a number"),
    ({"thinking": 10 ** 9}, "thinking budget must be between 0"),
])
def test_a_value_out_of_range_is_refused(values, said):
    with pytest.raises(local_models.LocalModelError, match=said):
        local_models.clean_params(values)


def test_auto_fields_are_dropped_and_off_or_a_budget_is_kept():
    # A field left blank/None/"auto" is unset; Off and a budget are kept; 0 tokens reads as Off.
    clean = local_models.clean_params({"temperature": 0.7, "top_p": "", "top_k": None,
                                       "min_p": "auto", "max_output_tokens": 2048,
                                       "thinking": 1500})
    assert clean == {"temperature": 0.7, "max_output_tokens": 2048, "thinking": 1500}
    assert local_models.clean_params({"thinking": "off"}) == {"thinking": "off"}
    assert local_models.clean_params({"thinking": 0}) == {"thinking": "off"}
    assert local_models.clean_params({}) == {}


def test_settings_are_saved_per_model_and_read_back(server):
    local_models.save(server, ["qwen3-coder:30b", "gpt-oss-20b"])
    local_models.save_params("qwen3-coder:30b", {"temperature": 0.3, "thinking": "off"})
    local_models.save_params("gpt-oss-20b", {"top_p": 0.9})
    assert local_models.params_for("qwen3-coder:30b") == {"temperature": 0.3, "thinking": "off"}
    assert local_models.params_for("gpt-oss-20b") == {"top_p": 0.9}
    # The ``local/`` prefix is stripped, and an unset model is empty.
    assert local_models.params_for("local/gpt-oss-20b") == {"top_p": 0.9}
    assert local_models.params_for("other") == {}
    # The file holds no secret.
    assert set(json.loads(local_models._params_path().read_text(encoding="utf-8"))) == {"qwen3-coder:30b", "gpt-oss-20b"}
    # An empty set clears one model only.
    local_models.save_params("gpt-oss-20b", {})
    assert local_models.params_for("gpt-oss-20b") == {}
    assert local_models.params_for("qwen3-coder:30b") == {"temperature": 0.3, "thinking": "off"}
    # Disconnect forgets the tuning too.
    local_models.clear()
    assert local_models.load_params() == {}


def test_a_bad_model_name_is_refused():
    with pytest.raises(local_models.LocalModelError, match="not a model name"):
        local_models.save_params("has space", {"temperature": 0.5})


# ------------------------------------------------------------------ the runtime matrix

def test_each_runtime_reads_the_fields_it_supports():
    full = {"temperature", "top_p", "top_k", "min_p", "max_output_tokens"}
    assert local_models._PARAM_SUPPORT["llama_cpp"] == full
    assert local_models._PARAM_SUPPORT["vllm"] == full
    assert local_models._PARAM_SUPPORT["server"] == full
    # Ollama's OpenAI endpoint reads neither top_k nor min_p.
    assert local_models._PARAM_SUPPORT["ollama"] == {"temperature", "top_p", "max_output_tokens"}


@pytest.mark.parametrize("owned_by,kind", [
    ("llamacpp", "llama_cpp"), ("vllm", "vllm"), ("library", "ollama"), ("", "server")])
def test_an_own_servers_runtime_is_read_from_its_model_list(server, owned_by, kind):
    Echo.owned_by = owned_by
    local_models.save(server, ["qwen3-coder:30b"])
    assert local_models.runtime_kind() == kind


def test_the_panel_view_greys_what_the_runtime_lacks(server, monkeypatch):
    local_models.save(server, ["qwen3-coder:30b"])
    monkeypatch.setattr(local_models, "runtime_kind", lambda: "ollama")
    monkeypatch.setattr(local_models, "thinking_budget_field", lambda: "")
    view = local_models.params_view()
    assert view["ready"] and view["kind"] == "ollama" and view["models"] == ["qwen3-coder:30b"]
    by = {f["id"]: f for f in view["fields"]}
    assert by["temperature"]["supported"] and by["temperature"]["wire"] == "temperature"
    assert not by["top_k"]["supported"] and not by["min_p"]["supported"]
    assert not view["thinking"]["supported"]
    # An own server whose runtime is unnamed offers top_k/min_p, but marked unsure.
    monkeypatch.setattr(local_models, "runtime_kind", lambda: "server")
    by = {f["id"]: f for f in local_models.params_view()["fields"]}
    assert by["top_k"]["supported"] and by["top_k"]["unsure"]
    assert not by["temperature"]["unsure"]


# Haskap's way lists every downloaded model of the runtime (not only the one in use), the running
# one first and marked, so each model keeps its own saved settings when another is picked.
def test_the_panel_lists_every_downloaded_model_running_one_first(monkeypatch):
    from harness.local_llm import catalogue, server

    def model(served):
        return SimpleNamespace(id=served, served=served)
    run, downloaded, not_here = model("run-model"), model("dl-model"), model("not-downloaded")
    runtime = SimpleNamespace(id="llama_cpp", models=(not_here, downloaded, run))  # catalog order
    monkeypatch.setattr(server, "picked", lambda: (runtime, run))
    monkeypatch.setattr(catalogue, "model_installed", lambda m: m is not not_here)
    models, running = local_models._haskap_models()
    assert running == "run-model"
    # The running one leads; the other downloaded one follows; the undownloaded one is left out.
    assert models == ["run-model", "dl-model"]
    # No runtime picked: nothing to list.
    monkeypatch.setattr(server, "picked", lambda: (None, None))
    assert local_models._haskap_models() == ([], "")


# ------------------------------------------------------------------ applying in the proxy

def _sample(body: dict):
    out, applied = proxy._local_sampling(json.dumps(body).encode())
    return json.loads(out), applied


def test_each_set_field_is_written_in_its_wire_name_and_overrides_the_caller(server, monkeypatch):
    local_models.save(server, ["qwen3-coder:30b"])
    monkeypatch.setattr(local_models, "runtime_kind", lambda: "llama_cpp")
    monkeypatch.setattr(local_models, "thinking_budget_field", lambda: "thinking_budget_tokens")
    local_models.save_params("qwen3-coder:30b", {
        "temperature": 0.2, "top_p": 0.8, "top_k": 40, "min_p": 0.05,
        "max_output_tokens": 1234, "thinking": 600})
    # The caller set temperature and top_k of its own; the person's values override them.
    doc, applied = _sample({"model": "qwen3-coder:30b", "temperature": 1.9, "top_k": 999,
                            "messages": [{"role": "user", "content": "hi"}]})
    assert doc["temperature"] == 0.2 and doc["top_p"] == 0.8 and doc["top_k"] == 40
    assert doc["min_p"] == 0.05 and doc["max_tokens"] == 1234
    assert doc["thinking_budget_tokens"] == 600
    # Untouched: the request's own messages pass through.
    assert doc["messages"] == [{"role": "user", "content": "hi"}]
    assert applied == {"temperature", "top_p", "top_k", "min_p", "max_output_tokens", "thinking"}


def test_a_field_the_runtime_lacks_is_not_sent(server, monkeypatch):
    local_models.save(server, ["qwen3-coder:30b"])
    monkeypatch.setattr(local_models, "runtime_kind", lambda: "ollama")
    monkeypatch.setattr(local_models, "thinking_budget_field", lambda: "")
    local_models.save_params("qwen3-coder:30b", {"temperature": 0.5, "top_k": 40,
                                                 "min_p": 0.1, "thinking": "off"})
    doc, applied = _sample({"model": "qwen3-coder:30b", "top_k": 7,
                            "messages": [{"role": "user", "content": "hi"}]})
    assert doc["temperature"] == 0.5
    # Ollama's OpenAI endpoint reads no top_k/min_p/thinking: the person's are not sent, and the
    # caller's top_k is left exactly as it was.
    assert doc["top_k"] == 7 and "min_p" not in doc and "chat_template_kwargs" not in doc
    assert applied == {"temperature"}


def test_off_disables_thinking_where_the_runtime_allows(server, monkeypatch):
    local_models.save(server, ["qwen3-coder:30b"])
    monkeypatch.setattr(local_models, "runtime_kind", lambda: "vllm")
    monkeypatch.setattr(local_models, "thinking_budget_field", lambda: "thinking_token_budget")
    local_models.save_params("qwen3-coder:30b", {"thinking": "off"})
    doc, applied = _sample({"model": "qwen3-coder:30b",
                            "messages": [{"role": "user", "content": "hi"}]})
    assert doc["chat_template_kwargs"] == {"enable_thinking": False}
    assert "thinking_token_budget" not in doc and applied == {"thinking"}


def test_auto_injects_nothing(server, monkeypatch):
    # Every field on Auto (no settings saved): the body is returned unchanged.
    local_models.save(server, ["qwen3-coder:30b"])
    monkeypatch.setattr(local_models, "runtime_kind", lambda: "llama_cpp")
    before = {"model": "qwen3-coder:30b", "temperature": 1.0,
              "messages": [{"role": "user", "content": "hi"}]}
    out, applied = proxy._local_sampling(json.dumps(before).encode())
    assert json.loads(out) == before and applied == set()


# ------------------------------------------------------------------ the record, and the guard

def test_the_record_shows_the_effective_sampling():
    body = json.dumps({"temperature": 0.3, "top_p": 0.9, "max_tokens": 500,
                       "chat_template_kwargs": {"enable_thinking": False}}).encode()
    rec = proxy._sampling_record(body, {"temperature", "thinking"})
    assert rec["effective"] == {"temperature": 0.3, "top_p": 0.9, "max_tokens": 500,
                                "enable_thinking": False}
    assert rec["set_by_panel"] == ["temperature", "thinking"]
    # Nothing set by anyone, nothing sampled: no record.
    assert proxy._sampling_record(b'{"model": "m"}', set()) == {}


def test_the_thinking_guard_still_runs_on_auto_but_a_set_budget_replaces_it():
    # _thinking_capped halves the output limit when the request sets no reasoning control (Auto);
    # a budget the panel wrote is a reasoning control, so the guard then leaves it be.
    auto = proxy._thinking_capped(b'{"max_tokens": 400}', "thinking_budget_tokens")
    assert json.loads(auto)["thinking_budget_tokens"] == 200
    set_budget = proxy._thinking_capped(
        b'{"max_tokens": 400, "thinking_budget_tokens": 50}', "thinking_budget_tokens")
    assert json.loads(set_budget)["thinking_budget_tokens"] == 50
    off = proxy._thinking_capped(
        b'{"max_tokens": 400, "chat_template_kwargs": {"enable_thinking": false}}',
        "thinking_budget_tokens")
    assert "thinking_budget_tokens" not in json.loads(off)


# ------------------------------------------------------------------ non-local connections untouched

@pytest.fixture
def allowed(monkeypatch):
    from harness.runtime import dispatch_gate

    monkeypatch.setattr(dispatch_gate, "decide", lambda *a, **k: SimpleNamespace(
        ok=True, billing="api", state="on", reason="", code=""))


def _post(base, token, model, extra=None):
    payload = {"model": model, "max_tokens": 50, "messages": [{"role": "user", "content": "hi"}]}
    payload.update(extra or {})
    req = urllib.request.Request(base + "/chat/completions", data=json.dumps(payload).encode(),
        headers={"Authorization": f"Bearer {token}", "Content-Type": "application/json"})
    try:
        with urllib.request.urlopen(req, timeout=20) as r:
            return r.status, json.loads(r.read())
    except urllib.error.HTTPError as e:
        return e.code, json.loads(e.read() or b"{}")


def test_a_local_request_is_shaped_and_recorded(server, allowed, monkeypatch):
    monkeypatch.setattr(local_models, "runtime_kind", lambda: "llama_cpp")
    monkeypatch.setattr(local_models, "thinking_budget_field", lambda: "thinking_budget_tokens")
    local_models.save(server, ["qwen3-coder:30b"])
    local_models.save_params("qwen3-coder:30b", {"temperature": 0.25, "top_k": 30, "thinking": 300})
    with proxy.Proxy({}, generations={}) as p:
        token, _ = p.state.mint(role="entry:e", entry_id="e", ttl=60, adapter="local")
        assert _post(p.base_url, token, "qwen3-coder:30b", {"temperature": 1.5})[0] == 200
        call = p.state.calls[-1]
    sent = Echo.seen[-1]
    assert sent["temperature"] == 0.25 and sent["top_k"] == 30
    assert sent["thinking_budget_tokens"] == 300
    # Recorded for the run: the effective sampling, and who set each field.
    assert call.sampling["effective"]["temperature"] == 0.25
    assert call.sampling["effective"]["thinking_budget_tokens"] == 300
    assert "temperature" in call.sampling["set_by_panel"] and "thinking" in call.sampling["set_by_panel"]
    # It appears in proxy.jsonl through the record's own fields.
    assert "sampling" in proxy.call_line(call, "run")


def test_a_non_local_request_carries_no_sampling_record(allowed, monkeypatch):
    # An OpenAI-key request with local settings on file is left untouched: no sampling record, and
    # its body is not reshaped by the local path.
    from harness.record import prices

    local_models.save_params("gpt-4o", {"temperature": 0.1})
    monkeypatch.setattr(prices, "price_of", lambda ref: prices.OWN_SERVER)
    captured = {}
    orig = proxy._Handler._forward

    def spy(self, provider, key, body, *a, **k):
        captured["provider"], captured["body"] = provider, body
        raise urllib.error.URLError("stop before the network")

    monkeypatch.setattr(proxy._Handler, "_forward", spy)
    with proxy.Proxy({"OPENAI_API_KEY": "sk-x"}, generations={}) as p:
        token, _ = p.state.mint(role="entry:e", entry_id="e", ttl=60, adapter="openai")
        _post(p.base_url, token, "gpt-4o", {"temperature": 0.9})
        call = p.state.calls[-1]
    proxy._Handler._forward = orig
    assert captured["provider"] == "openai"
    # The caller's temperature is exactly as sent; the local panel never touched it.
    assert json.loads(captured["body"])["temperature"] == 0.9
    assert call.sampling == {}


# ------------------------------------------------------------------ the route

# A sandboxed process never changes a person's generation settings (like /api/paid-search).
def test_the_params_route_refuses_a_sandboxed_process(monkeypatch):
    pytest.importorskip("langgraph")
    from harness.ui import server

    sent = []
    saved = []
    stub = SimpleNamespace(
        path="/api/providers/local/params", _host_is_loopback=lambda: True,
        _write_is_same_site=lambda: "", _access_post=lambda p: False, _locked=lambda: False,
        _body=lambda: {"model": "m", "values": {"temperature": 0.2}},
        _json=lambda status, obj: sent.append((status, obj)),
        state=SimpleNamespace(local_params=lambda b: saved.append(b) or {"ok": True}))
    for sandboxed, status in ((True, 403), (False, 200)):
        sent.clear()
        stub._caller = lambda s=sandboxed: SimpleNamespace(sandboxed=s)
        server.Handler._do_post(stub)
        assert sent[0][0] == status
    assert len(saved) == 1
