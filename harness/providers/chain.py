# harness/providers/chain.py
# Purpose: The connection side of a call: which connections are usable now (routes_now,
#   snapshot), whether a route is a subscription or an API key (kind_of), and
#   the failure of a connection the person turned off or disconnected.
# Used by: harness.host.cli (the connections a host run starts with), harness.runtime.proxy
#   (a turned-off connection's failure), harness.providers.search.helper_search.
# An entry is a model and the connection that pays for it (route: an adapter id in
# harness.providers): claude-code is the Claude subscription and anthropic the Anthropic API
# for the same anthropic/... model, so the route says what a call costs. This module holds no
# connection and makes no request. Usable connections are read from local records, never
# asked of a provider.

from __future__ import annotations

import os

from harness.subscription import classify

UNAVAILABLE, LIMIT = "unavailable", "limit"

# The code of a call Haskap itself stopped because the person turned its
# connection off while it ran (``switched_off``): the connection, never the task.
TURNED_OFF = "haskap_turned_off"
# The same for a connection the person disconnected (or signed out of).
DISCONNECTED = "haskap_disconnected"


# ------------------------------------------------------------------ the chains


# Returns "api" (billed per token), "subscription" (a plan) or "unknown" for a route.
def kind_of(route: str) -> str:
    from harness import providers

    a = providers.adapter(route)
    if a is None:
        return "unknown"
    return "subscription" if a.route == providers.SUBSCRIPTION else "api"


# ------------------------------------------------------------------ failures


# ------------------------------------------------------------------ connections


# Returns the connections as they are now, without any secret: {route: {connected, permitted,
# state, reason, switch, offered, limit, model_limits, refused_modes}}. Read before a host run
# starts (harness.host.cli.plan_refusals).
def snapshot(route_ids=None) -> dict[str, dict]:
    from harness.providers import accounts

    out = {}
    for rid, r in accounts.routes().items():
        if route_ids is not None and rid not in route_ids:
            continue
        out[rid] = {"connected": r.connected, "permitted": r.permitted, "state": r.state,
                    "reason": r.reason, "switch": r.on,
                    "offered": sorted(r.offered) if r.offered is not None else None,
                    # The recorded usage limit as the one rule reads it
                    # (``accounts.limit_state``).
                    **({"limit": r.limit} if r.limit else {}),
                    # An API key's refusals of single models (``api_limits``).
                    **({"model_limits": r.model_limits} if r.model_limits else {}),
                    # The ways of running it its provider does not allow
                    # (``route_policy``: read here, where the policy is).
                    **({"refused_modes": r.refused_modes} if r.refused_modes else {})}
    return out


# Tells whether this process runs inside a run's sandbox (the sandbox marker variable).
def _sandboxed() -> bool:
    from harness.runtime.sandbox import MARKER

    return bool(os.environ.get(MARKER))


# Returns the connections as accounts.Route rows as they are now, from the local records. A
# sandboxed process cannot read them: there every connection is taken as connected, permitted
# and ready, and where each request leaves the switch is read (harness.runtime.switchgate
# refuses every request of a sandboxed process). A request already sent is not recalled.
def routes_now() -> dict:
    from harness import providers
    from harness.providers import accounts

    if not _sandboxed():
        return accounts.routes()
    return {rid: accounts.Route(a, True, True, "ready") for rid, a in providers.registry().items()}


# Returns the failure a call stopped for a turned-off (or disconnected) connection ends on:
# REFUSED with HTTP 403 and code TURNED_OFF or DISCONNECTED, which cause_of reads as
# unavailable, so the chain moves to its next eligible entry or pauses when none is left.
def turned_off_failure(route: str, *, disconnected: bool = False) -> classify.Failure:
    if disconnected:
        return classify.Failure(classify.REFUSED, f"{_connection_name(route)} was disconnected "
                                "in Model providers", 403, DISCONNECTED)
    return classify.Failure(classify.REFUSED, f"{_connection_name(route)} was turned off in "
                            "Model providers", 403, TURNED_OFF)


# Returns turned_off_failure for the route as it is now: disconnected, or turned off
# (also when its state cannot be read).
def stopped_failure(route: str) -> classify.Failure:
    from harness.runtime import switchgate

    try:
        state = switchgate.state_of(route)
    except switchgate.Unknown:
        state = switchgate.OFF
    return turned_off_failure(route, disconnected=state == switchgate.DISCONNECTED)


# Returns a connection's display name as the Troubleshooting report uses it, else its
# adapter's name, else the route id.
def _connection_name(route: str) -> str:
    from harness import providers

    try:
        from harness.ui import troubleshooting as ts

        return ts.connection_of(route)
    except Exception:  # noqa: BLE001 - a label
        a = providers.adapter(route)
        return a.name if a is not None else route
