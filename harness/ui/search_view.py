# harness/ui/search_view.py
# Purpose: Describes web search routes, billing and per-agent search resolution in the pages' words.
# Used by: harness.ui.server, harness.ui.search_settings_view, harness.workflow.v4.
#
# Web search as the pages show it: one view of harness.research.routes, so a route says
# the same thing on Model providers, Agent profiles, Haskap's team review, the
# Start page and a run's Activity: its name, whether it can be chosen now (and why not),
# and one short line on what it is billed to. Nothing here sends a request, reads a
# credential or starts a search: it reads the connections' local records through
# routes. Fetching a known URL and reading the repository are not search.
# route_rows: every search route with billing_line (and warning for the paid route).
# role: what an agent on one connection can do for search by itself; when it cannot,
# limitation names the adapter and the record's reason, and alternatives are the routes
# that could be selected instead. team: a team's selection, the route each searching
# agent gets (routes.resolve) and, when search is required and cannot run, blocked
# with Start's reason. card: one Model providers card's search line.

from __future__ import annotations

from collections.abc import Mapping

from harness.research import routes

# What pays for an included search, by connection: "Included in your <plan> usage."
PLAN = {routes.CHATGPT: "ChatGPT plan", routes.CLAUDE: "Claude subscription",
        routes.KIMI_CODE: "Kimi Code membership", routes.GLM_CODING: "GLM Coding Plan"}
# Haskap's adapter for a connection, by the name the Model providers page gives it.
ADAPTER = {routes.CHATGPT: "ChatGPT plan", routes.CLAUDE: "Claude subscription",
           routes.KIMI_CODE: "Kimi Code", routes.GLM_CODING: "GLM Coding Plan",
           routes.KIMI_PLATFORM: "Kimi Platform API", "openai": "OpenAI API",
           "anthropic": "Anthropic API", "glm": "GLM API", "openrouter": "OpenRouter API",
           "gemini": "Gemini API", "qwen": "Qwen API", "copilot": "GitHub Copilot",
           "local": "Local model"}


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


# Returns row() of every search route in routes.routes(rts) order (subscriptions first,
# the paid route last).
def route_rows(rts: Mapping | None = None) -> list[dict]:
    return [row(r) for r in routes.routes(rts).values()]


# Returns why an agent on connection does not search by itself: the adapter by name and
# the record's own reason (or that its paid search runs only when selected for a run).
def limitation(connection: str, own: routes.SearchRoute) -> str:
    from harness.ui.words import tr

    adapter = ADAPTER.get(connection, connection)
    if own.billing == routes.API and own.status == routes.AVAILABLE:
        if connection == routes.KIMI_PLATFORM:
            return tr("Haskap's {adapter} adapter does not search on its own: its search is paid "
                      "per search, and runs only when you select it for a run.", adapter=adapter)
        return tr("Haskap's {adapter} adapter does not search on its own: its search is paid "
                  "per search, and runs only when no connected plan can search and Paid web "
                  "search is on.", adapter=adapter)
    # (The record's own reason is English: one already naming Haskap's adapter is said as is.)
    why = own.reason.rstrip(".") if own.reason else ""
    if why.startswith("Haskap's"):
        return f"{why[:1].upper()}{why[1:]}."
    if not own.reason:
        why = tr("it has no search Haskap can use")
    return tr("Haskap's {adapter} adapter cannot search here: {why}.", adapter=adapter, why=why)


# Describes what an agent on connection can do for search by itself (routes.role_view).
# Inputs: rts defaults to the connections' records (accounts.routes()).
# Returns: {"connection", "adapter", "own" (a row), "searches_itself", "limitation" (""
#   when it searches itself), "alternatives" (rows that could be selected)}.
def role(connection: str, rts: Mapping | None = None) -> dict:
    if rts is None:
        from harness.providers import accounts

        rts = accounts.routes()
    rv = routes.role_view(connection, rts)
    own = routes.route_for(connection, rts)
    alts = [row(routes.route_for(a["connection"], rts)) for a in rv["alternatives"]]
    return {"connection": connection, "adapter": ADAPTER.get(connection, connection),
            "own": row(own), "searches_itself": rv["searches_itself"],
            "limitation": "" if rv["searches_itself"] else limitation(connection, own),
            "alternatives": alts}


# Returns the route an agent's chain begins on: the first entry whose connection is on,
# connected and ready, else the first entry's route ("" without entries).
def _starts_on(entries, rts: Mapping) -> str:
    for e in entries:
        r = rts.get(e.route)
        if r is not None and r.on and r.connected and not r.disconnected and r.state == "ready":
            return e.route
    return entries[0].route if entries else ""


# Returns the route an agent's searches take, in words for the run's Search connection
# box: the route chosen for this run, its own connection's, the saved fallback or
# Automatic with the route picked, or "no search route" when it gets none.
def route_words(res: routes.Resolution, sel: routes.Selection) -> str:
    from harness.ui.words import tr

    if res.route is None or not res.ok:
        return tr("no search route")
    if sel.connection:
        return res.route.name
    if res.via == routes.OWN:
        return tr("its own connection, {name}", name=res.route.name)
    if sel.default:
        return tr("your fallback → {name}", name=res.route.name)
    return tr("Automatic → {name}", name=res.route.name)


# Builds the Search connection box's "now" line from the same resolutions as the agent cards.
# Inputs: agents are team()'s agent entries; with a policy, only the agents it lets
#   search count.
# Returns: {"line", "routed" (true when every counted agent has a route), "billing" (the
#   billing line when they all share one route, else "")}.
def connection(agents: list[dict], policy: Mapping | None, rts: Mapping) -> dict:
    from harness.ui.words import tr

    may = {r["agent"] for r in (policy or {}).get("agents") or () if r.get("search")}
    rows = [a for a in agents if policy is None or a["agent"] in may]
    if not rows:
        return {"line": "", "routed": False, "billing": ""}
    words = list(dict.fromkeys(a["route_words"] for a in rows))
    if len(words) == 1:
        line = tr("{name}: {route}", name=rows[0]["name"], route=words[0]) if len(rows) == 1 \
            else tr("Each agent that may search: {route}", route=words[0])
    else:
        line = "; ".join(tr("{name}: {route}", name=a["name"], route=a["route_words"])
                         for a in rows)
    routed = all(a["resolution"]["ok"] for a in rows)
    shared = {(a["resolution"].get("route") or {}).get("id") for a in rows}
    bill = ""
    if routed and len(shared) == 1:
        r = rows[0]["resolution"]["route"]
        bill = billing_line(routes.route_for(r["id"], rts)) if r.get("id") else ""
    return {"line": line, "routed": routed, "billing": bill}


# Describes a team's search as its review and the Start page show it.
# Inputs: params are the team's run parameters; rts defaults to accounts.routes().
# Returns: {"selected", "default", "off", "required", "policy" (search_policy.view with
#   each agent's "permission" and a "summary"), "connection", "routes", "agents" (per
#   searching agent: connection, role, resolution, line, route_words), "paid",
#   "choices" (offered only when search is required and no agent gets a route),
#   "warning", "blocked" (Start's refusal when search is required, else "")}.
#   A team whose research agents cannot be listed is treated as having none.
def team(params: Mapping | None, rts: Mapping | None = None) -> dict:
    from harness.agents import chain
    from harness.research import run as research_run
    from harness.ui.words import tr

    if rts is None:
        from harness.providers import accounts

        rts = accounts.routes()
    params = dict(params or {})
    sel = routes.selection(params)
    rows = route_rows(rts)
    chains = chain.chains_of(params)
    try:
        # With search off for the run, the agents whose roles declare search
        # are still listed, so each can be said to be off.
        searching = research_run.research_agents(params, held=not sel.off)
    except Exception:  # noqa: BLE001 - a malformed team is said elsewhere
        searching = []
    # Paid search's one rule and the run's approved allowance, as Start reads them.
    from harness.research import search_policy

    approved = not search_policy.paid_refusal(params)
    cap = chain.approved_allowance(dict(params))
    agents = []
    for aid in searching:
        c = chains.get(aid)
        if c is None:
            continue
        conn = _starts_on(c.entries, rts)
        if sel.off:
            res = routes.Resolution(None, refusal=tr("web search is off for this run"))
        else:
            res = routes.resolve(conn, selected=sel.connection or None, paid_approved=approved,
                                 cap_usd=cap, rts=rts, default=sel.default or None)
        if res.route is not None and res.ok:
            line = tr("Searches through {name}.", name=res.route.name) + " " \
                + billing_line(res.route)
        elif res.route is None and sel.connection == routes.KIMI_PLATFORM and not sel.off \
                and routes.route_for(routes.KIMI_PLATFORM, rts).available:
            # Selected and connected; waiting only for the run's spending approval.
            paid = routes.route_for(routes.KIMI_PLATFORM, rts)
            line = tr("Searches through {name} once you set the run's API spending limit.",
                      name=paid.name)
        else:
            line = _sentence(res.refusal)
        agents.append({"agent": aid, "name": c.name, "connection": conn,
                       "role": role(conn, rts), "resolution": res.view(), "line": line,
                       "route_words": route_words(res, sel)})
    gets = [a for a in agents if a["resolution"]["ok"]
            or (sel.connection == routes.KIMI_PLATFORM and not sel.off
                and routes.route_for(routes.KIMI_PLATFORM, rts).available)]
    # The search connections that could serve the run now, offered as
    # choices when Start must wait (none is chosen for the person).
    choices = [row(r) for r in routes.alternatives(params, rts=rts)] \
        if sel.required and agents and not gets else []
    # Why a required search cannot run: Start's own answer, in the same words.
    blocked = _sentence(routes.start_refusal(params, rts=rts)) if sel.required else ""
    paid = sel.connection == routes.KIMI_PLATFORM and not sel.off
    # Who may search (harness.research.search_policy): the run level, each
    # agent's permission and why; a required search it rules out is said in
    # its own words before any route's.
    from harness.research import search_policy

    policy = search_policy.view(params, rts=rts)
    if policy:
        # The effective permission, in the words every page uses (search_permission).
        from harness.ui import search_permission

        for r in policy["agents"]:
            r["permission"] = search_permission.of(r)
        policy["summary"] = search_permission.summary(policy["agents"], mode=policy["mode"])
    return {"selected": sel.connection, "default": sel.default, "off": sel.off,
            "required": sel.required, "policy": policy,
            "connection": connection(agents, policy, rts),
            "routes": rows, "agents": agents, "paid": paid, "choices": choices,
            "warning": routes.PAID_WARNING if paid else "", "blocked": blocked}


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
