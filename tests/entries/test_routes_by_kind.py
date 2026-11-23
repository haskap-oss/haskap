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
        "KIMI_API_KEY": "sk-kimi-fixture-never-real-0123456789"}
# Each route: (connection kind, provider route, a model on it).
ROUTES = {
    "anthropic-key": ("api_key", "anthropic", "anthropic/claude-haiku-4-5"),
    "openai-key": ("api_key", "openai", "openai/gpt-5.5"),
    "openrouter": ("openrouter", "openrouter", OPENROUTER_MODEL),
    # Z.ai's pay-per-use GLM API: Chat Completions only, sent with max_tokens.
    "glm-key": ("api_key", "glm", "glm/glm-5.3"),
    "kimi-key": ("api_key", "kimi", "kimi/kimi-k3"),
    "kimi-plan": ("kimi_sub", "kimi-code", "kimi-code/kimi-for-coding"),
    "glm-plan": ("glm_sub", "glm-coding", "glm-coding/glm-5.3"),
    "local": ("local", "local", "local/qwen3-coder:30b"),
    # The two plans: each entry's own way (native for the plan's own client, otherwise
    # re-hosted through the plan's runtime).
    "claude-plan": ("claude_sub", "claude-code", "claude-code/claude-haiku-5-5"),
    "chatgpt-plan": ("chatgpt_sub", "chatgpt", "chatgpt/gpt-6-luna"),
}
# One entry of each kind, on each route (Codex for the OpenAI key: Claude Code speaks only
# Messages, which an OpenAI key does not).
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
                        ("glm", "/api/paas/v4"), ("kimi", "/v1")):
        monkeypatch.setitem(proxy.UPSTREAM, route, base + path)
    local_models.save(base + "/v1", ["qwen3-coder:30b"])

    # Each connection is on and allowed; a plan's is a subscription.
    def decide(route, **_kw):
        sub = route in ("kimi-code", "glm-coding", "claude-code", "chatgpt")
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
MODEL_POINT = {"pynguin": "generate-with-model"}
# A task an entry reads as settings, not prose.
SETTINGS_TASK = {"auto-editor": "margin: 0.1s\n"}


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
    # data file, a Python module, a D2 file, a Mermaid file and a page; and each input the entry point needs, as a file.
    for name, text in (("image.png", "x"), ("clip.mp4", "x"), ("paper.md", "A paper.\n"),
                       ("evaluate.py", "def evaluate():\n    return 1\n"),
                       ("initial.py", "def solve():\n    return 1\n"),
                       ("data.csv", "a,b\n1,2\n"), ("mod.py", "def f():\n    return 1\n"),
                       ("g.d2", "a -> b\n"), ("g.mmd", "graph TD\n  a --> b\n"),
                       ("index.html", "<!doctype html><title>t</title><p>Hello</p>\n")):
        (tmp_path / "ws" / name).write_text(text)
    inputs = {}
    for port in point.inputs:
        if port.required or port.name == "task":
            f = tmp_path / f"in-{port.name}.md"
            f.write_text(SETTINGS_TASK.get(entry_id, "Write hello.txt.\n"))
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
        written = json.dumps(plan.env) + "".join(
            f.read_text(errors="replace") for f in (tmp_path / "scratch").rglob("*")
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
            "kimi": KEYS["KIMI_API_KEY"], "chatgpt": PLAN_TOKEN, "local": ""}[provider]
    assert (want in auth) if want else auth == "", (route, auth)
    if provider in ("openrouter", "local", "glm", "kimi"):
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


# Boundary: the real proxy. On an Anthropic key (Messages only), an entry's Responses requests
# (Codex's) are sent as Messages with the key and answered as the Responses API: one
# connection is enough for every entry that takes an API key.
def test_a_responses_client_on_an_anthropic_key_is_translated(stand_in):
    Provider.seen = []
    with proxy.Proxy(dict(KEYS), generations={}) as p:
        token, _ = p.state.mint(role="entry:x", entry_id="x", adapter="anthropic",
                                call_id="call-r")
        status, answer = _post(p, token, *_request("openai-responses",
                                                   "anthropic/claude-haiku-4-5"))
        assert status == 200 and answer.get("object") == "response", answer
        assert "stand-in ok" in json.dumps(answer)
    (sent,) = Provider.seen
    assert sent["path"].endswith("/messages"), sent["path"]
    assert KEYS["ANTHROPIC_API_KEY"] in json.dumps(sent["headers"])
    assert sent["body"]["messages"] and sent["body"]["max_tokens"]
