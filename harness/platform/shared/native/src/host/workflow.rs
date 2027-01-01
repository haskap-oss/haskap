// harness/platform/shared/native/src/host/workflow.rs
// Purpose: A host workflow's graph: what is wrong with one (its ids, references, conditions, bounds, loops, routes and
//   teams), the steps of each of its routes, and the order its steps come in.
// Used by: lib.rs (harness/host/workflow.py, whose header has the format and which reads one: what comes here is
//   its data, every field at its place), host/estimate.rs, host/replan.rs.

use std::collections::{HashMap, HashSet};

use indexmap::IndexMap;
use pyo3::prelude::*;

use crate::chars;
use crate::py::Text;
use crate::val::{Val, below, each_held, each_of, text_of};

// The reserved targets of an edge: the end of the run, and of a route.
pub const END: &str = "end";
pub const JOIN: &str = "join";

// What a workflow is held to (harness/host/workflow.py has each, by its name there).
#[derive(FromPyObject)]
#[pyo3(from_item_all)]
struct Rules {
    reserved: Vec<String>,
    outcomes: Vec<String>,
    leaders: Vec<String>,
    tries: Vec<String>,
    saved_agent_host: String,
    max_steps: i64,
    max_edge: i64,
    max_depth: usize,
}

// A route of a routes node, or a member of the team an agent leads.
struct Part {
    id: String,
    start: String,
}

struct Node {
    id: String,
    kind: String,
    parts: Vec<Part>,
}

struct Edge {
    from: String,
    to: String,
    // It is taken whatever the outcome.
    always: bool,
    max: Option<Val>,
}

// A workflow's graph alone.
struct Flow {
    start: String,
    nodes: Vec<Node>,
    edges: Vec<Edge>,
}

// Returns: The text ``of`` has under ``key``, "" for none.
fn text(of: &Val, key: &str) -> String {
    of.get(key)
        .and_then(Val::text)
        .map(|t| String::from_utf8_lossy(t).into_owned())
        .unwrap_or_default()
}

fn list<'a>(of: &'a Val, key: &str) -> &'a [Val] {
    of.get(key).and_then(Val::list).unwrap_or(&[])
}

// Returns: The texts of the list ``of`` has under ``key``.
fn texts(of: &Val, key: &str) -> Vec<String> {
    let said = |v: &Val| v.text().map(|t| String::from_utf8_lossy(t).into_owned());
    list(of, key).iter().filter_map(said).collect()
}

// Returns: ``texts`` as Python shows a list of them.
fn shown(texts: impl IntoIterator<Item = impl AsRef<str>>) -> PyResult<String> {
    let all: Vec<String> = texts.into_iter().map(|t| t.as_ref().to_owned()).collect();
    Python::attach(|py| all.into_pyobject(py)?.repr()?.extract())
}

// Returns: ``text`` as Python shows it.
fn quoted(text: &str) -> PyResult<String> {
    Python::attach(|py| text.into_pyobject(py)?.repr()?.extract())
}

// Returns: Whether ``text`` is a node's id: lower-case letters, digits, - and _, 48 at most.
fn is_id(text: &str) -> bool {
    let plain = |b: &u8| b.is_ascii_lowercase() || b.is_ascii_digit();
    let b = text.as_bytes();
    b.first().is_some_and(plain)
        && b.len() <= 48
        && b.iter().all(|c| plain(c) || matches!(c, b'-' | b'_'))
}

impl Flow {
    fn of(wf: &Val) -> Flow {
        let node = |n: &Val| {
            let routes = list(n, "routes");
            let parts = if routes.is_empty() {
                list(n, "team")
            } else {
                routes
            };
            Node {
                id: text(n, "id"),
                kind: text(n, "type"),
                parts: parts
                    .iter()
                    .map(|r| Part {
                        id: text(r, "id"),
                        start: text(r, "start"),
                    })
                    .collect(),
            }
        };
        let edge = |e: &Val| Edge {
            from: text(e, "from"),
            to: text(e, "to"),
            always: list(e, "when").is_empty(),
            max: e.get("max").cloned(),
        };
        Flow {
            start: text(wf, "start"),
            nodes: list(wf, "nodes").iter().map(node).collect(),
            edges: list(wf, "edges").iter().map(edge).collect(),
        }
    }

    fn node(&self, id: &str) -> Option<&Node> {
        self.nodes.iter().find(|n| n.id == id)
    }

    fn from<'a>(&'a self, id: &'a str) -> impl Iterator<Item = &'a Edge> {
        self.edges.iter().filter(move |e| e.from == id)
    }

    // Returns: The nodes of the route that starts at node ``start``, in the order they are reached: up to "join",
    //   "end" and the end nodes (left out), and with the nodes of the routes nested in it.
    fn route(&self, start: &str) -> Vec<&str> {
        let mut seen: Vec<&str> = Vec::new();
        let mut todo = std::collections::VecDeque::from([start]);
        while let Some(id) = todo.pop_front() {
            let Some(node) = self.node(id).filter(|n| n.kind != "end") else {
                continue;
            };
            if seen.contains(&id) {
                continue;
            }
            seen.push(&node.id);
            todo.extend(node.parts.iter().map(|r| r.start.as_str()));
            todo.extend(self.from(&node.id).map(|e| e.to.as_str()));
        }
        seen
    }

    // Returns: The (routes node, route) pairs each node in a route runs under, outermost first.
    fn under(&self) -> IndexMap<&str, Vec<(&str, &str)>> {
        let mut held: Vec<(&str, &str, Vec<&str>)> = Vec::new();
        for n in &self.nodes {
            for r in &n.parts {
                held.push((&n.id, &r.id, self.route(&r.start)));
            }
        }
        // (The larger of two routes that hold a node is the outer one.)
        held.sort_by_key(|(_, _, nodes)| std::cmp::Reverse(nodes.len()));
        let mut out: IndexMap<&str, Vec<(&str, &str)>> = IndexMap::new();
        for (node, route, nodes) in held {
            for k in nodes {
                out.entry(k).or_default().push((node, route));
            }
        }
        out
    }

    // Returns: A problem for every loop that passes through no edge with a bound (the edges without one must
    //   form no cycle).
    fn loops(&self) -> PyResult<Vec<String>> {
        let mut next: HashMap<&str, Vec<&str>> =
            self.nodes.iter().map(|n| (&*n.id, Vec::new())).collect();
        for e in self.edges.iter().filter(|e| e.max.is_none()) {
            if next.contains_key(&*e.to)
                && let Some(to) = next.get_mut(&*e.from)
            {
                to.push(&e.to);
            }
        }
        for n in &self.nodes {
            let starts = n.parts.iter().map(|r| &*r.start);
            next.entry(&n.id).or_default().extend(starts);
        }
        let mut done: HashMap<&str, bool> = HashMap::new();
        let mut found = Vec::new();
        for n in &self.nodes {
            if !done.contains_key(&*n.id) {
                visit(&n.id, &mut vec![&n.id], &next, &mut done, &mut found, 0)?;
            }
        }
        Ok(found)
    }

    // Returns: The nodes no path from the start reaches.
    fn lost(&self) -> Vec<&str> {
        let mut seen = HashSet::from([&*self.start]);
        let mut todo = vec![&*self.start];
        while let Some(id) = todo.pop() {
            let on = self.from(id).map(|e| &*e.to);
            let parts = self.node(id).into_iter().flat_map(|n| &n.parts);
            for to in on
                .filter(|to| ![END, JOIN].contains(to))
                .chain(parts.map(|r| &*r.start))
            {
                if seen.insert(to) {
                    todo.push(to);
                }
            }
        }
        let ids = self.nodes.iter().map(|n| &*n.id);
        ids.filter(|id| !seen.contains(id)).collect()
    }
}

// Goes on from node ``id``, reached by ``path``. (``done``: whether each node seen is behind us.)
fn visit<'a>(
    id: &'a str,
    path: &mut Vec<&'a str>,
    next: &HashMap<&'a str, Vec<&'a str>>,
    done: &mut HashMap<&'a str, bool>,
    found: &mut Vec<String>,
    depth: usize,
) -> PyResult<()> {
    let depth = below(depth)?;
    done.insert(id, false);
    for to in next.get(id).into_iter().flatten() {
        match done.get(to) {
            Some(false) => {
                let from = path.iter().position(|p| p == to).unwrap_or(0);
                let round = [&path[from..], &[to]].concat().join(" -> ");
                found.push(format!(
                    "a loop has no bounded edge (give one of its edges a max): {round}"
                ));
            }
            Some(true) => {}
            None => {
                path.push(to);
                visit(to, path, next, done, found, depth)?;
                path.pop();
            }
        }
    }
    done.insert(id, true);
    Ok(())
}

// Returns: The problems of the workflow's routes: a route that is not separate from the others or from the flow
//   around it, that never joins, that holds a step only the whole run can take, or that reads what a route beside
//   it makes while both run; and "join" outside a route. The members of a team are held to the same, and take
//   nothing from the agent that leads them but the task it gives them.
fn route_problems(wf: &Val, flow: &Flow, deepest: usize) -> PyResult<Vec<String>> {
    let mut out = Vec::new();
    let forks = || flow.nodes.iter().filter(|n| !n.parts.is_empty());
    let mut held: IndexMap<(&str, &str), Vec<&str>> = IndexMap::new();
    for n in forks() {
        for r in &n.parts {
            let of = format!("node {}, route {}", n.id, r.id);
            if !is_id(&r.id) {
                out.push(format!(
                    "node {}: route id {} is not allowed (lower-case letters, digits, - and _)",
                    n.id,
                    quoted(&r.id)?
                ));
            }
            if flow.node(&r.start).is_none_or(|n| n.kind == "end") {
                let start = quoted(&r.start)?;
                out.push(format!("{of}: its start {start} is not a step"));
                continue;
            }
            let mine = flow.route(&r.start);
            held.insert((&n.id, &r.id), mine.clone());
            if mine.contains(&&*n.id) {
                out.push(format!("{of}: it leads back into its own routes"));
                continue;
            }
            for k in mine {
                let kind = flow.node(k).map_or("", |n| &n.kind);
                if matches!(kind, "check" | "person") {
                    out.push(format!(
                        "{of}: {k} is a {kind} step; Haskap's checks and your decision come after the routes join"
                    ));
                }
            }
        }
        let ids: HashSet<&str> = n.parts.iter().map(|r| &*r.id).collect();
        if ids.len() != n.parts.len() {
            out.push(format!("node {}: route ids used twice", n.id));
        }
    }
    if !out.is_empty() {
        return Ok(out);
    }
    let under = flow.under();
    for n in forks() {
        for a in &n.parts {
            for b in n.parts.iter().filter(|b| a.id < b.id) {
                let other = &held[&(&*n.id, &*b.id)];
                let mut both: Vec<&str> = held[&(&*n.id, &*a.id)].clone();
                both.retain(|k| other.contains(k));
                both.sort_unstable();
                if !both.is_empty() {
                    out.push(format!(
                        "node {}: routes {} and {} share {}",
                        n.id,
                        a.id,
                        b.id,
                        shown(both)?
                    ));
                }
            }
        }
    }
    if !out.is_empty() {
        return Ok(out);
    }
    for (id, path) in &under {
        if path.len() > deepest {
            out.push(format!(
                "node {id}: routes are nested more than {deepest} deep"
            ));
        }
    }
    if under.contains_key(&*flow.start) {
        out.push(format!("the start {} is inside a route", flow.start));
    }
    let starts: HashSet<&str> = forks().flat_map(|n| &n.parts).map(|r| &*r.start).collect();
    let leads: HashSet<&str> = forks()
        .filter(|n| n.kind == "agent")
        .map(|n| &*n.id)
        .collect();
    let path_of = |id: &str| under.get(id).map_or(&[][..], Vec::as_slice);
    let mut joined = HashSet::new();
    for e in &flow.edges {
        let of = path_of(&e.from);
        let line = format!("edge {} -> {}", e.from, e.to);
        if e.to == JOIN {
            match of.last() {
                Some(route) => {
                    joined.insert(*route);
                }
                None => out.push(format!("{line}: {} is in no route", e.from)),
            }
        } else if e.to == END {
            if !of.is_empty() {
                out.push(format!(
                    "{line}: a route ends at {JOIN}, not at the run's end"
                ));
            }
        } else if flow.node(&e.to).is_some_and(|n| n.kind != "end") && path_of(&e.to) != of {
            out.push(format!("{line}: a move cannot lead into or out of a route"));
        } else if starts.contains(&*e.to) && !under.contains_key(&*e.from) {
            out.push(format!(
                "{line}: a route is started by its routes node alone"
            ));
        }
    }
    for (n, r) in held.keys().filter(|k| !joined.contains(*k)) {
        out.push(format!(
            "node {n}, route {r}: no step of it leads to {JOIN}"
        ));
    }
    for n in list(wf, "nodes") {
        let id = text(n, "id");
        let mine: HashMap<&str, &str> = path_of(&id).iter().copied().collect();
        let of = n.get("check").map(|c| texts(c, "of")).unwrap_or_default();
        for from in texts(n, "inputs").into_iter().chain(of) {
            let beside = path_of(&from)
                .iter()
                .find(|(k, r)| mine.get(k).is_some_and(|own| own != r));
            if let Some((_, r)) = beside {
                out.push(format!(
                    "node {id}: it takes what {from} makes, but {from} runs at the same time in route {r}; put \
                     them in one route, or this step after the routes join"
                ));
            }
            if leads.contains(&*from) && mine.contains_key(&*from) {
                out.push(format!(
                    "node {id}: it is on the team {from} leads, so it is given its task by {from} and takes nothing \
                     else from it"
                ));
            }
        }
    }
    Ok(out)
}

// Returns: What is wrong with the race of node ``n``, whose workflow has the nodes ``known``.
fn race_problems(n: &Val, known: &HashSet<&str>, tries: &[String]) -> PyResult<Vec<String>> {
    let mut out: Vec<String> = Vec::new();
    let Some(r) = n.get("race") else {
        return Ok(out);
    };
    let has = |key: &str| !text(r, key).is_empty();
    let mut say = |bad: bool, words: &str| {
        if bad {
            out.push(words.into());
        }
    };
    say(
        n.get("check").is_some(),
        "two agents cannot try a check: it finds, and makes nothing to choose between",
    );
    say(
        r.get("saved_agent").is_some() && (has("entry") || has("agent")),
        "its race names a saved agent and another agent: give one of them",
    );
    say(
        (has("agent") || has("entry_point")) && !has("entry"),
        "its race names an agent or entry point and not the entry it is of",
    );
    say(
        has("agent") && has("entry_point"),
        "its race names an extracted agent and an entry point: give one of them",
    );
    let model = text(r, "model");
    if has("model") && !model.contains('/') {
        let model = quoted(&model)?;
        out.push(format!("its race's model must be route/model, not {model}"));
    }
    let id = text(n, "id");
    let mut taken: Vec<String> = tries.iter().map(|t| format!("{id}-{t}")).collect();
    taken.retain(|k| known.contains(&**k));
    taken.sort_unstable();
    if !taken.is_empty() {
        out.push(format!(
            "{} are the names of its two attempts; name those nodes otherwise",
            shown(taken)?
        ));
    }
    Ok(out)
}

// Returns: The problems of a check's (or a run's) candidate-check settings: a test id that could be read as an
//   option, an empty protected path, a reviewer that is not route/model.
fn setting_problems(
    fail_to_pass: Vec<String>,
    protected: &[String],
    reviewers: Vec<String>,
) -> PyResult<Vec<String>> {
    let mut out = Vec::new();
    let empty = |t: &str| chars::strip(t.as_bytes()).is_empty();
    let option = |t: &str| chars::lstrip(t.as_bytes(), chars::is_space).starts_with(b"-");
    let bad: Vec<String> = { fail_to_pass.into_iter() }
        .filter(|t| empty(t) || option(t))
        .collect();
    if !bad.is_empty() {
        let bad = shown(bad)?;
        out.push(format!("fail_to_pass ids must be test ids, not {bad}"));
    }
    if protected.iter().any(|p| empty(p)) {
        out.push("a protected path is empty".into());
    }
    let whole = |r: &str| {
        r.split_once('/')
            .is_some_and(|(_, model)| !model.is_empty())
    };
    let bad: Vec<String> = reviewers.into_iter().filter(|r| !whole(r)).collect();
    if !bad.is_empty() {
        let bad = shown(bad)?;
        out.push(format!("reviewers must be route/model, not {bad}"));
    }
    Ok(out)
}

// Returns: The problems of a check's measure: a sha256 that is not one, a tolerance below 0, a claim that names
//   neither a key nor a pattern, a bound out of range.
fn measure_problems(m: &Val) -> PyResult<Vec<String>> {
    let mut out: Vec<String> = Vec::new();
    let sha = text(m, "sha256");
    if sha.len() != 64 || !sha.bytes().all(|b| b.is_ascii_hexdigit()) {
        out.push("measure.sha256 must be the evaluator's sha256 (64 hex digits)".into());
    }
    let evaluator = text(m, "evaluator");
    if chars::strip(evaluator.as_bytes()).is_empty()
        || evaluator.starts_with(['/', '-'])
        || evaluator.contains("..")
    {
        out.push("measure.evaluator must be a path in the repository".into());
    }
    if chars::strip(text(m, "command").as_bytes()).is_empty() {
        out.push("measure.command is empty".into());
    }
    if m.get("tolerance")
        .and_then(Val::number)
        .is_some_and(|t| t < 0.0)
    {
        out.push("measure.tolerance cannot be below 0".into());
    }
    if let Some(claim @ Val::Dict(_)) = m.get("claim") {
        let pattern = text(claim, "pattern");
        if pattern.is_empty() && text(claim, "key").is_empty() {
            out.push("measure.claim names neither a key nor a pattern".into());
        }
        if !pattern.is_empty()
            && let Some(why) = pattern_problem(&pattern)?
        {
            out.push(why);
        }
    }
    let most = m.get("timeout_s").and_then(Val::whole);
    if !most.is_some_and(|t| (10..=4 * 3600).contains(&t)) {
        out.push("measure.timeout_s must be between 10 and 14400".into());
    }
    Ok(out)
}

// Returns: What is wrong with ``pattern``, which Python's own re reads the claim with; None for nothing.
fn pattern_problem(pattern: &str) -> PyResult<Option<String>> {
    Python::attach(|py| {
        let re = py.import("re")?;
        match re.call_method1("compile", (pattern,)) {
            Ok(read) => Ok((read.getattr("groups")?.extract::<i64>()? < 1)
                .then(|| "measure.claim.pattern needs a group around the number".into())),
            Err(e) if e.matches(py, re.getattr("error")?)? => Ok(Some(format!(
                "measure.claim.pattern is not a pattern: {}",
                e.value(py).str()?.to_str()?
            ))),
            Err(e) => Err(e),
        }
    })
}

// Returns: Whether ``name`` is a plain file name.
fn plain_name(name: &str) -> bool {
    let b = name.as_bytes();
    b.first().is_some_and(u8::is_ascii_alphanumeric)
        && b.len() <= 64
        && b.iter()
            .all(|c| c.is_ascii_alphanumeric() || matches!(c, b'.' | b'_' | b'-'))
        && !name.contains("..")
}

// Returns: Every problem of workflow ``wf``'s graph: ids, references, conditions, bounds, loops without a bounded
//   edge, nodes no edge leads out of or that cannot be reached.
fn problems(wf: &Val, rules: &Rules) -> PyResult<Vec<String>> {
    let nodes = list(wf, "nodes");
    if nodes.is_empty() {
        return Ok(vec!["a workflow needs at least one node".into()]);
    }
    let flow = Flow::of(wf);
    let mut out: Vec<String> = Vec::new();
    for n in &flow.nodes {
        if !is_id(&n.id) || rules.reserved.contains(&n.id) {
            out.push(format!(
                "node id {} is not allowed (lower-case letters, digits, - and _; not {})",
                quoted(&n.id)?,
                shown(&rules.reserved)?
            ));
        }
    }
    let mut times: IndexMap<&str, usize> = IndexMap::new();
    for n in &flow.nodes {
        *times.entry(&n.id).or_default() += 1;
    }
    let mut twice: Vec<&str> = { times.iter() }
        .filter(|(_, n)| **n > 1)
        .map(|(id, _)| *id)
        .collect();
    twice.sort_unstable();
    if !twice.is_empty() {
        out.push(format!("node ids used twice: {}", shown(twice)?));
    }
    let known: HashSet<&str> = times.keys().copied().collect();
    match flow.node(&flow.start) {
        None => out.push(format!("the start {} is not a node", quoted(&flow.start)?)),
        Some(n) if n.kind == "end" => out.push("the start cannot be an end".into()),
        _ => {}
    }
    let most = wf.get("max_steps").and_then(Val::whole);
    if !most.is_some_and(|n| (1..=i128::from(rules.max_steps)).contains(&n)) {
        out.push(format!(
            "max_steps must be between 1 and {}",
            rules.max_steps
        ));
    }
    let is_end = |id: &str| flow.nodes.iter().any(|n| n.id == id && n.kind == "end");
    for (e, data) in flow.edges.iter().zip(list(wf, "edges")) {
        let of = format!("edge {} -> {}", e.from, e.to);
        if !known.contains(&*e.from) {
            out.push(format!("{of}: {} is not a node", quoted(&e.from)?));
        } else if is_end(&e.from) {
            out.push(format!("{of}: nothing leads out of an end"));
        }
        if !known.contains(&*e.to) && ![END, JOIN].contains(&&*e.to) {
            out.push(format!("{of}: {} is not a node", quoted(&e.to)?));
        }
        let mut bad = texts(data, "when");
        bad.retain(|w| !rules.outcomes.contains(w));
        if !bad.is_empty() {
            let (bad, all) = (shown(bad)?, rules.outcomes.join(", "));
            out.push(format!("{of}: {bad} are not outcomes ({all})"));
        }
        let sound = |n: i128| (1..=i128::from(rules.max_edge)).contains(&n);
        if e.max
            .as_ref()
            .is_some_and(|m| !m.whole().is_some_and(sound))
        {
            out.push(format!(
                "{of}: max must be between 1 and {}",
                rules.max_edge
            ));
        }
    }
    for (n, here) in nodes.iter().zip(&flow.nodes) {
        let mut said = Vec::new();
        node_problems(n, here, &flow, &known, rules, &mut said)?;
        out.extend(said.into_iter().map(|p| format!("node {}: {p}", here.id)));
    }
    if out.is_empty() {
        out = route_problems(wf, &flow, rules.max_depth)?;
    }
    if out.is_empty() {
        out = flow.loops()?;
        let lost = flow.lost();
        if !lost.is_empty() {
            let lost = shown(lost)?;
            out.push(format!("no path from the start reaches {lost}"));
        }
    }
    Ok(out)
}

// Says in ``out`` each problem of node ``n`` alone (``here``: its place in ``flow``).
fn node_problems(
    n: &Val,
    here: &Node,
    flow: &Flow,
    known: &HashSet<&str>,
    rules: &Rules,
    out: &mut Vec<String>,
) -> PyResult<()> {
    let (kind, check, measure) = (&*here.kind, n.get("check"), n.get("measure"));
    let mut missing = texts(n, "inputs");
    missing.extend(texts(n, "of"));
    missing.extend(check.map(|c| texts(c, "of")).unwrap_or_default());
    missing.extend(measure.map(|m| text(m, "of")));
    missing.retain(|r| !known.contains(&**r));
    if !missing.is_empty() {
        out.push(format!("{} are not nodes", shown(missing)?));
    }
    let model = text(n, "model");
    if matches!(kind, "entry" | "agent" | "extracted") && !model.is_empty() && !model.contains('/')
    {
        out.push(format!(
            "model must be route/model, not {}",
            quoted(&model)?
        ));
    }
    if kind == "extracted" {
        let held = |k: &&str| n.get("settings").is_some_and(|s| s.get(k).is_some());
        let mine: Vec<&str> = ["cwd", "env"].into_iter().filter(held).collect();
        if !mine.is_empty() {
            out.push(format!(
                "the settings {} are Haskap's (the run's workspace and commands), not a workflow's",
                shown(mine)?
            ));
        }
    }
    let (saved, crew) = (n.get("saved_agent").is_some(), n.get("crew").is_some());
    let (offered, machine) = (n.get("skills_from_workspace"), n.get("machine"));
    if kind == "agent" {
        let agent = text(n, "agent");
        let verdict = text(n, "verdict_file");
        if !verdict.is_empty() && !plain_name(&verdict) {
            out.push("verdict_file must be a plain file name".into());
        }
        if let Some(names) = offered {
            let more: Vec<String> = Python::attach(|py| {
                py.import("harness.host.workspace_skills")?
                    .call_method1("name_problems", (names, &agent))?
                    .extract()
            })?;
            out.extend(more);
        }
        if saved {
            if agent != rules.saved_agent_host {
                out.push(format!(
                    "a saved agent runs on {}, not {}",
                    rules.saved_agent_host,
                    quoted(&agent)?
                ));
            }
            if offered.is_some() || !text(n, "entry_point").is_empty() {
                out.push(
                    "a saved agent carries its own skills and runs as itself: no skills_from_workspace or entry_point"
                        .into(),
                );
            }
        }
        if !here.parts.is_empty() {
            if !rules.leaders.contains(&agent) {
                let all = rules.leaders.join(", ");
                out.push(format!("{agent} cannot lead a team; one of: {all}"));
            }
            if machine.is_some_and(|m| !m.is("local")) {
                out.push(
                    "an agent that leads a team works on this computer; its members may each have a machine"
                        .into(),
                );
            }
            if crew {
                out.push("an agent that leads a team runs on this Haskap, not a teammate's".into());
            }
            if !verdict.is_empty() {
                out.push("an agent that gives a verdict leads no team".into());
            }
        }
    }
    if crew {
        if machine.is_some() {
            out.push("a crew's step runs on its owner's Haskap, not on a machine".into());
        }
        if kind == "agent" && saved {
            out.push("a saved agent runs on this Haskap, not a teammate's".into());
        }
        if kind == "entry" && check.is_some() {
            out.push("a check runs on this Haskap, not a teammate's".into());
        }
    }
    out.extend(race_problems(n, known, &rules.tries)?);
    if kind == "check" {
        if list(n, "of").is_empty() && n.get("custom_entry").is_none() {
            out.push("a check names the nodes whose outputs it checks".into());
        }
        out.extend(setting_problems(
            texts(n, "fail_to_pass"),
            &texts(n, "protected"),
            texts(n, "reviewers"),
        )?);
        if let Some(m) = measure {
            out.extend(measure_problems(m)?);
        }
    }
    if kind == "entry"
        && let Some(check) = check
        && n.get("workspace").is_some_and(|w| w.is("own"))
        && list(check, "of").is_empty()
    {
        out.push(
            "a check of the run's working copy works in it, so its workspace cannot be own (name what it checks in \
             check.of instead)"
                .into(),
        );
    }
    if kind == "end" {
        return Ok(());
    }
    let outs: Vec<&Edge> = flow.from(&here.id).collect();
    let Some((_, before)) = outs.split_last() else {
        out.push("no edge leads out of it".into());
        return Ok(());
    };
    for e in before.iter().filter(|e| e.always && e.max.is_none()) {
        out.push(format!(
            "its edge to {} is taken always, so the edges after it never are",
            e.to
        ));
    }
    Ok(())
}

// ------------------------------------------------------------------ a workflow as it was written

// Returns: The things ``of`` has under ``key`` that are dicts.
fn dicts<'a>(of: &'a Val, key: &str) -> PyResult<impl Iterator<Item = &'a Val>> {
    let all = each_of(of.get(key))?.iter();
    Ok(all.filter(|v| v.dict().is_some()))
}

// Returns: Each attempt's id, with the step it is one at and which it is (one of ``tries``), of every step of
//   ``wf`` that two agents try at the same time, and of the members of the team such a step leads.
pub fn attempts(wf: &Val, tries: &[Text]) -> PyResult<IndexMap<Text, (Text, Text)>> {
    let nodes: Vec<&Val> = dicts(wf, "nodes")?.collect();
    let edges: Vec<&Val> = dicts(wf, "edges")?.collect();
    // Returns: What each of ``of`` has under ``key``, as text.
    fn each(of: &[&Val], key: &str) -> PyResult<Vec<Text>> {
        let said = |v: &&Val| v.get(key).map_or_else(|| Ok("None".into()), text_of);
        of.iter().map(said).collect()
    }
    let mut out = IndexMap::new();
    for n in &nodes {
        if matches!(n.get("race"), None | Some(Val::None)) {
            continue;
        }
        let mut mine = each(&[n], "id")?;
        let mut todo = each(&each_held(n.get("team"))?, "start")?;
        while let Some(k) = todo.pop() {
            let is = |v: &&&Val, key: &str| v.get(key).and_then(Val::text) == Some(k.as_ref());
            let node = nodes.iter().find(|x| is(x, "id"));
            let Some(node) = node.filter(|n| !n.get("type").is_some_and(|t| t.is("end"))) else {
                continue;
            };
            if mine.contains(&k) {
                continue;
            }
            for key in ["team", "routes"] {
                todo.extend(each(&each_held(node.get(key))?, "start")?);
            }
            let on: Vec<&Val> = edges.iter().filter(|e| is(e, "from")).copied().collect();
            todo.extend(each(&on, "to")?);
            mine.push(k);
        }
        for k in mine {
            for t in tries {
                let mut id = k.clone();
                id.push("-");
                id.push(t);
                out.insert(id, (k.clone(), t.clone()));
            }
        }
    }
    Ok(out)
}

// Returns: The ids of the nodes of ``wf`` in the order they are first reached from its start, then any left. A
//   routes node comes after its routes' steps, route by route: it is where their work is brought together. An
//   agent that leads a team comes before its members'.
pub fn in_order(wf: &Val) -> PyResult<Vec<Text>> {
    let mut nodes: IndexMap<Text, &Val> = IndexMap::new();
    for n in dicts(wf, "nodes")? {
        nodes.insert(n.get("id").map_or_else(|| Ok("None".into()), text_of)?, n);
    }
    let edges: Vec<&Val> = dicts(wf, "edges")?.collect();
    struct Walk<'a> {
        nodes: &'a IndexMap<Text, &'a Val>,
        edges: &'a [&'a Val],
        seen: HashSet<Text>,
        out: Vec<Text>,
    }
    impl Walk<'_> {
        fn on(&mut self, start: Text, depth: usize) -> PyResult<()> {
            let depth = below(depth)?;
            let mut queue = std::collections::VecDeque::from([start]);
            while let Some(id) = queue.pop_front() {
                let Some(node) = self.nodes.get(&id) else {
                    continue;
                };
                if !self.seen.insert(id.clone()) {
                    continue;
                }
                self.parts(node, "routes", depth)?;
                self.out.push(id.clone());
                self.parts(node, "team", depth)?;
                for e in self.edges {
                    if e.get("from").and_then(Val::text) == Some(id.as_ref()) {
                        let to = e.get("to").map_or_else(|| Ok("None".into()), text_of)?;
                        queue.push_back(to);
                    }
                }
            }
            Ok(())
        }

        fn parts(&mut self, node: &Val, key: &str, depth: usize) -> PyResult<()> {
            for r in each_held(node.get(key))? {
                if let Some(start) = r.get("start").and_then(Val::text) {
                    self.on(Text::part(start), depth)?;
                }
            }
            Ok(())
        }
    }
    let mut walk = Walk {
        nodes: &nodes,
        edges: &edges,
        seen: HashSet::new(),
        out: Vec::new(),
    };
    walk.on(crate::val::word(wf.get("start"))?, 0)?;
    let (mut out, seen) = (walk.out, walk.seen);
    out.extend(nodes.into_keys().filter(|id| !seen.contains(id)));
    Ok(out)
}

#[pymodule(name = "workflow")]
pub mod part {
    use super::*;
    use pyo3::types::PyTuple;

    #[pyfunction]
    fn problems(wf: Val, rules: Rules) -> PyResult<Vec<String>> {
        super::problems(&wf, &rules)
    }

    #[pyfunction]
    fn setting_problems(
        fail_to_pass: Vec<String>,
        protected: Vec<String>,
        reviewers: Vec<String>,
    ) -> PyResult<Vec<String>> {
        super::setting_problems(fail_to_pass, &protected, reviewers)
    }

    #[pyfunction]
    fn measure_problems(measure: Val) -> PyResult<Vec<String>> {
        super::measure_problems(&measure)
    }

    #[pyfunction]
    fn route_problems(wf: Val, deepest: usize) -> PyResult<Vec<String>> {
        super::route_problems(&wf, &Flow::of(&wf), deepest)
    }

    #[pyfunction]
    fn route_nodes(wf: Val, start: String) -> Vec<String> {
        let flow = Flow::of(&wf);
        flow.route(&start).into_iter().map(Into::into).collect()
    }

    type Under<'py> = Vec<(String, Bound<'py, PyTuple>)>;

    #[pyfunction]
    fn routes_of(py: Python<'_>, wf: Val) -> PyResult<Under<'_>> {
        let flow = Flow::of(&wf);
        let made =
            |(id, path): (&str, Vec<(&str, &str)>)| Ok((id.to_owned(), PyTuple::new(py, path)?));
        flow.under().into_iter().map(made).collect()
    }

    #[pyfunction]
    fn attempts(wf: Val, tries: Vec<Text>) -> PyResult<Vec<(Text, (Text, Text))>> {
        Ok(super::attempts(&wf, &tries)?.into_iter().collect())
    }

    #[pyfunction]
    fn in_order(wf: Val) -> PyResult<Vec<Text>> {
        super::in_order(&wf)
    }
}
