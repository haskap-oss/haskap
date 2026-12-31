// harness/platform/shared/native/src/ui/plan_graph.rs
// Purpose: The graph a plan's workflow is drawn as: a card for each step and the order they stand in, and what a
//   run sent back (see harness/ui/plan_graph.py for its form). A workflow's routes and teams are kept
//   for the workflows asked about last, since every look at a run asks for them.
// Used by: harness/ui/plan_graph.py, harness/ui/go_back.py (name_of), ui/run_steps.rs.

use std::collections::{HashMap, HashSet};
use std::sync::{Arc, Mutex};

use pyo3::exceptions::PyRecursionError;
use pyo3::prelude::*;
use pyo3::sync::MutexExt;
use pyo3::types::{PyDict, PyList, PyModule, PySet, PyString, PyTuple};

use super::data::{
    Any, Dict, cut, dict, dicts, is, is_text, items, named, raw, rstrip, same, some, string, text,
};
use super::run_steps::Look;
use super::words::{Sentences, say};
use crate::copied::copied;
use crate::py::{self, Text};

// The workflows whose routes are kept.
const KEPT: usize = 16;
// How deep routes may stand in one another to be drawn.
const DEEPEST: usize = 900;
// The most characters of a step's instructions that name it.
const MAX_NAME: usize = 70;
// The outcomes that are the usual way on: a step reached only by others runs on a condition.
const USUAL: [&str; 3] = ["completed", "passed", "accept"];
// The outcomes a move's words say, each by its sentence ("when_<outcome>").
const WHENS: [&str; 7] = [
    "passed",
    "failed",
    "accept",
    "revise",
    "reject",
    "stopped",
    "cannot_verify",
];
// What a step of an entry's own says on the graph inside its card.
const INSIDE: [&str; 10] = [
    "id",
    "kind",
    "label",
    "who",
    "line",
    "assignment",
    "repeats",
    "only",
    "condition",
    "goes_back",
];

// A route of a workflow, or a member of a team one of its agents leads.
pub struct Route {
    id: Text,
    pub node: Text,
    route: Text,
    pub label: Text,
    machine: Text,
    depth: usize,
    // Whether its node is an agent that leads it.
    pub lead: bool,
    // The ids of its steps, those of the routes nested in it too.
    pub nodes: Vec<Text>,
}

type Kept = Vec<(Py<PyAny>, Arc<Vec<Route>>)>;
static ROUTES: Mutex<Kept> = Mutex::new(Vec::new());

// Returns: The routes of workflow ``wf`` and the members of its teams, outermost first; none for one that does not
//   parse (harness.ui.plan_graph._routes_read says them).
pub fn routes(wf: &Dict<'_>) -> PyResult<Arc<Vec<Route>>> {
    let py = wf.py();
    let mut any = false;
    for n in items(wf, "nodes")? {
        any = is_text(&py::get(&n, "type")?, "routes") || py::get(&n, "team")?.is_truthy()?;
        if any {
            break;
        }
    }
    if !any {
        return Ok(Arc::default());
    }
    let kept: Vec<_> = {
        let all = ROUTES
            .lock_py_attached(py)
            .unwrap_or_else(|e| e.into_inner());
        all.iter()
            .map(|(of, r)| (of.clone_ref(py), r.clone()))
            .collect()
    };
    for (of, routes) in kept.iter().rev() {
        if of.bind(py).eq(wf)? {
            return Ok(routes.clone());
        }
    }
    let drawn = py.import("harness.ui.plan_graph")?;
    let mut found = Vec::new();
    for r in drawn.call_method1("_routes_read", (wf,))?.try_iter()? {
        let r = r?.cast_into::<PyDict>()?;
        found.push(Route {
            id: named(&r, "id")?,
            node: named(&r, "node")?,
            route: named(&r, "route")?,
            label: named(&r, "label")?,
            machine: named(&r, "machine")?,
            depth: raw(&r, "depth")?.extract()?,
            lead: some(&r, "lead")?.is_some(),
            nodes: raw(&r, "nodes")?.extract()?,
        });
    }
    let found = Arc::new(found);
    let of = copied(wf.as_any())?.unbind();
    let mut all = ROUTES
        .lock_py_attached(py)
        .unwrap_or_else(|e| e.into_inner());
    all.push((of, found.clone()));
    let over = all.len().saturating_sub(KEPT);
    let old: Vec<_> = all.drain(..over).collect();
    drop(all);
    drop(old);
    Ok(found)
}

// Returns: The ids of workflow ``wf``'s nodes in the order they run, its ends left out.
fn order(wf: &Dict<'_>) -> PyResult<Vec<Text>> {
    let workflow = wf.py().import("harness.host.workflow")?;
    let mut ends = HashSet::new();
    for n in items(wf, "nodes")? {
        if is_text(&py::get(&n, "type")?, "end") {
            ends.insert(string(&n.get_item("id")?)?);
        }
    }
    let all: Vec<Text> = workflow.call_method1("in_order", (wf,))?.extract()?;
    Ok(all.into_iter().filter(|id| !ends.contains(id)).collect())
}

// Where each step stands in the order they run; a routes node just before its routes' first step, which a move to
// it goes to.
struct Places {
    order: Vec<Text>,
    at: HashMap<Text, f64>,
}

impl Places {
    fn of(order: &[Text], routes: &[Route]) -> Places {
        let (mut order, mut at) = (order.to_vec(), HashMap::new());
        for (i, id) in order.iter().enumerate() {
            at.insert(id.clone(), i as f64);
        }
        for r in routes.iter().rev().filter(|r| !r.lead) {
            let own = at.get(&r.node).copied();
            let first = r.nodes.iter().filter_map(|n| at.get(n)).map(|n| n - 0.5);
            let first = first.fold(own.unwrap_or(0.0), f64::min);
            if own.is_none() {
                order.push(r.node.clone());
            }
            at.insert(r.node.clone(), first);
        }
        Places { order, at }
    }

    // Returns: Where the step that ``d.get(key)`` names stands.
    fn named(&self, d: &Dict<'_>, key: &str) -> PyResult<Option<f64>> {
        let id = raw(d, key)?;
        let id = id.cast::<PyString>().ok().map(|s| s.extract::<Text>());
        Ok(id.transpose()?.and_then(|id| self.at.get(&id).copied()))
    }

    // Returns: Whether move ``e`` goes back to an earlier step.
    fn back(&self, e: &Dict<'_>) -> PyResult<bool> {
        let (from, to) = (self.named(e, "from")?, self.named(e, "to")?);
        Ok(matches!((from, to), (Some(from), Some(to)) if to <= from))
    }
}

// Returns: The moves of workflow ``wf``.
fn edges<'py>(wf: &Dict<'py>) -> PyResult<Vec<Dict<'py>>> {
    items(wf, "edges")?
        .into_iter()
        .map(|e| Ok(e.cast_into()?))
        .collect()
}

// What draws the graphs, with the sentences they are said with.
#[pyclass(frozen)]
pub struct Graphs {
    said: Py<Sentences>,
}

impl Graphs {
    fn all(&self) -> &Sentences {
        self.said.get()
    }

    // Returns: Outcome ``x`` of a move as its words say it ("" for the usual one, ``x`` itself when unknown).
    fn when<'py>(&self, x: Any<'py>) -> PyResult<Any<'py>> {
        if is_text(&x, "completed") {
            return Ok(PyString::new(x.py(), "").into_any());
        }
        match WHENS.iter().find(|k| is_text(&x, k)) {
            Some(known) => self.all().say(x.py(), &format!("when_{known}"), None),
            None => Ok(x),
        }
    }

    // Returns: The words on move ``e``: its outcomes in words, and how many times at most when it is bounded.
    fn words<'py>(&self, e: &Dict<'py>) -> PyResult<Any<'py>> {
        let (py, all) = (e.py(), self.all());
        let mut words: Option<Any<'py>> = None;
        for x in items(e, "when")? {
            let one = self.when(x)?;
            if one.is_truthy()? {
                words = Some(match words {
                    Some(first) => say!(all, py, "or", first = first, then = one)?,
                    None => one,
                });
            }
        }
        let Some(max) = some(e, "max")? else {
            return Ok(words.unwrap_or_else(|| PyString::new(py, "").into_any()));
        };
        if let Some(words) = words {
            let values = dict!(py, {"when" => words});
            return all.count(&max, "when_most_one", "when_most", Some(&values));
        }
        all.count(&max, "most_one", "most", None)
    }

    // Returns: The task's reasons to stop behind person node ``n``'s question when it is a planned task's ("Is this
    //   what you asked for? Stop if: ..."): the workflow's check node's own list, else the question's,
    //   split where the plan joined them; none for any other question.
    fn stops(&self, wf: &Dict<'_>, n: &Dict<'_>) -> PyResult<Vec<Text>> {
        let question = text(n, "question")?;
        let asked = question
            .as_ref()
            .strip_prefix(b"Is this what you asked for? Stop if: ");
        let why = asked.and_then(|q| q.strip_suffix(b"."));
        let Some(why) = why.filter(|q| !q.is_empty()) else {
            return Ok(Vec::new());
        };
        for x in items(wf, "nodes")? {
            let x = x.cast::<PyDict>()?;
            if is(x, "type", "check")? && some(x, "kill_criteria")?.is_some() {
                return items(x, "kill_criteria")?.iter().map(string).collect();
            }
        }
        let mut out = Vec::new();
        let why = Text::part(why).into_pyobject(wf.py())?;
        for one in why.call_method1("split", ("; ",))?.try_iter()? {
            let one = one?.call_method0("strip")?;
            if one.is_truthy()? {
                out.push(one.extract()?);
            }
        }
        Ok(out)
    }

    // Returns: What step ``n`` (a node of a plan, as data) is called: its title, else the first words of what it
    //   does, else who does it.
    fn name<'py>(&self, look: &mut Look<'py>, n: &Dict<'py>) -> PyResult<Any<'py>> {
        let (py, all) = (n.py(), self.all());
        for (kind, name) in [("person", "decision"), ("check", "checks")] {
            if is(n, "type", kind)? {
                return all.say(py, name, None);
            }
        }
        if is(n, "type", "routes")? {
            let mut names = Vec::new();
            for r in items(n, "routes")? {
                let r = r.cast_into::<PyDict>()?;
                names.push(match some(&r, "title")? {
                    Some(title) => string(&title)?,
                    None => named(&r, "id")?,
                });
            }
            return say!(all, py, "the_routes", names = self.and(py, names)?);
        }
        if let Some(title) = some(n, "title")? {
            return Ok(title.str()?.into_any());
        }
        let label = text(n, "label")?.into_pyobject(py)?.call_method0("split")?;
        let label = PyString::new(py, " ").call_method1("join", (label,))?;
        let label: Text = label.extract()?;
        let bytes = label.as_ref();
        let end = bytes.windows(2).position(|w| w == b". ");
        let mut first = rstrip(&Text::part(&bytes[..end.unwrap_or(bytes.len())]), b".");
        let short = cut(first.clone(), MAX_NAME);
        let kept = short.as_ref();
        if kept.len() < first.as_ref().len() {
            let end = kept.iter().rposition(|b| *b == b' ');
            first = Text::part(&kept[..end.unwrap_or(kept.len())]);
            first.push("…");
        }
        if !first.is("") {
            return Ok(first.into_pyobject(py)?.into_any());
        }
        let does = look.does(n)?;
        if does.is_truthy()? {
            return Ok(does);
        }
        Ok(text(n, "id")?.into_pyobject(py)?.into_any())
    }

    // Returns: "a", "a and b", "a, b and c".
    fn and<'py>(&self, py: Python<'py>, all: Vec<Text>) -> PyResult<Any<'py>> {
        let mut all: Vec<Text> = all.into_iter().filter(|x| !x.is("")).collect();
        let Some(last) = all.pop() else {
            return Ok(PyString::new(py, "").into_any());
        };
        if all.is_empty() {
            return Ok(last.into_pyobject(py)?.into_any());
        }
        let mut items = Text::default();
        for (i, one) in all.iter().enumerate() {
            if i > 0 {
                items.push(", ");
            }
            items.push(one);
        }
        say!(self.all(), py, "and", items = items, last = last)
    }
}

// One graph being drawn.
struct Drawing<'a, 'py> {
    py: Python<'py>,
    of: &'a Graphs,
    module: Bound<'py, PyModule>,
    host_runs: Bound<'py, PyModule>,
    look: Look<'py>,
    wf: Dict<'py>,
    // What each entry point asked about has: (its own graph, its entry).
    entries: HashMap<(Text, Text), (Any<'py>, Any<'py>)>,
}

impl<'py> Drawing<'_, 'py> {
    fn say(&self, name: &str) -> PyResult<Any<'py>> {
        self.of.all().say(self.py, name, None)
    }

    // Returns: "Boss leads a team of 2".
    fn leads(&self, agent: Any<'py>, team: &Any<'py>) -> PyResult<Any<'py>> {
        say!(
            self.of.all(),
            self.py,
            "leads",
            n = team.len()?,
            agent = agent
        )
    }

    // Returns: The credit of the entry with ``manifest`` in step ``n``: its version, its licence and how it is run.
    fn credit(&self, manifest: &Any<'py>, n: &Dict<'py>) -> PyResult<Text> {
        let upstream = manifest.getattr("upstream")?;
        let tag = upstream.getattr("tag")?;
        let version = if tag.is_truthy()? {
            string(&tag)?
        } else {
            cut(string(&upstream.getattr("commit")?)?, 12)
        };
        let licence = if upstream.getattr("licence")?.is_truthy()? {
            let areas = self.py.import("harness.entries.areas")?;
            areas.call_method1("licence_line", (manifest,))?.extract()?
        } else {
            Text::default()
        };
        let checks = some(n, "check")?.is_some();
        let how = self.say(if checks { "a_check" } else { "unmodified" })?;
        let mut credit = Text::default();
        for one in [version, licence, how.extract()?] {
            if !one.is("") && !credit.is("") {
                credit.push(" · ");
            }
            credit.push(one);
        }
        Ok(credit)
    }

    // Adds to ``card`` what entry step ``n``, in ``state``, makes and which entry does it, its credit and its own
    // steps, those of a finished step finished.
    fn entry(&mut self, card: &Dict<'py>, n: &Dict<'py>, state: &Any<'py>) -> PyResult<()> {
        let py = self.py;
        let id = n.as_any().get_item("entry")?;
        let point = py::or(&raw(n, "entry_point")?, "")?;
        let key = (string(&id)?, string(&point)?);
        if !self.entries.contains_key(&key) {
            let found = self.module.call_method1("_entry_graph", (&id, &point))?;
            let found = (found.get_item(0)?, found.get_item(1)?);
            self.entries.insert(key.clone(), found);
        }
        let (own, entry) = self.entries[&key].clone();
        let manifest = if entry.is_none() {
            None
        } else {
            Some(entry.getattr("manifest")?)
        };
        let name = match &manifest {
            Some(manifest) => manifest.getattr("name")?,
            None => id.str()?.into_any(),
        };
        let title = text(n, "title")?;
        if title.is("") {
            card.set_item("label", &name)?;
        } else {
            card.set_item("label", title)?;
        }
        card.set_item("who", name)?;
        if let Some(manifest) = &manifest {
            card.set_item("credit", self.credit(manifest, n)?)?;
        }
        if own.is_none() {
            return Ok(());
        }
        let own = own.cast_into::<PyDict>()?;
        let mut steps = Vec::new();
        for x in items(&own, "nodes")? {
            let x = x.cast_into::<PyDict>()?;
            if !named(&x, "id")?.starts_with("haskap:") {
                steps.push(x);
            }
        }
        let done = is_text(state, "completed");
        let shown = PyList::empty(py);
        for x in &steps {
            let id = named(x, "id")?;
            let id = Text::part(id.as_ref().strip_prefix(b"own:").unwrap_or(id.as_ref()));
            let line = match some(x, "who")? {
                Some(who) => who,
                None => raw(x, "line")?,
            };
            shown.append(dict!(py, {
                "id" => id,
                "label" => raw(x, "label")?,
                "line" => line,
                "state" => if done { "completed" } else { "planned" },
            }))?;
        }
        card.set_item("own", shown)?;
        if steps.len() > 1 {
            let (nodes, flow) = (PyList::empty(py), PyList::empty(py));
            for x in &steps {
                let one = PyDict::new(py);
                for key in INSIDE {
                    if let Some(value) = some(x, key)? {
                        one.set_item(key, value)?;
                    }
                }
                nodes.append(one)?;
            }
            for it in items(&own, "flow")? {
                if !string(&py::get(&it, "card")?)?.starts_with("haskap:") {
                    flow.append(it)?;
                }
            }
            card.set_item("inside", dict!(py, {"nodes" => nodes, "flow" => flow}))?;
        }
        Ok(())
    }

    // Returns: The card fields of node ``n`` in ``state``.
    fn card(&mut self, n: &Dict<'py>, state: &Any<'py>) -> PyResult<Dict<'py>> {
        let (py, all) = (self.py, self.of.all());
        let who = self.look.does(n)?;
        let card = dict!(py, {
            "kind" => "agent",
            "label" => self.of.name(&mut self.look, n)?,
            "who" => &who,
            "state" => state,
        });
        let kind = raw(n, "type")?;
        let mine = raw(n, "saved_agent")?;
        let say = |kind: &str, name: &str, line: Any<'py>| -> PyResult<()> {
            card.set_item("kind", kind)?;
            card.set_item("label", all.say(py, name, None)?)?;
            card.set_item("who", "")?;
            card.set_item("line", line)
        };
        if is_text(&kind, "agent") && mine.is_instance_of::<PyDict>() {
            let more = self.module.call_method1("_saved_agent_card", (mine, n))?;
            card.update(more.cast::<PyDict>()?.as_mapping())?;
        } else if is_text(&kind, "entry") && some(n, "entry")?.is_some() {
            self.entry(&card, n, state)?;
        } else if is_text(&kind, "extracted") {
            let line = say!(all, py, "extracted", entry = who, agent = raw(n, "agent")?)?;
            card.set_item("line", line)?;
        } else if is_text(&kind, "check") {
            say("check", "checked", all.say(py, "checked_line", None)?)?;
        } else if is_text(&kind, "routes") {
            say("check", "together", all.say(py, "together_line", None)?)?;
        } else if is_text(&kind, "person") {
            // A planned task's decision asks the question alone; its reasons to stop are a list in the side
            // panel (graph.js), not one run-on line.
            let stops = self.of.stops(&self.wf, n)?;
            let line = if stops.is_empty() {
                let question = py::or(&raw(n, "question")?, "")?;
                self.host_runs.call_method1("question_words", (question,))?
            } else {
                all.say(py, "asked_for", None)?
            };
            say("human", "decision", line)?;
            if !stops.is_empty() {
                card.set_item("stops", stops)?;
            }
        }
        if let Some(team) = some(n, "team")? {
            let agent = self.look.leader(n)?;
            card.set_item("who", self.leads(agent, &team)?)?;
        }
        if raw(&card, "who")?.eq(raw(&card, "label")?)? {
            card.set_item("who", "")?;
        }
        if let Some(task) = some(n, "task")? {
            card.set_item("assignment", task)?;
        }
        if let Some(library) = some(n, "library")? {
            let inputs = py.import("harness.record.library_inputs")?;
            card.set_item("takes", inputs.call_method1("takes_words", (library,))?)?;
        }
        Ok(card)
    }

    // Returns: The card fields of step ``n`` that two agents try at the same time, in ``state``, by what came of its
    //   race in a run (None before it starts).
    fn raced(
        &mut self,
        n: &Dict<'py>,
        state: &Any<'py>,
        race: Option<&Dict<'py>>,
    ) -> PyResult<Dict<'py>> {
        let (py, whole) = (self.py, self.card(n, state)?);
        let card = PyDict::new(py);
        for key in ["assignment", "takes"] {
            if let Some(value) = whole.get_item(key)? {
                card.set_item(key, value)?;
            }
        }
        card.set_item("kind", "agent")?;
        card.set_item("label", self.of.name(&mut self.look, n)?)?;
        card.set_item("state", state)?;
        let (who, words) = match race {
            Some(race) => (race.as_any().get_item("said")?, race.get_item("words")?),
            None => (self.say("two_try")?, None),
        };
        card.set_item("who", who)?;
        let words = words.unwrap_or_else(|| PyString::new(py, "").into_any());
        card.set_item("race", dict!(py, {"words" => words}))?;
        Ok(card)
    }

    // Returns: The two attempts at step ``n`` (``id``), tried on ``model``, before it starts.
    fn planned(&self, id: &Text, n: &Dict<'py>, model: &Any<'py>) -> PyResult<Vec<Dict<'py>>> {
        let workflow = self.py.import("harness.host.workflow")?;
        let races = self.py.import("harness.ui.race_view")?;
        let planned = races.call_method1("planned", (n, model))?.try_iter()?;
        let mut tries = Vec::new();
        for (t, x) in workflow.getattr("TRIES")?.try_iter()?.zip(planned) {
            let (t, one) = (t?, x?.cast::<PyDict>()?.copy()?);
            one.set_item("id", &t)?;
            one.set_item("node", workflow.call_method1("attempt_id", (id, t))?)?;
            one.set_item("state", "planned")?;
            tries.push(one);
        }
        Ok(tries)
    }

    // Adds to ``out`` the card fields of the two attempts at step ``n`` (``id``), tried on ``model``, by its
    // ``race``, over those its node ``nodes`` gives it. ``put`` is the machine the step is on.
    fn attempts(
        &self,
        out: &mut HashMap<Text, Dict<'py>>,
        (id, n): (&Text, &Dict<'py>),
        race: Option<&Dict<'py>>,
        (model, put): (&Any<'py>, &Text),
        nodes: &HashMap<Text, Dict<'py>>,
    ) -> PyResult<()> {
        let py = self.py;
        let mut tries = race.map_or(Ok(Vec::new()), |r| dicts(r, "attempts"))?;
        if tries.is_empty() {
            tries = self.planned(id, n, model)?;
        }
        let decided = race.map_or(Ok(false), |r| is(r, "state", "decided"))?;
        let won = decided && race.map_or(Ok(None), |r| some(r, "winner"))?.is_some();
        let visit = race.map_or(Ok(None), |r| some(r, "visit"))?;
        let (mut names, mut agents) = (HashSet::new(), HashSet::new());
        for a in &tries {
            names.insert(string(&a.as_any().get_item("name")?)?);
            agents.insert((string(&a.as_any().get_item("agent")?)?, named(a, "model")?));
        }
        // (The same agent twice on the same model: numbered, as their names are; on a model not known yet: said.)
        let same = names.len() == 1;
        let twins = !same && agents.len() == 1;
        let races = n.as_any().get_item("race")?;
        for (k, a) in tries.iter().enumerate() {
            let at = |key: &str| a.as_any().get_item(key);
            let (agent, state, node) = (at("agent")?, at("state")?, string(&at("node")?)?);
            let mine = nodes.get(&node);
            let mut who = match some(a, "model")? {
                Some(model) => model,
                None if at("name")?.ne(&agent)? => at("name")?,
                None if same && k > 0 => self.say("another_model")?,
                None => PyString::new(py, "").into_any(),
            };
            if let Some(team) = mine.map_or(Ok(None), |m| some(m, "team"))? {
                let leader = if who.is_truthy()? { who } else { agent.clone() };
                who = self.leads(leader, &team)?;
            }
            let label = if twins {
                let mut label = string(&agent)?;
                label.push(format!(" {}", k + 1));
                label.into_pyobject(py)?.into_any()
            } else {
                agent
            };
            let card = dict!(py, {
                "label" => label,
                "who" => who,
                "state" => &state,
                "detail" => py::or(&raw(a, "detail")?, "")?,
            });
            let own = mine.map_or(Ok(Text::default()), |m| text(m, "machine"))?;
            if !own.is("") && own != *put && py::get(&races, "machine")?.is_truthy()? {
                let details = py.import("harness.ui.step_details")?;
                card.set_item("machine", details.call_method1("machine_name", (own,))?)?;
            }
            if let Some(line) = some(a, "line")?
                && (is_text(&state, "completed") || is_text(&state, "skipped"))
            {
                card.set_item("mark", line)?;
            }
            if won {
                card.set_item("won", at("won")?)?;
            }
            let attempt = PyDict::new(py);
            for key in [
                "id",
                "name",
                "take",
                "patch",
                "checks",
                "files",
                "more_files",
            ] {
                attempt.set_item(key, raw(a, key)?)?;
            }
            attempt.set_item("step", id)?;
            match &visit {
                Some(visit) => attempt.set_item("visit", visit)?,
                None => attempt.set_item("visit", 0)?,
            }
            attempt.set_item("decided", decided)?;
            card.set_item("attempt", attempt)?;
            out.insert(node, card);
        }
        Ok(())
    }

    // Returns: Machine ``machine`` as a step or a route names it.
    fn machine(&self, machine: &Text) -> PyResult<Any<'py>> {
        if machine.is("") || machine.is("local") {
            return Ok(PyString::new(self.py, "").into_any());
        }
        self.module.call_method1("_machine_label", (machine,))
    }
}

// The order the cards stand in.
struct Order<'a, 'b, 'py> {
    drawing: &'a Drawing<'b, 'py>,
    order: &'a [Text],
    routes: &'a [Route],
    // The innermost route each step is in.
    home: HashMap<&'a Text, &'a Text>,
    raced: &'a HashMap<Text, Dict<'py>>,
    nodes: &'a HashMap<Text, Dict<'py>>,
    states: &'a Dict<'py>,
    route_states: Option<Dict<'py>>,
}

impl<'py> Order<'_, '_, 'py> {
    // Returns: Where route ``r`` stands from its steps' states alone (a planned workflow's, or a run whose record
    //   names no route yet).
    fn stands(&self, r: &Route) -> PyResult<&'static str> {
        let mut mine = Vec::new();
        for n in &r.nodes {
            mine.extend(self.states.get_item(n)?);
        }
        for state in ["failed", "waiting", "working", "paused", "stopped"] {
            if mine.iter().any(|s| is_text(s, state)) {
                return Ok(state);
            }
        }
        Ok(match mine.len() {
            0 => "planned",
            n if n == r.nodes.len() => "completed",
            _ => "working",
        })
    }

    // Returns: The steps of route ``rid`` ("" for the workflow's own flow), in order.
    fn flow(&self, rid: &Text, depth: usize) -> PyResult<Bound<'py, PyList>> {
        if depth > DEEPEST {
            return Err(PyRecursionError::new_err(
                "routes stand too deep in one another",
            ));
        }
        let (py, none) = (self.drawing.py, Text::default());
        let out = PyList::empty(py);
        for id in self.order {
            if self.home.get(id).copied().unwrap_or(&none) != rid {
                continue;
            }
            let raced = self.raced.contains_key(id);
            let parts = PyList::empty(py);
            for r in self.routes.iter().filter(|r| r.node == *id) {
                let said = match &self.route_states {
                    Some(all) => all.get_item(PyTuple::new(py, [id, &r.route])?)?,
                    None => None,
                };
                let state = match said {
                    Some(state) if state.is_truthy()? => state,
                    _ => PyString::new(py, self.stands(r)?).into_any(),
                };
                parts.append(dict!(py, {
                    "id" => &r.id,
                    "label" => if raced { &none } else { &r.label },
                    "machine" => self.drawing.machine(&r.machine)?,
                    "state" => state,
                    "flow" => self.flow(&r.id, depth + 1)?,
                }))?;
            }
            let card = card_id(id);
            let fork = self
                .nodes
                .get(id)
                .map_or(Ok(false), |n| is(n, "type", "routes"))?;
            out.append(if parts.is_empty() {
                dict!(py, {"card" => card})
            } else if fork && !raced {
                let still = ["planned", "completed", "skipped"];
                let state = self.states.get_item(id)?;
                let join = state.is_some_and(|s| !still.iter().any(|x| is_text(&s, x)));
                dict!(py, {"fork" => card, "parts" => parts, "join" => join})
            } else {
                dict!(py, {"lead" => card, "parts" => parts})
            })?;
        }
        Ok(out)
    }
}

fn card_id(id: &Text) -> Text {
    let mut card = Text::from("wf:");
    card.push(id);
    card
}

// Returns: The machine that step ``n`` (``id``) is put on by ``put``, else its own.
fn machine_of(put: &HashMap<Text, Text>, id: &Text, n: &Dict<'_>) -> PyResult<Text> {
    match put.get(id).filter(|m| !m.is("")) {
        Some(machine) => Ok(machine.clone()),
        None => text(n, "machine"),
    }
}

#[pymethods]
impl Graphs {
    #[new]
    fn new(said: Py<Sentences>) -> Self {
        Graphs { said }
    }

    fn name_of<'py>(&self, n: &Dict<'py>) -> PyResult<Any<'py>> {
        self.name(&mut Look::empty(n.py())?, n)
    }

    // Returns: What the run with records ``rows`` of workflow ``wf`` sent back, and what it is to do again
    //   (plan_graph.sent_back).
    fn sent_back<'py>(
        &self,
        wf: &Dict<'py>,
        rows: Vec<Dict<'py>>,
    ) -> PyResult<(Vec<Dict<'py>>, Bound<'py, PySet>)> {
        let (py, routes) = (wf.py(), routes(wf)?);
        let places = Places::of(&order(wf)?, &routes);
        let mut moves = Vec::new();
        for e in edges(wf)? {
            if places.back(&e)? {
                moves.push((named(&e, "from")?, named(&e, "to")?, e));
            }
        }
        let homes = |k: &Text| -> HashSet<&Text> {
            let mine = routes.iter().filter(|r| r.nodes.contains(k));
            mine.map(|r| &r.id).collect()
        };
        let mut out: Vec<(Text, Text)> = Vec::new();
        let mut again: HashSet<Text> = HashSet::new();
        for r in rows.iter().filter(|_| !moves.is_empty()) {
            let began = is(r, "event", "adapter_started")?;
            let node = text(r, if began { "state" } else { "node" })?;
            again.remove(&node);
            if !is(r, "event", "host_step")? {
                continue;
            }
            let how = named(r, "outcome")?;
            let mut taken = None;
            for (from, to, e) in moves.iter().filter(|(from, ..)| *from == node) {
                let when = items(e, "when")?;
                let on = if when.is_empty() {
                    how.is("completed")
                } else {
                    when.iter().any(|w| same(w, &how))
                };
                if on {
                    taken = Some((from, to, e));
                    break;
                }
            }
            let Some((from, to, e)) = taken else { continue };
            let step = (from.clone(), to.clone());
            // (Past its most times, the move is not taken.)
            if let Some(max) = some(e, "max")? {
                let times = out.iter().filter(|s| **s == step).count();
                if times.into_pyobject(py)?.ge(max)? {
                    continue;
                }
            }
            out.push(step);
            // (Asked for inside a route, the routes beside it go on.)
            let (first, last, mine) = (places.at[to], places.at[&node], homes(&node));
            for k in &places.order {
                let at = places.at[k];
                if first <= at && at <= last && mine.is_subset(&homes(k)) {
                    again.insert(k.clone());
                }
            }
        }
        let sent = out
            .iter()
            .map(|(from, to)| Ok(dict!(py, {"from" => from, "to" => to})));
        Ok((sent.collect::<PyResult<_>>()?, PySet::new(py, again)?))
    }

    // Returns: The graph of host workflow ``wf`` (plan_graph.of_workflow); ``seconds`` is given.
    #[allow(clippy::too_many_arguments)]
    fn of_workflow<'py>(
        &self,
        py: Python<'py>,
        wf: Dict<'py>,
        states: Dict<'py>,
        route_states: Option<Dict<'py>>,
        seconds: Dict<'py>,
        modifiers: Vec<Dict<'py>>,
        races: Dict<'py>,
        model: Any<'py>,
    ) -> PyResult<Dict<'py>> {
        let mut put: HashMap<Text, Text> = HashMap::new();
        for m in &modifiers {
            if is(m, "kind", "machine")? {
                let set = some(m, "settings")?;
                let on = set.map_or(Ok(Text::default()), |s| {
                    text(s.cast::<PyDict>()?, "machine")
                })?;
                put.insert(named(m, "step")?, on);
            }
        }
        // (Each step two agents try with its two attempts inside it.)
        let workflow = py.import("harness.host.workflow")?;
        let opened = workflow.call_method1("opened", (wf,))?;
        let (wf, was): (Dict<'py>, Dict<'py>) = opened.extract()?;
        let mut raced: HashMap<Text, Dict<'py>> = HashMap::new();
        for (id, n) in was.iter() {
            raced.insert(string(&id)?, n.cast_into()?);
        }
        let routes = routes(&wf)?;
        // The innermost route each step is in, and its machine.
        let (mut home, mut machine) = (HashMap::new(), HashMap::new());
        for r in routes.iter() {
            for n in &r.nodes {
                home.insert(n, &r.id);
                if !r.machine.is("") {
                    machine.insert(n, &r.machine);
                }
            }
        }
        let mut nodes: HashMap<Text, Dict<'py>> = HashMap::new();
        for n in items(&wf, "nodes")? {
            nodes.insert(string(&n.get_item("id")?)?, n.cast_into()?);
        }
        let ordered = order(&wf)?;
        let mut drawing = Drawing {
            py,
            of: self,
            module: py.import("harness.ui.plan_graph")?,
            host_runs: py.import("harness.ui.host_runs")?,
            look: Look::empty(py)?,
            wf: wf.clone(),
            entries: HashMap::new(),
        };
        let race_of = |id: &Text| -> PyResult<Option<Dict<'py>>> {
            let race = races.get_item(id)?;
            let race = race.and_then(|r| r.cast_into::<PyDict>().ok());
            Ok(race.filter(|r| !r.is_empty()))
        };
        let mut tries: HashMap<Text, Dict<'py>> = HashMap::new();
        for (id, n) in &raced {
            let (race, on) = (race_of(id)?, machine_of(&put, id, n)?);
            drawing.attempts(&mut tries, (id, n), race.as_ref(), (&model, &on), &nodes)?;
        }
        let live = !states.is_empty();
        let planned = PyString::new(py, "planned").into_any();
        let cards = PyList::empty(py);
        cards.append(dict!(py, {
            "id" => "wf:uses",
            "kind" => "io",
            "label" => drawing.say("your_request")?,
            "line" => drawing.say("from_conversation")?,
            "state" => if live { "completed" } else { "planned" },
        }))?;
        let places = Places::of(&ordered, &routes);
        // The moves to each step that go on, and those from each that go back.
        let mut into: HashMap<Text, Vec<Dict<'py>>> = HashMap::new();
        let mut back: HashMap<Text, Vec<Dict<'py>>> = HashMap::new();
        for e in edges(&wf)? {
            if places.back(&e)? {
                back.entry(named(&e, "from")?).or_default().push(e);
            } else {
                into.entry(named(&e, "to")?).or_default().push(e);
            }
        }
        for id in &ordered {
            let state = states.get_item(id)?.unwrap_or_else(|| planned.clone());
            let whole = raced.get(id);
            let Some(n) = whole.or_else(|| nodes.get(id)).cloned() else {
                continue;
            };
            let card = dict!(py, {"id" => card_id(id), "seconds" => seconds.get_item(id)?});
            let more = match whole {
                Some(_) => drawing.raced(&n, &state, race_of(id)?.as_ref())?,
                None => drawing.card(&n, &state)?,
            };
            card.update(more.as_mapping())?;
            if let Some(attempt) = tries.get(id) {
                let own = PyDict::new(py);
                if let Some(saved) = some(&card, "saved_agent")?
                    && py::get(&saved, "missing")?.is_truthy()?
                {
                    // (Its saved agent's own words stay when it cannot be used.)
                    for key in ["who", "state", "detail"] {
                        own.set_item(key, card.as_any().get_item(key)?)?;
                    }
                }
                card.update(attempt.as_mapping())?;
                card.update(own.as_mapping())?;
            } else {
                let mine = machine_of(&put, id, &n)?;
                if !mine.is("") && machine.get(id).is_none_or(|m| **m != mine) {
                    card.set_item("machine", drawing.machine(&mine)?)?;
                }
            }
            if let Some(moves) = back.get(id) {
                let goes = PyList::empty(py);
                for e in moves {
                    let to = card_id(&named(e, "to")?);
                    goes.append(dict!(py, {"to" => to, "words" => self.words(e)?}))?;
                }
                card.set_item("goes_back", goes)?;
            }
            if let Some(on) = into.get(id) {
                let mut only = true;
                for e in on {
                    let when = items(e, "when")?;
                    let usual = |w: &Any<'py>| USUAL.iter().any(|u| is_text(w, u));
                    only &= !when.is_empty() && !when.iter().any(usual);
                }
                if only {
                    card.set_item("only", self.words(&on[0])?)?;
                }
            }
            cards.append(card)?;
        }
        cards.append(dict!(py, {
            "id" => "wf:out",
            "kind" => "io",
            "label" => drawing.say("deliverables")?,
            "line" => drawing.say("for_decision")?,
            "state" => "planned",
        }))?;
        let order = Order {
            drawing: &drawing,
            order: &ordered,
            routes: &routes,
            home,
            raced: &raced,
            nodes: &nodes,
            states: &states,
            route_states,
        };
        let flow = order.flow(&Text::default(), 0)?;
        flow.insert(0, dict!(py, {"card" => "wf:uses"}))?;
        flow.append(dict!(py, {"card" => "wf:out"}))?;
        let body = dict!(py, {"nodes" => cards, "flow" => flow});
        let sorted = dict!(py, {"sort_keys" => true});
        let whole = py
            .import("json")?
            .call_method("dumps", (&body,), Some(&sorted))?;
        let whole = whole.call_method0("encode")?;
        let digest = py.import("hashlib")?.call_method1("sha256", (whole,))?;
        let digest: String = digest.call_method0("hexdigest")?.extract()?;
        let run = format!("plan-{}", &digest[..12]);
        let stands = if live { "running" } else { "planned" };
        let graph = dict!(py, {
            "run_id" => &run,
            "version" => format!("plan:{}", &digest[..12]),
            "nodes" => raw(&body, "nodes")?,
            "flow" => raw(&body, "flow")?,
            "sent_back" => PyList::empty(py),
        });
        let run = dict!(py, {
            "id" => run,
            "status" => stands,
            "phase" => stands,
            "state" => stands,
            "label" => drawing.say(stands)?,
            "running" => live,
            "preview" => !live,
        });
        graph.set_item("run", run)?;
        Ok(graph)
    }
}

// Returns: The routes of workflow ``wf`` as harness/ui/plan_graph.py says them, the caller's own.
#[pyfunction]
fn routes_of<'py>(wf: &Dict<'py>) -> PyResult<Vec<Dict<'py>>> {
    let py = wf.py();
    let all = routes(wf)?;
    let said = all.iter().map(|r| {
        Ok(dict!(py, {
            "id" => &r.id,
            "node" => &r.node,
            "route" => &r.route,
            "label" => &r.label,
            "machine" => &r.machine,
            "depth" => r.depth,
            "lead" => r.lead,
            "nodes" => PyList::new(py, &r.nodes)?,
        }))
    });
    said.collect()
}

// What harness/ui/plan_graph.py calls.
#[pymodule(name = "plan_graph")]
pub mod part {
    #[pymodule_export]
    use super::Graphs;
    #[pymodule_export]
    use super::routes_of;
}
