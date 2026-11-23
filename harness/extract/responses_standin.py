# harness/extract/responses_standin.py
# Purpose: The scripted model stand-in for an entry that speaks OpenAI's Responses API (Codex
#   CLI), in two forms that answer the same script the same way: an HTTP server streaming
#   server-sent events (what the original reaches through its jail's relay) and an
#   in-process model for the reference executor (harness.extract.responses_agent). Each
#   request, HTTP or in-process, takes the next script entry. Every id the model side makes
#   (items, calls, responses) is derived from the request's number, so both sides see the
#   same ids and the traffic of the two can be compared exactly. Every request is kept.
# Used by: harness.extract.wire (captures, fidelity), harness.extract.responses_agent,
#   tests/extract.
#
# A script entry (YAML in a fidelity suite) is one request's answer:
#   {say: text}                      an assistant message
#   {exec: [command...]}             exec_command calls, {"cmd": command} each
#   {calls: [{name, arguments}]}     function calls (arguments a JSON value, or a string sent
#                                    as is, which may be malformed on purpose)
#   {custom: [{name, input}]}        custom (freeform) tool calls
#   {items: [item...]}               output items as given (ids added when missing)
#   {think: true}                    a reasoning item first
#   {usage: {input_tokens, output_tokens}}   what response.completed reports
#   {fault: cut}                     the stream ends after the items, before it completes
#   {fail: {code, message}}          the stream ends in response.failed (a "headers" object
#                                    in it is sent too: the server's advice, e.g. retry-after)
#   {incomplete: reason}             the stream ends in response.incomplete
#   {status: 500, error: {...}}      an HTTP error instead of a stream
#   {status: 429, headers: {retry-after: "1"}}   ... with these response headers
# Several kinds combine in one answer (say, then calls). "$session" as an argument value is
# replaced by the last "session ID <n>" the request's input shows (the session a command
# left running on that side), "$cell" by the last "cell ID <id>" (a code-mode script left
# running). When the script is exhausted the answer is HTTP 404.

from __future__ import annotations

import json
import re
import threading
from dataclasses import dataclass, field
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from typing import Self

EXHAUSTED_STATUS = 404
DEFAULT_USAGE = {"input_tokens": 100, "output_tokens": 20}
SESSION = "$session"
CELL = "$cell"
_SESSION_RE = re.compile(r"session ID (\d+)")
_CELL_RE = re.compile(r"cell ID ([^\s\\\"]+)")


@dataclass(frozen=True)
class Reply:
    """One answer: an HTTP error (status, error body), or a stream of output items that
    completes (with usage), is cut before completing, or fails (response.failed)."""

    status: int = 200
    error: dict = field(default_factory=dict)
    items: tuple = ()
    completed: bool = True
    failed: dict | None = None
    incomplete: str = ""
    usage: dict = field(default_factory=lambda: dict(DEFAULT_USAGE))
    response_id: str = ""
    # An HTTP error's response headers (lower-cased names), as the server sent them.
    headers: dict = field(default_factory=dict)


# Returns: The seconds the server says to wait before trying again, as Codex reads its advice
#   (codex-rs/http-client/src/retry_after.rs): the Retry-After of an HTTP error's headers, or
#   of a failed response's error.headers; whole seconds, or an HTTP date (0 once it is past);
#   None when there is none, or it cannot be read.
def retry_after(r: Reply) -> float | None:
    if r.status != 200:
        headers = r.headers or {}
    elif r.failed is not None and isinstance(r.failed.get("headers"), dict):
        headers = r.failed["headers"]
    else:
        return None
    value = next((str(v) for k, v in headers.items() if str(k).lower() == "retry-after"), None)
    if value is None:
        return None
    value = value.strip()
    if value and value.isascii() and value.isdigit():
        return float(int(value))
    from email.utils import parsedate_to_datetime

    try:
        when = parsedate_to_datetime(value)
    except (TypeError, ValueError, IndexError):
        return None
    if when is None or when.tzinfo is None:
        return None
    import datetime

    return max(0.0, (when - datetime.datetime.now(datetime.UTC)).total_seconds())


# Returns: every session id a request's input shows, in order.
def _sessions(body: dict) -> list[str]:
    return _SESSION_RE.findall(json.dumps((body or {}).get("input") or []))


# Returns: ``value`` with $session and $cell replaced.
def _fill(value, session: str | None, cell: str | None = None):
    if value == SESSION:
        return int(session) if session is not None else 0
    if value == CELL:
        return cell or ""
    if isinstance(value, dict):
        return {k: _fill(v, session, cell) for k, v in value.items()}
    if isinstance(value, list):
        return [_fill(v, session, cell) for v in value]
    return value


# Returns: The Reply script entry ``entry`` gives as the ``n``th request (1-based) whose
#   body was ``body``.
def reply(entry: dict, n: int, body: dict | None = None) -> Reply:
    if "status" in entry:
        return Reply(status=int(entry["status"]), error=dict(entry.get("error") or {}),
                     headers={str(k).lower(): str(v)
                              for k, v in (entry.get("headers") or {}).items()})
    found = _sessions(body or {})
    cells = _CELL_RE.findall(json.dumps((body or {}).get("input") or []))
    entry = _fill(entry, found[-1] if found else None, cells[-1] if cells else None)
    items: list[dict] = []
    j = 0

    # Returns: the id of the next item with ``prefix``.
    def nid(prefix: str) -> str:
        return f"{prefix}_{n}_{j}"

    if entry.get("think"):
        items.append({"type": "reasoning", "id": nid("rs"), "summary": [],
                      "encrypted_content": f"standin-{n}"})
        j += 1
    if "say" in entry:
        items.append({"type": "message", "role": "assistant", "id": nid("msg"),
                      "status": "completed",
                      "content": [{"type": "output_text", "text": str(entry["say"]),
                                   "annotations": []}]})
        j += 1
    calls = [{"name": "exec_command", "arguments": {"cmd": c}} for c in entry.get("exec") or []]
    calls += list(entry.get("calls") or [])
    for c in calls:
        args = c.get("arguments", {})
        items.append({"type": "function_call", "id": nid("fc"), "call_id": nid("call"),
                      "name": str(c["name"]),
                      "arguments": args if isinstance(args, str) else json.dumps(args)})
        j += 1
    for c in entry.get("custom") or []:
        items.append({"type": "custom_tool_call", "id": nid("ctc"), "call_id": nid("call"),
                      "name": str(c["name"]), "input": str(c.get("input", ""))})
        j += 1
    for raw in entry.get("items") or []:
        items.append({"id": nid("it"), **raw})
        j += 1
    usage = {**DEFAULT_USAGE, **(entry.get("usage") or {})}
    ends = entry.get("fault") != "cut" and "fail" not in entry and "incomplete" not in entry
    return Reply(items=tuple(items), completed=ends,
                 failed=dict(entry["fail"]) if "fail" in entry else None,
                 incomplete=str(entry.get("incomplete") or ""), usage=usage,
                 response_id=f"resp_{n}")


@dataclass
class ScriptedResponses:
    """The in-process stand-in: one request takes one script entry."""

    script: list[dict]
    requests: list[dict] = field(default_factory=list)

    # Returns: The Reply to the request ``body`` (``headers``: what the client would send);
    #   the request is kept with its reply.
    def request(self, body: dict, headers: dict | None = None) -> Reply:
        record = {"body": json.loads(json.dumps(body)), "headers": dict(headers or {})}
        self.requests.append(record)
        n = len(self.requests)
        if n > len(self.script):
            r = Reply(status=EXHAUSTED_STATUS, error={"message": "the script is exhausted"})
        else:
            r = reply(self.script[n - 1], n, body)
        record["reply"] = r
        return r


# Returns: The server-sent events (each (event name, data)) a stream Reply is sent as.
def events(r: Reply) -> list[tuple[str, dict]]:
    out: list[tuple[str, dict]] = [("response.created", {"response": {"id": r.response_id}})]
    for i, item in enumerate(r.items):
        out.append(("response.output_item.added", {"output_index": i, "item": item}))
        if item.get("type") == "message":
            text = "".join(p.get("text", "") for p in item.get("content") or [])
            out.append(("response.output_text.delta", {"item_id": item["id"], "output_index": i,
                                                       "content_index": 0, "delta": text}))
        out.append(("response.output_item.done", {"output_index": i, "item": item}))
    if r.failed is not None:
        out.append(("response.failed", {"response": {"id": r.response_id, "status": "failed",
                                                     "error": r.failed}}))
    elif r.incomplete:
        out.append(("response.incomplete", {"response": {
            "id": r.response_id, "status": "incomplete",
            "incomplete_details": {"reason": r.incomplete}}}))
    elif r.completed:
        u = r.usage
        out.append(("response.completed", {"response": {
            "id": r.response_id, "status": "completed",
            "usage": {"input_tokens": int(u["input_tokens"]),
                      "input_tokens_details": {"cached_tokens": int(u.get("cached", 0))},
                      "output_tokens": int(u["output_tokens"]),
                      "output_tokens_details": {"reasoning_tokens": 0},
                      "total_tokens": int(u["input_tokens"]) + int(u["output_tokens"])}}}))
    return out


class ResponsesStandIn:
    """The HTTP stand-in on 127.0.0.1: POST .../responses answers the script as server-sent
    events; GET .../models answers an empty list; anything else 404."""

    def __init__(self, script: list[dict]) -> None:
        self.model = ScriptedResponses(script)
        self._lock = threading.Lock()
        outer = self

        class Handler(BaseHTTPRequestHandler):
            protocol_version = "HTTP/1.1"

            # Silences the request log.
            def log_message(self, *_a):
                pass

            # Sends a whole JSON answer with ``status``.
            def _send(self, status: int, data: bytes, headers: dict | None = None) -> None:
                self.send_response(status)
                for k, v in (headers or {}).items():
                    self.send_header(k, v)
                self.send_header("Content-Type", "application/json")
                self.send_header("Content-Length", str(len(data)))
                self.end_headers()
                self.wfile.write(data)

            # Answers the model list (empty), else 404.
            def do_GET(self):
                if self.path.rstrip("/").endswith("/models"):
                    self._send(200, b'{"models": []}')
                else:
                    self._send(404, b"{}")

            # Answers a Responses request with the script's next reply.
            def do_POST(self):
                try:
                    length = max(0, int(self.headers.get("Content-Length") or 0))
                except ValueError:
                    length = 0
                raw = self.rfile.read(length) if length else b""
                if (self.headers.get("Content-Encoding") or "").lower() == "zstd":
                    import zstandard

                    raw = zstandard.ZstdDecompressor().decompressobj().decompress(raw)
                if not self.path.rstrip("/").endswith("/responses"):
                    self._send(404, b"{}")
                    return
                try:
                    body = json.loads(raw or b"{}")
                except (ValueError, RecursionError):
                    body = {"_raw": raw[:200].decode(errors="replace")}
                headers = {k.lower(): v for k, v in self.headers.items()
                           if k.lower() != "authorization"}
                with outer._lock:
                    r = outer.model.request(body, headers)
                if r.status != 200:
                    self._send(r.status, json.dumps({"error": r.error}).encode(), r.headers)
                    return
                self.send_response(200)
                self.send_header("Content-Type", "text/event-stream")
                self.send_header("Cache-Control", "no-cache")
                self.send_header("Connection", "close")
                self.end_headers()
                for name, data in events(r):
                    payload = json.dumps({"type": name, **data})
                    self.wfile.write(f"event: {name}\ndata: {payload}\n\n".encode())
                    self.wfile.flush()
                self.close_connection = True

        self._srv = ThreadingHTTPServer(("127.0.0.1", 0), Handler)
        threading.Thread(target=self._srv.serve_forever, daemon=True).start()

    @property
    def port(self) -> int:
        return self._srv.server_address[1]

    @property
    def requests(self) -> list[dict]:
        return self.model.requests

    # Stops the server.
    def close(self) -> None:
        self._srv.shutdown()
        self._srv.server_close()

    # Returns: the stand-in itself.
    def __enter__(self) -> Self:
        return self

    # Stops the server.
    def __exit__(self, *_exc) -> None:
        self.close()
