# harness/providers/wire.py
# Purpose: Reads and writes the wire protocols the proxy forwards: usage, output-limit stops, output-limit fields, SSE streams.
# Used by: adapters.codex_adapter.runner, adapters.goose_adapter.runner,
#   adapters.gpt_researcher_adapter.runner, adapters.hermes_agent_adapter.runner,
#   adapters.mini_swe_agent_adapter.runner, adapters.opencode_adapter.runner and 16 other modules.
# Where an answer reports its usage, how it says it stopped at its output limit, and
# which field a request's output limit is written in. Keyed by protocol, not by
# provider: Kimi's OpenAI-compatible endpoints answer in the Chat Completions shape
# and are read by the same code as OpenAI's. A leaf module (no harness imports but the
# package's version and the Rust library), so the price module and the proxy can both use
# it. The reading and writing is Rust: harness/platform/shared/native/src/providers/wire.rs.

from __future__ import annotations

from dataclasses import dataclass
from typing import Any

from harness import VERSION_LABEL
from harness.platform import native

_RULES = native.part("wire")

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
    return _RULES.protocol_of(provider_or_protocol)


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
    got = _RULES.usage(protocol, body)
    return None if got is None else Counts(*got)


# Total tokens of an answer, cached prompt tokens included, the same meaning for every
# protocol (Anthropic reports cache tokens beside ``input_tokens``); 0 when unknown.
def total_tokens(body: Any) -> int:
    return _RULES.total_tokens(body)


# Whether an answer stopped at its output limit (``max_tokens``, ``max_output_tokens``
# or a ``length`` finish).
def truncated(protocol: str, body: Any) -> bool:
    return _RULES.truncated(protocol, body)


# Returns: How an answer says the model declined to answer (its safety rules), or "": Anthropic's
#   ``stop_reason`` "refusal"; a Chat Completions ``finish_reason`` "content_filter" or Z.ai's
#   "sensitive", or a ``message.refusal``; a Responses answer's ``refusal`` content part or an
#   ``incomplete_details.reason`` of "content_filter". A whole answer or a stream's tally
#   (StreamTally.answer) alike. Read by Haskap's proxy for the run's record
#   (harness.host.refusals); nothing about the answer is changed.
def refusal(protocol: str, body: Any) -> str:
    return _RULES.refusal(protocol, body)


# Writes a request's output limit in the field its protocol enforces (Anthropic
# ``max_tokens``; Responses ``max_output_tokens``; Chat ``max_completion_tokens``,
# removing ``max_tokens``), so the request cannot emit more than was reserved.
# Side effects: Changes ``doc`` in place.
def set_output_limit(protocol: str, doc: dict, limit: int) -> None:
    _RULES.set_output_limit(protocol, doc, limit)


# The model an answer says produced it, or "" where the provider reports none.
def answered_model(body: Any) -> str:
    return _RULES.answered_model(body)


# ``finish_reason`` values a Chat Completions answer can end with besides stop,
# tool_calls and length, which mean the answer is not complete: Z.ai's
# ``network_error``, ``model_context_window_exceeded`` and ``sensitive``. A client
# library may read any of them as a normal stop and take half an answer for the
# whole one, so the proxy ends such a stream with an error instead of passing the
# chunk on.
ABNORMAL_FINISH = frozenset({"network_error", "model_context_window_exceeded", "sensitive"})


# Whether a request asks for its answer as server-sent events in a streamed protocol.
def asks_for_stream(protocol: str, doc: Any) -> bool:
    return _RULES.asks_for_stream(protocol, doc)


# Makes a streamed Chat Completions request report its usage in its last chunk
# (``stream_options.include_usage``, which OpenAI and Kimi send only when asked).
# The other protocols report usage in a stream without being asked.
# Returns: Whether the request was changed (in place).
def ask_for_stream_usage(protocol: str, doc: dict) -> bool:
    return _RULES.ask_for_stream_usage(protocol, doc)


# An answer read as it streams past, one server-sent event at a time. ``feed``
# returns complete events byte for byte as received (a partial one is held) and reads
# each for the model, the usage and how the answer stopped; ``answer()`` gives those
# in the unstreamed shape, so ``usage``, ``truncated``, ``total_tokens`` and
# ``answered_model`` read a stream as a whole answer. Usage arrives in the last chunk
# (Chat Completions, when asked), in ``message_start`` and ``message_delta``
# (Anthropic, the latter cumulative), or in the terminal ``response.*`` event
# (Responses); it is final only once that last report arrived.
#
# Read from it: ``protocol``, ``model``, ``usage``, ``final`` (the usage that closes the
# answer has arrived), ``stop`` (finish_reason / stop_reason), ``response``, ``error`` (an
# error event in the stream), ``events``; ``ended``: the protocol's documented end of an
# answer arrived (Anthropic ``message_stop``; a Chat Completions ``finish_reason``; a
# Responses API terminal event). A stream that ends without it was cut off, or ended by
# something the protocol does not document, and is not known to be the whole answer, however
# complete what came looks. ``garbled``: a ``data:`` line that is not JSON (nor ``[DONE]``)
# arrived: nothing after it can be relied on (a client library may drop all of it).
# ``complete()``: it ended, with nothing unreadable and no error event before it. ``rest()``
# gives what is left when the stream ends: a cut-off event, as it is.
StreamTally = _RULES.StreamTally


# The server-sent error event that ends a stream which is not a whole answer, in the
# shape the protocol's client libraries raise on: Anthropic's ``error`` event; for
# Chat Completions and Responses an event whose data carries an ``error`` object.
def stream_error(protocol: str, message: str, code: str) -> bytes:
    return _RULES.stream_error(protocol, message, code)


# The provider's own error text (at most 500 characters), for classification; "" for
# a body that is not an object.
def error_message(body: Any) -> str:
    return _RULES.error_message(body)
