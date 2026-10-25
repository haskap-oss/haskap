# tests/ui/test_reproduction_words.py
# Purpose: Checks that a reproduction's words come from what Haskap's check recorded.
# Used by: pytest (scripts/run_tests.py collects it).
#
# A reproduction that was refused (for example because it changed README.md) never ran
# on the original version: it is a failed check said as "Reproduction refused: ...", not
# "Claim without evidence: Not reproduced: ...".
# "Failed on the original version, as expected" needs a recorded measurement.
# The records are simulated in the shapes the engine writes.

from __future__ import annotations

import pytest

from harness.loop import blocks
from harness.record import events
from harness.ui import context_view as cv
from harness.ui import execution

NEW = ("Reproduction refused: it changes more than tests (README.md); a reproduction adds tests "
       "only and leaves the original version as it is")
MEASURED = ("Not reproduced: on the original version (measurement m1-abc), "
            "tests/test_x.py::test_a passes: a reproduction's tests must fail there")


# Builds a blocking ledger finding for ticket T-1 with the given detail and detector.
def _finding(detail: str, detector: str) -> events.LedgerFinding:
    return events.LedgerFinding(ticket_id="T-1", finding_id="F1", detector=detector,
                                requirement_ids=["P-reproduced"], detail=detail, refs=[],
                                blocking=True, agent="builder-a", iteration=0)


# A refused reproduction parses as refused and reads in Activity as "Reproduction refused:
# ..." with state failed.
@pytest.mark.parametrize(("detail", "detector"), [(NEW, "check_failed")])
def test_a_refused_reproduction_is_a_failed_check_in_plain_words(detail, detector):
    assert blocks.detector_for(detail) == "check_failed"
    p = blocks.parse(detail)
    assert (p["kind"], p["refused"]) == ("reproduction", True)
    e = _finding(detail, detector)
    said = cv.activity_words(e, previous=[])
    assert said == NEW + ".", said
    assert cv.state_word(e) == "failed"


# A measured non-reproduction keeps its "Not reproduced: on the original version" words
# and is not parsed as refused.
def test_a_measured_non_reproduction_says_so_not_refused():
    e = _finding(MEASURED, "check_failed")
    assert cv.activity_words(e, previous=[]).startswith("Not reproduced: on the original version")
    assert not blocks.parse(MEASURED)["refused"]


# Only a reproduced attempt with a measurement id is labelled "as expected"; a refusal
# is labelled as refused and says it never ran on the original version.
@pytest.mark.parametrize(("attempt", "state"), [
    ({"candidate_id": "c-b1", "measurement_id": "m1-abc", "reproduced": True, "why": ""}, "reproduced"),
    ({"candidate_id": "c-b1", "measurement_id": "", "reproduced": False, "refused": True,
      "why": "it changes more than tests (README.md)"}, "refused"),
    # Not flagged ``refused``: never read as a refusal from its words.
    ({"candidate_id": "c-b1", "measurement_id": None, "reproduced": False,
      "why": "the reproduction changes more than tests (README.md)"}, "not_reproduced"),
    ({"candidate_id": "c-b1", "measurement_id": "m1-abc", "reproduced": False,
      "why": MEASURED.removeprefix("Not reproduced: ")}, "not_reproduced"),
    (None, "pending"),
])
def test_failed_as_expected_needs_the_recorded_measurement(attempt, state):
    r = execution.reproduction_result(attempt)
    assert r["state"] == state, r
    said = execution.reproduction_said(r)
    expected = "as expected" in said["tests"]["label"]
    assert expected == (state == "reproduced"), said
    if state == "reproduced":
        assert "m1-abc" in said["tests"]["detail"]
    if state == "refused":
        assert said["tests"]["label"].startswith("Reproduction refused: it changes more than tests")
        assert said["tests"]["state"] == "failed"
        assert "not applicable" not in said["regression"]["label"]
        assert "never ran it on the original version" in said["tests"]["activity"]
