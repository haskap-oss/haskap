# harness/providers/search/native.py
# Purpose: Reads a subscription runtime's own web searches into the run's search records.
# Used by: harness.providers.search.helper_search, harness.subscription.broker,
#   harness.subscription.codex_runtime.

# Reads a subscription runtime's own web searches, as the runtime reports them, into the
# run's search records. The plan path turns each runtime's report into one webSearch item
# (query, status, the text the model was given, and what else the runtime said):
# Codex's webSearch thread item (query, action, and the standalone search's results);
# Claude Code's WebSearch result, whose text lists "Links: [{title, url}, ...]", and its
# structured result where given; the Kimi Code CLI's WebSearch text ("Title: / URL: /
# Snippet:" blocks); and the GLM Coding Plan's web_search_prime MCP result (JSON text,
# possibly encoded twice, as a list or under search_result).
# The text is untrusted: it is only parsed for titles, addresses and snippets, cut to the
# lengths of every other search record, and never followed. What the runtime does not
# report (how much of the plan a search used) is not estimated here.

from __future__ import annotations

from collections.abc import Iterable, Mapping

from harness.platform import native as library
from harness.providers.search.search import MAX_QUERY, Hit, SearchResult, _now

_RULES = library.part("search")


# Returns the results one webSearch item lists, in the runtime's order, without repeated
# URLs, at most 20. Tries in order: results, structured, JSON in text, text blocks
# ("Title: / URL: / Snippet:", the Kimi Code CLI's), then bare URLs in text. A result
# without an http(s) address is left out; each is cut to the record's lengths.
def hits_of(item: Mapping) -> list[Hit]:
    return [Hit(*hit) for hit in _RULES.hits(item)]


# Returns the search's query (from query, the Codex action's query or queries joined
# with " | ", or the call's arguments), whitespace collapsed, at most MAX_QUERY characters.
def query_of(item: Mapping) -> str:
    return _RULES.query(item, MAX_QUERY)


# Whether an item is a webSearch whose action is a search (or has no type); Codex's
# openPage and findInPage actions are not searches.
def is_search(item: Mapping) -> bool:
    return _RULES.is_search(item)


# Returns the URLs of hits (in their order) that the answer names, as plain text or as a
# markdown link, in text or in more (the runtime's own cited summary). A URL the search
# did not return is never a citation.
def cited(text: str, hits: Iterable[Hit], *more: str) -> list[str]:
    urls = [h.url for h in hits]
    named = _RULES.cited([text, *more], urls)
    return [url for url, is_named in zip(urls, named, strict=True) if is_named]


# Returns what a runtime's account of a search says beside its result list: the text
# after each JSON list that follows "Links:" in Claude Code's result, and the string parts
# of its structured results. Never the links list itself.
def cited_texts(item: Mapping) -> list[str]:
    return _RULES.cited_texts(item)


# Returns a webSearch item as a SearchResult of engine, with cost 0 (a subscription's
# search is not billed per call) and the current time.
def result_of(item: Mapping, engine: str) -> SearchResult:
    hits = tuple(hits_of(item))
    return SearchResult(query=query_of(item), backend=engine, hits=hits, cost_usd=0.0,
                        searched_at=_now(), status=200)


# Returns what a failed native search was, in the record's words
# (harness.providers.search.refusals.kind_of).
def failure_kind(message: str) -> str:
    from harness.providers.search.refusals import kind_of

    return kind_of(message)
