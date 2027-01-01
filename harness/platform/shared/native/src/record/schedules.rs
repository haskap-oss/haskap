// harness/platform/shared/native/src/record/schedules.rs
// Purpose: The schedules of saved workflows as their file holds them: which of them this version can run, and each
//   change of one (saved, paused, deleted, brought back, its times taken, its runs noted). Nothing here reads or writes
//   the file: each change gives back what is to be written.
// Used by: lib.rs (harness/record/workflow_schedules.py, whose header says what a schedule is).

use std::cell::OnceCell;

use pyo3::exceptions::{PyKeyError, PyTypeError, PyValueError};
use pyo3::prelude::*;
use pyo3::types::PyDict;
use sha2::{Digest, Sha256};

use crate::chars;
use crate::data::{Any, call};
use crate::hash;
use crate::providers::kept::{float, int, of, put};
use crate::py::{Text, error_of};
use crate::record::filled;
use crate::val::{Dict, Form, Key, PLAIN, Val, dumps, get, get_mut, held, same};

const TIMES: &str = "harness.record.schedule_times";
// What is kept of a schedule's past times, and of the schedules deleted last.
const HISTORY: usize = 30;
const DELETED: usize = 20;
// What a schedule's runs are given, and what of its workflow they do: what the person's confirmation is for (its name
// and its pause are not part of it).
const SETTINGS: [&str; 9] = [
    "workflow", "rule", "inputs", "project", "model", "spread", "max_usd", "run_keys", "catch_up",
];
const WORK: [&str; 6] = [
    "shape",
    "description",
    "steps",
    "inputs",
    "checks",
    "delivers",
];

fn refused(why: &str) -> PyErr {
    error_of("harness.record.workflow_schedules", "ScheduleError", why)
}

// Returns: ``of[key]``. Errors: Python's KeyError.
fn need<'a>(of: &'a Dict, key: &str) -> PyResult<&'a Val> {
    get(of, key).ok_or_else(|| PyKeyError::new_err(key.to_string()))
}

// Returns: ``float(of.get(key) or 0)``.
fn number(of: &Dict, key: &str) -> PyResult<f64> {
    float(get(of, key))
}

// ---------------------------------------------------------------- their rules

// The computer's own time zone, asked of Python once for all the rules of one call.
#[derive(Default)]
struct Zone<'py>(OnceCell<Any<'py>>);

impl<'py> Zone<'py> {
    fn here(&self, py: Python<'py>) -> PyResult<Any<'py>> {
        if let Some(zone) = self.0.get() {
            return Ok(zone.clone());
        }
        let zone = call(py, TIMES, "local_zone", ())?;
        Ok(self.0.get_or_init(|| zone).clone())
    }

    // Returns: Rule ``rule`` checked and in its one form (schedule_times.clean). Errors: ScheduleTimeError.
    fn clean(&self, py: Python<'py>, rule: &Any<'py>, now: f64) -> PyResult<Any<'py>> {
        call(py, TIMES, "clean", (rule, now, self.here(py)?))
    }

    // Returns: Whether ``row`` is a schedule this version can run (a hand-edited rule may not be one).
    fn runs(&self, py: Python<'py>, row: &Val) -> PyResult<bool> {
        let Some(row) = row.dict() else {
            return Ok(false);
        };
        if !["id", "workflow"]
            .iter()
            .all(|k| get(row, k).is_some_and(Val::truthy))
        {
            return Ok(false);
        }
        let rule = get(row, "rule").unwrap_or(&Val::None).into_pyobject(py)?;
        let checked = number(row, "made").and_then(|made| self.clean(py, &rule, made)?.eq(&rule));
        match checked {
            // (A ScheduleTimeError is a ValueError.)
            Err(e)
                if e.is_instance_of::<PyValueError>(py) || e.is_instance_of::<PyTypeError>(py) =>
            {
                Ok(false)
            }
            checked => checked,
        }
    }
}

// ---------------------------------------------------------------- the file

// What the file has: the schedules this version can run and those deleted last, and the whole of it.
struct Doc {
    rows: Vec<Dict>,
    deleted: Vec<Dict>,
    // (Under each of the two names: the rows this version cannot run.)
    whole: Dict,
}

const LISTS: [&str; 2] = ["schedules", "deleted"];

impl Doc {
    // Reads ``data``, the file's bytes: nothing of it where they are not what it holds.
    fn of(py: Python<'_>, data: Option<&[u8]>) -> PyResult<Doc> {
        let read = match data.map(std::str::from_utf8) {
            Some(Ok(text)) => crate::val::loaded(text.as_bytes())?,
            _ => None,
        };
        let mut whole = match read {
            Some(Val::Dict(d)) => d,
            _ => Dict::new(),
        };
        let zone = Zone::default();
        let [rows, deleted] = LISTS.map(|name| -> PyResult<Vec<Dict>> {
            let all = match get_mut(&mut whole, name) {
                Some(Val::List(all)) => std::mem::take(all),
                _ => vec![],
            };
            let (mut ours, mut others) = (vec![], vec![]);
            for row in all {
                match (zone.runs(py, &row)?, row) {
                    (true, Val::Dict(row)) => ours.push(row),
                    (_, row) => others.push(row),
                }
            }
            put(&mut whole, name, Val::List(others));
            Ok(ours)
        });
        Ok(Doc {
            rows: rows?,
            deleted: deleted?,
            whole,
        })
    }

    fn at(&self, sid: &Text) -> Option<usize> {
        at(&self.rows, sid)
    }

    // Returns: All of it as the file is to have it.
    fn written(self) -> Val {
        let mut out = of([("version", Val::Int(1))]);
        out.extend(self.whole);
        for (name, ours) in LISTS.into_iter().zip([self.rows, self.deleted]) {
            let mut all: Vec<Val> = ours.into_iter().map(Val::Dict).collect();
            if let Some(Val::List(others)) = get_mut(&mut out, name) {
                all.append(others);
            }
            put(&mut out, name, Val::List(all));
        }
        Val::Dict(out)
    }
}

// Returns: Where schedule ``sid`` is among ``rows``.
fn at(rows: &[Dict], sid: &Text) -> Option<usize> {
    rows.iter()
        .position(|r| get(r, "id").and_then(Val::text) == Some(sid.as_ref()))
}

// What a change answers, and the file as it is to be written then (None: as it is).
type Changed<T> = PyResult<(T, Option<Val>)>;

// Changes schedule ``sid`` with ``change``, which says whether it did.
// Returns: The schedule as it is then; None when there is none or ``change`` did nothing.
fn changed(
    py: Python<'_>,
    data: Option<&[u8]>,
    sid: &Text,
    change: impl FnOnce(&mut Dict) -> PyResult<bool>,
) -> Changed<Option<Val>> {
    let mut doc = Doc::of(py, data)?;
    let Some(at) = doc.at(sid) else {
        return Ok((None, None));
    };
    if !change(&mut doc.rows[at])? {
        return Ok((None, None));
    }
    let row = Val::Dict(doc.rows[at].clone());
    Ok((Some(row), Some(doc.written())))
}

// Returns: What stands for schedule ``row`` and its saved workflow ``rec`` as they are now: another text once a setting of
//   the schedule or a step of the workflow is another.
fn bound(row: &Dict, rec: &Dict) -> PyResult<String> {
    let does = match get(rec, "workflow").filter(|w| w.truthy()) {
        None => Dict::new(),
        Some(w) => {
            let mut does = held(w)?.clone();
            does.shift_remove(&Key(b"name"));
            does
        }
    };
    let picked = |of: &Dict, keys: &[&str]| -> Dict {
        let value = |k: &str| get(of, k).cloned().unwrap_or(Val::None);
        keys.iter().map(|k| ((*k).into(), value(k))).collect()
    };
    let mut settings = picked(row, &SETTINGS);
    // (Only where it has one: a schedule confirmed before there were any stays confirmed.)
    if let Some(protected) = get(row, "protected") {
        put(&mut settings, "protected", protected.clone());
    }
    let all = [settings, picked(rec, &WORK), does].map(Val::Dict);
    let form: Form = PLAIN.sorted().as_is();
    let text = dumps(&Val::List(all.into()), form);
    Ok(hash::hex(&Sha256::digest(escaped(&text))))
}

// Returns: ``text.encode("utf-8", "backslashreplace")``: half of a pair (ED A0 80 to ED BF BF) as \ud800 to \udfff.
fn escaped(text: &[u8]) -> Vec<u8> {
    let mut out = Vec::with_capacity(text.len());
    for (_, c) in chars::each(text) {
        match char::from_u32(c) {
            Some(_) => chars::push(&mut out, c),
            None => out.extend(format!("\\u{c:04x}").bytes()),
        }
    }
    out
}

// Returns: The rows of ``row``'s history that are any.
fn history(row: &mut Dict) -> impl Iterator<Item = &mut Dict> {
    let all = match get_mut(row, "history") {
        Some(Val::List(all)) => all.as_mut_slice(),
        _ => &mut [],
    };
    all.iter_mut().filter_map(|h| match h {
        Val::Dict(h) => Some(h),
        _ => None,
    })
}

fn is_run(h: &Dict, run: &Text) -> bool {
    get(h, "run_id").and_then(Val::text) == Some(run.as_ref())
}

// Returns: ``row`` with a time added to its history that is the same as the one before it, where it is: counted there.
fn counted(had: &mut Dict, row: &Dict) -> PyResult<bool> {
    let of_row = |key: &str| get(row, key).unwrap_or(&Val::None);
    let what = of_row("what");
    let due = |h: &Dict| get(h, "due").is_some_and(Val::truthy);
    let alike = |k: &str| same(get(had, k).unwrap_or(&Val::None), of_row(k));
    if !(what.is("skipped") || what.is("blocked"))
        || !(due(row) && due(had))
        || !["what", "run_id", "why"].into_iter().all(alike)
    {
        return Ok(false);
    }
    let times =
        |h: &Dict| -> PyResult<i64> { int(get(h, "times")).map(|n| if n == 0 { 1 } else { n }) };
    let times = times(had)?.saturating_add(times(row)?);
    let confirm = match of_row("confirm") {
        v if v.truthy() => v.clone(),
        _ => Val::List(vec![]),
    };
    put(had, "at", need(row, "at")?.clone());
    put(had, "due", need(row, "due")?.clone());
    put(had, "confirm", confirm);
    put(had, "times", Val::Int(times));
    Ok(true)
}

#[pymodule(name = "workflow_schedules")]
pub mod part {
    use super::*;

    // Returns: Every schedule in ``data``, in the order they were made; with ``workflow`` only that workflow's.
    #[pyfunction]
    fn every(py: Python<'_>, data: Option<&[u8]>, workflow: Text) -> PyResult<Vec<Val>> {
        let is = |r: &Dict| get(r, "workflow").and_then(Val::text) == Some(workflow.as_ref());
        let rows = Doc::of(py, data)?.rows.into_iter();
        let wanted = rows.filter(|r| workflow.is_empty() || is(r));
        Ok(wanted.map(Val::Dict).collect())
    }

    // Returns: Schedule ``sid``, or None.
    #[pyfunction]
    fn one(py: Python<'_>, data: Option<&[u8]>, sid: Text) -> PyResult<Option<Val>> {
        let mut doc = Doc::of(py, data)?;
        Ok(doc.at(&sid).map(|i| Val::Dict(doc.rows.swap_remove(i))))
    }

    #[pyfunction]
    fn binding(row: Val, rec: Val) -> PyResult<String> {
        bound(held(&row)?, held(&rec)?)
    }

    // Returns: Whether what the person confirmed for schedule ``row`` still holds.
    #[pyfunction]
    fn confirmed(row: Val, rec: Val, words: Val) -> PyResult<bool> {
        let Some(was) = row.get("confirmed").and_then(Val::dict) else {
            return Ok(false);
        };
        let of = bound(held(&row)?, held(&rec)?)?;
        let is_same = get(was, "words").is_some_and(|w| same(w, &words));
        Ok(is_same && get(was, "of").is_some_and(|v| v.is(&of)))
    }

    // Keeps that the person confirmed ``words`` for every run of schedule ``row``, as they were shown it.
    #[pyfunction]
    fn confirm(
        py: Python<'_>,
        data: Option<&[u8]>,
        row: Val,
        rec: Val,
        words: Val,
        now: f64,
    ) -> Changed<Option<Val>> {
        let (row, rec) = (held(&row)?, held(&rec)?);
        let of_row = bound(row, rec)?;
        let sid = crate::val::text_of(need(row, "id")?)?;
        changed(py, data, &sid, |kept| {
            // (Only for the schedule they were shown.)
            if bound(kept, rec)? != of_row {
                return Ok(false);
            }
            put(kept, "confirmed", told(now, words, of_row));
            Ok(true)
        })
    }

    // Returns: What is kept of a confirmation.
    fn told(now: f64, words: Val, of_row: String) -> Val {
        let all = [
            ("at", Val::Float(now)),
            ("words", words),
            ("of", Val::str(of_row)),
        ];
        Val::Dict(of(all))
    }

    #[pyfunction]
    #[pyo3(name = "filled")]
    fn filled_of(py: Python<'_>, rec: Val, given: Option<Val>) -> PyResult<(Vec<Val>, Vec<Text>)> {
        let found = filled::of(py, &rec, given.as_ref(), |v| match v {
            Val::None => Ok(Text::default()),
            v => Ok(crate::val::text_of(v)?.trimmed()),
        })?;
        Ok(found.both())
    }

    // Keeps a schedule of workflow ``rec``: schedule ``sid``'s new settings, or a new one called ``new``. ``settings``:
    //   its "project", "model", "spread", "max_usd", "run_keys" and "catch_up".
    #[pyfunction]
    #[expect(clippy::too_many_arguments, reason = "what a schedule is made of")]
    fn save<'py>(
        py: Python<'py>,
        data: Option<&[u8]>,
        rec: Val,
        rule: Bound<'py, PyAny>,
        sid: Text,
        new: Text,
        inputs: Option<Val>,
        settings: Val,
        protected: Option<Vec<Val>>,
        words: Option<Val>,
        now: f64,
    ) -> Changed<Val> {
        let found = filled::of(py, &rec, inputs.as_ref(), |v| match v {
            Val::None => Ok(Text::default()),
            v => Ok(crate::val::text_of(v)?.trimmed()),
        })?;
        if let Some(why) = found.asks() {
            return Err(refused(&why.seen()));
        }
        let rec = held(&rec)?;
        let rule = Zone::default().clean(py, &rule, now)?;
        let clean: Val = rule.extract()?;
        let mut doc = Doc::of(py, data)?;
        let at = match doc.at(&sid) {
            Some(at) => {
                let row = &mut doc.rows[at];
                if !same(need(row, "rule")?, &clean) {
                    put(row, "seen", Val::Float(now));
                }
                at
            }
            None if !sid.is_empty() => return Err(refused("there is no such schedule")),
            None => {
                doc.rows.push(of([
                    ("id", Val::Str(new)),
                    ("paused", Val::Bool(false)),
                    ("made", Val::Float(now)),
                    ("seen", Val::Float(now)),
                    ("history", Val::List(vec![])),
                ]));
                doc.rows.len() - 1
            }
        };
        let row = &mut doc.rows[at];
        if clean.get("every").is_some_and(|e| e.is("once")) {
            let seen = number(row, "seen")?;
            let next = call(py, TIMES, "following", (rule.cast::<PyDict>()?, seen))?;
            let ran = history(row).any(|h| get(h, "due").is_some_and(Val::truthy));
            if next.is_none() && !ran {
                return Err(refused("that time has passed"));
            }
        }
        put(row, "workflow", need(rec, "id")?.clone());
        put(row, "name", need(rec, "name")?.clone());
        put(row, "rule", clean);
        put(row, "inputs", found.by_name());
        row.extend(held(&settings)?.clone());
        if let Some(protected) = protected {
            put(row, "protected", Val::List(protected));
        }
        row.shift_remove(&Key(b"confirmed"));
        if let Some(words) = words.filter(Val::truthy) {
            let of_row = bound(row, rec)?;
            put(row, "confirmed", told(now, words, of_row));
        }
        let row = Val::Dict(row.clone());
        Ok((row, Some(doc.written())))
    }

    // Pauses schedule ``sid`` or has it go on, its times counted from ``now`` then.
    #[pyfunction]
    fn pause(
        py: Python<'_>,
        data: Option<&[u8]>,
        sid: Text,
        on: bool,
        now: f64,
    ) -> Changed<Option<Val>> {
        changed(py, data, &sid, |row| {
            if get(row, "paused").is_some_and(Val::truthy) && !on {
                put(row, "seen", Val::Float(now));
            }
            put(row, "paused", Val::Bool(on));
            Ok(true)
        })
    }

    // Returns: Whether there was a schedule ``sid`` to delete.
    #[pyfunction]
    fn delete(py: Python<'_>, data: Option<&[u8]>, sid: Text) -> Changed<bool> {
        let mut doc = Doc::of(py, data)?;
        let Some(at) = doc.at(&sid) else {
            return Ok((false, None));
        };
        let row = doc.rows.remove(at);
        doc.deleted.insert(0, row);
        doc.deleted.truncate(DELETED);
        Ok((true, Some(doc.written())))
    }

    // Brings back schedule ``sid`` after delete, its times counted from ``now``.
    #[pyfunction]
    fn restore(py: Python<'_>, data: Option<&[u8]>, sid: Text, now: f64) -> Changed<Option<Val>> {
        let mut doc = Doc::of(py, data)?;
        let Some(at) = at(&doc.deleted, &sid) else {
            return Ok((None, None));
        };
        let mut row = doc.deleted.remove(at);
        put(&mut row, "seen", Val::Float(now));
        doc.rows.push(row.clone());
        Ok((Some(Val::Dict(row)), Some(doc.written())))
    }

    // Takes the times of schedule ``sid`` up to ``due``, read as dealt with up to ``seen``.
    #[pyfunction]
    fn claim(py: Python<'_>, data: Option<&[u8]>, sid: Text, seen: f64, due: f64) -> Changed<bool> {
        let (row, doc) = changed(py, data, &sid, |row| {
            // (Another one took them, or the schedule was changed or paused since.)
            if get(row, "paused").is_some_and(Val::truthy) || number(row, "seen")? != seen {
                return Ok(false);
            }
            put(row, "seen", Val::Float(due));
            Ok(true)
        })?;
        Ok((row.is_some(), doc))
    }

    // Adds ``row`` to the history of schedule ``sid``. A time skipped or blocked as the one before it was, for the same
    //   reason, is counted on that row.
    #[pyfunction]
    fn note(py: Python<'_>, data: Option<&[u8]>, sid: Text, row: Val) -> Changed<()> {
        let (_, doc) = changed(py, data, &sid, |kept| {
            let row = held(&row)?;
            need(row, "what")?;
            if let Some(Val::List(had)) = get_mut(kept, "history") {
                if let Some(Val::Dict(last)) = had.first_mut()
                    && counted(last, row)?
                {
                    return Ok(true);
                }
                had.insert(0, Val::Dict(row.clone()));
                had.truncate(HISTORY);
                return Ok(true);
            }
            put(kept, "history", Val::List(vec![Val::Dict(row.clone())]));
            Ok(true)
        })?;
        Ok(((), doc))
    }

    // Records how run ``run`` of schedule ``sid`` ended, wherever it is in the history.
    #[pyfunction]
    fn ended(
        py: Python<'_>,
        data: Option<&[u8]>,
        sid: Text,
        run: Text,
        state: Text,
        said: Text,
    ) -> Changed<()> {
        let (_, doc) = changed(py, data, &sid, |row| {
            let is = |h: &&mut Dict| is_run(h, &run) && get(h, "what").is_some_and(|w| w.is("run"));
            let Some(h) = history(row).find(is) else {
                return Ok(false);
            };
            put(h, "state", Val::Str(state));
            put(h, "said", Val::Str(said));
            Ok(true)
        })?;
        Ok(((), doc))
    }

    // Has every schedule run ``old`` belongs to follow run ``new``, whose end is not known yet.
    #[pyfunction]
    fn again(py: Python<'_>, data: Option<&[u8]>, old: Text, new: Text) -> Changed<()> {
        let (mut doc, mut any) = (Doc::of(py, data)?, false);
        for h in doc
            .rows
            .iter_mut()
            .flat_map(history)
            .filter(|h| is_run(h, &old))
        {
            put(h, "run_id", Val::Str(new.clone()));
            h.shift_remove(&Key(b"state"));
            h.shift_remove(&Key(b"said"));
            any = true;
        }
        Ok(((), any.then(|| doc.written())))
    }
}
