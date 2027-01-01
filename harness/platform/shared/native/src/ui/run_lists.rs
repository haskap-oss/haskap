// harness/platform/shared/native/src/ui/run_lists.rs
// Purpose: The newest runs as the sidebar lists them, and as the notifications look them over: what the files of each
//   say, those Haskap's window keeps of its start among them. Both are asked for every few seconds: a file is read
//   again only once it is another.
// Used by: lib.rs (harness/ui/host_runs.py, harness/ui/notifications_routes.py, harness/ui/run_finish.py).
//
// What only the running window knows (its processes, what a run at work asks you) is asked of harness/ui/host_runs.py.

use std::cell::Cell;
use std::collections::HashMap;
use std::path::{Path, PathBuf};
use std::sync::{Arc, LazyLock, Mutex};
use std::time::UNIX_EPOCH;

use pyo3::prelude::*;
use pyo3::types::{PyDict, PyInt, PyList};

use crate::data::{Any, Dict, call, dict};
use crate::files;
use crate::host::publish;
use crate::host::runs::{self, Run};
use crate::py::Text;
use crate::record::kept::Look;
use crate::ui::data::or;
use crate::val::{Val, word};

// Where the window keeps what it knows of its runs, in the folder they are in.
const OWN: &str = ".ui";
// How many bytes of files' worth is held.
const HELD: u64 = 16 << 20;
// The states a run stops in that its own record names.
const STOPPED: [&str; 3] = ["waiting", "paused", "ended"];
// The phases of a pull request that wait for the workflow before its merge, and those with nothing left to watch.
const READY: [&str; 2] = ["ready", "review"];
const DONE: [&str; 3] = ["merged", "closed", "fixing"];

const HOST: &str = "harness.ui.host_runs";

// ------------------------------------------------------------------ the files

#[derive(Default)]
struct Held {
    files: HashMap<PathBuf, (Look, Arc<Val>)>,
    bytes: u64,
}

static ALL: LazyLock<Mutex<Held>> = LazyLock::new(Default::default);

// Returns: What ``read`` makes of file ``path``, None where there is none: read again only once it is another.
fn kept(path: PathBuf, read: fn(&Path) -> PyResult<Val>) -> PyResult<Arc<Val>> {
    let all = || ALL.lock().unwrap_or_else(|e| e.into_inner());
    let Some(look) = Look::at(&path) else {
        return Ok(Arc::new(read(&path)?));
    };
    if let Some((was, held)) = all().files.get(&path)
        && *was == look
    {
        return Ok(held.clone());
    }
    let made = Arc::new(read(&path)?);
    if look.size() <= HELD && Look::at(&path).as_ref() == Some(&look) {
        let mut all = all();
        let had = all.files.get(&path).map_or(0, |(was, _)| was.size());
        all.bytes += look.size() - had.min(all.bytes);
        // (Everything goes once too much is held: what is asked for is soon read again.)
        if all.bytes > HELD {
            *all = Held::default();
            all.bytes = look.size();
        }
        all.files.insert(path, (look, made.clone()));
    }
    Ok(made)
}

// Returns: The JSON object in file ``path``, None for anything else.
fn object(path: &Path) -> PyResult<Val> {
    Ok(files::json(path)?
        .filter(|v| v.dict().is_some())
        .unwrap_or_default())
}

// Returns: Whether journal ``path`` tells of a pull request that was opened. Errors: Python's UnicodeDecodeError for one
//   that is no text.
fn opened(path: &Path) -> PyResult<Val> {
    let mut any = false;
    publish::rows(path, "pr_opened", |_| {
        any = true;
        Ok(())
    })?;
    Ok(Val::Bool(any))
}

// Returns: Whether ``of`` has something under ``key`` that Python takes for true.
fn has(of: &Val, key: &str) -> bool {
    of.get(key).is_some_and(Val::truthy)
}

// Returns: Whether ``value`` is one of the texts ``all``.
fn is_any(value: Option<&Val>, all: &[&str]) -> bool {
    value.is_some_and(|v| all.iter().any(|one| v.is(one)))
}

// What the files of a run say that are not the run's own record: how the window started it, what was asked of its
// end, and its pull request.
struct Own {
    started: Arc<Val>,
    intent: Arc<Val>,
    pull: Arc<Val>,
    // Whether it has something yet to come: its pull request to open or to follow, a round to start.
    watch: bool,
    // When it was stopped by the person, where that is the last thing known of it.
    is_stopped: bool,
    // Whether a file of the run that cannot be read took a part of what is said of it away.
    is_damaged: Cell<bool>,
}

impl Own {
    fn of(root: &Path, run: &Run) -> PyResult<Own> {
        let own = root
            .join(OWN)
            .join(run.folder.file_name().unwrap_or_default());
        let publish = run.folder.join("host").join("publish");
        let intent = kept(own.join("finish.json"), object)?;
        let pull = kept(publish.join("watch.json"), object)?;
        // (A journal that cannot be read says neither that one was opened nor that one is still to open: this run is
        // then not looked after, and the others are listed as ever.)
        let is_open = kept(publish.join("journal.jsonl"), opened).ok();
        let is_open = is_open.map(|o| *o == Val::Bool(true));
        let pending = has(&intent, "open_pr") && !has(&intent, "error") && is_open == Some(false);
        let watch = pending
            || is_open == Some(true) && !is_any(pull.get("phase"), &DONE)
            || *kept(own.join("scheduled.json"), object)? != Val::None;
        let stopped = kept(own.join("stopped.json"), object)?;
        let is_stopped = match stopped.get("at").and_then(Val::number) {
            Some(at) => at > changed(&run.folder.join("host").join("status.json")),
            None => false,
        };
        Ok(Own {
            is_damaged: Cell::new(is_open.is_none() || run.is_damaged()),
            started: kept(own.join("started.json"), object)?,
            intent,
            pull,
            watch,
            is_stopped,
        })
    }

    // Returns: What ``made`` is, ``other`` where a damaged file of the run stops it: one run never empties the list of all.
    // Errors: what is no Exception (a program being stopped).
    fn or<T>(&self, py: Python<'_>, made: PyResult<T>, other: T) -> PyResult<T> {
        if made.is_err() {
            self.is_damaged.set(true);
        }
        or(py, made, other)
    }

    // Returns: The word its start has for ``key``.
    fn word(&self, key: &str) -> PyResult<Text> {
        word(self.started.get(key))
    }
}

// Returns: When file ``path`` was written, in seconds since 1970; 0 where there is none.
fn changed(path: &Path) -> f64 {
    let at = path.metadata().and_then(|m| m.modified()).ok();
    let since = at.and_then(|t| t.duration_since(UNIX_EPOCH).ok());
    since.map_or(0.0, |d| d.as_secs_f64())
}

// Returns: The newest ``most`` runs in folder ``root``, each with what else is known of it.
fn recent(py: Python<'_>, root: &Path, most: usize) -> PyResult<Vec<(Run, Own)>> {
    py.detach(|| {
        let all = runs::newest(root, Some(most), false)?;
        runs::settle(&all);
        let with = |run: Run| Ok((Own::of(root, &run)?, run));
        let all = all.into_iter().map(with);
        all.map(|got| got.map(|(own, run)| (run, own))).collect()
    })
}

// ------------------------------------------------------------------ what is said of one

// Returns: Run ``run`` as harness.host.runs.describe has it, its state as the window sees it: running only while the
//   process its record names is the one that drives it, "starting" while the window's own process for it has yet to
//   record anything, "stopped" when the person stopped it since.
fn described<'py>(py: Python<'py>, run: &Run, own: &Own) -> PyResult<Dict<'py>> {
    let name = run.name();
    let alive = py.import("harness.host.runs")?.getattr("_alive")?;
    let shown = files::shown(py, &run.folder)?;
    let out = runs::told(py, &run.read, shown, name.clone(), &alive)?;
    let said = run.status().get("status");
    let pid = out
        .get_item("pid")?
        .filter(|p| p.is_truthy().unwrap_or(false));
    if crate::ui::data::is(&out, "state", "running")? {
        let drives = match pid {
            Some(pid) => {
                let pid = py.get_type::<PyInt>().call1((pid,));
                let drives = pid.and_then(|pid| call(py, HOST, "_drives", (pid, name.clone())));
                own.or(py, drives.and_then(|d| d.is_truthy()), false)?
            }
            None => false,
        };
        if drives {
            return Ok(out);
        }
        let state = STOPPED.iter().find(|s| said.is_some_and(|v| v.is(s)));
        out.set_item("state", state.unwrap_or(&"interrupted"))?;
        out.set_item("pid", py.None())?;
    }
    let is_new =
        crate::ui::data::is(&out, "state", "interrupted")? && !said.is_some_and(Val::truthy);
    if own.is_stopped {
        out.set_item("state", "stopped")?;
    } else if is_new && call(py, HOST, "_busy", (name,))?.is_truthy()? {
        out.set_item("state", "starting")?;
    }
    Ok(out)
}

// Returns: The name of entry ``entry`` of the catalog, "" for none.
fn entry_name(py: Python<'_>, entry: &Val) -> PyResult<Text> {
    if !entry.truthy() {
        return Ok(Text::default());
    }
    call(py, HOST, "_entry_named", (entry,))?.extract()
}

// Returns: What a list says of the pull request last read as ``pull`` (harness.ui.run_finish.listing_pr), None for none.
fn pull_of<'py>(py: Python<'py>, pull: &Val) -> PyResult<Option<Dict<'py>>> {
    let (Some(number), Some(phase)) = (
        pull.get("number").filter(|v| v.truthy()),
        pull.get("phase").filter(|v| v.truthy()),
    ) else {
        return Ok(None);
    };
    let first = |of: Option<&Val>, key: &str| -> Option<Val> {
        let one = of.and_then(Val::list).and_then(|l| l.first())?;
        one.get(key).filter(|v| v.truthy()).cloned()
    };
    let none = || Val::str("");
    let failed = first(pull.get("checks").and_then(|c| c.get("failed")), "name");
    let who = first(pull.get("changes"), "who");
    let before = pull.get("before");
    let of_before = |key: &str| before.and_then(|b| b.get(key));
    let held = is_any(Some(phase), &READY)
        && call(py, "harness.ui.before_merge", "holds", (pull, pull))?.is_truthy()?;
    let out = dict!(py, {"number" => number});
    match held {
        false => out.set_item("phase", phase)?,
        true if is_any(of_before("state"), &["blocked"]) => out.set_item("phase", "blocked")?,
        true => out.set_item("phase", "before")?,
    }
    out.set_item("check", failed.unwrap_or_else(none))?;
    out.set_item("who", who.unwrap_or_else(none))?;
    let workflow = if held {
        word(of_before("name"))?
    } else {
        Text::default()
    };
    out.set_item("workflow", workflow)?;
    Ok(Some(out))
}

#[pymodule(name = "run_lists")]
pub mod part {
    use super::*;

    // Returns: (GET /api/entry-runs' rows for the newest ``most`` runs in folder ``root``: harness.ui.host_runs.listing,
    //   the runs that have something yet to come: harness.ui.run_finish.ensure).
    #[pyfunction]
    fn listing<'py>(
        py: Python<'py>,
        root: PathBuf,
        most: usize,
    ) -> PyResult<(Bound<'py, PyList>, Vec<Text>)> {
        let (out, mut watch) = (PyList::empty(py), Vec::new());
        for (run, own) in recent(py, &root, most)? {
            let d = described(py, &run, &own)?;
            let (state, status, entry) = (d.get_item("state")?, run.status(), run.entry());
            let state = state.map_or_else(|| Ok(Text::default()), |s| s.extract())?;
            let schedule = own.started.get("schedule").and_then(|s| s.get("id"));
            let purpose = own.word("purpose")?;
            let row = dict!(py, {
                "run_id" => run.name(),
                "state" => &state,
                "entry" => entry,
                "workflow" => d.get_item("workflow")?,
                "goal" => d.get_item("goal")?,
                "started" => d.get_item("started")?,
                "outcome" => word(status.get("outcome"))?,
                "purpose" => &purpose,
                "entry_point" => own.word("entry_point")?,
                "reason" => word(status.get("reason"))?,
                "schedule" => word(schedule)?,
            });
            if !purpose.is_empty() {
                row.set_item("entry_name", entry_name(py, entry)?)?;
            }
            if ["running", "waiting", "paused"].iter().any(|s| state.is(s)) {
                let works = state.is("running");
                let stands = call(py, HOST, "_stands", (&run.folder, works))?;
                let (step, asking, is_damaged): (Any<'py>, Any<'py>, bool) = stands.extract()?;
                row.set_item("step", step)?;
                if works {
                    row.set_item("asking", asking)?;
                }
                own.is_damaged.set(own.is_damaged.get() || is_damaged);
            }
            if let Some(pull) = own.or(py, pull_of(py, &own.pull), None)? {
                row.set_item("pr", pull)?;
            }
            if own.is_damaged.get() {
                row.set_item("damaged", true)?;
            }
            if own.watch {
                watch.push(run.name());
            }
            out.append(row)?;
        }
        Ok((out, watch))
    }

    // Returns: {run id: what the notifications need of it} (harness.ui.notifications_routes._runs) for the newest
    //   ``most`` runs in folder ``root``, but for those whose folder may not be looked into: how they stand is not known.
    #[pyfunction]
    fn noted<'py>(py: Python<'py>, root: PathBuf, most: usize) -> PyResult<Dict<'py>> {
        let out = PyDict::new(py);
        let all = recent(py, &root, most)?.into_iter();
        for (run, own) in all.filter(|(run, _)| !run.is_closed) {
            let d = described(py, &run, &own)?;
            let (state, status) = (d.get_item("state")?, run.status());
            let purpose = own.word("purpose")?;
            let (mut entry, mut name) = (Text::default(), Text::default());
            if !purpose.is_empty() {
                (entry, name) = (word(Some(run.entry()))?, entry_name(py, run.entry())?);
            }
            let (mut question, mut browser) = (Text::default(), Text::default());
            if state
                .as_ref()
                .is_some_and(|s| crate::data::is(s, "running"))
            {
                let asked = call(
                    py,
                    "harness.ui.notifications_routes",
                    "_asked",
                    (&run.folder,),
                );
                let asked = asked.and_then(|a| a.extract());
                (question, browser) = own.or(py, asked, Default::default())?;
            }
            let row = dict!(py, {
                "state" => state,
                "outcome" => word(status.get("outcome"))?,
                "reason" => word(status.get("reason"))?,
                "goal" => d.get_item("goal")?,
                "purpose" => purpose,
                "point" => own.word("entry_point")?,
                "entry" => entry,
                "entry_name" => name,
                "question" => question,
                "browser" => browser,
                "pr" => own.or(py, pull_of(py, &own.pull), None)?,
                "schedule" => has(&own.started, "schedule"),
                "outdated" => has(&own.intent, "outdated"),
            });
            out.set_item(run.name(), row)?;
        }
        Ok(out)
    }

    // Returns: What a list says of the pull request of the run in folder ``run``, None for none.
    #[pyfunction]
    fn pull_request(py: Python<'_>, run: PathBuf) -> PyResult<Option<Dict<'_>>> {
        let path = run.join("host").join("publish").join("watch.json");
        let pull = py.detach(|| kept(path, object))?;
        pull_of(py, &pull)
    }
}
