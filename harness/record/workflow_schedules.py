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

import hashlib
import json
import secrets
import time

from harness.record import schedule_times

NAME = "workflow-schedules.json"
LOCK = "workflow-schedules.lock"
# What is kept of a schedule's past times, and of the schedules deleted last.
HISTORY = 30
DELETED = 20


# What a schedule's runs are given, and what of its workflow they do: what the person's confirmation is
# for (its name and its pause are not part of it).
SETTINGS = ("workflow", "rule", "inputs", "project", "model", "spread", "max_usd", "run_keys",
            "catch_up")
WORK = ("shape", "description", "steps", "inputs", "checks", "delivers")


# Why a schedule cannot be kept, in plain English (its callers word it for the person).
class ScheduleError(ValueError):
    pass


# Returns: All that the file has.
def _held() -> dict:
    from harness.runtime import private_json

    try:
        doc = json.loads((private_json.config_dir() / NAME).read_text(encoding="utf-8"))
    except (OSError, ValueError, UnicodeDecodeError):
        doc = {}
    return doc if isinstance(doc, dict) else {}


# Returns: The schedules of ``doc`` (_held's), or its deleted ones, that this version can run; ``others``: those it cannot.
def _rows(doc: dict, which: str, others: bool = False) -> list:
    rows = doc.get(which)
    return [r for r in rows if _usable(r) != others] if isinstance(rows, list) else []


# Returns: What the file has: {"schedules": [...], "deleted": [...]}.
def _doc() -> dict:
    doc = _held()
    return {k: _rows(doc, k) for k in ("schedules", "deleted")}


# Returns: Whether ``r`` is a schedule this version can run (a hand-edited rule may not be one).
def _usable(r: object) -> bool:
    if not isinstance(r, dict) or not r.get("id") or not r.get("workflow"):
        return False
    try:
        return schedule_times.clean(r.get("rule"), float(r.get("made") or 0)) == r["rule"]
    except (schedule_times.ScheduleTimeError, TypeError, ValueError):
        return False


# Writes ``doc`` (as _doc gives it), and again what the file has besides; the caller holds the lock.
def _write(doc: dict) -> None:
    from harness.runtime import private_json

    held = _held()
    rows = {k: [*of, *_rows(held, k, others=True)] for k, of in doc.items()}
    private_json.write_json(private_json.config_dir() / NAME, {"version": 1, **held, **rows})


# Changes schedule ``sid`` with ``change(row)`` in the file, under its lock.
# Returns: The row as kept, or None when there is no such schedule or change returned False.
def _change(sid: str, change) -> dict | None:
    from harness.runtime import private_json

    with private_json.locked(LOCK):
        doc = _doc()
        row = next((r for r in doc["schedules"] if r["id"] == sid), None)
        if row is None or change(row) is False:
            return None
        _write(doc)
    return row


# Returns: What stands for schedule ``row`` and its saved workflow ``rec`` as they are now: another text
#   once a setting of the schedule or a step of the workflow is another.
def binding(row: dict, rec: dict) -> str:
    does = {k: v for k, v in (rec.get("workflow") or {}).items() if k != "name"}
    # (Its "protected" only where it has one: a schedule confirmed before there were any stays confirmed.)
    text = json.dumps([{k: row.get(k) for k in (*SETTINGS, *(("protected",) if "protected" in row else ()))}, {k: rec.get(k) for k in WORK}, does],
                      sort_keys=True, ensure_ascii=False)
    return hashlib.sha256(text.encode("utf-8", "backslashreplace")).hexdigest()


# Returns: Whether what the person confirmed for schedule ``row`` still holds: for ``words`` ({<entry>:
#   <its words now>}), with the schedule and its workflow ``rec`` as they were then.
def confirmed(row: dict, rec: dict, words: dict[str, str]) -> bool:
    was = row.get("confirmed")
    return isinstance(was, dict) and was.get("words") == words \
        and was.get("of") == binding(row, rec)


# Keeps that the person confirmed ``words`` for every run of schedule ``row`` (as they were shown it) of
#   workflow ``rec``.  Returns: the schedule, or None when it changed meanwhile or is gone.
def confirm(row: dict, rec: dict, words: dict[str, str], now: float | None = None) -> dict | None:
    of = binding(row, rec)

    # (Only for the schedule they were shown.)
    def change(kept: dict) -> bool | None:
        if binding(kept, rec) != of:
            return False
        kept["confirmed"] = {"at": time.time() if now is None else now, "words": dict(words),
                             "of": of}
        return None

    return _change(row["id"], change)


# Returns: Every schedule, in the order they were made; ``workflow``: only that workflow's.
def every(workflow: str = "") -> list[dict]:
    return [r for r in _doc()["schedules"] if not workflow or r["workflow"] == workflow]


# Returns: Schedule ``sid``, or None.
def get(sid: str) -> dict | None:
    return next((r for r in _doc()["schedules"] if r["id"] == sid), None)


# Returns: (the inputs saved workflow ``rec`` is given, [{"name", "value"}]: what ``given`` says, else
#   each one's default; the names of those with neither).
def filled(rec: dict, given: dict | None) -> tuple[list[dict], list[str]]:
    said = {str(k).strip().lower(): str(v if v is not None else "").strip()
            for k, v in (given or {}).items()}
    values = [{"name": i["name"], "value": said.get(str(i["name"]).lower()) or i.get("default") or ""}
              for i in rec.get("inputs") or []]
    return [v for v in values if v["value"]], [str(v["name"]) for v in values if not v["value"]]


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
    from harness.runtime import private_json

    now = time.time() if now is None else now
    values, missing = filled(rec, inputs)
    if missing:
        raise ScheduleError("it asks for " + ", ".join(missing))
    rule = schedule_times.clean(rule, now)
    fields = {"workflow": rec["id"], "name": rec["name"], "rule": rule,
              "inputs": {v["name"]: v["value"] for v in values}, "project": str(project or ""),
              "model": str(model or ""), "spread": bool(spread), "max_usd": float(max_usd),
              "run_keys": [str(k) for k in run_keys or []], "catch_up": bool(catch_up)}
    with private_json.locked(LOCK):
        doc = _doc()
        row = next((r for r in doc["schedules"] if r["id"] == sid), None) if sid else None
        if sid and row is None:
            raise ScheduleError("there is no such schedule")
        if row is None:
            row = {"id": "sch-" + secrets.token_hex(6), "paused": False, "made": now, "seen": now,
                   "history": []}
            doc["schedules"].append(row)
        elif row["rule"] != rule:
            row["seen"] = now
        if rule["every"] == "once" and schedule_times.following(rule, float(row["seen"])) is None \
                and not any(h.get("due") for h in row["history"]):
            raise ScheduleError("that time has passed")
        row.update(fields)
        if protected is not None:
            row["protected"] = list(protected)
        row.pop("confirmed", None)
        if words:
            row["confirmed"] = {"at": now, "words": dict(words), "of": binding(row, rec)}
        _write(doc)
    return row


# Pauses schedule ``sid`` or has it go on; the times that passed while it was paused are not missed.
# Returns: The schedule, or None when there is none.
def pause(sid: str, on: bool, now: float | None = None) -> dict | None:
    # (Its times count from now once it goes on.)
    def change(row: dict) -> None:
        if row.get("paused") and not on:
            row["seen"] = time.time() if now is None else now
        row["paused"] = bool(on)

    return _change(sid, change)


# Deletes schedule ``sid``; restore brings it back while it is among the last ones deleted.
# Returns: Whether there was one.
def delete(sid: str) -> bool:
    from harness.runtime import private_json

    with private_json.locked(LOCK):
        doc = _doc()
        row = next((r for r in doc["schedules"] if r["id"] == sid), None)
        if row is None:
            return False
        doc["schedules"].remove(row)
        doc["deleted"] = [row, *doc["deleted"]][:DELETED]
        _write(doc)
    return True


# Brings back schedule ``sid`` after delete, its times counted from ``now``.
# Returns: The schedule, or None when it is not kept any more.
def restore(sid: str, now: float | None = None) -> dict | None:
    from harness.runtime import private_json

    with private_json.locked(LOCK):
        doc = _doc()
        row = next((r for r in doc["deleted"] if r["id"] == sid), None)
        if row is None:
            return None
        doc["deleted"].remove(row)
        row["seen"] = time.time() if now is None else now
        doc["schedules"].append(row)
        _write(doc)
    return row


# Takes the times of schedule ``sid`` up to ``due`` for the caller to deal with: once only, however many
#   Haskaps share these settings.  ``seen``: up to where the caller read them as dealt with.
# Returns: Whether they are the caller's.
def claim(sid: str, seen: float, due: float) -> bool:
    # (Another one took them, or the schedule was changed or paused since.)
    def change(row: dict) -> bool | None:
        if row.get("paused") or float(row.get("seen") or 0) != seen:
            return False
        row["seen"] = due
        return None

    return _change(sid, change) is not None


# Adds ``row`` (above) to the history of schedule ``sid``.  A time skipped or blocked as the one before
#   it was, for the same reason, is counted on that row.
def note(sid: str, row: dict) -> None:
    # (See above.)
    def change(kept: dict) -> None:
        had = kept.setdefault("history", [])
        same = ("what", "run_id", "why") if row["what"] in ("skipped", "blocked") else ()
        if same and had and row.get("due") and had[0].get("due") \
                and all(had[0].get(k) == row.get(k) for k in same):
            had[0].update(at=row["at"], due=row["due"], confirm=row.get("confirm") or [],
                          times=int(had[0].get("times") or 1) + int(row.get("times") or 1))
        else:
            kept["history"] = [row, *had][:HISTORY]

    _change(sid, change)


# Records how run ``run_id`` of schedule ``sid`` ended: ``state`` (done, failed, stopped or rejected)
#   and what is ``said`` of it.
def ended(sid: str, run_id: str, state: str, said: str = "") -> None:
    # (Its row, wherever it is in the history.)
    def change(row: dict) -> bool | None:
        for h in row.get("history") or []:
            if h.get("run_id") == run_id and h.get("what") == "run":
                h.update(state=state, said=said)
                return None
        return False

    _change(sid, change)


# Has the schedule run ``old`` belongs to follow run ``new``, started again in its place
#   (harness.ui.run_finish.relaunch, harness.ui.go_back.start).
def again(old: str, new: str) -> None:
    for r in every():
        if any(h.get("run_id") == old for h in r.get("history") or []):
            # (Its rows name the new run, whose end is not known yet.)
            def change(row: dict) -> None:
                for h in row["history"]:
                    if h.get("run_id") == old:
                        h["run_id"] = new
                        h.pop("state", None)
                        h.pop("said", None)

            _change(r["id"], change)


__all__ = ("ScheduleError", "again", "binding", "claim", "confirm", "confirmed", "delete", "ended", "every", "filled", "get", "note",
           "pause", "restore", "save")
