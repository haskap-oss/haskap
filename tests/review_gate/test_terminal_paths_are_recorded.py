# tests/review_gate/test_terminal_paths_are_recorded.py
# Purpose: Checks that run_ticket's terminal paths each leave an audit entry and do not
#   crash: a budget stop records where it happened, a budget-stopped ticket gets a
#   ticket_outcome, and a synthesizer naming an unbuilt branch does not end the run.
# Used by: pytest (scripts/run_tests.py collects it).
#
# The tests drive run_ticket and read the audit log back instead of asserting on return
# values: the question is what a person finds afterwards.

from __future__ import annotations

import asyncio
import json
import tempfile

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
from harness.record.budget import BudgetExceeded, Ledger

# Removed when the test session ends, so snapshot directories do not accumulate.
_SNAPSHOTS = tempfile.TemporaryDirectory(prefix="haskap-test-snapshots-")


# Builds pipeline Stages with stand-in build, review, escalate and snapshot stages and
# the given synthesize stage. Returns: the Stages.
def _stages(synth):
    # Stand-in build: a passing, verified build with a one-line diff for the approach.
    async def build(ticket, approach, round_no, instructions, chain=None):
        return BuildResult(
            builder_id=f"builder-{approach.id}", approach_id=approach.id,
            branch=f"harness/run/{approach.id}-{round_no}",
            model="openai/gpt-5.6-terra", family="openai",
            diff=Diff(patch="--- a/src/a.py\n+++ b/src/a.py\n-x\n+y\n",
                      files=("src/a.py",), lines_changed=2),
            test_results=SuiteResults(passed=True, command="t", summary="ok"),
            worktree_path="/tmp/wt", candidate_id=f"candidate-{approach.id}",
            base_ref="abc", commit_sha="def",
            efficacy_outcome="verified")

    # Stand-in review: a pass verdict on the presented diff.
    async def review(packet, spec, role, snapshot, *_):
        return ReviewVerdict(role=role, verdict=Verdict.PASS, reasoning="ok",
                             model=spec.model, family="x",
                             presented_sha256=packet.diff.sha256)

    # Stand-in escalation: returns a text naming the reason.
    async def escalate(reason, ctx):
        return f"escalation: {reason}"

    # Stand-in snapshot: a new temporary directory under _SNAPSHOTS.
    def snapshot_for(cid, slot, *_):
        from pathlib import Path
        return Path(tempfile.mkdtemp(prefix=f"{cid}-{slot}-", dir=_SNAPSHOTS.name))

    return Stages(build=build, review=review, synthesize=synth,
                  escalate=escalate, snapshot_for=snapshot_for)


# Runs one ticket with one approach through run_ticket, catching any exception.
# Inputs: kw is passed to run_ticket (for example ledger).
# Returns: (outcome or None, the exception or None, the audit events).
def _run(config, ticket, tmp_path, synth, **kw):
    audit = AuditLog(tmp_path, "run-t")
    err = None
    try:
        outcome = asyncio.run(run_ticket(
            ticket=ticket, approaches=[Approach(id="A1", summary="s", tradeoffs="t")],
            config=config, stages=_stages(synth), audit=audit,
            human_approved=True, **kw))
    except BaseException as exc:                       # noqa: BLE001
        outcome, err = None, exc
    events = [json.loads(x) for x in audit.path.read_text().splitlines()]
    return outcome, err, events


# Returns the events named `name`.
def _of(events, name):
    return [e for e in events if e["event"] == name]


# Checks that a ceiling already exceeded at round start raises BudgetExceeded and
# records a budget_exceeded event for stage build in round 1.
def test_a_budget_stop_records_where_it_happened(config, ticket, tmp_path):
    ledger = Ledger(run_usd_ceiling=0.01,
                    stage_usd_ceilings={})
    ledger.charge(stage="build", role="b", cost_usd=5.0, tokens=999)

    # Stand-in synthesizer: selects the first build's branch.
    async def synth(t, builds, outcomes, round_no):
        return SynthesisDecision(action="select",
                                 selected_branches=(builds[0].branch,), rationale="r")

    _outcome, err, events = _run(config, ticket, tmp_path, synth, ledger=ledger)

    assert isinstance(err, BudgetExceeded), f"the stop no longer raises: {err!r}"
    stops = _of(events, "budget_exceeded")
    assert stops and stops[0]["stage"] == "build"
    assert stops[0]["round"] == 1


# Checks that a budget-stopped ticket gets a ticket_outcome with status budget_exceeded.
def test_a_budget_stopped_ticket_has_a_terminal_outcome(config, ticket, tmp_path):
    ledger = Ledger(run_usd_ceiling=0.01,
                    stage_usd_ceilings={})
    ledger.charge(stage="build", role="b", cost_usd=5.0, tokens=999)

    # Stand-in synthesizer: selects nothing.
    async def synth(t, builds, outcomes, round_no):
        return SynthesisDecision(action="select", selected_branches=(), rationale="r")

    _outcome, _err, events = _run(config, ticket, tmp_path, synth, ledger=ledger)
    outcomes = _of(events, "ticket_outcome")
    assert outcomes and outcomes[0]["status"] == "budget_exceeded"


# Checks that selecting an unknown branch is not acted on: with no substantive pass
# nothing is eligible, so the run revises to the round cap.
def test_naming_an_unbuilt_branch_is_not_acted_on_and_the_run_revises_to_the_round_cap(
        config, ticket, tmp_path):
    # Stand-in synthesizer: selects the unbuilt branch "nope".
    async def synth(t, builds, outcomes, round_no):
        return SynthesisDecision(action="select", selected_branches=("nope",),
                                 rationale="x")

    outcome, _err, events = _run(config, ticket, tmp_path, synth)
    assert outcome.status == "escalated_round_cap"
    assert len(_of(events, "repair_baseline")) == config.max_rounds - 1


