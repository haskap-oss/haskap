# harness/extract/standin.py
# Purpose: The scripted model stand-in a fidelity case runs against, in two forms that answer
#   the same script the same way: an HTTP server speaking OpenAI Chat Completions (what the
#   original entry reaches, through its jail's relay, in place of the run's proxy) and an
#   in-process model for the reference executor. Each HTTP request, or each in-process
#   request, takes the next entry of the script: an answer (text, tool calls, finish reason,
#   token usage) or an HTTP error status. The server keeps every request it was sent: the
#   traffic, for cross-checking prompts and tool schemas.
# Used by: harness.extract.fidelity, tests/extract.
#
# A script entry (YAML in a fidelity suite):
#   {say: text, bash: [command...], calls: [{name, arguments}], finish_reason, usage}
#   {status: 500}
# "bash" is shorthand for bash tool calls with {"command": ...}; "calls" gives raw tool calls
# (arguments a JSON value, or a string sent as is, which may be malformed on purpose).
# When the script is exhausted the stand-in answers 404, which every client stops on.

from __future__ import annotations

import json
import threading
from dataclasses import dataclass, field
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from typing import Self

EXHAUSTED_STATUS = 404
DEFAULT_SAY = "Doing the next step."


@dataclass(frozen=True)
class ToolCall:
    id: str
    name: str
    arguments: str  # exactly as sent


@dataclass(frozen=True)
class Answer:
    content: str | None
    tool_calls: tuple[ToolCall, ...]
    finish_reason: str
    usage: dict
    model: str
    cost: float = 0.0


class ModelHTTPError(Exception):

    def __init__(self, status: int, message: str = "scripted error") -> None:
        super().__init__(f"HTTP {status}: {message}")
        self.status = status
        self.message = message


# Returns: The answer (or error status) script entry ``entry`` gives as the ``index``th
#   request (1-based) for ``model``: an Answer, or an int status.
def answer(entry: dict, index: int, model: str) -> Answer | int:
    if "status" in entry:
        return int(entry["status"])
    calls = [{"name": "bash", "arguments": {"command": c}} for c in entry.get("bash") or []]
    calls += list(entry.get("calls") or [])
    tool_calls = tuple(
        ToolCall(id=f"call_{index}_{j}", name=str(c.get("name", "bash")),
                 arguments=c["arguments"] if isinstance(c.get("arguments"), str)
                 else json.dumps(c.get("arguments", {})))
        for j, c in enumerate(calls))
    usage = {"prompt_tokens": 0, "completion_tokens": 0, **(entry.get("usage") or {})}
    usage["total_tokens"] = usage["prompt_tokens"] + usage["completion_tokens"]
    return Answer(content=entry.get("say", DEFAULT_SAY), tool_calls=tool_calls,
                  finish_reason=entry.get("finish_reason") or ("tool_calls" if tool_calls
                                                               else "stop"),
                  usage=usage, model=model.split("/", 1)[-1])


# Returns: The OpenAI Chat Completions body of ``a``.
def completion_body(a: Answer, index: int) -> dict:
    message = {"role": "assistant", "content": a.content}
    if a.tool_calls:
        message["tool_calls"] = [{"id": t.id, "type": "function",
                                  "function": {"name": t.name, "arguments": t.arguments}}
                                 for t in a.tool_calls]
    return {"id": f"chatcmpl-{index}", "object": "chat.completion", "created": 0,
            "model": a.model, "choices": [{"index": 0, "finish_reason": a.finish_reason,
                                           "message": message}], "usage": a.usage}


# Returns: The price of ``usage`` for ``model`` from ``prices`` ({model: {input, output}}, in
#   dollars per million tokens), 0.0 for a model not listed.
def price(usage: dict, model: str, prices: dict) -> float:
    p = prices.get(model.split("/", 1)[-1]) or prices.get(model)
    if not p:
        return 0.0
    return (usage.get("prompt_tokens", 0) * float(p["input"])
            + usage.get("completion_tokens", 0) * float(p["output"])) / 1_000_000


@dataclass
class ScriptedModel:
    """The in-process stand-in: one request takes one script entry."""

    script: list[dict]
    model: str
    prices: dict = field(default_factory=dict)
    requests: list[dict] = field(default_factory=list)

    # Returns: The next Answer (its cost priced from ``prices``).
    # Errors: ModelHTTPError for a scripted error status or an exhausted script.
    def request(self, messages: list[dict], tools: list[dict], settings: dict) -> Answer:
        self.requests.append({"messages": messages, "tools": tools, "settings": settings})
        index = len(self.requests)
        if index > len(self.script):
            raise ModelHTTPError(EXHAUSTED_STATUS, "the script is exhausted")
        got = answer(self.script[index - 1], index, self.model)
        if isinstance(got, int):
            raise ModelHTTPError(got)
        return Answer(**{**got.__dict__, "cost": price(got.usage, self.model, self.prices)})


class StandIn:
    """The HTTP stand-in: serves ``script`` on 127.0.0.1 until closed."""

    def __init__(self, script: list[dict], model: str) -> None:
        self.script = script
        self.model = model
        self.requests: list[dict] = []
        self.exhausted = False
        self._lock = threading.Lock()
        outer = self

        class Handler(BaseHTTPRequestHandler):

            def do_POST(self):
                try:
                    length = max(0, int(self.headers.get("Content-Length") or 0))
                except ValueError:
                    length = 0
                try:
                    body = json.loads(self.rfile.read(length) or b"{}")
                except (ValueError, RecursionError):
                    body = {}
                status, out = outer._answer(self.path, self.headers.get("Authorization"), body)
                data = json.dumps(out).encode()
                self.send_response(status)
                self.send_header("Content-Type", "application/json")
                self.send_header("Content-Length", str(len(data)))
                self.end_headers()
                self.wfile.write(data)

            def log_message(self, *_a):
                pass

        self._srv = ThreadingHTTPServer(("127.0.0.1", 0), Handler)
        threading.Thread(target=self._srv.serve_forever, daemon=True).start()

    @property
    def port(self) -> int:
        return self._srv.server_address[1]

    def _answer(self, path: str, auth: str | None, body: dict) -> tuple[int, dict]:
        with self._lock:
            self.requests.append({"path": path, "auth": auth, "body": body})
            index = len(self.requests)
        if index > len(self.script):
            self.exhausted = True
            got: Answer | int = EXHAUSTED_STATUS
        else:
            got = answer(self.script[index - 1], index, self.model)
        if isinstance(got, int):
            return got, {"error": {"message": "scripted error", "type": "scripted",
                                   "code": got}}
        return 200, completion_body(got, index)

    def close(self) -> None:
        self._srv.shutdown()
        self._srv.server_close()

    def __enter__(self) -> Self:
        return self

    def __exit__(self, *_exc) -> None:
        self.close()
