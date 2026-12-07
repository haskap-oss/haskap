# harness/providers/search/search_usage.py
# Purpose: Counts a run's web searches from its research records, the one rule for every total.
# Used by: harness.providers.search.helper_search.

# Counts a run's web searches from its research.jsonl records (harness.research.records),
# never from what an agent said. The same rule gives every total shown and the number a
# resumed run starts its limit with (before):
# a "search" record is a search sent and answered (usage.searches, else one); a
# web_search "failure" record that says it sent something (usage.searches above zero,
# or a cost) is counted as used and failed; a search refused before it was sent is not
# counted; a search stopped at the limit where the runtime may already have sent it
# (usage.sent "unknown") is kept apart as possibly_sent, not counted against the limit
# and never called free.
# Backend searches (the provider's own search operations behind one counted search) are
# kept apart: only what the runtime reports (backend_of), else "unknown" with the most
# the route allows (backend_max), never a guess shown as a count (line). How much of a
# subscription plan a search used is never reported, so plan_units is always "unknown".

from __future__ import annotations

from collections.abc import Mapping

FILE = "research.jsonl"
SEARCH_TOOLS = ("web_search", "search")


# How a record knows its backend searches (``usage.backend_basis``).
REPORTED, QUERIES, ONE_PER_CALL, UNKNOWN = (
    "runtime_reported", "queries_listed", "one_per_call", "unknown")


# Returns the usage fields for one search a runtime ran (a webSearch item):
# backend_searches (a number or "unknown"), backend_basis, and backend_max where one
# search may run several that Haskap cannot cap (None: no known maximum).
# Inputs: connection selects how the item reports it (Claude Code's searchCount, the
#   queries a Codex call lists, else one per call on a capped route); sent is False for a
#   failed search, whose backend searches are then unknown (except Codex's listed queries).
def backend_of(item: Mapping, connection: str, *, sent: bool = True) -> dict:
    from harness.providers.search import routes

    e = routes.enforcement(connection, "")
    top = {"backend_max": e.backend_max} if e is not None and not e.backend_capped else {}
    if connection == routes.CLAUDE:
        st = item.get("structured") if isinstance(item.get("structured"), Mapping) else {}
        n = st.get("searchCount")
        if sent and isinstance(n, int) and not isinstance(n, bool) and n >= 0:
            return {"backend_searches": n, "backend_basis": REPORTED, **top}
        return {"backend_searches": "unknown", "backend_basis": UNKNOWN, **top}
    if connection == routes.CHATGPT:
        a = item.get("action") if isinstance(item.get("action"), Mapping) else {}
        qs = a.get("queries")
        n = len(qs) if isinstance(qs, list) and qs else 1 if a.get("query") or item.get(
            "query") else 0
        if n:
            # The queries it sent in its one request, whether or not they answered.
            return {"backend_searches": n, "backend_basis": QUERIES}
        return {"backend_searches": "unknown", "backend_basis": UNKNOWN, **top}
    if e is not None and e.backend_capped and sent:
        return {"backend_searches": 1, "backend_basis": ONE_PER_CALL}
    return {"backend_searches": "unknown", "backend_basis": UNKNOWN, **top}


_WHO = {"claude-code": "Claude", "chatgpt": "Codex"}
# Whose own usage figure a connection's ``backend_reported`` is.
_OWNER = {"claude-code": "Anthropic's usage", "chatgpt": "OpenAI's usage"}


