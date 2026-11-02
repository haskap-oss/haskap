# harness/loop/judge.py
# Purpose: The loop's judge action: the full verdict on a candidate, using the build workflow's checks.
# Used by: harness.loop.engine, harness.pipeline.
#
# Nothing here decides anew: it calls what the build workflow calls.
# - The completeness report (_completeness, through
#   harness.decide.completeness.evaluate_run): the candidate's marked tests and the
#   test engineer's acceptance tests run on its committed tree, its checks, the
#   run's execution records; a required check failed or without a result blocks,
#   coverage is not a pass, a reviewer's account never verifies.
# - On the final verdict: the independent reviews (pipeline._review_all, consensus
#   by gate.resolve_consensus), the automated checks (pipeline.automated_checks),
#   the dependency check, the acceptance criteria's required check
#   (acceptance_gate.gate_check) and gate.evaluate with the task's and the loop's
#   protected inputs.
# - A loop's process requirements (P-*: replication run, delegation used,
#   evaluator unchanged): completeness.assess over execution rows the engine read
#   from its own records (process_report).
# The work ledger takes the report's statuses as they are (ledger.from_completeness).

from __future__ import annotations

import asyncio
from collections.abc import Mapping, Sequence
from dataclasses import dataclass, field
from datetime import UTC, datetime
from typing import Any


# The verdict on one candidate: its completeness record and, on a final verdict, the
# reviews, gate result and what blocked, split by who can answer it: blocking (a builder),
# haskap_side (no builder change can fix it) or checker_side (only the checking agent).
@dataclass
class Verdict:
    completeness: dict[str, Any]
    tests_passed: bool | None = None
    gate_passed: bool | None = None
    gate_failures: list[str] = field(default_factory=list)
    # What blocked, in words a repair can act on: each blocking review (its
    # reasoning, and whether its witness reproduced) and each failed gate
    # check with its detail (human approval excepted).
    blocking: list[str] = field(default_factory=list)
    # Failed checks no builder change can fix (``haskap_side``).
    haskap_side: list[str] = field(default_factory=list)
    # Failed checks only the checking agent can answer (``checker_side``): its
    # own assertions whose selectors matched nothing, tied to no criterion.
    # Never sent to a builder, and never a pass.
    checker_side: list[str] = field(default_factory=list)
    reviewed: bool = False
    ref: str = ""
    # Haskap refused the tree the reviews or checks were to examine: it is
    # not the candidate's commit (harness.review.tree_binding). Every failure
    # of such a verdict is Haskap's.
    tree_refused: str = ""
    # Each independent review that blocked: {"role", "finding"} (its reasoning, bounded).
    review_blocks: list[dict] = field(default_factory=list)


# Returns a pipeline BuildResult for a loop candidate: the one the build made, or one
# assembled from what the build recorded; its diff carries the CAD exports the engine found
# Haskap's CAD check of this candidate made (outcome.generated, Diff.generated). ticket_id
# is not used.
def as_build(outcome, *, ticket_id: str = ""):
    generated = tuple(tuple(g) for g in getattr(outcome, "generated", ()) or ())
    if getattr(outcome, "build", None) is not None:
        b = outcome.build
        if tuple(b.diff.generated) == generated:
            return b
        return b.model_copy(update={"diff": b.diff.model_copy(update={"generated": generated})})
    from harness.models import BuildResult, Diff, SuiteResults

    patch = outcome.patch or ""
    lines = sum(1 for ln in patch.splitlines()
                if ln[:1] in "+-" and not ln.startswith(("+++", "---")))
    return BuildResult(
        builder_id=outcome.agent or "builder", approach_id=outcome.candidate_id,
        branch=outcome.branch or outcome.candidate_id, model=outcome.model or "",
        family=outcome.family or "", diff=Diff(patch=patch, files=tuple(outcome.files),
                                                 lines_changed=lines, generated=generated),
        test_results=SuiteResults(passed=bool(outcome.tests_passed), command="",
                                  summary=outcome.tests_summary or ""),
        worktree_path=outcome.worktree or "", candidate_id=outcome.candidate_id,
        commit_sha=outcome.commit,
        # A candidate taken up from the run that built it: its build's own efficacy
        # result and base facts, as recorded (taken_up_candidate.RECORDED).
        **{k: (tuple(v) if k == "efficacy_already_failing" else v)
           for k, v in (getattr(outcome, "recorded", None) or {}).items()
           if k in BuildResult.model_fields})


# Calls fn(candidate_id, *args, revision=<the build's commit>); a function (or test double)
# without a revision parameter is called with the candidate id alone.
# Returns: fn's result.
def of_revision(fn, build, *args):
    import inspect

    try:
        takes = "revision" in inspect.signature(fn).parameters
    except (TypeError, ValueError):
        takes = False
    if takes:
        return fn(build.candidate_id, *args, revision=getattr(build, "commit_sha", "") or "")
    return fn(build.candidate_id, *args)


# Judges outcome's candidate. Every verdict records one completeness report; a non-final
# verdict stops there.
# Inputs: final runs the full verdict; efficacy stands for the gate's efficacy check when
#   the loop measured the change's effect itself; tests_not_required (the reason) passes
#   the tests check for a version that needs no suite of its own (a task whose criteria no
#   test shows needs none either: pipeline.tests_without_suite); protected adds the
#   loop's protected inputs to the task's.
# Returns: the Verdict. On a final verdict it also runs the independent reviews (only when
#   stages has a review stage and config is given), the automated checks, the dependency
#   check and the gate, and sorts each failed gate check except human_approval into
#   blocking, haskap_side or checker_side. gate_passed is true when only human_approval
#   failed. When the reviewers' tree is refused (not the candidate's commit), every
#   failure goes to haskap_side.
# Errors: through the stages, completeness, checks and gate it calls.
# Side effects: records completeness, review, consensus, dependency, gate and (for a
#   refused tree) tree_mismatch events to audit; review calls are model requests.
async def judge(*, ticket, outcome, audit, round_no: int, specialists=None, stages=None,
                config=None, final: bool = False, human_approved: bool = False,
                protected: Sequence[str] = (), ledger=None,
                efficacy: tuple[bool, str] | None = None,
                measured: Sequence[Mapping] = (), tests_not_required: str = "",
                reviewed: bool = True,
                disputed: Mapping[str, Mapping] | None = None) -> Verdict:
    from harness import pipeline

    build = as_build(outcome, ticket_id=ticket.id)
    delivered = await _completeness(ticket=ticket, build=build, specialists=specialists,
                                    audit=audit, round_no=round_no, measured=measured)
    v = Verdict(completeness=delivered.record(),
                tests_passed=bool(build.test_results.passed
                                  and not build.test_results.collected_nothing),
                ref=f"rec:completeness/{build.candidate_id or 'candidate'}-r{round_no}")
    if not final:
        return v
    from harness.decide import acceptance_gate
    from harness.decide.gate import evaluate, resolve_consensus
    from harness.record import events

    outcome_c = resolve_consensus(branch=build.branch, verdicts=(), expected=0)
    # reviewed=False means the artifact kinds do not declare shared code review: the gate
    # has no reviewer coverage or consensus to check; declared specialist reviews still stand.
    if reviewed and stages is not None and getattr(stages, "review", None) is not None \
            and config is not None:
        failed_at: dict[int, datetime] = {}
        sets = await _reviews_admitted(build, ticket, config, stages, round_no, audit, failed_at,
                                       ledger)
        verdicts = sets[0]
        refused = tree_refused(verdicts)
        if refused is not None:
            # The reviewers were given another tree than the candidate's
            # commit: no review ran, and nothing is the work's to answer.
            audit.record(events.TreeMismatch(
                ticket_id=ticket.id, round=round_no, candidate_id=build.candidate_id or "",
                examined_by="review", commit=refused.commit or (build.commit_sha or ""),
                detail=str(refused)[:1000]))
            v.haskap_side.append(str(refused)[:600])
            v.tree_refused = str(refused)
            verdicts = BlockedReviews(str(refused))
        if isinstance(verdicts, BaseException):
            partial = getattr(verdicts, "verdicts", ())
            outcome_c = resolve_consensus(branch=build.branch, verdicts=partial,
                                          expected=getattr(verdicts, "expected", 0),
                                          missing_roles=tuple(getattr(verdicts, "missing_roles", ())))
            audit.record(events.ReviewFailed(ts=failed_at.get(id(verdicts), datetime.now(UTC)),
                                             ticket_id=ticket.id, round=round_no, branch=build.branch,
                                             error=str(verdicts), returned=len(partial),
                                             expected=getattr(verdicts, "expected", 0),
                                             missing=list(getattr(verdicts, "missing_roles", ()))))
        else:
            outcome_c = resolve_consensus(branch=build.branch, verdicts=verdicts,
                                          expected=len(verdicts))
            for rv in verdicts:
                audit.record(pipeline._verdict_event(ticket, round_no, build, rv, partial_set=False))
                if getattr(rv.verdict, "value", rv.verdict) == "block":
                    v.review_blocks.append({"role": str(getattr(rv.role, "value", rv.role)),
                                            "finding": str(rv.reasoning)[:600]})
                    ev_ = getattr(rv, "evidence", None)
                    outcome_e = getattr(rv, "evidence_outcome", None)
                    outcome_e = str(getattr(outcome_e, "value", outcome_e) or "")
                    shown = (ev_.model_dump(mode="json") if hasattr(ev_, "model_dump") else ev_)
                    v.blocking.append(
                        f"the {getattr(rv.role, 'value', rv.role)} review blocked: "
                        f"{str(rv.reasoning)[:500]}"
                        + (f" (its witness {outcome_e})" if outcome_e else "")
                        + (f" [witness: {str(shown)[:300]}]" if ev_ else ""))
        audit.record(pipeline._consensus_event(ticket, round_no, build, outcome_c))
        v.reviewed = True
        if any("review" in (c.get("aspects") or ()) for c in v.completeness.get("criteria") or ()):
            # A criterion that asks for independent review is shown by the
            # reviews just recorded (harness.decide.criterion_kind): read again.
            delivered = await _completeness(ticket=ticket, build=build, specialists=specialists,
                                            audit=audit, round_no=round_no, measured=measured)
            v.completeness = delivered.record()
    gate_cfg = config.gate if config is not None else None
    if gate_cfg is None:
        from harness.config import GateConfig

        gate_cfg = GateConfig()
    checks = await asyncio.to_thread(pipeline.automated_checks, build, gate_cfg,
                                     tuple(getattr(ticket, "requirement_changes", ()) or ()),
                                     ticket=ticket)
    await _dependency_check(build, ticket, stages, checks, audit, round_no)
    if tests_not_required and not checks.get("tests") and build.test_results.collected_nothing:
        # The loop's rule for this version (its builds' efficacy_exempted says
        # the same): no suite of its own is required; recorded with why.
        checks["tests"], checks["_details"]["tests"] = True, tests_not_required
    if efficacy is not None and not checks.get("efficacy"):
        # A measured loop shows its change's effect the way it was asked to:
        # the protected evaluator or rubric failed on the base (or an earlier
        # version) and passes on this candidate, re-measured by Haskap. That
        # stands for the revert-and-rerun a test-driven change gets; it is
        # said so in the gate's finding.
        checks["efficacy"], checks["_details"]["efficacy"] = efficacy
    required: dict[str, tuple[bool | None, str]] = {}
    if specialists is not None and hasattr(specialists, "required_results"):
        # Of the judged revision: a loop's builds share one candidate id, and
        # a later build's results are not this one's.
        required = dict(of_revision(specialists.required_results, build))
    acceptance = acceptance_gate.gate_check(delivered, build.commit_sha or "")
    if acceptance is not None:
        required[acceptance_gate.CHECK] = acceptance
    from harness.review.blind import diff_for_review

    result = evaluate(
        diff=build.gate_diff, outcome=outcome_c,
        # Freshness against the diff the reviewers were given (the stamp review_branch
        # puts on each verdict: denylisted paths removed, Haskap's CAD exports folded).
        reviewed_diff=diff_for_review(build.gate_diff, gate_cfg.denylist_paths)[0],
        check_results={**{k: val for k, val in checks.items() if not k.startswith("_")},
                       **{r: ok for r, (ok, _) in required.items()}},
        check_details={**checks["_details"], **{r: why for r, (_, why) in required.items()}},
        human_approved=human_approved, config=gate_cfg, also_required=tuple(required),
        protected_files=(*tuple(ticket.protected_files), *tuple(protected)),
        declared_files=(*ticket.expected_files, *ticket.new_files),
        review_expected=reviewed)
    result, handed = to_person(result, v.review_blocks, disputed)
    if handed:
        # Said on Approve as the gate's reviewer_consensus finding; never a builder's repair.
        v.blocking = [b for b in v.blocking
                      if not any(b.startswith(f"the {r} review blocked:") for r in handed)]
    # Unreviewed, the gate names the candidate it judged (no review's scrub_verified does).
    commit = tree = ""
    if not reviewed and build.commit_sha:
        from harness.review.tree_binding import tree_of

        commit = build.commit_sha
        tree = tree_of(build.worktree_path, commit) if build.worktree_path else ""
    audit.record(events.Gate(ticket_id=ticket.id, round=round_no, branch=build.branch,
                             passed=result.passed, failures=[f.check for f in result.failures],
                             findings=[f.model_dump() for f in result.findings],
                             reviewed=reviewed, commit=commit, tree=tree))
    # Ready for a person: every check passed but, at most, their approval,
    # which can only come after the change exists (as the build workflow's
    # awaiting_approval).
    v.gate_passed = bool(result.passed) or {f.check for f in result.failures} == {"human_approval"}
    v.gate_failures = [f.check for f in result.failures]
    for f in result.failures:
        if f.check == "human_approval":
            continue
        said = f"gate check {f.check} failed: {f.detail[:400]}"
        if v.tree_refused:
            # A verdict whose reviews could not run on the candidate's own
            # tree says nothing about the work: Haskap's, never a repair.
            v.haskap_side.append(said)
        elif haskap_side(f.check, f.detail):
            v.haskap_side.append(said)
        elif checker_side(f.check, specialists, build.candidate_id) or (
                f.check == "required_check:dependency_scan" and checks.get("dependency_scan") is None):
            # A dependency check that could not decide (or never ran) is the
            # checker's to answer, never a builder's repair.
            v.checker_side.append(said)
        else:
            v.blocking.append(said)
    return v


# Hands a reviewer's block the builder disputes to the person: when every review that blocked
# (blocks: Verdict.review_blocks) is of a role in disputed ({role: {"finding", "reason"}}: the
# same reviewer blocked on the same finding twice and the builder stated why it stands by its
# version, harness.loop.steps.review_dispute), the gate's failed reviewer_consensus finding
# becomes "disputed: <finding> / <builder's reason>", which the person decides on Approve
# (human_approval still fails until they do). Any other block, a missing reviewer or no
# dispute leaves the result as it is.
# Returns: (the gate result, the roles handed to the person).
def to_person(result, blocks: Sequence[Mapping], disputed: Mapping[str, Mapping] | None):
    roles = {str(b.get("role")) for b in blocks}
    cons = next((f for f in result.findings if f.check == "reviewer_consensus"), None)
    if not disputed or not roles or not roles <= set(disputed) or cons is None or cons.passed \
            or not str(cons.detail).startswith(f"{len(blocks)}/"):
        return result, []
    from harness.models import GateFinding, GateResult

    said = "; ".join(
        f"disputed: {' '.join(str(b.get('finding') or '').split())[:300]} / "
        f"{' '.join(str(disputed[str(b.get('role'))].get('reason') or '').split())[:300]}"
        for b in blocks)
    found = tuple(GateFinding(check=f.check, passed=True, detail=(
        f"{said} (the {', '.join(sorted(roles))} block is the person's to decide on Approve)"))
        if f is cons else f for f in result.findings)
    return GateResult(passed=all(f.passed for f in found), findings=found), sorted(roles)


# Stands for a review set that never ran because Haskap refused the tree it was to give
# the reviewers; carries no verdicts.
class BlockedReviews(RuntimeError):
    verdicts = ()
    expected = 0
    missing_roles = ()


# Returns the TreeMismatch in a review set's result (alone, or inside an exception group of
# a partial review), or None.
def tree_refused(result):
    from harness.review.tree_binding import TreeMismatch

    if isinstance(result, TreeMismatch):
        return result
    for exc in getattr(result, "exceptions", ()) or ():
        found = tree_refused(exc)
        if found is not None:
            return found
    return None


# Tells whether a failed required check is only the checking agent's to answer: its result
# on this candidate is classified as the checker's own unfound selectors (selector_fix),
# the checker's own assertion (anchoring), failing only in a replay without the session's
# pace or with no replay run (replay_agreement), or as assertions unrecorded or without a
# result (reassess). Such a failure is never a builder's repair.
def checker_side(check: str, specialists, candidate_id: str) -> bool:
    from harness.record import reassess
    from harness.specialists import anchoring, replay_agreement, selector_fix

    if not check.startswith("required_check:") or specialists is None:
        return False
    role = check.split(":", 1)[1]
    results = (getattr(specialists, "results", {}) or {}).get(candidate_id) or []
    r = next((x for x in results if getattr(x, "role", "") == role), None)
    return r is not None and getattr(r, "classification", "") in (
        selector_fix.CLASSIFICATION, replay_agreement.UNPACED_CLASSIFICATION,
        replay_agreement.NOT_REPLAYED, anchoring.CLASSIFICATION, reassess.UNRECORDED,
        reassess.NO_RESULT)


# Tells whether a failed gate check is one no change to the candidate can fix: the loop's
# own measured efficacy, reviewer coverage or consensus with no reviewer, or a missing
# evidence path or evidence gap. These are Haskap's to answer, never sent to a builder. A
# tests check with no tests is not: when the task's criteria are shown by tests, the builder
# adds them (pipeline.tests_without_suite), else the check is not applicable.
def haskap_side(check: str, detail: str) -> bool:
    d = detail.lower()
    if check == "required_check:efficacy":
        return True
    if check in ("reviewer_coverage", "reviewer_consensus") and "no reviewer" in d:
        return True       # no review ran: nothing the candidate can change
    return "no evidence path" in d or "evidence_gap" in d


# Produces and records the candidate's one completeness report: the build workflow's
# evaluate_run on its committed tree, inside the candidate's Python environment. If that
# fails, the report fails closed (nothing covered, with a note). Uncovered behaviour or
# measure criteria are then checked against Haskap's own measurements of the loop
# (measured).
# Returns: the report.
# Side effects: records the Completeness event; notes run environment changes.
async def _completeness(*, ticket, build, specialists, audit, round_no: int,
                        measured: Sequence[Mapping] = ()):
    from harness.decide import completeness
    from harness.record import events
    from harness.runtime import run_python

    try:
        with run_python.use(build.candidate_id or None):
            run_python.note_changes(audit, by=f"before the completeness check of "
                                              f"{build.candidate_id}")
            report = await asyncio.to_thread(
                completeness.evaluate_run, ticket=ticket, build=build, outcome=None,
                specialists=specialists, run_dir=audit.dir, round_no=round_no)
    except Exception as exc:  # noqa: BLE001 - fails closed: nothing is covered
        criteria, source = completeness.criteria_of(ticket)
        tests = getattr(specialists, "tests", None) if specialists is not None else None
        report = completeness.assess(
            criteria, source=source,
            note=f"the completeness check could not complete ({type(exc).__name__})",
            acceptance_ids=completeness.acceptance_test_ids(
                dict(tests.files) if tests is not None and not tests.rejected else {}))
    # Only a criterion a measurement can show whole: one with other parts
    # (records, a protected input) is never covered by its measurement alone.
    uncovered = [c for c in report.criteria if c["status"] == "uncovered"
                 and c.get("kind", "behaviour") in ("behaviour", "measure")]
    if measured and uncovered:
        from harness.decide import criteria_plan

        # The same stated evidence kinds as the first pass (never re-tagged).
        more = completeness.assess([completeness.Criterion(c["id"], c["text"]) for c in uncovered],
                                   source=report.source, checks=list(measured),
                                   kinds=criteria_plan.resolve(ticket))
        by_id = {c["id"]: c for c in more.criteria}
        report.criteria = [by_id.get(c["id"], c) for c in report.criteria]
    audit.record(events.Completeness(ticket_id=ticket.id, round=round_no, branch=build.branch,
                                     candidate_id=build.candidate_id, **report.record()))
    return report


# Opens the ledger batch of a round's reviews, whole or not at all (a candidate reviewed by
# some of its reviewers is not reviewed). It is sized by the review calls that will start on
# an API entry (RunBilling.paid_starts: the entries passed over because they are turned off,
# not authorized or otherwise unusable now are not counted, so a reviewer whose turned-off
# subscription falls to a paid backup has its place), and each reviewer role has its own
# places, so a call that moves to an API entry later never takes another reviewer's place.
# Inputs: pairs: (role value, model) of each review call of the round.
# Returns: (the Batch or None, the number of calls that start on an API entry).
# Errors: BudgetExceeded from Ledger.open_batch.
def open_review_batch(ledger, pairs):
    from collections import Counter

    from harness.subscription.policy import current

    starts = current().paid_starts(pairs)
    if ledger is None or not starts or not hasattr(ledger, "open_batch"):
        return None, len(starts)
    batch = ledger.open_batch(stage="review", roles=("security_reviewer", "architecture_reviewer"),
                              models=sorted({m for _r, m in starts}), size=len(starts),
                              shrinkable=False, members=dict(Counter(r for r, _m in starts)))
    return batch, len(starts)


# Runs the independent reviews of the candidate, admitted on the run's ledger as one batch
# (open_review_batch), as a build round's reviews are.
# Returns: pipeline._review_all's result.
# Side effects: opens and closes a ledger batch; sets the concurrent-call and batch context
#   variables for the duration.
async def _reviews_admitted(build, ticket, config, stages, round_no, audit, failed_at, ledger):
    from harness import pipeline
    from harness.record.budget import concurrent_calls, current_batch
    from harness.review.blind import select_reviewer_models

    pairs = [(r.value, m.model) for r, m in select_reviewer_models(build=build,
                                                                    config=config).items()]
    batch = parallel = None
    try:
        batch, paid = open_review_batch(ledger, pairs)
        parallel = concurrent_calls.set(max(paid, 1))
        admitted = current_batch.set(batch)
        try:
            return await pipeline._review_all([build], ticket, config, stages, round_no, audit,
                                              failed_at)
        finally:
            current_batch.reset(admitted)
    finally:
        if parallel is not None:
            concurrent_calls.reset(parallel)
        if batch is not None:
            ledger.close_batch(batch)


# Assesses a changed dependency manifest as the build workflow does
# (Stages.dependency_check) and writes the result into checks["dependency_scan"].
# Unreadable or contradictory dependency files get Haskap's own answer; no change is
# recorded as a skipped stage; no wired stage is recorded as not checked (incomplete).
# Side effects: records DependencyCheck or StageSkipped; a model request through the stage;
#   resume_notes.release for the dependency check role after a stage answer.
async def _dependency_check(build, ticket, stages, checks, audit, round_no) -> None:
    from harness.decide.checks import dependency_status
    from harness.decide.checks.deps import dependency_view, reader_of
    from harness.models import Role
    from harness.record import events

    view = dependency_view(build.gate_diff.patch, reader_of(build))
    changes = list(view.changes)
    if view.problems:
        # Its dependency files cannot be read or contradict each other:
        # Haskap's own answer, as the build workflow's gate gives it.
        from harness.pipeline import _dependency_specs

        answer = dependency_status.of_problems(view.problems)
        checks["dependency_scan"], checks.setdefault("_details", {})["dependency_scan"] = \
            dependency_status.gate_entry(answer)
        audit.record(events.DependencyCheck(
            ticket_id=ticket.id, round=round_no, branch=build.branch,
            changes=[d.name for d in changes], approved=False, candidate_id=build.candidate_id,
            specs=_dependency_specs(changes), risk="", findings=list(answer.findings),
            unknown_packages=list(answer.unknown_packages), notes=[], outcome=answer.outcome))
        return
    if not changes:
        audit.record(events.StageSkipped(ticket_id=ticket.id, round=round_no, stage="dependency_check",
                                         role=Role.DEPENDENCY_CHECK,
                                         condition="no dependency manifest changed in the candidate"))
        return
    if stages is None or getattr(stages, "dependency_check", None) is None:
        # Not checked: incomplete, as the build workflow's gate says it.
        checks["dependency_scan"], checks.setdefault("_details", {})["dependency_scan"] = \
            dependency_status.gate_entry(None, wired=False)
        audit.record(events.StageSkipped(ticket_id=ticket.id, round=round_no, stage="dependency_check",
                                         role=Role.DEPENDENCY_CHECK,
                                         condition="no dependency-check stage was wired"))
        return
    from harness.pipeline import _assessment, _dependency_specs

    answer = _assessment(await stages.dependency_check(build.gate_diff))
    approved = answer is not None and answer.approved
    # Could not complete, or no answer, is incomplete (None), not a refusal;
    # with the gate's words (the build workflow's own rule).
    checks["dependency_scan"], said = dependency_status.gate_entry(answer)
    if said:
        checks.setdefault("_details", {})["dependency_scan"] = said
    audit.record(events.DependencyCheck(ticket_id=ticket.id, round=round_no, branch=build.branch,
                                        changes=[d.name for d in changes], approved=approved,
                                        candidate_id=build.candidate_id,
                                        specs=_dependency_specs(changes),
                                        risk=answer.risk if answer is not None else "",
                                        findings=list(answer.findings) if answer is not None else [],
                                        unknown_packages=list(answer.unknown_packages)
                                        if answer is not None else [],
                                        notes=list(answer.notes) if answer is not None else [],
                                        outcome=answer.outcome if answer is not None
                                        else dependency_status.INCOMPLETE))
    from harness.agents import resume_notes

    resume_notes.release(audit, Role.DEPENDENCY_CHECK.value, "the final checks read its answer")


# Returns the completeness record of process requirements verified from execution records
# (completeness.assess with execution rows), never from a test.
def process_report(items: Sequence[Mapping], rows: Sequence[Mapping]) -> dict[str, Any]:
    from harness.decide import completeness

    criteria = [completeness.Criterion(str(i["id"]), str(i["text"])) for i in items]
    return completeness.assess(criteria, source="loop", execution=list(rows)).record()
