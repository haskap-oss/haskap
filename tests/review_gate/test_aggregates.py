# tests/review_gate/test_aggregates.py
# Purpose: Checks harness.record.aggregates.compute: the test-verified pass rate, the
#   correlated-failure rate, abstentions, block and unsubstantiated-block rates and
#   reviewer warnings, cost and token attribution, escalation rate and rounds, and the
#   refusal of records this version did not write.
# Used by: pytest (scripts/run_tests.py collects it); its helpers _rerun and _verdict
#   are imported by tests/execution/test_claims_task_identity.py.
#
# Every audit record is built through the event classes the pipeline writes with, so a
# field no writer produces (such as a hand-written failing_tests) cannot appear here.

from __future__ import annotations

from harness.models import EvidenceRecord, Role
from harness.record import events
from harness.record.aggregates import compute


# Returns a Build audit record for `model` in run `run`, with tests passed or not,
# efficacy verified or unverified, and `failing` as its failing test ids.
def _build(model, *, run="r1", ticket="T-1", rnd=1, tests=True, efficacy=True,
           failing=(), candidate="candidate-a"):
    return events.Build(
        ticket_id=ticket, round=rnd, branch=f"br-{model}", candidate_id=candidate,
        builder_id=f"builder-{model}", model=model, family="f", approach="A1",
        files=["a.py"], lines_changed=1, diff_sha256="0" * 64,
        tests_passed=tests, failing_tests=list(failing), flaky_suspected=False,
        changed_tests=[],
        base_ref="HEAD", base_is_root=False, secret_findings=[],
        dependency_changes=[],
        efficacy_outcome="verified" if efficacy else "unverified",
        efficacy_detail="", efficacy_already_failing=[],
        unrelated_observations=[], injection_attempt_reported=False,
    ).to_record(run)


# Returns a BuildAbstained audit record for `model` (the builder found the issue
# already fixed).
def _abstained(model, *, run="r1"):
    return events.BuildAbstained(
        ticket_id="T-1", round=1, branch=f"br-{model}", candidate_id="candidate-a",
        builder_id=f"builder-{model}", model=model, family="f", approach="A1",
        abstain_reason="already fixed", unrelated_observations=[],
        injection_attempt_reported=False,
    ).to_record(run)



# Returns a Verdict audit record by reviewer `model` on `candidate`; a block carries
# an evidence record.
def _verdict(model, verdict="pass", reasoning="because", *, candidate="candidate-a",
             role=Role.SECURITY_REVIEWER, rnd=1):
    return events.Verdict(
        ticket_id="T-1", round=rnd, branch="br", candidate_id=candidate, role=role,
        verdict=verdict, model=model, family="f", reasoning=reasoning, checked=[],
        evidence=(EvidenceRecord(claim="c", test_path="t", command="x", observed="o")
                  if verdict == "block" else None),
        span_id="s", diff_sha256="0" * 64, presented_sha256="0" * 64,
        injection_attempt_detected=False, partial_set=False, exposure=None,
        test_changes=[], test_changes_missing=[], test_changes_unexplained=[],
        test_changes_lost=[],
    ).to_record("r1")


# Returns an EvidenceRerun audit record for `candidate` whose witness reproduced
# (exit 1) or passed (exit 0).
def _rerun(*, candidate, reproduced, role=Role.SECURITY_REVIEWER, rnd=1):
    return events.EvidenceRerun(
        ticket_id="T-1", round=rnd, candidate_id=candidate, role=role, ran=True,
        witness_ran=True, outcome="reproduced" if reproduced else "witness_passed",
        exit_code=1 if reproduced else 0, detail="d",
        witness_cases=1, witness_passed=0 if reproduced else 1,
        witness_failed=1 if reproduced else 0, witness_errored=0,
        witness_skipped=0, other_failed=0, other_errored=0,
        attributed_without_file=0, repairs=[],
    ).to_record("r1")


# Checks that only a build with passing tests and verified efficacy counts as a
# verified pass (1 of 2).
def test_submitting_a_diff_is_not_a_verified_pass():
    audit = [
        _build("m1", tests=True, efficacy=True),
        _build("m1", tests=True, efficacy=False),
    ]
    agg = compute(spans=[], audit=audit)
    stat = agg.verified_pass_rate["m1"]
    assert stat.numerator == 1 and stat.denominator == 2
    assert stat.rate == 0.5


# Checks that an abstention is left out of the verified-pass denominator and counted
# in the no-change-needed rate.
def test_abstention_is_not_counted_as_a_failure():
    audit = [_abstained("m1"), _build("m1", tests=True, efficacy=True)]
    agg = compute(spans=[], audit=audit)
    assert agg.verified_pass_rate["m1"].denominator == 1
    assert agg.no_change_needed_rate["m1"].numerator == 1
    assert agg.no_change_needed_rate["m1"].denominator == 2


# Checks that three builders failing the same test make one correlated round.
def test_correlated_failure_detected_when_all_builders_fail_alike():
    audit = [
        _build("m1", tests=False, failing=["test_pagination"]),
        _build("m2", tests=False, failing=["test_pagination"]),
        _build("m3", tests=False, failing=["test_pagination"]),
    ]
    agg = compute(spans=[], audit=audit)
    assert agg.correlated_failure_rate.numerator == 1
    assert agg.correlated_failure_rate.denominator == 1


# Checks that three builders failing different tests are not correlated.
def test_differing_failures_are_not_correlated():
    audit = [
        _build("m1", tests=False, failing=["test_a"]),
        _build("m2", tests=False, failing=["test_b"]),
        _build("m3", tests=False, failing=["test_c"]),
    ]
    agg = compute(spans=[], audit=audit)
    assert agg.correlated_failure_rate.numerator == 0
    assert agg.correlated_failure_rate.denominator == 1


# Checks that a failure naming no test (such as a timeout) does not correlate with a
# named test failure.
def test_failures_that_name_nothing_do_not_correlate_with_named_ones():
    audit = [
        _build("m1", tests=False, failing=[]),
        _build("m2", tests=False, failing=["test_a"]),
    ]
    agg = compute(spans=[], audit=audit)
    assert agg.correlated_failure_rate.denominator == 1
    assert agg.correlated_failure_rate.numerator == 0


# Checks that builds from different runs are not grouped into one round.
def test_rounds_in_different_runs_are_not_one_round():
    audit = [
        _build("m1", run="r1", tests=False, failing=["test_a"]),
        _build("m2", run="r2", tests=False, failing=["test_a"]),
    ]
    agg = compute(spans=[], audit=audit)
    assert agg.correlated_failure_rate.denominator == 0


# Checks that a round in which every build passed is not a failed round.
def test_successful_rounds_are_not_counted_as_failed():
    audit = [_build("m1"), _build("m2"), _build("m3")]
    agg = compute(spans=[], audit=audit)
    assert agg.correlated_failure_rate.denominator == 0


# Checks that whether a block reproduced is joined from evidence_rerun by candidate,
# giving the reviewer's block rate and unsubstantiated-block rate.
def test_unsubstantiated_blocks_are_tracked_per_reviewer():
    audit = [
        _verdict("rev1", "block", candidate="candidate-a"),
        _rerun(candidate="candidate-a", reproduced=True),
        _verdict("rev1", "block", candidate="candidate-b"),
        _rerun(candidate="candidate-b", reproduced=False),
        _verdict("rev1", "pass", candidate="candidate-c"),
    ]
    agg = compute(spans=[], audit=audit)
    assert agg.block_rate["rev1"].numerator == 2
    assert agg.unsubstantiated_block_rate["rev1"].numerator == 1
    assert agg.unsubstantiated_block_rate["rev1"].denominator == 2


# Checks that a reviewer who passed 12 of 12 times is named in a warning.
def test_rubber_stamping_reviewer_is_flagged():
    audit = [_verdict("lazy", "pass") for _ in range(12)]
    agg = compute(spans=[], audit=audit)
    assert [w for w in agg.warnings() if "lazy" in w], agg.warnings()


# Checks that a reviewer who blocked 12 of 12 times gets a warning, and not the same
# warning as one who passed everything.
def test_reviewer_that_blocks_everything_is_also_flagged():
    audit = [_verdict("paranoid", "block") for _ in range(12)]
    agg = compute(spans=[], audit=audit)
    [blocks] = [w for w in agg.warnings() if "paranoid" in w]
    # Flagged as the other direction: not the warning a reviewer passing everything gets.
    passes = compute(spans=[], audit=[_verdict("paranoid", "pass") for _ in range(12)])
    assert [blocks] != [w for w in passes.warnings() if "paranoid" in w]


# Checks that span cost is summed by run and by stage and tokens by model.
def test_cost_is_attributed_by_run_stage_and_model():
    spans = [
        {"run_id": "r1", "stage": "build", "model": "m1", "cost_usd": 0.10,
         "tokens_in": 100, "tokens_out": 50},
        {"run_id": "r1", "stage": "review", "model": "m2", "cost_usd": 0.02,
         "tokens_in": 10, "tokens_out": 5},
    ]
    agg = compute(spans=spans, audit=[])
    assert round(agg.cost_by_run["r1"], 4) == 0.12
    assert agg.cost_by_stage["build"] == 0.10
    assert agg.tokens_by_model["m1"] == 150


# Checks the escalation rate (1 of 2 tickets) and the rounds used per ticket.
def test_escalation_rate_and_rounds():
    audit = [
        events.TicketOutcome(ticket_id="T-1", status="ready_for_pr",
                             rounds_used=1).to_record("r1"),
        events.TicketOutcome(ticket_id="T-2", status="escalated_round_cap",
                             rounds_used=3).to_record("r1"),
    ]
    agg = compute(spans=[], audit=audit)
    assert agg.escalation_rate.numerator == 1
    assert agg.escalation_rate.denominator == 2
    assert sorted(agg.rounds_used) == [1, 3]


# Checks that a build record in a shape this version does not write raises
# UnreadableEvent instead of being aggregated into zeros.
def test_a_record_this_version_did_not_write_is_refused():
    import pytest

    with pytest.raises(events.UnreadableEvent):
        compute(spans=[], audit=[{"event": "build", "ticket": "T-1",
                                  "failing_tests": ["x"]}])
