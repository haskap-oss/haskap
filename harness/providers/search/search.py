# harness/providers/search/search.py
# Purpose: Paid web search for research (Kimi Platform) and what each search costs.
# Used by: harness.entries.search_service, harness.haskap_agents.paid_search,
#   harness.haskap_agents.researcher, harness.providers.search.helper_search,
#   harness.providers.search.key_search, harness.providers.search.native and 2 other modules.

# Haskap's own web search backend: Kimi Platform web search, sent by the Haskap process
# with the run's Kimi Platform API key (KimiSearch). Without that key, or when the run may
# not spend on Kimi Platform, the backend is UnavailableSearch, which sends nothing. Z.ai's
# paid web search tool is not used, whatever GLM API key is saved. Fetching a known URL
# (harness.research.fetch) needs no search backend.
# Billing: Kimi bills KIMI_PRICE_USD for an HTTP 200 answer with a non-empty
# search_results list; a failed or empty call is free. Each result and error carries its
# cost so the caller can charge the run exactly. An answer that cannot be read is charged
# the price, because it cannot be shown to be free.
# The key is a constructor argument; nothing here reads the environment. Every send goes
# through a lease from harness.runtime.proxy.leased_handlers, which applies
# harness.runtime.dispatch_gate's search decision before any byte is written.

from __future__ import annotations

from dataclasses import dataclass, field
from datetime import UTC, datetime

from harness import providers

KIMI = "kimi"
KIMI_PRICE_USD = 0.002
KIMI_SEARCH_PATH = "/tools/search"
MAX_LIMIT = 10
MAX_QUERY = 500
MAX_ANSWER = 2_000_000
UNAVAILABLE = ("paid Kimi Platform web search is not available to this run (it needs its "
               "selection, the Kimi Platform key and the API spending approval; Z.ai's web "
               "search is not used); fetching a known URL works without it")


# Returns the current UTC time as ISO 8601 text, in seconds.
def _now() -> str:
    return datetime.now(UTC).isoformat(timespec="seconds")


# One search result as recorded and shown.
@dataclass(frozen=True)
class Hit:
    title: str
    url: str
    snippet: str = ""
    date: str = ""
    site_name: str = ""


# One completed search: query, engine, results, what it cost, when, and the HTTP status.
@dataclass(frozen=True)
class SearchResult:
    query: str
    backend: str
    hits: tuple[Hit, ...]
    cost_usd: float
    searched_at: str = field(default_factory=_now)
    status: int = 200


# Raised for a search that returned no results to show; cost_usd is what it was billed
# anyway (0 unless its answer could not be read), status the HTTP status (0 when none).
class SearchError(Exception):
    # Stores the reason, HTTP status and billed cost.
    def __init__(self, reason: str, *, status: int = 0, cost_usd: float = 0.0) -> None:
        super().__init__(reason)
        self.reason, self.status, self.cost_usd = reason, status, cost_usd


# Raised when no search may be sent (no engine, or the dispatch decision refused it):
# nothing was sent.
class SearchUnavailable(SearchError):
    pass


# Raised for HTTP 429; reset_at is when Kimi says the limit resets (reset_time), "" when
# it gave no reset header.
class SearchRateLimited(SearchError):
    # Stores the reason and reset time, with status 429.
    def __init__(self, reason: str, *, reset_at: str = "") -> None:
        super().__init__(reason, status=429)
        self.reset_at = reset_at


# Returns value as one line of text cut to cap characters ("" for None).
def _text(value: object, cap: int) -> str:
    return " ".join(str(value).split())[:cap] if value is not None else ""


# Returns: The paid search connection a run may spend on ({"route", "name", "env"}): Kimi
#   Platform's API when it is connected, permitted and its key not refused; else None.
def search_route(rts=None) -> dict | None:
    from harness.providers import accounts

    rts = rts if rts is not None else accounts.routes()
    r = rts.get(KIMI)
    if r is not None and r.connected and r.permitted and r.state not in (
            "rejected", "expired", "unsupported"):
        a = providers.adapter(KIMI)
        return {"route": KIMI, "name": a.name, "env": a.env}
    return None
