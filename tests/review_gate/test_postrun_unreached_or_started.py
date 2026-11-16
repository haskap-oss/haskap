# tests/review_gate/test_postrun_unreached_or_started.py
# Purpose: Checks what post-run integrity (harness.decide.postrun) says about stages a
#   run did not finish, and that the troubleshooting page never shows a sound record
#   of a run that did not pass as "Passed".
# Used by: pytest (scripts/run_tests.py collects it).
#
# A stage the run never reached is excused and said so; a stage where an agent's call
# began is judged on its evidence. A launch failure excuses an empty browser stage only
# when no browser agent of that stage started and each candidate whose application did
# not start has its browser check recorded as failed or incomplete, with evidence.

from __future__ import annotations

import json
from types import SimpleNamespace

import pytest

from harness.decide import postrun
from harness.ui import run_troubleshooting as ts

CONFIG = SimpleNamespace(budget=SimpleNamespace(stage_usd={
    "compare": 1.5, "test_design": 6.0, "acceptance": 6.0, "inspection": 6.0, "build": 15.0}))
SPEND = {"usd_by_stage": {"compare": 0.0}}


# Builds an audit for a run whose compare role errored and then failed, with `extra`
# events inserted before run_failed. Returns: the event list.
def _stopped_in_research(*extra) -> list[dict]:
    return [{"event": "run_start"}, {"event": "plan", "tickets": [{"id": "T-1"}]},
            {"event": "role_started", "stage": "compare", "role": "rnd_compare"},
            {"event": "plan_call", "stage": "compare", "role": "rnd_compare", "outcome": "error"},
            {"event": "role_ended", "stage": "compare", "outcome": "error"}, *extra,
            {"event": "run_failed", "stage": None, "outcome": "error",
             "detail": "R&D compare returned no structured result"},
            {"event": "run_end"}]


# Returns the stages check_stage_spend reports for `audit` after launch-failed and
# not-applicable stages are excused.
def _unexcused(audit) -> set[str]:
    explained = {**postrun.launch_failed_stages(audit), **postrun.not_applicable(audit)}
    return {v.detail.split("'")[1] for v in postrun.check_stage_spend(CONFIG, SPEND, {}, explained)}


# Checks that every stage after compare is scoped as "the run stopped at compare",
# compare is still judged, and nothing is reported.
def test_a_run_stopped_in_research_has_its_later_stages_unreached_and_said_so():
    audit = _stopped_in_research()
    na = postrun.not_applicable(audit)
    for stage in ("test_design", "acceptance", "inspection", "build", "review"):
        assert na[stage].startswith("the run stopped at compare (run_failed)"), na[stage]
    assert "compare" not in na
    assert _unexcused(audit) == set()


# Checks that an acceptance stage whose agent started is judged (and reported for
# having no call) even though the record has no build.
def test_a_stage_that_started_is_judged_even_without_its_usual_prerequisite():
    # A browser agent started (on the base, say) and the run then failed: the
    # record has no build, but the stage was reached.
    audit = _stopped_in_research({"event": "role_started", "stage": "acceptance",
                                  "role": "browser_acceptance"})
    assert "acceptance" not in postrun.not_applicable(audit)
    assert "acceptance" in _unexcused(audit), "no call and no skip: said, not excused"
    assert {"test_design", "inspection", "build"}.isdisjoint(_unexcused(audit))


# Checks that in a paused run a started review stage is judged and synthesize, never
# started, is scoped as unreached.
def test_a_paused_run_judges_a_later_stage_that_had_started():
    audit = [{"event": "run_start"}, {"event": "plan", "tickets": [{"id": "T-1"}]},
             {"event": "ticket_validated"}, {"event": "round_start", "round": 1},
             {"event": "role_started", "stage": "build", "round": 1},
             {"event": "build", "round": 1},
             {"event": "role_started", "stage": "review", "round": 1},
             {"event": "budget_checkpoint", "stage": "build"},
             {"event": "ticket_outcome", "status": "paused_limit"}, {"event": "run_end"}]
    na = postrun.not_applicable(audit)
    assert "review" not in na and "synthesize" in na


# Builds an audit in which candidate c1's application failed to launch in round 1.
# Inputs: checks are extra specialist_checked events; started names stages whose role
# started. Returns: the event list.
def _launch_failed(*checks, started=()) -> list[dict]:
    base = [{"event": "run_start"}, {"event": "plan", "tickets": [{"id": "T-1"}]},
            {"event": "ticket_validated"}, {"event": "role_started", "stage": "test_design"},
            {"event": "round_start", "round": 1}, {"event": "role_started", "stage": "build"},
            {"event": "build", "round": 1, "candidate_id": "c1"},
            {"event": "app_readiness", "round": 1, "candidate_id": "c1", "ready": False,
             "phase": "launch"}]
    return [*base, *({"event": "role_started", "stage": s} for s in started), *checks,
            {"event": "ticket_outcome", "status": "escalated"}, {"event": "run_end"}]


# Returns a specialist_checked event for c1 in round 1 with `outcome` and `evidence`.
def _checked(stage, outcome, evidence=("its launch is missing",)) -> dict:
    return {"event": "specialist_checked", "stage": stage, "round": 1, "candidate_id": "c1",
            "outcome": outcome, "evidence": list(evidence)}


# Checks that a launch failure with the candidate's acceptance check recorded as failed
# and its inspection as incomplete, each with evidence, explains both stages.
def test_a_launch_failure_on_record_with_its_evidence_explains_the_browser_stages():
    audit = _launch_failed(_checked("acceptance", "failed"), _checked("inspection", "incomplete"))
    assert set(postrun.launch_failed_stages(audit)) == {"acceptance", "inspection"}


# Checks that the launch failure does not explain acceptance when the check is missing,
# recorded as passed, has no evidence, or a browser agent of the stage started.
@pytest.mark.parametrize("case", ["no_record", "recorded_as_passed", "no_evidence", "agent_started"])
def test_a_launch_failure_without_its_candidate_failure_on_record_explains_nothing(case):
    checks = {"no_record": [],
              "recorded_as_passed": [_checked("acceptance", "passed")],
              "no_evidence": [_checked("acceptance", "failed", evidence=())],
              "agent_started": [_checked("acceptance", "failed")]}[case]
    audit = _launch_failed(*checks, started=("acceptance",) if case == "agent_started" else ())
    assert "acceptance" not in postrun.launch_failed_stages(audit)


# Checks that runners._launch_failure turns a launch problem into a failed result whose
# evidence names the problem.
def test_the_engine_records_a_launch_failure_as_the_candidate_s_failure_with_evidence():
    from harness.specialists import runners

    r = runners._launch_failure(runners.SpecialistResult(
        stage="acceptance", role="browser_acceptance", profile="p", candidate_id="c1",
        revision="r", outcome="failed", authority="blocking", summary=""),
        {"phase": "launch", "problems": ["no start command for service web"]})
    assert r.outcome == "failed" and r.evidence and "no start command" in " ".join(r.evidence)


# ------------------------------------------------------------------ how it is shown

# Writes an audit with a postrun_result of `recorded` and returns the troubleshooting
# page's validation entry for a run with `status`.
def _validation(tmp_path, status: str, recorded: str = "passed") -> dict:
    (tmp_path / "audit.jsonl").write_text("".join(json.dumps(e) + "\n" for e in [
        {"ts": "2026-10-12T00:00:00Z", "event": "run_start"},
        {"ts": "2026-10-12T00:01:00Z", "event": "postrun_result", "state": recorded,
         "failed": [], "missing": []}]))
    audit = ts.Audit(ts.Files(tmp_path).lines("audit.jsonl"))
    return ts.validation_of(audit, integrity={"state": "passed"}, schema=7, current=7,
                            status=status, running=False, damaged=[],
                            head_ok=True)


# Checks that a sound record of a failed, interrupted, paused, escalated or unknown-
# status run is labelled sound, not Passed, and says the task has not passed.
@pytest.mark.parametrize("status", ["run_failed", "interrupted", "paused_limit", "escalated", ""])
def test_a_sound_record_of_a_run_that_did_not_pass_is_not_shown_as_passed(tmp_path, status):
    v = _validation(tmp_path, status)
    assert v["state"] == "sound" and v["label"] != "Passed"
    assert "the task has not passed" in v["reason"]


# Checks that a sound record of a run awaiting approval is shown as passed.
def test_a_sound_record_of_a_run_whose_code_passed_is_a_pass(tmp_path):
    assert _validation(tmp_path, "awaiting_approval")["state"] == "passed"
