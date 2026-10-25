# harness/ui/pause_words.py
# Purpose: Words a paused run as paused (its ending, checkpoints, cut-short builds), from its records.
# Used by: harness.record.truthful, harness.ui.context_view, harness.ui.execution, harness.ui.reader,
#   harness.ui.run_graph, harness.ui.story, harness.ui.troubleshooting.
#
# A run that paused (its request limit, a call outside its approved resume plan, a
# plan's usage limit, an agent's request bound or a token limit, the spending
# threshold, or Pause in the UI) ended nothing, so:
# its ending reads "The run paused ...", never a loop's ending; an earlier loop of a
# composed plan that handed its work on (loop_outcome status handed_on) is not how the
# run ended either.
# A checkpoint saved at a limit names the limit the run recorded pausing at
# (request_limit_paused: its request limit, or a call outside the approved resume
# plan); only without such a record is it a usage limit.
# The regression check of a build the pause cut short decides nothing (the build never
# finished): it reads "not reached (the run paused)", with the recorded outcome kept
# beside it, never failed.
# harness.record.pause_claims checks the pages against the same records.
# A pause's sentence as an earlier record wrote it said the request counts at the pause
# ("8 used, 4 reserved by calls running now"); calls running then settle more after it,
# so every page view of a run (reader.live_view, run_graph.build, context_view.view,
# troubleshooting.build_run) says it without them (``timeless``), and the counts come from
# the run's request ledger when the page is read (scope_view, reader's request usage).

from __future__ import annotations

from collections.abc import Iterable, Mapping
from typing import Any

# The ticket outcomes that are a pause: resumable, nothing ended.
PAUSED = ("paused_limit", "paused_budget", "paused_scope", "escalated_request_bound",
          "paused_by_owner")

# The run's ending in words, by its recorded status.
ENDING = {
    "paused_limit": "The run paused with its work saved",
    "paused_budget": "The run paused at the spending threshold",
    "paused_scope": "The run paused before sending, with its work saved",
    "escalated_request_bound": "The run paused with its work saved: an agent used all its requests",
    "paused_by_owner": "You paused the run",
}
# ``paused_scope`` by what the run recorded pausing at. Two permissions, each
# named as itself, and neither the candidate's approval: more model
# requests (its request limit: "Approve the larger budget"), or work outside
# the approved resume plan ("Approve the larger resume").
SCOPE_ENDING = {
    "limit": ("The run paused at its request limit: approve the larger budget to give it more "
              "model requests"),
    "outside": ("The run paused before a call outside its approved resume plan: approve the "
                "larger resume to let that call run"),
}
# The run page's header and its sentence, by the same cause.
SCOPE_HEAD = {"limit": "Paused at its request limit",
              "outside": "Paused before work outside its approved plan"}
SCOPE_NEXT = {
    "limit": ("Its work is saved and nothing more was sent. Approve the larger budget below to "
              "give it more model requests."),
    "outside": ("Its work is saved and nothing more was sent. Approve the larger resume below "
                "to let that call run."),
}
# What Review and Changes say of its candidate: not yet offered for your
# approval, and the run page's control above names the other permission.
SCOPE_REVIEW = {
    "limit": ("The run paused at its request limit before its final checks, so there is nothing "
              "to approve here yet. Approve the larger budget at the top of the page to give it "
              "more model requests."),
    "outside": ("The run paused before a call outside its approved resume plan, before its final "
                "checks, so there is nothing to approve here yet. Approve the larger resume at "
                "the top of the page to let that call run."),
}
# A "limit" checkpoint by what the run recorded pausing at (context_view.CHECKPOINT_WHY's
# "at a usage limit" stands where nothing else is recorded).
CHECKPOINT_WHY = {"limit": "at the run's request limit",
                  "outside": "before a call outside the approved resume plan"}
# What a cut-short build's regression check reads.
NOT_REACHED = "not reached (the run paused)"
# Regression check outcomes that would otherwise read as a failure.
_UNDECIDED = ("unverified", "could_not_run")


# Returns key k of a dict row or attribute k of a typed event, else default.
def _get(e: Any, k: str, default: Any = "") -> Any:
    return e.get(k, default) if isinstance(e, Mapping) else getattr(e, k, default)


# Returns the event name of a dict row or a typed event, or "".
def _event(e: Any) -> str:
    return str(_get(e, "event") or getattr(e, "EVENT", "") or "")


# Returns the role of a row as a string (an enum's value when it is one), or "".
def _role(e: Any) -> str:
    r = _get(e, "role")
    return str(getattr(r, "value", r) or "")


# Tells whether status is one of the pause outcomes in PAUSED.
def is_pause(status: str) -> bool:
    return str(status or "") in PAUSED


# Returns the reason of the last request_limit_paused record: "limit" (the request
# limit), "outside" (a call outside the approved resume plan), or "" when none.
def pause_cause(rows: Iterable[Any]) -> str:
    cause = ""
    for e in rows:
        if _event(e) == "request_limit_paused":
            cause = str(_get(e, "reason") or "")
    return cause


# Returns what a run paused at a token limit stopped at, in words (token_pause's label
# without "Paused: "), or "" for any other run.
def token_words(run_dir: Any) -> str:
    from harness.ui import token_pause

    code = token_pause.code_of(run_dir)
    return token_pause.LABEL[code].removeprefix("Paused: ") if code else ""


# Returns a paused run's ending in words, or "" for a status that is not a pause.
# Inputs: rows are the run's events (for a paused_scope cause); with run_dir, a pause at
#   a token limit names that limit instead of "an agent used all its requests".
def ending(status: str, rows: Iterable[Any] = (), *, run_dir: Any = None) -> str:
    status = str(status or "")
    if status == "paused_scope":
        return SCOPE_ENDING.get(pause_cause(rows), ENDING[status])
    if status == "escalated_request_bound" and (said := token_words(run_dir)):
        return "The run paused with its work saved: " + said
    return ENDING.get(status, "")


# Returns a paused_scope run's phase (reader.phase_of) with the label, next sentence and
# review text of what it paused at; any other phase, or a "record" phase, unchanged.
def scope_phase(phase: dict, status: str, rows: Iterable[Any]) -> dict:
    cause = pause_cause(rows) if str(status or "") == "paused_scope" else ""
    if cause not in SCOPE_HEAD or phase.get("phase") == "record":
        return phase
    return {**phase, "label": SCOPE_HEAD[cause], "next": SCOPE_NEXT[cause],
            "review": SCOPE_REVIEW[cause]}


# Returns why a "limit" checkpoint was saved, from the last request_limit_paused since
# the previous limit checkpoint in before; "" for other reasons or when none is recorded
# (a usage limit).
def checkpoint_why(reason: str, before: Iterable[Any]) -> str:
    if reason != "limit":
        return ""
    cause = ""
    for e in before:
        ev = _event(e)
        if ev == "state_checkpoint" and str(_get(e, "reason") or "") == "limit":
            cause = ""                     # an earlier pause's checkpoint: its own
        elif ev == "request_limit_paused":
            cause = str(_get(e, "reason") or "")
    return CHECKPOINT_WHY.get(cause, "")


# Tells whether the last loop's recorded ending is how the run ended: the run did not
# pause and the loop did not hand its work on.
def loop_ending_applies(status: str, loop_status: str) -> bool:
    return not is_pause(status) and loop_status != "handed_on"


# Returns (round, candidate_id) of each build a pause cut short: its builder's
# role_ended outcome is "paused".
def paused_builds(rows: Iterable[Any]) -> set[tuple[int, str]]:
    out: set[tuple[int, str]] = set()
    for e in rows:
        if _event(e) != "role_ended" or _role(e) != "builder":
            continue
        if str(_get(e, "outcome") or "") == "paused":
            out.add((int(_get(e, "round") or 0), str(_get(e, "candidate_id") or "")))
    return out


# Tells whether a check result is one a cut-short build leaves undecided rather than
# failed: the efficacy (regression) check with outcome unverified or could_not_run.
def undecided(check: str, outcome: str) -> bool:
    return check == "efficacy" and outcome in _UNDECIDED


# Returns ``payload`` (a page view: dicts, lists, strings) with every string's request-limit
# pause sentence in its timeless words (harness.subscription.request_limit.timeless).
# Side effects: dicts and lists are changed in place; the same object is returned.
def timeless(payload: Any) -> Any:
    from harness.subscription.request_limit import timeless as words

    if isinstance(payload, str):
        return words(payload)
    if isinstance(payload, dict):
        for k, v in payload.items():
            payload[k] = timeless(v)
    elif isinstance(payload, list):
        for i, v in enumerate(payload):
            payload[i] = timeless(v)
    elif isinstance(payload, tuple):
        return tuple(timeless(v) for v in payload)
    return payload


__all__ = ("CHECKPOINT_WHY", "ENDING", "NOT_REACHED", "PAUSED", "SCOPE_HEAD", "SCOPE_NEXT",
           "SCOPE_REVIEW",
           "checkpoint_why", "ending", "is_pause", "loop_ending_applies", "pause_cause",
           "paused_builds", "scope_phase", "timeless", "token_words", "undecided")
