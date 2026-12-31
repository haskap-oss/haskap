# tests/providers/test_chat_to_messages.py
# Purpose: Checks Chat Completions to Anthropic Messages and back (harness.providers
#   .chat_messages) and the proxy's use of it for an entry's OpenAI-compatible client on an
#   Anthropic API key: the request (system, pictures, files, tool calls and their results,
#   tools, tool_choice, structured output, effort, stop) read into Messages, sampling settings
#   Messages refuses left out and what it cannot give refused; the answer, whole and streamed
#   (text, thinking, tool calls with their streamed arguments, finish reasons, usage, [DONE]),
#   and Anthropic's errors given back as Chat Completions; and, through the real proxy and
#   ledger against a local Anthropic stand-in, that the request goes to /v1/messages with the
#   proxy's key, is reserved, priced and recorded from Anthropic's own usage, stopped unsent
#   past the run's spending limit, and answered to the client as Chat Completions.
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

from harness.providers import chat_messages as cm
from harness.providers import wire
from harness.record.budget import Ledger

SONNET = "anthropic/claude-sonnet-5"
USAGE = {"input_tokens": 1000, "cache_read_input_tokens": 200,
         "cache_creation_input_tokens": 100, "output_tokens": 50}


def _sse(kind: str, doc: dict) -> bytes:
    return f"event: {kind}\ndata: {json.dumps({'type': kind, **doc})}\n\n".encode()


# A Messages stream: a thinking block, text, one tool call with its arguments in two parts.
STREAM = b"".join([
    _sse("message_start", {"message": {"id": "msg_1", "type": "message", "role": "assistant",
                                       "model": "claude-sonnet-5", "content": [],
                                       "usage": {"input_tokens": 1000,
                                                 "cache_read_input_tokens": 200,
                                                 "cache_creation_input_tokens": 100,
                                                 "output_tokens": 1}}}),
    _sse("ping", {}),
    _sse("content_block_start", {"index": 0, "content_block": {"type": "thinking",
                                                               "thinking": ""}}),
    _sse("content_block_delta", {"index": 0, "delta": {"type": "thinking_delta",
                                                       "thinking": "Weighing it."}}),
    _sse("content_block_delta", {"index": 0, "delta": {"type": "signature_delta",
                                                       "signature": "sig"}}),
    _sse("content_block_stop", {"index": 0}),
    _sse("content_block_start", {"index": 1, "content_block": {"type": "text", "text": ""}}),
    _sse("content_block_delta", {"index": 1, "delta": {"type": "text_delta",
                                                       "text": "Looking it up."}}),
    _sse("content_block_stop", {"index": 1}),
    _sse("content_block_start", {"index": 2, "content_block": {
        "type": "tool_use", "id": "toolu_1", "name": "search", "input": {}}}),
    _sse("content_block_delta", {"index": 2, "delta": {"type": "input_json_delta",
                                                       "partial_json": "{\"q\": "}}),
    _sse("content_block_delta", {"index": 2, "delta": {"type": "input_json_delta",
                                                       "partial_json": "\"tea\"}"}}),
    _sse("content_block_stop", {"index": 2}),
    _sse("message_delta", {"delta": {"stop_reason": "tool_use"},
                           "usage": {"output_tokens": 50}}),
    _sse("message_stop", {}),
])


def _chunks(data: bytes) -> list:
    out = []
    for event in data.decode().split("\n\n"):
        for line in event.splitlines():
            if line.startswith("data: "):
                payload = line[6:]
                out.append(payload if payload == "[DONE]" else json.loads(payload))
    return out


# ------------------------------------------------------------------ the request

def test_a_chat_request_is_read_into_messages():
    doc = {
        "model": "claude-sonnet-5", "max_completion_tokens": 900, "stream": True,
        "temperature": 0.2, "top_p": 0.9, "presence_penalty": 0, "seed": 4,
        "stop": ["END", " "], "user": "run-1", "reasoning_effort": "minimal",
        "parallel_tool_calls": False,
        "response_format": {"type": "json_schema", "json_schema": {
            "name": "answer", "schema": {"type": "object", "properties": {}}}},
        "tools": [{"type": "function", "function": {
            "name": "search", "description": "Search the web",
            "parameters": {"type": "object", "properties": {"q": {"type": "string"}}},
            "strict": True}}],
        "tool_choice": "auto",
        "messages": [
            {"role": "system", "content": "Be brief."},
            {"role": "developer", "content": [{"type": "text", "text": "Cite sources."}]},
            {"role": "user", "content": [
                {"type": "text", "text": "What is this?"},
                {"type": "image_url", "image_url": {"url": "data:image/png;base64,iVBO"}},
                {"type": "image_url", "image_url": {"url": "https://example.org/a.png"}},
                {"type": "file", "file": {"file_data": "data:application/pdf;base64,JVBE",
                                          "filename": "a.pdf"}},
                {"type": "file", "file": {"file_data": "data:text/plain;base64,aGk="}}]},
            {"role": "assistant", "content": None, "tool_calls": [
                {"id": "c1", "type": "function",
                 "function": {"name": "search", "arguments": "{\"q\": \"a\"}"}},
                {"id": "c2", "type": "function",
                 "function": {"name": "search", "arguments": "{\"q\": \"b\"}"}}]},
            {"role": "tool", "tool_call_id": "c1", "content": "first"},
            {"role": "tool", "tool_call_id": "c2", "content": [{"type": "text",
                                                                "text": "second"}]},
            {"role": "user", "content": "Thanks; and?"},
        ],
    }
    got = cm.request(doc)
    assert got["model"] == "claude-sonnet-5" and got["max_tokens"] == 900
    assert got["stream"] is True and got["stop_sequences"] == ["END"]
    assert got["system"] == [{"type": "text", "text": "Be brief."},
                             {"type": "text", "text": "Cite sources."}]
    # Sampling settings the current models refuse, and hints Messages has not, are left out.
    for gone in ("temperature", "top_p", "presence_penalty", "seed", "response_format",
                 "max_completion_tokens", "reasoning_effort", "parallel_tool_calls", "user"):
        assert gone not in got, gone
    assert got["metadata"] == {"user_id": "run-1"}
    assert got["output_config"] == {"format": {"type": "json_schema", "schema": {
        "type": "object", "properties": {}}}, "effort": "low"}
    assert got["tools"] == [{"name": "search", "description": "Search the web", "strict": True,
                             "input_schema": {"type": "object",
                                              "properties": {"q": {"type": "string"}}}}]
    assert got["tool_choice"] == {"type": "auto", "disable_parallel_tool_use": True}
    user, assistant, results = got["messages"][:3]
    assert [b["type"] for b in user["content"]] == ["text", "image", "image", "document",
                                                    "document"]
    assert user["content"][1]["source"] == {"type": "base64", "media_type": "image/png",
                                            "data": "iVBO"}
    assert user["content"][2]["source"] == {"type": "url", "url": "https://example.org/a.png"}
    assert user["content"][3]["source"]["media_type"] == "application/pdf"
    assert user["content"][3]["title"] == "a.pdf"
    assert user["content"][4]["source"] == {"type": "text", "media_type": "text/plain",
                                            "data": "hi"}
    assert assistant == {"role": "assistant", "content": [
        {"type": "tool_use", "id": "c1", "name": "search", "input": {"q": "a"}},
        {"type": "tool_use", "id": "c2", "name": "search", "input": {"q": "b"}}]}
    # Every result of the turn in one user message, then the person's next words.
    assert results["role"] == "user" and [b["type"] for b in results["content"]] == [
        "tool_result", "tool_result", "text"]
    assert results["content"][0] == {"type": "tool_result", "tool_use_id": "c1",
                                     "content": "first"}
    assert results["content"][1]["content"] == [{"type": "text", "text": "second"}]
    assert len(got["messages"]) == 3


@pytest.mark.parametrize("choice, want", [
    ("none", {"type": "none"}), ("required", {"type": "any"}),
    ({"type": "function", "function": {"name": "search"}}, {"type": "tool", "name": "search"}),
])
def test_tool_choice_is_read(choice, want):
    tools = [{"type": "function", "function": {"name": "search", "parameters": {}}}]
    got = cm.request({"model": "m", "messages": [{"role": "user", "content": "x"}],
                      "tools": tools, "tool_choice": choice})
    assert got["tool_choice"] == want
    assert got["max_tokens"] == cm.DEFAULT_MAX_TOKENS


def test_legacy_functions_and_json_object_are_read():
    got = cm.request({
        "model": "m", "response_format": {"type": "json_object"},
        "functions": [{"name": "lookup", "parameters": {"type": "object"}}],
        "function_call": {"name": "lookup"},
        "messages": [{"role": "user", "content": "x"},
                     {"role": "assistant", "content": "",
                      "function_call": {"name": "lookup", "arguments": "{}"}},
                     {"role": "function", "name": "lookup", "content": "found"}]})
    assert got["tools"][0]["name"] == "lookup"
    assert got["tool_choice"] == {"type": "tool", "name": "lookup"}
    call = got["messages"][1]["content"][0]
    assert call["type"] == "tool_use" and got["messages"][2]["content"][0]["tool_use_id"] == \
        call["id"]
    assert "JSON object" in got["system"][-1]["text"]


@pytest.mark.parametrize("extra", [
    {"n": 2}, {"logprobs": True}, {"modalities": ["text", "audio"]},
    {"messages": [{"role": "user", "content": [{"type": "input_audio", "input_audio": {}}]}]},
    {"messages": [{"role": "user", "content": [{"type": "file", "file": {"file_id": "f"}}]}]},
    {"tools": [{"type": "custom", "custom": {"name": "x"}}]},
    {"messages": []},
], ids=["n", "logprobs", "audio-out", "audio-in", "file-id", "custom-tool", "no-messages"])
def test_what_messages_cannot_give_is_refused(extra):
    with pytest.raises(cm.TranslationError):
        cm.request({"model": "m", "messages": [{"role": "user", "content": "x"}], **extra})


def test_web_search_options_become_anthropics_own_web_search():
    got = cm.request({"model": "m", "messages": [{"role": "user", "content": "x"}],
                      "web_search_options": {"user_location": {
                          "type": "approximate", "approximate": {"country": "CA"}}}})
    assert got["tools"] == [{"type": "web_search_20250305", "name": "web_search",
                             "user_location": {"type": "approximate", "country": "CA"}}]


# ------------------------------------------------------------------ the answer

def test_a_whole_answer_is_given_as_chat_completions():
    got = cm.answer({"id": "msg_1", "model": "claude-sonnet-5", "stop_reason": "tool_use",
                     "usage": USAGE, "content": [
                         {"type": "thinking", "thinking": "Hmm.", "signature": "s"},
                         {"type": "text", "text": "Looking."},
                         {"type": "tool_use", "id": "toolu_1", "name": "search",
                          "input": {"q": "tea"}}]})
    assert got["object"] == "chat.completion" and got["id"] == "chatcmpl-msg_1"
    choice = got["choices"][0]
    assert choice["finish_reason"] == "tool_calls"
    assert choice["message"]["content"] == "Looking."
    assert choice["message"]["reasoning_content"] == "Hmm."
    assert choice["message"]["tool_calls"] == [{"id": "toolu_1", "type": "function",
                                                "function": {"name": "search",
                                                             "arguments": "{\"q\": \"tea\"}"}}]
    assert got["usage"] == {"prompt_tokens": 1300, "completion_tokens": 50,
                            "total_tokens": 1350,
                            "prompt_tokens_details": {"cached_tokens": 200,
                                                      "cache_write_tokens": 100}}


@pytest.mark.parametrize("stop, finish", [("end_turn", "stop"), ("max_tokens", "length"),
                                          ("stop_sequence", "stop"),
                                          ("refusal", "content_filter")])
def test_each_stop_reason_is_its_finish_reason(stop, finish):
    got = cm.answer({"id": "m", "model": "x", "stop_reason": stop,
                     "content": [{"type": "text", "text": "a"}], "usage": USAGE})
    assert got["choices"][0]["finish_reason"] == finish
    assert ("refusal" in got["choices"][0]["message"]) == (stop == "refusal")


def test_an_anthropic_error_is_given_in_openais_shape():
    out = json.loads(cm.error(429, json.dumps({"type": "error", "error": {
        "type": "rate_limit_error", "message": "slow down"}}).encode()))
    assert out == {"error": {"message": "slow down", "type": "rate_limit_exceeded",
                             "param": None, "code": "rate_limit_error"}}
    assert json.loads(cm.error(502, b"not json"))["error"]["message"]


def test_a_stream_is_given_as_chat_completions_chunks():
    s = cm.Stream(include_usage=True)
    out = b""
    for event in STREAM.split(b"\n\n"):
        if event:
            out += s.event(event + b"\n\n")
    chunks = _chunks(out)
    assert chunks[-1] == "[DONE]"
    body = [c for c in chunks if c != "[DONE]"]
    assert {c["id"] for c in body} == {"chatcmpl-msg_1"}
    assert body[0]["choices"][0]["delta"] == {"role": "assistant", "content": ""}
    deltas = [c["choices"][0]["delta"] for c in body if c["choices"]]
    assert "".join(d.get("content") or "" for d in deltas) == "Looking it up."
    assert "".join(d.get("reasoning_content") or "" for d in deltas) == "Weighing it."
    calls = [t for d in deltas for t in d.get("tool_calls") or []]
    assert calls[0] == {"index": 0, "id": "toolu_1", "type": "function",
                        "function": {"name": "search", "arguments": ""}}
    assert "".join(t["function"]["arguments"] for t in calls) == '{"q": "tea"}'
    assert [c["choices"][0]["finish_reason"] for c in body if c["choices"]][-1] == "tool_calls"
    assert body[-1]["choices"] == [] and body[-1]["usage"]["completion_tokens"] == 50
    assert body[-1]["usage"]["prompt_tokens"] == 1300
    # Without asking for usage, no usage chunk.
    plain = cm.Stream()
    tail = plain.event(_sse("message_stop", {}))
    assert tail == b"data: [DONE]\n\n"
    err = _chunks(plain.event(_sse("error", {"error": {"type": "overloaded_error",
                                                       "message": "busy"}})))
    assert err == [{"error": {"message": "busy", "type": "server_error", "param": None,
                              "code": "overloaded_error"}}]


# ------------------------------------------------------------------ through the proxy

# Characters Unicode ends a line at, but a server-sent event does not: an answer keeps them, whole.
def test_a_streamed_answer_keeps_every_character_of_its_text():
    text = "a\u2028b\u2029c\x85d"
    raw = ("event: content_block_delta\r\ndata: " + json.dumps(
        {"type": "content_block_delta", "index": 0, "delta": {"type": "text_delta", "text": text}},
        ensure_ascii=False) + "\r\n\r\n").encode()
    assert _chunks(cm.Stream().event(raw))[0]["choices"][0]["delta"]["content"] == text
    tally = wire.StreamTally(wire.ANTHROPIC)
    assert tally.feed(raw) == [raw]
    assert tally.events == 1 and not tally.garbled


# A digit newer than Python's own list of them is not a count, and the error is still given.
def test_an_error_with_digits_python_does_not_know_is_still_given():
    out = json.dumps({"error": {"message": "prompt is too long: 1\U00010d40 tokens > 5 maximum"}}).encode()
    assert cm.too_long(out) is None
    assert "prompt is too long" in json.loads(cm.messages_error(400, out))["error"]["message"]


class _Anthropic:
    # A local Messages stand-in: answers whole or streamed, or with ``fail`` (status, body).
    def __init__(self, fail: tuple[int, dict] | None = None):
        seen = self.seen = []

        class H(BaseHTTPRequestHandler):
            def log_message(self, *a):
                pass

            def do_POST(self):
                body = json.loads(self.rfile.read(int(self.headers["Content-Length"])))
                seen.append((self.path, dict(self.headers), body))
                if fail is not None:
                    out, code, kind = json.dumps(fail[1]).encode(), fail[0], "application/json"
                elif body.get("stream"):
                    out, code, kind = STREAM, 200, "text/event-stream"
                else:
                    out = json.dumps({"id": "msg_2", "type": "message", "role": "assistant",
                                      "model": body["model"], "stop_reason": "end_turn",
                                      "content": [{"type": "text", "text": "Hello."}],
                                      "usage": USAGE}).encode()
                    code, kind = 200, "application/json"
                self.send_response(code)
                self.send_header("Content-Type", kind)
                self.send_header("Content-Length", str(len(out)))
                self.end_headers()
                self.wfile.write(out)

        self.server = ThreadingHTTPServer(("127.0.0.1", 0), H)
        threading.Thread(target=self.server.serve_forever, daemon=True).start()
        self.url = f"http://127.0.0.1:{self.server.server_address[1]}"

    def close(self):
        self.server.shutdown()
        self.server.server_close()


def _chat(base: str, token: str, body: dict) -> tuple[int, bytes]:
    req = urllib.request.Request(base + "/chat/completions", data=json.dumps(body).encode(),
                                 method="POST", headers={"Authorization": f"Bearer {token}",
                                                         "Content-Type": "application/json"})
    try:
        with urllib.request.urlopen(req, timeout=20) as r:
            return r.status, r.read()
    except urllib.error.HTTPError as e:
        return e.code, e.read()


def _world(monkeypatch, tmp_path, up, run=5.0):
    from harness.runtime import proxy as proxy_mod

    monkeypatch.delenv("HASKAP_MAX_OUTPUT_TOKENS", raising=False)
    monkeypatch.setitem(proxy_mod.UPSTREAM, "anthropic", up.url)
    led = Ledger(run_usd_ceiling=run, stage_usd_ceilings={}, envelope_usd=run * 1.1)
    led.admit(call_id="call-c", stage="build", role="entry", model=SONNET)
    p = proxy_mod.Proxy({"ANTHROPIC_API_KEY": "sk-ant-standin-key-xxxxxxxx"},
                        log_path=tmp_path / "proxy.jsonl", run_id="run-c", ledger=led).start()
    token, _ = p.state.mint(role="entry", call_id="call-c", adapter="anthropic")
    return p, led, token


def _records(tmp_path) -> list[dict]:
    return [json.loads(x) for x in (tmp_path / "proxy.jsonl").read_text(encoding="utf-8").splitlines()]


def test_the_proxy_sends_a_chat_request_as_messages_and_meters_it(tmp_path, monkeypatch):
    up = _Anthropic()
    p, led, token = _world(monkeypatch, tmp_path, up)
    try:
        code, out = _chat(p.base_url, token, {
            "model": "claude-sonnet-5", "temperature": 0.3, "max_tokens": 400,
            "messages": [{"role": "system", "content": "Be brief."},
                         {"role": "user", "content": "Hi"}]})
    finally:
        p.stop()
        up.close()
    assert code == 200, out
    doc = json.loads(out)
    assert doc["object"] == "chat.completion"
    assert doc["choices"][0]["message"]["content"] == "Hello."
    assert doc["usage"]["prompt_tokens"] == 1300
    path, headers, sent = up.seen[0]
    assert path == "/v1/messages"
    headers = {k.lower(): v for k, v in headers.items()}
    assert headers["x-api-key"] == "sk-ant-standin-key-xxxxxxxx"
    assert headers["anthropic-version"]
    assert token not in json.dumps(headers)
    assert sent["system"] == [{"type": "text", "text": "Be brief."}]
    assert sent["messages"] == [{"role": "user", "content": [{"type": "text", "text": "Hi"}]}]
    assert sent["max_tokens"] <= 400 and "temperature" not in sent
    rec = _records(tmp_path)[0]
    assert rec["provider"] == "anthropic" and rec["route"] == "/chat/completions"
    assert rec["usage"] == {"prompt": 1300, "cache_read": 200, "cache_write": 100,
                            "output": 50}
    want = (1000 * 2.00 + 100 * 2.50 + 200 * 0.20 + 50 * 10.00) / 1e6
    assert rec["calculated_usd"] == pytest.approx(want)
    assert led.outstanding["call-c"] == pytest.approx(want)


def test_a_streamed_chat_request_is_relayed_as_chunks_and_metered(tmp_path, monkeypatch):
    up = _Anthropic()
    p, led, token = _world(monkeypatch, tmp_path, up)
    try:
        code, out = _chat(p.base_url, token, {
            "model": "claude-sonnet-5", "stream": True,
            "stream_options": {"include_usage": True},
            "tools": [{"type": "function", "function": {"name": "search",
                                                        "parameters": {"type": "object"}}}],
            "messages": [{"role": "user", "content": "Find tea"}]})
    finally:
        p.stop()
        up.close()
    assert code == 200
    chunks = _chunks(out)
    assert chunks[-1] == "[DONE]"
    deltas = [c["choices"][0]["delta"] for c in chunks[:-1] if c.get("choices")]
    calls = [t for d in deltas for t in d.get("tool_calls") or []]
    assert calls[0]["id"] == "toolu_1"
    assert "".join(t["function"]["arguments"] for t in calls) == '{"q": "tea"}'
    assert chunks[-2]["usage"]["completion_tokens"] == 50
    assert up.seen[0][2]["stream"] is True and up.seen[0][0] == "/v1/messages"
    rec = _records(tmp_path)[0]
    assert rec["usage"]["output"] == 50 and rec["usage"]["prompt"] == 1300
    assert rec["calculated_usd"] > 0 and led.outstanding["call-c"] == pytest.approx(
        rec["calculated_usd"])


def test_an_anthropic_error_reaches_the_chat_client_in_its_shape(tmp_path, monkeypatch):
    up = _Anthropic(fail=(429, {"type": "error", "error": {"type": "rate_limit_error",
                                                           "message": "slow down"}}))
    p, _led, token = _world(monkeypatch, tmp_path, up)
    try:
        code, out = _chat(p.base_url, token, {"model": "claude-sonnet-5",
                                              "messages": [{"role": "user", "content": "x"}]})
    finally:
        p.stop()
        up.close()
    assert code == 429
    assert json.loads(out)["error"] == {"message": "slow down", "type": "rate_limit_exceeded",
                                        "param": None, "code": "rate_limit_error"}


def test_a_chat_request_messages_cannot_give_is_refused_unsent(tmp_path, monkeypatch):
    up = _Anthropic()
    p, _led, token = _world(monkeypatch, tmp_path, up)
    try:
        code, out = _chat(p.base_url, token, {"model": "claude-sonnet-5", "n": 3,
                                              "messages": [{"role": "user", "content": "x"}]})
    finally:
        p.stop()
        up.close()
    assert code == 400 and b"one answer per request" in out
    assert up.seen == []


def test_past_the_spending_limit_a_chat_request_is_refused_unsent(tmp_path, monkeypatch):
    up = _Anthropic()
    p, led, token = _world(monkeypatch, tmp_path, up, run=0.9)
    led.usd = 0.99
    try:
        code, _out = _chat(p.base_url, token, {
            "model": "claude-sonnet-5", "max_tokens": 1000,
            "messages": [{"role": "user", "content": "x" * 400_000}]})
    finally:
        p.stop()
        up.close()
    assert code == 400
    assert up.seen == []
