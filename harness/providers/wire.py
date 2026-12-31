# harness/providers/wire.py
# Purpose: Reads and writes the wire protocols the proxy forwards: usage, output-limit stops, output-limit fields, SSE streams.
# Used by: adapters.codex_adapter.runner, adapters.goose_adapter.runner,
#   adapters.gpt_researcher_adapter.runner, adapters.hermes_agent_adapter.runner,
#   adapters.mini_swe_agent_adapter.runner, adapters.opencode_adapter.runner and 16 other modules.
# Where an answer reports its usage, how it says it stopped at its output limit, and
# which field a request's output limit is written in. Keyed by protocol, not by
# provider: Kimi's OpenAI-compatible endpoints answer in the Chat Completions shape
# and are read by the same code as OpenAI's. A leaf module (no harness imports but the
# package's version), so the price module and the proxy can both use it.

from __future__ import annotations

import json
from dataclasses import dataclass
from typing import Any

from harness import VERSION_LABEL

ANTHROPIC = "anthropic_messages"
OPENAI_CHAT = "openai_chat"
OPENAI_RESPONSES = "openai_responses"
CODEX = "codex_appserver"

PRODUCT = "Haskap"
VERSION = VERSION_LABEL       # pyproject.toml, through harness/__init__.py


# The client identity sent to every provider: Haskap's own (``Haskap/<version>``).
# Kimi's rules call a client that claims to be another tool a violation
# (docs/models/providers-policy.md), and Haskap is not another tool.
def user_agent() -> str:
    return f"{PRODUCT}/{VERSION}"


# A protocol name from a protocol or a provider name: "anthropic" is the Messages
# protocol; any other unknown name is read as Chat Completions.
def protocol_of(provider_or_protocol: str) -> str:
    if provider_or_protocol in (ANTHROPIC, OPENAI_CHAT, OPENAI_RESPONSES, CODEX):
        return provider_or_protocol
    return ANTHROPIC if provider_or_protocol == "anthropic" else OPENAI_CHAT


# An answer's token counts by billing category; ``prompt`` includes cache reads and
# writes.
@dataclass(frozen=True)
class Counts:
    prompt: int
    cache_read: int = 0
    cache_write: int = 0
    cache_write_1h: int = 0
    output: int = 0


# A response's token counts (from ``usage``, or the ``response.usage`` an event or
# error body carries), read by protocol: Anthropic adds cache reads and writes to the
# input; the Responses and Chat Completions shapes take cached tokens from their
# details (Chat also from Kimi's top-level ``cached_tokens`` and ``cache_write_tokens``).
# Returns: Counts, or None when the body reports none.
def usage(protocol: str, body: Any) -> Counts | None:
    if not isinstance(body, dict):
        return None
    u = body.get("usage")
    if not isinstance(u, dict) or not u:
        # An error or event body may carry the response it is about.
        inner = body.get("response")
        u = inner.get("usage") if isinstance(inner, dict) else None
    if not isinstance(u, dict) or not u:
        return None
    if protocol_of(protocol) == ANTHROPIC:
        cc = u.get("cache_creation") if isinstance(u.get("cache_creation"), dict) else {}
        write = int(u.get("cache_creation_input_tokens") or 0)
        w1h = int(cc.get("ephemeral_1h_input_tokens") or 0)
        read = int(u.get("cache_read_input_tokens") or 0)
        return Counts(prompt=int(u.get("input_tokens") or 0) + write + read, cache_read=read,
                      cache_write=write - w1h, cache_write_1h=w1h,
                      output=int(u.get("output_tokens") or 0))
    if "input_tokens" in u:           # Responses
        d = u.get("input_tokens_details") or {}
        return Counts(prompt=int(u.get("input_tokens") or 0),
                      cache_read=int((d or {}).get("cached_tokens") or 0),
                      output=int(u.get("output_tokens") or 0))
    d = u.get("prompt_tokens_details") or {}
    # Chat Completions. Kimi also reports `cached_tokens` beside the counts,
    # and the cache writes its newer models bill (`cache_write_tokens`).
    cached = int((d or {}).get("cached_tokens") or u.get("cached_tokens") or 0)
    return Counts(prompt=int(u.get("prompt_tokens") or 0), cache_read=cached,
                  cache_write=int((d or {}).get("cache_write_tokens") or 0),
                  output=int(u.get("completion_tokens") or 0))


# Total tokens of an answer, cached prompt tokens included, the same meaning for every
# protocol (Anthropic reports cache tokens beside ``input_tokens``); 0 when unknown.
def total_tokens(body: Any) -> int:
    if not isinstance(body, dict):
        return 0
    u = body.get("usage") or {}
    if not isinstance(u, dict):
        return 0
    total = u.get("total_tokens")
    if not total:
        total = (int(u.get("input_tokens") or 0) + int(u.get("output_tokens") or 0)
                 + int(u.get("cache_read_input_tokens") or 0)
                 + int(u.get("cache_creation_input_tokens") or 0))
    return int(total or 0)


# Whether an answer stopped at its output limit (``max_tokens``, ``max_output_tokens``
# or a ``length`` finish).
def truncated(protocol: str, body: Any) -> bool:
    if not isinstance(body, dict):
        return False
    if protocol_of(protocol) == ANTHROPIC:
        return body.get("stop_reason") == "max_tokens"
    details = body.get("incomplete_details") if isinstance(body.get("incomplete_details"), dict) else {}
    return (details.get("reason") == "max_output_tokens"
            or any(c.get("finish_reason") == "length" for c in body.get("choices") or []
                   if isinstance(c, dict)))


# Returns: How an answer says the model declined to answer (its safety rules), or "": Anthropic's
#   ``stop_reason`` "refusal"; a Chat Completions ``finish_reason`` "content_filter" or Z.ai's
#   "sensitive", or a ``message.refusal``; a Responses answer's ``refusal`` content part or an
#   ``incomplete_details.reason`` of "content_filter". A whole answer or a stream's tally
#   (StreamTally.answer) alike. Read by Haskap's proxy for the run's record
#   (harness.host.refusals); nothing about the answer is changed.
def refusal(protocol: str, body: Any) -> str:
    if not isinstance(body, dict):
        return ""
    p = protocol_of(protocol)
    if p == ANTHROPIC or body.get("type") == "message":
        return "refusal" if body.get("stop_reason") == "refusal" else ""
    for c in body.get("choices") or []:
        if not isinstance(c, dict):
            continue
        if c.get("finish_reason") in ("content_filter", "sensitive"):
            return str(c["finish_reason"])
        msg = c.get("message") if isinstance(c.get("message"), dict) else {}
        if msg.get("refusal"):
            return "refusal"
    r = body.get("response") if isinstance(body.get("response"), dict) else body
    details = r.get("incomplete_details") if isinstance(r.get("incomplete_details"), dict) else {}
    if details.get("reason") == "content_filter":
        return "content_filter"
    for item in r.get("output") or []:
        if isinstance(item, dict) and item.get("type") == "message" and any(
                isinstance(part, dict) and part.get("type") == "refusal"
                for part in item.get("content") or []):
            return "refusal"
    return ""


# Writes a request's output limit in the field its protocol enforces (Anthropic
# ``max_tokens``; Responses ``max_output_tokens``; Chat ``max_completion_tokens``,
# removing ``max_tokens``), so the request cannot emit more than was reserved.
# Side effects: Changes ``doc`` in place.
def set_output_limit(protocol: str, doc: dict, limit: int) -> None:
    p = protocol_of(protocol)
    if p == ANTHROPIC:
        doc["max_tokens"] = limit
    elif p == OPENAI_RESPONSES or "input" in doc or "max_output_tokens" in doc:
        doc["max_output_tokens"] = limit
    else:
        doc.pop("max_tokens", None)
        doc["max_completion_tokens"] = limit


# The model an answer says produced it, or "" where the provider reports none.
def answered_model(body: Any) -> str:
    if isinstance(body, dict):
        m = body.get("model")
        if not m and isinstance(body.get("response"), dict):
            m = body["response"].get("model")
        return str(m or "")
    return ""


STREAMED = (ANTHROPIC, OPENAI_CHAT, OPENAI_RESPONSES)

# ``finish_reason`` values a Chat Completions answer can end with besides stop,
# tool_calls and length, which mean the answer is not complete: Z.ai's
# ``network_error``, ``model_context_window_exceeded`` and ``sensitive``. A client
# library may read any of them as a normal stop and take half an answer for the
# whole one, so the proxy ends such a stream with an error instead of passing the
# chunk on.
ABNORMAL_FINISH = frozenset({"network_error", "model_context_window_exceeded", "sensitive"})


# Whether a request asks for its answer as server-sent events in a streamed protocol.
def asks_for_stream(protocol: str, doc: Any) -> bool:
    return (isinstance(doc, dict) and doc.get("stream") is True
            and protocol_of(protocol) in STREAMED)


# Makes a streamed Chat Completions request report its usage in its last chunk
# (``stream_options.include_usage``, which OpenAI and Kimi send only when asked).
# The other protocols report usage in a stream without being asked.
# Returns: Whether the request was changed (in place).
def ask_for_stream_usage(protocol: str, doc: dict) -> bool:
    if protocol_of(protocol) != OPENAI_CHAT:
        return False
    opts = doc.get("stream_options")
    if isinstance(opts, dict) and opts.get("include_usage") is True:
        return False
    doc["stream_options"] = {**(opts if isinstance(opts, dict) else {}), "include_usage": True}
    return True


# An answer read as it streams past, one server-sent event at a time. ``feed``
# returns complete events byte for byte as received (a partial one is held) and reads
# each for the model, the usage and how the answer stopped; ``answer()`` gives those
# in the unstreamed shape, so ``usage``, ``truncated``, ``total_tokens`` and
# ``answered_model`` read a stream as a whole answer. Usage arrives in the last chunk
# (Chat Completions, when asked), in ``message_start`` and ``message_delta``
# (Anthropic, the latter cumulative), or in the terminal ``response.*`` event
# (Responses); it is final only once that last report arrived.
class StreamTally:
    # An empty tally for a stream in ``protocol``.
    def __init__(self, protocol: str):
        self.protocol = protocol_of(protocol)
        self._buf = b""
        self.model = ""
        self.usage: dict | None = None
        self.final = False              # the usage that closes the answer has arrived
        self.stop = ""                  # finish_reason / stop_reason
        self.response: dict | None = None
        self.error: dict | None = None  # an error event in the stream
        self.events = 0
        # The protocol's documented end of an answer arrived (Anthropic
        # ``message_stop``; a Chat Completions ``finish_reason``; a Responses
        # API terminal event). A stream that ends without it was cut off, or
        # ended by something the protocol does not document, and is not known
        # to be the whole answer, however complete what came looks.
        self.ended = False
        # A ``data:`` line that is not JSON (nor ``[DONE]``) arrived: nothing
        # after it can be relied on (a client library may drop all of it).
        self.garbled = False

    # Whether the stream so far is a whole answer: its documented end arrived, with
    # nothing unreadable and no error event before it.
    def complete(self) -> bool:
        return self.ended and not self.garbled and self.error is None

    # Adds ``data`` and returns the complete events now in the buffer, byte for byte,
    # each read into the tally.
    def feed(self, data: bytes) -> list[bytes]:
        self._buf += data
        out: list[bytes] = []
        while True:
            cut = _event_end(self._buf)
            if cut is None:
                return out
            raw, self._buf = self._buf[:cut], self._buf[cut:]
            self._read(raw)
            out.append(raw)

    # What is left when the stream ends: a cut-off event, read for what it carries (its
    # failed parse does not mark the stream garbled) and returned as it is.
    def rest(self) -> bytes:
        raw, self._buf = self._buf, b""
        if raw.strip():
            garbled = self.garbled
            self._read(raw)
            # A fragment the stream broke off in is a cut, not an unreadable
            # event: it never ended, so it is not known to be the whole event.
            self.garbled = garbled
        return raw

    # Reads one event's ``data:`` lines: ``[DONE]`` and empty data are ignored, JSON that
    # does not parse marks the stream ``garbled``, an error event is kept as ``error``,
    # anything else goes to the protocol's reader.
    def _read(self, raw: bytes) -> None:
        # (Not splitlines: it also cuts at U+2028 and U+0085, which may stand in an answer.)
        lines = raw.decode("utf-8", "replace").replace("\r", "\n").split("\n")
        data = "\n".join(ln[5:].removeprefix(" ") for ln in lines if ln.startswith("data:"))
        if not data or data.strip() == "[DONE]":
            return
        try:
            ev = json.loads(data)
        except ValueError:
            self.garbled = True
            return
        if not isinstance(ev, dict):
            return
        self.events += 1
        if isinstance(ev.get("error"), dict | str) or ev.get("type") == "error":
            self.error = ev
            return
        if self.protocol == ANTHROPIC:
            self._anthropic(ev)
        elif self.protocol == OPENAI_RESPONSES:
            self._responses(ev)
        else:
            self._chat(ev)

    # A Chat Completions chunk: model, ``finish_reason`` (the end) and usage (also from
    # the last choice, as Moonshot's older stream format reports it).
    def _chat(self, ev: dict) -> None:
        self.model = str(ev.get("model") or self.model)
        u = ev.get("usage")
        for c in ev.get("choices") or []:
            if isinstance(c, dict) and c.get("finish_reason"):
                self.stop = str(c["finish_reason"])
                self.ended = True
            # Moonshot's older stream format reports usage on the last choice.
            if isinstance(c, dict) and isinstance(c.get("usage"), dict) and not u:
                u = c["usage"]
        if isinstance(u, dict) and u:
            self.usage, self.final = dict(u), True

    # A Messages event: model and usage from ``message_start``, stop reason and final
    # cumulative usage from ``message_delta``, the end at ``message_stop``.
    def _anthropic(self, ev: dict) -> None:
        kind = ev.get("type")
        if kind == "message_start" and isinstance(ev.get("message"), dict):
            msg = ev["message"]
            self.model = str(msg.get("model") or self.model)
            if isinstance(msg.get("usage"), dict):
                self.usage = dict(msg["usage"])
        elif kind == "message_delta":
            delta = ev.get("delta") if isinstance(ev.get("delta"), dict) else {}
            if delta.get("stop_reason"):
                self.stop = str(delta["stop_reason"])
            if isinstance(ev.get("usage"), dict):
                # Cumulative: what it reports replaces what message_start did.
                self.usage = {**(self.usage or {}),
                              **{k: v for k, v in ev["usage"].items() if v is not None}}
                self.final = True
        elif kind == "message_stop":
            self.ended = True

    # A Responses API event: the terminal events (completed, incomplete, failed) end it
    # and carry the response and its usage.
    def _responses(self, ev: dict) -> None:
        r = ev.get("response")
        if not isinstance(r, dict):
            return
        self.model = str(r.get("model") or self.model)
        if ev.get("type") in ("response.completed", "response.incomplete", "response.failed"):
            # Each a documented end: ``incomplete`` and ``failed`` say so
            # themselves, and the client reads them as such.
            self.ended = True
            self.response = r
            if isinstance(r.get("usage"), dict) and r["usage"]:
                self.usage, self.final = dict(r["usage"]), True

    # What the stream said, shaped as the unstreamed answer, with no ``usage`` unless
    # the stream's final usage arrived.
    def answer(self) -> dict:
        usage = {"usage": self.usage} if self.final and self.usage else {}
        if self.protocol == ANTHROPIC:
            return {"type": "message", "model": self.model, "stop_reason": self.stop or None,
                    **usage}
        if self.protocol == OPENAI_RESPONSES:
            base = {k: v for k, v in (self.response or {}).items() if k != "usage"}
            return {**base, "model": base.get("model") or self.model, **usage}
        return {"object": "chat.completion", "model": self.model,
                "choices": [{"index": 0, "finish_reason": self.stop or None}], **usage}


# The server-sent error event that ends a stream which is not a whole answer, in the
# shape the protocol's client libraries raise on: Anthropic's ``error`` event; for
# Chat Completions and Responses an event whose data carries an ``error`` object.
def stream_error(protocol: str, message: str, code: str) -> bytes:
    p = protocol_of(protocol)
    if p == ANTHROPIC:
        body: dict = {"type": "error", "error": {"type": "api_error", "message": message}}
        return f"event: error\ndata: {json.dumps(body)}\n\n".encode()
    err = {"message": message, "type": "stream_interrupted", "code": code}
    if p == OPENAI_RESPONSES:
        body = {"type": "error", "code": code, "message": message, "param": None, "error": err}
        return f"event: error\ndata: {json.dumps(body)}\n\n".encode()
    return f"data: {json.dumps({'error': err})}\n\n".encode()


# Where the first complete server-sent event in ``buf`` ends (after its blank line),
# or None while it is incomplete.
def _event_end(buf: bytes) -> int | None:
    ends = [i + len(sep) for sep in (b"\n\n", b"\r\n\r\n", b"\r\r")
            if (i := buf.find(sep)) >= 0]
    return min(ends) if ends else None


# The provider's own error text (at most 500 characters), for classification; "" for
# a body that is not an object.
def error_message(body: Any) -> str:
    if isinstance(body, dict):
        e = body.get("error")
        if isinstance(e, dict):
            return str(e.get("message") or e.get("type") or "")[:500]
        if isinstance(e, str):
            return e[:500]
        return str(body.get("message") or "")[:500]
    return ""
