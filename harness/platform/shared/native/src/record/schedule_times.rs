// harness/platform/shared/native/src/record/schedule_times.rs
// Purpose: When a scheduled workflow runs: reads and checks its rule, and works out which days it has and at what times.
//   Asked for every schedule every few seconds. What the clocks of a time zone show is Python's own to say.
// Used by: lib.rs (harness/record/schedule_times.py, whose header says what a rule is).

use pyo3::exceptions::{PyOverflowError, PyValueError};
use pyo3::prelude::*;
use pyo3::types::{PyBool, PyDict, PyFloat, PyInt, PyList};

use crate::chars;
use crate::data::{Any, Dict, dict};
use crate::py::{Text, civil};

const DAY_NAMES: [&str; 7] = ["mon", "tue", "wed", "thu", "fri", "sat", "sun"];
const SUNDAY_FIRST: [&str; 7] = ["sun", "mon", "tue", "wed", "thu", "fri", "sat"];
const MONTH_NAMES: [&str; 12] = [
    "jan", "feb", "mar", "apr", "may", "jun", "jul", "aug", "sep", "oct", "nov", "dec",
];
// How far ahead a rule's next time is looked for: 29 February can be eight years away.
const AHEAD_DAYS: i64 = 366 * 9;
// The day 1970-01-01 is, and the last day Python knows, counted as date.toordinal does.
const EPOCH_DAY: i64 = 719_163;
const LAST_DAY: i64 = 3_652_059;

// Returns: Python's ScheduleTimeError saying ``why``.
fn refused(py: Python<'_>, why: &Text) -> PyErr {
    let class = py
        .import("harness.record.schedule_times")
        .and_then(|m| m.getattr("ScheduleTimeError"));
    class
        .and_then(|c| c.call1((why,)))
        .map_or_else(|e| e, PyErr::from_value)
}

fn no<T>(py: Python<'_>, why: &str) -> PyResult<T> {
    Err(refused(py, &why.into()))
}

// Returns: Error of the words of ``parts`` one after the other.
fn no_of<T>(py: Python<'_>, parts: [&[u8]; 2]) -> PyResult<T> {
    let mut why = Text::default();
    for part in parts {
        why.push(part);
    }
    Err(refused(py, &why))
}

// Returns: ``int(text)`` where ``text.isdigit()``, None where it is not (Python's own of digits of other scripts and of
//   very long numbers; one past what counts is i64::MAX). Errors: Python's ValueError.
fn number(py: Python<'_>, text: &[u8]) -> PyResult<Option<i64>> {
    if text.is_empty() || text.is_ascii() && !text.iter().all(u8::is_ascii_digit) {
        return Ok(None);
    }
    if text.is_ascii() && text.len() < 19 {
        let digits = text.iter();
        return Ok(Some(digits.fold(0, |n, d| n * 10 + i64::from(d - b'0'))));
    }
    let text = Text::part(text).into_pyobject(py)?;
    if !text.call_method0("isdigit")?.is_truthy()? {
        return Ok(None);
    }
    let n = py.get_type::<PyInt>().call1((text,))?;
    Ok(Some(n.extract().unwrap_or(i64::MAX)))
}

// Returns: ``str(value or "")``.
fn said(value: Option<Any<'_>>) -> PyResult<Text> {
    value.map_or_else(|| Ok(Text::default()), |v| crate::data::text(&v))
}

// Returns: ``value`` when it is a whole number and no True or False.
fn whole<'py>(value: Option<Any<'py>>) -> Option<Any<'py>> {
    crate::data::whole(value)
}

// Returns: Time of day ``at`` as "HH:MM". Errors: ScheduleTimeError.
fn clock(py: Python<'_>, at: &Text) -> PyResult<Text> {
    let why = "give the time of day as HH:MM, such as 08:00";
    let digits: Vec<(usize, u32)> = chars::each(chars::strip(at.as_ref())).collect();
    let is = |i: usize| chars::is_digit(digits[i].1);
    // (Two digits of an hour, or one; the minute stays as it is written, in digits of any script.)
    let hour = match digits.len() {
        4 if is(0) => chars::digit(digits[0].1),
        5 => match char::from_u32(digits[0].1) {
            Some(tens @ '0'..='1') if is(1) => (tens as u32 - 48) * 10 + chars::digit(digits[1].1),
            Some('2') if (48..=51).contains(&digits[1].1) => 20 + digits[1].1 - 48,
            _ => return no(py, why),
        },
        _ => return no(py, why),
    };
    let rest = &digits[digits.len() - 3..];
    if rest[0].1 != 58 || !(48..=53).contains(&rest[1].1) || !chars::is_digit(rest[2].1) {
        return no(py, why);
    }
    let mut out = Text::from(format!("{hour:02}:"));
    out.push(&chars::strip(at.as_ref())[rest[1].0..]);
    Ok(out)
}

// ---------------------------------------------------------------- a cron line

// The values a cron line allows, each a bit.
struct Cron {
    minutes: u64,
    hours: u64,
    days: u64,
    months: u64,
    // Monday is 0.
    weekdays: u64,
    // Cron's rule when both a day of the month and a weekday are given: either of them.
    either: bool,
    every_hour: bool,
}

fn has(set: u64, n: i64) -> bool {
    set >> n & 1 == 1
}

fn each(set: u64) -> impl Iterator<Item = i64> {
    (0..64).filter(move |n| has(set, *n))
}

// Returns: The values field ``text`` of a cron line allows, from ``lo`` to ``hi`` (``names`` count from ``base``).
// Errors: ScheduleTimeError.
fn field(
    py: Python<'_>,
    text: &[u8],
    (lo, hi): (i64, i64),
    names: &[&str],
    base: i64,
) -> PyResult<u64> {
    // One end of a range: a number, or a name's.
    let value = |x: &[u8]| -> PyResult<i64> {
        let name = chars::lowered(x);
        if let Some(i) = names.iter().position(|n| n.as_bytes() == name) {
            return Ok(i as i64 + base);
        }
        match number(py, x)? {
            Some(n) if (lo..=hi).contains(&n) => Ok(n),
            _ => {
                let shown: &[u8] = if x.is_empty() { b"an empty field" } else { x };
                no_of(py, [shown, b" is not allowed in a cron line there"])
            }
        }
    };
    let mut out = 0;
    for part in chars::split(text, b',') {
        let cut = memchr::memchr(b'/', part);
        let (span, step) = cut.map_or((part, &b""[..]), |i| (&part[..i], &part[i + 1..]));
        let every = match step {
            b"" => 1,
            _ => match number(py, step)? {
                Some(n) if n >= 1 => n,
                _ => return no_of(py, [part, b" is not a cron step"]),
            },
        };
        let (first, last) = if span == b"*" {
            (lo, hi)
        } else if let Some(i) = memchr::memchr(b'-', span) {
            (value(&span[..i])?, value(&span[i + 1..])?)
        } else {
            let first = value(span)?;
            (first, if step.is_empty() { first } else { hi })
        };
        if first > last {
            return no_of(py, [span, b" runs backwards"]);
        }
        let mut n = first;
        while n <= last {
            out |= 1 << n;
            n = n.saturating_add(every);
        }
    }
    Ok(out)
}

// Returns: Cron line ``line``. Errors: ScheduleTimeError.
fn cron(py: Python<'_>, line: &Text) -> PyResult<Cron> {
    let all: Vec<&[u8]> = chars::words(line.as_ref()).collect();
    let [minute, hour, day, month, weekday] = all[..] else {
        return no(
            py,
            "a cron line has five fields: minute hour day month weekday",
        );
    };
    let is_any = |text: &[u8]| text.starts_with(b"*");
    let minutes = field(py, minute, (0, 59), &[], 0)?;
    let hours = field(py, hour, (0, 23), &[], 0)?;
    let days = field(py, day, (1, 31), &[], 0)?;
    let months = field(py, month, (1, 12), &MONTH_NAMES, 1)?;
    let weekdays = field(py, weekday, (0, 7), &SUNDAY_FIRST, 0)?;
    Ok(Cron {
        minutes,
        hours,
        days,
        months,
        weekdays: each(weekdays).fold(0, |set, d| set | 1 << ((d + 6) % 7)),
        either: !is_any(day) && !is_any(weekday),
        every_hour: is_any(hour),
    })
}

// ---------------------------------------------------------------- its days and times

// What the clocks of a time zone show, as Python's datetime has it.
struct Zone<'a, 'py> {
    zone: &'a Any<'py>,
    datetime: Any<'py>,
}

impl<'a, 'py> Zone<'a, 'py> {
    fn new(zone: &'a Any<'py>) -> PyResult<Self> {
        let datetime = zone.py().import("datetime")?.getattr("datetime")?;
        Ok(Zone { zone, datetime })
    }

    // Returns: The time (epoch) the clocks show ``hour``:``minute`` on day ``day``; ``second``: the second time, on a day
    //   they go through it twice.
    fn epoch(&self, day: i64, (hour, minute): (i64, i64), second: bool) -> PyResult<f64> {
        let py = self.zone.py();
        let (y, m, d) = civil(day - EPOCH_DAY);
        let how = dict!(py, {"tzinfo" => self.zone, "fold" => i32::from(second)});
        let at = self.datetime.call((y, m, d, hour, minute), Some(&how))?;
        at.call_method0("timestamp")?.extract()
    }

    // Returns: The day the clocks show at ``when``. Errors: Python's own, for a time it does not know.
    fn day(&self, when: &Any<'py>) -> PyResult<i64> {
        let at = self
            .datetime
            .call_method1("fromtimestamp", (when, self.zone))?;
        at.call_method0("toordinal")?.extract()
    }
}

enum Days {
    Every,
    // The days of the week, Monday 0.
    Week(Vec<i64>),
    Month(i64),
    Cron(Cron),
}

// A rule that has a time of day.
struct Rule {
    days: Days,
    at: (i64, i64),
}

fn at_of(rule: &Dict<'_>) -> PyResult<(i64, i64)> {
    let py = rule.py();
    let at: Text = rule.as_any().get_item("at")?.extract()?;
    let mut parts = chars::split(at.as_ref(), b':').map(|p| number(py, p));
    match (parts.next(), parts.next(), parts.next()) {
        (Some(h), Some(m), None) => Some(h?.zip(m?)),
        _ => None,
    }
    .flatten()
    .ok_or_else(|| PyValueError::new_err("not a time of day"))
}

impl Rule {
    // Reads ``rule``, one that is checked. Errors: ScheduleTimeError for a cron line that is none; Python's own.
    fn of(rule: &Dict<'_>) -> PyResult<Rule> {
        let py = rule.py();
        let held = |key: &str| rule.as_any().get_item(key);
        let every = held("every")?;
        let is = |name: &str| crate::data::is(&every, name);
        let days = if is("cron") {
            let line = cron(py, &said(Some(held("cron")?))?)?;
            return Ok(Rule {
                days: Days::Cron(line),
                at: (0, 0),
            });
        } else if is("week") {
            Days::Week(held("days")?.extract()?)
        } else if is("month") {
            Days::Month(held("day")?.extract()?)
        } else {
            Days::Every
        };
        let at = at_of(rule)?;
        Ok(Rule { days, at })
    }

    // Returns: The times (epoch, in order) it has on day ``day``.
    fn on(&self, day: i64, zone: &Zone<'_, '_>) -> PyResult<Vec<f64>> {
        if !(1..=LAST_DAY).contains(&day) {
            return Err(PyOverflowError::new_err("date value out of range"));
        }
        let (y, m, d) = civil(day - EPOCH_DAY);
        let weekday = (day + 6) % 7;
        let is_one = match &self.days {
            Days::Every => true,
            Days::Week(days) => days.contains(&weekday),
            Days::Month(wanted) => d == *wanted.min(&last_of(y, m)),
            Days::Cron(c) => {
                let (by_day, by_week) = (has(c.days, d), has(c.weekdays, weekday));
                let is_day = match c.either {
                    true => by_day || by_week,
                    false => by_day && by_week,
                };
                if has(c.months, m) && is_day {
                    return c.times(day, zone);
                }
                false
            }
        };
        match is_one {
            true => Ok(vec![zone.epoch(day, self.at, false)?]),
            false => Ok(vec![]),
        }
    }
}

// Returns: The last day of month ``m`` of year ``y``.
fn last_of(y: i64, m: i64) -> i64 {
    match m {
        4 | 6 | 9 | 11 => 30,
        2 if y % 4 == 0 && (y % 100 != 0 || y % 400 == 0) => 29,
        2 => 28,
        _ => 31,
    }
}

impl Cron {
    // Returns: The times (epoch, in order, each once) its hours and minutes are on day ``day``.
    fn times(&self, day: i64, zone: &Zone<'_, '_>) -> PyResult<Vec<f64>> {
        let mut out = Vec::new();
        // (A line for every hour also runs in the hour the clocks go through again.)
        let turns: &[bool] = match self.every_hour {
            true => &[false, true],
            false => &[false],
        };
        for hour in each(self.hours) {
            for &again in turns {
                let epoch = |minute: i64| zone.epoch(day, (hour, minute), again);
                if self.minutes.count_ones() > 2 {
                    // (Clocks change at most once in an hour: when its first and last minute are as far apart as
                    // always, so are those between.)
                    let first = epoch(0)?;
                    if epoch(59)? - first == 59.0 * 60.0 {
                        out.extend(each(self.minutes).map(|m| first + 60.0 * m as f64));
                        continue;
                    }
                }
                for minute in each(self.minutes) {
                    out.push(epoch(minute)?);
                }
            }
        }
        out.sort_by(f64::total_cmp);
        out.dedup();
        Ok(out)
    }
}

// Returns: The first time ``rule`` has after ``after``, None for none.
fn next<'py>(rule: &Dict<'py>, after: &Any<'py>, zone: &Any<'py>) -> PyResult<Option<f64>> {
    let zone = Zone::new(zone)?;
    let (day, since): (i64, f64) = (zone.day(after)?, after.extract()?);
    let every = rule.as_any().get_item("every")?;
    if crate::data::is(&every, "once") {
        let py = rule.py();
        let date = py.import("datetime")?.getattr("date")?;
        let date = date.call_method1("fromisoformat", (rule.as_any().get_item("date")?,))?;
        let day = date.call_method0("toordinal")?.extract()?;
        let time = zone.epoch(day, at_of(rule)?, false)?;
        return Ok((time > since).then_some(time));
    }
    let rule = Rule::of(rule)?;
    for day in day - 1..day + AHEAD_DAYS {
        let found = rule.on(day, &zone)?.into_iter().find(|t| *t > since);
        if found.is_some() {
            return Ok(found);
        }
    }
    Ok(None)
}

#[pymodule(name = "schedule_times")]
pub mod part {
    use super::*;

    // Returns: Rule ``rule`` checked and in its one form; an interval without "from" counts from its "at" (a time of day
    //   today) or from ``now``. Errors: ScheduleTimeError.
    #[pyfunction]
    fn clean<'py>(
        rule: &Bound<'py, PyDict>,
        now: &Bound<'py, PyAny>,
        zone: &Bound<'py, PyAny>,
    ) -> PyResult<Bound<'py, PyDict>> {
        let py = rule.py();
        let every = rule.as_any().get_item("every")?;
        let is = |name: &str| crate::data::is(&every, name);
        let out = dict!(py, {"every" => &every});
        if is("hours") || is("minutes") {
            let mut n = rule.get_item("n")?;
            if let Some(text) = n.as_ref().and_then(|n| n.extract::<Text>().ok()) {
                let digits = chars::strip(text.as_ref());
                let digits = Text::part(digits).into_pyobject(py)?;
                if digits.call_method0("isdigit")?.is_truthy()? {
                    n = Some(py.get_type::<PyInt>().call1((text,))?);
                }
            }
            let Some(n) = whole(n).filter(|n| n.ge(1).unwrap_or(false)) else {
                let mut why = Text::from("give a whole number of ");
                why.push(every.extract::<Text>()?);
                return Err(refused(py, &why));
            };
            let from = rule.get_item("from")?.filter(|f| {
                (f.is_instance_of::<PyInt>() || f.is_instance_of::<PyFloat>())
                    && !f.is_instance_of::<PyBool>()
            });
            let from = match (from, crate::data::some(rule, "at")?) {
                (Some(from), _) => from,
                (None, None) => now.clone(),
                (None, Some(at)) => {
                    let zone = Zone::new(zone)?;
                    let day = zone.day(now)?;
                    let at = dict!(py, {"at" => clock(py, &crate::data::text(&at)?)?});
                    PyFloat::new(py, zone.epoch(day, at_of(&at)?, false)?).into_any()
                }
            };
            out.set_item("n", n)?;
            out.set_item("from", py.get_type::<PyFloat>().call1((from,))?)?;
            return Ok(out);
        }
        if is("cron") {
            let line = said(rule.get_item("cron")?)?;
            let line = Text::part(&chars::flat(line.as_ref()));
            cron(py, &line)?;
            out.set_item("cron", line)?;
            if next(&out, now, zone)?.is_none() {
                return no(py, "that cron line never comes");
            }
            return Ok(out);
        }
        if is("week") {
            let mut days: Vec<i64> = Vec::new();
            if let Some(all) = rule
                .get_item("days")?
                .and_then(|d| d.cast_into::<PyList>().ok())
            {
                for day in all.iter().filter_map(|d| whole(Some(d))) {
                    days.extend(day.extract::<i64>().ok().filter(|d| (0..=6).contains(d)));
                }
            }
            days.sort_unstable();
            days.dedup();
            if days.is_empty() {
                return no(py, "choose at least one day of the week");
            }
            out.set_item("days", days)?;
        }
        if is("month") {
            let day = whole(rule.get_item("day")?);
            let is_one = |d: &Any<'_>| d.extract().is_ok_and(|d: i64| (1..=31).contains(&d));
            let Some(day) = day.filter(is_one) else {
                return no(py, "choose a day of the month, 1 to 31");
            };
            out.set_item("day", day)?;
        }
        if is("once") {
            let date = py.import("datetime")?.getattr("date")?;
            let date = date.call_method1("fromisoformat", (said(rule.get_item("date")?)?,));
            let date = match date {
                Err(e) if e.is_instance_of::<PyValueError>(py) => {
                    return no(py, "choose the date");
                }
                date => date?,
            };
            out.set_item("date", date.call_method0("isoformat")?)?;
        }
        out.set_item("at", clock(py, &said(rule.get_item("at")?)?)?)?;
        Ok(out)
    }

    // Returns: The first time (epoch) calendar rule ``rule`` has after ``after``, None when it has none any more.
    #[pyfunction]
    fn following<'py>(
        rule: &Bound<'py, PyDict>,
        after: &Bound<'py, PyAny>,
        zone: &Bound<'py, PyAny>,
    ) -> PyResult<Option<f64>> {
        next(rule, after, zone)
    }

    // Returns: (the last time calendar rule ``rule`` has after ``after`` and up to ``now``, how many it has there).
    #[pyfunction]
    fn due<'py>(
        rule: &Bound<'py, PyDict>,
        after: &Bound<'py, PyAny>,
        now: &Bound<'py, PyAny>,
        zone: &Bound<'py, PyAny>,
    ) -> PyResult<(Option<f64>, usize)> {
        let zone = Zone::new(zone)?;
        let (from, to) = (zone.day(after)? - 1, zone.day(now)?);
        let (after, now): (f64, f64) = (after.extract()?, now.extract()?);
        let (rule, mut last, mut count) = (Rule::of(rule)?, None, 0);
        for day in from..=to {
            for time in rule.on(day, &zone)? {
                if after < time && time <= now {
                    (last, count) = (Some(time), count + 1);
                }
            }
        }
        Ok((last, count))
    }

    // Returns: The rule short line ``said`` says, not checked yet; None for one that says none.
    #[pyfunction]
    fn read<'py>(py: Python<'py>, said: Text) -> PyResult<Option<Bound<'py, PyDict>>> {
        let said = chars::flat(&chars::lowered(said.as_ref()));
        let words: Vec<&[u8]> = chars::split(&said, b' ').collect();
        let text = |word: &[u8]| Text::part(word);
        let int = |word: &[u8]| py.get_type::<PyInt>().call1((text(word),));
        let is_digits =
            |word: &[u8]| !word.is_empty() && chars::each(word).all(|(_, c)| chars::is_digit(c));
        // every (<number> )(hour|minute)(s)( from <time>)
        if let [b"every", rest @ ..] = &words[..] {
            let (n, rest) = match rest {
                [n, rest @ ..] if is_digits(n) => (Some(*n), rest),
                _ => (None, rest),
            };
            let (unit, from) = match rest {
                [unit] => (*unit, None),
                [unit, b"from", from] => (*unit, Some(*from)),
                _ => (&b""[..], None),
            };
            let unit = match unit {
                b"hour" | b"hours" => "hours",
                b"minute" | b"minutes" => "minutes",
                _ => "",
            };
            if !unit.is_empty() {
                let rule = dict!(py, {"every" => unit, "n" => int(n.unwrap_or(b"1"))?});
                if let Some(from) = from {
                    rule.set_item("at", text(from))?;
                }
                return Ok(Some(rule));
            }
        }
        let week = |days: Vec<usize>, at: &[u8]| -> PyResult<_> {
            Ok(Some(
                dict!(py, {"every" => "week", "days" => days, "at" => text(at)}),
            ))
        };
        match words[..] {
            [b"daily", at] => {
                return Ok(Some(dict!(py, {"every" => "day", "at" => text(at)})));
            }
            [b"weekdays", at] => return week(vec![0, 1, 2, 3, 4], at),
            [b"weekends", at] => return week(vec![5, 6], at),
            [b"monthly", day, at] => {
                if text(day)
                    .into_pyobject(py)?
                    .call_method0("isdigit")?
                    .is_truthy()?
                {
                    let rule =
                        dict!(py, {"every" => "month", "day" => int(day)?, "at" => text(at)});
                    return Ok(Some(rule));
                }
            }
            [b"once", date, at] => {
                let rule = dict!(py, {"every" => "once", "date" => text(date), "at" => text(at)});
                return Ok(Some(rule));
            }
            [days, at] => {
                let named = |day: &[u8]| {
                    let first = chars::cut(day, 3);
                    DAY_NAMES.iter().position(|n| n.as_bytes() == first)
                };
                let days: Option<Vec<usize>> = chars::split(days, b',').map(named).collect();
                if let Some(days) = days {
                    return week(days, at);
                }
            }
            _ => {}
        }
        if words.len() == 5 {
            let rule = dict!(py, {"every" => "cron", "cron" => Text::part(&said)});
            return Ok(Some(rule));
        }
        Ok(None)
    }
}
