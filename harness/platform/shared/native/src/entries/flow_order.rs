// harness/platform/shared/native/src/entries/flow_order.rs
// Purpose: The order the steps of an entry's graph stand in, made from the moves between them: one after
//   another, side by side where the ways part until they meet again, the steps that repeat in a box, and an
//   agent's tools inside it. Where the ways cross, its rows give the order.
// Used by: entries/manifest_part.rs, for harness/entries/entry_graph.py (graph_object).

use std::collections::{HashMap, HashSet};

use pyo3::exceptions::{PyIndexError, PyValueError};
use pyo3::prelude::*;
use pyo3::types::{PyDict, PyList};

use super::entry_graph::{END, Flow, Step, steps};

// How many forks stand inside each other at most: past that the rows give the order.
const DEEPEST: usize = 200;

// What stands in the order. A step is its place in the rows.
#[derive(Clone)]
enum Item {
    Card(usize),
    // Steps side by side, each a way of its own; ``some``: not all of them always run.
    Fork {
        some: bool,
        parts: Vec<Vec<Item>>,
    },
    // The steps of loop ``at`` (its place in the graph), and why they repeat.
    Round {
        at: usize,
        why: String,
        flow: Vec<Item>,
    },
    Lead {
        agent: usize,
        tools: Vec<usize>,
    },
}

// Why the moves give no order.
enum Stop {
    Crossed(String),
    Nothing,
}

type Way = Result<Vec<Item>, Stop>;

fn crossed(why: &str) -> Stop {
    Stop::Crossed(why.into())
}

// Adds the steps in ``items`` to ``out``, in the order they stand.
fn ids(items: &[Item], out: &mut Vec<usize>) {
    for it in items {
        match it {
            Item::Card(s) => out.push(*s),
            Item::Fork { parts, .. } => parts.iter().for_each(|p| ids(p, out)),
            Item::Round { flow, .. } => ids(flow, out),
            Item::Lead { agent, tools } => {
                out.push(*agent);
                out.extend(tools);
            }
        }
    }
}

fn ids_of(items: &[Item]) -> Vec<usize> {
    let mut out = Vec::new();
    ids(items, &mut out);
    out
}

fn once(all: impl IntoIterator<Item = usize>) -> Vec<usize> {
    let mut seen = HashSet::new();
    all.into_iter().filter(|x| seen.insert(*x)).collect()
}

struct Order<'a> {
    flow: &'a Flow,
    steps: Vec<&'a Step>,
    // Where each step's moves on lead: steps, or the end (as many as there are steps).
    goes: Vec<Vec<usize>>,
    // Each agent that uses tools in rounds, with them.
    tools: HashMap<usize, Vec<usize>>,
    skip: HashSet<usize>,
    // The loops that are an agent with its tools.
    inner: HashSet<usize>,
    why: &'a HashMap<String, Vec<String>>,
}

impl<'a> Order<'a> {
    fn new(flow: &'a Flow, why: &'a HashMap<String, Vec<String>>) -> Self {
        let steps: Vec<&Step> = steps(&flow.rows).collect();
        let end = steps.len();
        let place: HashMap<&str, usize> =
            steps.iter().enumerate().map(|(i, s)| (&*s.id, i)).collect();
        let mut on = vec![Vec::new(); end];
        let mut back = vec![Vec::new(); end];
        for e in &flow.edges {
            let Some(&from) = place.get(&*e.from_) else {
                continue;
            };
            let to = e.to.0.iter().filter_map(|t| match &**t {
                END => Some(end),
                t => place.get(t).copied(),
            });
            let moves = if e.back { &mut back } else { &mut on };
            moves[from].extend(to);
        }
        let mut out = Order {
            flow,
            steps,
            goes: Vec::new(),
            tools: HashMap::new(),
            skip: HashSet::new(),
            inner: HashSet::new(),
            why,
        };
        for (i, lp) in flow.loops.iter().enumerate() {
            let rows = out.rows_of(&lp.rows);
            if let [lead, used] = &rows[..]
                && let [agent] = lead[..]
                && &*out.steps[agent].kind == "agent"
                && used
                    .iter()
                    .all(|x| on[*x].is_empty() && back[*x] == [agent])
            {
                out.skip.extend(used);
                out.tools.insert(agent, used.clone());
                out.inner.insert(i);
            }
        }
        // (A step with no move on leads to the end; one whose only moves are back into its round, nowhere else.)
        for (to, back) in on.into_iter().zip(&back) {
            out.goes.push(if to.is_empty() && back.is_empty() {
                vec![end]
            } else {
                to
            });
        }
        for a in out.tools.keys() {
            out.goes[*a].retain(|x| !out.skip.contains(x));
            if out.goes[*a].is_empty() {
                out.goes[*a].push(end);
            }
        }
        out
    }

    // Returns: The steps of each row that ``named`` has, in the order of the rows.
    fn rows_of(&self, named: &[crate::model::value::Str]) -> Vec<Vec<usize>> {
        let mut at = 0;
        let mut out = Vec::new();
        for r in &self.flow.rows {
            let mine = at..at + r.steps.len();
            at = mine.end;
            if named.contains(&r.id) {
                out.push(mine.collect());
            }
        }
        out
    }

    fn fork(&self, parts: Vec<Vec<Item>>) -> Item {
        let starts = |p: &Vec<Item>| !self.steps[ids_of(p)[0]].when.is_empty();
        Item::Fork {
            some: parts.iter().any(starts),
            parts,
        }
    }

    // Returns: Everything ``from`` can lead to, itself too.
    fn reach(&self, from: usize) -> HashSet<usize> {
        let mut seen = HashSet::new();
        let mut todo = vec![from];
        while let Some(x) = todo.pop() {
            if seen.insert(x) {
                todo.extend(self.goes.get(x).into_iter().flatten());
            }
        }
        seen
    }

    // Returns: The steps from ``starts`` up to ``stop``. Errors: where the ways between them cross.
    fn between(&self, mut starts: Vec<usize>, stop: usize, depth: usize) -> Way {
        let end = self.steps.len();
        let mut out = Vec::new();
        if depth > DEEPEST {
            return Err(crossed("the ways part too often"));
        }
        loop {
            starts = once(starts);
            if starts.len() > 1 {
                starts.retain(|s| *s != stop);
            }
            if starts.is_empty() || starts == [stop] {
                return Ok(out);
            }
            if starts == [end] {
                return Err(crossed("one way goes past where they meet"));
            }
            if let [one] = starts[..] {
                out.push(Item::Card(one));
                starts = self.goes[one].clone();
                if starts.is_empty() {
                    starts.push(stop);
                }
                continue;
            }
            let all: Vec<HashSet<usize>> = starts.iter().map(|s| self.reach(*s)).collect();
            // (Where one of them leads into another, that one is where they meet.)
            let both = all[0].iter().filter(|x| all.iter().all(|r| r.contains(x)));
            let meet = both.min().copied().unwrap_or(stop);
            let mut parts = Vec::new();
            for s in starts.into_iter().filter(|s| *s != meet) {
                let part = self.between(vec![s], meet, depth + 1)?;
                if !part.is_empty() {
                    parts.push(part);
                }
            }
            let every: Vec<usize> = parts.iter().flat_map(|p| ids_of(p)).collect();
            if once(every.iter().copied()).len() != every.len() {
                return Err(crossed("the ways cross"));
            }
            if parts.len() == 1 {
                out.append(&mut parts[0]);
            } else {
                out.push(self.fork(parts));
            }
            starts = vec![meet];
        }
    }

    // Returns: The same by its rows: a row's steps one after another where one leads to the next, else side by
    //   side.
    fn by_rows(&self) -> Vec<Item> {
        let mut out = Vec::new();
        let mut at = 0;
        for r in &self.flow.rows {
            let mut chains: Vec<Vec<usize>> = Vec::new();
            for s in at..at + r.steps.len() {
                if self.skip.contains(&s) {
                    continue;
                }
                let leads = |c: &&mut Vec<usize>| self.goes[c[c.len() - 1]].contains(&s);
                match chains.iter_mut().find(leads) {
                    Some(before) => before.push(s),
                    None => chains.push(vec![s]),
                }
            }
            at += r.steps.len();
            let cards = |c: Vec<usize>| c.into_iter().map(Item::Card).collect();
            let mut parts: Vec<Vec<Item>> = chains.into_iter().map(cards).collect();
            if parts.len() > 1 {
                out.push(self.fork(parts));
            } else if let Some(own) = parts.pop() {
                out.extend(own);
            }
        }
        out
    }

    // Returns: ``items`` with the steps that repeat in a box each. Errors: where a round's steps do not stand
    //   one after another.
    fn boxed(&self, mut items: Vec<Item>) -> Way {
        let all: HashSet<usize> = ids_of(&items).into_iter().collect();
        let drawn = (0..self.steps.len()).filter(|s| !self.skip.contains(s));
        if all != drawn.collect() {
            return Err(crossed("a step is left out"));
        }
        for (i, lp) in self.flow.loops.iter().enumerate() {
            if !lp.repeats.is_empty() || self.inner.contains(&i) {
                continue;
            }
            let mine = self.rows_of(&lp.rows).into_iter().flatten();
            let mine: HashSet<usize> = mine.filter(|s| !self.skip.contains(s)).collect();
            let has = |it: &Item| {
                ids_of(std::slice::from_ref(it))
                    .iter()
                    .any(|s| mine.contains(s))
            };
            let Some(first) = items.iter().position(has) else {
                return Err(Stop::Nothing);
            };
            let last = items.iter().rposition(has).unwrap_or(first);
            let within: HashSet<usize> = ids_of(&items[first..=last]).into_iter().collect();
            if within != mine {
                let why = format!("the steps of {} do not stand together", lp.id);
                return Err(Stop::Crossed(why));
            }
            let mut said: Vec<&str> = Vec::new();
            for (s, step) in self.steps.iter().enumerate() {
                for w in self.why.get(&*step.id).into_iter().flatten() {
                    if mine.contains(&s) && !w.is_empty() && !said.contains(&w.as_str()) {
                        said.push(w);
                    }
                }
            }
            let why = said.join(" \u{b7} ");
            let flow: Vec<Item> = items.drain(first..=last).collect();
            items.insert(first, Item::Round { at: i, why, flow });
        }
        Ok(items)
    }

    // Returns: ``items`` with each agent's tools inside it.
    fn put(&self, items: Vec<Item>) -> Vec<Item> {
        let one = |it| match it {
            Item::Card(agent) => match self.tools.get(&agent) {
                Some(tools) => Item::Lead {
                    agent,
                    tools: tools.clone(),
                },
                None => it,
            },
            Item::Fork { some, parts } => Item::Fork {
                some,
                parts: parts.into_iter().map(|p| self.put(p)).collect(),
            },
            Item::Round { at, why, flow } => Item::Round {
                at,
                why,
                flow: self.put(flow),
            },
            Item::Lead { .. } => it,
        };
        items.into_iter().map(one).collect()
    }

    fn all(&self) -> Way {
        let led: HashSet<usize> = (0..self.steps.len())
            .filter(|s| !self.skip.contains(s))
            .flat_map(|s| self.goes[s].iter().copied())
            .collect();
        let starts = (0..self.steps.len()).filter(|s| !self.skip.contains(s) && !led.contains(s));
        let ways = self.between(starts.collect(), self.steps.len(), 0);
        let items = match ways.and_then(|items| self.boxed(items)) {
            Err(Stop::Crossed(_)) => self.boxed(self.by_rows()),
            other => other,
        };
        Ok(self.put(items?))
    }

    // Returns: ``items`` as the graph object's flow has them; ``titles``: the loops', in the person's language.
    fn given<'py>(
        &self,
        py: Python<'py>,
        items: &[Item],
        titles: &HashMap<String, String>,
    ) -> PyResult<Bound<'py, PyList>> {
        let node = |s: usize| format!("own:{}", self.steps[s].id);
        let parts = |name: &str, all: &[Vec<Item>]| -> PyResult<Bound<'py, PyList>> {
            let out = PyList::empty(py);
            for (i, p) in all.iter().enumerate() {
                let part = PyDict::new(py);
                part.set_item("id", format!("{name}/{i}"))?;
                for k in ["label", "machine"] {
                    part.set_item(k, "")?;
                }
                part.set_item("state", "planned")?;
                part.set_item("flow", self.given(py, p, titles)?)?;
                out.append(part)?;
            }
            Ok(out)
        };
        let out = PyList::empty(py);
        for it in items {
            let new = PyDict::new(py);
            match it {
                Item::Card(s) => new.set_item("card", node(*s))?,
                Item::Fork { some, parts: all } => {
                    let name = format!("fork:{}", self.steps[ids_of(&all[0])[0]].id);
                    new.set_item("fork", &name)?;
                    new.set_item("how", if *some { "some" } else { "" })?;
                    new.set_item("parts", parts(&name, all)?)?;
                }
                Item::Round { at, why, flow } => {
                    let id = &*self.flow.loops[*at].id;
                    new.set_item("loop", format!("loop:{id}"))?;
                    new.set_item("title", titles.get(id).map_or("", String::as_str))?;
                    new.set_item("why", why)?;
                    new.set_item("flow", self.given(py, flow, titles)?)?;
                }
                Item::Lead { agent, tools } => {
                    let all: Vec<Vec<Item>> = tools.iter().map(|x| vec![Item::Card(*x)]).collect();
                    new.set_item("lead", node(*agent))?;
                    new.set_item("how", "uses")?;
                    new.set_item("parts", parts(&node(*agent), &all)?)?;
                }
            }
            out.append(new)?;
        }
        Ok(out)
    }
}

// Returns: The steps of ``flow`` in the order they stand, as harness/entries/entry_graph.py's header has a graph
//   object's flow. ``titles``: its loops' titles by their ids; ``why``: why each step goes back. Errors:
//   ValueError where neither the moves nor the rows give one.
pub fn arranged<'py>(
    py: Python<'py>,
    flow: &Flow,
    titles: &HashMap<String, String>,
    why: &HashMap<String, Vec<String>>,
) -> PyResult<Bound<'py, PyList>> {
    let order = Order::new(flow, why);
    match order.all() {
        Ok(items) => order.given(py, &items, titles),
        Err(Stop::Crossed(why)) => Err(PyValueError::new_err(why)),
        Err(Stop::Nothing) => Err(PyIndexError::new_err("list index out of range")),
    }
}
