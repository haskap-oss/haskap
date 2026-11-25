# tests/support/strict_providers.py
# Purpose: Strict stand-ins for Anthropic's Messages API and OpenAI's Chat Completions API, for a
#   real client run against Haskap's proxy: each request is checked against the rules the real
#   API enforces (one the real API would answer 400 is answered 400 here, with the reason), then
#   answered by a scripted model that calls the client's own shell tool to write proof.txt and,
#   once it has the result, finishes. A side request with no tools (a title) gets plain text.
# Used by: tests/entries/test_real_clients_translated.py.

from __future__ import annotations

import json
import re
import threading
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer

PROOF = "translated-ok"
SEEN: list[dict] = []
# The output-limit field the Chat Completions stand-in takes (serve()).
LIMIT_FIELD = [""]
# The JSON Schema keywords the Chat Completions stand-in refuses in tool parameters (serve()).
SCHEMA_REFUSED: list[tuple] = [()]

_NAME = re.compile(r"^[a-zA-Z0-9_-]{1,128}$")
_MSG_TOP = {"model", "messages", "max_tokens", "system", "stop_sequences", "stream",
            "temperature", "top_p", "top_k", "tools", "tool_choice", "metadata", "thinking",
            "output_config", "service_tier", "container", "mcp_servers", "context_management"}
_MSG_BLOCKS = {"text", "image", "document", "tool_use", "tool_result", "thinking",
               "redacted_thinking", "search_result"}


# Returns: Why Anthropic would refuse Messages request ``b`` ("" when it would not).
def messages_refusal(b: dict) -> str:
    extra = set(b) - _MSG_TOP
    if extra:
        return f"{sorted(extra)}: Extra inputs are not permitted"
    if not isinstance(b.get("model"), str) or not b["model"]:
        return "model: Field required"
    if not isinstance(b.get("max_tokens"), int) or b["max_tokens"] < 1:
        return "max_tokens: Field required"
    msgs = b.get("messages")
    if not isinstance(msgs, list) or not msgs:
        return "messages: at least one message is required"
    if msgs[0].get("role") != "user":
        return "messages: first message must use the user role"
    system = b.get("system")
    if system is not None and not isinstance(system, str) and not (
            isinstance(system, list) and all(isinstance(s, dict) and s.get("type") == "text"
                                             and s.get("text") for s in system)):
        return "system: must be a string or a list of non-empty text blocks"
    for t in b.get("tools") or []:
        if "type" in t and t["type"] not in ("custom",) and "input_schema" not in t:
            continue          # a server tool
        if not _NAME.match(str(t.get("name", ""))):
            return f"tools: name {t.get('name')!r} does not match ^[a-zA-Z0-9_-]{{1,128}}$"
        if (t.get("input_schema") or {}).get("type") != "object":
            return f"tools.{t.get('name')}.input_schema.type: Input should be 'object'"
    pending: set[str] = set()
    for i, m in enumerate(msgs):
        role, content = m.get("role"), m.get("content")
        if role not in ("user", "assistant"):
            return f"messages.{i}.role: Input should be 'user' or 'assistant'"
        if i and msgs[i - 1].get("role") == role:
            pass                       # consecutive turns of one role are combined
        blocks = [{"type": "text", "text": content}] if isinstance(content, str) else content
        if not isinstance(blocks, list) or (not blocks and role == "user"):
            return f"messages.{i}.content: must be a string or a non-empty list"
        results = [x for x in blocks if x.get("type") == "tool_result"]
        if pending:
            got = {x.get("tool_use_id") for x in results}
            if role != "user" or not pending <= got:
                return (f"messages.{i}: tool_use ids were found without tool_result blocks "
                        f"immediately after: {sorted(pending - got)}")
            if blocks[:len(results)] != results:
                return f"messages.{i}: tool_result blocks must come first in the content"
        elif results:
            return f"messages.{i}: unexpected tool_use_id found in tool_result blocks"
        pending = set()
        for x in blocks:
            kind = x.get("type")
            if kind not in _MSG_BLOCKS:
                return f"messages.{i}.content: unknown block type {kind!r}"
            if kind == "text" and not str(x.get("text") or "").strip():
                return f"messages.{i}: text content blocks must be non-empty"
            if kind == "tool_use":
                if role != "assistant" or not isinstance(x.get("input"), dict) or not x.get("id"):
                    return f"messages.{i}: a tool_use block needs an id, a name and an object input"
                pending.add(x["id"])
    if pending:
        return "the last message has tool_use blocks without tool_result blocks"
    return ""


# Returns: Why a Chat Completions provider would refuse request ``b`` ("" when it would not).
#   ``limit_field`` is the one output-limit field the provider takes (OpenAI's models refuse
#   max_tokens and take max_completion_tokens; Z.ai documents max_tokens only): the other is
#   refused, as OpenAI refuses it.
def chat_refusal(b: dict, limit_field: str = "", schema_refused: tuple = ()) -> str:
    other = {"max_tokens": "max_completion_tokens",
             "max_completion_tokens": "max_tokens"}.get(limit_field)
    if other and other in b:
        return (f"Unsupported parameter: '{other}' is not supported with this model. "
                f"Use '{limit_field}' instead.")
    msgs = b.get("messages")
    if not isinstance(b.get("model"), str) or not isinstance(msgs, list) or not msgs:
        return "model and messages are required"
    calls: set[str] = set()
    for i, m in enumerate(msgs):
        role = m.get("role")
        if role not in ("system", "developer", "user", "assistant", "tool"):
            return f"messages[{i}].role: invalid"
        if role == "tool":
            if m.get("tool_call_id") not in calls:
                return (f"messages[{i}]: messages with role 'tool' must be a response to a "
                        "preceding message with 'tool_calls'")
            calls.discard(m["tool_call_id"])
            continue
        if calls:
            return f"messages[{i}]: an assistant message with 'tool_calls' must be followed by tool messages responding to each 'tool_call_id': {sorted(calls)}"
        for c in m.get("tool_calls") or []:
            json.loads(c["function"]["arguments"])        # must be a JSON string
            calls.add(c["id"])
    def keywords(x, under_properties=False):
        if isinstance(x, list):
            return [k for v in x for k in keywords(v)]
        if not isinstance(x, dict):
            return []
        found = [] if under_properties else [k for k in x if k in schema_refused]
        return found + [k for name, v in x.items()
                        for k in keywords(v, name in ("properties", "$defs")
                                          and not under_properties)]

    for t in b.get("tools") or []:
        bad = keywords((t.get("function") or {}).get("parameters"))
        if bad:
            return (f"Invalid JSON payload received. Unknown name \"{bad[0]}\" at "
                    "'tools[0].function_declarations[0].parameters': Cannot find field.")
        f = t.get("function") or {}
        if t.get("type") != "function" or not re.match(r"^[a-zA-Z0-9_-]{1,64}$", f.get("name", "")):
            return f"tools: invalid function {f.get('name')!r}"
    return ""


# The shell call the scripted model makes with the client's own shell tool.
def _shell_call(tools: list[tuple[str, dict]]) -> tuple[str, dict]:
    for name, schema in tools:
        props = (schema or {}).get("properties") or {}
        if name in ("exec_command", "shell", "shell_command", "Bash", "local_shell") or \
                "command" in props or "cmd" in props:
            cmd = f"echo {PROOF} > proof.txt"
            if "cmd" in props:
                return name, {"cmd": cmd}
            if (props.get("command") or {}).get("type") == "array":
                return name, {"command": ["bash", "-lc", cmd]}
            return name, {"command": cmd, **({"description": "write proof"}
                                             if "description" in props else {})}
    raise AssertionError(f"no shell tool among {[n for n, _ in tools]}")


class _Handler(BaseHTTPRequestHandler):
    def log_message(self, *a):
        pass

    def _send(self, status: int, doc: dict) -> None:
        data = json.dumps(doc).encode()
        self.send_response(status)
        self.send_header("Content-Type", "application/json")
        self.send_header("Content-Length", str(len(data)))
        self.end_headers()
        self.wfile.write(data)

    def do_GET(self):
        self._send(200, {"object": "list", "data": []})

    def do_POST(self):
        b = json.loads(self.rfile.read(int(self.headers.get("Content-Length") or 0)) or b"{}")
        messages = self.path.endswith("/messages")
        why = messages_refusal(b) if messages else chat_refusal(b, LIMIT_FIELD[0], SCHEMA_REFUSED[0])
        SEEN.append({"path": self.path, "body": b, "refused": why})
        if why:
            return self._send(400, {"type": "error", "error": {"type": "invalid_request_error",
                                                              "message": why}}
                              if messages else {"error": {"message": why,
                                                          "type": "invalid_request_error"}})
        if messages:
            last = b["messages"][-1]["content"]
            answered = isinstance(last, list) and any(x.get("type") == "tool_result" for x in last)
            tools = [(t["name"], t.get("input_schema")) for t in b.get("tools") or []]
        else:
            answered = b["messages"][-1]["role"] == "tool"
            tools = [(t["function"]["name"], t["function"].get("parameters"))
                     for t in b.get("tools") or []]
        side = not tools          # a side request (a title, a summary): plain text
        if messages:
            content = ([{"type": "text", "text": "All done: the proof is written."}]
                       if answered or side else
                       [{"type": "text", "text": "Writing the proof."},
                        {"type": "tool_use", "id": "toolu_proof1", "name": _shell_call(tools)[0],
                         "input": _shell_call(tools)[1]}])
            return self._send(200, {"id": f"msg_{len(SEEN)}", "type": "message",
                                    "role": "assistant", "model": b["model"], "content": content,
                                    "stop_reason": "end_turn" if answered or side else "tool_use",
                                    "stop_sequence": None,
                                    "usage": {"input_tokens": 50, "output_tokens": 10}})
        msg: dict = {"role": "assistant", "content": "All done: the proof is written."}
        if not (answered or side):
            name, args = _shell_call(tools)
            msg = {"role": "assistant", "content": "Writing the proof.", "tool_calls": [
                {"id": "call_proof1", "type": "function",
                 "function": {"name": name, "arguments": json.dumps(args)}}]}
        return self._send(200, {"id": f"chatcmpl-{len(SEEN)}", "object": "chat.completion",
                                "created": 1, "model": b["model"],
                                "choices": [{"index": 0, "message": msg, "finish_reason":
                                             "stop" if answered or side else "tool_calls"}],
                                "usage": {"prompt_tokens": 50, "completion_tokens": 10,
                                          "total_tokens": 60}})


# Starts the stand-in; ``limit_field`` is the Chat Completions provider's own output-limit field.
def serve(limit_field: str = "", schema_refused: tuple = ()) -> tuple[ThreadingHTTPServer, str]:
    LIMIT_FIELD[0] = limit_field
    SCHEMA_REFUSED[0] = tuple(schema_refused)
    srv = ThreadingHTTPServer(("127.0.0.1", 0), _Handler)
    threading.Thread(target=srv.serve_forever, daemon=True).start()
    return srv, f"http://127.0.0.1:{srv.server_address[1]}"
