# tests/ui/test_search_backend_ui.py
# Purpose: Checks that a run's Activity gives Haskap's count of its searches and the
#   backend searches Claude reported running for them.
# Used by: pytest (scripts/run_tests.py collects it).
#
# In Chrome: one line per search, then one line for the run.
# The connections are simulated (tests.support.team_world, through the world fixture of
# tests/ui/test_search_ui.py); nothing is sent to any provider. HASKAP_TEST_SHOTS names
# a directory for the screenshot (labelled -standin).

from __future__ import annotations

import json
import time
from datetime import datetime, timedelta
from pathlib import Path

from tests.ui.test_search_ui import _page, _shot, pytestmark, world  # noqa: F401


# Three Claude Code searches (4 and 3 backend searches reported, one not reported) read
# as one line each and a closing summary line with Haskap's count, Claude's reported
# total and the unreported one.
def test_activity_gives_haskaps_count_and_claudes_backend_searches(world, tmp_path):  # noqa: F811
    from harness.record import events
    from tests.execution.test_request_bound import Run

    run = Run(Path(world["state"].runs_root), "run-search-backend")
    run.audit.record(events.Plan(tickets=[{"id": "T-1", "problem": "p", "expected_files": [],
                                           "definition_of_done": "d"}], ticket_path="t.md"))
    run.audit.record(events.RoleStarted(stage="compare", role="rnd_compare", ticket_id="T-1"))
    at = datetime.fromisoformat(next(e["ts"] for e in run.events()
                                     if e["event"] == "role_started"))

    # Returns one research.jsonl search row on the Claude Code search route, `ms`
    # milliseconds after the research role started, with two results and `usage` merged
    # into its usage.
    def row(ms, query, usage):
        return {"kind": "search", "agent": "rnd_compare",
                "at": (at + timedelta(milliseconds=ms)).isoformat(), "query": query,
                "connection": "claude-code", "route": "claude-code-search", "via": "own",
                "billing": "included", "result_count": 2,
                "results": [{"title": f"r{i}", "url": f"https://example.org/{i}"} for i in range(2)],
                "usage": {"searches": 1, "confirmed": True, **usage}}

    rows = [row(100, "csv library 2026", {"backend_searches": 4, "backend_basis": "runtime_reported",
                                          "backend_max": 8}),
            row(200, "csv quoting rules", {"backend_searches": 3,
                                           "backend_basis": "runtime_reported", "backend_max": 8}),
            row(300, "csv errata", {"backend_searches": "unknown", "backend_basis": "unknown",
                                    "backend_max": 8})]
    (run.dir / "research.jsonl").write_text("".join(json.dumps(r) + "\n" for r in rows))
    time.sleep(0.5)
    run.audit.record(events.RoleEnded(stage="compare", role="rnd_compare", outcome="ok", detail="",
                                      ticket_id="T-1"))
    page = _page(world, tmp_path, f"/#run/{run.run_id}")
    try:
        got = page.js("await until(() => document.querySelector('[data-part=search-summary]'), 30000);"
                      " return {lines: [...document.querySelectorAll('[data-part=search-line]')]"
                      ".map(li => li.innerText), summary: document.querySelector("
                      "'[data-part=search-summary]').innerText, last: [...document.querySelectorAll("
                      "'[data-part=search-line], [data-part=search-summary]')].pop().dataset.part}")
        assert "Claude ran 4 backend searches for it (reported)." in got["lines"][0]
        assert "Claude did not report how many backend searches it ran (up to 8)." in got["lines"][2]
        assert got["summary"] == ("Web search: 3 searches by Haskap's count; Claude reported 7 "
                                  "backend searches for 2 of its 3 searches; 1 not reported (up "
                                  "to 8 each).")
        assert got["last"] == "search-summary"
        _shot(page, "search-backend-summary-standin.png", "[data-part=search-line]")
        assert page.errors == [], page.errors
    finally:
        page.quit()
