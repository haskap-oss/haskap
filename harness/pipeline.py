# harness/pipeline.py
# Purpose: Orchestrates a ticket: build rounds, blind review, synthesis, the gate and the bounded revision loop.
# Used by: harness.cli, harness.ui.server, harness.agents.sdk_stages, harness.loop.engine, harness.loop.calls and 3 other modules.
#
# The revision cap lives here as the bound of a for loop in run_ticket(): not
# an instruction to an agent and not a counter an agent can see. A synthesizer
# that returns revise on the final round gets no further round; control falls
# out of the loop into escalation. There is no path from "revise" back into
# the loop past config.max_rounds.
#
# The stage functions are injected (BuildFn, SynthFn, ReviewerFn and the like),
# so the routing can be tested without model calls; harness.agents.sdk_stages
# provides the real SDK-backed ones.

from __future__ import annotations

import asyncio
import dataclasses
import typing
import uuid
from collections.abc import Awaitable, Callable, Sequence
from dataclasses import dataclass
from datetime import UTC, datetime
from pathlib import Path
from typing import Any, Literal

from pydantic import BaseModel, ConfigDict, model_validator

from harness.config import GateConfig, PipelineConfig
from harness.decide import ticket_gate
from harness.decide.checks import (
    dependency_status,
    extract_dependency_changes,
    scan_secrets,
)
from harness.decide.checks.deps import dependency_view
from harness.decide.checks.deps import reader_of as deps_reader_of
from harness.decide.efficacy import is_test_file
from harness.decide.gate import (
    DECISION_POLICY,
    evaluate,
    resolve_consensus,
    reviewer_findings,
)
from harness.decide.requirement_changes import removal_waives_efficacy
from harness.models import (
    Approach,
    BuildResult,
    ConsensusOutcome,
    Diff,
    GateResult,
    RequirementChange,
    Role,
    Stage,
    SynthesisDecision,
    Ticket,
    Verdict,
)
from harness.record import events
from harness.record import rounds as round_numbers
from harness.record.audit import AuditLog
from harness.record.budget import (
    BudgetExceeded,
    Ledger,
    concurrent_calls,
    current_batch,
    find_budget_error,
)
from harness.record.deadline import Deadline
from harness.review.blind import (
    AttemptFn,
    PacketLeak,
    ReviewerFn,
    SnapshotFn,
    VerifyFn,
    diff_for_review,
    review_branch,
    select_reviewer_models,
)

# The trailing argument is the shared baseline a revision round starts from
# (a repair `Chain`), or None. Part of the signature rather than an optional
# extra: a builder that silently ignored it would start from an empty tree
# while the pipeline believed it was continuing work.
BuildFn = Callable[
    [Ticket, Approach, int, str, "Chain | None"], Awaitable[BuildResult]
]
SynthFn = Callable[
    [Ticket, Sequence[BuildResult], Sequence[ConsensusOutcome], int],
    Awaitable[SynthesisDecision],
]
EscalateFn = Callable[[str, dict], Awaitable[str]]
# (diff) -> approved. None means the assessment produced no result, which
# is not the same as "no risk" and is resolved against the candidate. A
# `DependencyAssessment` carries what the check said with its answer.
DependencyFn = Callable[["Diff"], Awaitable["bool | DependencyAssessment | None"]]


# The dependency check's answer: approved, and what it said, so a refusal can
# be recorded and sent back to the builders as said. incomplete marks a check
# that could not assess the packages it names and showed no risk: not a
# refusal on evidence.
@dataclass(frozen=True)
class DependencyAssessment:
    approved: bool
    risk: str = ""
    findings: tuple[str, ...] = ()
    unknown_packages: tuple[str, ...] = ()
    # Caveats that do not block the change (the answer's ``notes``).
    notes: tuple[str, ...] = ()
    # It could not assess what it names in ``unknown_packages`` and showed no
    # risk: the check could not complete. Not a refusal on
    # evidence, so never sent to the builders as a defect of their change.
    incomplete: bool = False

    # Returns: "approved", "incomplete" or "refused".
    @property
    def outcome(self) -> str:
        return "approved" if self.approved else "incomplete" if self.incomplete else "refused"


# Returns: A dependency stage's answer as one shape: None stays None; a bare
#   bool becomes an assessment with nothing more said.
def _assessment(answer) -> DependencyAssessment | None:
    if answer is None or isinstance(answer, DependencyAssessment):
        return answer
    return DependencyAssessment(approved=bool(answer))


# Gate checks a builder can put right in its own change, so a refusal on them
# alone goes back to the builders while rounds remain (`_sent_back`). Only the
# dependency check, answered: integrity, protected inputs, the denylist, size,
# reviewer consensus, efficacy (and its harness faults), tests, secrets and the
# team's required specialist checks either cannot be fixed by the builder or
# are already the candidate's standing before selection.
# The acceptance criteria's required check (harness.decide.acceptance_gate) is
# one too when an acceptance test failed on the change (never when one has no
# result: a builder cannot make a test run).
BUILDER_FIXABLE_GATE_CHECKS = frozenset({"required_check:dependency_scan",
                                         "required_check:acceptance_criteria"})

TicketStatus = Literal[
    "ready_for_pr", "no_change_needed", "escalated_round_cap",
    # Every gate check passed except human approval, which was not given
    # before the run. Not an escalation: nothing is wrong, and the one
    # outstanding check is a person reading the diff, which can only happen
    # after the diff exists. The run's Approve tab records that approval as an
    # authorization naming the exact candidate the gate judged, and `harness
    # publish --authorization` carries it out (a draft PR by default).
    "awaiting_approval",
    # A report or other viewable result is waiting for Person review in Preview;
    # it has no candidate to publish and never enters candidate integrity rules.
    "awaiting_review",
    "escalated_undecided", "escalated_gate",
    # Written by the CLI when a context-window overflow ends a run, and by
    # `_record_budget_stop` when a ceiling trips. Listed here so the drift
    # guard that walks this Literal (against `reader.TERMINAL_STATUSES`)
    # covers them.
    "escalated_context_overflow", "budget_exceeded",
    # The synthesiser named branches nobody built. Distinct from `undecided`,
    # which is a synthesiser that declined to choose: one is a broken answer
    # and the other is an honest refusal, so a reader filtering on either
    # status sees only its own kind.
    "escalated_no_valid_branch",
    # The wall-clock ceiling. Its own status rather than folded into
    # `escalated_round_cap`: a run that ran out of rounds converged badly, a
    # run that ran out of time may have been converging fine. Answering "why
    # did this stop" with the wrong one sends the reader at the wrong problem.
    "escalated_deadline",
    # A malformed ticket never started work. It is not an escalation: nothing
    # was built, nothing was reviewed, and there is no candidate to judge. It
    # gets its own status for the same reason "could not run" does not share
    # an outcome with "unverified".
    "ticket_invalid",
    # The operator stopped the run. Written by the CLI, which is where the
    # interrupt arrives; not an escalation, because nothing was judged.
    "interrupted",
    # An investigation finished its report. Nothing was built, so there is
    # nothing to approve; a person reads the report.
    "report_ready",
    # The run reached its working allowance in checkpoint mode: its work is
    # saved, and a person may approve more and continue it (resumable).
    "paused_budget",
    # A plan limit (or an expired sign-in) stopped a role on a subscription
    # plan: its work is saved, and it continues on the plan after the limit
    # resets, or on API keys if a person authorises that (resumable).
    "paused_limit",
    # An agent used every model request its call may make without finishing
    # (``plan_role.RequestBoundReached``). Not a harness fault and not the
    # connection's: its work is saved in a checkpoint, and `harness resume`
    # continues that agent, under the bound in force then (resumable).
    "escalated_request_bound",
    # The run paused before sending (harness.subscription.request_limit): its
    # model-request limit was used, or a resume was about to make a call its
    # approved plan does not hold. Its work is saved; it continues when the
    # person approves the larger resume (resumable).
    "paused_scope",
    # A loop run (harness.loop.engine) the owner paused: it stopped at the
    # next safe point after a state checkpoint and resumes from it (resumable).
    "paused_by_owner",
    # An optimisation or refinement loop converged below its target. The best
    # verified artifact is kept with its comparison; nothing is offered as met.
    "target_unmet",
    # The optional Library storage limit stopped further writes; finished work is kept and
    # the run can resume after space is freed or the limit is raised.
    "storage_limit_reached",
    # A loop stopped on something outside the work: an environment or tool
    # defect, missing data or compute, inaccessible sources, or a failed
    # continuation check. Its detail names it (`loop_outcome`).
    "blocked_external",
]


# Turns a select or merge the pipeline cannot act on into a revise, applying
# the gate's own reviewer rules (reviewer_findings()) so this and the gate
# cannot disagree. The gate still judges whatever this lets through.
#   * merge is refused whole: nothing combines branches, so its plan goes to
#     the next round as revision instructions.
#   * select naming only branches the reviewer rules refuse becomes revise
#     (on the last round, the round cap's escalation); naming several
#     approvable branches becomes revise too (picking one would be list order);
#     exactly one approvable branch goes on alone.
# Returns: The decision to act on (a select naming nothing built is returned as
#   it is, for the escalation that follows).
# Side effects: Records selection_refused events.
def _refuse_unactionable_selection(
    decision: SynthesisDecision, reviewable: Sequence[BuildResult],
    outcomes: Sequence[ConsensusOutcome], *, config: PipelineConfig,
    audit: AuditLog, ticket: Ticket, round_no: int,
) -> SynthesisDecision:
    if decision.action not in ("select", "merge"):
        return decision

    # Records the refusal and returns the revise decision that replaces it.
    def refuse(reason, branches, detail) -> SynthesisDecision:
        audit.record(events.SelectionRefused(
            ticket_id=ticket.id, round=round_no, reason=reason,
            branches=list(branches), detail=detail,
        ))
        return SynthesisDecision(
            action="revise", rationale=decision.rationale,
            revision_instructions=(decision.revision_instructions
                                   or f"(the selection was refused: {detail})"),
        )

    if decision.action == "merge":
        return refuse(
            "merge_not_supported", decision.selected_branches,
            "merge is not implemented: nothing combines branches, and the gate "
            "can only judge one; the merge plan is carried into the next round",
        )

    named = [b for b in reviewable if b.branch in set(decision.selected_branches)]
    if not named:
        # No branch this round produced. The escalation below says so.
        return decision
    by_branch = {o.branch: o for o in outcomes}
    failing = {
        b.branch: [f.detail for f in reviewer_findings(by_branch[b.branch]) if not f.passed]
        for b in named
    }
    refused = [b.branch for b in named if failing[b.branch]]
    approvable = [b.branch for b in named if not failing[b.branch]]
    if refused:
        detail = "; ".join(f"{branch}: {', '.join(failing[branch])}"
                           for branch in refused)
        audit.record(events.SelectionRefused(
            ticket_id=ticket.id, round=round_no, reason="not_approved",
            branches=refused, detail=detail,
        ))
        if not approvable:
            return SynthesisDecision(
                action="revise", rationale=decision.rationale,
                revision_instructions=(decision.revision_instructions
                                       or f"(the selection was refused: {detail})"),
            )
    if len(approvable) > 1:
        return refuse(
            "several_branches", approvable,
            f"select named {len(approvable)} approvable branches; it may name one, "
            "and taking the first would be build order choosing",
        )
    return decision.model_copy(update={"selected_branches": tuple(approvable)})


CandidateState = Literal["eligible", "failed_check", "blocked", "check_incomplete", "incomplete"]


# One candidate's standing before selection: eligible, failed a check,
# blocked, check incomplete, or incomplete, with the reasons.
@dataclass(frozen=True)
class CandidateStatus:
    branch: str
    candidate_id: str
    builder_id: str
    state: CandidateState
    reasons: tuple[str, ...]

    # Returns: True when the state is "eligible".
    @property
    def eligible(self) -> bool:
        return self.state == "eligible"

    # Returns: The candidate's standing as the audit event carries it.
    def record(self) -> dict:
        return {"branch": self.branch, "candidate_id": self.candidate_id,
                "builder_id": self.builder_id, "state": self.state,
                "reasons": list(self.reasons)}


# Decides whether a candidate may be selected, in code, not the coordinator's
# view. Of the checks the gate requires (gate.required_checks): failing tests,
# a failed regression (efficacy) check and secret-shaped strings in the diff
# are failures; blocking specialist failures are failures too. A reviewer rule
# refusing it (or no review) blocks it; a required specialist check that could
# not complete makes it check_incomplete; a builder that stopped early makes it
# incomplete. The gate's other checks run on the selected candidate later.
# Returns: The CandidateStatus: the first of failed_check, blocked,
#   check_incomplete, incomplete, else eligible, with every reason kept.
def candidate_status(build: BuildResult, outcome: ConsensusOutcome | None, gate: GateConfig,
                     changes: Sequence[RequirementChange] = (),
                     specialist_failures: Sequence[str] = (),
                     specialist_incomplete: Sequence[str] = ()) -> CandidateStatus:
    failed: list[str] = []
    # The checks the gate is configured to require, and only those: the
    # standing the pipeline acts on and the gate's verdict must not differ.
    required = set(gate.required_checks)
    if "tests" in required and not build.test_results.passed:
        failed.append("tests: " + _tests_detail(build.test_results))
    ok, why = efficacy_check_result(build, gate, changes)
    if "efficacy" in required and not ok:
        failed.append("regression check: " + why)
    if "secrets_scan" in required and scan_secrets(build.gate_diff.patch):
        failed.append("secret scan: secret-shaped strings in the diff")
    # A blocking specialist's reproduced failure on this revision. Only a
    # profile whose authority is blocking puts one here, never a finding's
    # severity (harness.specialists.runners).
    failed += list(specialist_failures)
    blocks = ([f.detail for f in reviewer_findings(outcome) if not f.passed]
              if outcome is not None else ["not reviewed"])
    unchecked = [f"check incomplete: {u}" for u in specialist_incomplete]
    reasons = [*failed, *(f"review: {b}" for b in blocks), *unchecked]
    if build.incomplete:
        reasons.append("incomplete: the builder stopped before finishing (" + build.incomplete + ")")
    state: CandidateState = ("failed_check" if failed else "blocked" if blocks
                             else "check_incomplete" if unchecked
                             else "incomplete" if build.incomplete else "eligible")
    return CandidateStatus(branch=build.branch, candidate_id=build.candidate_id,
                           builder_id=build.builder_id, state=state, reasons=tuple(reasons))


# Returns: The build with the smallest shipping diff, then the lowest
#   candidate id, then branch (stable).
def tie_break(builds: Sequence[BuildResult]) -> BuildResult:
    return min(builds, key=lambda b: (b.gate_diff.lines_changed, b.candidate_id, b.branch))


_STATE_ORDER = {"eligible": 0, "blocked": 1, "check_incomplete": 2, "incomplete": 3,
                "failed_check": 4}


# Returns: The repair baseline when the coordinator named none usable: among
#   candidates with a commit and a non-empty diff, the closest to eligible by
#   state, then passing tests, fewest failing tests, fewest reasons, then
#   candidate id; None when no candidate changed anything.
def fallback_baseline(builds: Sequence[BuildResult],
                      statuses: Sequence[CandidateStatus]) -> BuildResult | None:
    usable = [(b, s) for b, s in zip(builds, statuses)
              if b.commit_sha and b.gate_diff.lines_changed > 0]
    if not usable:
        return None
    return min(usable, key=lambda bs: (
        _STATE_ORDER[bs[1].state], not bs[0].test_results.passed,
        len(bs[0].test_results.failing_tests), len(bs[1].reasons), bs[0].candidate_id))[0]


_FINDING_CHARS = 2000


# Returns: What the next round's builders are told about this round, from the
#   records: each candidate's state and reasons, failing tests, and every
#   blocking reviewer's reasoning and witness, each long text shortened with a
#   marker.
def repair_findings(builds: Sequence[BuildResult], statuses: Sequence[CandidateStatus],
                    outcomes: Sequence[ConsensusOutcome], round_no: int) -> str:
    # Returns: text cut to _FINDING_CHARS with a marker saying how long it was.
    def clip(text: str) -> str:
        text = text.strip()
        return text if len(text) <= _FINDING_CHARS else (
            text[:_FINDING_CHARS] + f" [shortened from {len(text):,} characters]")

    parts = []
    by_branch = {o.branch: o for o in outcomes}
    for b, s in zip(builds, statuses):
        lines = [f"Candidate {b.candidate_id} (round {round_no}): {s.state.replace('_', ' ')}"]
        lines += [f"  - {r}" for r in s.reasons]
        if b.test_results.failing_tests:
            lines.append("  Failing tests: " + ", ".join(b.test_results.failing_tests))
        o = by_branch.get(b.branch)
        for v in (o.verdicts if o else ()):
            if v.verdict is Verdict.BLOCK:
                lines.append("  A reviewer blocked it: " + clip(v.reasoning))
                w = v.evidence
                if w is not None:
                    lines.append(f"  Its witness: {clip(w.claim)} Run: {clip(w.command)} "
                                 f"Observed: {clip(w.observed)}")
        parts.append("\n".join(lines))
    return "\n\n".join(parts)


# Returns: A dependency check refusal as the gate's finding says it, cut to
#   _FINDING_CHARS with a marker.
def _dependency_words(answer: DependencyAssessment) -> str:
    said = [*answer.findings, *(f"could not assess {p}" for p in answer.unknown_packages)]
    text = (f"risk {answer.risk}" if answer.risk else "refused") + (
        ": " + "; ".join(said) if said else "")
    return text if len(text) <= _FINDING_CHARS else (
        text[:_FINDING_CHARS] + f" [shortened from {len(text):,} characters]")


# Returns: Each dependency change as the check's record says it ("added name
#   spec (manifest)").
def _dependency_specs(changes) -> list[str]:
    return [f"{'added' if d.added else 'removed'} "
            + " ".join(x for x in (d.name, d.spec) if x) + f" ({d.manifest})" for d in changes]


# Returns: A dependency check refusal as the next round's builders read it:
#   the changes judged, its findings, the packages it could not assess and its
#   notes.
def _refusal_lines(answer: DependencyAssessment, build: BuildResult, specs: Sequence[str],
                   round_no: int) -> str:
    lines = [f"The dependency check refused the dependency changes of candidate "
             f"{build.candidate_id} (round {round_no})"
             + (f", risk {answer.risk}" if answer.risk else "") + "."]
    if specs:
        lines.append("Dependency changes it judged:")
        lines += [f"  - {s}" for s in specs]
    if answer.findings:
        lines.append("What it found, in its words:")
        lines += [f"  - {f}" for f in answer.findings]
    if answer.unknown_packages:
        lines.append("Packages it could not assess: " + ", ".join(answer.unknown_packages))
    if answer.notes:
        lines.append("Its notes (not why it refused): " + "; ".join(answer.notes))
    if not answer.findings and not answer.unknown_packages:
        lines.append("It gave no reason beyond its refusal.")
    return "\n".join(lines)


# Asks the dependency check about these changes at most once per run: the
# check is shown only the changes, so an answer for the same changes is reused
# (an unanswered check is not kept and is asked again).
# Returns: (the answer or None, the round whose call gave it; 0 when asked
#   now).
async def _assess_dependencies(stages, diff, changes, answers: dict, round_no: int
                               ) -> tuple[DependencyAssessment | None, int]:
    key = tuple((d.added, d.name, d.spec, d.manifest) for d in changes)
    if key in answers:
        return answers[key][1], answers[key][0]
    answer = _assessment(await stages.dependency_check(diff))
    if answer is not None:
        answers[key] = (round_no, answer)
    return answer, 0


# Checks a revision's repair baseline's dependency changes before the next
# round, since the gate checks only a selected candidate and a refusal found
# on the last round could no longer be sent back. Asked only when the
# baseline changes a manifest and a dependency stage exists; a failed check
# (other than a budget stop) decides nothing.
# Returns: The chain, with the refusal added to its findings when the check
#   refused; unchanged otherwise.
# Errors: Re-raises budget errors.
# Side effects: Records dependency_check (when baseline); releases a held
#   resume note for the dependency check.
async def _baseline_dependencies(chain: Chain, reviewable: Sequence[BuildResult], *, stages,
                                 audit: AuditLog, ticket: Ticket, round_no: int,
                                 answers: dict) -> Chain:
    base = next((b for b in reviewable if chain.branch and b.branch == chain.branch), None)
    changes = (extract_dependency_changes(base.gate_diff.patch, deps_reader_of(base))
               if base is not None else [])
    if base is None or not changes or stages.dependency_check is None:
        return chain
    specs = _dependency_specs(changes)
    try:
        answer, same = await _assess_dependencies(stages, base.gate_diff, changes, answers,
                                                  round_no)
    except Exception as exc:
        if find_budget_error(exc) is not None:
            raise
        # Not the gate: a check that failed here decides nothing and stops
        # nothing. Its call is on the record as failed; the gate asks again.
        return chain
    if answer is None:
        return chain
    audit.record(events.DependencyCheck(
        ticket_id=ticket.id, round=round_no, branch=base.branch,
        changes=[d.name for d in changes], approved=answer.approved,
        candidate_id=base.candidate_id, specs=specs, risk=answer.risk,
        findings=list(answer.findings), unknown_packages=list(answer.unknown_packages),
        notes=list(answer.notes), when="baseline", same_as_round=same, outcome=answer.outcome))
    if answer.approved or answer.incomplete:
        # Could not complete is not a finding against the change: the gate,
        # which asks again when it checks this change, says it as such.
        return chain
    # A check asked again on resume because its earlier answer could not
    # complete: its refusal is a new input for the builders from here on.
    from harness.agents import resume_notes

    resume_notes.release(audit, Role.DEPENDENCY_CHECK.value,
                         "its answer, a refusal, is given to the next round's builders")
    said = _refusal_lines(answer, base, specs, round_no) + (
        "\nThis round starts from that candidate: fix its dependency manifests so these "
        "findings no longer apply (or drop a dependency the task does not need), as well as "
        "what the findings above name.")
    return dataclasses.replace(chain, findings=f"{chain.findings}\n\n{said}".strip())


# Decides whether a gate refusal of the selected candidate goes back to its
# builders: only when every failure except human approval is in
# BUILDER_FIXABLE_GATE_CHECKS, a dependency refusal was an answered refusal (not
# incomplete), an acceptance refusal was a failed test (not no result), the
# efficacy check was not a harness fault, a round remains and the candidate has
# a commit.
# Returns: (instructions, findings) for the next round, or None when the
#   refusal ends the run.
def _sent_back(gate_result, answer: DependencyAssessment | None, build: BuildResult,
               specs: Sequence[str], *, round_no: int, max_rounds: int,
               harness_fault: bool, acceptance: tuple[bool | None, str] | None = None,
               acceptance_findings: Sequence[str] = ()) -> tuple[str, str] | None:
    from harness.decide import acceptance_gate

    failed = {f.check for f in gate_result.failures} - {"human_approval"}
    deps = "required_check:dependency_scan" in failed
    tests = acceptance_gate.FINDING in failed
    if (not failed or not failed <= BUILDER_FIXABLE_GATE_CHECKS
            or (deps and (answer is None or answer.approved or answer.incomplete))
            or (tests and (acceptance is None or acceptance[0] is not False))
            or harness_fault or round_no >= max_rounds or not build.commit_sha):
        return None
    if not deps:
        findings = "\n".join(
            [f"The acceptance tests failed on candidate {build.candidate_id} (round {round_no}):",
             *(f"  - {x}" for x in acceptance_findings)])
        return acceptance_gate.INSTRUCTIONS, findings
    findings = _refusal_lines(answer, build, specs, round_no)
    instructions = (
        "The final checks refused the selected change only because the dependency check "
        "did not approve its dependency changes; every review and every other check passed "
        "it. This round starts from that change. Fix its dependency manifests so the "
        "dependency check's findings no longer apply (for example pin or bound each named "
        "package to a release it accepts, or drop a dependency the task does not need), keep "
        "the rest of the change as it is, and keep its tests passing. What it found is "
        "under FINDINGS FROM THE LAST ROUND.")
    if tests:
        findings += "\n" + "\n".join(
            [f"The acceptance tests also failed on candidate {build.candidate_id}:",
             *(f"  - {x}" for x in acceptance_findings)])
        instructions += " " + acceptance_gate.INSTRUCTIONS
    return instructions, findings


# Applies the selection rules to the coordinator's answer. With eligible
# candidates: the coordinator's named one stands; otherwise the only one, or
# the tie-break (also when the answer was not valid). Coordinator concerns
# about eligible candidates are recorded, never a block.
# Returns: A select of one branch, recorded as candidate_selected with its
#   basis; or, with no eligible candidate, a revise (recording any selection of
#   ineligible branches as refused).
def _select_by_policy(decision: SynthesisDecision, reviewable: Sequence[BuildResult],
                      statuses: Sequence[CandidateStatus], eligible: Sequence[BuildResult],
                      *, audit: AuditLog, ticket: Ticket, round_no: int) -> SynthesisDecision:
    # A concern the coordinator names is recorded and shown with the
    # candidate. It is not a block: blocking is the reviewers' and the gate's
    # authority, and giving the coordinator a veto is a policy decision not
    # taken (docs/workflows.md, Execution).
    flagged = {br: why for br, why in decision.concerns if br in {b.branch for b in eligible}}
    for b in eligible:
        if b.branch in flagged:
            audit.record(events.CoordinatorConcern(
                ticket_id=ticket.id, round=round_no, branch=b.branch,
                candidate_id=b.candidate_id, concern=flagged[b.branch][:2000]))
    pool = list(eligible)
    if pool:
        names = {b.branch for b in pool}
        named = [br for br in decision.selected_branches if br in names]
        if decision.action == "select" and named:
            pick = next(b for b in pool if b.branch == named[0])
            basis = "only_eligible" if len(eligible) == 1 else "coordinator"
            detail = ""
        elif len(pool) == 1:
            pick, basis = pool[0], "only_eligible"
            detail = f"the coordinator answered {decision.action}"
        elif not decision.answered:
            # No valid answer: the tie-break decides, and says why it had to.
            pick, basis = tie_break(pool), "fallback"
            detail = f"the coordinator gave no valid answer ({decision.rationale[:200]})"
        else:
            pick, basis = tie_break(pool), "tie_break"
            detail = (f"{len(pool)} eligible candidates and the coordinator answered "
                      f"{decision.action}, naming none: no preference")
        if pick.branch in flagged:
            detail = (detail + "; " if detail else "") + "the coordinator raised a concern about it (recorded)"
        audit.record(events.CandidateSelected(
            ticket_id=ticket.id, round=round_no, branch=pick.branch,
            candidate_id=pick.candidate_id, basis=basis, detail=detail))
        return SynthesisDecision(action="select", selected_branches=(pick.branch,),
                                 rationale=decision.rationale)
    if decision.action == "select" and decision.selected_branches:
        failing = {s.branch: s for s in statuses}
        refused = [br for br in decision.selected_branches if br in failing]
        if refused:
            audit.record(events.SelectionRefused(
                ticket_id=ticket.id, round=round_no, reason="not_eligible", branches=refused,
                detail="; ".join(f"{br}: {', '.join(failing[br].reasons)}" for br in refused)))
    return SynthesisDecision(action="revise", rationale=decision.rationale,
                             revision_instructions=decision.revision_instructions,
                             repair_baseline=decision.repair_baseline)


# Returns: The next round's shared baseline Chain: the coordinator's named
#   candidate when it changed something, else fallback_baseline(), else the
#   task base; with the round's repair_findings(). Recorded as
#   repair_baseline either way.
def _repair_chain(decision: SynthesisDecision, reviewable: Sequence[BuildResult],
                  statuses: Sequence[CandidateStatus], outcomes: Sequence[ConsensusOutcome],
                  *, audit: AuditLog, ticket: Ticket, round_no: int) -> Chain:
    findings = repair_findings(reviewable, statuses, outcomes, round_no)
    by_branch = {b.branch: b for b in reviewable}
    named = by_branch.get(decision.repair_baseline)
    if named is not None and named.commit_sha and named.gate_diff.lines_changed > 0:
        base, chosen_by, detail = named, "coordinator", ""
    else:
        base = fallback_baseline(reviewable, statuses)
        chosen_by = "fallback" if base is not None else "task_base"
        detail = (f"the coordinator named {decision.repair_baseline!r}, which is not a usable "
                  "candidate from this round" if decision.repair_baseline
                  else "the coordinator named no baseline")
        if base is None:
            detail = "no candidate changed anything, so the next round starts from the task base"
    task_base = reviewable[0].base_ref if reviewable else ""
    audit.record(events.RepairBaseline(
        ticket_id=ticket.id, round=round_no,
        branch=base.branch if base else "", candidate_id=base.candidate_id if base else "",
        commit=base.commit_sha if base else task_base, chosen_by=chosen_by, detail=detail))
    return Chain(base_ref=(base.commit_sha if base else task_base),
                 branch=base.branch if base else "",
                 families=base.authoring_families if base else frozenset(),
                 findings=findings,
                 lineage=(base.lineage or (base.family,)) if base else ())


# Admits a round on its expected cost (ledger.round_estimate(): the costliest
# completed round of this run and those it continues, else an equal share of
# what is left for the rounds still allowed), compared with what is left of the
# working allowance (ledger.left(), the same base). Skipped for a ledger without
# estimates and for a run whose chains hold no paid entry.
# Errors: Raises BudgetExceeded ("run", stage build) when less is left than the
#   estimate: nothing of the round is sent.
# Side effects: Records round_admission.
def _admit_round(ledger, audit, ticket, round_no: int, config) -> None:
    if not hasattr(ledger, "round_estimate"):
        return
    from harness.agents import chain as chain_mod
    from harness.subscription.policy import current

    chains = current().chains
    if chains and not chain_mod.has_api(chains):
        # No paid entry in any chain: there is no dollar cost to admit a round on.
        return
    key = f"{ticket.id}/{round_no}"
    ledger.start_round(key)
    estimate, basis = ledger.round_estimate(
        key=key, rounds_left=config.max_rounds - round_no + 1)
    left = ledger.left()
    ok = left + 1e-9 >= estimate
    audit.record(events.RoundAdmission(
        ticket_id=ticket.id, round=round_no, estimate_usd=round(estimate, 4), basis=basis,
        left_usd=round(left, 4), admitted=ok))
    if not ok:
        raise BudgetExceeded("run", ledger.committed(), ledger.run_usd_ceiling, "USD",
                             stage="build", detail=(
                                 f"round {round_no} is expected to cost ${estimate:.2f} "
                                 f"({basis}), and ${max(left, 0):.2f} of the working allowance "
                                 "is left"))


# Admits the round's API builders together (ledger.open_batch(), shrinkable).
# Returns: The batch, or None when the ledger has no batches, there are no
#   approaches, or any builder runs on a plan (each admitted on its own).
# Side effects: Records calls_not_admitted when fewer builders fit.
def _open_build_batch(ledger, audit, ticket, round_no: int, config, approaches):
    if not hasattr(ledger, "open_batch") or not approaches:
        return None
    from harness.subscription.policy import current

    if any(current().backend_for(Role.BUILDER.value, b.llm.model) == "plan"
           for b in config.builders[:len(approaches)]):
        # A builder on the plan holds no dollars; one on API keys is
        # admitted on its own when it starts (or when a plan limit moves it).
        return None
    batch = ledger.open_batch(
        stage="build", roles=("builder",),
        models=[b.llm.model for b in config.builders[:len(approaches)]],
        size=len(approaches), shrinkable=True)
    if batch.size < len(approaches):
        audit.record(events.CallsNotAdmitted(
            role=Role.BUILDER, stage="build", ticket_id=ticket.id, round=round_no,
            wanted=len(approaches), admitted=batch.size,
            detail=(f"{batch.size} of {len(approaches)} builders started: each holds "
                    f"${batch.share:.2f}, and a builder needs a ceiling of at least "
                    f"${batch.minimum:.2f} ({batch.minimum_basis}) plus ${batch.overshoot:.2f} "
                    f"for one request beyond it")))
    return batch


# Records one budget or plan stop the way every other terminal path is: a
# request-bound stop and a scope pause have their own records; a plan limit
# (or an API allowance that ran out after one, at a stage boundary) pauses as
# paused_limit; in checkpoint mode a spending stop pauses as paused_budget;
# otherwise budget_exceeded. A pause writes a checkpoint beside the record.
# Side effects: Writes the ticket outcome (and checkpoint); sets
#   stop.recorded so the CLI does not record it again. The caller still
#   raises.
def _record_budget_stop(audit, ticket, stop, *, round_no, stage, rounds_used, ledger=None):
    from harness.record import checkpoints

    if getattr(stop, "scope", "") == "person":
        conclude(audit, TicketOutcome(ticket_id=ticket.id, status="blocked_external",
                                      rounds_used=rounds_used, escalation=str(stop)))
        stop.recorded = True
        return
    if getattr(stop, "scope", "") == "storage":
        conclude(audit, TicketOutcome(ticket_id=ticket.id, status="storage_limit_reached",
                                      rounds_used=rounds_used, escalation=str(stop)))
        stop.recorded = True
        return
    if request_bound_stop(stop):
        record_request_bound(audit, ticket.id, stop, round_no=round_no, stage=stage,
                             rounds_used=rounds_used, ledger=ledger)
        return
    if scope_stop(stop):
        record_scope_pause(audit, ticket.id, stop, round_no=round_no, stage=stage,
                           rounds_used=rounds_used, ledger=ledger)
        return
    # A plan limit always pauses, whatever the spending mode: its work is
    # saved and it continues on the plan or, if authorised, on API keys.
    plan_limit = hasattr(stop, "checkpoint_extra")
    extra = stop.checkpoint_extra() if plan_limit else None
    from harness.subscription.policy import current

    held = current().limit_pause(stage=stage) if not plan_limit else None
    if held is not None:
        # The API allowance after a plan limit ran out at a stage boundary:
        # paused on the plan's limit, to go on on the plan when it resets.
        extra = held.checkpoint_extra()
        plan_limit = True
    paused = (plan_limit or checkpoints.MODE.get() == "checkpoint") \
        and checkpoints.RUN_DIR.get() is not None
    if paused:
        write_checkpoint(audit, ticket.id, round_no, stage, str(stop), ledger, extra=extra)
    conclude(audit, TicketOutcome(
        ticket_id=ticket.id,
        status=("paused_limit" if plan_limit and paused else
                "paused_budget" if paused else "budget_exceeded"),
        rounds_used=rounds_used,
        budget=BudgetStop(stage=stage, detail=str(stop), round=round_no),
    ))
    # So the CLI, which catches the same exception on its way out, does not
    # record the stop a second time under a different shape.
    stop.recorded = True


# Returns: True when a stop is an agent that used its whole request bound
#   (scope "request_bound" and a checkpoint_extra method), read from the
#   object so this module needs no subscription import.
def request_bound_stop(stop) -> bool:
    return getattr(stop, "scope", "") == "request_bound" and hasattr(stop, "checkpoint_extra")


# Returns: True when a stop is the run pausing before sending at its request
#   limit or outside a resume's approved plan (scope request_limit or
#   resume_scope, with checkpoint_extra and a string reason).
def scope_stop(stop) -> bool:
    return getattr(stop, "scope", "") in ("request_limit", "resume_scope") \
        and hasattr(stop, "checkpoint_extra") and isinstance(getattr(stop, "reason", None), str)


# Records a pause before sending: a checkpoint saying which call and why (when
# a run directory is set), then the ticket's paused_scope outcome, which
# `harness resume --approve-larger` continues. Not a spending stop.
# Returns: The outcome.
# Side effects: Sets stop.recorded.
def record_scope_pause(audit, ticket_id: str, stop, *, round_no: int, stage: str | None,
                       rounds_used: int, ledger=None) -> TicketOutcome:
    from harness.record import checkpoints

    if checkpoints.RUN_DIR.get() is not None:
        write_checkpoint(audit, ticket_id, round_no, stage or "", str(stop), ledger,
                         extra=stop.checkpoint_extra())
    outcome = conclude(audit, TicketOutcome(
        ticket_id=ticket_id, status="paused_scope", rounds_used=rounds_used,
        escalation=str(stop)))
    stop.recorded = True
    return outcome


# Records an agent that used its whole request bound: a checkpoint of where it
# stopped (from stop.checkpoint_extra(), when a run directory is set), then the
# escalated_request_bound outcome, which `harness resume` continues. No budget
# event.
# Returns: The outcome.
# Side effects: Sets stop.recorded.
def record_request_bound(audit, ticket_id: str, stop, *, round_no: int, stage: str | None,
                         rounds_used: int, ledger=None) -> TicketOutcome:
    from harness.record import checkpoints

    extra = stop.checkpoint_extra()
    if checkpoints.RUN_DIR.get() is not None:
        write_checkpoint(audit, ticket_id, round_no, stage or "", str(stop), ledger, extra=extra)
    outcome = conclude(audit, TicketOutcome(
        ticket_id=ticket_id, status="escalated_request_bound", rounds_used=rounds_used,
        escalation=str(stop),
        escalated=Escalation(reason="request_bound", detail=str(stop)[:500])))
    stop.recorded = True
    return outcome


# Writes the checkpoint a paused run leaves (harness.record.checkpoints): what
# it spent by stage, the envelope and working allowance, the workflow digest,
# the active time used, and extra (default kind "spending"); then records
# budget_checkpoint. Written before the outcome, so an outcome never points to a
# missing checkpoint.
# Returns: The checkpoint's id, sha256 and path.
def write_checkpoint(audit, ticket_id: str, round_no: int, stage: str, detail: str,
                     ledger=None, extra: dict | None = None) -> dict:
    from harness.record import checkpoints

    run_dir = checkpoints.RUN_DIR.get()
    envelope = checkpoints.ENVELOPE.get()
    snap = ledger.summary() if ledger is not None and hasattr(ledger, "summary") else {}
    deadline = checkpoints.DEADLINE.get()
    payload = {"ticket_id": ticket_id, "round": round_no, "stage": stage, "detail": detail,
               "spend": snap, "envelope_usd": envelope,
               "working_usd": getattr(ledger, "run_usd_ceiling", 0.0) if ledger else 0.0,
               "workflow_sha256": checkpoints.WORKFLOW_SHA.get(),
               # Active time used, the runs this one continues included: the
               # resumed run starts its clock here (time paused does not count).
               "deadline": ({"seconds": deadline.seconds, "used": round(deadline.elapsed(), 1)}
                            if deadline is not None else {}),
               **(extra or {"kind": "spending"})}
    cp = checkpoints.write(run_dir, payload)
    audit.record(events.BudgetCheckpoint(
        ticket_id=ticket_id, round=round_no,
        stage=stage if stage in typing.get_args(Stage) else None,
        checkpoint_id=cp["checkpoint_id"],
        sha256=cp["sha256"], path=cp["path"], detail=detail[:500],
        recorded_usd=float(snap.get("usd", 0.0) or 0.0), envelope_usd=envelope,
        working_usd=payload["working_usd"], workflow_sha256=payload["workflow_sha256"],
        unreported_usd=float(snap.get("unreported_usd", 0.0) or 0.0)))
    return cp


# A budget stop reached while a builder worked, with the build saved through
# it (None when no snapshot could be taken).
class BuildStopped(Exception):
    # Stores the stop and the saved build.
    def __init__(self, stop: BudgetExceeded, build: BuildResult | None):
        super().__init__(str(stop))
        self.stop, self.build = stop, build


# A budget stop reached among the round's builders, with every build that was
# saved.
class RoundStopped(Exception):
    # Stores the stop and the saved builds.
    def __init__(self, stop: BudgetExceeded, builds: list[BuildResult]):
        super().__init__(str(stop))
        self.stop, self.builds = stop, builds


# A revision round's shared baseline: every builder starts from base_ref, is
# given findings, and is judged on the cumulative change from the task base.
# families is every family whose code the baseline holds; the candidate built
# on it counts them among its authors (a model's bias toward its own output
# covers the code a line sits on too).
@dataclass(frozen=True)
class Chain:
    base_ref: str
    branch: str
    families: frozenset[str]
    findings: str = ""
    # The baseline's ancestry: the family of every author whose code it
    # holds, earliest first.
    lineage: tuple[str, ...] = ()
    # A revision the person asked for (harness.record.revision): its number,
    # when this is the first round's baseline, the candidate they reviewed;
    # 0 for a repair round's baseline.
    revision: int = 0


# The injected stage functions a ticket runs with (model-backed ones from
# harness.agents.sdk_stages, stand-ins in tests).
@dataclass(frozen=True)
class Stages:
    build: BuildFn
    review: ReviewerFn
    synthesize: SynthFn
    escalate: EscalateFn
    # Produces a sanitized snapshot for (candidate_id, reviewer_slot).
    snapshot_for: SnapshotFn
    # Re-runs a block's witness in a clean snapshot. Returns (outcome,
    # detail), where the outcome is reproduced / witness_passed /
    # inconclusive. Recorded on the verdict; the block counts regardless
    # (harness.decide.gate.DECISION_POLICY).
    verify_evidence: VerifyFn | None = None
    # Assesses dependency changes for supply-chain risk. Injected like every
    # other model-backed stage so pipeline.py stays SDK-free and the routing
    # remains testable without model calls. Called only when a manifest
    # actually changed; the skip is recorded, never inferred.
    dependency_check: DependencyFn | None = None
    # Names each reviewer attempt as a call, and says whether the run being
    # resumed recorded it failing. See `review_branch`.
    review_attempt: AttemptFn | None = None
    # The team's specialists (harness.specialists): acceptance tests before
    # round 1, checks on each candidate, an investigation's report. None when
    # the definition names none.
    specialists: Any = None
    # Told each build before its reviews: the commit they examine is the
    # reviewed build's own, never the working copy's HEAD
    # (harness.review.tree_binding). None for stand-in stages.
    bind_candidate: Any = None


EscalationReason = Literal[
    "gate", "efficacy_could_not_run", "undecided", "no_valid_branch",
    "round_cap", "deadline", "context_overflow", "request_bound",
]

# Which reasons an escalated status may carry. The status is the class of
# ending; the reason is the cause within it, and `escalated_gate` has two
# (the gate refusing the candidate, and the harness failing to assess it),
# kept countable apart because one says the gate works and the other says
# the harness is flaky. A reason outside its status's set is
# refused when the outcome is built, not discovered by a reader later.
_REASONS_FOR: dict[str, frozenset[str]] = {
    "escalated_gate": frozenset({"gate", "efficacy_could_not_run"}),
    "escalated_undecided": frozenset({"undecided"}),
    "escalated_no_valid_branch": frozenset({"no_valid_branch"}),
    "escalated_round_cap": frozenset({"round_cap"}),
    "escalated_deadline": frozenset({"deadline"}),
    "escalated_context_overflow": frozenset({"context_overflow"}),
    "escalated_request_bound": frozenset({"request_bound"}),
}


# Why a ticket was handed to a person (pydantic; the docstring is schema text).
class Escalation(BaseModel):
    """Why a ticket was handed to a human: the cause, and its one-line detail."""

    model_config = ConfigDict(frozen=True)
    reason: EscalationReason
    detail: str


# Which ceiling tripped, and where (pydantic; the docstring is schema text).
class BudgetStop(BaseModel):
    """Which ceiling tripped, and where."""

    model_config = ConfigDict(frozen=True)
    stage: Stage | None
    detail: str
    round: int = 0


# How a ticket ended, as the caller sees it and the log records it (pydantic;
# the docstring is schema text).
class TicketOutcome(BaseModel):
    """How a ticket ended, as the caller sees it and as the log records it.

    A stop carries its cause: an escalated status carries an `Escalation`, a
    budget stop carries a `BudgetStop`, and no other status carries either.
    That is checked here, at construction, so the outcome cannot say one
    thing in `status` and another in the reason a reader displays -- which
    it could when the two were separate events built at separate sites.
    """

    model_config = ConfigDict(frozen=True, arbitrary_types_allowed=True)

    ticket_id: str
    status: TicketStatus
    rounds_used: int
    selected_branches: tuple[str, ...] = ()
    gate: GateResult | None = None
    # The escalation agent's summary for a human. Prose, not the cause.
    escalation: str = ""
    escalated: Escalation | None = None
    budget: BudgetStop | None = None

    # Errors: Raises ValueError unless an escalated status carries an Escalation
    #   with one of its allowed reasons, no other status carries one, and exactly
    #   budget_exceeded, paused_budget and paused_limit carry a BudgetStop.
    # Returns: self.
    @model_validator(mode="after")
    def _cause_matches_status(self) -> TicketOutcome:
        allowed = _REASONS_FOR.get(self.status)
        if allowed is not None:
            if self.escalated is None:
                raise ValueError(
                    f"status {self.status!r} needs an Escalation carrying one of "
                    f"{sorted(allowed)}, and has none")
            if self.escalated.reason not in allowed:
                raise ValueError(
                    f"status {self.status!r} cannot carry reason "
                    f"{self.escalated.reason!r}; one of {sorted(allowed)}")
        elif self.escalated is not None:
            raise ValueError(
                f"status {self.status!r} is not an escalation and cannot carry "
                f"reason {self.escalated.reason!r}")
        if (self.status in ("budget_exceeded", "paused_budget", "paused_limit")) \
                != (self.budget is not None):
            raise ValueError(
                "budget_exceeded, paused_budget and paused_limit carry a BudgetStop and "
                "nothing else does; "
                f"got status {self.status!r} with budget={self.budget!r}")
        return self


# Records how a ticket ended and returns the same outcome. The only place an
# events.TicketOutcome is built, so the recorded status cannot disagree with
# the returned one; escalated and budget_exceeded events are built here from
# the outcome's cause, cause first.
# Returns: outcome.
def conclude(audit: AuditLog, outcome: TicketOutcome) -> TicketOutcome:
    if outcome.escalated is not None:
        audit.record(events.Escalated(
            ticket_id=outcome.ticket_id, reason=outcome.escalated.reason,
            detail=outcome.escalated.detail, rounds=outcome.rounds_used,
        ))
    if outcome.budget is not None:
        audit.record(events.BudgetExceeded(
            ticket_id=outcome.ticket_id, round=outcome.budget.round,
            stage=outcome.budget.stage, detail=outcome.budget.detail,
        ))
    audit.record(events.TicketOutcome(
        ticket_id=outcome.ticket_id, status=outcome.status,
        rounds_used=outcome.rounds_used,
    ))
    return outcome


# Returns: A new run id, "run-" and 12 hex characters.
def new_run_id() -> str:
    return f"run-{uuid.uuid4().hex[:12]}"


# Returns: coro's result, awaited while holding sem.
async def _acquired(sem: asyncio.Semaphore, coro):
    async with sem:
        return await coro


# Awaits coro; when it raises, notes the time in failed_at keyed by the
# exception's id, so a record written after the gathered siblings finish still
# carries when it failed.
# Returns: coro's result.
# Errors: Re-raises coro's exception.
async def _timed(coro, failed_at: dict[int, datetime]):
    try:
        return await coro
    except BaseException as exc:
        failed_at[id(exc)] = datetime.now(UTC)
        raise


# Binds each candidate to its commit (stages.bind_candidate) and runs every
# branch's blind review in parallel.
# Returns: One result per branch: its verdicts or the exception it raised.
async def _review_all(reviewable, ticket, config, stages, round_no, audit, failed_at):
    bind = getattr(stages, "bind_candidate", None)
    for b in reviewable if bind is not None else ():
        bind(b)
    return await asyncio.gather(
        *(
            _timed(review_branch(
                ticket=ticket, build=b, config=config, reviewer=stages.review,
                snapshot_for=stages.snapshot_for, round_no=round_no,
                verify_evidence=stages.verify_evidence,
                on_substitution=_record_substitution(audit, ticket, round_no, b),
                on_invalid=_record_invalid(audit, ticket, round_no, b),
                attempt=stages.review_attempt,
            ), failed_at)
            for b in reviewable
        ),
        return_exceptions=True,
    )


# Runs one builder per approach in parallel (at most concurrency at once),
# each in its own worktree.
# Returns: The builds that finished.
# Errors: Raises RoundStopped (with every saved build) when any builder hit a
#   budget stop; ExceptionGroup when every builder failed.
# Side effects: Records builder_dropped for each builder lost while others
#   survived.
async def _build_all(
    *,
    ticket: Ticket,
    approaches: Sequence[Approach],
    round_no: int,
    instructions: str,
    stages: Stages,
    concurrency: int,
    audit: AuditLog,
    chain: Chain | None = None,
) -> list[BuildResult]:
    sem = asyncio.Semaphore(concurrency)
    failed_at: dict[int, datetime] = {}

    # Runs one approach's build under the semaphore, noting when it failed.
    async def one(approach: Approach) -> BuildResult:
        return await _timed(
            _acquired(sem, stages.build(ticket, approach, round_no, instructions,
                                        chain)),
            failed_at)

    results = await asyncio.gather(
        *(one(a) for a in approaches), return_exceptions=True
    )
    builds = [r for r in results if isinstance(r, BuildResult)]
    stopped = [r for r in results if isinstance(r, BuildStopped)]
    builds += [s.build for s in stopped if s.build is not None]
    failures = [r for r in results if isinstance(r, BaseException) and not isinstance(r, BuildStopped)]

    # A budget stop ends the run whether or not other builders survived it:
    # continuing would spend the remaining stages against an exhausted ceiling.
    # What every builder saved is handed back with it, to be recorded first.
    stop = stopped[0].stop if stopped else None
    for failure in failures:
        stop = stop or find_budget_error(failure)
    if stop is not None:
        raise RoundStopped(stop, builds)

    if not builds:
        raise ExceptionGroup(
            "every builder failed",
            [f if isinstance(f, Exception) else RuntimeError(str(f)) for f in failures],
        )

    # Some failed, some survived. The run continues with fewer candidates, and
    # each lost builder is recorded, so one lost to exhausted retries is told
    # apart from one never configured. Reviewer diversity is the point of the
    # fan-out; losing part of it silently is a degradation worth counting.
    for failure in failures:
        audit.record(events.BuilderDropped(
            # When the builder failed, not when its surviving peers finished.
            ts=failed_at[id(failure)],
            ticket_id=ticket.id, round=round_no,
            detail=f"{type(failure).__name__}: {failure}"[:300],
            surviving=len(builds), configured=len(approaches),
        ))
    return builds


# Names which exemption let this candidate past the efficacy check, for the
# run-over-run counts grouped by it.
# Returns: "approved_removal" when an approved requirement removal waives
#   efficacy, else "no_suite_at_base" when the base commit has no suite, else
#   "already_failing".
def exemption_reason(build: BuildResult, changes: Sequence[RequirementChange] = ()) -> str:
    if removal_waives_efficacy(build, changes):
        return "approved_removal"
    return "no_suite_at_base" if build.base_has_no_suite else "already_failing"


# Decides whether the efficacy (regression) requirement is satisfied:
#   * verified (the candidate's own test failed on reverted source): pass;
#   * new_code: pass only when its tests ran, collected tests and passed;
#   * documentation: pass, as not applicable (a documentation task whose
#     candidate changed only documentation and tests: nothing to revert);
#   * could_not_run: pass only when the base commit has no suite at all (the
#     harness's own baseline run found none); otherwise fail as a harness
#     fault, kept distinct from a candidate fault;
#   * unverified: pass when every already-failing test is named in
#     gate.efficacy_exemptions, or an approved requirement removal waives it;
#     otherwise fail (a tests-only change fails with TESTS_ONLY);
#   * anything else: fail.
# Returns: (satisfied, why).
def efficacy_check_result(
    build: BuildResult, gate: GateConfig, changes: Sequence[RequirementChange] = ()
) -> tuple[bool, str]:
    if build.efficacy_outcome == "verified":
        return True, "the candidate's own test caught the reverted bug"

    if build.efficacy_outcome == "documentation":
        # What the task asks for is documentation and the change is only that:
        # no source change for a regression test to fail without. The tests it
        # added are still held to the required tests check.
        return True, "not applicable: " + (build.efficacy_detail or "a documentation change")

    if build.efficacy_outcome == "new_code":
        # New code has no earlier version, so "does the test fail without the
        # change" has no subject. Its tests are held to the separate required
        # check that the suite passes with them; nothing else is waived.
        # A suite that did not run, or ran nothing, is not a verification of
        # anything, so it cannot stand in for the regression check here.
        t = build.test_results
        if t.runner_error:
            return False, f"the tested code is new, but its tests did not run: {t.runner_error}"
        if t.collected_nothing:
            return False, "the tested code is new, but the test command collected no tests"
        if not t.passed:
            return False, "the tested code is new, but its tests did not pass"
        return True, ("the tested code is new, so there is no earlier version for "
                      "the regression check; its tests passed")

    if build.efficacy_outcome == "could_not_run" and build.base_has_no_suite:
        # A repository with no test suite at all. Revert-and-rerun measures
        # whether the candidate's test would have caught the bug before the
        # fix; against a base with no suite there is nothing it could have
        # been failing in, so the check has no subject (the same shape as the
        # new-code case above), and it is exempted for the same reason.
        #
        # Keyed on the baseline the *harness* ran, at the base commit, with
        # the candidate's own files reverted. A builder controls what its diff
        # contains: it cannot put tests into the base commit, and deleting the
        # base's tests in its diff would put them in the revert set, which
        # restores them before the baseline runs. What it cannot influence is
        # whether the commit it was cut from has a suite.
        return True, ("the base commit has no test suite, so there was no "
                      "baseline for revert-and-rerun to measure against")

    if build.efficacy_outcome == "could_not_run":
        # No second exemption here, and in particular not `base_is_root`: it
        # is true of a fresh project with no code yet and equally of a
        # repository whose history was squashed to one commit, which has a
        # full working tree and a passing suite. The branch above keys on the
        # fact itself: did the baseline run, at the base commit, with the
        # candidate's files reverted, collect any tests? A genuine greenfield
        # candidate answers "none" there and is exempted by it, and a squashed
        # repository with a working suite is judged by efficacy like any
        # other.
        #
        # `base_is_root` is still recorded on the build and in the audit log,
        # as a fact about where a candidate was cut from; it excuses nothing.
        return False, f"the efficacy check could not run: {build.efficacy_detail}"

    if build.efficacy_outcome == "unverified":
        already = set(build.efficacy_already_failing)
        exempt = {e.test for e in gate.efficacy_exemptions}
        # An exemption only applies when there is something to exempt and every
        # already-failing test is covered. An empty `already` means the
        # candidate simply added no working test, which no exemption covers.
        if already and already <= exempt:
            return True, (
                "exempted: the bug is already covered by "
                + ", ".join(sorted(already))
            )
        if (why := removal_waives_efficacy(build, changes)):
            return True, why
        if build.diff.files and all(is_test_file(f) for f in build.diff.files):
            return False, TESTS_ONLY
        return False, build.efficacy_detail or "the candidate's test did not catch the bug"

    return False, "the efficacy check did not report a result"


# Deliberately unsupported, and said so rather than reported as a weak test.
TESTS_ONLY = (
    "a tests-only change is not supported yet: efficacy needs a test that fails on the "
    "unchanged code, and a test of code that is already correct passes there by design. "
    "Adding coverage of correct code needs a different acceptance rule (added protection, "
    "measured against relevant mutants of the named code), which does not exist yet")


# Runs the deterministic checks on what would ship (gate_diff), whatever the
# pipeline state: tests (passed and collected something), the secret scan,
# efficacy, and the dependency view of manifest changes.
# Returns: {check: bool} for tests, secrets_scan, efficacy and dependency_scan
#   (True here; a wired dependency stage decides when manifests change), plus
#   underscore keys with findings and details for the gate.
def automated_checks(build: BuildResult, gate: GateConfig,
                     changes: Sequence[RequirementChange] = (), *,
                     ticket=None) -> dict[str, bool]:
    # A suite that ran no test is judged by what the task's criteria ask for
    # (tests_without_suite): not applicable, or tests the builder adds.
    no_suite = tests_without_suite(build, ticket) if ticket is not None else None
    # Against what would ship, not against this round's delta. A secret or a
    # dependency change introduced in an earlier round and carried forward is
    # still in the change being judged, and scanning only the delta would stop
    # seeing it the moment a round chained.
    secrets = scan_secrets(build.gate_diff.patch)
    # pyproject.toml and pnpm-lock.yaml read by their structure, both
    # versions compared; what cannot be read or contradicts itself
    # is a problem the gate blocks on.
    dep_view = dependency_view(build.gate_diff.patch, deps_reader_of(build))
    deps = list(dep_view.changes)
    efficacy_ok, efficacy_why = efficacy_check_result(build, gate, changes)
    return {
        # A suite that collected nothing is no evidence, whatever its exit
        # code: pytest exits 5 for it (so `passed` was already False), but
        # `go test`, `cargo test` and older unittest exit 0 having run nothing,
        # and "tests: passed" then stood for a suite that tested nothing.
        "tests": no_suite[0] if no_suite is not None else (
            build.test_results.passed and not build.test_results.collected_nothing),
        "secrets_scan": not secrets,
        "efficacy": efficacy_ok,
        # This default holds only when there is nothing to assess. Manifest
        # changes require approval from a wired dependency-check stage.
        "dependency_scan": True,
        "_secret_findings": secrets,  # type: ignore[dict-item]
        "_dependency_changes": deps,  # type: ignore[dict-item]
        "_dependency_problems": list(dep_view.problems),  # type: ignore[dict-item]
        "_efficacy_detail": efficacy_why,  # type: ignore[dict-item]
        # What each required check would say if asked why. Read by the gate
        # for its findings; the underscore keys never reach it.
        "_details": {  # type: ignore[dict-item]
            "efficacy": efficacy_why,
            "tests": no_suite[1] if no_suite is not None else _tests_detail(build.test_results),
            "secrets_scan": (f"{len(secrets)} finding(s)" if secrets
                             else "no secret-shaped strings in the diff"),
            # Inapplicable, said so: never an approval.
            **({} if deps or dep_view.problems
               else {"dependency_scan": dependency_status.INAPPLICABLE_DETAIL}),
        },
    }


# Returns: Why the tests check says what it says: collected nothing, passed,
#   how many failed, did not start (the runner's error), or failed.
def _tests_detail(results) -> str:
    if results.collected_nothing:
        return ("the command collected no tests in the candidate's tree, so "
                "nothing was run against it")
    if results.passed:
        return "the candidate's suite ran and passed"
    if results.failing_tests:
        return f"{len(results.failing_tests)} test(s) failed"
    if results.runner_error:
        return f"the test command did not run the suite: {results.runner_error}"
    return "the suite ran and failed"


# Tells whether a suite stopped only because its tests could not import Haskap's CAD library
# (pytest interrupted at collection, every collection error a ModuleNotFoundError of it): such
# tests can never run where Haskap runs tests (harness.cad.check.cad_free_tests).
def cad_import_only(results) -> bool:
    from harness.cad.check import PINNED

    out = str(getattr(results, "output", "") or "")
    errors = out.count("ERROR collecting")
    return bool(results.runner_error) and not results.passed and errors > 0 \
        and out.count(f"No module named '{PINNED}") >= errors and "\nFAILED " not in out


# Decides the tests check of a candidate whose suite ran no test: it collected none, its tests
# could only fail importing the CAD library (cad_import_only), or its command could not start
# and the candidate's commit holds no test file (efficacy.is_test_file).
# The task's criteria decide (criteria_plan.shown_by_tests): when tests show none of them (the
# CAD check, the CAD Reviewer, a measure or a record shows each), tests are not applicable;
# else the builder adds the tests the criteria are shown by. Never Haskap's to answer.
# Returns: (passed, detail), the detail "not applicable: ..." when passed; None when the suite
#   ran tests or test files are there (the usual check stands).
def tests_without_suite(build: BuildResult, ticket) -> tuple[bool, str] | None:
    from harness.decide import completeness, criteria_plan
    from harness.decide.efficacy import base_has_tests

    t = build.test_results
    if t.passed and not t.collected_nothing:
        return None
    cad_only = cad_import_only(t)
    if not t.collected_nothing and not cad_only:
        tree = Path(build.worktree_path or "/nonexistent")
        if not t.runner_error or not build.commit_sha or not tree.is_dir() \
                or base_has_tests(tree, build.commit_sha):
            return None
    command = f" ({t.command})" if t.command else ""
    has = ("the candidate's tests" + command + " cannot run here: they import the CAD library, "
           "which runs only in Haskap's CAD runtime (Haskap's CAD check measures the model and "
           "refuses such tests)") if cad_only else "the candidate has no tests" + command
    wanted = criteria_plan.shown_by_tests(ticket)
    if completeness.criteria_of(ticket)[0] and not wanted:
        return True, ("not applicable: " + has + ", and no "
                      "criterion of the task is shown by tests (Haskap's CAD check, the CAD "
                      "Reviewer, a measurement or Haskap's records show them)")
    return False, (has + ", and "
                   + (", ".join(wanted) + (" is" if len(wanted) == 1 else " are")
                      + " to be shown by tests" if wanted else "the task is shown by tests")
                   + ": the builder needs to add tests for "
                   + ("it" if len(wanted) == 1 else "them"))


# Returns: The PacketLeak in an exception or (recursively) in an exception
#   group, or None.
def _packet_leak(error: BaseException) -> PacketLeak | None:
    if isinstance(error, PacketLeak):
        return error
    for inner in getattr(error, "exceptions", ()):
        found = _packet_leak(inner)
        if found is not None:
            return found
    return None


# Returns: A callback that records reviewer_substituted for this branch: a
#   reviewer model swapped along its family's fallback chain (never across
#   families) because its provider failed, or replayed from the resumed run.
def _record_substitution(audit: AuditLog, ticket: Ticket, round_no: int,
                        build: BuildResult):
    # Records one substitution event.
    def record(event: dict) -> None:
        audit.record(events.ReviewerSubstituted(
            ticket_id=ticket.id, round=round_no, branch=build.branch, **event,
        ))
    return record


# Returns: A callback that records a rejected review answer whole, with what
#   became of the slot (review_invalid).
def _record_invalid(audit: AuditLog, ticket: Ticket, round_no: int, build: BuildResult):
    # Records one review_invalid event.
    def record(event: dict) -> None:
        audit.record(events.ReviewInvalid(
            ticket_id=ticket.id, round=round_no, branch=build.branch, **event))
    return record


# Returns: One reviewer's answer as the log's verdict event, stamped with when
#   the reviewer returned. Shared by the complete-set and partial-set paths, so
#   a partial set is recorded in the same detail.
def _verdict_event(ticket: Ticket, round_no: int, build: BuildResult,
                   v, *, partial_set: bool) -> events.Verdict:
    return events.Verdict(
        # When the reviewer returned, not when its round's set was written.
        ts=v.finished_at,
        ticket_id=ticket.id, round=round_no, branch=build.branch,
        candidate_id=v.candidate_id, role=v.role, verdict=v.verdict.value,
        model=v.model, family=v.family, reasoning=v.reasoning,
        checked=list(v.checked), findings=list(v.findings), evidence=v.evidence, span_id=v.span_id,
        diff_sha256=v.diff_sha256, presented_sha256=v.presented_sha256,
        injection_attempt_detected=v.injection_attempt_detected,
        partial_set=partial_set,
        exposure=v.exposure,
        test_changes=list(v.test_changes),
        test_changes_missing=list(v.test_changes_missing),
        test_changes_unexplained=list(v.test_changes_unexplained),
        test_changes_lost=list(v.test_changes_lost),
        retry_reasons=list(v.retry_reasons),
        test_changes_approved=list(v.test_changes_approved),
        approval_not_applied=list(v.approval_not_applied),
        invalid=list(v.invalid),
        criteria_verified=list(getattr(v, "criteria_verified", ())),
    )


# Returns: One candidate's review consensus as the log's consensus event.
def _consensus_event(ticket: Ticket, round_no: int, build: BuildResult,
                     outcome: ConsensusOutcome) -> events.Consensus:
    return events.Consensus(
        ticket_id=ticket.id, round=round_no, branch=build.branch,
        candidate_id=build.candidate_id, policy=DECISION_POLICY,
        approved=outcome.approved,
        blocking=list(outcome.blocking_roles),
        incomplete_passes=list(outcome.incomplete_pass_roles),
        inconsistent_passes=list(outcome.inconsistent_pass_roles),
        blocks=[events.BlockOutcome(role=b.role, outcome=b.outcome)
                for b in outcome.block_evidence],
        expected=outcome.expected_reviewers,
        missing=list(outcome.missing_roles),
        foreign=list(outcome.foreign_roles),
    )


# Runs and records the selected candidate's completeness report
# (harness.decide.completeness), in the candidate's own Python environment.
# A check that could not complete covers nothing: every criterion is
# uncovered and every acceptance test has no result, with a note saying why.
# Inputs: attempt marks a second run on the same candidate after a recorded
#   correction of its acceptance tests.
# Returns: The report.
async def _completeness(*, ticket: Ticket, build: BuildResult, outcome, specialists,
                        audit: AuditLog, round_no: int, attempt: str = ""):
    from harness.decide import completeness
    from harness.runtime import run_python

    try:
        # On the candidate's own Python environment (harness.runtime.run_python);
        # anything that changed it since its checks were recorded said first.
        with run_python.use(build.candidate_id or None):
            run_python.note_changes(audit, by=f"before the completeness check of "
                                              f"{build.candidate_id}")
            report = await asyncio.to_thread(
                completeness.evaluate_run, ticket=ticket, build=build, outcome=outcome,
                specialists=specialists, run_dir=audit.dir, round_no=round_no,
                attempt=attempt)
    except Exception as exc:  # noqa: BLE001 - fails closed: nothing is covered
        criteria, source = completeness.criteria_of(ticket)
        tests = getattr(specialists, "tests", None) if specialists is not None else None
        report = completeness.assess(
            criteria, source=source,
            note=f"the completeness check could not complete ({type(exc).__name__})",
            acceptance_ids=completeness.acceptance_test_ids(
                dict(tests.files) if tests is not None and not tests.rejected else {}))
    audit.record(events.Completeness(
        ticket_id=ticket.id, round=round_no, branch=build.branch,
        candidate_id=build.candidate_id, **report.record()))
    return report


# Ends the ticket on the wall-clock ceiling as an escalation (not a crash):
# asks the escalation stage for a summary and records escalated_deadline.
# Returns: The outcome.
async def _escalate_deadline(
    *, ticket, stages, audit, deadline: Deadline, rounds_used: int
) -> TicketOutcome:
    summary = await stages.escalate(
        "wall-clock ceiling reached",
        {"ticket": ticket.id, "rounds": rounds_used,
         "elapsed_seconds": round(deadline.elapsed()),
         "ceiling_seconds": round(deadline.seconds)},
    )
    return conclude(audit, TicketOutcome(
        ticket_id=ticket.id, status="escalated_deadline",
        rounds_used=rounds_used, escalation=summary,
        escalated=Escalation(reason="deadline", detail=deadline.detail()),
    ))


# Drives one ticket through build, blind review and selection, at most
# config.max_rounds rounds (the bound of this function's for loop, the only
# round cap), then through the deterministic gate.
# Steps: validates the ticket (ticket_invalid when malformed) and sets its
# protected inputs; runs the acceptance tests once when the team has a test
# engineer; each round checks the deadline and the budget (round admission and
# the builders' batch) before fanning out, builds, records every build, runs
# the specialists on candidates whose tests passed, reviews every candidate
# blind and in parallel (partial sets kept, never an approval), decides each
# candidate's standing in code (candidate_status()), asks the coordinator only
# when several are eligible, applies the selection rules, and either revises
# from one shared repair baseline or gates the selected candidate. A gate
# refusal its builders can fix goes back as the next round while rounds
# remain.
# Inputs: human_approved says approval was given before the run; ledger and
#   deadline are the run's budget and wall clock (None in tests).
# Returns: The TicketOutcome, also recorded through conclude(): ready_for_pr,
#   awaiting_approval (only human approval or accepting incomplete criteria
#   left), no_change_needed, ticket_invalid, or an escalation (undecided,
#   no_valid_branch, gate, round_cap, deadline).
# Errors: Raises BudgetExceeded (and plan or request stops) after recording the
#   stop (_record_budget_stop()); other stage failures propagate.
# Side effects: Model calls through the injected stages; audit records
#   throughout.
async def run_ticket(
    *,
    ticket: Ticket,
    approaches: Sequence[Approach],
    config: PipelineConfig,
    stages: Stages,
    audit: AuditLog,
    human_approved: bool = False,
    ledger: Ledger | None = None,
    deadline: Deadline | None = None,
    start: Chain | None = None,
    start_instructions: str = "",
) -> TicketOutcome:
    # A revision (harness.record.revision) passes `start`, the candidate the
    # person reviewed, and `start_instructions`, their feedback and the
    # revision plan: round one builds on that candidate's commit instead of
    # the task base. Every check and review then runs on the whole change.
    # ---- Ticket validation, here and not in the caller. ---------------------
    # Every route into the pipeline passes through this function (the CLI's
    # planner loop, a ticket written by the spec agent, a test). Validating in
    # cli.py would leave run_ticket callable without it, the kind of check the
    # next caller someone adds bypasses.
    verdict = ticket_gate.validate(
        ticket=ticket,
        repo=Path(config.repo_path),
        max_files=config.gate.max_diff_files,
        denylist=config.gate.denylist_paths,
    )
    if not verdict.valid:
        audit.record(events.TicketRejected(
            ticket_id=ticket.id, detail=verdict.report(),
            problems=[{"check": p.check, "detail": p.detail}
                      for p in verdict.problems],
        ))
        return conclude(audit, TicketOutcome(
            ticket_id=ticket.id, status="ticket_invalid", rounds_used=0,
            escalation=(
                f"ticket {ticket.id} is malformed and no work was started: "
                f"{verdict.report()}"
            ),
        ))
    audit.record(events.TicketValidated(ticket_id=ticket.id))
    # The task's protected inputs: every agent's tools refuse to change them
    # from here on (roles.pathguard_hooks); the gate checks the candidate too.
    from harness.decide import protected as protected_inputs

    protected_inputs.set_current(ticket.protected_files)

    # Acceptance tests, when the team has a test engineer: once, before any
    # builder, so every candidate is measured against the same tests. Its
    # failure leaves the run without them and says so; it stops nothing.
    specialists = stages.specialists if isinstance(stages, Stages) else None
    if specialists is not None:
        await specialists.before_rounds(ticket)

    instructions = start_instructions
    # What the next round builds on: an extension, or a revision round's
    # shared repair baseline. None in round one, unless this run revises a
    # candidate the person reviewed (`start`).
    chain: Chain | None = start
    rounds_used = 0
    last_statuses: list[CandidateStatus] = []
    # The dependency check's answers by the changes it was shown, with the
    # round each was given in (`_assess_dependencies`).
    dep_answers: dict[tuple, tuple[int, DependencyAssessment]] = {}

    # ---- The cap. Rounds are bounded here and nowhere else. -----------------
    for round_no in range(1, config.max_rounds + 1):
        # Beside the budget check below and before it, for the same reason: a
        # round is a fan-out onto the most expensive work in the pipeline, and
        # a ceiling checked only after it returns has already been overrun by
        # the fan-out width. Checked between rounds rather than inside them so
        # the work already done stays charged, recorded and reviewable.
        if deadline is not None and deadline.expired():
            return await _escalate_deadline(
                ticket=ticket, stages=stages, audit=audit,
                deadline=deadline, rounds_used=rounds_used,
            )
        rounds_used = round_no
        audit.record(events.RoundStart(ticket_id=ticket.id, round=round_no))
        # The round is used once its work starts sending; a pause before that
        # leaves it to the resume, under this number (harness.record.rounds).
        round_mark = round_numbers.mark()
        if specialists is not None and round_no > 1:
            # Acceptance tests that failed in their own code on every candidate
            # go back to the test engineer before this round's builders start.
            try:
                await specialists.between_rounds(ticket, round_no)
            except BaseException as exc:
                round_numbers.note(exc, round_numbers.used_at_pause(round_no, round_mark))
                raise

        # Check before fanning out, not only after each call returns. The
        # builder stage is N concurrent calls on the most expensive work in the
        # pipeline, so a check that only lands afterwards lets the stage
        # overrun by the fan-out width. This is the cheap place to stop.
        batch = None
        if ledger is not None:
            try:
                ledger.check(stage="build")
                # The round's expected cost against what is left, before any
                # builder starts: a round that cannot be finished is not begun.
                _admit_round(ledger, audit, ticket, round_no, config)
                # The builders together, each holding its share from now on,
                # so they cannot each claim the same money. Fewer start when
                # not all of them can do useful work with what is left.
                batch = _open_build_batch(ledger, audit, ticket, round_no, config, approaches)
            except BudgetExceeded as stop:
                # Recorded here, where it happens: the only other emit site is
                # inside the review branch below, so without this a ceiling
                # tripping at the top of a round would leave an audit log whose
                # last line is `round_start`, and a caller other than the CLI
                # would record nothing.
                _record_budget_stop(audit, ticket, stop, round_no=round_no, stage="build",
                                    rounds_used=round_numbers.used_at_pause(round_no, round_mark),
                                    ledger=ledger)
                raise

        round_stop: RoundStopped | None = None
        admitted = current_batch.set(batch)
        try:
            builds = await _build_all(
                ticket=ticket,
                approaches=approaches[:batch.size] if batch is not None else approaches,
                round_no=round_no,
                instructions=instructions, stages=stages, chain=chain,
                concurrency=config.builder_concurrency, audit=audit,
            )
        except RoundStopped as rs:
            # Recorded below like any build, then the stop ends the run.
            round_stop, builds = rs, rs.builds
        finally:
            current_batch.reset(admitted)
            if batch is not None:
                ledger.close_batch(batch)
        abstained = [b for b in builds if b.no_change_needed]
        reviewable = [b for b in builds if not b.no_change_needed]

        for b in abstained:
            audit.record(events.BuildAbstained(
                ts=b.finished_at,
                ticket_id=ticket.id, round=round_no, branch=b.branch,
                candidate_id=b.candidate_id, builder_id=b.builder_id,
                model=b.model, family=b.family, approach=b.approach_id,
                abstain_reason=b.abstain_reason,
                unrelated_observations=list(b.unrelated_observations),
                injection_attempt_reported=b.injection_attempt_reported,
            ))

        for b in reviewable:
            checks = automated_checks(b, config.gate, ticket.requirement_changes,
                                      ticket=ticket)
            audit.record(events.Build(
                # When the build finished, not when this loop reached it.
                ts=b.finished_at,
                ticket_id=ticket.id, round=round_no, branch=b.branch,
                candidate_id=b.candidate_id, builder_id=b.builder_id,
                model=b.model, family=b.family, approach=b.approach_id,
                # Derived form only: files, size and sha. The patch itself
                # would put the target's source in the audit log.
                files=list(b.diff.files),
                lines_changed=b.diff.lines_changed, diff_sha256=b.diff.sha256,
                tests_passed=b.test_results.passed,
                failing_tests=list(b.test_results.failing_tests),
                flaky_suspected=b.test_results.flaky_suspected,
                base_ref=b.base_ref, base_is_root=b.base_is_root,
                base_has_no_suite=b.base_has_no_suite,
                production_deletes_only=b.production_deletes_only,
                secret_findings=[s.kind for s in checks["_secret_findings"]],
                dependency_changes=[d.name for d in checks["_dependency_changes"]],
                efficacy_outcome=b.efficacy_outcome,
                efficacy_detail=b.efficacy_detail,
                efficacy_already_failing=list(b.efficacy_already_failing),
                efficacy_rule=b.efficacy_rule,
                # The builder's own words about things the ticket did not ask
                # about, and its claim that something tried to instruct it.
                unrelated_observations=list(b.unrelated_observations),
                injection_attempt_reported=b.injection_attempt_reported,
                changed_tests=[t.id for t in b.changed_tests],
                parent_ref=b.parent_ref, incomplete=b.incomplete,
                parent_family=b.parent_family, lineage=list(b.lineage),
                helpers=[{"node": n, "model": m, "family": f, "commit": c}
                         for n, m, f, c in b.helpers],
                contributors=[{"role": r, "model": m, "family": f, "route": rt}
                              for r, m, f, rt in b.contributors],
                ran=list(b.ran), snapshot=b.snapshot,
                set_aside=[{"path": p, "reason": r} for p, r in b.set_aside],
                flagged_files=[{"path": p, "reason": r} for p, r in b.flagged_files],
                set_aside_dir=b.set_aside_dir, stopped_by=b.stopped_by,
                launch=b.launch, environment=dict(b.environment),
            ))

        if round_stop is not None:
            # Every saved build is on the record; none was reviewed, none can
            # be selected. The stop is recorded where it happened.
            _record_budget_stop(audit, ticket, round_stop.stop, round_no=round_no, stage="build",
                                rounds_used=round_numbers.used_at_pause(
                                    round_no, round_mark, sent_before=bool(builds)),
                                ledger=ledger)
            raise round_stop.stop

        if not reviewable:
            # Every builder concluded no change was needed. That is a
            # successful outcome, not an empty round.
            return conclude(audit, TicketOutcome(
                ticket_id=ticket.id, status="no_change_needed",
                rounds_used=rounds_used,
                escalation="; ".join(b.abstain_reason for b in abstained),
            ))

        # Specialists on each candidate whose own tests passed, before review,
        # so reviewers and the coordinator can be given the results. Each
        # result names the revision it checked; a later round's candidate is
        # checked again.
        specialist_failures: dict[str, list[str]] = {}
        specialist_incomplete: dict[str, list[str]] = {}
        if specialists is not None:
            checked = False
            for b in reviewable:
                if not b.test_results.passed:
                    continue
                checked = True
                results = await specialists.check_candidate(ticket, b, round_no)
                specialist_failures[b.branch] = [
                    f"{r.label.lower()}: {r.summary}" for r in results if r.blocking]
                from harness.loop import judge as _judge

                specialist_incomplete[b.branch] = _judge.of_revision(specialists.incomplete_for, b)
            if not checked:
                for stage, role in specialists.candidate_stages():
                    audit.record(events.StageSkipped(
                        ticket_id=ticket.id, round=round_no, stage=stage, role=role,
                        condition=f"no candidate's own tests passed in round {round_no}, "
                                  "so there was nothing to check"))

        # Blind review: every branch reviewed independently and in parallel.
        outcomes: list[ConsensusOutcome] = []
        review_failed_at: dict[int, datetime] = {}
        # Reviewers on the plan hold no dollars; the batch is the ones that will
        # start on API keys (harness.loop.judge.open_review_batch).
        from harness.loop.judge import open_review_batch

        pairs = [(r.value, m.model) for b in reviewable
                 for r, m in select_reviewer_models(build=b, config=config).items()]
        try:
            # Every reviewer of the round together: a candidate reviewed
            # by some of its reviewers is not reviewed, so the batch runs
            # whole or the run stops here, with every build recorded.
            review_batch, paid = open_review_batch(ledger, pairs)
        except BudgetExceeded as stop:
            _record_budget_stop(audit, ticket, stop, round_no=round_no, stage="review",
                                rounds_used=rounds_used, ledger=ledger)
            raise
        parallel = concurrent_calls.set(max(paid, 1))
        admitted = current_batch.set(review_batch)
        try:
            review_sets = await _review_all(reviewable, ticket, config, stages, round_no,
                                            audit, review_failed_at)
        finally:
            current_batch.reset(admitted)
            concurrent_calls.reset(parallel)
            if review_batch is not None:
                ledger.close_batch(review_batch)
        for b, verdicts in zip(reviewable, review_sets):
            if isinstance(verdicts, BaseException):
                # A budget stop is not a review failure. Recording it as one
                # would let the run carry on spending on synthesis, and would
                # put the wrong diagnosis in the audit log.
                budget_stop = find_budget_error(verdicts)
                if budget_stop is not None:
                    _record_budget_stop(audit, ticket, budget_stop,
                                        round_no=round_no, stage="review",
                                        rounds_used=rounds_used, ledger=ledger)
                    raise budget_stop
                # A partial or failed review is never treated as an approval.
                # But the verdicts that did arrive are kept: a block from the
                # reviewers that answered still stands, because the one that
                # did not could only have added another. Throwing them away
                # would lose real findings (a block with a reproduction
                # attached, discarded because its co-reviewer's provider was
                # down) and have the gate record "no reviewer verdicts were
                # recorded" for a branch that has some.
                # Blind review's last line of defence, recorded as itself. A
                # packet leak is not a provider outage, and recording both as
                # `review_failed` would make blindness refusals uncountable.
                # Written before anything else in this branch, so it survives
                # whatever the run does next.
                failed = review_failed_at[id(verdicts)]
                leak = _packet_leak(verdicts)
                if leak is not None:
                    audit.record(events.BlindnessRefusal(
                        ts=failed,
                        ticket_id=ticket.id, round=round_no, branch=b.branch,
                        leaked_tokens=list(leak.leaks), detail=str(leak),
                    ))

                partial = getattr(verdicts, "verdicts", ())
                expected = getattr(verdicts, "expected", 0)
                missing = tuple(getattr(verdicts, "missing_roles", ()))
                audit.record(events.ReviewFailed(
                    ts=failed,
                    ticket_id=ticket.id, round=round_no, branch=b.branch,
                    error=str(verdicts), returned=len(partial),
                    expected=expected, missing=list(missing),
                ))
                # The same record a complete set gets, marked partial. A
                # partial set is where the evidence matters most: a block that
                # arrived while its co-reviewer's provider was down would
                # otherwise be lost.
                for v in partial:
                    audit.record(_verdict_event(ticket, round_no, b, v, partial_set=True))
                outcome = resolve_consensus(
                    branch=b.branch, verdicts=partial,
                    expected=expected, missing_roles=missing,
                )
                outcomes.append(outcome)
                audit.record(_consensus_event(ticket, round_no, b, outcome))
                continue
            outcome = resolve_consensus(
                branch=b.branch, verdicts=verdicts, expected=len(verdicts)
            )
            outcomes.append(outcome)
            for v in verdicts:
                audit.record(_verdict_event(ticket, round_no, b, v, partial_set=False))
            audit.record(_consensus_event(ticket, round_no, b, outcome))

        # Standing first, from the rules in code. The coordinator is told it
        # and cannot change it.
        statuses = [candidate_status(b, o, config.gate, ticket.requirement_changes,
                                     specialist_failures.get(b.branch, ()),
                                     specialist_incomplete.get(b.branch, ()))
                    for b, o in zip(reviewable, outcomes)]
        last_statuses = statuses
        audit.record(events.CandidateStatuses(
            ticket_id=ticket.id, round=round_no, statuses=[s.record() for s in statuses]))
        eligible = [b for b, s in zip(reviewable, statuses) if s.eligible]
        if len(eligible) == 1:
            # Nothing to choose between, so no coordinator call: another
            # candidate's failure does not veto this one.
            audit.record(events.StageSkipped(
                ticket_id=ticket.id, round=round_no, stage="synthesize",
                role=Role.SYNTHESIZER,
                condition="exactly one candidate is eligible, so there is nothing to choose between",
            ))
            decision = SynthesisDecision(action="select", selected_branches=(eligible[0].branch,),
                                         rationale="the only eligible candidate")
        else:
            try:
                decision = await stages.synthesize(ticket, reviewable, outcomes, round_no)
            except Exception as exc:
                if find_budget_error(exc) is not None:
                    raise
                # A failed call is not a preference: recorded as no answer,
                # and the policy falls back openly.
                decision = SynthesisDecision(
                    action="cannot_decide", answered=False,
                    rationale=f"the coordinator's call failed: {type(exc).__name__}: {exc}"[:500])
            audit.record(events.Synthesis(
                ticket_id=ticket.id, round=round_no, action=decision.action,
                branches=list(decision.selected_branches), rationale=decision.rationale,
                repair_baseline=decision.repair_baseline,
            ))

        decision = _refuse_unactionable_selection(
            decision, reviewable, outcomes, config=config, audit=audit,
            ticket=ticket, round_no=round_no)
        decision = _select_by_policy(decision, reviewable, statuses, eligible,
                                     audit=audit, ticket=ticket, round_no=round_no)

        if decision.action == "revise":
            instructions = decision.revision_instructions
            chain = None
            if round_no == config.max_rounds:
                # Deliberately does NOT loop again. The cap is the orchestrator's
                # to enforce; an agent asking for a fourth round does not get one.
                break
            # One baseline for every builder next round, so no builder is sent
            # back to the task base or left on its own rejected version.
            # Choosing it approves nothing: each new candidate is checked and
            # reviewed as the whole change from the task base.
            chain = _repair_chain(decision, reviewable, statuses, outcomes,
                                  audit=audit, ticket=ticket, round_no=round_no)
            chain = await _baseline_dependencies(chain, reviewable, stages=stages, audit=audit,
                                                 ticket=ticket, round_no=round_no,
                                                 answers=dep_answers)
            continue

        if decision.action not in ("select", "merge"):
            summary = await stages.escalate(
                "synthesizer could not decide",
                {"ticket": ticket.id, "round": round_no, "rationale": decision.rationale},
            )
            return conclude(audit, TicketOutcome(
                ticket_id=ticket.id, status="escalated_undecided",
                rounds_used=rounds_used, escalation=summary,
                escalated=Escalation(reason="undecided", detail=decision.rationale),
            ))

        # ---- The selected candidate's checks and the deterministic gate. ----
        # The gate itself calls no model; the dependency check, the acceptance
        # tests' one correction and the escalation summary around it do.
        chosen = [b for b in reviewable if b.branch in set(decision.selected_branches)]
        if not chosen:
            summary = await stages.escalate(
                "synthesizer named no valid branch",
                {"ticket": ticket.id, "named": list(decision.selected_branches)},
            )
            # Its own status: a synthesiser naming branches nobody built is a
            # broken answer, while `escalated_undecided` is an honest refusal
            # to choose. One status for both meant neither was countable.
            return conclude(audit, TicketOutcome(
                ticket_id=ticket.id, status="escalated_no_valid_branch",
                rounds_used=rounds_used, escalation=summary,
                escalated=Escalation(
                    reason="no_valid_branch",
                    detail="the synthesizer named branches that no builder produced: "
                           + ", ".join(decision.selected_branches)),
            ))

        build = chosen[0]
        outcome = next(o for o in outcomes if o.branch == build.branch)
        checks = automated_checks(build, config.gate, ticket.requirement_changes,
                                  ticket=ticket)

        # An efficacy exemption is a decision, so it is logged as one. Counting
        # them is the whole point: a rule with uncountable exceptions is not a
        # rule.
        # One shape, so exemptions are countable by reason: every kind carries
        # `reason`, and a query grouping by it misses none.
        if checks["efficacy"] and build.efficacy_outcome in (
                "unverified", "could_not_run"):
            audit.record(events.EfficacyExempted(
                ticket_id=ticket.id, round=round_no, branch=build.branch,
                reason=exemption_reason(build, ticket.requirement_changes),
                detail=checks["_efficacy_detail"],
                already_failing=list(build.efficacy_already_failing),
                base_ref=build.base_ref,
            ))

        # Dependency assessment. A required check that could not fail would
        # be no check, so it is either answered by the agent or explicitly
        # skipped, and the skip is an event so `harness.decide.postrun` can
        # tell "conditional and not triggered" from "dead".
        dep_changes = checks["_dependency_changes"]
        # The check's answer when it gave one: a refusal it explained is what
        # the builders are sent when the gate refuses on it alone.
        dep_answer: DependencyAssessment | None = None
        dep_specs = _dependency_specs(dep_changes)
        dep_problems = checks.get("_dependency_problems") or []
        if dep_problems:
            # Its dependency files cannot be read or contradict each other:
            # Haskap's own answer, without asking the check.
            dep_answer = dependency_status.of_problems(dep_problems)
            checks["dependency_scan"], checks["_details"]["dependency_scan"] = \
                dependency_status.gate_entry(dep_answer)
            audit.record(events.DependencyCheck(
                ticket_id=ticket.id, round=round_no, branch=build.branch,
                changes=[d.name for d in dep_changes], approved=False,
                candidate_id=build.candidate_id, specs=dep_specs, risk="",
                findings=list(dep_answer.findings),
                unknown_packages=list(dep_answer.unknown_packages), notes=[],
                outcome=dep_answer.outcome))
        elif not dep_changes:
            audit.record(events.StageSkipped(
                ticket_id=ticket.id, round=round_no,
                stage="dependency_check", role=Role.DEPENDENCY_CHECK,
                condition="no dependency manifest changed in the selected diff",
            ))
        elif stages.dependency_check is None:
            # Not checked: incomplete, never a refusal (dependency_status).
            checks["dependency_scan"], checks["_details"]["dependency_scan"] = \
                dependency_status.gate_entry(None, wired=False)
            audit.record(events.StageSkipped(
                ticket_id=ticket.id, round=round_no,
                stage="dependency_check", role=Role.DEPENDENCY_CHECK,
                condition="no dependency-check stage was wired",
            ))
        else:
            dep_answer, dep_same = await _assess_dependencies(
                stages, build.gate_diff, dep_changes, dep_answers, round_no)
            # None is not consent. An assessment that produced no result leaves
            # the change unassessed, which fails closed like everything else.
            approved = dep_answer is not None and dep_answer.approved
            # Could not complete, or no answer, fails the gate as incomplete
            # (None), not as a refusal: "I don't know" is not consent, and
            # not a defect (decide.checks.dependency_status).
            checks["dependency_scan"], said = dependency_status.gate_entry(dep_answer)
            if said:
                checks["_details"]["dependency_scan"] = said
            audit.record(events.DependencyCheck(
                ticket_id=ticket.id, round=round_no, branch=build.branch,
                changes=[d.name for d in dep_changes], approved=approved,
                candidate_id=build.candidate_id, specs=dep_specs,
                risk=dep_answer.risk if dep_answer else "",
                findings=list(dep_answer.findings) if dep_answer else [],
                unknown_packages=list(dep_answer.unknown_packages) if dep_answer else [],
                notes=list(dep_answer.notes) if dep_answer else [],
                same_as_round=dep_same,
                # No answer is undetermined, as the gate read it.
                outcome=dep_answer.outcome if dep_answer else dependency_status.INCOMPLETE,
            ))
            from harness.agents import resume_notes

            resume_notes.release(audit, Role.DEPENDENCY_CHECK.value, "the gate reads its answer")

        # Two diffs, deliberately. `reviewed` is what the reviewers were shown
        # (the candidate's diff minus denylisted paths) and is the only
        # thing verdict freshness can sensibly be checked against, because
        # that is what the verdicts are about. Every other gate rule judges
        # `gate_diff`, the whole change, because that is what would ship.
        #
        # Derived here by the same call `review_branch` stamps identity from
        # (same pure function, same two arguments) rather than passed down, so
        # the sha the gate compares and the sha the verdict carries cannot
        # drift apart. Note it is the diff *before* scrubbing: scrubbing is a
        # presentation transform, and the reviewer's `presented_sha256` records
        # that side separately.
        reviewed, _withheld = diff_for_review(build.diff, config.gate.denylist_paths)
        # The team's required specialist checks, on the selected revision,
        # are required checks of the gate too: one that could not complete
        # is reported as such and fails it.
        from harness.loop import judge as _judge

        required = (_judge.of_revision(specialists.required_results, build)
                    if specialists is not None else {})
        # A delegated workflow's requirements (harness.workflow.blueprint_run):
        # a required check of the gate, so work that did not delegate as the
        # approved plan says is never presented as ready.
        from harness.workflow import blueprint_run as _bp

        delegated = _bp.gate_check(ticket.id, build.builder_id)
        if delegated is not None:
            required = {**required, _bp.CHECK: delegated}
        # Whether the candidate delivered each acceptance criterion, from its
        # tests' JUnit results, measured checks and reviews: recorded before
        # the gate, and a criterion not covered keeps the run from ending
        # ready on its own (harness.decide.completeness).
        delivered = await _completeness(ticket=ticket, build=build, outcome=outcome,
                                        specialists=specialists, audit=audit,
                                        round_no=round_no)
        # The acceptance tests are required checks of the criteria
        # (harness.decide.acceptance_gate). On the last round, a failing one
        # the test engineer may have got wrong (a suspected defect, or one
        # failing at the same assertion round after round) gets its one
        # recorded correction against the unchanged criterion, and the
        # corrected tests run afresh on this candidate before the gate.
        if (delivered.required_failed and round_no >= config.max_rounds
                and specialists is not None and hasattr(specialists, "correct_at_gate")
                and await specialists.correct_at_gate(ticket, build, round_no)):
            delivered = await _completeness(ticket=ticket, build=build, outcome=outcome,
                                            specialists=specialists, audit=audit,
                                            round_no=round_no, attempt="corrected")
        from harness.decide import acceptance_gate

        # Every run's: a required check that fails blocks a successful ending.
        acceptance = acceptance_gate.gate_check(delivered, build.commit_sha or "")
        if acceptance is not None:
            required = {**required, acceptance_gate.CHECK: acceptance}
        gate_result = evaluate(
            diff=build.gate_diff,
            reviewed_diff=reviewed,
            outcome=outcome,
            check_results={
                **{k: v for k, v in checks.items() if not k.startswith("_")},
                **{role: ok for role, (ok, _) in required.items()},
            },
            check_details={**checks["_details"],
                           **{role: why for role, (_, why) in required.items()}},
            human_approved=human_approved,
            config=config.gate,
            also_required=tuple(required),
            # The task's own limits: its protected inputs are refused if
            # changed; files it does not list are shown, not refused.
            protected_files=tuple(ticket.protected_files),
            declared_files=(*ticket.expected_files, *ticket.new_files),
        )
        audit.record(events.Gate(
            ticket_id=ticket.id, round=round_no, branch=build.branch,
            passed=gate_result.passed,
            failures=[f.check for f in gate_result.failures],
            findings=[f.model_dump() for f in gate_result.findings],
        ))

        if gate_result.passed and delivered.complete:
            # Escalation is conditional on failure, so a green run never calls
            # it. Record the skip as an event rather than leaving postrun to
            # infer it from an absent span: "conditional" has to be a claim
            # the log makes, not a label a dead slot can wear.
            audit.record(events.StageSkipped(
                ticket_id=ticket.id, round=round_no,
                stage="escalate", role=Role.ESCALATION,
                condition="the gate passed, so there was nothing to escalate",
            ))
            return conclude(audit, TicketOutcome(
                ticket_id=ticket.id, status="ready_for_pr", rounds_used=rounds_used,
                selected_branches=(build.branch,), gate=gate_result,
            ))

        # The only failure is human approval, and none was given up front:
        # the candidate is finished and every automated check agrees. Asking
        # the escalation model to explain that would cost a call to say
        # "someone has to read this", and filing it beside real refusals
        # would make the one ending a person can act on in a click look like
        # a rejection.
        # Acceptance criteria not all covered are the same kind of ending: the
        # checks passed, and what is left is a person's decision: accept the
        # change as incomplete when approving it, or change the task and run
        # it again. Never "ready" on its own, and not a refusal.
        if {f.check for f in gate_result.failures} <= {"human_approval"} and (
                not delivered.complete or not human_approved):
            audit.record(events.StageSkipped(
                ticket_id=ticket.id, round=round_no,
                stage="escalate", role=Role.ESCALATION,
                condition=("every check passed except human approval, which a "
                           "person gives after reading the diff"
                           if delivered.complete else
                           f"every check passed, and {len(delivered.incomplete)} of "
                           f"{delivered.total} acceptance criteria are not shown met: a "
                           "person decides whether to accept it as incomplete"),
            ))
            return conclude(audit, TicketOutcome(
                ticket_id=ticket.id, status="awaiting_approval", rounds_used=rounds_used,
                selected_branches=(build.branch,), gate=gate_result,
            ))

        # A refusal the builders can put right, with rounds left: not the end
        # of the run but the next round's revision, from this candidate, with
        # what the check said, rather than ending the run with rounds to
        # spare and the builder never told. The last round's refusal still
        # ends the run below.
        harness_fault = build.efficacy_outcome == "could_not_run"
        tests_said = acceptance_gate.findings(
            delivered, (getattr(specialists, "test_failures", {}) or {}).get(
                (round_no, build.candidate_id), {}).get("failures") if specialists else None)
        sent_back = _sent_back(gate_result, dep_answer, build, dep_specs,
                               round_no=round_no, max_rounds=config.max_rounds,
                               harness_fault=harness_fault, acceptance=acceptance,
                               acceptance_findings=tests_said)
        if sent_back is not None:
            instructions, findings_text = sent_back
            failed_checks = [f.check for f in gate_result.failures]
            deps_said = ([*dep_answer.findings,
                          *(f"could not assess {p}" for p in dep_answer.unknown_packages)]
                         if dep_answer is not None and not dep_answer.approved else [])
            audit.record(events.GateSentBack(
                ticket_id=ticket.id, round=round_no, branch=build.branch,
                candidate_id=build.candidate_id, failures=failed_checks,
                findings=[*deps_said,
                          *(tests_said if acceptance_gate.FINDING in failed_checks else [])],
                instructions=instructions, next_round=round_no + 1))
            fixing = " and ".join(
                [*(["its dependency changes fixed"] if deps_said else []),
                 *(["its failing acceptance tests passed"]
                   if acceptance_gate.FINDING in failed_checks else [])])
            audit.record(events.RepairBaseline(
                ticket_id=ticket.id, round=round_no, branch=build.branch,
                candidate_id=build.candidate_id, commit=build.commit_sha, chosen_by="gate",
                detail=f"the final checks sent this candidate back to have {fixing}; every "
                       "other check and review had passed it"))
            chain = Chain(base_ref=build.commit_sha, branch=build.branch,
                          families=build.authoring_families,
                          findings=findings_text,
                          lineage=build.lineage or (build.family,))
            continue

        # A harness fault and a candidate fault both stop the PR, but they are
        # different findings and must stay countable apart: one says the gate
        # is working, the other says the harness is flaky.
        dep_only = checks["dependency_scan"] is None and {
            f.check for f in gate_result.failures} - {"human_approval"} == {
            "required_check:dependency_scan"}
        reason_text = (
            "efficacy check could not run; the candidate was never assessed"
            if harness_fault
            # Not a refusal on evidence: the change waits on a person, not its builders.
            else ("the dependency check could not complete" if stages.dependency_check is not None
                  else "the dependency check did not run")
            + "; it did not refuse the change on evidence" if dep_only
            else "deterministic gate refused the change"
        )
        summary = await stages.escalate(
            reason_text,
            {
                "ticket": ticket.id,
                "branch": build.branch,
                "failures": [f.detail for f in gate_result.failures],
                "escalated": {"reason": "efficacy_could_not_run" if harness_fault else "gate",
                              "detail": reason_text},
            },
        )
        return conclude(audit, TicketOutcome(
            ticket_id=ticket.id, status="escalated_gate", rounds_used=rounds_used,
            selected_branches=(build.branch,), gate=gate_result, escalation=summary,
            escalated=Escalation(
                reason="efficacy_could_not_run" if harness_fault else "gate",
                detail=reason_text),
        ))

    # Fell out of the loop: the round budget is spent.
    if deadline is not None and deadline.expired():
        # Checked once more on the way out: a final round that ran long should
        # report the ceiling it broke rather than the cap it happened to reach.
        return await _escalate_deadline(
            ticket=ticket, stages=stages, audit=audit,
            deadline=deadline, rounds_used=rounds_used,
        )

    # The stopping reason from the records; the escalation model's account is
    # kept beside it as its own, not in its place. It is given the reason and
    # its detail, and the run's facts (sdk_stages.escalation_message).
    standing = "; ".join(f"{s.candidate_id}: {s.state.replace('_', ' ')}"
                         + (f" ({s.reasons[0]})" if s.reasons else "")
                         for s in last_statuses)
    detail = (f"reached {rounds_used} of {config.max_rounds} rounds with no eligible "
              f"candidate" + (f": {standing}" if standing else ""))
    summary = await stages.escalate(
        "revision cap reached",
        {"ticket": ticket.id, "rounds": rounds_used, "cap": config.max_rounds,
         "escalated": {"reason": "round_cap", "detail": detail}},
    )
    return conclude(audit, TicketOutcome(
        ticket_id=ticket.id, status="escalated_round_cap", rounds_used=rounds_used,
        escalation=summary,
        escalated=Escalation(reason="round_cap", detail=detail),
    ))


# Runs an investigation: validates the ticket (as a task that changes
# nothing), runs research first when given, records the stages an
# investigation skips, then has the team's specialists write a report on the
# run's base revision. Nothing is built, so there is no candidate and no gate.
# Returns: report_ready with the report summary; ticket_invalid when the ticket
#   is malformed or research found its premise does not hold.
async def run_investigation(*, ticket: Ticket, config: PipelineConfig, stages: Stages,
                            audit: AuditLog, research=None) -> TicketOutcome:
    verdict = ticket_gate.validate(
        ticket=ticket, repo=Path(config.repo_path), max_files=config.gate.max_diff_files,
        denylist=config.gate.denylist_paths, change=False)
    if not verdict.valid:
        audit.record(events.TicketRejected(
            ticket_id=ticket.id, detail=verdict.report(),
            problems=[{"check": p.check, "detail": p.detail} for p in verdict.problems]))
        return conclude(audit, TicketOutcome(
            ticket_id=ticket.id, status="ticket_invalid", rounds_used=0,
            escalation=f"ticket {ticket.id} is malformed and no work was started: "
                       f"{verdict.report()}"))
    audit.record(events.TicketValidated(ticket_id=ticket.id))
    # Research first when the team has it (``research``: the compare stage,
    # after the task's check so an invalid task costs nothing).
    approaches = []
    premise = ""
    if research is not None:
        from harness.decide.research_acceptance import PremiseNotHeld

        try:
            approaches = await research()
        except PremiseNotHeld as found:
            # Research's finding that the task's premise does not hold, with
            # its evidence: an answer, not a report to write.
            premise = found.reason
        audit.record(events.Approaches(ticket_id=ticket.id,
                                       approaches=[a.model_dump() for a in approaches],
                                       offered=[]))
    # What an investigation does not do, on record: these stages have
    # ceilings in every plan, and silence would read as a dead mechanism.
    why = "this run is an investigation: nothing is built, reviewed or selected"
    skipped = [("compare", Role.RND_COMPARE)] if research is None else []
    for stage, role in (*skipped, ("build", Role.BUILDER),
                        ("review", Role.SECURITY_REVIEWER),
                        ("review", Role.ARCHITECTURE_REVIEWER),
                        ("synthesize", Role.SYNTHESIZER),
                        ("dependency_check", Role.DEPENDENCY_CHECK),
                        ("escalate", Role.ESCALATION)):
        audit.record(events.StageSkipped(ticket_id=ticket.id, stage=stage, role=role,
                                         condition=why))
    if premise:
        detail = f"Research found that the task's premise does not hold: {premise}"
        audit.record(events.TicketRejected(ticket_id=ticket.id, detail=detail[:2000],
                                           problems=[{"check": "research", "detail": premise}]))
        return conclude(audit, TicketOutcome(ticket_id=ticket.id, status="ticket_invalid",
                                             rounds_used=0, escalation=detail))
    summary = await stages.specialists.investigate(ticket, approaches=approaches)
    from harness.record import artifacts

    status = "awaiting_review" if any(a["viewable"] for a in artifacts.listing(audit.dir)) \
        else "report_ready"
    return conclude(audit, TicketOutcome(ticket_id=ticket.id, status=status,
                                         rounds_used=0, escalation=summary))
