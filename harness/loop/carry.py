# harness/loop/carry.py
# Purpose: Carries criteria only a composed plan's final loop can show to that verdict.
# Used by: harness.loop.engine, harness.ui.context_view.
#
# In a composed plan only the last loop's verdict runs the shared checks: the
# independent reviews, the dependency check, browser acceptance and visual inspection
# (Phase.final). A criterion that asks for one of
# those (records:review of the finished change; records:dependencies with scope
# approved) can never be shown by an earlier loop, so there it is neither missing
# nor a Haskap defect: it is carried open, due at the final loop's verdict, with
# what shows it there (reason). Every other part of it (its tests, a measurement)
# is the earlier loop's to show; a criterion with any such part unshown or failed
# is not carried. A measurement is an earlier loop's to show when that loop
# measures with the task's evaluator or rubric; otherwise a measure part is
# carried to the loop that does (measured_later). Browser acceptance and visual
# inspection give no criterion a part of its own
# (harness.decide.criteria_plan), so a criterion they name is shown by its tests
# upstream and is not carried. A single-loop plan, and a composed plan's final
# loop, carry nothing. Pure functions over the completeness record and the task's
# stated evidence.

from __future__ import annotations

from collections.abc import Mapping, Sequence

# The parts only the final verdict shows, and who shows them there.
STAGES = {"review": "Review independently", "dependencies": "the dependency check"}


# Tells whether an unshown part of a criterion (measure, review or dependencies) is shown
# only at the final verdict, given the criterion's resolved kind and who measures later.
# Returns: measure: whether someone measures later; review: unless it reviews each
#   milestone; dependencies: when the scope is approved; any other part: False.
def _final_part(part: str, kind: Mapping, measured_later: str = "") -> bool:
    if part == "measure":
        return bool(measured_later)
    if part == "review":
        # A review of each milestone's candidate is refused before Start for a
        # loop (harness.decide.criteria_plan); only the finished change's is
        # the final verdict's.
        return not kind.get("each")
    if part == "dependencies":
        # Scope none is read from the candidate's own diff, here.
        return kind.get("dependencies") == "approved" or kind.get("scope") == "approved"
    return False


# Joins distinct non-empty words as "a, b and c".
def _join(words: Sequence[str]) -> str:
    words = list(dict.fromkeys(w for w in words if w))
    return words[0] if len(words) == 1 else ", ".join(words[:-1]) + " and " + words[-1]


# Returns the words saying where the carried parts are shown, for example "shown by
# Review independently in Refine against a rubric".
def reason(parts: Sequence[str], final_name: str, measured_later: str = "") -> str:
    stages = {**STAGES, "measure": measured_later}
    return f"shown by {_join([stages[p] for p in parts])} in {final_name}"


# Returns who measures a measure part in a loop that uses these task inputs
# (Phase.ticket_inputs): the fixed evaluator's or the rubric's measurement, or "" when that
# loop measures nothing of the task's.
def measured_by(inputs: Sequence[str], *, evaluator: bool, rubric: bool) -> str:
    if evaluator and "evaluator" in inputs:
        return "the fixed evaluator's measurement"
    if rubric and "rubric" in inputs:
        return "the rubric's measurement"
    return ""


# Finds each criterion of a completeness record whose only unshown parts are the final
# verdict's.
# Inputs: kinds is criteria_plan.resolve(ticket); final is the final loop ({index,
#   blueprint, name}); measured_later is who measures a measure part there (measured_by).
# Returns: {criterion id: {parts, shown, at, phase, loop, reason}} for uncovered process or
#   measure criteria whose evidence path is not false.
def due_later(criteria: Sequence[Mapping], kinds: Mapping[str, Mapping], *,
              final: Mapping, measured_later: str = "") -> dict[str, dict]:
    out: dict[str, dict] = {}
    for c in criteria:
        if c.get("status") != "uncovered" or c.get("kind") not in ("process", "measure") \
                or c.get("evidence_path") is False:
            continue
        unshown = [str(p) for p in c.get("unshown") or ()]
        kind = kinds.get(str(c.get("id"))) or {}
        if not unshown or not all(_final_part(p, kind, measured_later) for p in unshown):
            continue
        # Nothing of it failed (its status would be failing), and every other
        # part is shown on this candidate.
        out[str(c["id"])] = {
            "parts": unshown, "shown": [a for a in c.get("aspects") or () if a not in unshown],
            "at": str(final.get("blueprint") or ""), "phase": int(final.get("index", -1)),
            "loop": str(final.get("name") or ""),
            "reason": reason(unshown, str(final.get("name") or final.get("blueprint") or ""),
                             measured_later)}
    return out


# Returns the line for a carried criterion, for example "AC7 carried open to the final
# verdict: shown by Review independently in Refine against a rubric (tests shown here)".
def words(rid: str, due: Mapping) -> str:
    shown = list(due.get("shown") or ())
    return (f"{rid} carried open to the final verdict: {due.get('reason', '')}"
            + (f" ({_join(shown)} shown here)" if shown else ""))
