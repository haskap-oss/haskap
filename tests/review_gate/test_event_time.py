# tests/review_gate/test_event_time.py
# Purpose: Checks that an audit event's `ts` is when the work finished (a build, a
#   verdict, a dropped builder, a failed review), not when the orchestrator wrote it.
# Used by: pytest (scripts/run_tests.py collects it).
#
# The orchestrator writes results after gathering parallel work, so a write-time stamp
# would be the slowest sibling's finish time. The stand-in stages here carry finish
# times far apart and in the past, so a write-time stamp cannot pass by accident.

from __future__ import annotations

import asyncio
import dataclasses
from datetime import UTC, datetime, timedelta

from harness.models import BuildResult, Diff, ReviewVerdict, SuiteResults, Verdict
from harness.pipeline import run_ticket
from harness.record.audit import AuditLog
from tests.execution.test_pipeline import _approaches, _stages
from tests.support.reviews import substantive

T0 = datetime(2026, 1, 1, 9, 0, tzinfo=UTC)


# Runs one ticket through the real run_ticket with `stages`.
# Returns: the audit log entries.
def _run(config, ticket, tmp_path, stages):
    audit = AuditLog(tmp_path, "run-time")
    asyncio.run(run_ticket(ticket=ticket, approaches=_approaches(), config=config,
                           stages=stages, audit=audit, human_approved=True))
    return audit.entries()


# Checks that each build event's ts equals the finished_at its builder returned.
def test_each_build_is_stamped_when_it_finished(config, ticket, tmp_path):
    base, _ = _stages(synth_action="select")
    finished = {}

    # Stand-in build stage: returns a passing build whose finished_at is 10 minutes
    # after the previous one, and records it by branch.
    async def build(t, approach, round_no, instructions, chain=None):
        at = T0 + timedelta(minutes=10 * len(finished))
        finished[f"harness/run/{approach.id}-{round_no}"] = at
        return BuildResult(
            builder_id=f"builder-{approach.id}", approach_id=approach.id,
            branch=f"harness/run/{approach.id}-{round_no}", model="openai/gpt-5.6-terra",
            family="openai",
            diff=Diff(patch="p", files=("src/a.py",), lines_changed=2),
            test_results=SuiteResults(passed=True, command="t", summary="ok"),
            worktree_path="/tmp/x", finished_at=at,
        )

    entries = _run(config, ticket, tmp_path,
                   dataclasses.replace(base, build=build))
    builds = [e for e in entries if e["event"] == "build"]
    assert builds
    for e in builds:
        assert datetime.fromisoformat(e["ts"]) == finished[e["branch"]], e["branch"]


# Checks that verdict events carry their reviewers' distinct past finish times, not a
# shared write-time stamp.
def test_each_verdict_is_stamped_when_its_reviewer_returned(config, ticket, tmp_path):
    base, _ = _stages(synth_action="select")
    times = iter(T0 + timedelta(minutes=m) for m in range(0, 1000, 7))

    # Stand-in review stage: passes with the next finish time, 7 minutes apart.
    async def review(packet, spec, role, snapshot, *_):
        return ReviewVerdict(role=role, verdict=Verdict.PASS, **substantive(packet),
                             model=spec.model, family="x",
                             presented_sha256=packet.diff.sha256,
                             finished_at=next(times))

    entries = _run(config, ticket, tmp_path, dataclasses.replace(base, review=review))
    stamps = [datetime.fromisoformat(e["ts"]) for e in entries if e["event"] == "verdict"]
    assert stamps and all(s < T0 + timedelta(days=1) for s in stamps), stamps
    assert len(set(stamps)) == len(stamps), "verdicts share a write-time stamp"


# Checks that a builder that raised is stamped before the first surviving build, not
# when its peers finished and the event was written.
def test_a_dropped_builder_is_stamped_when_it_failed(config, ticket, tmp_path):
    base, _ = _stages(synth_action="select")

    # Stand-in build stage: the first approach raises TimeoutError at once; the others
    # finish after 0.3 seconds.
    async def build(t, approach, round_no, instructions, chain=None):
        if approach.id == _approaches()[0].id:
            raise TimeoutError("provider hung")
        await asyncio.sleep(0.3)
        return await base.build(t, approach, round_no, instructions, chain)

    entries = _run(config, ticket, tmp_path, dataclasses.replace(base, build=build))
    dropped = next(e for e in entries if e["event"] == "builder_dropped")
    first_build = min(datetime.fromisoformat(e["ts"])
                      for e in entries if e["event"] == "build")
    assert datetime.fromisoformat(dropped["ts"]) < first_build, (
        "the dropped builder is stamped after a peer that outlived it finished")


# Checks that a review that raised is stamped before the last verdict was returned.
def test_a_failed_review_is_stamped_when_it_failed(config, ticket, tmp_path):
    base, _ = _stages(synth_action="select")
    calls = []

    # Stand-in review stage: raises RuntimeError for the "fail-fast" candidate and
    # returns the base verdict after 0.3 seconds for the others.
    async def review(packet, spec, role, snapshot, candidate_id, round_no):
        calls.append(candidate_id)
        if packet.diff.patch == "fail-fast":
            raise RuntimeError("provider down")
        await asyncio.sleep(0.3)
        return await base.review(packet, spec, role, snapshot)

    # Stand-in build stage: gives the first approach's build the "fail-fast" patch.
    async def build(t, approach, round_no, instructions, chain=None):
        b = await base.build(t, approach, round_no, instructions, chain)
        if approach.id == _approaches()[0].id:
            return b.model_copy(update={"diff": Diff(patch="fail-fast",
                                                     files=("src/a.py",),
                                                     lines_changed=1)})
        return b

    entries = _run(config, ticket, tmp_path,
                   dataclasses.replace(base, review=review, build=build))
    failed = next(e for e in entries if e["event"] == "review_failed")
    last_verdict = max(datetime.fromisoformat(e["ts"])
                       for e in entries if e["event"] == "verdict")
    assert datetime.fromisoformat(failed["ts"]) < last_verdict
