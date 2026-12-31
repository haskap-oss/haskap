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
from dataclasses import dataclass, field

from harness.platform import native
from harness.runtime import file_lock

_RULES = native.part("rehost")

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
    # base64 source), each up to 8 MB; the plan session is given them as files.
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
    # ("mcp__haskap" and "note" give "mcp__haskap__note"), as Codex names the tool to its hooks,
    # and the call goes back to the client in its namespace (``namespace``, ``inner``).
    namespace: str = ""
    inner: str = ""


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

# Reading a request and writing an answer are Rust
# (harness/platform/shared/native/src/entries/rehost.rs).

# The pictures a user message may carry to the session (each up to 8 MB: a data: URL or a
# base64 source of one of these types; a link to a picture is never fetched).
MAX_IMAGES = 8
IMAGE_TYPES = {"image/png": ".png", "image/jpeg": ".jpg", "image/webp": ".webp",
               "image/gif": ".gif"}


# Returns: ``doc``, a request in ``protocol``, in the neutral form (a Gemini request's model and
#   whether it streams from its ``path``).
# Errors: RehostError (400) for a protocol re-hosting does not read, or a Gemini request that
#   asks for a tool only Gemini serves (its search grounding, URL context, code execution).
def parse(protocol: str, doc: dict, path: str = "") -> Request:
    if protocol == GEMINI and (own := _RULES.gemini_tool(doc)):
        raise RehostError(f"{own} is Gemini's own tool, served only by the Gemini "
                          "API: connect a Gemini API key to use it", 400)
    read = _RULES.read(protocol, doc)
    if read is None:
        raise RehostError(f"re-hosting does not read {protocol} requests", 400)
    system, msgs, tools = read
    msgs, tools = [Msg(*m) for m in msgs], [Tool(*t) for t in tools]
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
# Returns: The directory ``req``'s client says it works in (the first it names that is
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
        for tagged, said in _RULES.folders_named(text):
            said = html.unescape(said).strip() if tagged else said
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

# Returns: (the answer to ``req`` from turn ``t`` in its protocol, as a document; the bytes
#   to send; their Content-Type): whole JSON, or the protocol's server-sent events when the
#   request asked for a stream.
def encode(req: Request, t: Turn) -> tuple[dict, bytes, str]:
    answer, sent = _RULES.write(
        req.protocol, req.model, [(x.name, x.freeform, x.namespace, x.inner) for x in req.tools],
        req.stream, t.content, t.calls, t.prompt, t.output)
    return answer, sent, "text/event-stream" if req.stream else "application/json"


# ----------------------------------------------------------------- translation
# For a connection that is not a plan (OpenRouter), nothing is re-hosted: the entry's
# request is translated into Chat Completions and sent through the proxy's ordinary path
# (priced, admitted, charged), and the answer is translated back (harness.runtime.proxy).

# Returns: ``req`` (read from ``doc``) as an unstreamed Chat Completions request.
def to_chat(req: Request, doc: dict) -> dict:
    return _RULES.to_chat(
        req.model, req.system, [(m.role, m.text, m.calls, m.call_id) for m in req.messages],
        [(t.name, t.description, t.schema, t.freeform, t.grammar) for t in req.tools], doc)


# Returns: A Chat Completions ``answer`` to ``req`` as a Turn (a freeform tool's ``input``
#   back as its raw text).
def from_chat(req: Request, answer: dict) -> Turn:
    return Turn(*_RULES.from_chat(answer, {t.name for t in req.tools if t.freeform}))
