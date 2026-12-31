# harness/record/schedule_times.py
# Purpose: When a scheduled workflow runs: works out a schedule's times ("every weekday at 8", "the
#   1st of each month", "every 6 hours", "once on 5 January") in the computer's time zone, correct
#   across daylight-saving changes, and reads a time written as a short line.
# Used by: harness.record.workflow_schedules (what it keeps), harness.ui.workflow_schedules (what is
#   due), harness.haskap_agents.schedule_workflow (the times Haskap writes in the chat),
#   tests/record/test_schedule_times.py.
#
# A rule is one of:
#     {"every": "day", "at": "08:00"}
#     {"every": "week", "days": [0..6, Monday is 0], "at": "08:00"}
#     {"every": "month", "day": 1..31, "at": "08:00"}      a shorter month: its last day
#     {"every": "hours" | "minutes", "n": 6, "from": <time>}   counted from "from" by the clock's
#                                                          own seconds, whatever the time zone does
#     {"every": "once", "date": "2027-01-05", "at": "09:00"}
#     {"every": "cron", "cron": "0 8 * * 1-5"}             the five usual fields
# A time of day the clocks jump over runs as much later as they jumped (02:30 at 03:30), and one they
# go through twice runs the first time only. Nothing here reads or writes a file but the computer's
# time zone.

from __future__ import annotations

import os
import time
from datetime import datetime, tzinfo

from harness.platform import native

# (Rules are read, checked and worked out in Rust: harness/platform/shared/native/src/record/schedule_times.rs.)
_native = native.part("schedule_times")

KINDS = ("day", "week", "month", "hours", "minutes", "once", "cron")
DAY_NAMES = ("mon", "tue", "wed", "thu", "fri", "sat", "sun")
_UNIT = {"hours": 3600, "minutes": 60}
FORMATS = ('"daily 08:00", "weekdays 08:00", "mon,thu 08:00", "monthly 1 08:00", "every 6 hours", '
           '"every 30 minutes", "once 2027-01-05 09:00", or five cron fields')


# Why a time cannot be kept, in plain English (its callers word it for the person).
class ScheduleTimeError(ValueError):
    pass


# Returns: The computer's own time zone, with its daylight-saving changes; one without them when the
#   system does not say which zone it is in.
def local_zone() -> tzinfo:
    from zoneinfo import ZoneInfo

    name = os.environ.get("TZ", "").lstrip(":")
    if not name:
        name = os.path.realpath("/etc/localtime")
        name = name.split("zoneinfo/", 1)[1] if "zoneinfo/" in name else ""
    try:
        if name:
            return ZoneInfo(name)
        with open("/etc/localtime", "rb") as f:
            return ZoneInfo.from_file(f)
    except (OSError, ValueError, LookupError):
        return datetime.now().astimezone().tzinfo


# Returns: ``rule`` (above) checked and in its one form; an interval without "from" counts from its
#   "at" (a time of day today) or from ``now``.  Errors: ScheduleTimeError.
def clean(rule: object, now: float | None = None, zone: tzinfo | None = None) -> dict:
    if not isinstance(rule, dict) or rule.get("every") not in KINDS:
        raise ScheduleTimeError("choose when it runs")
    return _native.clean(rule, time.time() if now is None else now, zone or local_zone())


# Returns: The first time ``rule`` has after ``after`` (epoch), or None when it has none any more.
#   Errors: ScheduleTimeError for a cron line that is none.
def following(rule: dict, after: float, zone: tzinfo | None = None) -> float | None:
    if rule["every"] in _UNIT:
        step, start = rule["n"] * _UNIT[rule["every"]], rule["from"]
        return start if after < start else start + ((after - start) // step + 1) * step
    return _native.following(rule, after, zone or local_zone())


# Returns: (the last time ``rule`` has after ``after`` and up to ``now``, how many it has there);
#   (None, 0) for none.
def due(rule: dict, after: float, now: float, zone: tzinfo | None = None) -> tuple[float | None, int]:
    if now <= after:
        return None, 0
    if rule["every"] in _UNIT:
        step, first = rule["n"] * _UNIT[rule["every"]], following(rule, after, zone)
        if first > now:
            return None, 0
        n = int((now - first) // step)
        return first + n * step, n + 1
    if rule["every"] == "once":
        t = following(rule, after, zone)
        return (t, 1) if t is not None and t <= now else (None, 0)
    return _native.due(rule, after, now, zone or local_zone())


# Returns: The rule short line ``text`` says (FORMATS).  Errors: ScheduleTimeError.
def parse(text: str, now: float | None = None, zone: tzinfo | None = None) -> dict:
    rule = _native.read(str(text or ""))
    if rule is None:
        raise ScheduleTimeError("write when as one of: " + FORMATS)
    return clean(rule, now, zone)


# Returns: Rule ``rule`` as the short line parse reads (an interval's start is left out).
def line(rule: dict) -> str:
    every = rule["every"]
    if every in _UNIT:
        return f"every {rule['n']} {every}"
    if every == "week":
        return ",".join(DAY_NAMES[d] for d in rule["days"]) + " " + rule["at"]
    return {"day": "daily {at}", "month": "monthly {day} {at}", "once": "once {date} {at}",
            "cron": "{cron}"}[every].format(**rule)


# Returns: Rule ``rule`` as the page shows it: an interval also says the time of day it counts from
#   ("at"); clean takes it back.
def shown(rule: dict, zone: tzinfo | None = None) -> dict:
    if "from" not in rule:
        return dict(rule)
    start = datetime.fromtimestamp(rule["from"], zone or local_zone())
    return {**rule, "at": start.strftime("%H:%M")}


__all__ = ("DAY_NAMES", "FORMATS", "KINDS", "ScheduleTimeError", "clean", "due", "following",
           "line", "local_zone", "parse", "shown")
