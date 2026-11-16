# tests/review_gate/test_gate_sent_back.py
# Purpose: Checks that a gate refusal by the dependency check alone, with rounds left,
#   goes back to the builders as the next round's revision (gate_sent_back) with the
#   check's findings, while the last round's refusal, or a check that gave no answer,
#   still ends the run escalated_gate.
# Used by: pytest (scripts/run_tests.py collects it); its helpers _stages, _go,
#   _refuses_loose and LOOSE are imported by tests/review_gate/test_dependency_files.py
#   and test_dependency_status.py.
#
# Two kinds of test: the pipeline with stand-in stages for the boundaries, and real
# sandboxed runs of the `harness` CLI with only the model provider replaced by the
# local recorder (tests/support/model_recorder.py): deps_loose (the builder pins the
# dependency after the send-back) and deps_stubborn (it never pins).

from __future__ import annotations

import asyncio
import tempfile
from pathlib import Path

import pytest

from harness.models import (
    Approach,
    BuildResult,
    Diff,
    ReviewVerdict,
    SuiteResults,
    SynthesisDecision,
    Verdict,
)
from harness.pipeline import DependencyAssessment, Stages, run_ticket
from harness.record.audit import AuditLog
from tests.support import dependency_runs
from tests.support.reviews import substantive

ROOT = Path(__file__).resolve().parents[2]


# ------------------------------------------------------------ stand-in stages

LOOSE = ("diff --git a/requirements.txt b/requirements.txt\n--- a/requirements.txt\n"
         "+++ b/requirements.txt\n@@ -0,0 +1 @@\n+flask>=2.2\n")
PINNED = ("diff --git a/requirements.txt b/requirements.txt\n--- a/requirements.txt\n"
          "+++ b/requirements.txt\n@@ -0,0 +1 @@\n+flask==3.0.3\n")
FINDING = "flask>=2.2 allows releases with STANDIN-ADVISORY-0002; pin flask==3.0.3"


# Returns pipeline Stages where every review passes, the builder adds a loose flask
# until it is given the dependency check's finding (when `fixes`), and `answer(patch)`
# is the dependency check; plus the list of build calls seen.
def _stages(*, answer, fixes: bool = True):
    seen: list[dict] = []

    # Stand-in build: pins flask once told the finding (if it fixes), else adds it
    # loose.
    async def build(ticket, approach, round_no, instructions, chain=None):
        told = FINDING in (instructions or "") + (chain.findings if chain else "")
        seen.append({"round": round_no, "instructions": instructions, "chain": chain})
        patch = PINNED if (told and fixes) else LOOSE
        diff = Diff(patch=patch, files=("requirements.txt",), lines_changed=1)
        return BuildResult(
            builder_id=f"builder-{approach.id}", approach_id=approach.id,
            branch=f"harness/run/{approach.id}-{round_no}",
            model="openai/gpt-5.6-terra", family="openai",
            diff=diff, test_results=SuiteResults(passed=True, command="t", summary="ok"),
            worktree_path="/tmp/x", commit_sha=f"{round_no}{approach.id}".ljust(40, "0"),
            efficacy_outcome="verified")

    # Stand-in review: a substantive pass on the presented diff.
    async def review(packet, spec, role, snapshot, *_):
        return ReviewVerdict(role=role, verdict=Verdict.PASS, **substantive(packet, "pass"),
                             model=spec.model, family="x", presented_sha256=packet.diff.sha256)

    # Stand-in synthesizer selecting the first build.
    async def synthesize(ticket, builds, outcomes, round_no):
        return SynthesisDecision(action="select", selected_branches=(builds[0].branch,),
                                 rationale="because")

    # Stand-in escalation returning a text naming the reason.
    async def escalate(reason, context):
        return f"ESCALATION: {reason}"

    # Stand-in dependency check: returns answer(patch).
    async def dependency_check(diff):
        return answer(diff.patch)

    # Stand-in snapshot: a new temporary directory.
    def snapshot_for(candidate_id, slot, *_):
        return Path(tempfile.mkdtemp(prefix=f"{candidate_id}-{slot}-"))

    return Stages(build=build, review=review, synthesize=synthesize, escalate=escalate,
                  snapshot_for=snapshot_for, dependency_check=dependency_check), seen


# Dependency check answer: refuses a patch adding flask>=2.2 with FINDING, else
# approves.
def _refuses_loose(patch):
    if "flask>=2.2" in patch:
        return DependencyAssessment(approved=False, risk="high", findings=(FINDING,))
    return DependencyAssessment(approved=True, risk="low")


# Runs one ticket through run_ticket with `rounds` rounds, dependency_scan required and
# requirements.txt expected. Returns: (outcome, audit entries).
# Side effects: creates an empty requirements.txt in config.repo_path.
def _go(config, ticket, stages, tmp_path, *, rounds):
    config = config.model_copy(update={
        "max_rounds": rounds,
        "gate": config.gate.model_copy(update={
            "required_checks": (*config.gate.required_checks, "dependency_scan")})})
    ticket = ticket.model_copy(update={"expected_files": ("requirements.txt",)})
    (Path(config.repo_path) / "requirements.txt").write_text("")
    audit = AuditLog(tmp_path, "run-test")
    outcome = asyncio.run(run_ticket(
        ticket=ticket, approaches=[Approach(id="A1", summary="s", tradeoffs="t")],
        config=config, stages=stages, audit=audit, human_approved=True))
    return outcome, audit.entries()


# Checks that a refusal in round 1 of 2 is sent back: round 2's builder gets the
# finding and starts from the refused candidate, the pinned candidate passes the gate,
# and the check, send-back and repair baseline are recorded.
def test_a_dependency_refusal_with_rounds_left_is_the_next_round_s_revision(
        config, ticket, tmp_path):
    stages, seen = _stages(answer=_refuses_loose)
    outcome, entries = _go(config, ticket, stages, tmp_path, rounds=2)

    # Every check passed on round 2; its criteria are shown only by the
    # reviewers' accounts, which never show one met: a person decides.
    assert outcome.status == "awaiting_approval", outcome
    done = [e for e in entries if e["event"] == "completeness"][-1]
    assert {c["status"] for c in done["criteria"]} <= {"review_only", "uncovered"}
    assert not done["blocking"]
    assert outcome.rounds_used == 2
    # Round 2's builder got the check's finding, and started from the refused candidate.
    second = seen[1]
    assert second["round"] == 2 and second["chain"] is not None
    assert FINDING in second["chain"].findings
    assert "added flask >=2.2 (requirements.txt)" in second["chain"].findings
    assert second["chain"].base_ref == "1A1".ljust(40, "0")
    assert second["instructions"]
    # On the record: what the check said, why the round happened, and its baseline.
    deps = [e for e in entries if e["event"] == "dependency_check"]
    assert [d["approved"] for d in deps] == [False, True]
    assert deps[0]["findings"] == [FINDING] and deps[0]["risk"] == "high"
    assert deps[0]["specs"] == ["added flask >=2.2 (requirements.txt)"]
    sent, = [e for e in entries if e["event"] == "gate_sent_back"]
    assert (sent["round"], sent["next_round"]) == (1, 2)
    assert sent["failures"] == ["required_check:dependency_scan"]
    assert sent["findings"] == [FINDING]
    base, = [e for e in entries if e["event"] == "repair_baseline"]
    assert (base["chosen_by"], base["round"]) == ("gate", 1)
    gates = [e for e in entries if e["event"] == "gate"]
    assert [g["passed"] for g in gates] == [False, True]
    # The gate's own finding says what the check asked.
    finding, = [f for f in gates[0]["findings"] if f["check"] == "required_check:dependency_scan"]
    assert FINDING in finding["detail"]


# Checks that a builder that never pins is sent back once and the last round's refusal
# ends escalated_gate, and that with one round there is no send-back.
def test_the_same_refusal_on_the_last_round_still_ends_escalated_gate(config, ticket, tmp_path):
    stages, seen = _stages(answer=_refuses_loose, fixes=False)
    outcome, entries = _go(config, ticket, stages, tmp_path, rounds=2)

    assert outcome.status == "escalated_gate"
    assert outcome.escalated.reason == "gate"
    assert outcome.rounds_used == 2
    assert [e["round"] for e in entries if e["event"] == "gate_sent_back"] == [1]
    assert [s["round"] for s in seen] == [1, 2]

    # And one round of one: no round left, so the refusal ends the run at once.
    one, seen1 = _stages(answer=_refuses_loose)
    (tmp_path / "one").mkdir()
    outcome, entries = _go(config, ticket, one, tmp_path / "one", rounds=1)
    assert outcome.status == "escalated_gate"
    assert not [e for e in entries if e["event"] == "gate_sent_back"]
    assert [s["round"] for s in seen1] == [1]


# Checks that a check that gave no answer, or no check stage, ends the run
# escalated_gate in round 1 without a send-back.
@pytest.mark.parametrize("answer", [lambda patch: None, None], ids=["no-answer", "unwired"])
def test_a_dependency_check_that_did_not_answer_is_not_sent_back(config, ticket, tmp_path,
                                                                 answer):
    stages, _seen = _stages(answer=answer or _refuses_loose)
    if answer is None:
        from dataclasses import replace

        stages = replace(stages, dependency_check=None)
    outcome, entries = _go(config, ticket, stages, tmp_path, rounds=2)
    assert outcome.status == "escalated_gate"
    assert outcome.rounds_used == 1
    assert not [e for e in entries if e["event"] == "gate_sent_back"]


# ------------------------------------------------------- real sandboxed runs

# Provides, for the module, the real sandboxed runs deps_loose and deps_stubborn made
# by tests/support/dependency_runs.
@pytest.fixture(scope="module")
def runs(tmp_path_factory):
    yield from dependency_runs.runs(tmp_path_factory, "sentback", ("deps_loose", "deps_stubborn"))


# Returns the audit entries named `name`.
def _of(audit, name):
    return [e for e in audit if e["event"] == name]


# Checks on the real deps_loose run that round 1's refusal is recorded with its
# finding, sent back, given to round 2's builders in their task, and the pinned
# candidate passes, with no post-run failure.
def test_a_real_run_sends_the_refusal_back_and_the_fixed_candidate_passes(runs):
    from harness.models import Role
    from tests.support.model_recorder import LOOSE_FINDING, PINNED

    r = runs["deps_loose"]
    a = r["audit"]
    outcome, = _of(a, "ticket_outcome")
    assert outcome["status"] in ("awaiting_approval", "ready_for_pr"), r["tail"]
    assert outcome["rounds_used"] == 2
    deps = _of(a, "dependency_check")
    assert [(d["round"], d["approved"]) for d in deps] == [(1, False), (2, True)], deps
    # What the check said is recorded, not only that it refused.
    assert deps[0]["findings"] == [LOOSE_FINDING] and deps[0]["risk"] == "high"
    assert any("attrs >=20" in s for s in deps[0]["specs"])
    sent, = _of(a, "gate_sent_back")
    assert (sent["round"], sent["next_round"], sent["findings"]) == (1, 2, [LOOSE_FINDING])
    assert [g["passed"] or set(g["failures"]) <= {"human_approval"} for g in _of(a, "gate")] \
        == [False, True]
    base, = _of(a, "repair_baseline")
    assert base["chosen_by"] == "gate" and base["candidate_id"] == sent["candidate_id"]
    # Round 2's builders were given the finding, as the check said it, in their task.
    round2 = [q for q in r["requests"] if q.role is Role.BUILDER
              and "FINDINGS FROM THE LAST ROUND" in "\n".join(q.user)]
    assert round2, "no round-2 builder request carried the findings"
    assert all(LOOSE_FINDING in "\n".join(q.user) for q in round2)
    # And the selected candidate is the pinned one.
    builds2 = [b for b in _of(a, "build") if b["round"] == 2]
    assert builds2 and all(b["dependency_changes"] for b in builds2)
    assert PINNED.split("==")[0] in builds2[0]["dependency_changes"]
    # No postrun invariant broke.
    assert not _of(a, "postrun_failed"), _of(a, "postrun_failed")


# Checks on the real deps_stubborn run two refusals, one send-back, and an
# escalated_gate end with reason gate, with no post-run failure.
def test_a_real_run_still_ends_escalated_gate_when_the_last_round_is_refused(runs):
    r = runs["deps_stubborn"]
    a = r["audit"]
    outcome, = _of(a, "ticket_outcome")
    assert outcome["status"] == "escalated_gate", r["tail"]
    assert outcome["rounds_used"] == 2
    assert [d["approved"] for d in _of(a, "dependency_check")] == [False, False]
    assert [s["round"] for s in _of(a, "gate_sent_back")] == [1]
    escalated = _of(a, "escalated")
    assert escalated and escalated[-1]["reason"] == "gate"
    assert not _of(a, "postrun_failed"), _of(a, "postrun_failed")


