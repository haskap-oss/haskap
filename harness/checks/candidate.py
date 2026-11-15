# harness/checks/candidate.py
# Purpose: The deterministic checks of a candidate code change, shared by the loop engine and
#   the catalog's host: the automated checks (tests, secrets, efficacy, the dependency view),
#   the dependency check where no model is asked, and the verdict and consensus events.
# Used by: harness.host.checks (a host run's check of a code change), harness.pipeline (which
#   re-exports these names for the loop engine and its callers), harness.loop.judge.
#
# Moved from harness.pipeline and harness.loop.judge unchanged, so the host's candidate checks
# need nothing of the loop engine. The tests check of a suite that ran no test, as the task's
# criteria decide it, stays the loop engine's (harness.pipeline.tests_without_suite, which needs
# the task's criteria and the CAD library) and is passed in as no_suite. No model, network or
# SDK imports.

from __future__ import annotations

from collections.abc import Sequence
from dataclasses import dataclass

from harness.checks import dependency_status
from harness.checks.deps import dependency_view
from harness.checks.deps import reader_of as deps_reader_of
from harness.checks.efficacy import is_test_file
from harness.checks.gate import DECISION_POLICY
from harness.checks.requirement_changes import removal_waives_efficacy
from harness.checks.secrets import scan_secrets
from harness.config import GateConfig
from harness.models import (
    BuildResult,
    ConsensusOutcome,
    RequirementChange,
    Role,
    Ticket,
)
from harness.record import events

# The most of a finding the gate and the builders are given, with a marker past it.
_FINDING_CHARS = 2000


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
# Inputs: no_suite, when given, is the tests check of a candidate whose suite ran no test,
#   as the task's criteria decide it (harness.pipeline.tests_without_suite, which the loop
#   engine passes); a host run's change has no task criteria, so it gives none.
# Returns: {check: bool} for tests, secrets_scan, efficacy and dependency_scan
#   (True here; a wired dependency stage decides when manifests change), plus
#   underscore keys with findings and details for the gate.
def automated_checks(build: BuildResult, gate: GateConfig,
                     changes: Sequence[RequirementChange] = (), *,
                     no_suite: tuple[bool, str] | None = None) -> dict[str, bool]:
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


# Runs the dependency check of a candidate where no model is asked, as the loop engine's judge
# does it: the change's dependency files cannot be read or contradict each other (Haskap's own
# answer, dependency_status.of_problems); no dependency manifest changed (the stage is
# skipped); or a manifest changed and no dependency-check stage is wired (wired False:
# incomplete, never a refusal).
# Inputs: checks is automated_checks' result, whose dependency_scan entry is set here; audit
#   has record(event); ticket has id.
# Returns: (settled, changes): settled True when one of those decided it and it was recorded;
#   False with the changes for the wired stage to judge.
# Side effects: a dependency_check or stage_skipped event on audit.
def dependency_check(build, ticket, checks: dict, audit, round_no: int, *,
                     wired: bool) -> tuple[bool, list]:
    from harness.checks.deps import dependency_view, reader_of

    view = dependency_view(build.gate_diff.patch, reader_of(build))
    changes = list(view.changes)
    if view.problems:
        # Its dependency files cannot be read or contradict each other:
        # Haskap's own answer, as the build workflow's gate gives it.
        answer = dependency_status.of_problems(view.problems)
        checks["dependency_scan"], checks.setdefault("_details", {})["dependency_scan"] = \
            dependency_status.gate_entry(answer)
        audit.record(events.DependencyCheck(
            ticket_id=ticket.id, round=round_no, branch=build.branch,
            changes=[d.name for d in changes], approved=False, candidate_id=build.candidate_id,
            specs=_dependency_specs(changes), risk="", findings=list(answer.findings),
            unknown_packages=list(answer.unknown_packages), notes=[], outcome=answer.outcome))
        return True, changes
    if not changes:
        audit.record(events.StageSkipped(ticket_id=ticket.id, round=round_no, stage="dependency_check",
                                         role=Role.DEPENDENCY_CHECK,
                                         condition="no dependency manifest changed in the candidate"))
        return True, changes
    if not wired:
        # Not checked: incomplete, as the build workflow's gate says it.
        checks["dependency_scan"], checks.setdefault("_details", {})["dependency_scan"] = \
            dependency_status.gate_entry(None, wired=False)
        audit.record(events.StageSkipped(ticket_id=ticket.id, round=round_no, stage="dependency_check",
                                         role=Role.DEPENDENCY_CHECK,
                                         condition="no dependency-check stage was wired"))
        return True, changes
    return False, changes
