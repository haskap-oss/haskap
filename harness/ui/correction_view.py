# harness/ui/correction_view.py
# Purpose: Splits browser acceptance evidence into what stands after selector corrections and the history it replaces.
# Used by: harness.ui.reader, harness.ui.reassessed_view.
#
# When an assertion's selector matched nothing, its author may correct the selector and
# Haskap replays the steps with it (harness.specialists.selector_fix). The recorded
# evidence keeps every line in order, the failure before the correction included:
# correct as history, but misleading as the current state. split() separates the two:
# "evidence" is what stands now (each corrected assertion's result on the replay plus a
# "selector corrected: <old> → <new> (<reason>)" line, then every other line), and
# "history" holds the pre-correction failures of corrected or withdrawn assertions and
# the "replaying ... failed the same way" line once every assertion it was said of has
# been corrected and held, or withdrawn. Read only, from the specialist_checked record.

from __future__ import annotations

import re
from collections.abc import Mapping, Sequence

# What runners.browser_acceptance writes of a failed assertion, and of the
# replay without the model (harness.specialists.runners).
_FAILED = re.compile(r"^assertion (\S+) \(.*\): expected ")
_SETTLED = re.compile(r"^assertion (\S+): selector corrected by its author from ")
_WITHDRAWN = re.compile(r"^assertion (\S+): withdrawn by its author")
REPLAYED_SAME = "replaying the recorded steps without the model failed the same way"
# The corrections whose replay ran (or could not): a rejected one changed nothing.
_DONE = ("passed", "failed", "not_rerun")


# Returns the evidence line for a corrected assertion's own result on Haskap's replay:
# held, expected/found (found cut to 200 characters), or not replayed with the reason.
def _result(c: Mapping, a: Mapping | None) -> str:
    sel = c.get("new_selector") or (a or {}).get("selector") or ""
    head = f"assertion {c.get('assertion')} ({c.get('kind') or (a or {}).get('kind') or ''} {sel})"
    if c.get("result") == "passed":
        return f"{head}: held"
    if c.get("result") == "failed":
        expected = (a or {}).get("expected")
        found = str(c.get("actual") if c.get("actual") is not None else (a or {}).get("actual"))
        return f"{head}: expected {expected!r}, found {found[:200]!r}"
    return f"{head}: not replayed ({c.get('detail') or 'no result was recorded'})"


# Returns "selector corrected: <old> → <new>" for one correction, with " (<reason>)"
# when it has a reason.
def correction_line(c: Mapping) -> str:
    return (f"selector corrected: {c.get('old_selector')} → {c.get('new_selector')}"
            + (f" ({c.get('reason')})" if c.get("reason") else ""))


# Splits a browser result's evidence into what stands now and the history it replaces.
# Inputs: corrections whose result is passed, failed or not_rerun count (the last one per
#   assertion wins); withdrawn assertions come from corrections with result "withdrawn"
#   and from assertions marked withdrawn.
# Returns: (evidence, history). Evidence lists each correction's result and line and
#   each withdrawal first, then the other recorded lines. Without a counted correction
#   or a withdrawal: (the evidence as recorded, []).
def split(evidence: Sequence[str], corrections: Sequence[Mapping],
          assertions: Sequence[Mapping] = ()) -> tuple[list[str], list[str]]:
    done: dict[str, Mapping] = {}
    for c in corrections or ():
        if isinstance(c, Mapping) and c.get("result") in _DONE and c.get("assertion"):
            done[str(c["assertion"])] = c          # the last correction of each stands
    # Withdrawn by their author (harness.specialists.anchoring): not counted,
    # so their failures are history too, never the result's current state.
    gone = {str(c["assertion"]) for c in corrections or () if isinstance(c, Mapping)
            and c.get("result") == "withdrawn" and c.get("assertion")}
    gone |= {str(a.get("id")) for a in assertions or () if isinstance(a, Mapping)
             and a.get("withdrawn")}
    lines = [str(x) for x in evidence or ()]
    if not done and not gone:
        return lines, []
    by_id = {str(a.get("id")): a for a in assertions or () if isinstance(a, Mapping)}
    failed_before = {m.group(1) for x in lines if (m := _FAILED.match(x))}
    settled = {aid for aid, c in done.items() if c.get("result") == "passed"} | gone
    state: list[str] = []                  # what stands now, said first
    rest: list[str] = []
    history: list[str] = []
    said: set[str] = set()
    for x in lines:
        m = _FAILED.match(x) or _SETTLED.match(x)
        aid = m.group(1) if m else ""
        if aid in done and aid not in gone:
            if _FAILED.match(x):
                history.append(x)
            if aid not in said:
                said.add(aid)
                state += [_result(done[aid], by_id.get(aid)), correction_line(done[aid])]
            continue
        if aid in gone and _FAILED.match(x):
            history.append(x)
            continue
        if _WITHDRAWN.match(x):
            state.append(x)
            continue
        if x == REPLAYED_SAME and failed_before and failed_before <= settled:
            history.append(x)
            continue
        rest.append(x)
    for aid, c in done.items():
        if aid not in said and aid not in gone:
            state += [_result(c, by_id.get(aid)), correction_line(c)]
    return state + rest, history
