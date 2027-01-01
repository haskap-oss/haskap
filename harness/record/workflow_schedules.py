# harness/record/workflow_schedules.py
# Purpose: The saved workflows that run by themselves at set times ("every weekday at 8, check my
#   dependencies"): each schedule's times, what its runs are given (inputs, project, model, spending
#   limit), whether it is paused, what the person confirmed for it, and what became of its last times.
# Used by: harness.ui.workflow_schedules (starts what is due, its routes),
#   harness.haskap_agents.schedule_workflow (what Haskap is told of them, and its tool),
#   harness.ui.run_finish and harness.ui.go_back (again), harness.ui.agents_page,
#   tests/ui/test_workflow_schedules.py.
#
# Kept in <config dir>/workflow-schedules.json, private (0600), one writer at a time:
#     {"version": 1, "schedules": [<schedule>], "deleted": [<the last ones deleted, for Undo>]}
# A schedule: {"id", "workflow" (the saved workflow's id), "name" (its name when last seen), "rule"
#   (harness.record.schedule_times), "inputs": {<name>: <value>}, "project" (a folder, or ""), "model"
#   ("route/model", or "" when no step calls one), "spread" (Spread models), "max_usd", "run_keys"
#   ([<name>]), "protected" (the files, folders and patterns its runs may not change; left out when it never was set:
#   they take the person's last list for the project), "catch_up" (a time missed while Haskap was not running runs once it is back), "paused",
#   "made", "seen" (every time up to this one was dealt with), "confirmed" (what the person confirmed
#   for all its runs, once: {"at" (when), "words" ({<entry>: <the words they read>}), "of" (binding's, of
#   the schedule and its workflow as they were)}; none when they did not), "history" (newest first)}.
# A history row: {"at", "due" (its time; the last one of several; 0 for Run now), "times" (how many it
#   stands for), "what": run | missed | skipped | blocked, "run_id" (its run; for skipped, the one that
#   was still going), "late" (it ran after its time, as Haskap was not running then), "why", "confirm"
#   ([{"entry", "name", "text"}]), "state" and "said" (how its run ended, once it has)}.
# Nothing here starts a run; a file that cannot be read says there are none. A schedule that this Haskap cannot run (a
# hand-edited one, or a newer Haskap's) is not told of, but stays in the file.

from __future__ import annotations

import secrets
import time

from harness.platform import native

NAME = "workflow-schedules.json"
LOCK = "workflow-schedules.lock"
# What the file holds and each change of it (harness/platform/shared/native/src/record/schedules.rs).
_native = native.part("workflow_schedules")


# Why a schedule cannot be kept, in plain English (its callers word it for the person).
class ScheduleError(ValueError):
    pass


# Returns: The file's bytes, None when it cannot be read.
def _data() -> bytes | None:
    from harness.runtime import private_json

    try:
        return (private_json.config_dir() / NAME).read_bytes()
    except OSError:
        return None


# Has ``change`` (one of _native's) make its change of the file, one writer at a time.
# Returns: What it answers.
def _kept(change, *given):
    from harness.runtime import private_json

    with private_json.locked(LOCK):
        answer, doc = change(_data(), *given)
        if doc is not None:
            private_json.write_json(private_json.config_dir() / NAME, doc)
    return answer


# Returns: ``now``, or the time it is.
def _now(now: float | None) -> float:
    return time.time() if now is None else now


# Returns: What stands for schedule ``row`` and its saved workflow ``rec`` as they are now: another text
#   once a setting of the schedule or a step of the workflow is another.
def binding(row: dict, rec: dict) -> str:
    return _native.binding(row, rec)


# Returns: Whether what the person confirmed for schedule ``row`` still holds: for ``words`` ({<entry>:
#   <its words now>}), with the schedule and its workflow ``rec`` as they were then.
def confirmed(row: dict, rec: dict, words: dict[str, str]) -> bool:
    return _native.confirmed(row, rec, words)


# Keeps that the person confirmed ``words`` for every run of schedule ``row`` (as they were shown it) of
#   workflow ``rec``.  Returns: the schedule, or None when it changed meanwhile or is gone.
def confirm(row: dict, rec: dict, words: dict[str, str], now: float | None = None) -> dict | None:
    return _kept(_native.confirm, row, rec, words, _now(now))


# Returns: Every schedule, in the order they were made; ``workflow``: only that workflow's.
def every(workflow: str = "") -> list[dict]:
    return _native.every(_data(), workflow)


# Returns: Schedule ``sid``, or None.
def get(sid: str) -> dict | None:
    return _native.one(_data(), sid)


# Returns: (the inputs saved workflow ``rec`` is given, [{"name", "value"}]: what ``given`` says, else
#   each one's default; the names of those with neither).
def filled(rec: dict, given: dict | None) -> tuple[list[dict], list[str]]:
    return _native.filled(rec, given)


# Keeps a schedule: schedule ``sid``'s new settings, or a new one ("").  Inputs: ``rec`` the saved
#   workflow; ``rule`` when it runs (schedule_times.clean's); the rest as the file has them. A schedule
#   whose times changed counts from ``now``. ``words``: what the person confirmed for it as they saved
#   it ({<entry>: <the words they read>}); without, nothing is confirmed for it any more. Without ``protected``, what it
#   had of them stays.
# Returns: The schedule as kept.  Errors: ScheduleError, schedule_times.ScheduleTimeError.
def save(rec: dict, rule: dict, *, sid: str = "", inputs: dict | None = None, project: str = "",
         model: str = "", spread: bool = False, max_usd: float = 0, run_keys: list | None = None,
         protected: list[str] | None = None, catch_up: bool = True, words: dict[str, str] | None = None,
         now: float | None = None) -> dict:
    settings = {"project": str(project or ""), "model": str(model or ""), "spread": bool(spread),
                "max_usd": float(max_usd), "run_keys": [str(k) for k in run_keys or []], "catch_up": bool(catch_up)}
    return _kept(_native.save, rec, rule, sid, "sch-" + secrets.token_hex(6), inputs, settings, protected, words,
                 _now(now))


# Pauses schedule ``sid`` or has it go on; the times that passed while it was paused are not missed: its times count
#   from ``now`` once it goes on.
# Returns: The schedule, or None when there is none.
def pause(sid: str, on: bool, now: float | None = None) -> dict | None:
    return _kept(_native.pause, sid, bool(on), _now(now))


# Deletes schedule ``sid``; restore brings it back while it is among the last ones deleted.
# Returns: Whether there was one.
def delete(sid: str) -> bool:
    return _kept(_native.delete, sid)


# Brings back schedule ``sid`` after delete, its times counted from ``now``.
# Returns: The schedule, or None when it is not kept any more.
def restore(sid: str, now: float | None = None) -> dict | None:
    return _kept(_native.restore, sid, _now(now))


# Takes the times of schedule ``sid`` up to ``due`` for the caller to deal with: once only, however many
#   Haskaps share these settings.  ``seen``: up to where the caller read them as dealt with.
# Returns: Whether they are the caller's.
def claim(sid: str, seen: float, due: float) -> bool:
    return _kept(_native.claim, sid, seen, due)


# Adds ``row`` (above) to the history of schedule ``sid``.  A time skipped or blocked as the one before
#   it was, for the same reason, is counted on that row.
def note(sid: str, row: dict) -> None:
    _kept(_native.note, sid, row)


# Records how run ``run_id`` of schedule ``sid`` ended: ``state`` (done, failed, stopped or rejected)
#   and what is ``said`` of it.
def ended(sid: str, run_id: str, state: str, said: str = "") -> None:
    _kept(_native.ended, sid, run_id, state, said)


# Has the schedule run ``old`` belongs to follow run ``new``, started again in its place
#   (harness.ui.run_finish.relaunch, harness.ui.go_back.start).
def again(old: str, new: str) -> None:
    # (Most runs belong to none: nothing is locked for them.)
    if _native.again(_data(), old, new)[1] is not None:
        _kept(_native.again, old, new)


__all__ = ("ScheduleError", "again", "binding", "claim", "confirm", "confirmed", "delete", "ended", "every", "filled", "get", "note",
           "pause", "restore", "save")
