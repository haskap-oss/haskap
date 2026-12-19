# tests/research_vision/test_search_backend_usage.py
# Purpose: Checks how Haskap's searches and the provider backend searches behind them
#   are recorded, worded on cards and Settings, and where an absolute cap is required.
# Used by: pytest (scripts/run_tests.py collects it).
#
# One of Haskap's searches is one call of a search tool; Claude Code's one
# WebSearch call may run up to 8 backend searches inside Anthropic's request,
# which Haskap cannot cap. The integration side (the pinned Claude Code and
# Codex against stand-ins) is tested in tests/subscriptions/test_search_backend.py.

from __future__ import annotations

import re
from pathlib import Path

import pytest

from harness.providers.search import routes, search_usage
from harness.providers.search.helper_search import SearchCounter
from harness.subscription import search_cap


# Returns: A search record on connection conn with the backend usage
#   search_usage.backend_of derives from item.
def _rec(conn: str, item: dict | None = None, *, searches: int = 1, sent: bool = True) -> dict:
    return {"kind": "search", "connection": conn, "agent": "rnd_compare",
            "at": "2026-10-16T10:00:00+00:00", "query": "q", "result_count": 1,
            "usage": {"searches": searches, "confirmed": True,
                      **search_usage.backend_of(item or {}, conn, sent=sent)}}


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
                      (routes.COPILOT, routes.BEST_EFFORT): False,
                      **{(c, routes.HARD): True for c in routes.PAID_ROUTES}}
    # The route classifications themselves.
    assert routes.enforcement(routes.CLAUDE).kind == routes.HARD
    assert routes.enforcement(routes.CHATGPT, "gpt-5.5").under_strict == routes.STRICT_DISABLED
    assert routes.enforcement(routes.CHATGPT, "gpt-6").under_strict == routes.STRICT_CHECKED


# ------------------------------------------------------------------ the run's one line


# Words that would state a backend maximum, or a cap, as Haskap's.
_CAP_CLAIM = re.compile(r"\b(at most|no more than|capped at|limited to|maximum of)\b",
                        re.IGNORECASE)


# The search settings say nothing of strict limits now (retired with the search limits), and
# claim no cap.
def test_the_search_settings_have_no_strict_line_and_claim_no_cap(monkeypatch, tmp_path):
    from harness.ui import search_settings_view

    monkeypatch.setenv("XDG_CONFIG_HOME", str(tmp_path / "cfg"))
    v = search_settings_view.view({})
    assert "strict_line" not in v and "strict" not in v and "limit_per_run" not in v
    assert not _CAP_CLAIM.search(" ".join(str(v.get("agent_line") or "").split()))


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


# ------------------------------------------------------------------ the run's pages


# docs/guides/research.md says backend searches are not capped and quotes the run line's
# wording.
@pytest.mark.parametrize("path", ["docs/guides/research.md"])
def test_the_docs_say_the_backend_searches_are_not_capped(path):
    text = " ".join((Path(__file__).resolve().parents[2] / path).read_text(encoding="utf-8").split())
    assert "backend searches are not capped" in text
    assert "`max_uses` 8" in text
    assert "Claude did not report its backend searches (up to 8 each)" in text
