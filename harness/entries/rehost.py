# harness/entries/rehost.py
# Purpose: Re-hosting: an entry whose model client is not the plan's own (mini-swe-agent's
#   LiteLLM; Codex on the Claude plan; Claude Code on the ChatGPT plan), run on a plan whose
#   rules let only the plan's own client make requests (Claude through Claude Code, ChatGPT
#   through Codex). Each request the entry's client sends to Haskap's proxy is answered by
#   a plan session (harness.subscription.broker.session): the plan's own runtime, given the
#   entry's system prompt as its instructions and the entry's own tools (by their names and
#   schemas) through an MCP server of the conversation's (harness.entries.rehost_tools), and
#   no tools of its own. When its model calls one of them, the call goes back to the entry's
#   client as its protocol's tool call, and the plan's turn waits; the entry runs the tool in
#   its own jail, and its next request's result answers the waiting call. The entry's own
#   loop, prompts and tools run unchanged; only where its model is answered changes.
# Used by: harness.runtime.proxy (``_Handler._rehost`` for a grant minted with ``rehost``),
#   tests/entries/test_rehost.py.
#
# Four client protocols are read and answered, whole or streamed: Chat Completions,
# Anthropic Messages, the Responses API (``PATHS``) and Google's Gemini API (generateContent
# and streamGenerateContent at /v1beta/models/<model>:<method>, GEMINI_PATH: Gemini CLI). Each request is read into one
# neutral form (``Request``: instructions, messages, tools). A grant keeps one conversation
# per distinct instructions and tools (a client's side requests, such as a title, have their
# own), each continued, never re-sent: a request whose messages begin with what the
# conversation holds (compared as ``_norm``) carries only what is new (the results of the
# calls it was given, or a new message, which starts the next turn). A client that leaves the
# model's last plain reply out of its history and asks again (mini-swe-agent, of a reply that
# called no tool) is continued too: the session holds that reply. Anything else (a
# rewritten history) starts its session again, given the history as a transcript. Pictures
# a user message gives inline (a data: URL or a base64 source) are given to the plan's turn
# as files of its own, as the plan's runtime takes them; a linked picture is never fetched.

from __future__ import annotations

import contextlib
import hashlib
import html
import json
import os
import queue
import re
import secrets
import threading
import time
from dataclasses import dataclass, field
from typing import Any

from harness.runtime import file_lock

CHAT, MESSAGES, RESPONSES = "openai_chat", "anthropic_messages", "openai_responses"
GEMINI = "gemini_generate"
# The proxy paths a re-hosted entry may send, and the protocol each speaks.
PATHS = {"/chat/completions": CHAT, "/v1/messages": MESSAGES, "/responses": RESPONSES}
# Gemini's own paths: its model in the path, its method generateContent, or
# streamGenerateContent (answered as server-sent events, as its ?alt=sse asks).
GEMINI_PATH = re.compile(r"^/(v1beta|v1|v1alpha)/models/([A-Za-z0-9._-]{1,120}):"
                         r"(generateContent|streamGenerateContent)$")


# Returns: The client protocol a request to proxy path ``path`` speaks (PATHS, or GEMINI for a
#   Gemini generate path), or "".
def protocol_of(path: str) -> str:
    route = path.split("?", 1)[0]
    return PATHS.get(route) or (GEMINI if GEMINI_PATH.match(route) else "")
# The plans re-hosting serves: the plan's connection kind, its provider route and the
# session provider the broker runs it with.
# Kimi Code runs through the Kimi Code CLI signed in with Kimi; the GLM Coding Plan through
# Claude Code with Z.ai's documented settings (harness.subscription.broker).
# GitHub Copilot through the GitHub Copilot CLI signed in with GitHub (copilot_runtime), Antigravity
# through the Antigravity CLI signed in with Google (antigravity_runtime).
PLANS = {"claude_sub": ("claude-code", "claude-code"), "chatgpt_sub": ("chatgpt", "openai"),
         "kimi_sub": ("kimi-code", "kimi-code-signin"), "glm_sub": ("glm-coding", "glm-coding"),
         "copilot_sub": ("copilot", "copilot"),
         "antigravity_sub": ("antigravity", "antigravity")}
TURN_SECONDS = 1800.0
# Plan failures (harness.subscription.classify kinds) that are a limit, answered as 429.
LIMIT_KINDS = ("allowance_exhausted", "rate_limited", "rate_limit_unknown")
# The most conversations one grant keeps at once; the oldest ends past this.
MAX_CONVERSATIONS = 6


class RehostError(RuntimeError):
    # ``status`` is the HTTP status the entry's client is answered with.
    def __init__(self, message: str, status: int = 502):
        super().__init__(message)
        self.status = status


@dataclass
class Msg:
    role: str                      # user, assistant or tool
    text: str = ""
    calls: list[tuple[str, str, str]] = field(default_factory=list)   # (id, name, arguments)
    call_id: str = ""              # for a tool result: the call it answers
    # A user message's pictures, as (media type, bytes): given inline (a data: URL or a
    # base64 source), each up to IMAGE_BYTES; the plan session is given them as files.
    images: list[tuple[str, bytes]] = field(default_factory=list)


@dataclass
class Tool:
    name: str
    description: str = ""
    schema: dict | None = None
    # A freeform tool (the Responses API's custom tools): its argument is raw text.
    freeform: bool = False
    grammar: str = ""
    # A Responses API tool given in a namespace (Codex gives an MCP server's tools so: the
    # namespace "mcp__<server>", each tool by its own name): ``name`` is then the two joined
    # (_joined), as Codex names the tool to its hooks, and the call goes back to the client in
    # its namespace (``namespace``, ``inner``).
    namespace: str = ""
    inner: str = ""


# Codex's namespace for tools given without one (codex-rs/protocol/src/tool_name.rs).
DEFAULT_NAMESPACE = "functions"


# Returns: The one name of tool ``name`` in ``namespace`` ("mcp__haskap" and "note" give
#   "mcp__haskap__note"); ``name`` itself when it has none or Codex's default one.
def _joined(namespace: str, name: str) -> str:
    if not namespace or namespace == DEFAULT_NAMESPACE:
        return name
    return namespace + ("" if namespace.endswith("_") else "__") + name


@dataclass
class Request:
    protocol: str
    model: str
    system: str
    messages: list[Msg]
    tools: list[Tool]
    stream: bool

    # The session's instructions: the entry's own system prompt, as it is.
    @property
    def instructions(self) -> str:
        return self.system

    @property
    def key(self) -> str:
        names = ",".join(sorted(t.name for t in self.tools))
        return hashlib.sha256((self.system + "\0" + names).encode()).hexdigest()[:16]


# ----------------------------------------------------------------- reading requests

# Returns: The text of a content value: a string, or the text parts of a list of parts. A
#   picture is a mark in the text: one of ``images`` (_image_of) where it is given to the
#   session, else one it cannot be shown.
def _text(content: Any, images: list | None = None) -> str:
    if isinstance(content, str):
        return content
    if isinstance(content, list):
        out = []
        for p in content:
            if isinstance(p, str):
                out.append(p)
            elif isinstance(p, dict) and p.get("type") in ("text", "input_text", "output_text"):
                out.append(str(p.get("text") or ""))
            elif isinstance(p, dict) and p.get("type") in ("image", "image_url", "input_image"):
                got = _image_of(p) if images is not None and len(images) < MAX_IMAGES else None
                if got is not None:
                    images.append(got)
                    out.append(f"[picture {len(images)} is attached to this message]")
                else:
                    out.append("[an image was given here; it cannot be shown in this session]")
        return "\n".join(out)
    return "" if content is None else str(content)


# The pictures a user message may carry to the session, and the largest of each.
MAX_IMAGES = 8
IMAGE_BYTES = 8 * 1024 * 1024
IMAGE_TYPES = {"image/png": ".png", "image/jpeg": ".jpg", "image/webp": ".webp",
               "image/gif": ".gif"}


# Returns: (media type, bytes) of a picture part given inline (Chat Completions' and the
#   Responses API's data: URL, Messages' base64 source) of a type in IMAGE_TYPES and at
#   most IMAGE_BYTES; None for any other (a link to a picture is never fetched).
def _image_of(part: dict) -> tuple[str, bytes] | None:
    import base64
    import binascii

    src = part.get("source") if part.get("type") == "image" else None
    if isinstance(src, dict):
        media, data = str(src.get("media_type") or ""), src.get("data")
        if src.get("type") != "base64" or not isinstance(data, str):
            return None
    else:
        url = part.get("image_url")
        url = url.get("url") if isinstance(url, dict) else url
        if not isinstance(url, str) or not url.startswith("data:") or ";base64," not in url:
            return None
        media, data = url[5:].split(";base64,", 1)
    if media not in IMAGE_TYPES or len(data) > IMAGE_BYTES * 4 // 3 + 4:
        return None
    try:
        raw = base64.b64decode(data, validate=True)
    except (binascii.Error, ValueError):
        return None
    return (media, raw) if 0 < len(raw) <= IMAGE_BYTES else None


def _add_call(msgs: list[Msg], call: tuple[str, str, str]) -> None:
    if msgs and msgs[-1].role == "assistant":
        msgs[-1].calls.append(call)
    else:
        msgs.append(Msg("assistant", calls=[call]))


def _from_chat(doc: dict) -> tuple[str, list[Msg], list[Tool]]:
    system, msgs = [], []
    for m in doc.get("messages") or []:
        if not isinstance(m, dict):
            continue
        role = m.get("role")
        if role in ("system", "developer"):
            system.append(_text(m.get("content")))
        elif role == "assistant":
            msgs.append(Msg("assistant", _text(m.get("content")), [
                (str(c.get("id") or ""), str((c.get("function") or {}).get("name")),
                 str((c.get("function") or {}).get("arguments") or "{}"))
                for c in m.get("tool_calls") or [] if isinstance(c, dict)]))
        elif role == "tool":
            msgs.append(Msg("tool", _text(m.get("content")),
                            call_id=str(m.get("tool_call_id") or "")))
        else:
            pics: list = []
            msgs.append(Msg("user", _text(m.get("content"), pics), images=pics))
    tools = [Tool(str(f.get("name")), str(f.get("description") or ""), f.get("parameters"))
             for t in doc.get("tools") or [] if isinstance(t, dict) and t.get("type") == "function"
             for f in [t.get("function") or {}]]
    return "\n\n".join(system), msgs, tools


def _from_messages(doc: dict) -> tuple[str, list[Msg], list[Tool]]:
    system = _text(doc.get("system"))
    msgs: list[Msg] = []
    for m in doc.get("messages") or []:
        if not isinstance(m, dict):
            continue
        content = m.get("content")
        blocks = content if isinstance(content, list) else [{"type": "text", "text": content}]
        if m.get("role") == "assistant":
            msg = Msg("assistant")
            for b in blocks:
                if isinstance(b, dict) and b.get("type") == "text":
                    msg.text += str(b.get("text") or "")
                elif isinstance(b, dict) and b.get("type") == "tool_use":
                    msg.calls.append((str(b.get("id") or ""), str(b.get("name")),
                                      json.dumps(b.get("input") or {}, sort_keys=True)))
            msgs.append(msg)
            continue
        text: list[str] = []
        pics: list = []
        for b in blocks:
            if isinstance(b, dict) and b.get("type") == "tool_result":
                out = _text(b.get("content"))
                msgs.append(Msg("tool", ("[error] " if b.get("is_error") else "") + out,
                                call_id=str(b.get("tool_use_id") or "")))
            else:
                text.append(_text([b], pics))
        joined = "\n".join(t for t in text if t)
        if joined:
            msgs.append(Msg("user", joined, images=pics))
    tools = [Tool(str(t.get("name")), str(t.get("description") or ""), t.get("input_schema"))
             for t in doc.get("tools") or []
             if isinstance(t, dict) and t.get("type") in (None, "custom")]
    return system, msgs, tools


def _from_responses(doc: dict) -> tuple[str, list[Msg], list[Tool]]:
    system = [_text(doc.get("instructions"))] if doc.get("instructions") else []
    items = doc.get("input")
    msgs: list[Msg] = []
    extra: list[dict] = []
    for it in ([{"type": "message", "role": "user", "content": items}]
               if isinstance(items, str) else items or []):
        if not isinstance(it, dict):
            continue
        kind = it.get("type") or ("message" if it.get("role") else "")
        if kind == "message":
            role = it.get("role")
            if role in ("system", "developer"):
                system.append(_text(it.get("content")))
            elif role == "assistant":
                msgs.append(Msg("assistant", _text(it.get("content"))))
            else:
                pics: list = []
                msgs.append(Msg("user", _text(it.get("content"), pics), images=pics))
        elif kind == "function_call":
            _add_call(msgs, (str(it.get("call_id") or ""),
                             _joined(str(it.get("namespace") or ""), str(it.get("name"))),
                             str(it.get("arguments") or "{}")))
        elif kind == "custom_tool_call":
            _add_call(msgs, (str(it.get("call_id") or ""),
                             _joined(str(it.get("namespace") or ""), str(it.get("name"))),
                             str(it.get("input") or "")))
        elif kind in ("function_call_output", "custom_tool_call_output"):
            msgs.append(Msg("tool", _text(it.get("output")), call_id=str(it.get("call_id") or "")))
        elif kind == "additional_tools":
            # Codex's lighter requests give their tools here, in namespaces.
            extra += [t for t in it.get("tools") or [] if isinstance(t, dict)]
    tools: list[Tool] = []

    # Adds tool ``t`` (in ``namespace``) to the tools.
    def add(t: dict, namespace: str = "") -> None:
        name = str(t.get("name"))
        where = ({"namespace": namespace, "inner": name}
                 if namespace and namespace != DEFAULT_NAMESPACE else {})
        if t.get("type") == "function":
            tools.append(Tool(_joined(namespace, name), str(t.get("description") or ""),
                              t.get("parameters"), **where))
        elif t.get("type") == "custom":
            fmt = t.get("format") or {}
            tools.append(Tool(_joined(namespace, name), str(t.get("description") or ""), None,
                              freeform=True, grammar=str(fmt.get("definition") or ""),
                              **where))
        elif t.get("type") == "namespace" and not namespace:
            for inner in t.get("tools") or []:
                if isinstance(inner, dict):
                    add(inner, str(t.get("name") or ""))

    for t in [*(x for x in doc.get("tools") or [] if isinstance(x, dict)), *extra]:
        add(t)
    return "\n\n".join(system), msgs, tools


# Returns: ``schema`` (a Gemini function's parameters, whose types may be its OpenAPI names in
#   capitals: "OBJECT", "STRING") as JSON Schema, with lower-case types.
def _json_schema(schema: Any) -> Any:
    if isinstance(schema, dict):
        out = {k: _json_schema(v) for k, v in schema.items()}
        if isinstance(out.get("type"), str):
            out["type"] = out["type"].lower()
        return out
    if isinstance(schema, list):
        return [_json_schema(v) for v in schema]
    return schema


# The text a Gemini function result is given back as: its "output" (or "content") when it is
# text, else the whole result as JSON.
def _gemini_result(response: Any) -> str:
    if isinstance(response, dict):
        for k in ("output", "content", "result"):
            if isinstance(response.get(k), str) and len(response) == 1:
                return response[k]
        if isinstance(response.get("error"), str):
            return "[error] " + response["error"]
    return json.dumps(response, sort_keys=True)


# Its tools Haskap cannot give a model on another provider: Gemini's own search grounding,
# its URL context and its code execution (served only by Gemini itself).
GEMINI_NATIVE_TOOLS = ("googleSearch", "google_search", "googleSearchRetrieval",
                       "google_search_retrieval", "urlContext", "url_context", "codeExecution",
                       "code_execution")


def _from_gemini(doc: dict) -> tuple[str, list[Msg], list[Tool]]:
    sys_doc = doc.get("systemInstruction") or doc.get("system_instruction") or {}
    system = "\n".join(str(p.get("text") or "") for p in (sys_doc.get("parts") or [])
                       if isinstance(p, dict)) if isinstance(sys_doc, dict) else _text(sys_doc)
    msgs: list[Msg] = []
    # Its calls in order, with the ids Gemini gave (or one made from where each is), so a
    # result without an id answers the earliest unanswered call of its name.
    n = 0
    open_calls: list[tuple[str, str]] = []
    for c in doc.get("contents") or []:
        if not isinstance(c, dict):
            continue
        parts = [p for p in c.get("parts") or [] if isinstance(p, dict)]
        if c.get("role") == "model":
            msg = Msg("assistant")
            for p in parts:
                if p.get("thought") is True:
                    continue
                if "text" in p:
                    msg.text += str(p.get("text") or "")
                fc = p.get("functionCall") or p.get("function_call")
                if isinstance(fc, dict):
                    n += 1
                    cid = str(fc.get("id") or f"gemini-call-{n}")
                    name = str(fc.get("name"))
                    msg.calls.append((cid, name, json.dumps(fc.get("args") or {},
                                                            sort_keys=True)))
                    open_calls.append((cid, name))
            msgs.append(msg)
            continue
        text: list[str] = []
        pics: list = []
        for p in parts:
            fr = p.get("functionResponse") or p.get("function_response")
            if isinstance(fr, dict):
                cid = str(fr.get("id") or "")
                name = str(fr.get("name"))
                if not cid or not any(i == cid for i, _ in open_calls):
                    cid = next((i for i, nm in open_calls if nm == name), cid or name)
                open_calls = [(i, nm) for i, nm in open_calls if i != cid]
                msgs.append(Msg("tool", _gemini_result(fr.get("response")), call_id=cid))
            elif "text" in p:
                text.append(str(p.get("text") or ""))
            elif isinstance(p.get("inlineData") or p.get("inline_data"), dict):
                d = p.get("inlineData") or p.get("inline_data")
                text.append(_text([{"type": "image", "source": {
                    "type": "base64", "media_type": str(d.get("mimeType") or d.get("mime_type")
                                                        or ""),
                    "data": d.get("data")}}], pics))
        joined = "\n".join(t for t in text if t)
        if joined:
            msgs.append(Msg("user", joined, images=pics))
    tools: list[Tool] = []
    for t in doc.get("tools") or []:
        if not isinstance(t, dict):
            continue
        for f in t.get("functionDeclarations") or t.get("function_declarations") or []:
            if isinstance(f, dict):
                schema = f.get("parametersJsonSchema") or f.get("parameters")
                tools.append(Tool(str(f.get("name")), str(f.get("description") or ""),
                                  _json_schema(schema) if isinstance(schema, dict) else None))
    return system, msgs, tools


_READERS = {CHAT: _from_chat, MESSAGES: _from_messages, RESPONSES: _from_responses,
            GEMINI: _from_gemini}


# Returns: ``doc``, a request in ``protocol``, in the neutral form (a Gemini request's model and
#   whether it streams from its ``path``).
# Errors: RehostError (400) for a protocol re-hosting does not read, or a Gemini request that
#   asks for a tool only Gemini serves (its search grounding, URL context, code execution).
def parse(protocol: str, doc: dict, path: str = "") -> Request:
    reader = _READERS.get(protocol)
    if reader is None:
        raise RehostError(f"re-hosting does not read {protocol} requests", 400)
    if protocol == GEMINI:
        native = [k for t in doc.get("tools") or [] if isinstance(t, dict) for k in t
                  if k in GEMINI_NATIVE_TOOLS]
        if native:
            raise RehostError(f"{native[0]} is Gemini's own tool, served only by the Gemini "
                              "API: connect a Gemini API key to use it", 400)
    system, msgs, tools = reader(doc)
    if protocol == GEMINI:
        m = GEMINI_PATH.match(path.split("?", 1)[0])
        return Request(protocol=protocol, model=m.group(2) if m else "", system=system,
                       messages=msgs, tools=tools,
                       stream=bool(m and m.group(3) == "streamGenerateContent"))
    return Request(protocol=protocol, model=str(doc.get("model") or ""), system=system,
                   messages=msgs, tools=tools, stream=doc.get("stream") is True)


# ----------------------------------------------------------------- the turn

# Returns: ``arguments`` in one canonical form (JSON with sorted keys when it is JSON).
def _canon(arguments: str) -> str:
    try:
        return json.dumps(json.loads(arguments), sort_keys=True)
    except ValueError:
        return arguments


# Returns: What identifies a message for continuing a conversation.
def _norm(m: Msg) -> tuple:
    return (m.role, m.text.strip(), tuple((i, n, _canon(a)) for i, n, a in m.calls), m.call_id)


# Returns: The turn text for ``messages``: each user message as it is, each tool result
#   with the call it answers, an earlier assistant reply (only in a transcript) marked.
def _render(messages: list[Msg], names: dict[str, str]) -> str:
    out = []
    for m in messages:
        if m.role == "tool":
            out.append(f"[Result of your call {names.get(m.call_id, '')} ({m.call_id})]\n{m.text}")
        elif m.role == "assistant":
            calls = [f"{n}({a})" for _i, n, a in m.calls]
            out.append("[Your earlier reply]\n" + m.text
                       + ("\n[Your calls] " + "; ".join(calls) if calls else ""))
        else:
            out.append(m.text)
    return "\n\n".join(out)


# Returns: Whether a turn's result says it completed.
def _completed(result) -> bool:
    return isinstance(result, dict) and result.get("status") == "completed"


# What one answer to the entry is: text, the calls given to it (id, name, arguments) and
# the tokens (a turn's whole usage, on the answer that ends it).
@dataclass
class Turn:
    content: str
    calls: list[tuple[str, str, str]]
    prompt: int
    output: int


# How long calls the runtime makes together are gathered into one answer.
GATHER_SECONDS = 0.3


# How an entry's own client tells its model where it works, in its system prompt or a message of
# the person's side: Claude Code ("Primary working directory: X"), OpenCode, pi and the GitHub
# Copilot CLI ("Working directory: X", "Current working directory: X"), Kimi CLI ("The current
# working directory is `X`"), Codex ("<cwd>X</cwd>"), goose ("<working-directory>X</...>"), Qwen
# Code ("working in the directory: X"), Gemini CLI ("**Workspace Directories:**", a list) and Roo
# Code ("Current Workspace Directory (X) Files").
_WORKS_IN = re.compile(
    r"<(?:cwd|working-directory)>(?P<tag>[^<\n]+)</"
    r"|(?:working directory(?: is|:)|working in the directory:"
    r"|\*\*workspace directories:\*\*[ \t]*\n[ \t]*-)[ \t]*"
    r"(?:`(?P<quoted>[^`\n]+)`|(?P<line>[^`\s][^\n]*))"
    r"|current workspace directory \((?P<paren>[^\n]+)\) files", re.IGNORECASE)


# Returns: The directory ``req``'s client says it works in (_WORKS_IN: the first it names that is
#   one of ``places`` or inside one, the folders its entry works in), or "". An orchestrator's
#   agents each work in a folder of their own on one grant, which only their requests tell apart;
#   a path that is not in the entry's places (one a task quotes) is never taken.
def works_in(req: Request, places) -> str:
    # normcase: on Windows either separator and any case name one place; elsewhere a no-op.
    def norm(path: str, real: bool) -> str:
        return os.path.normcase(os.path.realpath(path) if real else os.path.normpath(path))

    roots = [str(p) for p in places if p]
    if not roots:
        return ""
    for text in (req.system, *(m.text for m in req.messages if m.role == "user")):
        for m in _WORKS_IN.finditer(text):
            said = html.unescape(m["tag"]) if m["tag"] else m["quoted"] or m["line"] or m["paren"]
            said = said.strip()
            if not (said.startswith("/") or os.path.isabs(said)):
                continue
            # (As written, or with its links followed: a client names its folder either way.)
            for real in (False, True):
                at = norm(said, real)
                if any(at == r or at.startswith(r.rstrip(os.sep) + os.sep)
                       for r in (norm(p, real) for p in roots)):
                    return said
    return ""


# One conversation of an entry grant on a plan session: one set of instructions and tools.
# Returns: A plan model's own id from how a client names it: the last part of a reference
#   ("anthropic/claude-sonnet-5-5", "claude-code/claude-sonnet-5-5" -> "claude-sonnet-5-5"). A
#   plan's model ids have no "/".
def bare_model(model: str) -> str:
    return str(model or "").rsplit("/", 1)[-1]


# Returns: Whether a plan's failure ``why`` says the model asked for is not one it has.
def _no_such_model(why: str) -> bool:
    w = str(why or "").lower()
    return ("selected model" in w and ("may not exist" in w or "not have access" in w)) or \
        "model not found" in w or "unknown model" in w or "model_not_found" in w


class Conversation:

    # Inputs: ``connection`` a key of PLANS; ``model`` the plan model's id (bare);
    #   ``open_session`` makes a session (broker.session's signature; tests give a fake);
    #   ``workspace`` the directory the entry works in ("" when not known): a plan's runtime
    #   that tells the model its working directory names this one. Told its own private folder,
    #   a model goes there, and what it makes is not in the project.
    def __init__(self, connection: str, model: str, open_session=None, workspace: str = ""):
        if connection not in PLANS:
            raise RehostError(f"re-hosting is not available on {connection}", 400)
        # The plan's own id: a client may name it as a reference ("anthropic/claude-sonnet-5-5",
        # the model a Claude plan's runs are listed by), which the plan's runtime does not know.
        self.connection, self.model = connection, bare_model(model)
        self._open = open_session
        self.workspace = workspace
        self._session = None
        self._tools = None
        self._events: queue.Queue = queue.Queue()
        self._ended = threading.Event()
        self._turn: threading.Thread | None = None
        self._held: list[tuple] = []
        # The calls given to the entry and not yet answered: its call id -> the waiting
        # call's id; and each call id's tool name.
        self._issued: dict[str, str] = {}
        self._names: dict[str, str] = {}
        self.lock = threading.Lock()
        self.turns = 0

    def _start(self, req: Request) -> None:
        from harness.entries import rehost_tools

        self.close()
        self._ended, self._events = threading.Event(), queue.Queue()
        self._tools = rehost_tools.Tools(req.tools, self._events) if req.tools else None
        opener = self._open
        if opener is None:
            from harness.subscription import broker

            opener = broker.session
        _route, provider = PLANS[self.connection]
        self._session, _opened = opener(
            provider=provider, model=self.model, instructions=req.instructions,
            tools_socket=self._tools.path if self._tools is not None else None,
            workspace=self.workspace or None)

    def _running(self) -> bool:
        return self._turn is not None and self._turn.is_alive()

    # Starts a turn of ``text`` in a thread of its own, given ``images`` ((media type, bytes)
    # each: written to a private folder of the turn's for the session, removed when it
    # ends); its result is put on the events.
    def _begin(self, text: str, images: list | None = None) -> None:
        import tempfile
        from pathlib import Path

        session, events, ended = self._session, self._events, self._ended
        folder = Path(tempfile.mkdtemp(prefix="hx-rehost-img-")) if images else None
        paths = []
        for k, (media, raw) in enumerate(images or ()):
            p = folder / f"picture-{k + 1}{IMAGE_TYPES[media]}"
            p.write_bytes(raw)
            paths.append(str(p))

        def run() -> None:
            try:
                r = session.turn(text=text, images=paths, output_schema=None,
                                 timeout=TURN_SECONDS, cancelled=ended.is_set)
            except Exception as exc:  # noqa: BLE001 - every end of a turn is reported
                r = {"status": "failed", "failure": {"detail": f"{type(exc).__name__}: {exc}"}}
            finally:
                if folder is not None:
                    file_lock.rmtree(folder, ignore_errors=True)
            events.put(("done", r))

        self.turns += 1
        self._turn = threading.Thread(target=run, daemon=True)
        self._turn.start()

    # Answers ``req``: gives the waiting calls their results, or starts a turn with what is
    #   new, then waits for the plan's next call(s) or the turn's end.
    # Returns: The Turn.
    # Errors: RehostError when the turn fails (429 for a plan limit, else 502).
    def answer(self, req: Request) -> Turn:
        rest = req.messages
        kept = self._kept(rest) if self._session is not None else 0
        if kept:
            new = rest[kept:]
        else:
            self._start(req)
            new = rest
        if self._running() and self._tools is not None:
            results = [m for m in new if m.role == "tool"]
            extra = _render([m for m in new if m.role != "tool"], self._names)
            given = 0
            for k, m in enumerate(results):
                pid = self._issued.pop(m.call_id, "")
                text = m.text + (f"\n\n{extra}" if extra and k == len(results) - 1 else "")
                if pid and self._tools.deliver(pid, text, m.text.startswith("[error] ")):
                    given += 1
            if not given:
                # Nothing the turn waits for came back: its waiting calls get what came.
                for pid in self._issued.values():
                    self._tools.deliver(pid, extra or "The call was not carried out.", True)
            self._issued.clear()
        else:
            self._begin(_render(new, self._names),
                        [i for m in new if m.role == "user" for i in m.images][:MAX_IMAGES])
        turn = self._next(req.protocol)
        self._held = [_norm(m) for m in rest] + [_norm(Msg("assistant", turn.content,
                                                           turn.calls))]
        return turn

    # Returns: How many of ``rest``, a request's messages, the session holds already (0: it does
    #   not go on from them): all it holds, or all but the model's last reply when that was plain
    #   text and a new message stands in its place.
    def _kept(self, rest: list[Msg]) -> int:
        n, held = len(self._held), [_norm(m) for m in rest[:len(self._held)]]
        if len(rest) > n and held == self._held:
            return n
        last = self._held[-1] if n > 1 else None
        if last and last[0] == "assistant" and not last[2] and len(rest) >= n \
                and held[:-1] == self._held[:-1] and rest[n - 1].role == "user":
            return n - 1
        return 0

    def _next(self, protocol: str) -> Turn:
        try:
            kind, item = self._events.get(timeout=TURN_SECONDS)
        except queue.Empty:
            self.close()
            raise RehostError("the plan's turn gave nothing in time", 502) from None
        if kind == "call":
            waiting = [item]
            while True:
                # Calls it makes together are given together.
                try:
                    more = self._events.get(timeout=GATHER_SECONDS)
                except queue.Empty:
                    break
                if more[0] != "call":
                    self._events.put(more)
                    break
                waiting.append(more[1])
            prefix = {CHAT: "call_", MESSAGES: "toolu_", RESPONSES: "call_"}[protocol]
            calls = []
            for p in waiting:
                cid = prefix + secrets.token_hex(12)
                self._issued[cid], self._names[cid] = p.id, p.name
                tool = self._tools.tools.get(p.name) if self._tools is not None else None
                args = (str(p.arguments.get("input") or "") if tool is not None and tool.freeform
                        else json.dumps(p.arguments))
                calls.append((cid, p.name, args))
            return Turn("", calls, 0, 0)
        result, self._turn = item, None
        if not _completed(result):
            fail = result.get("failure") or result.get("error") if isinstance(
                result, dict) else None
            fail = fail if isinstance(fail, dict) else {}
            why = fail.get("detail") or fail.get("message") or fail.get("label") or ""
            self.close()
            # A plan's limit is the client's 429, so its own retry or pause applies.
            # A plan's limit is the client's 429, so its own retry or pause applies; a model
            # the plan does not have is the client's 400, so it does not retry it.
            raise RehostError(f"the plan's turn did not complete: {why or 'no detail'}",
                              429 if fail.get("kind") in LIMIT_KINDS
                              else 400 if _no_such_model(why) else 502)
        u = result.get("usage") or {}
        return Turn(str(result.get("text") or ""), [],
                    int(u.get("input_tokens") or u.get("inputTokens") or 0),
                    int(u.get("output_tokens") or u.get("outputTokens") or 0))

    # Ends the conversation: its turn is cancelled, its waiting calls answered as not
    # carried out, its tool server and session closed.
    # Returns: The tokens {prompt, output} of a turn still open when it closed, as its
    #   runtime reported them once cancelled (waiting up to ``wait`` seconds); None when no
    #   turn was open or none was reported. An entry that ends on a tool call (mini-swe-agent
    #   submits with one) never receives the answer that would carry a turn's usage, so this
    #   is how that usage is still counted.
    def close(self, wait: float = 0.0) -> dict | None:
        self._ended.set()
        turn, events = self._turn, self._events
        tools, self._tools = self._tools, None
        if tools is not None:
            tools.close()
        usage = None
        if turn is not None and wait > 0:
            turn.join(wait)
            while True:
                try:
                    kind, item = events.get_nowait()
                except queue.Empty:
                    break
                if kind == "done" and isinstance(item, dict):
                    u = item.get("usage") or {}
                    prompt = int(u.get("input_tokens") or u.get("inputTokens") or 0)
                    output = int(u.get("output_tokens") or u.get("outputTokens") or 0)
                    if prompt or output:
                        usage = {"prompt": prompt, "output": output}
        s, self._session = self._session, None
        self._held, self._issued, self._turn = [], {}, None
        if s is not None:
            with contextlib.suppress(Exception):   # closing never fails the request
                s.close()
        return usage


# ----------------------------------------------------------------- answers

def _args_object(arguments: str) -> dict:
    try:
        v = json.loads(arguments or "{}")
    except ValueError:
        return {"input": arguments}
    return v if isinstance(v, dict) else {"input": v}


def _chat(req: Request, t: Turn) -> dict:
    message: dict = {"role": "assistant", "content": t.content}
    if t.calls:
        message["tool_calls"] = [{"id": i, "type": "function",
                                  "function": {"name": n, "arguments": a or "{}"}}
                                 for i, n, a in t.calls]
    return {"id": "chatcmpl-" + secrets.token_hex(8), "object": "chat.completion",
            "created": int(time.time()), "model": req.model,
            "choices": [{"index": 0, "message": message,
                         "finish_reason": "tool_calls" if t.calls else "stop"}],
            "usage": {"prompt_tokens": t.prompt, "completion_tokens": t.output,
                      "total_tokens": t.prompt + t.output}}


def _messages(req: Request, t: Turn) -> dict:
    content: list[dict] = [{"type": "text", "text": t.content}] if t.content else []
    content += [{"type": "tool_use", "id": i, "name": n, "input": _args_object(a)}
                for i, n, a in t.calls]
    return {"id": "msg_" + secrets.token_hex(12), "type": "message", "role": "assistant",
            "model": req.model, "content": content,
            "stop_reason": "tool_use" if t.calls else "end_turn", "stop_sequence": None,
            "usage": {"input_tokens": t.prompt, "output_tokens": t.output,
                      "cache_creation_input_tokens": 0, "cache_read_input_tokens": 0}}


def _responses(req: Request, t: Turn) -> dict:
    freeform = {x.name for x in req.tools if x.freeform}
    # A tool given in a namespace is called back in it, by its own name.
    spaced = {x.name: {"namespace": x.namespace, "name": x.inner}
              for x in req.tools if x.namespace}
    output: list[dict] = []
    if t.content:
        output.append({"type": "message", "id": "msg_" + secrets.token_hex(12),
                       "status": "completed", "role": "assistant",
                       "content": [{"type": "output_text", "text": t.content,
                                    "annotations": []}]})
    for i, n, a in t.calls:
        if n in freeform:
            output.append({"type": "custom_tool_call", "id": "ctc_" + secrets.token_hex(12),
                           "call_id": i, "name": n, "input": a, "status": "completed",
                           **spaced.get(n, {})})
        else:
            output.append({"type": "function_call", "id": "fc_" + secrets.token_hex(12),
                           "call_id": i, "name": n, "arguments": a or "{}",
                           "status": "completed", **spaced.get(n, {})})
    return {"id": "resp_" + secrets.token_hex(12), "object": "response",
            "created_at": int(time.time()), "status": "completed", "model": req.model,
            "output": output,
            "usage": {"input_tokens": t.prompt, "output_tokens": t.output,
                      "total_tokens": t.prompt + t.output,
                      "input_tokens_details": {"cached_tokens": 0},
                      "output_tokens_details": {"reasoning_tokens": 0}}}


def _sse(events: list[tuple[str, dict]], done: bool = False) -> bytes:
    out = b"".join((f"event: {name}\n" if name else "").encode()
                   + f"data: {json.dumps(data)}\n\n".encode() for name, data in events)
    return out + (b"data: [DONE]\n\n" if done else b"")


def _chat_stream(answer: dict) -> bytes:
    choice = answer["choices"][0]
    msg = choice["message"]
    delta: dict = {"role": "assistant", "content": msg.get("content") or ""}
    if msg.get("tool_calls"):
        delta["tool_calls"] = [{**c, "index": i} for i, c in enumerate(msg["tool_calls"])]
    base = {"id": answer["id"], "object": "chat.completion.chunk",
            "created": answer["created"], "model": answer["model"]}
    return _sse([("", {**base, "choices": [{"index": 0, "delta": delta,
                                            "finish_reason": None}]}),
                 ("", {**base, "choices": [{"index": 0, "delta": {},
                                            "finish_reason": choice["finish_reason"]}],
                       "usage": answer["usage"]})], done=True)


def _messages_stream(answer: dict) -> bytes:
    start = {**answer, "content": [], "stop_reason": None,
             "usage": {**answer["usage"], "output_tokens": 0}}
    ev: list[tuple[str, dict]] = [("message_start", {"type": "message_start", "message": start})]
    for i, block in enumerate(answer["content"]):
        if block["type"] == "text":
            ev += [("content_block_start", {"type": "content_block_start", "index": i,
                                            "content_block": {"type": "text", "text": ""}}),
                   ("content_block_delta", {"type": "content_block_delta", "index": i,
                                            "delta": {"type": "text_delta",
                                                      "text": block["text"]}})]
        else:
            ev += [("content_block_start", {"type": "content_block_start", "index": i,
                                            "content_block": {**block, "input": {}}}),
                   ("content_block_delta", {"type": "content_block_delta", "index": i,
                                            "delta": {"type": "input_json_delta",
                                                      "partial_json": json.dumps(
                                                          block["input"])}})]
        ev.append(("content_block_stop", {"type": "content_block_stop", "index": i}))
    ev += [("message_delta", {"type": "message_delta",
                              "delta": {"stop_reason": answer["stop_reason"],
                                        "stop_sequence": None},
                              "usage": {"output_tokens": answer["usage"]["output_tokens"]}}),
           ("message_stop", {"type": "message_stop"})]
    return _sse(ev)


def _responses_stream(answer: dict) -> bytes:
    seq = iter(range(1_000_000))
    pending = {**answer, "status": "in_progress", "output": []}
    ev: list[tuple[str, dict]] = [
        ("response.created", {"type": "response.created", "sequence_number": next(seq),
                              "response": pending}),
        ("response.in_progress", {"type": "response.in_progress",
                                  "sequence_number": next(seq), "response": pending})]
    for i, item in enumerate(answer["output"]):
        ev.append(("response.output_item.added", {
            "type": "response.output_item.added", "sequence_number": next(seq),
            "output_index": i, "item": {**item, "status": "in_progress",
                                        **({"content": []} if item["type"] == "message"
                                           else {})}}))
        if item["type"] == "message":
            text = item["content"][0]["text"]
            ev += [("response.content_part.added", {
                        "type": "response.content_part.added", "sequence_number": next(seq),
                        "item_id": item["id"], "output_index": i, "content_index": 0,
                        "part": {"type": "output_text", "text": "", "annotations": []}}),
                   ("response.output_text.delta", {
                        "type": "response.output_text.delta", "sequence_number": next(seq),
                        "item_id": item["id"], "output_index": i, "content_index": 0,
                        "delta": text}),
                   ("response.output_text.done", {
                        "type": "response.output_text.done", "sequence_number": next(seq),
                        "item_id": item["id"], "output_index": i, "content_index": 0,
                        "text": text}),
                   ("response.content_part.done", {
                        "type": "response.content_part.done", "sequence_number": next(seq),
                        "item_id": item["id"], "output_index": i, "content_index": 0,
                        "part": item["content"][0]})]
        ev.append(("response.output_item.done", {
            "type": "response.output_item.done", "sequence_number": next(seq),
            "output_index": i, "item": item}))
    ev.append(("response.completed", {"type": "response.completed",
                                      "sequence_number": next(seq), "response": answer}))
    return _sse(ev)


def _gemini(req: Request, t: Turn) -> dict:
    parts: list[dict] = [{"text": t.content}] if t.content else []
    parts += [{"functionCall": {"id": i, "name": n, "args": _args_object(a)}}
              for i, n, a in t.calls]
    return {"candidates": [{"content": {"role": "model", "parts": parts},
                            "finishReason": "STOP", "index": 0}],
            "usageMetadata": {"promptTokenCount": t.prompt,
                              "candidatesTokenCount": t.output,
                              "totalTokenCount": t.prompt + t.output},
            "modelVersion": req.model, "responseId": "resp-" + secrets.token_hex(8)}


# Gemini's stream (?alt=sse): one event holding the whole answer.
def _gemini_stream(answer: dict) -> bytes:
    return _sse([("", answer)])


_WRITERS = {CHAT: (_chat, _chat_stream), MESSAGES: (_messages, _messages_stream),
            RESPONSES: (_responses, _responses_stream), GEMINI: (_gemini, _gemini_stream)}


# Returns: (the answer to ``req`` from turn ``t`` in its protocol, as a document; the bytes
#   to send; their Content-Type): whole JSON, or the protocol's server-sent events when the
#   request asked for a stream.
def encode(req: Request, t: Turn) -> tuple[dict, bytes, str]:
    whole, streamed = _WRITERS[req.protocol]
    answer = whole(req, t)
    if req.stream:
        return answer, streamed(answer), "text/event-stream"
    return answer, json.dumps(answer).encode(), "application/json"


# ----------------------------------------------------------------- translation
# For a connection that is not a plan (OpenRouter), nothing is re-hosted: the entry's
# request is translated into Chat Completions and sent through the proxy's ordinary path
# (priced, admitted, charged), and the answer is translated back (harness.runtime.proxy).

# The parameters a freeform tool is given as a function.
def _freeform_parameters(t: Tool) -> dict:
    return {"type": "object", "required": ["input"], "properties": {"input": {
        "type": "string", "description": "The raw input text"
        + (f", matching this grammar:\n{t.grammar}" if t.grammar else "")}}}


# Returns: ``req`` (read from ``doc``) as an unstreamed Chat Completions request.
def to_chat(req: Request, doc: dict) -> dict:
    freeform = {t.name for t in req.tools if t.freeform}
    messages: list[dict] = [{"role": "system", "content": req.system}] if req.system else []
    for m in req.messages:
        if m.role == "tool":
            messages.append({"role": "tool", "tool_call_id": m.call_id, "content": m.text})
        elif m.role == "assistant":
            out: dict = {"role": "assistant", "content": m.text or None}
            if m.calls:
                out["tool_calls"] = [{"id": i, "type": "function", "function": {
                    "name": n, "arguments": json.dumps({"input": a}) if n in freeform
                    else (a or "{}")}} for i, n, a in m.calls]
            messages.append(out)
        else:
            messages.append({"role": "user", "content": m.text})
    body: dict = {"model": req.model, "messages": messages}
    if req.tools:
        body["tools"] = [{"type": "function", "function": {
            "name": t.name, "description": t.description,
            "parameters": _freeform_parameters(t) if t.freeform
            else (t.schema if isinstance(t.schema, dict) and t.schema else {"type": "object"})}}
            for t in req.tools]
    limit = doc.get("max_tokens") or doc.get("max_output_tokens") or (
        (doc.get("generationConfig") or {}).get("maxOutputTokens")
        if isinstance(doc.get("generationConfig"), dict) else None)
    if isinstance(limit, int) and limit > 0:
        body["max_tokens"] = limit
    return body


# Returns: A Chat Completions ``answer`` to ``req`` as a Turn (a freeform tool's ``input``
#   back as its raw text).
def from_chat(req: Request, answer: dict) -> Turn:
    freeform = {t.name for t in req.tools if t.freeform}
    choice = (answer.get("choices") or [{}])[0] or {}
    msg = choice.get("message") or {}
    calls = []
    for c in msg.get("tool_calls") or []:
        f = c.get("function") or {}
        name, args = str(f.get("name")), str(f.get("arguments") or "{}")
        if name in freeform:
            args = str(_args_object(args).get("input") or "")
        calls.append((str(c.get("id") or "call_" + secrets.token_hex(12)), name, args))
    u = answer.get("usage") or {}
    return Turn(_text(msg.get("content")), calls, int(u.get("prompt_tokens") or 0),
                int(u.get("completion_tokens") or 0))
