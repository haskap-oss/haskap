# harness/providers/search/native.py
# Purpose: Reads a subscription runtime's own web searches into the run's search records.
# Used by: harness.research.helper_search, harness.research.planner_search, harness.research.tools,
#   harness.subscription.broker, harness.subscription.codex_runtime and 1 other module.
#   Moved from harness.research.native, kept there as a re-export of this module for the old
#   system until it is deleted.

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

import json
import re
from collections.abc import Iterable, Mapping

from harness.providers.search.search import Hit, SearchResult, _now, _text

URL = re.compile(r"https?://[^\s<>\"')\]]+")
MAX_HITS = 20


# Returns one result as a search Hit, cut to the record's lengths; None for an address
# that is not http(s).
def _hit(title: object, url: object, snippet: object = "", site: object = "",
         date: object = "") -> Hit | None:
    u = str(url or "").strip()
    if not u.startswith(("http://", "https://")):
        return None
    return Hit(title=_text(title, 300), url=u[:2000], snippet=_text(snippet, 1000),
               date=_text(date, 40), site_name=_text(site, 120))


# Returns the hits of a list of result objects, reading the field names the runtimes use
# (url, link or href; snippet, content, summary or text; and so on). Non-mappings and
# results without an http(s) address are skipped.
def _from_dicts(items: Iterable) -> list[Hit]:
    out = []
    for it in items:
        if not isinstance(it, Mapping):
            continue
        h = _hit(it.get("title") or it.get("name"),
                 it.get("url") or it.get("link") or it.get("href"),
                 it.get("snippet") or it.get("content") or it.get("summary") or it.get("text")
                 or "", it.get("site_name") or it.get("media") or it.get("source") or "",
                 it.get("date") or it.get("publish_date") or it.get("page_age") or "")
        if h is not None:
            out.append(h)
    return out


# Returns every JSON value that starts right after a "Links:" marker in text (or at the
# start of text when there is none), decoding a JSON string a second time.
def _json_lists(text: str) -> list:
    found = []
    for start in [m.end() for m in re.finditer(r"Links:\s*", text)] or [0]:
        chunk = text[start:].lstrip()
        if not chunk.startswith(("[", "{", '"')):
            continue
        try:
            value, _ = json.JSONDecoder().raw_decode(chunk)
            if isinstance(value, str):
                # JSON given as a JSON string (an MCP server's text, encoded twice).
                value = json.loads(value)
        except ValueError:
            continue
        found.append(value)
    return found


# Returns the result objects in a nested list (including a list under an item's
# "content") or under a known list key (results, search_result, search_results, links,
# data, items); a mapping without one is itself a result.
def _flatten(value) -> list:
    if isinstance(value, list):
        out = []
        for v in value:
            out += _flatten(v) if isinstance(v, list) else [v]
            if isinstance(v, Mapping) and isinstance(v.get("content"), list):
                out += _flatten(v["content"])
        return out
    if isinstance(value, Mapping):
        for k in ("results", "search_result", "search_results", "links", "data", "items"):
            if isinstance(value.get(k), list):
                return _flatten(value[k])
        return [value]
    return []


# Returns the hits of "Title: / URL: / Snippet:" blocks separated by blank lines (the
# Kimi Code CLI's format).
def _blocks(text: str) -> list[Hit]:
    out = []
    for block in re.split(r"\n\s*\n", text):
        fields = {}
        for line in block.splitlines():
            k, sep, v = line.partition(":")
            if sep and k.strip().lower() in ("title", "url", "snippet", "site", "date"):
                fields[k.strip().lower()] = v.strip()
        h = _hit(fields.get("title"), fields.get("url"), fields.get("snippet"),
                 fields.get("site"), fields.get("date"))
        if h is not None:
            out.append(h)
    return out


# Returns the results one webSearch item lists, in the runtime's order, without repeated
# URLs, at most MAX_HITS. Tries in order: results, structured, JSON in text, text
# blocks, then bare URLs in text.
def hits_of(item: Mapping) -> list[Hit]:
    hits: list[Hit] = []
    if isinstance(item.get("results"), list):
        hits += _from_dicts(_flatten(item["results"]))
    if isinstance(item.get("structured"), Mapping | list):
        hits += _from_dicts(_flatten(item["structured"]))
    text = str(item.get("text") or "")
    if text and not hits:
        for value in _json_lists(text):
            hits += _from_dicts(_flatten(value))
    if text and not hits:
        hits += _blocks(text)
    if text and not hits:
        hits += [h for u in URL.findall(text) if (h := _hit("", u)) is not None]
    seen, out = set(), []
    for h in hits:
        if h.url not in seen:
            seen.add(h.url)
            out.append(h)
    return out[:MAX_HITS]


# Returns the search's query (from query, the Codex action's query or queries joined
# with " | ", or the call's arguments), whitespace collapsed, at most 500 characters.
def query_of(item: Mapping) -> str:
    q = item.get("query")
    if not q and isinstance(item.get("action"), Mapping):
        a = item["action"]
        q = a.get("query") or " | ".join(str(x) for x in a.get("queries") or [])
    if not q and isinstance(item.get("arguments"), Mapping):
        q = item["arguments"].get("query") or item["arguments"].get("search_query")
    return " ".join(str(q or "").split())[:500]


# Whether an item is a webSearch whose action is a search (or has no type); Codex's
# openPage and findInPage actions are not searches.
def is_search(item: Mapping) -> bool:
    a = item.get("action") if isinstance(item.get("action"), Mapping) else {}
    return item.get("type") == "webSearch" and a.get("type") in (None, "search", "other")


# Returns a URL normalized for comparing citations: no fragment, no trailing slash or
# punctuation, scheme and host in lower case.
def _same(url: str) -> str:
    u = str(url or "").split("#", 1)[0].rstrip(".,;:!?'\"*_>")
    head, sep, rest = u.partition("://")
    host, slash, path = rest.partition("/")
    return (head.lower() + sep + host.lower() + slash + path).rstrip("/")


# A markdown link's target, whose own parentheses are kept
# (``[Python](https://en.wikipedia.org/wiki/Python_(language))``).
MD_LINK = re.compile(r"\]\((https?://(?:[^()\s]|\([^()\s]*\))+)\)")


# Returns the URLs of hits (in their order) that the answer names, as plain text or as a
# markdown link, in text or in more (the runtime's own cited summary). A URL the search
# did not return is never a citation.
def cited(text: str, hits: Iterable[Hit], *more: str) -> list[str]:
    named: set[str] = set()
    for t in (text, *more):
        t = str(t or "")
        named |= {_same(u) for u in URL.findall(t)}
        named |= {_same(u) for u in MD_LINK.findall(t)}
    return [h.url for h in hits if _same(h.url) in named]


# Returns what a runtime's account of a search says beside its result list: the text
# after each JSON list that follows "Links:" in Claude Code's result, and the string parts
# of its structured results. Never the links list itself.
def cited_texts(item: Mapping) -> list[str]:
    out: list[str] = []
    text = str(item.get("text") or "")
    for m in re.finditer(r"Links:\s*", text):
        chunk = text[m.end():].lstrip()
        try:
            _value, end = json.JSONDecoder().raw_decode(chunk)
        except ValueError:
            continue
        out.append(chunk[end:])
    st = item.get("structured")
    if isinstance(st, Mapping) and isinstance(st.get("results"), list):
        out += [x for x in st["results"] if isinstance(x, str)]
    return out


# Returns a webSearch item as a SearchResult of engine, with cost 0 (a subscription's
# search is not billed per call) and the current time.
def result_of(item: Mapping, engine: str) -> SearchResult:
    hits = tuple(hits_of(item))
    return SearchResult(query=query_of(item), backend=engine, hits=hits, cost_usd=0.0,
                        searched_at=_now(), status=200)


# Returns what a failed native search was, in the record's words
# (harness.research.refusals.kind_of).
def failure_kind(message: str) -> str:
    from harness.providers.search.refusals import kind_of

    return kind_of(message)
