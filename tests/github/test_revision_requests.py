# tests/github/test_revision_requests.py
# Purpose: Checks the revision records and rules without a model: the revision plan's checks,
#   the revision journal, the lineage's revision limit, the budget a revision needs (refused
#   with too few requests left, then started through the existing budget-expansion flow), a
#   stale candidate, and the request limit `harness resume --revision` takes.
# Used by: pytest (scripts/run_tests.py collects it).
# The UI tests run the real UIState over the published-run world (tests/support/github_world.py:
#   a finished run whose candidate awaits approval); the Task Planner's turn and the revision
#   run's process are not started (their starters are replaced and what they were given is
#   checked).

from __future__ import annotations

import argparse
from pathlib import Path

from harness.record import revision as rev
from harness.record.revision import plan_problems

FACTS = {"feedback": "Refuse a per_page below 1. You may drop the rule: no new files.",
         "task": {"id": "T-1", "acceptance_criteria": [{"id": "AC1", "text": "a"},
                                                       {"id": "AC2", "text": "b"}],
                  "constraints": ["no new files"], "protected_files": ["data/in.csv"]}}
PLAN = {"reply": "r", "must_change": ["src/paginate.py: refuse per_page below 1"],
        "must_stay_unchanged": ["the name total_pages"], "criteria_to_reassess": ["AC1"],
        "requirements_changed": False, "revised_ticket": None, "dropped_constraints": [],
        "refusal": ""}


# Returns: a revised ticket (TicketOut, dumped) for FACTS' task with criteria and constraints.
def _ticket(constraints=("no new files",), protected=("data/in.csv",), id_="T-1"):
    return {"id": id_, "problem": "p", "definition_of_done": "d",
            "acceptance_criteria": ["a", "b", "c"], "constraints": list(constraints),
            "protected_files": list(protected)}


# The plan's checks: something must change, every criterion named exists, nothing is both to
#   change and to keep, a revised task is given exactly when requirements changed, keeps the id,
#   and drops a constraint only by quoting the feedback that drops it; a refusal is not checked.
def test_the_revision_plan_is_checked_by_rule():
    assert plan_problems(PLAN, FACTS) == []
    assert "must_change is empty" in plan_problems({**PLAN, "must_change": []}, FACTS)[0]
    assert "AC9" in plan_problems({**PLAN, "criteria_to_reassess": ["AC9"]}, FACTS)[0]
    both = {**PLAN, "must_stay_unchanged": ["SRC/paginate.py:  refuse per_page below 1"]}
    assert "both in must_change and must_stay_unchanged" in plan_problems(both, FACTS)[0]
    assert "exactly when" in plan_problems({**PLAN, "requirements_changed": True}, FACTS)[0]
    revised = {**PLAN, "requirements_changed": True, "revised_ticket": _ticket(),
               "criteria_to_reassess": ["AC3"]}
    assert plan_problems(revised, FACTS) == []
    assert "keep the task id" in plan_problems(
        {**revised, "revised_ticket": _ticket(id_="T-2")}, FACTS)[0]
    dropped = {**revised, "revised_ticket": _ticket(constraints=())}
    assert "drops 'no new files'" in plan_problems(dropped, FACTS)[0]
    quoted = {**dropped, "dropped_constraints": [
        {"constraint": "no new files", "feedback_quote": "You may drop the rule: no new files."}]}
    assert plan_problems(quoted, FACTS) == []
    invented = {**dropped, "dropped_constraints": [
        {"constraint": "no new files", "feedback_quote": "drop every rule"}]}
    assert plan_problems(invented, FACTS)
    assert "data/in.csv" in " ".join(plan_problems(
        {**revised, "revised_ticket": _ticket(protected=())}, FACTS))
    assert plan_problems({**PLAN, "must_change": [], "refusal": "no"}, FACTS) == []


# The journal folds into one state per request, and the lineage's revision count is every
#   revision run any of its runs' journals started (failed ones too).
def test_the_journal_and_the_lineage_count(tmp_path):
    from tests.support import audit_fixture as af

    a, b = tmp_path / "runs" / "run-a", tmp_path / "runs" / "run-b"
    af.finished(a)
    af.write(b, af.run_start(resumed_from="run-a"), af.outcome("awaiting_approval"), af.run_end())
    for rec in ({"event": "revision_requested", "request_id": "r1", "revision": 2,
                 "feedback": "f", "candidate": {}, "session_id": "s"},
                {"event": "revision_planning", "request_id": "r1"},
                {"event": "revision_planned", "request_id": "r1", "plan": PLAN,
                 "plan_sha256": rev.plan_sha256(PLAN)},
                {"event": "revision_started", "request_id": "r1", "revision": 2, "run_id": "run-x"},
                {"event": "revision_requested", "request_id": "r2", "revision": 2,
                 "feedback": "g", "candidate": {}, "session_id": "s"},
                {"event": "revision_budget", "request_id": "r2", "request_limit": 50,
                 "approve_larger_budget": True, "by": "you"},
                {"event": "revision_started", "request_id": "r2", "revision": 2, "run_id": "run-b"}):
        rev.append_journal(a, rec)
    reqs = rev.requests(rev.read(a))
    assert [(r["request_id"], r["phase"], r["run_id"]) for r in reqs] == [
        ("r1", "started", "run-x"), ("r2", "started", "run-b")]
    assert reqs[0]["plan"] == PLAN and reqs[1]["budget_approval"]["request_limit"] == 50
    assert rev.made_in_lineage(b) == 2 and rev.made_in_lineage(a) == 2
    assert rev.latest(a)["request_id"] == "r2"


# Names a task file in the world's run_start, as a run started from a task has it (a run
#   started without one is not revised).
def _with_task(ui) -> None:
    run_dir = ui["world"]["run_dir"]
    task = run_dir.parent.parent / "tickets" / "0001-T-1.md"
    task.parent.mkdir(parents=True, exist_ok=True)
    task.write_text("# T-1: total() adds one\n")
    lines = (run_dir / "audit.jsonl").read_text().splitlines()
    lines[0] = lines[0].replace('"ticket_path": ""', f'"ticket_path": "{task}"', 1)
    (run_dir / "audit.jsonl").write_text("\n".join(lines) + "\n")
    # Validated again, bound to the record as it now is.
    from tests.support import audit_fixture as af

    af.validated(run_dir)


# Returns: start_revision's record for the world's candidate (request rid).
def _record(ui, rid="rq-1", **kw):
    from tests.support.github_world import git

    w = ui["world"]
    tree = git(w["copy"], "rev-parse", f"{w['tip']}^{{tree}}")
    return {"request_id": rid, "feedback": "Name the function sum_all.",
            "candidate_id": "candidate-a", "candidate_commit": w["tip"],
            "candidate_tree": tree, **kw}


# `harness resume --revision` on a lineage with fewer requests left than a revision needs is
#   refused before anything is configured, unless the person gives the limit.
def test_the_revision_run_refuses_too_few_requests_left(tmp_path):
    from harness import cli
    from harness.record import events
    from tests.support import audit_fixture as af

    runs = tmp_path / "runs"
    parent = runs / "run-p"
    af.write(parent, af.run_start(), events.RequestLimitSet(limit=12),
             af.outcome("awaiting_approval"), af.run_end())
    config = argparse.Namespace(runs_root=runs)
    args = argparse.Namespace(request_limit=0, approve_larger_budget=False, approve_larger=False,
                              revision_info={"revision": 2, "parent_run_id": "run-p"},
                              config=str(Path(__file__)))
    why = cli._request_limit_setup(args, config, None, None, "run-p")
    assert "model requests left" in why and "approve a larger budget" in why, why


# The acceptance tests a revision's test engineer updates: those the plan names (by id, function
#   name or file) and, when the task changed, those that check a criterion assessed again; none
#   otherwise.
def test_the_tests_a_revision_updates():
    files = {"tests/test_acceptance.py": "def test_a():\n    pass\n\n\ndef test_b():\n    pass\n",
             "tests/test_more.py": "def test_c():\n    pass\n"}
    parent = {"tests": [{"test_id": "tests/test_acceptance.py::test_a", "covers": "AC1: a"},
                        {"test_id": "tests/test_acceptance.py::test_b", "covers": "AC2: b"},
                        {"test_id": "tests/test_more.py::test_c", "covers": "AC3"}]}
    assert rev.tests_to_update({**PLAN, "tests_to_update": []}, parent, files) == []
    assert rev.tests_to_update({"tests_to_update": ["test_b"]}, parent, files) == [
        "tests/test_acceptance.py::test_b"]
    assert rev.tests_to_update({"tests_to_update": ["tests/test_more.py"]}, parent, files) == [
        "tests/test_more.py::test_c"]
    changed = {"requirements_changed": True, "criteria_to_reassess": ["AC2", "AC3"],
               "tests_to_update": []}
    assert rev.tests_to_update(changed, parent, files) == [
        "tests/test_acceptance.py::test_b", "tests/test_more.py::test_c"]
    assert rev.tests_to_update({**changed, "requirements_changed": False}, parent, files) == []


