# tests/review_gate/test_suite_criterion.py
# Purpose: Checks that an acceptance criterion meaning "the whole suite passes" is
#   linked to Haskap's own test-suite run (verified_by haskap:tests), by the task's
#   stated scope or by its words, and that an empty or failed suite fails it.
# Used by: pytest (scripts/run_tests.py collects it).
#
# The link rule and its reason are recorded in the evidence detail. Strict: a suite
# that collected no tests is no pass, and a failed suite fails the criterion.

from __future__ import annotations

from types import SimpleNamespace

import pytest

from harness.decide import completeness as cp
from harness.models import CriterionCheck, Diff, SuiteResults, Ticket

AC = "The completed implementation passes pytest -q."


# Evaluates completeness for a one-criterion ticket against a candidate repository
# whose build carries `results` as its suite run.
# Inputs: text is the criterion; checks are the ticket's criteria_checks.
# Returns: the report entry for the first criterion.
def _report(tmp_path, results: SuiteResults, *, text=AC, checks=()):
    from tests.review_gate.test_completeness import _repo

    cand = _repo(tmp_path / "cand", tests="def test_nothing():\n    pass\n")
    build = SimpleNamespace(worktree_path=str(cand), candidate_id="candidate-a",
                            test_results=results,
                            gate_diff=Diff(patch="p", files=("src/paginate.py",), lines_changed=1))
    ticket = Ticket(id="T-1", problem="p", definition_of_done="d", acceptance_criteria=(text,),
                    criteria_checks=tuple(checks))
    out = cp.evaluate_run(ticket=ticket, build=build, outcome=None, specialists=None,
                          run_dir=tmp_path / "run", round_no=1)
    return out.criteria[0]


PASSED = SuiteResults(passed=True, command="python -m pytest -q", summary="9 passed")


# Checks that a criterion naming "pytest -q" is covered by the suite check, with or
# without a stated tests target, and that the detail gives the rule that linked it.
@pytest.mark.parametrize("checks", [
    (CriterionCheck(id="AC1", verify_by="tests"),),                 # as the live planner stated it
    (CriterionCheck(id="AC1", verify_by="tests", scope="suite"),),  # the suite target, stated
    (),                                                              # an older ticket
])
def test_the_suite_run_shows_a_criterion_that_names_the_suite(tmp_path, checks):
    c = _report(tmp_path, PASSED, checks=checks)
    assert (c["status"], c["basis"], c["verified_by"]) == ("covered", "test", "haskap:tests")
    [e] = [e for e in c["evidence"] if e["kind"] == "check"]
    assert e["name"] == cp.SUITE_CHECK and e["result"] == "passed"
    assert "python -m pytest -q" in e["detail"]
    stated = any(x.scope == "suite" for x in checks)
    assert (("linked because the task states it: tests, scope suite" if stated else
             "linked because it names the test suite: “passes pytest -q”")
            in e["detail"]), e["detail"]


# Checks that the reason a suite criterion is shown met says exactly what links it: what its
# words name (or that the task states it) and the suite command Haskap ran, which exited 0;
# never "a test that names it"; and that no evidence line on the page says its result twice.
@pytest.mark.parametrize("checks", [(), (CriterionCheck(id="AC1", verify_by="tests", scope="suite"),)])
def test_a_suite_criterions_reason_says_what_links_it(tmp_path, checks):
    from harness.ui import completeness_view, evidence_view

    c = _report(tmp_path, PASSED, checks=checks)
    view = evidence_view.criterion(c, {"criteria": [c]})
    linked = ("The task states it is the test suite" if checks else
              "It names the test suite (\u201cpasses pytest -q\u201d)")
    assert view["state"] == "supported_by_execution", view
    assert view["reason"].startswith(
        f"{linked}, and the suite command Haskap ran on the candidate (`python -m pytest -q`) "
        "exited 0 in the run's checks;"), view["reason"]
    assert "a test that names it" not in view["reason"].lower()
    # As the Review tab's criterion Details write them (page/trust.js): the record's lines,
    # then "From <source>: <detail> (<result>)".
    lines = [*(x for e in c["evidence"] for x in completeness_view._evidence_lines(e)),
             *(f"From {e['source']}: {e['detail']} ({e['result']})" for e in view["evidence"])]
    assert lines and all(x.count("passed") == 1 for x in lines), lines


# Checks that scope "suite" links a criterion whose words do not name the suite, and
# that the same words without that scope stay uncovered with no evidence.
def test_the_stated_suite_target_links_a_criterion_whatever_its_words(tmp_path):
    c = _report(tmp_path, PASSED, text="Everything still works at the end",
                checks=(CriterionCheck(id="AC1", verify_by="tests", scope="suite"),))
    assert c["status"] == "covered" and "the task states it: tests, scope suite" in \
        c["evidence"][0]["detail"]
    # Without the target, those words name no suite: nothing links it.
    plain = _report(tmp_path / "plain", PASSED, text="Everything still works at the end",
                    checks=(CriterionCheck(id="AC1", verify_by="tests"),))
    assert plain["status"] == "uncovered" and plain["evidence"] == []


# Checks that a suite run that collected no tests, and a failed suite run, both make
# the criterion failing.
def test_a_suite_that_collected_nothing_or_failed_is_no_pass(tmp_path):
    empty = _report(tmp_path / "e", SuiteResults(passed=True, command="pytest -q", summary="",
                                                 collected_nothing=True))
    assert empty["status"] == "failing" and "it collected no tests" in empty["evidence"][0]["detail"]
    failed = _report(tmp_path / "f", SuiteResults(passed=False, command="pytest -q",
                                                  summary="1 failed"))
    assert failed["status"] == "failing" and failed["evidence"][0]["result"] == "failed"


# Checks that ticket_doc renders scope suite as "- AC1: tests; scope: suite" and parses
# it back unchanged.
def test_the_ticket_file_and_the_planner_keep_the_suite_target():
    from harness.decide import ticket_doc

    t = Ticket(id="T-1", problem="p", definition_of_done="d", acceptance_criteria=(AC,),
               criteria_checks=(CriterionCheck(id="AC1", verify_by="tests", scope="suite"),))
    text = ticket_doc.render(t)
    assert "- AC1: tests; scope: suite" in text
    assert ticket_doc.parse(text)[0].criteria_checks == t.criteria_checks


# Checks, on the notes-cli long-horizon loop fixture with an added suite criterion AC4,
# that every completeness report covers AC4 by haskap:tests and the ledger records it.
def test_a_long_horizon_loop_shows_its_suite_criterion_at_every_verify(tmp_path):
    import json
    import re

    from tests.loops.test_loop_workflows_run import FIX, _apply, _repo, _run, _ticket
    from tests.support import loop_world as lw

    f = FIX / "notes-cli"
    repo = _repo(tmp_path, f / "repo")
    plan = json.loads((f / "milestones.json").read_text())
    plan["milestones"][-1]["requirement_ids"].append("AC4")

    # Stand-in build: applies the increment diff for the milestone named in the brief
    # (M1 when none is named).
    def by_milestone(wt, req):
        m = re.search(r"Milestone: M(\d)", req.brief)
        n = int(m.group(1)) if m else 1
        _apply(f / "increments" / {1: "m1-add.diff", 2: "m2-list.diff", 3: "m3-search.diff"}[n])(
            wt, req)

    agents = lw.Standin(repo, calls={"plan": [plan]},
                        builds={"increment": [by_milestone], "repair": [by_milestone]})
    t = _ticket(f / "ticket.md")
    ticket = t.model_copy(update={"acceptance_criteria": (*t.acceptance_criteria, AC),
                                  "criteria_checks": (CriterionCheck(id="AC4", verify_by="tests"),)})
    _out, log = _run(tmp_path, repo, agents, "long-horizon", ticket)
    assert lw.lines(log, "loop_outcome")[-1]["kind"] == "completed"
    ac4 = [next(c for c in d["criteria"] if c["id"] == "AC4") for d in lw.lines(log, "completeness")]
    assert ac4 and {(c["status"], c["verified_by"]) for c in ac4} == {("covered", "haskap:tests")}
    assert any(v["requirement_id"] == "AC4" and v["by"] == "haskap:tests"
               for v in lw.lines(log, "ledger_verified"))
