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

import calendar
import os
import re
import time
from datetime import date, datetime, timedelta, tzinfo

KINDS = ("day", "week", "month", "hours", "minutes", "once", "cron")
DAY_NAMES = ("mon", "tue", "wed", "thu", "fri", "sat", "sun")
_AT = re.compile(r"([01]?\d|2[0-3]):([0-5]\d)")
_UNIT = {"hours": 3600, "minutes": 60}
# How far ahead a rule's next time is looked for: 29 February can be eight years away.
_AHEAD_DAYS = 366 * 9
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


# Returns: Time of day ``at`` as "HH:MM".  Errors: ScheduleTimeError.
def _clock(at: object) -> str:
    m = _AT.fullmatch(str(at or "").strip())
    if m is None:
        raise ScheduleTimeError("give the time of day as HH:MM, such as 08:00")
    return f"{int(m[1]):02d}:{m[2]}"


# Returns: The values field ``text`` of a cron line allows, from ``lo`` to ``hi`` (names, for days and
#   months, count from ``base``).  Errors: ScheduleTimeError.
def _cron_field(text: str, lo: int, hi: int, names: tuple[str, ...] = (), base: int = 0) -> set[int]:
    # One end of a range: a number, or a name's.
    def value(x: str) -> int:
        if x.lower() in names:
            return names.index(x.lower()) + base
        if not x.isdigit() or not lo <= int(x) <= hi:
            raise ScheduleTimeError(f"{x or 'an empty field'} is not allowed in a cron line there")
        return int(x)

    out: set[int] = set()
    for part in text.split(","):
        span, _, step = part.partition("/")
        if step and (not step.isdigit() or int(step) < 1):
            raise ScheduleTimeError(f"{part} is not a cron step")
        if span == "*":
            first, last = lo, hi
        elif "-" in span:
            first, last = (value(x) for x in span.split("-", 1))
        else:
            first = value(span)
            last = hi if step else first
        if first > last:
            raise ScheduleTimeError(f"{span} runs backwards")
        out.update(range(first, last + 1, int(step or 1)))
    return out


_MONTH_NAMES = ("jan", "feb", "mar", "apr", "may", "jun", "jul", "aug", "sep", "oct", "nov", "dec")


# Returns: Cron line ``line`` as {"minutes", "hours", "days", "months", "weekdays" (Monday is 0),
#   "either" (day of the month or weekday: cron's rule when both are given), "every_hour"}.
#   Errors: ScheduleTimeError.
def _cron(line: str) -> dict:
    f = str(line or "").split()
    if len(f) != 5:
        raise ScheduleTimeError("a cron line has five fields: minute hour day month weekday")
    sunday_first = ("sun", *DAY_NAMES[:6])
    return {"minutes": _cron_field(f[0], 0, 59), "hours": _cron_field(f[1], 0, 23),
            "days": _cron_field(f[2], 1, 31), "months": _cron_field(f[3], 1, 12, _MONTH_NAMES, 1),
            "weekdays": {(d - 1) % 7 for d in _cron_field(f[4], 0, 7, sunday_first)},
            "either": not f[2].startswith("*") and not f[4].startswith("*"),
            "every_hour": f[1].startswith("*")}


# Returns: ``rule`` (above) checked and in its one form; an interval without "from" counts from its
#   "at" (a time of day today) or from ``now``.  Errors: ScheduleTimeError.
def clean(rule: object, now: float | None = None, zone: tzinfo | None = None) -> dict:
    if not isinstance(rule, dict) or rule.get("every") not in KINDS:
        raise ScheduleTimeError("choose when it runs")
    every, zone = rule["every"], zone or local_zone()
    now = time.time() if now is None else now
    if every in _UNIT:
        n = rule.get("n")
        if isinstance(n, str) and n.strip().isdigit():
            n = int(n)
        if not isinstance(n, int) or isinstance(n, bool) or n < 1:
            raise ScheduleTimeError("give a whole number of " + every)
        start = rule.get("from")
        if not isinstance(start, int | float) or isinstance(start, bool):
            start = _epoch(datetime.fromtimestamp(now, zone).date(), _clock(rule["at"]), zone) \
                if rule.get("at") else now
        return {"every": every, "n": n, "from": float(start)}
    if every == "cron":
        line = " ".join(str(rule.get("cron") or "").split())
        _cron(line)
        out = {"every": "cron", "cron": line}
        if following(out, now, zone) is None:
            raise ScheduleTimeError("that cron line never comes")
        return out
    out = {"every": every}
    if every == "week":
        days = rule.get("days") if isinstance(rule.get("days"), list) else []
        out["days"] = sorted({d for d in days if isinstance(d, int) and not isinstance(d, bool)
                              and 0 <= d <= 6})
        if not out["days"]:
            raise ScheduleTimeError("choose at least one day of the week")
    if every == "month":
        d = rule.get("day")
        if not isinstance(d, int) or isinstance(d, bool) or not 1 <= d <= 31:
            raise ScheduleTimeError("choose a day of the month, 1 to 31")
        out["day"] = d
    if every == "once":
        try:
            out["date"] = date.fromisoformat(str(rule.get("date") or "")).isoformat()
        except ValueError:
            raise ScheduleTimeError("choose the date") from None
    return {**out, "at": _clock(rule.get("at"))}


# Returns: The time (epoch) the clocks in ``zone`` show ``at`` on day ``d``; ``second``: the second
#   time, on a day they go through it twice.
def _epoch(d: date, at: str, zone: tzinfo, second: bool = False) -> float:
    h, m = at.split(":")
    return datetime(d.year, d.month, d.day, int(h), int(m), tzinfo=zone,
                    fold=int(second)).timestamp()


# Returns: The times (epoch, in order) calendar rule ``rule`` has on day ``d``.
def _on(rule: dict, d: date, zone: tzinfo) -> list[float]:
    every = rule["every"]
    if every == "cron":
        c = _cron(rule["cron"])
        by_day, by_week = d.day in c["days"], d.weekday() in c["weekdays"]
        if d.month not in c["months"] or not (by_day or by_week if c["either"]
                                              else by_day and by_week):
            return []
        # (A line for every hour also runs in the hour the clocks go through again.)
        return sorted({_epoch(d, f"{h}:{m}", zone, again) for h in c["hours"] for m in c["minutes"]
                       for again in ((False, True) if c["every_hour"] else (False,))})
    if every == "week" and d.weekday() not in rule["days"]:
        return []
    if every == "month" and d.day != min(rule["day"], calendar.monthrange(d.year, d.month)[1]):
        return []
    if every == "once" and d.isoformat() != rule["date"]:
        return []
    return [_epoch(d, rule["at"], zone)]


# Returns: The first time ``rule`` has after ``after`` (epoch), or None when it has none any more.
def following(rule: dict, after: float, zone: tzinfo | None = None) -> float | None:
    if rule["every"] in _UNIT:
        step, start = rule["n"] * _UNIT[rule["every"]], rule["from"]
        return start if after < start else start + ((after - start) // step + 1) * step
    zone = zone or local_zone()
    d = datetime.fromtimestamp(after, zone).date()
    if rule["every"] == "once":
        t = _epoch(date.fromisoformat(rule["date"]), rule["at"], zone)
        return t if t > after else None
    for n in range(-1, _AHEAD_DAYS):
        for t in _on(rule, d + timedelta(days=n), zone):
            if t > after:
                return t
    return None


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
    zone, last, count = zone or local_zone(), None, 0
    if rule["every"] == "once":
        t = following(rule, after, zone)
        return (t, 1) if t is not None and t <= now else (None, 0)
    d = datetime.fromtimestamp(after, zone).date() - timedelta(days=1)
    end = datetime.fromtimestamp(now, zone).date()
    while d <= end:
        got = [t for t in _on(rule, d, zone) if after < t <= now]
        last, count, d = (got[-1] if got else last), count + len(got), d + timedelta(days=1)
    return last, count


# Returns: The rule short line ``text`` says (FORMATS).  Errors: ScheduleTimeError.
def parse(text: str, now: float | None = None, zone: tzinfo | None = None) -> dict:
    said = " ".join(str(text or "").lower().split())
    words = said.split(" ")
    rule: dict | None = None
    m = re.fullmatch(r"every (?:(\d+) )?(hour|minute)s?(?: from (\S+))?", said)
    if m:
        rule = {"every": m[2] + "s", "n": int(m[1] or 1), **({"at": m[3]} if m[3] else {})}
    elif len(words) == 2 and words[0] in ("daily", "weekdays", "weekends"):
        days = {"weekdays": [0, 1, 2, 3, 4], "weekends": [5, 6]}.get(words[0])
        rule = {"every": "week", "days": days, "at": words[1]} if days \
            else {"every": "day", "at": words[1]}
    elif len(words) == 3 and words[0] == "monthly" and words[1].isdigit():
        rule = {"every": "month", "day": int(words[1]), "at": words[2]}
    elif len(words) == 3 and words[0] == "once":
        rule = {"every": "once", "date": words[1], "at": words[2]}
    elif len(words) == 2 and all(d[:3] in DAY_NAMES for d in words[0].split(",")):
        rule = {"every": "week", "at": words[1],
                "days": [DAY_NAMES.index(d[:3]) for d in words[0].split(",")]}
    elif len(words) == 5:
        rule = {"every": "cron", "cron": said}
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
