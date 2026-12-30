# adapters/gpt_researcher_adapter/shim/haskap_gptr_retriever.py
# Purpose: The search providers GPT Researcher is told to use (its documented retriever
#   plugins: RETRIEVER names an entry point of the "gpt_researcher.retrievers" group, here
#   registered by the dist-info folder beside this file):
#   * haskap: Haskap's search service (harness.entries.search_service), reached on the run's
#     one way out with the run's search grant (HASKAP_SEARCH_URL, HASKAP_SEARCH_TOKEN). Each
#     search is counted and recorded by Haskap (there is no search limit); a search that is
#     refused or fails gives no results, and the research goes on with what
#     it has. Each result's page is then opened through Haskap's fetch (HASKAP_FETCH_URL, on
#     the same grant and way out, counted against the run's fetch limit; Haskap saves the page
#     and refuses private or local addresses), and its text is the result's content; once the
#     fetches are used up, or for a page that cannot be opened, the content is what the search
#     returned (title, link and snippet). Either way the results are given as already
#     retrieved content (requires_scraping False: the jail has no other way to the web). Each
#     search this process made, and which pages it read, is noted in HASKAP_SEARCH_NOTES (a
#     file in its scratch), which the runner reads to check the report cites what was found.
#   * haskap_with: GPT Researcher's own retrievers for the search engines HASKAP_GPTR_WITH names
#     (tavily, serper...), on the person's accounts, each asking its engine on the way out; the
#     pages they find are read as haskap's are, and each search is noted the same way.
#   * haskap_none: searches nothing (a run with no web search: the entry researches only the
#     documents it was given).
# Used by: adapters/gpt_researcher_adapter/runner.py (this folder is on PYTHONPATH inside
#   the jail). Standard library only.

from __future__ import annotations

import json
import os
import threading
import urllib.error
import urllib.request
from concurrent.futures import ThreadPoolExecutor

TIMEOUT = 240
# The most pages opened at once, and the most of a page's text its planner is shown.
TOGETHER = 5
PLAN_CHARS = 1200
# What this run's searches returned ({url: its title}), the queries that found nothing, and why
#   a search failed (haskap_gptr_quick reads them).
SEEN: dict[str, str] = {}
EMPTY: list[str] = []
FAILED: list[str] = []
_PAGES: dict[str, object] = {}
_ASKED: set[str] = set()
_MU = threading.Lock()


class PageText(str):
    """A page's text, which prints as its beginning (what a planner's prompt is given)."""

    __slots__ = ()

    def __repr__(self) -> str:
        return repr(str(self[:PLAN_CHARS]) + (" [...]" if len(self) > PLAN_CHARS else ""))


class NoWebSearch:
    # GPT Researcher scrapes the links a search returns; there are none.
    requires_scraping = True

    # Keeps the sub-query, as every retriever is given it.
    def __init__(self, query, query_domains=None, **_kw):
        self.query = query
        self.query_domains = query_domains or []

    # Returns: No results, ever (the documented way to report nothing found).
    def search(self, max_results=7):
        return []


class HaskapSearch:
    # Its results carry the content they have (requires_scraping False): no page is opened.
    requires_scraping = False

    # Keeps the sub-query and the domains GPT Researcher asks for (named in the query).
    def __init__(self, query, query_domains=None, **_kw):
        self.query = str(query or "")
        self.query_domains = list(query_domains or [])

    # Returns: The search's results as GPT Researcher's documented shape for already
    #   retrieved content ([{"href", "url", "title", "body", "raw_content"}]); [] when the
    #   run's searches are used up, the search failed, or nothing was found.
    def search(self, max_results=7):
        url, token = os.environ.get("HASKAP_SEARCH_URL"), os.environ.get("HASKAP_SEARCH_TOKEN")
        if not url or not token or not self.query.strip():
            return []
        q = self.query
        if self.query_domains:
            q += " " + " ".join(f"site:{d}" for d in self.query_domains[:5])
        if os.environ.get("HASKAP_GPTR_ONCE"):
            same = " ".join(q.lower().split()).rstrip("?.!")
            with _MU:
                if same in _ASKED:
                    return []
                _ASKED.add(same)
        req = urllib.request.Request(
            url, data=json.dumps({"query": q, "max_results": int(max_results or 5)}).encode(),
            method="POST", headers={"Authorization": f"Bearer {token}",
                                    "Content-Type": "application/json"})
        try:
            with urllib.request.urlopen(req, timeout=TIMEOUT) as r:
                doc = json.loads(r.read() or b"{}")
        except (urllib.error.URLError, OSError, ValueError) as exc:
            why = _why(exc)
            FAILED.append(why)
            # A search that failed was not made: asked again, it is sent again.
            _ASKED.discard(" ".join(q.lower().split()).rstrip("?.!"))
            _note({"query": q, "results": [], "error": why})
            return []
        return _found(q, doc.get("results") or [], token)


class SearchWith:
    # Its results carry the content they have, as HaskapSearch's.
    requires_scraping = False

    # Keeps the sub-query and its domains, which each engine's retriever is given.
    def __init__(self, query, query_domains=None, **_kw):
        self.query = str(query or "")
        self.query_domains = list(query_domains or [])

    # Returns: What the engines found, one after another; an engine that fails gives nothing, and
    #   why is noted.
    def search(self, max_results=7):
        from gpt_researcher.actions.retriever import get_retriever

        out = []
        for name in (os.environ.get("HASKAP_GPTR_WITH") or "").split(","):
            try:
                rows = get_retriever(name)(self.query, query_domains=self.query_domains).search(
                    max_results=max_results) or []
            except Exception as exc:  # noqa: BLE001 - whatever an engine's client raises
                FAILED.append(f"{name}: {_why(exc)}")
                _note({"query": self.query, "with": name, "results": [], "error": _why(exc)})
                continue
            hits = [{"url": r.get("href") or r.get("url"), "title": r.get("title"),
                     "snippet": r.get("body")} for r in rows if isinstance(r, dict)]
            out += _found(self.query, hits, os.environ.get("HASKAP_SEARCH_TOKEN") or "",
                          **{"with": name})
        return out


# Returns: The results ``hits`` ([{"url", "title", "snippet"}]) of query ``q`` as GPT Researcher's
#   documented shape for already retrieved content, each one's page read through Haskap's fetch on
#   grant ``token`` where it can be; the search noted, with ``more``.
def _found(q, hits, token, **more):
    hits = [h for h in hits if isinstance(h, dict) and str(h.get("url") or "").startswith("http")]
    pages = _pages([h["url"] for h in hits], token)
    out, read = [], []
    for h, page in zip(hits, pages, strict=True):
        title, snippet = str(h.get("title") or ""), str(h.get("snippet") or "")
        if page:
            read.append(h["url"])
            text = "\n".join(x for x in (page.get("title") or title, page["text"]) if x)
        else:
            text = "\n".join(x for x in (title, snippet, h.get("date") or "") if x)
        out.append({"href": h["url"], "url": h["url"], "title": title, "body": snippet,
                    "raw_content": PageText(f"Source: {h['url']}\n{text}")})
        SEEN[h["url"]] = title
    if not out:
        EMPTY.append(q)
    _note({"query": q, "results": [r["url"] for r in out], "read": read, **more})
    return out


# Returns: Why a search failed, in the words its answer gave (else the error's).
def _why(exc) -> str:
    if isinstance(exc, urllib.error.HTTPError):
        try:
            said = (json.loads(exc.read() or b"{}").get("error") or {}).get("message")
        except (OSError, ValueError, AttributeError):
            said = None
        return str(said or exc)[:300]
    return str(exc)[:300]


# Returns: The pages at ``urls`` (_page), in their order: the first on its own, which says how many
#   fetches are left, then the others side by side, the first of them while any is left.
def _pages(urls, token):
    if not urls:
        return []
    first = _page(urls[0], token)
    left = _LEFT["fetches"]
    with _MU:
        fresh = [u for u in dict.fromkeys(urls[1:]) if u not in _PAGES]
    over = set(fresh[left:]) if left is not None else set()
    with ThreadPoolExecutor(TOGETHER) as pool:
        return [first, *pool.map(lambda u: None if u in over else _page(u, token), urls[1:])]


# Returns: The page at url (_fetch), fetched once in this run; another search that returns it
#   while it is being read waits for it.
def _page(url, token):
    with _MU:
        lock = _PAGES.setdefault(url, [threading.Lock(), None, False])
    with lock[0]:
        if not lock[2]:
            lock[1], lock[2] = _fetch(url, token), True
        return lock[1]


# The fetches left, as the last answer said (None before the first); a fetch is not asked
# for once none is left.
_LEFT = {"fetches": None}


# Returns: The page at url as Haskap's fetch read it ({"text", "title", ...}), or None when
#   no fetch address is given, the run's fetches are used up, or it could not be read.
def _fetch(url, token):
    where = os.environ.get("HASKAP_FETCH_URL")
    if not where or _LEFT["fetches"] == 0:
        return None
    req = urllib.request.Request(
        where, data=json.dumps({"url": url}).encode(), method="POST",
        headers={"Authorization": f"Bearer {token}", "Content-Type": "application/json"})
    try:
        with urllib.request.urlopen(req, timeout=TIMEOUT) as r:
            doc = json.loads(r.read() or b"{}")
    except urllib.error.HTTPError as exc:
        if exc.code == 429:
            _LEFT["fetches"] = 0
        return None
    except (urllib.error.URLError, OSError, ValueError):
        return None
    if isinstance(doc.get("left"), int):
        _LEFT["fetches"] = doc["left"]
    return doc if isinstance(doc.get("text"), str) and doc["text"].strip() else None


# Appends one search's note to HASKAP_SEARCH_NOTES, when it is set.
def _note(row: dict) -> None:
    path = os.environ.get("HASKAP_SEARCH_NOTES")
    if not path:
        return
    try:
        with open(path, "a", encoding="utf-8") as fh:
            fh.write(json.dumps(row) + "\n")
    except OSError:
        pass
