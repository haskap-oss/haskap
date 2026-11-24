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


# Returns: Whether Haskap's proxy translates ``ctx``'s requests: its connection is one the
#   entry reaches through the proxy, and the provider does not speak the entry's client
#   protocol (Claude Code's Messages on an OpenAI key or the GLM API; Codex's Responses on an
#   Anthropic key or the Kimi Platform). The proxy then reads each request in the client's own
#   protocol, sends it in one the provider speaks and answers in the client's
#   (harness.providers.translation), so the client runs unchanged. Its side requests (titles,
#   summaries) then name the run's own model, not one of its maker's that provider lacks.
def translated(ctx: RunContext) -> bool:
    from harness import providers
    from harness.providers import translation

    m = ctx.entry.manifest
    if m.models.connections.get(ctx.connection) != "proxy":
        return False
    path = translation.CLIENT_PATHS.get(m.models.protocol)
    return bool(path and translation.translated(providers.adapter_of(ctx.model), path))


# Returns: The context window, in tokens, of ``ctx``'s model as Haskap knows it (0 when it does
#   not): a local model's as its server is run with or reports (local_models.context), any
#   other's from the model catalogue (harness.catalog.capabilities, ``context``). A client
#   that does not know the model (Claude Code on a model not Anthropic's, Codex on one not
#   OpenAI's) is told it, so it compacts its conversation before the provider refuses it.
def context_window(ctx: RunContext) -> int:
    route, _, bare = ctx.model.partition("/")
    try:
        if route == "local":
            from harness.providers import local_models

            return int(local_models.context(bare))
        from harness.catalog import capabilities

        n = (capabilities.models().get(ctx.model) or {}).get("context")
    except Exception:  # noqa: BLE001 - an unreadable catalogue or server: not known
        return 0
    return n if isinstance(n, int) and n > 0 else 0


# Returns: How many seconds a client should wait for one answer of ``ctx``'s model: as long as
#   Haskap's proxy waits for its provider (Adapter.answer_timeout: an hour for a local server,
#   which writes a whole answer on a computer's CPU before it sends any; five minutes for a
#   hosted API), so a client's own shorter wait (PaperQA's 60 seconds) does not end a request
#   the provider is still answering.
def answer_timeout(ctx: RunContext) -> float:
    from harness import providers

    a = providers.adapter_of(ctx.model)
    return float(a.answer_timeout) if a is not None else 300.0
