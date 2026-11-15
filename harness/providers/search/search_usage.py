# harness/providers/search/search_usage.py
# Purpose: Counts a run's web searches from its research records, the one rule for every total.
# Used by: harness.cli, harness.research.tools, harness.research.helper_search,
#   harness.research.planner_search, harness.specialists.engine and 1 other module.
#   Moved from harness.research.search_usage, kept there as a re-export of this module for the old
#   system until it is deleted.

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

from collections.abc import Iterable, Mapping
from pathlib import Path

FILE = "research.jsonl"
SEARCH_TOOLS = ("web_search", "search")


# Returns a record's usage mapping, or {} when it has none.
def _usage(row: Mapping) -> Mapping:
    u = row.get("usage")
    return u if isinstance(u, Mapping) else {}


# Returns value when it is a positive int (not a bool), else 0.
def _n(value) -> int:
    return value if isinstance(value, int) and not isinstance(value, bool) and value > 0 else 0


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


# Classifies one record for the provider's quota: "used" (sent and answered),
# "used_failed" (sent, then failed), "possibly_sent", "not_sent", or "" when it is not a
# search record.
def kind_of(row: Mapping) -> str:
    kind = row.get("kind")
    if kind == "search":
        return "used"
    if kind != "failure" or str(row.get("tool") or "") not in SEARCH_TOOLS:
        return ""
    u = _usage(row)
    if row.get("failure") == "limit":
        return "possibly_sent" if u.get("sent") == "unknown" or (
            "sent" not in u and "may already have sent" in str(row.get("reason") or "")) \
            else "not_sent"
    if _n(u.get("searches")) or float(row.get("cost_usd") or 0) > 0:
        return "used_failed"
    return "not_sent"


# Returns the searches one record counts against the run's limit: usage.searches (else 1)
# for used and used_failed records, else 0.
def count_of(row: Mapping) -> int:
    k = kind_of(row)
    if k == "used":
        return _n(_usage(row).get("searches")) or 1
    if k == "used_failed":
        return _n(_usage(row).get("searches")) or 1
    return 0


# Returns the run's research records as dicts; [] when there are none or they cannot be
# read.
def _rows(run_dir: Path) -> list[dict]:
    from harness.record.jsonl import read_jsonl

    try:
        return [r for r in read_jsonl(Path(run_dir) / FILE) if isinstance(r, dict)]
    except Exception:  # noqa: BLE001 - none recorded: none used
        return []


# Totals the searches of a list of records.
# Returns: {used (counted against the limit), failed_after_sending (part of used),
#   possibly_sent, not_sent, paid_usd (cost of records billed to the API or via the paid
#   route), by_connection, plan_units ("unknown"), calls (records that counted), backend
#   (per connection, from _add_backend)}.
def totals(rows: Iterable[Mapping]) -> dict:
    out = {"used": 0, "failed_after_sending": 0, "possibly_sent": 0, "not_sent": 0,
           "paid_usd": 0.0, "by_connection": {}, "plan_units": "unknown", "calls": 0,
           "backend": {}}
    for r in rows:
        k = kind_of(r)
        if not k:
            continue
        n = count_of(r)
        out["used"] += n
        if n:
            out["calls"] += 1
            _add_backend(out["backend"], r, n)
        if k == "used_failed":
            out["failed_after_sending"] += n
        elif k == "possibly_sent":
            out["possibly_sent"] += 1
        elif k == "not_sent":
            out["not_sent"] += 1
        if r.get("billing") == "api" or r.get("via") == "paid":
            out["paid_usd"] = round(out["paid_usd"] + float(r.get("cost_usd") or 0), 6)
        conn = str(r.get("connection") or r.get("backend") or "")
        if n and conn:
            out["by_connection"][conn] = out["by_connection"].get(conn, 0) + n
    return out


# Adds one counted record's backend searches to into[connection]: calls, searches,
# reported (the runtime's count), unknown (calls without a count), provider (the
# provider's own usage figure, where given), and uncapped and max for a route where one
# call may run several backend searches. A record without backend_searches is read with
# its route's facts (one when capped, else its backend_max).
# Side effects: updates into in place.
def _add_backend(into: dict, row: Mapping, n: int) -> None:
    u = _usage(row)
    conn = str(row.get("connection") or row.get("backend") or "")
    if "backend_searches" not in u:
        # A record without ``backend_searches`` (a helper search none of whose
        # searches completed, helper_search): what its route's facts say.
        from harness.providers.search import routes

        e = routes.enforcement(conn, "")
        u = {**u, "backend_searches": 1} if e is not None and e.backend_capped else {
            **u, **({"backend_max": e.backend_max} if e is not None else {})}
    b = into.setdefault(conn, {"calls": 0, "searches": 0, "reported": 0, "unknown": 0,
                               "provider": None, "uncapped": False, "max": None})
    b["calls"] += 1
    b["searches"] += n
    got = u.get("backend_searches")
    if isinstance(got, int) and not isinstance(got, bool):
        b["reported"] += got
    else:
        b["unknown"] += 1
    if isinstance(u.get("backend_reported"), int) and not isinstance(u["backend_reported"], bool):
        b["provider"] = (b["provider"] or 0) + u["backend_reported"]
    if "backend_max" in u:
        b["uncapped"] = True
        most = u["backend_max"] if isinstance(u["backend_max"], int) else None
        b["max"] = most if b["max"] is None else max(b["max"], most or 0)


_WHO = {"claude-code": "Claude", "chatgpt": "Codex"}
# Whose own usage figure a connection's ``backend_reported`` is.
_OWNER = {"claude-code": "Anthropic's usage", "chatgpt": "OpenAI's usage"}


# Returns "<n> <word>" with an English plural suffix when n is not 1.
def _plural(n: int, word: str) -> str:
    return f"{n} {word}" + ("" if n == 1 else "es" if word.endswith("h") else "s")


# Returns one plain line describing a run's searches (a totals() dict): Haskap's count,
# and, per connection where one search may run several backend searches Haskap cannot
# cap, how many the runtime reported or that it did not report them. "" when no search
# was counted. Backend numbers are only the runtime's own report.
def line(t: Mapping) -> str:
    used = int(t.get("used") or 0)
    if not used:
        return ""
    words = [_plural(used, "search") + " by Haskap's count"]
    from harness.providers.search import routes

    for conn, b in (t.get("backend") or {}).items():
        e = routes.enforcement(conn, "")
        if not b.get("uncapped") and (e is not None and e.backend_capped or not b.get(
                "unknown") and b.get("reported") == b.get("searches")):
            continue    # each of its searches was at most one backend search
        who = _WHO.get(conn, conn or "the provider")
        known, unknown, most = b["calls"] - b["unknown"], b["unknown"], b.get("max")
        ran = f"{who} ran {_plural(int(b['reported']), 'backend search')}"
        each = f"up to {most} each" if most else "not bounded"
        if not unknown:
            words.append(ran + " (reported)")
        elif not known:
            words.append(f"{who} did not report its backend searches ({each})")
        else:
            words.append(f"{who} reported {_plural(int(b['reported']), 'backend search')} for "
                         f"{known} of its {b['calls']} searches; {unknown} not reported ({each})")
        if b.get("provider") is not None and b["provider"] != b.get("reported"):
            words.append(f"{_OWNER.get(conn, 'the provider')} counted "
                         f"{_plural(b['provider'], 'search')}")
    return "; ".join(words) + "."


# Returns totals() of one run's own records.
def of_run(run_dir: Path) -> dict:
    return totals(_rows(run_dir))


# Returns run_dir and the runs it continues, nearest first (harness.record.lineage.dirs),
# or [run_dir] when the lineage cannot be read.
def lineage_dirs(run_dir: Path) -> list[Path]:
    from harness.record import lineage as runs

    run_dir = Path(run_dir)
    try:
        return runs.dirs(run_dir)
    except Exception:  # noqa: BLE001 - an unreadable record: this run alone
        return [run_dir]


# Returns totals() of a run and every run it continues: what the run has used across
# its resumes.
def of_lineage(run_dir: Path) -> dict:
    rows: list[dict] = []
    for d in lineage_dirs(run_dir):
        rows += _rows(d)
    return totals(rows)


# Returns the searches a resumed run starts with as used: those of the run it continues
# (resumed_from, a run directory name under runs_root) and of that run's lineage. 0 for a
# fresh run, or for a resumed_from that is not a plain directory name.
def before(runs_root: Path, resumed_from: str) -> int:
    if not resumed_from or "/" in resumed_from or resumed_from in (".", ".."):
        return 0
    return of_lineage(Path(runs_root) / resumed_from)["used"]
