# tests/ui/test_loop_carry_ui.py
# Purpose: Checks the pages' words for a composed run whose earlier loop a Haskap defect
#   blocked, and for an item carried to the final verdict.
# Used by: pytest (scripts/run_tests.py collects it).
#
# Read from a stand-in run blocked that way (tests/loops/test_loop_carry.py,
# _blocked_by_the_old_build), the workflows' view, Troubleshooting and the graph say it
# was Haskap's defect, not a failure of the work.

from __future__ import annotations

from pathlib import Path

from harness.ui import composition, context_view
from harness.ui import run_troubleshooting as troubleshooting
from tests.loops import test_loop_carry as carry_tests

GRAPH_JS = Path(__file__).resolve().parents[2] / "harness" / "ui" / "page" / "graph.js"


# An earlier loop blocked by a Haskap defect is said as Haskap's defect in
# composition.read, the not-started later workflow's reason, troubleshooting's problem
# and graph.js's chain strip.
def test_an_upstream_blocked_by_a_haskap_defect_is_said_as_haskaps(tmp_path, monkeypatch):
    _repo, _a, _out, log, _seen = carry_tests._blocked_by_the_old_build(tmp_path, monkeypatch)
    info = composition.read(log.dir)
    assert info["defect_blocked"] is True
    assert info["defect"].startswith("Build in milestones was blocked by a Haskap defect, not by "
                                     "its work (Haskap has no evidence path for AC3)")
    assert "Haskap could not hand" not in info["defect"]
    assert info["stopped"] is None          # not a chain the work stopped
    [h] = info["handoffs"]
    assert h["defect"] and h["upstream_outcome"] == "external_blocker"
    qr = next(p for p in info["phases"] if p["blueprint"] == "quality-refinement")
    assert qr["state"] == "not_started" and qr["reason"] == info["defect"]
    tr = troubleshooting.workflows_of(log.dir)
    [p] = tr["problems"]
    assert p["label"] == "A Haskap defect blocked a workflow, so nothing was handed on"
    assert p["message"] == info["defect"] and p["source"] == "loop_handoff"
    # The graph's line between the two (graph.js chainStrip).
    js = GRAPH_JS.read_text()
    assert "'Not handed on: ' + prev.name + ' was blocked by a Haskap defect, not by its work'" in js


# A requirement carried open to the final verdict reads in Activity with where it will
# be shown and what was shown here.
def test_activity_says_what_was_carried_to_the_final_verdict(tmp_path):
    from harness.record import events

    e = events.LedgerVerified(ticket_id="T-1", requirement_id="AC7", status="carried",
                              by="haskap:records", iteration=2, state_version=19,
                              due={"parts": ["review"], "shown": ["tests"],
                                   "reason": "shown by Review independently in Refine against a rubric"})
    assert context_view.activity_words(e) == (
        "AC7 carried open to the final verdict: shown by Review independently in Refine against "
        "a rubric (tests shown here).")
