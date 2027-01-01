// harness/platform/shared/native/src/host/step_time.rs
// Purpose: How long the steps of the person's past runs took, and how far off their estimates were: each run's record is
//   read once while it stays as it is, and only its steps' times are held.
// Used by: lib.rs (harness/host/step_time.py).

use std::collections::HashMap;
use std::path::{Path, PathBuf};
use std::sync::{Arc, LazyLock, Mutex, PoisonError};
use std::time::Instant;

use indexmap::IndexMap;
use pyo3::prelude::*;
use pyo3::types::{PyDict, PyFloat};

use super::estimate::{carried, changed, folders, json, lines, look, newest, taken_over};
use crate::py::{self, Text, said};
use crate::val::{Val, each_of, text_of, word};

// A line of a run's record, as it was read here or as Python has it.
trait Row {
    // Returns: ``str(self.get(key) or "")``.
    fn word(&self, key: &str) -> PyResult<Text>;
    // Returns: The grants of its connections.
    fn more_grants(&self) -> PyResult<Vec<Text>>;
}

impl Row for Val {
    fn word(&self, key: &str) -> PyResult<Text> {
        word(self.get(key))
    }

    fn more_grants(&self) -> PyResult<Vec<Text>> {
        let all = each_of(self.get("connections"))?.iter();
        let held = all.filter(|c| c.dict().is_some());
        held.map(|c| word(c.get("grant_id"))).collect()
    }
}

impl Row for Bound<'_, PyAny> {
    fn word(&self, key: &str) -> PyResult<Text> {
        said(Some(&self.call_method1("get", (key,))?))
    }

    fn more_grants(&self) -> PyResult<Vec<Text>> {
        let (all, mut out) = (self.call_method1("get", ("connections",))?, Vec::new());
        if all.is_truthy()? {
            for c in all.try_iter()? {
                if let Ok(c) = c?.cast_into::<PyDict>() {
                    out.push(said(c.get_item("grant_id")?.as_ref())?);
                }
            }
        }
        Ok(out)
    }
}

// One time an entry ran for a step.
#[derive(IntoPyObject, Default)]
struct Ran {
    start: Text,
    end: Text,
    status: Text,
    entry: Text,
    entry_point: Text,
    model: Text,
    machine: Text,
    grants: Vec<Text>,
}

// Each step's entry runs, by its node, oldest first.
#[derive(Default)]
struct Runs(IndexMap<Text, Vec<Ran>>);

impl Runs {
    fn add(&mut self, row: &impl Row) -> PyResult<()> {
        let (event, node) = (row.word("event")?, row.word("state")?);
        if event.is("adapter_started") {
            let mut grants = vec![row.word("grant_id")?];
            grants.extend(row.more_grants()?);
            grants.retain(|g| !g.is(""));
            self.0.entry(node).or_default().push(Ran {
                start: row.word("ts")?,
                entry: row.word("entry_id")?,
                entry_point: row.word("entry_point")?,
                model: row.word("model")?,
                machine: row.word("machine")?,
                grants,
                ..Ran::default()
            });
        } else if event.is("adapter_finished") {
            let mine = self.0.get_mut(&node).into_iter().flatten().rev();
            if let Some(ran) = { mine }.find(|r| r.end.is("")) {
                (ran.end, ran.status) = (row.word("ts")?, row.word("status")?);
            }
        }
        Ok(())
    }
}

// Returns: The seconds since 1970 of ISO time ``iso``, None for what is none.
pub fn epoch(iso: &Text) -> PyResult<Option<f64>> {
    std::str::from_utf8(iso.as_ref()).map_or(Ok(None), py::instant)
}

// An entry run of a past run that ended well.
struct Took {
    entry: Text,
    entry_point: Text,
    model: Text,
    seconds: f64,
    // What its step was expected to take, None without an estimate and for a step's second time.
    guess: Option<f64>,
}

type Known = HashMap<PathBuf, ((u64, i128), Arc<Vec<Took>>)>;
type Seen = (Instant, Arc<Past>);
type Past = Vec<(Text, Arc<Vec<Took>>)>;

static TIMES: LazyLock<Mutex<Known>> = LazyLock::new(Default::default);
// What was read under a folder of runs, and when: the newest first.
static PAST: LazyLock<Mutex<HashMap<PathBuf, Seen>>> = LazyLock::new(Default::default);

// Returns: The entry runs that past run ``folder`` completed itself.
fn times(folder: &Path) -> PyResult<Arc<Vec<Took>>> {
    let audit = folder.join("audit.jsonl");
    let Some(now) = look(&audit) else {
        return Ok(Arc::default());
    };
    let held = TIMES.lock().unwrap_or_else(PoisonError::into_inner);
    if let Some((was, took)) = held.get(folder)
        && *was == now
    {
        return Ok(took.clone());
    }
    drop(held);
    let mut guesses: HashMap<Text, Val> = HashMap::new();
    if let Some(wf @ Val::Dict(_)) = json(&folder.join("host/workflow.json"))? {
        for n in each_of(wf.get("nodes"))?
            .iter()
            .filter(|n| n.dict().is_some())
        {
            let minutes = n.get("minutes").cloned().unwrap_or_default();
            guesses.insert(text_of(n.get("id").unwrap_or(&Val::None))?, minutes);
        }
    }
    let from = taken_over(&carried(folder)?, "audit.jsonl");
    let mut runs = Runs::default();
    let marks = ["adapter_started", "adapter_finished"];
    if !lines(&audit, from, &marks, |_, row| runs.add(&row))? {
        runs = Runs::default();
    }
    let mut out = Vec::new();
    for (node, all) in runs.0 {
        for (k, ran) in all.into_iter().enumerate() {
            let (Some(a), Some(b)) = (epoch(&ran.start)?, epoch(&ran.end)?) else {
                continue;
            };
            if !ran.status.is("completed") || b < a {
                continue;
            }
            let minutes = guesses.get(&node).filter(|m| k == 0 && m.truthy());
            out.push(Took {
                entry: ran.entry,
                entry_point: ran.entry_point,
                model: ran.model,
                seconds: b - a,
                guess: minutes.map(float).transpose()?.map(|m| m * 60.0),
            });
        }
    }
    let out = Arc::new(out);
    let mut held = TIMES.lock().unwrap_or_else(PoisonError::into_inner);
    held.insert(folder.into(), (now, out.clone()));
    Ok(out)
}

// Returns: ``float(value)``. Errors: Python's own.
fn float(value: &Val) -> PyResult<f64> {
    match value {
        Val::Int(_) | Val::Float(_) | Val::Bool(_) => Ok(value.number().unwrap_or(0.0)),
        other => Python::attach(|py| py.get_type::<PyFloat>().call1((other,))?.extract()),
    }
}

// Returns: The completed entry runs of the ``most`` newest runs under ``root``, by run, read again at most every
//   ``every`` seconds.
fn past(root: &Path, every: f64, most: usize) -> PyResult<Arc<Past>> {
    let held = PAST.lock().unwrap_or_else(PoisonError::into_inner);
    if let Some((at, past)) = held.get(root)
        && at.elapsed().as_secs_f64() < every
    {
        return Ok(past.clone());
    }
    drop(held);
    let (mut found, sound) = folders(root, |path, name| {
        let shown = !name.starts_with('.');
        shown.then(|| changed(&path.join("audit.jsonl")))?
    });
    if !sound {
        found.clear();
    }
    newest(&mut found, most);
    let mut out = Past::new();
    for (_, folder) in found {
        let name = folder.file_name().unwrap_or_default().as_encoded_bytes();
        out.push((Text::part(name), times(&folder)?));
    }
    let out = Arc::new(out);
    let mut held = PAST.lock().unwrap_or_else(PoisonError::into_inner);
    held.insert(root.into(), (Instant::now(), out.clone()));
    Ok(out)
}

// Returns: The middle one of ``all``, or what lies between the two in the middle; None of none.
fn median(mut all: Vec<f64>) -> Option<f64> {
    all.sort_by(f64::total_cmp);
    let half = all.len() / 2;
    let high = *all.get(half)?;
    Some(if all.len() % 2 == 1 {
        high
    } else {
        (all[half - 1] + high) / 2.0
    })
}

#[pymodule(name = "step_time")]
pub mod part {
    use super::*;

    // An entry point of an entry, and where its past runs are: under ``root``, but for run ``skip``.
    #[derive(FromPyObject)]
    #[pyo3(from_item_all)]
    struct Of {
        root: PathBuf,
        skip: Text,
        entry: Text,
        entry_point: Text,
        every: f64,
        most: usize,
    }

    impl Of {
        fn past(&self) -> PyResult<Arc<Past>> {
            super::past(&self.root, self.every, self.most)
        }

        fn is(&self, took: &Took) -> bool {
            took.entry == self.entry && took.entry_point == self.entry_point
        }
    }

    fn all<'a>(past: &'a Past, skip: &'a Text) -> impl Iterator<Item = &'a Took> {
        let mine = past.iter().filter(move |(run, _)| run != skip);
        mine.flat_map(|(_, took)| took.iter())
    }

    // Returns: (the seconds the past runs of ``of`` took in the middle, of how many), those on ``model`` when there are
    //   any; None when there is none.
    #[pyfunction]
    fn usual(py: Python<'_>, of: Of, model: Text) -> PyResult<Option<(f64, usize)>> {
        py.detach(|| {
            let past = of.past()?;
            let mine: Vec<&Took> = all(&past, &of.skip).filter(|t| of.is(t)).collect();
            let same = mine.iter().filter(|t| t.model == model).map(|t| t.seconds);
            let mut pick: Vec<f64> = same.collect();
            if pick.is_empty() {
                pick = mine.iter().map(|t| t.seconds).collect();
            }
            let n = pick.len();
            Ok(median(pick).map(|seconds| (seconds, n)))
        })
    }

    // Returns: (how many times longer than expected the ``newest`` last steps took in the middle, of how many): of ``of``
    //   when there are ``same`` such, else of any when there are ``any``; None when there are too few.
    #[pyfunction]
    fn pace(
        py: Python<'_>,
        of: Of,
        same: usize,
        any: usize,
        newest: usize,
    ) -> PyResult<Option<(f64, usize)>> {
        py.detach(|| {
            let past = of.past()?;
            let off = |t: &Took| Some((of.is(t), t.seconds / t.guess.filter(|g| *g != 0.0)?));
            let done: Vec<(bool, f64)> = all(&past, &of.skip).filter_map(off).collect();
            let mine = done.iter().filter(|(is, _)| *is).map(|(_, off)| *off);
            let mut pick: Vec<f64> = mine.collect();
            if pick.len() < same {
                pick = done.iter().map(|(_, off)| *off).collect();
                if pick.len() < any {
                    return Ok(None);
                }
            }
            pick.truncate(newest);
            let n = pick.len();
            Ok(median(pick).map(|off| (off, n)))
        })
    }

    // Has the past runs read anew the next time.
    #[pyfunction]
    fn forget() {
        let mut held = PAST.lock().unwrap_or_else(PoisonError::into_inner);
        held.clear();
    }

    type Listed = Vec<(Text, Text, Text, f64, Option<f64>)>;

    #[pyfunction]
    fn times(py: Python<'_>, folder: PathBuf) -> PyResult<Listed> {
        let one = |t: &Took| {
            let (entry, point, model) = (&t.entry, &t.entry_point, &t.model);
            (
                entry.clone(),
                point.clone(),
                model.clone(),
                t.seconds,
                t.guess,
            )
        };
        let took = py.detach(|| super::times(&folder))?;
        Ok(took.iter().map(one).collect())
    }

    #[pyfunction]
    fn runs_by_node<'py>(audit: &Bound<'py, PyAny>) -> PyResult<Bound<'py, PyDict>> {
        let (mut runs, out) = (Runs::default(), PyDict::new(audit.py()));
        for row in audit.try_iter()? {
            runs.add(&row?)?;
        }
        for (node, all) in runs.0 {
            out.set_item(node, all)?;
        }
        Ok(out)
    }

    // Returns: The seconds since 1970 of ISO time ``iso``, None for what is none.
    #[pyfunction]
    fn epoch(iso: Text) -> PyResult<Option<f64>> {
        super::epoch(&iso)
    }
}
