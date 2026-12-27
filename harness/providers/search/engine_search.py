# harness/providers/search/engine_search.py
# Purpose: Web search on a search engine of the person's own: a SearXNG instance (one on this
#   computer too), Kagi, or any address that answers with JSON. Each is an account
#   (adapters/_shared/accounts.yaml), connected once; the one web searches go through is the saved
#   search setting ``engine`` (harness.runtime.search_settings), and comes before every plan. Haskap
#   sends each search itself, from outside every jail, so no run ever holds the key or the address.
#   The requests and how the answers are read are jcode's own (its crates/jcode-app-core/src/tool/
#   websearch.rs and websearch_kagi.rs). Bing is not here: Microsoft ended its search service for
#   programs on 11 August 2025.
# Used by: harness.entries.search_service (route_for, backend_for), harness.haskap_agents.research,
#   harness.runtime.search_settings, tests/entries/test_engine_search.py.

from __future__ import annotations

import json
import urllib.error
import urllib.parse
import urllib.request
from dataclasses import dataclass

from harness.providers.search import routes
from harness.providers.search.search import (
    MAX_LIMIT,
    MAX_QUERY,
    Hit,
    SearchError,
    SearchRateLimited,
    SearchResult,
    SearchUnavailable,
    _text,
)

# The engines, each by the account it is connected as, with the name a person reads.
ENGINES = {"search-searxng": "SearXNG", "search-kagi": "Kagi", "search-custom": "Your search address"}
KAGI_URL = "https://kagi.com/api/v1/search"
TIMEOUT_S = 30.0
MAX_ANSWER = 4_000_000
# How a search on one is paid: by the person, to the engine itself.
OWN = "own"


# What an engine of the person's can do now (routes.SearchRoute).
@dataclass(frozen=True)
class EngineRoute(routes.SearchRoute):
    @property
    def billing_words(self) -> str:
        return f"sent to {self.name} on your own account there"


# Returns: The fields saved for engine ``engine`` ({} when it is not connected).
def _saved(engine: str) -> dict[str, str]:
    from harness.entries import accounts

    if engine not in ENGINES or engine not in accounts.ACCOUNTS or not accounts.connected(engine):
        return {}
    return dict(accounts._read().get(engine, {}))


# Returns: Engine ``engine`` as a search route, available while it is connected.
def route_for(engine: str) -> EngineRoute:
    here, name = bool(_saved(engine)), ENGINES.get(engine, engine)
    return EngineRoute(
        connection=engine, route=f"{engine}-search", engine=engine, name=name, mode="api", billing=OWN,
        executes=routes.HASKAP, tool="", needs_approval=False, max_cost_usd=0.0,
        status=routes.AVAILABLE if here else routes.DISCONNECTED,
        reason="" if here else f"{name} is not connected")


# Returns: The route of the engine web searches go through, or None (none was chosen, or it is not
#   connected any more).
def chosen() -> EngineRoute | None:
    from harness.runtime import search_settings

    engine = search_settings.saved().engine
    r = route_for(engine) if engine else None
    return r if r is not None and r.available else None


# Returns: ``url`` as an address Haskap may send a search to.
# Errors: SearchUnavailable for one that is not http(s), or holds a name and password or a fragment.
def _address(url: str) -> str:
    u = urllib.parse.urlsplit(url.strip())
    if u.scheme not in ("http", "https") or not u.hostname or u.username or u.password or u.fragment:
        raise SearchUnavailable("its address must be a full http or https address, without a password in it")
    return url.strip()


# Returns: Setting ``name`` of ``mine`` read as a JSON object of names and values.
def _object(mine: dict, name: str) -> dict:
    try:
        got = json.loads(mine.get(name) or "{}")
    except ValueError:
        got = None
    if not isinstance(got, dict):
        raise SearchUnavailable(f"its {name} is not a JSON object")
    return got


# Returns: What JSON pointer ``pointer`` (RFC 6901) names in ``doc``, or None.
def _at(doc, pointer: str):
    for part in pointer.split("/")[1:] if pointer else ():
        part = part.replace("~1", "/").replace("~0", "~")
        if isinstance(doc, dict):
            doc = doc.get(part)
        elif isinstance(doc, list) and part.isdigit() and int(part) < len(doc):
            doc = doc[int(part)]
        else:
            return None
    return doc


# Returns: The request that searches ``engine`` (its fields ``mine``) for ``query``, and where in its
#   answer the results, and in each its title, address and text, are.
def request(engine: str, mine: dict, query: str, limit: int) -> tuple[urllib.request.Request, tuple]:
    headers = {"Accept": "application/json"}
    if engine == "search-kagi":
        body = {"query": query, "workflow": "search", "limit": limit}
        return urllib.request.Request(KAGI_URL, json.dumps(body).encode(), {
            **headers, "Content-Type": "application/json",
            "Authorization": f"Bearer {mine['KAGI_API_KEY'].strip()}"}), \
            ("/data/search", "/title", "/url", "/snippet")
    if engine == "search-searxng":
        url = _address(mine["SEARXNG_URL"]).rstrip("/")
        url = url if url.endswith("/search") else url + "/search"
        return urllib.request.Request(url + "?" + urllib.parse.urlencode({"q": query, "format": "json"}),
                                      headers=headers), ("/results", "/title", "/url", "/content")
    url, post = _address(mine["SEARCH_URL"]), (mine.get("SEARCH_METHOD") or "GET").strip().upper() == "POST"
    params = {str(k): str(v) for k, v in _object(mine, "SEARCH_PARAMS").items()}
    body = _object(mine, "SEARCH_BODY")
    given = {mine.get("SEARCH_QUERY_NAME") or "q": query,
             **({mine["SEARCH_COUNT_NAME"]: limit} if mine.get("SEARCH_COUNT_NAME") else {})}
    if post:
        body.update(given)
    else:
        params.update({k: str(v) for k, v in given.items()})
    # (One of these takes the place of the same name in the address.)
    u = urllib.parse.urlsplit(url)
    pairs = [(k, v) for k, v in urllib.parse.parse_qsl(u.query, keep_blank_values=True) if k not in params]
    url = urllib.parse.urlunsplit(u._replace(query=urllib.parse.urlencode([*pairs, *params.items()])))
    headers |= {str(k): str(v) for k, v in _object(mine, "SEARCH_HEADERS").items()}
    if post:
        headers["Content-Type"] = "application/json"
    return urllib.request.Request(url, json.dumps(body).encode() if post else None, headers), tuple(
        mine.get(f"SEARCH_{k}_POINTER") or d for k, d in (
            ("RESULTS", "/results"), ("TITLE", "/title"), ("URL", "/url"), ("SNIPPET", "/snippet")))


# Haskap's web search answered by the person's own engine. Like helper_search.RuntimeSearch to its callers.
class EngineSearch:
    max_cost_usd = 0.0

    # ``counter``: the run's search count (helper_search.SearchCounter).
    def __init__(self, route: EngineRoute, counter) -> None:
        self.route, self.counter = route, counter
        self.model = f"{route.connection}/web-search"
        self.name, self.label = route.engine, route.name
        self.last: dict = {}

    # Runs one search, sent once. Returns: a SearchResult of what the engine answered.
    # Errors: SearchUnavailable when nothing was sent (it is not connected, a refused query, a setting of
    #   it that cannot be used), SearchLimitReached, SearchRateLimited, and SearchError for one that failed.
    #   None names the key or the address.
    def search(self, query: str, limit: int = 5) -> SearchResult:
        from harness.providers.search import query_guard
        from harness.providers.search.helper_search import SearchLimitReached
        from harness.runtime.egress_guard import urlopen

        name = self.route.name
        query = " ".join(str(query or "").split())[:MAX_QUERY]
        self.last = {"usage": {}}
        if not query:
            raise SearchError("the search query is empty")
        why = query_guard.problem(query)
        if why:
            raise SearchUnavailable(why)
        mine = _saved(self.route.connection)
        if not mine:
            raise SearchUnavailable(f"{name} is not connected")
        limit = max(1, min(int(limit or 5), MAX_LIMIT))
        try:
            req, where = request(self.route.connection, mine, query, limit)
        except (ValueError, KeyError):
            raise SearchUnavailable(f"{name}: its settings cannot be used") from None
        if not self.counter.take():
            raise SearchLimitReached("this run's web searches are used up; not sent")
        try:
            # (Never followed elsewhere: it carries the person's key.)
            with urlopen(req, timeout=TIMEOUT_S, redirects=False) as r:
                raw = r.read(MAX_ANSWER + 1)
        except urllib.error.HTTPError as exc:
            if exc.code == 429:
                raise SearchRateLimited(f"{name} takes no more searches for now") from None
            more = " (a SearXNG instance has to allow the json format in its settings.yml)" \
                if exc.code == 403 and self.route.connection == "search-searxng" else ""
            raise SearchError(f"{name} answered {exc.code}{more}", status=exc.code) from None
        except (OSError, ValueError):
            raise SearchError(f"{name} did not answer") from None
        try:
            doc = json.loads(raw) if len(raw) <= MAX_ANSWER else None
        except ValueError:
            doc = None
        rows = _at(doc, where[0])
        if not isinstance(rows, list):
            raise SearchError(f"{name}'s answer has no list of results where it should be")
        hits = []
        for row in rows:
            title, url, text = (_at(row, p) for p in where[1:])
            if isinstance(url, str) and url.strip().startswith(("http://", "https://")):
                url = url.strip()
                hits.append(Hit(title=_text(title, 300) or url, url=url, snippet=_text(text, 1200),
                                date=_text(row.get("publishedDate"), 40) if isinstance(row, dict) else "",
                                site_name=urllib.parse.urlsplit(url).hostname or ""))
        return SearchResult(query=query, backend=self.name, hits=tuple(hits[:limit]), cost_usd=0.0)
