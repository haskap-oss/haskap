# tests/review_gate/test_revision_start.py
# Purpose: Checks that the pipeline starts a revision from the candidate the person reviewed:
#   round one's builder gets that candidate's commit as its baseline and the feedback and plan
#   as its instructions, and the revised candidate is reviewed again and judged by the gate.
# Used by: pytest (scripts/run_tests.py collects it).
# The pipeline runs with stand-in stages for its boundaries (no model, no git); the sandboxed
#   runs of the same path are tests/journeys/test_revision_journey.py.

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
from harness.pipeline import Chain, Stages, run_ticket
from harness.record import revision as rev
from harness.record.audit import AuditLog
from tests.support.reviews import substantive

BASELINE = "b" * 40
PATCH = ("diff --git a/src/paginate.py b/src/paginate.py\n--- a/src/paginate.py\n"
         "+++ b/src/paginate.py\n@@ -1 +1 @@\n-x\n+y\n")


# Returns: (Stages whose builder records what it is given, the build calls seen, the reviews
#   seen as (role, diff sha)).
def _stages():
    builds, reviews = [], []

    # Stand-in build: records its instructions and baseline, returns one change.
    async def build(ticket, approach, round_no, instructions, chain=None):
        builds.append({"round": round_no, "instructions": instructions, "chain": chain})
        return BuildResult(
            builder_id="builder-a", approach_id=approach.id, branch=f"harness/run/r{round_no}",
            model="openai/gpt-5.6-terra", family="openai",
            diff=Diff(patch=PATCH, files=("src/paginate.py",), lines_changed=2),
            test_results=SuiteResults(passed=True, command="t", summary="ok"),
            worktree_path="/tmp/x", commit_sha="c" * 40, efficacy_outcome="verified",
            parent_ref=chain.base_ref if chain else "")

    # Stand-in review: a substantive pass on the presented diff, recorded.
    async def review(packet, spec, role, snapshot, *_):
        reviews.append((role, packet.diff.sha256))
        return ReviewVerdict(role=role, verdict=Verdict.PASS, **substantive(packet, "pass"),
                             model=spec.model, family="x", presented_sha256=packet.diff.sha256)

    # Stand-in synthesizer selecting the first build.
    async def synthesize(ticket, builds_, outcomes, round_no):
        return SynthesisDecision(action="select", selected_branches=(builds_[0].branch,),
                                 rationale="because")

    # Stand-in escalation.
    async def escalate(reason, context):
        return f"ESCALATION: {reason}"

    # Stand-in snapshot: a new temporary directory.
    def snapshot_for(candidate_id, slot, *_):
        return Path(tempfile.mkdtemp(prefix=f"{candidate_id}-{slot}-"))

    return Stages(build=build, review=review, synthesize=synthesize, escalate=escalate,
                  snapshot_for=snapshot_for), builds, reviews


# The first round of a revision builds on the reviewed candidate's commit with the feedback and
#   the plan (start_of), says so in the round's repair baseline, and is reviewed and gated like
#   any candidate; with no start the first round starts from the task base as before.
def test_a_revision_starts_from_the_reviewed_candidate(config, ticket, tmp_path):
    info = {"revision": 2, "feedback": "Refuse per_page below 1.",
            "baseline": {"commit": BASELINE, "branch": "harness/run-a-r1/x",
                         "families": ["anthropic"], "lineage": ["anthropic"]},
            "findings": "src/paginate.py (+2 -1)",
            "instructions": rev.instructions({"must_change": ["refuse per_page below 1"]},
                                             "Refuse per_page below 1.", 2)}
    stages, builds, reviews = _stages()
    outcome = asyncio.run(run_ticket(
        ticket=ticket, approaches=[Approach(id="A1", summary="s", tradeoffs="t")],
        config=config.model_copy(update={"max_rounds": 1}), stages=stages,
        audit=AuditLog(tmp_path, "run-rev"), human_approved=True, **rev.start_of(info)))
    [first] = builds
    assert isinstance(first["chain"], Chain) and first["chain"].base_ref == BASELINE
    assert first["chain"].revision == 2 and first["chain"].families == frozenset({"anthropic"})
    assert "Refuse per_page below 1." in first["instructions"]
    assert "refuse per_page below 1" in first["instructions"]
    assert reviews, "the revised candidate is reviewed"
    assert outcome.status in ("awaiting_approval", "ready_for_pr"), outcome
    plain, builds, _ = _stages()
    asyncio.run(run_ticket(
        ticket=ticket, approaches=[Approach(id="A1", summary="s", tradeoffs="t")],
        config=config.model_copy(update={"max_rounds": 1}), stages=plain,
        audit=AuditLog(tmp_path, "run-plain"), human_approved=True))
    assert builds[0]["chain"] is None and builds[0]["instructions"] == ""
