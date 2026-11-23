# adapters/_shared/model_env.py
# Purpose: The environment variables that point an entry's model client at Haskap's
#   proxy, from inside its jail: the base URL is the in-jail forwarder's loopback port,
#   the "API key" is the run's grant token (never a provider's key), and the model is the
#   one the run was given. One function per client protocol, so every adapter wires its
#   client the same way.
# Used by: adapters/<id>_adapter/runner.py.
#
# The proxy serves Anthropic Messages at /v1/messages and OpenAI Chat Completions and
# Responses at /chat/completions and /responses (harness.runtime.proxy.ROUTES), so a
# client is given the bare base URL: the Anthropic SDK adds /v1/messages itself, the
# OpenAI SDK and LiteLLM's OpenAI route add /chat/completions or /responses.

from __future__ import annotations

from harness.entries.contract import RunContext


# Returns: The proxy's base URL inside the jail.
def base_url(ctx: RunContext) -> str:
    return f"http://127.0.0.1:{ctx.proxy_port}"


# Returns: The variables the manifest's ``models.env`` names, set for ``ctx``: its base
#   URL variable to the proxy, its key variable to the grant token, its model variable
#   to the run's model. Variables the manifest does not name are not set.
def for_manifest(ctx: RunContext, model: str | None = None) -> dict[str, str]:
    names = ctx.entry.manifest.models.env
    out: dict[str, str] = {}
    if names.base_url:
        out[names.base_url] = base_url(ctx)
    if names.key:
        out[names.key] = ctx.proxy_token
    if names.model:
        out[names.model] = model if model is not None else ctx.model
    return out


# Returns: The model name a LiteLLM-based client is given for ``ctx.model`` on the proxy:
#   its OpenAI-compatible route ("openai/<model>") for chat-completions providers, or
#   "anthropic/<model>" for Anthropic. ``protocol`` is the provider's wire protocol.
def litellm_model(ctx: RunContext, protocol: str) -> str:
    bare = ctx.model.split("/", 1)[1] if "/" in ctx.model else ctx.model
    return ("anthropic/" if protocol == "anthropic_messages" else "openai/") + bare


# Returns: Whether ``ctx``'s connection is an API key whose provider speaks only Chat
#   Completions (the Kimi Platform, the Qwen API, the GLM API): Haskap's proxy then reads a
#   Messages or Responses client's requests in their own protocol and sends them as Chat
#   Completions (harness.runtime.proxy, harness.entries.rehost), so Claude Code and Codex run
#   there too.
def translated(ctx: RunContext, path: str) -> bool:
    """Whether Haskap's proxy translates a client's ``path`` requests (/responses, /v1/messages,
    /chat/completions) for ``ctx``'s key: on an API key whose provider does not speak that
    protocol but speaks Chat Completions or Anthropic Messages, which the proxy translates to
    (harness.runtime.proxy: crossed, bridged). Every key's provider speaks one of the two, so
    each entry that takes an API key runs on any provider's key."""
    from harness import providers

    if ctx.connection != "api_key":
        return False
    a = providers.adapter_of(ctx.model)
    return bool(a is not None and not a.protocol_for(path)
                and (a.protocol_for("/chat/completions") or a.protocol_for("/v1/messages")))


def chat_only(ctx: RunContext) -> bool:
    from harness import providers

    if ctx.connection != "api_key":
        return False
    a = providers.adapter_of(ctx.model)
    return bool(a is not None and a.protocol_for("/chat/completions")
                and not a.protocol_for("/v1/messages") and not a.protocol_for("/responses"))
