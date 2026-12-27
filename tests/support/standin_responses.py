# tests/support/standin_responses.py
# Purpose: A local stand-in for the OpenAI Responses API, for the pinned Codex runtime.
# Used by: tests/support/plan_standin.py,
#   tests/support/planner_world.py, tests/subscriptions/test_subscription_codex.py and 32 other test
#   modules.
# Codex speaks only the Responses API, streamed as server-sent events. This answers
# `POST /v1/responses` on 127.0.0.1 with what a script returns for each request body, and
# `GET /v1/models` with a fixed list, in the shape OpenAI answers a ChatGPT plan token with
# (`{"models": [{"slug"}]}`). Nothing here contacts OpenAI; the runtime is pointed at it through the
# same provider settings the ChatGPT plan uses, with its base URL replaced.
# A script is a callable `(body, n) -> reply`: `n` counts Responses requests from 0, and a reply is
# one of
# * `{"text": "..."}`: an assistant message, then response.completed;
# * `{"call": name, "arguments": {...}}`: one function call (`namespace` names its tool namespace:
#   Codex offers MCP tools as `mcp__<server>`);
# * `{"calls": [call(...), ...]}`: several function calls in one response, as a model asking for
#   tools in parallel;
# * `{"status": 429, "error": {...}, "headers": {...}}`: an HTTP error;
# * `{"fail": {...}}`: a stream that ends in response.failed;
# * "fault" on a text or call reply (off unless given): "cut" drops the connection after the output
#   item, before response.completed; "no_usage" sends response.completed without its usage;
#   "garbage" sends a data line that is not JSON in place of the output item;
# * `{"items": [{...}, ...]}`: several output items in one response;
# * `{"item": {...}}`: any output item as given (a local_shell_call, a custom_tool_call, a
#   web_search_call...), to see what the runtime does with a call it never offered;
# * `{"stall": seconds}`: a provider that goes silent: response.created and one reasoning item (as
#   observed live), then nothing, the connection held open until the client closes it or `seconds`
#   pass, then closed without response.completed. Each is kept in `stalls` (closed_by_client, held);
# * "think" on a text or call reply (`{"deltas": n, "pause": s}`): a reasoning item first, whose
#   summary streams in n deltas s seconds apart, as a model reasoning at length.
# `usage` on a reply sets the token counts response.completed reports, and `headers` adds response
# headers (for example the rate-limit headers Codex reads). Every request is kept in `requests`:
# method, path, headers with the authorization reduced to whether one was sent and its digest, and
# the body.

from __future__ import annotations

import hashlib
import json
import re
import select
import socket
import sys
import threading
import time
import uuid
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer

MODELS = ("gpt-5.6-terra", "gpt-5.6-mini")


# A text reply, with extra reply keys.
def text(t: str, **kw) -> dict:
    return {"text": t, **kw}


# A function call reply, with extra reply keys (namespace, fault, think, usage, headers).
def call(name: str, arguments: dict, **kw) -> dict:
    return {"call": name, "arguments": arguments, **kw}


# Returns: The command Codex's shell on this system runs to write ``line`` (one line, no quotes in
#   it) as the file ``path``: printf on Linux and macOS, Set-Content in Windows PowerShell (where
#   Codex runs its commands, and which has no printf).
def write_line(path, line: str) -> str:
    if sys.platform == "win32":
        return f"Set-Content -Encoding utf8 -Path '{path}' -Value '{line}'"
    return f"printf '{line}\\n' > {path}"


# A script of ``steps`` in order (the last one from then on) whose model waits for a command, as a
# real one does: Codex gives an exec_command's answer after at most 30 seconds, the command still
# running, which a slow computer's is; its output is then asked for until it has ended.
def waiting(steps: list[dict]):
    taken = [0]

    def script(body, _n):
        outputs = [i for i in body.get("input") or [] if isinstance(i, dict)
                   and str(i.get("type") or "").endswith("call_output")]
        said = json.dumps(outputs[-1].get("output")) if outputs else ""
        running = re.search(r"Process running with session ID (\d+)", said)
        if running:
            return call("write_stdin", {"session_id": int(running.group(1)), "chars": "",
                                        "yield_time_ms": 30000})
        step = steps[min(taken[0], len(steps) - 1)]
        taken[0] += 1
        return step

    return script


# The stand-in server on 127.0.0.1 (a free port), serving from construction until close().
# State: `script`, the model list, every request (`requests`, guarded by a lock) and every stall.
class Responses:
    # Starts the server with `script` (default: answer "ok") and `models`; sets `base_url`.
    def __init__(self, script=None, models=MODELS):
        self.script = script or (lambda body, n: text("ok"))
        self.models = list(models)
        self.requests: list[dict] = []
        self.stalls: list[dict] = []
        # Answers a POST of any other path (an image's): (path, body) -> (status, JSON answer, or
        # a text sent as an event stream).
        self.other = None
        self._lock = threading.Lock()
        outer = self

        # The request handler (HTTP/1.1; a streamed response closes its connection).
        class H(BaseHTTPRequestHandler):
            protocol_version = "HTTP/1.1"

            # Silences the default request log.
            def log_message(self, *a):
                pass

            # Records the request (authorization reduced to a flag and its SHA-256).
            # Returns: the request's index among the Responses requests.
            def _record(self, body):
                auth = self.headers.get("Authorization") or ""
                with outer._lock:
                    outer.requests.append({
                        "mono": time.monotonic(), "method": self.command, "path": self.path,
                        "authorized": bool(auth),
                        "auth_sha256": hashlib.sha256(auth.encode()).hexdigest() if auth else "",
                        "headers": {k.lower(): v for k, v in self.headers.items()
                                    if k.lower() != "authorization"},
                        "body": body})
                    return len([r for r in outer.requests if r["path"].endswith("/responses")]) - 1

            # Records the request; answers the model list for /models, else 404.
            def do_GET(self):
                self._record(None)
                if self.path.rstrip("/").endswith("/models"):
                    from tests.support.standin_openai_auth import model_list

                    self._send(200, json.dumps(model_list(outer.models)).encode(), "application/json")
                else:
                    self._send(404, b"{}", "application/json")

            # Records the request (a zstd body is decompressed) and answers /responses with the script's reply
            # as described in the module comment; 404 for other paths.
            def do_POST(self):
                n = int(self.headers.get("Content-Length") or 0)
                raw = self.rfile.read(n) if n else b""
                if (self.headers.get("Content-Encoding") or "").lower() == "zstd":
                    import zstandard
                    raw = zstandard.ZstdDecompressor().decompressobj().decompress(raw)
                try:
                    body = json.loads(raw or b"{}")
                except ValueError:
                    body = {"_raw": raw[:200].decode(errors="replace")}
                idx = self._record(body)
                if not self.path.rstrip("/").endswith("/responses"):
                    status, out = outer.other(self.path, body) if outer.other else (404, {})
                    if isinstance(out, str):
                        self._send(status, out.encode(), "text/event-stream")
                    else:
                        self._send(status, json.dumps(out).encode(), "application/json")
                    return
                reply = outer.script(body, idx) or text("")
                if "status" in reply:
                    data = json.dumps({"error": reply.get("error") or {}}).encode()
                    self._send(int(reply["status"]), data, "application/json",
                               reply.get("headers") or {})
                    return
                self.send_response(200)
                self.send_header("Content-Type", "text/event-stream")
                self.send_header("Cache-Control", "no-cache")
                for k, v in (reply.get("headers") or {}).items():
                    self.send_header(k, v)
                self.send_header("Connection", "close")
                self.end_headers()
                rid = "resp_" + uuid.uuid4().hex[:16]
                self._event("response.created", {"response": {"id": rid}})
                if "stall" in reply:
                    self._reasoning(0)
                    outer.stalls.append(self._hold(float(reply["stall"])))
                    self.close_connection = True
                    return
                if reply.get("think"):
                    self._reasoning(0, **reply["think"])
                if "fail" in reply:
                    self._event("response.failed", {"response": {
                        "id": rid, "error": reply["fail"]}})
                    self.close_connection = True
                    return
                if "items" in reply:
                    # Several output items in one response (hosted searches a
                    # model ran at once), each as given, the last below.
                    for i, more in enumerate(reply["items"][:-1]):
                        self._event("response.output_item.done", {
                            "output_index": i, "item": {"id": "it_" + uuid.uuid4().hex[:12],
                                                        **more}})
                    item = {"id": "it_" + uuid.uuid4().hex[:12], **reply["items"][-1]}
                elif "item" in reply:
                    # Any output item, as the provider might send one.
                    item = {"id": "it_" + uuid.uuid4().hex[:12], **reply["item"]}
                elif "call" in reply:
                    item = {"type": "function_call", "id": "fc_" + uuid.uuid4().hex[:12],
                            "call_id": "call_" + uuid.uuid4().hex[:12], "name": reply["call"],
                            "arguments": json.dumps(reply.get("arguments") or {})}
                    if reply.get("namespace"):
                        item["namespace"] = reply["namespace"]
                elif "calls" in reply:
                    item = None         # the calls' own, below
                else:
                    item = {"type": "message", "role": "assistant",
                            "id": "msg_" + uuid.uuid4().hex[:12], "status": "completed",
                            "content": [{"type": "output_text", "text": reply.get("text", ""),
                                         "annotations": []}]}
                    self._event("response.output_text.delta", {
                        "item_id": item["id"], "output_index": 0, "content_index": 0,
                        "delta": reply.get("text", "")})
                for i, more in enumerate(reply.get("calls") or ()):
                    # Calls in parallel: each its own output item, before the last.
                    extra = {"type": "function_call", "id": "fc_" + uuid.uuid4().hex[:12],
                             "call_id": "call_" + uuid.uuid4().hex[:12], "name": more["call"],
                             "arguments": json.dumps(more.get("arguments") or {})}
                    if more.get("namespace"):
                        extra["namespace"] = more["namespace"]
                    if i == len(reply["calls"]) - 1:
                        item = extra
                    else:
                        self._event("response.output_item.done", {"output_index": i,
                                                                  "item": extra})
                fault = reply.get("fault")
                if fault == "garbage":
                    self.wfile.write(b"event: response.output_item.done\ndata: {\"type\": ,,\n\n")
                    self.wfile.flush()
                else:
                    self._event("response.output_item.done", {"output_index": 0, "item": item})
                if fault == "cut":
                    self.close_connection = True
                    return                  # the connection drops before the response ends
                if fault == "no_usage":
                    self._event("response.completed", {"response": {"id": rid,
                                                                    "status": "completed"}})
                    self.close_connection = True
                    return
                u = reply.get("usage") or {"input_tokens": 100, "output_tokens": 20}
                self._event("response.completed", {"response": {
                    "id": rid, "status": "completed",
                    "usage": {"input_tokens": u["input_tokens"],
                              "input_tokens_details": {"cached_tokens": u.get("cached", 0)},
                              "output_tokens": u["output_tokens"],
                              "output_tokens_details": {"reasoning_tokens": 0},
                              "total_tokens": u["input_tokens"] + u["output_tokens"]}}})
                self.close_connection = True

            # Streams one reasoning output item at `index`, with `deltas` summary deltas `pause` seconds apart.
            def _reasoning(self, index, deltas=0, pause=0.0):
                rs = {"type": "reasoning", "id": "rs_" + uuid.uuid4().hex[:12], "summary": []}
                self._event("response.output_item.added", {"output_index": index, "item": rs})
                if deltas:
                    self._event("response.reasoning_summary_part.added", {
                        "item_id": rs["id"], "output_index": index, "summary_index": 0,
                        "part": {"type": "summary_text", "text": ""}})
                for i in range(int(deltas)):
                    time.sleep(float(pause))
                    self._event("response.reasoning_summary_text.delta", {
                        "item_id": rs["id"], "output_index": index, "summary_index": 0,
                        "delta": f"step {i}. "})
                done = {**rs, "encrypted_content": "standin",
                        "summary": ([{"type": "summary_text",
                                      "text": "".join(f"step {i}. " for i in range(int(deltas)))}]
                                    if deltas else [])}
                self._event("response.output_item.done", {"output_index": index, "item": done})

            # Sends nothing more on the stream until the client closes it or `seconds` pass.
            # Returns: {"closed_by_client", "held"} (seconds held, to 0.1 s).
            def _hold(self, seconds):
                start = time.monotonic()
                # poll, not select: this test process can hold descriptors numbered 1024
                # or higher.
                poller = select.poll()
                poller.register(self.connection, select.POLLIN)
                while time.monotonic() - start < seconds:
                    if poller.poll(200):
                        try:
                            if not self.connection.recv(1, socket.MSG_PEEK):
                                return {"closed_by_client": True,
                                        "held": round(time.monotonic() - start, 1)}
                        except OSError:
                            return {"closed_by_client": True,
                                    "held": round(time.monotonic() - start, 1)}
                        time.sleep(0.2)
                return {"closed_by_client": False, "held": round(time.monotonic() - start, 1)}

            # Writes one server-sent event.
            def _event(self, kind, data):
                payload = json.dumps({"type": kind, **data})
                self.wfile.write(f"event: {kind}\ndata: {payload}\n\n".encode())
                self.wfile.flush()

            # Sends a whole response with `code`, content type and extra headers.
            def _send(self, code, data, ctype, headers=None):
                self.send_response(code)
                self.send_header("Content-Type", ctype)
                self.send_header("Content-Length", str(len(data)))
                for k, v in (headers or {}).items():
                    self.send_header(k, v)
                self.end_headers()
                self.wfile.write(data)

        # (Its request handler, for a test that serves it itself: tests/support/preview_run.py.)
        self.handler = H
        self.server = ThreadingHTTPServer(("127.0.0.1", 0), H)
        self.port = self.server.server_address[1]
        self.base_url = f"http://127.0.0.1:{self.port}/v1"
        threading.Thread(target=self.server.serve_forever, daemon=True).start()

    # The Responses requests seen.
    def responses(self) -> list[dict]:
        return [r for r in self.requests if r["path"].rstrip("/").endswith("/responses")]

    # Stops the server.
    def close(self) -> None:
        self.server.shutdown()
        self.server.server_close()
