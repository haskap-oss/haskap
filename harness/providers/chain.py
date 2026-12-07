# harness/providers/chain.py
# Purpose: The connection side of a call: which connections are usable now (routes_now,
#   snapshot, with_refusals), whether a route is a subscription or an API key (kind_of), and
#   the failure of a connection the person turned off or disconnected.
# Used by: harness.host.cli (the connections a host run starts with), harness.runtime.proxy
#   (a turned-off connection's failure), harness.subscription.broker,
#   harness.providers.search.helper_search.
# An entry is a model and the connection that pays for it (route: an adapter id in
# harness.providers): claude-code is the Claude subscription and anthropic the Anthropic API
# for the same anthropic/... model, so the route says what a call costs. This module holds no
# connection and makes no request. Usable connections are read from local records, never
# asked of a provider; a sandboxed process reads them through its supervisor.

from __future__ import annotations

import json
import os
import time

from harness.subscription import classify

CHAIN_ROUTES_ENV = "HASKAP_CHAIN_ROUTES"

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


# Returns the connections as they are now, without any secret, for a run that cannot read
# them itself: {route: {connected, permitted, state, reason, switch, offered, limit,
# model_limits, refused_modes}}. Read by the supervisor.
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
                    # (``accounts.limit_state``), so a run that cannot read the
                    # records judges a limit exactly as every page does.
                    **({"limit": r.limit} if r.limit else {}),
                    # An API key's refusals of single models (``api_limits``).
                    **({"model_limits": r.model_limits} if r.model_limits else {}),
                    # The ways of running it its provider does not allow
                    # (``route_policy``: read here, where the policy is).
                    **({"refused_modes": r.refused_modes} if r.refused_modes else {})}
    return out


# Marks in snap each connection that could not run when the run started as unusable, with
# why ("not_installed" when the reason mentions install, else "expired"); a connection
# already restricted by policy keeps its own reason.
# Returns: snap, changed in place.
def with_refusals(snap: dict[str, dict], refusals: dict[str, str]) -> dict[str, dict]:
    for route, why in (refusals or {}).items():
        if (snap.get(route) or {}).get("state") == "restricted":
            continue        # its own reason stands (harness.providers.route_policy)
        row = dict(snap.get(route) or {"connected": True, "permitted": True, "offered": None})
        row.update(state="not_installed" if "install" in why else "expired", reason=why)
        snap[route] = row
    return snap


# Tells whether this process runs inside a run's sandbox (the sandbox marker variable).
def _sandboxed() -> bool:
    from harness.runtime.sandbox import MARKER

    return bool(os.environ.get(MARKER))


LIVE_SECONDS = 2.0
_live: tuple[float, str, dict] | None = None


# Builds accounts.Route rows from a supervisor's snapshot. A route the snapshot does not
# mention is taken as connected, permitted and ready.
def _from_snapshot(snap: dict | None) -> dict:
    from harness import providers
    from harness.providers import accounts

    out = {}
    for rid, a in providers.registry().items():
        s = (snap or {}).get(rid)
        if s is None:
            out[rid] = accounts.Route(a, True, True, "ready")
            continue
        offered = s.get("offered")
        out[rid] = accounts.Route(
            a, bool(s.get("connected")), bool(s.get("permitted")), str(s.get("state") or "ready"),
            str(s.get("reason") or ""), frozenset(offered) if offered is not None else None,
            limit=s.get("limit") if isinstance(s.get("limit"), dict) else None,
            model_limits=(s.get("model_limits") if isinstance(s.get("model_limits"), dict)
                          else None),
            switch=s.get("switch") is not False,
            refused_modes=(s.get("refused_modes") if isinstance(s.get("refused_modes"), dict)
                           else None))
    return out


# Returns the connections as accounts.Route rows as they are now: the local records outside
# a sandbox when CHAIN_ROUTES_ENV is unset; otherwise what the supervisor reports through
# the broker (cached at most LIVE_SECONDS), else the snapshot the run started with
# (CHAIN_ROUTES_ENV), else every route usable. Switches turned off are always applied live
# (_fresh_switches). This is the check before a chain's next entry; where each request
# leaves, the switch is read again (harness.runtime.switchgate) and a disconnected route's
# key is dropped from the egress proxy. A request already sent is not recalled.
def routes_now() -> dict:
    global _live
    from harness.providers import accounts

    if not _sandboxed() and not os.environ.get(CHAIN_ROUTES_ENV):
        return accounts.routes()
    now = time.monotonic()
    where = os.environ.get("HASKAP_PLAN_SOCKET", "")
    if _live is not None and now - _live[0] < LIVE_SECONDS and _live[1] == where:
        return _fresh_switches(_from_snapshot(_live[2]))
    from harness.subscription import broker

    live = broker.remote_routes()
    if live is not None:
        _live = (now, where, live)
        return _fresh_switches(_from_snapshot(live))
    raw = os.environ.get(CHAIN_ROUTES_ENV)
    snap: dict | None = None
    if raw:
        try:
            snap = json.loads(raw)
        except ValueError:
            snap = None
    return _fresh_switches(_from_snapshot(snap))


# Marks off every connection the person has switched off or disconnected now, read from
# the supervisor at this moment (never a copy). A connection turned on again since stays as
# the copy says until the copy is renewed.
# Returns: a copy of rows with those changes.
def _fresh_switches(rows: dict) -> dict:
    from harness.providers import accounts
    from harness.runtime import switchgate

    now = switchgate.states()
    if not now:
        return rows
    out = dict(rows)
    for rid, state in now.items():
        r = out.get(rid)
        if r is None:
            continue
        if state == switchgate.DISCONNECTED and not r.disconnected:
            out[rid] = accounts._gone(r.adapter)
        elif state == switchgate.OFF and r.on:
            out[rid] = accounts._off(r.adapter, r.offered)
    return out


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
