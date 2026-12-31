# tests/entries/test_crewai_connections.py
# Purpose: The real, pinned crewAI in its jail on every connection Haskap offers, through Haskap's
#   real model proxy on the run's own grant: each key (Anthropic, OpenAI, OpenRouter, Kimi, GLM,
#   Qwen, Gemini), a local model's server and a small local context, against a strict stand-in of
#   that provider (each request checked by the provider's own rules, tests/support/
#   strict_providers.py); and each plan (Claude, ChatGPT, Kimi Code, the GLM Coding Plan, GitHub
#   Copilot) re-hosted on that plan's own runtime against its stand-in. Both entry points on each:
#   the report crew with its planner (a structured answer, a search, a hand-off between agents) and
#   a person's own crew (tasks side by side, a streamed agent, a tool, output_pydantic).
# Used by: pytest (scripts/run_tests.py collects it). Skipped where crewAI, or a plan's pinned
#   client, is not installed, or bubblewrap cannot start a sandbox.

from __future__ import annotations

import json
import threading
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from types import SimpleNamespace

import pytest

from harness import providers
from harness.entries import support
from harness.runtime import dispatch_gate, proxy
from tests.entries.test_crewai_adapter import CLASSIC, REPORT, URL, role_of
from tests.entries.test_real_clients_on_plans import chatgpt_plan  # noqa: F401 - a fixture
from tests.support import crewai_world as cw
from tests.support import strict_providers as sp
from tests.support.glm_coding_fixture import glm  # noqa: F401 - the GLM Coding Plan, stood in

pytestmark = pytest.mark.skipif(not cw.ready(), reason="crewAI is not installed here, or no sandbox")

MODELS = {"anthropic": "anthropic/claude-haiku-4-5", "openai": "openai/gpt-5.5",
          "openrouter": "openrouter/anthropic/claude-sonnet-5.5", "kimi": "kimi/kimi-k3",
          "glm": "glm/glm-5.3", "qwen": "qwen/qwen3-coder-plus", "gemini": "gemini/gemini-3-flash",
          "local": "local/qwen3-coder:30b"}
PLAN = {"list_of_plans_per_task": [{"task_number": i, "task": f"t{i}", "plan": f"PLAN-{i}"}
                                   for i in (1, 2, 3)]}
OPENROUTER_KEY = "sk-or-v1-fixture-key-never-real-1234"


# Returns: A Messages request ``b`` in the shape of a Chat Completions one, for one script.
def as_chat(b: dict) -> dict:
    system = b.get("system") or ""
    if isinstance(system, list):
        system = "\n".join(x.get("text", "") for x in system)
    out = [{"role": "system", "content": system}] if system else []
    for m in b["messages"]:
        blocks = m["content"] if isinstance(m["content"], list) else [
            {"type": "text", "text": m["content"]}]
        for x in blocks:
            if x["type"] == "tool_result":
                c = x.get("content")
                out.append({"role": "tool", "content": c if isinstance(c, str) else json.dumps(c)})
        text = "\n".join(x["text"] for x in blocks if x["type"] == "text")
        calls = [x for x in blocks if x["type"] == "tool_use"]
        if text or calls:
            out.append({"role": m["role"], "content": text, "tool_calls": calls})
    return {"messages": out, "tools": [{"function": {"name": t["name"]}} for t in b.get("tools") or []],
            "response_format": (b.get("output_config") or {}).get("format")}


# A strict stand-in of one provider answering with ``script(chat-shaped body)`` (a message, or an
# error as (status, document)); ``no_schema``: it refuses the JSON schema field.
def strict(script, *, limit_field: str = "", schema_refused: tuple = (), no_schema: bool = False):
    seen: list[dict] = []

    class Handler(BaseHTTPRequestHandler):
        def do_POST(self):
            b = json.loads(self.rfile.read(int(self.headers.get("Content-Length") or 0)) or b"{}")
            messages = self.path.endswith("/messages")
            why = (sp.messages_refusal(b) if messages
                   else sp.chat_refusal(b, limit_field, schema_refused))
            if no_schema and (b.get("response_format") or {}).get("type") == "json_schema":
                why = why or "response_format.type json_schema is not supported by this model"
            seen.append({"path": self.path, "body": b, "refused": why,
                         "auth": (self.headers.get("Authorization") or "")
                         + (self.headers.get("x-api-key") or "")})
            if why:
                return self._send(json.dumps({"type": "error", "error": {
                    "type": "invalid_request_error", "message": why}}).encode(), 400)
            chat = as_chat(b) if messages else b
            got = script(chat)
            if isinstance(got, tuple):
                return self._send(json.dumps(got[1]).encode(), got[0])
            calls = got.get("tool_calls") or []
            if messages:
                content = [{"type": "text", "text": got["content"]}] if got.get("content") else []
                content += [{"type": "tool_use", "id": "toolu_" + c["id"],
                             "name": c["function"]["name"],
                             "input": json.loads(c["function"]["arguments"])} for c in calls]
                answer = {"id": f"msg_{len(seen)}", "type": "message", "role": "assistant",
                          "model": b["model"], "content": content, "stop_sequence": None,
                          "stop_reason": "tool_use" if calls else "end_turn",
                          "usage": {"input_tokens": 50, "output_tokens": 10}}
                if b.get("stream"):
                    from harness.entries import rehost

                    turn = rehost.Turn(got.get("content") or "", [
                        ("toolu_" + c["id"], c["function"]["name"], c["function"]["arguments"])
                        for c in calls], 50, 10)
                    asked = rehost.Request(rehost.MESSAGES, b["model"], "", [], [], True)
                    return self._send(rehost.encode(asked, turn)[1], 200, "text/event-stream")
                return self._send(json.dumps(answer).encode())
            base = {"id": f"c{len(seen)}", "created": 1, "model": b["model"]}
            finish = "tool_calls" if calls else "stop"
            usage = {"prompt_tokens": 50, "completion_tokens": 10, "total_tokens": 60}
            if not b.get("stream"):
                return self._send(json.dumps({**base, "object": "chat.completion", "usage": usage,
                    "choices": [{"index": 0, "message": got, "finish_reason": finish}]}).encode())
            delta = {k: v for k, v in got.items() if v is not None}
            for i, c in enumerate(delta.get("tool_calls") or []):
                c["index"] = i
            rows = [{**base, "object": "chat.completion.chunk", "choices": [
                        {"index": 0, "delta": delta, "finish_reason": None}]},
                    {**base, "object": "chat.completion.chunk", "usage": usage, "choices": [
                        {"index": 0, "delta": {}, "finish_reason": finish}]}]
            self._send(b"".join(b"data: " + json.dumps(r).encode() + b"\n\n" for r in rows)
                       + b"data: [DONE]\n\n", 200, "text/event-stream")

        def do_GET(self):
            self._send(b'{"object": "list", "data": []}')

        def _send(self, data, status=200, ctype="application/json"):
            self.send_response(status)
            self.send_header("Content-Type", ctype)
            self.send_header("Content-Length", str(len(data)))
            self.end_headers()
            self.wfile.write(data)

        def log_message(self, *a):
            pass

    srv = ThreadingHTTPServer(("127.0.0.1", 0), Handler)
    threading.Thread(target=srv.serve_forever, daemon=True).start()
    return srv, f"http://127.0.0.1:{srv.server_address[1]}", seen


# The first web address a tool's result in ``body`` gave (Haskap's search, stood in, names its own).
def found_url(body: dict) -> str:
    import re

    for m in body["messages"]:
        if m["role"] == "tool":
            got = re.search(r"https?://[^\s\"'\\)]+", str(m["content"]))
            if got:
                FOUND[0] = got.group(0)
    return FOUND[0]


FOUND = [URL]


# The report crew with its planner.
def report_script(body: dict) -> dict:
    role, last, text = role_of(body), body["messages"][-1], cw.text_of(body)
    url = found_url(body)
    report = REPORT.replace(URL, url)
    if role == "Task Execution Planner":
        # As a model with no JSON schema field answers: JSON in a fence, with words round it.
        return cw.say("Here it is:\n```json\n" + json.dumps(PLAN) + "\n```\nDone.")
    if role == "Senior Researcher" and "Is 3 kg right?" not in text:
        return (cw.say(f"- 3 kg a plant ({url})") if last["role"] == "tool"
                else cw.call(("search_the_web", {"query": "haskap"})))
    if role == "Editor" and last["role"] != "tool":
        return cw.call(("ask_question_to_coworker", {
            "question": "Is 3 kg right?", "context": "yield", "coworker": "Senior Researcher"}))
    return cw.say(report)


# A person's crew: two tasks side by side (one agent streamed, with a tool), then a structured one.
def own_script(body: dict) -> dict:
    text, last = cw.text_of(body), body["messages"][-1]
    if "COUNT the words" in text:
        return cw.say('```json\n{"title": "T", "words": 2}\n```')
    if "shout" in cw.tools_of(body) and last["role"] != "tool":
        return cw.call(("shout", {"text": "blue"}))
    return cw.say("an other line" if "OTHER on" in text else f"line: {last['content']}")


OWN = {**CLASSIC, "src/mine/crew.py": CLASSIC["src/mine/crew.py"].replace(
    'llm="anthropic/claude-x"', 'llm=LLM(model="anthropic/claude-x", stream=True)').replace(
        "from crewai import Agent,", "from crewai import LLM, Agent,")}


# Runs one entry point on ``provider`` through the real proxy and a strict stand-in.
def on_provider(tmp_path, monkeypatch, provider: str, point: str, *, no_schema=False, script=None,
                context: int = 0):
    a = providers.adapter(provider)
    model = MODELS[provider]
    field = "" if provider == "anthropic" else (a.output_limit_field or "max_completion_tokens")
    srv, base, seen = strict(script or (report_script if point == "report" else own_script),
                             limit_field=field, no_schema=no_schema,
                             schema_refused=("$schema", "propertyNames") if provider == "gemini"
                             else ())
    monkeypatch.setitem(proxy.UPSTREAM, provider, base + ("" if provider == "anthropic" else "/v1"))
    monkeypatch.setattr(dispatch_gate, "decide", lambda route, **kw: SimpleNamespace(
        ok=True, billing="api", state="on", reason="", code=""))
    keys = {x.env: f"sk-fixture-never-real-{x.id}-0123456789abcdef"
            for x in providers.registry().values() if x.env}
    keys.update(ANTHROPIC_API_KEY="sk-ant-fixture-never-real-0123456789",
                OPENROUTER_API_KEY=OPENROUTER_KEY)
    if provider == "local":
        from harness.providers import local_models

        local_models.save(base + "/v1", [model.split("/", 1)[1]])
        if context:
            monkeypatch.setattr(local_models, "context", lambda *_a, **_k: context)
    try:
        with proxy.Proxy(dict(keys), generations={}) as p:
            r = cw.run(tmp_path, monkeypatch, point,
                       "planning: on\nHow much?" if point == "report" else '{"topic": "haskap"}',
                       lambda b, n: cw.say("not here"), web=True,
                       files=OWN if point == "run" else None, state=p.state,
                       port=int(p.base_url.rsplit(":", 1)[1]), provider=provider,
                       connection=support.connection_of(provider), model=model, timeout_s=240)
            calls = list(p.state.calls)
    finally:
        srv.shutdown()
        srv.server_close()
    return r, seen, calls, keys


# Holds one run's result: it completed, with what each entry point's script makes.
def holds(r, point: str) -> None:
    assert r.outcome.status == "completed", (r.outcome, r.record)
    if point == "report":
        assert (r.out / "report.md").read_text(encoding="utf-8") == REPORT.replace(URL, FOUND[0])
        assert r.record["planning"] is True and r.record["searches"]
        assert [s["to"] for s in r.record["steps"] if s["what"] == "handed to a coworker"] == [
            "Senior Researcher"]
    else:
        assert json.loads((r.out / "result.json").read_text(encoding="utf-8")) == {"title": "T", "words": 2}


@pytest.mark.parametrize("point", ["report", "run"])
@pytest.mark.parametrize("provider", sorted(MODELS))
def test_it_runs_on_every_key_and_a_local_model(tmp_path, monkeypatch, provider, point):
    assert support.adapter_refusal(cw.entry().manifest, support.connection_of(provider),
                                   "local") == ""
    r, seen, calls, keys = on_provider(tmp_path, monkeypatch, provider, point)
    holds(r, point)
    assert not [s["refused"] for s in seen if s["refused"]], [s["refused"] for s in seen]
    # Every request through the proxy on the run's grant, the provider given its own key.
    models = [c for c in calls if c.provider == provider]
    assert len([c for c in models if c.status == 200]) == len(seen)
    key = {"anthropic": keys["ANTHROPIC_API_KEY"], "openrouter": OPENROUTER_KEY, "local": ""}.get(
        provider) if provider in ("anthropic", "openrouter", "local") else keys[
            providers.adapter(provider).env]
    assert all(key in s["auth"] and "hx-" not in s["auth"] for s in seen)
    bare = MODELS[provider].split("/", 1)[1]
    assert {s["body"]["model"] for s in seen} == {bare}
    text = json.dumps([s["body"] for s in seen])
    if point == "report":
        assert "PLAN-1" in text
    if point == "run":
        assert any(s["body"].get("stream") for s in seen) or provider == "anthropic"
        assert "line: BLUE" in text


# A provider that refuses the JSON schema field: asked again without it, the schema in words.
@pytest.mark.parametrize("provider", ["openai", "qwen", "local"])
def test_a_refused_schema_field_is_asked_again_in_words(tmp_path, monkeypatch, provider):
    r, seen, _calls, _ = on_provider(tmp_path, monkeypatch, provider, "report", no_schema=True)
    holds(r, "report")
    refused = [s for s in seen if s["refused"]]
    assert len(refused) == 1 and "json_schema" in refused[0]["refused"]
    planner = [s for s in seen if "Task Execution Planner" in json.dumps(s["body"])]
    assert "list_of_plans_per_task" in json.dumps(planner[-1]["body"]["messages"])


# A small local context: a page it reads is cut to a quarter of the window by Haskap's tool, and
# crewAI itself keeps a result still too big for the window out of the conversation (its own
# temporary artifact, with a preview); a request past the window is refused by the server as a
# context error, which crewAI answers by summarising its conversation, and the crew goes on.
def test_a_small_local_context(tmp_path, monkeypatch):
    full = []

    def script(body):
        if role_of(body) == "Reporting Analyst" and not full:
            full.append(1)
            return (400, {"error": {"message": "context length exceeded: the request is longer "
                                    "than the model's context window",
                                    "code": "context_length_exceeded"}})
        if role_of(body) == "Senior Researcher" and not any(
                m["role"] == "tool" for m in body["messages"]):
            return cw.call(("read_a_web_page", {"url": URL}))
        return cw.say(REPORT)

    big = {URL: "haskap berry " * 3000}
    a = providers.adapter("local")
    assert a is not None
    from harness.providers import local_models

    srv, base, seen = strict(lambda b: script(b))
    monkeypatch.setitem(proxy.UPSTREAM, "local", base + "/v1")
    monkeypatch.setattr(dispatch_gate, "decide", lambda route, **kw: SimpleNamespace(
        ok=True, billing="api", state="on", reason="", code=""))
    local_models.save(base + "/v1", ["qwen3-coder:30b"])
    monkeypatch.setattr(local_models, "context", lambda *_a, **_k: 4096)
    try:
        with proxy.Proxy({}, generations={}) as p:
            r = cw.run(tmp_path, monkeypatch, "report", "How much?", lambda b, n: cw.say("no"),
                       web=True, pages=big, state=p.state,
                       port=int(p.base_url.rsplit(":", 1)[1]), provider="local",
                       connection="local", model="local/qwen3-coder:30b")
    finally:
        srv.shutdown()
    page = next(str(m["content"]) for s in seen for m in s["body"]["messages"]
                if m["role"] == "tool")
    assert ("cut here" in page and len(page) <= 4300) or "stored as temporary artifact" in page, page
    assert r.outcome.status == "completed", (r.outcome, r.record)
    assert full, "no request went past the window"
    # crewAI went on past the refused request: it summarised what the analyst had and asked again.
    at = next(i for i, s in enumerate(seen) if "Reporting Analyst" in json.dumps(s["body"])[:400])
    after = [json.dumps(s["body"]) for s in seen[at + 1:]]
    assert after and any("summar" in a.lower() for a in after), after[:1]


PLANS = {"claude": ("claude_sub", "claude-code", "claude-code/claude-haiku-5-5"),
         "chatgpt": ("chatgpt_sub", "chatgpt", "chatgpt/gpt-6-luna"),
         "kimi": ("kimi_sub", "kimi-code", "kimi-code/kimi-for-coding"),
         "glm": ("glm_sub", "glm-coding", "glm-coding/glm-5.3"),
         "copilot": ("copilot_sub", "copilot", "copilot/claude-sonnet-4.5")}
# One answer at a time, in the order the report crew asks with its planner: the plan's runtime
# is asked by one agent at a time (the editor's turn waits while the researcher answers it).
# Haskap's search, stood in on the real proxy (tests/entries/test_entry_search.py FakeBackend),
# finds this page first.
WIKI = "https://en.wikipedia.org/wiki/Haskap"
REPORT_STEPS = [("text", "Plan:\n```json\n" + json.dumps(PLAN) + "\n```"),
                ("call", "search_the_web", {"query": "haskap"}),
                ("text", f"- 3 kg a plant ({WIKI})"), ("text", REPORT.replace(URL, WIKI)),
                ("call", "ask_question_to_coworker", {
                    "question": "Is 3 kg right?", "context": "yield",
                    "coworker": "Senior Researcher"}),
                ("text", "Yes."), ("text", REPORT.replace(URL, WIKI))]
SOLO = {"crew.jsonc": json.dumps({"agents": ["writer"], "tasks": [{
            "name": "w", "description": "Write on this:\n{topic}", "expected_output": "A line",
            "agent": "writer"}]}),
        "agents/writer.jsonc": json.dumps({"role": "Writer", "goal": "g", "backstory": "b",
                                           "tools": ["SerperDevTool"]})}
SERPER = "search_the_internet_with_serper"
SOLO_STEPS = [("call", SERPER, {"search_query": "haskap"}), ("text", "done: 3 kg")]


# Scripts the plan's stood-in runtime with ``steps``.
def script_plan(request, plan: str, steps: list) -> str:
    from harness.subscription import claude_runtime

    if plan == "claude":
        claude = request.getfixturevalue("claude")
        claude.sign_in()
        claude.world.queue(*({"tool": claude_runtime.TOOL_PREFIX + s[1], "input": s[2]}
                             if s[0] == "call" else {"text": s[1]} for s in steps))
    elif plan == "glm":
        request.getfixturevalue("glm").world.steps.extend(
            {"tool": claude_runtime.TOOL_PREFIX + s[1], "input": s[2]}
            if s[0] == "call" else {"text": s[1]} for s in steps)
    elif plan == "chatgpt":
        from tests.support.standin_responses import call, text

        request.getfixturevalue("chatgpt_plan")["replies"].extend(
            call(s[1], s[2], namespace="mcp__haskap") if s[0] == "call" else text(s[1])
            for s in steps)
    elif plan == "kimi":
        from tests.support.kimi_world import reply_call, reply_text

        kimi = request.getfixturevalue("kimi")
        kimi.real()
        kimi.sign_in()
        left = list(steps)

        def answer(body, n):
            if not left:
                return reply_text("done")
            s = left[0]
            names = [t["function"]["name"] for t in body.get("tools") or []]
            if s[0] == "call" and "mcp__haskap__" + s[1] not in names:
                return reply_text("a side request")
            left.pop(0)
            return (reply_call("mcp__haskap__" + s[1], s[2]) if s[0] == "call"
                    else reply_text(s[1]))

        kimi.world.script = answer
    else:
        request.getfixturevalue("copilot").sign_in()
        return "".join(f"CALL {s[1]} {json.dumps(s[2])}\n" if s[0] == "call" else
                       f"SAY {s[1]}\n" for s in steps)
    return ""


@pytest.mark.parametrize("point", ["report", "run"])
@pytest.mark.parametrize("plan", sorted(PLANS))
def test_it_runs_on_every_plan(request, tmp_path, monkeypatch, plan, point):
    connection, route, model = PLANS[plan]
    m = cw.entry().manifest
    assert m.models.connections[connection] == "rehost"
    assert support.adapter_refusal(m, connection, "local") == ""
    work = tmp_path / "run"
    work.mkdir()
    if plan == "copilot" and point == "report":
        # The stand-in CLI answers by the lines of its prompt, the same for every agent.
        task = "How much?\nSAY " + REPORT.replace("\n", " ") + "\n"
        request.getfixturevalue("copilot").sign_in()
    else:
        steps = REPORT_STEPS if point == "report" else SOLO_STEPS
        lines = script_plan(request, plan, steps)
        task = ("planning: on\nHow much?" if point == "report" else "haskap\n" + lines)
    monkeypatch.setattr(dispatch_gate, "decide", lambda route, **kw: SimpleNamespace(
        ok=True, billing="subscription", state="on", reason="", code=""))
    with proxy.Proxy({}, generations={}) as p:
        try:
            r = cw.run(work, monkeypatch, point, task, lambda b, n: cw.say("not here"), web=True,
                       files=SOLO if point == "run" else None, state=p.state,
                       port=int(p.base_url.rsplit(":", 1)[1]), provider=route,
                       connection=connection, model=model, timeout_s=300)
        finally:
            for convs in list(p.state.rehosted.values()):
                for conv in list(convs.values()):
                    conv.close(wait=5)
        calls = list(p.state.calls)
    assert r.outcome.status == "completed", (r.outcome, r.record)
    mine = [c for c in calls if c.provider == route]
    assert mine and all(c.status == 200 and c.billing == "subscription" for c in mine), calls
    if point == "run":
        assert "3 kg" in (r.out / "result.md").read_text(encoding="utf-8")
        assert r.record["searches"][0]["query"] == "haskap"
    elif plan != "copilot":
        FOUND[0] = WIKI
        holds(r, "report")
        assert len(mine) == len(REPORT_STEPS)
