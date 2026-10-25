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
    (run_dir / "audit.jsonl").write_text("".join(json.dumps(r) + "\n" for r in rows))
    return run_dir


# The completeness report gives the failing criterion its own test's recorded failure
# (not the decoy's), heads "Not ready" when a required acceptance test failed, names the
# unmet criteria and says Haskap did not decide who is at fault; with nothing failing,
# fault is not mentioned.
def test_a_failing_criterion_carries_its_tests_recorded_failure_and_the_unmet_are_named(tmp_path):
    from harness.ui import completeness_view as cv

    r = cv.of(_audit(tmp_path / "run"))
    by = {c["id"]: c for c in r["criteria"]}
    # The failing test's own record, from this candidate's run: not the decoy's.
    assert by["AC2"]["failures"] == [{"test": FAILING_TEST, "kind": "assertion", "cause": CAUSE,
                                      "excerpt": EXCERPT}]
    assert by["AC1"]["failures"] == [] and by["AC3"]["failures"] == []
    assert by["AC2"]["label"] == "Failing"          # never softened
    # A required acceptance test failed: not ready, even on a record that
    # ended waiting for approval.
    assert r["headline"] == "Not ready: 1 required acceptance check did not pass"
    assert r["blocking"] == ["AC2"]
    assert "AC2 (an acceptance test failed)" in r["why"] and "AC3 (no passing test" in r["why"]
    assert r["why"].startswith("A required acceptance check did not pass on this change")
    assert "did not decide whether a failing test or the change is at fault" in r["why"]
    assert "no model" in r["not_judged"]
    # Nothing failing: nothing said about who is at fault.
    only_uncovered = [c for c in CRITERIA if c["id"] != "AC2"]
    r2 = cv.of(_audit(tmp_path / "run2", only_uncovered, {}))
    assert r2["headline"] == "Ready for your review: 1 criterion needs verification"
    assert "at fault" not in r2["why"]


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


# completeness_view.apply replaces "Change ready" with the unmet headline and names the
# criteria in the next step, keeps the destination's words, does not claim passed checks
# the record lacks, and leaves a fully covered run's words alone.
def test_a_change_with_nowhere_to_publish_is_not_called_ready_while_criteria_are_unmet(tmp_path):
    from harness.ui import completeness_view as cv

    run = _audit(tmp_path / "run")
    v = cv.apply(_view("no_destination"), run)
    assert v["eligibility"]["label"] == HEADLINE != NO_DESTINATION
    assert v["phase"]["label"] == HEADLINE and v["summary"]["head"] == HEADLINE
    nxt = v["eligibility"]["next"]
    assert nxt.startswith("A required acceptance check did not pass") and "AC2" in nxt and "AC3" in nxt
    assert nxt.endswith("There is nowhere to open a draft PR.")      # the destination's words kept
    assert v["phase"]["next"] == nxt
    # Eligible: the same headline, and the decision.
    e = cv.apply(_view("eligible"), run)
    assert e["eligibility"]["label"] == HEADLINE == e["phase"]["label"]
    assert e["eligibility"]["next"].endswith(cv.DECIDE)
    # The code's results not all recorded as passed: not claimed.
    only_uncovered = [c for c in CRITERIA if c["id"] != "AC2"]
    u = cv.apply(_view("no_destination", code="No test result is recorded, but its reviews approved it"),
                 _audit(tmp_path / "run-u", only_uncovered, {}))
    assert not u["eligibility"]["next"].startswith("Every required check passed")
    assert u["eligibility"]["next"].startswith("No test result is recorded")
    # Every criterion covered: the old words stand.
    done = [dict(c, status="covered", evidence=c["evidence"][:1] or [
        {"kind": "review", "role": "security_reviewer", "result": "verified"}]) for c in CRITERIA]
    ok = cv.apply(_view("no_destination"), _audit(tmp_path / "run3", done, {}))
    assert ok["eligibility"]["label"] == NO_DESTINATION and ok["summary"]["head"] == NO_DESTINATION[:-1]


# ------------------------------------------------- what the browser checked

# specialist_scope counts browser acceptance's assertions by kind, the page-text-only
# ones and the criteria they check (ignoring an unrecorded assertion), and says the
# visual inspection saw only the first load unless a screenshot shows a later state.
def test_browser_acceptance_says_what_it_checked_and_the_inspection_which_states_it_saw():
    from harness.ui import specialist_scope as sc

    a = sc.of("browser_acceptance", ASSERTIONS, ANSWER, [])
    assert a["count"] == 4
    assert {w: n for w, n in a["kinds"]} == {"text checks": 2, "visibility check": 1,
                                             "count check": 1}
    assert a["page_text"] == 1                       # A1 on body; A4 names an element
    assert a["criteria"] == ["AC1", "AC2"]           # AC4 named an unrecorded assertion
    assert a["not_checked"] == ["AC3", "AC4"]
    assert "4 assertions" in a["sentence"] and "AC1 and AC2" in a["sentence"]
    assert "only looks for text anywhere on the page" in a["sentence"]
    assert sc.of("browser_acceptance", [], ANSWER, []) is None

    i = sc.of("visual_inspector", [], None, TILES)
    assert i["first_load_only"] and i["viewports"] == ["1280×800", "390×844"] and i["paths"] == ["/"]
    assert i["sentence"].startswith("It saw only the page as it first loads")
    # A screenshot of a state reached by using the page is named, and not "only".
    j = sc.of("visual_inspector", [], None, TILES + [{"id": "S3", "name": "after adding",
                                                      "viewport": [1280, 800], "url": "http://h/"}])
    assert not j["first_load_only"] and "after adding" in j["sentence"]


# ------------------------------------------------------- the page, rendered

# Inserts this module's acceptance-test run and the browser acceptance and visual
# inspection results before the run's gate, then adds the completeness record
# (completeness_world.make_incomplete).
def _with_records(run_dir: Path) -> None:
    from harness.record import events
    from tests.support.completeness_world import make_incomplete

    lines = [json.loads(x) for x in (run_dir / "audit.jsonl").read_text().splitlines()]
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
    (run_dir / "audit.jsonl").write_text("".join(json.dumps(e) + "\n" for e in lines))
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


# With nowhere to publish, every API view (live, run, run list, graph) carries the
# "Not ready" headline and the page head shows it in the warning tone; the page names the
# criteria and shows the failing test's cause and excerpt, and the Review cards say what
# each specialist checked.
# In Chrome at desktop size; screenshots when HASKAP_TEST_SHOTS is set.
@pytest.mark.browser
@pytest.mark.skipif(CHROME is None, reason="no headless Chrome here")
@pytest.mark.parametrize("size", ["desktop"])
def test_the_run_page_warns_names_the_criteria_and_shows_the_failures(ui, tmp_path, size):
    from tests.support import signin
    from tests.support.browser import Page
    from tests.support.github_world import get, git

    _with_records(ui["world"]["run_dir"])
    git(ui["world"]["clone"], "remote", "remove", "origin")          # nowhere to publish
    live = get(ui, "/api/run/run-1/live")
    view = get(ui, "/api/run/run-1")
    row = next(r for r in get(ui, "/api/runs")["runs"] if r["run_id"] == "run-1")
    graph = get(ui, "/api/run/run-1/graph")
    assert live["eligibility"]["state"] == "no_destination"
    for where in (live["eligibility"], live["phase"], view["eligibility"], row["eligibility"],
                  row["phase"]):
        assert where["label"] == HEADLINE, where
    assert live["summary"]["head"] == HEADLINE
    run = graph.get("run") or {}
    assert run.get("phase") == "waiting" and run.get("label") == HEADLINE, run
    scopes = {x["role"]: x["scope"] for x in live["specialists"]}
    assert scopes["browser_acceptance"]["criteria"] == ["AC1", "AC2"]
    assert scopes["visual_inspector"]["first_load_only"] is True

    w, h = {"desktop": (1280, 900), "phone": (390, 844)}[size]
    page = Page(tmp_path / "chrome", w, h)
    try:
        signin.open_signed_in(page, ui, "/#run/run-1")
        page.js("await until(() => document.querySelector('[data-part=completeness]'), 30000); return 1")
        got = page.js(PAGE)
        if SHOTS.parts:
            SHOTS.mkdir(parents=True, exist_ok=True)
            page.js("selectTab('review'); const c = document.querySelector('[data-part=criterion][data-status=failing]');"
                    " c.querySelector('details.ck-more').open = true; c.querySelector('[data-part=completeness-failures] details').open = true;"
                    " c.scrollIntoView(); await new Promise(r => setTimeout(r, 100)); return 1")
            page.shot(SHOTS / f"unmet-1-header-{size}.png")
        page.js("document.getElementById('tab-review').click();"
                " await until(() => document.querySelectorAll('[data-part=spec-scope]').length >= 2, 30000);"
                " return 1")
        review = page.js(REVIEW)
        if SHOTS.parts:
            page.js("document.querySelector('[data-part=spec-scope]').scrollIntoView(); return 1")
            page.shot(SHOTS / f"unmet-2-review-{size}.png")
        assert not page.errors, page.errors
    finally:
        page.close()

    assert got["head"].endswith(HEADLINE) and "Change ready" not in got["head"], got
    assert "warn" in got["tone"].split() and "ok" not in got["tone"].split(), got
    assert got["why"] and got["why"].startswith("A required acceptance check did not pass"), got
    # Said once, in the headline; amber in the run list too.
    assert not any(HEADLINE in w for w in got["whys"]), got
    assert got["side"] == "warn", got
    assert "AC2" in got["why"] and "AC3" in got["why"], got
    assert got["fail"]["criterion"] == "AC2" and FAILING_TEST in got["fail"]["text"], got
    assert CAUSE in got["fail"]["text"] and "(simulated)" in got["fail"]["excerpt"], got
    assert "did not decide whether the test or the change is at fault" in got["fail"]["judged"], got
    stages = dict(review)
    assert "It checked 4 assertions" in stages["acceptance"] and "AC1 and AC2" in stages["acceptance"]
    assert stages["inspection"].startswith("It saw only the page as it first loads")


# With nowhere to publish, the completeness sentence uses the no-destination wording: it is
# approved as incomplete with nothing published, or changes are requested.
def test_without_a_destination_the_box_says_nothing_is_published(monkeypatch):
    from harness.ui import completeness_view as cv

    report = {"complete": False, "sentence": "1 acceptance criterion is not covered by any passing "
              "test, check or review. " + cv.DECIDE, "why": cv.REQUIRED_PASSED + " AC1 is not.",
              "headline": "Ready for your review: 1 criterion needs verification"}
    view = {"status": next(iter(cv.PUBLISHABLE)), "eligibility": {"state": "no_destination",
            "label": "Change ready.", "next": "No publishing destination configured."}}
    monkeypatch.setattr(cv, "of", lambda run_dir: dict(report))
    out = cv.apply(view, None)
    assert cv.DECIDE not in out["completeness"]["sentence"]
    assert cv.NO_DESTINATION_DECIDE in out["completeness"]["sentence"]
    assert "nothing is published" in out["completeness"]["sentence"]


# A notification naming a conversation with a long name cuts the name with an ellipsis
# inside the box, keeps the whole name on hover, and the box stays on screen (centred on
# a phone).
# Desktop and phone sizes; the toast's structure is built in the test to match toast().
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
            // The structure toast() builds (its text column 'tb', title 'tt', name 'ts2').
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


# The page script's toast() builds the structure the browser test measures: the "tb"
# text column and the full name (a run's with its conversation's) as the title.
def test_the_notification_builder_gives_its_text_the_shrinkable_column_and_the_whole_name():
    from pathlib import Path

    page = (Path(__file__).resolve().parents[2] / "harness/ui/index.html").read_text()
    body = page[page.index("function toast(it){"):page.index("function toast(it){") + 1200]
    assert "el('div', 'tb')" in body and "name.title = said" in body
