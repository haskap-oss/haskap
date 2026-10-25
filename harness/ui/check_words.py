# harness/ui/check_words.py
# Purpose: Words what a browser check and the gate came to, from their records, the same way in every view.
# Used by: harness.record.truthful, harness.ui.reader, harness.ui.reassessed_view, harness.ui.run_graph,
#   harness.ui.story.
#
# Each view words a check from what its records say, so no view contradicts them:
# browser_count counts the browser assertions that stand (a withdrawn assertion is said
# as a withdrawal, a correction as a correction); gate_kinds reads each failed check of
# the gate's record as incomplete ("<name>: incomplete", harness.decide.gate) or failed
# and names every one; ending words a gate ending from those kinds, so a run whose
# required checks only could not complete is not said to be refused at the gate.

from __future__ import annotations

from collections.abc import Mapping, Sequence
from typing import Any

# A required check's name in the gate's record, as a person knows it.
CHECK_NAME = {
    "dependency_scan": "dependency check", "browser_acceptance": "browser acceptance",
    "visual_inspection": "visual inspection", "secrets_scan": "secret scan",
    "tests": "tests", "efficacy": "regression test",
    "acceptance_criteria": "acceptance tests",
}
# What helps when a check could not complete, by check: never "adjust the task".
_WHEN_INCOMPLETE = {
    "dependency_scan": ("Run it again once the dependency check can verify the packages: "
                        "with web search on for it, or with the release evidence in the task."),
}
_WHEN_INCOMPLETE_ANY = "Run it again once the check can run."


# Returns key k of a mapping, or attribute k of an object (records are either), else default.
def _g(x: Any, k: str, default: Any = None) -> Any:
    return x.get(k, default) if isinstance(x, Mapping) else getattr(x, k, default)


# Returns "<n> <word>" with "s" added unless n is 1.
def _plural(n: int, word: str) -> str:
    return f"{n} {word}{'' if n == 1 else 's'}"


# Words a browser result's assertion count as Review says it.
# Inputs: outcome is the result's outcome; word its display word (outcome when empty);
#   assertions and corrections are the result's records (non-mappings are ignored).
# Returns: {"word", "head", "notes", "counted", "held", "failed", "session_only",
#   "no_result", "withdrawn", "corrected"}. Withdrawn assertions are not counted. An
#   assertion that held only in the model's session (its replay did not pass) or that
#   recorded no result is counted neither as held nor as failed. "corrected" counts the
#   corrections whose replay ran or could not run (passed, failed, not_rerun).
def browser_count(outcome: str, word: str, assertions: Sequence[Mapping],
                  corrections: Sequence[Mapping] = ()) -> dict:
    rows = [a for a in assertions or () if isinstance(a, Mapping)]
    gone = [a for a in rows if a.get("withdrawn")]
    counted = [a for a in rows if not a.get("withdrawn")]
    # Held in the model's session and not in Haskap's replay of its steps:
    # never counted as held (harness.specialists.replay_agreement).
    only = sum(1 for a in counted if a.get("passed") and isinstance(a.get("replay"), Mapping)
               and a["replay"].get("passed") is not True)
    held = sum(1 for a in counted if a.get("passed")) - only
    # Recorded with no result: never held, and never said as failed either.
    none = sum(1 for a in counted if a.get("passed") is None and "passed" in a)
    failed = len(counted) - held - only - none
    word = str(word or outcome or "").lower()
    session = (f"; {only} held only in the model's session" if only else "") + (
        f"; {none} recorded no result" if none else "")
    only += none
    if not rows:
        head = word
    elif failed:
        lead = "" if outcome == "failed" else (
            "not blocking, " if outcome == "passed" else word + ", ")
        head = f"{lead}{failed} of {len(counted)} failed ({held} held{session})"
    else:
        head = f"{word}, {held} of {len(counted)} held" + (f" ({session[2:]})" if only else "")
    # A correction whose replay ran (or could not), by what it changed.
    done = [c for c in corrections or () if isinstance(c, Mapping)
            and c.get("result") in ("passed", "failed", "not_rerun")]
    expected = sum(1 for c in done if c.get("new_expected") is not None)
    selectors = len(done) - expected
    extra = []
    if selectors:
        extra.append(f"{_plural(selectors, 'selector')} corrected by the checker")
    if expected:
        extra.append(f"{_plural(expected, 'expected value')} corrected by the checker")
    if gone:
        unlinked = sum(1 for a in gone if a.get("unlinked"))
        why = ("not tied to the task" if unlinked == len(gone) else
               "contradicting another assertion" if not unlinked else
               "not tied to the task or contradicting another assertion")
        extra.append(f"{_plural(len(gone), 'assertion')} withdrawn by the checker: {why}")
    # ``word``: the whole line; ``head`` and ``notes``: the same words, the
    # count on a checklist row's head and what the checker did on its line.
    return {"word": head + (f" ({'; '.join(extra)})" if extra else ""),
            "head": head, "notes": extra, "counted": len(counted), "held": held, "failed": failed,
            "session_only": only - none, "no_result": none,
            "withdrawn": len(gone), "corrected": len(done)}


# Returns the note for a withdrawn assertion's row: "by the checker", why it was
# withdrawn (tied to no criterion, or contradicting another assertion) and its reason.
def withdrawn_note(a: Mapping) -> str:
    w = a.get("withdrawn") or {}
    why = str(_g(w, "reason", "") or "").strip()
    tie = ("tied to no criterion" if a.get("unlinked") else
           "contradicting another assertion" if a.get("contradiction") else "")
    return "by the checker" + (f", {tie}" if tie else "") + (f": {why}" if why else "")


# Sorts the checks the gate failed on (human_approval excluded) by what their records say.
# Inputs: findings are the gate's findings (mappings or objects with check/detail);
#   failures are its failure keys ("required_check:<name>" or a plain name).
# Returns: {"incomplete": [names], "failed": [names]}; a required check is incomplete
#   when its finding's detail starts with "<name>: incomplete". Names are CHECK_NAME's,
#   else the key with underscores as spaces.
def gate_kinds(findings: Sequence[Any], failures: Sequence[str]) -> dict:
    out: dict[str, list[str]] = {"incomplete": [], "failed": []}
    by = {str(_g(f, "check", "")): f for f in findings or ()}
    for key in failures or ():
        if key == "human_approval":
            continue
        name = key.split(":", 1)[1] if key.startswith("required_check:") else key
        detail = str(_g(by.get(key), "detail", "") or "")
        kind = ("incomplete" if key.startswith("required_check:")
                and detail.startswith(f"{name}: incomplete") else "failed")
        out[kind].append(CHECK_NAME.get(name, " ".join(name.split("_"))))
    return out


# Returns the last "gate" event of rows (dicts or typed events), or None.
def last_gate(rows: Sequence[Any]) -> Any:
    gates = [e for e in rows if str(_g(e, "event", "") or getattr(e, "EVENT", "")) == "gate"]
    return gates[-1] if gates else None


# An inspection's outcome that is a finished inspection without problems.
_INSPECTED_CLEAN = ("passed",)
# Outcomes of an inspection that did not complete (it ran no check of its
# own subject): the application did not start, or the check could not run.
_NOT_COMPLETED = ("incomplete", "inconclusive")


# Words an investigation's report when its inspections did not all complete cleanly.
# Inputs: rows are the run's events; the latest specialist_checked event per
#   (stage, role, candidate) counts.
# Returns: {"label", "next", "said", "report": True}, or None when no inspection is
#   recorded or every one completed and passed. An inspection with outcome incomplete or
#   inconclusive, or classified "launch" (the application did not start), did not complete.
def report_ending(rows: Sequence[Any]) -> dict | None:
    latest: dict[tuple, Any] = {}
    for e in rows:
        if str(_g(e, "event", "") or getattr(e, "EVENT", "")) == "specialist_checked":
            latest[(_g(e, "stage", ""), _g(e, "role", ""), _g(e, "candidate_id", None))] = e
    if not latest:
        return None
    done = [e for e in latest.values() if _g(e, "outcome", "") not in _NOT_COMPLETED
            and _g(e, "classification", "") != "launch"]
    clean = [e for e in done if _g(e, "outcome", "") in _INSPECTED_CLEAN]
    if len(clean) == len(latest):
        return None
    n = len(latest)
    missed = n - len(done)
    if not done:
        label = ("Report ready: the inspection did not complete" if n == 1 else
                 "Report ready: no inspection completed")
        nxt = ("The report has no completed inspection: read why in it, then run the task "
               "again once that is put right.")
    elif missed:
        label = f"Report ready: {missed} of {n} inspections did not complete"
        nxt = "Read the report: it says which inspections did not complete, and why."
    else:
        bad = len(done) - len(clean)
        label = f"Report ready: {bad} of {n} inspections found problems"
        nxt = "Read the report: it says what each inspection found."
    return {"label": label, "next": nxt, "said": "The run ended: " + label[:1].lower() + label[1:],
            "report": True}


# Words a loop ending of agent steps whose review could not verify the work (its last
# loop_outcome's detail heads with harness.loop.steps.UNVERIFIED_WORD): not a blocker
# outside the work.
# Returns: {"label", "next", "said", "unverified": True}, or None for any other ending.
def unverified_ending(rows: Sequence[Any]) -> dict | None:
    from harness.loop.steps import UNVERIFIED_WORD

    outs = [e for e in rows
            if str(_g(e, "event", "") or getattr(e, "EVENT", "")) == "loop_outcome"]
    detail = str(_g(outs[-1], "detail", "") or "") if outs else ""
    if not detail.startswith(UNVERIFIED_WORD + ": "):
        return None
    why = detail[len(UNVERIFIED_WORD) + 2:].strip()
    return {"label": UNVERIFIED_WORD,
            "next": (why + " Look at the work yourself, or put right what the reviewer "
                     "needed, then run it again.").strip(),
            "said": "The run ended: " + (why[:1].lower() + why[1:] if why else "not verified"),
            "unverified": True}


# Words a gate ending when no check refused the change.
# Returns: report_ending(rows) for status "report_ready"; unverified_ending(rows) for
#   "blocked_external"; for "escalated_gate" whose last gate failed only on required checks
#   that could not complete, {"label", "next", "said"} with advice for that check; None for
#   any other ending (the status's own words stand).
def ending(status: str, rows: Sequence[Any]) -> dict | None:
    if status == "report_ready":
        return report_ending(rows)
    if status == "blocked_external":
        return unverified_ending(rows)
    if status != "escalated_gate":
        return None
    g = last_gate(rows)
    if g is None:
        return None
    kinds = gate_kinds(_g(g, "findings") or [], _g(g, "failures") or [])
    if kinds["failed"] or not kinds["incomplete"]:
        return None
    names = kinds["incomplete"]
    which = ", ".join(names)
    keys = [k.split(":", 1)[-1] for k in _g(g, "failures") or () if k != "human_approval"]
    advice = _WHEN_INCOMPLETE.get(keys[0], _WHEN_INCOMPLETE_ANY) if len(keys) == 1 \
        else _WHEN_INCOMPLETE_ANY
    one = len(names) == 1
    label = (f"Stopped at the gate: {'a required check' if one else 'required checks'} "
             f"could not complete ({which})")
    return {"label": label,
            "next": (f"No check refused the change: the {which} could not complete. " + advice),
            "said": "The run " + label[:1].lower() + label[1:]}


__all__ = ("CHECK_NAME", "browser_count", "ending", "gate_kinds", "last_gate", "report_ending",
           "unverified_ending", "withdrawn_note")
