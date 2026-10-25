# tests/planning/test_selection_refused.py
# Purpose: Checks that a synthesis decision the pipeline cannot honestly act on (a merge, an
#   unapproved branch, several approvable branches) is refused and recorded, never quietly
#   turned into something else or settled by build order.
# Used by: pytest (scripts/run_tests.py collects it).
# Runs harness.pipeline.run_ticket with stand-in stages: three builders A0..A2, reviewers that
# block or never answer for chosen candidates, and a scripted decision per round. The assertions
# read the selection_refused, candidate_selected and gate entries of the audit log.

from __future__ import annotations

import asyncio
import tempfile
from pathlib import Path

from harness.models import (
    Approach,
    BuildResult,
    Diff,
    ReviewVerdict,
    SuiteResults,
    SynthesisDecision,
    Verdict,
)
from harness.pipeline import Stages, run_ticket
from harness.record.audit import AuditLog
from tests.support.reviews import GATE_PASSED, substantive


# Returns the three approaches A0, A1 and A2 the builders take.
def _approaches():
    return [Approach(id=f"A{i}", summary=f"approach {i}", tradeoffs="t") for i in range(3)]


# Builds stand-in stages for three builders A0..A2: reviewers block the approaches in blocked
# and the architecture reviewer raises for those in unanswered; decide(builds, round_no) gives
# each round's synthesis decision.
# Returns: a pipeline.Stages; seen_instructions, when given, collects (round, instructions) of
#   every build call.
def _stages(*, decide, blocked=(), unanswered=(), seen_instructions=None):

    # Stand-in builder: records the instructions, then returns a passing two-line build of approach.
    async def build(ticket, approach, round_no, instructions, chain=None):
        if seen_instructions is not None:
            seen_instructions.append((round_no, instructions))
        return BuildResult(
            builder_id=f"builder-{approach.id}", approach_id=approach.id,
            branch=f"harness/run/{approach.id}-{round_no}",
            model="anthropic/claude-sonnet-5", family="anthropic",
            diff=Diff(patch=f"p-{approach.id}", files=("src/a.py",), lines_changed=2),
            test_results=SuiteResults(passed=True, command="t", summary="ok"),
            worktree_path="/tmp/x", candidate_id=f"candidate-{approach.id}",
        )

    # Stand-in reviewer: raises a 503 for an unanswered architecture review, else blocks the
    # approaches in blocked (with reproduced evidence) and passes the rest.
    async def review(packet, spec, role, snapshot, candidate, round_no):
        approach = candidate.removeprefix("candidate-")
        if approach in unanswered and role.value == "architecture_reviewer":
            raise RuntimeError("503 high demand")
        verdict = Verdict.BLOCK if approach in blocked else Verdict.PASS
        return ReviewVerdict(
            role=role, verdict=verdict, **substantive(packet, verdict.value), model=spec.model, family="x",
            presented_sha256=packet.diff.sha256,
            evidence_outcome="reproduced" if verdict is Verdict.BLOCK else None,
        )

    # Stand-in synthesiser: returns the test's decision for these builds and this round.
    async def synthesize(ticket, builds, outcomes, round_no):
        return decide(builds, round_no)

    # Stand-in escalation: returns the reason as an escalation text.
    async def escalate(reason, context):
        return f"ESCALATION: {reason}"

    # Returns a fresh temporary directory as the snapshot for one candidate and reviewer slot.
    def snapshot_for(candidate_id, slot, *_):
        return Path(tempfile.mkdtemp(prefix=f"{candidate_id}-{slot}-"))

    return Stages(build=build, review=review, synthesize=synthesize,
                  escalate=escalate, snapshot_for=snapshot_for)


# Returns the branch of the build that took approach.
def _branch(builds, approach):
    return next(b.branch for b in builds if b.approach_id == approach)


# Runs the ticket through run_ticket with human approval, auditing under tmp_path.
# Returns: (outcome, the audit log entries).
def _run(config, ticket, stages, tmp_path):
    audit = AuditLog(tmp_path, "run-sel")
    outcome = asyncio.run(run_ticket(
        ticket=ticket, approaches=_approaches(), config=config, stages=stages,
        audit=audit, human_approved=True))
    return outcome, audit.entries()


# Returns the audit entries whose event is name.
def _of(entries, name):
    return [e for e in entries if e["event"] == name]


# ------------------------------------------------------------------- merge

# A merge is refused as merge_not_supported; with every candidate eligible the tie-break picks
# one and the gate passes it in round one, with no second round built.
def test_a_merge_with_every_candidate_eligible_is_refused_and_settled_in_round_one(config, ticket, tmp_path):
    seen: list = []

    # Round one asks for a merge of A0 and A1; any later round selects A0.
    def decide(builds, round_no):
        if round_no == 1:
            return SynthesisDecision(
                action="merge", rationale="both have something",
                selected_branches=(_branch(builds, "A0"), _branch(builds, "A1")),
                revision_instructions="take A0's code and A1's tests")
        return SynthesisDecision(action="select", rationale="fine",
                                 selected_branches=(_branch(builds, "A0"),))

    outcome, entries = _run(config, ticket, _stages(decide=decide, seen_instructions=seen),
                            tmp_path)

    [refused] = _of(entries, "selection_refused")
    assert refused["reason"] == "merge_not_supported" and refused["round"] == 1
    # Every candidate was eligible, so the refused merge does not cost a
    # round: the tie-break picks one and the gate judges it in round one.
    [picked] = _of(entries, "candidate_selected")
    assert picked["basis"] == "tie_break" and picked["round"] == 1
    assert [g["round"] for g in _of(entries, "gate")] == [1]
    assert seen == [(1, ""), (1, ""), (1, "")]
    assert outcome.status == GATE_PASSED


# With every candidate blocked, a refused merge's revision instructions reach round two's builds.
def test_a_merge_with_nothing_eligible_carries_its_plan_into_the_next_round(
        config, ticket, tmp_path):
    seen: list = []

    # Asks for a merge of A0 and A1 with revision instructions, in every round.
    def decide(builds, round_no):
        return SynthesisDecision(
            action="merge", rationale="both have something",
            selected_branches=(_branch(builds, "A0"), _branch(builds, "A1")),
            revision_instructions="take A0's code and A1's tests")

    _outcome, _entries = _run(config, ticket, _stages(
        decide=decide, seen_instructions=seen, blocked={"A0", "A1", "A2"}), tmp_path)
    assert (2, "take A0's code and A1's tests") in seen


# A merge naming an approved candidate (A1) and one whose architecture reviewer never answered
# (A0, built first) is refused, and the gate judges A1 by tie-break, not the merge's order.
def test_a_merge_decides_nothing_by_build_order(config, ticket, tmp_path):
    # Asks for a merge naming A1 before A0.
    def decide(builds, round_no):
        return SynthesisDecision(
            action="merge", rationale="r",
            selected_branches=(_branch(builds, "A1"), _branch(builds, "A0")))

    outcome, entries = _run(config, ticket, _stages(decide=decide, unanswered={"A0"}),
                            tmp_path)
    assert {e["reason"] for e in _of(entries, "selection_refused")} == {
        "merge_not_supported"}
    # A1 and A2 are eligible and equal in size: the candidate id decides,
    # never the order the merge named them in.
    [gate] = _of(entries, "gate")
    assert gate["branch"] == "harness/run/A1-1"
    assert outcome.status == GATE_PASSED


# --------------------------------------------------------------- selection

# A selection of A0 (reviewer unanswered) and A1 refuses A0 as not_approved, naming the missing
# reviewer, and the gate passes A1.
def test_a_selection_keeps_its_approvable_branch_and_drops_the_other(
        config, ticket, tmp_path):
    # Selects A0 and A1.
    def decide(builds, round_no):
        return SynthesisDecision(
            action="select", rationale="r",
            selected_branches=(_branch(builds, "A0"), _branch(builds, "A1")))

    outcome, entries = _run(config, ticket, _stages(decide=decide, unanswered={"A0"}),
                            tmp_path)

    [refused] = _of(entries, "selection_refused")
    assert refused["reason"] == "not_approved"
    assert refused["branches"] == ["harness/run/A0-1"]
    assert "architecture_reviewer" in refused["detail"], "names the reviewer that did not answer"
    [gate] = _of(entries, "gate")
    assert gate["branch"] == "harness/run/A1-1"
    assert outcome.status == GATE_PASSED


# Selecting a blocked A2 is refused as not_approved and the gate passes eligible A0 instead.
def test_a_selection_of_a_blocked_branch_goes_to_the_eligible_ones(config, ticket, tmp_path):
    # Selects A2.
    def decide(builds, round_no):
        return SynthesisDecision(action="select", rationale="r",
                                 selected_branches=(_branch(builds, "A2"),))

    outcome, entries = _run(config, ticket, _stages(decide=decide, blocked={"A2"}),
                            tmp_path)
    assert [e["reason"] for e in _of(entries, "selection_refused")] == ["not_approved"]
    [gate] = _of(entries, "gate")
    assert gate["branch"] == "harness/run/A0-1" and outcome.status == GATE_PASSED


# With every candidate blocked, the selection is refused in every round up to max_rounds, no gate
# runs, and the run ends escalated_round_cap.
def test_a_selection_with_nothing_approvable_revises_then_escalates_at_the_cap(
        config, ticket, tmp_path):
    # Selects A2.
    def decide(builds, round_no):
        return SynthesisDecision(action="select", rationale="r",
                                 selected_branches=(_branch(builds, "A2"),))

    outcome, entries = _run(config, ticket, _stages(decide=decide, blocked={"A0", "A1", "A2"}),
                            tmp_path)
    assert not _of(entries, "gate")
    assert [e["round"] for e in _of(entries, "selection_refused")] == list(
        range(1, config.max_rounds + 1))
    assert outcome.status == "escalated_round_cap"


# Selecting two approvable branches is refused as several_branches; the stable tie-break picks
# candidate-A0 and the gate judges it in round one.
def test_two_approvable_branches_are_not_chosen_between_by_build_order(
        config, ticket, tmp_path):
    # Round one selects A0 and A1; any later round selects A1.
    def decide(builds, round_no):
        if round_no == 1:
            return SynthesisDecision(
                action="select", rationale="r",
                selected_branches=(_branch(builds, "A0"), _branch(builds, "A1")))
        return SynthesisDecision(action="select", rationale="r",
                                 selected_branches=(_branch(builds, "A1"),))

    outcome, entries = _run(config, ticket, _stages(decide=decide), tmp_path)
    [refused] = _of(entries, "selection_refused")
    assert refused["reason"] == "several_branches" and refused["round"] == 1
    # Not build order and not another round: the stable tie-break.
    [picked] = _of(entries, "candidate_selected")
    assert picked["basis"] == "tie_break" and picked["candidate_id"] == "candidate-A0"
    assert [g["round"] for g in _of(entries, "gate")] == [1]
    assert outcome.status == GATE_PASSED


