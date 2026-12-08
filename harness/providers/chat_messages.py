# harness/providers/chat_messages.py
# Purpose: Chat Completions to Anthropic Messages and back, for an entry whose model client
#   speaks only Chat Completions (an OpenAI-compatible client, LiteLLM's OpenAI route) run on
#   an Anthropic API key: Haskap's proxy reads its request as Chat Completions, sends it to
#   Anthropic as a Messages request on the proxy's ordinary path (so it is reserved, limited,
#   metered and recorded as any Anthropic request is, from Anthropic's own answer), and gives
#   the client Anthropic's answer, whole or streamed, its tool calls and its errors as Chat
#   Completions. Nothing in the entry changes; only the protocol on Haskap's side of the wire.
# Used by: harness.runtime.proxy (_Handler._post, _Handler._relay), tests/providers/test_chat_to_messages.py.
#
# Read from a request: its messages (system and developer messages become the system prompt;
# a user's text, pictures (a data: URL or a link) and files (a PDF or a text file as a
# data: URL); an assistant's text and tool calls; each tool result, every result of one turn
# in one user message, as Messages requires), its tools (function tools, with ``strict``) and
# tool_choice (and parallel_tool_calls), the legacy ``functions`` and ``function_call``, its
# output limit (max_completion_tokens or max_tokens), stop, response_format (a JSON schema as
# structured output, ``output_config.format``; json_object as an instruction), reasoning_effort
# (as ``output_config.effort``), ``user`` (as metadata.user_id), web_search_options (as
# Anthropic's own web search tool, then bounded by the proxy like any) and ``stream``.
# Not sent, because Messages has no such setting or the current models refuse it: temperature,
# top_p (refused by the current models, and by every model from the next API version),
# presence_penalty, frequency_penalty, logit_bias, seed and service_tier. Refused with a 400 the
# client reads, because Messages cannot give it: more than one choice (``n``), log
# probabilities, audio input or output.

from __future__ import annotations

import json
import time
from typing import Any

# The output limit a request that names none is given (the proxy then lowers it to what its
# bounds and reservation cover, as for any Anthropic request).
DEFAULT_MAX_TOKENS = 16000
# Anthropic's stop reasons as Chat Completions finish reasons.
FINISH = {"end_turn": "stop", "stop_sequence": "stop", "pause_turn": "stop",
          "max_tokens": "length", "model_context_window_exceeded": "length",
          "tool_use": "tool_calls", "refusal": "content_filter"}
# Effort from reasoning_effort (OpenAI's "minimal" is Anthropic's lowest).
EFFORT = {"minimal": "low", "low": "low", "medium": "medium", "high": "high",
          "xhigh": "xhigh", "max": "max"}
# Anthropic's error types as the OpenAI error types its clients raise on.
ERROR_TYPES = {"invalid_request_error": "invalid_request_error",
               "authentication_error": "authentication_error",
               "permission_error": "permission_error", "not_found_error": "not_found_error",
               "request_too_large": "invalid_request_error",
               "rate_limit_error": "rate_limit_exceeded", "api_error": "server_error",
               "overloaded_error": "server_error", "timeout_error": "server_error"}
_JSON_OBJECT = "Answer with one JSON object and nothing else."


class TranslationError(ValueError):
    pass


# Returns: The Messages content blocks of Chat Completions content (a string or a list of
#   parts); ``role`` says which parts it may hold.
# Errors: TranslationError for a part Messages cannot take.
def _blocks(content: Any, role: str) -> list[dict]:
    if content is None:
        return []
    if isinstance(content, str):
        return [{"type": "text", "text": content}] if content else []
    if not isinstance(content, list):
        raise TranslationError(f"a {role} message's content must be text or a list of parts")
    out: list[dict] = []
    for part in content:
        if isinstance(part, str):
            part = {"type": "text", "text": part}
        if not isinstance(part, dict):
            raise TranslationError(f"a {role} message has a part that is not an object")
        kind = part.get("type")
        if kind in ("text", "input_text", "output_text", "refusal"):
            text = part.get("text") if kind != "refusal" else part.get("refusal")
            if isinstance(text, str) and text:
                out.append({"type": "text", "text": text})
        elif kind == "image_url" and role == "user":
            out.append(_image(part.get("image_url")))
        elif kind == "file" and role == "user":
            out.append(_document(part.get("file")))
        elif kind == "input_audio":
            raise TranslationError("Anthropic's models take no audio input")
        else:
            raise TranslationError(f"a {role} message's {kind!r} part has no Messages form")
    return out


# Returns: (media type, base64 data) of a data: URL, or None for any other URL.
def _data_url(url: str) -> tuple[str, str] | None:
    if not url.startswith("data:") or "," not in url:
        return None
    head, data = url[5:].split(",", 1)
    if not head.endswith(";base64"):
        return None
    return head[: -len(";base64")] or "application/octet-stream", data


def _image(spec: Any) -> dict:
    url = spec.get("url") if isinstance(spec, dict) else spec
    if not isinstance(url, str) or not url:
        raise TranslationError("an image part has no URL")
    inline = _data_url(url)
    if inline:
        return {"type": "image", "source": {"type": "base64", "media_type": inline[0],
                                            "data": inline[1]}}
    if url.startswith(("https://", "http://")):
        return {"type": "image", "source": {"type": "url", "url": url}}
    raise TranslationError("an image part's URL must be a data: URL or a web link")


def _document(spec: Any) -> dict:
    spec = spec if isinstance(spec, dict) else {}
    inline = _data_url(str(spec.get("file_data") or ""))
    if inline is None:
        raise TranslationError("a file part must carry its file inline (file_data as a "
                               "data: URL); a file_id names a file Anthropic does not have")
    media, data = inline
    if media == "application/pdf":
        block: dict = {"type": "document", "source": {"type": "base64",
                                                      "media_type": media, "data": data}}
    elif media.startswith("text/"):
        import base64

        try:
            text = base64.b64decode(data).decode("utf-8")
        except (ValueError, UnicodeDecodeError) as exc:
            raise TranslationError("a text file part is not UTF-8 text") from exc
        block = {"type": "document", "source": {"type": "text", "media_type": "text/plain",
                                                "data": text}}
    else:
        raise TranslationError(f"a file part of type {media} has no Messages form (PDF and "
                               "text files do)")
    if spec.get("filename"):
        block["title"] = str(spec["filename"])
    return block


# Returns: A tool call's arguments (a JSON object in a string) as the object Messages takes.
def _input(arguments: Any) -> dict:
    if isinstance(arguments, dict):
        return arguments
    try:
        got = json.loads(arguments or "{}")
    except (TypeError, ValueError):
        return {"_raw": str(arguments)}
    return got if isinstance(got, dict) else {"value": got}


def _tool_result(call_id: str, content: Any) -> dict:
    if isinstance(content, list):
        parts = [p for p in _blocks(content, "tool") if p.get("type") == "text"]
        body: Any = parts or ""
    else:
        body = "" if content is None else str(content)
    return {"type": "tool_result", "tool_use_id": call_id, "content": body}


# Returns: (system blocks, messages) of a Chat Completions ``messages`` list.
# Errors: TranslationError for a message Messages cannot take.
def _messages(items: Any) -> tuple[list[dict], list[dict]]:
    if not isinstance(items, list) or not items:
        raise TranslationError("the request has no messages")
    system: list[dict] = []
    out: list[dict] = []
    legacy: list[tuple[str, str]] = []      # (call id, name) of legacy function calls

    def add(role: str, blocks: list[dict]) -> None:
        if not blocks:
            return
        if out and out[-1]["role"] == role:
            out[-1]["content"].extend(blocks)
        else:
            out.append({"role": role, "content": list(blocks)})

    for n, m in enumerate(items):
        if not isinstance(m, dict):
            raise TranslationError("a message is not an object")
        role = m.get("role")
        if role in ("system", "developer"):
            system += [b for b in _blocks(m.get("content"), "system") if b["type"] == "text"]
        elif role == "user":
            add("user", _blocks(m.get("content"), "user"))
        elif role == "assistant":
            blocks = _blocks(m.get("content"), "assistant")
            for c in m.get("tool_calls") or []:
                f = c.get("function") if isinstance(c, dict) else None
                if not isinstance(f, dict) or not c.get("id") or not f.get("name"):
                    raise TranslationError("an assistant tool call has no id or name")
                blocks.append({"type": "tool_use", "id": str(c["id"]), "name": str(f["name"]),
                               "input": _input(f.get("arguments"))})
            fc = m.get("function_call")
            if isinstance(fc, dict) and fc.get("name"):
                call_id = f"call_legacy_{n}"
                legacy.append((call_id, str(fc["name"])))
                blocks.append({"type": "tool_use", "id": call_id, "name": str(fc["name"]),
                               "input": _input(fc.get("arguments"))})
            add("assistant", blocks)
        elif role == "tool":
            if not m.get("tool_call_id"):
                raise TranslationError("a tool message has no tool_call_id")
            add("user", [_tool_result(str(m["tool_call_id"]), m.get("content"))])
        elif role == "function":
            name = str(m.get("name") or "")
            match = next((i for i, (_c, nm) in enumerate(legacy) if nm == name), None)
            if match is None:
                raise TranslationError(f"a function message answers no call of {name!r}")
            call_id, _nm = legacy.pop(match)
            add("user", [_tool_result(call_id, m.get("content"))])
        else:
            raise TranslationError(f"a message's role {role!r} has no Messages form")
    if out and out[0]["role"] != "user":
        # Messages begins with the user; a conversation that does not is given an empty one.
        out.insert(0, {"role": "user", "content": [{"type": "text", "text": "(continue)"}]})
    return system, out


def _tool(t: Any) -> dict:
    if not isinstance(t, dict) or t.get("type", "function") != "function":
        raise TranslationError(f"a tool of type {t.get('type') if isinstance(t, dict) else t!r}"
                               " has no Messages form (function tools do)")
    f = t.get("function") if isinstance(t.get("function"), dict) else t
    if not f.get("name"):
        raise TranslationError("a tool has no name")
    schema = f.get("parameters") if isinstance(f.get("parameters"), dict) else None
    out: dict = {"name": str(f["name"]),
                 "input_schema": schema or {"type": "object", "properties": {}}}
    if f.get("description"):
        out["description"] = str(f["description"])
    if f.get("strict") is True:
        out["strict"] = True
    return out


def _tool_choice(choice: Any, parallel: Any) -> dict | None:
    out: dict | None
    if choice is None:
        out = None
    elif choice == "auto":
        out = {"type": "auto"}
    elif choice == "none":
        out = {"type": "none"}
    elif choice == "required":
        out = {"type": "any"}
    elif isinstance(choice, dict) and isinstance(choice.get("function"), dict):
        out = {"type": "tool", "name": str(choice["function"].get("name") or "")}
    elif isinstance(choice, dict) and choice.get("name"):     # legacy function_call
        out = {"type": "tool", "name": str(choice["name"])}
    else:
        raise TranslationError(f"tool_choice {choice!r} has no Messages form")
    if parallel is False and (out is None or out["type"] != "none"):
        out = {**(out or {"type": "auto"}), "disable_parallel_tool_use": True}
    return out


# Returns: The Anthropic Messages request for Chat Completions request ``doc``.
# Errors: TranslationError (a 400 for the client) for what Messages cannot do.
def request(doc: dict) -> dict:
    if not isinstance(doc, dict):
        raise TranslationError("the request is not a JSON object")
    if int(doc.get("n") or 1) != 1:
        raise TranslationError("Anthropic's models give one answer per request (n must be 1)")
    if doc.get("logprobs") or doc.get("top_logprobs"):
        raise TranslationError("Anthropic's models give no log probabilities")
    if doc.get("audio") or "audio" in (doc.get("modalities") or ()):
        raise TranslationError("Anthropic's models give no audio")
    system, messages = _messages(doc.get("messages"))
    out: dict = {"model": doc.get("model"), "messages": messages,
                 "max_tokens": int(doc.get("max_completion_tokens") or doc.get("max_tokens")
                                   or DEFAULT_MAX_TOKENS)}
    fmt = doc.get("response_format") if isinstance(doc.get("response_format"), dict) else {}
    if fmt.get("type") == "json_object":
        system.append({"type": "text", "text": _JSON_OBJECT})
    if system:
        out["system"] = system
    stop = doc.get("stop")
    stops = [stop] if isinstance(stop, str) else [s for s in (stop or []) if isinstance(s, str)]
    if [s for s in stops if s.strip()]:
        out["stop_sequences"] = [s for s in stops if s.strip()]
    tools = [_tool(t) for t in doc.get("tools") or []]
    tools += [_tool({"type": "function", "function": f}) for f in doc.get("functions") or []]
    web = doc.get("web_search_options")
    if isinstance(web, dict):
        tool: dict = {"type": "web_search_20250305", "name": "web_search"}
        loc = (web.get("user_location") or {}).get("approximate") \
            if isinstance(web.get("user_location"), dict) else None
        if isinstance(loc, dict) and loc:
            tool["user_location"] = {"type": "approximate", **{
                k: v for k, v in loc.items() if k in ("city", "region", "country", "timezone")}}
        tools.append(tool)
    if tools:
        out["tools"] = tools
    choice = _tool_choice(doc.get("tool_choice", doc.get("function_call")),
                          doc.get("parallel_tool_calls"))
    if choice is not None and (tools or choice["type"] == "none"):
        out["tool_choice"] = choice
    config: dict = {}
    if fmt.get("type") == "json_schema":
        schema = (fmt.get("json_schema") or {}).get("schema")
        if not isinstance(schema, dict):
            raise TranslationError("response_format json_schema has no schema")
        config["format"] = {"type": "json_schema", "schema": schema}
    effort = EFFORT.get(str(doc.get("reasoning_effort") or ""))
    if effort:
        config["effort"] = effort
    if config:
        out["output_config"] = config
    if isinstance(doc.get("user"), str) and doc["user"]:
        out["metadata"] = {"user_id": doc["user"][:256]}
    if doc.get("stream") is True:
        out["stream"] = True
    return out


# Returns: The Chat Completions usage of Anthropic usage ``u`` (prompt tokens counting the
#   cache's reads and writes, as Chat Completions counts cached tokens in the prompt).
def usage(u: Any) -> dict:
    u = u if isinstance(u, dict) else {}
    read = int(u.get("cache_read_input_tokens") or 0)
    write = int(u.get("cache_creation_input_tokens") or 0)
    prompt = int(u.get("input_tokens") or 0) + read + write
    output = int(u.get("output_tokens") or 0)
    return {"prompt_tokens": prompt, "completion_tokens": output,
            "total_tokens": prompt + output,
            "prompt_tokens_details": {"cached_tokens": read, "cache_write_tokens": write}}


def _call_id(message_id: str) -> str:
    return "chatcmpl-" + (message_id or str(int(time.time() * 1000)))


# Returns: The Chat Completions answer of a whole Messages answer ``msg``.
def answer(msg: dict) -> dict:
    text, thinking, calls = [], [], []
    for b in msg.get("content") or []:
        if not isinstance(b, dict):
            continue
        if b.get("type") == "text":
            text.append(str(b.get("text") or ""))
        elif b.get("type") == "thinking" and b.get("thinking"):
            thinking.append(str(b["thinking"]))
        elif b.get("type") == "tool_use":
            calls.append({"id": str(b.get("id") or ""), "type": "function",
                          "function": {"name": str(b.get("name") or ""),
                                       "arguments": json.dumps(b.get("input") or {})}})
    message: dict = {"role": "assistant", "content": "".join(text) if text or not calls
                     else None}
    if thinking:
        message["reasoning_content"] = "\n".join(thinking)
    if calls:
        message["tool_calls"] = calls
    if msg.get("stop_reason") == "refusal":
        message["refusal"] = str((msg.get("stop_details") or {}).get("explanation")
                                 or "The model declined to answer.")
    return {"id": _call_id(str(msg.get("id") or "")), "object": "chat.completion",
            "created": int(time.time()), "model": str(msg.get("model") or ""),
            "choices": [{"index": 0, "message": message,
                         "finish_reason": FINISH.get(str(msg.get("stop_reason") or ""),
                                                     "stop")}],
            "usage": usage(msg.get("usage"))}


# Returns: The OpenAI-shaped error body of a Messages error ``out`` (any body: one that is not
#   Anthropic's error shape keeps its message).
def error(status: int, out: bytes) -> bytes:
    try:
        doc = json.loads(out or b"{}")
    except ValueError:
        doc = {}
    err = doc.get("error") if isinstance(doc, dict) else None
    if isinstance(err, dict):
        kind = str(err.get("type") or "")
        message = str(err.get("message") or kind or f"HTTP {status}")
    else:
        kind, message = "", (str(err) if err else f"the provider answered HTTP {status}")
    return json.dumps({"error": {"message": message,
                                 "type": ERROR_TYPES.get(kind, kind or "api_error"),
                                 "param": None, "code": kind or None}}).encode()


# What a provider says when a prompt is longer than its model's context window, as each
# documents or answers it: (pattern, which group is the prompt's tokens, which the window's;
# 0 where the message gives none). llama.cpp's server; vLLM's and OpenAI's; vLLM's other check;
# Anthropic's; Gemini's; the Kimi Platform's; Qwen's (DashScope).
_TOO_LONG = (
    (r"request \((\d+) tokens\) exceeds the available context size \((\d+) tokens\)", 1, 2),
    ((r"maximum context length is (\d+) tokens\..*?(?:contains|resulted in|requested) "
     r"(?:at least )?(\d+)"), 2, 1),
    (r"input length \((\d+)\) exceeds model's maximum context length \((\d+)\)", 1, 2),
    (r"prompt is too long: (\d+) tokens > (\d+) maximum", 1, 2),
    (r"input token count \((\d+)\) exceeds the maximum number of tokens allowed \((\d+)\)",
     1, 2),
    (r"exceeded model token limit: (\d+)", 0, 1),
    (r"range of input length should be \[1, (\d+)\]", 0, 1),
)
# The error codes that say so without a message to read: OpenAI's, llama.cpp's server's,
# Z.ai's (1261, harness.providers.zai) and a finish reason some providers answer with.
_TOO_LONG_CODES = frozenset({"context_length_exceeded", "exceed_context_size_error", "1261",
                             "model_context_window_exceeded"})


# Returns: (the prompt's tokens, the model's window) when error body ``out`` says the prompt is
#   longer than the model's context window (either 0 when it does not say), else None.
def too_long(out: bytes) -> tuple[int, int] | None:
    import re

    try:
        doc = json.loads(out or b"{}")
    except ValueError:
        doc = {}
    err = doc.get("error") if isinstance(doc, dict) else None
    err = err if isinstance(err, dict) else {}
    message = str(err.get("message") or (doc.get("message") if isinstance(doc, dict) else "")
                  or "")
    for pattern, n, m in _TOO_LONG:
        found = re.search(pattern, message, re.IGNORECASE | re.DOTALL)
        if found:
            return (int(found.group(n)) if n else 0, int(found.group(m)) if m else 0)
    codes = {str(err.get(k)) for k in ("code", "type") if err.get(k) is not None}
    if codes & _TOO_LONG_CODES:
        return (int(err.get("n_prompt_tokens") or 0), int(err.get("n_ctx") or 0))
    return None


# Anthropic's error type for each status (docs.claude.com/en/api/errors).
MESSAGES_ERROR_TYPES = {400: "invalid_request_error", 401: "authentication_error",
                        403: "permission_error", 404: "not_found_error",
                        413: "request_too_large", 429: "rate_limit_error",
                        500: "api_error", 529: "overloaded_error"}


# Returns: Error body ``out`` of a provider that speaks Chat Completions (any body) as the error
#   Anthropic answers with, for a Messages client: a prompt longer than the model's window as
#   Anthropic says it ("prompt is too long: N tokens > M maximum", which Claude Code reads to
#   compact its conversation), anything else with its own message under the status's type.
def messages_error(status: int, out: bytes) -> bytes:
    try:
        doc = json.loads(out or b"{}")
    except ValueError:
        doc = {}
    err = doc.get("error") if isinstance(doc, dict) else None
    message = (str(err.get("message") or "") if isinstance(err, dict) else str(err or "")) \
        or (str(doc.get("message") or "") if isinstance(doc, dict) else "") \
        or f"the provider answered HTTP {status}"
    kind = MESSAGES_ERROR_TYPES.get(status, "api_error" if status >= 500
                                    else "invalid_request_error")
    long = too_long(out)
    if long is not None:
        kind = "invalid_request_error"
        n, m = long
        message = (f"prompt is too long: {n} tokens > {m} maximum" if n and m
                   else f"prompt is too long: {message}")
    return json.dumps({"type": "error",
                       "error": {"type": kind, "message": message}}).encode()


# Returns: Error body ``out`` (OpenAI's shape, or Anthropic's: chat_messages.error) for a
#   Responses client: as it was, with code context_length_exceeded when it says the prompt is
#   longer than the model's window (the code Codex reads as its window being full).
def responses_error(status: int, out: bytes) -> bytes:
    long = too_long(out)
    try:
        doc = json.loads(out or b"{}")
        if isinstance(doc, dict) and doc.get("type") == "error":
            doc = json.loads(error(status, out))
    except ValueError:
        doc = {}
    err = doc.get("error") if isinstance(doc, dict) else None
    if not isinstance(err, dict):
        err = {"message": str(err or f"the provider answered HTTP {status}")}
    if long is not None:
        err = {**err, "code": "context_length_exceeded"}
    return json.dumps({"error": {"message": str(err.get("message") or ""),
                                 "type": err.get("type") or "invalid_request_error",
                                 "param": err.get("param"),
                                 "code": err.get("code")}}).encode()


def _sse(doc: dict) -> bytes:
    return b"data: " + json.dumps(doc).encode() + b"\n\n"


# A Messages stream read one server-sent event at a time and given as Chat Completions
# chunks: its text, its thinking (as ``reasoning_content``, which OpenAI-compatible clients
# read), each tool call (its id and name, then its arguments as they stream), the finish
# reason, the usage (in a last chunk of its own when the client asked for it with
# stream_options.include_usage), then ``[DONE]``; an error event as the error chunk Chat
# Completions clients raise on.
class Stream:
    def __init__(self, include_usage: bool = False):
        self.include_usage = include_usage
        self.id = _call_id("")
        self.model = ""
        self.created = int(time.time())
        self.usage: dict = {}
        self._tools: dict[int, int] = {}       # content block index -> tool call index

    def _chunk(self, delta: dict, finish: str | None = None) -> bytes:
        return _sse({"id": self.id, "object": "chat.completion.chunk", "created": self.created,
                     "model": self.model,
                     "choices": [{"index": 0, "delta": delta, "finish_reason": finish}]})

    # Returns: The Chat Completions chunks for one raw Messages event (b"" for none).
    def event(self, raw: bytes) -> bytes:
        lines = raw.decode("utf-8", "replace").splitlines()
        data = "\n".join(ln[5:].removeprefix(" ") for ln in lines if ln.startswith("data:"))
        if not data:
            return b""
        try:
            ev = json.loads(data)
        except ValueError:
            return b""
        if not isinstance(ev, dict):
            return b""
        kind = ev.get("type")
        if kind == "error" or isinstance(ev.get("error"), dict):
            return b"data: " + error(500, json.dumps(ev).encode()) + b"\n\n"
        if kind == "message_start":
            msg = ev.get("message") if isinstance(ev.get("message"), dict) else {}
            self.id = _call_id(str(msg.get("id") or ""))
            self.model = str(msg.get("model") or "")
            self.usage = dict(msg.get("usage") or {})
            return self._chunk({"role": "assistant", "content": ""})
        if kind == "content_block_start":
            block = ev.get("content_block") if isinstance(ev.get("content_block"), dict) else {}
            if block.get("type") == "tool_use":
                n = self._tools[int(ev.get("index") or 0)] = len(self._tools)
                return self._chunk({"tool_calls": [{
                    "index": n, "id": str(block.get("id") or ""), "type": "function",
                    "function": {"name": str(block.get("name") or ""), "arguments": ""}}]})
            if block.get("type") == "text" and block.get("text"):
                return self._chunk({"content": str(block["text"])})
            return b""
        if kind == "content_block_delta":
            d = ev.get("delta") if isinstance(ev.get("delta"), dict) else {}
            if d.get("type") == "text_delta" and d.get("text"):
                return self._chunk({"content": str(d["text"])})
            if d.get("type") == "thinking_delta" and d.get("thinking"):
                return self._chunk({"reasoning_content": str(d["thinking"])})
            if d.get("type") == "input_json_delta":
                n = self._tools.get(int(ev.get("index") or 0))
                if n is not None and d.get("partial_json"):
                    return self._chunk({"tool_calls": [{
                        "index": n, "function": {"arguments": str(d["partial_json"])}}]})
            return b""
        if kind == "message_delta":
            d = ev.get("delta") if isinstance(ev.get("delta"), dict) else {}
            if isinstance(ev.get("usage"), dict):
                self.usage.update({k: v for k, v in ev["usage"].items() if v is not None})
            if d.get("stop_reason"):
                return self._chunk({}, FINISH.get(str(d["stop_reason"]), "stop"))
            return b""
        if kind == "message_stop":
            tail = b""
            if self.include_usage:
                tail = _sse({"id": self.id, "object": "chat.completion.chunk",
                             "created": self.created, "model": self.model, "choices": [],
                             "usage": usage(self.usage)})
            return tail + b"data: [DONE]\n\n"
        return b""
