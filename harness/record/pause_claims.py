# harness/record/pause_claims.py
# Purpose: Checks a paused run's page claims against its records.
# Used by: harness.record.truthful (unbacked).
# Three claims a pause can make untrue, each recomputed from the records (not from
# harness.ui.pause_words, which the pages use):
# the ending: a run whose last `ticket_outcome` is a pause is said to have paused, never
# "ended", and no ending uses the words of a loop that handed its work on
# (`loop_outcome` `handed_on`); what it left undone is "not reached" because it paused.
# The cause of a pause: the page's words for the last limit checkpoint name the limit the
# run's latest checkpoint is of (checkpoint `kind` `resume_scope` with reason "limit" is
# the request limit, with "outside" the approved resume plan; `plan_limit` is a plan's
# usage limit). "Failed" for a check: a check is shown failed only with a recorded failed
# run of it (`check_ended`), and never the regression (efficacy) check of a build a pause
# cut short, which decides nothing.

from __future__ import annotations

from collections.abc import Mapping, Sequence
from pathlib import Path

# The ticket outcomes that are a pause (resumable; nothing ended).
PAUSES = ("paused_limit", "paused_budget", "paused_scope", "escalated_request_bound",
          "paused_by_owner")
# A check's recorded outcome that is a failure (harness.ui.execution).
FAILED = ("failed", "error", "unverified", "could_not_run", "collected_nothing")
# What a checkpoint at a limit must name, by the run's checkpoint (kind, reason),
# and what it must not say then.
CAUSE = {("resume_scope", "limit"): "request limit",
         ("resume_scope", "outside"): "approved resume plan",
         ("plan_limit", ""): "usage limit"}


# Returns: The status of the run's last `ticket_outcome`, or "".
def _status(rows: Sequence[Mapping]) -> str:
    outs = [r for r in rows if r.get("event") == "ticket_outcome"]
    return str(outs[-1].get("status") or "") if outs else ""


# Returns: One line per page ending sentence (activity timeline and feed) that says a
#   paused run ended or stopped, or uses a handed-on loop's words.
def _ending(rows: Sequence[Mapping], view: Mapping) -> list[str]:
    status = _status(rows)
    out: list[str] = []
    loops = [r for r in rows if r.get("event") == "loop_outcome"]
    handed_on = bool(loops) and loops[-1].get("status") == "handed_on"
    for o in view.get("timeline") or ():
        if o.get("event") not in ("outcome", "not_reached"):
            continue
        if o.get("event") == "not_reached":
            if status in PAUSES and not o.get("paused"):
                out.append("activity: says what the run left undone was not reached because it "
                           f"stopped; the run recorded {status!r}, a pause")
            continue
        # As the Activity tab says it (index.html opSentence 'outcome').
        if o.get("status") == "awaiting_approval" or o.get("credentials") \
                or o.get("status") == "escalated_request_bound":
            continue
        said = (f"The run ended: {o['loop']}" if o.get("loop") else str(o.get("said") or "")
                or f"The run ended: {o.get('status')}")
        if status in PAUSES and ("ended" in said.lower() or "paus" not in said.lower()):
            out.append(f"activity ending: says {said!r}; the run recorded {status!r}, a pause")
        if o.get("loop") and handed_on:
            out.append(f"activity ending: says the run ended {o['loop']!r}, the words of a loop "
                       "that handed its work on")
    if status in PAUSES:
        for a in view.get("activity") or ():
            what = str(a.get("what") or "")
            if a.get("event") == "ticket_outcome" and what.startswith("the task ended"):
                out.append(f"activity feed: says {what!r}; the run recorded {status!r}, a pause")
    return out


# Returns: One line per page wording of the last limit checkpoint that does not name the
#   cause the latest checkpoint records (CAUSE) or names another; [] when the run is not
#   paused, has no limit checkpoint, or its checkpoint kind has no CAUSE entry.
# Errors: Through harness.record.checkpoints.latest when audit.jsonl has a corrupt record.
def _cause(run_dir: Path, rows: Sequence[Mapping], view: Mapping) -> list[str]:
    from harness.record import checkpoints

    limits = [i for i, r in enumerate(rows) if r.get("event") == "state_checkpoint"
              and r.get("reason") == "limit"]
    if not limits or _status(rows) not in PAUSES:
        return []
    content = (checkpoints.latest(Path(run_dir)) or {}).get("content") or {}
    kind = str(content.get("kind") or "")
    key = (kind, str(content.get("reason") or "") if kind == "resume_scope" else "")
    want = CAUSE.get(key)
    if want is None:
        return []
    others = [w for w in CAUSE.values() if w != want]
    out: list[str] = []
    said = [(f"activity {o.get('id')}", str(o.get("words") or ""))
            for o in view.get("timeline") or ()
            if o.get("loop_event") == "state_checkpoint" and o.get("record") == limits[-1]]
    said += [(f"activity feed {a.get('ts')}", str(a.get("what") or ""))
             for a in view.get("activity") or () if a.get("event") == "state_checkpoint"
             and "limit" in str(a.get("what") or "")][-1:]
    for where, words in said:
        if want not in words or any(w in words for w in others):
            out.append(f"{where}: says {words!r}; the run's checkpoint is of {kind!r}"
                       + (f" ({key[1]})" if key[1] else "") + f", its {want}")
    return out


# Returns: (round, candidate) of each build a pause cut short: a builder whose call ended
#   "paused", or ended "error" in a paused run in a round where a builder's request limit
#   paused it.
def _cut(rows: Sequence[Mapping]) -> set[tuple[int, str]]:
    status = _status(rows)
    named = {int(r.get("round") or 0) for r in rows if r.get("event") == "request_limit_paused"
             and r.get("agent") == "builder"}
    return {(int(r.get("round") or 0), str(r.get("candidate_id") or "")) for r in rows
            if r.get("event") == "role_ended" and r.get("role") == "builder"
            and (r.get("outcome") == "paused" or (r.get("outcome") == "error" and status in PAUSES
                                                 and int(r.get("round") or 0) in named))}


# Returns: One line per check the page shows failed with no failed run recorded, or whose
#   build a pause cut short (efficacy). Acceptance tests and the app launch are not checked here.
def _checks(rows: Sequence[Mapping], view: Mapping) -> list[str]:
    ran: dict[tuple, str] = {}
    for r in rows:
        if r.get("event") == "check_ended":
            ran[(str(r.get("check") or ""), int(r.get("round") or 0),
                 str(r.get("candidate_id") or ""))] = str(r.get("outcome") or "")
    cut = _cut(rows)
    shown = [("activity", o) for o in view.get("timeline") or () if o.get("kind") == "check"]
    shown += [("execution", x) for x in (view.get("execution") or {}).get("executions") or ()
              if x.get("kind") == "check"]
    out: list[str] = []
    for where, o in shown:
        if o.get("state") != "failed" or o.get("check") in ("acceptance_tests", "app_launch"):
            continue
        key = (str(o.get("check") or ""), int(o.get("round") or 0), str(o.get("candidate_id") or ""))
        rec = ran.get(key)
        if rec is None:
            out.append(f"{where} {o.get('id')}: shown failed; no run of it is recorded")
        elif rec not in FAILED:
            out.append(f"{where} {o.get('id')}: shown failed; its recorded outcome is {rec!r}")
        elif key[0] == "efficacy" and key[1:] in cut:
            out.append(f"{where} {o.get('id')}: shown failed; its build was cut short by the "
                       "run's pause, so it decided nothing (not reached)")
    return out


# Returns: One line per pause claim of the run page that the records do not back; [] when all agree.
def unbacked(run_dir: Path, rows: Sequence[Mapping], view: Mapping) -> list[str]:
    return [*_ending(rows, view), *_cause(Path(run_dir), rows, view), *_checks(rows, view)]


__all__ = ("unbacked",)
