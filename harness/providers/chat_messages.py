# harness/providers/chat_messages.py
# Purpose: Chat Completions to Anthropic Messages and back, for an entry whose model client
#   speaks only Chat Completions (an OpenAI-compatible client, LiteLLM's OpenAI route) run on
#   an Anthropic API key: Haskap's proxy reads its request as Chat Completions, sends it to
#   Anthropic as a Messages request on the proxy's ordinary path (so it is reserved, limited,
#   metered and recorded as any Anthropic request is, from Anthropic's own answer), and gives
#   the client Anthropic's answer, whole or streamed, its tool calls and its errors as Chat
#   Completions. Nothing in the entry changes; only the protocol on Haskap's side of the wire.
#   The translation is Rust: harness/platform/shared/native/src/providers/chat_messages.rs.
# Used by: harness.runtime.proxy (in Rust: runtime/proxy_request.rs), tests/providers/test_chat_to_messages.py.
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

from harness.platform import native

_RULES = native.part("chat_messages")

# The output limit a request that names none is given (the proxy then lowers it to what its
# bounds and reservation cover, as for any Anthropic request).
DEFAULT_MAX_TOKENS = 16000

# What a request asks for that Messages cannot give (a ValueError): a 400 for the client.
TranslationError = _RULES.TranslationError
# A Messages stream read one server-sent event at a time (event(raw)) and given as Chat Completions
# chunks; with ``include_usage``, its usage in a last chunk of its own.
Stream = _RULES.Stream


# Returns: The Anthropic Messages request for Chat Completions request ``doc``.
# Errors: TranslationError for what Messages cannot do.
def request(doc: dict) -> dict:
    return _RULES.request(doc, DEFAULT_MAX_TOKENS)


# Returns: The Chat Completions usage of Anthropic usage ``u`` (prompt tokens counting the
#   cache's reads and writes, as Chat Completions counts cached tokens in the prompt).
def usage(u) -> dict:
    return _RULES.usage(u)


# Returns: The Chat Completions answer of a whole Messages answer ``msg``.
def answer(msg: dict) -> dict:
    return _RULES.answer(msg)


# Returns: The OpenAI-shaped error body of a Messages error ``out`` (any body: one that is not
#   Anthropic's error shape keeps its message).
def error(status: int, out: bytes) -> bytes:
    return _RULES.error(status, out)


# Returns: (the prompt's tokens, the model's window) when error body ``out`` says the prompt is
#   longer than the model's context window (either 0 when it does not say), else None.
def too_long(out: bytes) -> tuple[int, int] | None:
    return _RULES.too_long(out)


# Returns: Error body ``out`` of a provider that speaks Chat Completions (any body) as the error
#   Anthropic answers with, for a Messages client.
def messages_error(status: int, out: bytes) -> bytes:
    return _RULES.messages_error(status, out)


# Returns: Error body ``out`` (OpenAI's shape, or Anthropic's: error) for a Responses client: as
#   it was, with code context_length_exceeded when it says the prompt is longer than the model's window.
def responses_error(status: int, out: bytes) -> bytes:
    return _RULES.responses_error(status, out)
