# harness/ui/search_activity.py
# Purpose: Turns a run's recorded web searches, refusals and failures into plain Activity lines.
# Used by: harness.ui.reader.
#
# Plain Activity lines for a run's web searches, from its research.jsonl: one line per
# search an agent ran and per search that was refused or failed (who, the query, the
# route by the name harness.research.routes gives it, the result count, and for a
# failure the reason), and one per "limitation" record (research that went on or
# paused without a search result). Fetching a known URL is not a search and has no
# line. Reads the run's own file only.

from __future__ import annotations

import re
from collections.abc import Mapping
from pathlib import Path

from harness.research import routes

FILE = "research.jsonl"
# Older records name their engine by the backend that sent it.
_BACKEND_NAME = {"kimi": routes.KIMI_PLATFORM, "kimi-platform": routes.KIMI_PLATFORM}
_QUERY_MAX = 160


# Returns the display name of the route a search record went through, by its own
# fields: "connection" or "route" (a "-search" suffix ignored), else "engine", else an
# older record's "backend", else its "route_name" ("" when none).
def _route_name(rec: Mapping) -> str:
    found = {r.connection: r for r in routes.routes({}).values()}
    by_engine = {r.engine: r for r in found.values()}
    for key in ("connection", "route"):
        conn = str(rec.get(key) or "").removesuffix("-search")
        if conn in found:
            return found[conn].name
    engine = str(rec.get("engine") or "")
    if engine in by_engine:
        return by_engine[engine].name
    backend = str(rec.get("backend") or "")
    if backend in _BACKEND_NAME:
        return found[_BACKEND_NAME[backend]].name
    return str(rec.get("route_name") or "")


# Returns the agent's display name from names (by its base id before " of ", or its full
# id), else its id in words, else "An agent".
def _who(agent: str, names: Mapping[str, str]) -> str:
    base = agent.split(" of ")[0]
    return names.get(base) or names.get(agent) or (
        " ".join(re.split(r"[-_]+", base)).strip().capitalize() or "An agent")


# Returns the query on one line, cut to _QUERY_MAX characters with an ellipsis.
def _query(text: object) -> str:
    q = " ".join(str(text or "").split())
    return q if len(q) <= _QUERY_MAX else q[:_QUERY_MAX - 1] + "…"


# Returns a sentence about what one search ran at the provider when that is not simply
# one search (search_usage.backend_of's usage fields): the queries it listed, the
# backend searches the runtime reported, or that it did not report them (with the
# maximum when known); "" otherwise.
def _backend_words(rec: Mapping) -> str:
    u = rec.get("usage") if isinstance(rec.get("usage"), Mapping) else {}
    got, most = u.get("backend_searches"), u.get("backend_max")
    who = "Claude" if rec.get("connection") == routes.CLAUDE else "The provider"
    if u.get("backend_basis") == "queries_listed" and isinstance(got, int) and got > 1:
        return f" It listed {got} queries, counted as {got} searches."
    if "backend_max" not in u:
        return ""
    if isinstance(got, int) and not isinstance(got, bool):
        return (f" {who} ran {got} backend search{'' if got == 1 else 'es'} for it (reported)."
                if got != 1 else "")
    return (f" {who} did not report how many backend searches it ran"
            + (f" (up to {most})." if isinstance(most, int) else "."))


# Returns one line of the run's searches: Haskap's count and what the providers ran for
# them where that can be more (search_usage.line over search_usage.of_run).
def summary(run_dir: Path) -> str:
    from harness.research import search_usage

    return search_usage.line(search_usage.of_run(Path(run_dir)))


# Lists a run's searches as Activity entries.
# Inputs: names maps agent ids to display names.
# Returns: [{"ts", "agent", "who", "query", "route", "results", "failed", "refused",
#   "reason", "failure", "via", "text"}] sorted by ts, for "search" records, "failure"
#   records of the web_search or search tool, and "limitation" records; other records
#   are skipped and an unreadable file gives []. A ChatGPT route in a Codex mode is
#   marked "(cached index)" or "(live)".
def lines(run_dir: Path, *, names: Mapping[str, str] | None = None) -> list[dict]:
    from harness.record.jsonl import read_jsonl

    names = names or {}
    try:
        rows = read_jsonl(Path(run_dir) / FILE)
    except (OSError, ValueError):
        return []
    out = []
    for rec in rows:
        if not isinstance(rec, Mapping):
            continue
        kind = rec.get("kind")
        if kind == "search":
            failed = False
            query, results = _query(rec.get("query")), rec.get("results")
            count = rec.get("result_count")
            n = int(count) if isinstance(count, int) and not isinstance(count, bool) else (
                len(results) if isinstance(results, list) else 0)
            reason = ""
        elif kind == "failure" and str(rec.get("tool") or "") in ("web_search", "search"):
            failed = True
            query, n = _query(rec.get("query") or rec.get("target")), 0
            reason = " ".join(str(rec.get("reason") or "").split()).rstrip(".")
            if not reason and rec.get("failure"):
                reason = str(rec.get("failure"))
        elif kind == "limitation":
            # The research went on, or paused, without a search result: said
            # once, with why (harness.research.evidence_gate).
            agent = str(rec.get("agent") or "")
            reason = " ".join(str(rec.get("message") or "").split()).rstrip(".")
            out.append({"ts": str(rec.get("at") or ""), "agent": agent,
                        "who": _who(agent, names), "query": "", "route": "", "results": 0,
                        "failed": True, "refused": False, "reason": reason,
                        "failure": str(rec.get("code") or ""), "via": "",
                        "text": f"{_who(agent, names)} has no web search result to rest on"
                                + (f": {reason}." if reason else ".")})
            continue
        else:
            continue
        agent = str(rec.get("agent") or "")
        who, route = _who(agent, names), _route_name(rec)
        if route and rec.get("connection") == routes.CHATGPT and rec.get("mode") in (
                routes.CODEX_MODE, routes.CODEX_LIVE):
            # How fresh Codex's results are: its cached index, or live pages.
            route += " (cached index)" if rec.get("mode") == routes.CODEX_MODE else " (live)"
        refused = bool(rec.get("refused")) if failed else False
        if not failed:
            text = (f"{who} searched “{query}”" + (f" through {route}" if route else "") + ": "
                    + (f"{n} result{'' if n == 1 else 's'}" if n else "no results") + "."
                    + _backend_words(rec))
        else:
            text = (f"{who}'s search “{query}”" + (f" through {route}" if route else "") + " "
                    + ("was refused" if refused else "failed")
                    + (f": {reason}." if reason else "."))
        out.append({"ts": str(rec.get("at") or ""), "agent": agent, "who": who, "query": query,
                    "route": route, "results": n, "failed": failed, "refused": refused,
                    "reason": reason, "failure": str(rec.get("failure") or ""),
                    "via": str(rec.get("via") or ""), "text": text})
    out.sort(key=lambda x: x["ts"])
    return out
