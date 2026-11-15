# harness/providers/search/search.py
# Purpose: Paid web search for research (Kimi Platform) and what each search costs.
# Used by: harness.research.tools, harness.research.run, harness.research.helper_search,
#   harness.research.native, harness.research.planner_search and 2 other modules.
#   Also harness.entries.search_service.
#   Moved from harness.research.search, kept there as a re-export of this module for the old
#   system until it is deleted.

# Haskap's own web search backend: Kimi Platform web search, sent by the Haskap process
# with the run's Kimi Platform API key (KimiSearch). Without that key, or when the run may
# not spend on Kimi Platform, the backend is UnavailableSearch, which sends nothing. The
# GLM API is not supported, so Z.ai's paid search is not used. Fetching a known URL
# (harness.research.fetch) needs no search backend.
# Billing: Kimi bills KIMI_PRICE_USD for an HTTP 200 answer with a non-empty
# search_results list; a failed or empty call is free. Each result and error carries its
# cost so the caller can charge the run exactly. An answer that cannot be read is charged
# the price, because it cannot be shown to be free.
# The key is a constructor argument; nothing here reads the environment. Every send goes
# through a lease from harness.runtime.proxy.leased_handlers, which applies
# harness.runtime.dispatch_gate's search decision before any byte is written.

from __future__ import annotations

import json
import time
import urllib.error
import urllib.request
from collections.abc import Collection, Mapping
from dataclasses import dataclass, field
from datetime import UTC, datetime
from typing import Protocol

from harness import providers
from harness.paths import is_loopback, local_only
from harness.providers import wire

KIMI = "kimi"
KIMI_PRICE_USD = 0.002
KIMI_SEARCH_PATH = "/tools/search"
MAX_LIMIT = 10
MAX_QUERY = 500
MAX_ANSWER = 2_000_000
UNAVAILABLE = ("paid Kimi Platform web search is not available to this run (it needs its "
               "selection, the Kimi Platform key and the API spending approval; the GLM API "
               "is no longer supported); fetching a known URL works without it")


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


# Protocol of a search backend: name, label, the most one call can cost (what a caller
# reserves from the run's allowance), and search().
class SearchBackend(Protocol):
    name: str
    label: str
    # The most one call can cost: what a caller asks the run's allowance for.
    max_cost_usd: float

    # Runs one search of at most limit results.
    def search(self, query: str, limit: int = 5) -> SearchResult: ...


# The backend used when web search cannot run: it sends nothing and costs nothing, and
# says why.
class UnavailableSearch:
    name = "unavailable"
    label = "no web search"
    max_cost_usd = 0.0

    # Inputs: detail is appended to the standard reason; reason, when given, replaces it.
    def __init__(self, detail: str = "", *, reason: str = "") -> None:
        # ``reason``, when given, replaces what is needed: search is off by
        # the person's choice, not for want of a key (research.run.SEARCH_OFF).
        self.detail, self._reason = detail, reason

    # Returns why search is unavailable: the given reason, else UNAVAILABLE with the detail.
    @property
    def reason(self) -> str:
        if self._reason:
            return self._reason
        return UNAVAILABLE + (f" ({self.detail})" if self.detail else "")

    # Errors: always raises SearchUnavailable with the reason; nothing is sent.
    def search(self, query: str, limit: int = 5) -> SearchResult:
        raise SearchUnavailable(self.reason)


# Returns the endpoint root for an API key: the endpoint of the region the key was saved
# with (provider_keys.settings_for_value), without a trailing slash.
# Errors: ValueError when the adapter has no endpoint for that region.
def _key_endpoint(adapter, key: str) -> str:
    from harness.runtime import provider_keys

    region = provider_keys.settings_for_value(adapter.env, key).get("region") or ""
    endpoint = adapter.endpoint(region)
    if not endpoint:
        raise ValueError(f"no {adapter.name} endpoint for the region {region!r}")
    return endpoint.rstrip("/")


# urllib redirect handler that follows no redirect, so the key is never carried to
# another address; the redirect answer then surfaces as an HTTPError.
class _NoRedirect(urllib.request.HTTPRedirectHandler):
    # Returns None: no redirect is followed.
    def redirect_request(self, req, fp, code, msg, headers, newurl):
        return None


# Kimi Platform web search (POST {base}/tools/search). Holds the request headers with the
# key; they are cleared when the Kimi Platform connection is disconnected (_hold).
class KimiSearch:
    name = KIMI
    label = "Kimi Platform web search"
    max_cost_usd = KIMI_PRICE_USD

    # Checks the key and the endpoint and holds the key for its connection.
    # Inputs: api_key is the Kimi Platform key; base_url may differ from the key's region
    #   endpoint only when it is a loopback address (a local stand-in).
    # Errors: ValueError for a missing Kimi adapter, an empty key, a region without an
    #   endpoint, or a non-loopback base_url other than the official one.
    # Side effects: registers a disconnect watcher (switchgate.watch) through _hold.
    def __init__(self, api_key: str, *, base_url: str | None = None,
                 timeout: float = 30.0) -> None:
        adapter = providers.adapter(KIMI)
        if adapter is None:
            raise ValueError("the provider registry has no Kimi Platform adapter")
        if not api_key or not api_key.strip():
            raise ValueError(UNAVAILABLE)
        # The endpoint of the region the key was saved with (an international
        # key never goes to the China platform, nor the other way round).
        official = _key_endpoint(adapter, api_key.strip())
        base = (base_url or official).rstrip("/")
        if base != official and not is_loopback(base):
            raise ValueError("a Kimi search endpoint other than Kimi Platform's own must "
                             "be a loopback stand-in")
        self.endpoint = base + KIMI_SEARCH_PATH
        self.timeout = timeout
        self._headers = {**adapter.headers(api_key.strip()),
                         "Content-Type": "application/json", "Accept": "application/json"}
        _hold(self, api_key.strip())

    # Returns a representation that shows the endpoint and never the key.
    def __repr__(self) -> str:
        return f"KimiSearch(endpoint={self.endpoint!r})"

    # Sends one billed search through the leased connection.
    # Inputs: query is normalized and cut to MAX_QUERY characters; limit is clamped to 1 to
    #   MAX_LIMIT.
    # Returns: a SearchResult whose cost is KIMI_PRICE_USD when the answer listed results,
    #   else 0; results without a URL are dropped.
    # Errors: SearchError for an empty query, a local-only instance with a non-loopback
    #   endpoint (not sent), a connection failure (not billed), an HTTP error (_http_error,
    #   SearchRateLimited for 429; not billed), or an unreadable answer (billed the price).
    #   SearchError or SearchUnavailable from _open_leased when the dispatch refuses it.
    # Side effects: network request to Kimi Platform (or the loopback stand-in).
    def search(self, query: str, limit: int = 5) -> SearchResult:
        query = " ".join(str(query or "").split())[:MAX_QUERY]
        if not query:
            raise SearchError("the search query is empty")
        limit = max(1, min(int(limit or 5), MAX_LIMIT))
        payload = json.dumps({"text_query": query, "limit": limit,
                              "include_content": False}).encode()
        req = urllib.request.Request(self.endpoint, data=payload, method="POST",
                                     headers=self._headers)
        if local_only() and not is_loopback(self.endpoint):
            raise SearchError("this instance only reaches local stand-ins: the search was "
                              "not sent")
        at = _now()
        try:
            with self._open(req) as resp:
                status, raw = resp.status, resp.read(MAX_ANSWER)
        except urllib.error.HTTPError as exc:
            raise _http_error(exc) from None
        except (urllib.error.URLError, OSError, ValueError) as exc:
            why = getattr(exc, "reason", exc)
            raise SearchError(f"Kimi Platform web search could not be reached "
                              f"({type(why).__name__}); the search was not billed") from None
        try:
            items = json.loads(raw)["search_results"]
            if not isinstance(items, list):
                raise TypeError("search_results is not a list")
        except (ValueError, KeyError, TypeError):
            raise SearchError("Kimi Platform web search answered with something that is "
                              "not a search result; charged as a billed call, since it "
                              "cannot be shown to be free", status=status,
                              cost_usd=KIMI_PRICE_USD) from None
        hits = tuple(h for h in (_hit(i) for i in items) if h is not None)
        return SearchResult(query=query, backend=KIMI, hits=hits,
                            cost_usd=KIMI_PRICE_USD if items else 0.0, searched_at=at,
                            status=status)

    # Opens the request through the leased connection (_open_leased).
    def _open(self, req: urllib.request.Request):
        return _open_leased(self, req)


# Returns value as one line of text cut to cap characters ("" for None).
def _text(value: object, cap: int) -> str:
    return " ".join(str(value).split())[:cap] if value is not None else ""


# Returns one Kimi result as a Hit with its fields cut to fixed lengths, or None when it
# is not a dict or has no URL.
def _hit(item: object) -> Hit | None:
    if not isinstance(item, dict) or not item.get("url"):
        return None
    return Hit(title=_text(item.get("title"), 300), url=str(item["url"]).strip()[:2000],
               snippet=_text(item.get("snippet"), 1000), date=_text(item.get("date"), 40),
               site_name=_text(item.get("site_name"), 120))


# Returns the SearchError for an HTTP error answer: a rejected key (401, 403), a rate
# limit with its reset time (SearchRateLimited), or another failure. None of them is
# billed. Reads at most 64000 bytes of the error body for the provider's message.
def _http_error(exc: urllib.error.HTTPError) -> SearchError:
    code = exc.code
    try:
        message = wire.error_message(json.loads(exc.read(64_000) or b"{}"))
    except (ValueError, OSError):
        message = ""
    detail = f": {message}" if message else ""
    if code in (401, 403):
        return SearchError(f"Kimi Platform rejected the API key (HTTP {code}){detail}",
                           status=code)
    if code == 429:
        reset = reset_time(exc.headers.get("X-RateLimit-Reset", "") if exc.headers else "")
        when = f"; it resets at {reset}" if reset else ""
        return SearchRateLimited(f"Kimi Platform web search is rate limited (HTTP 429)"
                                 f"{when}{detail}", reset_at=reset)
    return SearchError(f"Kimi Platform web search failed (HTTP {code}){detail}; the search "
                       "was not billed", status=code)


# Makes a search backend hold its connection's key: records the credential generation
# and key fingerprint its searches carry (so a search with a key from before a
# Disconnect is refused even after the connection is made again), and registers a
# switchgate watcher that clears its headers when the connection is disconnected.
# Side effects: sets backend._credential and backend._unwatch; registers the watcher.
def _hold(backend, key: str = "") -> None:
    import weakref

    from harness import providers as _providers
    from harness.runtime import credentials, provider_keys, switchgate

    a = _providers.adapter(backend.name)
    backend._credential = (
        credentials.generations_for({a.env: key}).get(backend.name) if a and a.env and key else None,
        provider_keys.fingerprint(key) if key else None)

    ref = weakref.ref(backend)

    # Clears the backend's headers when route is its connection (the backend is held weakly).
    def drop(route: str) -> None:
        b = ref()
        if b is not None and route == b.name:
            b._headers = {}

    backend._unwatch = switchgate.watch(drop)


# Sends a search on its connection under a lease on the connection's switch and
# disconnection marker, with the dispatch decision (dispatch_gate, purpose SEARCH) made
# on backend.authorization (set by harness.research.run; without it nothing is
# approved). No redirect is followed; on a local-only instance no proxy is used.
# Returns: the urllib response.
# Errors: SearchError when the headers were cleared, or the connection was disconnected
#   or turned off, or the decision is unknown; SearchUnavailable when the dispatch decision
#   refuses it. In each case nothing was sent. Other urllib errors propagate.
# Side effects: network request; clears the headers when a Disconnect is found.
def _open_leased(backend, req: urllib.request.Request):
    from harness.runtime import proxy, switchgate

    who = "Kimi Platform web search"
    if not backend._headers:
        raise SearchError(f"{who} was not sent: its connection was disconnected in Model "
                          "providers")
    generation, fingerprint = getattr(backend, "_credential", (None, None))
    from harness.runtime import dispatch_gate

    # Decided as it is sent (``dispatch_gate``): the connection, web search and
    # paid search in Settings now, and what the run approved (``authorization``,
    # set by its search policy; none: nothing approved, so nothing is sent).
    auth = getattr(backend, "authorization", None) or dispatch_gate.Authorization()
    handlers: list = [_NoRedirect, *proxy.leased_handlers(backend.name, generation=generation,
                                                          fingerprint=fingerprint,
                                                          purpose=dispatch_gate.SEARCH,
                                                          auth=auth)]
    if local_only():
        # A proxy setting cannot take a loopback request elsewhere.
        handlers.insert(0, urllib.request.ProxyHandler({}))
    try:
        return urllib.request.build_opener(*handlers).open(req, timeout=backend.timeout)
    except switchgate.Disconnected:
        backend._headers = {}
        raise SearchError(f"{who} was not sent: its connection was disconnected in Model "
                          "providers") from None
    except switchgate.TurnedOff:
        raise SearchError(f"{who} was not sent: its connection was turned off in Model "
                          "providers") from None
    except switchgate.Refused as exc:
        raise SearchUnavailable(f"{who} was not sent: {exc.decision.reason}") from None
    except switchgate.Unknown as exc:
        raise SearchError(f"{who} was not sent: {exc}") from None


# Returns an X-RateLimit-Reset value as a UTC ISO time: a Unix time in seconds or
# milliseconds, or seconds from now (now defaults to the clock). Non-numeric text is
# returned as sent, cut to 64 characters; "" for an empty value.
def reset_time(value: str, now: float | None = None) -> str:
    value = (value or "").strip()
    if not value:
        return ""
    try:
        n = float(value)
    except ValueError:
        return value[:64]
    if n > 1e12:
        n /= 1000.0
    when = n if n > 1e9 else (time.time() if now is None else now) + n
    return datetime.fromtimestamp(when, UTC).isoformat(timespec="seconds")


# Returns the search backend a run can use: KimiSearch with the run's Kimi Platform key
# when it holds one and "kimi" is in permitted, else UnavailableSearch (with a detail when
# a key is held but the run may not spend on Kimi Platform). A GLM key is never used.
# Inputs: keys maps credential names to the values the run holds (for example
#   {"KIMI_API_KEY": "..."}); permitted names the routes the run may spend on.
# Errors: ValueError through KimiSearch for an unknown region or a bad base_url.
def choose_backend(keys: Mapping[str, str], permitted: Collection[str], *,
                   base_url: str | None = None) -> KimiSearch | UnavailableSearch:
    kimi = providers.adapter(KIMI)
    kkey = ((keys.get(kimi.env) if kimi is not None else "") or "").strip()
    # Z.ai's search is paid from the GLM API key; Haskap does not support the
    # GLM API (``Adapter.unsupported``), so a key saved for it is not used.
    if kkey and KIMI in permitted:
        return KimiSearch(kkey, base_url=base_url)
    if kkey:
        return UnavailableSearch("a Kimi Platform key is saved, but this run may not "
                                 "spend on Kimi Platform")
    return UnavailableSearch()
