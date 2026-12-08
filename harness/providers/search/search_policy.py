# harness/providers/search/search_policy.py
# Purpose: The rules of web search that hold whoever searches: why paid search is refused
#   without its authorization, and that fetching a search engine's result page is a search.
# Used by: harness.runtime.dispatch_gate (PAID_NOT_AUTHORIZED), harness.entries.search_service
#   and harness.haskap_agents.researcher (is_search_url).
# Nothing here sends a request.

from __future__ import annotations

import re

# Why a paid search cannot run: its code, and the sentence that says what to do.
PAID_NOT_AUTHORIZED = "paid_not_authorized"
UNAVAILABLE = {
    PAID_NOT_AUTHORIZED: "Paid search needs paid search allowed, and this run's API "
                         "spending approval with a cap above zero.",
}


# Search engines' result pages: fetching one is a web search by another name.
_SEARCH_PAGES = re.compile(
    r"^https?://(?:[a-z0-9-]+\.)*(?:google\.[a-z.]+/search|bing\.com/search|duckduckgo\.com/|"
    r"html\.duckduckgo\.com/|search\.yahoo\.com/|search\.brave\.com/|yandex\.[a-z.]+/search|"
    r"baidu\.com/s\b|ecosia\.org/search|startpage\.com/|kagi\.com/search|"
    r"search\.marginalia\.nu/|searx[a-z0-9.-]*/search|[a-z0-9.-]+/search\?(?:.*&)?q=)",
    re.IGNORECASE)


# Whether url is a search engine's result page (_SEARCH_PAGES). The fetch_url tool
# refuses such a URL for an agent without web search (harness.entries.search_service,
# harness.haskap_agents.researcher), so
# reading a page cannot stand in for a search.
def is_search_url(url: str) -> bool:
    return bool(_SEARCH_PAGES.match(str(url or "").strip()))
