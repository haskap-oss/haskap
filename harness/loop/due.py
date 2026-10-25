# harness/loop/due.py
# Purpose: Decides which required tests and criteria a milestone loop's verification counts as due.
# Used by: harness.loop.engine, harness.ui.due_view.
#
# One rule for the engine that judges and the pages that show the judgement
# afterwards. At a milestone only the criteria in the engine's focus (the
# milestones verified so far and the current one) are judged. A failed or
# result-less required acceptance test whose criteria all belong to a later
# milestone, or that names no criterion, is reported as not yet due. A
# constraint's test is always due, and at the final verification every test is.
# Pure functions over records: no SDK, no model, no I/O.

from __future__ import annotations

from collections.abc import Iterable, Mapping, Sequence


# Maps each test named as counted evidence in a completeness record to the criterion ids
# it is evidence for.
# Returns: {test id: set of criterion ids}; evidence marked not_counted is skipped.
def owners(completeness: Mapping) -> dict[str, set[str]]:
    out: dict[str, set[str]] = {}
    for c in completeness.get("criteria") or ():
        if not isinstance(c, Mapping):
            continue
        for e in c.get("evidence") or ():
            if isinstance(e, Mapping) and e.get("kind") == "test" and not e.get("not_counted"):
                out.setdefault(str(e.get("test") or ""), set()).add(str(c.get("id") or ""))
    return out


# Lists the constraint ids a test is named for, matching "_<id>_" case-insensitively in
# the test function name (test_c1_x matches C1). Such a test is always due.
# Returns: the matching constraint ids, in constraint order.
def constraint_ids(test: str, constraints: Iterable[Mapping]) -> list[str]:
    name = f"_{str(test).split('::')[-1].lower()}_"
    return [str(c.get("id")) for c in constraints or ()
            if isinstance(c, Mapping) and c.get("id") and f"_{str(c['id']).lower()}_" in name]


# Lists the failed or result-less acceptance tests that are not yet due at this
# verification: tests that no constraint names and that own no criterion in focus.
# Inputs: focus is the criterion ids judged now; final marks the final verification.
# Returns: one {test, criteria, result, why} dict per such test; [] when final is true.
def not_yet_due(completeness: Mapping, *, focus: Sequence[str], final: bool,
                constraints: Iterable[Mapping] = ()) -> list[dict]:
    if final:
        return []
    acc = completeness.get("acceptance") if isinstance(completeness.get("acceptance"), Mapping) else {}
    failed = [str(t) for t in acc.get("failed") or ()]
    owner = owners(completeness)
    cons = list(constraints or ())
    later = []
    for tid in [*failed, *(str(t) for t in acc.get("unknown") or ())]:
        mine = owner.get(tid, set())
        if constraint_ids(tid, cons) or mine & set(focus):
            continue
        later.append({"test": tid, "criteria": sorted(mine),
                      "result": "failed" if tid in failed else "no result",
                      "why": (f"not yet due: it tests {', '.join(sorted(mine))}, which a "
                              "later milestone builds" if mine else
                              "not yet due: it names no criterion, so it is required at "
                              "the final verification")})
    return later


# Tells whether a criterion is judged at this verification.
# Returns: True when final is true, or the id is in focus or is a constraint id.
def criterion_due(criterion_id: str, *, focus: Sequence[str], final: bool,
                  constraints: Iterable[Mapping] = ()) -> bool:
    if final:
        return True
    return criterion_id in set(focus) or criterion_id in {
        str(c.get("id")) for c in constraints or () if isinstance(c, Mapping)}
