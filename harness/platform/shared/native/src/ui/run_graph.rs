// harness/platform/shared/native/src/ui/run_graph.rs
// Purpose: The live graph of a run: its workflow drawn as its plan was, each step in the state its records give it, with
//   what it is doing now and what it has made, where two agents try a step what came of each, what Haskap did between
//   the steps, and what the person can do on the line into each. A page asks for it every few seconds while it is open.
// Used by: lib.rs (harness/ui/host_runs.py run_graph, whose GRAPH_WORDS are the sentences; harness/ui/go_back.py).

use std::collections::{HashMap, HashSet};
use std::path::{Path, PathBuf};

use pyo3::exceptions::PyException;
use pyo3::prelude::*;
use pyo3::types::{PyDict, PyList, PySet};

use super::data::{
    Any, Dict, dict, dicts, int, is, is_text, items, named, raw, some, string, text,
};
use super::races::{Races, Tries, folded, step_state};
use super::step_details::{self, Details};
use super::words::{Sentences, say};
use crate::data::{call, dict_at};
use crate::haskap_agents::say::format;
use crate::host::estimate::rounded;
use crate::host::step_time::epoch;
use crate::host::workflow::in_order;
use crate::py::{Text, joined};
use crate::val::Val;

const STEERING: &str = "harness.entries.steering";
const DRIVING: &str = "harness.host.live_driving";
// The states a run may be steered in, and those it can be gone back to a step of (harness.ui.go_back.STILL).
const GOES_ON: [&str; 3] = ["running", "paused", "waiting"];
// The steps a note, a stop or a new step can be put before.
const STEPS: [&str; 3] = ["entry", "agent", "extracted"];
// The ends of a route's own work, after which it is said to be done.
const ROUTE_ENDS: [&str; 7] = [
    "completed",
    "merged",
    "conflict",
    "tests_passed",
    "tests_failed",
    "tests_mended",
    "tests_left",
];

// Returns: What a step of a run is called when it has run, by how it ended ("" for an end that is not known).
fn ended(outcome: &Text) -> &'static str {
    match outcome.plain().unwrap_or_default() {
        "completed" | "passed" | "accept" | "revise" => "completed",
        "failed" | "reject" => "failed",
        "stopped" => "stopped",
        "cannot_verify" => "warning",
        _ => "",
    }
}

// Returns: Whether ``value`` is one of ``all``.
fn is_any(value: &Any<'_>, all: &[&str]) -> bool {
    all.iter().any(|one| is_text(value, one))
}

// Returns: Whether ``d`` has a value under ``key`` that Python takes for true.
fn has(d: &Dict<'_>, key: &str) -> PyResult<bool> {
    Ok(some(d, key)?.is_some())
}

// Returns: ``float(d.get(key) or 0)``.
fn number(d: &Dict<'_>, key: &str) -> PyResult<f64> {
    let float = d.py().get_type::<pyo3::types::PyFloat>();
    some(d, key)?.map_or(Ok(0.0), |v| float.call1((v,))?.extract())
}

// Returns: What ``made`` is, ``other`` where it could not be made: a file of the run that an agent or a bad disk left
//   another than Haskap writes takes its own part from the graph, never the graph.
// Errors: what is no Exception (a program being stopped).
fn or<T>(py: Python<'_>, made: PyResult<T>, other: T) -> PyResult<T> {
    match made {
        Err(why) if why.is_instance_of::<PyException>(py) => {
            call(py, "harness.ui.host_runs", "left_out", (why,))?;
            Ok(other)
        }
        made => made,
    }
}

// Returns: {step: how many times it finished} in a run with records ``rows``.
fn times<'py>(rows: &[Dict<'py>]) -> PyResult<HashMap<Text, usize>> {
    let mut all: HashMap<Text, Bound<'py, PySet>> = HashMap::new();
    for (k, r) in rows.iter().enumerate() {
        if is(r, "event", "host_step")? {
            let of = match all.entry(named(r, "node")?) {
                std::collections::hash_map::Entry::Occupied(had) => had.into_mut(),
                std::collections::hash_map::Entry::Vacant(new) => new.insert(PySet::empty(r.py())?),
            };
            match some(r, "visit")? {
                Some(visit) => or(r.py(), of.add(visit), ())?,
                None => of.add(format!("row {k}"))?,
            }
        }
    }
    Ok(all
        .into_iter()
        .map(|(step, seen)| (step, seen.len()))
        .collect())
}

// Returns: {(routes node, route): its state on the graph} from a run's records ``rows``: what was last said of each. One
//   under way when the run stopped (``on``: whether it is at work) is left to what its steps say.
fn route_states<'py>(py: Python<'py>, rows: &[Dict<'py>], on: bool) -> PyResult<Dict<'py>> {
    let out = PyDict::new(py);
    for r in rows {
        if !is(r, "event", "host_route")? {
            continue;
        }
        let status = raw(r, "status")?;
        let state = match () {
            _ if is_any(&status, &["started", "waiting", "share"]) && on => "working",
            _ if is_any(&status, &ROUTE_ENDS) => "completed",
            _ if is_text(&status, "failed") => "failed",
            _ if is_text(&status, "stopped") => "stopped",
            _ => "",
        };
        let key = (named(r, "node")?, named(r, "route")?);
        if !state.is_empty() {
            out.set_item(key, state)?;
        } else if out.contains(&key)? {
            out.del_item(key)?;
        }
    }
    Ok(out)
}

// Returns: The steps of a run that finished, with each time they did: {step: [visit]}, from its records ``rows``; {} while
//   the run, now in ``state``, is at work. An attempt at a step two agents try is no step of its own.
fn offered<'py>(
    py: Python<'py>,
    rows: &[Dict<'py>],
    is_still: bool,
    tries: &Tries,
) -> PyResult<Dict<'py>> {
    let out = PyDict::new(py);
    if !is_still {
        return Ok(out);
    }
    for r in rows {
        if !is(r, "event", "host_step")? || is(r, "node_type", "end")? {
            continue;
        }
        let node = raw(r, "node")?;
        if node.extract::<Text>().is_ok_and(|id| tries.has(&id)) {
            continue;
        }
        let (node, visit) = (string(&node)?, int(r, "visit", 0)?);
        let seen: Bound<'py, PyList> = match out.get_item(&node)? {
            Some(seen) => seen.cast_into()?,
            None => {
                let seen = PyList::empty(py);
                out.set_item(node, &seen)?;
                seen
            }
        };
        if !seen.contains(&visit)? {
            seen.append(visit)?;
        }
    }
    Ok(out)
}

// What a run's graph is drawn from, each read once.
#[derive(FromPyObject)]
#[pyo3(from_item_all)]
struct Run<'py> {
    folder: PathBuf,
    root: Any<'py>,
    wf: Dict<'py>,
    rows: Vec<Dict<'py>>,
    // harness.entries.signals.now of it, what it is now (harness.ui.host_runs._describe), and its settings.
    live: Dict<'py>,
    now: Dict<'py>,
    settings: Dict<'py>,
    // Its deliverables by step, whether this window has a process for it, the conversation that started it.
    groups: Vec<Dict<'py>>,
    busy: bool,
    conversation: Text,
    // The states a run can be gone back in (harness.ui.go_back.STILL).
    still: Vec<Text>,
}

// What stands at a run's steps.
struct Stand<'py> {
    states: Dict<'py>,
    races: Dict<'py>,
    // What was sent back, and the steps to be done again and not begun again yet.
    back: Vec<Dict<'py>>,
    again: HashSet<Text>,
    // {step: why it waits}.
    held: Dict<'py>,
}

#[pyclass(frozen)]
struct Graph {
    words: Py<Sentences>,
    races: Py<Races>,
    details: Py<Details>,
}

impl Graph {
    // Returns: One "What it is doing now" line ``x`` (harness.entries.signals.now), as the details panel shows it. Model
    //   requests in a row to the same model are one line ("Asking gpt-6-luna · 3 requests · 1,200 tokens in, 300 out").
    fn doing<'py>(&self, x: &Dict<'py>) -> PyResult<Any<'py>> {
        let (py, all) = (x.py(), self.words.get());
        if !x.contains("model")? {
            return x.as_any().get_item("text");
        }
        let model = match some(x, "model")? {
            Some(model) => model,
            None => say!(all, py, "the_model")?,
        };
        let n = x.as_any().get_item("n")?;
        let values = dict!(py, {"model" => model});
        let mut out = all.count(&n, "asking_one", "asking", Some(&values))?;
        let (given, got) = (x.as_any().get_item("tin")?, x.as_any().get_item("tout")?);
        if given.is_truthy()? || got.is_truthy()? {
            let (given, got) = (format(&given, ",")?, format(&got, ",")?);
            out = say!(
                all,
                py,
                "tokens",
                doing = out,
                tokens_in = given,
                tokens_out = got
            )?;
        }
        if x.as_any().get_item("refused")?.is_truthy()? {
            out = say!(all, py, "last_refused", doing = out)?;
        }
        Ok(out)
    }

    // Returns: {step: why it waits, in words} of the steps that would work now but for the room other steps have on their
    //   machine, or for what another route leaves of the allowance: the next step of each route last said to wait.
    fn held<'py>(&self, run: &Run<'py>, states: &Dict<'py>) -> PyResult<Dict<'py>> {
        let py = states.py();
        let out = PyDict::new(py);
        let routes = call(py, "harness.ui.plan_graph", "routes_of", (&run.wf,))?;
        let routes: Vec<Dict<'py>> = routes.extract()?;
        if routes.is_empty() {
            return Ok(out);
        }
        let order = in_order(&run.wf.extract::<Val>()?)?;
        for route in routes {
            let mine: HashSet<Text> = raw(&route, "nodes")?
                .extract::<Vec<Text>>()?
                .into_iter()
                .collect();
            let (node, id) = (raw(&route, "node")?, raw(&route, "route")?);
            let mut last: Option<&Dict<'py>> = None;
            for r in &run.rows {
                if is(r, "event", "host_route")? {
                    if raw(r, "node")?.eq(&node)? && raw(r, "route")?.eq(&id)? {
                        last = Some(r);
                    }
                } else if is(r, "event", "adapter_started")?
                    && raw(r, "state")?
                        .extract::<Text>()
                        .is_ok_and(|s| mine.contains(&s))
                {
                    last = None;
                }
            }
            // (One that stopped in the middle of a step for more of the allowance is still at that step.)
            let Some(last) = last else { continue };
            if !is_any(&raw(last, "status")?, &["waiting", "share"]) {
                continue;
            }
            let (mut works, mut ahead) = (false, None);
            for step in &order {
                if !mine.contains(step) {
                    continue;
                }
                let state = states.get_item(step)?;
                works |= state
                    .as_ref()
                    .is_some_and(|s| is_any(s, &["working", "waiting"]));
                if ahead.is_none() && state.is_none_or(|s| is_text(&s, "planned")) {
                    ahead = Some(step);
                }
            }
            if let Some(ahead) = ahead.filter(|_| !works) {
                out.set_item(
                    ahead,
                    call(py, "harness.ui.host_runs", "event_words", (last,))?,
                )?;
            }
        }
        Ok(out)
    }

    // Returns: The state each step, attempt and route of ``run`` is in, from its records and its live signals.
    fn stand<'py>(&self, run: &Run<'py>, on: bool, model: &Text) -> PyResult<Stand<'py>> {
        let (py, states) = (run.wf.py(), PyDict::new(run.wf.py()));
        let tries = Tries::of(&run.wf)?;
        let rows = folded(&run.rows, &tries)?;
        type Back<'py> = (Vec<Dict<'py>>, HashSet<Text>);
        let sent = call(py, "harness.ui.plan_graph", "sent_back", (&run.wf, rows));
        let sent: PyResult<Back<'py>> = sent.and_then(|sent| sent.extract());
        let (back, mut again) = or(py, sent, Back::default())?;
        let too: Vec<Text> = tries
            .ids()
            .filter(|a| again.contains(tries.step_of(a)))
            .cloned()
            .collect();
        again.extend(too);
        // (What is done again and has not begun again yet stands ahead, not finished.)
        for r in &run.rows {
            let node = named(r, "node")?;
            if is(r, "event", "host_step")? && !again.contains(&node) {
                let state = ended(&named(r, "outcome")?);
                states.set_item(node, if state.is_empty() { "completed" } else { state })?;
            }
        }
        for (node, s) in dict_at(&run.live, "steps")? {
            let node = string(&node)?;
            if again.contains(&node) {
                continue;
            }
            let state = s.get_item("state")?;
            match ended(&string(&state)?) {
                _ if is_text(&state, "working") => states.set_item(node, "working")?,
                "" => states.set_item(node, state)?,
                known => states.set_item(node, known)?,
            }
        }
        let skips = |step: &Text| {
            PyResult::Ok(
                states
                    .get_item(step)?
                    .is_some_and(|s| is_text(&s, "skipped")),
            )
        };
        for r in &run.rows {
            if is(r, "event", "host_step")? && is(r, "status", "skipped")? {
                let node = named(r, "node")?;
                if !again.contains(&node) {
                    states.set_item(node, "skipped")?;
                }
            } else if is(r, "event", "adapter_started")? {
                let step = named(r, "state")?;
                if skips(&step)? {
                    states.set_item(step, "working")?;
                }
            }
        }
        let status = dict_at(&run.now, "status")?;
        if is(&status, "status", "waiting")? && has(&status, "node")? {
            states.set_item(named(&status, "node")?, "waiting")?;
        }
        if states.is_empty() {
            states.set_item(text(&run.wf, "start")?, "planned")?;
        }
        // (A step two agents try is at work while they are, and until one is picked.)
        let races = self.races.get();
        let races = races.of(&run.folder, &run.wf, &run.rows, on, model);
        let races = or(py, races, PyDict::new(py))?;
        for step in &again {
            if races.contains(step)? {
                races.del_item(step)?;
            }
        }
        for (step, race) in &races {
            let had = states.get_item(&step)?;
            if had.as_ref().is_some_and(|s| is_text(s, "waiting")) {
                continue;
            }
            match step_state(race.cast::<PyDict>()?)? {
                "" => states.set_item(
                    step,
                    had.map_or_else(|| "".into_pyobject(py).map(Bound::into_any), Ok)?,
                )?,
                state => states.set_item(step, state)?,
            }
        }
        for race in races.values() {
            for a in dicts(race.cast::<PyDict>()?, "attempts")? {
                states.set_item(raw(&a, "node")?, raw(&a, "state")?)?;
            }
        }
        // (A route's work is merged, or its conflict settled, before its routes node has ended.)
        for r in run.rows.iter().filter(|_| on) {
            if is(r, "event", "host_route")? && is_any(&raw(r, "status")?, &["merged", "conflict"])
            {
                let node = named(r, "node")?;
                if !again.contains(&node) && !states.contains(&node)? {
                    states.set_item(node, "working")?;
                }
            }
        }
        let held = if on {
            or(py, self.held(run, &states), PyDict::new(py))?
        } else {
            PyDict::new(py)
        };
        for step in held.keys() {
            states.set_item(step, "queued")?;
        }
        Ok(Stand {
            states,
            races,
            back,
            again,
            held,
        })
    }

    // Says on each card of ``nodes`` what its step is doing now, what it has made so far and how many times it ran.
    fn follow<'py>(
        &self,
        run: &Run<'py>,
        nodes: &[Dict<'py>],
        held: &Dict<'py>,
        made: &Dict<'py>,
    ) -> PyResult<()> {
        let (py, all) = (held.py(), self.words.get());
        let (live, recent) = (dict_at(&run.live, "steps")?, dict_at(&run.live, "doing")?);
        let times = times(&run.rows)?;
        let say = |n: &Dict<'py>| -> PyResult<()> {
            let id = step_of(n)?;
            let step = dict_at(&live, &id)?;
            let own = dicts(n, "own")?;
            let states = dict_at(&step, "own")?;
            for x in &own {
                if let Some(state) = states.get_item(raw(x, "id")?)? {
                    x.set_item("state", state)?;
                }
            }
            // (Where routes come together: the agent that settles a conflict is that step's.)
            let mut doing: Vec<Any<'py>> = Vec::new();
            for key in [id.clone(), joined(&[&id, &"-merge"])] {
                if doing.is_empty()
                    && let Some(lines) = some(&recent, key)?
                {
                    doing = lines.try_iter()?.collect::<PyResult<_>>()?;
                }
            }
            let mut lines = Vec::with_capacity(doing.len());
            for x in doing {
                lines.push(self.doing(&x.cast_into()?)?);
            }
            let state = raw(n, "state")?;
            if !lines.is_empty() && !is_any(&state, &["completed", "planned", "skipped"]) {
                let mut detail = string(&say!(all, py, "doing_now")?)?;
                for line in &lines {
                    detail.push("\n");
                    detail.push(string(line)?);
                }
                n.set_item("detail", detail)?;
            }
            if is_text(&state, "queued") {
                let why = held.get_item(&id)?;
                n.set_item(
                    "detail",
                    why.map_or_else(|| "".into_pyobject(py).map(Bound::into_any), Ok)?,
                )?;
            }
            let works = is_text(&state, "working");
            if works {
                let current = raw(&step, "current")?;
                let mut now = None;
                for x in &own {
                    if raw(x, "id")?.eq(&current)? {
                        now = some(x, "label")?;
                        break;
                    }
                }
                match now.or_else(|| lines.pop()) {
                    Some(now) => n.set_item("now", now)?,
                    None => n.set_item("now", "")?,
                }
            }
            let round = match has(n, "attempt")? {
                true => 0,
                false => {
                    let again = works || is_text(&state, "waiting");
                    times.get(&id).copied().unwrap_or(0) + usize::from(again)
                }
            };
            n.set_item("round", round)?;
            let Some(d) = some(made, &id)? else {
                return Ok(());
            };
            let d: Dict<'py> = d.cast_into()?;
            let done = items(&d, "items")?;
            let Some(last) = done.last() else {
                return Ok(());
            };
            let result = if has(&d, "set")? {
                let kind = raw(&d, "kind_name")?.call_method0("lower")?;
                say!(all, py, "so_far", n = done.len(), kind = kind)?
            } else {
                let last = string(&last.get_item("name")?)?;
                let said = joined(&[&named(&d, "name")?, &": ", &last]);
                said.into_pyobject(py)?.into_any()
            };
            n.set_item("result", result)
        };
        nodes.iter().try_for_each(|n| or(py, say(n), ()))
    }

    // Returns: What Haskap said and did as it drove the run in ``folder``, each with when.
    fn drove<'py>(py: Python<'py>, folder: &Path) -> PyResult<Vec<(f64, Dict<'py>)>> {
        let asked = PyDict::new(py);
        for p in call(py, "harness.ui.run_changes", "proposals_shown", (folder,))?.try_iter()? {
            let p: Dict<'py> = p?.cast_into()?;
            asked.set_item(raw(&p, "id")?, p)?;
        }
        let mut out = Vec::new();
        for r in call(py, DRIVING, "rows", (folder,))?.try_iter()? {
            let r: Dict<'py> = r?.cast_into()?;
            let card = joined(&[&"wf:", &text(&r, "at")?]);
            if is(&r, "kind", "note")? {
                // (To the step it looked at while that worked, else to the one after it.)
                let side = if raw(&r, "to")?.eq(raw(&r, "at")?)? {
                    "before"
                } else {
                    "after"
                };
                let line = dict!(py, {"kind" => "note", side => card, "text" => text(&r, "note")?});
                out.push((number(&r, "ts")?, line));
            } else if is(&r, "kind", "plan")? || is(&r, "kind", "stop")? {
                let Some(p) = asked.get_item(raw(&r, "id")?)? else {
                    continue;
                };
                let p: Dict<'py> = p.cast_into()?;
                let kind = match () {
                    _ if is(&p, "status", "approved")? => raw(&r, "kind")?,
                    _ if is(&p, "status", "open")? => "hold".into_pyobject(py)?.into_any(),
                    _ => continue,
                };
                let line = dict!(py, {"kind" => kind, "after" => card, "text" => text(&p, "why")?});
                out.push((number(&r, "ts")?, line));
            }
        }
        Ok(out)
    }

    // Returns: The notes of the person's that are on their way in the run in ``folder`` or given, each with when.
    fn yours<'py>(py: Python<'py>, folder: &Path) -> PyResult<Vec<(f64, Dict<'py>)>> {
        let mut out = Vec::new();
        let steering = py.import(STEERING)?;
        for place in ["PENDING", "TAKEN", "DELIVERED"] {
            let notes = call(py, STEERING, "notes", (folder, steering.getattr(place)?))?;
            for n in notes.try_iter()? {
                let n: Dict<'py> = n?.cast_into()?;
                if is(&n, "by", "person")? && has(&n, "step")? {
                    let card = joined(&[&"wf:", &named(&n, "step")?]);
                    let line = dict!(py, {"kind" => "yours", "before" => card, "text" => text(&n, "text")?});
                    out.push((epoch(&named(&n, "posted")?)?.unwrap_or(0.0), line));
                }
            }
        }
        Ok(out)
    }

    // Returns: What Haskap did between the steps of run ``run`` (now in ``state``), from its own records, the oldest first,
    //   for the graph's lines: [{"kind" (note: it passed one on | yours: a note of the person's is on its way or given |
    //   plan: it changed the plan | stop: it stopped the run | hold: it waits for the person | back: work was sent back |
    //   now: it looks at it), "after" or "before" (the card the line leaves or leads to), "text" (the note, or why)}].
    //   ``holds`` are the steps the person stopped the run before.
    fn did<'py>(
        &self,
        run: &Run<'py>,
        back: &[Dict<'py>],
        state: &Text,
        holds: &Dict<'py>,
    ) -> PyResult<Bound<'py, PyList>> {
        let (py, folder) = (holds.py(), run.folder.as_path());
        let mut out = or(py, Self::drove(py, folder), Vec::new())?;
        out.extend(or(py, Self::yours(py, folder), Vec::new())?);
        out.sort_by(|a, b| a.0.total_cmp(&b.0));
        let did = PyList::new(py, out.into_iter().map(|(_, line)| line))?;
        // (Sent back: the latest of each, once.)
        for (i, b) in back.iter().enumerate() {
            let later = back[i + 1..]
                .iter()
                .map(|l| l.eq(b))
                .collect::<PyResult<Vec<bool>>>()?;
            if !later.contains(&true) {
                let (from, to) = (named(b, "from")?, named(b, "to")?);
                let (after, to) = (joined(&[&"wf:", &from]), joined(&[&"wf:", &to]));
                did.append(
                    dict!(py, {"kind" => "back", "after" => after, "to" => to, "text" => ""}),
                )?;
            }
        }
        if GOES_ON.iter().any(|s| state.is(s)) {
            for (step, h) in holds {
                let (card, why) = (
                    joined(&[&"wf:", &string(&step)?]),
                    text(h.cast::<PyDict>()?, "why")?,
                );
                did.append(dict!(py, {"kind" => "hold", "before" => card, "text" => why}))?;
            }
        }
        if state.is("running") {
            let looks = call(py, DRIVING, "looks", (folder,)).and_then(|l| l.extract());
            let looks: Vec<Any<'py>> = or(py, looks, Vec::new())?;
            for at in looks {
                if at.is_truthy()? {
                    let card = joined(&[&"wf:", &string(&at)?]);
                    did.append(dict!(py, {"kind" => "now", "after" => card, "text" => ""}))?;
                }
            }
        }
        Ok(did)
    }

    // Says on each card of ``nodes`` what the person can do on the line into it ("can"): "note" (leave it one, where one
    //   reaches it on its connection), "hold" (stop before it) while it has not started; "held", that it is held now; and
    //   "add", that a step can be put in after it.
    fn ways<'py>(
        &self,
        run: &Run<'py>,
        nodes: &[Dict<'py>],
        state: &Text,
        holds: &Dict<'py>,
    ) -> PyResult<()> {
        let py = holds.py();
        if !GOES_ON.iter().any(|s| state.is(s)) {
            return Ok(());
        }
        let mut steps = HashMap::new();
        for n in dicts(&run.wf, "nodes")? {
            if is_any(&raw(&n, "type")?, &STEPS) {
                steps.insert(named(&n, "id")?, n);
            }
        }
        // (Whether a note reaches entry ``who`` on connection ``route``: asked once, several steps may be the same.)
        let mut reached: HashMap<(Text, Text), bool> = HashMap::new();
        for n in nodes {
            let id = step_of(n)?;
            let Some(step) = steps.get(&id) else { continue };
            if has(n, "attempt")? {
                continue;
            }
            let stand = raw(n, "state")?;
            let ahead = is_any(&stand, &["planned", "queued"]);
            let can = PyList::empty(py);
            if ahead {
                let mut who = text(step, "entry")?;
                if who.is_empty() {
                    who = text(step, "agent")?;
                }
                let mut model = text(&dict_at(&dict_at(n, "details")?, "model")?, "ref")?;
                for of in [step, &run.settings] {
                    if model.is_empty() {
                        model = text(of, "model")?;
                    }
                }
                let route = model
                    .cut_at(b'/')
                    .map_or_else(|| model.clone(), |(route, _)| route);
                let key = (who, route);
                let reaches = match reached.get(&key) {
                    Some(had) => *had,
                    None => {
                        let e = call(py, "harness.entries.registry", "get", (&key.0,))?;
                        let reaches = if e.is_none() {
                            true
                        } else {
                            let on =
                                call(py, "harness.entries.support", "connection_of", (&key.1,))?;
                            let of = (e.getattr("manifest")?, on);
                            let way =
                                call(py, "harness.entries.injection", "running_delivery", of)?;
                            way.get_item(0)?.is_truthy()?
                        };
                        reached.insert(key, reaches);
                        reaches
                    }
                };
                if reaches {
                    can.append("note")?;
                }
                if state.is("running") {
                    can.append("hold")?;
                }
            }
            if !is_any(&stand, &["failed", "skipped"]) {
                can.append("add")?;
            }
            n.set_item("can", can)?;
            if holds.contains(&id)? {
                n.set_item("held", true)?;
            }
        }
        Ok(())
    }

    // Returns: What state ``state`` of a run is called.
    fn called<'py>(&self, py: Python<'py>, state: &Text) -> PyResult<Any<'py>> {
        let known = ["running", "waiting", "paused", "ended", "stopped"];
        match known.iter().find(|k| state.is(k)) {
            Some(known) => self.words.get().say(py, &format!("run_{known}"), None),
            None => state.into_pyobject(py)?.call_method0("title"),
        }
    }
}

// Returns: The step card ``n`` is of.
fn step_of(n: &Dict<'_>) -> PyResult<Text> {
    let id = named(n, "id")?;
    let id: &[u8] = id.as_ref();
    Ok(Text::part(&id[crate::chars::at(id, 3)..]))
}

// Returns: ``value`` with each of its texts as the id of a card.
fn carded<'py>(b: &Dict<'py>) -> PyResult<Dict<'py>> {
    let out = PyDict::new(b.py());
    for (k, x) in b {
        out.set_item(k, joined(&[&"wf:", &string(&x)?]))?;
    }
    Ok(out)
}

// Says on the card of each step two agents try that it took from the first attempt's start to the end of the race.
fn race_times<'py>(rows: &[Dict<'py>], nodes: &[Dict<'py>], races: &Dict<'py>) -> PyResult<()> {
    for (step, race) in races {
        let (step, race) = (string(&step)?, race.cast_into::<PyDict>()?);
        let mut attempts = HashSet::new();
        for a in dicts(&race, "attempts")? {
            attempts.insert(named(&a, "node")?);
        }
        let (mut began, mut end, mut card) = (None, Text::default(), None);
        for n in nodes {
            let id = step_of(n)?;
            let start = text(n, "start")?;
            if attempts.contains(&id) && !start.is_empty() {
                began = Some(began.map_or(start.clone(), |b: Text| b.min(start)));
            }
            if card.is_none() && id == step && named(n, "id")?.starts_with("wf:") {
                card = Some(n);
            }
        }
        if is(&race, "state", "decided")? {
            for r in rows {
                if is(r, "event", "host_step")? && super::data::same(&raw(r, "node")?, &step) {
                    end = end.max(text(r, "ts")?);
                }
            }
        }
        let Some(card) = card else { continue };
        if card.contains("details")? {
            card.del_item("details")?;
        }
        let began = began.unwrap_or_default();
        let took = match (epoch(&began)?, epoch(&end)?) {
            (Some(a), Some(b)) => Some(rounded(b - a, 1)),
            _ => None,
        };
        card.set_item("start", began)?;
        card.set_item("end", end)?;
        card.set_item("elapsed_s", took)?;
    }
    Ok(())
}

#[pymethods]
impl Graph {
    #[new]
    fn new(words: Py<Sentences>, races: Py<Races>, details: Py<Details>) -> Self {
        Graph {
            words,
            races,
            details,
        }
    }

    // Returns: The graph of run ``run`` as it is now (GET /api/entry-runs/<id>/graph).
    fn of_run<'py>(&self, run: Run<'py>) -> PyResult<Dict<'py>> {
        let py = run.wf.py();
        let on = is(&run.now, "state", "running")?;
        let (state, model) = (text(&run.now, "state")?, raw(&run.now, "model")?);
        let model = if model.is_none() {
            Text::default()
        } else {
            string(&model)?
        };
        let stand = self.stand(&run, on, &model)?;
        let Stand {
            states,
            races,
            back,
            again,
            held,
        } = &stand;
        let mut rows = Vec::with_capacity(run.rows.len());
        for r in &run.rows {
            if !again.contains(&named(r, "node")?) {
                rows.push(r.clone());
            }
        }
        let routes = or(py, route_states(py, &rows, on), PyDict::new(py))?;
        let draw = |modifiers: Any<'py>, races: &Dict<'py>| -> PyResult<Dict<'py>> {
            let drawn = (
                &run.wf,
                states,
                &routes,
                py.None(),
                modifiers,
                races,
                &model,
            );
            Ok(call(py, "harness.ui.plan_graph", "of_workflow", drawn)?.cast_into()?)
        };
        let g = or(
            py,
            draw(raw(&run.settings, "modifiers")?, races).map(Some),
            None,
        )?;
        let g = g.map_or_else(|| draw(py.None().into_bound(py), &PyDict::new(py)), Ok)?;
        let sent = back.iter().map(carded).collect::<PyResult<Vec<_>>>();
        g.set_item("sent_back", or(py, sent, Vec::new())?)?;
        let nodes = dicts(&g, "nodes")?;
        let (made, all) = (PyDict::new(py), PyDict::new(py));
        for group in &run.groups {
            let named = || -> PyResult<()> {
                for d in dicts(group, "deliverables")? {
                    made.set_item(raw(&d, "node")?, d)?;
                }
                all.set_item(raw(group, "node")?, items(group, "deliverables")?)
            };
            or(py, named(), ())?;
        }
        or(py, self.follow(&run, &nodes, held, &made), ())?;
        // What each step shows when it is clicked: with the graph, so the details of the step working now follow it.
        let wf: Dict<'py> = match races.is_empty() && Tries::of(&run.wf)?.is_empty() {
            true => run.wf.clone(),
            false => {
                let all = call(py, "harness.host.workflow", "with_attempts", (&run.wf,));
                let all = all.and_then(|wf| Ok(wf.cast_into()?));
                or(py, all, run.wf.clone())?
            }
        };
        let of = step_details::Run {
            folder: &run.folder,
            root: run.root.clone(),
            wf: &wf,
            rows: &PyList::new(py, &run.rows)?,
            settings: &run.settings,
            live: &run.live,
            states,
            made: &all,
            conversation: &run.conversation,
        };
        or(py, self.details.get().add(&g, &of), ())?;
        or(py, race_times(&run.rows, &nodes, races), ())?;
        // The cards of steps that finished offer going back to them (their "back": the step).
        let is_still = !run.busy && run.still.contains(&state);
        let can = offered(py, &run.rows, is_still, &Tries::of(&run.wf)?);
        let can = or(py, can, PyDict::new(py))?;
        for n in &nodes {
            let id = step_of(n)?;
            if can.contains(&id)? {
                n.set_item("back", id)?;
            }
            if let Some(attempt) = some(n, "attempt")? {
                let attempt: Dict<'py> = attempt.cast_into()?;
                if !can.contains(raw(&attempt, "step")?)? {
                    attempt.set_item("take", false)?;
                }
            }
        }
        let status = dict_at(&run.now, "status")?;
        let is_done = state.is("ended") && is(&status, "outcome", "completed")?;
        if is_done && let Some(last) = nodes.last() {
            last.set_item("state", "completed")?; // (Its Deliverables.)
        }
        let about = dict_at(&g, "run")?.copy()?;
        let now = if state.is_empty() {
            Text::from("running")
        } else {
            state.clone()
        };
        about.set_item("running", on)?;
        about.set_item(
            "phase",
            if is_done {
                Text::from("completed")
            } else {
                now.clone()
            },
        )?;
        about.set_item("status", now)?;
        about.set_item("label", self.called(py, &state)?)?;
        about.set_item("preview", false)?;
        g.set_item("run", about)?;
        let holds: Dict<'py> = match GOES_ON.iter().any(|s| state.is(s)) {
            true => {
                let holds = call(py, STEERING, "holds", (run.folder.as_path(),));
                let holds = holds.and_then(|h| Ok(h.cast_into()?));
                or(py, holds, PyDict::new(py))?
            }
            false => PyDict::new(py),
        };
        let did = self.did(&run, back, &state, &holds);
        g.set_item("did", or(py, did, PyList::empty(py))?)?;
        or(py, self.ways(&run, &nodes, &state, &holds), ())?;
        Ok(g)
    }
}

#[pymodule(name = "run_graph")]
pub mod part {
    use super::*;

    #[pymodule_export]
    use super::Graph;

    #[pyfunction]
    #[pyo3(name = "route_states")]
    fn states_of_routes<'py>(
        py: Python<'py>,
        rows: Vec<Dict<'py>>,
        on: bool,
    ) -> PyResult<Dict<'py>> {
        route_states(py, &rows, on)
    }

    // Returns: The steps of a run that finished, with each time they did (harness.ui.go_back.offered).
    #[pyfunction]
    #[pyo3(name = "offered")]
    fn offers<'py>(
        py: Python<'py>,
        rows: Vec<Dict<'py>>,
        is_still: bool,
        wf: Dict<'py>,
    ) -> PyResult<Dict<'py>> {
        offered(py, &rows, is_still, &Tries::of(&wf)?)
    }
}
