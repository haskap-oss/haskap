# tests/ui/test_evidence_page.py
# Purpose: Checks the run page's words for Haskap's evidence rules, in Chrome.
# Used by: pytest (scripts/run_tests.py collects it).
#
# A criterion shown by the run's own records (a delegation requirement) says so, with
# what was recorded; one only a reviewer vouches for says that it is not shown met. A
# browser assertion that passed on a field's HTML attribute after the field was typed
# into reads "held, not counted" with the reason; a legitimate attribute check says why
# it stands.
# The run's records are SIMULATED (tests/support/completeness_world over the GitHub
# stand-in's run). HASKAP_TEST_SHOTS names a directory for screenshots (preview).

from __future__ import annotations

import json
from pathlib import Path

import pytest

from harness.specialists import browser_worker
from tests.support.browser import CHROME
from tests.support.shots import shots_folder

SHOTS = shots_folder("evidence-page")

CRITERIA = [
    {"id": "AC1", "text": "Typing a note and pressing Add shows it in the list and clears the field",
     "status": "covered", "basis": "test", "verified_by": "haskap:tests", "notes": [],
     "evidence": [{"kind": "test", "test": "tests/test_accept.py::test_add", "origin": "acceptance",
                   "result": "passed"},
                  {"kind": "check", "name": "Browser acceptance", "result": "passed",
                   "detail": "1 recorded assertion(s); 1 more not counted: they checked a field's "
                             "HTML attribute, not what it holds"}]},
    {"id": "AC2", "text": "The page work is delegated to a nested lead builder",
     "status": "covered", "basis": "execution", "verified_by": "haskap:records", "notes": [],
     "evidence": [{"kind": "execution", "name": "The run's delegation records", "result": "passed",
                   "detail": "2 of 2 recorded delegation condition(s) met; nested lead(s): "
                             "builder-a--lead-builder",
                   "facts": [("round 1, builder-a: met (1 integrated helper change (required: 1)); "
                             "gave d1 (lead-builder, integrated): build the page")]}]},
    {"id": "AC3", "text": "The README says how to run it", "status": "review_only",
     "basis": "review", "verified_by": "", "notes": [],
     "evidence": [{"kind": "review", "role": "architecture_reviewer", "result": "verified"}]},
]
ASSERTIONS = [
    {"id": "A1", "kind": "assert_text", "passed": True, "selector": "#list", "expected": "First note",
     "actual": "First note"},
    {"id": "A2", "kind": "assert_count", "passed": True, "selector": "input[value='First note']",
     "expected": 0, "actual": 0, "not_evidence": True, "note": browser_worker.VALUE_ATTR_WARNING,
     "value_attr": {"verdict": "warning", "why": browser_worker.VALUE_ATTR_WARNING,
                    "fields": [{"field": "input#note-text", "attribute": None, "current": "",
                                "typed": True}]}},
    {"id": "A3", "kind": "assert_count", "passed": True, "selector": "#title[value='Untitled']",
     "expected": 1, "actual": 1,
     "value_attr": {"verdict": "kept", "why": browser_worker.VALUE_ATTR_KEPT, "fields": []}},
]
ANSWER = {"checks": [{"criterion": "AC1", "assertions": ["A1", "A2"], "outcome": "checked"}]}


# Adds a browser acceptance SpecialistChecked record (ASSERTIONS, ANSWER) before the
# run's gate event and marks the run's criteria as CRITERIA.
# Side effects: rewrites the run's audit.jsonl and its completeness records.
def _with_records(run_dir: Path) -> None:
    from harness.record import events
    from tests.support.completeness_world import make_incomplete

    lines = [json.loads(x) for x in (run_dir / "audit.jsonl").read_text().splitlines()]
    gate = next(e for e in lines if e["event"] == "gate")
    build = next(e for e in lines if e["event"] == "build" and e["branch"] == gate["branch"])
    cid = build.get("candidate_id") or "candidate-a"
    rec = events.SpecialistChecked(
        ticket_id=gate["ticket_id"], round=gate["round"], stage="acceptance",
        role="browser_acceptance", profile="browser-acceptance@1", revision="a" * 40,
        outcome="passed", authority="blocking", blocking=False,
        summary=("All 3 assertions held. 1 of them (A2) checked a field's value attribute after it "
                 "was typed into or changed by script, which does not show what the field holds: "
                 "not counted as evidence."),
        candidate_id=cid, assertions=ASSERTIONS, answer=ANSWER, label="Browser acceptance")
    at = lines.index(gate)
    lines[at:at] = [{**rec.to_record(run_dir.name), "ts": gate["ts"]}]
    (run_dir / "audit.jsonl").write_text("".join(json.dumps(e) + "\n" for e in lines))
    make_incomplete(run_dir, CRITERIA)


# The live API and the Review tab say a criterion shown by records, a reviewer-only
# criterion as not shown met, and a value-attribute pass as "held, not counted" while a
# kept attribute check holds.
@pytest.mark.browser
@pytest.mark.skipif(CHROME is None, reason="no headless Chrome here")
@pytest.mark.parametrize("size", ["desktop"])
def test_records_reviews_and_hollow_passes_are_said_as_what_they_are(ui, tmp_path, size):
    from tests.support import signin
    from tests.support.browser import Page
    from tests.support.github_world import get

    _with_records(ui["world"]["run_dir"])
    live = get(ui, "/api/run/run-1/live")
    c = live["completeness"]
    assert c["headline"] == "Ready for your review: 1 criterion needs verification"
    assert [x["label"] for x in c["criteria"]] == [
        "Covered", "Shown by the run's records", "A reviewer's account only: not shown met"]
    w, h = {"desktop": (1280, 900), "phone": (390, 844)}[size]
    page = Page(tmp_path / "chrome", w, h)
    try:
        signin.open_signed_in(page, ui, "/#run/run-1")
        # The criteria are the Review tab's checklist, each with its evidence in its Details.
        page.js("await until(() => document.querySelector('[data-part=completeness]'), 30000);"
                " selectTab('review'); await new Promise(r => setTimeout(r, 300)); return 1")
        box = page.js("const b = document.querySelector('[data-part=completeness]');"
                      " const rows = [...b.querySelectorAll('[data-part=criterion]')];"
                      " return {missing: rows.filter(li => li.dataset.status !== 'covered').map(li => li.querySelector('.ck-head').textContent),"
                      " list: rows.map(li => [li.dataset.status, li.textContent])}")
        assert box["missing"] == ["AC3: reviewer-supported only · The README says how to run it"], box
        assert box["list"][1][0] == "covered" and ": verified" in box["list"][1][1]
        assert "Supported by recorded execution evidence" in box["list"][1][1]
        assert "Recorded: round 1, builder-a: met" in box["list"][1][1]
        assert box["list"][2][0] == "review_only"
        if SHOTS.parts:
            SHOTS.mkdir(parents=True, exist_ok=True)
            page.js("document.querySelector('[data-part=completeness]').scrollIntoView(); return 1")
            page.shot(SHOTS / f"evidence-completeness-{size}-preview.png")
        page.js("document.getElementById('tab-review').click();"
                " await until(() => document.querySelector('table.spec-asserts'), 30000);"
                " const sp = document.querySelector('[data-part=specialist-check]');"
                " sp.closest('details.rv-sec').open = true; sp.querySelector('details.ck-more').open = true; return 1")
        rows = page.js("return [...document.querySelectorAll('table.spec-asserts tr')].slice(1)"
                       ".map(r => [...r.children].map(td => td.innerText))")
        by = {r[0].split(" ", 1)[0]: r for r in rows}
        assert by["A2"][3] == "held, not counted" and browser_worker.VALUE_ATTR_WARNING in by["A2"][2]
        assert by["A3"][3] == "held" and browser_worker.VALUE_ATTR_KEPT in by["A3"][2]
        assert by["A1"][3] == "held"
        if SHOTS.parts:
            page.js("document.querySelector('table.spec-asserts').scrollIntoView(); return 1")
            page.shot(SHOTS / f"evidence-assertions-{size}-preview.png")
        assert not page.errors, page.errors
    finally:
        page.close()
