# tests/review_gate/test_postrun_stopped_in_research.py
# Purpose: Checks that harness.decide.postrun scopes the later stages of a run that
#   stopped in research (compare) as not applicable, so the stage-spend check does not
#   report them as missing, while stages that were reachable are still judged.
# Used by: pytest (scripts/run_tests.py collects it).
#
# The specialist stages (test design, browser acceptance, visual inspection) are part
# of this scoping, and the reason names where the run stopped.

from __future__ import annotations

from types import SimpleNamespace

from harness.decide import postrun


# Builds a synthetic audit for a run whose compare role ended in error and then
# failed. Inputs: validated adds ticket_validated and a test_design role start; built
# adds round 1 and a build. Returns: the list of event dicts, ending run_failed,
# run_end.
def _audit(*, validated: bool = False, built: bool = False) -> list[dict]:
    a = [{"event": "run_start"},
         {"event": "plan", "tickets": [{"id": "T-1", "problem": "p"}]},
         {"event": "role_started", "stage": "compare", "role": "rnd_compare"},
         {"event": "role_ended", "stage": "compare", "outcome": "error"}]
    if validated:
        a += [{"event": "ticket_validated", "ticket_id": "T-1"},
              {"event": "role_started", "stage": "test_design", "role": "test_engineer"}]
    if built:
        a += [{"event": "round_start", "round": 1}, {"event": "build", "round": 1}]
    return a + [{"event": "run_failed", "stage": None, "outcome": "error"}, {"event": "run_end"}]


CONFIG = SimpleNamespace(budget=SimpleNamespace(stage_usd={
    "compare": 1.5, "test_design": 6.0, "acceptance": 6.0, "inspection": 6.0, "build": 15.0}))
SPEND = {"usd_by_stage": {"compare": 0.0}}


# Returns the stage-spend violations for `audit` with its not-applicable stages
# excused.
def _violations(audit):
    return postrun.check_stage_spend(CONFIG, SPEND, {}, postrun.not_applicable(audit))


# Checks that every stage after compare is scoped as "the run stopped at compare",
# compare itself is still judged, no reason blames the planner, and nothing is reported.
def test_stages_after_research_are_unreached_and_said_so():
    audit = _audit()
    na = postrun.not_applicable(audit)
    for stage in ("test_design", "acceptance", "inspection", "build"):
        assert na[stage].startswith("the run stopped at compare (run_failed)"), na
    assert "compare" not in na, "research ran: it is judged on its evidence"
    assert "planner produced no ticket" not in " ".join(na.values())
    assert _violations(audit) == []


# Checks that test_design, acceptance and inspection stay violations when the ticket
# was validated and a candidate built but those stages made no call.
def test_a_stage_whose_prerequisite_happened_is_still_judged():
    # The ticket was validated and a candidate built, so test design and
    # acceptance were reachable: with no call and no skip they stay violations.
    found = {v.detail.split("'")[1] for v in _violations(_audit(validated=True, built=True))}
    assert {"test_design", "acceptance", "inspection"} <= found


# Checks that a failed app launch excuses the acceptance and inspection stages, and
# that a launch that became ready in a later round excuses nothing.
def test_a_launch_that_never_started_explains_the_browser_stage_and_one_that_did_does_not():
    base = _audit(validated=True, built=True)[:-2]
    # As the engine records it: the launch failed, and each browser check is
    # on record as the candidate's failure with its evidence.
    failed = base + [{"event": "app_readiness", "round": 1, "candidate_id": "c1", "ready": False,
                      "phase": "prepare"},
                     {"event": "specialist_checked", "stage": "acceptance", "round": 1,
                      "candidate_id": "c1", "outcome": "failed", "evidence": ["preparing failed"]},
                     {"event": "specialist_checked", "stage": "inspection", "round": 1,
                      "candidate_id": "c1", "outcome": "incomplete", "evidence": ["preparing failed"]},
                     {"event": "ticket_outcome", "status": "escalated"}, {"event": "run_end"}]
    explained = {**postrun.launch_failed_stages(failed), **postrun.not_applicable(failed)}
    found = {v.detail.split("'")[1] for v in postrun.check_stage_spend(CONFIG, SPEND, {}, explained)}
    assert "acceptance" not in found and "inspection" not in found, found
    started = base + [{"event": "app_readiness", "round": 1, "ready": False},
                      {"event": "app_readiness", "round": 2, "ready": True},
                      {"event": "ticket_outcome", "status": "escalated"}, {"event": "run_end"}]
    assert postrun.launch_failed_stages(started) == {}


# Checks that a pause at a request bound in browser acceptance scopes review and
# synthesize as unreached while acceptance and build stay judged.
def test_a_pause_in_browser_acceptance_leaves_review_unreached_not_missing():
    audit = _audit(validated=True, built=True)[:-2] + [
        {"event": "role_started", "stage": "acceptance", "role": "browser_acceptance", "round": 1},
        {"event": "budget_checkpoint", "stage": "acceptance", "round": 1},
        {"event": "ticket_outcome", "status": "escalated_request_bound"}, {"event": "run_end"}]
    na = postrun.not_applicable(audit)
    assert na.get("review", "").startswith("the run paused at an agent's request bound in its "
                                           "acceptance stage"), na
    assert "synthesize" in na and "acceptance" not in na and "build" not in na


# Checks that a stage whose check was taken up from the origin run is excused when it
# made no call, a stage with no take-up and no call is still reported, and an answered
# model call with no recorded cost in a taken-up stage is reported.
def test_a_stage_whose_work_was_taken_up_from_the_origin_ran_there():
    audit = [{"event": "resume_take_up", "kind": "check", "origin_run_id": "run-origin",
              "stage": "acceptance", "check": "browser_acceptance", "round": 1},
             {"event": "resume_take_up", "kind": "check", "origin_run_id": "run-origin",
              "stage": None, "check": "acceptance_tests"}]
    taken = postrun.taken_up_stages(audit)
    assert taken == {"acceptance": "run-origin"}
    spend = {"usd_by_stage": {"compare": 0.1, "test_design": 0.1, "build": 1.0}}
    found = {v.detail.split("'")[1] for v in postrun.check_stage_spend(
        CONFIG, spend, {}, {}, taken_up=taken)}
    assert found == {"inspection"}, found
    # An answered API call in the stage is still not excused by a take-up.
    spans = [{"kind": "model_call", "name": "model_call", "stage": "acceptance",
              "span_id": "s1", "outcome": "ok", "tokens_in": 5}]
    found = {v.detail.split("'")[1] for v in postrun.check_stage_spend(
        CONFIG, spend, {}, {}, spans, taken_up=taken)}
    assert "acceptance" in found, found
