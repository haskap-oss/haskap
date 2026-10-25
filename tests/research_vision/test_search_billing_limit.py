# tests/research_vision/test_search_billing_limit.py
# Purpose: Checks two search details: Kimi Code search's billing note about Extra Usage
#   past the membership limit, and that a helper search keeps only the results asked
#   for.
# Used by: pytest (scripts/run_tests.py collects it).
#
# Kimi Code search is included in the membership, but past the membership limit
# a search may be charged to the Extra Usage balance, which Haskap cannot read;
# the shared record (harness.research.routes) says so, and every surface that
# shows a route's billing reads it there (harness.ui.search_view, the
# recommended setup's search line). The requested limit bounds what the agent
# is shown and what is recorded, with the number the engine returned kept as
# engine_result_count, and citations stay a subset of the recorded results.
# Stand-ins only: no request leaves this machine.

from __future__ import annotations

import json

import pytest

from harness.research import routes
from harness.research.tools import HaskapWebSearchAction, WebSearchExecutor
from harness.runtime import recommend as rc
from harness.ui import search_view
from tests.research_vision.test_search_routes import (
    _rows,
    _setup,
    rts_of,
    session_factory,
)

NOTE = ("If Extra Usage is on in your Kimi account, searches past the membership limit may be "
        "charged to its Extra Usage balance; Haskap can't read that setting.")


# Kimi Code search is Included with the Extra Usage note on its route, row and the
# recommended setup's line; on its providers card the note is the card's one Warning, so
# the search line does not repeat it; other subscriptions' search has no note, and without
# Kimi Code the setup line names none.
def test_kimi_code_search_says_what_past_the_membership_limit_may_be_charged_to(monkeypatch):
    rts = rts_of(monkeypatch)
    kimi = routes.route_for("kimi-code", rts)
    assert kimi.billing == routes.INCLUDED and kimi.billing_note == NOTE
    assert "Extra Usage" in kimi.billing_words and "Extra Usage" in kimi.view()["billing_note"]
    # Every surface reads the one record: the route row, the providers card,
    # a team's line, and the recommended setup's search line.
    row = {r["id"]: r for r in search_view.route_rows(rts)}["kimi-code"]
    assert row["billing_line"] == "Included in your Kimi Code membership usage. " + NOTE
    assert search_view.card("kimi-code", rts)["line"] == (
        "Web search: included in your Kimi Code membership usage."
        + " Not yet confirmed for this sign-in. " + routes.LIMIT_NOTES["kimi-code"])
    [aux] = rc.aux_routes(rts, research=True)
    line, gap = rc.search_aux_line(aux, excluded=True)
    assert not gap and "Kimi Code membership search" in line and line.endswith(NOTE)
    # The other subscriptions' search is included with nothing more to say.
    for c in ("chatgpt", "claude-code", "glm-coding"):
        r = routes.route_for(c, rts)
        assert r.billing_note == "" and "Extra Usage" not in search_view.billing_line(r)
    # Kimi Code not selectable: the setup's search line names no Extra Usage.
    rts_off = rts_of(monkeypatch, connected=("chatgpt", "claude-code", "kimi"))
    [aux] = rc.aux_routes(rts_off, research=True)
    assert "Extra Usage" not in rc.search_aux_line(aux, excluded=True)[0]


# Returns: A JSON list of n result links.
def _links(n: int) -> str:
    return json.dumps([{"title": f"Result {i}", "url": f"https://example.org/r{i}"}
                       for i in range(1, n + 1)])


# A helper search asked for 3 results that got 9 records and shows only the first 3,
# keeps engine_result_count 9, and cites only a recorded result.
@pytest.mark.usefixtures("web_search_on")
def test_a_helper_search_keeps_only_the_results_asked_for_and_says_how_many_came(
        monkeypatch, tmp_path):
    rts = rts_of(monkeypatch)
    item = {"type": "webSearch", "id": "ws1", "tool": "WebSearch", "query": "haskap",
            "status": "completed",
            "text": 'Web search results for query: "haskap"\n\nLinks: ' + _links(9)}
    # The helper's answer cites one kept result and one past the limit.
    session, _ = session_factory(items=[item], result={
        "status": "completed", "requests": 2, "usage": {"inputTokens": 1, "outputTokens": 1},
        "text": "1. https://example.org/r2\n2. https://example.org/r7"})
    setup, _ = _setup(tmp_path, rts, {"search_connection": "claude-code"}, session)
    out = WebSearchExecutor(setup)(HaskapWebSearchAction(query="haskap", limit=3))
    assert not out.is_error, out.text
    [row] = _rows(tmp_path)
    assert row["result_count"] == 3 and len(row["results"]) == 3
    assert [r["url"] for r in row["results"]] == [f"https://example.org/r{i}" for i in (1, 2, 3)]
    assert row["engine_result_count"] == 9
    # Citations: only what was recorded.
    assert row["citations"] == ["https://example.org/r2"]
    assert set(row["citations"]) <= {r["url"] for r in row["results"]}
    # The agent is shown the same three.
    assert "3 results" in out.text and "https://example.org/r3" in out.text
    assert "https://example.org/r4" not in out.text


# A search that returns fewer results than its limit is recorded as returned.
@pytest.mark.usefixtures("web_search_on")
def test_a_search_within_its_limit_is_recorded_as_returned(monkeypatch, tmp_path):
    rts = rts_of(monkeypatch)
    item = {"type": "webSearch", "id": "ws1", "tool": "WebSearch", "query": "haskap",
            "status": "completed",
            "text": 'Web search results for query: "haskap"\n\nLinks: ' + _links(2)}
    session, _ = session_factory(items=[item], result={
        "status": "completed", "requests": 2, "usage": {"inputTokens": 1, "outputTokens": 1},
        "text": "See https://example.org/r1"})
    setup, _ = _setup(tmp_path, rts, {"search_connection": "claude-code"}, session)
    assert not WebSearchExecutor(setup)(HaskapWebSearchAction(query="haskap", limit=5)).is_error
    [row] = _rows(tmp_path)
    assert (row["result_count"], row["engine_result_count"]) == (2, 2)
    assert row["citations"] == ["https://example.org/r1"]
