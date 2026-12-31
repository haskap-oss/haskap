// harness/platform/shared/native/src/haskap_agents/plan_flow.rs
// Purpose: What Haskap's planner makes of a plan's steps: the order they run in, the host workflow that runs them, the
//   modifiers a run of them starts with, and what Haskap is told of the time they take.
// Used by: harness/haskap_agents/planner.py, through harness/platform/shared/native/src/lib.rs.

use indexmap::IndexMap;
use pyo3::prelude::*;
use pyo3::types::{PyDict, PyList};

use super::say::{
    at, dict_of, dicts, first, format, join, on, refused, same, say, texts, there, word, words,
};
use crate::data::{Any, Dict, as_dict, call, dict, dict_at, items_at, some, string, text, text_at};
use crate::py::Text;

// Returns: A node id for plan step ``s`` (lower-case letters, digits, - and _; at most 48).
#[pyfunction]
fn nid(s: &Dict<'_>) -> PyResult<String> {
    let whole = say!("s", word(s, "n")?, "-", word(s, "entry")?).lower(s.py())?;
    let mut out = String::new();
    let mut gap = false;
    let whole: &[u8] = whole.as_ref();
    for b in whole {
        if b.is_ascii_lowercase() || b.is_ascii_digit() || b"-_".contains(b) {
            out.push(char::from(*b));
            gap = false;
        } else if !std::mem::replace(&mut gap, true) {
            out.push('-');
        }
    }
    let mut out = out.trim_matches(['-', '_']).to_owned();
    out.truncate(48);
    Ok(out)
}

// A part of a plan in the order it runs: one step, or the steps of each route that runs beside the others.
enum Part<'py> {
    One(Dict<'py>),
    Beside(Vec<Vec<Dict<'py>>>),
}

fn parts<'py>(plan: &[Dict<'py>]) -> PyResult<Vec<Part<'py>>> {
    let (mut out, mut k) = (Vec::new(), 0);
    while k < plan.len() {
        let mut block: IndexMap<Text, Vec<Dict<'py>>> = IndexMap::new();
        let led = plan[k].get_item("led_by")?;
        while k < plan.len() {
            let Some(route) = some(&plan[k], "route")? else {
                break;
            };
            // (The first is of its own block, whatever its leader is.)
            if !block.is_empty() && !same(plan[k].get_item("led_by")?.as_ref(), led.as_ref())? {
                break;
            }
            block
                .entry(string(&route)?)
                .or_default()
                .push(plan[k].clone());
            k += 1;
        }
        let team = led.is_some_and(|l| l.is_truthy().unwrap_or(true));
        if block.len() > 1 || (!block.is_empty() && team) {
            out.push(Part::Beside(block.into_values().collect()));
        } else {
            out.extend(block.into_values().flatten().map(Part::One));
        }
        if k < plan.len() && !on(&plan[k], "route")? {
            out.push(Part::One(plan[k].clone()));
            k += 1;
        }
    }
    Ok(out)
}

// Returns: Plan steps ``plan`` in the order they run (harness.haskap_agents.planner._side_by_side).
#[pyfunction]
fn side_by_side<'py>(py: Python<'py>, plan: Vec<Dict<'py>>) -> PyResult<Bound<'py, PyList>> {
    let out = PyList::empty(py);
    for part in parts(&plan)? {
        match part {
            Part::One(s) => out.append(vec![s])?,
            Part::Beside(routes) => out.append(routes)?,
        }
    }
    Ok(out)
}

// Returns: The steps of plan ``steps`` that step ``n`` is placed with: its route's, when that runs beside others,
//   else the step alone.
#[pyfunction]
fn placed_with<'py>(steps: Vec<Dict<'py>>, n: Any<'py>) -> PyResult<Vec<Dict<'py>>> {
    for part in parts(&steps)? {
        let routes = match part {
            Part::One(s) => vec![vec![s]],
            Part::Beside(routes) => routes,
        };
        for route in routes {
            for s in &route {
                if same(s.get_item("n")?.as_ref(), Some(&n))? {
                    return Ok(route);
                }
            }
        }
    }
    Ok(Vec::new())
}

// Returns: The inputs a plan from a saved workflow was given, as each step's task says them.
fn inputs_text(task: &Dict<'_>) -> PyResult<Text> {
    let given = task.get_item("inputs")?;
    let said = call(
        task.py(),
        "harness.haskap_agents.workflow_recipes",
        "inputs_text",
        (given,),
    )?;
    said.extract()
}

// Returns: What saved agent ``of`` is named by on a workflow's step.
fn agent_ref<'py>(of: &Dict<'py>) -> PyResult<Dict<'py>> {
    let id = word(of, "id")?;
    let version = at(of, "version")?;
    let int = of.py().get_type::<pyo3::types::PyInt>();
    Ok(
        dict!(of.py(), {"id" => id, "version" => int.call1((version,))?, "name" => text_at(of, "name")?}),
    )
}

// Returns: The second agent ``r`` that tries a step, as its node names it.
fn race<'py>(r: &Dict<'py>) -> PyResult<Dict<'py>> {
    let out = PyDict::new(r.py());
    if let Some(agent) = some(r, "saved_agent")? {
        out.set_item("saved_agent", agent_ref(&dict_of(agent)?)?)?;
    } else if let Some(agent) = some(r, "agent")? {
        out.set_item("entry", at(r, "entry")?)?;
        out.set_item("agent", agent)?;
    } else {
        for k in ["entry", "entry_point"] {
            if let Some(v) = some(r, k)? {
                out.set_item(k, v)?;
            }
        }
    }
    if let Some(model) = some(r, "model")? {
        out.set_item("model", model)?;
    }
    Ok(out)
}

// Returns: An edge of a workflow, taken on ``when`` ("": always).
fn edge<'py>(from: &Any<'py>, to: &Any<'py>, when: &str) -> PyResult<Dict<'py>> {
    let out = dict!(from.py(), {"from" => from, "to" => to});
    if !when.is_empty() {
        out.set_item("when", [when])?;
    }
    Ok(out)
}

const BLOCKED: &str = "A step of the plan could not finish: it failed or was stopped.";
const NOT_PASSED: &str = "Haskap's checks of what the plan made did not pass.";
const REJECTED: &str = "You rejected it, or still asked for changes when the rounds were used up.";

// Returns: The host workflow that runs a plan (harness.haskap_agents.planner.plan_to_workflow, which says how).
#[pyfunction]
fn plan_to_workflow<'py>(
    task: Option<Dict<'py>>,
    plan: Vec<Dict<'py>>,
    shared: bool,
    code: bool,
    memory: Option<Dict<'py>>,
    revisions: i64,
) -> PyResult<Dict<'py>> {
    let task = task.filter(|t| !t.is_empty() && !plan.is_empty());
    let Some(task) = task else {
        return Err(refused("the conversation has no task and plan yet"));
    };
    let py = task.py();
    let name = |t: &str| pyo3::types::PyString::new(py, t).into_any();
    let (blocked, check, approve, join_) = (
        name("blocked"),
        name("check"),
        name("approve"),
        name("join"),
    );
    let ids = PyDict::new(py);
    for s in &plan {
        ids.set_item(at(s, "n")?, nid(s)?)?;
    }
    let goal = text_at(&task, "goal")?;
    let inputs = inputs_text(&task)?;
    // The person's own words, where a step's say nothing of the app of theirs it works on ("app": those words
    // alone, for a task whose goal has another's in it, as a pull request's title).
    let own = match task.get_item("app")? {
        Some(app) => string(&app)?,
        None => say!(goal, "\n\n", inputs),
    };
    let done = join("; ", &texts(&task, "done_when")?);
    let (nodes, edges) = (PyList::empty(py), PyList::empty(py));
    // Where the run goes after each step when it went well, and the routes nodes on the way.
    let (after, teams, mut forks) = (PyDict::new(py), PyDict::new(py), Vec::new());
    let mut first_of = check.clone();
    for part in parts(&plan)?.into_iter().rev() {
        let routes = match part {
            Part::One(s) => {
                let n = at(&s, "n")?;
                after.set_item(&n, &first_of)?;
                first_of = at(&ids, n)?;
                continue;
            }
            Part::Beside(routes) => routes,
        };
        let start = &routes[0][0];
        let lead = some(start, "led_by")?;
        let id = say!("routes-", word(start, "n")?)
            .into_pyobject(py)?
            .into_any();
        let listed = PyList::empty(py);
        for (i, steps) in routes.iter().enumerate() {
            let (mut machine, mut one) = (None, true);
            for (k, s) in steps.iter().enumerate() {
                let next = match steps.get(k + 1) {
                    Some(b) => at(&ids, at(b, "n")?)?,
                    None => join_.clone(),
                };
                after.set_item(at(s, "n")?, next)?;
                let here = text_at(s, "machine")?;
                one &= !here.is_empty() && machine.as_ref().is_none_or(|m| *m == here);
                machine = Some(here);
            }
            let route = dict!(py, {
                "id" => format!("r{}", i + 1),
                "title" => first(&word(&steps[0], "route")?, 80),
                "start" => at(&ids, at(&steps[0], "n")?)?,
            });
            if let Some(machine) = machine.filter(|_| one) {
                route.set_item("machine", machine)?;
            }
            listed.append(route)?;
        }
        if let Some(lead) = lead {
            teams.set_item(lead, listed)?;
            continue;
        }
        edges.append(edge(&id, &first_of, "completed")?)?;
        edges.append(edge(&id, &blocked, "")?)?;
        forks.push(dict!(py, {"id" => &id, "type" => "routes", "routes" => listed}));
        first_of = id;
    }
    for s in &plan {
        let n = at(s, "n")?;
        let id = at(&ids, &n)?;
        let does = text_at(s, "does")?;
        let mut told = say!(goal, "\n\nThis step: ", does);
        if !done.is_empty() {
            told.push(say!("\n\nA finished result shows: ", done));
        }
        if on(&task, "inputs")? {
            told.push(say!("\n\n", inputs));
        }
        if let Some(known) = &memory
            && let Some(fact) = some(known, &n)?
        {
            told.push(say!("\n\n", string(&fact)?));
        }
        let uses: Vec<Any<'py>> = items_at(s, "uses")?
            .into_iter()
            .map(|u| ids.get_item(u))
            .filter_map(Result::transpose)
            .collect::<PyResult<_>>()?;
        let given = [uses.clone(), vec![approve.clone()]].concat();
        let label = some(s, "does")?;
        let entry = at(s, "entry")?;
        let node = dict!(py, {
            "id" => &id, "type" => "entry", "label" => label.as_ref().unwrap_or(&entry),
            "entry" => &entry, "entry_point" => at(s, "entry_point")?, "task" => told.trimmed(),
            "inputs" => given, "workspace" => if shared { "shared" } else { "own" },
        });
        for k in ["title", "minutes"] {
            if let Some(v) = some(s, k)? {
                node.set_item(k, v)?;
            }
        }
        let app = call(py, "harness.entries.target", "of_step", (s, &own))?;
        if app.is_truthy()? {
            node.set_item("target", app)?;
        }
        let team = teams.get_item(&n)?;
        let checks = there(s, "check")?;
        if let Some(agent) = some(s, "saved_agent")? {
            // One of the person's saved agents, at the version the plan pinned: a turn of the host agent that runs
            // saved agents (harness.host.saved_agents).
            let agent = agent_ref(&dict_of(agent)?)?;
            node.set_item("type", "agent")?;
            node.set_item("agent", &entry)?;
            match label {
                Some(label) => node.set_item("label", label)?,
                None => node.set_item("label", at(&agent, "name")?)?,
            }
            node.set_item("saved_agent", agent)?;
            node.del_item("entry")?;
            node.del_item("entry_point")?;
        } else if team.is_some() {
            node.set_item("type", "agent")?;
            node.set_item("agent", &entry)?;
            node.del_item("entry")?;
        } else if let Some(agent) = some(s, "agent")? {
            node.set_item("type", "extracted")?;
            node.set_item("agent", agent)?;
            node.del_item("entry_point")?;
        } else if let Some(how) = checks {
            // A catalog entry run as a check: of the steps it uses, else the working copy (which it reads in place).
            let mut fail_at = Text::default();
            if how.is_truthy()? {
                fail_at = text_at(&dict_of(how)?, "fail_at")?;
            }
            if fail_at.is_empty() {
                fail_at = "warning".into();
            }
            node.set_item("check", dict!(py, {"of" => &uses, "fail_at" => fail_at}))?;
            node.set_item("workspace", if uses.is_empty() { "shared" } else { "auto" })?;
            node.set_item("inputs", uses)?;
        }
        if let Some(owner) = some(s, "owner")? {
            // A crew's step its owner's Haskap runs (harness.host.crew_step).
            let o = dict_of(owner)?;
            let owner = dict!(py, {"crew" => word(&o, "crew")?, "owner" => word(&o, "id")?, "name" => word(&o, "name")?});
            node.set_item("crew", owner)?;
        }
        if let Some(team) = team {
            node.set_item("team", team)?;
        }
        if let Some(second) = there(s, "race")? {
            // A second agent tries it at the same time (harness.host.race).
            node.set_item("race", race(&dict_of(second)?)?)?;
        }
        let checked = on(&node, "check")?;
        nodes.append(node)?;
        let to = at(&after, n)?;
        edges.append(edge(
            &id,
            &to,
            if checked { "passed" } else { "completed" },
        )?)?;
        if checked {
            edges.append(edge(&id, &name("not-passed"), "failed")?)?;
        }
        edges.append(edge(&id, &blocked, "")?)?;
    }
    // (What a team made is judged as its leader's, who brought in what counts.)
    let (mut every, mut made) = (Vec::new(), Vec::new());
    for s in &plan {
        if !on(s, "led_by")? {
            let id = at(&ids, at(s, "n")?)?;
            if there(s, "check")?.is_none() {
                made.push(id.clone());
            }
            every.push(id);
        }
    }
    let kill = join("; ", &texts(&task, "kill_criteria")?);
    let forked = forks.len();
    for fork in forks.into_iter().rev() {
        nodes.append(fork)?;
    }
    let kinds: &[&str] = if code { &["files"] } else { &[] };
    let checks = dict!(py, {
        "id" => &check, "type" => "check", "label" => "Haskap's checks",
        "of" => if made.is_empty() { &every } else { &made },
        "kinds" => kinds, "kill_criteria" => words(&task, "kill_criteria")?,
    });
    if on(&task, "documentation_only")? {
        checks.set_item("documentation", words(&task, "documentation_only")?)?;
    }
    nodes.append(checks)?;
    let mut question = Text::from("Is this what you asked for?");
    if !kill.is_empty() {
        question.push(say!(" Stop if: ", kill, "."));
    }
    nodes.append(dict!(py, {
        "id" => &approve, "type" => "person", "label" => "Your decision", "of" => every, "question" => question,
    }))?;
    for (id, outcome, detail) in [
        ("blocked", "external_blocker", BLOCKED),
        ("not-passed", "external_blocker", NOT_PASSED),
        ("rejected", "target_unmet", REJECTED),
    ] {
        nodes.append(
            dict!(py, {"id" => id, "type" => "end", "outcome" => outcome, "detail" => detail}),
        )?;
    }
    edges.append(edge(&check, &approve, "passed")?)?;
    edges.append(edge(&check, &name("not-passed"), "")?)?;
    edges.append(edge(&approve, &name("end"), "accept")?)?;
    let again = edge(&approve, &first_of, "revise")?;
    again.set_item("max", revisions)?;
    edges.append(again)?;
    edges.append(edge(&approve, &name("rejected"), "")?)?;
    let host = py.import("harness.host.workflow")?;
    let most: i64 = host.getattr("HARD_MAX_STEPS")?.extract()?;
    let steps = ((plan.len() + forked + 2) as i64)
        .saturating_mul(revisions.saturating_add(1))
        .saturating_add(2);
    let title = some(&task, "title")?.unwrap_or_else(|| name("Planned task"));
    let goal = some(&task, "goal")?.unwrap_or_else(|| name(""));
    Ok(dict!(py, {
        "format" => host.getattr("FORMAT")?, "name" => title, "description" => goal, "start" => first_of,
        "max_steps" => steps.min(most), "nodes" => nodes, "edges" => edges,
    }))
}

// Returns: The catalog entries host workflow ``wf`` (checked, as data) runs: its entry and extracted nodes' entries and
//   its host agents' turns.
#[pyfunction]
fn entries_of(wf: &Dict<'_>) -> PyResult<std::collections::HashSet<Text>> {
    let mut out = std::collections::HashSet::new();
    for n in dicts(wf.get_item("nodes")?)? {
        let kind = text_at(&n, "type")?;
        let entry = some(&n, "entry")?.filter(|_| kind.is("entry") || kind.is("extracted"));
        let agent = some(&n, "agent")?.filter(|_| kind.is("agent"));
        let second = some(&dict_at(&n, "race")?, "entry")?;
        for id in [entry, agent, second].into_iter().flatten() {
            out.insert(string(&id)?);
        }
    }
    Ok(out)
}

// Returns: The ids of the person's saved agents host workflow ``wf`` (as data) has do a turn.
#[pyfunction]
fn saved_agents_of(wf: &Dict<'_>) -> PyResult<std::collections::HashSet<Text>> {
    let mut out = std::collections::HashSet::new();
    for node in items_at(wf, "nodes")? {
        let Some(node) = as_dict(&node) else { continue };
        let turn = text_at(&node, "type")?.is("agent").then(|| node.clone());
        for n in [turn, some(&node, "race")?.map(dict_of).transpose()?]
            .into_iter()
            .flatten()
        {
            if let Some(agent) = n.get_item("saved_agent")?.and_then(|a| as_dict(&a)) {
                out.insert(match agent.get_item("id")? {
                    Some(id) => string(&id)?,
                    None => "None".into(),
                });
            }
        }
    }
    Ok(out)
}

// Returns: The reusable workflow Haskap proposed in conversation document ``doc`` and the saved workflow its plan came
//   from, as Haskap is told them with what it holds ({} for neither).
#[pyfunction]
fn recipe_held<'py>(doc: &Dict<'py>) -> PyResult<Dict<'py>> {
    let py = doc.py();
    let out = PyDict::new(py);
    if let Some(r) = some(doc, "recipe")?.and_then(|r| as_dict(&r)) {
        out.set_item(
            "your_reusable_workflow",
            dict!(py, {
                "version" => r.get_item("version")?, "name" => r.get_item("name")?, "steps" => r.get_item("plan")?,
                "inputs" => r.get_item("inputs")?, "saved" => on(&r, "saved")?,
            }),
        )?;
    }
    if let Some(from) = doc
        .get_item("from_workflow")?
        .filter(|f| as_dict(f).is_some())
    {
        out.set_item("plan_from_saved_workflow", from)?;
    }
    Ok(out)
}

// ------------------------------------------------------------------ how long it takes

fn step_time<'py>(py: Python<'py>, name: &str) -> PyResult<Any<'py>> {
    py.import("harness.host.step_time")?.getattr(name)
}

// Returns: Why plan steps ``steps`` are not taken as they are: each that would take long and says neither how it is
//   split nor why it stays whole (harness.haskap_agents.planner.long_steps).
#[pyfunction]
fn long_steps(py: Python<'_>, steps: Vec<Dict<'_>>, model: Any<'_>) -> PyResult<Vec<Text>> {
    let mut out = Vec::new();
    let root = call(py, "harness.host.cli", "runs_root", ())?;
    let long = step_time(py, "LONG_MINUTES")?.extract::<f64>()? * 60.0;
    for s in &steps {
        if on(s, "whole")? || there(s, "check")?.is_some() || on(s, "led_by")? {
            continue;
        }
        let n = at(s, "n")?;
        let mut leads = false;
        for x in &steps {
            leads |= same(x.get_item("led_by")?.as_ref(), Some(&n))?;
        }
        if leads {
            continue;
        }
        let node = s.copy()?;
        if on(s, "saved_agent")? {
            node.set_item("type", "agent")?;
            node.set_item("agent", at(s, "entry")?)?;
        } else {
            node.set_item("type", "entry")?;
        }
        let own = text_at(s, "model")?;
        let how = PyDict::new(py);
        if own.is_empty() {
            how.set_item("model", &model)?;
        } else {
            how.set_item("model", own)?;
        }
        let got = step_time(py, "of_node")?.call((node, &root), Some(&how))?;
        if got.is_none() {
            continue;
        }
        let got = dict_of(got)?;
        let seconds: f64 = at(&got, "seconds")?.extract()?;
        if seconds < long {
            continue;
        }
        let mut said: Text = step_time(py, "words")?
            .call1((at(&got, "seconds")?,))?
            .extract()?;
        if let Some(minutes) = some(s, "minutes")?
            && let Some(runs) = some(&got, "runs")?
            && (seconds / 60.0).round_ties_even() != minutes.extract::<f64>()?.round_ties_even()
        {
            said.push(say!(
                " (your ",
                format(&minutes, "g")?,
                ", corrected by how long the person's last ",
                string(&runs)?,
                " steps really took)"
            ));
        }
        out.push(say!(
            "step ",
            string(&n)?,
            " would take ",
            said,
            ": split it into routes that run at the same time, each changing its own files, with what they share \
             settled in a step before them (the guide `routes`); if it cannot be split, say why in its `whole`"
        ));
    }
    Ok(out)
}

// Returns: How long workflow ``wf`` of a plan should take, as Haskap is told it; "" when nobody knows.
#[pyfunction]
fn time_told(py: Python<'_>, wf: &Dict<'_>, model: Any<'_>) -> PyResult<Text> {
    let root = call(py, "harness.host.cli", "runs_root", ())?;
    let got = step_time(py, "of_workflow")?.call1((wf, root, model))?;
    if got.is_none() || on(&dict_of(got.clone())?, "unknown")? {
        return Ok(Text::default());
    }
    let got = dict_of(got)?;
    let (seconds, row) = (at(&got, "seconds")?, at(&got, "in_a_row")?);
    let words = |s: &Any<'_>| -> PyResult<Text> { step_time(py, "words")?.call1((s,))?.extract() };
    let mut out = say!(" It should take ", words(&seconds)?);
    if row.extract::<f64>()? >= seconds.extract::<f64>()? + 60.0 {
        out.push(say!(" (", words(&row)?, " one step after another)"));
    }
    out.push(", which the plan says.");
    Ok(out)
}

// ------------------------------------------------------------------ what a run starts with

// Returns: The modifiers of a run of conversation ``doc``'s plan (harness.haskap_agents.planner.modifiers_of): ``spread``
//   says whether Spread models is on for the plan.
#[pyfunction]
fn modifiers_of<'py>(
    doc: &Dict<'py>,
    wf: Option<Dict<'py>>,
    run_model: Any<'py>,
    spread: bool,
) -> PyResult<Bound<'py, PyList>> {
    let py = doc.py();
    let out = PyList::empty(py);
    if spread {
        out.append(dict!(py, {
            "kind" => "spread_reviewers", "settings" => dict!(py, {"models" => PyList::empty(py)}),
        }))?;
    }
    // The nodes that do a step's work, each with its id, its entry and the saved agent whose turn it is.
    let mut nodes = Vec::new();
    if let Some(wf) = &wf {
        for n in dicts(wf.get_item("nodes")?)? {
            let kind = text_at(&n, "type")?;
            let agent = n.get_item("saved_agent")?.and_then(|a| as_dict(&a));
            if kind.is("entry") || kind.is("extracted") || kind.is("agent") && agent.is_some() {
                nodes.push(n);
            }
        }
    }
    let node_of = |st: &Dict<'py>| -> PyResult<Option<Any<'py>>> {
        let own = nid(st)?.into_pyobject(py)?.into_any();
        if wf.is_none() {
            return Ok(Some(own));
        }
        for n in &nodes {
            if same(n.get_item("id")?.as_ref(), Some(&own))? {
                return Ok(Some(own));
            }
        }
        let mine = some(&dict_at(st, "saved_agent")?, "id")?;
        let mut found = Vec::new();
        for n in &nodes {
            let is = match &mine {
                Some(mine) => same(
                    dict_at(n, "saved_agent")?.get_item("id")?.as_ref(),
                    Some(mine),
                )?,
                None => same(n.get_item("entry")?.as_ref(), Some(&at(st, "entry")?))?,
            };
            if is {
                found.push(at(n, "id")?);
            }
        }
        Ok(if found.len() == 1 { found.pop() } else { None })
    };
    let family = |model: &Any<'py>| -> PyResult<Text> {
        call(py, "harness.haskap_agents.spread", "family", (model,))?.extract()
    };
    for st in dicts(doc.get_item("plan")?)? {
        let spreads = on(&st, "spread")?;
        let model = some(&st, "model")?;
        let runs_on = match model {
            None => None,
            // One of the person's saved agents: the model its own roster gave the step.
            Some(m) if on(&st, "saved_agent")? => Some(m),
            Some(m) if spread && spreads => {
                // (A model of the family the person chose for the run: their choice wins.)
                let picked = if run_model.is_truthy()? {
                    family(&run_model)?
                } else {
                    Text::default()
                };
                let same = !picked.is_empty()
                    && family(&string(&m)?.into_pyobject(py)?.into_any())? == picked;
                (!same).then_some(m)
            }
            // A model the plan pinned for this step (step_models).
            Some(m) => (!spreads).then_some(m),
        };
        if let Some(model) = runs_on
            && let Some(node) = node_of(&st)?.filter(|n| n.is_truthy().unwrap_or(false))
        {
            out.append(dict!(py, {
                "kind" => "model", "step" => node, "settings" => dict!(py, {"model" => model}),
            }))?;
        }
        let Some(machine) = some(&st, "machine")?.filter(|m| !crate::data::is(m, "local")) else {
            continue;
        };
        let Some(node) = node_of(&st)?.filter(|n| n.is_truthy().unwrap_or(false)) else {
            continue;
        };
        let settings = dict!(py, {"machine" => machine});
        if let Some(needs) = some(&st, "needs")? {
            let kept = PyDict::new(py);
            for (k, v) in dict_of(needs)?.iter() {
                if !v.is_none() && !crate::data::is(&v, "") {
                    kept.set_item(k, v)?;
                }
            }
            settings.set_item("needs", kept)?;
        }
        out.append(dict!(py, {"kind" => "machine", "step" => node, "settings" => settings}))?;
    }
    Ok(out)
}

// Sets ``key`` of a run's ``setup`` from an answer (harness.haskap_agents.planner._set, which says what each takes).
#[pyfunction]
fn set(
    setup: &Dict<'_>,
    key: &str,
    value: Any<'_>,
    question: Any<'_>,
    label: Any<'_>,
) -> PyResult<()> {
    let py = setup.py();
    let v = text(&value)?.trimmed();
    let low = v.lower(py)?;
    let is = |all: &[&str]| all.iter().any(|w| low.is(w));
    let held = |name: &str, new: Any<'_>| -> PyResult<Any<'_>> {
        if let Some(had) = setup.get_item(name)? {
            return Ok(had.unbind().into_bound(py));
        }
        setup.set_item(name, &new)?;
        Ok(new.unbind().into_bound(py))
    };
    let said = held("words", PyDict::new(py).into_any())?;
    let has_model = v.halves().is_some_and(|(_, id)| !id.is_empty());
    match key {
        "model" if is(&["mix"]) => {
            // Mix: no model for the whole run; the plan pins one on each step (mix_problems).
            drop(setup, "model")?;
            setup.set_item("model_mix", true)?;
        }
        "model" | "second_model" if has_model => {
            setup.set_item(key, v)?;
            if key == "model" {
                drop(setup, "model_mix")?;
            }
        }
        "second_model" if is(&["none", "no", ""]) => setup.set_item(key, "")?,
        "machine" if !v.is_empty() => {
            if is(&["local", "this pc", "this computer"]) {
                setup.set_item(key, "local")?;
            } else {
                setup.set_item(key, v)?;
            }
        }
        "works_on" if is(&["project", "documents", "empty", "none"]) => {
            setup.set_item(key, if low.is("none") { "empty".into() } else { low })?;
        }
        "memory" if is(&["on", "off", "yes", "no"]) => setup.set_item(key, is(&["on", "yes"]))?,
        "guests" => {
            let gone = call(py, "harness.catalog.agent_trash", "removed_guests", ())?;
            let mut ids = Vec::new();
            if !is(&["none", "no", ""]) {
                let all = v.into_pyobject(py)?.call_method1("split", (",",))?;
                for name in all.try_iter()? {
                    let name = name?.call_method0("strip")?;
                    let g = call(py, "harness.haskap_agents.groupchat", "find", (name,))?;
                    if !g.is_none() && !gone.contains(g.getattr("id")?)? {
                        ids.push(g.getattr("id")?);
                    }
                }
            }
            setup.set_item(key, ids)?;
        }
        "max_usd" => {
            let usd = dollars(&low.seen());
            if usd > 0.0 && usd <= 1000.0 {
                let round = py.import("builtins")?.getattr("round")?;
                setup.set_item(key, round.call1((usd, 2))?)?;
            }
        }
        _ => {
            let line = say!(string(&question)?, " ", string(&label)?);
            let notes = held("notes", PyList::empty(py).into_any())?;
            notes.call_method1("append", (line,))?;
            return Ok(());
        }
    }
    said.set_item(key, label)
}

fn drop(of: &Dict<'_>, key: &str) -> PyResult<()> {
    if of.contains(key)? {
        of.del_item(key)?;
    }
    Ok(())
}

// Returns: The dollars the first number in ``low`` is: "80 cents", "80c" and "80¢" are cents; any other is dollars; 0 for
//   none.
fn dollars(low: &str) -> f64 {
    let Some(start) = low.find(|c: char| c.is_ascii_digit()) else {
        return 0.0;
    };
    let rest = &low[start..];
    let whole = rest.len() - rest.trim_start_matches(|c: char| c.is_ascii_digit()).len();
    let mut end = whole;
    if let Some(after) = rest[whole..].strip_prefix('.') {
        let parts = after.len() - after.trim_start_matches(|c: char| c.is_ascii_digit()).len();
        if parts > 0 {
            end = whole + 1 + parts;
        }
    }
    let after = rest[end..].trim_start_matches(crate::py::is_space);
    let ends = |word: &str| {
        let past = after.strip_prefix(word)?;
        let next = past.chars().next();
        next.is_none_or(|c| !(crate::pyre::is_word(c)))
            .then_some(())
    };
    let cents = after.starts_with('¢') || ["cents", "cent", "c"].iter().any(|w| ends(w).is_some());
    let number: f64 = rest[..end].parse().unwrap_or(0.0);
    if cents { number / 100.0 } else { number }
}

// What harness/haskap_agents/planner.py calls.
#[pymodule(name = "plan_flow")]
pub mod part {
    #[pymodule_export]
    use super::{
        entries_of, long_steps, modifiers_of, nid, placed_with, plan_to_workflow, recipe_held,
        saved_agents_of, set, side_by_side, time_told,
    };
}
