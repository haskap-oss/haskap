# tests/ui/test_unmet_criteria.py
# Purpose: Checks how the run page presents a change whose acceptance criteria are not
#   shown met, or whose required acceptance test failed.
# Used by: pytest (scripts/run_tests.py collects it).
#
# On every view that states where the run stands (live view, run view, run list, graph)
# the headline says "Not ready" when a required acceptance test failed, or how many
# criteria are not shown met when none failed, and the page shows it in the warning tone;
# the next step names the unmet criteria, says the required checks passed only when the
# record shows it, and keeps the destination's words; a run with every criterion met
# keeps its usual words.
# A failing criterion shows its failing test's recorded cause and excerpt, and says
# plainly that Haskap did not decide whether the test or the change is at fault.
# Browser acceptance says what it checked (count and kinds of assertions, how many only
# look for page text, the criteria tied to them); the visual inspection says it saw only
# the page as it first loads.
# Also checks that a long name in a notification ends in an ellipsis inside its box.
# The run's records are simulated (tests/support/completeness_world over the GitHub
# stand-in's run); no real run content is used. HASKAP_TEST_SHOTS names a directory for
# screenshots.

from __future__ import annotations

import json
from pathlib import Path

import pytest

from tests.support.browser import CHROME
from tests.support.shots import shots_folder

SHOTS = shots_folder("unmet-criteria")
NO_DESTINATION = "Change ready. No publishing destination configured."
# The run's record has a failing acceptance test (AC2), so it is "Not ready",
# though it ended waiting for approval.
HEADLINE = "Not ready: 1 required acceptance check did not pass"

# SIMULATED: a criterion with one failing acceptance test (an assertion), one
# no test names, one covered.
FAILING_TEST = "tests/test_accept.py::test_ac2_stores_one_row"
OTHER_TEST = "tests/test_accept.py::test_ac2_total"
CRITERIA = [
    {"id": "AC1", "text": "total() returns the plain sum of the numbers", "status": "covered",
     "basis": "test", "notes": [],
     "evidence": [{"kind": "test", "test": "tests/test_app.py::test_plain_sum",
                   "origin": "acceptance", "result": "passed"}]},
    {"id": "AC2", "text": "an empty list totals 0 and is stored once", "status": "failing",
     "basis": "test", "notes": [],
     "evidence": [{"kind": "test", "test": OTHER_TEST, "origin": "acceptance", "result": "passed"},
                  {"kind": "test", "test": FAILING_TEST, "origin": "acceptance",
                   "result": "failed"}]},
    {"id": "AC3", "text": "the README documents total()", "status": "uncovered", "basis": "",
     "notes": [], "evidence": []},
]
CAUSE = "assert (3 == 2)"
EXCERPT = ("test_ac2_stores_one_row\n    def test_ac2_stores_one_row(db):\n"
           ">       assert count_rows(db) == 2\nE       assert (3 == 2)\n(simulated)")
FAILURES = {FAILING_TEST: {"kind": "assertion", "cause": CAUSE, "excerpt": EXCERPT,
                           "frames": ["tests/test_accept.py"]}}
# Another candidate's failure: never shown against this one.
DECOY = {FAILING_TEST: {"kind": "assertion", "cause": "assert (9 == 1)", "excerpt": "decoy",
                        "frames": []}}

ASSERTIONS = [
    {"id": "A1", "kind": "assert_text", "passed": True, "selector": "body", "expected": "Milk",
     "actual": "Total Milk"},
    {"id": "A2", "kind": "assert_visible", "passed": True, "selector": "button.add",
     "expected": "visible", "actual": "visible"},
    {"id": "A3", "kind": "assert_count", "passed": True, "selector": "li", "expected": 0, "actual": 0},
    {"id": "A4", "kind": "assert_text", "passed": True, "selector": "#total", "expected": "0",
     "actual": "0"},
]
ANSWER = {"checks": [
    {"criterion": "AC1 total shown", "assertions": ["A1", "A4"], "outcome": "checked"},
    {"criterion": "AC2 empty list", "assertions": ["A3"], "outcome": "checked"},
    {"criterion": "AC3 README", "assertions": [], "outcome": "not_checked"},
    # Names an assertion that was never recorded: not "checked".
    {"criterion": "AC4 unlisted", "assertions": ["A9"], "outcome": "checked"},
]}
TILES = [{"id": "S1", "name": "tile-1280x800-y0", "viewport": [1280, 800], "kind": "tile",
          "url": "http://127.0.0.1:4000/", "path": "x/S1.png"},
         {"id": "S2", "name": "tile-390x844-y0", "viewport": [390, 844], "kind": "tile",
          "url": "http://127.0.0.1:4000/", "path": "x/S2.png"}]


# ------------------------------------------------------------- the report

# Writes a run's audit.jsonl with this candidate's acceptance-test run, a later decoy
# run for candidate-b, the completeness record for `criteria` and a gate.
# Returns: the run directory.
def _audit(run_dir: Path, criteria=CRITERIA, failures=FAILURES) -> Path:
    run_dir.mkdir(parents=True, exist_ok=True)
    rows = [
        {"event": "acceptance_tests_run", "candidate_id": "candidate-a", "round": 1,
         "results": {FAILING_TEST: "failed", OTHER_TEST: "passed"}, "failures": failures},
        # Recorded later, for another candidate.
        {"event": "acceptance_tests_run", "candidate_id": "candidate-b", "round": 1,
         "results": {FAILING_TEST: "failed"}, "failures": DECOY},
        {"event": "completeness", "candidate_id": "candidate-a", "round": 1, "branch": "b1",
         "criteria": criteria, "criteria_source": "listed", "tests_ran": True},
        {"event": "gate", "branch": "b1", "round": 1},
    ]
    (run_dir / "audit.jsonl").write_text("".join(json.dumps(r) + "\n" for r in rows), encoding="utf-8")
    return run_dir


# Builds a minimal live view awaiting approval with eligibility `state` (no_destination
# or eligible) and code result `code`.
def _view(state: str, code: str = "passed") -> dict:
    nxt = "There is nowhere to open a draft PR." if state == "no_destination" else "Approve it."
    label = NO_DESTINATION if state == "no_destination" else "Ready for review"
    return {"status": "awaiting_approval",
            "eligibility": {"state": state, "label": label, "next": nxt, "facts": {"code": code}},
            "phase": ({"phase": "finished", "action": "", "label": label, "next": nxt}
                      if state == "no_destination" else
                      {"phase": "awaiting", "action": "approve", "next": nxt}),
            "summary": {"head": label.rstrip(".")}}


# ------------------------------------------------- what the browser checked


# ------------------------------------------------------- the page, rendered

# Inserts this module's acceptance-test run and the browser acceptance and visual
# inspection results before the run's gate, then adds the completeness record
# (completeness_world.make_incomplete).
def _with_records(run_dir: Path) -> None:
    from harness.record import events
    from tests.support.completeness_world import make_incomplete

    lines = [json.loads(x) for x in (run_dir / "audit.jsonl").read_text(encoding="utf-8").splitlines()]
    gate = next(e for e in lines if e["event"] == "gate")
    build = next(e for e in lines if e["event"] == "build" and e["branch"] == gate["branch"])
    cid, rnd, ts = build.get("candidate_id") or "candidate-a", gate["round"], gate["ts"]
    rec = [events.AcceptanceTestsRun(ticket_id=gate["ticket_id"], round=rnd, candidate_id=cid,
                                     revision="a" * 40, results={FAILING_TEST: "failed",
                                                                 OTHER_TEST: "passed"},
                                     failures=FAILURES),
           events.SpecialistChecked(ticket_id=gate["ticket_id"], round=rnd, stage="acceptance",
                                    role="browser_acceptance", profile="browser-acceptance@1",
                                    revision="a" * 40, outcome="passed", authority="blocking",
                                    blocking=False, summary="All 4 assertions held.",
                                    candidate_id=cid, assertions=ASSERTIONS, answer=ANSWER,
                                    label="Browser acceptance"),
           events.SpecialistChecked(ticket_id=gate["ticket_id"], round=rnd, stage="inspection",
                                    role="visual_inspector", profile="visual-inspector@1",
                                    revision="a" * 40, outcome="reported", authority="advisory",
                                    blocking=False, summary="1 finding(s) across 2 screenshot(s).",
                                    candidate_id=cid, screenshots=TILES,
                                    findings=[{"screenshot": "S1", "severity": "minor",
                                               "finding": "The list is empty."}],
                                    label="Visual inspection")]
    at = lines.index(gate)
    lines[at:at] = [{**r.to_record(run_dir.name), "ts": ts} for r in rec]
    (run_dir / "audit.jsonl").write_text("".join(json.dumps(e) + "\n" for e in lines), encoding="utf-8")
    make_incomplete(run_dir, CRITERIA)


PAGE = """
  const h = document.querySelector('[data-part=run-headline]');
  const why = document.querySelector('[data-part=run-why-incomplete]');
  // The criteria are the Review tab's checklist; a failing one's recorded failures are in its Details.
  const fl = document.querySelector('#panel-review [data-part=criterion][data-status=failing] [data-part=completeness-failures]');
  const side = document.querySelector('[data-part=side-row][href="#run/run-1"]');
  return {head: h.textContent, tone: h.className, st: h.dataset.st || '',
    side: side ? side.dataset.state : null,
    whys: [...document.querySelectorAll('[data-part=run-summary] p.why')].map(x => x.textContent),
    why: why ? why.textContent : null,
    fail: fl ? {criterion: fl.dataset.criterion, text: fl.innerText,
      excerpt: (fl.querySelector('.pre') || {}).textContent || '',
      judged: (fl.querySelector('[data-part=completeness-not-judged]') || {}).textContent || ''} : null};
"""
REVIEW = """
  return [...document.querySelectorAll('[data-part=spec-scope]')].map(x =>
    [x.closest('.spec-card').dataset.stage, x.textContent]);
"""


# A notification naming a conversation with a long name cuts the name with an ellipsis
# inside the box, keeps the whole name on hover, and the box stays on screen (centred on
# a phone).
# Desktop and phone sizes; the card's structure is built in the test to match notifCard().
@pytest.mark.browser
@pytest.mark.skipif(CHROME is None, reason="no headless Chrome here")
@pytest.mark.parametrize("size", ["desktop", "phone"])
def test_a_long_name_in_a_notification_ends_in_an_ellipsis_inside_its_box(ui, tmp_path, size):
    from tests.support import signin
    from tests.support.browser import Page

    w, h = {"desktop": (1280, 900), "phone": (390, 844)}[size]
    page = Page(tmp_path / "chrome", w, h)
    try:
        signin.open_signed_in(page, ui, "/")
        page.js("await until(() => document.getElementById('toasts'), 30000); return 1")
        got = page.js("""
            const label = 'Hey I want to produce releastic defects for a cad files. Like RELEASTIC '
              + 'mistakes. There are two zip files containing good cad to then use to generate defects.';
            // The structure notifCard() builds (its text column 'tb', title 'tt', words 'ts2').
            const t = document.createElement('div'); t.className = 'toast';
            const dot = document.createElement('span'); dot.className = 'dot';
            const body = document.createElement('div'); body.className = 'tb';
            const tt = document.createElement('div'); tt.className = 'tt'; tt.textContent = 'Haskap answered';
            const nm = document.createElement('div'); nm.className = 'ts2'; nm.textContent = label; nm.title = label;
            const x = document.createElement('button'); x.className = 'icon ghost x'; x.textContent = '×';
            body.append(tt, nm); t.append(dot, body, x); document.getElementById('toasts').append(t);
            const name = t.querySelector('.ts2'), box = t.getBoundingClientRect(),
                  r = name.getBoundingClientRect(), cs = getComputedStyle(name);
            return {nameRight: r.right, boxRight: box.right, boxLeft: box.left, win: innerWidth,
                    cut: name.scrollWidth > name.clientWidth, ellipsis: cs.textOverflow,
                    title: name.title === label}""")
        if SHOTS.parts:
            SHOTS.mkdir(parents=True, exist_ok=True)
            page.js("await new Promise(r => setTimeout(r, 400)); return 1")   # past its rise
            page.shot(SHOTS / f"toast-long-name-{size}.png")
    finally:
        page.close()
    assert got["nameRight"] <= got["boxRight"] + 0.5, got
    assert got["boxLeft"] >= 0 and got["boxRight"] <= got["win"], got
    if size == "phone":       # the full width less its margins, centred
        assert abs(got["boxLeft"] - (got["win"] - got["boxRight"])) <= 1, got
    assert got["cut"] and got["ellipsis"] == "ellipsis" and got["title"], got


# The notifications' card builder (page/notifications.js notifCard) builds the structure the browser
# test measures: the "tb" text column and its whole words as the title.
def test_the_notification_builder_gives_its_text_the_shrinkable_column_and_the_whole_name():
    from pathlib import Path

    page = (Path(__file__).resolve().parents[2] / "harness/ui/page/notifications.js").read_text(encoding="utf-8")
    body = page[page.index("function notifCard(it){"):page.index("function notifCard(it){") + 1200]
    assert "el('div', 'tb')" in body and "words.title = said" in body
