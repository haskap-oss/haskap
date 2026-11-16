# tests/review_gate/test_acceptance_classes.py
# Purpose: Checks the one acceptance classification (completeness.acceptance_class) the Review and
#   Approve tabs, the evidence report and the approval words share: verified only from Haskap's own
#   evidence, reviewer-supported only, unverified, failed (never reported as missing evidence) and
#   not applicable; what each row says is available and missing; the acknowledgment words; and
#   that the approval sentence claims nothing about reviews.
# Used by: pytest (scripts/run_tests.py collects it).
#
# Rows are completeness rows as assess writes them; the UI checks read the GitHub stand-in world's
# run (tests/support/github_world.py) with a synthetic completeness record
# (tests/support/completeness_world.py).

from __future__ import annotations

from harness.decide import completeness as cp

REVIEW = {"kind": "review", "role": "security_reviewer", "result": "verified"}


# Checks the mapping: every evidence state has exactly one class and label; an unknown state is
# unverified, never verified.
def test_each_state_has_one_acceptance_class():
    assert {s: cp.acceptance_class(s) for s in cp.STATES} == {
        "verified_by_check": "verified", "supported_by_execution": "verified",
        "reviewer_only": "reviewer_supported", "unverified": "unverified", "failed": "failed",
        "not_applicable": "not_applicable"}
    assert cp.acceptance_class("something else") == "unverified"
    assert cp.ACCEPTANCE_LABELS["reviewer_supported"] == "Reviewer-supported only"
    assert set(cp.ACCEPTANCE_LABELS) == set(cp.ACCEPTANCE)


ROWS = [
    {"id": "AC1", "text": "total() returns the plain sum of the numbers", "status": "covered",
     "basis": "test", "notes": [],
     "evidence": [{"kind": "test", "test": "tests/test_app.py::test_plain_sum", "link": "marker",
                   "origin": "candidate", "result": "passed"}]},
    {"id": "AC2", "text": "the code is easy to read", "status": "review_only", "basis": "review",
     "notes": [], "evidence": [REVIEW]},
    {"id": "AC3", "text": "the README documents total()", "status": "uncovered", "basis": "",
     "notes": [], "evidence": []},
]


