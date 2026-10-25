# tests/planning/test_decision_policy.py
# Purpose: Checks that one decision policy is applied identically by every layer that judges
#   reviewer verdicts.
# Used by: pytest (scripts/run_tests.py collects it).
# Three places read a candidate's reviewer verdicts and answer "can this be approved":
# resolve_consensus (which writes the consensus event and feeds the synthesiser),
# _refuse_unactionable_selection (which turns a select of a refused branch into a revise, by the
# rule consensus_met applies) and gate.evaluate (the final word). The policy is DECISION_POLICY:
# every cast block holds, whatever the evidence outcome. These tests hold all three layers to that
# answer for every evidence state a block can be in (not yet re-run, reproduced, witness passed,
# inconclusive, no evidence at all), so that a policy change happens in one place and the layers
# move together. They also cover passes that cannot approve: incomplete (a changed test left
# unanalysed, equivalence claimed without saying where, no reasoning) and inconsistent (the
# pass's own analysis says protection was lost).

from __future__ import annotations

import asyncio
import tempfile
from pathlib import Path
from types import SimpleNamespace

import pytest

from harness.decide.gate import (
    DECISION_POLICY,
    cast_blocks,
    consensus_met,
    evaluate,
    resolve_consensus,
    reviewer_findings,
)
from harness.models import (
    Approach,
    BuildResult,
    Diff,
    EvidenceRecord,
    ReviewVerdict,
    Role,
    SuiteResults,
    SynthesisDecision,
    Verdict,
)
from harness.pipeline import Stages, _consensus_event, run_ticket
from harness.record.audit import AuditLog
from tests.support.reviews import substantive

# Every state a block's evidence can be in when the layers look at it.
EVIDENCE_STATES = [
    pytest.param(None, True, id="not-yet-rerun"),
    pytest.param("reproduced", True, id="reproduced"),
    pytest.param("witness_passed", True, id="witness-passed"),
    pytest.param("inconclusive", True, id="inconclusive"),
    pytest.param("inconclusive", False, id="no-evidence-record"),
]


# Returns: A ReviewVerdict for role (substantive reasoning when a packet is given); a block gets
#   the given evidence outcome and, with with_evidence, an evidence record.
def _verdict(role, verdict, *, outcome=None, with_evidence=True, sha="0" * 64, packet=None):
    return ReviewVerdict(
        role=role, verdict=verdict,
        **(substantive(packet, verdict.value) if packet is not None else {"reasoning": "r"}),
        model="openai/gpt-5.6-terra", family="openai", diff_sha256=sha,
        evidence_outcome=outcome if verdict is Verdict.BLOCK else None,
        rerun_detail="d" if outcome else "",
        evidence=(EvidenceRecord(claim="c", test_path="t.py", command="pytest t.py",
                                 observed="o", test_source="s")
                  if verdict is Verdict.BLOCK and with_evidence else None),
    )


# Returns: The gate settings from config/pipeline.yaml (read relative to the working directory).
def _gate_config():
    from harness.config import load_config

    return load_config(Path("config/pipeline.yaml")).gate


# --------------------------------------------------------------------------
# The three layers agree, state by state
# --------------------------------------------------------------------------

# A cast block refuses at the consensus, the selection-refusal rule and the gate, whatever its
# evidence state, and all three layers give the same answer.
@pytest.mark.parametrize(("outcome", "with_evidence"), EVIDENCE_STATES)
def test_a_cast_block_refuses_at_every_layer_whatever_its_evidence(outcome, with_evidence):
    block = _verdict(Role.ARCHITECTURE_REVIEWER, Verdict.BLOCK,
                     outcome=outcome, with_evidence=with_evidence)
    passing = _verdict(Role.SECURITY_REVIEWER, Verdict.PASS)
    consensus = resolve_consensus(branch="b", verdicts=[passing, block])

    # Layer 1: the consensus the synthesiser reads and the event records.
    assert consensus.approved is False
    assert consensus.blocking_roles == (Role.ARCHITECTURE_REVIEWER,)
    assert consensus.blocks_cast == 1

    # Layer 2: the rule the selection refusal applies.
    met, _ = consensus_met(consensus)
    assert met is False
    refused = [f for f in reviewer_findings(consensus) if not f.passed]
    assert [f.check for f in refused] == ["reviewer_consensus"]

    # Layer 3: the gate. The verdicts must be about the diff being gated, or
    # `verdict_freshness` refuses for a reason that has nothing to do with the
    # policy under test.
    diff = Diff(patch="p", files=("src/a.py",), lines_changed=1)
    consensus = resolve_consensus(branch="b", verdicts=[
        v.model_copy(update={"diff_sha256": diff.sha256}) for v in (passing, block)])
    result = evaluate(
        diff=diff, outcome=consensus,
        check_results={"tests": True, "secrets_scan": True,
                       "dependency_scan": True, "efficacy": True},
        human_approved=True, config=_gate_config(),
    )
    assert result.passed is False
    assert "reviewer_consensus" in [f.check for f in result.failures]

    # And all three said the same thing.
    assert consensus.approved == met == result.passed


# The consensus event names the policy, lists every cast block as blocking with its evidence
# outcome beside it, says not approved, and has no discarded field.
@pytest.mark.parametrize(("outcome", "with_evidence"), EVIDENCE_STATES)
def test_the_consensus_event_describes_the_decision_it_records(outcome, with_evidence):
    block = _verdict(Role.SECURITY_REVIEWER, Verdict.BLOCK,
                     outcome=outcome, with_evidence=with_evidence)
    consensus = resolve_consensus(branch="b", verdicts=[
        block, _verdict(Role.ARCHITECTURE_REVIEWER, Verdict.PASS)])
    event = _consensus_event(
        SimpleNamespace(id="T-1"), 1,
        SimpleNamespace(branch="b", candidate_id="candidate-a"), consensus)
    assert event.policy == DECISION_POLICY
    assert event.approved is False
    assert event.blocking == [Role.SECURITY_REVIEWER]
    assert [(b.role, b.outcome) for b in event.blocks] == [
        (Role.SECURITY_REVIEWER, outcome)]
    assert not hasattr(event, "discarded")


# cast_blocks is the one list both consensus functions read; neither reads a block's evidence
# outcome, which is the policy, not an omission.
def test_cast_blocks_is_the_single_definition():
    states = [None, "reproduced", "witness_passed", "inconclusive"]
    verdicts = [_verdict(Role.SECURITY_REVIEWER, Verdict.BLOCK, outcome=s)
                for s in states]
    assert len(cast_blocks(verdicts)) == 4
    consensus = resolve_consensus(branch="b", verdicts=verdicts)
    assert set(consensus.blocking_roles) == {Role.SECURITY_REVIEWER}
    assert len(consensus.block_evidence) == 4
    assert [b.outcome for b in consensus.block_evidence] == states
    assert consensus.blocks_reproduced == 1


# A pass-only set is approved at every layer, so the agreement above cannot come from layers that
# refuse everything.
def test_a_pass_only_set_is_approved_at_every_layer():
    consensus = resolve_consensus(branch="b", verdicts=[
        _verdict(Role.SECURITY_REVIEWER, Verdict.PASS),
        _verdict(Role.ARCHITECTURE_REVIEWER, Verdict.PASS)])
    assert consensus.approved is True
    met, _ = consensus_met(consensus)
    assert met is True
    diff = Diff(patch="p", files=("src/a.py",), lines_changed=1)
    consensus = resolve_consensus(branch="b", verdicts=[
        v.model_copy(update={"diff_sha256": diff.sha256}) for v in consensus.verdicts])
    result = evaluate(
        diff=diff, outcome=consensus,
        check_results={"tests": True, "secrets_scan": True,
                       "dependency_scan": True, "efficacy": True},
        human_approved=True, config=_gate_config(),
    )
    assert result.passed is True


# A missing reviewer refuses with both the coverage and the consensus findings failing.
def test_a_missing_reviewer_refuses_at_every_layer():
    consensus = resolve_consensus(
        branch="b", verdicts=[_verdict(Role.SECURITY_REVIEWER, Verdict.PASS)],
        expected=2, missing_roles=[Role.ARCHITECTURE_REVIEWER])
    assert consensus.approved is False
    assert consensus_met(consensus)[0] is False
    failing = [f.check for f in reviewer_findings(consensus) if not f.passed]
    assert failing == ["reviewer_coverage", "reviewer_consensus"]


# --------------------------------------------------------------------------
# End to end: a witness-passed block is not an approval
# --------------------------------------------------------------------------

# Builds scripted stages: one builder; the architecture reviewer blocks with the given evidence
# outcome; the synthesiser takes each decision in turn.
# Returns: The Stages and a list recording, per synthesis, whether the outcome was approved.
def _stages(*, outcome: str, decisions: list[str]):

    # Returns a fixed passing build for the round.
    async def build(ticket, approach, round_no, instructions, chain=None):
        return BuildResult(
            builder_id="builder-A0", approach_id=approach.id,
            branch=f"harness/run/A0-{round_no}",
            model="anthropic/claude-sonnet-5", family="anthropic",
            diff=Diff(patch="p", files=("src/paginate.py",), lines_changed=2),
            test_results=SuiteResults(passed=True, command="t", summary="ok"),
            worktree_path="/tmp/x", candidate_id="candidate-A0",
        )

    # Blocks as the architecture reviewer, passes otherwise, on the presented diff.
    async def review(packet, spec, role, snapshot, candidate, round_no):
        verdict = Verdict.BLOCK if role is Role.ARCHITECTURE_REVIEWER else Verdict.PASS
        return _verdict(role, verdict, sha=packet.diff.sha256, packet=packet).model_copy(
            update={"presented_sha256": packet.diff.sha256})

    # Returns the scripted evidence outcome for every block.
    def verify(verdict, round_no):
        return outcome, f"scripted: {outcome}"

    seen: list[str] = []

    # Records whether the outcome was approved and returns the round's scripted decision.
    async def synthesize(ticket, builds, outcomes, round_no):
        seen.append("approved" if outcomes[0].approved else "refused")
        action = decisions[min(round_no - 1, len(decisions) - 1)]
        if action == "select":
            return SynthesisDecision(action="select", rationale="r",
                                     selected_branches=(builds[0].branch,))
        return SynthesisDecision(action="revise", rationale="r",
                                 revision_instructions="try again")

    # Returns the escalation reason unchanged.
    async def escalate(reason, context):
        return reason

    # Returns a fresh temporary directory as the review snapshot.
    def snapshot_for(candidate, role, round_no):
        return Path(tempfile.mkdtemp())

    return Stages(build=build, review=review, synthesize=synthesize,
                  escalate=escalate, snapshot_for=snapshot_for,
                  verify_evidence=verify), seen


# A branch whose only block did not reproduce (or did) is refused when the synthesiser selects
# it: the synthesiser is told refused, selection_refused is recorded, the run never ends ready_for_pr.
@pytest.mark.parametrize("outcome", ["witness_passed", "inconclusive", "reproduced"])
def test_a_block_that_did_not_reproduce_never_reaches_ready_for_pr(outcome, config, ticket, tmp_path):
    config = config.model_copy(update={"max_rounds": 2})
    stages, seen = _stages(outcome=outcome, decisions=["select", "select"])
    audit = AuditLog(tmp_path, "run-policy")
    out = asyncio.run(run_ticket(
        ticket=ticket, approaches=[Approach(id="A0", summary="s", tradeoffs="t")],
        config=config, stages=stages, audit=audit, human_approved=True,
    ))
    assert out.status != "ready_for_pr"
    assert seen and all(s == "refused" for s in seen), (
        "the synthesiser must be told the branch is refused; it used to be "
        f"told approved for a witness-passed block: {seen}")
    kinds = [e["event"] for e in audit.entries()]
    assert "selection_refused" in kinds
    consensus = [e for e in audit.entries() if e["event"] == "consensus"]
    assert consensus and all(c["approved"] is False for c in consensus)
    assert all(c["policy"] == DECISION_POLICY for c in consensus)
    assert all(c["blocks"][0]["outcome"] == outcome for c in consensus)


# --------------------------------------------------------------------------
# A pass that did not analyse every changed existing test is not an approval
# --------------------------------------------------------------------------

# Returns: A pass that left the given changed tests unanalysed (test_changes_missing).
def _incomplete_pass(role, missing=("tests/test_stats.py::test_median_odd_length",)):
    return _verdict(role, Verdict.PASS).model_copy(
        update={"test_changes_missing": tuple(missing)})


# A pass that leaves a changed existing test unanalysed behaves like a reviewer that did not
# answer: it cannot approve at any layer, and it does not block.
def test_an_incomplete_pass_refuses_at_every_layer_without_blocking():
    diff = Diff(patch="p", files=("src/a.py",), lines_changed=1)
    verdicts = [
        _verdict(Role.SECURITY_REVIEWER, Verdict.PASS, sha=diff.sha256),
        _incomplete_pass(Role.ARCHITECTURE_REVIEWER).model_copy(
            update={"diff_sha256": diff.sha256}),
    ]
    consensus = resolve_consensus(branch="b", verdicts=verdicts)
    assert consensus.approved is False
    assert consensus.blocking_roles == ()
    assert consensus.incomplete_pass_roles == (Role.ARCHITECTURE_REVIEWER,)
    findings = {f.check: f for f in reviewer_findings(consensus)}
    assert findings["reviewer_consensus"].passed is True, "not a block"
    assert findings["test_change_analysis"].passed is False
    assert "test_median_odd_length" in findings["test_change_analysis"].detail
    result = evaluate(
        diff=diff, outcome=consensus,
        check_results={"tests": True, "secrets_scan": True,
                       "dependency_scan": True, "efficacy": True},
        human_approved=True, config=_gate_config(),
    )
    assert result.passed is False
    assert "test_change_analysis" in [f.check for f in result.failures]
    event = _consensus_event(
        SimpleNamespace(id="T-1"), 1,
        SimpleNamespace(branch="b", candidate_id="candidate-a"), consensus)
    assert event.approved is False and event.blocking == []
    assert event.incomplete_passes == [Role.ARCHITECTURE_REVIEWER]


# A pass that analysed every changed test (equivalent, with where) approves with every finding
# passing.
def test_a_complete_pass_on_a_candidate_with_changed_tests_approves():
    from harness.models import TestChangeAnalysis

    analysed = _verdict(Role.ARCHITECTURE_REVIEWER, Verdict.PASS).model_copy(update={
        "test_changes": (TestChangeAnalysis(
            test_id="tests/test_stats.py::test_median_odd_length",
            protected_before="unsorted input exercised sorted()",
            protected_after="same, input unchanged", protection_equivalent=True,
            equivalent_where="itself"),),
        "test_changes_missing": ()})
    consensus = resolve_consensus(branch="b", verdicts=[
        _verdict(Role.SECURITY_REVIEWER, Verdict.PASS), analysed])
    assert consensus.approved is True and consensus.incomplete_pass_roles == ()
    assert all(f.passed for f in reviewer_findings(consensus))


# End to end: reviewers pass without analysing a changed test, the synthesiser selects, and the
# selection is refused every round.
def test_an_incomplete_pass_never_reaches_ready_for_pr(config, ticket, tmp_path):
    from harness.models import ChangedTest

    changed = ChangedTest(path="tests/test_paginate.py", name="test_last",
                          status="modified", before="def test_last(): ...",
                          after="def test_last(): pass")

    # Returns a passing build that changed tests/test_paginate.py.
    async def build(t, approach, round_no, instructions, chain=None):
        return BuildResult(
            builder_id="builder-A0", approach_id=approach.id,
            branch=f"harness/run/A0-{round_no}",
            model="anthropic/claude-sonnet-5", family="anthropic",
            diff=Diff(patch="p", files=("src/paginate.py", "tests/test_paginate.py"),
                      lines_changed=2),
            test_results=SuiteResults(passed=True, command="t", summary="ok"),
            worktree_path="/tmp/x", candidate_id="candidate-A0",
            changed_tests=(changed,),
        )

    # Passes without analysing the changed test the packet carries.
    async def review(packet, spec, role, snapshot, candidate, round_no):
        assert packet.changed_tests == (changed,), "the packet carries the changed test"
        return _verdict(role, Verdict.PASS, sha=packet.diff.sha256, packet=packet).model_copy(
            update={"presented_sha256": packet.diff.sha256,
                    "test_changes_missing": (changed.id,)})

    # Selects the branch, asserting the outcome was not approved.
    async def synthesize(t, builds, outcomes, round_no):
        assert outcomes[0].approved is False
        return SynthesisDecision(action="select", rationale="r",
                                 selected_branches=(builds[0].branch,))

    # Returns the escalation reason unchanged.
    async def escalate(reason, context):
        return reason

    stages = Stages(build=build, review=review, synthesize=synthesize,
                    escalate=escalate,
                    snapshot_for=lambda c, r, n: Path(tempfile.mkdtemp()))
    audit = AuditLog(tmp_path, "run-incomplete")
    out = asyncio.run(run_ticket(
        ticket=ticket, approaches=[Approach(id="A0", summary="s", tradeoffs="t")],
        config=config.model_copy(update={"max_rounds": 2}), stages=stages,
        audit=audit, human_approved=True))
    assert out.status != "ready_for_pr"
    refused = [e for e in audit.entries() if e["event"] == "selection_refused"]
    assert refused and all("test_change_analysis" in r["detail"] or "analysing" in r["detail"]
                           for r in refused)


# --------------------------------------------------------------------------
# A pass whose own analysis says protection was lost is not an approval
# --------------------------------------------------------------------------

# Returns: A TestChangeAnalysis of test_id, equivalent or not, with where as its named replacement.
def _analysis(test_id="tests/test_stats.py::test_median_odd_length", *, equivalent, where=""):
    from harness.models import TestChangeAnalysis

    return TestChangeAnalysis(
        test_id=test_id, protected_before="median([3, 1, 2]) exercised sorted()",
        protected_after="only sorted inputs; the sort is no longer exercised",
        protection_equivalent=equivalent, equivalent_where=where)


# Returns: A pass carrying analysis and the stage's derivations given as keyword fields.
def _pass_with(role, analysis, **stamped):
    return _verdict(role, Verdict.PASS).model_copy(update={
        "test_changes": (analysis,), **stamped})


# Runs the verdicts through every layer on one diff.
# Returns: (consensus, findings by check, gate result, consensus event).
def _all_layers(verdicts):
    diff = Diff(patch="p", files=("src/a.py",), lines_changed=1)
    verdicts = [v.model_copy(update={"diff_sha256": diff.sha256}) for v in verdicts]
    consensus = resolve_consensus(branch="b", verdicts=verdicts)
    findings = {f.check: f for f in reviewer_findings(consensus)}
    result = evaluate(
        diff=diff, outcome=consensus,
        check_results={"tests": True, "secrets_scan": True,
                       "dependency_scan": True, "efficacy": True},
        human_approved=True, config=_gate_config(),
    )
    event = _consensus_event(
        SimpleNamespace(id="T-1"), 1,
        SimpleNamespace(branch="b", candidate_id="candidate-a"), consensus)
    return consensus, findings, result, event


# A pass whose analysis says protection was lost with nothing named as a replacement cannot
# approve at any layer, and is not a block: nothing is blocking and it stays recorded as a pass.
def test_an_inconsistent_pass_refuses_at_every_layer_and_is_not_a_block():
    lost = _analysis(equivalent=False)
    inconsistent = _pass_with(Role.SECURITY_REVIEWER, lost,
                              test_changes_lost=(lost.test_id,))
    consensus, findings, result, event = _all_layers([
        inconsistent, _verdict(Role.ARCHITECTURE_REVIEWER, Verdict.PASS)])
    assert consensus.approved is False
    assert consensus.blocking_roles == () and consensus.block_evidence == ()
    assert consensus.inconsistent_pass_roles == (Role.SECURITY_REVIEWER,)
    assert consensus.incomplete_pass_roles == ()
    assert cast_blocks(consensus.verdicts) == []
    assert findings["reviewer_consensus"].passed is True, "no block was cast"
    assert findings["test_change_analysis"].passed is False
    assert "protection was lost" in findings["test_change_analysis"].detail
    assert "not a block" in findings["test_change_analysis"].detail
    assert result.passed is False
    assert "test_change_analysis" in [f.check for f in result.failures]
    assert event.approved is False and event.blocking == [] and event.blocks == []
    assert event.inconsistent_passes == [Role.SECURITY_REVIEWER]
    assert event.incomplete_passes == []


# Nothing rewrites the reviewer's answer: the verdict event carries verdict "pass", the analysis
# as given and the derivation beside it, with no witness.
def test_the_original_verdict_and_analysis_are_preserved_on_the_record():
    from harness.pipeline import _verdict_event

    lost = _analysis(equivalent=False)
    v = _pass_with(Role.SECURITY_REVIEWER, lost, test_changes_lost=(lost.test_id,))
    build = SimpleNamespace(branch="b", candidate_id="candidate-a")
    ev = _verdict_event(SimpleNamespace(id="T-1"), 1, build, v, partial_set=False)
    assert ev.verdict == "pass"
    assert ev.test_changes == [lost]
    assert ev.test_changes_lost == [lost.test_id]
    assert ev.test_changes_unexplained == [] and ev.test_changes_missing == []
    assert ev.evidence is None, "an inconsistent pass acquires no witness"


# A pass whose analysis says the protection is equivalent and names where approves at every layer.
def test_equivalent_protection_with_a_named_replacement_approves_at_every_layer():
    named = _analysis(equivalent=True, where="TestMedian.test_odd_length keeps [3, 1, 2]")
    consensus, findings, result, event = _all_layers([
        _pass_with(Role.SECURITY_REVIEWER, named),
        _pass_with(Role.ARCHITECTURE_REVIEWER, named)])
    assert consensus.approved is True
    assert consensus.inconsistent_pass_roles == () and consensus.incomplete_pass_roles == ()
    assert all(f.passed for f in findings.values())
    assert result.passed is True
    assert event.approved is True and event.inconsistent_passes == []


# protection_equivalent with an empty equivalent_where is an unfinished answer: incomplete at
# every layer (naming the role and test), not inconsistent.
def test_equivalence_claimed_without_saying_where_is_incomplete_at_every_layer():
    bare = _analysis(equivalent=True)
    consensus, findings, result, event = _all_layers([
        _pass_with(Role.ARCHITECTURE_REVIEWER, bare, test_changes_unexplained=(bare.test_id,)),
        _verdict(Role.SECURITY_REVIEWER, Verdict.PASS)])
    assert consensus.approved is False and consensus.blocking_roles == ()
    assert consensus.incomplete_pass_roles == (Role.ARCHITECTURE_REVIEWER,)
    assert consensus.inconsistent_pass_roles == ()
    assert findings["test_change_analysis"].passed is False
    # The finding names the role and the test whose equivalence went unexplained.
    detail = findings["test_change_analysis"].detail
    assert Role.ARCHITECTURE_REVIEWER.value in detail and bare.test_id in detail, detail
    assert result.passed is False
    assert event.incomplete_passes == [Role.ARCHITECTURE_REVIEWER]
    assert event.inconsistent_passes == []


# A block whose analysis says protection was lost is a cast block, not also an inconsistent pass.
def test_a_block_carrying_a_lost_protection_analysis_is_just_a_block():
    lost = _analysis(equivalent=False)
    block = _verdict(Role.SECURITY_REVIEWER, Verdict.BLOCK, outcome="inconclusive").model_copy(
        update={"test_changes": (lost,), "test_changes_lost": (lost.test_id,)})
    consensus = resolve_consensus(branch="b", verdicts=[
        block, _verdict(Role.ARCHITECTURE_REVIEWER, Verdict.PASS)])
    assert consensus.blocking_roles == (Role.SECURITY_REVIEWER,)
    assert consensus.inconsistent_pass_roles == ()
    assert consensus.approved is False


# The derivations the review stage stamps, called directly from harness.decide.test_changes
# (the stage is not run): unexplained equivalence is judged only for tests the packet lists,
# a stated loss counts for any test, and nothing listed means nothing missing.
def test_equivalence_is_unexplained_only_for_listed_tests_and_a_stated_loss_counts_for_any():
    from harness.decide.test_changes import (
        lost_protection,
        missing_analyses,
        unexplained_equivalence,
    )

    listed = ["tests/test_stats.py::test_median_odd_length"]
    analyses = (
        _analysis("tests/test_stats.py::test_median_odd_length", equivalent=True),
        _analysis("tests/test_stats.py::test_mean", equivalent=True),
        _analysis("tests/test_stats.py::test_median_even_length", equivalent=False),
    )
    assert unexplained_equivalence(analyses, listed) == ("tests/test_stats.py::test_median_odd_length",)
    assert lost_protection(analyses) == ("tests/test_stats.py::test_median_even_length",)
    assert missing_analyses((), [a.test_id for a in analyses]) == ()


# End to end: both reviewers pass with analyses saying protection was lost, the synthesiser
# selects, and the selection is refused every round on the gate's rule; the passes stay passes.
def test_an_inconsistent_pass_never_reaches_ready_for_pr(config, ticket, tmp_path):
    from harness.models import ChangedTest

    changed = ChangedTest(path="tests/test_paginate.py", name="test_last",
                          status="modified", before="def test_last(): ...",
                          after="def test_last(): pass")
    lost = _analysis(changed.id, equivalent=False)

    # Returns a passing build that changed tests/test_paginate.py.
    async def build(t, approach, round_no, instructions, chain=None):
        return BuildResult(
            builder_id="builder-A0", approach_id=approach.id,
            branch=f"harness/run/A0-{round_no}",
            model="anthropic/claude-sonnet-5", family="anthropic",
            diff=Diff(patch="p", files=("src/paginate.py", "tests/test_paginate.py"),
                      lines_changed=2),
            test_results=SuiteResults(passed=True, command="t", summary="ok"),
            worktree_path="/tmp/x", candidate_id="candidate-A0",
            changed_tests=(changed,),
        )

    # Passes with an analysis saying the changed test lost protection.
    async def review(packet, spec, role, snapshot, candidate, round_no):
        return _verdict(role, Verdict.PASS, sha=packet.diff.sha256, packet=packet).model_copy(
            update={"presented_sha256": packet.diff.sha256,
                    "test_changes": (lost,), "test_changes_lost": (changed.id,)})

    # Selects the branch, asserting both passes were inconsistent and nothing blocked.
    async def synthesize(t, builds, outcomes, round_no):
        assert outcomes[0].approved is False
        assert outcomes[0].blocking_roles == ()
        assert set(outcomes[0].inconsistent_pass_roles) == {
            Role.SECURITY_REVIEWER, Role.ARCHITECTURE_REVIEWER}
        return SynthesisDecision(action="select", rationale="r",
                                 selected_branches=(builds[0].branch,))

    # Returns the escalation reason unchanged.
    async def escalate(reason, context):
        return reason

    stages = Stages(build=build, review=review, synthesize=synthesize,
                    escalate=escalate,
                    snapshot_for=lambda c, r, n: Path(tempfile.mkdtemp()))
    audit = AuditLog(tmp_path, "run-inconsistent")
    out = asyncio.run(run_ticket(
        ticket=ticket, approaches=[Approach(id="A0", summary="s", tradeoffs="t")],
        config=config.model_copy(update={"max_rounds": 2}), stages=stages,
        audit=audit, human_approved=True))
    assert out.status != "ready_for_pr"
    refused = [e for e in audit.entries() if e["event"] == "selection_refused"]
    assert refused and all("protection was lost" in r["detail"] for r in refused)
    consensus = [e for e in audit.entries() if e["event"] == "consensus"]
    assert consensus and all(e["blocking"] == [] and e["approved"] is False
                             and set(e["inconsistent_passes"]) == {"security_reviewer", "architecture_reviewer"}
                             for e in consensus)
    verdicts = [e for e in audit.entries() if e["event"] == "verdict"]
    assert verdicts and all(e["verdict"] == "pass" and e["test_changes_lost"] == [changed.id]
                            for e in verdicts), "the passes are recorded as passes"


# A review with no verdict at all fails the coverage check.
def test_no_verdict_at_all_is_no_coverage():
    from harness.decide.gate import resolve_consensus, reviewer_findings

    outcome = resolve_consensus(branch="b", verdicts=[])
    coverage = next(f for f in reviewer_findings(outcome)
                    if f.check == "reviewer_coverage")
    assert coverage.passed is False


# A pass with empty or blank reasoning is an incomplete review at every layer: it cannot approve
# and is not turned into a block.
@pytest.mark.parametrize("reasoning", ["", "   \n"])
def test_an_empty_pass_is_an_incomplete_review_at_every_layer_not_an_approval(reasoning):
    diff = Diff(patch="p", files=("src/a.py",), lines_changed=1)
    verdicts = [
        _verdict(Role.SECURITY_REVIEWER, Verdict.PASS, sha=diff.sha256),
        _verdict(Role.ARCHITECTURE_REVIEWER, Verdict.PASS, sha=diff.sha256).model_copy(
            update={"reasoning": reasoning}),
    ]
    consensus = resolve_consensus(branch="b", verdicts=verdicts)
    assert consensus.approved is False and consensus.blocking_roles == ()
    assert consensus.incomplete_pass_roles == (Role.ARCHITECTURE_REVIEWER,)
    findings = {f.check: f for f in reviewer_findings(consensus)}
    assert findings["reviewer_consensus"].passed is True, "not a block"
    from harness.decide.gate import unsubstantiated

    why = unsubstantiated(verdicts[1])
    assert why and why in findings["test_change_analysis"].detail, "the empty pass, by the gate's own rule"
    result = evaluate(
        diff=diff, outcome=consensus,
        check_results={"tests": True, "secrets_scan": True,
                       "dependency_scan": True, "efficacy": True},
        human_approved=True, config=_gate_config())
    assert result.passed is False
