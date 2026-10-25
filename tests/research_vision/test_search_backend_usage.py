# tests/research_vision/test_search_backend_usage.py
# Purpose: Checks how Haskap's searches and the provider backend searches behind them
#   are recorded, summed into the run's one line, worded on cards and Settings, and
#   where an absolute cap is required.
# Used by: pytest (scripts/run_tests.py collects it).
#
# One of Haskap's searches is one call of a search tool; Claude Code's one
# WebSearch call may run up to 8 backend searches inside Anthropic's request,
# which Haskap cannot cap. The integration side (the pinned Claude Code and
# Codex against stand-ins) is tested in tests/subscriptions/test_search_backend.py.

from __future__ import annotations

import json
import re
from pathlib import Path

import pytest

from harness.research import routes, search_usage
from harness.research.helper_search import SearchCounter
from harness.subscription import search_cap


# Returns: A search record on connection conn with the backend usage
#   search_usage.backend_of derives from item.
def _rec(conn: str, item: dict | None = None, *, searches: int = 1, sent: bool = True) -> dict:
    return {"kind": "search", "connection": conn, "agent": "rnd_compare",
            "at": "2026-10-16T10:00:00+00:00", "query": "q", "result_count": 1,
            "usage": {"searches": searches, "confirmed": True,
                      **search_usage.backend_of(item or {}, conn, sent=sent)}}


# Asserts that line holds each of facts.
def _says(line: str, *facts: str) -> None:
    assert all(f in line for f in facts), (facts, line)


# Returns: A Claude Code search record whose item reports n backend searches, or none
#   when n is None.
def _claude(n: int | None) -> dict:
    return _rec(routes.CLAUDE, {"structured": {"searchCount": n}} if n is not None else {})


# ------------------------------------------------------------------ what each record keeps

# Claude Code's reported count is kept with its maximum, a missing or failed count is
# "unknown", Codex counts its listed queries, and the one-search-per-call routes record
# one.
def test_each_route_records_its_backend_searches_or_says_they_are_unknown():
    # Claude Code's own count of one WebSearch call: reported, with the most
    # one call may run beside it (Haskap cannot cap them).
    u = _claude(3)["usage"]
    assert (u["backend_searches"], u["backend_basis"], u["backend_max"]) == (
        3, search_usage.REPORTED, routes.CLAUDE_BACKEND_MAX)
    # No count: unknown, never a guess, with the basis of the estimate.
    u = _claude(None)["usage"]
    assert (u["backend_searches"], u["backend_basis"], u["backend_max"]) == (
        "unknown", search_usage.UNKNOWN, 8)
    # A failed search's count is not known, whatever it says.
    assert search_usage.backend_of({"structured": {"searchCount": 2}}, routes.CLAUDE,
                                   sent=False)["backend_searches"] == "unknown"
    # Codex: the queries its item lists.
    u = search_usage.backend_of({"action": {"type": "search", "queries": ["a", "b", "c"]}},
                                routes.CHATGPT)
    assert (u["backend_searches"], u["backend_basis"]) == (3, search_usage.QUERIES)
    # One search per call where the tool runs one.
    for conn in (routes.KIMI_CODE, routes.GLM_CODING, routes.KIMI_PLATFORM):
        u = search_usage.backend_of({}, conn)
        assert (u["backend_searches"], u["backend_basis"]) == (1, search_usage.ONE_PER_CALL)
        assert "backend_max" not in u


# The enforcement table marks Claude Code and ChatGPT best-effort as unable to cap
# backend searches, and classifies the routes.
def test_the_route_table_says_which_routes_cannot_cap_backend_searches():
    capped = {(e.connection, e.kind): e.backend_capped for e in routes.ENFORCEMENT}
    assert capped == {(routes.CLAUDE, routes.HARD): False, (routes.GLM_CODING, routes.HARD): True,
                      (routes.KIMI_CODE, routes.HOOKED): True,
                      (routes.CHATGPT, routes.HOOKED): True,
                      (routes.CHATGPT, routes.BEST_EFFORT): False,
                      (routes.KIMI_PLATFORM, routes.HARD): True}
    # The route classifications themselves.
    assert routes.enforcement(routes.CLAUDE).kind == routes.HARD
    assert routes.enforcement(routes.CHATGPT, "gpt-5.5").under_strict == routes.STRICT_DISABLED
    assert routes.enforcement(routes.CHATGPT, "gpt-6").under_strict == routes.STRICT_CHECKED


# ------------------------------------------------------------------ the run's one line

# The run's line gives Haskap's count and Claude's reported backend total.
def test_the_runs_line_gives_haskaps_count_and_what_claude_reported():
    line = search_usage.line(search_usage.totals([_claude(3), _claude(4),
                                                   _rec(routes.KIMI_CODE)]))
    assert line == "3 searches by Haskap's count; Claude ran 7 backend searches (reported)."


# With counts missing, the line says Claude did not report and gives the most each may
# run; an older record without backend fields is read by its route's facts.
def test_with_nothing_reported_the_line_says_so_and_the_most_each_may_run():
    line = search_usage.line(search_usage.totals([_claude(None), _claude(None), _claude(None)]))
    _says(line, "3 searches by Haskap's count", "did not report its backend searches",
          "(up to 8 each)")
    mixed = search_usage.line(search_usage.totals([_claude(2), _claude(None)]))
    _says(mixed, "2 searches by Haskap's count", "reported 2 backend searches for 1 of its 2",
          "1 not reported", "(up to 8 each)")
    # A record an earlier build wrote (no backend fields): its route's facts.
    old = [{"kind": "search", "connection": routes.CLAUDE, "usage": {"searches": 1}},
           {"kind": "search", "connection": routes.KIMI_CODE, "usage": {"searches": 1}}]
    t = search_usage.totals(old)
    assert t["backend"]["kimi-code"]["reported"] == 1 and not t["backend"]["kimi-code"]["unknown"]
    line = search_usage.line(t)
    _says(line, "2 searches by Haskap's count", "Claude did not report", "(up to 8 each)")
    assert "Kimi" not in line, line


# Where each search is one backend search the line gives Haskap's count only, and no
# searches give an empty line.
def test_where_each_search_is_one_backend_search_the_line_adds_nothing():
    rows = [_rec(routes.KIMI_CODE), _rec(routes.GLM_CODING),
            _rec(routes.CHATGPT, {"action": {"type": "search", "queries": ["a", "b"]}},
                 searches=2)]
    assert search_usage.line(search_usage.totals(rows)) == "4 searches by Haskap's count."
    assert search_usage.line(search_usage.totals([])) == ""


# Words that would state a backend maximum, or a cap, as Haskap's.
_CAP_CLAIM = re.compile(r"\b(at most|no more than|capped at|limited to|maximum of)\b",
                        re.IGNORECASE)


# No route note, card or run line for an uncapped route words a backend maximum as a cap
# Haskap keeps.
def test_no_wording_states_a_backend_maximum_haskap_cannot_keep():
    for e in routes.ENFORCEMENT:
        if e.backend_capped:
            continue
        # The route table says it cannot cap them.
        assert re.search(r"cannot (lower|cap)|not (capped|bounded)", e.residual), e
    claude_card = routes.LIMIT_NOTES[routes.CLAUDE]
    assert "up to 8 backend searches" in claude_card and "Haskap cannot cap" in claude_card
    assert not _CAP_CLAIM.search(claude_card)
    # Every line the run can say for an uncapped route.
    for rows in ([_claude(3)], [_claude(None)], [_claude(1), _claude(None)],
                 [_rec(routes.CHATGPT, {}, searches=1)]):
        line = search_usage.line(search_usage.totals(rows))
        assert line and not _CAP_CLAIM.search(line), line
        assert "report" in line, line


# The strict-limits line in Settings says Claude's backend searches are not capped by
# any setting.
def test_the_strict_settings_line_says_claudes_backend_searches_are_not_capped(monkeypatch,
                                                                              tmp_path):
    from harness.ui import search_settings_view

    monkeypatch.setenv("XDG_CONFIG_HOME", str(tmp_path / "cfg"))
    line = " ".join(str(search_settings_view.view({}).get("strict_line") or "").split())
    assert "up to 8 backend searches, which no setting caps" in line
    assert not _CAP_CLAIM.search(line)


# ------------------------------------------------------------------ an absolute cap

# The paid search route is refused when it could run more backend searches than counted,
# however approved, while a Claude role keeps its own WebSearch under strict limits.
def test_a_route_that_cannot_cap_backend_searches_is_never_the_paid_route(monkeypatch):
    from tests.support import team_world as tw

    rts = {c: tw.route(c) for c in (*routes.SUBSCRIPTION_ROUTES, routes.KIMI_PLATFORM)}
    ok = routes.resolve(routes.CLAUDE, selected=routes.KIMI_PLATFORM, paid_approved=True,
                        cap_usd=1.0, rts=rts)
    assert ok.ok and ok.via == routes.PAID
    # Were Kimi Platform search able to run more than one backend search per
    # counted search, it would not be used however approved.
    import dataclasses

    swapped = tuple(dataclasses.replace(e, backend_max=3) if e.connection == routes.KIMI_PLATFORM
                    else e for e in routes.ENFORCEMENT)
    monkeypatch.setattr(routes, "ENFORCEMENT", swapped)
    no = routes.resolve(routes.CLAUDE, selected=routes.KIMI_PLATFORM, paid_approved=True,
                        cap_usd=1.0, rts=rts)
    assert not no.ok and "up to 3 backend searches" in no.refusal
    assert "Haskap cannot cap" in no.refusal
    # Included subscription search keeps subscription-first routing: a Claude
    # role searches with its own WebSearch, under strict limits too.
    own = routes.resolve(routes.CLAUDE, rts=rts, model="anthropic/claude-opus-5-5", strict=True)
    assert own.ok and own.via == routes.OWN and own.route.connection == routes.CLAUDE


# ------------------------------------------------------------------ several searches in one call

# A call listing several queries takes them all from the allowance or none, says why
# when refused, and the runtime is told how many it may still list.
def test_a_call_listing_several_queries_takes_them_all_or_none():
    run = SearchCounter(limit=5, used=2)
    a = search_cap.Allowance(4, run)
    assert a.start("c1", 3) and run.used == 5 and a.left() == 0
    a.stamp(item := {"id": "c1"})
    assert item["searches"] == 3 and item["budget"] == run.token
    # Past what is left: nothing taken.
    b = search_cap.Allowance(None, SearchCounter(limit=5, used=3))
    assert not b.start("c2", 3) and b.budget.used == 3 and b.why == "run"
    c = search_cap.Allowance(2, SearchCounter(limit=9))
    assert not c.start("c3", 3) and c.budget.used == 0 and c.why == "session"
    assert c.start("c4") and c.budget.used == 1
    # What the runtime is told: how many it may still list.
    assert "at most 2 queries" in search_cap.refused_note(2)
    assert search_cap.refused_note(0) == search_cap.REFUSED_NOTE


# A Codex search call not counted at its start is counted as its three queries when
# noted, on the record and the run's counter.
def test_a_codex_call_counted_as_its_queries_is_recorded_so(tmp_path):
    from harness.research import tools
    from harness.research.records import ResearchLog
    from harness.research.run import policy_for
    from harness.research.search import UnavailableSearch

    policy = policy_for({"parameters": {"search_limit": 6}}, UnavailableSearch())
    setup = tools.ResearchSetup(log=ResearchLog(tmp_path, agent="research"),
                                charge=lambda u, d: None, permit=lambda t, u: None,
                                web=frozenset({"fetch_url"}), policy=policy,
                                connection=routes.CHATGPT)
    handle = tools.install(setup)
    try:
        item = {"type": "webSearch", "id": "call_1", "status": "completed",
                "action": {"type": "search", "queries": ["a", "b", "c"]},
                "results": [{"title": "t", "url": "https://example.org/"}], "searches": 3}
        # Not taken from this counter as it started (no budget stamp): counted now.
        rec = tools.note_native(handle, item, routes.CHATGPT)
    finally:
        tools.uninstall(handle)
    assert rec["usage"]["searches"] == 3 and rec["usage"]["backend_searches"] == 3
    assert policy.counter.used == 3
    assert search_usage.of_run(tmp_path)["used"] == 3


# A Claude helper search records one Haskap search, Claude Code's reported three backend
# searches and Anthropic's usage count of two, and the line says all three.
def test_a_claude_helper_search_keeps_claude_codes_count_and_anthropics(monkeypatch):
    from tests.research_vision.test_search_routes import (
        ITEM,
        rts_of,
        session_factory,
    )

    item = {**ITEM, "structured": {"searchCount": 3}}
    session, _ = session_factory(items=[item], result={
        "status": "completed", "text": "", "usage": {}, "requests": 2,
        "runtime": {"web_search_requests": 2}})
    route = routes.route_for(routes.CLAUDE, rts_of(monkeypatch), with_refusal=False)
    from harness.research import helper_search as hs

    search = hs.RuntimeSearch(route, model="anthropic/claude-sonnet-5",
                              counter=SearchCounter(limit=5), session=session,
                              status=lambda: route)
    search.search("haskap", 2)
    u = search.last["usage"]
    assert (u["searches"], u["backend_searches"], u["backend_basis"], u["backend_max"],
            u["backend_reported"]) == (1, 3, search_usage.REPORTED, 8, 2)
    line = search_usage.line(search_usage.totals([{"kind": "search",
                                                   "connection": routes.CLAUDE, "usage": u}]))
    _says(line, "1 search by Haskap's count", "Claude ran 3 backend searches (reported)",
          "Anthropic's usage counted 2 searches")


# ------------------------------------------------------------------ the run's pages

# Activity's lines and summary and the research report's web search line say the counts
# in the same words.
def test_activity_and_the_research_report_say_it_in_one_line(tmp_path):
    from harness.specialists.engine import _research_section
    from harness.ui import search_activity

    rows = [_claude(3), _claude(None), _rec(routes.KIMI_CODE)]
    (tmp_path / "research.jsonl").write_text("".join(json.dumps(r) + "\n" for r in rows))
    lines = search_activity.lines(tmp_path)
    assert lines[0]["text"].endswith("1 result. Claude ran 3 backend searches for it (reported).")
    assert lines[1]["text"].endswith(
        "1 result. Claude did not report how many backend searches it ran (up to 8).")
    assert lines[2]["text"].endswith("1 result.")
    said = search_activity.summary(tmp_path)
    _says(said, "3 searches by Haskap's count", "reported 3 backend searches for 1 of its 2",
          "1 not reported", "(up to 8 each)")
    report = _research_section([], tmp_path)
    assert f"Web search: {said}" in report


# docs/research.md says backend searches are not capped and quotes the run line's
# wording.
@pytest.mark.parametrize("path", ["docs/research.md"])
def test_the_docs_say_the_backend_searches_are_not_capped(path):
    text = " ".join((Path(__file__).resolve().parents[2] / path).read_text().split())
    assert "Hard per call; backend searches not capped" in text
    assert "`max_uses` 8" in text
    assert "Claude did not report its backend searches (up to 8 each)" in text
