# tests/haskap_agents/test_gateway.py
# Purpose: Checks Haskap's own agents on a connection that is not a plan
#   (harness.haskap_agents.gateway), offline: the pinned Claude Code, in its own sandbox, as a
#   client of Haskap's real model proxy, against a local streaming stand-in provider
#   (tests/support/stream_standin.py). On an Anthropic key its Messages requests go through
#   as they are; on OpenRouter they are translated to Chat Completions and back; either way
#   the agent's only tools are Haskap's (it calls one over MCP), its sandbox holds only the
#   conversation's grant token (the stand-in sees the proxy's key, never the token), every
#   request is priced on the conversation's spending ledger, which is kept and carried to
#   the next session, and at the spending limit nothing more is sent. Also: which connections
#   it refuses (a restricted Kimi Code membership key, a route Haskap does not have).
# Used by: pytest (scripts/run_tests.py collects it). Nothing reaches a provider: no live
#   check exists for these connections on this computer (no API key or OpenRouter key here).

from __future__ import annotations

import json

import pytest

from harness.haskap_agents import gateway, hosting, tools
from harness.runtime import proxy as proxy_mod
from tests.support import stream_standin
from tests.support.claude_standin import ClaudeWorld, needs_claude_code

pytestmark = [pytest.mark.toolchain, needs_claude_code()]

KEYS = {"ANTHROPIC_API_KEY": "sk-ant-gateway-key", "OPENROUTER_API_KEY": "sk-or-gateway-key"}


# The stand-in's handler, reading a path without its query (Claude Code posts
# /v1/messages?beta=true).
class _Handler(stream_standin._Handler):
    def do_POST(self):
        self.path = self.path.split("?", 1)[0]
        return super().do_POST()


# A stand-in provider that answers by a script: request n gets ``replies[n]`` (a tool call
# {"tool": name, "args"} or {"text"}), the last one again after the script ends.
class Scripted(stream_standin.StreamStandin):
    def __init__(self, replies):
        super().__init__()
        self.RequestHandlerClass = _Handler
        self.replies = list(replies)

    def _set(self) -> None:
        r = self.replies[min(len(self.seen) - 1, len(self.replies) - 1)]
        self.tool = (r["tool"], r.get("args") or {}) if r.get("tool") else None
        self.text = r.get("text", "")

    def anthropic(self, body):
        self._set()
        return super().anthropic(body)

    def chat(self, body):
        self._set()
        return super().chat(body)


# The world: Claude Code's stand-in variables (a local-only process starts Claude Code only
# against stand-ins), the scripted provider as the Anthropic and OpenRouter upstreams, and a
# real proxy holding stand-in keys. Yields {"provider", "proxy", "world"}.
@pytest.fixture
def world(tmp_path, monkeypatch):
    w = ClaudeWorld(tmp_path / "claude-world")
    for k, v in w.env().items():
        monkeypatch.setenv(k, v)
    monkeypatch.setenv("HASKAP_LOCAL_ONLY", "1")
    srv = Scripted([{"tool": "mcp__haskap__note", "args": {"text": "seen"}},
                    {"text": "Planned."}])
    import threading

    threading.Thread(target=srv.serve_forever, daemon=True).start()
    monkeypatch.setitem(proxy_mod.UPSTREAM, "anthropic", srv.base)
    monkeypatch.setitem(proxy_mod.UPSTREAM, "openrouter", srv.base + "/api/v1")
    p = proxy_mod.Proxy(dict(KEYS), log_path=tmp_path / "proxy" / "proxy.jsonl",
                        run_id="gateway-test").start()
    try:
        yield {"provider": srv, "proxy": p, "world": w}
    finally:
        p.stop()
        srv.shutdown()
        srv.server_close()
        w.close()


# Returns: Request ``x``'s header ``name`` as the stand-in saw it (any case), or None.
def _h(x: dict, name: str):
    return {k.lower(): v for k, v in x["headers"].items()}.get(name)


# Returns: (the tool server with one tool, "note", that records what it was given; the notes).
def _tools():
    notes: list[str] = []

    def note(a):
        notes.append(str(a.get("text")))
        return "Noted.", False

    return tools.Server([tools.Spec("note", "Note a word.", {"type": "object", "properties": {
        "text": {"type": "string"}}, "required": ["text"]}, note)]), notes


# Runs one gateway turn of ``route``/``model`` in ``place`` on the world's proxy.
# Returns: (the turn's result, the notes the tool got, the session's boundary).
def _turn(w, place, route, model, limit=2.0):
    srv, notes = _tools()
    s = gateway.open_session(route=route, model=model, instructions="You plan.",
                             tools_socket=srv.path, place=place, limit=limit,
                             proxy=w["proxy"], agent="planner")
    try:
        r = s.turn(text="Plan it.", images=[], output_schema=None, timeout=240,
                   max_requests=10)
        boundary = dict(s.runtime.boundary)
    finally:
        s.close()
        srv.close()
    return r, notes, boundary


def test_on_an_anthropic_key_claude_code_plans_through_haskaps_proxy(world, tmp_path):
    place = tmp_path / "planner-0123456789abcdef.gateway"
    r, notes, boundary = _turn(world, place, "anthropic", "claude-haiku-5-5")
    assert r["status"] == "completed" and r["text"] == "Planned.", r
    assert notes == ["seen"]                       # Haskap's tool, over MCP
    assert boundary["network"] == "haskap-proxy-only" and boundary["auth_method"] == "haskap_grant"
    assert boundary["tools_offered"] == ["mcp__haskap__note"]
    seen = world["provider"].seen
    assert [x["path"] for x in seen] == ["/v1/messages", "/v1/messages"], seen
    # The key is the proxy's, added there; the sandbox's token never reaches the provider.
    assert all(_h(x, "x-api-key") == KEYS["ANTHROPIC_API_KEY"] for x in seen)
    assert not any("hx-" in json.dumps(x["headers"]) for x in seen)
    # Priced on the conversation's ledger, kept in its place.
    assert r["usd"] > 0 and r["limit"] == 2.0
    assert gateway.spending(place)["usd"] == pytest.approx(r["usd"])
    log = [json.loads(x) for x in (tmp_path / "proxy" / "proxy.jsonl").read_text(encoding="utf-8").splitlines()]
    assert {x.get("role") for x in log if x.get("role")} == {"haskap:planner"}


def test_on_openrouter_its_requests_are_translated_and_answered_back(world, tmp_path):
    place = tmp_path / "planner-1123456789abcdef.gateway"
    r, notes, _b = _turn(world, place, "openrouter", "anthropic/claude-haiku-5.5")
    assert r["status"] == "completed" and r["text"] == "Planned.", r
    assert notes == ["seen"]
    seen = world["provider"].seen
    assert seen and all(x["path"].endswith("/chat/completions") for x in seen)
    assert all(_h(x, "authorization") == "Bearer " + KEYS["OPENROUTER_API_KEY"] for x in seen)


def test_the_spending_limit_carries_over_and_stops_before_sending(world, tmp_path):
    place = tmp_path / "planner-2123456789abcdef.gateway"
    r, _n, _b = _turn(world, place, "anthropic", "claude-haiku-5-5")
    assert r["status"] == "completed"
    spent = gateway.spending(place)["usd"]
    before = len(world["provider"].seen)
    # A new session at a limit below what was spent sends nothing.
    r2, notes, _b = _turn(world, place, "anthropic", "claude-haiku-5-5", limit=spent / 2)
    assert r2["status"] == "failed" and r2["failure"]["code"] == gateway.SPEND_CODE
    assert len(world["provider"].seen) == before and notes == []


def test_connections_it_does_not_run_on_are_refused_with_why(monkeypatch):
    assert "not a model connection" in gateway.refusal("nosuch")
    # Kimi Code's membership key is kept but not used by Haskap's own client.
    from harness.haskap_agents import hosting as h

    monkeypatch.setattr(h, "_kimi_via", lambda: "key")
    why = hosting.refusal("kimi-code/kimi-for-coding")
    assert why and "Continue with Kimi" in why
    assert hosting.through_gateway("kimi-code/kimi-for-coding")
    assert not hosting.through_gateway("claude-code/claude-haiku-5-5")
    assert hosting.through_gateway("anthropic/claude-haiku-5-5")
