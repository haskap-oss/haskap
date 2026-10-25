# harness/ui/dependency_view.py
# Purpose: One account of the dependency check (outcome, round, candidate, reuse) for Activity, the Graph and Review.
# Used by: harness.ui.execution, harness.ui.reader, harness.ui.run_graph, harness.ui.story.
#
# The dependency check as every view says it: Activity, the Graph and Review read one
# account of it. Views that read the check separately could disagree: a check that ran
# between rounds (on an earlier round's revision, dependency_check "when: baseline")
# could be counted as a final-check failure while Review says nothing of it, and "I
# could not verify this version" could read as a refusal of the change. So outcome_of
# reads approved, refused (a risk the check showed) or incomplete (it could not assess
# what it names and showed no risk) by the engine's rule; bound ties each call of the
# check (its role_started, which carries no round) to the record of its answer;
# for_candidate gives the check that applies to one candidate (made on its revision, or
# on an earlier revision with the same dependency manifests, or why none applies); and
# reused/account say when the final checks used an earlier answer without asking again
# (same_as_round) and where it came from (taken up on resume).

from __future__ import annotations

from collections.abc import Sequence
from typing import Any

APPROVED, REFUSED, INCOMPLETE = "approved", "refused", "incomplete"
# The shared state and word (harness.ui.execution: a check that could not
# complete is a warning, never a pass and never a failure of the change).
STATE = {APPROVED: "completed", REFUSED: "failed", INCOMPLETE: "warning"}
WORD = {APPROVED: "Approved", REFUSED: "Refused", INCOMPLETE: "Could not complete"}


# Returns key k of a dict or attribute k of an object, else default.
def _g(e: Any, k: str, default: Any = None) -> Any:
    return e.get(k, default) if isinstance(e, dict) else getattr(e, k, default)


# Returns the event name of a dict row or a typed event, or "".
def _ev(e: Any) -> str:
    return str(_g(e, "event", "") or getattr(e, "EVENT", "") or "")


# Returns a dependency_check record's outcome by the one rule every reader uses
# (harness.decide.checks.dependency_status.outcome_of).
def outcome_of(e: Any) -> str:
    from harness.decide.checks import dependency_status

    return dependency_status.outcome_of(e)


# Returns where the check ran, in words: "between rounds N and N+1" for a baseline check,
# else "at the final checks of round N" (without numbers when the round is 0).
def where(e: Any) -> str:
    rnd = int(_g(e, "round", 0) or 0)
    if _g(e, "when") == "baseline":
        return f"between rounds {rnd} and {rnd + 1}" if rnd else "between rounds"
    return f"at the final checks of round {rnd}" if rnd else "at the final checks"


# Returns what the check said, one line each: its findings, then "Could not assess <package>".
def reasons(e: Any) -> list[str]:
    return [*(str(x) for x in _g(e, "findings") or []),
            *(f"Could not assess {p}" for p in _g(e, "unknown_packages") or [])]


# Returns the check's non-blocking notes (residual uncertainty, upgrade or compatibility
# notes) as strings; older records have none.
def notes(e: Any) -> list[str]:
    return [str(x) for x in _g(e, "notes") or []]


# Returns the Review line's sentence for the check's notes (at most three, each cut to
# 160 characters), or "" when it has none.
def _noted(e: Any) -> str:
    n = len(notes(e))
    return (f" It gave {n} note{'s' if n != 1 else ''} for information (not blocking): "
            + "; ".join(x[:160] for x in notes(e)[:3]) + ("; ..." if n > 3 else "")) if n else ""


# Returns one compact Activity line for a dependency_check record: approved (with its
# note count), could not complete (with why, said as not a refusal), or refused (with a
# risk above low).
def summary(e: Any, candidate: str = "") -> str:
    oc = outcome_of(e)
    unknown = len(_g(e, "unknown_packages") or [])
    on = f" on {candidate}" if candidate else ""
    if oc == APPROVED:
        n = len(notes(e))
        return (f"The dependency check approved the dependency changes{on}"
                + (f", with {n} note{'s' if n != 1 else ''} for information" if n else ""))
    if oc == INCOMPLETE:
        return (f"The dependency check could not complete{on}: "
                + (f"it could not verify {unknown} package{'s' if unknown != 1 else ''}" if unknown
                   else _undecided(e)) + "; this is not a refusal of the change")
    risk = str(_g(e, "risk", "") or "")
    return (f"The dependency check refused the dependency changes{on}"
            + (f" (risk {risk})" if risk and risk not in ("none", "low") else ""))


# Returns why an answer that names nothing it could not verify is undecided: a risk it
# rated above low with no finding, no answer, or that it could not verify them.
def _undecided(e: Any) -> str:
    risk = str(_g(e, "risk", "") or "")
    if risk and risk not in ("none", "low"):
        return f"it rated the risk {risk} but showed no finding"
    return "it gave no answer" if not risk else "it could not verify them"


# Ties each call of the dependency check to its answer.
# Returns: {index of the call's role_started in audit: the first dependency_check record
#   after that call's role_ended and before the next call of the check started}.
def bound(audit: Sequence[Any]) -> dict[int, Any]:
    out: dict[int, Any] = {}
    start: int | None = None
    ended = False
    for i, e in enumerate(audit):
        ev, role = _ev(e), _g(e, "role")
        role = getattr(role, "value", role)
        if ev == "role_started" and role == "dependency_check":
            start, ended = i, False
        elif ev == "role_ended" and role == "dependency_check" and start is not None:
            ended = True
        elif ev == "dependency_check" and start is not None and ended:
            out[start] = e
            start = None
    return out


# Returns [(index, record)] of each dependency_check record no call made: the final
# checks used the answer of an earlier round (same_as_round) without asking again.
def reused(audit: Sequence[Any]) -> list[tuple[int, Any]]:
    made = {id(r) for r in bound(audit).values()}
    return [(i, e) for i, e in enumerate(audit) if _ev(e) == "dependency_check"
            and int(_g(e, "same_as_round", 0) or 0) and id(e) not in made]


# Returns the run a record's answer was taken up from on resume, or "": the call bound
# to it (for a reused answer, to its round's record) ended "replayed", and the last
# resume_take_up record of that call names its origin_run_id.
def taken_up_from(audit: Sequence[Any], rec: Any) -> str:
    src = rec
    same = int(_g(rec, "same_as_round", 0) or 0)
    if same:
        src = next((e for e in reversed(audit[:_index(audit, rec)])
                    if _ev(e) == "dependency_check" and int(_g(e, "round", 0) or 0) == same),
                   None)
    if src is None:
        return ""
    start = next((i for i, r in bound(audit).items() if r is src), None)
    if start is None:
        return ""
    end = _index(audit, src)
    replayed = any(_ev(e) == "role_ended" and _role(e) == "dependency_check"
                   and str(_g(e, "outcome", "") or "") == "replayed" for e in audit[start:end])
    if not replayed:
        return ""
    took = [e for e in audit[start:end] if _ev(e) == "resume_take_up"
            and str(_g(e, "stage", "") or "") == "dependency_check"]
    return str(_g(took[-1], "origin_run_id", "") or "") if took else ""


# Returns the position of rec in audit by identity, or len(audit) when absent.
def _index(audit: Sequence[Any], rec: Any) -> int:
    return next((i for i, e in enumerate(audit) if e is rec), len(audit))


# Returns the role of a row as a string (an enum's value when it is one), or "".
def _role(e: Any) -> str:
    role = _g(e, "role")
    return str(getattr(role, "value", role) or "")


# Returns "run <the first 6 characters of the id after its 'run-' prefix>".
def short_run(run_id: str) -> str:
    return "run " + run_id.removeprefix("run-")[:6]


# Returns where a record's answer came from when it was not asked there ("its round N
# answer to the same dependency changes (not asked again)", "taken up from run <id>",
# or both), or "" for an answer asked there and then.
def account(audit: Sequence[Any], rec: Any) -> str:
    same = int(_g(rec, "same_as_round", 0) or 0)
    origin = taken_up_from(audit, rec)
    words = (f"its round {same} answer to the same dependency changes (not asked again)"
             if same else "")
    if origin:
        words += (", " if words else "") + f"taken up from {short_run(origin)}"
    return words


# Returns Activity's line for an answer the final checks used without asking again,
# with its origin run when taken up on resume and its outcome.
def reused_summary(audit: Sequence[Any], rec: Any) -> str:
    rnd, same = int(_g(rec, "round", 0) or 0), int(_g(rec, "same_as_round", 0) or 0)
    origin = taken_up_from(audit, rec)
    head = (f"The final checks of round {rnd} used the dependency check's round {same} answer "
            "to the same dependency changes" + (f", taken up from {short_run(origin)}"
                                                 if origin else ""))
    oc, unknown = outcome_of(rec), len(_g(rec, "unknown_packages") or [])
    if oc == INCOMPLETE:
        return (head + ": it could not complete ("
                + (f"it could not verify {unknown} package{'s' if unknown != 1 else ''}" if unknown
                   else _undecided(rec)) + "); this is not a refusal of the change")
    return head + (": it approved them" if oc == APPROVED else ": it refused them")


# Returns the dependency manifests recorded for the build of cand in round rnd (its last
# dependency_set at point "build"), or None.
def _manifests(audit: Sequence[Any], rnd: int, cand: str) -> dict | None:
    sets = [e for e in audit if _ev(e) == "dependency_set" and _g(e, "point") == "build"
            and int(_g(e, "round", 0) or 0) == rnd and str(_g(e, "candidate_id", "") or "") == cand]
    return dict(_g(sets[-1], "manifests") or {}) if sets else None


# Finds the dependency check that applies to candidate cand of round rnd.
# Returns: {"applies" ("here", "earlier" or "none"), "outcome", "state", "word", "line",
#   "reasons", "round", "where"} (with "notes" when a check applies). An earlier round's
#   check applies when its build recorded the same manifests. A skipped stage gives
#   "not checked" (a manifest changed and nothing checked it) or "not needed"; checks
#   only on other manifests give "not run on this revision". None when the records say
#   nothing of dependencies for it.
def for_candidate(audit: Sequence[Any], rnd: int, cand: str) -> dict | None:
    checks = [e for e in audit if _ev(e) == "dependency_check"]
    mine = [e for e in checks if int(_g(e, "round", 0) or 0) == rnd
            and str(_g(e, "candidate_id", "") or "") in ("", cand)]
    if mine:
        e = mine[-1]
        oc = outcome_of(e)
        how = account(audit, e)
        return {"applies": "here", "outcome": oc, "state": STATE[oc], "word": WORD[oc].lower(),
                # An answer used there and not asked there says so (``account``).
                "line": (f"Used {where(e)} on this revision: {how}." if int(
                    _g(e, "same_as_round", 0) or 0) else
                    f"{how[:1].upper()}{how[1:]}: it ran {where(e)} on this revision in that run."
                    if how else f"Ran {where(e)} on this revision.") + _noted(e),
                "reasons": reasons(e), "notes": notes(e), "round": rnd, "where": where(e)}
    own = _manifests(audit, rnd, cand)
    for e in reversed(checks):
        r, c = int(_g(e, "round", 0) or 0), str(_g(e, "candidate_id", "") or "")
        if r >= rnd or own is None or _manifests(audit, r, c) != own:
            continue
        oc = outcome_of(e)
        return {"applies": "earlier", "outcome": oc, "state": STATE[oc],
                "word": WORD[oc].lower() + f" on round {r}'s revision",
                "line": (f"Ran {where(e)} on round {r}'s revision (the same dependency "
                         "manifests as this one), not on this revision.") + _noted(e),
                "reasons": reasons(e), "notes": notes(e), "round": r, "where": where(e)}
    skipped = [e for e in audit if _ev(e) == "stage_skipped"
               and _g(e, "stage") == "dependency_check" and int(_g(e, "round", 0) or 0) == rnd]
    if skipped and "no dependency-check stage" in str(_g(skipped[-1], "condition", "") or ""):
        # A manifest changed and nothing checked it: not checked, never "not needed".
        return {"applies": "none", "outcome": "", "state": "not_reached", "word": "not checked",
                "line": "A dependency manifest changed; no dependency check was run on it.",
                "reasons": [], "round": rnd, "where": ""}
    if skipped:
        return {"applies": "none", "outcome": "", "state": "skipped", "word": "not needed",
                "line": "No dependency manifest changed.", "reasons": [], "round": rnd, "where": ""}
    if checks and own is not None:
        return {"applies": "none", "outcome": "", "state": "skipped",
                "word": "not run on this revision",
                "line": "It ran only on revisions with other dependency manifests.",
                "reasons": [], "round": rnd, "where": ""}
    return None
