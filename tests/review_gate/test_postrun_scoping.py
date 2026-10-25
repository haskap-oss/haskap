# tests/review_gate/test_postrun_scoping.py
# Purpose: Checks that the post-run checks (harness.decide.postrun) count the right
#   spans (tool spans are not model calls, need no grant and are not reviewers) and
#   expect the right stages: stages a run never reached (an invalid ticket, no ticket
#   from the planner, a stop before the gate, a round refused at admission) are
#   scoped as not applicable, while every reached stage is still owed.
# Used by: pytest (scripts/run_tests.py collects it).
#
# The scoping reads prerequisites in the audit rather than trusting the status, and
# fails closed: a run with no recognisable end, or still in flight, is owed everything.

from __future__ import annotations

import pytest

from harness.decide import postrun


# Returns a review model-call span with a grant and tokens; `kw` replaces fields.
def _model_span(**kw):
    base = {"stage": "review", "role": "security_reviewer", "outcome": "ok",
            "grant_id": "grant-abc", "model": "m", "tokens_in": 10,
            "tokens_out": 5}
    base.update(kw)
    return base


# Returns a review tool span as a tool call writes it: the role's stage and role, and
# no grant; `kw` replaces fields.
def _tool_span(**kw):
    base = {"stage": "review", "role": "security_reviewer", "outcome": "ok",
            "tool_name": "terminal", "tool_input": "q", "tool_output": "r",
            "grant_id": None}
    base.update(kw)
    return base


# ------------------------------------------------------- counting the right spans

# Checks that is_model_call is true for a model span and false for a tool span.
def test_a_tool_span_is_not_a_model_call():
    assert postrun.is_model_call(_model_span())
    assert not postrun.is_model_call(_tool_span())


# Checks that 78 grant-less tool spans beside one model call raise no
# span-without-grant finding.
def test_tool_spans_do_not_read_as_unattributed_calls():
    spans = [_model_span()] + [_tool_span() for _ in range(78)]
    calls = [{"status": 200, "role": "security_reviewer", "route": "/v1/messages",
              "reason": "", "grant_id": "grant-abc"}]
    found = postrun.check_proxy_calls(spans, calls)
    assert not [v for v in found if v.invariant == "span-without-grant"], found


# Checks that a model span without a grant is still reported as span-without-grant.
def test_a_model_call_without_a_grant_is_still_caught():
    spans = [_model_span(grant_id=None)]
    calls = [{"status": 200, "role": "r", "route": "/v1/messages",
              "reason": "", "grant_id": "grant-abc"}]
    found = postrun.check_proxy_calls(spans, calls)
    assert [v for v in found if v.invariant == "span-without-grant"], found


# Checks that six reviewers with 31 tool spans need only six scrub records.
def test_the_reviewer_count_excludes_tool_spans():
    spans = [_model_span() for _ in range(6)] + [_tool_span() for _ in range(31)]
    audit = [{"event": "scrub_verified", "verified": True} for _ in range(6)]
    found = postrun.check_scrub_evidence(spans=spans, audit=audit)
    assert not found, found


# Checks that helper spans in the review stage need no scrub of their own, while a
# reviewer without a scrub is still a shortfall.
def test_a_reviewer_s_helpers_are_not_counted_as_reviewers():
    reviewers = [_model_span() for _ in range(2)]
    helpers = [{**_model_span(), "role": "helper"} for _ in range(4)]
    audit = [{"event": "scrub_verified", "verified": True} for _ in range(2)]
    assert postrun.check_scrub_evidence(spans=reviewers + helpers, audit=audit) == []
    # A reviewer of its own without a scrub is still a shortfall.
    found = postrun.check_scrub_evidence(spans=reviewers + helpers, audit=audit[:1])
    assert [v for v in found if v.invariant == "scrub-not-recorded"], found


# Checks that six reviewers with one scrub record are reported as scrub-not-recorded.
def test_a_genuine_scrub_shortfall_is_still_caught():
    spans = [_model_span() for _ in range(6)] + [_tool_span() for _ in range(31)]
    audit = [{"event": "scrub_verified", "verified": True}]
    found = postrun.check_scrub_evidence(spans=spans, audit=audit)
    assert [v for v in found if v.invariant == "scrub-not-recorded"], found


# Checks that the missing-proxy-log finding counts the 12 model spans, not the tool
# spans.
def test_the_missing_proxy_log_counts_only_model_calls():
    spans = [_model_span() for _ in range(12)] + [_tool_span() for _ in range(78)]
    found = postrun.check_proxy_calls(spans, [])
    assert len(found) == 1
    assert "12 spans" in found[0].detail, found[0].detail


# Checks that a run with only tool spans needs no proxy log.
def test_a_run_of_only_tool_spans_needs_no_proxy_log():
    assert postrun.check_proxy_calls([_tool_span()], []) == []


# ------------------------------------------------------- scoping the expectations

TICKET_INVALID = [
    {"event": "run_start"},
    {"event": "ticket_rejected", "ticket": "T-1"},
    {"event": "ticket_outcome", "ticket": "T-1", "status": "ticket_invalid"},
]
GREEN = [
    {"event": "round_start", "round": 1},
    {"event": "build", "round": 1, "no_change_needed": False},
    {"event": "consensus", "round": 1},
    {"event": "gate", "round": 1, "passed": True},
    {"event": "ticket_outcome", "ticket": "T-1", "status": "ready_for_pr"},
]


# Checks that an invalid ticket scopes build, review and synthesize as not applicable
# (no unused-ceiling findings with real ceilings), while a completed run with the same
# ceilings reports all three.
def test_a_ticket_refused_at_the_gate_reached_no_round(config):
    na = postrun.not_applicable(TICKET_INVALID)
    assert "build" in na and "review" in na and "synthesize" in na
    assert "ticket_invalid" in na["build"]

    # A config with real ceilings: the fixture's `stage_usd` is empty, so the
    # loop this scoping guards had nothing to iterate and the assertion below
    # passed either way.
    cfg = config.model_copy(update={"budget": config.budget.model_copy(
        update={"stage_usd": {"build": 15.0, "review": 18.0, "synthesize": 2.0}})})
    found = postrun.check_stage_spend(cfg, {"usd_by_stage": {}}, {}, na)
    assert not [v for v in found if v.invariant == "stage-ceiling-unused"], found

    # And the same config on a completed run still reports all three.
    found = postrun.check_stage_spend(cfg, {"usd_by_stage": {}}, {},
                                      postrun.not_applicable(GREEN))
    assert len([v for v in found if v.invariant == "stage-ceiling-unused"]) == 3


# Checks that an invalid ticket's builders are not reported as never invoked.
def test_an_unreached_builder_is_not_a_missing_slot(config):
    na = postrun.not_applicable(TICKET_INVALID)
    found = postrun.check_slot_invocation(config, [], {}, na)
    assert not [v for v in found if "builder" in v.detail], found


# Checks that a run that went all the way through scopes nothing and its missing
# builder spans are reported.
def test_a_completed_run_still_expects_everything(config):
    na = postrun.not_applicable(GREEN)
    assert na == {}, na
    found = postrun.check_slot_invocation(config, [], {}, na)
    assert [v for v in found if "builder" in v.detail], (
        "a completed run with no builder spans was excused")


# Checks that once a round started, the builders are owed even if the run then ended
# early.
def test_a_round_that_started_still_expects_its_builders(config):
    audit = [
        {"event": "round_start", "round": 1},
        {"event": "ticket_outcome", "ticket": "T-1", "status": "budget_exceeded"},
    ]
    na = postrun.not_applicable(audit)
    assert "build" not in na, (
        "a round started, so the builders were reached and their absence is real")
    found = postrun.check_slot_invocation(config, [], {}, na)
    assert [v for v in found if "builder" in v.detail], found


# Checks that an audit with no recognisable outcome scopes nothing.
def test_an_unknown_status_expects_everything():
    assert postrun.not_applicable([{"event": "run_start"}]) == {}


# Checks that ready_for_pr and escalated_gate outcomes scope nothing.
@pytest.mark.parametrize("status", ["ready_for_pr", "escalated_gate"])
def test_statuses_that_completed_the_path_are_never_scoped(status):
    audit = [{"event": "ticket_outcome", "ticket": "T", "status": status}]
    assert postrun.not_applicable(audit) == {}


# Checks that format_report prints not-applicable stages, headed apart from skipped
# ones.
def test_not_applicable_stages_are_printed_not_hidden():
    report = postrun.format_report([], {}, {"build": "the run ended as 'x'"})
    assert "the run ended as 'x'" in report
    # Headed as its own kind: the same line as a skip reads otherwise.
    assert report != postrun.format_report([], {"build": "the run ended as 'x'"}, {})
    assert "build" in report


NO_TICKET = [
    {"event": "run_start"},
    {"event": "plan", "tickets": []},
    {"event": "run_end", "spend": {}},
]
IN_FLIGHT = [
    {"event": "run_start"},
    {"event": "plan", "tickets": [{"id": "T-1"}]},
    {"event": "round_start", "round": 1},
]


# Checks that a planner with no ticket scopes compare, build and review (worded apart
# from an interruption) while the planner itself is still owed its span.
def test_a_planner_that_produced_no_ticket_reached_nothing_downstream(config):
    na = postrun.not_applicable(NO_TICKET)
    assert "compare" in na and "build" in na and "review" in na
    # Said as the planner's empty-handed exit, not as an interruption.
    stopped = postrun.not_applicable([*NO_TICKET[:-1], {"event": "run_interrupted"}, NO_TICKET[-1]])
    assert na["build"] and na["build"] != stopped["build"]
    # The planner itself is not excused: planning is the one thing that did
    # happen, so its span is still required. Scoping stops at the phase that
    # was actually reached.
    assert "planner" not in na
    spans = [{"stage": "plan", "role": "planner", "outcome": "ok",
              "grant_id": "grant-a", "model": "m"}]
    assert postrun.check_slot_invocation(config, spans, {}, na) == []


# Checks that a run still in flight scopes nothing and its missing slots are reported.
def test_a_run_still_in_flight_expects_everything(config):
    assert postrun.not_applicable(IN_FLIGHT) == {}
    assert postrun.check_slot_invocation(config, [], {}, postrun.not_applicable(
        IN_FLIGHT)) != []


# Checks that a finished run that had a ticket is not scoped as ticketless.
def test_a_finished_run_that_did_reach_a_ticket_is_not_scoped_this_way():
    audit = [
        {"event": "plan", "tickets": [{"id": "T-1"}]},
        {"event": "ticket_validated", "ticket": "T-1"},
        {"event": "run_end", "spend": {}},
    ]
    assert postrun.not_applicable(audit) == {}


# Checks that no ticket scopes rnd_compare, and a completed run does not scope compare.
def test_compare_is_scoped_with_the_ticket_that_needs_it():
    na = postrun.not_applicable(NO_TICKET)
    assert "rnd_compare" in na
    assert "compare" not in postrun.not_applicable(GREEN)


# --------------------------------------------------------------------------
# The dependency check runs at the gate, not at review
# --------------------------------------------------------------------------

STOPPED_BEFORE_THE_GATE = [
    {"event": "run_start"},
    {"event": "round_start", "round": 1},
    {"event": "build", "round": 1, "no_change_needed": False},
    {"event": "consensus", "round": 1},
    {"event": "run_interrupted"},
    {"event": "ticket_outcome", "ticket": "T-1", "status": "interrupted"},
]


# Checks that a run stopped before the gate scopes dependency_check and gate but not
# review, and the unrun dependency check is not reported.
def test_a_run_that_never_reached_the_gate_is_not_owed_a_dependency_check(config):
    na = postrun.not_applicable(STOPPED_BEFORE_THE_GATE)
    assert "dependency_check" in na and "gate" in na
    assert "review" not in na, "reviewers did run; only the gate did not"

    found = postrun.check_slot_invocation(
        config, [{"stage": "review", "role": "security_reviewer"}], {}, na)
    assert not [v for v in found
                if v.invariant == "model-slot-never-invoked"
                and "dependency_check" in v.detail], found




# --------------------------------------------------------------------------
# A round stopped at its own admission never reached its builders
# --------------------------------------------------------------------------

# Builds an audit of a run paused at its spending threshold in the build stage.
# Inputs: round_admitted is the round's admission result; builder_started adds a
# builder's start; earlier_round adds an admitted round 1 before the paused round 2.
# Returns: the event list.
def _paused_at(round_admitted: bool, *, builder_started: bool = False,
               earlier_round: bool = False) -> list[dict]:
    audit = [{"event": "run_start"},
             {"event": "plan", "tickets": [{"id": "T-1"}]},
             {"event": "ticket_validated", "ticket_id": "T-1"}]
    if earlier_round:
        audit += [{"event": "round_start", "ticket_id": "T-1", "round": 1},
                  {"event": "round_admission", "round": 1, "admitted": True}]
    rnd = 2 if earlier_round else 1
    audit += [{"event": "round_start", "ticket_id": "T-1", "round": rnd},
              {"event": "round_admission", "round": rnd, "admitted": round_admitted}]
    if builder_started:
        audit += [{"event": "role_started", "stage": "build", "role": "builder",
                   "builder_id": "builder-a", "round": rnd}]
    audit += [{"event": "budget_checkpoint", "ticket_id": "T-1", "round": rnd, "stage": "build"},
              {"event": "budget_exceeded", "ticket_id": "T-1", "stage": "build", "round": rnd},
              {"event": "ticket_outcome", "ticket_id": "T-1", "status": "paused_budget"},
              {"event": "run_end", "spend": {}}]
    return audit


# Checks that a run paused because its first round was refused at admission scopes
# build, review, synthesize and gate, with no builder or reviewer slot and no unused
# build ceiling reported.
def test_a_run_paused_at_its_round_s_admission_owes_no_builder_and_no_build_spend(config):
    cfg = config.model_copy(update={"budget": config.budget.model_copy(
        update={"stage_usd": {"compare": 3.0, "build": 15.0, "review": 18.0}})})
    spans = [{"stage": "compare", "role": "rnd_compare", "outcome": "ok", "grant_id": "g",
              "model": "m"}]
    na = postrun.not_applicable(_paused_at(False))
    assert {"build", "review", "synthesize", "gate"} <= set(na), na
    assert not [v for v in postrun.check_slot_invocation(cfg, spans, {}, na)
                if "builder" in v.detail or "reviewer" in v.detail]
    found = postrun.check_stage_spend(cfg, {"usd_by_stage": {"compare": 0.8}}, {}, na,
                                      spans=spans)
    assert not [v for v in found if v.invariant == "stage-ceiling-unused"], found


# Checks that a run paused as its review began, its reviewers not admitted on what was left
# (a review-stage budget stop before any reviewer call), owes no reviewer and no review spend;
# once a reviewer call started, the review stage is judged.
@pytest.mark.parametrize("reviewer_started", [False, True])
def test_a_run_paused_as_its_review_began_owes_no_reviewer(config, reviewer_started):
    audit = _paused_at(True, builder_started=True)
    audit = [e for e in audit if e["event"] not in ("budget_checkpoint", "budget_exceeded")]
    at = next(i for i, e in enumerate(audit) if e["event"] == "ticket_outcome")
    audit[at:at] = ([{"event": "build", "round": 1, "builder_id": "builder-a"}]
                    + ([{"event": "role_started", "stage": "review", "role": "security_reviewer",
                         "round": 1}] if reviewer_started else [])
                    + [{"event": "budget_checkpoint", "ticket_id": "T-1", "round": 1, "stage": "review"},
                       {"event": "budget_exceeded", "ticket_id": "T-1", "stage": "review", "round": 1}])
    cfg = config.model_copy(update={"budget": config.budget.model_copy(
        update={"stage_usd": {"review": 18.0}})})
    na = postrun.not_applicable(audit)
    assert ("review" in na) is not reviewer_started, na
    owed = [v for v in postrun.check_slot_invocation(cfg, [], {}, na) if "reviewer" in v.detail]
    unused = postrun.check_stage_spend(cfg, {"usd_by_stage": {}}, {}, na)
    assert bool(owed) is reviewer_started and bool(unused) is reviewer_started, (owed, unused)


# Checks that a pause after a builder was dispatched, or after an earlier round ran,
# still owes the builders and the build stage's spend.
@pytest.mark.parametrize("shape", ["a_builder_was_dispatched", "an_earlier_round_ran"])
def test_a_pause_after_builders_could_start_still_owes_them(config, shape):
    audit = (_paused_at(True, builder_started=True) if shape == "a_builder_was_dispatched"
             else _paused_at(False, earlier_round=True))
    cfg = config.model_copy(update={"budget": config.budget.model_copy(
        update={"stage_usd": {"build": 15.0}})})
    na = postrun.not_applicable(audit)
    assert "build" not in na, na
    assert [v for v in postrun.check_slot_invocation(cfg, [], {}, na) if "builder" in v.detail]
    found = postrun.check_stage_spend(cfg, {"usd_by_stage": {}}, {}, na)
    assert [v.invariant for v in found] == ["stage-ceiling-unused"], found


# Checks that a revision run (Request changes, harness.record.revision), which gives its one
# approach to the first builder, is not reported for the run's other builders, while the first
# builder is still owed; a run without a revision record is owed every builder.
def test_a_revision_run_owes_only_its_first_builder(config):
    audit = [{"event": "revision_started", "revision": 2, "parent_run_id": "run-1"},
             {"event": "round_start", "round": 1},
             {"event": "ticket_outcome", "ticket": "T-1", "status": "awaiting_approval"}]
    skipped = postrun.revision_unused_builders(config, audit)
    assert set(skipped) == {"builder-b", "builder-c"}
    assert all("revision 2" in why for why in skipped.values())
    first = [{"stage": "build", "role": "builder", "builder_id": "builder-a"}]
    found = postrun.check_slot_invocation(config, first, skipped)
    assert not [v for v in found if "builder" in v.detail], found
    found = postrun.check_slot_invocation(config, [], skipped)
    owed = [v.detail for v in found if "builder" in v.detail]
    assert len(owed) == 1 and owed[0].startswith("builder 'builder-a' "), owed
    assert postrun.revision_unused_builders(config, audit[1:]) == {}
