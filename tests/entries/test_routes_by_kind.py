# tests/entries/test_routes_by_kind.py
# Purpose: Every connection Haskap offers that is not connected here (an API key, the GLM API's
#   key, OpenRouter, the Kimi Code and GLM Coding plans, a local model), checked offline for one entry of each
#   kind: a host agent (Claude Code; Codex on an OpenAI key), an entry with a client of its own
#   (mini-swe-agent), a skill pack (Marketing Skills, on the host it chooses) and an
#   orchestrator (Bernstein, through the agent it chooses). For each: the support matrix
#   supports the cell; the entry's own adapter prepares its run, its client pointed at the
#   proxy with the grant token and no provider key; and a request in that client's own protocol,
#   on a grant minted as a run mints it (harness.entries.run._model_grant), goes through the real
#   proxy to the route's stand-in (a provider for a key, OpenRouter's, the local server's; a
#   plan's own runtime, faked, for a re-hosted plan) and comes back in the client's protocol,
#   with no key and no grant token where it should not be.
# Used by: pytest (scripts/run_tests.py collects it). Skipped for an entry not installed here.

from __future__ import annotations

import json
import threading
import urllib.error
import urllib.request
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from types import SimpleNamespace
from typing import ClassVar

import pytest

from harness.entries import broker, install, packs, registry, rehost, support
from harness.entries import run as entry_run
from harness.entries.contract import RunContext
from harness.runtime import proxy
from tests.entries.test_rehost import FakeSession
from tests.providers.test_openrouter import GOOD as OPENROUTER_KEY
from tests.providers.test_openrouter import REF as OPENROUTER_MODEL

KEYS = {"ANTHROPIC_API_KEY": "sk-ant-fixture-never-real-0123456789",
        "OPENAI_API_KEY": "sk-fixture-never-real-0123456789abcd",
        "OPENROUTER_API_KEY": OPENROUTER_KEY,
        "ZAI_API_KEY": "zai-api-fixture-never-real-0123456789",
        "KIMI_API_KEY": "sk-kimi-fixture-never-real-0123456789",
        "GEMINI_API_KEY": "gemini-fixture-never-real-0123456789",
        "DASHSCOPE_API_KEY": "sk-dashscope-fixture-never-real-0123456789"}
# Each route: (connection kind, provider route, a model on it).
ROUTES = {
    "anthropic-key": ("api_key", "anthropic", "anthropic/claude-haiku-4-5"),
    "openai-key": ("api_key", "openai", "openai/gpt-5.5"),
    "openrouter": ("openrouter", "openrouter", OPENROUTER_MODEL),
    # Z.ai's pay-per-use GLM API: Chat Completions only, sent with max_tokens.
    "glm-key": ("api_key", "glm", "glm/glm-5.3"),
    "kimi-key": ("api_key", "kimi", "kimi/kimi-k3"),
    "gemini-key": ("api_key", "gemini", "gemini/gemini-3-flash"),
    "qwen-key": ("api_key", "qwen", "qwen/qwen3-coder-plus"),
    "kimi-plan": ("kimi_sub", "kimi-code", "kimi-code/kimi-for-coding"),
    "glm-plan": ("glm_sub", "glm-coding", "glm-coding/glm-5.3"),
    "local": ("local", "local", "local/qwen3-coder:30b"),
    # The two plans: each entry's own way (native for the plan's own client, otherwise
    # re-hosted through the plan's runtime).
    "claude-plan": ("claude_sub", "claude-code", "claude-code/claude-haiku-5-5"),
    "chatgpt-plan": ("chatgpt_sub", "chatgpt", "chatgpt/gpt-6-luna"),
    # A GitHub Copilot plan: every entry re-hosted through the pinned GitHub Copilot CLI.
    "copilot-plan": ("copilot_sub", "copilot", "copilot/gpt-5.5"),
}
# One entry of each kind, on each route (Codex for the OpenAI key, where it is the agent that
# key's provider speaks; Claude Code there too, translated, below).
KINDS = {"host-agent": "claude-code", "own-client": "mini-swe-agent",
         "skill-pack": "marketing-skills", "orchestrator": "bernstein"}
CASES = [(kind, entry_id if not (route == "openai-key" and kind == "host-agent") else "codex",
          route) for kind, entry_id in KINDS.items() for route in ROUTES]
# On a key whose provider speaks only Chat Completions (the GLM API, the Kimi Platform), Codex
# too: Haskap's proxy translates its Responses requests, as it does Claude Code's Messages.
CASES += [("host-agent", "codex", "glm-key"), ("host-agent", "codex", "kimi-key")]
# And on a key whose provider speaks only Anthropic Messages, Codex too (its Responses requests
# translated to Chat Completions, then sent as Messages), as Claude Code is on an OpenAI key.
CASES += [("host-agent", "codex", "anthropic-key"), ("host-agent", "claude-code", "openai-key")]
# Codex on the plans (its own client on the ChatGPT plan; re-hosted on the Claude plan).
CASES += [("host-agent", "codex", "claude-plan"), ("host-agent", "codex", "chatgpt-plan")]
# Across the two families on a key: Codex's Responses on an Anthropic key (sent as Messages)
# and Claude Code's Messages on an OpenAI key (sent as Chat Completions), each translated by
# Haskap's proxy (harness.providers.translation), never moved to another model.
CASES += [("host-agent", "codex", "anthropic-key"), ("host-agent", "claude-code", "openai-key")]


# The stand-in for every provider at once: Messages, Chat Completions and the Responses API,
# each answered in its own shape; every request is kept.
class Provider(BaseHTTPRequestHandler):
    seen: ClassVar[list[dict]] = []
    base: ClassVar[str] = ""

    def do_POST(self):
        body = json.loads(self.rfile.read(int(self.headers.get("Content-Length") or 0)) or b"{}")
        Provider.seen.append({"path": self.path, "headers": dict(self.headers), "body": body})
        if self.path.endswith("/messages"):
            out = {"id": "m1", "type": "message", "role": "assistant", "model": body["model"],
                   "content": [{"type": "text", "text": "stand-in ok"}], "stop_reason": "end_turn",
                   "usage": {"input_tokens": 5, "output_tokens": 2}}
        elif self.path.endswith("/responses"):
            out = {"id": "r1", "object": "response", "status": "completed", "model": body["model"],
                   "output": [{"type": "message", "role": "assistant", "id": "o1",
                               "content": [{"type": "output_text", "text": "stand-in ok"}]}],
                   "usage": {"input_tokens": 5, "output_tokens": 2, "total_tokens": 7}}
        else:
            out = {"id": "c1", "object": "chat.completion", "created": 1, "model": body["model"],
                   "choices": [{"index": 0, "finish_reason": "stop",
                                "message": {"role": "assistant", "content": "stand-in ok"}}],
                   "usage": {"prompt_tokens": 5, "completion_tokens": 2, "total_tokens": 7}}
        data = json.dumps(out).encode()
        self.send_response(200)
        self.send_header("Content-Type", "application/json")
        self.send_header("Content-Length", str(len(data)))
        self.end_headers()
        self.wfile.write(data)

    def do_GET(self):
        data = json.dumps({"data": [{"id": "qwen3-coder:30b"}]}).encode()
        self.send_response(200)
        self.send_header("Content-Type", "application/json")
        self.send_header("Content-Length", str(len(data)))
        self.end_headers()
        self.wfile.write(data)

    def log_message(self, *a):
        pass


@pytest.fixture
def stand_in(monkeypatch):
    from harness.providers import local_models
    from harness.runtime import dispatch_gate

    Provider.seen = []
    srv = ThreadingHTTPServer(("127.0.0.1", 0), Provider)
    threading.Thread(target=srv.serve_forever, daemon=True).start()
    base = f"http://127.0.0.1:{srv.server_address[1]}"
    Provider.base = base
    for route, path in (("anthropic", ""), ("openai", "/v1"), ("openrouter", "/api/v1"),
                        ("glm", "/api/paas/v4"), ("kimi", "/v1"),
                        ("gemini", "/v1beta/openai"), ("qwen", "/compatible-mode/v1")):
        monkeypatch.setitem(proxy.UPSTREAM, route, base + path)
    local_models.save(base + "/v1", ["qwen3-coder:30b"])

    # Each connection is on and allowed; a plan's is a subscription.
    def decide(route, **_kw):
        sub = route in ("kimi-code", "glm-coding", "claude-code", "chatgpt", "copilot")
        return SimpleNamespace(ok=True, billing="subscription" if sub else "api", state="on",
                               reason="", code="")

    monkeypatch.setattr(dispatch_gate, "decide", decide)
    # A plan's own runtime answers each re-hosted turn (faked): it says "stand-in ok".
    sessions: list[dict] = []

    def conversation(self, grant, req):
        convs = self.rehosted.setdefault(grant.grant_id, {})
        if req.key not in convs:
            def opener(**kw):
                sessions.append(kw)
                return FakeSession([("text", "stand-in ok")], kw["tools_socket"]), {}
            convs[req.key] = rehost.Conversation(grant.rehost, req.model, open_session=opener)
        return convs[req.key]

    monkeypatch.setattr(proxy.ProxyState, "conversation", conversation)
    yield sessions
    srv.shutdown()
    srv.server_close()


def _installed(entry_id: str) -> bool:
    e = registry.entries().get(entry_id)
    return e is not None and install.installed(e) is not None


# Returns: The entry that makes the run's requests (a pack's chosen host) and its RunContext.
# The entry point whose requests are the model's, where the entry's first makes none.
MODEL_POINT = {"pynguin": "generate-with-model", "docling": "describe", "spec-kit": "workflow"}
# A task an entry reads as settings, not prose.
SETTINGS_TASK = {"auto-editor": "margin: 0.1s\n",
                 # The translators need the language to translate into, each as it reads it.
                 "videolingo": "target: French\n",
                 "pdf-math-translate": "Translate it into French.\n",
                 # ZAP's target: the person's own app.
                 "zaproxy": "url: http://127.0.0.1:3000/\n"}
# A minimal PDF (one empty page) for the entries that read one from the working copy.
PDF = (b"%PDF-1.4\n1 0 obj<</Type/Catalog/Pages 2 0 R>>endobj\n"
       b"2 0 obj<</Type/Pages/Kids[3 0 R]/Count 1>>endobj\n"
       b"3 0 obj<</Type/Page/Parent 2 0 R/MediaBox[0 0 612 792]>>endobj\n"
       b"trailer<</Root 1 0 R>>\n%%EOF\n")


# Stands in, for an offline cell, for the first-use fetch of an optional data set its adapter
# asks for (harness.entries.install.fetch_optional: the ASR model a clip in the working copy
# needs, an OCR language's models). The cell checks the run's connection, not the data: a set
# not yet in the data store is never downloaded here, nor written into that store, which under
# a test is the person's pinned installation (read only: harness.paths); it is an empty folder
# of the test's own instead. A set already in the store is used where it is, read only
# (install.optional_ready, unchanged).
# Returns: The names of the sets stood in, in the order asked.
def offline_optional_data(monkeypatch, tmp_path: Path) -> list[str]:
    asked: list[str] = []

    def fetch(entry, name, data_url=""):
        asked.append(name)
        where = tmp_path / "optional" / f"{entry.id}-{name}"
        where.mkdir(parents=True, exist_ok=True)
        return where

    monkeypatch.setattr(install, "fetch_optional", fetch)
    return asked


def _context(entry_id: str, connection: str, model: str, tmp_path: Path, token: str):
    entry, pack = registry.entries()[entry_id], None
    point = next((p for p in entry.manifest.entry_points
                  if p.id == MODEL_POINT.get(entry_id)), entry.manifest.entry_points[0])
    if entry.manifest.kind == "skill-pack":
        pack, entry = entry, packs.choose_host(entry, connection, model)
        # The host's entry point the pack's first one runs as.
        point = next(p for p in entry.manifest.entry_points if p.id == point.uses)
    for d in ("ws", "out", "scratch"):
        (tmp_path / d).mkdir(exist_ok=True)
    # What entries read from their working copy: an image, a clip, a paper, an evaluator, a
    # data file, a Python module, a D2, Mermaid and DOT file, a web page and a PDF; and each
    # input the entry point needs, as a file.
    for name, text in (("image.png", "x"), ("clip.mp4", "x"), ("paper.md", "A paper.\n"),
                       ("evaluate.py", "def evaluate():\n    return 1\n"),
                       ("initial.py", "def solve():\n    return 1\n"),
                       ("data.csv", "a,b\n1,2\n"), ("mod.py", "def f():\n    return 1\n"),
                       ("g.d2", "a -> b\n"), ("g.mmd", "graph TD\n  a --> b\n"),
                       ("g.dot", "digraph { a -> b }\n"),
                       ("index.html", ("<!doctype html><html lang=en><title>Page</title>"
                                       "<p>Hello.</p></html>\n"))):
        (tmp_path / "ws" / name).write_text(text, encoding="utf-8")
    (tmp_path / "ws" / "doc.pdf").write_bytes(PDF)
    inputs = {}
    for port in point.inputs:
        if port.required or port.name == "task":
            f = tmp_path / f"in-{port.name}.md"
            f.write_text(SETTINGS_TASK.get(entry_id, "Write hello.txt.\n"), encoding="utf-8")
            inputs[port.name] = f
    # A run mints a search grant for an entry whose network asks for Haskap's search or
    # fetch (harness.entries.run); the cell gets a stand-in token the same way.
    nets = [entry.manifest.network, *([pack.manifest.network] if pack else [])]
    web = any(getattr(n, "search", "none") == "haskap" or getattr(n, "fetch", "none") == "haskap"
              for n in nets)
    return entry, RunContext(
        entry=entry, entry_point=point,
        install_dir=install.installed(entry), workspace=tmp_path / "ws",
        outputs_dir=tmp_path / "out", scratch=tmp_path / "scratch", inputs=inputs,
        connection=connection, model=model, proxy_port=broker.PROXY_PORT, proxy_token=token,
        risk_socket=broker.RISK_INSIDE, skills=packs.skills(pack) if pack else (),
        pack=pack.id if pack else "", search_token="search-fixture-token" if web else "")


# Returns: The client protocol of the requests ``entry`` makes on ``ctx``'s run (an
#   orchestrator's: its chosen agent's).
def _protocol(entry, ctx) -> str:
    m = entry.manifest
    if m.agents:
        from adapters._shared import host_agents

        return registry.entries()[host_agents.choose(ctx, m.agents)].manifest.models.protocol
    if m.models.protocol == "litellm":
        # LiteLLM speaks the provider's own protocol: Messages to Anthropic, Chat Completions
        # to every other (model_env.litellm_model).
        return "anthropic-messages" if ctx.model.startswith("anthropic/") else "openai-chat"
    return m.models.protocol


def _request(protocol: str, model: str) -> tuple[str, dict]:
    bare = model.split("/", 1)[1]
    if protocol == "anthropic-messages":
        return "/v1/messages", {"model": bare, "max_tokens": 64,
                                "messages": [{"role": "user", "content": "hi"}]}
    if protocol == "openai-responses":
        return "/responses", {"model": bare, "max_output_tokens": 64, "input": [
            {"type": "message", "role": "user",
             "content": [{"type": "input_text", "text": "hi"}]}]}
    return "/chat/completions", {"model": bare, "max_tokens": 64,
                                 "messages": [{"role": "user", "content": "hi"}]}


PLAN_TOKEN = "plan-token-fixture-never-real-0123456789"


# Makes the plans' native paths answer offline: Claude Code is signed in with a Claude account
# (its own sign-in, which no request of Haskap's carries), and the ChatGPT plan has a token and
# a base, to which the proxy relays Responses requests (harness.runtime.proxy.PLAN_RELAY).
def _plans_signed_in(monkeypatch) -> None:
    from harness.subscription import claude_code as cc

    monkeypatch.setattr(cc, "auth_status", lambda *a, **k: {
        "loggedIn": True, "authMethod": cc.SUBSCRIPTION_METHOD, "apiKeySource": None})
    monkeypatch.setattr(proxy, "plan_token",
                        lambda route: PLAN_TOKEN if route == "chatgpt" else None)
    monkeypatch.setattr(proxy, "plan_base",
                        lambda route: Provider.base + "/backend-api/codex"
                        if route == "chatgpt" else "")


# Checks one cell: entry ``entry_id`` on ``route`` (a key of ROUTES), offline. The support
# matrix says yes (on this computer and on a machine, but a cell its manifest lists under
# exceptions); its adapter prepares the run with the client at the proxy, holding the grant
# token and no provider key; a request in the client's own protocol goes through the real
# proxy to the route's stand-in and comes back.
def check_cell(stand_in, tmp_path, monkeypatch, entry_id: str, route: str) -> None:
    connection, provider, model = ROUTES[route]
    listed = registry.entries()[entry_id].manifest
    for compute in ("local", "machine"):
        why = support.adapter_refusal(listed, connection, compute)
        assert not why or listed.exception(connection, compute) is not None, (entry_id, route, why)
    if listed.exception(connection, "local") is not None:
        pytest.skip(f"{entry_id} lists {connection} as an exception")
    _plans_signed_in(monkeypatch)
    offline_optional_data(monkeypatch, tmp_path)
    with proxy.Proxy(dict(KEYS), generations={}) as p:
        host = registry.entries()[entry_id]
        if host.manifest.kind == "skill-pack":
            host = packs.choose_host(host, connection, model)
        way = host.manifest.models.connections.get(connection)
        token, _gid = entry_run._model_grant(host.manifest, p.state, host.id, provider,
                                            connection, "call-1")
        entry, ctx = _context(entry_id, connection, model, tmp_path, token)
        plan = entry_run.load_runner(entry).prepare(ctx)
        # Its client is pointed at the proxy with the grant token, never a provider key. (A
        # client of the Claude plan holds its own sign-in instead: no request of it passes the
        # proxy, so nothing is sent below.)
        # (An orchestrator's agent in a jail of its own holds its grant there: its jail's
        # environment, its files beside the scratch.)
        written = json.dumps(plan.env) + json.dumps(
            [j.env for j in getattr(plan, "agent_jails", ()) or ()]) + "".join(
            f.read_text(errors="replace", encoding="utf-8") for d in ("scratch", "scratch.agents")
            for f in (tmp_path / d).rglob("*")
            if f.is_file() and f.stat().st_size < 1 << 20)
        assert not any(k in written for k in (*KEYS.values(), PLAN_TOKEN)), (entry_id, route)
        if way == "native" and connection == "claude_sub":
            assert not Provider.seen and not stand_in
            return
        assert token in written, (entry_id, route)
        path, body = _request(_protocol(entry, ctx), model)
        req = urllib.request.Request(p.base_url + path, data=json.dumps(body).encode(),
                                     headers={"Authorization": f"Bearer {token}",
                                              "x-api-key": token,
                                              "Content-Type": "application/json"})
        with urllib.request.urlopen(req, timeout=30) as r:
            answer = r.read().decode()
        call = p.state.calls[-1]
    assert "stand-in ok" in answer, answer
    assert call.provider == provider and call.status == 200, call
    if way == "rehost" and connection in support.REHOST_PLANS:
        # Re-hosted: answered by a turn of the plan's own runtime, which got the request.
        assert stand_in and call.billing == "subscription"
        assert not Provider.seen
        return
    (sent,) = Provider.seen
    # The provider got the route's own key (none for a local server started without one),
    # never the grant token; a client speaking another protocol was translated.
    headers = {k.lower(): v for k, v in sent["headers"].items()}
    auth = headers.get("authorization", "") + headers.get("x-api-key", "")
    assert token not in json.dumps(sent)
    want = {"anthropic": KEYS["ANTHROPIC_API_KEY"], "openai": KEYS["OPENAI_API_KEY"],
            "openrouter": OPENROUTER_KEY, "glm": KEYS["ZAI_API_KEY"],
            "kimi": KEYS["KIMI_API_KEY"], "gemini": KEYS["GEMINI_API_KEY"],
            "qwen": KEYS["DASHSCOPE_API_KEY"], "chatgpt": PLAN_TOKEN, "local": ""}[provider]
    assert (want in auth) if want else auth == "", (route, auth)
    if provider in ("openrouter", "local", "glm", "kimi", "gemini", "qwen"):
        assert sent["path"].endswith("/chat/completions")
    if provider == "chatgpt":
        # The plan's own client's request, relayed with the plan's token.
        assert sent["path"].endswith("/responses") and "/backend-api/codex" in sent["path"]
    if provider == "glm":
        # Z.ai's endpoint, its output limit as max_tokens (the only field Z.ai documents).
        assert sent["path"] == "/api/paas/v4/chat/completions", sent["path"]
        assert "max_completion_tokens" not in sent["body"], sent["body"]


@pytest.mark.parametrize("kind,entry_id,route", CASES)
def test_each_route_works_offline_for_each_kind(stand_in, tmp_path, monkeypatch, kind, entry_id,
                                                route):
    if not _installed(entry_id):
        pytest.skip(f"{entry_id} is not installed here")
    check_cell(stand_in, tmp_path, monkeypatch, entry_id, route)


# The GLM API is an API key connection like any other: the support matrix's api_key cell
# (held for every listed entry by tests/entries/test_contract.py) is the one it is judged by,
# and a run's grant on it is billed per token, never as a plan.
def test_the_glm_api_is_held_to_the_every_connection_rule_as_an_api_key():
    from harness import providers

    assert providers.supported("glm") and providers.adapter("glm").route == providers.API
    assert support.connection_of("glm") == "api_key"
    assert "api_key" in support.AVAILABLE_CONNECTIONS


# Posts ``body`` to ``path`` on proxy ``p`` with ``token``; returns (status, JSON answer).
def _post(p, token: str, path: str, body: dict) -> tuple[int, dict]:
    req = urllib.request.Request(p.base_url + path, data=json.dumps(body).encode(),
                                 headers={"Authorization": f"Bearer {token}", "x-api-key": token,
                                          "Content-Type": "application/json"})
    try:
        with urllib.request.urlopen(req, timeout=30) as r:
            return r.status, json.loads(r.read() or b"{}")
    except urllib.error.HTTPError as exc:
        return exc.code, {}


# Boundary: the real proxy. On a key whose provider speaks only Chat Completions (the GLM API,
# the Kimi Platform), an entry's Messages and Responses requests (Claude Code's, Codex's) are
# sent as Chat Completions with the route's own key and answered in the client's protocol; a
# request that is not an entry's (Haskap's own client) is not translated and is refused.
@pytest.mark.parametrize("provider,model", [("glm", "glm/glm-5.3"), ("kimi", "kimi/kimi-k3")])
def test_a_messages_or_responses_client_on_a_chat_only_key_is_translated(stand_in, provider,
                                                                         model):
    Provider.seen = []
    with proxy.Proxy(dict(KEYS), generations={}) as p:
        for protocol, kind in (("anthropic-messages", "message"),
                               ("openai-responses", "response")):
            token, _ = p.state.mint(role="entry:x", entry_id="x", adapter=provider,
                                    call_id="call-" + kind)
            status, answer = _post(p, token, *_request(protocol, model))
            assert status == 200 and answer.get("type", answer.get("object")) == kind, answer
            assert "stand-in ok" in json.dumps(answer)
        own, _ = p.state.mint(role="builder", adapter=provider, call_id="call-own")
        assert _post(p, own, *_request("anthropic-messages", model))[0] == 403
    assert [s["path"].rsplit("/", 1)[-1] for s in Provider.seen] == ["completions"] * 2
    key = KEYS["ZAI_API_KEY" if provider == "glm" else "KIMI_API_KEY"]
    assert all(key in s["headers"].get("Authorization", "") for s in Provider.seen)


# Boundary: the real proxy. A client on a key whose provider does not speak its protocol, across
# the two families (Codex's Responses API on an Anthropic key, which speaks only Messages;
# Claude Code's Messages on an OpenAI key), is translated into one the provider speaks, with the
# route's own key, and answered in the client's own protocol, whole or streamed as it asked.
@pytest.mark.parametrize("protocol,provider,model,sent_path,kind", [
    ("openai-responses", "anthropic", "anthropic/claude-haiku-4-5", "messages", "response"),
    ("anthropic-messages", "openai", "openai/gpt-5.5", "completions", "message"),
])
@pytest.mark.parametrize("stream", [False, True])
def test_a_client_on_a_key_of_the_other_family_is_translated(stand_in, protocol, provider, model,
                                                            sent_path, kind, stream):
    Provider.seen = []
    with proxy.Proxy(dict(KEYS), generations={}) as p:
        token, _ = p.state.mint(role="entry:x", entry_id="x", adapter=provider,
                                call_id="call-" + kind)
        path, body = _request(protocol, model)
        req = urllib.request.Request(
            p.base_url + path, data=json.dumps({**body, "stream": stream}).encode(),
            headers={"Authorization": f"Bearer {token}", "x-api-key": token,
                     "Content-Type": "application/json"})
        with urllib.request.urlopen(req, timeout=30) as r:
            status, kind_header, out = r.status, r.headers.get("Content-Type"), r.read().decode()
        call = p.state.calls[-1]
    assert status == 200 and "stand-in ok" in out, out
    if stream:
        assert kind_header == "text/event-stream"
        assert ("response.completed" if kind == "response" else "message_stop") in out, out
    else:
        assert json.loads(out).get("type", json.loads(out).get("object")) == kind, out
    (sent,) = Provider.seen
    assert sent["path"].rsplit("/", 1)[-1] == sent_path, sent["path"]
    assert sent["body"].get("stream") is not True
    headers = {k.lower(): v for k, v in sent["headers"].items()}
    want = KEYS["ANTHROPIC_API_KEY" if provider == "anthropic" else "OPENAI_API_KEY"]
    assert want in headers.get("authorization", "") + headers.get("x-api-key", "")
    assert token not in json.dumps(sent)
    assert call.provider == provider and call.status == 200 and call.billing == "api", call


# Boundary: the real proxy. A Codex turn as Codex sends it (its instructions, a function tool and
# its freeform apply_patch tool, reasoning and include fields, the earlier call and its output)
# on an Anthropic key: sent as one Messages request (its tools as Anthropic tools, the call and
# result as tool_use and tool_result), and the model's tool call back as Codex's own items: a
# custom_tool_call carrying apply_patch's raw text.
def test_a_codex_turn_with_tools_on_an_anthropic_key(stand_in, monkeypatch):
    def do_POST(self):
        body = json.loads(self.rfile.read(int(self.headers.get("Content-Length") or 0)))
        Provider.seen.append({"path": self.path, "body": body})
        out = json.dumps({"id": "m2", "type": "message", "role": "assistant",
                          "model": body["model"], "stop_reason": "tool_use",
                          "content": [{"type": "text", "text": "Patching."},
                                      {"type": "tool_use", "id": "toolu_1", "name": "apply_patch",
                                       "input": {"input": "*** Begin Patch\n*** End Patch"}}],
                          "usage": {"input_tokens": 40, "output_tokens": 9}}).encode()
        self.send_response(200)
        self.send_header("Content-Type", "application/json")
        self.send_header("Content-Length", str(len(out)))
        self.end_headers()
        self.wfile.write(out)

    monkeypatch.setattr(Provider, "do_POST", do_POST)
    Provider.seen = []
    turn = {"model": "claude-haiku-4-5", "instructions": "You are Codex.", "stream": True,
            "reasoning": {"effort": "medium", "summary": "auto"}, "store": False,
            "include": ["reasoning.encrypted_content"], "parallel_tool_calls": False,
            "tool_choice": "auto",
            "tools": [{"type": "function", "name": "shell", "description": "Run a command",
                       "strict": False, "parameters": {
                           "type": "object", "properties": {"command": {
                               "type": "array", "items": {"type": "string"}}},
                           "required": ["command"]}},
                      {"type": "custom", "name": "apply_patch", "description": "Patch files",
                       "format": {"type": "grammar", "syntax": "lark",
                                  "definition": "start: /.+/"}}],
            "input": [{"type": "message", "role": "user",
                       "content": [{"type": "input_text", "text": "Fix the bug."}]},
                      {"type": "function_call", "call_id": "call_1", "name": "shell",
                       "arguments": json.dumps({"command": ["cat", "a.py"]})},
                      {"type": "function_call_output", "call_id": "call_1",
                       "output": "print(1"}]}
    with proxy.Proxy(dict(KEYS), generations={}) as p:
        token, _ = p.state.mint(role="entry:codex", entry_id="codex", adapter="anthropic",
                                call_id="call-codex")
        req = urllib.request.Request(p.base_url + "/responses", data=json.dumps(turn).encode(),
                                     headers={"Authorization": f"Bearer {token}",
                                              "Content-Type": "application/json"})
        with urllib.request.urlopen(req, timeout=30) as r:
            out = r.read().decode()
    (sent,) = Provider.seen
    assert sent["path"].endswith("/v1/messages")
    body = sent["body"]
    assert "You are Codex." in json.dumps(body.get("system"))
    assert {t["name"] for t in body["tools"]} == {"shell", "apply_patch"}
    blocks = [b for m in body["messages"] for b in m["content"] if isinstance(b, dict)]
    assert any(b["type"] == "tool_use" and b["id"] == "call_1" for b in blocks), body
    assert any(b["type"] == "tool_result" and b["tool_use_id"] == "call_1" for b in blocks), body
    assert "response.completed" in out and "custom_tool_call" in out, out
    assert "*** Begin Patch" in out and "Patching." in out, out


# Boundary: the real proxy. On a local server, whose model's own chat template renders the
# messages (Qwen3.5's refuses any system message but one, first: llama.cpp and vLLM answer 500),
# a request as Pydantic AI sends it (browser-use's: its instructions as two system messages) is
# sent with one system message, first, holding both texts in order; a later system message is
# sent as a user message where it was. On an OpenAI key the request is sent as it came.
def test_a_local_server_gets_one_system_message_first(stand_in):
    messages = [{"role": "system", "content": "You are a browser agent."},
                {"role": "system", "content": [{"type": "text", "text": "Answer briefly."}]},
                {"role": "user", "content": "hi"},
                {"role": "assistant", "content": "ok"},
                {"role": "developer", "content": "Five steps left."},
                {"role": "user", "content": "go on"}]
    Provider.seen = []
    with proxy.Proxy(dict(KEYS), generations={}) as p:
        for provider, model in (("local", "qwen3-coder:30b"), ("openai", "gpt-5.5")):
            token, _ = p.state.mint(role="entry:x", entry_id="x", adapter=provider,
                                    call_id="call-" + provider)
            status, answer = _post(p, token, "/chat/completions",
                                   {"model": model, "messages": messages})
            assert status == 200 and "stand-in ok" in json.dumps(answer), answer
    local, openai = (s["body"]["messages"] for s in Provider.seen)
    assert local == [{"role": "system", "content": "You are a browser agent.\n\nAnswer briefly."},
                     {"role": "user", "content": "hi"},
                     {"role": "assistant", "content": "ok"},
                     {"role": "user", "content": "Five steps left."},
                     {"role": "user", "content": "go on"}]
    assert openai == messages


def test_one_system_message_leaves_a_request_that_has_one_alone():
    one = json.dumps({"model": "m", "messages": [{"role": "system", "content": "a"},
                                                 {"role": "user", "content": "b"}]}).encode()
    assert proxy._one_system_message(one) is one
    assert proxy._one_system_message(b"not json system") == b"not json system"
    alone = json.dumps({"model": "m", "messages": [{"role": "developer", "content": "a"},
                                                   {"role": "user", "content": "b"}]}).encode()
    assert json.loads(proxy._one_system_message(alone))["messages"][0] == \
        {"role": "system", "content": "a"}


# Boundary: the real proxy. A translated client whose prompt is longer than the model's window
# gets the error its own provider would answer: Claude Code (Messages) Anthropic's "prompt is
# too long: N tokens > M maximum", which it reads to compact its conversation; Codex
# (Responses) code context_length_exceeded, which it reads as a full window. The provider's
# error is llama.cpp's server's, as it answered a live run (2026-11-23); any other error keeps
# its message under the status's type.
@pytest.mark.parametrize("protocol", ["anthropic-messages", "openai-responses"])
def test_a_too_long_prompt_is_refused_as_the_clients_own_provider_says_it(stand_in, monkeypatch,
                                                                         protocol):
    answers = [(400, {"error": {"code": 400, "type": "exceed_context_size_error",
                                "message": "request (33375 tokens) exceeds the available "
                                           "context size (32768 tokens), try increasing it",
                                "n_prompt_tokens": 33375, "n_ctx": 32768}}),
               (503, {"error": {"code": 503, "message": "Loading model",
                                "type": "unavailable_error"}})]

    def do_POST(self):
        self.rfile.read(int(self.headers.get("Content-Length") or 0))
        status, doc = answers.pop(0)
        data = json.dumps(doc).encode()
        self.send_response(status)
        self.send_header("Content-Type", "application/json")
        self.send_header("Content-Length", str(len(data)))
        self.end_headers()
        self.wfile.write(data)

    monkeypatch.setattr(Provider, "do_POST", do_POST)
    got = []
    with proxy.Proxy(dict(KEYS), generations={}) as p:
        for i in range(2):
            token, _ = p.state.mint(role="entry:x", entry_id="x", adapter="local",
                                    call_id=f"call-{i}")
            req = urllib.request.Request(
                p.base_url + _request(protocol, "local/qwen3-coder:30b")[0],
                data=json.dumps(_request(protocol, "local/qwen3-coder:30b")[1]).encode(),
                headers={"Authorization": f"Bearer {token}", "x-api-key": token,
                         "Content-Type": "application/json"})
            with pytest.raises(urllib.error.HTTPError) as exc:
                urllib.request.urlopen(req, timeout=30)
            got.append((exc.value.code, json.loads(exc.value.read())))
    (long_status, long_doc), (busy_status, busy_doc) = got
    assert (long_status, busy_status) == (400, 503)
    if protocol == "anthropic-messages":
        assert long_doc == {"type": "error", "error": {
            "type": "invalid_request_error",
            "message": "prompt is too long: 33375 tokens > 32768 maximum"}}
        assert busy_doc == {"type": "error", "error": {"type": "api_error",
                                                       "message": "Loading model"}}
    else:
        assert long_doc["error"]["code"] == "context_length_exceeded"
        assert busy_doc["error"]["message"] == "Loading model"
        assert busy_doc["error"]["code"] != "context_length_exceeded"


# A client that does not know the run's model is told its context window, so it compacts its
# conversation before the provider refuses a longer one: Claude Code on a local model or a
# model on another key (CLAUDE_CODE_MAX_CONTEXT_TOKENS), Codex on one its catalogue does not
# know below its 272,000-token fallback (model_context_window); a local server's window as it
# reports it (vLLM's max_model_len, llama.cpp's meta.n_ctx), a hosted model's from the model
# catalogue. A model each knows is left to it.
@pytest.mark.parametrize("listed,window", [
    ({"id": "qwen3-coder:30b", "max_model_len": 32768}, 32768),
    ({"id": "qwen3-coder:30b", "meta": {"n_ctx": 16384, "n_ctx_train": 262144}}, 16384),
    ({"id": "qwen3-coder:30b"}, 0)])
def test_a_client_is_told_a_window_it_does_not_know(stand_in, tmp_path, monkeypatch, listed,
                                                    window):
    from harness.catalog import capabilities

    def do_GET(self):
        data = json.dumps({"data": [listed]}).encode()
        self.send_response(200 if self.path.endswith("/models") else 404)
        self.send_header("Content-Type", "application/json")
        self.send_header("Content-Length", str(len(data)))
        self.end_headers()
        self.wfile.write(data)

    monkeypatch.setattr(Provider, "do_GET", do_GET)
    for entry_id in ("claude-code", "codex"):
        if not _installed(entry_id):
            pytest.skip(f"{entry_id} is not installed here")
    told = {}
    for entry_id, model in (("claude-code", "local/qwen3-coder:30b"),
                            ("codex", "local/qwen3-coder:30b"),
                            ("claude-code", "glm/glm-5.1"),
                            ("claude-code", "anthropic/claude-haiku-4-5"),
                            ("codex", "openai/gpt-5.5")):
        connection = "local" if model.startswith("local/") else "api_key"
        own = tmp_path / f"{entry_id}-{model.replace('/', '_').replace(':', '_')}"
        own.mkdir()
        entry, ctx = _context(entry_id, connection, model, own, "grant-token")
        plan = entry_run.load_runner(entry).prepare(ctx)
        told[entry_id, model] = (plan.env.get("CLAUDE_CODE_MAX_CONTEXT_TOKENS"),
                                 next((a.split("=", 1)[1] for a in plan.argv
                                       if a.startswith("model_context_window=")), None))
    local = str(window) if window else None
    assert told["claude-code", "local/qwen3-coder:30b"] == (local, None)
    assert told["codex", "local/qwen3-coder:30b"] == (None, local)
    glm = capabilities.models()["glm/glm-5.1"]["context"]
    assert told["claude-code", "glm/glm-5.1"] == (str(glm), None)
    assert told["claude-code", "anthropic/claude-haiku-4-5"] == (None, None)
    assert told["codex", "openai/gpt-5.5"] == (None, None)


# Boundary: the real proxy. On a local server that reads a cap on thinking (llama.cpp's,
# known by its model list's owned_by), a request's thinking is capped at half its own output
# limit, so a model that thinks first (Qwen3.5) still has room to answer; a request that sets
# a reasoning control of its own, a server that reads none, and a hosted API are sent as they
# came.
@pytest.mark.parametrize("owner", ["llamacpp", "vllm"])
def test_a_local_models_thinking_leaves_room_for_its_answer(stand_in, monkeypatch, owner):
    def do_GET(self):
        data = json.dumps({"data": [{"id": "qwen3-coder:30b", "owned_by": owner,
                                     "meta": {"n_ctx": 32768}}]}).encode()
        self.send_response(200)
        self.send_header("Content-Type", "application/json")
        self.send_header("Content-Length", str(len(data)))
        self.end_headers()
        self.wfile.write(data)

    monkeypatch.setattr(Provider, "do_GET", do_GET)
    hi = [{"role": "user", "content": "hi"}]
    sends = [("local", {"model": "qwen3-coder:30b", "max_tokens": 4000, "messages": hi}),
             ("local", {"model": "qwen3-coder:30b", "max_tokens": 400, "messages": hi,
                        "reasoning_effort": "none"}),
             ("openai", {"model": "gpt-5.5", "max_completion_tokens": 4000, "messages": hi}),
             ("local", {"model": "qwen3-coder:30b", "messages": hi})]
    Provider.seen = []
    with proxy.Proxy(dict(KEYS), generations={}) as p:
        for i, (provider, body) in enumerate(sends):
            token, _ = p.state.mint(role="entry:x", entry_id="x", adapter=provider,
                                    call_id=f"call-{i}")
            assert _post(p, token, "/chat/completions", body)[0] == 200
    capped, own, hosted, unlimited = (s["body"] for s in Provider.seen)
    # With no limit of its own: an eighth of the window the server runs with.
    assert unlimited.get("thinking_budget_tokens") == (4096 if owner == "llamacpp" else None)
    assert capped.get("thinking_budget_tokens") == (2000 if owner == "llamacpp" else None)
    assert "thinking_budget_tokens" not in own and own["reasoning_effort"] == "none"
    assert "thinking_budget_tokens" not in hosted


# A model Haskap runs: llama.cpp's server reads thinking_budget_tokens; the pinned vLLM reads
# thinking_token_budget for a model whose reasoning parser marks thinking (Qwen's), not for
# gpt-oss's Harmony; Ollama reads none.
def test_the_thinking_cap_is_the_field_each_runtime_reads(monkeypatch):
    from harness.local_llm import catalogue, server
    from harness.providers import local_models

    picks = {("llama_cpp", "qwen3.5-4b"): "thinking_budget_tokens",
             ("vllm", "qwen3.5-4b"): "thinking_token_budget", ("vllm", "gpt-oss-20b"): "",
             ("ollama", "qwen3.5-4b"): ""}
    for (rid, mid), want in picks.items():
        r = catalogue.runtime(rid)
        m = r.model(mid)
        monkeypatch.setattr(local_models, "load",
                            lambda m=m: local_models.Setup("", (m.served,), managed=m.id))
        monkeypatch.setattr(server, "picked", lambda r=r, m=m: (r, m))
        assert local_models.thinking_budget_field() == want, (rid, mid)


# Boundary: the real proxy. A Chat Completions client's own ``max_tokens`` (BambooAI's,
# ShinkaEvolve's, promptfoo's) reaches each provider in the field it takes: OpenAI's models
# refuse max_tokens; the GLM API and a local server document it.
@pytest.mark.parametrize("provider,model,field", [
    ("openai", "gpt-5.5", "max_completion_tokens"), ("glm", "glm-5.3", "max_tokens"),
    ("local", "qwen3-coder:30b", "max_tokens")])
def test_a_clients_own_output_limit_reaches_the_provider_in_its_field(stand_in, provider, model,
                                                                      field):
    Provider.seen = []
    with proxy.Proxy(dict(KEYS), generations={}) as p:
        token, _ = p.state.mint(role="entry:x", entry_id="x", adapter=provider, call_id="call-1")
        assert _post(p, token, "/chat/completions", {
            "model": model, "max_tokens": 321,
            "messages": [{"role": "user", "content": "hi"}]})[0] == 200
    (sent,) = Provider.seen
    assert {k: v for k, v in sent["body"].items() if "tokens" in k and "budget" not in k} \
        == {field: 321}


