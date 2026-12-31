# harness/providers/translation.py
# Purpose: How Haskap's model proxy carries an entry's client protocol to a provider on a
#   proxied connection (an API key, OpenRouter, a local model's server): as it is, when the
#   provider speaks it, or translated, when it does not. The one place that says which
#   client works on which provider, so every entry works on every provider of every
#   connection it takes: the entry's own client runs unchanged, and Haskap's side wraps it.
# Used by: harness.runtime.proxy (runtime/proxy_request.rs: which translation a request takes),
#   adapters/_shared/model_env.translated, adapters/_shared/host_agents.choose,
#   adapters/codex_adapter, tests/entries/test_contract.py (every provider reached).
#
# The translations, each read whole and answered whole or streamed in the client's protocol:
# * Chat Completions on a provider that speaks only Anthropic Messages (an OpenAI-compatible
#   client on an Anthropic key): sent as Messages (harness.providers.chat_messages).
# * Anthropic Messages or the Responses API on a provider that speaks Chat Completions (Claude
#   Code or Codex on the GLM API, the Kimi Platform, the Qwen API, Gemini, OpenRouter, a local
#   model; Claude Code on an OpenAI key): read into one neutral form and sent as Chat
#   Completions (harness.entries.rehost: parse, to_chat, from_chat, encode).
# * The Responses API on a provider that speaks only Messages (Codex on an Anthropic key): the
#   same neutral form, its Chat Completions request then sent as Messages (both of the above).
# * Google's Gemini API (Gemini CLI) on any provider but Gemini: the same neutral form, sent as
#   Chat Completions (or then as Messages); on a Gemini API key it is Gemini's own route.

from __future__ import annotations

from harness.providers import wire

# How a request reaches its provider: as it is, as Chat Completions, or as Messages.
DIRECT, VIA_CHAT, VIA_MESSAGES = "direct", "chat", "messages"
CHAT_PATH, MESSAGES_PATH, RESPONSES_PATH = "/chat/completions", "/v1/messages", "/responses"
# The proxy path each entry client protocol (manifest models.protocol) sends to.
# A Gemini client's path (its model is in the real one: /v1beta/models/<model>:<method>);
# Gemini's own API serves it, every other provider translated.
GEMINI_PATH = "/v1beta/models/gemini:generateContent"
CLIENT_PATHS = {"openai-chat": CHAT_PATH, "anthropic-messages": MESSAGES_PATH,
                "openai-responses": RESPONSES_PATH, "gemini": GEMINI_PATH}


# Returns: How a request a client sends to ``path`` reaches provider adapter ``a``: DIRECT
#   (the provider speaks it), VIA_CHAT or VIA_MESSAGES (translated), or "" when it cannot.
def way(a, path: str) -> str:
    if a is None:
        return ""
    from harness.entries import rehost

    gemini = rehost.protocol_of(path) == rehost.GEMINI
    if gemini and a.id == "gemini":
        # Gemini's own API (harness.runtime.gemini), on the Gemini API key.
        return DIRECT
    if not gemini and a.protocol_for(path):
        return DIRECT
    chat = a.protocol_for(CHAT_PATH) == wire.OPENAI_CHAT
    messages = a.protocol_for(MESSAGES_PATH) == wire.ANTHROPIC
    if path == CHAT_PATH:
        return VIA_MESSAGES if messages else ""
    if gemini or path in (MESSAGES_PATH, RESPONSES_PATH):
        # Chat Completions first: one translation, not two.
        return VIA_CHAT if chat else VIA_MESSAGES if messages else ""
    return ""


# Returns: Whether a request to ``path`` reaches ``a`` only translated.
def translated(a, path: str) -> bool:
    return way(a, path) in (VIA_CHAT, VIA_MESSAGES)


# Returns: How a client speaking entry protocol ``protocol`` reaches ``a`` (way()); LiteLLM
#   speaks each provider's own protocol, and an entry with no model client needs none (DIRECT).
def way_for(a, protocol: str) -> str:
    if protocol in ("litellm", "none", "", None):
        return DIRECT if a is not None or protocol in ("none", "", None) else ""
    path = CLIENT_PATHS.get(protocol)
    return way(a, path) if path else ""
