// harness/platform/shared/native/src/host/estimate.rs
// Purpose: What the runs on this computer used: the model requests and dollars of each step, review and explanation of
//   a run, from its audit.jsonl and proxy.jsonl. Each run is read once while its records stay as they are, and
//   only what an estimate needs of it is held.
// Used by: lib.rs (harness/host/estimate.py), host/step_time.rs (the lines of a record).

use std::collections::{HashMap, HashSet};
use std::fs::File;
use std::io::{BufRead, BufReader, Seek, SeekFrom};
use std::path::{Path, PathBuf};
use std::sync::{Arc, Mutex, PoisonError};
use std::time::UNIX_EPOCH;

use indexmap::{IndexMap, IndexSet};
use pyo3::exceptions::{PyTypeError, PyValueError};
use pyo3::prelude::*;
use pyo3::types::{PyFloat, PyInt};

use super::workflow::attempts;
use crate::files;
use crate::py::Text;
use crate::sum::Sum;
use crate::val::{self, Val, each_of, text_of, word};

// Hands ``each`` the objects of record ``path`` from byte ``start`` on, each with the byte its line begins at; a line that is no JSON object
//   is passed over. ``events``: only those whose "event" is one of these, any for none.
// Returns: Whether the record could be read to its end. Errors: Python's own (a line nested too deep); ``each``'s.
pub fn lines(
    path: &Path,
    start: i64,
    events: &[impl AsRef<str>],
    mut each: impl FnMut(u64, Val) -> PyResult<()>,
) -> PyResult<bool> {
    let wanted: Vec<_> = { events.iter() }
        .map(|e| memchr::memmem::Finder::new(e.as_ref()))
        .collect();
    let Ok(mut file) = File::open(path) else {
        return Ok(false);
    };
    let Ok(start) = u64::try_from(start) else {
        return Ok(false);
    };
    if start > 0 && file.seek(SeekFrom::Start(start)).is_err() {
        return Ok(false);
    }
    let (mut file, mut line) = (BufReader::with_capacity(1 << 18, file), Vec::new());
    let mut at = start;
    loop {
        at += line.len() as u64;
        line.clear();
        match file.read_until(b'\n', &mut line) {
            Err(_) => return Ok(false),
            Ok(0) => return Ok(true),
            Ok(_) => {}
        }
        // (A line that names none of them, and nothing written as \u..., is none of theirs.)
        if !wanted.is_empty()
            && !wanted.iter().any(|w| w.find(&line).is_some())
            && memchr::memmem::find(&line, b"\\u").is_none()
            && line.first() == Some(&b'{')
        {
            continue;
        }
        let Some(row @ Val::Dict(_)) = val::loaded_bytes(&line)? else {
            continue;
        };
        let one = |e: &Val| events.iter().any(|w| e.is(w.as_ref()));
        if wanted.is_empty() || row.get("event").is_some_and(one) {
            each(at, row)?;
        }
    }
}

// Returns: The JSON file ``path``, None for one that cannot be read or is none. Errors: Python's own others.
pub fn json(path: &Path) -> PyResult<Option<Val>> {
    if cfg!(windows) {
        // (One that is just being replaced is read as harness.runtime.file_lock does.)
        return Python::attach(|py| {
            let Ok(data) = files::whole(py, path) else {
                return Ok(None);
            };
            std::str::from_utf8(&data).map_or(Ok(None), |text| val::loaded(text.as_bytes()))
        });
    }
    files::json(path)
}

// Returns: How much of each record, in bytes, run folder ``folder`` took over from the run it went back in: work of
//   that run, which counts it itself; none for any other run.
pub fn carried(folder: &Path) -> PyResult<IndexMap<Text, Val>> {
    let read = files::json(&folder.join("host/run.json"))?;
    let held = |v: &Val, key: &str| v.get(key).cloned();
    let records = read.and_then(|d| held(&held(&d, "went_back")?, "records"));
    let Some(Val::Dict(records)) = records else {
        return Ok(IndexMap::new());
    };
    let whole = |v: Val| match v {
        Val::Int(_) | Val::Big(_) => Ok(v),
        v => Python::attach(|py| py.get_type::<PyInt>().call1((v,))?.extract()),
    };
    let mut out = IndexMap::new();
    for (k, v) in records {
        match whole(v) {
            Ok(n) => out.insert(k, n),
            Err(e) => {
                return Python::attach(|py| {
                    let none =
                        e.is_instance_of::<PyValueError>(py) || e.is_instance_of::<PyTypeError>(py);
                    if none { Ok(IndexMap::new()) } else { Err(e) }
                });
            }
        };
    }
    Ok(out)
}

// Returns: How many bytes of record ``name`` were taken over, by ``before`` (carried).
pub fn taken_over(before: &IndexMap<Text, Val>, name: &str) -> i64 {
    match before.get(&val::Key(name.as_bytes())) {
        Some(Val::Int(n)) => *n,
        Some(_) => i64::MAX,
        None => 0,
    }
}

// What some requests cost: those with a price.
#[derive(Clone, Copy, Default)]
struct Cost {
    requests: usize,
    priced: usize,
    sum: Sum,
}

impl Cost {
    fn add(&mut self, row: &Val) -> PyResult<()> {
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
    fn usd(&self) -> Option<f64> {
        (self.priced > 0).then(|| rounded(self.sum.total(), 6))
    }
}

// Returns: ``round(n, digits)``, as Python rounds: to the nearest there is, the even one of two as near.
pub fn rounded(n: f64, digits: usize) -> f64 {
    if !n.is_finite() {
        return n;
    }
    format!("{n:.digits$}").parse().unwrap_or(n)
}

// Returns: Whether proxy row ``row`` is a request Haskap sent: answered, or failed upstream (one the proxy refused
//   before sending is not).
fn is_sent(row: &Val) -> bool {
    match row.get("status") {
        Some(Val::Int(n)) => *n == 200 || *n >= 500,
        Some(Val::Big(digits)) => !digits.starts_with('-'),
        Some(Val::Float(n)) => *n == 200.0,
        _ => false,
    }
}

// The requests Haskap sent, by the call each was made on, and the call of each grant.
#[derive(Default)]
struct Sent {
    calls: IndexMap<Text, Cost>,
    call_of: HashMap<Text, Text>,
    all: Cost,
}

impl Sent {
    // Reads record ``path`` from byte ``from`` on; one that cannot be read to its end holds none.
    fn read(path: &Path, from: i64) -> PyResult<Sent> {
        const ANY: [&str; 0] = [];
        let mut out = Sent::default();
        let sound = lines(path, from, &ANY, |_, row| {
            if is_sent(&row) {
                let call = word(row.get("call_id"))?;
                let grant = word(row.get("grant_id"))?;
                out.call_of.insert(grant, call.clone());
                out.calls.entry(call).or_default().add(&row)?;
                out.all.add(&row)?;
            }
            Ok(())
        })?;
        Ok(if sound { out } else { Sent::default() })
    }

    // Returns: What the requests on the calls of ``grants`` cost together.
    fn on(&self, grants: &[Text]) -> Cost {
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

// A step of a run that ended well, and what it used.
#[derive(IntoPyObject, Clone)]
pub struct Step {
    node: Text,
    entry: Text,
    entry_point: Text,
    model: Text,
    requests: usize,
    usd: Option<f64>,
    review: bool,
}

#[derive(IntoPyObject, Clone)]
pub struct Review {
    node: Text,
    requests: usize,
}

// What a run used.
#[derive(IntoPyObject, Clone, Default)]
pub struct Usage {
    steps: Vec<Step>,
    reviews: Vec<Review>,
    explanations: usize,
    requests: usize,
    usd: Option<f64>,
}

type Sig = [Option<(u64, i128)>; 2];
type Held<T, S> = Mutex<HashMap<T, (S, Arc<Usage>)>>;

static READ: std::sync::LazyLock<Held<(PathBuf, bool), Sig>> =
    std::sync::LazyLock::new(Default::default);

// Returns: The size and time of file ``path``, None where it cannot be told.
pub fn look(path: &Path) -> Option<(u64, i128)> {
    let about = path.metadata().ok()?;
    let at = about.modified().ok()?;
    let nanos = match at.duration_since(UNIX_EPOCH) {
        Ok(since) => since.as_nanos() as i128,
        Err(before) => -(before.duration().as_nanos() as i128),
    };
    Some((about.len(), nanos))
}

// Returns: What run folder ``folder`` used; ``own``: only what it did itself, not what it took over from the run it
//   went back in.
fn usage(folder: &Path, own: bool, tries: &[Text]) -> PyResult<Arc<Usage>> {
    let before = if own {
        carried(folder)?
    } else {
        IndexMap::new()
    };
    let (audit, proxy) = (folder.join("audit.jsonl"), folder.join("proxy.jsonl"));
    let now = [look(&audit), look(&proxy)];
    let name = (folder.to_owned(), !before.is_empty());
    let held = READ.lock().unwrap_or_else(PoisonError::into_inner);
    if let Some((was, usage)) = held.get(&name)
        && *was == now
    {
        return Ok(usage.clone());
    }
    std::mem::drop(held);
    let made = Arc::new(read(folder, &before, tries)?);
    let mut held = READ.lock().unwrap_or_else(PoisonError::into_inner);
    held.insert(name, (now, made.clone()));
    Ok(made)
}

// Reads what run folder ``folder`` used past the bytes ``before`` tells it took over.
fn read(folder: &Path, before: &IndexMap<Text, Val>, tries: &[Text]) -> PyResult<Usage> {
    let (mut began, mut ended): (Vec<Val>, HashSet<(Text, Text)>) = Default::default();
    let from = taken_over(before, "audit.jsonl");
    let marks = ["adapter_started", "adapter_finished"];
    let sound = lines(&folder.join("audit.jsonl"), from, &marks, |_, row| {
        if row.get("event").is_some_and(|e| e.is(marks[0])) {
            began.push(row);
        } else if row.get("status").is_some_and(|s| s.is("completed")) {
            ended.insert((word(row.get("state"))?, word(row.get("entry_id"))?));
        }
        Ok(())
    })?;
    if !sound {
        (began, ended) = Default::default();
    }
    let from = taken_over(before, "proxy.jsonl");
    let Sent {
        calls,
        call_of,
        all,
    } = Sent::read(&folder.join("proxy.jsonl"), from)?;
    let mut nodes: HashSet<Text> = HashSet::new();
    if let Some(wf @ Val::Dict(_)) = files::json(&folder.join("host/workflow.json"))? {
        for n in each_of(wf.get("nodes"))?
            .iter()
            .filter(|n| n.dict().is_some())
        {
            nodes.insert(text_of(n.get("id").unwrap_or(&Val::None))?);
        }
        match attempts(&wf, tries) {
            Ok(more) => nodes.extend(more.into_keys()),
            Err(e) => Python::attach(|py| {
                if !e.is_instance_of::<pyo3::exceptions::PyAttributeError>(py) {
                    return Err(e);
                }
                nodes.clear();
                Ok(())
            })?,
        }
    }
    let mut out = Usage {
        requests: all.requests,
        usd: all.usd(),
        ..Usage::default()
    };
    for row in began {
        let (node, entry) = (word(row.get("state"))?, word(row.get("entry_id"))?);
        let one = (node, entry);
        if !ended.contains(&one) {
            continue;
        }
        let (node, entry) = one;
        let call = call_of.get(&word(row.get("grant_id"))?);
        let call = call.filter(|c| !c.is("")).and_then(|c| calls.get(c));
        let used = call.copied().unwrap_or_default();
        out.steps.push(Step {
            review: !nodes.is_empty() && !nodes.contains(&node),
            node,
            entry,
            entry_point: word(row.get("entry_point"))?,
            model: word(row.get("model"))?,
            requests: used.requests,
            usd: used.usd(),
        });
    }
    for (call, used) in &calls {
        let call: &[u8] = call.as_ref();
        if let Some(of) = call.strip_prefix(b"review-") {
            let node = memchr::memrchr(b'-', of).map_or(of, |i| &of[..i]);
            let node = Text::part(node);
            match out.reviews.iter_mut().find(|r| r.node == node) {
                Some(had) => had.requests += used.requests,
                None => out.reviews.push(Review {
                    node,
                    requests: used.requests,
                }),
            }
        } else if call.starts_with(b"explain-") {
            out.explanations += used.requests;
        }
    }
    Ok(out)
}

// Returns: The time file ``path`` was last changed, in seconds as Python's st_mtime has it.
pub fn changed(path: &Path) -> Option<f64> {
    let (_, nanos) = look(path)?;
    let (s, n) = (
        nanos.div_euclid(1_000_000_000),
        nanos.rem_euclid(1_000_000_000),
    );
    Some(s as f64 + 1e-9 * n as f64)
}

// Returns: The folders of ``root`` that ``wanted`` gives a time, with it, in the order the system lists them. Errors: the
//   folder's own.
pub fn folders(
    root: &Path,
    wanted: impl Fn(&Path, &str) -> Option<f64>,
) -> (Vec<(f64, PathBuf)>, bool) {
    let mut out = Vec::new();
    let Ok(all) = std::fs::read_dir(root) else {
        return (out, false);
    };
    for entry in all {
        let Ok(entry) = entry else {
            return (out, false);
        };
        let kind = entry.file_type();
        // (A folder itself, never a link to one.)
        if !kind.is_ok_and(|k| k.is_dir()) {
            continue;
        }
        let path = entry.path();
        let name = entry.file_name();
        if let Some(at) = wanted(&path, &name.to_string_lossy()) {
            out.push((at, path));
        }
    }
    (out, true)
}

// Puts ``found`` in order, the newest first, those of one time as they were found; keeps ``most`` of them.
pub fn newest(found: &mut Vec<(f64, PathBuf)>, most: usize) {
    found.sort_by(|a, b| b.0.total_cmp(&a.0));
    found.truncate(most);
}

// Returns: The run folders under ``roots``, newest first, at most ``most``, leaving out ``skip``.
fn past(roots: &[PathBuf], skip: &str, most: usize) -> Vec<PathBuf> {
    let mut found = Vec::new();
    for root in roots {
        let (some, _) = folders(root, |path, name| {
            let proxy = path.join("proxy.jsonl");
            (name != skip && proxy.is_file()).then(|| changed(&proxy))?
        });
        found.extend(some);
    }
    newest(&mut found, most);
    found.into_iter().map(|(_, path)| path).collect()
}

#[pymodule(name = "estimate")]
pub mod part {
    use super::*;
    use crate::val::Names;
    use pyo3::types::{PyDict, PyList};

    #[pyfunction]
    #[pyo3(name = "lines")]
    fn listed<'py>(
        py: Python<'py>,
        path: PathBuf,
        start: i64,
        events: Vec<String>,
    ) -> PyResult<Bound<'py, PyList>> {
        let mut rows = Vec::new();
        let sound = py.detach(|| {
            lines(&path, start, &events, |_, row| {
                rows.push(row);
                Ok(())
            })
        })?;
        let (out, mut names) = (PyList::empty(py), Names::default());
        for row in rows.iter().filter(|_| sound) {
            out.append(names.python(py, row)?)?;
        }
        Ok(out)
    }

    // Returns: lines' of record ``path``, each with where it begins, in bytes (as "_at" in it too). Errors: The file's.
    #[pyfunction]
    fn placed<'py>(
        py: Python<'py>,
        path: PathBuf,
        events: Vec<String>,
    ) -> PyResult<Vec<(u64, Bound<'py, PyAny>)>> {
        File::open(&path).map_err(|e| files::raised(py, &e, &path))?;
        let mut rows = Vec::new();
        py.detach(|| {
            lines(&path, 0, &events, |at, row| {
                rows.push((at, row));
                Ok(())
            })
        })?;
        let mut names = Names::default();
        let made = |(at, row): (u64, Val)| {
            let row = names.python(py, &row)?;
            row.set_item("_at", at)?;
            Ok((at, row))
        };
        rows.into_iter().map(made).collect()
    }

    #[pyfunction]
    fn carried(py: Python<'_>, folder: PathBuf) -> PyResult<Bound<'_, PyDict>> {
        let out = PyDict::new(py);
        for (name, n) in super::carried(&folder)? {
            out.set_item(name, n)?;
        }
        Ok(out)
    }

    #[pyfunction]
    fn usage(py: Python<'_>, folder: PathBuf, own: bool, tries: Vec<Text>) -> PyResult<Usage> {
        Ok((*py.detach(|| super::usage(&folder, own, &tries))?).clone())
    }

    // Returns: The dollars of those of proxy rows ``rows`` that Haskap sent, None when none had a price.
    #[pyfunction]
    fn spent(rows: Vec<Val>) -> PyResult<Option<f64>> {
        let mut all = Cost::default();
        for row in rows.iter().filter(|r| is_sent(r)) {
            all.add(row)?;
        }
        Ok(all.usd())
    }

    // Returns: How many requests record ``path`` has on the calls of each of ``grants``, and their dollars.
    #[pyfunction]
    fn spent_on(
        py: Python<'_>,
        path: PathBuf,
        grants: Vec<Vec<Text>>,
    ) -> PyResult<Vec<(usize, Option<f64>)>> {
        py.detach(|| {
            let sent = Sent::read(&path, 0)?;
            let on = |g: &Vec<Text>| sent.on(g);
            Ok({ grants.iter().map(on) }
                .map(|c| (c.requests, c.usd()))
                .collect())
        })
    }

    #[pyfunction]
    fn past(py: Python<'_>, roots: Vec<PathBuf>, skip: &str, most: usize) -> Vec<PathBuf> {
        py.detach(|| super::past(&roots, skip, most))
    }

    // Returns: What each of the ``most`` newest runs under ``roots`` but ``skip`` did itself, as if one run had: the steps
    //   of ``entries``, every reviewing turn, the reviews.
    #[pyfunction]
    fn past_usage(
        py: Python<'_>,
        roots: Vec<PathBuf>,
        skip: &str,
        most: usize,
        entries: HashSet<Text>,
        tries: Vec<Text>,
    ) -> PyResult<Usage> {
        py.detach(|| {
            let mut out = Usage::default();
            for folder in super::past(&roots, skip, most) {
                let used = super::usage(&folder, true, &tries)?;
                let wanted = |s: &&Step| s.review || entries.contains(&s.entry);
                out.steps.extend(used.steps.iter().filter(wanted).cloned());
                out.reviews.extend(used.reviews.iter().cloned());
            }
            Ok(out)
        })
    }
}
