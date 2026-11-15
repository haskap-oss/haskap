# harness/checks/dependency_status.py
# Purpose: Maps the dependency check's answers, records and gate findings onto five shared statuses.
# Used by: harness.decide.execution_evidence, harness.loop.judge, harness.pipeline,
#   harness.record.{claims,escalation_facts}, harness.ui.{dependency_view,run_graph}.
#   Also harness.checks.candidate.
#   Moved from harness.decide.checks.dependency_status, kept there as a re-export of this module for the old
#   system until it is deleted.
# The same five statuses in the answer, the gate, the loop's final checks, the escalation's
# facts and every view. satisfied: it approved the dependency changes (risk none or low,
# nothing it could not establish); its notes never block. failed: it refused them on a risk
# it showed (medium or high with at least one finding), or Haskap found the change's own
# dependency files unreadable or contradictory (of_problems); the only status a builder is
# asked to fix. undetermined: it could not decide (something it could not establish, a
# medium or high risk with no finding, a dependency file format Haskap does not read, or no
# answer); neither consent nor refusal, it fails the gate as incomplete and is never sent to
# the builders. not_checked: a manifest changed and no dependency-check stage ran; fails the
# gate as incomplete. inapplicable: no dependency manifest or lockfile version changed;
# passes the gate as not applicable, never as an approval. GATE_VALUE: True for satisfied
# and inapplicable, False for failed, None (incomplete, harness.decide.gate) otherwise.

from __future__ import annotations

from typing import Any

SATISFIED, FAILED, UNDETERMINED = "satisfied", "failed", "undetermined"
NOT_CHECKED, INAPPLICABLE = "not_checked", "inapplicable"
STATUSES = (SATISFIED, FAILED, NOT_CHECKED, UNDETERMINED, INAPPLICABLE)

# A ``dependency_check`` record's ``outcome`` and the status it is.
APPROVED, REFUSED, INCOMPLETE = "approved", "refused", "incomplete"
OF_OUTCOME = {APPROVED: SATISFIED, REFUSED: FAILED, INCOMPLETE: UNDETERMINED}

GATE_VALUE: dict[str, bool | None] = {SATISFIED: True, INAPPLICABLE: True, FAILED: False,
                                      UNDETERMINED: None, NOT_CHECKED: None}

# The gate's words. harness.decide.gate writes the finding's detail as
# "dependency_scan: <word>", then a U+2014 dash and these words.
INAPPLICABLE_DETAIL = "not applicable: no dependency manifest changed"
NOT_WIRED = "not checked: no dependency-check stage was wired"
NO_ANSWER = "the dependency check gave no answer"
COULD_NOT = "the dependency check could not complete: "


# Returns: Field `k` of a dict or an object, or `default`.
def _g(e: Any, k: str, default: Any = None) -> Any:
    return e.get(k, default) if isinstance(e, dict) else getattr(e, k, default)


# Returns: A dependency_check record's outcome: as recorded when valid; otherwise derived:
#   approved when `approved`; incomplete when it has unknown_packages and risk none, low or
#   unset; refused otherwise.
def outcome_of(e: Any) -> str:
    oc = str(_g(e, "outcome", "") or "")
    if oc in OF_OUTCOME:
        return oc
    if _g(e, "approved"):
        return APPROVED
    if _g(e, "unknown_packages") and str(_g(e, "risk", "") or "") in ("", "none", "low"):
        return INCOMPLETE
    return REFUSED


# Returns: The status a dependency_check record says.
def of_record(e: Any) -> str:
    return OF_OUTCOME[outcome_of(e)]


# Returns: The status of an assessment (harness.pipeline.DependencyAssessment); undetermined for None.
def of_answer(answer: Any) -> str:
    if answer is None:
        return UNDETERMINED
    return OF_OUTCOME[answer.outcome]


# Returns: (the gate's dependency_scan value, its words) for a changed manifest: from the
#   check's answer, for no answer (None), or for no stage (wired False). The words are empty
#   for a satisfied answer.
def gate_entry(answer: Any, *, wired: bool = True) -> tuple[bool | None, str]:
    if not wired:
        return GATE_VALUE[NOT_CHECKED], NOT_WIRED
    status = of_answer(answer)
    if answer is None:
        return GATE_VALUE[status], NO_ANSWER
    from harness.checks.candidate import _dependency_words

    said = _dependency_words(answer)
    if status == UNDETERMINED:
        if not answer.unknown_packages and answer.risk not in ("", "none", "low"):
            return GATE_VALUE[status], (COULD_NOT + f"it rated the risk {answer.risk} but "
                                        "showed no finding")
        return GATE_VALUE[status], COULD_NOT + said.split(": ", 1)[-1]
    return GATE_VALUE[status], "" if status == SATISFIED else said


# Returns: The status a gate's required_check:dependency_scan finding says, read back from
#   the word in its detail (before the U+2014 dash); any unrecognized word is failed.
def of_gate_finding(finding: Any) -> str:
    detail = str(_g(finding, "detail", "") or "")
    word = detail.split(" — ", 1)[0].split(": ", 1)[-1].strip()
    if word == "not applicable":
        return INAPPLICABLE
    if word == "passed":
        return SATISFIED
    if word == "incomplete":
        return NOT_CHECKED if NOT_WIRED in detail else UNDETERMINED
    return FAILED


# Builds the answer Haskap gives itself, without asking the check, when the change's
#   dependency files cannot be read or contradict each other (deps.dependency_view).
# Returns: A refused DependencyAssessment with the problems as findings when the change's own
#   files are at fault (a builder can fix them); else an incomplete one (a lockfile format
#   Haskap does not read); None when there are no problems. Never guessed, never consent.
def of_problems(problems: Any) -> Any:
    if not problems:
        return None
    from harness.checks.candidate import DependencyAssessment

    said = tuple(_problem_words(p) for p in problems)
    failed = tuple(s for p, s in zip(problems, said, strict=True)
                   if _g(p, "status", FAILED) == FAILED)
    if failed:
        return DependencyAssessment(approved=False, findings=failed)
    return DependencyAssessment(approved=False, incomplete=True, unknown_packages=said)


# Returns: A problem's words naming its file once, by its path in the tree.
def _problem_words(p: Any) -> str:
    file, words = str(_g(p, "file", "") or ""), str(_g(p, "words", "") or "")
    leaf = file.rsplit("/", 1)[-1]
    if leaf and words.startswith(leaf):
        return file + words[len(leaf):]
    return f"{file}: {words}" if file else words
