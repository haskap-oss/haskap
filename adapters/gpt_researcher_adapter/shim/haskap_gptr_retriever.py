# adapters/gpt_researcher_adapter/shim/haskap_gptr_retriever.py
# Purpose: The search providers GPT Researcher is told to use (its documented retriever
#   plugins: RETRIEVER names an entry point of the "gpt_researcher.retrievers" group, here
#   registered by the dist-info folder beside this file):
#   * haskap: Haskap's search service (harness.entries.search_service), reached on the run's
#     one way out with the run's search grant (HASKAP_SEARCH_URL, HASKAP_SEARCH_TOKEN). Each
#     search is counted and capped by the run's search limit and recorded by Haskap; a search
#     past the limit, or one that fails, gives no results, and the research goes on with what
#     it has. Each result's page is then opened through Haskap's fetch (HASKAP_FETCH_URL, on
#     the same grant and way out, counted against the run's fetch limit; Haskap saves the page
#     and refuses private or local addresses), and its text is the result's content; once the
#     fetches are used up, or for a page that cannot be opened, the content is what the search
#     returned (title, link and snippet). Either way the results are given as already
#     retrieved content (requires_scraping False: the jail has no other way to the web). Each
#     search this process made, and which pages it read, is noted in HASKAP_SEARCH_NOTES (a
#     file in its scratch), which the runner reads to check the report cites what was found.
#   * haskap_none: searches nothing (a run with no web search: the entry researches only the
#     documents it was given).
# Used by: adapters/gpt_researcher_adapter/runner.py (this folder is on PYTHONPATH inside
#   the jail). Standard library only.

from __future__ import annotations

import json
import os
import urllib.error
import urllib.request

TIMEOUT = 240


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
        req = urllib.request.Request(
            url, data=json.dumps({"query": q, "max_results": int(max_results or 5)}).encode(),
            method="POST", headers={"Authorization": f"Bearer {token}",
                                    "Content-Type": "application/json"})
        try:
            with urllib.request.urlopen(req, timeout=TIMEOUT) as r:
                doc = json.loads(r.read() or b"{}")
        except (urllib.error.URLError, OSError, ValueError) as exc:
            _note({"query": q, "results": [], "error": str(exc)[:300]})
            return []
        out, read = [], []
        for h in doc.get("results") or []:
            if not isinstance(h, dict) or not str(h.get("url") or "").startswith("http"):
                continue
            title, snippet = str(h.get("title") or ""), str(h.get("snippet") or "")
            page = _fetch(h["url"], token)
            if page:
                read.append(h["url"])
                text = "\n".join(x for x in (page.get("title") or title, page["text"]) if x)
            else:
                text = "\n".join(x for x in (title, snippet, h.get("date") or "") if x)
            out.append({"href": h["url"], "url": h["url"], "title": title, "body": snippet,
                        "raw_content": f"Source: {h['url']}\n{text}"})
        _note({"query": q, "results": [r["url"] for r in out], "read": read})
        return out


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
