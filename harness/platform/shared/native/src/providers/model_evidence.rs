// harness/platform/shared/native/src/providers/model_evidence.rs
// Purpose: What a host run's own records say for certain of the models that did its steps: which step a model completed,
//   did not do, or could not go on with for a reason that is not the model's. Each step is counted once, however often it
//   was done again, and a step two agents tried is the one whose change went on.
// Used by: harness/providers/model_evidence.py (record_run), which says what kind of work a step is.
//
// A run's folder is read as what its agents could have written: never through a link, never a file that waits, no more of a
// record than was there as it was opened.

use std::collections::{HashMap, HashSet};
use std::fs::File;
use std::io::Read;
use std::path::{Path, PathBuf};

use indexmap::IndexMap;
use pyo3::prelude::*;

use crate::files;
use crate::host::estimate::{carried_by, lines_of, taken_over};
use crate::py::{self, Text};
use crate::val::{self, Val, each_of, word};

// The most of a run's settings or workflow that is read.
const SETTINGS_BYTES: u64 = 64 << 20;
const EVENTS: [&str; 7] = [
    "adapter_started",
    "adapter_signal",
    "adapter_finished",
    "host_step_moved",
    "host_result_check",
    "host_race",
    "host_ended",
];
// The two attempts at a step, as harness.host.workflow.attempt_id names them.
const TRIES: [&str; 2] = ["-try1", "-try2"];

// One entry run of a step, as its records have it.
#[derive(Clone, Default)]
struct Ran {
    grant: Text,
    entry: Text,
    point: Text,
    // Its connection and model ("route/model"); "" where it had other models too, or its record does not say whether it had.
    model: Text,
    start: Text,
    end: Text,
    // Whether it wrote, changed or removed a file of the project.
    wrote: bool,
    status: Text,
    cause: Text,
}

// What is known of a run so far.
#[derive(Clone, Default)]
struct Seen {
    // The steps that are worked on, and how each step last ended.
    going: HashMap<Text, Ran>,
    ended: IndexMap<Text, Ran>,
    // The models that did not do a step as they last tried it, with the kind of reason (harness.host.refusals.KINDS) and the
    // run that shows it.
    not_done: IndexMap<(Text, Text), (Text, Ran)>,
    // The checks whose result a model of another family reviewed, and that model.
    reviewed: IndexMap<Text, Text>,
    // The attempts at a step whose change did not go on.
    lost: HashSet<Text>,
}

// Returns: Regular file ``path``, open, and how long it is; None for what is none or cannot be read.
fn regular(path: &Path) -> Option<(File, u64)> {
    let file = files::open(path).ok()?;
    let about = file.metadata().ok()?;
    about.is_file().then_some((file, about.len()))
}

fn json(path: &Path) -> PyResult<Option<Val>> {
    let Some((file, long)) = regular(path).filter(|(_, long)| *long <= SETTINGS_BYTES) else {
        return Ok(None);
    };
    let mut data = Vec::with_capacity(long as usize);
    if file.take(SETTINGS_BYTES).read_to_end(&mut data).is_err() {
        return Ok(None);
    }
    std::str::from_utf8(&data).map_or(Ok(None), |text| val::loaded(text.as_bytes()))
}

// Returns: The step that ``node``, perhaps one of its two attempts, is of.
fn step_of(node: &Text) -> Text {
    let name: &[u8] = node.as_ref();
    let of = TRIES
        .iter()
        .find_map(|t| name.strip_suffix(t.as_bytes()))
        .unwrap_or(name);
    Text::part(of)
}

impl Seen {
    fn add(&mut self, row: &Val) -> PyResult<()> {
        let word = |key: &str| word(row.get(key));
        let event = word("event")?;
        if event.is("adapter_started") {
            let model = word("model")?;
            let mut alone =
                matches!(row.get("other_models"), Some(Val::List(others)) if others.is_empty());
            for c in each_of(row.get("connections"))?.iter() {
                alone &= c.get("model").and_then(Val::text) == Some(model.as_ref());
            }
            let ran = Ran {
                grant: word("grant_id")?,
                entry: word("entry_id")?,
                point: word("entry_point")?,
                model: if alone { model } else { Text::default() },
                start: word("ts")?,
                ..Ran::default()
            };
            self.going.insert(word("state")?, ran);
        } else if event.is("adapter_signal") {
            let path = word("path")?;
            let path: &[u8] = path.as_ref();
            if word("signal")?.is("file")
                && path.starts_with(b"workspace/")
                && let Some(ran) = self.going.get_mut(&word("state")?)
            {
                ran.wrote = true;
            }
        } else if event.is("adapter_finished") {
            let node = word("state")?;
            // (Of a run that was cut off, and then done again, only the one that ended is known.)
            let grant = word("grant_id")?;
            if self.going.get(&node).is_some_and(|r| r.grant == grant)
                && let Some(ran) = self.going.remove(&node)
            {
                let (end, status, cause) = (word("ts")?, word("status")?, word("cause")?);
                self.not_done
                    .shift_remove(&(step_of(&node), ran.model.clone()));
                self.ended.insert(
                    node,
                    Ran {
                        end,
                        status,
                        cause,
                        ..ran
                    },
                );
            }
        } else if event.is("host_step_moved") {
            // (One the person picked for a step is no word on the model it had.)
            let (node, model) = (word("node")?, word("from_model")?);
            if !word("act")?.is("picked")
                && let Some(ran) = self.ended.get(&node).filter(|r| r.model == model)
            {
                let ran = ran.clone();
                self.ended.shift_remove(&node);
                let key = (step_of(&node), model);
                self.not_done.insert(key, (word("kind")?, ran));
            }
        } else if event.is("host_result_check") {
            let status = word("status")?;
            if word("check")?.is("review") && (status.is("passed") || status.is("blocked")) {
                self.reviewed.insert(word("node")?, word("model")?);
            }
        } else if event.is("host_race") {
            let (node, winner) = (word("node")?, word("winner")?);
            for t in TRIES {
                let mut attempt = node.clone();
                attempt.push(t);
                if winner.is(&t[1..]) {
                    self.lost.remove(&attempt);
                } else {
                    self.lost.insert(attempt);
                }
            }
        }
        Ok(())
    }
}

// What a step says of a model: its type in the run's plan (None for one that is not of it); the entry, entry point and model;
// how it ended (completed, or the fixed word of why not); whether it changed the project; and its seconds.
type Result = (Option<Text>, Text, Text, Text, Text, bool, Option<f64>);

fn seconds(ran: &Ran) -> PyResult<Option<f64>> {
    let at = |iso: &Text| std::str::from_utf8(iso.as_ref()).map_or(Ok(None), py::instant);
    let took = at(&ran.end)?.zip(at(&ran.start)?).map(|(b, a)| b - a);
    Ok(took.filter(|s| *s >= 0.0))
}

// How long a run's record is, how the run ended (harness.record.events.HostEnded.kind), and what its steps say.
type Told = (u64, Text, Vec<Result>);

fn results(folder: &Path) -> PyResult<Option<Told>> {
    let host = folder.join("host");
    if !host.symlink_metadata().is_ok_and(|m| m.is_dir()) {
        return Ok(None);
    }
    let Some((file, long)) = regular(&folder.join("audit.jsonl")) else {
        return Ok(None);
    };
    // (What a run took over from the one it went back in is that one's work.)
    let from = taken_over(&carried_by(json(&host.join("run.json"))?)?, "audit.jsonl");
    let (mut seen, mut done) = (Seen::default(), None);
    let sound = lines_of(file, from, &EVENTS, |at, row| {
        if at >= long {
            return Ok(());
        }
        if row.get("event").is_some_and(|e| e.is("host_ended")) {
            // (What was still worked on then ended with no word of it.)
            seen.going.clear();
            done = Some((seen.clone(), word(row.get("kind"))?));
            return Ok(());
        }
        seen.add(&row)
    })?;
    let Some((done, kind)) = done.filter(|_| sound) else {
        return Ok(None);
    };
    let mut types: HashMap<Text, Text> = HashMap::new();
    if let Some(wf @ Val::Dict(_)) = json(&host.join("workflow.json"))? {
        for n in each_of(wf.get("nodes"))?.iter() {
            types.insert(word(n.get("id"))?, word(n.get("type"))?);
        }
    }
    let mut out = Vec::new();
    let mut told = |step: &Text, ran: Ran, how: Text| -> PyResult<()> {
        let took = seconds(&ran)?;
        let node = types.get(step).cloned();
        out.push((node, ran.entry, ran.point, ran.model, how, ran.wrote, took));
        Ok(())
    };
    for ((step, _), (why, ran)) in done.not_done {
        told(&step, ran, why)?;
    }
    for (node, ran) in done.ended {
        if done.lost.contains(&node) {
            continue;
        }
        let how = if ran.status.is("completed") {
            ran.status.clone()
        } else {
            ran.cause.clone()
        };
        told(&step_of(&node), ran, how)?;
    }
    for (node, model) in done.reviewed {
        let ran = Ran {
            point: "review".into(),
            model,
            ..Ran::default()
        };
        told(&node, ran, "completed".into())?;
    }
    Ok(Some((long, kind, out)))
}

#[pymodule(name = "model_evidence")]
pub mod part {
    use super::*;

    // Returns: (how long the record of host run ``folder`` is, how the run ended, what each of its steps says of a model), as
    //   far as the run had ended; None for a run that has not, or whose record cannot be read.
    #[pyfunction]
    #[pyo3(name = "results")]
    fn told(py: Python<'_>, folder: PathBuf) -> PyResult<Option<Told>> {
        py.detach(|| super::results(&folder))
    }
}
