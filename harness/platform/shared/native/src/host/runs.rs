// harness/platform/shared/native/src/host/runs.rs
// Purpose: What a run is listed as, from the files of its folder: each read again only once it is another file, so that
//   the run list, asked again and again, costs a look at each file.
// Used by: lib.rs (harness/host/runs.py, harness/host/run_files.py), ui/run_lists.rs.

use std::collections::HashMap;
use std::io::ErrorKind;
use std::path::{Path, PathBuf};
use std::sync::{Arc, LazyLock, Mutex};

use pyo3::exceptions::PyException;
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
// The settings of a run that are kept: those that are words, its allowance, and when it was started as a number.
const WORDS: [&str; 4] = ["goal", "model", "repo", "started"];
// How many bytes of files' worth is held of all runs together.
const HELD: u64 = 16 << 20;

// What is needed of each file, None for one that cannot be read or holds something else.
pub type Read = [Arc<Val>; 6];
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
            let mut out: Vec<Val> = Vec::with_capacity(6);
            for key in WORDS {
                out.push(Val::Str(word(one(key).as_ref())?));
            }
            out.push(one("max_usd").unwrap_or_default());
            let started = std::str::from_utf8(out[3].text().unwrap_or_default());
            let started = started.ok().map(crate::py::instant).transpose();
            out.push(Val::Float(
                started
                    .ok()
                    .flatten()
                    .flatten()
                    .unwrap_or(f64::NEG_INFINITY),
            ));
            Val::List(out)
        }
        LIVE => one("pid").unwrap_or_default(),
        WORKFLOW => {
            let name = Val::Str(word(one("name").as_ref())?);
            let nodes = one("nodes").unwrap_or_default();
            let mut nodes = nodes.list().unwrap_or_default().iter();
            let first = nodes.find(|n| n.get("type").is_some_and(|t| t.is("entry")));
            let entry = first.and_then(|n| n.get("entry")).filter(|e| e.truthy());
            Val::List(vec![name, entry.cloned().unwrap_or(Val::str(""))])
        }
        LEDGER => one("usd").unwrap_or_default(),
        APPLIED if !crate::val::get(&held, "ok").is_some_and(Val::truthy) => Val::None,
        _ => Val::Dict(held),
    })
}

// Returns: What the first ``most`` of the files of run folder ``run`` hold, None for the others; None when it is not a
//   run's. Errors: Python's PermissionError for a folder that may not be looked into; needed's.
fn looked(run: &Path, most: usize) -> PyResult<Option<Read>> {
    let host = run.join("host");
    let all = || ALL.lock().unwrap_or_else(|e| e.into_inner());
    let mut was: Known = all().runs.get(run).cloned().unwrap_or_default();
    let mut now: Known = was.clone();
    let mut read = Read::default();
    let mut is_new = false;
    for which in 0..most {
        let path = host.join(FILES[which]);
        let look = Look::at(&path);
        let known = was[which].take();
        let is_same = |k: &(Look, Arc<Val>)| look.as_ref() == Some(&k.0);
        if let Some(known) = known.filter(is_same) {
            read[which] = known.1.clone();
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
                Err(e) if e.kind() == ErrorKind::PermissionDenied => {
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

// A run's folder, and what its files hold.
pub struct Run {
    pub folder: PathBuf,
    pub read: Read,
}

impl Run {
    // Returns: The name of its folder.
    pub fn name(&self) -> Text {
        files::named(self.folder.file_name().unwrap_or_default())
    }

    // Returns: What host/status.json holds, None where it is none.
    pub fn status(&self) -> &Val {
        &self.read[STATUS]
    }

    // Returns: The first entry its workflow names as a step's, "" for none.
    pub fn entry(&self) -> &Val {
        static NONE: LazyLock<Val> = LazyLock::new(|| Val::str(""));
        let held = self.read[WORKFLOW].list().and_then(|l| l.get(1));
        held.unwrap_or(&NONE)
    }

    // Returns: When it was started, in seconds since 1970; before all others where that is not known.
    fn started(&self) -> f64 {
        let held = self.read[RUN].list().and_then(|l| l.last());
        held.and_then(Val::number).unwrap_or(f64::NEG_INFINITY)
    }
}

// Returns: The ``most`` runs in folder ``base`` started last (all for None), newest first, then by their names. Only of
//   those is more read than when they were started. Errors: looked's.
pub fn newest(base: &Path, most: Option<usize>) -> PyResult<Vec<Run>> {
    let mut all = Vec::new();
    for folder in folders(base).unwrap_or_default() {
        if let Some(read) = looked(&folder, RUN + 1)? {
            let run = Run { folder, read };
            all.push((run.started(), run.name(), run));
        }
    }
    all.sort_by(|a, b| {
        b.0.total_cmp(&a.0)
            .then_with(|| b.1.as_ref().cmp(a.1.as_ref()))
    });
    all.truncate(most.unwrap_or(usize::MAX));
    let mut out = Vec::with_capacity(all.len());
    for (_, _, run) in all {
        if let Some(read) = looked(&run.folder, FILES.len())? {
            out.push(Run { read, ..run });
        }
    }
    Ok(out)
}

// Returns: How the run whose files hold ``read`` stands: "running" while a process works on it (``alive`` says whether a process
//   id runs here), else "waiting", "paused" or "ended" as its status has it, or "interrupted".
fn state(read: &Read, alive: &Bound<'_, PyAny>) -> PyResult<&'static str> {
    let pid = &*read[LIVE];
    if *pid != Val::None && alive.call1((pid,))?.is_truthy()? {
        return Ok("running");
    }
    let stopped = read[STATUS].get("status");
    let known = ["waiting", "paused", "ended"];
    let is = |one: &&str| stopped.is_some_and(|s| s.is(one));
    Ok(known.into_iter().find(is).unwrap_or("interrupted"))
}

// Returns: Run folder ``shown``, called ``name``, as it is listed. ``alive`` says whether a process id runs here.
pub fn told<'py>(
    py: Python<'py>,
    read: &Read,
    shown: Text,
    name: Text,
    alive: &Bound<'py, PyAny>,
) -> PyResult<Bound<'py, PyDict>> {
    let none = Val::str("");
    let words: &[Val] = read[RUN].list().unwrap_or_default();
    let word = |i: usize| words.get(i).unwrap_or(&none);
    let state = state(read, alive)?;
    let out = PyDict::new(py);
    out.set_item("run_id", name)?;
    out.set_item("state", state)?;
    match &*read[STATUS] {
        Val::None => out.set_item("status", PyDict::new(py))?,
        status => out.set_item("status", status)?,
    }
    let held = read[WORKFLOW].list().and_then(|l| l.first());
    out.set_item("workflow", held.unwrap_or(&none))?;
    out.set_item("goal", word(0))?;
    out.set_item("model", word(1))?;
    out.set_item("repo", word(2))?;
    out.set_item("max_usd", words.get(4).unwrap_or(&Val::None))?;
    out.set_item("spent_usd", &*read[LEDGER])?;
    out.set_item("started", word(3))?;
    let is_running = state == "running";
    out.set_item("pid", if is_running { &*read[LIVE] } else { &Val::None })?;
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
        let read = py.detach(|| looked(&run, FILES.len()))?;
        let shown = files::shown(py, &run)?;
        read.map(|r| told(py, &r, shown, name, alive)).transpose()
    }

    // Returns: The ``most`` runs in folder ``base`` started last (all for None), newest first, each as describe has it.
    #[pyfunction]
    fn listed<'py>(
        py: Python<'py>,
        base: PathBuf,
        most: Option<usize>,
        alive: &Bound<'py, PyAny>,
    ) -> PyResult<Vec<Bound<'py, PyDict>>> {
        let all = py.detach(|| newest(&base, most))?;
        all.iter()
            .map(|r| told(py, &r.read, files::shown(py, &r.folder)?, r.name(), alive))
            .collect()
    }

    // Returns: Of each of the folders ``runs``, whether a run there may go on (harness.record.run_dirs.are_running, whose header
    //   says when). All of them are looked at while Python goes on once.
    #[pyfunction]
    fn going(py: Python<'_>, runs: Vec<PathBuf>, alive: &Bound<'_, PyAny>) -> PyResult<Vec<bool>> {
        let look = |run: &PathBuf| match run.join("host").metadata() {
            Ok(about) => about.is_dir().then(|| looked(run, FILES.len())),
            Err(e) if [ErrorKind::NotFound, ErrorKind::NotADirectory].contains(&e.kind()) => None,
            // (What may not be looked into may go on.)
            Err(_) => Some(Ok(None)),
        };
        let all: Vec<_> = py.detach(|| runs.iter().map(look).collect());
        let goes = |read: PyResult<Option<Read>>| -> PyResult<bool> {
            let Some(read) = read? else {
                return Ok(true);
            };
            Ok(["running", "waiting", "paused"].contains(&state(&read, alive)?))
        };
        let each = all.into_iter().map(|read| match read.map(goes) {
            None => Ok(false),
            Some(Err(e)) if e.is_instance_of::<PyException>(py) => Ok(true),
            Some(goes) => goes,
        });
        each.collect()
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
