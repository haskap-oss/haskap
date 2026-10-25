# tests/review_gate/test_completeness.py
# Purpose: Checks task completeness (harness.decide.completeness): each acceptance
#   criterion is linked to evidence (tests naming it, a browser check's recorded
#   assertions, Haskap's suite run, a reviewer's account labelled as such), and a run
#   whose criteria are not all shown met never ends ready_for_pr on its own.
# Used by: pytest (scripts/run_tests.py collects it); its helper _repo is imported by
#   tests/review_gate/test_required_evidence.py and test_suite_criterion.py.
#
# The mapping is mechanical: real test files name the criterion they cover
# (`# covers: AC2`, a docstring, `test_ac3_...`), pytest writes a real JUnit report,
# and the ready state is decided by the real run_ticket and gate. Tickets without
# recorded criteria are read by splitting their definition of done by a fixed rule.

from __future__ import annotations

import asyncio
import json
import tempfile
from pathlib import Path
from types import SimpleNamespace

import pytest

from harness.decide import completeness as cp
from harness.decide import ticket_doc
from harness.models import (
    Approach,
    BuildResult,
    Diff,
    ReviewVerdict,
    SuiteResults,
    SynthesisDecision,
    Ticket,
    Verdict,
)
from harness.pipeline import Stages, run_ticket
from harness.record.audit import AuditLog
from harness.specialists.runners import AcceptanceTests, SpecialistResult
from tests.support.reviews import substantive

FIXED = "def last_page(n, per):\n    return -(-n // per)\n"

# One file, four ways of naming a criterion, and one test of each outcome.
TESTS = '''\
"""Paging tests."""
from src.paginate import last_page


# covers: AC1
def test_exact_fit():
    assert last_page(10, 5) == 2


def test_ac2_remainder_rounds_up():
    assert last_page(11, 5) == 3


class TestEmpty:
    """covers: AC3"""

    def test_zero_items(self):
        assert last_page(0, 5) == 1


def test_never_run_marker():
    # covers: AC4, AC9
    import pytest
    pytest.skip("not today")


def test_unmarked():
    assert True
'''


# Writes a candidate tree under `root` with src/paginate.py holding `source` and
# tests/test_paginate.py holding `tests`. Returns: root.
def _repo(root: Path, tests: str = TESTS, source: str = FIXED) -> Path:
    (root / "src").mkdir(parents=True, exist_ok=True)
    (root / "src" / "__init__.py").write_text("")
    (root / "src" / "paginate.py").write_text(source)
    (root / "tests").mkdir(exist_ok=True)
    (root / "tests" / "test_paginate.py").write_text(tests)
    return root


CRITERIA = (cp.Criterion("AC1", "an exact fit gives n/per pages"),
            cp.Criterion("AC2", "a remainder adds a page"),
            cp.Criterion("AC3", "no items is one empty page"),
            cp.Criterion("AC4", "the page size is validated"))


# Returns each criterion's status from a completeness report.
def _status(report) -> dict[str, str]:
    return {c["id"]: c["status"] for c in report.criteria}


# --------------------------------------------------------------- mapping

# Checks that every way of naming a criterion is read from the test source, the real
# JUnit results give each test's outcome, and assess() reports covered, failing,
# uncovered and unknown criteria with their evidence and notes.
def test_the_criteria_are_read_from_the_tests_and_their_junit_results(tmp_path):
    repo = _repo(tmp_path / "repo")
    path = "tests/test_paginate.py"
    markers = {tid: ids for tid, (ids, _text) in cp.parse_tests(path, (repo / path).read_text()).items()
               if ids}
    # Every way of naming a criterion is read from the source; the unmarked
    # test names none.
    assert markers == {f"{path}::test_exact_fit": {"AC1"},
                       f"{path}::test_ac2_remainder_rounds_up": {"AC2"},
                       f"{path}::TestEmpty::test_zero_items": {"AC3"},
                       f"{path}::test_never_run_marker": {"AC4", "AC9"}}
    report, note = cp.run_marked_tests(repo, overlay={}, files=[path], keep=tmp_path / "kept")
    assert report is not None, note
    # pytest's own report, kept with the run.
    assert (tmp_path / "kept" / "junit.xml").read_text().startswith("<?xml")
    results = cp.results_from(report, markers)
    # 0 items gives 0 pages here, so AC3's test really fails.
    assert results == {f"{path}::test_exact_fit": "passed",
                       f"{path}::test_ac2_remainder_rounds_up": "passed",
                       f"{path}::TestEmpty::test_zero_items": "failed",
                       f"{path}::test_never_run_marker": "skipped"}
    out = cp.assess(CRITERIA, markers=markers, results=results, tests_ran=True)
    assert _status(out) == {"AC1": "covered", "AC2": "covered", "AC3": "failing",
                            "AC4": "uncovered"}
    assert out.covered == 2 and out.total == 4 and out.incomplete == ["AC3", "AC4"]
    assert not out.complete and out.unknown == ["AC9"]
    by_id = {c["id"]: c for c in out.criteria}
    assert by_id["AC1"]["basis"] == "test"
    assert by_id["AC1"]["evidence"] == [{"kind": "test", "test": f"{path}::test_exact_fit",
                                         "link": "marker", "origin": "candidate",
                                         "result": "passed"}]
    assert by_id["AC4"]["notes"], "a test that names it and did not run says so"


UNITTEST_TESTS = '''\
import unittest

from src.paginate import last_page


class PagingCases(unittest.TestCase):
    # covers: AC1
    def test_exact_fit(self):
        self.assertEqual(last_page(10, 5), 2)


class Base(unittest.TestCase):
    pass


class RemainderCases(Base):
    """covers: AC2"""

    def test_rounds_up(self):
        self.assertEqual(last_page(11, 5), 3)


class Helper:
    # covers: AC3
    def test_not_collected(self):
        raise AssertionError("pytest never collects this class")
'''


# Checks that unittest test cases count by any class name, as pytest collects them (a
# TestCase base, or a base that is one of the module's own test cases), that their criteria and
# JUnit results are read and cover the criteria, and that a plain class is still not a test.
def test_unittest_cases_by_any_name_are_read_and_cover_their_criteria(tmp_path):
    from harness.decide.test_first import test_kinds

    repo = _repo(tmp_path / "repo", tests=UNITTEST_TESTS)
    path = "tests/test_paginate.py"
    markers = {tid: ids for tid, (ids, _text) in cp.parse_tests(path, UNITTEST_TESTS).items()
               if ids}
    assert markers == {f"{path}::PagingCases::test_exact_fit": {"AC1"},
                       f"{path}::RemainderCases::test_rounds_up": {"AC2"}}
    kinds = test_kinds({path: UNITTEST_TESTS})
    assert {t: k["kind"] for t, k in kinds.items()} == {
        f"{path}::PagingCases::test_exact_fit": "behaviour",
        f"{path}::RemainderCases::test_rounds_up": "behaviour"}
    report, note = cp.run_marked_tests(repo, overlay={}, files=[path], keep=tmp_path / "kept")
    assert report is not None, note
    results = cp.results_from(report, markers)
    assert results == {f"{path}::PagingCases::test_exact_fit": "passed",
                       f"{path}::RemainderCases::test_rounds_up": "passed"}
    out = cp.assess(CRITERIA[:2], markers=markers, results=results, tests_ran=True)
    assert _status(out) == {"AC1": "covered", "AC2": "covered"}


# Checks that one failing test makes its criterion failing despite a passing one, and
# a reviewer's account cannot cover it.
def test_a_failure_anywhere_beats_a_pass_and_a_review_cannot_cover_a_failing_test(tmp_path):
    out = cp.assess(CRITERIA[:2],
                    markers={"t.py::a": {"AC1"}, "t.py::b": {"AC1"}, "t.py::c": {"AC2"}},
                    results={"t.py::a": "passed", "t.py::b": "failed", "t.py::c": "failed"},
                    reviews=[{"role": "security_reviewer", "criteria": ["AC1", "AC2"]}])
    assert _status(out) == {"AC1": "failing", "AC2": "failing"}


# Checks that a criterion only a reviewer vouches for is review_only, not met, and
# not blocking.
def test_a_criterion_covered_only_by_a_reviewer_is_labelled_as_its_account():
    out = cp.assess(CRITERIA[:2], reviews=[{"role": "architecture_reviewer",
                                            "criteria": ["AC2"]}])
    by_id = {c["id"]: c for c in out.criteria}
    # The reviewer's account, labelled so, and never "met" on its own.
    assert by_id["AC2"]["status"] == "review_only" and by_id["AC2"]["basis"] == "review"
    assert by_id["AC1"]["status"] == "uncovered" and by_id["AC1"]["basis"] == ""
    assert out.incomplete == ["AC1", "AC2"] and not out.blocking


# Checks that the test engineer's tests run overlaid on the candidate's tree (left
# untouched), a browser check's recorded assertions cover the criterion it names, an
# unrecorded assertion covers nothing, and an untestable reason is noted.
def test_acceptance_tests_are_overlaid_and_measured_checks_count(tmp_path):
    cand = _repo(tmp_path / "cand", tests="def test_nothing():\n    pass\n")
    acceptance = {"tests/test_acceptance.py": (
        "from src.paginate import last_page\n\n\n"
        "def test_exact():\n    # covers: AC1\n    assert last_page(4, 2) == 2\n")}
    build = SimpleNamespace(worktree_path=str(cand), candidate_id="candidate-a",
                            gate_diff=Diff(patch="p", files=("src/paginate.py",), lines_changed=1))
    browser = SpecialistResult(
        stage="acceptance", role="browser_acceptance", profile="browser-acceptance",
        candidate_id="candidate-a", revision="r", outcome="passed", authority="advisory",
        summary="", label="Browser acceptance",
        assertions=[{"id": "a1", "passed": True}, {"id": "a2", "passed": False}],
        answer={"checks": [{"criterion": "AC2: a remainder adds a page", "assertions": ["a1"],
                            "outcome": "checked"},
                           {"criterion": "AC3", "assertions": ["a2"], "outcome": "checked"},
                           # Names an assertion the harness never recorded: nothing.
                           {"criterion": "AC4", "assertions": ["a9"], "outcome": "checked"}]})
    specialists = SimpleNamespace(
        tests=AcceptanceTests(files=acceptance, tests=[], untestable=[
            {"item": "AC4 the page size is validated", "reason": "needs a running server"}],
            base_results={}, commit="c"),
        results={"candidate-a": [browser]})
    ticket = Ticket(id="T-1", problem="p", definition_of_done="d",
                    acceptance_criteria=tuple(c.text for c in CRITERIA))
    out = cp.evaluate_run(ticket=ticket, build=build, outcome=None, specialists=specialists,
                          run_dir=tmp_path / "run", round_no=1)
    by_id = {c["id"]: c for c in out.criteria}
    assert _status(out) == {"AC1": "covered", "AC2": "covered", "AC3": "failing",
                            "AC4": "uncovered"}
    assert by_id["AC1"]["evidence"][0]["origin"] == "acceptance"
    assert by_id["AC2"]["basis"] == "check"
    assert any("needs a running server" in n for n in by_id["AC4"]["notes"])
    assert (tmp_path / "run" / "completeness" / "candidate-a-r1" / "junit.xml").is_file()
    # The candidate's own tree is untouched by the overlay.
    assert not (cand / "tests" / "test_acceptance.py").exists()


# Checks that a browser check quoting its criterion word for word (ignoring quotes,
# case and spacing) counts for it, while a paraphrase names no criterion.
def test_a_browser_check_that_quotes_its_criterion_covers_it(tmp_path):
    cand = _repo(tmp_path / "cand", tests="def test_nothing():\n    pass\n")
    build = SimpleNamespace(worktree_path=str(cand), candidate_id="candidate-a",
                            gate_diff=Diff(patch="p", files=("src/paginate.py",), lines_changed=1))
    browser = SpecialistResult(
        stage="acceptance", role="browser_acceptance", profile="browser-acceptance",
        candidate_id="candidate-a", revision="r", outcome="failed", authority="advisory",
        summary="", label="Browser acceptance",
        assertions=[{"id": "a1", "passed": True}, {"id": "a2", "passed": False},
                    {"id": "a3", "passed": True}],
        answer={"checks": [{"criterion": "“A remainder adds a page.”", "assertions": ["a1"],
                            "outcome": "checked"},
                           {"criterion": "no  items is one EMPTY page", "assertions": ["a2"],
                            "outcome": "checked"},
                           {"criterion": "the page size is checked", "assertions": ["a3"],
                            "outcome": "checked"}]})
    specialists = SimpleNamespace(tests=None, results={"candidate-a": [browser]})
    ticket = Ticket(id="T-1", problem="p", definition_of_done="d",
                    acceptance_criteria=tuple(c.text for c in CRITERIA))
    out = cp.evaluate_run(ticket=ticket, build=build, outcome=None, specialists=specialists,
                          run_dir=tmp_path / "run", round_no=1)
    assert _status(out) == {"AC1": "uncovered", "AC2": "covered", "AC3": "failing",
                            "AC4": "uncovered"}
    assert {c["id"]: c for c in out.criteria}["AC2"]["basis"] == "check"


# --------------------------------------------------------------- older tickets

OLD_TICKET = """# T-7: Paging rounds down

<!-- haskap-ticket v2 -->
<!-- written 2026-01-02 03:04:05Z -->

## Problem

The last partial page is lost.

## Expected files

- src/paginate.py

## Definition of done

Done when:
- a remainder adds a page
- an exact fit adds none,
  even for one item
1. zero items gives one page

## Notes

(none)
"""


# Checks that a ticket without recorded criteria reads, its definition of done list
# becomes AC1 to AC3, and prose splits into sentences the same way every time.
def test_an_older_ticket_reads_and_its_definition_of_done_becomes_criteria():
    ticket, _ = ticket_doc.parse(OLD_TICKET)
    assert ticket.acceptance_criteria == ()
    criteria, source = cp.criteria_of(ticket)
    assert source == "definition_of_done"
    assert [(c.id, c.text) for c in criteria] == [
        ("AC1", "a remainder adds a page"),
        ("AC2", "an exact fit adds none, even for one item"),
        ("AC3", "zero items gives one page")]
    # Without a list, sentences; the same text always gives the same criteria.
    prose = "The page shows totals. It handles e.g. an empty cart; errors are named."
    assert cp.split_definition(prose) == ("The page shows totals.",
                                          "It handles e.g. an empty cart",
                                          "errors are named.")
    assert cp.split_definition(prose) == cp.split_definition(prose)


# Checks that recorded criteria survive render and parse, and a hand-edited list is
# renumbered from AC1.
def test_listed_criteria_round_trip_and_a_hand_edited_list_is_renumbered():
    t = Ticket(id="T-8", problem="p", expected_files=(), definition_of_done="all of it",
               acceptance_criteria=("first", "second"))
    text = ticket_doc.render(t)
    back, _ = ticket_doc.parse(text)
    assert back.acceptance_criteria == ("first", "second")
    assert [c.id for c in cp.criteria_of(back)[0]] == ["AC1", "AC2"]
    edited = text.replace("- AC1: first\n", "")
    again, _ = ticket_doc.parse(edited)
    assert [(c.id, c.text) for c in cp.criteria_of(again)[0]] == [("AC1", "second")]


# --------------------------------------------------------------- the ready state

# Returns `n` approaches A0..A(n-1).
def _approaches(n=1):
    return [Approach(id=f"A{i}", summary=f"approach {i}", tradeoffs="t") for i in range(n)]


# Returns pipeline Stages building one candidate from `cand` that changes `files`,
# with passing reviews that verify `reviewer_criteria`.
def _stages(cand: Path, *, files: tuple[str, ...], reviewer_criteria=()):
    # Stand-in build: a candidate on `cand` whose own suite claims to pass.
    async def build(ticket, approach, round_no, instructions, chain=None):
        return BuildResult(
            builder_id="builder-a", approach_id=approach.id,
            branch=f"harness/run/{approach.id}-{round_no}",
            model="openai/gpt-5.6-terra", family="openai",
            diff=Diff(patch="p", files=files, lines_changed=2),
            # The builder's own suite "passed": the completeness check reads
            # the criteria's tests from their own run, not from this claim.
            test_results=SuiteResults(passed=True, command="t", summary="ok"),
            worktree_path=str(cand), commit_sha="1".ljust(40, "0"))

    # Stand-in review: a substantive pass naming the verified criteria.
    async def review(packet, spec, role, snapshot, *_):
        return ReviewVerdict(role=role, verdict=Verdict.PASS,
                             **{**substantive(packet, "pass"),
                                "criteria_verified": tuple(reviewer_criteria)},
                             model=spec.model, family="x", presented_sha256=packet.diff.sha256)

    # Stand-in synthesizer selecting the first build.
    async def synthesize(ticket, builds, outcomes, round_no):
        return SynthesisDecision(action="select", selected_branches=(builds[0].branch,),
                                 rationale="because")

    # Stand-in escalation returning a text naming the reason.
    async def escalate(reason, context):
        return f"ESCALATION: {reason}"

    # Stand-in snapshot: a new temporary directory.
    def snapshot_for(candidate_id, slot, *_):
        return Path(tempfile.mkdtemp(prefix=f"{candidate_id}-{slot}-"))

    return Stages(build=build, review=review, synthesize=synthesize, escalate=escalate,
                  snapshot_for=snapshot_for)


# Runs one ticket through run_ticket. Returns: (outcome, audit events).
def _run(config, ticket, stages, tmp_path, human_approved=True):
    audit = AuditLog(tmp_path / "runs", "run-test")
    outcome = asyncio.run(run_ticket(ticket=ticket, approaches=_approaches(), config=config,
                                     stages=stages, audit=audit, human_approved=human_approved))
    events = [json.loads(x) for x in audit.path.read_text().splitlines()]
    return outcome, events


# Returns `ticket` with the first `n` CRITERIA texts as its acceptance criteria.
def _criteria_ticket(ticket, n):
    return ticket.model_copy(update={"acceptance_criteria": tuple(c.text for c in CRITERIA[:n])})


ALL_PASS = '''\
from src.paginate import last_page


def test_fit():
    # covers: AC1
    assert last_page(10, 5) == 2


def test_ac2_remainder():
    assert last_page(11, 5) == 3
'''


# Checks that a run whose criteria all have passing tests is complete, recorded
# before the gate for the judged candidate, and ends ready_for_pr.
def test_every_criterion_covered_by_a_passing_test_is_ready(config, ticket, tmp_path):
    cand = _repo(tmp_path / "cand", tests=ALL_PASS)
    stages = _stages(cand, files=("src/paginate.py", "tests/test_paginate.py"))
    outcome, events = _run(config, _criteria_ticket(ticket, 2), stages, tmp_path)
    [done] = [e for e in events if e["event"] == "completeness"]
    assert done["complete"] and done["covered"] == done["total"] == 2 and done["tests_ran"]
    assert {c["basis"] for c in done["criteria"]} == {"test"}
    assert outcome.status == "ready_for_pr"
    # Recorded before the gate, for the candidate it judged.
    names = [e["event"] for e in events]
    assert names.index("completeness") < names.index("gate")
    [gate] = [e for e in events if e["event"] == "gate"]
    assert gate["passed"] and gate["branch"] == done["branch"]


# Checks that an uncovered criterion leaves the gate passed but ends the run
# awaiting_approval, without an escalation.
def test_an_uncovered_criterion_keeps_the_run_from_ready_and_waits_for_a_decision(
        config, ticket, tmp_path):
    cand = _repo(tmp_path / "cand", tests=ALL_PASS)
    stages = _stages(cand, files=("src/paginate.py", "tests/test_paginate.py"))
    # Approval was given up front and every check passes: only AC3 is missing.
    outcome, events = _run(config, _criteria_ticket(ticket, 3), stages, tmp_path)
    [done] = [e for e in events if e["event"] == "completeness"]
    assert done["incomplete"] == ["AC3"] and not done["complete"]
    [gate] = [e for e in events if e["event"] == "gate"]
    assert gate["passed"], "the code's checks passed; completeness is what stops it"
    assert outcome.status == "awaiting_approval"
    [end] = [e for e in events if e["event"] == "ticket_outcome"]
    assert end["status"] == "awaiting_approval"
    # Not escalated: a person decides, nobody is asked to explain.
    assert not [e for e in events if e["event"] == "escalated"]


# Checks that a failing criterion test blocks: sent back while rounds remain, then
# escalated_gate on required_check:acceptance_criteria, whatever the suite and the
# reviewers claimed.
def test_a_failing_test_for_a_criterion_is_not_ready_whatever_the_suite_claimed(
        config, ticket, tmp_path):
    failing = ALL_PASS.replace("== 3", "== 99")
    cand = _repo(tmp_path / "cand", tests=failing)
    stages = _stages(cand, files=("src/paginate.py", "tests/test_paginate.py"),
                     reviewer_criteria=("AC1", "AC2"))
    outcome, events = _run(config, _criteria_ticket(ticket, 2), stages, tmp_path)
    done = [e for e in events if e["event"] == "completeness"][-1]
    by_id = {c["id"]: c for c in done["criteria"]}
    assert by_id["AC2"]["status"] == "failing" and done["incomplete"] == ["AC2"]
    assert done["blocking"] == ["AC2"]
    # With rounds left it went back to the builders first; the last round ends it.
    sent = [e for e in events if e["event"] == "gate_sent_back"]
    assert len(sent) == config.max_rounds - 1
    assert all(s["failures"] == ["required_check:acceptance_criteria"] for s in sent)
    # A required check that failed: never a successful ending. The
    # reviewers' "verified" does not cover it, and the gate refuses it.
    assert outcome.status == "escalated_gate"
    gate = [e for e in events if e["event"] == "gate"][-1]
    assert "required_check:acceptance_criteria" in gate["failures"]


# Checks that reviewers verifying every criterion, with no test naming one, leaves
# each review_only and the run awaiting_approval.
def test_reviewers_verifying_every_criterion_is_their_account_and_not_ready_on_its_own(
        config, ticket, tmp_path):
    cand = _repo(tmp_path / "cand", tests="def test_x():\n    pass\n")
    stages = _stages(cand, files=("src/paginate.py",), reviewer_criteria=("AC1", "AC2"))
    outcome, events = _run(config, _criteria_ticket(ticket, 2), stages, tmp_path)
    [done] = [e for e in events if e["event"] == "completeness"]
    # Model-written claims never replace recorded evidence: labelled
    # as the reviewer's account, not met, and the person decides.
    assert not done["complete"] and {c["basis"] for c in done["criteria"]} == {"review"}
    assert {c["status"] for c in done["criteria"]} == {"review_only"}
    assert not any(c["verified_by"] for c in done["criteria"])
    assert done["note"].startswith("no test names an acceptance criterion")
    assert not done["tests_ran"]
    assert outcome.status == "awaiting_approval"


# Checks that a ticket without recorded criteria is judged on its split definition of
# done.
def test_an_older_ticket_is_judged_on_its_split_definition_of_done(config, ticket, tmp_path):
    cand = _repo(tmp_path / "cand", tests=ALL_PASS)
    stages = _stages(cand, files=("src/paginate.py", "tests/test_paginate.py"))
    older = ticket.model_copy(update={
        "definition_of_done": "- exact fit\n- remainder adds a page\n- zero items is one page"})
    outcome, events = _run(config, older, stages, tmp_path)
    [done] = [e for e in events if e["event"] == "completeness"]
    assert done["criteria_source"] == "definition_of_done"
    assert [c["id"] for c in done["criteria"]] == ["AC1", "AC2", "AC3"]
    assert done["incomplete"] == ["AC3"] and outcome.status == "awaiting_approval"


# Checks that an incomplete run awaits approval with or without prior approval and
# records the escalation stage as skipped.
@pytest.mark.parametrize("approved", [True, False])
def test_without_approval_an_incomplete_run_still_waits_and_never_escalates(
        config, ticket, tmp_path, approved):
    cand = _repo(tmp_path / "cand", tests=ALL_PASS)
    stages = _stages(cand, files=("src/paginate.py", "tests/test_paginate.py"))
    outcome, events = _run(config, _criteria_ticket(ticket, 4), stages, tmp_path,
                           human_approved=approved)
    assert outcome.status == "awaiting_approval"
    [skip] = [e for e in events if e["event"] == "stage_skipped" and e["stage"] == "escalate"]
    assert "not shown met" in skip["condition"]


# --------------------------------------------------------------- one-line lists, shared terms

ONE_LINE = ("1. `last_page` rounds a partial page up: last_page(11, 5) returns 3. "
            "2. The README documents the largest page size.")

REGRESSION = """\
from src.paginate import last_page


def test_last_page_rounds_a_partial_page_up():
    assert last_page(11, 5) == 3
"""


# Checks that numbered or lettered criteria on one line are split, and text that is
# not an enumeration is split into sentences.
def test_numbered_criteria_on_one_line_are_separate_criteria():
    assert cp.split_definition(ONE_LINE) == (
        "`last_page` rounds a partial page up: last_page(11, 5) returns 3.",
        "The README documents the largest page size.")
    assert cp.split_definition("Done when: (a) x is shown (b) y is saved") == (
        "x is shown", "y is saved")
    assert cp.split_definition("a. the list sorts b. the list filters") == (
        "the list sorts", "the list filters")
    # Not an enumeration: no "1." to start from, or one item only.
    assert cp.split_definition("It returns 2. Then it stops.") == ("It returns 2.",
                                                                   "Then it stops.")
    assert cp.split_definition("1. only one") == ("only one",)


# Checks that a test sharing a criterion's name and a distinctive number is linked by
# terms, while shared numbers alone or plain words are not.
def test_a_test_that_shares_a_criterions_terms_is_linked_and_numbers_alone_are_not():
    crit = cp.split_definition(ONE_LINE)
    criteria = tuple(cp.Criterion(f"AC{i}", c) for i, c in enumerate(crit, 1))
    links = cp.term_links(criteria, {
        "t.py::test_regression": "test_regression\nassert last_page(11, 5) == 3",
        "t.py::test_numbers_only": "test_numbers_only\nassert sum([11, 5]) == 16",
        "t.py::test_plain_words": "test_readme\n# the README documents the largest page size",
    })
    # Single digits are too common to be distinctive.
    assert links == {"t.py::test_regression": {"AC1": ["last_page", "11"]}}
    # Two shared numbers and no name: not linked.
    pager = (cp.Criterion("AC1", "`Pager` shows 25 rows for 100 items"),)
    assert cp.term_links(pager, {"t.py::test_rows": "test_rows\nassert len(rows(100)) == 25"}) == {}
    assert cp.term_links(pager, {"t.py::test_pager": "test_pager\nassert Pager(100).rows == 25"}) \
        == {"t.py::test_pager": {"AC1": ["Pager", "25", "100"]}}


# Checks that with two criteria on one line and one passing regression test linked by
# terms, one of two is covered and the run awaits approval.
def test_two_criteria_on_one_line_one_regression_test_is_one_of_two_covered(
        config, ticket, tmp_path):
    cand = _repo(tmp_path / "cand", tests=REGRESSION)
    stages = _stages(cand, files=("src/paginate.py", "tests/test_paginate.py"))
    older = ticket.model_copy(update={"definition_of_done": ONE_LINE})
    outcome, events = _run(config, older, stages, tmp_path)
    [done] = [e for e in events if e["event"] == "completeness"]
    assert (done["covered"], done["total"], done["incomplete"]) == (1, 2, ["AC2"])
    by_id = {c["id"]: c for c in done["criteria"]}
    [ev] = by_id["AC1"]["evidence"]
    assert (ev["link"], ev["result"]) == ("terms", "passed") and "last_page" in ev["terms"]
    assert by_id["AC2"]["status"] == "uncovered" and "README" in by_id["AC2"]["text"]
    assert outcome.status == "awaiting_approval"


# Checks that "all existing tests pass" is shown by Haskap's suite run (haskap:tests),
# making the run complete and ready_for_pr.
def test_a_criterion_that_the_existing_tests_pass_counts_the_suite(config, ticket, tmp_path):
    cand = _repo(tmp_path / "cand", tests=REGRESSION)
    stages = _stages(cand, files=("src/paginate.py", "tests/test_paginate.py"))
    older = ticket.model_copy(update={"definition_of_done": (
        "1. last_page(11, 5) returns 3. 2. All existing tests pass.")})
    outcome, events = _run(config, older, stages, tmp_path)
    [done] = [e for e in events if e["event"] == "completeness"]
    by_id = {c["id"]: c for c in done["criteria"]}
    # Haskap's own suite run is test evidence for it: haskap:tests.
    assert (by_id["AC2"]["basis"], by_id["AC2"]["verified_by"]) == ("test", "haskap:tests")
    assert done["complete"], done
    assert outcome.status == "ready_for_pr"
