# tests/support/stream_standin.py
# Purpose: A local stand-in provider that streams, in the shapes the providers document.
# Used by: tests/providers/test_proxy_streaming.py, tests/providers/test_reply_stream.py,
#   tests/journeys/test_prelive_stream_faults.py; the scripted CLI that tests/support/standin.py
#   writes uses anthropic_events and chat_events.
# Anthropic Messages (`POST /v1/messages`: message_start, content_block_*, message_delta with the
# cumulative output count, message_stop) and OpenAI Chat Completions (`POST /chat/completions` or
# `/v1/chat/completions`: chunks, usage in a last chunk only when stream_options.include_usage asks
# for it, then [DONE]). A request without `"stream": true` is answered whole, with the same usage,
# so a test can compare the two.
# What it answers is set on the server: `text` (assistant text), `tool` (a tool call: name and
# arguments, sent in `fragment`-sized pieces of the argument JSON), `reasoning` (thinking /
# reasoning_content that precedes the answer), the usage. `delay` spaces the events; `gate`, when
# set, is waited on (up to `gate_timeout`) before the last event, and `gate_opened` says whether it
# was opened in time, so a test can tell an incremental relay from a buffered one without timing
# guesses. `cut_after` drops the connection after that many events; `faults` breaks streams one
# request at a time (FAULTS). Serves only 127.0.0.1.

from __future__ import annotations

import json
import threading
import time
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer

ANTHROPIC_USAGE = {"input_tokens": 1200, "cache_read_input_tokens": 3000,
                   "cache_creation_input_tokens": 400, "output_tokens": 90}
CHAT_USAGE = {"prompt_tokens": 1500, "completion_tokens": 70, "total_tokens": 1570,
              "prompt_tokens_details": {"cached_tokens": 1000}}


# `s` cut into pieces of `n` characters ([""] for an empty string).
def _pieces(s: str, n: int) -> list[str]:
    return [s[i:i + n] for i in range(0, len(s), n)] or [""]


# The stand-in's request handler.
class _Handler(BaseHTTPRequestHandler):
    server: StreamStandin

    # Silences the default request log.
    def log_message(self, *a):
        return

    # Records the request and answers Messages or Chat Completions, whole or streamed (with the next
    # queued fault, the gate, the delay and cut_after applied); 404 for other paths.
    # Side effects: resets `sent` for each stream and appends each event sent.
    def do_POST(self):
        body = json.loads(self.rfile.read(int(self.headers.get("Content-Length") or 0)) or b"{}")
        self.server.seen.append({"path": self.path, "headers": dict(self.headers), "body": body})
        if self.path.endswith("/messages"):
            events, whole = self.server.anthropic(body)
        elif self.path.endswith("/chat/completions"):
            events, whole = self.server.chat(body)
        else:
            data = json.dumps({"error": {"message": "not found"}}).encode()
            self.send_response(404)
            self.send_header("Content-Type", "application/json")
            self.send_header("Content-Length", str(len(data)))
            self.end_headers()
            self.wfile.write(data)
            return
        if not body.get("stream"):
            data = json.dumps(whole).encode()
            self.send_response(200)
            self.send_header("Content-Type", "application/json")
            self.send_header("Content-Length", str(len(data)))
            self.end_headers()
            self.wfile.write(data)
            return
        self.send_response(200)
        self.send_header("Content-Type", "text/event-stream")
        self.send_header("Cache-Control", "no-cache")
        self.end_headers()
        srv = self.server
        srv.sent = []
        with srv.lock:
            fault = srv.faults.pop(0) if srv.faults else None
        srv.faulted.append(fault)
        if fault is not None:
            events = faulty(events, fault, chat=not self.path.endswith("/messages"))
        for i, ev in enumerate(events):
            if srv.cut_after is not None and i >= srv.cut_after:
                return                      # the connection drops mid-answer
            if i == len(events) - 1 and srv.gate is not None:
                srv.gate_opened = srv.gate.wait(srv.gate_timeout)
            if i and srv.delay:
                time.sleep(srv.delay)
            self.wfile.write(ev)
            self.wfile.flush()
            srv.sent.append(ev)


# One server-sent event (with an event name when given).
def _sse(data: dict | str, event: str = "") -> bytes:
    text = data if isinstance(data, str) else json.dumps(data)
    return (f"event: {event}\n" if event else "").encode() + f"data: {text}\n\n".encode()


# The stand-in server on 127.0.0.1 (a free port); its attributes set what it answers (see the
# module comment). State: every request seen, the last stream's events, the faults queued and what
# each streamed request got.
class StreamStandin(ThreadingHTTPServer):
    daemon_threads = True

    # Binds a free port with a default text answer and the default usage.
    def __init__(self):
        super().__init__(("127.0.0.1", 0), _Handler)
        self.seen: list[dict] = []
        self.text = "Which file holds the pagination code?"
        self.tool: tuple[str, dict] | None = None
        self.reasoning = ""
        self.fragment = 7
        self.anthropic_usage = dict(ANTHROPIC_USAGE)
        self.chat_usage = dict(CHAT_USAGE)
        self.delay = 0.0
        self.gate: threading.Event | None = None
        self.gate_timeout = 5.0
        self.gate_opened: bool | None = None
        self.cut_after: int | None = None
        self.sent: list[bytes] = []         # the events of the last stream, as sent
        # Faults, off by default: one per streamed request, in order, each a
        # name in `FAULTS` (None for a sound stream); `faulted` is what
        # each streamed request got.
        self.lock = threading.Lock()
        self.faults: list[str | None] = []
        self.faulted: list[str | None] = []

    # The server's base URL.
    @property
    def base(self) -> str:
        return f"http://127.0.0.1:{self.server_address[1]}"

    # ------------------------------------------------------------ answers

    # The configured answer as a whole Messages response and its stream events.
    def anthropic(self, body: dict) -> tuple[list[bytes], dict]:
        content: list[dict] = []
        if self.reasoning:
            content.append({"type": "thinking", "thinking": self.reasoning, "signature": "c2ln"})
        if self.tool:
            name, args = self.tool
            content.append({"type": "tool_use", "id": "toolu_standin", "name": name,
                            "input": args})
        elif self.text:
            content.append({"type": "text", "text": self.text})
        whole = {"id": "msg_standin", "type": "message", "role": "assistant",
                 "model": str(body.get("model") or ""), "content": content,
                 "stop_reason": "tool_use" if self.tool else "end_turn", "stop_sequence": None,
                 "usage": dict(self.anthropic_usage)}
        return anthropic_events(whole, fragment=self.fragment), whole

    # The configured answer as a whole Chat Completions response and its stream chunks (usage chunk
    # only when the request asks for it).
    def chat(self, body: dict) -> tuple[list[bytes], dict]:
        message: dict = {"role": "assistant", "content": self.text}
        if self.tool:
            name, args = self.tool
            message = {"role": "assistant", "content": None, "tool_calls": [{
                "id": "call_standin", "type": "function",
                "function": {"name": name, "arguments": json.dumps(args)}}]}
        if self.reasoning:
            message["reasoning_content"] = self.reasoning
        whole = {"id": "chatcmpl-standin", "object": "chat.completion",
                 "created": int(time.time()), "model": str(body.get("model") or ""),
                 "choices": [{"index": 0, "message": message,
                              "finish_reason": "tool_calls" if self.tool else "stop"}],
                 "usage": dict(self.chat_usage)}
        include = bool((body.get("stream_options") or {}).get("include_usage"))
        return chat_events(whole, include_usage=include, fragment=self.fragment), whole


# ------------------------------------------------- a whole answer, streamed

# A whole Messages answer as Anthropic streams it: message_start with the input and cache counts,
# each content block (thinking with its signature, text, a tool call's input JSON in pieces),
# message_delta with the stop reason and the cumulative output count, message_stop.
def anthropic_events(whole: dict, *, fragment: int = 7) -> list[bytes]:
    u = dict(whole.get("usage") or {})
    head = {k: v for k, v in whole.items() if k not in ("content", "usage")}
    events = [_sse({"type": "message_start", "message": {
        **head, "content": [], "stop_reason": None, "stop_sequence": None,
        "usage": {**{k: v for k, v in u.items() if k != "output_tokens"}, "output_tokens": 1}}},
        "message_start")]

    # One content_block_delta event.
    def delta(i: int, d: dict) -> bytes:
        return _sse({"type": "content_block_delta", "index": i, "delta": d},
                    "content_block_delta")

    for i, block in enumerate(whole.get("content") or []):
        kind = block.get("type")
        opened = ({"type": "tool_use", "id": block.get("id"), "name": block.get("name"),
                   "input": {}} if kind == "tool_use"
                  else {"type": kind, kind: ""} if kind in ("text", "thinking") else block)
        events.append(_sse({"type": "content_block_start", "index": i,
                            "content_block": opened}, "content_block_start"))
        if kind == "thinking":
            events += [delta(i, {"type": "thinking_delta", "thinking": p})
                       for p in _pieces(block.get("thinking") or "", 9)]
            events.append(delta(i, {"type": "signature_delta",
                                    "signature": block.get("signature") or ""}))
        elif kind == "text":
            events += [delta(i, {"type": "text_delta", "text": p})
                       for p in _pieces(block.get("text") or "", 8)]
        elif kind == "tool_use":
            events += [delta(i, {"type": "input_json_delta", "partial_json": p})
                       for p in _pieces(json.dumps(block.get("input") or {}), fragment)]
        events.append(_sse({"type": "content_block_stop", "index": i}, "content_block_stop"))
    events.append(_sse({"type": "message_delta",
                        "delta": {"stop_reason": whole.get("stop_reason"), "stop_sequence": None},
                        "usage": {"output_tokens": int(u.get("output_tokens") or 0)}},
                       "message_delta"))
    events.append(_sse({"type": "message_stop"}, "message_stop"))
    return events


# A whole Chat Completions answer as OpenAI streams it: the role, any reasoning_content (Kimi,
# DeepSeek), the text or each tool call with its arguments in pieces, the finish reason, then the
# usage in a last chunk of its own only when the request asked for it, and [DONE].
def chat_events(whole: dict, *, include_usage: bool, fragment: int = 7) -> list[bytes]:
    base = {"id": whole.get("id"), "object": "chat.completion.chunk",
            "created": whole.get("created"), "model": whole.get("model")}
    choice = (whole.get("choices") or [{}])[0]
    message = choice.get("message") or {}

    # One chunk with `d` as its delta.
    def chunk(d: dict, finish=None) -> bytes:
        return _sse({**base, "choices": [{"index": 0, "delta": d, "finish_reason": finish}]})

    events = [chunk({"role": "assistant", "content": ""})]
    events += [chunk({"reasoning_content": p})
               for p in _pieces(message.get("reasoning_content") or "", 9)
               if message.get("reasoning_content")]
    if message.get("content"):
        events += [chunk({"content": p}) for p in _pieces(message["content"], 8)]
    for i, call in enumerate(message.get("tool_calls") or []):
        fn = call.get("function") or {}
        events.append(chunk({"tool_calls": [{"index": i, "id": call.get("id"), "type": "function",
                                             "function": {"name": fn.get("name"),
                                                          "arguments": ""}}]}))
        events += [chunk({"tool_calls": [{"index": i, "function": {"arguments": p}}]})
                   for p in _pieces(fn.get("arguments") or "", fragment)]
    events.append(chunk({}, choice.get("finish_reason") or "stop"))
    if include_usage:
        events.append(_sse({**base, "choices": [], "usage": whole.get("usage")}))
    events.append(_sse("[DONE]"))
    return events


# A stream that is not what the protocol documents, for the fault tests:
# `garbage` a `data:` line that is not JSON in place of an event half way;
# `unknown_extra` an event of a type no protocol documents, added half way
# (the rest is sound); `cut` the connection dropped half way;
# `unknown_end` such an event in place of everything
# from the end of the answer's content (Anthropic: `message_delta` and
# `message_stop`; Chat Completions: the finish chunk, the usage and
# `[DONE]`); `garbage_end` a `data:` line that is not JSON there;
# `cut_last` the connection dropped there instead; `no_usage`
# the answer complete but without the usage it was asked for (Chat
# Completions: no usage chunk; Anthropic: `message_delta` without usage).
FAULTS = ("garbage", "unknown_extra", "cut", "unknown_end", "garbage_end", "cut_last",
          "no_usage")


# Applies `fault` (one of FAULTS, described above) to a stream's events.
# Inputs: chat says the events are Chat Completions chunks rather than Messages events.
# Returns: the faulty events.
# Errors: ValueError for an unknown fault.
def faulty(events: list[bytes], fault: str, *, chat: bool) -> list[bytes]:
    unknown = _sse({"type": "standin.undocumented", "detail": {"x": 1}}, "standin.undocumented")
    mid = len(events) // 2
    if fault == "garbage":
        return [*events[:mid], b"data: {\"type\": \"content_block_delta\", \"index\": 0,,}\n\n",
                *events[mid + 1:]]
    if fault == "unknown_extra":
        return [*events[:mid], unknown, *events[mid:]]
    if fault == "cut":
        return events[:mid]
    # Where the answer's content ends: before the finish chunk (with any usage
    # chunk and [DONE] after it), or before `message_delta`.
    end = (next(i for i, e in enumerate(events) if b'"finish_reason": "' in e) if chat
           else next(i for i, e in enumerate(events) if b"message_delta" in e))
    if fault == "unknown_end":
        return [*events[:end], unknown]
    if fault == "garbage_end":
        return [*events[:end], b"data: {\"type\": \"message_delta\",, \"delta\"\n\n"]
    if fault == "cut_last":
        return events[:end]
    if fault == "no_usage":
        if chat:
            return [e for e in events if b'"usage"' not in e]
        out = []
        for e in events:
            if b"message_delta" in e:
                ev = json.loads(e.split(b"data: ", 1)[1])
                ev.pop("usage", None)
                e = _sse(ev, "message_delta")
            out.append(e)
        return out
    raise ValueError(f"unknown fault {fault!r}")


# Starts a StreamStandin serving on a daemon thread.
# Returns: the server.
def start() -> StreamStandin:
    srv = StreamStandin()
    threading.Thread(target=srv.serve_forever, daemon=True).start()
    return srv
