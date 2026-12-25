# tests/record/test_schedule_times.py
# Purpose: Checks when a scheduled workflow runs (harness.record.schedule_times) with given times and
#   time zones, never the clock's: every day, chosen weekdays, monthly (a short month's last day),
#   every N hours or minutes, once, and a cron line; the day the clocks go forward and back; how many
#   times were missed; and the short lines a time is written as.
# Used by: pytest (scripts/run_tests.py collects it).

from __future__ import annotations

from datetime import datetime
from zoneinfo import ZoneInfo

import pytest

from harness.record import schedule_times as st

NYC = ZoneInfo("America/New_York")


# Returns: The epoch of local time ``text`` ("2026-03-07 08:00") in ``zone``.
def at(text: str, zone=NYC, fold: int = 0) -> float:
    return datetime.fromisoformat(text).replace(tzinfo=zone, fold=fold).timestamp()


# Returns: Epoch ``t`` as the clocks in ``zone`` show it.
def says(t: float | None, zone=NYC) -> str:
    return datetime.fromtimestamp(t, zone).strftime("%Y-%m-%d %H:%M") if t is not None else ""


# Returns: The next ``n`` times of ``rule`` after ``after``, as local text.
def times(rule: dict, after: str, n: int, zone=NYC) -> list[str]:
    out, t = [], at(after, zone)
    for _ in range(n):
        t = st.following(rule, t, zone)
        if t is None:
            break
        out.append(says(t, zone))
    return out


@pytest.mark.parametrize("line, after, want", [
    ("daily 08:00", "2026-12-24 07:59", ["2026-12-24 08:00", "2026-12-25 08:00"]),
    ("daily 08:00", "2026-12-24 08:00", ["2026-12-25 08:00"]),
    ("weekdays 08:00", "2026-12-25 09:00", ["2026-12-28 08:00", "2026-12-29 08:00"]),
    ("mon,thu 18:30", "2026-12-24 19:00", ["2026-12-28 18:30", "2026-12-31 18:30"]),
    ("monthly 31 09:00", "2027-01-31 09:00", ["2027-02-28 09:00", "2027-03-31 09:00",
                                              "2027-04-30 09:00"]),
    ("once 2027-01-05 09:00", "2026-12-24 08:00", ["2027-01-05 09:00"]),
    ("once 2026-01-05 09:00", "2026-12-24 08:00", []),
    ("0 8 * * 1-5", "2026-12-25 09:00", ["2026-12-28 08:00"]),
    ("0 0 29 2 *", "2026-12-24 08:00", ["2028-02-29 00:00", "2032-02-29 00:00"]),
    ("15,45 */12 * jan sun", "2026-12-24 08:00", ["2027-01-03 00:15", "2027-01-03 00:45",
                                                 "2027-01-03 12:15"]),
    ("0 6 1 * mon", "2026-12-24 08:00", ["2026-12-28 06:00", "2027-01-01 06:00",
                                        "2027-01-04 06:00"])])
def test_the_times_a_person_thinks_in(line, after, want):
    rule = st.parse(line, at("2026-01-01 00:00"), NYC)
    assert times(rule, after, max(len(want), 1)) == want


# The clocks in New York go from 02:00 to 03:00 on 8 March 2026 and back from 02:00 to 01:00 on 1
# November: a time of day stays that time of day, one jumped over runs once an hour later, one that
# comes twice runs once.
def test_a_time_of_day_stays_the_same_when_the_clocks_change():
    eight = st.parse("daily 08:00", 0.0, NYC)
    assert times(eight, "2026-03-07 08:00", 2) == ["2026-03-08 08:00", "2026-03-09 08:00"]
    first = st.following(eight, at("2026-03-07 07:00"), NYC)
    assert st.following(eight, first, NYC) - first == 23 * 3600
    assert times(st.parse("daily 02:30", 0.0, NYC), "2026-03-07 12:00", 2) == [
        "2026-03-08 03:30", "2026-03-09 02:30"]
    early = st.parse("daily 01:30", 0.0, NYC)
    got = st.following(early, at("2026-11-01 00:00"), NYC)
    assert got == at("2026-11-01 01:30")
    assert says(st.following(early, got, NYC)) == "2026-11-02 01:30"
    # Every half hour by a cron line, in both of the hours the clocks show as 01.
    n = st.due(st.parse("*/30 * * * *", 0.0, NYC), at("2026-11-01 00:59"),
               at("2026-11-01 02:00"), NYC)
    assert n == (at("2026-11-01 02:00"), 5)


# An interval counts the hours that pass, from the time of day chosen or from when it was made.
def test_an_interval_counts_from_its_start():
    now = at("2026-12-24 10:20")
    rule = st.parse("every 6 hours from 08:00", now, NYC)
    assert rule == {"every": "hours", "n": 6, "from": at("2026-12-24 08:00")}
    assert times(rule, "2026-12-24 10:20", 2) == ["2026-12-24 14:00", "2026-12-24 20:00"]
    later = st.clean({"every": "minutes", "n": 45, "at": "23:00"}, now, NYC)
    assert times(later, "2026-12-24 10:20", 2) == ["2026-12-24 23:00", "2026-12-24 23:45"]
    assert times(st.parse("every 30 minutes", now, NYC), "2026-12-24 10:20", 1) == [
        "2026-12-24 10:50"]
    # A kept rule stays as it was made.
    assert st.clean(rule, now + 5000, NYC) == rule


def test_how_many_times_were_missed():
    daily = st.parse("daily 08:00", 0.0, NYC)
    assert st.due(daily, at("2026-12-20 08:00"), at("2026-12-24 09:00"), NYC) == (
        at("2026-12-24 08:00"), 4)
    assert st.due(daily, at("2026-12-24 08:00"), at("2026-12-24 09:00"), NYC) == (None, 0)
    assert st.due(daily, at("2026-12-24 09:00"), at("2026-12-20 09:00"), NYC) == (None, 0)
    each = st.clean({"every": "minutes", "n": 10, "from": 1000.0})
    assert st.due(each, 1000.0, 1000.0 + 3599) == (4000.0, 5)
    once = st.parse("once 2026-12-23 09:00", 0.0, NYC)
    assert st.due(once, at("2026-12-22 09:00"), at("2026-12-24 09:00"), NYC)[1] == 1
    assert st.due(once, at("2026-12-23 09:00"), at("2026-12-24 09:00"), NYC) == (None, 0)


@pytest.mark.parametrize("bad", [
    "sometimes", "", "daily 25:00", "daily", "monthly 32 08:00", "every 0 hours", "once soon 08:00",
    "0 8 * * 9", "0 8 30 2 *", "61 * * * *", "5-1 * * * *", "*/0 * * * *"])
def test_what_is_not_a_time_is_refused_in_words(bad):
    with pytest.raises(st.ScheduleTimeError) as exc:
        st.parse(bad, at("2026-12-24 08:00"), NYC)
    assert str(exc.value)


@pytest.mark.parametrize("line", ["daily 08:00", "mon,wed 08:00", "monthly 1 08:00", "every 6 hours",
                                  "every 30 minutes", "once 2027-01-05 09:00", "0 8 * * 1-5"])
def test_a_rule_is_written_as_the_line_it_was_read_from(line):
    assert st.line(st.parse(line, at("2026-12-24 08:00"), NYC)) == line


# The computer's own zone: TZ when it is set, else the system's.
def test_the_computers_own_time_zone(monkeypatch):
    monkeypatch.setenv("TZ", "Asia/Tokyo")
    assert str(st.local_zone()) == "Asia/Tokyo"
    monkeypatch.delenv("TZ")
    assert st.local_zone() is not None
