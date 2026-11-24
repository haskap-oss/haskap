# tests/support/search_vendors.py
# Purpose: Scripted stand-ins for the search of every API key Haskap can search with, each answer in
#   the shape its vendor documents (pages and the day they were read: config/search-prices.yaml),
#   and what a test needs to have a key connected. Nothing is called or billed.
# Used by: tests/entries/test_paid_search.py, tests/ui/test_paid_search_ui.py.

from __future__ import annotations

import json
import threading
import time
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer

KEYS = {"anthropic": "sk-ant-standin-search-key-000000000000", "openai":
        "sk-standin-openai-search-key-0000000000", "openrouter":
        "sk-or-v1-standin-search-key-00000000", "kimi": "sk-standin-kimi-search-key-000000",
        "glm": "standinglmsearchkey0000000000000.AbCdEfGhIjKlMnOp"}
ENV = {"anthropic": "ANTHROPIC_API_KEY", "openai": "OPENAI_API_KEY",
       "openrouter": "OPENROUTER_API_KEY", "kimi": "KIMI_API_KEY", "glm": "ZAI_API_KEY"}
PATHS = {"anthropic": "/v1/messages", "openai": "/responses", "openrouter": "/chat/completions",
         "kimi": "/tools/search", "glm": "/web_search"}
BASE = {"anthropic": "", "openai": "/v1", "openrouter": "/api/v1", "kimi": "/v1",
        "glm": "/api/paas/v4"}
A, B = "https://en.wikipedia.org/wiki/Haskap", "https://example.org/haskap"
# Said by the model in its prose only: never a result.
PROSE = "https://invented.example.com/not-a-result"


# Returns: A successful answer of ``conn`` with two results (or ``results``), as documented.
def found(conn: str, results=None, searches: int = 1) -> dict:
    rows = [("Haskap - Wikipedia", A, "Lonicera caerulea is hardy to -46 C."),
            ("Growing haskap", B, "Plant two kinds.")] if results is None else results
    if conn == "kimi":
        return {"search_results": [{"title": t, "url": u, "site_name": "w", "date": "2026-11-01",
                                    "snippet": s, "icon": "", "mime": "text/html", "text": "",
                                    "authority": ""} for t, u, s in rows]}
    if conn == "glm":
        return {"id": "t1", "created": 1, "request_id": "r1", "search_result": [
            {"title": t, "content": s, "link": u, "media": "w", "icon": "", "refer": "ref_1",
             "publish_date": "2026-11-01"} for t, u, s in rows]}
    if conn == "anthropic":
        return {"id": "m1", "type": "message", "role": "assistant", "model": "claude-haiku-5-5",
                "stop_reason": "end_turn", "content": [
                    {"type": "text", "text": "I'll search."},
                    {"type": "server_tool_use", "id": "s1", "name": "web_search",
                     "input": {"query": "haskap"}},
                    {"type": "web_search_tool_result", "tool_use_id": "s1", "content": [
                        {"type": "web_search_result", "url": u, "title": t,
                         "encrypted_content": "Eq", "page_age": "April 30, 2025"}
                        for t, u, _s in rows]},
                    {"type": "text", "text": f"See {PROSE}"},
                    {"type": "text", "text": "Hardy.", "citations": [
                        {"type": "web_search_result_location", "url": u, "title": t,
                         "encrypted_index": "Eo", "cited_text": s} for t, u, s in rows[:1]]}],
                "usage": {"input_tokens": 6039, "output_tokens": 120,
                          "server_tool_use": {"web_search_requests": searches}}}
    if conn == "openai":
        call = {"type": "web_search_call", "id": "ws_1", "status": "completed", "action": {
            "type": "search", "queries": ["haskap"], "query": "haskap",
            "sources": [{"type": "url", "url": u} for _t, u, _s in rows]
            + [{"type": "oai-weather", "name": "oai-weather"}]}}
        return {"id": "resp_1", "object": "response", "status": "completed",
                "model": "gpt-6-luna", "output": [
                    *[dict(call, id=f"ws_{i}") for i in range(searches)],
                    {"type": "message", "role": "assistant", "status": "completed", "content": [
                        {"type": "output_text", "text": f"Hardy. {PROSE}", "annotations": [
                            {"type": "url_citation", "start_index": 0, "end_index": 5,
                             "url": u + "?utm_source=openai", "title": t}
                            for t, u, _s in rows[:1]]}]}],
                "usage": {"input_tokens": 8000, "output_tokens": 90, "total_tokens": 8090,
                          "input_tokens_details": {"cached_tokens": 0}}}
    return {"id": "gen-1", "object": "chat.completion", "model": "openai/gpt-6-luna",
            "choices": [{"index": 0, "finish_reason": "stop", "message": {
                "role": "assistant", "content": f"Hardy. {PROSE}", "annotations": [
                    {"type": "url_citation", "url_citation": {
                        "url": u, "title": t, "content": s, "start_index": 0, "end_index": 3}}
                    for t, u, s in rows]}}],
            "usage": {"prompt_tokens": 3000, "completion_tokens": 80, "total_tokens": 3080,
                      "cost": 0.0079, "server_tool_use_details": {
                          "web_search_requests": searches, "tool_calls_requested": searches,
                          "tool_calls_executed": searches}}}


# Returns: An answer of ``conn`` whose model ran no search and only wrote (a link in its prose).
def prose_only(conn: str) -> dict:
    doc = found(conn, [])
    if conn == "anthropic":
        doc["content"] = [{"type": "text", "text": f"I know this: {PROSE}"}]
        doc["usage"]["server_tool_use"] = {"web_search_requests": 0}
    elif conn == "openai":
        doc["output"] = [doc["output"][-1]]
    else:
        doc["usage"]["server_tool_use_details"]["web_search_requests"] = 0
    return doc


# Returns: The vendor's documented error body.
def error(conn: str, code: str, message: str) -> dict:
    if conn == "anthropic":
        return {"type": "error", "error": {"type": code, "message": message}}
    return {"error": {"code": code, "type": code, "message": message}}


# One loopback server that answers every vendor's search path: ``script`` is the answers to give in
# order (the last one again and again), each a dict (200), (status, dict), (status, dict, headers),
# bytes (as they are), "cut" (the connection ended mid-answer), "hang" (no answer for ``hang`` s)
# or a function of the request's body returning any of these. ``seen`` is what was sent.
class Vendors:
    def __init__(self):
        outer = self
        self.seen: list[dict] = []
        self.script: list = []
        self.hang = 5.0
        self.lock = threading.Lock()

        class H(BaseHTTPRequestHandler):
            def log_message(self, *a):
                pass

            def do_POST(self):
                raw = self.rfile.read(int(self.headers.get("Content-Length") or 0))
                body = json.loads(raw or b"{}")
                with outer.lock:
                    outer.seen.append({"path": self.path, "body": body,
                                       "headers": dict(self.headers.items())})
                    step = outer.script[0] if len(outer.script) == 1 else outer.script.pop(0)
                if callable(step):
                    step = step(body)
                status, headers = 200, {}
                if isinstance(step, tuple):
                    status, doc = step[0], step[1]
                    headers = step[2] if len(step) > 2 else {}
                else:
                    doc = step
                if doc == "hang":
                    time.sleep(outer.hang)
                    return
                out = doc if isinstance(doc, bytes) else json.dumps(doc).encode()
                self.send_response(status)
                self.send_header("Content-Type", "application/json")
                if doc == "cut":
                    self.send_header("Content-Length", "4000")
                    self.end_headers()
                    self.wfile.write(b'{"search_results": [')
                    self.wfile.flush()
                    self.connection.close()
                    return
                for k, v in headers.items():
                    self.send_header(k, v)
                self.send_header("Content-Length", str(len(out)))
                self.end_headers()
                self.wfile.write(out)

        self.server = ThreadingHTTPServer(("127.0.0.1", 0), H)
        self.server.daemon_threads = True
        threading.Thread(target=self.server.serve_forever, daemon=True).start()
        self.url = f"http://127.0.0.1:{self.server.server_address[1]}"

    # Points every vendor's connection here (a pytest monkeypatch).
    def point(self, monkeypatch) -> None:
        from harness.runtime import proxy

        for conn, base in BASE.items():
            monkeypatch.setitem(proxy.UPSTREAM, conn, self.url + base)

    def close(self) -> None:
        self.server.shutdown()
        self.server.server_close()
