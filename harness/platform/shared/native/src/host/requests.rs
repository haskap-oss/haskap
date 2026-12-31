// harness/platform/shared/native/src/host/requests.rs
// Purpose: What a run's own record of its model requests (proxy.jsonl) says they cost: by the call each was made on, and
//   the images made. For the runs looked at last it is read once, and each look reads only what was added since.
// Used by: host/estimate.rs.

use std::collections::HashMap;
use std::path::Path;

use indexmap::{IndexMap, IndexSet};
use pyo3::prelude::*;
use pyo3::sync::MutexExt;
use pyo3::types::PyFloat;

use super::estimate::{lines, rounded};
use crate::py::Text;
use crate::record::kept::Kept;
use crate::record::tail::{Look, Tail};
use crate::sum::Sum;
use crate::val::{self, Val, word};

// The routes whose requests make images (harness/runtime/images.py ROUTES).
pub const IMAGES: [&str; 2] = ["/images/generations", "/images/edits"];

// What some requests cost: those with a price.
#[derive(Clone, Copy, Default)]
pub struct Cost {
    pub requests: usize,
    priced: usize,
    sum: Sum,
}

impl Cost {
    pub fn add(&mut self, row: &Val) -> PyResult<()> {
        self.requests += 1;
        let price = match row.get("calculated_usd") {
            Some(big @ Val::Big(_)) => {
                Python::attach(|py| py.get_type::<PyFloat>().call1((big,))?.extract())?
            }
            Some(price) => match price.number() {
                Some(price) => price,
                None => return Ok(()),
            },
            None => return Ok(()),
        };
        self.priced += 1;
        self.sum.add(price);
        Ok(())
    }

    // Returns: The dollars, None when no request had a price.
    pub fn usd(&self) -> Option<f64> {
        (self.priced > 0).then(|| rounded(self.sum.total(), 6))
    }
}

// Returns: Whether proxy row ``row`` is a request Haskap sent: answered, or failed upstream (one the proxy refused
//   before sending is not).
pub fn is_sent(row: &Val) -> bool {
    match row.get("status") {
        Some(Val::Int(n)) => *n == 200 || *n >= 500,
        Some(Val::Big(digits)) => !digits.starts_with('-'),
        Some(Val::Float(n)) => *n == 200.0,
        _ => false,
    }
}

// The requests Haskap sent, by the call each was made on, and the call of each grant.
#[derive(Clone, Default)]
pub struct Sent {
    pub calls: IndexMap<Text, Cost>,
    pub call_of: HashMap<Text, Text>,
    pub all: Cost,
}

impl Sent {
    fn add(&mut self, row: &Val) -> PyResult<()> {
        if is_sent(row) {
            let call = word(row.get("call_id"))?;
            self.call_of
                .insert(word(row.get("grant_id"))?, call.clone());
            self.calls.entry(call).or_default().add(row)?;
            self.all.add(row)?;
        }
        Ok(())
    }

    // Reads record ``path`` from byte ``from`` on; one that cannot be read to its end holds none.
    pub fn read(path: &Path, from: i64) -> PyResult<Sent> {
        const ANY: [&str; 0] = [];
        let mut out = Sent::default();
        let sound = lines(path, from, &ANY, |_, row| out.add(&row))?;
        Ok(if sound { out } else { Sent::default() })
    }

    // Returns: What the requests on the calls of ``grants`` cost together.
    pub fn on(&self, grants: &[Text]) -> Cost {
        let calls = grants.iter().filter_map(|g| self.call_of.get(g));
        let calls: IndexSet<&Text> = calls.filter(|c| !c.is("")).collect();
        let mut out = Cost::default();
        for cost in calls.iter().filter_map(|c| self.calls.get(*c)) {
            out.requests += cost.requests;
            out.priced += cost.priced;
            out.sum.join(cost.sum);
        }
        out
    }
}

// The images a run made: how many requests made some, their dollars, and the provider of the last that names one.
#[derive(Clone, Default)]
pub struct Images {
    pub count: usize,
    pub usd: f64,
    pub provider: Text,
}

impl Images {
    fn add(&mut self, row: &Val) -> PyResult<()> {
        let made = row
            .get("route")
            .is_some_and(|r| IMAGES.iter().any(|i| r.is(i)));
        let status = row.get("status");
        let sent = |s: &Val| s.is("200") || s.number().is_some_and(|n| n.trunc() == 200.0);
        if made && status.is_some_and(sent) {
            self.count += 1;
            self.usd += row
                .get("calculated_usd")
                .and_then(Val::number)
                .unwrap_or(0.0);
            let provider = word(row.get("provider"))?;
            if !provider.is("") {
                self.provider = provider;
            }
        }
        Ok(())
    }
}

#[derive(Clone, Default)]
pub struct Said {
    pub sent: Sent,
    pub images: Images,
}

impl Said {
    fn add(&mut self, line: &str) -> PyResult<()> {
        if let Some(row @ Val::Dict(_)) = val::loaded_bytes(line.as_bytes())? {
            self.sent.add(&row)?;
            self.images.add(&row)?;
        }
        Ok(())
    }
}

#[derive(Default)]
struct Log {
    tail: Tail,
    // What its whole lines say, and with a last line still without its newline, where that is a request already.
    said: Said,
    now: Option<Said>,
}

impl Log {
    fn look(&mut self, path: &Path) -> PyResult<()> {
        while let Look::More {
            anew,
            whole,
            rest,
            more,
            ..
        } = self.tail.look(path)
        {
            if anew {
                self.said = Said::default();
            }
            for line in whole.split('\n') {
                self.said.add(line)?;
            }
            self.now = None;
            if !rest.trim().is_empty() {
                let mut now = self.said.clone();
                now.add(&rest)?;
                self.now = Some(now);
            }
            if !more {
                break;
            }
        }
        Ok(())
    }
}

// (The page asks for the same few again and again.)
static LOGS: Kept<Log> = Kept::new(16);

// Returns: What ``answer`` makes of the record of requests at ``path``. Errors: Python's own for a row it could not read.
pub fn of<T: Send>(
    py: Python<'_>,
    path: &Path,
    answer: impl FnOnce(&Said) -> T + Send,
) -> PyResult<T> {
    let log = LOGS.of(py, path);
    let mut log = log.lock_py_attached(py).unwrap_or_else(|e| e.into_inner());
    let me: &mut Log = &mut log;
    py.detach(|| {
        me.look(path).inspect_err(|_| *me = Log::default())?;
        Ok(answer(me.now.as_ref().unwrap_or(&me.said)))
    })
}
