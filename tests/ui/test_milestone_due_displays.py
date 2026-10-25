# tests/ui/test_milestone_due_displays.py
# Purpose: Checks what Review and Activity say about a long-horizon milestone loop:
#   not-yet-due tests, reviews at the final verification, and why a loop build was
#   refused.
# Used by: pytest (scripts/run_tests.py collects it).
#
# A milestone's not-yet-due tests are never counted as passed; a milestone candidate of
# a loop that reviews at its final verification never reads "reviews missing"; a loop
# build refused at the final checks says why, never an empty "blocking findings:".
# The run records are simulated in the shape of live runs
# (tests/support/milestone_final_world.py); the engine test uses a stand-in judge.

from __future__ import annotations

import json
import threading
import time
from pathlib import Path

import pytest

from harness.loop import state as loop_state
from harness.ui import context_view, execution, reader
from tests.support import milestone_final_world as fw
from tests.support import signin
from tests.support.browser import CHROME, Page
from tests.support.shots import shots_folder

SHOTS = shots_folder("milestone-due-displays")
SIZES = {"desktop": (1440, 1000), "phone": (390, 844)}


# Returns the live view's candidates of the run folder `d`, with names filled in, keyed
# by candidate key (e.g. "r1:candidate-a").
def _cands(d: Path) -> dict[str, dict]:
    lv = context_view.with_names(reader.live_view(d), d)
    return {c["key"]: c for c in lv["candidates"]}


# ------------------------------------------------------------------ reviews at the final verification

# A milestone candidate without reviews says it is reviewed at the final verification,
# naming milestone M1; the final build has its two reviews and no such note.
def test_a_milestone_candidate_is_reviewed_at_the_final_verification_not_missing(tmp_path):
    c = _cands(fw.milestone_review_run(tmp_path / "runs", "run-f"))
    m1, final = c["r1:candidate-a"], c["r2:candidate-a"]
    assert m1["reviews"] == [] and m1["reviews_at"].startswith(
        "Reviewed at the final verification, not at each milestone"), m1["reviews_at"]
    assert "milestone M1" in m1["reviews_at"]
    # The build the final verification judged has its reviews: nothing to excuse.
    assert len(final["reviews"]) == 2 and final["reviews_at"] == ""


# Before the final verification, the milestone candidate says its reviews come at the
# final verification, which the run has not reached.
def test_before_the_final_verification_the_milestone_says_reviews_are_still_to_come(tmp_path):
    c = _cands(fw.milestone_review_run(tmp_path / "runs", "run-p", final=False))
    assert c["r1:candidate-a"]["reviews_at"].startswith(
        "Reviews are at the final verification, which this run has not reached")


# A run that is not a milestone loop gives no reviews-at note for any candidate.
def test_a_run_that_is_no_milestone_loop_excuses_no_review(tmp_path):
    from tests.support import due_world as dw

    d = dw.review_run(tmp_path / "runs", "run-rv")
    assert all(c["reviews_at"] == "" for c in _cands(d).values())


# ------------------------------------------------------------------ why a loop build was not verified

# An older record whose reason is an empty "blocking findings: " shows "not verified by
# the loop" alone, and the clause appears nowhere in the timeline or execution view.
def test_an_older_empty_blocking_findings_clause_is_left_out(tmp_path):
    d = fw.milestone_review_run(tmp_path / "runs", "run-f")
    rows = execution.loop_rows(d)
    assert rows["candidate-a-b2"]["why"] == ""
    said = _cands(d)["r2:candidate-a"]
    assert said["loop_verdict"] == "not verified by the loop", said["loop_verdict"]
    lv = reader.live_view(d)
    words = json.dumps(lv["timeline"]) + json.dumps(lv["execution"])
    assert "blocking findings:" not in words


# A build refused at the final checks says "not verified by the loop:" followed by the
# gate's reason.
def test_a_build_refused_at_the_final_checks_says_why(tmp_path):
    d = fw.milestone_review_run(tmp_path / "runs", "run-n", legacy=False)
    said = _cands(d)["r2:candidate-a"]["loop_verdict"]
    assert said == "not verified by the loop: " + fw.GATE_SAID, said


# With a stand-in judge, a final verification blocked only by the gate's consensus
# records the judge's own blocking words as the attempt's reason, and no reason ends in
# a bare colon.
def test_the_loop_records_what_the_judge_blocked_on_never_an_empty_clause(tmp_path):
    from tests.loops import test_loop_live_faults as lf

    _out, log, _agents, judged = lf._ops_judged(
        tmp_path,
        [{"gate_passed": False, "gate_failures": ["reviewer_consensus", "human_approval"],
          "blocking": [fw.GATE_SAID]},
         {"gate_passed": True, "gate_failures": []}],
        [{0: lf.FAST, 1: lf.NOOP}, {0: lf.FIXED, 1: lf.FIXED}])
    doc = loop_state.latest(log.dir)
    whys = {a["candidate_id"]: a.get("why", "") for a in doc["attempts"] if a.get("candidate_id")}
    refused = whys[judged[0]]
    assert refused == fw.GATE_SAID, whys
    assert not any(w.rstrip().endswith(":") for w in whys.values()), whys


# ------------------------------------------------------------------ in Chrome

# A UI server in this process on a scratch port over two simulated milestone runs (one
# finished, one paused before the final verification), with a signed-in session; shuts
# the server down afterwards.
@pytest.fixture
def served(tmp_path):
    from harness.config import load_config
    from harness.ui import server

    root = tmp_path / "f20" / "runs"
    fw.milestone_review_run(root, "run-f-legacy")
    fw.milestone_review_run(root, "run-f-paused", final=False)
    repo = Path(__file__).resolve().parents[2]
    config = load_config(repo / "config/pipeline.yaml").model_copy(update={"runs_root": root})
    srv = server.serve(config=config, config_path=repo / "config/pipeline.yaml",
                       tickets_root=tmp_path / "f20" / "tickets", port=0)
    threading.Thread(target=srv.serve_forever, daemon=True).start()
    base = f"http://127.0.0.1:{srv.server_address[1]}"
    try:
        yield {"base": base, "session": signin.owner_session(base)}
    finally:
        srv.shutdown()
        srv.server_close()


# Saves a screenshot under SHOTS after a short pause when HASKAP_TEST_SHOTS is set.
def _shot(page, name: str) -> None:
    if SHOTS.name:
        SHOTS.mkdir(parents=True, exist_ok=True)
        page.js("await new Promise(r => setTimeout(r, 300)); return 1")
        page.shot(SHOTS / name)


PANEL = """const id = %s;
  // Review is the final candidate's checklist; an earlier round's is opened in place.
  await until(() => document.querySelector('#panel-review [data-part=review-checklist]'), 20000);
  // The final candidate's sections are folded: opened to read them.
  for (const d of document.querySelectorAll('#panel-review details.rv-sec')) d.open = true;
  const earlier = document.getElementById(id);
  if (earlier) { document.querySelector('[data-part=earlier-rounds]').open = true; earlier.open = true;
    await until(() => earlier.querySelector('[data-part=review-checklist]'), 20000); }
  const scope = earlier ? earlier.querySelector('[data-part=review-checklist]')
    : document.querySelector('#panel-review > [data-part=review-checklist]');
  const acc = scope.querySelector('[data-part=acceptance-check] details.ck-more'); if (acc) acc.open = true;
  await until(() => scope.querySelector('[data-part=acceptance-groups]'), 20000);
  await new Promise(r => setTimeout(r, 300));
  const t = scope.querySelector('[data-part=acceptance-tally]');
  const others = scope.querySelector('[data-part=acceptance-others]');
  const at = scope.querySelector('[data-part=reviews-at] .ck-line');
  (at || t).scrollIntoView({block: 'center'});
  return {tally: t.textContent, others: others ? [...others.cells].map(c => c.textContent) : null,
          at: at ? at.innerText : '', missing: !!scope.querySelector('[data-key=reviews-missing]'),
          W: document.documentElement.clientWidth, scroll: document.documentElement.scrollWidth}"""


# In Chrome, Review counts the milestone's later tests as not yet due, says when reviews
# happen, and Activity names why the build was not verified without an empty clause.
# Desktop 1440x1000; screenshots when HASKAP_TEST_SHOTS is set.
@pytest.mark.browser
@pytest.mark.skipif(CHROME is None, reason="no headless Chrome here")
@pytest.mark.parametrize("size", ["desktop"])
def test_the_review_and_activity_say_it(served, tmp_path, size):
    w, h = SIZES[size]
    page = Page(tmp_path / f"chrome-{time.monotonic_ns()}", width=w, height=h)
    got = {}
    try:
        signin.open_signed_in(page, served["base"], "/", session=served["session"])
        page.js("location.hash = '#run/run-f-legacy/review'; return 1")
        got["m1"] = page.js(PANEL % json.dumps("cand-r1-candidate-a"))
        _shot(page, f"final20-review-m1-{size}-standin.png")
        page.js("[...document.querySelectorAll('[data-part=acceptance-groups]')].find(x => x.offsetParent).scrollIntoView({block: 'center'});"
                " return 1")
        _shot(page, f"final20-review-m1-tests-{size}-standin.png")
        got["final"] = page.js(PANEL % json.dumps("cand-r2-candidate-a"))
        page.js("location.hash = '#run/run-f-paused/review'; return 1")
        got["paused"] = page.js(PANEL % json.dumps("cand-r1-candidate-a"))
        _shot(page, f"final20-review-paused-{size}-standin.png")
        page.js("location.hash = '#run/run-f-legacy/activity'; return 1")
        got["activity"] = page.js("""await until(() => [...document.querySelectorAll('[data-part=timeline] li.tl')]
            .some(li => li.textContent.includes('not verified by the loop')), 20000);
          const li = [...document.querySelectorAll('[data-part=timeline] li.tl')]
            .find(li => li.textContent.includes('not verified by the loop'));
          li.scrollIntoView({block: 'center'});
          return document.querySelector('[data-part=timeline]').innerText""")
        _shot(page, f"final20-activity-refused-{size}-standin.png")
        assert not page.errors, page.errors
    finally:
        page.close()
    m1 = got["m1"]
    # Never "10 passed": the six tests a later milestone builds are counted apart.
    assert m1["others"] == ["10 other test functions, one case each", "10",
                            "4 passed · 6 not yet due"], m1
    assert m1["tally"].startswith("10 tests in 10 test functions") and \
        m1["tally"].endswith(": 4 passed · 6 not yet due."), m1
    assert "Reviewed at the final verification, not at each milestone" in m1["at"] and not m1["missing"]
    assert got["final"]["at"] == "" and got["final"]["others"][2] == "10 passed", got["final"]
    assert "which this run has not reached" in got["paused"]["at"] and not got["paused"]["missing"]
    assert all(x["scroll"] <= x["W"] for x in got.values() if isinstance(x, dict)), got
    assert "not verified by the loop" in got["activity"]
    assert "blocking findings:" not in got["activity"], got["activity"]
