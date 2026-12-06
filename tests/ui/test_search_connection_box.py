# tests/ui/test_search_connection_box.py
# Purpose: Checks the run's Search connection line (harness.ui.search_view.connection).
# Used by: pytest (scripts/run_tests.py collects it).
#
# The line says the route each agent that may search will actually use, from the same
# resolutions as the agent cards: a shared route once, differing routes per agent, and routed
# only when every one has a route. The connections are SIMULATED
# (tests/support/team_world.routes). Nothing is sent to any provider.

from __future__ import annotations

from harness.ui import search_view

CLAUDE = "Claude subscription search (Claude Code WebSearch)"


# search_view.connection names only agents that may search, says a shared route once and
# differing routes per agent, and reports routed only when every one has a route.
def test_the_connection_line_comes_from_the_cards_resolutions(monkeypatch):
    # Returns an agent card entry with its route words and a resolution that is ok on
    # route rid, or not ok.
    def agent(aid, name, words, ok=True, rid="claude-code"):
        return {"agent": aid, "name": name, "route_words": words,
                "resolution": {"ok": ok, "route": {"id": rid} if ok else None}}

    pol = {"agents": [{"agent": "research", "search": True}, {"agent": "builder", "search": True},
                      {"agent": "security-reviewer", "search": False}]}
    a = [agent("research", "Research", f"Automatic → {CLAUDE}"),
         agent("builder", "Builder", f"Automatic → {CLAUDE}"),
         agent("security-reviewer", "Security reviewer", "no search route", ok=False)]
    from tests.support import team_world as tw

    rts = tw.routes(monkeypatch, connected=("claude-code", "chatgpt"))
    got = search_view.connection(a, pol, rts)
    assert got["line"] == f"Each agent that may search: Automatic → {CLAUDE}" and got["routed"]
    a[1] = agent("builder", "Builder", "its own connection, ChatGPT plan search (Codex)", rid="chatgpt")
    got = search_view.connection(a, pol, rts)
    assert got["line"] == (f"Research: Automatic → {CLAUDE}; Builder: its own connection, "
                           "ChatGPT plan search (Codex)") and got["billing"] == ""
    a[0] = agent("research", "Research", "no search route", ok=False)
    assert search_view.connection(a, pol, rts)["routed"] is False
    assert search_view.connection(a, {"agents": []}, rts) == {"line": "", "routed": False,
                                                            "billing": ""}
