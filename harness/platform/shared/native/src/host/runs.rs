// harness/platform/shared/native/src/host/runs.rs
// Purpose: What a run is listed as, from the files of its folder: each read again only once it is another file, so that
//   the run list, asked again and again, costs a look at each file.
// Used by: lib.rs (harness/host/runs.py, harness/host/run_files.py).

use std::collections::HashMap;
use std::path::{Path, PathBuf};
use std::sync::{Arc, LazyLock, Mutex};

use pyo3::prelude::*;
use pyo3::types::PyDict;

use crate::files;
use crate::py::Text;
use crate::record::kept::Look;
use crate::val::{Names, Val, word};

// The files a run is listed from, in the order of ``Read``.
const FILES: [&str; 6] = [
    "run.json",
    "status.json",
    "live.json",
    "workflow.json",
    "ledger.json",
    "applied.json",
];
const RUN: usize = 0;
const STATUS: usize = 1;
const LIVE: usize = 2;
const WORKFLOW: usize = 3;
const LEDGER: usize = 4;
const APPLIED: usize = 5;
// The settings of a run that are kept: those that are words, and its allowance.
const WORDS: [&str; 4] = ["goal", "model", "repo", "started"];
// How many bytes of files' worth is held of all runs together.
const HELD: u64 = 16 << 20;

// What is needed of each file, None for one that cannot be read or holds something else.
type Read = [Arc<Val>; 6];
type Known = [Option<(Look, Arc<Val>)>; 6];

#[derive(Default)]
struct All {
    runs: HashMap<PathBuf, Known>,
    bytes: u64,
}

static ALL: LazyLock<Mutex<All>> = LazyLock::new(Default::default);

// Returns: What is needed of what file ``which`` holds. Errors: Python's own of str().
fn needed(which: usize, held: Option<Val>) -> PyResult<Val> {
    let Some(Val::Dict(mut held)) = held else {
        return Ok(Val::None);
    };
    let mut one = |key: &str| held.swap_remove(&crate::val::Key(key.as_bytes()));
    Ok(match which {
        RUN => {
            let mut out: Vec<Val> = Vec::with_capacity(5);
            for key in WORDS {
                out.push(Val::Str(word(one(key).as_ref())?));
            }
            out.push(one("max_usd").unwrap_or_default());
            Val::List(out)
        }
        LIVE => one("pid").unwrap_or_default(),
        WORKFLOW => Val::Str(word(one("name").as_ref())?),
        LEDGER => one("usd").unwrap_or_default(),
        APPLIED if !crate::val::get(&held, "ok").is_some_and(Val::truthy) => Val::None,
        _ => Val::Dict(held),
    })
}

// Returns: What the files of run folder ``run`` hold; None when it is not a run's. Errors: Python's PermissionError for a
//   folder that may not be looked into; needed's.
fn looked(run: &Path) -> PyResult<Option<Read>> {
    let host = run.join("host");
    let all = || ALL.lock().unwrap_or_else(|e| e.into_inner());
    let mut was: Known = all().runs.get(run).cloned().unwrap_or_default();
    let mut now: Known = Known::default();
    let mut read = Read::default();
    let mut is_new = false;
    for which in 0..FILES.len() {
        let path = host.join(FILES[which]);
        let look = Look::at(&path);
        let known = was[which].take();
        let is_same = |k: &(Look, Arc<Val>)| look.as_ref() == Some(&k.0);
        if let Some(known) = known.filter(is_same) {
            read[which] = known.1.clone();
            now[which] = Some(known);
        } else {
            is_new = true;
            read[which] = Arc::new(needed(which, files::json(&path)?)?);
            let look = look.filter(|look| Look::at(&path).as_ref() == Some(look));
            now[which] = look.map(|look| (look, read[which].clone()));
        }
        // (One started by a program, not by ``harness host run``, has a workflow alone.)
        if which == RUN && *read[RUN] == Val::None {
            match host.join(FILES[WORKFLOW]).metadata() {
                Ok(about) if about.is_file() => {}
                Err(e) if e.kind() == std::io::ErrorKind::PermissionDenied => {
                    let path = host.join(FILES[WORKFLOW]);
                    return Err(Python::attach(|py| files::raised(py, &e, &path)));
                }
                _ => return Ok(None),
            }
        }
    }
    if is_new {
        keep(&mut all(), run, now);
    }
    Ok(Some(read))
}

// Keeps ``now`` of run folder ``run``. Everything goes once too much is held: what is asked for is soon read again.
fn keep(all: &mut All, run: &Path, now: Known) {
    // (Of the others, a word or a number is held.)
    let bytes = |known: &Known| -> u64 {
        let whole = [RUN, STATUS, APPLIED];
        let sizes = whole.iter().filter_map(|i| known[*i].as_ref());
        sizes.map(|(look, _)| look.size()).sum::<u64>() + 1024
    };
    if let Some(was) = all.runs.remove(run) {
        all.bytes -= bytes(&was);
    }
    if all.bytes + bytes(&now) > HELD {
        *all = All::default();
    }
    if bytes(&now) <= HELD {
        all.bytes += bytes(&now);
        all.runs.insert(run.into(), now);
    }
}

// Returns: Run folder ``shown``, called ``name``, as it is listed. ``alive`` says whether a process id runs here.
fn told<'py>(
    py: Python<'py>,
    read: &Read,
    shown: Text,
    name: Text,
    alive: &Bound<'py, PyAny>,
) -> PyResult<Bound<'py, PyDict>> {
    let none = Val::str("");
    let words: &[Val] = read[RUN].list().unwrap_or_default();
    let word = |i: usize| words.get(i).unwrap_or(&none);
    let pid = &*read[LIVE];
    let is_running = *pid != Val::None && alive.call1((pid,))?.is_truthy()?;
    let stopped = read[STATUS].get("status");
    let stopped = stopped.filter(|s| ["waiting", "paused", "ended"].iter().any(|w| s.is(w)));
    let out = PyDict::new(py);
    out.set_item("run_id", name)?;
    match stopped {
        _ if is_running => out.set_item("state", "running")?,
        Some(state) => out.set_item("state", state)?,
        None => out.set_item("state", "interrupted")?,
    }
    match &*read[STATUS] {
        Val::None => out.set_item("status", PyDict::new(py))?,
        status => out.set_item("status", status)?,
    }
    match &*read[WORKFLOW] {
        Val::None => out.set_item("workflow", "")?,
        name => out.set_item("workflow", name)?,
    }
    out.set_item("goal", word(0))?;
    out.set_item("model", word(1))?;
    out.set_item("repo", word(2))?;
    out.set_item("max_usd", words.get(4).unwrap_or(&Val::None))?;
    out.set_item("spent_usd", &*read[LEDGER])?;
    out.set_item("started", word(3))?;
    out.set_item("pid", if is_running { pid } else { &Val::None })?;
    out.set_item("applied", &*read[APPLIED])?;
    out.set_item("folder", shown)?;
    Ok(out)
}

// Returns: The folders in folder ``base``, None where it cannot be listed.
fn folders(base: &Path) -> Option<Vec<PathBuf>> {
    let mut out = Vec::new();
    for entry in std::fs::read_dir(base).ok()? {
        let entry = entry.ok()?;
        if entry.file_type().ok()?.is_dir() {
            // (What is in the folder one is in is called by its name alone, as Python has it.)
            out.push(
                match base.as_os_str().is_empty() || base == Path::new(".") {
                    true => entry.file_name().into(),
                    false => entry.path(),
                },
            );
        }
    }
    Some(out)
}

#[pymodule(name = "runs")]
pub mod part {
    use super::*;

    // Returns: The JSON file ``path`` holds, None when it is missing or unreadable.
    #[pyfunction]
    fn read_json(py: Python<'_>, path: PathBuf) -> PyResult<Option<Bound<'_, PyAny>>> {
        let read = py.detach(|| files::json(&path))?;
        read.map(|v| Names::default().python(py, &v)).transpose()
    }

    #[pyfunction]
    fn describe<'py>(
        py: Python<'py>,
        run: PathBuf,
        name: Text,
        alive: &Bound<'py, PyAny>,
    ) -> PyResult<Option<Bound<'py, PyDict>>> {
        let read = py.detach(|| looked(&run))?;
        let shown = files::shown(py, &run)?;
        read.map(|r| told(py, &r, shown, name, alive)).transpose()
    }

    // Returns: Every run in folder ``base`` as describe has it, in no order.
    #[pyfunction]
    fn listed<'py>(
        py: Python<'py>,
        base: PathBuf,
        alive: &Bound<'py, PyAny>,
    ) -> PyResult<Vec<Bound<'py, PyDict>>> {
        let read = py.detach(|| {
            let mut out = Vec::new();
            for run in folders(&base).unwrap_or_default() {
                if let Some(read) = looked(&run)? {
                    out.push((run, read));
                }
            }
            PyResult::Ok(out)
        })?;
        let mut out = Vec::with_capacity(read.len());
        for (run, read) in read {
            let name = files::named(run.file_name().unwrap_or_default());
            out.push(told(py, &read, files::shown(py, &run)?, name, alive)?);
        }
        Ok(out)
    }

    // Returns: The runs in folder ``base`` whose host folder has a file ``name``, in the order of their names.
    #[pyfunction]
    fn having(py: Python<'_>, base: PathBuf, name: &str) -> Vec<PathBuf> {
        py.detach(|| {
            let mut out = folders(&base).unwrap_or_default();
            out.retain(|run| run.join("host").join(name).exists());
            out.sort();
            out
        })
    }
}
