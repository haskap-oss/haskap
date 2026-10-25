# tests/ui/test_provenance_milestones.py
# Purpose: Checks who wrote a criterion's test, and a composed loop run's milestones, as
#   the records hold them.
# Used by: pytest (scripts/run_tests.py collects it).
#
# An acceptance test is said to be the test engineer's only when the test engineer's
# tests are recorded; the task's protected files and the task's named tests are said as
# such. A completed composed run's finished loop rounds read done and its research reads
# handed on to the loop, not "interrupted" or "0 given to builders".

from __future__ import annotations

import json
from pathlib import Path
from types import SimpleNamespace

from harness.record import events, truthful
from harness.ui import completeness_view as cv
from harness.ui import story
from harness.ui.reader import Round

TASK_TEST, TE_TEST, NAMED_TEST, OWN_TEST = ("tests/test_task.py", "tests/test_te.py",
                                            "tests/test_named.py", "tests/test_own.py")


# Writes a run whose criterion AC1 has four passing tests: one in the task's protected
# files, one by the test engineer (recorded only when te), one named by the task and one
# by the builder.
# Returns: the run folder and the rows written.
def _run(tmp_path: Path, *, te: bool = True) -> tuple[Path, list[dict]]:
    run = tmp_path / "run"
    run.mkdir(parents=True, exist_ok=True)
    ev = [{"kind": "test", "test": f"{TASK_TEST}::t1", "origin": "acceptance",
           "result": "passed"},
          {"kind": "test", "test": f"{TE_TEST}::t2", "origin": "acceptance", "result": "passed"},
          {"kind": "test", "test": f"{NAMED_TEST}::t3", "origin": "acceptance",
           "result": "passed"},
          {"kind": "test", "test": f"{OWN_TEST}::t4", "origin": "candidate", "result": "passed"}]
    rows = [{"event": "plan", "tickets": [{"id": "T-1", "protected_files": [TASK_TEST,
                                                                             "rubric.yaml"]}]},
            *([{"event": "acceptance_tests", "ticket_id": "T-1", "commit": "c",
                "files": [TE_TEST], "tests": [], "untestable": [], "base_results": {}}]
              if te else []),
            {"event": "completeness", "candidate_id": "candidate-a", "round": 1, "branch": "b1",
             "criteria": [{"id": "AC1", "text": "it works", "status": "covered", "basis": "test",
                           "notes": [], "evidence": ev}],
             "criteria_source": "listed", "tests_ran": True},
            {"event": "gate", "branch": "b1", "round": 1},
            {"event": "ticket_outcome", "status": "awaiting_approval"}]
    (run / "audit.jsonl").write_text("".join(json.dumps(r) + "\n" for r in rows))
    return run, rows


# Each test's evidence line names its origin from the records, and without a test
# engineer record no test is said to be the test engineer's.
def test_each_tests_origin_is_read_from_the_records(tmp_path):
    run, _ = _run(tmp_path)
    [c] = cv.of(run)["criteria"]
    assert c["evidence"] == [
        (f"Test {TASK_TEST}::t1 passed (one of the task's protected files, in the repository "
         "before building)"),
        f"Test {TE_TEST}::t2 passed (written by the test engineer before building)",
        (f"Test {NAMED_TEST}::t3 passed (named by the task, as it was in the repository "
         "before building)"),
        f"Test {OWN_TEST}::t4 passed (written by the builder with the change)"]
    # No test engineer's tests on the record: no test is said to be its.
    run2, _ = _run(tmp_path / "b", te=False)
    [c2] = cv.of(run2)["criteria"]
    assert not any("test engineer" in line for line in c2["evidence"]), c2["evidence"]


# truthful.view_claims accepts the real origins and flags a test said to be the test
# engineer's without its record, or a protected file the task does not name.
def test_a_test_said_to_be_the_test_engineers_without_its_record_is_unbacked(tmp_path,
                                                                             monkeypatch):
    run, rows = _run(tmp_path, te=False)
    assert not [x for x in truthful.view_claims(run, rows, {}, {}) if "written by" in x]
    # Origins that call every acceptance test the test engineer's, whoever
    # wrote it, are flagged.
    monkeypatch.setattr(cv, "origins_of", lambda audit: {"test_engineer": {TASK_TEST, NAMED_TEST,
                                                                           TE_TEST},
                                                         "protected": set()})
    said = truthful.view_claims(run, rows, {}, {})
    assert sorted(x for x in said if "test engineer" in x) == [
        f"criterion AC1: says {f} was written by the test engineer; no test engineer's tests "
        "holding it are recorded" for f in (NAMED_TEST, TASK_TEST, TE_TEST)], said
    monkeypatch.setattr(cv, "origins_of", lambda audit: {"test_engineer": set(),
                                                         "protected": {NAMED_TEST}})
    said = truthful.view_claims(run, rows, {}, {})
    assert [x for x in said if "protected" in x] == [
        (f"criterion AC1: says {NAMED_TEST} is one of the task's protected files; the task "
         "does not name it")], said


# Returns a composed run's audit: three research approaches handed on to a long-horizon
# loop that built three rounds.
def _composed_audit() -> list:
    c = events.Build.model_construct
    return [events.Approaches.model_construct(ticket_id="T", approaches=["A1", "A2", "A3"],
                                              offered=[]),
            events.LoopHandoff.model_construct(ticket_id="T", outcome="handed",
                                               from_blueprint="prepare", from_phase=-1,
                                               to_blueprint="long-horizon", to_phase=0),
            events.LoopStarted.model_construct(ticket_id="T", blueprint="long-horizon",
                                               spec_sha256="", scope_sha256="", state_version=1),
            c(ticket_id="T", round=1, candidate_id="candidate-a"),
            c(ticket_id="T", round=2, candidate_id="candidate-a"),
            c(ticket_id="T", round=3, candidate_id="candidate-a")]


# Returns story.milestones for the audit and rounds, keyed by milestone id.
def _milestones(audit, rounds, *, live=False, status="awaiting_approval"):
    view = SimpleNamespace(rounds=rounds)
    return {m["id"]: m for m in story.milestones(view, audit, {}, live, status, {}, "finished")}


# A finished composed run's loop rounds are done and its research is passed and handed
# on; live, the latest round is running; a round a stopped loop never built is
# interrupted.
def test_a_composed_runs_finished_loop_rounds_are_done_and_its_research_handed_on():
    audit = _composed_audit()
    got = _milestones(audit, [Round(1), Round(2), Round(3, gate_passed=False)])
    assert [got[f"round{n}"]["state"] for n in (1, 2, 3)] == [story.DONE] * 3
    assert got["research"]["state"] == story.PASSED
    assert got["research"]["detail"] == "3 proposed, handed on as the plan of Long-horizon project"
    # Live, the latest round is still at work.
    live = _milestones(audit, [Round(1), Round(2), Round(3)], live=True)
    assert (live["round2"]["state"], live["round3"]["state"]) == (story.DONE, story.RUNNING)
    # A round a stopped loop never built is interrupted, as before.
    stopped = _milestones(audit[:-1], [Round(1), Round(2), Round(3)], status="paused_scope")
    assert (stopped["round2"]["state"], stopped["round3"]["state"]) == (story.DONE,
                                                                         story.INTERRUPTED)
