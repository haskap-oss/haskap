# harness/host/step_model.py
# Purpose: Whether a step's entry can use a model (every pairing its manifest declares native,
#   proxy or rehost: the proxy translates Responses, Messages and Chat Completions into what the
#   provider speaks), and, only for a pairing its manifest marks unsupported, the run's other
#   model (or another connected one) that it can, so such a step runs instead of failing. A
#   person with one connection runs every entry that declares it, on that connection.
# Used by: harness.host.graph._run_entry (a step with no model of its own).
#
# How an entry reaches a model is its manifest's models.connections (harness.entries.manifest):
# "native" and "rehost" are the plan's own client or Haskap standing in for it, which serve any
# protocol; "proxy" sends the entry's own protocol (models.protocol) to the provider through
# Haskap's proxy, so the provider must speak it, unless it speaks only Chat Completions (the
# proxy translates those: adapters/_shared/model_env.chat_only); "unsupported" (or no route
# for that connection) cannot.

from __future__ import annotations

# The provider paths that serve each entry protocol (harness.providers.PROTOCOL_PATHS).
_PATH = {"openai-responses": "/responses", "anthropic-messages": "/v1/messages",
         "openai-chat": "/chat/completions"}


# Returns: Whether an entry with manifest ``m`` can run on ``model`` ("route/model").
def speaks(m, model: str) -> bool:
    from harness import providers
    from harness.entries import support

    models = getattr(m, "models", None)
    protocol = getattr(models, "protocol", "none")
    if models is None or protocol == "none" or not model or "/" not in model:
        return True
    how = (getattr(models, "connections", None) or {}).get(
        support.connection_of(model.split("/", 1)[0]))
    if how in ("native", "rehost"):
        return True
    if how != "proxy":
        return False
    path = _PATH.get(protocol)
    if path is None:        # litellm: any provider
        return True
    a = providers.adapter_of(model)
    if a is None:
        return False
    if a.protocol_for(path):
        return True
    # Haskap's proxy translates the entry's requests to the Chat Completions or Messages the
    # provider speaks (harness.runtime.proxy: crossed, bridged).
    return bool(a.protocol_for("/chat/completions") or a.protocol_for("/v1/messages"))


# Returns: The first of ``pool``, then the connected models (harness.haskap_agents.hosting),
#   that an entry with manifest ``m`` can run on, or "" when none can.
def alternative(m, pool=(), connected=None) -> str:
    if connected is None:
        try:
            from harness.haskap_agents import hosting

            connected = hosting.connected_refs()
        except Exception:  # noqa: BLE001 - connections that cannot be read: none known
            connected = []
    live = set(connected)
    for ref in dict.fromkeys(x for x in [*pool, *connected] if x and "/" in x):
        # A pool model (the run's second one) may have been disconnected since the run began.
        if ref not in live and not _route_available(ref.split("/", 1)[0]):
            continue
        if speaks(m, ref):
            return ref
    return ""


# Returns: Whether the connection ``route`` is connected now (False when that cannot be read).
def _route_available(route: str) -> bool:
    try:
        from harness.providers import accounts, availability

        r = accounts.routes().get(route)
        return r is not None and bool(availability.connection_status(r).get("available"))
    except Exception:  # noqa: BLE001 - unreadable: not known to be connected
        return False
