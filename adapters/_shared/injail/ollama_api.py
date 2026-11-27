# adapters/_shared/injail/ollama_api.py
# Purpose: Ollama's own HTTP API (https://github.com/ollama/ollama/blob/main/docs/api.md), as a
#   client that names an Ollama server expects it, on loopback inside an entry's jail, answered
#   by the person's local model through Haskap's proxy: each request read in Ollama's form,
#   sent to the proxy as Chat Completions (its /chat/completions on the run's grant for the
#   local connection: OLLAMA_PROXY_URL, OLLAMA_PROXY_KEY, a tool route of the entry's manifest),
#   and its answer given back in Ollama's form. So a tool's Ollama provider (promptfoo's
#   ollama:chat: and ollama:completion:) reaches the person's own local model as it would reach
#   their Ollama server, every request metered and recorded by the proxy like any other.
#   * POST /api/chat and /api/generate: messages (with their images), system, options
#     (temperature, top_p, top_k, seed, stop, num_predict), format ("json" or a JSON schema),
#     tools and their calls; streamed (NDJSON, Ollama's default) or whole;
#   * POST /api/embed and /api/embeddings: through the proxy's /embeddings;
#   * GET /api/tags, /api/ps, /api/version and / (its liveness answer), POST /api/show: the
#     model named as the one it has.
#   A request the proxy refuses is answered with its status and Ollama's {"error": ...}.
# Used by: adapters/promptfoo_adapter/shim/haskap_promptfoo.py (serve(), a thread of its
#   process). Standard library only.

from __future__ import annotations

import json
import os
import threading
import time
import urllib.error
import urllib.request
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer

URL_ENV, KEY_ENV = "OLLAMA_PROXY_URL", "OLLAMA_PROXY_KEY"
# Ollama's own port (its default OLLAMA_HOST), so a client that names no address finds it.
PORT = 11434
# Where it sends each request, and the grant it sends it with (serve()).
_TO = {"base": "", "key": ""}
# The version it reports (/api/version): the Ollama API this follows.
VERSION = "0.12.0"
# The Ollama options that are Chat Completions parameters, by their name there.
OPTIONS = {"temperature": "temperature", "top_p": "top_p", "seed": "seed", "stop": "stop",
           "num_predict": "max_tokens", "presence_penalty": "presence_penalty",
           "frequency_penalty": "frequency_penalty"}


def _now() -> str:
    return time.strftime("%Y-%m-%dT%H:%M:%S.000000000Z", time.gmtime())


# Returns: The Chat Completions message of Ollama message ``m`` (its images as image parts, its
#   tool calls with their arguments as JSON text).
def chat_message(m: dict) -> dict:
    role = str(m.get("role") or "user")
    content = m.get("content") or ""
    images = m.get("images") or []
    out: dict = {"role": role}
    if images:
        parts = [{"type": "text", "text": str(content)}] if content else []
        for img in images:
            data = str(img)
            url = data if data.startswith("data:") else f"data:image/png;base64,{data}"
            parts.append({"type": "image_url", "image_url": {"url": url}})
        out["content"] = parts
    else:
        out["content"] = str(content)
    calls = m.get("tool_calls") or []
    if calls:
        out["tool_calls"] = [{"id": f"call_{i}", "type": "function",
                              "function": {"name": str((c.get("function") or {}).get("name")),
                                           "arguments": json.dumps(
                                               (c.get("function") or {}).get("arguments") or {})}}
                             for i, c in enumerate(calls)]
    if role == "tool":
        out["tool_call_id"] = str(m.get("tool_call_id") or m.get("tool_name") or "call_0")
    return out


# Returns: The Chat Completions request for Ollama request ``doc`` (/api/chat, or /api/generate
#   when ``generate``).
def chat_request(doc: dict, generate: bool = False) -> dict:
    if generate:
        messages = ([{"role": "system", "content": str(doc["system"])}] if doc.get("system")
                    else [])
        messages.append(chat_message({"role": "user", "content": doc.get("prompt") or "",
                                      "images": doc.get("images") or []}))
    else:
        messages = [chat_message(m) for m in doc.get("messages") or []]
    req: dict = {"model": str(doc.get("model") or ""), "messages": messages, "stream": False}
    for name, theirs in OPTIONS.items():
        value = (doc.get("options") or {}).get(name)
        if value is not None:
            req[theirs] = value
    fmt = doc.get("format")
    if fmt == "json":
        req["response_format"] = {"type": "json_object"}
    elif isinstance(fmt, dict):
        req["response_format"] = {"type": "json_schema",
                                  "json_schema": {"name": "answer", "schema": fmt}}
    if doc.get("tools"):
        req["tools"] = doc["tools"]
    return req


# Returns: (status, the proxy's answer as JSON) for ``body`` at ``path`` on the run's grant.
def _upstream(path: str, body: dict) -> tuple[int, dict]:
    base, key = _TO["base"].rstrip("/"), _TO["key"]
    if not base or not key:
        return 503, {"error": "no local model is given to this run"}
    req = urllib.request.Request(base + path, data=json.dumps(body).encode(), method="POST",
                                 headers={"Authorization": f"Bearer {key}",
                                          "Content-Type": "application/json"})
    try:
        with urllib.request.urlopen(req, timeout=600) as r:
            return r.status, json.loads(r.read() or b"{}")
    except urllib.error.HTTPError as exc:
        try:
            got = json.loads(exc.read() or b"{}")
        except ValueError:
            got = {}
        why = (got.get("error") or {}).get("message") if isinstance(got.get("error"), dict) \
            else got.get("error")
        return exc.code, {"error": str(why or exc.reason)}
    except (urllib.error.URLError, OSError, ValueError) as exc:
        return 502, {"error": f"the local model could not be reached ({exc})"}


# Returns: Ollama's answer to /api/chat (or /api/generate when ``generate``) from Chat
#   Completions answer ``got`` for model ``model``.
def ollama_answer(got: dict, model: str, generate: bool, took_ns: int) -> dict:
    choice = (got.get("choices") or [{}])[0]
    msg = choice.get("message") or {}
    usage = got.get("usage") or {}
    content = msg.get("content") or ""
    if isinstance(content, list):
        content = "".join(str(p.get("text") or "") for p in content if isinstance(p, dict))
    out: dict = {"model": model, "created_at": _now(), "done": True,
                 "done_reason": "length" if choice.get("finish_reason") == "length" else "stop",
                 "total_duration": took_ns, "load_duration": 0,
                 "prompt_eval_count": int(usage.get("prompt_tokens") or 0),
                 "eval_count": int(usage.get("completion_tokens") or 0),
                 "prompt_eval_duration": 0, "eval_duration": took_ns}
    if generate:
        out["response"] = content
        return out
    message: dict = {"role": "assistant", "content": content}
    calls = []
    for c in msg.get("tool_calls") or []:
        fn = c.get("function") or {}
        try:
            args = json.loads(fn.get("arguments") or "{}")
        except ValueError:
            args = {}
        calls.append({"function": {"name": fn.get("name"), "arguments": args}})
    if calls:
        message["tool_calls"] = calls
    out["message"] = message
    return out


class Handler(BaseHTTPRequestHandler):
    protocol_version = "HTTP/1.1"

    def log_message(self, *a):
        pass

    def _send(self, status: int, doc, kind: str = "application/json") -> None:
        body = doc if isinstance(doc, bytes) else (json.dumps(doc) + "\n").encode()
        self.send_response(status)
        self.send_header("Content-Type", kind)
        self.send_header("Content-Length", str(len(body)))
        self.end_headers()
        self.wfile.write(body)

    def _model(self) -> str:
        return os.environ.get("OLLAMA_MODEL", "") or "local"

    def _tags(self) -> dict:
        name = self._model()
        return {"models": [{"name": name, "model": name, "modified_at": _now(), "size": 0,
                            "digest": "", "details": {}}]}

    def do_HEAD(self):
        self._send(200, b"", "text/plain")

    def do_GET(self):
        path = self.path.split("?", 1)[0]
        if path in ("/", ""):
            return self._send(200, b"Ollama is running", "text/plain")
        if path == "/api/version":
            return self._send(200, {"version": VERSION})
        if path in ("/api/tags", "/api/ps"):
            return self._send(200, self._tags())
        self._send(404, {"error": "not found"})

    def do_POST(self):
        path = self.path.split("?", 1)[0]
        try:
            doc = json.loads(self.rfile.read(int(self.headers.get("Content-Length") or 0)) or b"{}")
        except ValueError:
            return self._send(400, {"error": "the request is not JSON"})
        if not isinstance(doc, dict):
            return self._send(400, {"error": "the request is not a JSON object"})
        if path == "/api/show":
            return self._send(200, {"modelfile": "", "parameters": "", "template": "",
                                    "details": {}, "model_info": {}, "capabilities":
                                        ["completion", "tools"]})
        if path in ("/api/embed", "/api/embeddings"):
            return self._embed(path, doc)
        if path not in ("/api/chat", "/api/generate"):
            return self._send(404, {"error": "not found"})
        generate = path == "/api/generate"
        model = str(doc.get("model") or self._model())
        t0 = time.monotonic_ns()
        status, got = _upstream("/chat/completions", chat_request(doc, generate))
        if status != 200:
            return self._send(status, {"error": str(got.get("error") or "refused")})
        answer = ollama_answer(got, model, generate, time.monotonic_ns() - t0)
        if doc.get("stream") is False:
            return self._send(200, answer)
        # Streamed, as Ollama does by default: the text, then the closing record.
        first = dict(answer, done=False)
        for k in ("done_reason", "total_duration", "load_duration", "prompt_eval_count",
                  "eval_count", "prompt_eval_duration", "eval_duration"):
            first.pop(k, None)
        last = dict(answer)
        if generate:
            last["response"] = ""
        else:
            last["message"] = {"role": "assistant", "content": ""}
        body = (json.dumps(first) + "\n" + json.dumps(last) + "\n").encode()
        self._send(200, body, "application/x-ndjson")

    def _embed(self, path: str, doc: dict) -> None:
        legacy = path == "/api/embeddings"
        given = doc.get("prompt") if legacy else doc.get("input")
        texts = [given] if isinstance(given, str) else list(given or [])
        status, got = _upstream("/embeddings", {"model": str(doc.get("model") or ""),
                                                "input": texts})
        if status != 200:
            return self._send(status, {"error": str(got.get("error") or "refused")})
        vectors = [d.get("embedding") for d in sorted(got.get("data") or [],
                                                     key=lambda d: d.get("index", 0))]
        if legacy:
            return self._send(200, {"embedding": vectors[0] if vectors else []})
        self._send(200, {"model": doc.get("model"), "embeddings": vectors})


# Starts the API on 127.0.0.1:``port`` (0: a free one) in a thread of this process, sending to
#   the proxy and grant its tool route gave (OLLAMA_PROXY_URL, OLLAMA_PROXY_KEY), which it takes
#   out of this process's environment, so no program it starts holds them.
# Returns: the port it listens on.
def serve(port: int = 0) -> int:
    _TO["base"] = os.environ.pop(URL_ENV, "")
    _TO["key"] = os.environ.pop(KEY_ENV, "")
    srv = ThreadingHTTPServer(("127.0.0.1", port), Handler)
    srv.daemon_threads = True
    threading.Thread(target=srv.serve_forever, daemon=True).start()
    return srv.server_address[1]

