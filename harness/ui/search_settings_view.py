# harness/ui/search_settings_view.py
# Purpose: Builds and saves the Settings > Web search page data, each agent profile's Web search setting and a built-in profile's Network in commands.
# Used by: harness.ui.server.
#
# Settings > Web search and each agent profile's Web search setting, as the pages show
# them. GET /api/web-search (view) returns the global switch, the preferred fallback
# search connection (Automatic or a subscription's search, each with whether it can be
# chosen now), the search limit per run, Strict search limits, paid search, and every
# agent profile's setting (Auto, On, Off) with whether its role has web tools at all.
# POST /api/web-search saves the settings, POST /api/web-search/profile one profile's
# setting and POST /api/web-search/network a built-in profile's Network in commands, all
# through harness.runtime.search_settings. Nothing here sends a request to
# a provider or starts a search.

from __future__ import annotations

from harness.research import routes
from harness.runtime import search_settings


# Returns the ids of the agent profiles whose role can be given web search: profiles
# whose catalogue base profile lists the web_search tool or has exec.web_when_allowed,
# plus the children of lead profiles among them (a helper has what its lead has).
def capable_profiles() -> set[str]:
    from harness import catalog as cat_mod
    from harness.runtime import agent_profiles as ap

    cat = cat_mod.catalog()
    out: set[str] = set()
    for p in ap.PROFILES:
        base = cat.profiles.get(p.variant_of or p.id)
        if base is not None and ("web_search" in base.tools or base.exec.web_when_allowed):
            out.add(p.id)
    for p in ap.PROFILES:
        if p.lead and p.id in out:
            out.update(p.children)
    return out


# Builds the GET /api/web-search body.
# Inputs: rts are the connections the routes are judged with (default accounts.routes()).
# Returns: search_settings.current().view() plus "fallbacks" (Automatic and each
#   subscription search route with "label", "line" and "selectable"; the saved fallback
#   stays selectable), "profiles" rows each with "capable", and the page's "strict_line"
#   and "paid_line" texts.
def view(rts=None) -> dict:
    from harness.runtime import agent_profiles as ap
    from harness.ui import search_view

    if rts is None:
        from harness.providers import accounts

        rts = accounts.routes()
    s = search_settings.current()
    v = s.view()
    capable = capable_profiles()
    fallbacks = [{"id": "", "label": "Automatic",
                  "line": "The agent's own subscription search; else a subscription that can "
                          "search. Never paid.", "selectable": True}]
    for c in routes.SUBSCRIPTION_ROUTES:
        r = routes.route_for(c, rts)
        row = search_view.row(r)
        fallbacks.append({"id": c, "label": r.name, "selectable": r.selectable or c == s.fallback,
                          "line": row["billing_line"] if r.selectable else row["reason_line"]})
    v["fallbacks"] = fallbacks
    v["profiles"] = [{"id": p.id, "name": p.name, "group": p.group, **v["profiles"][p.id],
                      "capable": p.id in capable} for p in ap.PROFILES]
    # Strict search limits (``routes.strict_of``): what is kept and what is lost.
    v["strict_line"] = ("On: a run searches only where Haskap can stop a search past its "
                        "limit before it is sent. ChatGPT search on a model given OpenAI's "
                        "hosted search tool is then not used; such an agent searches through a "
                        "helper turn, or not at all, with the reason. Codex and Kimi Code "
                        "search only once Haskap's search hook has answered a check. Claude's "
                        "search is still used: each call counts as one search, though it may "
                        "run up to 8 backend searches, which no setting caps. Off: "
                        "best-effort search is used too, stopped after it starts. New runs "
                        "only.")
    v["paid_line"] = ("Kimi Platform search is billed per search. With this on, it can be "
                      "chosen for a run, and runs only with that run's API spending approval "
                      "and a cap above zero.")
    return v


# Saves the web search settings for POST /api/web-search through search_settings.save.
# Returns: (400, the refusal with its reasons) when a value is refused and nothing is
#   written; else (200, the saved settings with the fresh view() as "web_search").
# Side effects: Writes the search settings file.
def save(body) -> tuple[int, dict]:
    out = search_settings.save(body if isinstance(body, dict) else {})
    if not out["ok"]:
        return 400, out
    return 200, {**out, "web_search": view()}


# Saves one profile's Web search mode for POST /api/web-search/profile ("profile", "mode")
# through search_settings.save_profile.
# Returns: (200, result) when saved, (400, result) for an unknown profile or mode.
# Side effects: Writes the search settings file.
def save_profile(body) -> tuple[int, dict]:
    body = body if isinstance(body, dict) else {}
    out = search_settings.save_profile(str(body.get("profile") or ""), str(body.get("mode") or ""))
    return (200 if out["ok"] else 400), out


# Saves one built-in profile's Network in commands for POST /api/web-search/network
# ("profile", "on") through search_settings.save_network.
# Returns: (200, result) when saved; (400, result) for a profile that cannot have it or a value
#   that is not on or off.
# Side effects: Writes the search settings file.
def save_network(body) -> tuple[int, dict]:
    body = body if isinstance(body, dict) else {}
    out = search_settings.save_network(str(body.get("profile") or ""), body.get("on"))
    return (200 if out["ok"] else 400), out
