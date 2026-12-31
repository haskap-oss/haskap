// harness/platform/shared/native/src/host/replan.rs
// Purpose: Changes to a run's plan part way: its workflow (haskap-host/1, as data) with a step put in, left out, done
//   again, changed or split into routes, and where the run goes then; and the way a workflow goes when all goes
//   well, with how long that takes.
// Used by: lib.rs (harness/host/replan.py, whose header says what a change is, and harness/host/step_time.py).

use std::collections::{HashMap, HashSet};

use indexmap::IndexMap;
use pyo3::exceptions::{PyKeyError, PyTypeError};
use pyo3::prelude::*;

use super::workflow::{END, JOIN};
use crate::chars;
use crate::py::Text;
use crate::sum::Sum;
use crate::val::{Dict, Val, below, each_held, each_of, get, get_mut, held, same, text_of, word};

// The nodes that do the plan's work (harness/host/replan.py has the same: a check, a decision and an end are none).
const WORK: [&str; 3] = ["entry", "agent", "extracted"];
// The outcomes of a step that went well.
const WELL: [&str; 3] = ["completed", "accept", "passed"];

// Why a change is not made: its words for the person, or Python's own error.
enum Stop {
    Refused(Text),
    Raised(PyErr),
}

impl From<PyErr> for Stop {
    fn from(error: PyErr) -> Self {
        Stop::Raised(error)
    }
}

type Done<T> = Result<T, Stop>;

// Refuses a change with the words given, as format! takes them (a value as Python's str has it).
macro_rules! refuse {
    ($($part:expr),+ $(,)?) => {{
        let mut why = Text::default();
        $(why.push($part);)+
        return Err(Stop::Refused(why))
    }};
}

// How many a workflow may have (harness/host/workflow.py has each, by its name there).
#[derive(FromPyObject)]
#[pyo3(from_item_all)]
struct Bounds {
    routes: usize,
    steps: i64,
    usual_steps: i64,
}

// Returns: ``of[key]``. Errors: Python's KeyError.
fn must<'a>(of: &'a Val, key: &str) -> PyResult<&'a Val> {
    let found = get(held(of)?, key);
    found.ok_or_else(|| PyKeyError::new_err(key.to_owned()))
}

// Returns: The list ``of[key]``. Errors: Python's own.
fn all<'a>(of: &'a Val, key: &str) -> PyResult<&'a [Val]> {
    match must(of, key)? {
        Val::List(l) => Ok(l),
        _ => Err(PyTypeError::new_err("a workflow's parts are a list")),
    }
}

fn all_mut<'a>(of: &'a mut Dict, key: &str) -> PyResult<&'a mut Vec<Val>> {
    match get_mut(of, key) {
        Some(Val::List(l)) => Ok(l),
        _ => Err(PyTypeError::new_err("a workflow's parts are a list")),
    }
}

fn is_work(node: &Val) -> bool {
    let kind = node.get("type").and_then(Val::text);
    kind.is_some_and(|k| WORK.iter().any(|w| w.as_bytes() == k))
}

// Returns: The place of node ``id`` in ``wf``.
fn place(wf: &Val, id: &Val) -> PyResult<Option<usize>> {
    let is = |n: &Val| n.get("id").map_or(*id == Val::None, |i| same(i, id));
    Ok(all(wf, "nodes")?.iter().position(is))
}

fn node<'a>(wf: &'a Val, id: &Val) -> PyResult<Option<&'a Val>> {
    Ok(place(wf, id)?.map(|i| &all(wf, "nodes").unwrap_or(&[])[i]))
}

// Returns: Node ``id`` of ``wf``. Errors: Python's own for one that is not there.
fn there<'a>(wf: &'a Val, id: &Val) -> PyResult<&'a Val> {
    node(wf, id)?.ok_or_else(|| PyTypeError::new_err("'NoneType' object is not subscriptable"))
}

// Returns: The place of step ``id`` of ``wf``, which is to be ``what``.
fn work(wf: &Val, id: &Val, what: &str) -> Done<usize> {
    match place(wf, id)? {
        Some(i) if is_work(&all(wf, "nodes")?[i]) => Ok(i),
        _ => {
            let id = if id.truthy() {
                text_of(id)?
            } else {
                "nothing".into()
            };
            refuse!(id, " is not a step of this plan, so it cannot be ", what)
        }
    }
}

// Returns: (the places of the edges taken from step ``id`` when it went well, of those taken otherwise).
fn ways(wf: &Val, id: &Val) -> PyResult<(Vec<usize>, Vec<usize>)> {
    let edges = all(wf, "edges")?;
    let mut mine = Vec::new();
    for (i, e) in edges.iter().enumerate() {
        held(e)?;
        if e.get("from").map_or(*id == Val::None, |f| same(f, id)) {
            mine.push(i);
        }
    }
    let mut well = Vec::new();
    for i in &mine {
        let when = each_of(edges[*i].get("when"))?;
        if when.iter().any(|w| WELL.iter().any(|x| w.is(x))) {
            well.push(*i);
        }
    }
    if well.is_empty() {
        let always = |i: &&usize| !edges[**i].get("when").is_some_and(Val::truthy);
        well = mine.iter().filter(always).copied().collect();
    }
    mine.retain(|i| !well.contains(i));
    Ok((well, mine))
}

// Returns: The step (or end) workflow ``wf`` goes on to from ``id`` when it went well.
fn onward(wf: &Val, id: &Val) -> PyResult<Val> {
    match ways(wf, id)?.0.first() {
        Some(i) => Ok(Val::Str(text_of(must(&all(wf, "edges")?[*i], "to")?)?)),
        None => Ok(Val::str(END)),
    }
}

// Returns: The separate parts of the flow node ``n`` holds: its routes, or the members of its team.
fn parts(n: &Val) -> PyResult<Vec<&Val>> {
    let routes = n.get("routes").filter(|r| r.truthy());
    each_held(routes.or(n.get("team")))
}

// Returns: ``wf``'s steps still to run, in the order they would run from ``next``: their ids.
fn remaining(wf: &Val, next: &Val, depth: usize) -> PyResult<Vec<Val>> {
    let depth = below(depth)?;
    let (mut out, mut at): (Vec<Val>, Val) = (Vec::new(), next.clone());
    while at.truthy() && !at.is(END) && !out.iter().any(|i| same(i, &at)) {
        let Some(n) = node(wf, &at)? else { break };
        // (A routes node's own steps, route after route, are still to run as well; so are those of the team an
        // agent leads, after it.)
        let mut here = Vec::new();
        for r in parts(n)? {
            here.extend(remaining(wf, must(r, "start")?, depth)?);
        }
        let lead = n.get("team").is_some_and(Val::truthy);
        here.insert(if lead { 0 } else { here.len() }, at.clone());
        here.retain(|i| !out.iter().any(|o| same(o, i)));
        out.extend(here);
        at = onward(wf, &at)?;
    }
    let mut left = Vec::new();
    for i in out {
        if is_work(there(wf, &i)?) {
            left.push(i);
        }
    }
    Ok(left)
}

// ------------------------------------------------------------------ how long a workflow takes

struct Clock<'a> {
    wf: &'a Val,
    nodes: IndexMap<Text, &'a Val>,
    seconds: HashMap<Text, f64>,
    // Routes are taken one after another, not at the same time.
    in_a_row: bool,
    seen: HashSet<Text>,
}

impl Clock<'_> {
    fn walk(&mut self, start: Text, depth: usize) -> PyResult<f64> {
        let depth = below(depth)?;
        let (mut out, mut at) = (0.0, start);
        while let Some(n) = self.nodes.get(&at).copied() {
            if !self.seen.insert(at.clone()) {
                break;
            }
            let own = self.seconds.get(&at).copied().unwrap_or(0.0);
            let mut inner = vec![0.0];
            for r in parts(n)? {
                inner.push(self.walk(text_of(must(r, "start")?)?, depth)?);
            }
            let inner = if self.in_a_row {
                inner.into_iter().collect::<Sum>().total()
            } else {
                inner
                    .into_iter()
                    .fold(0.0, |a, b| if b > a { b } else { a })
            };
            let lead = n.get("team").is_some_and(Val::truthy);
            out += if !lead {
                own + inner
            } else if inner > own {
                inner
            } else {
                own
            };
            at = text_of(&onward(self.wf, &Val::Str(at))?)?;
        }
        Ok(out)
    }
}

// ------------------------------------------------------------------ the changes

fn set(of: &mut Val, key: &str, value: Val) {
    if let Val::Dict(d) = of {
        d.insert(key.into(), value);
    }
}

fn drop(of: &mut Val, key: &str) {
    if let Val::Dict(d) = of {
        d.shift_remove(&crate::val::Key(key.as_bytes()));
    }
}

fn dict<const N: usize>(all: [(&str, Val); N]) -> Val {
    Val::Dict(all.into_iter().map(|(k, v)| (k.into(), v)).collect())
}

fn when(outcome: &str) -> Val {
    Val::List(vec![Val::str(outcome)])
}

fn edge(from: &Val, to: &Val, taken: Option<Val>) -> Val {
    let mut out = dict([("from", from.clone()), ("to", to.clone())]);
    if let Some(taken) = taken {
        set(&mut out, "when", taken);
    }
    out
}

// Returns: The items of ``value or []``, as Python spreads them into a list. Errors: Python's TypeError.
fn spread(value: Option<&Val>) -> PyResult<Vec<Val>> {
    Ok(match value {
        Some(Val::Str(s)) => {
            let text: &[u8] = s.as_ref();
            chars::each(text)
                .map(|(i, c)| {
                    let mut one = Vec::new();
                    chars::push(&mut one, c);
                    debug_assert!(text[i..].starts_with(&one));
                    Val::str(one)
                })
                .collect()
        }
        Some(Val::Dict(d)) => d.keys().cloned().map(Val::Str).collect(),
        other => each_of(other)?.to_vec(),
    })
}

// Returns: Whether ``id`` is among the items ``of`` has under ``key``.
fn names(of: &Val, key: &str, id: &Val) -> bool {
    let all = of.get(key).and_then(Val::list);
    all.is_some_and(|l| l.iter().any(|i| same(i, id)))
}

// A plan as it is being changed.
struct Plan<'a, 'py> {
    wf: Val,
    // The step that ended, the nodes that have run, and the steps of its own route (None outside one).
    at: Val,
    trail: Vec<Val>,
    own: Option<Vec<Val>>,
    // Where the run goes now.
    route: Val,
    // The step last put in after each one: the next put in after the same one follows it, so they run in the order given.
    last: Vec<(Val, Val)>,
    bounds: Bounds,
    // What gives the routes each step of a workflow is in (none of one that is not sound).
    routes: &'a Bound<'py, PyAny>,
}

impl Plan<'_, '_> {
    fn part(&mut self, key: &str) -> PyResult<&mut Vec<Val>> {
        match &mut self.wf {
            Val::Dict(d) => all_mut(d, key),
            _ => Err(PyTypeError::new_err("a workflow is a dict")),
        }
    }

    fn ran(&self, id: &Val) -> bool {
        self.trail.iter().any(|i| same(i, id))
    }

    fn ids(&self) -> PyResult<Vec<Val>> {
        let nodes = all(&self.wf, "nodes")?.iter();
        nodes.map(|n| must(n, "id").cloned()).collect()
    }

    // Lets the run take ``more`` steps than it could.
    fn longer(&mut self, more: usize) -> PyResult<()> {
        let now = match self.wf.get("max_steps").filter(|n| n.truthy()) {
            Some(Val::Int(n)) => *n,
            Some(other) => Python::attach(|py| {
                let int = py.get_type::<pyo3::types::PyInt>();
                int.call1((other,))?.extract()
            })?,
            None => self.bounds.usual_steps,
        };
        let most = now.saturating_add(more as i64).min(self.bounds.steps);
        set(&mut self.wf, "max_steps", Val::Int(most));
        Ok(())
    }

    // Returns: Where the run goes when ``id`` fails: its own such edge's, else a blocked end's.
    fn failure(&mut self, id: &Val) -> PyResult<Val> {
        if let Some(i) = ways(&self.wf, id)?.1.last() {
            return Ok(Val::Str(text_of(must(
                &all(&self.wf, "edges")?[*i],
                "to",
            )?)?));
        }
        for n in all(&self.wf, "nodes")? {
            if must(n, "type")?.is("end")
                && n.get("outcome").is_some_and(|o| o.is("external_blocker"))
            {
                return Ok(must(n, "id")?.clone());
            }
        }
        let end = Val::str("blocked");
        let blocked = dict([
            ("id", end.clone()),
            ("type", Val::str("end")),
            ("outcome", Val::str("external_blocker")),
            (
                "detail",
                Val::str("A step of the plan could not finish: it failed or was stopped."),
            ),
        ]);
        self.part("nodes")?.push(blocked);
        Ok(end)
    }

    // Puts ``c``'s node in after its step, or right after the one that ended when that one is not to come any more
    //   (behind it, the run would never get there); behind the ones put in there before it.
    fn add(&mut self, c: &Val) -> Done<()> {
        let mut new = match c.get("node") {
            Some(n) if n.truthy() => n.clone(),
            _ => Val::Dict(Dict::new()),
        };
        held(&new)?;
        if !is_work(&new) || !new.get("id").is_some_and(Val::truthy) {
            refuse!("a step put in needs an entry or an agent");
        }
        let taken = self.ids()?;
        let is_taken = |id: &Val| taken.iter().any(|t| same(t, id));
        let whole = text_of(must(&new, "id")?)?;
        let mut k = 2;
        while is_taken(must(&new, "id")?) {
            let mut id = Text::part(chars::cut(whole.as_ref(), 44));
            id.push(format!("-{k}"));
            set(&mut new, "id", Val::Str(id));
            k += 1;
        }
        let id = must(&new, "id")?.clone();
        let mut asked = Val::Str(text_of(match c.get("after") {
            Some(a) if a.truthy() => a,
            _ => &self.at,
        })?);
        let Some(of) = node(&self.wf, &asked)? else {
            refuse!(
                text_of(&asked)?,
                " is not a step of this plan, so nothing is put in after it"
            )
        };
        let left = remaining(&self.wf, &self.route, 0)?;
        let later = left.iter().any(|i| same(i, &asked));
        if !later && is_work(of) {
            asked = self.at.clone();
        }
        let before = self.last.iter().find(|(of, _)| same(of, &asked));
        let after = before.map_or_else(|| asked.clone(), |(_, last)| last.clone());
        let here = there(&self.wf, &after)?;
        let after_check = must(here, "type")?.is("check");
        let to = if after_check {
            // After Haskap's checks did not pass: it mends the work, and they run once more.
            after.clone()
        } else if is_work(here) || here.get("type").is_some_and(|t| t.is("routes")) {
            // (After routes that ran at the same time: once their work is together.)
            onward(&self.wf, &after)?
        } else {
            refuse!("nothing is put in after ", text_of(&after)?)
        };
        let bad = self.failure(&after)?;
        if !after_check {
            for i in ways(&self.wf, &after)?.0 {
                set(&mut self.part("edges")?[i], "to", id.clone());
            }
        }
        let mut inputs: Vec<Val> = Vec::new();
        let given = spread(new.get("inputs"))?.into_iter();
        for i in given.chain([asked.clone(), after.clone()]) {
            if (same(&i, &id) || is_taken(&i)) && !inputs.iter().any(|x| same(x, &i)) {
                inputs.push(i);
            }
        }
        set(&mut new, "inputs", Val::List(inputs));
        let check = new.get("check").is_some_and(Val::truthy);
        self.part("nodes")?.push(new);
        let well = when(if check { "passed" } else { "completed" });
        let on = [edge(&id, &to, Some(well)), edge(&id, &bad, None)];
        let edges = self.part("edges")?;
        edges.extend(on);
        if after_check {
            // (Its way in, taken now by the run's new route; if the checks fail again, once more.)
            let first = edges
                .iter()
                .position(|e| e.get("from").is_some_and(|f| same(f, &after)));
            let mut way = edge(&after, &id, Some(when("failed")));
            set(&mut way, "max", Val::Int(1));
            edges.insert(first.unwrap_or(0), way);
        }
        // Haskap's checks and the person's decision look at what it made too.
        for n in self.part("nodes")? {
            let kind = must(n, "type")?;
            if kind.is("person") || kind.is("check") && !check {
                let mut of = spread(n.get("of"))?;
                of.push(id.clone());
                set(n, "of", Val::List(of));
            }
        }
        self.longer(2)?;
        self.last.retain(|(of, _)| !same(of, &asked));
        self.last.push((asked, id.clone()));
        if same(&after, &self.at) && !later {
            self.route = id;
        }
        Ok(())
    }

    // Leaves step ``id`` out.
    fn leave_out(&mut self, id: &Val) -> Done<()> {
        let i = work(&self.wf, id, "left out")?;
        if self.ran(id) {
            refuse!(text_of(id)?, " has run already, so it is not left out");
        }
        let nodes = all(&self.wf, "nodes")?;
        if nodes[i].get("team").is_some_and(Val::truthy) {
            refuse!(text_of(id)?, " leads a team: change what it does instead");
        }
        let mut left = None;
        for n in nodes {
            must(n, "type")?;
            if is_work(n) && !same(must(n, "id")?, id) {
                left = Some(must(n, "id")?.clone());
            }
        }
        let Some(left) = left else {
            refuse!("it is the plan's only step")
        };
        let to = onward(&self.wf, id)?;
        let started = self.starts(id)?;
        if !started.is_empty() && to.is(JOIN) {
            refuse!(
                text_of(id)?,
                " is the only step of its route or of its member of a team: change what it does instead"
            );
        }
        self.start_at(&started, &to)?;
        self.lead_to(id, &to)?;
        self.part("nodes")?
            .retain(|n| !n.get("id").is_some_and(|i| same(i, id)));
        let gone = |of: &mut Val, key: &str| {
            if names(of, key, id) {
                let mut kept = of.get(key).and_then(Val::list).unwrap_or(&[]).to_vec();
                kept.retain(|i| !same(i, id));
                set(of, key, Val::List(kept));
            }
        };
        for n in self.part("nodes")? {
            gone(n, "inputs");
            gone(n, "of");
            if let Val::Dict(d) = n
                && let Some(check @ Val::Dict(_)) = get_mut(d, "check")
            {
                gone(check, "of");
            }
            let kind = must(n, "type")?;
            if (kind.is("check") || kind.is("person")) && !n.get("of").is_some_and(Val::truthy) {
                set(n, "of", Val::List(vec![left.clone()]));
            }
        }
        if same(&self.route, id) {
            self.route = to;
        }
        Ok(())
    }

    // Returns: The places of the routes (or members of a team) that start at step ``id``: (node, key, part).
    fn starts(&self, id: &Val) -> PyResult<Vec<(usize, &'static str, usize)>> {
        let mut out = Vec::new();
        for (i, n) in all(&self.wf, "nodes")?.iter().enumerate() {
            let routes = n.get("routes").is_some_and(Val::truthy);
            let key = if routes { "routes" } else { "team" };
            for (k, r) in parts(n)?.into_iter().enumerate() {
                if same(must(r, "start")?, id) {
                    out.push((i, key, k));
                }
            }
        }
        Ok(out)
    }

    // Has the parts at ``places`` start at ``to``.
    fn start_at(&mut self, places: &[(usize, &str, usize)], to: &Val) -> PyResult<()> {
        let nodes = self.part("nodes")?;
        for (i, key, k) in places {
            if let Val::Dict(n) = &mut nodes[*i] {
                set(&mut all_mut(n, key)?[*k], "start", to.clone());
            }
        }
        Ok(())
    }

    // Takes the edges out of step ``id`` away, and has what led to it lead to ``to``.
    fn lead_to(&mut self, id: &Val, to: &Val) -> PyResult<()> {
        let edges = self.part("edges")?;
        edges.retain(|e| !e.get("from").is_some_and(|f| same(f, id)));
        for e in edges {
            if e.get("to").is_some_and(|t| same(t, id)) {
                set(e, "to", to.clone());
            }
        }
        if self.wf.get("start").is_some_and(|s| same(s, id)) {
            set(&mut self.wf, "start", to.clone());
        }
        Ok(())
    }

    // Has ``c``'s step done again, told why (one in a route only while that runs).
    fn again(&mut self, c: &Val) -> Done<()> {
        let id = Val::Str(text_of(match c.get("step") {
            Some(s) if s.truthy() => s,
            _ => &self.at,
        })?);
        let said = word(c.get("note"))?;
        let note = chars::strip(said.as_ref());
        let i = work(&self.wf, &id, "done again")?;
        if !self.ran(&id) {
            refuse!(text_of(&id)?, " has not run yet: change it instead");
        }
        let under: Vec<(Val, Val)> = self
            .routes
            .call1((&self.wf,))?
            .call_method0("items")?
            .try_iter()?
            .map(|one| one?.extract())
            .collect::<PyResult<_>>()?;
        let of = |id: &Val| under.iter().find(|(k, _)| same(k, id)).map(|(_, r)| r);
        if let Some(routes) = of(&id) {
            let own = self.own.iter().flatten().any(|i| same(i, &id));
            if !own || of(&self.at) != Some(routes) {
                refuse!(
                    text_of(&id)?,
                    " ran in a route beside others or on a team, whose work is together now: put a step in after \
                     them that does what is missing, or have the step that led the team done again"
                );
            }
        }
        if note.is_empty() {
            refuse!("say what the step should do differently this time");
        }
        let was = &all(&self.wf, "nodes")?[i];
        let mut task = word(was.get("task"))?;
        task.push("\n\nThis step is done again: ");
        task.push(note);
        let given = spread(was.get("inputs"))?;
        let ended = !same(&self.at, &id)
            && !given.iter().any(|i| same(i, &self.at))
            && !must(there(&self.wf, &self.at)?, "type")?.is("end");
        let at = self.at.clone();
        let node = &mut self.part("nodes")?[i];
        set(node, "task", Val::str(chars::strip(task.as_ref())));
        if ended {
            set(node, "inputs", Val::List([given, vec![at]].concat()));
        }
        let more = 1 + remaining(&self.wf, &id, 0)?.len();
        self.longer(more)?;
        self.route = id;
        Ok(())
    }

    // Changes what ``c``'s step, still to run, does or the model it runs on.
    fn change(&mut self, c: &Val) -> Done<()> {
        let id = Val::Str(word(c.get("step"))?);
        let i = work(&self.wf, &id, "changed")?;
        if self.ran(&id) {
            refuse!(
                text_of(&id)?,
                " has run already: have it done again instead"
            );
        }
        let (does, model) = (word(c.get("does"))?, word(c.get("model"))?);
        let does = chars::strip(does.as_ref());
        let model = chars::strip(model.as_ref());
        if does.is_empty() && model.is_empty() {
            refuse!("say what the step does now, or the model it runs on");
        }
        let node = &mut self.part("nodes")?[i];
        if !does.is_empty() {
            let task = word(node.get("task"))?;
            set(node, "task", Val::Str(told(task.as_ref(), does)));
            set(node, "label", Val::str(does));
            drop(node, "title");
            drop(node, "minutes");
        }
        if !model.is_empty() {
            set(node, "model", Val::str(model));
        }
        Ok(())
    }

    // Puts routes that run at the same time in the place of ``c``'s step, still to run: each its own steps in order,
    //   given what that step was given; what took its result takes all of theirs.
    fn split(&mut self, c: &Val) -> Done<()> {
        let id = Val::Str(word(c.get("step"))?);
        let i = work(&self.wf, &id, "split")?;
        if self.ran(&id) {
            refuse!(text_of(&id)?, " has run already, so it is not split");
        }
        let old = all(&self.wf, "nodes")?[i].clone();
        if old.get("team").is_some_and(Val::truthy) {
            refuse!(
                text_of(&id)?,
                " leads a team, which splits the work already"
            );
        }
        let has = |r: &&Val| r.dict().is_some() && r.get("nodes").is_some_and(Val::truthy);
        let ways: Vec<&Val> = each_of(c.get("routes"))?.iter().filter(has).collect();
        if !(2..=self.bounds.routes).contains(&ways.len()) {
            refuse!(
                "split a step into 2 to ",
                self.bounds.routes.to_string(),
                " routes, each with a step"
            );
        }
        let (to, bad) = (onward(&self.wf, &id)?, self.failure(&id)?);
        let mut taken = self.ids()?;
        // Returns: ``base``, or it with a number, as no node is called yet.
        let mut fresh = |base: Text| {
            let (mut out, mut k) = (Text::part(chars::cut(base.as_ref(), 44)), 2);
            while taken.iter().any(|t| t.text() == Some(out.as_ref())) {
                out = Text::part(chars::cut(base.as_ref(), 40));
                out.push(format!("-{k}"));
                k += 1;
            }
            taken.push(Val::Str(out.clone()));
            Val::Str(out)
        };
        let name = text_of(&id)?;
        let mut base: Text = "routes-".into();
        base.push(&name);
        let fork = fresh(base);
        let mut routes = Vec::new();
        let mut new: Vec<Val> = Vec::new();
        for (k, way) in (1..).zip(ways) {
            let mut before: Option<Val> = None;
            for x in spread(way.get("nodes"))? {
                held(&x)?;
                let mut step = x;
                if !is_work(&step) {
                    refuse!("a route's step needs an entry or an agent");
                }
                let mut base = name.clone();
                base.push(format!("-{k}"));
                let here = fresh(base);
                set(&mut step, "id", here.clone());
                let place = old.get("workspace").filter(|w| w.truthy()).cloned();
                set(&mut step, "workspace", place.unwrap_or(Val::str("shared")));
                let mut given = spread(old.get("inputs"))?;
                given.extend(before.clone());
                set(&mut step, "inputs", Val::List(given));
                if let Some(before) = &before {
                    self.part("edges")?.extend([
                        edge(before, &here, Some(when("completed"))),
                        edge(before, &bad, None),
                    ]);
                } else {
                    let title = word(way.get("title"))?;
                    routes.push(dict([
                        ("id", Val::str(format!("r{k}"))),
                        ("title", Val::str(chars::cut(title.as_ref(), 80))),
                        ("start", here.clone()),
                    ]));
                }
                self.part("nodes")?.push(step);
                new.push(here.clone());
                before = Some(here);
            }
            let last = before.unwrap_or(Val::str(""));
            self.part("edges")?.extend([
                edge(&last, &Val::str(JOIN), Some(when("completed"))),
                edge(&last, &bad, None),
            ]);
        }
        // What led to the step, or took its result, has the routes in its place.
        self.lead_to(&id, &fork)?;
        let started = self.starts(&id)?;
        self.start_at(&started, &fork)?;
        let nodes = self.part("nodes")?;
        nodes.retain(|n| !n.get("id").is_some_and(|i| same(i, &id)));
        nodes.push(dict([
            ("id", fork.clone()),
            ("type", Val::str("routes")),
            ("routes", Val::List(routes)),
        ]));
        let instead = |of: &mut Val, key: &str| {
            if names(of, key, &id) {
                let was = of.get(key).and_then(Val::list).unwrap_or(&[]);
                let mut now = Vec::new();
                for x in was {
                    if same(x, &id) {
                        now.extend(new.iter().cloned());
                    } else {
                        now.push(x.clone());
                    }
                }
                set(of, key, Val::List(now));
            }
        };
        for n in nodes {
            instead(n, "inputs");
            instead(n, "of");
            if let Val::Dict(d) = n
                && let Some(check @ Val::Dict(_)) = get_mut(d, "check")
            {
                instead(check, "inputs");
                instead(check, "of");
            }
        }
        self.part("edges")?.extend([
            edge(&fork, &to, Some(when("completed"))),
            edge(&fork, &bad, None),
        ]);
        self.longer(new.len() + 1)?;
        if same(&self.route, &id) {
            self.route = fork;
        }
        Ok(())
    }
}

// Returns: Task ``task`` telling its step to do ``does`` now: in place of what it said the step does (from "This step: "
//   to the end of that paragraph), else at its end.
fn told(task: &[u8], does: &[u8]) -> Text {
    const THIS: &[u8] = b"This step: ";
    if let Some(i) = chars::find(task, THIS) {
        let from = i + THIS.len();
        let end = chars::find(&task[from..], b"\n\n").map_or(task.len(), |n| from + n);
        return Text::part(&[&task[..from], does, &task[end..]].concat());
    }
    let whole = [task, b"\n\n", THIS, does].concat();
    Text::part(chars::strip(&whole))
}

#[pymodule(name = "replan")]
pub mod part {
    use super::*;

    #[pyfunction]
    fn onward(wf: Val, step: Val) -> PyResult<Val> {
        super::onward(&wf, &step)
    }

    #[pyfunction]
    fn remaining(wf: Val, next: Val) -> PyResult<Vec<Val>> {
        super::remaining(&wf, &next, 0)
    }

    // Returns: How long workflow ``wf`` takes from its start, each step taking ``seconds``.
    #[pyfunction]
    fn total(wf: Val, seconds: HashMap<Text, f64>, in_a_row: bool) -> PyResult<f64> {
        let mut nodes = IndexMap::new();
        for n in each_of(wf.get("nodes"))?
            .iter()
            .filter(|n| n.dict().is_some())
        {
            nodes.insert(text_of(n.get("id").unwrap_or(&Val::None))?, n);
        }
        let start = word(wf.get("start"))?;
        let mut clock = Clock {
            wf: &wf,
            nodes,
            seconds,
            in_a_row,
            seen: HashSet::new(),
        };
        clock.walk(start, 0)
    }

    type Made = (Option<Text>, Option<(Val, Val)>);

    // Returns: (why ``changes`` are not made or None, (the new workflow, where the run goes now) or None).
    #[pyfunction]
    #[allow(clippy::too_many_arguments)]
    fn replan(
        wf: Val,
        at: Val,
        next: Val,
        trail: Vec<Val>,
        changes: Vec<Val>,
        own: Option<Vec<Val>>,
        bounds: Bounds,
        routes: &Bound<'_, PyAny>,
    ) -> PyResult<Made> {
        let mut plan = Plan {
            wf,
            at,
            trail,
            own,
            route: next,
            last: Vec::new(),
            bounds,
            routes,
        };
        match all_of(&mut plan, &changes) {
            Ok(()) => Ok((None, Some((plan.wf, plan.route)))),
            Err(Stop::Refused(why)) => Ok((Some(why), None)),
            Err(Stop::Raised(error)) => Err(error),
        }
    }

    fn all_of(plan: &mut Plan<'_, '_>, changes: &[Val]) -> Done<()> {
        let at = plan.at.clone();
        let apart = |plan: &Plan<'_, '_>, id: &Val| {
            let own = plan.own.as_ref();
            own.is_some_and(|own| !own.iter().any(|i| same(i, id)))
        };
        if apart(plan, &at) {
            refuse!(text_of(&at)?, " is no longer in that route");
        }
        if changes.is_empty() {
            refuse!("say what changes");
        }
        let mut again = 0;
        for c in changes {
            again += usize::from(get(held(c)?, "kind").is_some_and(|k| k.is("redo")));
        }
        if again > 1 {
            refuse!("do one step again at a time");
        }
        for c in changes {
            let kind = c.get("kind").unwrap_or(&Val::None);
            let on = c.get(if kind.is("add") { "after" } else { "step" });
            let on = Val::Str(text_of(on.filter(|o| o.truthy()).unwrap_or(&at))?);
            if apart(plan, &on) {
                refuse!(
                    text_of(&on)?,
                    " is not in this route, and the routes beside it are still at work: change this route's own \
                     steps, or leave a note"
                );
            }
            match kind.text() {
                Some(b"add") => plan.add(c)?,
                Some(b"drop") => plan.leave_out(&Val::Str(word(c.get("step"))?))?,
                Some(b"redo") => plan.again(c)?,
                Some(b"change") => plan.change(c)?,
                Some(b"split") => plan.split(c)?,
                _ => {
                    let said =
                        Python::attach(|py| kind.into_pyobject(py)?.repr()?.extract::<Text>())?;
                    refuse!(
                        said,
                        " is not a change; one of: add, drop, redo, change, split"
                    )
                }
            }
        }
        Ok(())
    }
}
