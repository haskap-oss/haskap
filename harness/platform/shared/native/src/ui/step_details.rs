// harness/platform/shared/native/src/ui/step_details.rs
// Purpose: What each step of a run's live graph shows when it is clicked: its state and time and how long it usually
//   takes, the machine, agent, model and connection it runs on and what it spent, the tool at work and its progress,
//   what it takes and makes, and which of your standing requests, or Spread models, chose a setting. Asked for at every
//   look at a run's graph.
// Used by: run_graph.rs, lib.rs (harness/ui/step_details.py, whose DETAIL_WORDS are the sentences and which says what a
//   model, a machine and a connection are called).

use std::collections::HashMap;
use std::path::Path;
use std::time::{SystemTime, UNIX_EPOCH};

use pyo3::prelude::*;
use pyo3::types::{PyDict, PyList};

use super::data::{Any, Dict, dict, dicts, is, is_text, items, named, raw, some, string, text};
use super::words::{Sentences, say};
use crate::data::{as_dict, call, dict_at, quiet};
use crate::host::estimate::rounded;
use crate::host::step_time::epoch;
use crate::py::{Text, joined};

const OWN: &str = "harness.ui.step_details";
// The workflow nodes that are steps with details of their own.
const STEPS: [&str; 3] = ["entry", "extracted", "agent"];

// What a run's steps are told from.
pub struct Run<'a, 'py> {
    pub folder: &'a Path,
    // The folder host runs are in (for the usual times).
    pub root: Any<'py>,
    // Its workflow, each attempt at a step two agents try a step of its own; its records, and its settings.
    pub wf: &'a Dict<'py>,
    pub rows: &'a Bound<'py, PyList>,
    pub settings: &'a Dict<'py>,
    // harness.entries.signals.now of it, and each step's state.
    pub live: &'a Dict<'py>,
    pub states: &'a Dict<'py>,
    // {step: [what it makes]} (harness.host.deliverables).
    pub made: &'a Dict<'py>,
    // The conversation whose plan started it, "" for none.
    pub conversation: &'a Text,
}

// What things are called, asked of Python once each: a run's steps are mostly on the same few.
struct Names<'py> {
    py: Python<'py>,
    held: HashMap<(&'static str, Text), Any<'py>>,
}

impl<'py> Names<'py> {
    // Returns: What the function ``of`` of harness.ui.step_details says of ``what``.
    fn get(&mut self, of: &'static str, what: &Text) -> PyResult<Any<'py>> {
        let key = (of, what.clone());
        if let Some(had) = self.held.get(&key) {
            return Ok(had.clone());
        }
        let made = call(self.py, OWN, of, (what,))?;
        self.held.insert(key, made.clone());
        Ok(made)
    }

    // Returns: The manifest of the entry of step ``n``, None for a host agent's turn and for one that is gone.
    fn manifest(&mut self, n: &Dict<'py>) -> PyResult<Option<Any<'py>>> {
        if is(n, "type", "agent")? {
            return Ok(None);
        }
        let found = self.get("_manifest", &text(n, "entry")?)?;
        Ok(Some(found).filter(|m| !m.is_none()))
    }
}

// Returns: The first of ``all`` that says something.
fn first(all: &[&dyn Fn() -> PyResult<Text>]) -> PyResult<Text> {
    for one in all {
        let said = one()?;
        if !said.is_empty() {
            return Ok(said);
        }
    }
    Ok(Text::default())
}

// Returns: Step ``n``'s name as a person knows it: its entry's name, its extracted agent's, or its host agent's turn's
//   label.
fn name_of(n: &Dict<'_>, manifest: Option<&Any<'_>>) -> PyResult<Text> {
    let entry = || manifest.map_or(Ok(Text::default()), |m| string(&m.getattr("name")?));
    let of = |key: &'static str| move || text(n, key);
    if is(n, "type", "agent")? {
        return first(&[&of("label"), &of("agent"), &of("id")]);
    }
    if is(n, "type", "extracted")? {
        let agent = text(n, "agent")?;
        if !agent.is_empty() {
            return Ok(agent);
        }
        return match manifest {
            Some(_) => entry(),
            None => text(n, "entry"),
        };
    }
    match manifest {
        Some(_) => entry(),
        None => first(&[&of("label"), &of("entry")]),
    }
}

// Returns: What setting ``kind`` the first of ``mods`` has for step ``step``, {} for none.
fn setting<'py>(mods: &[Dict<'py>], kind: &str, step: &Text) -> PyResult<Option<Dict<'py>>> {
    for m in mods {
        if is(m, "kind", kind)? && super::data::same(&raw(m, "step")?, step) {
            return dict_at(m, "settings").map(Some);
        }
    }
    Ok(None)
}

// Returns: The text a setting has under ``key``, "" for none.
fn said(of: Option<&Dict<'_>>, key: &str) -> PyResult<Text> {
    of.map_or_else(|| Ok(Text::default()), |d| text(d, key))
}

// Returns: The seconds since 1970 now.
fn now() -> f64 {
    let now = SystemTime::now().duration_since(UNIX_EPOCH);
    now.map_or(0.0, |d| d.as_secs_f64())
}

#[pyclass(frozen)]
pub struct Details {
    words: Py<Sentences>,
}

impl Details {
    // Returns: A step's progress in words, where its records say it: what it is making against what is expected ("3 of 6
    //   slides made"), else how many of its entry's own steps are done ("2 of 5 steps done, now Review"). ``own``: those
    //   steps and what each is called.
    fn progress<'py>(
        &self,
        live: &Dict<'py>,
        makes: &[Dict<'py>],
        own: &[(Any<'py>, Any<'py>)],
        works: bool,
    ) -> PyResult<Any<'py>> {
        let (py, all) = (live.py(), self.words.get());
        for d in makes {
            if some(d, "in_progress")?.is_some()
                && let Some(expected) = some(d, "expected")?
            {
                let (count, name) = (raw(d, "count")?, raw(d, "name")?);
                return say!(
                    all,
                    py,
                    "made_of",
                    count = count,
                    expected = expected,
                    name = name
                );
            }
        }
        let states = dict_at(live, "own")?;
        // (Steps nothing could show are not counted: the number would be wrong.)
        if own.is_empty() || states.values().iter().any(|s| is_text(&s, "not_seen")) {
            return Ok("".into_pyobject(py)?.into_any());
        }
        let (mut done, total) = (0, own.len());
        for (id, _) in own {
            done += usize::from(
                states
                    .get_item(id)?
                    .is_some_and(|s| is_text(&s, "completed")),
            );
        }
        let current = raw(live, "current")?;
        for (id, label) in own {
            if works && current.is_truthy()? && id.eq(&current)? {
                return say!(
                    all,
                    py,
                    "steps_now",
                    done = done,
                    total = total,
                    step = label
                );
            }
        }
        say!(all, py, "steps_done", done = done, total = total)
    }

    // Adds "details" to each step card of run graph ``g`` (harness/ui/step_details.py's header) and to its "takes".
    pub fn add<'py>(&self, g: &Dict<'py>, run: &Run<'_, 'py>) -> PyResult<()> {
        let py = g.py();
        let steps = dicts(run.wf, "nodes")?;
        let mods = dicts(run.settings, "modifiers")?;
        let runs: Dict<'py> =
            call(py, "harness.host.step_time", "runs_by_node", (run.rows,))?.cast_into()?;
        let on: Dict<'py> =
            call(py, "harness.host.refusals", "models_now", (run.rows,))?.cast_into()?;
        // (Spend that cannot be read is not shown.)
        let spent = quiet(py, call(py, OWN, "spend", (run.folder, &runs)))?;
        let spent = spent
            .and_then(|s| as_dict(&s))
            .unwrap_or_else(|| PyDict::new(py));
        let plan = call(py, OWN, "ledger_steps", (run.conversation,))?.cast_into()?;
        let mut names = Names {
            py,
            held: HashMap::new(),
        };
        let cards = PyDict::new(py);
        for c in dicts(g, "nodes")? {
            cards.set_item(named(&c, "id")?, c)?;
        }
        let of = Of {
            run,
            steps: &steps,
            mods,
            runs,
            on,
            spent,
            plan,
            now: now(),
        };
        for n in &steps {
            if !STEPS.iter().any(|k| is(n, "type", k).unwrap_or(false)) {
                continue;
            }
            let Some(card) = cards.get_item(joined(&[&"wf:", &named(n, "id")?]))? else {
                continue;
            };
            let card: Dict<'py> = card.cast_into()?;
            self.card(&of, &mut names, n, &card)?;
        }
        Ok(())
    }

    // Says on ``card`` what step ``n`` shows.
    fn card<'py>(
        &self,
        of: &Of<'_, 'py>,
        names: &mut Names<'py>,
        n: &Dict<'py>,
        card: &Dict<'py>,
    ) -> PyResult<()> {
        let (py, all, run) = (n.py(), self.words.get(), of.run);
        let (id, entry, m) = (named(n, "id")?, text(n, "entry")?, names.manifest(n)?);
        let state = run.states.get_item(&id)?;
        let state = state.map_or_else(|| Ok(Text::from("planned")), |s| string(&s))?;
        // (Done again and not begun again yet: its earlier time is not this one's.)
        let ran = some(&of.runs, &id)?
            .map(|r| r.cast_into::<PyList>())
            .transpose()?;
        let last = match &ran {
            Some(ran) if !state.is("planned") => Some(ran.get_item(ran.len() - 1)?.cast_into()?),
            _ => None,
        };
        let last: Option<&Dict<'py>> = last.as_ref();
        let calls = match &m {
            None => true,
            Some(m) => {
                let mut point = text(n, "entry_point")?;
                if point.is_empty()
                    && let Some(first) = m.getattr("entry_points")?.try_iter()?.next()
                {
                    point = string(&first?.getattr("id")?)?;
                }
                call(py, "harness.entries.manifest", "calls_model", (m, point))?.is_truthy()?
            }
        };
        // Its model: what its entry was started on, or moved to since, else what the run will start it on.
        let own = setting(&of.mods, "model", &id)?;
        let planned = first(&[
            &|| said(own.as_ref(), "model"),
            &|| text(n, "model"),
            &|| text(run.settings, "model"),
        ])?;
        let on = some(&of.on, &id)?.map(|r| string(&r)).transpose()?;
        let model = if calls {
            on.unwrap_or_else(|| planned.clone())
        } else {
            Text::default()
        };
        let route: Text = match model.is_empty() {
            true => Text::default(),
            false => call(py, "harness.providers", "split", (&model,))?
                .get_item(0)?
                .extract()?,
        };
        // Its machine: where its entry was started, else where the run will start it.
        let machine = match last {
            Some(last) => string(&last.as_any().get_item("machine")?)?,
            None => {
                let own = setting(&of.mods, "machine", &id)?;
                first(&[
                    &|| said(own.as_ref(), "machine"),
                    &|| text(n, "machine"),
                    &|| text(run.settings, "machine"),
                ])?
            }
        };
        let of_last = |key: &str| last.map_or_else(|| Ok(Text::default()), |l| text(l, key));
        let (start, end) = (of_last("start")?, of_last("end")?);
        let works = state.is("working") || !start.is_empty() && end.is_empty();
        let took = match (epoch(&start)?, epoch(&end)?) {
            (Some(a), Some(b)) => Some(b - a),
            (Some(a), None) if works => Some(of.now - a),
            _ => None,
        };
        let p = match some(&of.plan, &id)? {
            Some(p) => Some(p),
            None => some(&of.plan, joined(&[&"entry:", &entry]))?,
        };
        let p = p.map_or_else(|| Ok(PyDict::new(py)), |p| p.cast_into())?;
        let asked = PyList::empty(py);
        for x in dicts(&p, "asked")? {
            if some(&x, "said")?.is_some() {
                let (id, words, said) = (text(&x, "id")?, text(&x, "text")?, text(&x, "said")?);
                asked.append(dict!(py, {"id" => id, "text" => words, "said" => said}))?;
            }
        }
        let bill = names.get("billing", &model)?;
        let mut makes = Vec::new();
        for d in made(run.made, &id)? {
            let (made, half) = (
                items(&d, "items")?.len(),
                some(&d, "in_progress")?.is_some(),
            );
            makes.push(dict!(py, {
                "name" => text(&d, "name")?,
                "made" => made > 0 && !half,
                "in_progress" => half,
                "count" => made,
                "expected" => raw(&dict_at(&d, "progress")?, "expected")?,
            }));
        }
        let using = match &m {
            None => None,
            Some(m) => {
                let mut labels = Vec::new();
                for x in dicts(card, "own")? {
                    labels.push((raw(&x, "id")?, raw(&x, "label")?.str()?.into_any()));
                }
                let live = dict_at(&dict_at(run.live, "steps")?, &id)?;
                let upstream = m.getattr("upstream")?;
                let tag = upstream.getattr("tag")?;
                let version = match tag.is_truthy()? {
                    true => tag,
                    false => {
                        let commit = string(&upstream.getattr("commit")?)?;
                        super::data::cut(commit, 12).into_pyobject(py)?.into_any()
                    }
                };
                let tool = match works {
                    true => some(&dict_at(run.live, "used")?, &id)?,
                    false => None,
                };
                let now = match tool {
                    None => "".into_pyobject(py)?.into_any(),
                    Some(tool) => {
                        let known = ["search", "fetch", "browser"];
                        match known.iter().find(|k| is_text(&tool, k)) {
                            Some(known) => all.say(py, &format!("now_{known}"), None)?,
                            None => say!(all, py, "now_tool", tool = tool)?,
                        }
                    }
                };
                Some(dict!(py, {
                    "name" => m.getattr("name")?,
                    "version" => version,
                    "progress" => self.progress(&live, &makes, &labels, works)?,
                    "now" => now,
                }))
            }
        };
        let nothing = || Ok::<_, PyErr>("".into_pyobject(py)?.into_any());
        let agent = if is(n, "type", "extracted")? {
            match &m {
                Some(m) => {
                    let name = m.getattr("name")?;
                    say!(all, py, "agent_from", agent = raw(n, "agent")?, name = name)?
                }
                None => raw(n, "agent")?.str()?.into_any(),
            }
        } else if is(n, "type", "agent")? {
            let agent = first(&[&|| text(n, "label"), &|| text(n, "agent")])?;
            agent.into_pyobject(py)?.into_any()
        } else {
            match &m {
                Some(m) if calls => m.getattr("name")?,
                _ => nothing()?,
            }
        };
        let minutes = raw(n, "minutes")?;
        let usual = if m.is_some() || minutes.is_truthy()? {
            let what = first(&[&|| Ok(entry.clone()), &|| text(n, "agent")])?;
            let point = first(&[&|| text(n, "entry_point"), &|| of_last("entry_point")])?;
            let skip = crate::files::named(run.folder.file_name().unwrap_or_default());
            let of = (&run.root, skip, what, point, &model, minutes, &m);
            Some(call(py, "harness.host.step_time", "expected", of)?).filter(|u| !u.is_none())
        } else {
            None
        };
        let is_spread = some(&p, "spread")?.is_some();
        let spent = match &ran {
            Some(_) => some(&of.spent, &id)?
                .map(|s| s.cast_into::<PyDict>())
                .transpose()?,
            None => None,
        };
        let of_spent = |key: &str| spent.as_ref().map(|s| raw(s, key)).transpose();
        let limit = match works && is_text(&bill, "plan") {
            true => Some(names.get("plan_limit", &route)?),
            false => None,
        };
        // Returns: What is called ``of`` in Python: {key: it, "name": its name}, {} for none.
        let mut called = |key: &str, of: &'static str, what: &Text| {
            let out = PyDict::new(py);
            if !what.is_empty() {
                out.set_item(key, what)?;
                out.set_item("name", names.get(of, what)?)?;
            }
            PyResult::Ok(out)
        };
        let (on, paid) = (
            called("ref", "model_name", &model)?,
            called("id", "connection_name", &route)?,
        );
        let took = took.map(|t| rounded(t, 1));
        let details = dict!(py, {
            "node" => &id,
            "name" => name_of(n, m.as_ref())?,
            "kind" => named(n, "type")?,
            "state" => &state,
            "start" => &start,
            "end" => &end,
            "elapsed_s" => took,
            "usual" => &usual,
            "machine" => dict!(py, {
                "id" => if machine.is("local") { Text::default() } else { machine.clone() },
                "name" => names.get("machine_name", &machine)?,
            }),
            "asked" => asked,
            "agent" => agent,
            "calls_model" => calls,
            "model" => on,
            "connection" => paid,
            "spread" => is_spread,
            "model_why" => match is_spread && model == planned {
                true => text(&p, "model_why")?,
                false => Text::default(),
            },
            "billing" => bill,
            "requests" => of_spent("requests")?,
            "usd" => of_spent("usd")?,
            "limit" => limit,
            "using" => using,
            "makes" => makes,
        });
        card.set_item("details", details)?;
        card.set_item("start", start)?;
        card.set_item("end", end)?;
        card.set_item("elapsed_s", took)?;
        if let Some(usual) = usual.filter(|u| u.is_truthy().unwrap_or(false)) {
            card.set_item("seconds", usual.get_item("seconds")?)?;
        }
        // What it takes: your request, and what each earlier step it uses made.
        let takes = PyList::empty(py);
        for t in items(card, "takes")? {
            if t.is_instance_of::<pyo3::types::PyString>() {
                takes.append(t)?;
            }
        }
        let had = takes.len();
        let add = |one: Any<'py>| match takes.get_slice(0, had).contains(&one)? {
            true => Ok(()),
            false => takes.append(one),
        };
        add(say!(all, py, "your_request")?)?;
        for i in items(n, "inputs")? {
            let from = of.steps.iter().rev().find(|s| {
                let id = named(s, "id").unwrap_or_default();
                super::data::same(&i, &id)
            });
            if let Some(from) = from
                && STEPS.iter().any(|k| is(from, "type", k).unwrap_or(false))
            {
                // (Of a host agent's turn too: the entry it is, where it names one.)
                let m = names.get("_manifest", &text(from, "entry")?)?;
                let name = name_of(from, Some(&m).filter(|m| !m.is_none()))?;
                add(say!(all, py, "what_made", name = name)?)?;
            }
        }
        card.set_item("takes", takes)
    }
}

// What a run's cards are told from, read once.
struct Of<'a, 'py> {
    run: &'a Run<'a, 'py>,
    steps: &'a [Dict<'py>],
    mods: Vec<Dict<'py>>,
    // {step: [its entry's runs]}, {step: its model now}, {step: what it spent}, the plan's steps.
    runs: Dict<'py>,
    on: Dict<'py>,
    spent: Dict<'py>,
    plan: Dict<'py>,
    now: f64,
}

// Returns: What step ``id`` makes.
fn made<'py>(all: &Dict<'py>, id: &Text) -> PyResult<Vec<Dict<'py>>> {
    let Some(made) = some(all, id)? else {
        return Ok(Vec::new());
    };
    made.try_iter()?.map(|d| Ok(d?.cast_into()?)).collect()
}

#[pymethods]
impl Details {
    #[new]
    fn new(words: Py<Sentences>) -> Self {
        Details { words }
    }
}

#[pymodule(name = "step_details")]
pub mod part {
    #[pymodule_export]
    use super::Details;
}
