# tests/ui/test_not_yet_due.py
# Purpose: Checks that a milestone loop's later milestone's tests read "Not yet due",
#   never failed, in every view.
# Used by: pytest (scripts/run_tests.py collects it).
#
# The views are Activity, Review (completeness and candidate checks), Graph and
# Troubleshooting.
# Due failures still block; a verification recorded before not_yet_due was written (only
# the focus) or one that cannot be read is said as unknown and counted as due: nothing
# is excused after the fact.
# SIMULATED records (tests/support/due_world.py); HASKAP_TEST_SHOTS names a directory
# for screenshots (labelled -standin).

from __future__ import annotations

import json
import threading
import time
from pathlib import Path

import pytest

from harness.ui import completeness_view, context_view, due_view, reader, run_graph
from harness.ui import run_troubleshooting as ts
from tests.support import due_world as dw
from tests.support import signin
from tests.support.browser import CHROME, Page
from tests.support.shots import shots_folder

SHOTS = shots_folder("not-yet-due")
SIZES = {"desktop": (1440, 1000), "phone": (390, 844)}


# Writes six milestone runs under `root`: each record kind (recorded, derived, unknown),
# with and without a due failure.
# Returns: run id to run folder, ids like run-ms-recorded-ok and run-ms-recorded-due.
def _runs(root: Path) -> dict[str, Path]:
    out = {}
    for rec in ("recorded", "derived", "unknown"):
        for due_failure in (False, True):
            rid = f"run-ms-{rec}-{'due' if due_failure else 'ok'}"
            out[rid] = dw.milestone_run(root, rid, record=rec, due_failure=due_failure)
    return out


# At M1, the AC2 test and the test naming no criterion are not yet due in the judgement,
# completeness, Activity, Review candidates, the execution model, the graph and
# Troubleshooting; the build is verified by the loop.
@pytest.mark.parametrize("record", ["recorded"])
def test_a_later_milestone_s_tests_are_not_yet_due_everywhere(tmp_path, record):
    d = dw.milestone_run(tmp_path / "runs", "run-ms", record=record)
    [j] = due_view.judgements(d)
    assert j["source"] == record and j["milestone"] == "M1" and j["final"] is False
    assert {x["test"] for x in j["not_yet_due"]} == {dw.AC2_TEST, dw.WHOLE_TEST} and j["due_failed"] == []
    # Completeness: AC2 is not yet due, nothing blocks, nothing is "met" by it.
    rep = completeness_view.of(d)
    by = {c["id"]: c for c in rep["criteria"]}
    assert by["AC2"]["status"] == "not_yet_due" and by["AC1"]["status"] == "covered"
    assert rep["blocking"] == [] and rep["unnamed_failures"] == [] and not rep["headline"]
    assert rep["not_yet_due"] == ["AC2"] and rep["complete"] is False and rep["covered"] == 1
    # Activity: both test runs are "passed where due", with what was deferred.
    lv = context_view.with_names(reader.live_view(d), d)
    checks = {o["check"]: o for o in lv["timeline"] if o.get("kind") == "check"}
    for name in ("tests", "acceptance_tests"):
        assert checks[name]["outcome"] == "not_yet_due" and checks[name]["state"] == "done", checks[name]
        assert checks[name]["recorded_outcome"] == "failed" and checks[name]["due"]["due_failed"] == []
    assert checks["acceptance_tests"]["due"]["not_yet_due"] == [dw.AC2_TEST, dw.WHOLE_TEST]
    # Review: the acceptance run and the candidate's suite.
    [run] = lv["acceptance_tests"]["runs"]
    assert set(run["due"]["not_yet_due"]) == {dw.AC2_TEST, dw.WHOLE_TEST} and run["due"]["source"] == record
    [cand] = lv["candidates"]
    assert cand["tests"]["passed_where_due"] and cand["tests"]["not_yet_due"] == [dw.AC2_TEST]
    assert cand["state"] != "failed_check" and not any(r.startswith("tests:") for r in cand["reasons"])
    # The loop's verdict on the build, as the execution model (the page's) says it.
    ex = {c["key"]: c for r in lv["execution"]["rounds"] for c in r["candidates"]}
    assert ex["r1:candidate-a"]["state"] == cand["state"] == "loop_verified", ex
    assert ex["r1:candidate-a"]["missing"] == []
    # Graph: the builder's and the checks' results.
    g = {n["id"]: n for n in run_graph.build(d)["nodes"]}
    assert g["step:checks"]["state"] == "completed" and "1 not yet due" in g["step:checks"]["result"]
    assert "; tests pass where due; 1 not yet due; verified by the loop" in g["agent:builder-a"]["result"]
    assert g["agent:builder-a"]["result_tone"] == "ok"
    # Troubleshooting.
    [m] = ts.build_run(d)["summary"]["milestone_checks"]
    assert m["milestone"] == "M1" and m["due_failed"] == [] and set(m["not_yet_due"]) == {dw.AC2_TEST, dw.WHOLE_TEST}


# A failing AC1 test blocks (completeness not ready, checks failed, candidate not
# verified by the loop, graph in error) while AC2 stays not yet due.
@pytest.mark.parametrize("record", ["recorded"])
def test_a_due_failure_still_blocks_beside_the_ones_not_yet_due(tmp_path, record):
    d = dw.milestone_run(tmp_path / "runs", "run-ms", record=record, due_failure=True)
    rep = completeness_view.of(d)
    by = {c["id"]: c for c in rep["criteria"]}
    assert by["AC1"]["status"] == "failing" and by["AC2"]["status"] == "not_yet_due"
    assert rep["blocking"] == ["AC1"] and rep["headline"].startswith("Not ready: 1 required")
    lv = reader.live_view(d)
    checks = {o["check"]: o for o in lv["timeline"] if o.get("kind") == "check"}
    for name in ("tests", "acceptance_tests"):
        assert checks[name]["outcome"] == "failed" and checks[name]["state"] == "failed"
        assert checks[name]["due"]["due_failed"] == [dw.AC1_TEST], checks[name]
    [cand] = lv["candidates"]
    assert not cand["tests"]["passed_where_due"] and cand["tests"]["due_failed"] == [dw.AC1_TEST]
    ex = {c["key"]: c for r in lv["execution"]["rounds"] for c in r["candidates"]}
    assert ex["r1:candidate-a"]["state"] == "loop_not_verified", ex
    assert "AC1 is not met" in " ".join(ex["r1:candidate-a"]["reasons"])
    g = {n["id"]: n for n in run_graph.build(d)["nodes"]}
    assert g["step:checks"]["state"] == "failed" and g["agent:builder-a"]["result_tone"] == "err"
    [m] = ts.build_run(d)["summary"]["milestone_checks"]
    assert m["due_failed"] == [dw.AC1_TEST]


# A verification state that cannot be read, or an older one without not_yet_due, gives
# source "unknown" and counts its failing later tests as due and blocking.
@pytest.mark.parametrize("record", ["unknown", "derived"])   # derived: an older record, only the focus
def test_an_unreadable_or_older_verification_is_unknown_and_counted_as_due(tmp_path, record):
    d = dw.milestone_run(tmp_path / "runs", "run-ms", record=record)
    [j] = due_view.judgements(d)
    assert j["source"] == "unknown" and j["not_yet_due"] == []
    rep = completeness_view.of(d)
    by = {c["id"]: c for c in rep["criteria"]}
    assert by["AC2"]["status"] == "failing" and rep["blocking"] == ["AC2"]
    assert any("not recorded" in n for n in by["AC2"]["notes"])
    checks = {o["check"]: o for o in reader.live_view(d)["timeline"] if o.get("kind") == "check"}
    assert checks["acceptance_tests"]["outcome"] == "failed" and checks["acceptance_tests"]["due"]["source"] == "unknown"
    [m] = ts.build_run(d)["summary"]["milestone_checks"]
    assert m["source"] == "unknown" and set(m["due_failed"]) == {dw.AC2_TEST, dw.WHOLE_TEST}


# "Not yet due" holds only while the run can still reach that milestone. A run paused or stopped
# by the person (resumable) keeps it; one that ended for good after M1 (its round cap) says AC2
# is unverified, not reached, in completeness and in the Review/Approve evidence, where approval
# accepts it as not independently verified; nothing is counted as failed for it.
@pytest.mark.parametrize("status", ["interrupted", "escalated_round_cap"])
def test_not_yet_due_holds_only_while_the_run_can_reach_the_milestone(tmp_path, status):
    from harness.ui import evidence_view

    d = dw.milestone_run(tmp_path / "runs", "run-ms", status=status)
    [j] = due_view.judgements(d)
    rep, ev = completeness_view.of(d), evidence_view.of(d)
    ac2 = {c["id"]: c for c in rep["criteria"]}["AC2"]
    row = {r["id"]: r for r in ev["criteria"]}["AC2"]
    assert rep["blocking"] == [] and rep["unnamed_failures"] == []
    if status == "interrupted":
        assert not rep["headline"] and j["reachable"] is True and ac2["status"] == row["status"] == "not_yet_due"
        assert "AC2" not in ev["acceptance"]["needs"] and "1 not yet due" in ev["acceptance"]["summary"]
        return
    assert j["reachable"] is False
    assert ac2["status"] == "not_reached" and ac2["evidence_state"] == "unverified" and ac2["failures"] == []
    assert ac2["evidence_reason"].startswith("Not reached: the run ended") and rep["not_yet_due"] == []
    assert rep["incomplete"] == ["AC2"] and "not yet due" not in rep["summary"]
    assert rep["headline"].endswith("1 criterion needs verification") and "AC2 (not reached" in rep["why"]
    assert row["status"] == "not_reached" and row["class"] == "unverified"
    assert row["reason"].startswith("Not reached")
    assert ev["acceptance"]["needs"] == ["AC2"] and "not yet due" not in ev["acceptance"]["summary"]
    assert ev["acceptance"]["acknowledgment"].startswith("I understand that 1 criterion")


# A measured loop that is not a milestone loop has no due judgements and no milestone
# checks in Troubleshooting.
def test_a_run_that_is_no_milestone_loop_is_unchanged(tmp_path):
    d = dw.review_run(tmp_path / "runs", "run-rv")
    assert due_view.judgements(d) == []
    assert "milestone_checks" not in ts.build_run(d)["summary"]


# ------------------------------------------------------------------ in Chrome

# A UI server on a scratch port over the six runs of _runs, with a signed-in session.
# Yields: {"base": the server URL, "session": a new sign-in session token}; shuts the
# server down afterwards.
@pytest.fixture
def served(tmp_path):
    from harness.config import load_config
    from harness.ui import server

    root = tmp_path / "nyd" / "runs"
    _runs(root)
    # A run that ended for good after M1 (its round cap): M2 is never reached.
    dw.milestone_run(root, "run-ms-ended", status="escalated_round_cap")
    repo = Path(__file__).resolve().parents[2]
    config = load_config(repo / "config/pipeline.yaml").model_copy(update={"runs_root": root})
    srv = server.serve(config=config, config_path=repo / "config/pipeline.yaml",
                       tickets_root=tmp_path / "nyd" / "tickets", port=0)
    threading.Thread(target=srv.serve_forever, daemon=True).start()
    base = f"http://127.0.0.1:{srv.server_address[1]}"
    try:
        yield {"base": base, "session": signin.owner_session(base), "root": str(root)}
    finally:
        srv.shutdown()
        srv.server_close()


# Saves a viewport screenshot after a short settle, when HASKAP_TEST_SHOTS is set.
def _shot(page, name: str) -> None:
    if SHOTS.name:
        SHOTS.mkdir(parents=True, exist_ok=True)
        page.js("await new Promise(r => setTimeout(r, 300)); return 1")
        page.shot(SHOTS / name)


# Opens the Review tab's folded sections once they are drawn (their open state survives a redraw).
OPEN_REVIEW = ("await until(() => document.querySelector('#panel-review details.rv-sec'), 20000);"
               " for (const d of document.querySelectorAll('#panel-review details.rv-sec')) d.open = true; return 1")
SEE = """const want = %s, sel = %s;
  await until(() => [...document.querySelectorAll(sel)].some(x => x.offsetParent && x.textContent.includes(want)), 20000);
  const x = [...document.querySelectorAll(sel)].find(x => x.offsetParent && x.textContent.includes(want));
  x.scrollIntoView({block: 'center'}); return x.innerText;"""


# In Chrome, for the recorded runs with and without a due failure: Activity, Review
# completeness and checks, the candidate verdict, the graph's checks result and
# Troubleshooting say "not yet due", and the due failure still says failed.
@pytest.mark.browser
@pytest.mark.skipif(CHROME is None, reason="no headless Chrome here")
@pytest.mark.parametrize("size", ["desktop"])
def test_the_page_says_not_yet_due_in_every_view(served, tmp_path, size):
    w, h = SIZES[size]
    page = Page(tmp_path / f"chrome-{time.monotonic_ns()}", width=w, height=h)
    got = {}
    try:
        signin.open_signed_in(page, served["base"], "/", session=served["session"])
        for rid in ("run-ms-recorded-ok", "run-ms-recorded-due"):
            page.js(f"location.hash = '#run/{rid}/activity'; return 1")
            got[rid, "activity"] = page.js(SEE % (json.dumps("Acceptance tests"),
                                                  json.dumps("[data-part=timeline] li.tl")))
            got[rid, "activity-st"] = page.js("return [...document.querySelectorAll('[data-part=timeline] li.tl')]"
                                              ".find(li => li.textContent.includes('Acceptance tests')).dataset.st || ''")
            _shot(page, f"nyd-activity-{rid[7:]}-{size}-standin.png")
            page.js(f"location.hash = '#run/{rid}/review'; return 1")
            page.js(OPEN_REVIEW)
            # Completeness is the Review tab's criteria section, its count the summary's row.
            got[rid, "completeness"] = page.js(SEE % (json.dumps("Acceptance criteria"), json.dumps("[data-part=completeness]")))
            got[rid, "criteria-row"] = page.js("return document.querySelector('#panel-review [data-row=criteria] dd').innerText")
            got[rid, "missing"] = page.js("return [...document.querySelectorAll('#panel-review [data-part=criterion]')]"
                                          ".filter(li => li.dataset.status !== 'covered')"
                                          ".map(li => [li.dataset.status, getComputedStyle(li.querySelector('.ck-word')).color])")
            _shot(page, f"nyd-review-completeness-{rid[7:]}-{size}-standin.png")
            got[rid, "checks"] = page.js(SEE % (json.dumps("Tests "), json.dumps("#panel-review .ck-item")))
            got[rid, "cand"] = page.js("return document.querySelector('#panel-review .cand-title').innerText + ' | '"
                                       " + ((document.querySelector('#panel-review [data-part=loop-verdict]') || {}).innerText || '')")
            _shot(page, f"nyd-review-checks-{rid[7:]}-{size}-standin.png")
            page.js(f"location.hash = '#run/{rid}/graph'; return 1")
            got[rid, "graph"] = page.js("""const n = await until(() => document.querySelector('#panel-graph .g-node[data-node="step:checks"]'), 20000);
              n.scrollIntoView({block: 'center'}); n.focus(); n.dispatchEvent(new KeyboardEvent('keydown', {key: 'Enter', bubbles: true}));
              const r = await until(() => document.querySelector('#panel-graph [data-part=graph-result]'), 10000); return r.innerText;""")
            _shot(page, f"nyd-graph-{rid[7:]}-{size}-standin.png")
            page.js(f"location.hash = '#run/{rid}'; await until(() => document.querySelector('#run-diagnostics'), 20000); return 1")
            page.click("#run-diagnostics")
            page.click("#menu-troubleshooting")
            got[rid, "trouble"] = page.js("""const s = await until(() => document.querySelector('.modal [data-part=report-milestones]'), 20000);
              s.scrollIntoView({block: 'start'}); return s.innerText;""")
            _shot(page, f"nyd-troubleshooting-{rid[7:]}-{size}-standin.png")
            page.js("document.querySelector('.modal').dispatchEvent(new KeyboardEvent('keydown', {key: 'Escape', bubbles: true}));"
                    " await until(() => !document.querySelector('.modal'), 5000); return 1")
        assert not page.errors, page.errors
    finally:
        page.close()
    ok, due = "run-ms-recorded-ok", "run-ms-recorded-due"
    assert "Acceptance tests passed where due" in got[ok, "activity"] and "2 not yet due at M1" in got[ok, "activity"]
    assert got[ok, "activity-st"] == "completed", got
    assert "1 not yet due at M1" in got[ok, "criteria-row"] and "AC2: not yet due" in got[ok, "completeness"], got[ok, "completeness"]
    assert "Not ready" not in got[ok, "completeness"]
    # Said as neither a failure (red) nor a pass.
    [(status, colour)] = got[ok, "missing"]
    assert status == "not_yet_due" and colour != dict(got[due, "missing"])["failing"], got
    assert "Tests pass where due\n1 not yet due: " + dw.AC2_TEST in got[ok, "checks"], got[ok, "checks"]
    assert "Passed where due; 1 not yet due" in got[ok, "graph"]
    assert "Verified by the loop" in got[ok, "cand"] and "Interrupted" not in got[ok, "cand"], got[ok, "cand"]
    assert "Not verified by the loop" in got[due, "cand"] and "AC1 is not met" in got[due, "cand"], got[due, "cand"]
    assert "Every due test passed." in got[ok, "trouble"] and "Not yet due (2)" in got[ok, "trouble"]
    # A due failure still says failed, everywhere.
    assert "Acceptance tests failed" in got[due, "activity"] and "1 due test failed" in got[due, "activity"]
    assert got[due, "activity-st"] == "failed"
    assert "AC1: failed" in got[due, "completeness"] and "AC2: not yet due" in got[due, "completeness"], got[due, "completeness"]
    assert "1 due test failed; 1 not yet due" in got[due, "graph"]
    assert "Due and failed or without a result (1, these blocked)" in got[due, "trouble"]



# In Chrome, a run that ended for good after M1: Activity, Review (criteria and checks), the
# graph's checks result and Troubleshooting say the later milestone's tests and criterion were
# not reached, never "not yet due"; the views' records carry the judgement's reachable False.
@pytest.mark.browser
@pytest.mark.skipif(CHROME is None, reason="no headless Chrome here")
def test_an_ended_run_says_not_reached_in_every_view(served, tmp_path):
    d = Path(served["root"]) / "run-ms-ended"
    lv = reader.live_view(d)
    checks = {o["check"]: o for o in lv["timeline"] if o.get("kind") == "check"}
    assert checks["acceptance_tests"]["due"]["reachable"] is False
    assert "not yet due" not in json.dumps(run_graph.build(d)).lower()
    [m] = ts.build_run(d)["summary"]["milestone_checks"]
    assert m["reachable"] is False and set(m["not_yet_due"]) == {dw.AC2_TEST, dw.WHOLE_TEST}
    page = Page(tmp_path / f"chrome-{time.monotonic_ns()}", width=1440, height=1000)
    got = {}
    try:
        signin.open_signed_in(page, served["base"], "/", session=served["session"])
        page.js("location.hash = '#run/run-ms-ended/activity'; return 1")
        got["activity"] = page.js(SEE % (json.dumps("Acceptance tests"), json.dumps("[data-part=timeline] li.tl")))
        page.js("location.hash = '#run/run-ms-ended/review'; return 1")
        page.js(OPEN_REVIEW)
        got["review"] = page.js(SEE % (json.dumps("Acceptance criteria"), json.dumps("#panel-review")))
        _shot(page, "nyd-ended-review-desktop-standin.png")
        page.js("location.hash = '#run/run-ms-ended/graph'; return 1")
        got["graph"] = page.js("""const n = await until(() => document.querySelector('#panel-graph .g-node[data-node="step:checks"]'), 20000);
          n.scrollIntoView({block: 'center'}); n.focus(); n.dispatchEvent(new KeyboardEvent('keydown', {key: 'Enter', bubbles: true}));
          const r = await until(() => document.querySelector('#panel-graph [data-part=graph-result]'), 10000); return r.innerText;""")
        page.js("location.hash = '#run/run-ms-ended'; await until(() => document.querySelector('#run-diagnostics'), 20000); return 1")
        page.click("#run-diagnostics")
        page.click("#menu-troubleshooting")
        got["trouble"] = page.js("""const s = await until(() => document.querySelector('.modal [data-part=report-milestones]'), 20000);
          s.scrollIntoView({block: 'start'}); return s.innerText;""")
        _shot(page, "nyd-ended-troubleshooting-desktop-standin.png")
        assert not page.errors, page.errors
    finally:
        page.close()
    for view, text in got.items():
        assert "not yet due" not in text.lower(), (view, text)
    assert "2 not reached" in got["activity"], got["activity"]
    assert "AC2: unverified" in got["review"] and "Not reached" in got["review"], got["review"]
    assert "not reached" in got["graph"].lower(), got["graph"]
    assert "Not reached (2)" in got["trouble"], got["trouble"]


# A required acceptance test listed only as uncounted evidence of a met criterion still
# fails the required check: the completeness report names it and says not ready, as
# harness.decide.acceptance_gate does.
def test_a_failed_test_counted_for_no_criterion_still_blocks(tmp_path):
    from harness.record import events
    from tests.support import audit_fixture as af

    uncounted = "tests/test_notes_acceptance.py::test_cli_runs_without_site_packages"
    crit = [{"id": "AC1", "text": "notes add stores a note", "status": "covered", "basis": "execution",
             "evidence": [{"kind": "test", "test": uncounted, "result": "failed", "origin": "acceptance",
                           "not_counted": "a repository test does not show how the work was done"},
                          {"kind": "execution", "name": "The run's records", "result": "passed"}]}]
    d = tmp_path / "runs" / "run-plain"
    af.write(d, af.run_start(), events.Completeness(
        ticket_id="T-1", round=1, branch="b1", candidate_id="candidate-a", criteria_source="listed",
        criteria=crit, covered=1, total=1, incomplete=[], complete=True, tests_ran=True, note="",
        unknown=[], blocking=[], acceptance={"total": 1, "passed": 0, "failed": [uncounted], "unknown": []}),
        af.outcome("escalated_gate"), af.run_end())
    rep = completeness_view.of(d)
    assert rep["unnamed_failures"] == [uncounted] and rep["headline"].startswith("Not ready: 1 required")


# When the completeness record and the acceptance test run list different failing tests,
# every view counts their union with where each is recorded, and a failure only the run
# records is due and blocks.
def test_every_view_counts_one_account_of_the_verification_s_tests(tmp_path):
    d = dw.milestone_run(tmp_path / "runs", "run-ms", record="recorded", split=True)
    [j] = due_view.judgements(d)
    later = {x["test"]: x["sources"] for x in j["not_yet_due"]}
    assert later == {dw.AC2_TEST: ["completeness", "acceptance_run"], dw.WHOLE_TEST: ["completeness"]}
    assert j["due_failed"] == [dw.RUN_ONLY_TEST] and j["sources"][dw.RUN_ONLY_TEST] == ["acceptance_run"]
    lv = reader.live_view(d)
    checks = {o["check"]: o for o in lv["timeline"] if o.get("kind") == "check"}
    acc = checks["acceptance_tests"]["due"]
    assert sorted(acc["not_yet_due"]) == sorted(later) and acc["due_failed"] == [dw.RUN_ONLY_TEST]
    [run] = lv["acceptance_tests"]["runs"]
    assert sorted(run["due"]["not_yet_due"]) == sorted(later) and run["due"]["due_failed"] == [dw.RUN_ONLY_TEST]
    assert run["due"]["sources"][dw.WHOLE_TEST] == ["the completeness record"]
    rep = completeness_view.of(d)
    assert rep["unnamed_failures"] == [dw.RUN_ONLY_TEST] and rep["headline"].startswith("Not ready: 1 required")
    [m] = ts.build_run(d)["summary"]["milestone_checks"]
    assert sorted(m["not_yet_due"]) == sorted(later) and m["due_failed"] == [dw.RUN_ONLY_TEST]
    assert m["recorded_in"] == {dw.WHOLE_TEST: ["the completeness record"],
                                dw.RUN_ONLY_TEST: ["the acceptance test run"]}


# In Chrome, on the split run: Activity, the acceptance tests' card and Troubleshooting
# give the same counts and sources; long test ids wrap so nothing is wider than the
# screen.
@pytest.mark.browser
@pytest.mark.skipif(CHROME is None, reason="no headless Chrome here")
@pytest.mark.parametrize("size", ["desktop"])
def test_the_page_gives_one_number_in_every_view(tmp_path, size):
    from harness.config import load_config
    from harness.ui import server

    root = tmp_path / "split" / "runs"
    dw.milestone_run(root, "run-ms-split", record="recorded", split=True)
    repo = Path(__file__).resolve().parents[2]
    config = load_config(repo / "config/pipeline.yaml").model_copy(update={"runs_root": root})
    srv = server.serve(config=config, config_path=repo / "config/pipeline.yaml",
                       tickets_root=tmp_path / "split" / "tickets", port=0)
    threading.Thread(target=srv.serve_forever, daemon=True).start()
    base = f"http://127.0.0.1:{srv.server_address[1]}"
    w, h = SIZES[size]
    page = Page(tmp_path / f"chrome-{time.monotonic_ns()}", width=w, height=h)
    got = {}
    try:
        signin.open_signed_in(page, base, "/", session=signin.owner_session(base))
        page.js("location.hash = '#run/run-ms-split/activity'; return 1")
        got["activity"] = page.js(SEE % (json.dumps("Acceptance tests"), json.dumps("[data-part=timeline] li.tl")))
        _shot(page, f"nyd-split-activity-{size}-standin.png")
        # The acceptance tests' card is the Details of their checklist line.
        page.js("location.hash = '#run/run-ms-split/review'; return 1")
        page.js(OPEN_REVIEW)
        page.js("const i = await until(() => document.querySelector('#panel-review [data-part=acceptance-check]'), 20000);"
                " i.querySelector('details.ck-more').open = true; await new Promise(r => setTimeout(r, 100)); return 1")
        got["card"] = page.js(SEE % (json.dumps("Acceptance tests written before building"), json.dumps(".spec-card")))
        got["line"] = page.js("return document.querySelector('#panel-review [data-part=acceptance-check] .ck-line').innerText")
        # Long test ids wrap inside the card: nothing in it, nor on the page, is
        # wider than the screen, and the page has no sideways scroll.
        got["fit"] = page.js("""const W = document.documentElement.clientWidth;
          const card = [...document.querySelectorAll('.spec-card')].find(c => c.textContent.includes('Acceptance tests written'));
          // Wider than the screen, or text running out of its own box (a long id that does not wrap).
          const wide = sel => [...document.querySelectorAll(sel)].filter(x => x.offsetParent)
            .filter(x => { const r = x.getBoundingClientRect(); return r.right > W + 0.5 || r.left < -0.5
              || (x.scrollWidth > x.clientWidth + 1 && getComputedStyle(x).overflowX === 'visible' && x.clientWidth > 0); })
            .map(x => x.tagName + '.' + x.className + ': ' + x.textContent.slice(0, 60));
          const out = {W, scroll: document.documentElement.scrollWidth, card: card ? wide('.spec-card, .spec-card *') : ['no card'],
                       page: wide('.thread > .page, .thread > .page *')};
          // Whatever the page holds, it stays within the screen: one more unbreakable word.
          const pg = document.querySelector('.thread > .page'), probe = document.createElement('div');
          probe.style.whiteSpace = 'nowrap'; probe.textContent = 'x'.repeat(400); pg.append(probe);
          out.page_with_probe = Math.round(pg.getBoundingClientRect().right); out.scroll_with_probe = document.documentElement.scrollWidth;
          probe.remove(); return out;""")
        _shot(page, f"nyd-split-review-acceptance-{size}-standin.png")
        page.js("location.hash = '#run/run-ms-split'; await until(() => document.querySelector('#run-diagnostics'), 20000); return 1")
        page.click("#run-diagnostics")
        page.click("#menu-troubleshooting")
        got["trouble"] = page.js("""const s = await until(() => document.querySelector('.modal [data-part=report-milestones]'), 20000);
          s.scrollIntoView({block: 'start'}); return s.innerText;""")
        _shot(page, f"nyd-split-troubleshooting-{size}-standin.png")
        assert not page.errors, page.errors
    finally:
        page.close()
        srv.shutdown()
        srv.server_close()
    fit = got["fit"]
    assert fit["card"] == [] and fit["page"] == [] and fit["scroll"] <= fit["W"], fit
    assert fit["page_with_probe"] <= fit["W"] and fit["scroll_with_probe"] <= fit["W"], fit
    assert "1 due test failed; 2 not yet due at M1" in got["activity"], got["activity"]
    assert "2 not yet due at M1" in got["card"] and "Not yet due (2)" in got["card"], got["card"]
    # A required check of the final gate (harness/decide/acceptance_gate.py), not advice.
    assert "required check" in got["line"] and "advisory" not in got["line"], got["line"]
    assert "(recorded only in the completeness record)" in got["card"], got["card"]
    assert "Not yet due (2)" in got["trouble"] and "Due and failed or without a result (1" in got["trouble"]
    assert "only in the completeness record" in got["trouble"], got["trouble"]
