// harness/platform/shared/native/src/subscription/request_ledger.rs
// Purpose: What the records of a request ledger add up to: the requests spent, held and given back, each counted once by
//   its id, and the tokens they carried. The file, its lock and its writes are Python (harness/subscription/
//   request_ledger.py).
// Used by: harness/subscription/request_ledger.py, through harness/platform/shared/native/src/lib.rs.

use std::collections::{HashMap, HashSet};

use indexmap::IndexMap;
use pyo3::prelude::*;
use pyo3::types::{PyBytes, PyDict, PyInt, PyTuple};

use crate::data::{Any, Dict, dict, int, is, string, text};
use crate::py::{Text, get};
use crate::subscription::{byte_lines, haskaps, is_flag, line_of, or_empty};

// The most one record is counted for: far past any limit, and small enough that no sum of them runs over.
const MOST: i64 = i64::MAX >> 20;

// Returns: ``max(0, int(record[key] or 0))``, at most MOST. Errors: Python's own.
fn count(record: &Dict<'_>, key: &str) -> PyResult<i64> {
    let count = int(&get(record, key)?, 0)?;
    Ok(if count.lt(0)? {
        0
    } else {
        count.extract().unwrap_or(MOST).min(MOST)
    })
}

// Returns: What record ``record`` says its request was for.
fn note(record: &Dict<'_>) -> PyResult<Py<PyDict>> {
    let call = or_empty(get(record, "call")?)?;
    let copy = record.py().get_type::<PyDict>().call1((call,))?;
    Ok(copy.cast_into::<PyDict>()?.unbind())
}

// The counts of one ledger, as its records are applied in order.
#[pyclass(subclass, dict, weakref)]
#[derive(Default)]
struct Counts {
    spent: i64,
    // Requests held and not settled yet, and those settled, each with how many it stands for.
    open: IndexMap<Text, i64>,
    done: IndexMap<Text, i64>,
    // Of ``spent``: what was counted without a report, and what a stopped turn was counted for beyond its report.
    unreported: i64,
    stopped: i64,
    extra: HashMap<Text, (i64, i64)>,
    notes: HashMap<Text, Py<PyDict>>,
    limit: Option<Py<PyAny>>,
    header: Option<Py<PyDict>>,
    planning: Option<Py<PyDict>>,
    tokens: Tokens,
    counted: HashSet<Text>,
    // Input tokens held for requests on their way, until their ``tokens`` or ``token_release`` record.
    holds: IndexMap<Text, i64>,
    // What the runs this one continues carried, written once at a resume's start: the task's allowance is theirs too,
    // never a new one for each resume.
    before: Option<Py<PyDict>>,
}

// The tokens the requests carried, each id once; ``unknown``: the turns that sent requests and reported none.
#[derive(Default)]
struct Tokens {
    input: i64,
    output: i64,
    cached: i64,
    estimated: i64,
    unknown: i64,
}

// Returns: A copy of ``held`` as Python's, {} for none.
fn shown<'py>(py: Python<'py>, held: Option<&Py<PyDict>>) -> Dict<'py> {
    held.map_or_else(|| PyDict::new(py), |held| held.bind(py).clone())
}

impl Counts {
    // Keeps, of the ``n`` just counted for request ``rid``, what its record says nobody confirmed.
    fn unconfirmed(&mut self, rid: Text, record: &Dict<'_>, n: i64) -> PyResult<()> {
        if get(record, "unreported")?.is_truthy()? {
            self.unreported += n;
            self.extra.insert(rid, (n, 0));
            return Ok(());
        }
        let reported = get(record, "reported")?;
        if reported.is_instance_of::<PyInt>() && reported.ge(0)? && reported.lt(n)? {
            let over = n - reported.extract::<i64>()?;
            self.stopped += over;
            self.extra.insert(rid, (0, over));
        }
        Ok(())
    }
}

#[pymethods]
impl Counts {
    #[new]
    #[pyo3(signature = (*_given, **_named))]
    fn new(_given: &Bound<'_, PyTuple>, _named: Option<&Dict<'_>>) -> Self {
        Self::default()
    }

    // Applies one record.
    fn _apply(&mut self, record: &Dict<'_>) -> PyResult<()> {
        let py = record.py();
        let op = get(record, "op")?;
        let rid = text(&get(record, "id")?)?;
        let known = !rid.is("");
        if is(&op, "limit") {
            let limit = get(record, "limit")?;
            let whole = limit.is_instance_of::<PyInt>() && !is_flag(&limit);
            self.limit = whole.then(|| limit.unbind());
            self.header = Some(record.clone().unbind());
        } else if is(&op, "reserve") {
            if known && !self.done.contains_key(&rid) && !self.open.contains_key(&rid) {
                self.open.insert(rid.clone(), count(record, "n")?);
                self.notes.insert(rid, note(record)?);
            }
        } else if is(&op, "settle") {
            // (Counted once.)
            if known && !self.done.contains_key(&rid) {
                self.open.shift_remove(&rid);
                let n = count(record, "spent")?;
                self.spent += n;
                self.done.insert(rid.clone(), n);
                self.unconfirmed(rid, record, n)?;
            }
        } else if is(&op, "take") || is(&op, "spend") {
            if known && (self.done.contains_key(&rid) || self.open.contains_key(&rid)) {
                return Ok(());
            }
            let n = count(record, "n")?;
            self.spent += n;
            let rid = if known {
                rid
            } else {
                haskaps(py, "harness.subscription.request_ledger", "new_id")?
                    .call0()?
                    .extract()?
            };
            self.done.insert(rid.clone(), n);
            self.notes.insert(rid.clone(), note(record)?);
            self.unconfirmed(rid, record, n)?;
        } else if is(&op, "planning") {
            // (The first one; not a count.)
            self.planning.get_or_insert_with(|| record.clone().unbind());
        } else if is(&op, "tokens_before") {
            self.before.get_or_insert_with(|| record.clone().unbind());
        } else if is(&op, "token_hold") {
            if known && !self.counted.contains(&rid) {
                self.holds.insert(rid, count(record, "input")?);
            }
        } else if is(&op, "token_release") {
            self.holds.shift_remove(&rid);
        } else if is(&op, "tokens") {
            // (Counted once; its hold is settled by what it carried.)
            if known && self.counted.insert(rid.clone()) {
                self.holds.shift_remove(&rid);
                self.tokens.input += count(record, "input")?;
                self.tokens.output += count(record, "output")?;
                self.tokens.cached += count(record, "cached")?;
                let basis = get(record, "basis")?;
                if is(&basis, "estimate") {
                    self.tokens.estimated += count(record, "input")?;
                } else if is(&basis, "unknown") {
                    self.tokens.unknown += 1;
                }
            }
        } else if is(&op, "release") {
            if self.open.shift_remove(&rid).is_some() {
                self.done.insert(rid, 0);
            } else if let Some(n) = self.done.get_mut(&rid)
                && *n != 0
            {
                self.spent -= std::mem::take(n);
                let (unreported, stopped) = self.extra.remove(&rid).unwrap_or_default();
                self.unreported -= unreported;
                self.stopped -= stopped;
            }
        }
        Ok(())
    }

    // Applies the records of ``data``, read from the ledger's file: whole lines only; a torn one is no count.
    // Returns: How many bytes of it were whole lines.
    fn _read(&mut self, data: &Bound<'_, PyBytes>) -> PyResult<usize> {
        let all = data.as_bytes();
        let end = memchr::memrchr(b'\n', all).map_or(0, |at| at + 1);
        for line in byte_lines(&all[..end]) {
            if let Some(record) = line_of(PyBytes::new(data.py(), line).as_any())? {
                self._apply(&record)?;
            }
        }
        Ok(end)
    }

    #[getter]
    fn spent(&self) -> i64 {
        self.spent
    }

    #[getter]
    fn unreported(&self) -> i64 {
        self.unreported
    }

    #[getter]
    fn stopped(&self) -> i64 {
        self.stopped
    }

    // The requests held by calls that have not settled.
    #[getter]
    fn reserved(&self) -> i64 {
        self.open.values().sum()
    }

    // The input tokens of the requests on their way.
    #[getter]
    fn held_tokens(&self) -> i64 {
        self.holds.values().sum()
    }

    // The requests a provider or runtime reported.
    #[getter]
    fn confirmed(&self) -> i64 {
        self.spent - self.unreported - self.stopped
    }

    #[getter]
    fn open(&self) -> IndexMap<Text, i64> {
        self.open.clone()
    }

    #[getter]
    fn done(&self) -> IndexMap<Text, i64> {
        self.done.clone()
    }

    #[getter]
    fn token_holds(&self) -> IndexMap<Text, i64> {
        self.holds.clone()
    }

    #[getter]
    fn limit<'py>(&self, py: Python<'py>) -> Option<Any<'py>> {
        self.limit.as_ref().map(|limit| limit.bind(py).clone())
    }

    #[getter]
    fn header<'py>(&self, py: Python<'py>) -> Dict<'py> {
        shown(py, self.header.as_ref())
    }

    #[getter]
    fn planning<'py>(&self, py: Python<'py>) -> Dict<'py> {
        shown(py, self.planning.as_ref())
    }

    #[getter]
    fn tokens_before<'py>(&self, py: Python<'py>) -> Dict<'py> {
        shown(py, self.before.as_ref())
    }

    #[getter]
    fn tokens<'py>(&self, py: Python<'py>) -> PyResult<Dict<'py>> {
        let Tokens {
            input,
            output,
            cached,
            estimated,
            unknown,
        } = self.tokens;
        Ok(dict!(py, {
            "input" => input, "output" => output, "cached" => cached, "estimated" => estimated, "unknown" => unknown,
        }))
    }

    // Returns: The requests by the ``op`` of their note, of those whose note has every value of ``same``.
    #[pyo3(signature = (**same))]
    fn usage(&self, py: Python<'_>, same: Option<&Dict<'_>>) -> PyResult<IndexMap<Text, i64>> {
        let mut out: IndexMap<Text, i64> = IndexMap::new();
        'all: for (rid, n) in self.done.iter().chain(&self.open) {
            if *n == 0 {
                continue;
            }
            let note = shown(py, self.notes.get(rid));
            for (key, value) in same.into_iter().flat_map(|same| same.iter()) {
                if !get(&note, &string(&key)?.seen())?.eq(value)? {
                    continue 'all;
                }
            }
            *out.entry(text(&get(&note, "op")?)?).or_default() += n;
        }
        Ok(out)
    }
}

// What harness/subscription/request_ledger.py calls.
#[pymodule(name = "request_ledger")]
pub mod part {
    #[pymodule_export]
    use super::Counts;
}
