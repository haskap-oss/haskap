# tests/support/gemini_standin.py
# Purpose: A local stand-in for Google's Gemini API (``streamGenerateContent`` as server-sent events),
#   for running the real Antigravity CLI offline in its Gemini API key mode: each request of the main
#   model takes the next scripted reply (a call of a tool, a text, or an HTTP error); the CLI's own
#   short requests on Flash-Lite (a conversation's title) get a short text. Every request is kept,
#   with the tools it offered the model and its system prompt.
# Used by: tests/subscriptions/test_antigravity_runtime.py, tests/subscriptions/test_told_folder.py.

from __future__ import annotations

import http.server
import json
import socketserver
import threading


# Returns: A scripted reply that calls the tool ``name`` with ``args`` (the CLI's own toolSummary
#   added, as a model on Antigravity gives it).
def call(name: str, **args) -> dict:
    return {"call": name, "args": {**args, "toolSummary": f"Run {name}"}}


# Returns: A scripted reply that says ``text``.
def text(said: str) -> dict:
    return {"text": said}


# Returns: A scripted reply that is the HTTP error ``code`` with Google's status for it.
def error(code: int) -> dict:
    return {"error": code}


_STATUS = {400: "INVALID_ARGUMENT", 401: "UNAUTHENTICATED", 403: "PERMISSION_DENIED",
           429: "RESOURCE_EXHAUSTED", 500: "INTERNAL"}


# The stand-in: ``url`` to give the CLI, ``replies`` the scripted replies still to give, ``requests``
#   every request kept ({model, tools, system, main, body}).
class GeminiStandin:
    def __init__(self, replies: list[dict] | None = None):
        self.replies = list(replies or [])
        self.requests: list[dict] = []
        self.mu = threading.Lock()
        outer = self

        class Handler(http.server.BaseHTTPRequestHandler):
            def do_POST(self):
                n = int(self.headers.get("content-length") or 0)
                try:
                    body = json.loads(self.rfile.read(n) or b"{}")
                except ValueError:
                    body = {}
                outer._answer(self, body)

            def log_message(self, *_a):
                pass

        self.server = socketserver.ThreadingTCPServer(("127.0.0.1", 0), Handler)
        self.server.daemon_threads = True
        self.url = f"http://127.0.0.1:{self.server.server_address[1]}"
        threading.Thread(target=self.server.serve_forever, daemon=True).start()

    # The main model's requests (not the CLI's own on Flash-Lite).
    def main(self) -> list[dict]:
        return [r for r in self.requests if r["main"]]

    def _answer(self, h, body: dict) -> None:
        model = h.path.split("/models/", 1)[-1].split(":", 1)[0]
        main = "flash-lite" not in model
        tools = [f.get("name") for t in body.get("tools") or []
                 for f in t.get("functionDeclarations") or []]
        system = "".join(str(p.get("text") or "") for p in
                         (body.get("systemInstruction") or {}).get("parts") or [])
        with self.mu:
            self.requests.append({"model": model, "tools": tools, "system": system,
                                  "main": main, "body": body})
            reply = (self.replies.pop(0) if self.replies else text("Done.")) if main \
                else text("A title")
        if "error" in reply:
            code = int(reply["error"])
            data = json.dumps({"error": {"code": code, "message": f"standin {_STATUS[code]}",
                                         "status": _STATUS[code]}}).encode()
            h.send_response(code)
            h.send_header("content-type", "application/json")
            h.send_header("content-length", str(len(data)))
            h.end_headers()
            h.wfile.write(data)
            return
        part = ({"functionCall": {"name": reply["call"], "args": reply["args"]}}
                if "call" in reply else {"text": reply["text"]})
        out = {"candidates": [{"content": {"role": "model", "parts": [part]},
                               "finishReason": "STOP"}],
               "usageMetadata": {"promptTokenCount": 11, "candidatesTokenCount": 3,
                                 "totalTokenCount": 14}}
        data = b"data: " + json.dumps(out).encode() + b"\r\n\r\n"
        h.send_response(200)
        h.send_header("content-type", "text/event-stream")
        h.send_header("content-length", str(len(data)))
        h.end_headers()
        h.wfile.write(data)

    def close(self) -> None:
        self.server.shutdown()
        self.server.server_close()
