// harness/platform/shared/native/src/ui/run_steps.rs
// Purpose: The steps of a run as its page lists them, worked out from its workflow and its record: which the
//   person counts, how each stands and since when, how far the run is, what happened in it, each round
//   and what Haskap's checks said. A page asks every few seconds while a run is watched, so what a
//   workflow is made of (the order of its steps, its routes and teams) is kept for the workflows asked
//   about last, and a record's rows for the runs asked about last: a look reads what was added.
// Used by: harness/ui/host_runs.py, harness/record/jsonl.py (run_steps), ui/run_finish.rs.

use std::collections::{HashMap, HashSet};
use std::path::{Path, PathBuf};
use std::sync::{Arc, Mutex};

use pyo3::exceptions::{PyException, PyMemoryError, PyOSError};
use pyo3::prelude::*;
use pyo3::sync::MutexExt;
use pyo3::types::{PyDict, PyList, PyModule, PyString, PyTuple};

use super::data::{
    Any, Dict, at, cut, dict, dicts, is, is_text, listed, named, or, raw, read, same, some, string,
    text,
};
use super::plan_graph::routes;
use super::races::{self, Tries};
use super::run_events::Events;
use crate::copied::copied;
use crate::py::{self, Text};
use crate::record::kept::Kept;
use crate::record::rows::{self, Taken};

// The workflows, and the runs, whose steps and rows are kept.
const KEPT: usize = 16;
// The nodes of a workflow that are steps of its run, and those the person counts.
const STEPS: [&str; 5] = ["entry", "agent", "extracted", "check", "person"];
const COUNTED: [&str; 4] = ["entry", "agent", "extracted", "person"];

// Returns: How a step stands that ended with ``outcome``.
fn stands(outcome: &Text) -> &'static str {
    let known = [
        ("failed", "failed"),
        ("stopped", "stopped"),
        ("reject", "stopped"),
        ("cannot_verify", "warning"),
    ];
    let found = known.iter().find(|(how, _)| outcome.is(how));
    found.map_or("completed", |(_, state)| state)
}

// A route or a team's member a step runs in: the node that starts it, its name, and whether that node is an
// agent whose team it is.
struct Part {
    node: Text,
    label: Text,
    lead: bool,
}

// What a workflow is made of.
struct Flow {
    // The workflow it was read from (a copy: the caller's may change).
    of: Py<PyAny>,
    // Its nodes, in the order they are first reached from its start, then any left.
    order: Vec<(Text, Py<PyDict>)>,
    // The routes and teams each step runs in, outermost first.
    parts: HashMap<Text, Vec<Part>>,
    // Its attempts at steps two agents try (harness.host.workflow.attempts).
    tries: Py<PyDict>,
}

impl Flow {
    fn read(wf: &Any<'_>) -> PyResult<Flow> {
        let py = wf.py();
        let of = copied(wf)?;
        let data = match of.cast::<PyDict>() {
            Ok(d) => d.clone(),
            Err(_) => PyDict::new(py),
        };
        let workflow = py.import("harness.host.workflow")?;
        let mut parts: HashMap<Text, Vec<Part>> = HashMap::new();
        for r in routes(&data)?.iter() {
            for step in &r.nodes {
                parts.entry(step.clone()).or_default().push(Part {
                    node: r.node.clone(),
                    label: r.label.clone(),
                    lead: r.lead,
                });
            }
        }
        let mut nodes: HashMap<Text, Dict<'_>> = HashMap::new();
        for n in dicts(&data, "nodes")? {
            nodes.insert(named(&n, "id")?, n);
        }
        let mut order = Vec::new();
        for id in workflow.call_method1("in_order", (&data,))?.try_iter()? {
            let id: Text = id?.extract()?;
            if let Some(n) = nodes.get(&id) {
                order.push((id, n.clone().unbind()));
            }
        }
        let tries = workflow.call_method1("attempts", (&data,))?;
        Ok(Flow {
            order,
            parts,
            tries: tries.cast_into::<PyDict>()?.unbind(),
            of: of.unbind(),
        })
    }

    // Returns: The step that ``node`` is an attempt at; ``node`` as text for any other.
    fn step_of<'py>(&self, node: Option<Any<'py>>, py: Python<'py>) -> PyResult<Text> {
        let mut id = match node {
            Some(n) if n.is_truthy()? => string(&n)?,
            _ => Text::default(),
        };
        while let Some(of) = self.tries.bind(py).get_item(&id)? {
            id = of.get_item(0)?.extract()?;
        }
        Ok(id)
    }
}

// The rows read of a run's record, and how far.
#[derive(Default)]
struct Held {
    taken: Taken,
    rows: Vec<Py<PyDict>>,
    // How long their lines are.
    bytes: usize,
}

// The most bytes of records whose rows are kept as Python has them, which take about twice that.
const MOST: usize = 32 << 20;
static HELD: Kept<Held> = Kept::within(KEPT, MOST);

// Returns: The rows of the record of run ``folder`` (harness.record.jsonl.read_steps), none for one that cannot
//   be read (which is counted: data::or). They are the ones kept: nobody changes them.
pub fn run_rows<'py>(py: Python<'py>, folder: &Path, cap: u64) -> PyResult<Vec<Dict<'py>>> {
    let path = folder.join("audit.jsonl");
    let kept = HELD.of(py, &path);
    let mut kept = kept.lock_py_attached(py).unwrap_or_else(|e| e.into_inner());
    // (Whatever ends this early leaves nothing half taken.)
    let mut held = std::mem::take(&mut *kept);
    if let Some((lines, taken)) = rows::past(py, &path, cap, held.taken) {
        let mut sound = true;
        if held.taken.0 != taken.0 {
            held = Held::default();
        }
        for line in &lines {
            match py::loads(PyString::new(py, line).as_any()) {
                Ok(row) => match row.cast_into::<PyDict>() {
                    Ok(row) => held.rows.push(row.unbind()),
                    Err(_) => sound = false,
                },
                // (Too little memory is no fault of the file's.)
                Err(e) if e.is_instance_of::<PyMemoryError>(py) => return Err(e),
                Err(e) if e.is_instance_of::<PyException>(py) => sound = false,
                Err(e) => return Err(e),
            }
            held.bytes += line.len();
        }
        if sound {
            held.taken = taken;
            let rows = held.rows.iter().map(|r| r.bind(py).clone()).collect();
            let bytes = held.bytes;
            *kept = held;
            HELD.weighs(py, &path, bytes);
            return Ok(rows);
        }
    }
    drop(kept);
    HELD.weighs(py, &path, 0);
    let jsonl = py.import("harness.record.jsonl")?;
    match jsonl.call_method1("read_steps", (path,)) {
        Err(e) if e.is_instance_of::<PyOSError>(py) => Ok(Vec::new()),
        read => {
            let rows = read.and_then(|r| r.try_iter()?.collect::<PyResult<Vec<_>>>());
            let rows = or(py, rows, Vec::new())?.into_iter();
            Ok(rows.filter_map(|r| r.cast_into().ok()).collect())
        }
    }
}

// One look at the steps of a run (or of a workflow alone), and what was asked of the catalog for it.
pub struct Look<'py> {
    py: Python<'py>,
    host_runs: Bound<'py, PyModule>,
    flow: Arc<Flow>,
    // The catalog's view of each entry asked about, and whether each of its ways of working calls a model.
    entries: HashMap<Text, Any<'py>>,
    calls: HashMap<(Text, Text), bool>,
}

impl<'py> Look<'py> {
    // Returns: A look at no workflow, for what is asked of a step alone.
    pub fn empty(py: Python<'py>) -> PyResult<Look<'py>> {
        Ok(Look {
            py,
            host_runs: py.import("harness.ui.host_runs")?,
            flow: Arc::new(Flow::read(&PyDict::new(py).into_any())?),
            entries: HashMap::new(),
            calls: HashMap::new(),
        })
    }

    // Returns: What the page shows of entry ``id`` ({"id", "name", "credit"}; None for one with no id).
    fn entry(&mut self, id: &Any<'py>) -> PyResult<Any<'py>> {
        let key = string(id)?;
        if let Some(had) = self.entries.get(&key) {
            return Ok(had.clone());
        }
        let view = self.host_runs.call_method1("_entry_view", (id,))?;
        let entry = view.get_item("entry")?;
        self.entries.insert(key, entry.clone());
        Ok(entry)
    }

    // Returns: The name of the entry that does step ``n``, a host agent's included; "" for a step none does.
    pub fn does(&mut self, n: &Dict<'py>) -> PyResult<Any<'py>> {
        let id = match some(n, "entry")? {
            Some(id) => Some(id),
            None => some(n, "agent")?,
        };
        let Some(id) = id else {
            return Ok(PyString::new(self.py, "").into_any());
        };
        let entry = self.entry(&id)?;
        let name = match entry.cast::<PyDict>() {
            Ok(e) => some(e, "name")?,
            Err(_) => None,
        };
        Ok(name.unwrap_or(id).str()?.into_any())
    }

    // Returns: What agent step ``n`` is called as a team's leader: the person's agent by its name, else its host
    //   agent.
    pub fn leader(&mut self, n: &Dict<'py>) -> PyResult<Any<'py>> {
        if let Some(mine) = some(n, "saved_agent")? {
            let name = py::get(&mine, "name")?;
            if name.is_truthy()? {
                return Ok(name.str()?.into_any());
            }
        }
        self.does(n)
    }

    // Returns: Whether step ``n`` works on a model (host_runs._step_calls).
    fn step_calls(&mut self, n: &Dict<'py>) -> PyResult<bool> {
        if !is(n, "type", "entry")? {
            return Ok(is(n, "type", "agent")? || is(n, "type", "extracted")?);
        }
        let key = (text(n, "entry")?, text(n, "entry_point")?);
        if let Some(had) = self.calls.get(&key) {
            return Ok(*had);
        }
        let calls = self.host_runs.call_method1("_step_calls", (n,))?;
        let calls = calls.is_truthy()?;
        self.calls.insert(key, calls);
        Ok(calls)
    }

    // Returns: The node ``id``.
    fn node(&self, id: &Text) -> Option<Dict<'py>> {
        let found = self.flow.order.iter().find(|(k, _)| k == id)?;
        Some(found.1.bind(self.py).clone())
    }

    // Returns: Its nodes whose type is one of ``types``, in order.
    fn nodes(&self, types: &[&str]) -> PyResult<Vec<(Text, Dict<'py>)>> {
        let mut out = Vec::new();
        for (id, n) in &self.flow.order {
            let n = n.bind(self.py);
            let kind = raw(n, "type")?;
            if types.iter().any(|t| is_text(&kind, t)) {
                out.push((id.clone(), n.clone()));
            }
        }
        Ok(out)
    }

    // Returns: (the name of the innermost route step ``id`` runs in, beside others; what the agent that leads
    //   the team it is on is called): "" for none.
    fn place(&mut self, id: &Text) -> PyResult<(Any<'py>, Any<'py>)> {
        let none = PyString::new(self.py, "").into_any();
        let flow = self.flow.clone();
        let Some(part) = flow.parts.get(id).and_then(|all| all.last()) else {
            return Ok((none.clone(), none));
        };
        // (The innermost it runs in counts: a route a member holds is no team.)
        let lead = match self.node(&part.node).filter(|_| part.lead) {
            Some(n) => self.leader(&n)?,
            None => none,
        };
        Ok(((&part.label).into_pyobject(self.py)?.into_any(), lead))
    }

    // Returns: The routes and teams step ``id`` runs in, outermost first: [{"node", "label", "lead"}].
    fn parts(&mut self, id: &Text) -> PyResult<Bound<'py, PyList>> {
        let out = PyList::empty(self.py);
        let flow = self.flow.clone();
        for part in flow.parts.get(id).into_iter().flatten() {
            let lead = match self.node(&part.node).filter(|_| part.lead) {
                Some(n) => self.leader(&n)?,
                None => PyString::new(self.py, "").into_any(),
            };
            out.append(
                dict!(self.py, {"node" => &part.node, "label" => &part.label, "lead" => lead}),
            )?;
        }
        Ok(out)
    }

    // Returns: The steps the person counts (host_runs.flow_of).
    fn flow(&mut self) -> PyResult<Bound<'py, PyList>> {
        let py = self.py;
        let nodes = self.nodes(&COUNTED)?;
        listed(py, nodes, |(id, n)| {
            let entry = self.does(&n)?;
            let label = match some(&n, "label")? {
                Some(label) => label.str()?.into_any(),
                None if entry.is_truthy()? => entry.clone(),
                None => (&id).into_pyobject(py)?.into_any(),
            };
            let (route, lead) = self.place(&id)?;
            Ok(dict!(py, {
                "id" => &id,
                "type" => named(&n, "type")?,
                "label" => label,
                "entry" => entry,
                "model" => text(&n, "model")?,
                "machine" => text(&n, "machine")?,
                "route" => route,
                "lead" => lead,
            }))
        })
    }

    // Returns: Where among ``rows`` the round under way begins: after the last time the person asked for
    //   changes, which runs the steps again. (Asked inside a route, only that route's do.)
    fn round(&self, rows: &[Dict<'py>]) -> PyResult<usize> {
        for (k, r) in rows.iter().enumerate().rev() {
            if is(r, "event", "host_step")?
                && is(r, "node_type", "person")?
                && is(r, "outcome", "revise")?
                && !self.flow.parts.contains_key(&named(r, "node")?)
            {
                return Ok(k + 1);
            }
        }
        Ok(0)
    }

    // Returns: ``rows`` with those of an attempt at a step said as its step's.
    fn folded(&self, rows: Vec<Dict<'py>>, wf: &Any<'py>) -> PyResult<Vec<Dict<'py>>> {
        if self.flow.tries.bind(self.py).is_empty() {
            return Ok(rows);
        }
        races::folded(&rows, &Tries::of(wf.cast()?)?)
    }

    // Returns: The step the run's status names, where it names one.
    fn waits(&self, folder: &Path) -> PyResult<Text> {
        let status = read(self.py, &folder.join("host").join("status.json"))?;
        let node = match status.filter(|s| s.is_truthy().unwrap_or(false)) {
            Some(s) => Some(py::get(&s, "node")?),
            None => None,
        };
        self.flow.step_of(node, self.py)
    }

    // Returns: Where the run with records ``rows`` is among the steps the person counts (host_runs.progress_of).
    fn progress(&self, folder: &Path, wf: &Any<'py>, rows: &[Dict<'py>]) -> PyResult<Dict<'py>> {
        let ids: Vec<Text> = self
            .nodes(&COUNTED)?
            .into_iter()
            .map(|(id, _)| id)
            .collect();
        let rows = self.folded(rows[self.round(rows)?..].to_vec(), wf)?;
        let (mut began, mut done) = (HashSet::new(), HashSet::new());
        for r in &rows {
            if is(r, "event", "host_step")? {
                done.insert(text(r, "node")?);
            } else if is(r, "event", "adapter_finished")? {
                done.insert(text(r, "state")?);
            } else if is(r, "event", "adapter_started")? {
                began.insert(text(r, "state")?);
            }
        }
        let waits = self.waits(folder)?;
        let waiting = ids.iter().position(|id| *id == waits);
        let n = match waiting.filter(|_| !done.contains(&waits)) {
            Some(k) => k + 1,
            None => {
                let finished = ids.iter().filter(|id| done.contains(*id)).count();
                let working = ids
                    .iter()
                    .any(|id| began.contains(id) && !done.contains(id));
                ids.len()
                    .min(finished + usize::from(working || finished > 0))
            }
        };
        Ok(dict!(self.py, {"n" => n, "of" => ids.len()}))
    }
}

// How a step stands in the round under way, by its records.
#[derive(Default)]
struct Stand<'py> {
    began: Option<Any<'py>>,
    ended: Option<Any<'py>>,
    state: &'static str,
    why: Text,
    moved: Option<Any<'py>>,
}

// What works out the steps of runs for their pages.
#[pyclass(frozen)]
pub struct Steps {
    events: Py<Events>,
    // The most events shown, and the largest record read.
    most: usize,
    cap: u64,
    flows: Mutex<Vec<Arc<Flow>>>,
}

impl Steps {
    // Returns: A look at workflow ``wf`` (as data).
    fn look<'py>(&self, wf: &Any<'py>) -> PyResult<Look<'py>> {
        let py = wf.py();
        let kept: Vec<Arc<Flow>> = {
            let all = self.flows.lock_py_attached(py);
            all.unwrap_or_else(|e| e.into_inner()).clone()
        };
        let mut found = None;
        for flow in kept.iter().rev() {
            if flow.of.bind(py).eq(wf)? {
                found = Some(flow.clone());
                break;
            }
        }
        let flow = match found {
            Some(flow) => flow,
            None => {
                let flow = Arc::new(Flow::read(wf)?);
                let all = self.flows.lock_py_attached(py);
                let mut all = all.unwrap_or_else(|e| e.into_inner());
                all.push(flow.clone());
                let over = all.len().saturating_sub(KEPT);
                let old: Vec<_> = all.drain(..over).collect();
                drop(all);
                drop(old);
                flow
            }
        };
        Ok(Look {
            py,
            host_runs: py.import("harness.ui.host_runs")?,
            flow,
            entries: HashMap::new(),
            calls: HashMap::new(),
        })
    }

    // Returns: What happened in the run with records ``rows``, in words, oldest first (host_runs.events_of).
    //   ``tries``: its attempts, each of which ends as its race says.
    fn told<'py>(
        &self,
        py: Python<'py>,
        rows: &[Dict<'py>],
        tries: &Dict<'py>,
        calls_model: bool,
    ) -> PyResult<Bound<'py, PyList>> {
        let mut out: Vec<Dict<'py>> = Vec::new();
        for r in rows.iter().rev() {
            if out.len() == self.most {
                break;
            }
            if is(r, "event", "host_step")? && tries.contains(raw(r, "node")?)? {
                continue;
            }
            let said = self.events.get().words(r, calls_model)?;
            if said.is_truthy()? {
                out.push(dict!(py, {
                    "at" => text(r, "ts")?,
                    "event" => named(r, "event")?,
                    "text" => said,
                    "node" => node_of(r)?,
                }));
            }
        }
        PyList::new(py, out.into_iter().rev())
    }

    // Returns: Every step of the run as its Workflow lists them (host_runs.stages_of).
    fn stages<'py>(
        &self,
        look: &mut Look<'py>,
        folder: &Path,
        wf: &Any<'py>,
        rows: &[Dict<'py>],
        state: &str,
        outcome: &str,
    ) -> PyResult<Bound<'py, PyList>> {
        let py = look.py;
        let round = look.round(rows)?;
        let races = PyDict::new(py);
        let race_view = py.import("harness.ui.race_view")?;
        if !look.flow.tries.bind(py).is_empty() {
            let model = match read(py, &folder.join("host").join("run.json"))? {
                Some(run) if run.is_truthy()? => py::or(&py::get(&run, "model")?, "")?.str()?,
                _ => PyString::new(py, ""),
            };
            for n in wf.get_item("nodes")?.try_iter()? {
                let n = n?.cast_into::<PyDict>()?;
                if at(&n, "race")?.is_some() {
                    let planned = race_view.call_method1("planned", (&n, &model))?;
                    let stand = dict!(py, {"state" => "planned", "attempts" => planned});
                    races.set_item(named(&n, "id")?, stand)?;
                }
            }
            let now = PyList::new(py, &rows[round..])?;
            let ran = (folder, wf, now, state == "running", &model);
            races.update(
                race_view
                    .call_method1("of_run", ran)?
                    .cast::<PyDict>()?
                    .as_mapping(),
            )?;
        }
        let rows = if look.flow.tries.bind(py).is_empty() {
            rows[round..].to_vec()
        } else {
            let folded = look.folded(rows.to_vec(), wf)?;
            folded[look.round(&folded)?..].to_vec()
        };
        let refusals = py.import("harness.host.refusals")?;
        let on = refusals.call_method1("models_now", (PyList::new(py, &rows)?,))?;
        let mut stand: HashMap<Text, Stand<'py>> = HashMap::new();
        // (While routes' work is brought together, no step is said to work that does not say so.)
        let mut joining = Text::default();
        for r in &rows {
            let event = raw(r, "event")?;
            let event = event.cast::<PyString>().ok().and_then(|e| e.to_str().ok());
            match event.unwrap_or_default() {
                "adapter_started" => {
                    let s = stand.entry(node_of(r)?).or_default();
                    if s.began.is_none() {
                        s.began = Some(text(r, "ts")?.into_pyobject(py)?.into_any());
                    }
                    (s.ended, s.state) = (None, "running");
                }
                event @ ("adapter_finished" | "host_step") => {
                    let finished = event == "adapter_finished";
                    let how = text(r, if finished { "status" } else { "outcome" })?;
                    let s = stand.entry(node_of(r)?).or_default();
                    s.ended = Some(text(r, "ts")?.into_pyobject(py)?.into_any());
                    s.state = stands(&how);
                    if some(r, "detail")?.is_some() {
                        s.why = cut(text(r, "detail")?, 400);
                    }
                    if is(r, "status", "skipped")? {
                        // (By the person, asked about it.)
                        s.state = "skipped";
                    }
                    if !finished && same(&raw(r, "node")?, &joining) {
                        joining = Text::default();
                    }
                }
                "host_step_moved" => {
                    // Its model did not do it: given to another one, or the person is asked
                    // (harness.host.subcycle), which its line says.
                    let moved = self.events.get().words(r, true)?;
                    let asked = is(r, "act", "asked")?;
                    let s = stand.entry(node_of(r)?).or_default();
                    (s.moved, s.ended) = (Some(moved), None);
                    s.state = if asked { "waiting" } else { "running" };
                }
                "host_route" if is(r, "status", "merged")? || is(r, "status", "conflict")? => {
                    joining = named(r, "node")?;
                }
                _ => {}
            }
        }
        let waits = look.waits(folder)?;
        let out = PyList::empty(py);
        let none = PyString::new(py, "").into_any();
        let mut working = false;
        for (id, n) in look.nodes(&STEPS)? {
            let s = stand.remove(&id).unwrap_or_default();
            let race = races.get_item(&id)?;
            let mut now = s.state;
            let raced = |race: &Any<'py>| -> PyResult<bool> {
                Ok(races::step_state(race.cast()?)? == "waiting")
            };
            if state == "waiting" && id == waits {
                now = "waiting";
            } else if now == "running"
                && state == "running"
                && race.as_ref().map_or(Ok(false), raced)?
            {
                // (Both attempts are done and the person picks, or all that is left of them waits.)
                now = "waiting";
            } else if matches!(now, "running" | "waiting") && state != "running" {
                // (Under way when the run left it: said as the run itself is.)
                now = match state {
                    "paused" => "paused",
                    "interrupted" => "interrupted",
                    _ => "stopped",
                };
            } else if now.is_empty() {
                now = match state {
                    "running" | "starting" | "waiting" | "paused" => "planned",
                    _ if outcome == "completed" => "skipped",
                    _ => "not_reached",
                };
            }
            working |= matches!(now, "running" | "waiting");
            let (route, lead) = look.place(&id)?;
            let why = if matches!(now, "failed" | "warning") {
                s.why
            } else {
                Text::default()
            };
            let ended = s.ended.filter(|_| now != "running");
            let model_now = on.cast::<PyDict>()?.get_item(&id)?;
            let one = dict!(py, {
                "id" => &id,
                "type" => named(&n, "type")?,
                "label" => text(&n, "label")?,
                "title" => text(&n, "title")?,
                "entry" => look.does(&n)?,
                "model" => text(&n, "model")?,
                "model_now" => model_now.unwrap_or_else(|| none.clone()),
                "calls_model" => look.step_calls(&n)?,
                "route" => route,
                "lead" => lead,
                "in" => look.parts(&id)?,
                "state" => now,
                "began" => s.began.unwrap_or_else(|| none.clone()),
                "ended" => ended.unwrap_or_else(|| none.clone()),
                "detail" => why,
                "moved" => s.moved.unwrap_or_else(|| none.clone()),
            });
            if let Some(race) = race {
                one.set_item("race", race)?;
            }
            out.append(one)?;
        }
        // (A check says only when it ends, and an entry's sandbox takes a moment to start: while the
        // run goes on and no step says it is working, the next one is.)
        if state == "running" && joining.is("") && !working {
            let mut before = Text::default();
            for one in out.iter() {
                let one = one.cast_into::<PyDict>()?;
                if is(&one, "state", "planned")? {
                    one.set_item("state", "running")?;
                    one.set_item("began", before)?;
                    break;
                }
                before = before.max(named(&one, "ended")?);
            }
        }
        Ok(out)
    }
}

// Returns: The step record ``r`` is about ("" for the run's own).
fn node_of(r: &Dict<'_>) -> PyResult<Text> {
    match some(r, "state")? {
        Some(state) => string(&state),
        None => text(r, "node"),
    }
}

// Returns: The catalog steps of workflow ``wf`` (host_runs._steps_of).
fn catalog_steps<'py>(look: &mut Look<'py>, wf: &Any<'py>) -> PyResult<Bound<'py, PyList>> {
    let py = look.py;
    let nodes = match wf.cast::<PyDict>() {
        Ok(wf) => dicts(wf, "nodes")?,
        Err(_) => Vec::new(),
    };
    let mut steps = Vec::new();
    for n in nodes {
        if (is(&n, "type", "entry")? || is(&n, "type", "extracted")?)
            && let Some(id) = some(&n, "entry")?
        {
            steps.push((n, id));
        }
    }
    listed(py, steps, |(n, id)| {
        let entry = look.entry(&id)?;
        let (mut name, mut credit) = (None, py.None().into_bound(py));
        if let Ok(e) = entry.cast::<PyDict>() {
            (name, credit) = (some(e, "name")?, raw(e, "credit")?);
        }
        let called = id.str()?.into_any();
        Ok(dict!(py, {
            "id" => text(&n, "id")?,
            "label" => text(&n, "label")?,
            "entry" => &called,
            "name" => name.unwrap_or_else(|| called.clone()),
            "credit" => credit,
        }))
    })
}

// Returns: When the person asked for changes, by records ``rows`` (host_runs.rounds_of).
fn asked_again<'py>(py: Python<'py>, rows: &[Dict<'py>]) -> PyResult<Bound<'py, PyList>> {
    let out = PyList::empty(py);
    for r in rows {
        if is(r, "event", "host_step")?
            && is(r, "node_type", "person")?
            && is(r, "outcome", "revise")?
        {
            let note = cut(text(r, "detail")?, 300);
            out.append(dict!(py, {"at" => text(r, "ts")?, "note" => note}))?;
        }
    }
    Ok(out)
}

#[pymethods]
impl Steps {
    #[new]
    fn new(events: Py<Events>, most: usize, cap: u64) -> Self {
        Steps {
            events,
            most,
            cap,
            flows: Mutex::default(),
        }
    }

    // Returns: The rows of the record of run ``folder`` (run_rows), which nobody changes.
    fn rows<'py>(&self, py: Python<'py>, folder: PathBuf) -> PyResult<Vec<Dict<'py>>> {
        run_rows(py, &folder, self.cap)
    }

    fn flow_of<'py>(&self, wf: &Any<'py>) -> PyResult<Bound<'py, PyList>> {
        self.look(wf)?.flow()
    }

    fn steps_of<'py>(&self, wf: &Any<'py>) -> PyResult<Bound<'py, PyList>> {
        catalog_steps(&mut Look::empty(wf.py())?, wf)
    }

    fn does<'py>(&self, n: &Dict<'py>) -> PyResult<Any<'py>> {
        Look::empty(n.py())?.does(n)
    }

    fn leader<'py>(&self, n: &Dict<'py>) -> PyResult<Any<'py>> {
        Look::empty(n.py())?.leader(n)
    }

    #[pyo3(signature = (folder, wf, state, outcome=""))]
    fn stages_of<'py>(
        &self,
        folder: PathBuf,
        wf: &Any<'py>,
        state: &str,
        outcome: &str,
    ) -> PyResult<Bound<'py, PyList>> {
        let rows = run_rows(wf.py(), &folder, self.cap)?;
        self.stages(&mut self.look(wf)?, &folder, wf, &rows, state, outcome)
    }

    fn progress_of<'py>(&self, folder: PathBuf, wf: &Any<'py>) -> PyResult<Dict<'py>> {
        let rows = run_rows(wf.py(), &folder, self.cap)?;
        self.look(wf)?.progress(&folder, wf, &rows)
    }

    fn events_of<'py>(
        &self,
        py: Python<'py>,
        folder: PathBuf,
        calls_model: bool,
    ) -> PyResult<Bound<'py, PyList>> {
        let wf = read(py, &folder.join("host").join("workflow.json"))?;
        let look = self.look(&wf.unwrap_or_else(|| PyDict::new(py).into_any()))?;
        let rows = run_rows(py, &folder, self.cap)?;
        self.told(py, &rows, look.flow.tries.bind(py), calls_model)
    }

    fn rounds_of<'py>(&self, py: Python<'py>, folder: PathBuf) -> PyResult<Bound<'py, PyList>> {
        asked_again(py, &run_rows(py, &folder, self.cap)?)
    }

    fn result_checks_of<'py>(
        &self,
        py: Python<'py>,
        folder: PathBuf,
    ) -> PyResult<Bound<'py, PyList>> {
        self.checks(py, &run_rows(py, &folder, self.cap)?)
    }

    // Returns: All of the above for the page of run ``folder``, whose workflow is ``wf``, now in ``state``: {"events",
    //   "rounds", "checks", "steps", "flow", "progress", "stages"}.
    fn page<'py>(
        &self,
        folder: PathBuf,
        wf: &Any<'py>,
        state: &str,
        outcome: &str,
        calls_model: bool,
    ) -> PyResult<Dict<'py>> {
        let py = wf.py();
        let rows = run_rows(py, &folder, self.cap)?;
        // (A damaged file takes only its own part: with a workflow that is none, what is said without one.)
        let mut look = match or(py, self.look(wf).map(Some), None)? {
            Some(look) => look,
            None => Look::empty(py)?,
        };
        let tries = look.flow.tries.bind(py).clone();
        let none = || PyList::empty(py);
        let steps = catalog_steps(&mut look, wf);
        let flow = look.flow();
        let progress = look.progress(&folder, wf, &rows);
        let stages = self.stages(&mut look, &folder, wf, &rows, state, outcome);
        Ok(dict!(py, {
            "events" => or(py, self.told(py, &rows, &tries, calls_model), none())?,
            "rounds" => or(py, asked_again(py, &rows), none())?,
            "checks" => or(py, self.checks(py, &rows), none())?,
            "steps" => or(py, steps, none())?,
            "flow" => or(py, flow, none())?,
            "progress" => or(py, progress, dict!(py, {"n" => 0, "of" => 0}))?,
            "stages" => or(py, stages, none())?,
        }))
    }
}

impl Steps {
    // Returns: The latest of each general check at each check step, in the order they first ran.
    fn checks<'py>(&self, py: Python<'py>, rows: &[Dict<'py>]) -> PyResult<Bound<'py, PyList>> {
        let latest = PyDict::new(py);
        for r in rows {
            if is(r, "event", "host_result_check")? {
                let key = PyTuple::new(py, [text(r, "node")?, text(r, "check")?])?;
                latest.set_item(key, self.events.get().check(r)?)?;
            }
        }
        Ok(latest.values())
    }
}

// Returns: The rows of the record of run ``folder`` (run_rows), which nobody changes.
#[pyfunction]
fn rows_of<'py>(py: Python<'py>, folder: PathBuf, cap: u64) -> PyResult<Vec<Dict<'py>>> {
    run_rows(py, &folder, cap)
}

// What harness/ui/host_runs.py and harness/record/jsonl.py call.
#[pymodule(name = "run_steps")]
pub mod part {
    #[pymodule_export]
    use super::super::run_events::Events;
    #[pymodule_export]
    use super::Steps;
    #[pymodule_export]
    use super::rows_of;
}
