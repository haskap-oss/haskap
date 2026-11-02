# tests/planning/test_criteria_evidence.py
# Purpose: Checks that each acceptance criterion states what shows it met, and that a plan that
#   cannot show a criterion is caught before any work.
# Used by: pytest (scripts/run_tests.py collects it).
# The planner states `verify_by` per criterion (`criteria_evidence`), the ticket file keeps it
# (`## Criteria evidence`), and a plan that cannot produce it is sent back to the planner with the
# reason. Start refuses such a plan with a plain reason, and so does the run itself (the
# authoritative check), recorded before any agent runs. A ticket that states no evidence is
# classified by its criteria's words. Completeness then judges each stated part (scope, protected
# paths, dependency records, measures, tests) on its own evidence.

from __future__ import annotations

import json
import os
import subprocess
import sys
from pathlib import Path

import pytest

from harness.agents.schemas import CriterionEvidenceOut, SetupOut, TicketOut
from harness.decide import criteria_plan, ticket_doc
from harness.models import CriterionCheck, Ticket

ROOT = Path(__file__).resolve().parents[2]


# Builds a Ticket with four criteria (a speed-up, protected bench files, no new dependencies,
# review of each milestone) and the bench files protected; `kw` overrides any field.
def _ticket(**kw) -> Ticket:
    base = {"id": "T-1", "problem": "p", "definition_of_done": "d",
            "acceptance_criteria": ("unique() is five times faster",
                                    "The benchmark, its data and tests remain exactly as supplied.",
                                    "The implementation introduces no third-party dependencies.",
                                    "Each milestone is verified and independently reviewed"),
            "protected_files": ("bench/evaluate.py", "bench/data.py", "tests/test_unique.py")}
    base.update(kw)
    return Ticket(**base)


CHECKS = (CriterionCheck(id="AC1", verify_by="measure", metric="seconds"),
          CriterionCheck(id="AC2", verify_by="records:protected",
                         paths=("bench/evaluate.py", "bench/data.py", "tests/test_unique.py")),
          CriterionCheck(id="AC3", verify_by="records:dependencies", scope="none"),
          CriterionCheck(id="AC4", verify_by="records:review", scope="each_milestone"))


# The ticket file renders the criteria evidence section and parses it back unchanged; an unknown
# scope or verify_by makes parsing fail rather than mean something else.
def test_the_ticket_file_keeps_what_shows_each_criterion_met():
    t = _ticket(criteria_checks=CHECKS)
    text = ticket_doc.render(t)
    assert ("## Criteria evidence\n\n- AC1: measure; metric: seconds\n- AC2: records:protected; "
            "paths: bench/evaluate.py, bench/data.py, tests/test_unique.py\n- AC3: "
            "records:dependencies; scope: none\n- AC4: records:review; scope: each_milestone\n"
            ) in text
    back, _ = ticket_doc.parse(text)
    assert back.criteria_checks == CHECKS
    # Strict: a line that does not read stops the run rather than meaning something else.
    with pytest.raises(ticket_doc.TicketDocError):
        ticket_doc.parse(text.replace("records:dependencies; scope: none",
                                      "records:dependencies; scope: final"))
    with pytest.raises(ticket_doc.TicketDocError):
        ticket_doc.parse(text.replace("- AC1: measure;", "- AC1: by magic;"))


# Stated evidence resolves each criterion's kind from the task; without it, kinds are inferred
# from the criteria's words (dependencies and "each milestone" still recognised).
def test_stated_evidence_is_used_and_an_older_ticket_is_classified_by_its_words():
    stated = criteria_plan.resolve(_ticket(criteria_checks=CHECKS))
    assert {k: (v["kind"], v["source"]) for k, v in stated.items()} == {
        "AC1": ("measure", "task"), "AC2": ("protected", "task"),
        "AC3": ("process", "task"), "AC4": ("process", "task")}
    assert stated["AC4"]["each"] and stated["AC3"]["aspects"] == ["dependencies"]
    old = criteria_plan.resolve(_ticket())
    assert {k: (v["kind"], v["source"]) for k, v in old.items()} == {
        "AC1": ("behaviour", "inferred"), "AC2": ("behaviour", "inferred"),
        "AC3": ("process", "inferred"), "AC4": ("process", "inferred")}
    assert old["AC3"]["aspects"] == ["dependencies"] and old["AC4"]["each"]


# The plan check names each criterion a plan cannot show and what to do: a measure with no
# evaluator, per-milestone review, unprotected or unnamed paths, delegation, unknown criterion ids.
def test_a_plan_that_cannot_show_a_criterion_is_named_with_what_to_do():
    t = _ticket(criteria_checks=CHECKS, evaluator=None)
    lh = criteria_plan.of_stack(["long-horizon", "independent-review"])
    found = criteria_plan.problems(t, lh)
    assert any(p.startswith("AC1 is to be shown by a measurement, but the task names no "
                            "evaluator") for p in found), found
    assert any(p.startswith("AC4 asks for an independent review of each milestone, but this "
                            "plan reviews only the finished change") for p in found), found
    assert not any(p.startswith(("AC2", "AC3")) for p in found), found
    # Paths that are not protected, or none at all.
    loose = _ticket(criteria_checks=(CriterionCheck(id="AC2", verify_by="records:protected",
                                                    paths=("bench",)),))
    assert [x for x in criteria_plan.problems(loose, lh) if x.startswith("AC2")] == [
        ("AC2 is about bench, which the task does not protect: add them to the protected files, "
         "or name the protected ones")]
    none = _ticket(criteria_checks=(CriterionCheck(id="AC2", verify_by="records:protected"),))
    assert criteria_plan.problems(none, lh)[0].startswith("AC2 says inputs stay unchanged but "
                                                         "names none")
    # Delegation needs a delegated plan; a final review needs reviewers.
    deleg = _ticket(acceptance_criteria=("the page is built by a nested lead",),
                    criteria_checks=(CriterionCheck(id="AC1", verify_by="records:delegation"),))
    assert criteria_plan.problems(deleg, criteria_plan.of_stack(["implement"]))
    assert not criteria_plan.problems(deleg, criteria_plan.of_stack(
        ["test-design", "implement-delegated", "independent-review"]))
    assert criteria_plan.stated_problems(_ticket(criteria_checks=(
        CriterionCheck(id="AC9", verify_by="tests"),))) == [
        "criteria evidence names AC9, which is not one of the acceptance criteria"]


# A planner answer whose stated evidence the plan cannot show is sent back with the reason before
# anything is written; the corrected answer is saved with its criteria evidence.
def test_the_planner_states_the_evidence_and_is_sent_back_when_the_plan_cannot_show_it(
        monkeypatch, tmp_path):
    from harness.config import load_config
    from tests.planning.test_spec import _run

    config = load_config(ROOT / "config/pipeline.yaml")
    ticket = TicketOut(id="T-1", problem="p", expected_files=["harness/agents/spec.py"],
                       definition_of_done="a test covers it; independently reviewed",
                       acceptance_criteria=["AC1: a test covers the new behaviour",
                                            "AC2: the change is independently reviewed"])
    first = {"ready": True, "reply": "here it is", "ticket": ticket.model_copy(update={
        "criteria_evidence": [CriterionEvidenceOut(id="AC1", verify_by="tests"),
                              CriterionEvidenceOut(id="AC2", verify_by="records:review",
                                                   scope="each_milestone")]}),
             "setup": SetupOut(stack=["implement", "independent-review"])}
    fixed = {**first, "ticket": ticket.model_copy(update={
        "criteria_evidence": [CriterionEvidenceOut(id="AC1", verify_by="tests"),
                              CriterionEvidenceOut(id="AC2", verify_by="records:review",
                                                   scope="final")]})}
    from harness.agents.schemas import SpecOut

    outcome, calls = _run(monkeypatch, config, tmp_path, [SpecOut(**first), SpecOut(**fixed)])
    assert outcome.written, outcome.message
    # The second turn was told why, before anything was written.
    told = "\n".join(str(m) for m in calls[1].get("message", [])) if isinstance(
        calls[1].get("message"), list) else str(calls[1].get("message"))
    assert "criteria_evidence: AC2 asks for an independent review of each milestone" in told
    back, _ = ticket_doc.parse(outcome.path.read_text())
    assert back.acceptance_criteria == ("a test covers the new behaviour",
                                        "the change is independently reviewed")
    assert back.criteria_checks == (CriterionCheck(id="AC1", verify_by="tests"),
                                    CriterionCheck(id="AC2", verify_by="records:review",
                                                   scope="final"))


# ------------------------------------------------------------------ the run refuses it

TICKET = """# T-1: total_pages drops the final partial page.

<!-- haskap-ticket v2 -->
<!-- written 2026-01-01 00:00:00Z by spec -->

## Problem

src/paginate.py:total_pages floors: total_pages([1,2,3], 2) returns 1 where it must
return 2. Use ceiling division and add a regression test.

## Expected files

- src/paginate.py
- test_paginate.py

## Definition of done

total_pages([1,2,3], 2) == 2, built by delegated helpers.

## Acceptance criteria

- AC1: total_pages([1,2,3], 2) == 2
- AC2: The work is delegated to helpers

## Criteria evidence

- AC1: tests
- AC2: records:delegation

## Notes

(none)
"""


# `harness run` (a subprocess on the scripted stand-in entry) refuses a ticket whose delegation
# criterion its plan cannot show: exit 1, run_failed outcome refused, and no agent started.
@pytest.mark.slow
def test_a_run_whose_plan_cannot_show_a_criterion_refuses_to_start_before_any_agent(tmp_path,
                                                                                   monkeypatch):
    from harness.runtime import confine, sandbox
    from tests.execution.test_claims_task_identity import _script, _target
    from tests.support.standin import spending_approval, write_config

    can, why = sandbox.available()
    if not can or confine.abi() < 6:
        if os.environ.get("HASKAP_SANDBOX_TESTS") == "required":
            pytest.fail(f"the sandbox is required here: {why or 'no Landlock ABI 6'}")
        pytest.skip(f"no sandbox here: {why or 'no Landlock ABI 6'}")
    monkeypatch.setenv("XDG_DATA_HOME", str(tmp_path / "data"))
    tickets = tmp_path / "tickets"
    tickets.mkdir()
    ticket = tickets / "0001-T-1.md"
    ticket.write_text(TICKET)
    env = {**os.environ, "OPENHANDS_SUPPRESS_BANNER": "1", "PYTHONUNBUFFERED": "1",
           "ANTHROPIC_API_KEY": "sk-test", "OPENAI_API_KEY": "sk-test",
           "XDG_DATA_HOME": str(tmp_path / "data")}
    run_id = "run-dddddddddddd"
    config_path = write_config(tmp_path)
    done = subprocess.run(
        [sys.executable, str(_script(tmp_path, "")), "--config", str(config_path),
         "--tickets-root", str(tickets), "--repo", str(_target(tmp_path / "repo")),
         "run", "--run-id", run_id, "--ticket", str(ticket), *spending_approval(config_path)],
        cwd=tmp_path, env=env, capture_output=True, text=True, timeout=600, check=False)
    audit = [json.loads(x) for x in (tmp_path / "runs" / run_id / "audit.jsonl")
             .read_text().splitlines()]
    names = [e["event"] for e in audit]
    assert done.returncode == 1, (done.stdout + done.stderr)[-3000:]
    [failed] = [e for e in audit if e["event"] == "run_failed"]
    assert failed["outcome"] == "refused" and failed["detail"].startswith(
        "this plan cannot show every acceptance criterion met: AC2 asks for delegated work, "
        "but this plan does not require delegation"), failed
    assert not {"role_started", "plan_call", "ticket_outcome"} & set(names), names


# The setup page's Start check (UIState._criteria_problems), before a process starts, refuses the
# delegation criterion on a non-delegated build and accepts a plan that requires delegation.
def test_start_refuses_the_plan_with_a_plain_reason(tmp_path, monkeypatch):
    from harness.ui import server

    tickets = tmp_path / "tickets"
    tickets.mkdir()
    (tickets / "0001-T-1.md").write_text(TICKET)
    state = server.UIState.__new__(server.UIState)
    state.tickets_root = tickets
    found = server.UIState._criteria_problems(state, {"stack": {"components": ["implement",
                                                                             "independent-review"],
                                                              "plan": {}},
                                                    "version": 4, "workflow": {"kind": "build"},
                                                    "slots": []}, "0001-T-1.md")
    assert [p["code"] for p in found] == ["criteria_infeasible"]
    assert found[0]["message"].startswith("AC2 asks for delegated work")
    ok = server.UIState._criteria_problems(state, {"stack": {"components": ["implement-delegated"],
                                                           "plan": {"delegation_required": {
                                                               "builder": {"min": 1}}}},
                                                 "version": 4, "workflow": {"kind": "build"},
                                                 "slots": []},
                                         "0001-T-1.md")
    assert ok == []


# A criterion with two stated parts keeps both in the ticket file and is covered only when both are
# shown; a missing part is named, and a record part does not stand in for a test part.
def test_a_criterion_with_two_parts_needs_both_and_the_file_keeps_both():
    from types import SimpleNamespace

    from harness.decide import completeness as cp
    from harness.decide import execution_evidence as ee
    from harness.models import Diff

    two = (CriterionCheck(id="AC1", verify_by="records:scope", paths=("README.md",)),
           CriterionCheck(id="AC1", verify_by="records:protected", paths=("greet.py",)))
    t = _ticket(acceptance_criteria=("Only README.md changes; greet.py remains unchanged.",),
                protected_files=("greet.py",), criteria_checks=two)
    back, _ = ticket_doc.parse(ticket_doc.render(t))
    assert back.criteria_checks == two
    kinds = criteria_plan.resolve(t)
    assert (kinds["AC1"]["kind"], kinds["AC1"]["aspects"]) == ("process", ["scope", "protected"])
    assert criteria_plan.stated_problems(t) == []
    assert criteria_plan.stated_problems(_ticket(criteria_checks=(two[0], two[0]))) == [
        "criteria evidence states records:scope for AC1 twice"]
    crit = [cp.Criterion("AC1", t.acceptance_criteria[0])]

    # Assesses AC1 with a scope row for the changed `files` and a protected row passing as given.
    # Returns: AC1's completeness record.
    def report(files, protected_ok=True):
        build = SimpleNamespace(gate_diff=Diff(patch="p", files=tuple(files), lines_changed=1))
        rows = [{**ee.scope_row(["README.md"], build=build), "criteria": ["AC1"]},
                {"name": "p", "aspect": "protected", "passed": protected_ok, "criteria": ["AC1"]}]
        return {c["id"]: c for c in cp.assess(crit, execution=rows, kinds=kinds).criteria}["AC1"]

    assert report(["README.md"])["status"] == "covered"
    # The protected half holds, the change touches another file: never covered.
    c = report(["README.md", "tests/test_readme.py"])
    assert c["status"] == "failing"
    # A part with no record at all: not covered either, and the missing part is named.
    rows = [{"name": "p", "aspect": "protected", "passed": True, "criteria": ["AC1"]}]
    c = {x["id"]: x for x in cp.assess(crit, execution=rows, kinds=kinds).criteria}["AC1"]
    assert c["status"] == "uncovered" and c["unshown"] == ["scope"]
    assert c["notes"][-1] == "Not every part is shown: scope not shown (protected shown)"
    # A part a test shows still needs the test; the record half alone is not enough.
    mixed = _ticket(acceptance_criteria=("adds a note and adds no dependency",),
                    criteria_checks=(CriterionCheck(id="AC1", verify_by="tests"),
                                     CriterionCheck(id="AC1", verify_by="records:dependencies")))
    mk = criteria_plan.resolve(mixed)
    dep = [{"name": "d", "aspect": "dependencies", "passed": True, "criteria": ["AC1"]}]
    one = [cp.Criterion("AC1", "adds a note and adds no dependency")]
    alone = cp.assess(one, execution=dep, kinds=mk).criteria[0]
    assert alone["status"] == "uncovered" and alone["unshown"] == ["tests"]
    both = cp.assess(one, execution=dep, kinds=mk, markers={"t.py::a": {"AC1"}},
                     origins={"t.py::a": "candidate"}, results={"t.py::a": "passed"}).criteria[0]
    assert both["status"] == "covered"


# Dependency rows judge added packages by scope (none; approved, with or without a check record);
# a measure criterion is not shown by a test naming it; in the ledger an unshown tests part is the
# builders' to repair, an unshown dependencies part is not repairable.
def test_dependency_records_and_a_measure_criterion_are_judged_on_their_own_evidence():
    from types import SimpleNamespace

    from harness.decide import completeness as cp
    from harness.decide import execution_evidence as ee
    from harness.loop import ledger
    from harness.models import Diff

    added = ("diff --git a/requirements.txt b/requirements.txt\n--- a/requirements.txt\n"
             "+++ b/requirements.txt\n@@ -0,0 +1 @@\n+attrs==23.2.0\n")
    build = SimpleNamespace(gate_diff=Diff(patch=added, files=("requirements.txt",),
                                           lines_changed=1), branch="b1", candidate_id="c")
    none = ee.dependency_row([], ticket_id="T-1", build=build, scope="none")
    assert none["passed"] is False and "attrs" in " ".join(none["facts"])
    assert ee.dependency_row([], ticket_id="T-1", build=build, scope="approved")["passed"] is None
    ok = ee.dependency_row([{"event": "dependency_check", "ticket_id": "T-1", "branch": "b1",
                             "approved": True}], ticket_id="T-1", build=build, scope="approved")
    assert ok["passed"] is True and ok["detail"] == "the dependency check approved attrs"
    clean = SimpleNamespace(gate_diff=Diff(patch="diff --git a/x.py b/x.py\n", files=("x.py",),
                                           lines_changed=1), branch="b1", candidate_id="c")
    assert ee.dependency_row([], ticket_id="T-1", build=clean, scope="none")["passed"] is True
    # A measure criterion is not shown by a test that names it.
    t = _ticket(acceptance_criteria=("unique() is five times faster",),
                criteria_checks=(CriterionCheck(id="AC1", verify_by="measure", metric="seconds"),))
    c = cp.assess([cp.Criterion("AC1", t.acceptance_criteria[0])], kinds=criteria_plan.resolve(t),
                  markers={"t.py::a": {"AC1"}}, origins={"t.py::a": "candidate"},
                  results={"t.py::a": "passed"}).criteria[0]
    assert c["status"] == "uncovered" and c["evidence"][0]["not_counted"]
    # A part tests can still show is the builders' to repair, not Haskap's gap.
    lg = ledger.seed([ledger.item("AC1", "t", "criterion", source="task")], [])
    rec = {"criteria": [{"id": "AC1", "text": "t", "status": "uncovered", "kind": "process",
                         "evidence_path": True, "unshown": ["tests"], "evidence": [],
                         "notes": []}]}
    assert ledger.from_completeness(lg, rec, version=1, commit="c", ref="r")["not_repairable"] == []
    rec["criteria"][0]["unshown"] = ["dependencies"]
    assert ledger.from_completeness(lg, rec, version=1, commit="c", ref="r")["not_repairable"] == [
        "AC1"]


# A long-horizon task whose criterion states no evidence but asks for review of each milestone is
# classified by its words and refused by the plan check before any work.
def test_an_older_long_horizon_task_asking_review_of_each_milestone_is_refused_at_start():
    t = _ticket(acceptance_criteria=(
        ("The three milestones proceed in the requested order, each verified and independently "
         "reviewed on the cumulative implementation before the next begins."),))
    [only] = criteria_plan.problems(t, criteria_plan.of_stack(["long-horizon",
                                                                "independent-review"]))
    assert only.startswith("AC1 asks for an independent review of each milestone, but this plan "
                           "reviews only the finished change")
    assert criteria_plan.resolve(t)["AC1"]["source"] == "inferred"


# A scope that leaves out a file the task itself adds can never pass (every changed file must be
# named), so it is refused with the task, before any work; one that names every such file, or a
# folder holding it, is not.
def test_a_scope_that_leaves_out_a_file_the_task_adds_is_refused():
    crit = ("tests/test_calc.py uses only unittest; tests/__init__.py is empty",
            "Only calc.py and its tests are added")
    narrow = _ticket(acceptance_criteria=crit, protected_files=(),
                     new_files=("calc.py", "tests/__init__.py", "tests/test_calc.py"),
                     criteria_checks=(
                         CriterionCheck(id="AC1", verify_by="records:scope",
                                        paths=("tests/test_calc.py", "tests/__init__.py")),
                         CriterionCheck(id="AC2", verify_by="records:scope",
                                        paths=("calc.py", "tests"))))
    assert criteria_plan.stated_problems(narrow) == [(
        "AC1 limits the change to tests/test_calc.py, tests/__init__.py, but the task also adds "
        "or changes calc.py, so it can never pass: name every file the change may touch, or "
        "show the criterion by tests or review_only")]
    # The ticket file keeps the same evidence, so Start and the run refuse it too.
    back, _ = ticket_doc.parse(ticket_doc.render(narrow))
    assert criteria_plan.stated_problems(back) == criteria_plan.stated_problems(narrow)
    widened = narrow.model_copy(update={"criteria_checks": (
        CriterionCheck(id="AC1", verify_by="tests"), narrow.criteria_checks[1])})
    assert criteria_plan.stated_problems(widened) == []


# A Design a CAD part plan's definition: a step that writes CAD source, so Haskap's CAD check runs
# after it (harness.workflow.composed), and its 3D review.
CAD_DEFINITION = {"stack": {"components": ["agent-steps"]}, "parameters": {"steps": [
    {"id": "s1", "mode": "write", "outputs": [{"kind": "cad-source", "path": "cad/model.py"}]},
    {"id": "s2", "mode": "review", "of": "s1", "cad_view": True}]}}


# A fact Haskap's CAD check measures is shown by it (cad_check): a Design a CAD part plan can start with
# it, and a plan with no step that writes a CAD model is told so. A planner's "measure" for such
# a fact, in a task with no evaluator, is read as the CAD check (never "the task names no
# evaluator"), in the ticket it writes for a CAD plan too; with an evaluator a measure stays its.
# Only the CAD check counts for a criterion stated as cad_check alone: a builder's test naming
# it is kept and not counted.
def test_a_cad_fact_is_shown_by_the_cad_check_and_a_measure_of_it_does_not_block_start():
    from harness.cad import check as cad_check
    from harness.decide import completeness

    arm = "The arm measures 80 x 10 x 10 mm in its local coordinates."
    t = _ticket(acceptance_criteria=(arm, "The README names the arm's material."),
                protected_files=(),
                criteria_checks=(CriterionCheck(id="AC1", verify_by="measure"),
                                 CriterionCheck(id="AC2", verify_by="tests")))
    cad = criteria_plan.of_definition(CAD_DEFINITION)
    assert cad["cad_check"] and cad["cad_review"]
    assert criteria_plan.problems(t, cad) == []
    got = criteria_plan.resolve(t)["AC1"]
    assert (got["verify_by"], got["kind"], got["normalised"]) == ("cad_check", "behaviour",
                                                                  "measure")
    plain = criteria_plan.of_stack(["implement"])
    assert criteria_plan.problems(t, plain) == [
        ("AC1 is to be shown by Haskap's CAD check, but this plan has no step that writes a CAD "
         "model: choose Design a CAD part, or have the criterion shown by tests")]
    # Words the check cannot read: the CAD Reviewer's (test_a_cad_check_criterion_the_check...).
    vague = t.model_copy(update={"criteria_checks": (CriterionCheck(id="AC2",
                                                                    verify_by="cad_check"),)})
    assert criteria_plan.problems(vague, cad) == []
    made, said = cad_check.cad_ticket(t)
    assert [c.verify_by for c in made.criteria_checks] == ["cad_check", "tests"]
    assert "AC1: shown by Haskap's CAD check, not an evaluator's measurement" in said
    with_eval = t.model_copy(update={"rubric": "r.md"})
    assert criteria_plan.resolve(with_eval)["AC1"]["verify_by"] == "measure"
    # Completeness: the CAD check's result, never a test naming it.
    crit = completeness.criteria_of(t)[0]
    passed = {"kind": "objective", "name": cad_check.NAME, "result": "passed", "detail": "ok",
              "verified_by": cad_check.BY}
    rep = completeness.assess(crit, markers={"tests/test_arm.py::test_arm": {"AC1"}},
                              results={"tests/test_arm.py::test_arm": "passed"},
                              objective={"AC1": {**passed, "result": "no_result"}},
                              kinds=criteria_plan.resolve(t))
    ac1 = rep.criteria[0]
    assert ac1["status"] == "uncovered", ac1
    assert [e.get("not_counted") for e in ac1["evidence"] if e["kind"] == "test"] == [
        "it is shown by Haskap's CAD check, not by a test"]
    rep = completeness.assess(crit, objective={"AC1": passed}, kinds=criteria_plan.resolve(t))
    assert rep.criteria[0]["state"] == "verified_by_check"


# The shapes three real Design a CAD part plans had: the Task Planner stated Haskap's CAD check for a
# criterion worded in a form the check cannot read ("exactly 2 through-holes, each of diameter
# 4.5 mm", "one stepped hole"). It never keeps the plan from starting: the CAD Reviewer judges it
# in 3D (records:cad_review, reviewer-judged), the plan card says so, and the CAD review's brief
# lists it. In a CAD plan with no CAD review, the person judges it on Approve.
def test_a_cad_check_criterion_the_check_cannot_read_goes_to_the_reviewer_and_start_is_open():
    from types import SimpleNamespace

    from harness.agents import spec
    from harness.cad import check as cad_check
    from harness.loop import steps
    from harness.ui import plan_view

    holes = "The bracket has exactly 2 through-holes, each of diameter 4.5 mm."
    stepped = "The block has one stepped hole: an 8 mm bore under a 14 mm counterbore."
    t = _ticket(acceptance_criteria=("The bracket has a width of 25 mm.", holes, stepped),
                protected_files=(),
                criteria_checks=tuple(CriterionCheck(id=f"AC{i}", verify_by="cad_check")
                                      for i in (1, 2, 3)))
    cad = criteria_plan.of_definition(CAD_DEFINITION)
    assert criteria_plan.problems(t, cad) == []
    got = criteria_plan.resolve(t)
    assert got["AC1"]["verify_by"] == "cad_check"
    assert [got[c]["verify_by"] for c in ("AC2", "AC3")] == ["records:cad_review"] * 2
    assert got["AC2"]["aspects"] == ["cad_review"] and got["AC2"]["unread_cad"]
    said = plan_view.cad_evidence(CAD_DEFINITION, t)
    assert "Haskap's CAD check measures AC1." in said
    assert "The CAD Reviewer judges AC2, AC3 in 3D (reviewer-judged)." in said
    assert ("AC2, AC3 were to be shown by Haskap's CAD check, but their words take no form the "
            "check reads, so the CAD Reviewer judges them instead.") in said
    e = SimpleNamespace(ticket=t, doc={"artifacts": {}}, run_dir="/nonexistent")
    assert steps.cad_criteria(e) == ["AC2", "AC3"]
    # The planner's own ticket keeps its words; the Design a CAD part plan reviews in 3D.
    assert spec.cad_reviewed(["cad-design"], ())
    kept, _said = cad_check.cad_ticket(t, reviewer=True)
    assert [c.verify_by for c in kept.criteria_checks] == ["cad_check"] * 3
    # No CAD review in the plan: the person judges it on Approve, said so.
    alone, words = cad_check.cad_ticket(t, reviewer=False)
    assert [c.verify_by for c in alone.criteria_checks] == ["cad_check", "review_only",
                                                            "review_only"]
    assert any("you judge them on Approve" in w for w in words), words
    no_review = {**CAD_DEFINITION, "parameters": {"steps": CAD_DEFINITION["parameters"]["steps"][:1]}}
    assert criteria_plan.problems(alone, criteria_plan.of_definition(no_review)) == []
    # A hand-written ticket in that plan, its words as stated: Start is open, and the run
    # takes those criteria as the person's on Approve, said so on the plan card.
    bare = criteria_plan.of_definition(no_review)
    assert criteria_plan.problems(t, bare) == []
    ran = criteria_plan.resolve(criteria_plan.for_plan(t, bare))
    assert [ran[c]["kind"] for c in ("AC1", "AC2", "AC3")] == ["behaviour", "review_only",
                                                              "review_only"]
    assert criteria_plan.for_plan(t, cad) is t
    said = plan_view.cad_evidence(no_review, t)
    assert "Haskap's CAD check measures AC1." in said and "CAD Reviewer" not in said, said
    assert "so you judge them on Approve instead." in said, said


# A criterion only a person can judge (review_only) never keeps a plan from starting, even in a
# loop: the person judges it on Approve ("Judged by you on Approve", an accepted class that asks
# for their acknowledgment), it is never counted met by Haskap, and the planner is told to
# choose it last (a fact in a file is shown by a test that reads it).
def test_a_person_judged_criterion_is_left_to_approve_and_never_blocks_start():
    from harness.agents import prompts
    from harness.decide import completeness
    from harness.models import Role
    from harness.ui import completeness_view

    t = _ticket(acceptance_criteria=("README.md has no spelling mistakes.",
                                     "The new wording reads naturally."),
                protected_files=(),
                criteria_checks=(CriterionCheck(id="AC1", verify_by="tests"),
                                 CriterionCheck(id="AC2", verify_by="review_only")))
    for cap in (criteria_plan.of_stack(["implement", "independent-review"]),
                criteria_plan.of_stack(["long-horizon", "independent-review"]),
                criteria_plan.of_definition(CAD_DEFINITION)):
        assert criteria_plan.problems(t, cap) == [], cap
    rep = completeness.assess(completeness.criteria_of(t)[0], kinds=criteria_plan.resolve(t))
    ac2 = rep.criteria[1]
    assert (ac2["status"], ac2["basis"], ac2["state"]) == ("review_only", "person",
                                                          "reviewer_only")
    assert completeness.acceptance_class(ac2["state"]) == "reviewer_supported"
    assert ac2["reason"] == completeness.PERSON_JUDGES and "AC2" in rep.incomplete
    assert completeness_view._criterion(ac2)["label"] == "Judged by you on Approve"
    said = CriterionEvidenceOut.model_fields["verify_by"].description
    assert "review_only: the last choice" in said and "a test that reads the file" in said
    assert "`review_only` only as the last choice" in prompts._ROLE_PROMPTS[Role.SPEC]
