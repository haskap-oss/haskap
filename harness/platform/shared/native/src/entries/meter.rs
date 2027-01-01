// harness/platform/shared/native/src/entries/meter.rs
// Purpose: The count of an entry's model requests that its sessions report: each report names every request of its session
//   so far, so what was counted before is known by a mark of its id, and the sums are kept as they grow. A report costs
//   its own length, whatever was reported before.
// Used by: harness/entries/meter_service.py, through harness/platform/shared/native/src/lib.rs.

use std::collections::{BTreeSet, HashMap, HashSet};
use std::sync::{Mutex, PoisonError};

use indexmap::IndexMap;
use pyo3::prelude::*;
use pyo3::sync::MutexExt;
use pyo3::types::{PyDict, PyInt};

use crate::chars;
use crate::data::dict;
use crate::hash::Marks;
use crate::py::Text;
use crate::val::{self, Dict, Key, Val};

// The most ids counted of one report, and of one session.
const MAX_IDS: usize = 100_000;
const USAGE: [&str; 4] = [
    "input_tokens",
    "output_tokens",
    "cache_creation_input_tokens",
    "cache_read_input_tokens",
];

// The usage of one request: a whole number for each of USAGE, and as they are written those past 64 bits, which no model
// reports.
#[derive(Clone, Default)]
struct Usage {
    small: [i64; USAGE.len()],
    large: Option<Box<[Box<str>; USAGE.len()]>>,
}

impl Usage {
    // Returns: What ``all`` has for request ``id``; 0 for what it does not say.
    fn of(all: Option<&Dict>, id: &[u8]) -> Self {
        let mut out = Usage::default();
        let own = all.and_then(|all| all.get(&Key(id))).and_then(Val::dict);
        for (n, k) in USAGE.iter().enumerate() {
            match own.and_then(|own| val::get(own, k)) {
                Some(Val::Bool(yes)) => out.small[n] = (*yes).into(),
                Some(Val::Int(amount)) => out.small[n] = *amount,
                Some(Val::Big(digits)) => out.large.get_or_insert_default()[n] = digits.clone(),
                _ => {}
            }
        }
        out
    }
}

// The sums of many: those past 64 bits are added up when they are asked for.
#[derive(Default)]
struct Sums {
    small: [i128; USAGE.len()],
    large: [Vec<Box<str>>; USAGE.len()],
}

impl Sums {
    fn add(&mut self, one: &Usage) {
        for (n, amount) in one.small.iter().enumerate() {
            self.small[n] += i128::from(*amount);
        }
        for (n, digits) in one.large.iter().flat_map(|all| all.iter().enumerate()) {
            if !digits.is_empty() {
                self.large[n].push(digits.clone());
            }
        }
    }

    fn take(&mut self, one: &Usage) {
        for (n, amount) in one.small.iter().enumerate() {
            self.small[n] -= i128::from(*amount);
        }
        for (n, digits) in one.large.iter().flat_map(|all| all.iter().enumerate()) {
            if let Some(at) = self.large[n].iter().position(|d| d == digits) {
                self.large[n].swap_remove(at);
            }
        }
    }

    fn python<'py>(&self, py: Python<'py>) -> PyResult<Bound<'py, PyDict>> {
        let out = PyDict::new(py);
        for (n, k) in USAGE.iter().enumerate() {
            let mut sum = self.small[n].into_pyobject(py)?.into_any();
            for digits in &self.large[n] {
                sum = sum.add(py.get_type::<PyInt>().call1((&**digits,))?)?;
            }
            out.set_item(k, sum)?;
        }
        Ok(out)
    }
}

#[derive(Default)]
struct Session {
    role: Text,
    ids: HashSet<u128>,
    models: BTreeSet<Text>,
}

#[derive(Default)]
struct Count {
    sessions: IndexMap<Text, Session>,
    // The messages that are the same wherever they are kept, each with the last session that has it and its usage there.
    shared: HashMap<u128, (usize, Usage)>,
    // How many requests there are that only their own session has.
    own: usize,
    usage: Sums,
}

// Returns: ``id`` without the one line end that Python's "$" lets stand after it.
fn bare(id: &[u8]) -> &[u8] {
    id.strip_suffix(b"\n").unwrap_or(id)
}

fn is_id(id: &[u8]) -> bool {
    let id = bare(id);
    let plain = |b: &u8| b.is_ascii_alphanumeric() || b"_.:-".contains(b);
    (1..=200).contains(&id.len()) && id.iter().all(plain)
}

// Returns: Whether ``id`` is a message id of Anthropic's, the same wherever the message is kept: a session resumed under
//   another id keeps its earlier messages in its own transcript, and they are counted once.
fn is_message(id: &[u8]) -> bool {
    let rest = bare(id).strip_prefix(b"msg_").unwrap_or_default();
    rest.len() >= 20 && rest.iter().all(u8::is_ascii_alphanumeric)
}

impl Count {
    // Adds what request ``req`` reports: only ids not counted before; nothing is ever taken away. Returns: Whether it is
    //   a report: one that names no session, or has no list of ids, adds nothing.
    fn add(&mut self, marks: &Marks, req: &Dict) -> PyResult<bool> {
        let said = val::word(val::get(req, "session"))?;
        let mut session = Text::default();
        for (at, c) in chars::each(said.as_ref()) {
            if chars::is_alnum(c) || c == u32::from('-') || c == u32::from('_') {
                let rest = &said.as_ref()[at..];
                session.push(&rest[..chars::at(rest, 1)]);
            }
        }
        let session = Text::part(chars::cut(session.as_ref(), 100));
        let role = val::word(val::get(req, "role"))?;
        // (A falsy one of another kind is no list of any.)
        let ids = match val::get(req, "ids") {
            Some(ids) if ids.truthy() => ids.list(),
            _ => Some(&[][..]),
        };
        let (Some(ids), false) = (ids, session.is_empty()) else {
            return Ok(false);
        };
        let usage = val::get(req, "usage").and_then(Val::dict);
        let models = val::get(req, "models").and_then(Val::list).unwrap_or(&[]);
        let models = models.iter().take(20).map(val::text_of);
        let models = models.collect::<PyResult<Vec<Text>>>()?;

        let of = self.sessions.entry(session);
        let n = of.index();
        let of = of.or_insert_with(|| Session {
            role: Text::part(chars::cut(role.as_ref(), 60)),
            ..Session::default()
        });
        for id in ids.iter().take(MAX_IDS).filter_map(Val::text) {
            if !is_id(id) || of.ids.len() >= MAX_IDS {
                continue;
            }
            let mark = marks.of(id);
            if !of.ids.insert(mark) {
                continue;
            }
            let new = Usage::of(usage, id);
            if is_message(id) {
                // (Of one that several sessions have, the last session's is counted.)
                if let Some((by, old)) = self.shared.get(&mark) {
                    if *by > n {
                        continue;
                    }
                    self.usage.take(old);
                }
                self.shared.insert(mark, (n, new.clone()));
            } else {
                self.own += 1;
            }
            self.usage.add(&new);
        }
        let cut = |m: Text| Text::part(chars::cut(m.as_ref(), 100));
        of.models.extend(models.into_iter().map(cut));
        Ok(true)
    }

    fn total<'py>(&self, py: Python<'py>) -> PyResult<Bound<'py, PyDict>> {
        let of = |s: &Session| {
            Ok(dict!(py, {
                "role" => &s.role,
                "requests" => s.ids.len(),
                "models" => s.models.iter().collect::<Vec<_>>(),
            }))
        };
        let sessions = self.sessions.values().map(of);
        Ok(dict!(py, {
            "requests" => self.shared.len() + self.own,
            "usage" => self.usage.python(py)?,
            "sessions" => sessions.collect::<PyResult<Vec<_>>>()?,
        }))
    }
}

#[pymodule(submodule, name = "meter")]
pub mod part {
    use super::*;

    #[pyclass(frozen)]
    struct Meter {
        marks: Marks,
        count: Mutex<Count>,
    }

    #[pymethods]
    impl Meter {
        #[new]
        fn new() -> Self {
            Meter {
                marks: Marks::new(),
                count: Mutex::default(),
            }
        }

        // Takes one request of the protocol. Returns: Whether it reports any requests, all counted before or not; one that
        //   cannot be read reports none.
        fn take(&self, py: Python<'_>, raw: &[u8]) -> PyResult<bool> {
            py.detach(|| match val::loaded_bytes(raw)? {
                Some(Val::Dict(req)) if val::get(&req, "op").is_some_and(|op| op.is("add")) => {
                    let mut count = self.count.lock().unwrap_or_else(PoisonError::into_inner);
                    count.add(&self.marks, &req)
                }
                _ => Ok(false),
            })
        }

        // Returns: {"requests", "usage", "sessions"}.
        fn total<'py>(&self, py: Python<'py>) -> PyResult<Bound<'py, PyDict>> {
            let count = self.count.lock_py_attached(py);
            count.unwrap_or_else(PoisonError::into_inner).total(py)
        }
    }
}
