# tests/ui/test_truthful_views.py
# Purpose: Checks that Review, Activity and the Graph of a resumed run say what its
#   records say, and that truthful.view_claims catches each wrong word.
# Used by: pytest (scripts/run_tests.py collects it).
#
# Assertions the checker withdrew are said as withdrawn, never as corrected or failed
# ("passed, 14 of 14 held (3 assertions withdrawn …)").
# The dependency check the round 2 final checks used is placed from its record (its
# round 1 answer, taken up from the earlier run) in Review, Activity and the Graph,
# never as "Not reached".
# A gate stop whose only failed check could not complete reads "Stopped at the gate: a
# required check could not complete", never as a refusal or "adjust the task"; a real
# refusal keeps its words.
# Reviews are counted from their verdicts ("2 of 2 reviews recorded and approved").
# Synthetic records (tests/support/resumed_views_world.py); the pages in a real Chrome.
# HASKAP_TEST_SHOTS names a directory for screenshots.

from __future__ import annotations

import threading
import time
from pathlib import Path

import pytest

from harness.decide import execution_evidence as xe
from harness.record import truthful
from harness.ui import (
    check_words,
    completeness_view,
    correction_view,
    execution,
    reader,
    run_graph,
)
from tests.support import resumed_views_world as vw
from tests.support import signin
from tests.support.browser import CHROME, Page
from tests.support.shots import shots_folder

SHOTS = shots_folder("truthful-views")
WORD = "passed, 14 of 14 held (3 assertions withdrawn by the checker: not tied to the task)"
ENDING = "Stopped at the gate: a required check could not complete (dependency check)"


# The synthetic resumed run folder (tmp_path/runs/run-1) from resumed_views_world.
@pytest.fixture
def run(tmp_path):
    return vw.resumed(tmp_path / "runs" / "run-1")


# Returns the graph's agent node with role `role`.
def _node(g, role):
    return next(n for n in g["nodes"] if n.get("role") == role and n["kind"] == "agent")


# ------------------------------------------------------------------ the browser count

# Round 2's browser count says 3 assertions withdrawn with their reasons, none failed or
# corrected; the replaced failures move to the correction history, and Activity counts
# the same record the same way.
def test_withdrawn_assertions_are_said_as_withdrawn_never_as_corrected_or_failed(run):
    v = reader.live_view(run)
    r1, r2 = v["specialists"]
    assert r1["count"]["word"] == "passed, 15 of 15 held"
    assert r2["count"]["word"] == WORD
    assert (r2["count"]["withdrawn"], r2["count"]["failed"], r2["count"]["corrected"]) == (3, 0, 0)
    assert set(r2["withdrawn"]) == set(vw.WHY)
    assert r2["withdrawn"]["A15"] == "by the checker, tied to no criterion: " + vw.WHY["A15"]
    # What stands now first; the failures they replace, and "failed the same way", are history.
    assert [x.split(":")[0] for x in r2["evidence"][:3]] == [f"assertion {a}" for a in vw.WHY]
    assert all("withdrawn by its author" in x for x in r2["evidence"][:3])
    assert correction_view.REPLAYED_SAME in r2["correction_history"]
    assert not any("expected 'ok'" in x for x in r2["evidence"]), r2["evidence"]
    assert sum("expected 'ok'" in x for x in r2["correction_history"]) == 3
    # Activity's count reads the same record the same way.
    sp = execution.specialist_result(next(e for e in reader.read_audit(run)
                                          if getattr(e, "EVENT", "") == "specialist_checked"
                                          and e.round == 2))
    assert (sp["assertions"], sp["failed_assertions"], sp["withdrawn"]) == (14, 0, 3)


# check_words.browser_count never says "passed" beside a failed assertion, and names
# selector and expected-value corrections separately.
def test_a_count_never_says_passed_beside_a_failed_assertion():
    rows = [{"id": "A1", "passed": True}, {"id": "A2", "passed": False}]
    said = check_words.browser_count("passed", "Passed", rows)["word"]
    assert said == "not blocking, 1 of 2 failed (1 held)"
    corr = [{"assertion": "A2", "result": "passed", "old_selector": "a", "new_selector": "b"},
            {"assertion": "A3", "result": "passed", "new_expected": "x"},
            {"assertion": "A4", "result": "rejected"}]
    said = check_words.browser_count("failed", "Failed", rows, corr)["word"]
    assert said == ("1 of 2 failed (1 held) (1 selector corrected by the checker; "
                    "1 expected value corrected by the checker)")


# ------------------------------------------------------- one account of the check

# The round 2 final checks' dependency answer is shown as round 1's answer taken up from
# run 0a1b2c, as a warning in Activity, the execution model and the Graph, and never
# among the steps left not reached.
def test_the_dependency_answer_the_final_checks_used_is_placed_from_its_record(run):
    v = reader.live_view(run)
    final = next(c for c in v["candidates"] if c["round"] == 2)
    assert final["dependency"]["word"] == "could not complete"
    assert final["dependency"]["line"] == (
        "Used at the final checks of round 2 on this revision: its round 1 answer to the same "
        "dependency changes (not asked again), taken up from run 0a1b2c.")
    earlier = next(c for c in v["candidates"] if c["round"] == 1)
    assert earlier["dependency"]["line"].startswith("Taken up from run 0a1b2c: it ran between")
    # Activity: its own line in round 2, never among what the stop left undone.
    [op] = [o for o in v["timeline"] if o.get("event") == "dependency"]
    assert (op["round"], op["state"]) == (2, "warning")
    assert op["what"].startswith("The final checks of round 2 used the dependency check's round 1 "
                                 "answer to the same dependency changes, taken up from run 0a1b2c")
    assert "not a refusal" in op["what"]
    left = [s["label"] for o in v["timeline"] if o.get("event") == "not_reached" for s in o["steps"]]
    assert "Dependency check" not in left, left
    ex = v["execution"]
    assert ex["stages"]["0:deps"]["state"] == "warning"
    # The Graph: the same record in round 2, not "Not reached".
    dep = _node(run_graph.build(run), "dependency_check")
    r2 = dep["rounds_view"]["2"]
    assert (r2["state"], r2["line"]) == ("warning", "Could not complete")
    assert "taken up from run 0a1b2c" in r2["detail"] and "round 1 answer" in r2["detail"]


# A browser-acceptance result kept on resume is shown as round 1's completed result,
# kept from run 0a1b2c.
def test_a_specialist_result_kept_on_resume_is_its_round_s_result(run):
    v = reader.live_view(run)
    [op] = [o for o in v["timeline"] if o.get("event") == "specialist"]
    assert (op["round"], op["state"], op["kept_from"]) == (1, "done", "run 0a1b2c")
    assert v["execution"]["stages"]["1:acceptance"]["state"] == "completed"
    r1 = _node(run_graph.build(run), "browser_acceptance")["rounds_view"]["1"]
    assert (r1["state"], r1["line"]) == ("completed", "Passed") and "run 0a1b2c" in r1["detail"]


# ------------------------------------------------------------------ the ending's words

# A gate stop on a check that could not complete has the same not-a-refusal ending in
# the header, execution model, Graph, Activity, gate kinds and run list.
def test_a_gate_ending_on_a_check_that_could_not_complete_is_not_called_a_refusal(run):
    v = reader.live_view(run)
    assert v["phase"]["label"] == ENDING
    assert v["phase"]["next"].startswith("No check refused the change: the dependency check "
                                         "could not complete.")
    assert "adjust the task" not in v["phase"]["next"] and "web search" in v["phase"]["next"]
    assert v["execution"]["run"]["stopped_because"] == ENDING
    assert run_graph.build(run)["run"]["label"] == ENDING
    [end] = [o for o in v["timeline"] if o.get("event") == "outcome"]
    assert end["said"] == "The run stopped at the gate: a required check could not complete " \
                          "(dependency check)"
    [gate] = [o for o in v["timeline"] if o.get("event") == "gate"]
    assert gate["kinds"] == {"incomplete": ["dependency check"], "failed": []}
    final = next(c for c in v["candidates"] if c["round"] == 2)
    assert final["gate"]["kinds"] == gate["kinds"]
    # The run list says it the same way.
    assert reader.gate_ending_of(run, "escalated_gate", {"phase": "blocked"})["label"] == ENDING


# When the dependency check really refused, the ending keeps the gate's refusal words
# and no special label.
def test_a_gate_that_refused_keeps_its_refusal_words(tmp_path):
    d = vw.resumed(tmp_path / "runs" / "run-1", dependency_detail="failed")
    v = reader.live_view(d)
    assert v["phase"]["next"] == reader._PHASE_OF_STATUS["escalated_gate"][2]
    assert "label" not in v["phase"]
    assert run_graph.build(d)["run"]["label"] == reader.STATUS_LABEL["escalated_gate"]
    assert check_words.ending("escalated_gate", reader.read_audit(d)) is None


# ------------------------------------------------------------------ reviews counted

# AC6's evidence and execution_evidence.review_row count 2 of 2 reviews from the
# verdicts; with no verdicts the row says "no review recorded".
def test_the_reviews_are_counted_from_their_verdicts(run):
    comp = completeness_view.of(run)
    [ac6] = comp["criteria"]
    assert ac6["evidence"][0].endswith(": 2 of 2 reviews recorded and approved"), ac6
    rows = [dict(r) for r in reader.read_jsonl(run / "audit.jsonl")]
    row = xe.review_row(rows, ticket_id="T-1", build=type("B", (), {"candidate_id": "candidate-a"}),
                        round_no=2, each=False)
    assert row["detail"] == "2 of 2 reviews recorded and approved" and row["passed"] is True
    none = xe.review_row([], ticket_id="T-1", build=type("B", (), {"candidate_id": "c"}),
                         round_no=1, each=False)
    assert none["detail"] == "no review recorded" and none["passed"] is None


# ------------------------------------------------------------------ the checker

# The records back every claim, and view_claims catches a wrong browser count, a
# dependency step shown not reached, a refusal claimed in the header, Graph or Activity,
# and a wrong AC6 review count.
def test_the_records_back_every_claim_and_each_wrong_word_is_caught(run, monkeypatch):
    assert truthful.unbacked(run) == []
    view, graph = reader.live_view(run), run_graph.build(run)
    rows = [dict(r) for r in reader.read_jsonl(run / "audit.jsonl")]

    # Returns view_claims for view `v` and graph `g` (by default the real ones).
    def caught(v=view, g=graph):
        return truthful.view_claims(run, rows, v, g)

    assert caught() == []
    # Passed beside a failure; corrections or withdrawals the record does not hold.
    for said, why in [("passed, 3 of 17 failed (14 held)", "says passed beside"),
                      (WORD + " (3 selectors corrected by the checker)", "says 3 corrected"),
                      ("passed, 14 of 14 held", "nothing withdrawn")]:
        sp = [dict(x) for x in view["specialists"]]
        sp[1] = {**sp[1], "count": {**sp[1]["count"], "word": said}}
        assert any(why in x for x in caught({**view, "specialists": sp})), said
    # "Not reached" for a step with a record, in the execution model and the graph.
    ex = {**view["execution"], "stages": {**view["execution"]["stages"],
                                          "0:deps": {**view["execution"]["stages"]["0:deps"],
                                                     "state": "not_reached"}}}
    assert any("stage 0:deps" in x for x in caught({**view, "execution": ex}))
    nodes = [dict(n) for n in graph["nodes"]]
    i = next(k for k, n in enumerate(nodes) if n.get("role") == "dependency_check")
    nodes[i]["rounds_view"] = {**nodes[i]["rounds_view"], "2": {"state": "not_reached"}}
    assert any("round 2: shown not reached" in x for x in caught(g={**graph, "nodes": nodes}))
    # Refused when nothing refused.
    for where, v, g in [("header", {**view, "phase": {**view["phase"], "next": reader._PHASE_OF_STATUS[
                            "escalated_gate"][2]}}, graph),
                        ("graph", view, {**graph, "run": {**graph["run"], "label": "Refused at the gate"}}),
                        ("activity", {**view, "timeline": [{**o, "said": ""} if o.get("event") == "outcome"
                                                           else o for o in view["timeline"]]}, graph)]:
        assert any(x.startswith(where + ": says the change was refused") for x in caught(v, g)), where
    # A review count that is not the verdicts'.
    real = completeness_view.of

    # Stand-in completeness view whose AC6 evidence counts "1 of 1 review(s)".
    def old(d):
        out = real(d)
        out["criteria"][0]["evidence"][0] = ("The reviews recorded for the candidate show it: "
                                             "1 of 1 review(s) recorded and approved")
        return out

    monkeypatch.setattr(completeness_view, "of", old)
    assert any("criterion AC6" in x for x in caught())


# ------------------------------------------------------------------ in Chrome

# A signed-in UI server on a free port over the run's runs folder; stops the server
# afterwards.
# Returns: base URL and session.
@pytest.fixture
def served(run):
    from harness.config import load_config
    from harness.ui import server

    repo = Path(__file__).resolve().parents[2]
    config = load_config(repo / "config/pipeline.yaml").model_copy(
        update={"runs_root": run.parent})
    srv = server.serve(config=config, config_path=repo / "config/pipeline.yaml",
                       tickets_root=run.parent.parent / "tickets", port=0)
    threading.Thread(target=srv.serve_forever, daemon=True).start()
    base = f"http://127.0.0.1:{srv.server_address[1]}"
    try:
        yield {"base": base, "session": signin.owner_session(base)}
    finally:
        srv.shutdown()
        srv.server_close()


# Saves screenshot `name`-standin.png when HASKAP_TEST_SHOTS is set.
def _shot(page, name):
    if SHOTS.name:
        SHOTS.mkdir(parents=True, exist_ok=True)
        page.shot(SHOTS / f"{name}-standin.png")


REVIEW_JS = """
  const b = await until(() => document.querySelector('[data-part="specialist-check"]'), 30000);
  // The Review tab's sections are folded: opened to read them.
  for (const d of document.querySelectorAll('#panel-review details.rv-sec')) d.open = true;
  const rows = [...document.querySelectorAll('[data-part="specialist-check"]')];
  const last = rows[rows.length - 1];
  last.querySelector('details.ck-more').open = true;
  const card = await until(() => last.querySelector('.spec-card table.spec-asserts'), 15000);
  const fc = [...document.querySelectorAll('[data-part="final-checks"]')].pop();
  const dep = [...document.querySelectorAll('[data-part="dependency-check"]')].pop();
  const hist = last.querySelector('[data-part="spec-correction-history"]');
  last.scrollIntoView({block: 'start'});
  return {browser: last.innerText.split('\\n')[0] + ' ' + (last.querySelector('.ck-word, b') || {}).textContent,
          browserText: last.innerText,
          rows: [...last.querySelectorAll('table.spec-asserts tr')].map(r => [r.className, r.innerText]),
          evidence: [...last.querySelectorAll('.spec-card > div > ul.evidence li')].map(x => x.textContent),
          history: hist ? hist.querySelector('summary').textContent : '',
          finalChecks: fc ? fc.innerText : '', finalState: fc ? fc.className + ' ' + (fc.dataset.state || '') : '',
          dep: dep ? dep.innerText : '', page: document.body.innerText};"""


# In Chrome at desktop size, Review, Activity and round 2 of the Graph show the
# withdrawn assertions, the taken-up dependency answer and the could-not-complete
# ending, with no refusal or "Not reached" words.
@pytest.mark.browser
@pytest.mark.skipif(CHROME is None, reason="no headless Chrome here")
@pytest.mark.parametrize("size", [(1440, 900)], ids=["desktop"])
def test_review_activity_and_graph_agree_in_chrome(served, tmp_path, size):
    label = "desktop" if size[0] > 500 else "phone"
    page = Page(tmp_path / f"chrome-{time.monotonic_ns()}", *size)
    try:
        signin.open_signed_in(page, served["base"], "/#run/run-1/review", session=served["session"])
        rev = page.js(REVIEW_JS)
        _shot(page, f"views2-review-{label}")
        signin.open_signed_in(page, served["base"], "/#run/run-1/activity", session=served["session"])
        act = page.js("""
          await until(() => document.querySelectorAll('[data-part="activity-step"]').length > 5, 30000);
          const steps = [...document.querySelectorAll('[data-part="activity-step"]')].map(b => b.innerText);
          const dep = [...document.querySelectorAll('[data-part="activity-step"]')].find(b => /final checks of round 2 used/.test(b.textContent));
          if (dep) dep.scrollIntoView({block: 'center'});
          return steps;""")
        _shot(page, f"views2-activity-{label}")
        signin.open_signed_in(page, served["base"], "/#run/run-1/graph", session=served["session"])
        graph = page.js("""
          const b = await until(() => [...document.querySelectorAll('button')]
            .find(x => x.textContent.trim() === 'Round 2'), 30000);
          b.click(); await new Promise(res => setTimeout(res, 1200));
          const dep = [...document.querySelectorAll('.g-node')].find(n => /^Dependency check/.test(n.getAttribute('aria-label') || ''));
          if (dep) dep.scrollIntoView({block: 'center'});
          await new Promise(res => setTimeout(res, 300));
          return {dep: dep ? dep.getAttribute('aria-label') + ' | ' + dep.textContent : '',
                  chip: document.querySelector('.g-chip') ? document.querySelector('.g-chip').textContent : ''};""")
        _shot(page, f"views2-graph-round2-{label}")
        assert not page.errors, page.errors
    finally:
        page.close()
    # Review: the count, the table, the evidence order, the final checks, the banner.
    assert rev["browserText"].startswith("Browser acceptance: passed, 14 of 14 held\n"
                                         "3 assertions withdrawn by the checker: not tied to the "
                                         "task"), rev["browserText"][:400]
    assert "selectors corrected" not in rev["browserText"] and "3 of 17 failed" not in rev["page"]
    gone = [r for r in rev["rows"] if r[0] == "withdrawn"]
    assert len(gone) == 3 and all("Not Foundwithdrawnby the checker, tied to no criterion" in
                                  r[1].replace("\n", "").replace("\t", "") for r in gone), gone
    assert not [r for r in rev["rows"] if r[0] == "fail"], rev["rows"]
    assert rev["evidence"][0].startswith("assertion A7: withdrawn by its author"), rev["evidence"]
    assert not any("failed the same way" in x for x in rev["evidence"]), rev["evidence"]
    assert rev["history"].startswith("Before the checker withdrew assertions"), rev["history"]
    assert "1 could not complete (dependency check)" in rev["finalChecks"], rev["finalChecks"]
    assert "could not complete" in rev["dep"] and "taken up from run 0a1b2c" in rev["dep"], rev["dep"]
    import re as _re
    assert "A check refused the change" not in rev["page"], _re.findall(r".{80}A check refused.{80}", rev["page"])
    assert "No check refused the change" in rev["page"], rev["page"][:1500]
    assert "2 of 2 reviews recorded and approved" in rev["page"]
    # The run list beside it (the desktop's sidebar) says the ending the same way.
    assert "Refused at the gate" not in rev["page"]
    assert label == "phone" or "Stopped at the gate" in rev["page"]
    # Activity: the check in round 2 from its record; the ending in the gate's words.
    text = "\n".join(act)
    assert any("final checks of round 2 used the dependency check's round 1 answer" in s
               and "taken up from run 0a1b2c" in s for s in act), text
    assert "The run stopped at the gate: a required check could not complete (dependency check)" in text
    assert "refused at the gate" not in text.lower()
    assert "Final checks did not pass: the dependency check could not complete" in text
    assert not any("Not reached" in s and "dependency check" in s.lower() for s in act), text
    assert any("kept from run 0a1b2c" in s for s in act), text
    # Graph: round 2's card from the same record; the chip says the ending.
    assert "Not reached" not in graph["dep"] and "Could not complete" in graph["dep"], graph
    assert "Refused" not in graph["chip"] and "could not complete" in graph["chip"], graph
