# tests/ui/test_selector_correction_card.py
# Purpose: Checks the Browser acceptance card after a recorded selector correction.
# Used by: pytest (scripts/run_tests.py collects it).
#
# When the author corrected selectors that matched nothing and Haskap's replay held
# them, the card's Evidence shows each corrected assertion's own result with one short
# line, `selector corrected: old → new (reason)`, and the pre-correction failures only
# in the correction history (harness.ui.correction_view).
# The record itself is unchanged: the history is read from it.
# Synthetic records only (no real run's content). HASKAP_TEST_SHOTS names a directory
# for the page's screenshot (labelled -standin).

from __future__ import annotations

import json
import time

import pytest

from harness.record import events
from harness.ui import correction_view as cv
from harness.ui import reader
from tests.support import audit_fixture as af
from tests.support.browser import CHROME
from tests.support.shots import shots_folder

SHOTS = shots_folder("selector-correction-card")
OLD2, NEW2 = "button[aria-label='Filter by label']", "#label-filter"
OLD5, NEW5 = "label:has-text('Labels (comma-separated)') input", "#note-labels"
REASON2 = "the button's accessible name is 'Filter'; the id is stable"
REASON5 = "the field has no label element; its id is note-labels"


# Returns the recorded "not visible" failure line of assertion `a` with selector `sel`,
# as written before its correction.
def _before(a: str, sel: str) -> str:
    return f"assertion {a} (assert_visible {sel}): expected 'visible', found 'not visible'"


# As harness.specialists.runners (browser_acceptance and settle) records them.
EVIDENCE = [
    _before("A2", OLD2), _before("A5", OLD5),
    cv.REPLAYED_SAME,
    "the application started and became ready, and the page asked for nothing outside it",
    (f"assertion A2: selector corrected by its author from {OLD2!r} to {NEW2!r} ({REASON2}); "
     "Haskap's replay: passed"),
    (f"assertion A5: selector corrected by its author from {OLD5!r} to {NEW5!r} ({REASON5}); "
     "Haskap's replay: passed"),
]


# Builds one selector-correction record by the browser_acceptance author, replayed by
# Haskap with `result`.
def _correction(a, old, new, reason, result="passed", **kw):
    return {"assertion": a, "kind": "assert_visible", "old_selector": old, "new_selector": new,
            "reason": reason, "round": 1, "by": "browser_acceptance", "rerun_by": "haskap",
            "result": result, **kw}


CORRECTIONS = [_correction("A2", OLD2, NEW2, REASON2), _correction("A5", OLD5, NEW5, REASON5)]
ASSERTIONS = [
    {"id": "A1", "kind": "assert_text", "selector": "h1", "expected": "Notes", "actual": "Notes",
     "passed": True},
    {"id": "A2", "kind": "assert_visible", "selector": NEW2, "expected": "visible",
     "actual": "visible", "passed": True, "original": {"selector": OLD2, "actual": "not visible"},
     "corrected": {"from": OLD2, "reason": REASON2}},
    {"id": "A5", "kind": "assert_visible", "selector": NEW5, "expected": "visible",
     "actual": "visible", "passed": True, "original": {"selector": OLD5, "actual": "not visible"},
     "corrected": {"from": OLD5, "reason": REASON5}},
]


# Corrected assertions that held lead the evidence with their correction lines; the
# original failures and the same-way replay go to the history.
def test_the_evidence_shows_the_corrected_results_and_keeps_the_failures_as_history():
    now, history = cv.split(EVIDENCE, CORRECTIONS, ASSERTIONS)
    assert not any("not visible" in x for x in now), now
    assert now[:4] == [f"assertion A2 (assert_visible {NEW2}): held",
                       f"selector corrected: {OLD2} → {NEW2} ({REASON2})",
                       f"assertion A5 (assert_visible {NEW5}): held",
                       f"selector corrected: {OLD5} → {NEW5} ({REASON5})"]
    # Every other fact stands; the replay of the original failure is history.
    assert "the application started and became ready, and the page asked for nothing outside it" \
        in now and cv.REPLAYED_SAME not in now
    assert history == [_before("A2", OLD2), _before("A5", OLD5), cv.REPLAYED_SAME]
    assert not any("selector corrected by its author" in x for x in now + history)


# A correction whose replay failed shows its own failure, and the same-way replay stays
# in the evidence.
def test_a_correction_that_failed_shows_its_own_failure_and_the_replay_still_stands():
    corr = [CORRECTIONS[0], _correction("A5", OLD5, NEW5, REASON5, "failed", actual="hidden")]
    asserts = [*ASSERTIONS[:2], {**ASSERTIONS[2], "passed": False, "actual": "hidden"}]
    now, history = cv.split(EVIDENCE, corr, asserts)
    assert f"assertion A5 (assert_visible {NEW5}): expected 'visible', found 'hidden'" in now
    assert f"selector corrected: {OLD5} → {NEW5} ({REASON5})" in now
    # A5 still fails, so "failed the same way" is still said of the result.
    assert cv.REPLAYED_SAME in now and cv.REPLAYED_SAME not in history
    assert history == [_before("A2", OLD2), _before("A5", OLD5)]


# With only a rejected correction, or none, the evidence is returned as recorded with no
# history.
def test_without_a_replayed_correction_the_evidence_is_as_recorded():
    rejected = [_correction("A2", OLD2, "body", "whole page", "rejected")]
    assert cv.split(EVIDENCE[:4], rejected, ASSERTIONS) == (EVIDENCE[:4], [])
    assert cv.split(EVIDENCE[:4], [], ASSERTIONS) == (EVIDENCE[:4], [])


# Builds a passed Browser acceptance SpecialistChecked event carrying the module's
# assertions, evidence and corrections; `kw` adds fields such as candidate_id.
def _checked(**kw) -> events.SpecialistChecked:
    return events.SpecialistChecked(
        ticket_id="T-1", round=1, stage="acceptance", role="browser_acceptance",
        profile="browser-acceptance@1", revision="a" * 40, outcome="passed",
        authority="blocking", blocking=False, label="Browser acceptance",
        summary=("All 3 assertions held. 2 assertion(s) whose selector matched nothing (A2, A5) "
                 "were corrected by their author and replayed by Haskap: A2, A5 held."),
        assertions=ASSERTIONS, evidence=EVIDENCE, corrections=CORRECTIONS, **kw)


# The live view's specialist card carries the split evidence, the history and the
# corrections, while audit.jsonl keeps the evidence as written.
def test_the_run_view_reads_the_split_from_the_record(tmp_path):
    run = af.finished(tmp_path / "run-1", "ready_for_pr", af.round_start(),
                      _checked(candidate_id="candidate-a"))
    [x] = reader.live_view(run)["specialists"]
    assert x["evidence"] == cv.split(EVIDENCE, CORRECTIONS, ASSERTIONS)[0]
    assert x["correction_history"][:2] == [_before("A2", OLD2), _before("A5", OLD5)]
    assert x["corrections"] == CORRECTIONS
    # The record keeps everything as written.
    rec = [json.loads(r) for r in (run / "audit.jsonl").read_text().splitlines()
           if '"specialist_checked"' in r]
    assert rec[0]["evidence"] == EVIDENCE


CARD = """
  await until(() => document.querySelector('.spec-card[data-stage=acceptance]'), 30000);
  const c = document.querySelector('.spec-card[data-stage=acceptance]');
  const h = c.querySelector('[data-part=spec-correction-history]');
  return {evidence: [...c.querySelectorAll(':scope > div > ul.evidence > li')].map(li => li.textContent),
          history: h ? [...h.querySelectorAll('li')].map(li => li.textContent) : null,
          open: h ? h.open : null};
"""


# In Chrome, the Review tab's Browser acceptance card shows the correction line and held
# result, with the old failure in a closed history; screenshot when HASKAP_TEST_SHOTS is
# set.
# The check event is inserted before the gate in the stand-in world's run record.
@pytest.mark.browser
@pytest.mark.skipif(CHROME is None, reason="no headless Chrome here")
def test_the_review_card_shows_the_correction_and_folds_the_old_failure(ui, tmp_path):
    from tests.support import signin
    from tests.support.browser import Page

    run_dir = ui["world"]["run_dir"]
    lines = [json.loads(x) for x in (run_dir / "audit.jsonl").read_text().splitlines()]
    gate = next(e for e in lines if e["event"] == "gate")
    build = next(e for e in lines if e["event"] == "build")
    rec = _checked(candidate_id=build.get("candidate_id") or "candidate-a").to_record(run_dir.name)
    lines.insert(lines.index(gate), {**rec, "round": gate["round"], "ts": gate["ts"]})
    (run_dir / "audit.jsonl").write_text("".join(json.dumps(e) + "\n" for e in lines))
    af.validated(run_dir)
    page = Page(tmp_path / f"chrome-{time.monotonic_ns()}", 1280, 1000)
    try:
        signin.open_signed_in(page, ui, "/#run/run-1")
        # The browser card is the Details of its line in the Review tab's checklist.
        page.js("await until(() => document.getElementById('tab-review'), 30000);"
                " document.getElementById('tab-review').click();"
                " const i = await until(() => document.querySelector('[data-part=specialist-check][data-stage=acceptance]'), 30000);"
                " i.querySelector('details.ck-more').open = true; return 1")
        got = page.js(CARD)
        if SHOTS.name:
            SHOTS.mkdir(parents=True, exist_ok=True)
            page.js("const h = document.querySelector('[data-part=spec-correction-history]');"
                    " h.open = true; h.closest('.spec-card').scrollIntoView(); return 1")
            page.shot(SHOTS / "browser-card-corrected-standin.png")
        assert not page.errors, page.errors
    finally:
        page.close()
    assert not any("not visible" in x for x in got["evidence"]), got
    assert f"selector corrected: {OLD2} → {NEW2} ({REASON2})" in got["evidence"], got
    assert f"assertion A2 (assert_visible {NEW2}): held" in got["evidence"], got
    assert got["open"] is False and _before("A2", OLD2) in got["history"], got
