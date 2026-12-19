# tests/ui/test_result_checks_ui.py
# Purpose: Checks in a real Chrome the run page's section of Haskap's checks of its results
#   (page/entry_run.js entryRunChecks, harness.ui.host_runs.result_checks_of): each check
#   (a review by another model family not made, quotations not found with their claimed
#   sources, a check step's findings) with how it ended and what it found, none of them as a
#   line under "What happened"; the decision box saying the result was not reviewed; nothing
#   scrolling sideways on a phone. A host-written run folder stands in for the host.
# Used by: pytest (scripts/run_tests.py collects it).

from __future__ import annotations

import json

import pytest

from harness.runtime import confine
from harness.ui import host_runs
from tests.journeys.test_ui_journey import CAN, CHROME, WHY
from tests.ui.test_entry_run_ui import _fake_host, _page

pytestmark = [pytest.mark.browser,
              pytest.mark.skipif(CHROME is None, reason="no headless Chrome here"),
              pytest.mark.skipif(not CAN, reason=f"no sandbox here: {WHY}"),
              pytest.mark.skipif(confine.abi() < 6, reason="no Landlock ABI 6")]

NOT_REVIEWED = ("No model of another family than the one that made it (anthropic) is "
                "connected, so no independent review was made.")
CHECKS = [
    {"ts": "2026-11-14T10:00:03Z", "event": "host_result_check", "node": "check", "visit": 1,
     "check": "review", "status": "not_reviewed", "detail": NOT_REVIEWED, "model": "",
     "items": []},
    {"ts": "2026-11-14T10:00:03Z", "event": "host_result_check", "node": "check", "visit": 1,
     "check": "quotes", "status": "failed", "model": "",
     "detail": "report of run: 1 of 2 quotation(s) are not in the source they cite",
     "items": [{"quote": "recall rose on every benchmark", "source": "paper.md",
                "why": "not found in it"}]},
    {"ts": "2026-11-14T10:00:04Z", "event": "host_result_check", "node": "links", "visit": 1,
     "check": "findings", "status": "failed", "model": "",
     "detail": "lychee found 1 finding (1 error); 1 at warning or above fail the check",
     "items": [{"rule": "broken-link", "level": "error", "where": "README.md:4",
                "message": "docs/missing.md: Not found"}]}]


def test_the_run_page_shows_haskaps_checks_in_a_section_of_their_own(journey, tmp_path,
                                                                    monkeypatch):
    from harness.runtime import child_reaper
    from tests.ui.test_entry_start import _waiting

    state = journey["state"]
    state.host_runs_root = tmp_path / "host-runs"
    _fake_host(state, state.host_runs_root)
    monkeypatch.setattr(child_reaper, "watch", lambda proc: None)
    d = _waiting(state.host_runs_root, "host-checks1")
    with open(d / "audit.jsonl", "a", encoding="utf-8") as fh:
        fh.write("".join(json.dumps(r) + "\n" for r in CHECKS))
    status = json.loads((d / "host" / "status.json").read_text(encoding="utf-8"))
    (d / "host" / "status.json").write_text(json.dumps({**status, "not_reviewed": NOT_REVIEWED}), encoding="utf-8")
    assert [c["check"] for c in host_runs.result_checks_of(d)] == ["review", "quotes",
                                                                    "findings"]
    page = _page(journey, tmp_path)
    try:
        page.js("location.hash = '#entryrun/host-checks1';"
                " await until(() => document.querySelector('[data-part=ws-open][data-state]'), 20000);"
                " wsPanel || document.querySelector('[data-part=ws-open]').click(); document.querySelector('[data-part=ws-tab][data-tab=deliverables]').click();"
                " await until(() => document.querySelector('[data-part=entry-run-checks] li'), 20000);"
                " return 1")
        got = page.js("""const p = document;
            const box = p.querySelector('[data-part=entry-run-checks]');
            return {rows: [...box.querySelectorAll(':scope > ul > li')].map(l => [l.dataset.check, l.dataset.status, l.innerText]),
              said: p.querySelector('[data-part=entry-run-not-reviewed]').innerText}""")
        got["events"] = page.js("""document.querySelector('[data-part=ws-tab][data-tab=activity]').click();
            return [...document.querySelectorAll('[data-part=activity-list] li[data-event]')].map(l => l.innerText)""")
        assert got["events"], got
        rows = {c: (s, t) for c, s, t in got["rows"]}
        assert set(rows) == {"review", "quotes", "findings"}
        assert "Not reviewed" in rows["review"][1] and "No model of another family" in rows["review"][1]
        assert "Did not pass" in rows["quotes"][1]
        assert '"recall rose on every benchmark" (cited: paper.md): not found in it' in rows["quotes"][1]
        assert "error broken-link at README.md:4" in rows["findings"][1]
        assert not any("broken-link" in e or "Quotation" in e for e in got["events"])
        assert got["said"].startswith("Not reviewed: No model of another family")
        page.size(390, 844)
        assert not page.js("return document.documentElement.scrollWidth > innerWidth + 1")
        assert not page.errors, page.errors
    finally:
        page.close()
