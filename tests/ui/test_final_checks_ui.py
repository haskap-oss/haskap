# tests/ui/test_final_checks_ui.py
# Purpose: Checks the pages' words for a loop whose final checks refused the confirmed
#   version, and for a requirement carried open to the final verdict that the verdict
#   then showed.
# Used by: pytest (scripts/run_tests.py collects it).
#
# The outcome says "Final checks failed" (never "Blocked by something outside the run"),
# and a carried requirement reads what the final verdict showed (verified, on which
# commit) instead of "open".

from __future__ import annotations

from pathlib import Path

from harness.loop import state
from harness.record import events
from harness.ui import context_view
from tests.loops import test_loop_carry as carry_tests
from tests.loops import test_loop_final_checks as fc
from tests.support import loop_world as lw

GRAPH_JS = Path(__file__).resolve().parents[2] / "harness" / "ui" / "page" / "graph.js"


# A requirement carried open to Refine against a rubric reads as due there and verified by
# its final verdict on the verified commit; items handed verified keep their own line;
# graph.js has the matching words.
def test_a_carried_requirement_reads_what_the_final_verdict_showed(tmp_path):
    # The composed run carries AC3's review part open to Refine against a rubric,
    # whose final verdict verifies it (tests.loops.test_loop_carry).
    repo = lw.make_repo(tmp_path, carry_tests.hw.repo_files())
    _out2, log2 = carry_tests._run(tmp_path, repo, carry_tests._agents(repo), seen=[])
    doc = state.latest(log2.dir)
    assert doc["workflow"]["blueprint"] == "quality-refinement"
    ctx = context_view.workflow_context(log2.dir, doc)
    [ac3] = [r for r in ctx["handed"]["requirements"] if r["id"] == "AC3"]
    verified = next(i for i in doc["ledger"]["items"] if i["id"] == "AC3")["verified"]
    assert ac3["due"] == "shown by Review independently in Refine against a rubric"
    assert ac3["now"]["status"] == "verified" and ac3["now"]["on"] == verified["commit"]
    assert ac3["now"]["by_words"]
    # An item handed verified keeps its own line.
    other = [r for r in ctx["handed"]["requirements"] if r["id"] != "AC3"]
    assert other and all("due" not in r for r in other)
    js = GRAPH_JS.read_text()
    assert "': carried open to this loop’s final verdict (' + r.due + ')'" in js
    assert "'; verified there'" in js


# A loop whose final checks fail says "Final checks failed" with the failed check in
# Activity, the loop strip and troubleshooting, never "outside", and its stall diagnosis
# says the final checks failed.
def test_the_outcome_says_the_final_checks_failed_never_outside_the_work(tmp_path):
    _out, log, _agents, _judged = fc._run(tmp_path, {
        "gate_passed": False, "gate_failures": ["required_check:browser_acceptance", "human_approval"],
        "blocking": [fc.BROWSER]})
    [row] = [r for r in lw.lines(log, "loop_outcome")]
    e = events.LoopOutcome(**{k: v for k, v in row.items() if k in events.LoopOutcome.model_fields})
    said = context_view.activity_words(e)
    assert said.startswith("Final checks failed: ") and "outside" not in said, said
    assert "browser acceptance (2 of 26 assertions failed)" in said
    view = context_view.loop_strip(log.dir)
    assert view["outcome"]["words"] == "Final checks failed"
    from harness.ui import run_troubleshooting as troubleshooting

    rep = troubleshooting.build_run(log.dir)
    assert rep["summary"]["status_label"] == "Final checks failed"
    assert "outside" not in rep["summary"]["meaning"]
    [stall] = lw.lines(log, "stall_diagnosed")
    st = events.StallDiagnosed(**{k: v for k, v in stall.items()
                                  if k in events.StallDiagnosed.model_fields})
    assert "the final checks failed" in context_view.activity_words(st)
