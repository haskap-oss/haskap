// harness/platform/shared/native/src/entries/entry_graph.rs
// Purpose: An entry's own steps, drawn by hand in its manifest (its `graph:` section): what a step, a row, a
//   round and a move are, and what a graph is refused for. The graph object the page draws from them is
//   harness/entries/entry_graph.py's.
// Used by: entries/manifest.rs (EntryManifest.graph), harness/entries/entry_graph.py.

use std::collections::{HashMap, HashSet};
use std::sync::Arc;

use pyo3::prelude::*;

use super::rules::{line, list, named, repr, says, twice};
use crate::model::kinds::Limits;
use crate::model::{Cx, Kind, List, Map, Model, OneOf, Sound, Str, Texts, Value};
use crate::{bad, models, words};

// The edge target that leaves the entry's own steps for Haskap's checks.
pub const END: &str = "end";
// The longest label of a step that repeats (drawn under its card, in its loop box).
pub const REPEAT_WORDS: usize = 36;

words! {
    StepKind: "agent", "tool", "check";
}

models! {
    in "harness.entries.entry_graph", by_name true;

    // One of the entry's own steps.
    Step {
        id: Str => step_id;
        // agent: one of the project's agents (or its agent at one stage of its work); tool: a
        // program step of the project's own (a build, a render, an export); check: the project's
        // own check of its work.
        kind: OneOf<StepKind>;
        label: Str;
        // What it does, in a sentence (the step's details on the graph).
        does: Str = "";
        // A short line on its card; an agent's default is "<entry name>'s own step".
        note: Str = "";
        // It runs only on this condition: the rule in a sentence ("When ..."), and its short form
        // on the card (default: the rule as "If ...").
        when: Str = "";
        when_tag: Str = "";
    }

    // One stage: its steps, side by side.
    Row {
        id: Str => row_id;
        label: Str;
        steps: List<Arc<Step>>;
    }

    // Rounds over consecutive rows (rows), or one step repeated on its own (repeats: its id, a
    // part at a time, a try again): "Up to N rounds" ("Up to N times") when the project bounds them
    // (rounds), else its own words for when they end (label).
    Loop {
        id: Str => loop_id;
        rows: List<Str> = ();
        repeats: Str = "";
        rounds: Option<i64> = None, ge 2, le 100;
        label: Str = "";
    } + {
        #[getter]
        fn title(slf: &Bound<'_, Self>) -> PyResult<String> {
            Ok(data::<super::Loop>(slf)?.title())
        }
    }

    // A move from one step to the next (to: one step, several, or "end"); back: a move to an
    // earlier step within rounds, with its reason as the label.
    Edge {
        from_ as "from": Str;
        to: Steps;
        label: Str = "";
        back: bool = false;
    }

    // The entry's own steps: rows in order, rounds over some of them, and the moves between steps.
    // A step no move reaches is where the entry starts (after what it uses); a step with no move
    // on leads to Haskap's checks, as does a move to "end". A step whose only moves are back into
    // its round leads nowhere else (an agent's tool, back to the agent each time), so from every
    // step some way must lead on to the end.
    Flow {
        rows: List<Arc<Row>>;
        loops: List<Arc<Loop>> = ();
        edges: List<Arc<Edge>> = ();
    } + {
        // Returns: The ids of its steps in row order.
        fn step_ids(slf: &Bound<'_, Self>) -> PyResult<Vec<String>> {
            let it = data::<super::Flow>(slf)?;
            Ok(super::steps(&it.rows).map(|s| s.id.to_string()).collect())
        }
    }

    // The section: a shared default, and a whole graph of their own for the entry points that
    // work differently (by entry point id).
    Graph {
        rows: List<Arc<Row>>;
        loops: List<Arc<Loop>> = ();
        edges: List<Arc<Edge>> = ();
        entry_points: Map<Arc<Flow>> = ();
    } + {
        // Returns: The ids of its steps in row order.
        fn step_ids(slf: &Bound<'_, Self>) -> PyResult<Vec<String>> {
            let it = data::<super::Graph>(slf)?;
            Ok(super::steps(&it.rows).map(|s| s.id.to_string()).collect())
        }

        // Returns: The flow drawn for entry point ``point_id``.
        fn flow<'py>(slf: &Bound<'py, Self>, point_id: &str) -> PyResult<Bound<'py, PyAny>> {
            use crate::model::Fields;
            match data::<super::Graph>(slf)?.entry_points.get(point_id) {
                Some(own) => super::Flow::object(slf.py(), own.clone()),
                None => Ok(slf.clone().into_any()),
            }
        }
    }
}

// The steps a move goes to: one is written as itself.
#[derive(Clone, PartialEq)]
pub struct Steps(pub List<Str>);

impl Kind for Steps {
    fn read(cx: &mut Cx, given: &Value, limits: Limits) -> PyResult<Option<Self>> {
        let one = match given {
            Value::Text(_) => Some(Value::Tuple([given.clone()].into())),
            _ => None,
        };
        Ok(List::read(cx, one.as_ref().unwrap_or(given), limits)?.map(Steps))
    }

    fn anew(&self, texts: &mut Texts) -> Self {
        Steps(self.0.anew(texts))
    }

    fn give(&self, py: Python<'_>) -> PyResult<Py<PyAny>> {
        self.0.give(py)
    }

    fn dump(&self, py: Python<'_>, how: crate::model::How) -> PyResult<Py<PyAny>> {
        self.0.dump(py, how)
    }

    fn typing(py: Python<'_>) -> PyResult<Py<PyAny>> {
        List::<Str>::typing(py)
    }
}

fn is_name(v: &str, what: &str) -> Sound {
    if !named(line(v), "a-z0-9", "a-z0-9-", 41) {
        bad!(
            "{what} {} must be lower-case letters, digits and dashes",
            repr(v)
        );
    }
    Ok(())
}

fn step_id(v: &Str) -> Sound {
    if &**v == END {
        bad!("a step cannot be called 'end' (the way out to Haskap's checks)");
    }
    is_name(v, "step id")
}

fn row_id(v: &Str) -> Sound {
    is_name(v, "row id")
}

fn loop_id(v: &Str) -> Sound {
    is_name(v, "loop id")
}

impl Model for Step {
    fn check(&self) -> Sound {
        if !says(&self.label) {
            bad!("step {} needs a label", repr(&self.id));
        }
        if !self.when_tag.is_empty() && self.when.is_empty() {
            bad!(
                "step {}: when_tag is the short form of its when",
                repr(&self.id)
            );
        }
        Ok(())
    }
}

impl Model for Row {
    fn check(&self) -> Sound {
        if self.steps.is_empty() {
            bad!("row {} has no steps", repr(&self.id));
        }
        if !says(&self.label) {
            bad!("row {} needs a label", repr(&self.id));
        }
        Ok(())
    }
}

impl Loop {
    fn title(&self) -> String {
        if says(&self.label) {
            return self.label.trim_matches(crate::py::is_space).into();
        }
        let n = self.rounds.map_or("None".into(), |n| n.to_string());
        let what = if self.repeats.is_empty() {
            "rounds"
        } else {
            "times"
        };
        format!("Up to {n} {what}")
    }
}

impl Model for Loop {
    fn check(&self) -> Sound {
        let (id, repeats) = (repr(&self.id), !self.repeats.is_empty());
        if !self.rows.is_empty() && repeats {
            bad!("loop {id} is rounds over rows or one step repeated (repeats), not both");
        }
        if self.rows.is_empty() && !repeats {
            bad!("loop {id} names no rows (or the step it repeats)");
        }
        if self.rounds.is_none() && !says(&self.label) {
            let what = if repeats { "times" } else { "rounds" };
            bad!("loop {id} says how many {what} (rounds) or when they end (label)");
        }
        if repeats && self.title().chars().count() > REPEAT_WORDS {
            bad!(
                "loop {id}: a repeat's label is drawn round its card, so keep it to {REPEAT_WORDS} characters (the rest goes in the step's does)"
            );
        }
        Ok(())
    }
}

impl Model for Edge {}

impl Model for Flow {
    fn check(&self) -> Sound {
        coherent(&self.rows, &self.loops, &self.edges)
    }
}

impl Model for Graph {
    fn check(&self) -> Sound {
        coherent(&self.rows, &self.loops, &self.edges)
    }
}

type Rows = List<Arc<Row>>;

pub fn steps(rows: &Rows) -> impl Iterator<Item = &Step> {
    rows.iter().flat_map(|r| r.steps.iter().map(|s| &**s))
}

impl Graph {
    // Returns: The rows drawn for entry point ``point``.
    pub fn rows_of(&self, point: &str) -> &Rows {
        self.entry_points.get(point).map_or(&self.rows, |f| &f.rows)
    }
}

// Checks that a graph holds together: its steps, rounds and moves name each other, and every step leads on.
fn coherent(rows: &Rows, loops: &List<Arc<Loop>>, edges: &List<Arc<Edge>>) -> Sound {
    if rows.is_empty() {
        bad!("a graph has at least one row");
    }
    if twice(rows.iter().map(|r| &r.id)) {
        bad!("row ids must be unique");
    }
    let mut row_of: HashMap<&str, usize> = HashMap::new();
    for (i, r) in rows.iter().enumerate() {
        for s in &r.steps {
            if row_of.insert(&s.id, i).is_some() {
                bad!("step id {} is used twice", repr(&s.id));
            }
        }
    }
    let order: Vec<&str> = steps(rows).map(|s| &*s.id).collect();
    let mut loop_of: HashMap<usize, &str> = HashMap::new();
    let mut repeated: HashSet<&str> = HashSet::new();
    for lp in loops {
        let id = repr(&lp.id);
        if !lp.repeats.is_empty() {
            // One step repeated on its own: no rows of its own, and no move back (its repeats are drawn round
            // it).
            if !row_of.contains_key(&*lp.repeats) {
                bad!(
                    "loop {id} repeats {}, which is not a step",
                    repr(&lp.repeats)
                );
            }
            if !repeated.insert(&lp.repeats) {
                bad!("step {} is repeated by two loops", repr(&lp.repeats));
            }
            continue;
        }
        let place = |name: &Str| rows.iter().position(|r| r.id == *name);
        let missing = lp.rows.iter().filter(|r| place(r).is_none());
        let missing: Vec<&str> = missing.map(|r| &**r).collect();
        if !missing.is_empty() {
            bad!("loop {id} names rows it does not have: {}", list(missing));
        }
        let mut at: Vec<usize> = lp.rows.iter().filter_map(place).collect();
        at.sort_unstable();
        if at.windows(2).any(|w| w[1] != w[0] + 1) {
            bad!("loop {id}: its rows must be consecutive, each once");
        }
        for i in at {
            if loop_of.insert(i, &lp.id).is_some() {
                bad!("row {} is in two loops", repr(&rows[i].id));
            }
        }
    }
    if twice(loops.iter().map(|l| &l.id)) {
        bad!("loop ids must be unique");
    }
    let mut seen: HashSet<(&str, &str)> = HashSet::new();
    let mut looped: HashSet<&str> = HashSet::new();
    let mut forward: HashMap<&str, Vec<&str>> = HashMap::new();
    let mut moves: HashMap<&str, Vec<&str>> = HashMap::new();
    for e in edges {
        let (from, start) = (&*e.from_, repr(&e.from_));
        let Some(&a) = row_of.get(from) else {
            bad!("an edge starts at {start}, which is not a step");
        };
        if e.to.0.is_empty() {
            bad!("the edge from {start} goes nowhere");
        }
        for t in &e.to.0 {
            let (to, goal) = (&**t, repr(t));
            let b = row_of.get(to);
            if to != END && b.is_none() {
                bad!("the edge from {start} goes to {goal}, which is not a step (or 'end')");
            }
            if !seen.insert((from, to)) {
                bad!("the edge {start} -> {goal} is given twice");
            }
            moves.entry(from).or_default().push(to);
            if to == from {
                bad!("the edge from {start} goes to itself");
            }
            let Some(&b) = b else {
                if e.back {
                    bad!("a move back from {start} goes to an earlier step, not to the end");
                }
                continue;
            };
            if e.back {
                if b > a {
                    bad!("the move back {start} -> {goal} goes forward");
                }
                let Some(own) = loop_of.get(&a).filter(|l| loop_of.get(&b) == Some(*l)) else {
                    bad!(
                        "the move back {start} -> {goal} is within one loop's rows (a round repeated)"
                    );
                };
                if !says(&e.label) {
                    bad!("the move back {start} -> {goal} says why (label)");
                }
                looped.insert(own);
            } else {
                if b < a {
                    bad!(
                        "the edge {start} -> {goal} goes to an earlier row: a move back is marked back: true"
                    );
                }
                forward.entry(from).or_default().push(to);
            }
        }
    }
    for lp in loops {
        if !lp.rows.is_empty() && !looped.contains(&*lp.id) {
            bad!(
                "loop {} has no move back within it (back: true)",
                repr(&lp.id)
            );
        }
    }
    // Forward moves never come round to where they started.
    if let Some(t) = comes_round(&order, &forward) {
        bad!(
            "the moves forward come back round to {}: a move back is marked back: true",
            repr(t)
        );
    }
    // From every step, its moves (forward or back) lead on to the end: a round always has a way out. A step with
    // no move at all leads there itself.
    let mut ends: HashSet<&str> = order
        .iter()
        .copied()
        .filter(|n| moves.get(n).is_none_or(|to| to.contains(&END)))
        .collect();
    loop {
        let more = order.iter().filter(|n| !ends.contains(*n));
        let leads = |n: &&&str| moves[**n].iter().any(|t| ends.contains(t));
        let more: Vec<&str> = more.filter(leads).copied().collect();
        if more.is_empty() {
            break;
        }
        ends.extend(more);
    }
    let stuck: Vec<&&str> = order.iter().filter(|n| !ends.contains(*n)).collect();
    if !stuck.is_empty() {
        bad!(
            "no move ever leads on from {} to the end (a round needs a way out: a move to 'end', or a step with no move on)",
            list(stuck)
        );
    }
    Ok(())
}

// Returns: The step moves ``forward`` come back to, looked for from each of ``order`` in turn, as deep as they
//   go; None when none does.
fn comes_round<'a>(order: &[&'a str], forward: &HashMap<&'a str, Vec<&'a str>>) -> Option<&'a str> {
    let mut done: HashMap<&str, bool> = HashMap::new();
    for start in order {
        if done.contains_key(start) {
            continue;
        }
        done.insert(start, false);
        let mut path = vec![(*start, 0)];
        while let Some((n, i)) = path.last_mut() {
            let Some(t) = forward.get(n).and_then(|to| to.get(*i)) else {
                done.insert(n, true);
                path.pop();
                continue;
            };
            *i += 1;
            match done.get(t) {
                Some(false) => return Some(t),
                Some(true) => {}
                None => {
                    done.insert(t, false);
                    path.push((t, 0));
                }
            }
        }
    }
    None
}
