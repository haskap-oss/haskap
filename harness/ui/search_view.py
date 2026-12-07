# harness/ui/search_view.py
# Purpose: Describes web search routes and their billing in the pages' words.
# Used by: harness.ui.search_settings_view, harness.ui.server.
#
# Web search as the pages show it: one view of harness.providers.search.routes, so a route
# says the same thing on Model providers and Settings: its name, whether it can be chosen now
# (and why not), and one short line on what it is billed to. Nothing here sends a request,
# reads a credential or starts a search: it reads the connections' local records through
# routes. row: one search route with billing_line (and warning for the paid route). card: one
# Model providers card's search line.

from __future__ import annotations

from collections.abc import Mapping

from harness.providers.search import routes

# What pays for an included search, by connection: "Included in your <plan> usage."
PLAN = {routes.CHATGPT: "ChatGPT plan", routes.CLAUDE: "Claude subscription",
        routes.KIMI_CODE: "Kimi Code membership", routes.GLM_CODING: "GLM Coding Plan"}


# Returns text with whitespace collapsed, capitalised and ending in one full stop ("" stays "").
def _sentence(text: str) -> str:
    text = " ".join(str(text or "").split()).rstrip(".")
    return text[:1].upper() + text[1:] + "." if text else ""


# Returns one short line on what a search on route is billed to: that it is paid (counting
# against the run's API spending cap) for Kimi Platform, the
# key and its price for another API key, "" for a route with no search tool, else the plan it is included in (with
# the route's billing note unless note is false) or the route's own billing words.
def billing_line(route: routes.SearchRoute, *, note: bool = True) -> str:
    from harness.ui.words import tr

    if route.billing == routes.API:
        return tr("Paid: Kimi Platform API, counts against this run's API spending cap.") \
            if route.connection == routes.KIMI_PLATFORM else _sentence(route.billing_words)
    if not route.tool:
        return ""
    plan = PLAN.get(route.connection)
    if not plan:
        return _sentence(route.billing_words)
    # Kimi Code: what a search past the membership's limit may be charged to.
    return " ".join(x for x in (tr("Included in your {plan} usage.", plan=plan),
                                route.billing_note if note else "") if x)


# Returns a route's record (SearchRoute.view) with "billing_line", "reason_line" (when
# it is not available) and, for the paid API route, "warning".
def row(route: routes.SearchRoute) -> dict:
    out = {**route.view(), "billing_line": billing_line(route),
           "reason_line": _sentence(route.reason) if not route.available else ""}
    if route.connection == routes.KIMI_PLATFORM:
        out["warning"] = routes.PAID_WARNING
    return out


# Returns: What web search on API key ``connection`` costs and when it is used, in words.
def _paid_words(connection: str) -> str:
    from harness.providers.search import key_search
    from harness.ui.words import tr

    return tr("{search}, billed to this key, used only when no connected plan can search and "
              "Paid web search is on", search=key_search.words(connection))


# Describes web search on one connection's Model providers card.
# Returns: {"connection", "status", "billing", "selectable", "searches" (false: it has no web
#   search at all, the line saying why), "line", "limits" (how the
#   run's search limit is kept, routes.enforcement_rows), "check_again" (true only for
#   a refused route)}.
def card(connection: str, rts: Mapping | None = None) -> dict:
    from harness.ui.words import tr

    r = routes.route_for(connection, rts)
    # (without the billing note: the card's one Warning already says what use past the
    # plan may be charged to, harness.providers.connections.WARNINGS)
    bill = billing_line(r, note=False)
    bill = bill[:1].lower() + bill[1:]
    why = (r.reason or "").strip().rstrip(".")
    if not r.tool:
        line = tr("No web search: {why}.", why=why)
    elif r.billing == routes.API and r.status == routes.AVAILABLE:
        line = tr("Web search: {search}.", search=_paid_words(connection))
    elif r.available:
        line = tr("Web search: {billing}", billing=bill)
        if r.billing == routes.INCLUDED and not r.confirmed_at:
            # Offered by the runtime; whether the provider lets this sign-in
            # search is known only once a search goes through.
            line += " " + tr("Not yet confirmed for this sign-in.")
        # (No "Search limit" note: web search has no search limit, 2026-11-20.)
    elif r.status == routes.DISCONNECTED:
        line = (tr("Web search, once connected: {billing}", billing=bill)
                if r.billing == routes.INCLUDED else
                tr("Web search, once connected: {search}.", search=_paid_words(connection)))
    elif r.status == routes.DISABLED:
        line = tr("Web search: not used while this connection is turned off.")
    elif r.status == routes.REFUSED:
        line = tr("Web search is not available: {why}.", why=why) + (
            " " + tr("Check again sends one search.") if r.billing == routes.INCLUDED else "")
    else:
        line = tr("Web search is not available: {why}.", why=why)
    return {"connection": connection, "status": r.status, "billing": r.billing,
            "selectable": r.selectable, "searches": bool(r.tool), "line": line,
            # How the run's search limit is kept on it, by model
            # (``routes.ENFORCEMENT``): hard, hard while its hook answers, or
            # best effort (not used under Strict search limits).
            "limits": routes.enforcement_rows(connection),
            # Check again (``refusals.check_again``): only for a refused route.
            # (A key's is asked again once it is chosen again in Paid web search.)
            "check_again": r.status == routes.REFUSED and r.billing == routes.INCLUDED}
