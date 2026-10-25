# tests/ui/test_efficacy_exempt.py
# Purpose: Checks how the run page states an exempted regression check, a suite that
#   collected nothing, and a loop's own verdict.
# Used by: pytest (scripts/run_tests.py collects it).
#
# When Haskap records why revert-and-rerun did not apply to a change (efficacy_exempted:
# a loop that measures the change itself, a base with no suite, tests already failing,
# an approved removal), the check reads as exempted, in a neutral state, with that
# reason in plain words in Activity, the shared execution model, Review and the header;
# never as a failure and never by its key. Without such a record it stays a failure.
# A suite that collected nothing did not fail: "found no tests to run".
# A loop's verdict is its recorded outcome: a report loop over code with no tests is not
# summed up as "Builder failed its tests".
# The records are simulated (written with tests/support/audit_fixture); no agent runs.

from __future__ import annotations

import threading
import time
from pathlib import Path

import pytest

from harness.record import events
from harness.ui import reader, story
from tests.support import audit_fixture as af
from tests.support import signin
from tests.support.browser import CHROME, Page
from tests.support.shots import shots_folder

SHOTS = shots_folder("efficacy-exempt")
REASONS = ["loop_measured", "no_suite_at_base", "already_failing", "approved_removal"]


# Writes a run with one change built in round 1 (branch b1) whose regression check came
# back unverified.
# Inputs: reason, when set, adds Haskap's exemption with round_ as its round; tests is
# the tests check outcome; loop_outcome adds a LoopOutcome record; status is the run's
# outcome.
# Returns: the run directory.
def _run(root: Path, run_id: str, *, reason: str | None, round_: int = 3, tests: str = "passed",
         loop_outcome: str | None = None, status: str = "awaiting_approval") -> Path:
    rd = root / run_id
    recs = [af.run_start(), af.round_start(1),
            af.build(branch="b1", candidate_id="candidate-a", tests_passed=tests == "passed",
                     efficacy_outcome="unverified", efficacy_detail="the candidate added no test"),
            events.CheckStarted(check="tests", ticket_id="T-1", round=1, candidate_id="candidate-a"),
            events.CheckEnded(check="tests", outcome=tests, duration_ms=1000, ticket_id="T-1", round=1,
                              candidate_id="candidate-a", detail="no tests ran" if tests != "passed" else "ok"),
            events.CheckStarted(check="efficacy", ticket_id="T-1", round=1, candidate_id="candidate-a"),
            events.CheckEnded(check="efficacy", outcome="unverified", duration_ms=1000, ticket_id="T-1",
                              round=1, candidate_id="candidate-a",
                              detail="the candidate added no test, so nothing exercises the change")]
    if reason:
        recs.append(events.EfficacyExempted(ticket_id="T-1", round=round_, branch="b1", reason=reason,
                                            detail="measured by Haskap (simulated)",
                                            already_failing=["tests/test_old.py::test_bug"]
                                            if reason == "already_failing" else [], base_ref="0" * 40))
    if loop_outcome:
        recs.append(events.LoopOutcome(ticket_id="T-1", blueprint="computational-research", kind=loop_outcome,
                                       status=status, detail="H1 not supported (simulated)", iterations=2,
                                       state_version=5))
    recs += [af.outcome(status), af.run_end()]
    return af.write(rd, *recs)


# Returns the efficacy check's entry from a live view's timeline.
def _efficacy(lv: dict) -> dict:
    return next(o for o in lv["timeline"] if o.get("check") == "efficacy")


# Each exemption reason reads as a skipped, exempted check with its reason in words in
# Activity, the execution model, Review and the header note.
@pytest.mark.parametrize("reason", REASONS)
def test_an_exempted_regression_check_reads_as_exempted_everywhere(tmp_path, reason):
    rd = _run(tmp_path / "runs", "run-x", reason=reason)
    lv = reader.live_view(rd)
    op = _efficacy(lv)
    words = story.exemption_words(reason, ["tests/test_old.py::test_bug"])
    # Activity: neutral, with the recorded reason in words.
    assert op["outcome"] == "exempted" and op["state"] == "skipped", op
    assert op["exemption"]["why"] == words["why"] and "_" not in words["why"].split(" (")[0]
    # The shared execution model (Graph, header) agrees.
    ex = next(x for x in lv["execution"]["executions"] if x["id"].startswith("check:efficacy:"))
    assert ex["state"] == "skipped"
    # Review: the change did not fail a check, and its regression says why.
    cand = next(c for c in lv["candidates"] if c["candidate_id"] == "candidate-a")
    assert cand["state"] != "failed_check" and cand["regression"]["exempted"]["why"] == words["why"]
    assert not any(r.startswith("regression check:") for r in cand.get("reasons") or [])
    # The header's note, in words.
    assert lv["outcome"]["efficacy_exempt_words"] == [story.exemption_words(reason)["why"]]


# An unverified regression check with no exemption record stays failed, and its change
# stays failed_check.
def test_without_a_recorded_exemption_it_stays_a_failure(tmp_path):
    lv = reader.live_view(_run(tmp_path / "runs", "run-y", reason=None))
    op = _efficacy(lv)
    assert op["outcome"] == "unverified" and op["state"] == "failed"
    cand = next(c for c in lv["candidates"] if c["candidate_id"] == "candidate-a")
    assert cand["state"] == "failed_check"


# A suite that collected nothing is summed up as "found no tests to run"; a report
# loop's summary is its negative result, with no candidate line.
def test_a_suite_that_found_nothing_did_not_fail_and_a_loop_is_summed_up_by_its_outcome(tmp_path):
    build = reader.live_view(_run(tmp_path / "runs", "run-b", reason="loop_measured",
                                  tests="collected_nothing", status="escalated_gate"))
    assert [c["what"] for c in build["summary"]["candidates"]] == ["found no tests to run"]
    loop = reader.live_view(_run(tmp_path / "runs", "run-l", reason=None, tests="collected_nothing",
                                 loop_outcome="negative_result", status="report_ready"))
    assert loop["summary"]["candidates"] == []
    assert loop["summary"]["loop"].startswith("Valid negative result: H1 not supported")


# ------------------------------------------------------------------ the page

# In Chrome, the Activity row, the Files, Approve and Review tabs and the report loop's
# header never say failed or the reason key for an exemption.
# Desktop 1440x960; screenshots when HASKAP_TEST_SHOTS is set.
@pytest.mark.browser
@pytest.mark.skipif(CHROME is None, reason="no headless Chrome here")
@pytest.mark.parametrize("size", ["desktop"])
def test_the_page_never_says_failed_or_the_key_for_an_exemption(tmp_path, size):
    from harness.config import load_config
    from harness.ui import server

    root = tmp_path / "ex" / "runs"
    _run(root, "run-ex", reason="loop_measured")
    _run(root, "run-rep", reason=None, tests="collected_nothing", loop_outcome="negative_result",
         status="report_ready")
    repo = Path(__file__).resolve().parents[2]
    config = load_config(repo / "config/pipeline.yaml").model_copy(update={"runs_root": root})
    srv = server.serve(config=config, config_path=repo / "config/pipeline.yaml",
                       tickets_root=tmp_path / "ex" / "tickets", port=0)
    threading.Thread(target=srv.serve_forever, daemon=True).start()
    base = f"http://127.0.0.1:{srv.server_address[1]}"
    w, h = {"desktop": (1440, 960), "phone": (390, 844)}[size]
    page = Page(tmp_path / f"chrome-{time.monotonic_ns()}", width=w, height=h)
    try:
        signin.open_signed_in(page, base, "/#run/run-ex/activity", session=signin.owner_session(base))
        page.js("await until(() => [...document.querySelectorAll('[data-part=timeline] li.tl')]"
                ".some(li => /Regression test/.test(li.textContent)), 20000); return 1")
        row = page.js("const li = [...document.querySelectorAll('[data-part=timeline] li.tl')]"
                      ".find(li => /Regression test/.test(li.textContent));"
                      " li.scrollIntoView({block: 'center'}); return [li.dataset.st, li.innerText]")
        if SHOTS.name:
            SHOTS.mkdir(parents=True, exist_ok=True)
            page.shot(SHOTS / f"efficacy-exempt-activity-{size}-standin.png")
        # Files, Approve (where shown) and Review: none says failed or the key.
        page.js("document.getElementById('tab-files').click(); await new Promise(r => setTimeout(r, 600)); return 1")
        review = page.js("return document.body.innerText")
        page.js("const t = document.getElementById('tab-approve'); if (t) t.click();"
                " await new Promise(r => setTimeout(r, 600)); return 1")
        review += page.js("return document.body.innerText")
        page.js("document.getElementById('tab-review').click(); await new Promise(r => setTimeout(r, 300)); return 1")
        review += page.js("return document.body.innerText")
        page.js("location.hash = '#run/run-rep'; await until(() => /negative result/i.test("
                "(document.querySelector('[data-part=run-summary]') || {}).innerText || ''), 20000); return 1")
        head = page.js("return document.querySelector('[data-part=run-summary]').innerText")
        page.js("document.getElementById('tab-review').click(); await new Promise(r => setTimeout(r, 600)); return 1")
        rep_review = page.js("return document.body.innerText")
        if SHOTS.name:
            page.js("window.scrollTo(0, 0); return 1")
            page.shot(SHOTS / f"report-loop-header-{size}-standin.png")
        assert not page.errors, page.errors
    finally:
        page.close()
        srv.shutdown()
        srv.server_close()
    assert row[0] == "skipped", row
    assert "FAILED" not in row[1].upper().split("REGRESSION")[0] and "Failed" not in row[1], row
    assert "Regression test not run per increment" in row[1] and "the loop measures the change itself" in row[1]
    for text in (row[1], review, head):
        assert "loop_measured" not in text and "efficacy exempt" not in text
    assert "Regression test not verified" not in review
    assert "failed its tests" not in head and "Valid negative result: H1 not supported" in head
    # A suite that collected nothing is said so, not as failing tests.
    assert "No tests found to run" in rep_review and "Tests fail" not in rep_review


# The headline's clause for a regression check that could not run says it cannot be
# approved, not that it failed.
@pytest.mark.parametrize(("outcome", "said"), [
    ("could_not_run", "cannot be approved: its regression check could not run"),
    ("unverified", "failed the regression check"),
])
def test_a_regression_check_that_could_not_run_is_not_said_as_failed(outcome, said):
    cand = {"builder_id": "builder-a", "candidate_id": "candidate-a", "round": 1,
            "state": "failed_check", "regression": {"outcome": outcome, "detail": "x"},
            "reasons": ["regression check: the efficacy check could not run: could not "
                        "verify: the suite was interrupted" if outcome == "could_not_run"
                        else "regression check: the suite still passes"]}
    [shown] = story.outcome_summary("escalated_round_cap", [cand])["candidates"]
    assert shown["what"] == said, shown


_COUNTED = ("with the source reverted, the candidate's tests cannot be collected only because "
            "they import names this change adds: tests/test_textstats.py cannot import "
            "reading_time from textstats, which this change adds to textstats/__init__.py "
            "(absent at the base commit). The same tests collect and pass with the change, so "
            "they fail without it")


# In Chrome, the Review tab's regression line shows the check's reason: the tests failed
# without the change because they could not import the new name.
@pytest.mark.browser
@pytest.mark.skipif(CHROME is None, reason="no headless Chrome here")
def test_the_review_tab_says_why_a_verified_regression_check_counted(tmp_path):
    from harness.config import load_config
    from harness.ui import server

    root = tmp_path / "v" / "runs"
    af.write(root / "run-v", af.run_start(), af.round_start(1),
             af.build(efficacy_outcome="verified", efficacy_detail=_COUNTED),
             events.CheckStarted(check="efficacy", ticket_id="T-1", round=1, candidate_id="candidate-a"),
             events.CheckEnded(check="efficacy", outcome="verified", duration_ms=1000, ticket_id="T-1",
                               round=1, candidate_id="candidate-a", detail=_COUNTED),
             af.outcome("awaiting_approval"), af.run_end())
    repo = Path(__file__).resolve().parents[2]
    config = load_config(repo / "config/pipeline.yaml").model_copy(update={"runs_root": root})
    srv = server.serve(config=config, config_path=repo / "config/pipeline.yaml",
                       tickets_root=tmp_path / "v" / "tickets", port=0)
    threading.Thread(target=srv.serve_forever, daemon=True).start()
    base = f"http://127.0.0.1:{srv.server_address[1]}"
    page = Page(tmp_path / f"chrome-{time.monotonic_ns()}", width=1440, height=900)
    try:
        signin.open_signed_in(page, base, "/#run/run-v/review", session=signin.owner_session(base))
        line = page.js("const r = await until(() => document.querySelector("
                       "'#panel-review [data-part=regression-check]'), 20000);"
                       " r.closest('details.rv-sec').open = true; r.querySelector('details.ck-more').open = true;"
                       " await new Promise(res => setTimeout(res, 100));"
                       " r.scrollIntoView({block: 'center'}); return r.innerText")
        if SHOTS.name:
            SHOTS.mkdir(parents=True, exist_ok=True)
            page.shot(SHOTS / "regression-counted-review-desktop-standin.png")
        assert not page.errors, page.errors
    finally:
        page.close()
        srv.shutdown()
        srv.server_close()
    assert "Regression test verified" in line and "Fails without the change" in line, line
    assert "cannot import reading_time from textstats" in line, line
