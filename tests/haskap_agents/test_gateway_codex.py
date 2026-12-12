# tests/haskap_agents/test_gateway_codex.py
# Purpose: Checks Haskap's own agents on a connection that is not a plan and not an Anthropic
#   key (harness.haskap_agents.gateway), offline: the pinned Codex app-server, in its own
#   sandbox with no network of its own, as a client of Haskap's real model proxy through a
#   model provider whose base_url is the proxy, against local stand-in providers. On an OpenAI
#   key its Responses requests go through as they are (tests/support/standin_responses.py); on
#   OpenRouter and a local model's server they are translated to Chat Completions and back
#   (tests/support/stream_standin.py), Haskap's MCP tools (given by Codex in their namespace)
#   included. Either way the agent's only tools are Haskap's (it calls one over MCP), its
#   sandbox holds only the conversation's grant token (the stand-in sees the proxy's key,
#   never the token), every request is priced on the conversation's spending ledger, and at
#   the spending limit nothing more is sent. A conversation left idle has its runtime's whole
#   tree ended and its grant revoked, and its next turn answers on a new runtime.
# Used by: pytest (scripts/run_tests.py collects it). Nothing reaches a provider; no live
#   check exists for these connections on this computer.

from __future__ import annotations

import hashlib
import json
import threading

import pytest

from harness.haskap_agents import gateway, tools
from harness.runtime import proxy as proxy_mod
from tests.support import stream_standin
from tests.support.plan_standin import needs_codex
from tests.support.standin_responses import Responses, call, text

pytestmark = [pytest.mark.toolchain, needs_codex()]

KEYS = {"OPENAI_API_KEY": "sk-openai-gateway-key", "OPENROUTER_API_KEY": "sk-or-gateway-key"}
NS = "mcp__haskap"


# A Chat Completions stand-in that answers by a script: request n gets ``replies[n]`` (a tool
# call {"tool": name, "args"} or {"text"}), the last one again after the script ends.
class Scripted(stream_standin.StreamStandin):
    def __init__(self, replies):
        super().__init__()
        self.replies = list(replies)

    def chat(self, body):
        r = self.replies[min(len(self.seen) - 1, len(self.replies) - 1)]
        self.tool = (r["tool"], r.get("args") or {}) if r.get("tool") else None
        self.text = r.get("text", "")
        return super().chat(body)


# The world: a Responses stand-in as OpenAI, a Chat Completions stand-in as OpenRouter and
# the local model's server, and a real proxy holding stand-in keys, in a local-only process.
# Yields {"responses", "chat", "proxy"}.
@pytest.fixture
def world(tmp_path, monkeypatch):
    monkeypatch.setenv("HASKAP_LOCAL_ONLY", "1")
    responses = Responses(lambda body, n: (call("note", {"text": "seen"}, namespace=NS)
                                           if n == 0 else text("Planned.")))
    chat = Scripted([{"tool": f"{NS}__note", "args": {"text": "seen"}}, {"text": "Planned."}])
    threading.Thread(target=chat.serve_forever, daemon=True).start()
    monkeypatch.setitem(proxy_mod.UPSTREAM, "openai", responses.base_url)
    monkeypatch.setitem(proxy_mod.UPSTREAM, "openrouter", chat.base + "/api/v1")
    from harness.providers import local_models

    # The local model's connection is set up (the person's own server, at the stand-in), so the
    # proxy's prepare() finds it ready: not a setup another test happened to leave behind.
    monkeypatch.setattr(local_models, "base_url", lambda *a, **k: chat.base + "/v1")
    monkeypatch.setattr(local_models, "prepare", lambda *a, **k: "")
    p = proxy_mod.Proxy(dict(KEYS), log_path=tmp_path / "proxy" / "proxy.jsonl",
                        run_id="gateway-codex-test").start()
    try:
        yield {"responses": responses, "chat": chat, "proxy": p}
    finally:
        p.stop()
        chat.shutdown()
        chat.server_close()
        responses.close()


# Returns: (the tool server with one tool, "note", that records what it was given; the notes).
def _tools():
    notes: list[str] = []

    def note(a):
        notes.append(str(a.get("text")))
        return "Noted.", False

    return tools.Server([tools.Spec("note", "Note a word.", {"type": "object", "properties": {
        "text": {"type": "string"}}, "required": ["text"]}, note)]), notes


# Runs one gateway turn of ``route``/``model`` in ``place`` on the world's proxy.
# Returns: (the turn's result, the notes the tool got, the session's boundary, its host).
def _turn(w, place, route, model, limit=2.0):
    srv, notes = _tools()
    s = gateway.open_session(route=route, model=model, instructions="You plan.",
                             tools_socket=srv.path, place=place, limit=limit,
                             proxy=w["proxy"], agent="planner")
    try:
        r = s.turn(text="Plan it.", images=[], output_schema=None, timeout=240,
                   max_requests=10)
        boundary = dict(s.runtime.boundary or {})
        host = s.host
    finally:
        s.close()
        srv.close()
    return r, notes, boundary, host


# Returns: Every tool a Responses request offers, a namespace's as "<namespace>.<name>".
def _offered(body: dict) -> list[str]:
    names: list[str] = []

    def walk(ts, pre=""):
        for t in ts:
            if t.get("type") == "namespace":
                walk(t.get("tools") or [], pre + t["name"] + ".")
            else:
                names.append(pre + str(t.get("name")))

    for it in body.get("input") or []:
        if isinstance(it, dict) and it.get("type") == "additional_tools":
            walk(it.get("tools") or [])
    walk(body.get("tools") or [])
    return names


def test_on_an_openai_key_codex_plans_through_haskaps_proxy(world, tmp_path):
    place = tmp_path / "planner-0123456789abcdef.gateway"
    r, notes, boundary, host = _turn(world, place, "openai", "gpt-5.6-luna")
    assert host == "codex"
    assert r["status"] == "completed" and r["text"] == "Planned.", r
    assert notes == ["seen"]                       # Haskap's tool, over MCP
    assert boundary["network"] == "haskap-proxy-only" and boundary["auth_method"] == "haskap_grant"
    assert boundary["runtime"] == "codex-gateway" and boundary["web_search"] == "disabled"
    seen = [x for x in world["responses"].requests if x["method"] == "POST"]
    assert [x["path"] for x in seen] == ["/v1/responses", "/v1/responses"], seen
    # Only Haskap's tools (and Codex's reading of their MCP resources): no shell, patch, web,
    # image, code-mode or sub-agent tool of its own.
    offered = _offered(seen[0]["body"])
    assert f"{NS}.note" in offered
    assert not [n for n in offered if not n.startswith((NS + ".", "functions.list_mcp_resource",
                                                       "functions.read_mcp_resource"))], offered
    # The key is the proxy's, added there; the sandbox's token never reaches the provider.
    want = hashlib.sha256(("Bearer " + KEYS["OPENAI_API_KEY"]).encode()).hexdigest()
    assert all(x["auth_sha256"] == want for x in seen)
    assert not any("hx-" in json.dumps(x["headers"]) for x in seen)
    # Priced on the conversation's ledger, kept in its place.
    assert r["usd"] > 0 and r["limit"] == 2.0
    assert gateway.spending(place)["usd"] == pytest.approx(r["usd"])
    log = [json.loads(x) for x in (tmp_path / "proxy" / "proxy.jsonl").read_text(encoding="utf-8").splitlines()]
    assert {x.get("role") for x in log if x.get("role")} == {"haskap:planner"}


@pytest.mark.parametrize("route,model", [("openrouter", "anthropic/claude-haiku-5.5"),
                                         ("local", "qwen3-coder")])
def test_on_a_chat_completions_connection_its_requests_are_translated_and_back(
        world, tmp_path, route, model):
    place = tmp_path / "planner-1123456789abcdef.gateway"
    r, notes, _b, host = _turn(world, place, route, model)
    assert host == "codex"
    assert r["status"] == "completed" and r["text"] == "Planned.", r
    assert notes == ["seen"]                       # the namespaced MCP tool, called back in it
    seen = world["chat"].seen
    assert seen and all(x["path"].endswith("/chat/completions") for x in seen)
    first = seen[0]["body"]
    assert [t["function"]["name"] for t in first.get("tools") or []
            if t["function"]["name"].startswith(NS)] == [f"{NS}__note"]
    # The second request carries the call, by its one name, and its result.
    second = seen[1]["body"]["messages"]
    calls = [c["function"]["name"] for m in second for c in m.get("tool_calls") or []]
    assert calls == [f"{NS}__note"]
    assert any(m.get("role") == "tool" and "Noted." in str(m.get("content")) for m in second)
    if route == "openrouter":
        assert all(stream_standin_auth(x) == "Bearer " + KEYS["OPENROUTER_API_KEY"]
                   for x in seen)


# Returns: The authorization header a Chat Completions stand-in request carried.
def stream_standin_auth(x: dict):
    return {k.lower(): v for k, v in x["headers"].items()}.get("authorization")


def test_a_picture_reaches_the_model_and_its_copy_is_removed(world, tmp_path):
    import base64

    pic = tmp_path / "shot.png"
    pic.write_bytes(base64.b64decode(
        "iVBORw0KGgoAAAANSUhEUgAAAAEAAAABCAYAAAAfFcSJAAAADUlEQVR42mP8z8BQDwAEhQGAhKmMIQAAAAB"
        "JRU5ErkJggg=="))
    world["responses"].script = lambda body, n: text("Seen.")
    srv, _notes = _tools()
    place = tmp_path / "planner-3123456789abcdef.gateway"
    s = gateway.open_session(route="openai", model="gpt-5.6-luna", instructions="You plan.",
                             tools_socket=srv.path, place=place, limit=2.0,
                             proxy=world["proxy"], agent="planner")
    try:
        r = s.turn(text="What is this?", images=[str(pic)], output_schema=None, timeout=240,
                   max_requests=5)
        home = s.runtime.home
    finally:
        s.close()
        srv.close()
    assert r["status"] == "completed" and r["text"] == "Seen.", r
    body = [x for x in world["responses"].requests if x["method"] == "POST"][-1]["body"]
    assert "input_image" in json.dumps(body)
    assert not list((home / "inputs").glob("*/*"))


def test_the_spending_limit_carries_over_and_stops_before_sending(world, tmp_path):
    place = tmp_path / "planner-2123456789abcdef.gateway"
    r, _n, _b, _h = _turn(world, place, "openai", "gpt-5.6-luna")
    assert r["status"] == "completed"
    spent = gateway.spending(place)["usd"]
    before = len(world["responses"].requests)
    r2, notes, _b, _h = _turn(world, place, "openai", "gpt-5.6-luna", limit=spent / 2)
    assert r2["status"] == "failed" and r2["failure"]["code"] == gateway.SPEND_CODE
    assert len(world["responses"].requests) == before and notes == []


# A conversation with Haskap on an API key, left idle (harness.haskap_agents.conversation's idle
# reaper, on a fake clock): its session is closed, the pinned Codex app-server's whole process
# tree ends and the conversation's grant on the proxy is revoked, with what it spent kept; the
# next turn opens a new runtime, is handed the conversation so far, and answers.
def test_an_idle_conversation_ends_its_runtime_and_grant_and_the_next_turn_answers(
        world, tmp_path, monkeypatch):
    from harness.haskap_agents import conversation, planner
    from tests.support import procs

    now = [100_000.0]
    monkeypatch.setattr(conversation, "_clock", lambda: now[0])
    monkeypatch.setattr(gateway, "refusal", lambda route: "")
    world["responses"].script = lambda body, n: text("Planned.")
    before = set(procs.codex_runtimes())
    opened: list = []

    def opener(**kw):
        s = gateway.open_session(route=kw["route"], model=kw["model"],
                                 instructions=kw["instructions"],
                                 tools_socket=kw["tools_socket"], place=kw["place"],
                                 limit=kw["limit"], proxy=world["proxy"], agent=kw["agent"])
        opened.append(s)
        return s, {}

    root = tmp_path / "conversations"
    v = planner.start("Plan a small fix", "openai/gpt-5.6-luna", root=root, opener=opener)
    cid = v["id"]
    try:
        assert v["messages"][-1]["text"] == "Planned."
        mine = set(procs.codex_runtimes()) - before
        assert mine, "the session's Codex runtime is not running"
        grant = opened[0].grant_id
        spent = gateway.spending(conversation._LIVE[cid].place())["usd"]
        now[0] += conversation.IDLE_SECONDS
        assert conversation.close_idle() == [cid]
        assert not set(procs.codex_runtimes()) & mine, "its runtime's tree did not end"
        state = world["proxy"].state
        assert [g.revoked for g in state._grants.values() if g.grant_id == grant] == [True]
        assert gateway.spending(root / f"{cid}.gateway")["usd"] == pytest.approx(spent)
        v = planner.say(cid, "Anything else?", root=root, opener=opener)
        assert len(opened) == 2 and v["messages"][-1]["text"] == "Planned."
        told = json.dumps([x["body"] for x in world["responses"].requests
                           if x["method"] == "POST"][-1])
        assert "This conversation was started earlier" in told and "Plan a small fix" in told
    finally:
        live = conversation._LIVE.get(cid)
        if live is not None:
            live.close()
    assert not set(procs.codex_runtimes()) - before
