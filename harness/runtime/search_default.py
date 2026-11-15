# harness/runtime/search_default.py
# Purpose: Reads and saves the preferred fallback search connection for new runs.
# Used by: harness.ui.server.
# The fallback (Settings > Web search) is stored as the "fallback" value of
# harness.runtime.search_settings. The UI server puts it into a new run's search_default
# parameter while that connection can be selected; it serves only an agent whose own
# subscription cannot search. Only a subscription route can be the fallback: paid Kimi
# Platform search is refused here and is chosen per run, where the run's API spending cap
# is set. Reading or saving sends nothing to any provider and starts no search.

from __future__ import annotations

from harness.providers.search import routes


# Returns the saved fallback connection id ("" for Automatic: each agent's own connection).
# Inside a run's sandbox this is the value handed in by its supervisor (search_settings.current).
def current() -> str:
    from harness.runtime import search_settings

    return search_settings.current().fallback


# Returns the fallback for a new run, or "" when none is saved or the saved connection
# cannot be selected now (turned off or disconnected since it was saved).
# Inputs: rts is the connection routes map (None: harness.providers.accounts.routes()).
def for_new_run(rts=None) -> str:
    conn = current()
    if not conn:
        return ""
    return conn if routes.route_for(conn, rts).selectable else ""


# Saves the fallback connection through search_settings.save.
# Inputs: connection is a connection id, or "" for Automatic (surrounding space is stripped).
# Returns: {"ok": True, "connection": <fallback as read back>}, or {"ok": False, "error": <reason>}
#   for a non-string, Kimi Platform (paid), a connection with no usable search, or a
#   connection that cannot be selected now (a re-save of the current value skips that check).
#   Nothing is written on a refusal.
# Side effects: Rewrites the web search settings file (search_settings.save).
def save(connection: str, rts=None) -> dict:
    from harness.runtime import search_settings

    if not isinstance(connection, str):
        return {"ok": False, "error": "connection must be a connection id"}
    out = search_settings.save({"fallback": connection.strip()}, rts=rts)
    if not out["ok"]:
        return {"ok": False, "error": out["errors"].get("fallback") or out["error"]}
    return {"ok": True, "connection": current()}
