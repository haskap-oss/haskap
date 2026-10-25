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

import pytest

from harness.decide import completeness as cp
from harness.github import stages
from harness.ui import evidence_view
from tests.support.completeness_world import make_incomplete
from tests.support.github_world import TOKEN, approve_body, get, post

REVIEW = {"kind": "review", "role": "security_reviewer", "result": "verified"}


# Returns: the evidence report's row for a completeness row (no record context needed).
def _row(status: str, basis: str, evidence: list, **kw) -> dict:
    return evidence_view.criterion({"id": "AC1", "text": "f(x) returns 1", "status": status,
                                    "basis": basis, "evidence": evidence, **kw}, {})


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


# Checks each class as a row says it: how it was verified, the evidence available and missing,
# its linked tests and reviewers. A reviewer's account never makes a row verified; a failed test
# is a failure with nothing "missing"; an acceptance test without a result is said as such.
@pytest.mark.parametrize(("status", "basis", "evidence", "klass", "how", "missing"), [
    ("covered", "objective", [{"kind": "objective", "result": "passed", "detail": "f defined"}],
     "verified", "objective_check", ""),
    ("covered", "test", [{"kind": "test", "test": "t.py::test_a", "link": "marker",
                          "origin": "candidate", "result": "passed"}, REVIEW],
     "verified", "test", ""),
    ("covered", "test", [{"kind": "check", "name": cp.SUITE_CHECK, "result": "passed",
                          "detail": "run on the change by the harness: pytest -q; passed"}],
     "verified", "suite", ""),
    ("review_only", "review", [REVIEW], "reviewer_supported", "",
     "No test, check or record of Haskap shows it"),
    ("review_only", "review", [{"kind": "test", "test": "t.py::test_a", "link": "marker",
                                "origin": "candidate", "result": "not_run"}, REVIEW],
     "reviewer_supported", "", "No linked test passed in Haskap's run on the candidate"),
    ("uncovered", "", [], "unverified", "", "No test, check or record of Haskap shows it"),
    ("unverified", "test", [{"kind": "test", "test": "a.py::test_a", "link": "marker",
                             "origin": "acceptance", "result": "not_run"}],
     "unverified", "", "Its acceptance test has no result on this candidate"),
    ("failing", "test", [{"kind": "test", "test": "t.py::test_a", "link": "marker",
                          "origin": "candidate", "result": "failed"}, REVIEW],
     "failed", "", ""),
    ("not_applicable", "objective", [{"kind": "objective", "result": "not_applicable",
                                      "detail": "x.py is absent"}],
     "not_applicable", "", ""),
])
def test_each_row_says_its_class_and_evidence(status, basis, evidence, klass, how, missing):
    r = _row(status, basis, evidence)
    assert r["class"] == klass and r["class_label"] == cp.ACCEPTANCE_LABELS[klass], r
    assert r["verified_how"] == how and r["missing"] == missing, r
    assert r["tests"] == [{"id": e["test"], "link": e["link"],
                           "result": {"not_run": "no_result"}.get(e["result"], e["result"])}
                          for e in evidence if e["kind"] == "test"]
    if REVIEW in evidence:
        assert r["reviewers"] == ["security reviewer"]
        assert ("Security reviewer's account lists it as verified (an account, not a check)"
                in r["available"]), r["available"]
    # Run verification is offered only for what is not yet shown either way.
    assert r["verification"] is None


# Checks the words said once on the Approve tab: plural and singular, failed criteria never in
# the acknowledgment (they block approval), and nothing when every criterion is verified.
def test_the_acceptance_block_counts_and_words():
    rows = [{"id": "AC1", "class": "verified"}, {"id": "AC2", "class": "reviewer_supported"},
            {"id": "AC3", "class": "unverified", "verification": {"available": True}},
            {"id": "AC4", "class": "failed"}]
    a = evidence_view.acceptance(rows, ["AC2", "AC3", "AC4"])
    assert a["needs"] == ["AC2", "AC3"] and a["failed"] == 1 and a["verified"] == 1
    assert a["headline"] == "2 criteria need verification"
    assert a["line"] == "AC2, AC3 are not independently verified."
    assert a["acknowledgment"] == "I understand that 2 criteria have not been independently verified."
    assert a["verification"] == {"available": ["AC3"], "busy": ""}
    assert a["summary"] == "1 of 4 verified; 1 failed; 2 criteria need verification"
    one = evidence_view.acceptance(rows[:2], ["AC2"], busy="a publication of this run is running")
    assert one["headline"] == "1 criterion needs verification"
    assert one["line"] == "AC2 is not independently verified."
    assert one["acknowledgment"] == "I understand that 1 criterion has not been independently verified."
    assert one["verification"]["busy"]
    none = evidence_view.acceptance(rows[:1], [])
    assert none["needs"] == [] and none["headline"] == "" and none["line"] == ""
    assert none["summary"] == "1 of 1 verified"
    later = evidence_view.acceptance([*rows[:1], {"id": "AC5", "class": "unverified",
                                                  "status": "not_yet_due"},
                                      {"id": "AC6", "class": "not_applicable"}], ["AC5"])
    # A criterion a later milestone builds is not yet due, never one that needs verification now.
    assert later["needs"] == [] and later["headline"] == "" and later["acknowledgment"] is None
    assert later["summary"] == "1 of 1 verified; 1 not yet due; 1 not applicable"
    at = evidence_view.acceptance([*rows[:1], {"id": "AC5", "class": "unverified", "status": "not_yet_due"}],
                                  ["AC5"], milestone="M1")
    assert at["summary"] == "1 of 1 verified; 1 not yet due at M1"
    assert none["acknowledgment"] is None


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


# Checks that the Review tab (the run view's evidence) and the Approve tab (the approval diff's
# evidence) read one classification, and that the approval sentence accepting the criteria not
# independently verified is true for both a reviewer-supported and an unverified one: it claims
# nothing about reviews. The approval words name exactly the needs the evidence names.
def test_review_and_approve_read_one_classification(ui):
    w = ui["world"]
    make_incomplete(w["run_dir"], ROWS)
    post(ui, "/api/github/connect", {"token": TOKEN})
    review = get(ui, "/api/run/run-1")["evidence"]
    approve = get(ui, "/api/run/run-1/diff")["evidence"]
    classes = {r["id"]: (r["class"], r["class_label"]) for r in review["criteria"]}
    assert classes == {r["id"]: (r["class"], r["class_label"]) for r in approve["criteria"]}
    assert classes == {"AC1": ("verified", "Verified"),
                       "AC2": ("reviewer_supported", "Reviewer-supported only"),
                       "AC3": ("unverified", "Unverified")}
    assert review["acceptance"] == approve["acceptance"]
    # The run's headline and the Review summary say the acceptance block's words, not others.
    acc = approve["acceptance"]
    assert acc["summary"] == "1 of 3 verified; 2 criteria need verification"
    view = get(ui, "/api/run/run-1")
    assert view["completeness"]["headline"] == "Ready for your review: " + acc["headline"]
    assert acc["headline"] == "2 criteria need verification"
    needs = approve["acceptance"]["needs"]
    assert needs == ["AC2", "AC3"] == approve["needs_acknowledgment"]
    _, seen = ui["state"].git_preview("run-1", {**approve_body(ui, "run-1", w["tip"]),
                                                "accept_incomplete": ",".join(needs)})
    assert seen["ok"], seen
    accepted = seen["sentence"].split(" You accept ", 1)[1]
    assert accepted == "AC2, AC3 as not independently verified."
    assert "review" not in accepted and "covered" not in accepted
    assert seen["summary"]["accepts"] == needs
    # The words name the decision only: a different list is refused by the server.
    _, wrong = ui["state"].git_preview("run-1", {**approve_body(ui, "run-1", w["tip"]),
                                                 "accept_incomplete": "AC2"})
    assert wrong["ok"] is False and wrong["problems"][0]["kind"] == "incomplete", wrong
    assert stages.describe({**seen["summary"]["technical"], "operation": "mark_ready",
                            "pr_number": 1, "accept_incomplete": "AC2"}).endswith(
        "You accept AC2 as not independently verified.")
