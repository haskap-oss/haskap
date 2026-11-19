# tests/support/kimi_standin.py
# Purpose: A local stand-in for Kimi's two routes (Kimi Platform and Kimi Code), in the shapes Kimi documents.
# Used by: tests/support/chain_world.py, tests/support/delegation_world.py, tests/support/journey_world.py,
#   tests/support/kimi_world.py, tests/delegation/test_delegation_routes.py and 50 other test modules.
# Sources: platform.kimi.ai/docs/api/chat, /list-models, /errors; the Kimi Code error reference
# (2026-10).
# * Kimi Platform, served at /v1: `POST /v1/chat/completions` (non-stream and SSE stream with usage
#   only in the final chunk when stream_options.include_usage; a reply's `reasoning` is sent as
#   reasoning_content and a tool call's arguments in pieces), `GET /v1/models` with capability
#   fields, and the documented error types.
# * Kimi Code, served at /coding/v1: `POST /coding/v1/chat/completions` with a membership key; a
#   `mode` switch makes it answer with each documented limit (HTTP 403 with the documented message),
#   membership verification (402), plan access (401) and rate limits (429).
# Every request's method, path, headers and body are kept in `seen` so a test can check what was
# sent: which key, which client identity, which model. Serves only 127.0.0.1.

from __future__ import annotations

import json
import threading
import time
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer

PLATFORM_KEY = "sk-kimi-platform-standin-0001"
CODE_KEY = "sk-kimi-code-standin-0002"
PLATFORM_MODELS = {
    "kimi-k3": {"context_length": 1048576, "supports_image_in": True, "supports_video_in": True,
                "supports_reasoning": True},
    "kimi-k2.7-code": {"context_length": 262144, "supports_image_in": False,
                       "supports_video_in": False, "supports_reasoning": True},
    "kimi-k2.6": {"context_length": 262144, "supports_image_in": True, "supports_video_in": True,
                  "supports_reasoning": True},
}
CODE_MODELS = ("k3.1-pro", "k3.1-pro-highspeed", "k3", "k3-256k", "kimi-for-coding",
               "kimi-for-coding-highspeed")

# The documented Kimi Code answers for each mode: (status, message).
CODE_MODES = {
    "5h": (403, "You've reached your 5-hour usage limit"),
    "weekly": (403, "You've reached your weekly (7-day) usage limit"),
    "monthly": (403, "You've reached your monthly usage limit for this billing cycle"),
    "concurrency": (403, "You've reached your concurrent request limit"),
    "membership": (402, "We're unable to verify your membership benefits at this time"),
    "no_k3": (401, "Your current subscription does not have access to k3"),
    "bad_key": (401, "The API Key appears to be invalid or may have expired"),
    "too_many": (429, "We're receiving too many requests at the moment"),
    "overloaded": (429, "The engine is currently overloaded, please try again later"),
    "undocumented": (403, "Access temporarily restricted"),
}


# A Kimi usage object with the cached and cache-write token details.
def _usage(prompt: int, completion: int, cached: int = 0, write: int = 0) -> dict:
    return {"prompt_tokens": prompt, "completion_tokens": completion,
            "total_tokens": prompt + completion, "cached_tokens": cached,
            "prompt_tokens_details": {"cached_tokens": cached, "cache_write_tokens": write}}


# The stand-in's request handler for both routes.
class _Handler(BaseHTTPRequestHandler):
    server: KimiStandin

    # Silences the default request log.
    def log_message(self, *a):
        return

    # Sends `body` as JSON with `code` and extra headers.
    def _reply(self, code: int, body: dict, headers: dict | None = None) -> None:
        data = json.dumps(body).encode()
        self.send_response(code)
        self.send_header("Content-Type", "application/json")
        self.send_header("Content-Length", str(len(data)))
        for k, v in (headers or {}).items():
            self.send_header(k, v)
        self.end_headers()
        self.wfile.write(data)

    # The request's bearer token, or "".
    def _auth(self) -> str:
        raw = self.headers.get("Authorization", "")
        return raw[len("Bearer "):] if raw.startswith("Bearer ") else ""

    # Records the request; answers the Platform model list (401 for a wrong key), else 404.
    def do_GET(self):
        self.server.seen.append({"method": "GET", "path": self.path, "headers": dict(self.headers)})
        if self.path == "/v1/models":
            if self._auth() != self.server.platform_key:
                return self._reply(401, {"error": {"type": "invalid_authentication_error",
                                                   "message": "Invalid Authentication"}})
            return self._reply(200, {"object": "list", "data": [
                {"id": m, "object": "model", "created": 1780000000, "owned_by": "moonshot", **caps}
                for m, caps in PLATFORM_MODELS.items()]})
        return self._reply(404, {"error": {"type": "resource_not_found_error",
                                           "message": "not found"}})

    # Records the request and routes the two chat endpoints; 404 otherwise.
    def do_POST(self):
        length = int(self.headers.get("Content-Length") or 0)
        body = json.loads(self.rfile.read(length) or b"{}")
        self.server.seen.append({"method": "POST", "path": self.path,
                                 "headers": dict(self.headers), "body": body})
        if self.path == "/v1/chat/completions":
            return self._platform(body)
        if self.path == "/coding/v1/chat/completions":
            return self._code(body)
        return self._reply(404, {"error": {"type": "resource_not_found_error",
                                           "message": "not found"}})

    # The Platform's chat endpoint: 401 for a wrong key, the balance or rate-limit refusal by
    # `platform_mode`, 404 for an unknown model, else the answer.
    def _platform(self, body: dict) -> None:
        if self._auth() != self.server.platform_key:
            return self._reply(401, {"error": {"type": "invalid_authentication_error",
                                               "message": "Invalid Authentication"}})
        if self.server.platform_mode == "balance":
            return self._reply(429, {"error": {"type": "exceeded_current_quota_error",
                                               "message": "Your account is suspended due to "
                                                          "insufficient balance"}})
        if self.server.platform_mode == "rate":
            return self._reply(429, {"error": {"type": "rate_limit_reached_error",
                                               "message": "rate limit reached: RPM"}},
                               {"X-RateLimit-Limit": "3", "X-RateLimit-Remaining": "0",
                                "X-RateLimit-Reset": str(int(time.time()) + 30)})
        model = str(body.get("model") or "")
        if model not in PLATFORM_MODELS:
            return self._reply(404, {"error": {"type": "resource_not_found_error",
                                               "message": f"Not found the model {model}"}})
        return self._answer(body, model, _usage(1200, 80, cached=1000, write=200))

    # Kimi Code's chat endpoint: 401 for a key other than CODE_KEY, the documented answer of the
    # request's mode (code_mode_for, else code_mode), 401 for an unknown model, else the answer.
    def _code(self, body: dict) -> None:
        if self._auth() != CODE_KEY:
            status, message = CODE_MODES["bad_key"]
            return self._reply(status, {"error": {"type": "authentication_error",
                                                  "message": message}})
        mode = (self.server.code_mode_for(body) if self.server.code_mode_for is not None
                else self.server.code_mode)
        if mode in CODE_MODES:
            status, message = CODE_MODES[mode]
            return self._reply(status, {"error": {"message": message}})
        model = str(body.get("model") or "")
        if model not in CODE_MODELS:
            return self._reply(401, {"error": {"message": "Your model id does not exist, "
                                                          f"recognized as other: {model}"}})
        return self._answer(body, model, _usage(900, 60))

    # Answers with the next reply: a scripted refusal, text or a tool call (with optional raw argument
    # text, finish reason, usage and reasoning), whole or streamed.
    def _answer(self, body: dict, model: str, usage: dict) -> None:
        reply = self.server.next_reply(body)
        if reply.get("status"):
            # A scripted refusal for this one request, in Kimi's documented
            # error shape: `{"status", "error": {"type", "message"}, "headers"}`.
            return self._reply(int(reply["status"]), {"error": reply.get("error") or {}},
                               reply.get("headers"))
        message: dict = {"role": "assistant", "content": reply.get("content", "done")}
        finish = "stop"
        if reply.get("tool_call"):
            name, args = reply["tool_call"]
            # `raw_args`: the arguments' text as sent (a reply cut off at its
            # output limit stops part way through them).
            message = {"role": "assistant", "content": reply.get("content"), "tool_calls": [{
                "id": "call_" + str(len(self.server.seen)), "type": "function",
                "function": {"name": name, "arguments": reply.get("raw_args")
                             or json.dumps(args)}}]}
            finish = "tool_calls"
        # A reply's own finish reason ("length": cut off at its output limit)
        # and usage.
        finish = reply.get("finish") or finish
        usage = reply.get("usage") or usage
        if reply.get("reasoning"):
            # Kimi's thinking models return their reasoning beside the answer.
            message["reasoning_content"] = reply["reasoning"]
        if body.get("stream"):
            return self._stream(model, message, finish, usage,
                                bool((body.get("stream_options") or {}).get("include_usage")),
                                reply.get("fault"))
        return self._reply(200, {"id": "chatcmpl-standin", "object": "chat.completion",
                                 "created": int(time.time()), "model": model,
                                 "choices": [{"index": 0, "message": message,
                                              "finish_reason": finish}],
                                 "usage": usage})

    # Streams the answer as Kimi does: reasoning first, then the text, then each tool call's arguments
    # in pieces, the finish reason, and the usage in the last chunk when asked for.
    # Inputs: fault (off by default) breaks it: `cut` drops the connection half way, `cut_last` after
    #   every delta and before the finish chunk, `no_usage` sends the whole answer without the usage it
    #   was asked for, `garbage` sends a data line that is not JSON in place of a chunk half way.
    def _stream(self, model: str, message: dict, finish: str, usage: dict, include: bool,
                fault: str | None = None) -> None:
        self.send_response(200)
        self.send_header("Content-Type", "text/event-stream")
        self.end_headers()
        srv = self.server
        base = {"id": "chatcmpl-standin", "object": "chat.completion.chunk",
                "created": int(time.time()), "model": model}
        deltas = [{"reasoning_content": p} for p in _pieces(message.get("reasoning_content"), 10)]
        text = message.get("content") or ""
        deltas += [{"content": p} for p in _pieces(text, 8)] or (
            [] if message.get("tool_calls") else [{"content": ""}])
        for i, call in enumerate(message.get("tool_calls") or []):
            deltas.append({"tool_calls": [{"index": i, "id": call["id"], "type": "function",
                                           "function": {"name": call["function"]["name"],
                                                        "arguments": ""}}]})
            deltas += [{"tool_calls": [{"index": i, "function": {"arguments": p}}]}
                       for p in _pieces(call["function"]["arguments"], srv.fragment)]
        chunks = [{**base, "choices": [{"index": 0, "delta": d, "finish_reason": None}],
                   "usage": None} for d in deltas]
        chunks.append({**base, "choices": [{"index": 0, "delta": {}, "finish_reason": finish}],
                       "usage": usage if include and fault != "no_usage" else None})
        cut = (len(chunks) // 2 if fault == "cut" else len(chunks) - 1 if fault == "cut_last"
               else None)
        for i, chunk in enumerate(chunks):
            if cut is not None and i >= cut:
                self.close_connection = True
                return                              # the connection drops mid-answer
            if srv.gate is not None and i == srv.gate_at:
                srv.gate_opened = srv.gate.wait(10)
            if i and srv.delay:
                time.sleep(srv.delay)
            line = (b'data: {"id": "chatcmpl-standin", "choices": [{,,\n\n'
                    if fault == "garbage" and i == len(chunks) // 2
                    else f"data: {json.dumps(chunk)}\n\n".encode())
            self.wfile.write(line)
            self.wfile.flush()
        self.wfile.write(b"data: [DONE]\n\n")
        self.wfile.flush()


# `text` cut into pieces of `n` characters; [] for no text.
def _pieces(text: str | None, n: int) -> list[str]:
    return [text[i:i + n] for i in range(0, len(text), n)] if text else []


# The stand-in server on 127.0.0.1 (a free port). State: every request seen; the Platform's mode and
# accepted key; Kimi Code's mode (or a function of the request); queued replies or a reply script;
# streaming settings (fragment size, delay, a gate before chunk `gate_at`).
class KimiStandin(ThreadingHTTPServer):
    daemon_threads = True

    # Binds a free port with every mode "ok" and no replies queued.
    def __init__(self):
        super().__init__(("127.0.0.1", 0), _Handler)
        self.seen: list[dict] = []
        self.platform_mode = "ok"
        # The Platform key this site accepts: a key made on the other region's
        # site is refused with 401 ("Mixing keys across platforms returns 401").
        self.platform_key = PLATFORM_KEY
        self.code_mode = "ok"
        # Or the mode for one request: `code_mode_for(body) -> mode`.
        self.code_mode_for = None
        self.replies: list[dict] = []
        # Or answers made from each request: `script(body) -> reply`. A
        # reply with a `status` is a refusal (see `_answer`).
        self.script = None
        self._lock = threading.Lock()
        # Streaming: argument pieces of this many characters, this long
        # apart; with `gate`, the chunk numbered `gate_at` waits for it.
        self.fragment = 12
        self.delay = 0.0
        self.gate: threading.Event | None = None
        self.gate_at = 0
        self.gate_opened: bool | None = None

    # The reply for a request: the script's answer, else the next queued reply, else "done".
    def next_reply(self, body: dict | None = None) -> dict:
        if self.script is not None:
            return self.script(body or {})
        with self._lock:
            return self.replies.pop(0) if self.replies else {"content": "done"}

    # The server's base URL.
    @property
    def base(self) -> str:
        host, port = self.server_address[:2]
        return f"http://{host}:{port}"


# Starts a KimiStandin serving on a daemon thread.
# Returns: the server.
def start() -> KimiStandin:
    srv = KimiStandin()
    threading.Thread(target=srv.serve_forever, daemon=True).start()
    return srv
