# tests/ui/test_candidate_standing.py
# Purpose: Checks that where a run's candidate stands is the same on every page and
#   backed by its records.
# Used by: pytest (scripts/run_tests.py collects it).
#
# harness.ui.standing reads the records once, as three separate things: the status
# recorded at the time (unmodified), the current assessment (passes / re-assessed: not
# passing / validity can't be established) and the approval (eligible / blocked, and why
# / historical: read-only). Every page draws its mark from it, so a candidate that does
# not pass under the current rules never gets a success mark.
# Synthetic records only, on the GitHub stand-in's world (tests.support.github_world),
# in these approval cases: recorded pass, re-assessed failed (Haskap's paced replay
# failed it); recorded pass whose evidence files are gone (cannot be established); a
# current, eligible candidate; approval blocked by a recorded gate that did not pass
# (gate_failed); a historical record (its working copy gone), passing and re-assessed.
# For each: the model, the Graph's copy of it and its approval card, truthful/claims (no
# success mark while it does not pass, a record drawn as a record), the publisher, and
# in Chrome the run header, the run list row, Activity's ending, the Review and Approve tabs
# and the Graph's approval card. HASKAP_TEST_SHOTS names a directory for screenshots (labelled
# -standin).

from __future__ import annotations

import json
import shutil
from pathlib import Path

from harness.record import reassess
from tests.review_gate.test_approval_adversarial import (
    _a,
    _approvable,
    _model_vs_replay,
    _result,
    _two_replays,
)
from tests.support import audit_fixture as af
from tests.support.shots import shots_folder

SHOTS = shots_folder("candidate-standing")
RECORDED = "Recorded at the time: passed, waiting for your approval"


# Writes an approvable run whose browser acceptance passed and whose replay agrees.
# Returns: the run folder.
def _passing(w: dict) -> Path:
    return _approvable(w, _result(w["tip"], [_a("A1", True), _a("A2", True)]),
                       {"replay": ({"A1": True, "A2": True}, True)})


# Writes a passing run, then rewrites its gate record as failed on tests and drops its
# post-run result.
# Returns: the run folder, revalidated.
def _gate_failed(w: dict) -> Path:
    run = _passing(w)
    lines = [json.loads(x) for x in (run / "audit.jsonl").read_text().splitlines()]
    gate = next(e for e in lines if e["event"] == "gate")
    gate["failures"] = ["tests", "human_approval"]
    next(f for f in gate["findings"] if f["check"] == "tests").update(
        passed=False, detail="tests: failed — 1 test failed")
    kept = [e for e in lines if e["event"] != "postrun_result"]
    (run / "audit.jsonl").write_text("".join(json.dumps(e) + "\n" for e in kept))
    af.validated(run)
    return run


# Moves the world's working copy away so the run reads as a historical record.
# Returns: run unchanged.
def _gone(w: dict, run: Path) -> Path:
    # Its working copy moved off this computer: a historical record.
    shutil.move(str(w["copy"]), str(w["copy"]) + ".gone")
    return run


# Writes an approvable run whose two replays make it re-assess as not passing.
# Returns: the run folder.
def _not_passing(w):
    result, replays, *_ = _two_replays(w["tip"])
    return _approvable(w, result, replays)


# Writes an approvable run whose pass has no session folder (steps, assertions,
# replays), so it cannot be established.
# Returns: the run folder.
def _unverifiable(w):
    # A pass whose session folder (steps, assertions, replays) is gone.
    return _approvable(w, _result(w["tip"], [_a("A1", True), _a("A2", True)]))


# Writes a run whose replay contradicts the model's result, then makes it historical.
# Returns: the run folder.
def _historical_reassessed(w):
    result, replays, *_ = _model_vs_replay(w["tip"])
    return _gone(w, _approvable(w, result, replays))


# case: (build, assessment, approval, icon, tone, badge, eligibility)
CASES = {
    "not_passing": (_not_passing, "not_passing", "blocked", "failed", "err",
                    "Re-assessed: not passing", "reassessed"),
    "unverifiable": (_unverifiable, "unverifiable", "blocked", "warning", "warn",
                     "Validity can't be established", "reassessed"),
    "eligible": (_passing, "passed", "eligible", "completed", "ok", None, "eligible"),
    "gate_failed": (_gate_failed, "not_passing", "blocked", "failed", "err",
                    "Final checks did not pass", "gate_failed"),
    "historical": (lambda w: _gone(w, _passing(w)), "passed", "historical", "record", "",
                   "Passes under current rules", None),
    "historical_reassessed": (_historical_reassessed, "not_passing", "historical", "record", "",
                              "Re-assessed: not passing", None),
}


# Removing a passing run's specialist files makes the re-assessment read unverifiable
# while the record is unchanged.
def test_the_evidence_check_notices_files_removed_after_a_reading(world):
    run = _passing(world)
    assert reassess.of_run(run)["gate"] is None
    shutil.rmtree(run / "specialists")
    # The record is unchanged; the reading is not.
    assert reassess.of_run(run)["gate"]["changed"][0]["outcome"] == "unverifiable"


# ------------------------------------------------------------------ real Chrome

PAGES = """
await until(() => document.querySelector('[data-part="run-summary"]') && document.querySelector('[data-part="timeline"]')
  && document.querySelector('[data-part="side-row"][href$="run-1"]'), 30000);
const txt = e => e ? e.innerText.replace(/\\s+/g, ' ').trim() : '';
const ic = e => e ? [...e.querySelectorAll(':scope > .st-ic, :scope .st-ic')].map(i => i.dataset.st)[0] || '' : '';
const hl = document.querySelector('[data-part="run-headline"]');
const row = document.querySelector('[data-part="side-row"][href$="run-1"]');
const end = document.querySelector('[data-part="activity-ending"]');
const out = {head: {st: hl.dataset.st, text: txt(hl), badge: txt(hl.querySelector('[data-part="standing-badge"]')),
    whys: [...document.querySelectorAll('[data-part=run-summary] > p.why')].map(txt)},
  row: {dot: row.querySelector('.dot').className, meta: txt(row.querySelector('.m'))},
  ending: end ? {st: end.dataset.st, text: txt(end), badge: txt(end.querySelector('.sd-badge'))} : null};
// The Approve tab's verdict is kept as out.changes (out.approve is the Approve button).
for (const [tab, part, key] of [['review', 'review-verdict', 'review'], ['approve', 'approve-review', 'changes']]) {
  // The Approve tab only for a run with something to approve.
  if (!document.getElementById('tab-' + tab)) { out[key] = null; continue; }
  document.getElementById('tab-' + tab).click();
  const v = await until(() => document.querySelector('[data-part="' + part + '"]'), 30000);
  await new Promise(r => setTimeout(r, 400));
  const sl = v.querySelector('[data-part="standing"]');
  out[key] = {st: ic(v), tone: v.dataset.tone, word: txt(v.querySelector('.vword')),
    badge: txt(v.querySelector('[data-part="standing-badge"]')), recorded: txt(sl && sl.querySelector('.sd-rec')),
    details: sl && sl.querySelector('details') ? sl.querySelector('details').textContent : ''};
}
out.approve = !!document.getElementById('approve');
return out;"""
GRAPH = """
const txt = e => e ? e.innerText.replace(/\\s+/g, ' ').trim() : '';
document.getElementById('tab-graph').click();
const card = await until(() => [...document.querySelectorAll('.g-node')].find(n => /^Your approval/.test(n.getAttribute('aria-label') || '')), 30000);
card.dispatchEvent(new MouseEvent('click', {bubbles: true}));
await until(() => document.querySelector('[data-part="graph-standing-approval"]'), 15000);
const chip = document.querySelector('.g-chip');
return {label: card.getAttribute('aria-label'), chip: chip.dataset.st || '', dot: chip.querySelector('.g-dot').className,
  long: !!document.querySelector('[data-part="graph-reassessed"]'),
  facts: ['recorded', 'assessment', 'approval'].map(k => txt(document.querySelector('[data-part="graph-standing-' + k + '"]')))};"""


# Takes a screenshot named name when HASKAP_TEST_SHOTS is set; does nothing otherwise.
def _shot(page, name: str) -> None:
    if str(SHOTS) not in ("", "."):
        SHOTS.mkdir(parents=True, exist_ok=True)
        page.shot(SHOTS / name)


