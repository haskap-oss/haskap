# tests/execution/test_pipeline.py
# Purpose: Checks run_ticket's routing on stand-in stages: the round cap, gate and human
#   approval endings, selection refusals and tie breaks, failed and partial reviews, packet
#   leaks, abstentions and replayed reviewer substitutions.
# Used by: pytest (scripts/run_tests.py collects it); tests/loops/test_round_numbers.py,
#   tests/review_gate/test_event_time.py, tests/review_gate/test_failing_tests.py,
#   tests/review_gate/test_the_record_is_the_result.py and tests/spending/test_wall_clock.py
#   import _approaches and _stages; tests/review_gate/test_escalation_synthesis.py imports
#   _run and _stages.
# The revision cap is a routing property of the orchestrator: no agent's answer buys a round
# past max_rounds.

from __future__ import annotations

import asyncio
import tempfile
from dataclasses import replace
from pathlib import Path

import pytest

from harness.models import (
    Approach,
    BuildResult,
    Diff,
    ReviewVerdict,
    Role,
    SuiteResults,
    SynthesisDecision,
    Verdict,
)
from harness.pipeline import Stages, run_ticket
from harness.record.audit import AuditLog
from tests.support.reviews import GATE_PASSED, substantive


# Returns n approaches A0..A(n-1).
def _approaches(n=3):
    return [
        Approach(id=f"A{i}", summary=f"approach {i}", tradeoffs="t") for i in range(n)
    ]


# Builds stand-in pipeline stages.
# Inputs: synth_action is the synthesizer's action, or a function of the round number;
#   verdict is every reviewer's verdict; on_build is called with each build's round;
#   escalate_sink collects (reason, context) per escalation; tests_pass(round) sets each
#   build's suite result.
# Returns: (Stages, builds_seen), where builds_seen collects (approach id, round) per build.
def _stages(*, synth_action="revise", verdict=Verdict.PASS, on_build=None,
            escalate_sink=None, tests_pass=lambda round_no: True):
    builds_seen = []

    # Stand-in builder: records the build and returns a one-file diff with a per-round commit.
    async def build(ticket, approach, round_no, instructions, chain=None):
        builds_seen.append((approach.id, round_no))
        if on_build:
            on_build(round_no)
        return BuildResult(
            builder_id=f"builder-{approach.id}", approach_id=approach.id,
            branch=f"harness/run/{approach.id}-{round_no}",
            model="openai/gpt-5.6-terra", family="openai",
            diff=Diff(patch="p", files=("src/a.py",), lines_changed=2),
            test_results=SuiteResults(passed=tests_pass(round_no), command="t", summary="ok"),
            worktree_path="/tmp/x", commit_sha=f"{round_no}{approach.id}".ljust(40, "0"),
        )

    # Stand-in reviewer: returns the configured verdict on the presented diff.
    async def review(packet, spec, role, snapshot, *_):
        return ReviewVerdict(
            role=role, verdict=verdict, **substantive(packet, verdict.value), model=spec.model,
            family="x", presented_sha256=packet.diff.sha256,
            # These fakes stand in for a completed re-run whose witness reproduced.
            evidence_outcome="reproduced" if verdict is Verdict.BLOCK else None,
        )

    # Stand-in synthesizer: returns the configured action, selecting the first build's branch
    # for select and merge.
    async def synthesize(ticket, builds, outcomes, round_no):
        action = synth_action(round_no) if callable(synth_action) else synth_action
        return SynthesisDecision(
            action=action,
            selected_branches=(builds[0].branch,) if action in ("select", "merge") else (),
            rationale="because",
            revision_instructions="try harder",
        )

    # Stand-in escalation: records the call in escalate_sink and returns a fixed text.
    async def escalate(reason, context):
        if escalate_sink is not None:
            escalate_sink.append((reason, context))
        return f"ESCALATION: {reason}"

    # Returns a fresh temporary directory as the candidate's review snapshot.
    def snapshot_for(candidate_id, slot, *_):
        return Path(tempfile.mkdtemp(prefix=f"{candidate_id}-{slot}-"))

    return Stages(build=build, review=review, synthesize=synthesize,
                  escalate=escalate, snapshot_for=snapshot_for), builds_seen


# Runs run_ticket on three approaches with an audit log run-test under tmp_path.
# Returns: the ticket outcome.
def _run(config, ticket, stages, tmp_path, human_approved=True):
    audit = AuditLog(tmp_path, "run-test")
    return asyncio.run(
        run_ticket(
            ticket=ticket, approaches=_approaches(), config=config,
            stages=stages, audit=audit, human_approved=human_approved,
        )
    )


# A synthesizer that always revises, with no candidate ever eligible, gets exactly
# max_rounds rounds and ends escalated_round_cap.
def test_endless_revise_stops_at_the_cap(config, ticket, tmp_path):
    stages, builds_seen = _stages(synth_action="revise", verdict=Verdict.BLOCK)
    outcome = _run(config, ticket, stages, tmp_path)

    assert outcome.status == "escalated_round_cap"
    assert outcome.rounds_used == config.max_rounds == 3
    rounds = sorted({r for _, r in builds_seen})
    expected = list(range(1, config.max_rounds + 1))
    assert rounds == expected, f"expected rounds {expected}, saw {rounds}"


# A revise asked for past the cap gets no fourth round, and the escalation reports the
# rounds used and the cap.
def test_no_fourth_round_even_when_demanded(config, ticket, tmp_path):
    sink = []
    stages, builds_seen = _stages(synth_action="revise", escalate_sink=sink,
                                  verdict=Verdict.BLOCK)
    outcome = _run(config, ticket, stages, tmp_path)

    assert max(r for _, r in builds_seen) == 3
    assert outcome.status == "escalated_round_cap"
    assert sink and sink[0][1]["rounds"] == sink[0][1]["cap"] == config.max_rounds


# A configured cap of one round is enforced the same way.
def test_cap_is_configurable_and_still_enforced(config, ticket, tmp_path):
    one_round = config.model_copy(update={"max_rounds": 1})
    stages, builds_seen = _stages(synth_action="revise", verdict=Verdict.BLOCK)
    outcome = _run(one_round, ticket, stages, tmp_path)
    assert outcome.rounds_used == 1
    assert sorted({r for _, r in builds_seen}) == [1]
    assert outcome.status == "escalated_round_cap"


# A select in the first round on passing reviews reaches the gate and passes it.
def test_select_on_first_round_reaches_the_gate(config, ticket, tmp_path):
    stages, _ = _stages(synth_action="select")
    outcome = _run(config, ticket, stages, tmp_path)
    assert outcome.status == GATE_PASSED
    assert outcome.rounds_used == 1
    assert outcome.gate is not None and outcome.gate.passed


# With dependency_scan required and no dependency-check stage wired, a selected diff that
# changes a dependency manifest fails the gate and escalates; any other diff passes with the
# stage recorded as skipped. Only an empty assessment scope can pass without the stage.
@pytest.mark.parametrize(
    "filename,addition,needs_assessment",
    [
        pytest.param("requirements.txt", "requests==2.0", True, id="requirements"),
        pytest.param("api/requirements.txt", "requests==2.0", True,
                     id="nested-requirements"),
        pytest.param("pyproject.toml", 'dependencies = ["requests==2.0"]', True,
                     id="pyproject"),
        pytest.param("package.json", '    "lodash": "^4.17.21"', True,
                     id="package-json"),
        pytest.param("Cargo.toml", 'serde = "1.0"', True, id="cargo"),
        pytest.param("src/paginate.py", "    return n", False, id="source"),
        pytest.param("docs/dependencies.md", "requests==2.0", False,
                     id="dependency-documentation"),
    ],
)
def test_unwired_dependency_check_policy(
        config, ticket, build, tmp_path, filename, addition,
        needs_assessment):
    gate_diff = Diff(
        patch=(f"diff --git a/{filename} b/{filename}\n"
               f"--- a/{filename}\n+++ b/{filename}\n"
               f"@@ -0,0 +1 @@\n+{addition}\n"),
        files=(filename,), lines_changed=1,
    )
    config = config.model_copy(update={
        "gate": config.gate.model_copy(update={
            "required_checks": (*config.gate.required_checks, "dependency_scan"),
        }),
    })
    base, _ = _stages(synth_action="select", verdict=Verdict.PASS)

    # Stand-in builder: the build fixture with this case's one-line diff.
    async def build_candidate(ticket, approach, round_no, instructions, chain=None):
        return build.model_copy(update={
            "approach_id": approach.id,
            "diff": gate_diff,
        })

    stages = replace(base, build=build_candidate, dependency_check=None)
    audit = AuditLog(tmp_path, "run-test")
    outcome = asyncio.run(run_ticket(
        ticket=ticket, approaches=_approaches(1), config=config,
        stages=stages, audit=audit, human_approved=True,
    ))

    entries = audit.entries()
    recorded_build, = [e for e in entries if e["event"] == "build"]
    assert bool(recorded_build["dependency_changes"]) is needs_assessment
    verdicts = [e for e in entries if e["event"] == "verdict"]
    assert len(verdicts) == 2
    assert all(e["verdict"] == "pass" for e in verdicts)
    skipped, = [e for e in entries if e["event"] == "stage_skipped"
                and e["stage"] == "dependency_check"]
    assert skipped["condition"] == (
        "no dependency-check stage was wired" if needs_assessment
        else "no dependency manifest changed in the selected diff"
    )
    assert not [e for e in entries if e["event"] == "dependency_check"]
    gate, = [e for e in entries if e["event"] == "gate"]
    check = "required_check:dependency_scan"
    finding, = [f for f in gate["findings"] if f["check"] == check]
    assert finding["passed"] is (not needs_assessment)
    assert gate["failures"] == ([check] if needs_assessment else [])
    assert outcome.status == (
        "escalated_gate" if needs_assessment else GATE_PASSED
    )


# A revise in the first round followed by a select in the second passes the gate after two
# rounds.
def test_revise_then_select_uses_two_rounds(config, ticket, tmp_path):
    stages, _ = _stages(synth_action=lambda r: "revise" if r == 1 else "select",
                        tests_pass=lambda r: r > 1)
    outcome = _run(config, ticket, stages, tmp_path)
    assert outcome.status == GATE_PASSED
    assert outcome.rounds_used == 2


# A blocked branch the synthesizer selects does not ship: the selection is refused as
# not_approved in every round until the cap.
def test_blocked_verdict_never_reaches_ready_for_pr(config, ticket, tmp_path):
    stages, _ = _stages(synth_action="select", verdict=Verdict.BLOCK)
    outcome = _run(config, ticket, stages, tmp_path)
    assert outcome.status == "escalated_round_cap"
    refused = [e for e in AuditLog(tmp_path, "run-test").entries()
               if e["event"] == "selection_refused"]
    assert len(refused) == config.max_rounds
    assert {e["reason"] for e in refused} == {"not_approved"}


# Without human approval an otherwise accepted candidate ends awaiting_approval (an ending a
# person resolves by reading the diff), names its branch and makes no escalation call.
def test_missing_human_approval_blocks_pr(config, ticket, tmp_path):
    calls = []
    stages, _ = _stages(synth_action="select", escalate_sink=calls)
    outcome = _run(config, ticket, stages, tmp_path, human_approved=False)
    assert outcome.status == "awaiting_approval"
    assert outcome.status != "ready_for_pr"
    assert [f.check for f in outcome.gate.failures] == ["human_approval"]
    assert outcome.selected_branches, "the approved-to-be candidate is named"
    assert calls == [], "no escalation call for a run that only needs a person"


# Missing approval beside a real failure (a denylisted workflow path) ends escalated_gate
# and is escalated: awaiting_approval is only for a candidate every automated check accepted.
def test_missing_approval_beside_a_real_failure_is_still_a_gate_refusal(config, ticket, tmp_path):
    calls = []
    stages, _ = _stages(synth_action="select", escalate_sink=calls)

    # Stand-in builder whose diff also touches .github/workflows/ci.yml.
    async def build(ticket, approach, round_no, instructions, chain=None):
        return BuildResult(
            builder_id=f"builder-{approach.id}", approach_id=approach.id,
            branch=f"harness/run/{approach.id}-{round_no}",
            model="openai/gpt-5.6-terra", family="openai",
            diff=Diff(patch="p", files=("src/a.py", ".github/workflows/ci.yml"),
                      lines_changed=2),
            test_results=SuiteResults(passed=True, command="t", summary="ok"),
            worktree_path="/tmp/x",
        )

    stages = Stages(build=build, review=stages.review, synthesize=stages.synthesize,
                    escalate=stages.escalate, snapshot_for=stages.snapshot_for)
    outcome = _run(config, ticket, stages, tmp_path, human_approved=False)
    assert outcome.status == "escalated_gate"
    assert "human_approval" in [f.check for f in outcome.gate.failures]
    assert len(outcome.gate.failures) > 1
    assert calls, "a real refusal is escalated"


# A synthesizer that cannot decide among eligible candidates gets a tie break that selects
# one in the first round, not an escalation.
def test_cannot_decide_among_eligible_candidates_is_a_tie_break_not_an_escalation(
        config, ticket, tmp_path):
    stages, _ = _stages(synth_action="cannot_decide")
    outcome = _run(config, ticket, stages, tmp_path)
    assert outcome.status == GATE_PASSED and outcome.rounds_used == 1
    picked, = [e for e in AuditLog(tmp_path, "run-test").entries()
               if e["event"] == "candidate_selected"]
    assert picked["basis"] == "tie_break" and picked["branch"] == outcome.selected_branches[0]


# Cannot-decide with every candidate failing its tests revises until the cap, and the
# escalation names each candidate, recorded as failed_check for its tests.
def test_cannot_decide_with_nothing_eligible_revises_and_stops_at_the_cap_with_reasons(
        config, ticket, tmp_path):
    stages, _ = _stages(synth_action="cannot_decide", tests_pass=lambda r: False)
    outcome = _run(config, ticket, stages, tmp_path)
    assert outcome.status == "escalated_round_cap"
    assert outcome.rounds_used == config.max_rounds
    assert outcome.escalated.reason == "round_cap"
    statuses = [e for e in AuditLog(tmp_path, "run-test").entries()
                if e["event"] == "candidate_statuses"][-1]["statuses"]
    assert statuses and all(s["state"] == "failed_check" and s["reasons"][0].startswith("tests:")
                            for s in statuses)
    assert all(s["candidate_id"] in outcome.escalated.detail for s in statuses)


# Reviewers that all raise never let the branch reach the gate; the run ends at the cap.
def test_failed_review_is_not_an_approval(config, ticket, tmp_path):
    # Stand-in reviewer whose provider is down.
    async def failing_review(packet, spec, role, snapshot, *_):
        raise RuntimeError("model API outage")

    stages, _ = _stages(synth_action="select")
    stages = Stages(
        build=stages.build, review=failing_review,
        synthesize=stages.synthesize, escalate=stages.escalate,
        snapshot_for=stages.snapshot_for,
    )
    outcome = _run(config, ticket, stages, tmp_path)
    assert outcome.status == "escalated_round_cap"
    assert not [e for e in AuditLog(tmp_path, "run-test").entries()
                if e["event"] == "gate"]


# The audit log holds the round, build, verdict, consensus, synthesis and gate events, and
# each build names its model and builder.
def test_audit_trail_records_attribution_and_verdicts(config, ticket, tmp_path):
    stages, _ = _stages(synth_action="select")
    audit = AuditLog(tmp_path, "run-audit")
    asyncio.run(
        run_ticket(ticket=ticket, approaches=_approaches(), config=config,
                   stages=stages, audit=audit, human_approved=True)
    )
    events = [e["event"] for e in audit.entries()]
    assert {"round_start", "build", "verdict", "consensus", "synthesis", "gate"} <= set(events)
    builds = [e for e in audit.entries() if e["event"] == "build"]
    assert all("model" in b and "builder_id" in b for b in builds), (
        "audit must record which model produced each branch"
    )


# Builders that abstain because nothing needs changing end the run as no_change_needed with
# their reason, each recorded as build_abstained rather than build.
def test_abstention_is_a_successful_outcome(config, ticket, tmp_path):
    stages, _ = _stages(synth_action="select")

    # Stand-in builder that abstains with an empty diff and a reason.
    async def abstaining_build(t, approach, round_no, instructions, chain=None):
        return BuildResult(
            builder_id=f"builder-{approach.id}", approach_id=approach.id,
            branch=f"harness/run/{approach.id}", model="m", family="f",
            diff=Diff(patch="", files=(), lines_changed=0),
            test_results=SuiteResults(passed=True, command="t", summary="ok"),
            worktree_path="/tmp/x", no_change_needed=True,
            abstain_reason="the behaviour described in the ticket is already correct",
        )

    stages = Stages(
        build=abstaining_build, review=stages.review,
        synthesize=stages.synthesize, escalate=stages.escalate,
        snapshot_for=stages.snapshot_for,
    )
    outcome = _run(config, ticket, stages, tmp_path)
    assert outcome.status == "no_change_needed"
    assert "already correct" in outcome.escalation
    # Its own event, not a `build` with half its fields missing.
    entries = AuditLog(tmp_path, "run-test").entries()
    names = [e["event"] for e in entries]
    assert "build" not in names
    abstained = [e for e in entries if e["event"] == "build_abstained"]
    assert len(abstained) == len(_approaches())
    assert "already correct" in abstained[0]["abstain_reason"]


# An abstention has no diff, so it never reaches a reviewer.
def test_abstaining_builders_are_never_reviewed(config, ticket, tmp_path):
    reviewed = []

    # Stand-in reviewer that records and fails any call.
    async def counting_review(packet, spec, role, snapshot, *_):
        reviewed.append(role)
        raise AssertionError("an abstention must not reach a reviewer")

    # Stand-in builder that abstains with an empty diff.
    async def abstaining_build(t, approach, round_no, instructions, chain=None):
        return BuildResult(
            builder_id="b", approach_id=approach.id, branch=f"br-{approach.id}",
            model="m", family="f",
            diff=Diff(patch="", files=(), lines_changed=0),
            test_results=SuiteResults(passed=True, command="t", summary="ok"),
            worktree_path="/tmp/x", no_change_needed=True, abstain_reason="already fixed",
        )

    stages, _ = _stages()
    stages = Stages(
        build=abstaining_build, review=counting_review,
        synthesize=stages.synthesize, escalate=stages.escalate,
        snapshot_for=stages.snapshot_for,
    )
    _run(config, ticket, stages, tmp_path)
    assert not reviewed


# Builds stages where the architecture reviewer's provider is down and the other reviewer
# answers (block with a reproduction when blocking, else pass); the synthesizer always revises.
# Returns: (Stages, seen), where seen["outcomes"] holds the outcomes the synthesizer received.
def _partial_stages(*, blocking: bool):
    base, _ = _stages(synth_action="revise")
    seen: dict = {}

    # Stand-in reviewers: the architecture reviewer raises a 503, the other answers.
    async def review(packet, spec, role, snapshot, *_):
        if role is Role.ARCHITECTURE_REVIEWER:
            raise RuntimeError("GeminiException: 503 high demand")
        return ReviewVerdict(
            role=role,
            verdict=Verdict.BLOCK if blocking else Verdict.PASS,
            **substantive(packet, "block" if blocking else "pass"),
            model=spec.model, family="x", presented_sha256=packet.diff.sha256,
            evidence_outcome="reproduced" if blocking else None,
        )

    # Stand-in synthesizer: records the outcomes it was given and revises.
    async def synthesize(ticket, builds, outcomes, round_no):
        seen["outcomes"] = outcomes
        return SynthesisDecision(action="revise", selected_branches=(),
                                 rationale="r", revision_instructions="i")

    import dataclasses
    return dataclasses.replace(base, review=review, synthesize=synthesize), seen


# When one of two reviewers fails, the other's verdict still reaches the synthesizer with
# the missing role named, the partial set does not approve, and a cast block is kept.
@pytest.mark.parametrize("blocking", [True, False])
def test_a_surviving_verdict_reaches_the_synthesizer(config, ticket, tmp_path,
                                                     blocking):
    stages, seen = _partial_stages(blocking=blocking)
    _run(config, ticket, stages, tmp_path)

    outcome = seen["outcomes"][0]
    assert len(outcome.verdicts) == 1, "the surviving verdict was discarded"
    assert outcome.missing_roles == (Role.ARCHITECTURE_REVIEWER,)
    assert outcome.expected_reviewers == 2
    assert outcome.approved is False, "a partial set approved a candidate"
    if blocking:
        assert outcome.blocking_roles == (Role.SECURITY_REVIEWER,), \
            "a cast block was dropped because its co-reviewer failed"


# The audit records review_failed with returned, expected and missing reviewers, and the
# surviving verdict marked as a partial set.
def test_the_audit_records_the_shortfall_and_the_surviving_verdict(config,
                                                                   ticket,
                                                                   tmp_path):
    audit = AuditLog(tmp_path, "run-test")
    stages, _ = _partial_stages(blocking=True)
    asyncio.run(run_ticket(
        ticket=ticket, approaches=_approaches(), config=config,
        stages=stages, audit=audit, human_approved=True))

    failed = [e for e in audit.entries() if e["event"] == "review_failed"]
    assert failed and failed[0]["returned"] == 1
    assert failed[0]["expected"] == 2
    assert failed[0]["missing"] == ["architecture_reviewer"]

    verdicts = [e for e in audit.entries() if e["event"] == "verdict"]
    assert verdicts, "the surviving verdict was never recorded"
    assert all(e["partial_set"] is True for e in verdicts)
    assert verdicts[0]["verdict"] == "block"


# A PacketLeak raised by the blind-review check is recorded as its own blindness_refusal
# event naming the branch and the leaked tokens, so it stays countable apart from outages.
def test_a_packet_leak_is_recorded_as_itself(config, ticket, tmp_path):
    from harness.record.audit import AuditLog
    from harness.review.blind import PacketLeak

    base, _ = _stages(synth_action="revise")

    # Stand-in reviewer that raises PacketLeak with two leaked tokens.
    async def leaking_review(packet, spec, role, snapshot, *_):
        raise PacketLeak(
            "review packet still contains identifying tokens: builder-a",
            leaks=["builder-a", "deepseek"])

    import dataclasses
    stages = dataclasses.replace(base, review=leaking_review)
    audit = AuditLog(tmp_path, "run-test")
    asyncio.run(run_ticket(
        ticket=ticket, approaches=_approaches(), config=config,
        stages=stages, audit=audit, human_approved=True))

    refusals = [e for e in audit.entries() if e["event"] == "blindness_refusal"]
    assert refusals, "a packet leak left no blindness_refusal event"
    assert set(refusals[0]["leaked_tokens"]) == {"builder-a", "deepseek"}
    assert refusals[0]["branch"]


# An ordinary review failure is recorded as review_failed, never as blindness_refusal, so
# the leak count above means something.
def test_an_ordinary_review_failure_is_not_recorded_as_a_leak(config, ticket,
                                                              tmp_path):
    from harness.record.audit import AuditLog

    base, _ = _stages(synth_action="revise")

    # Stand-in reviewer whose provider returns a 503.
    async def outage(packet, spec, role, snapshot, *_):
        raise RuntimeError("GeminiException: 503 high demand")

    import dataclasses
    stages = dataclasses.replace(base, review=outage)
    audit = AuditLog(tmp_path, "run-test")
    asyncio.run(run_ticket(
        ticket=ticket, approaches=_approaches(), config=config,
        stages=stages, audit=audit, human_approved=True))

    assert not [e for e in audit.entries() if e["event"] == "blindness_refusal"]
    assert [e for e in audit.entries() if e["event"] == "review_failed"]


# With review_attempt reporting that the primary reviewer failed before, a resumed run never
# asks that model again and records the substitution as replayed, with the recorded error
# and the earlier conversation id.
def test_a_substitution_the_resumed_run_recorded_reaches_the_audit_as_replayed(
        config, ticket, tmp_path):
    from dataclasses import replace

    from harness.review.blind import Attempt

    primary = config.security_reviewers[0]
    chained = primary.model_copy(
        update={"fallbacks": ("deepinfra/moonshotai/Kimi-K2-Instruct",)})
    cfg = config.model_copy(update={"security_reviewers": (chained,)})
    stages, _ = _stages(synth_action="select")
    asked: list[str] = []

    # Stand-in reviewer: records the model asked; the primary fails with a 503, the fallback
    # answers through the base stage.
    async def review(packet, spec, role, *rest):
        asked.append(spec.model)
        if spec.model == primary.model:
            raise RuntimeError("503 high demand")
        return await stages.review(packet, spec, role, *rest)

    # Stand-in review_attempt: names each model's conversation; the primary's carries a
    # recorded failure.
    def attempt(packet, role, spec, round_no):
        return Attempt(conversation_id=f"conv-{spec.model}",
                       recorded_failure="503 then" if spec.model == primary.model
                       else None)

    _run(cfg, ticket, replace(stages, review=review, review_attempt=attempt), tmp_path)

    subs = [e for e in AuditLog(tmp_path, "run-test").entries()
            if e["event"] == "reviewer_substituted"]
    assert primary.model not in asked
    assert subs and all(e["replayed"] and e["error"] == "503 then"
                        and e["conversation_id"] == f"conv-{primary.model}"
                        for e in subs), subs
