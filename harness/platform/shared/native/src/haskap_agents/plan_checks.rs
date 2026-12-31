// harness/platform/shared/native/src/haskap_agents/plan_checks.rs
// Purpose: The checks of what a plan Haskap proposes asks for beside its entries: the machine and the model each step
//   names, the project facts it takes, and the places the person chose for it before.
// Used by: harness/haskap_agents/planner.py, through harness/platform/shared/native/src/lib.rs.

use std::collections::HashSet;

use indexmap::IndexMap;
use pyo3::prelude::*;
use pyo3::types::{PyDict, PyList, PyString};

use super::say::{at, dict_of, dicts, join, on, same, say, there, word};
use crate::data::{Any, Dict, as_dict, call, dict, is, items, quiet, some, text_at};
use crate::py::Text;

const PLANNER: &str = "harness.haskap_agents.planner";
// The most models named in place of one that does not work.
const INSTEAD: usize = 12;

// Returns: The step as proposed (one of ``raw``, a list) that checked step ``s`` was made of, where it is an object.
fn raw_of<'py>(raw: &Any<'py>, s: &Dict<'py>) -> PyResult<Option<Dict<'py>>> {
    let Ok(raw) = raw.cast::<PyList>() else {
        return Ok(None);
    };
    let n: Option<usize> = at(s, "n")?.extract().ok();
    let of = n
        .and_then(|n| n.checked_sub(1))
        .and_then(|i| raw.get_item(i).ok());
    Ok(of.as_ref().and_then(as_dict))
}

// Puts on each checked step of ``steps`` where its raw step says it runs and what it needs (harness.haskap_agents
//   .planner.step_machines). Returns: The problems found.
#[pyfunction]
fn step_machines(py: Python<'_>, raw: Any<'_>, steps: Vec<Dict<'_>>) -> PyResult<Vec<Text>> {
    let mut problems = Vec::new();
    let fit = |name: &str| py.import("harness.machines.fit")?.getattr(name);
    let registry = |name: &str| py.import("harness.machines.registry")?.getattr(name);
    for s in &steps {
        let Some(r) = raw_of(&raw, s)? else { continue };
        if !on(&r, "machine")? && !on(&r, "needs")? {
            continue;
        }
        let (n, entry) = (word(s, "n")?, at(s, "entry")?);
        let key = text_at(&r, "machine")?.trimmed();
        let low = key.lower(py)?;
        let own: Text = registry("LOCAL_ID")?.extract()?;
        let local = low.is("local") || low.is("this pc") || low.is("this-pc") || low == own;
        let got = call(
            py,
            "harness.haskap_agents.machines_view",
            "needs_of",
            (&entry, r.get_item("needs")?),
        )?;
        let (needs, why): (Any<'_>, Vec<Text>) = got.extract()?;
        if needs.is_none() {
            problems.extend(why.iter().map(|w| say!("step ", n, ": ", w)));
            continue;
        }
        let inferred = needs.get_item("inferred")?;
        if inferred.is_truthy()? {
            s.set_item("needs", &inferred)?;
            s.set_item("needs_words", fit("inferred_words")?.call1((&inferred,))?)?;
        }
        if key.is_empty() {
            continue;
        }
        let found = if local {
            fit("this_pc")?.call0()
        } else {
            registry("get")?.call1((&key,))
        };
        let machine = match found {
            Ok(machine) => machine,
            Err(e) if e.is_instance(py, &registry("MachineError")?) => {
                let all = call(py, "harness.haskap_agents.machines_view", "machines", ())?;
                let mut names = Vec::new();
                for m in dicts(Some(all))? {
                    names.push(say!(word(&m, "id")?, " (", word(&m, "label")?, ")"));
                }
                problems.push(say!(
                    "step ",
                    n,
                    ": there is no machine ",
                    super::say::repr(key.into_pyobject(py)?.as_any())?,
                    "; the machines are: ",
                    join(", ", &names)
                ));
                continue;
            }
            Err(e) => return Err(e),
        };
        let got = fit("fit")?.call1((&needs, &machine))?;
        let label: Text = got.getattr("label")?.str()?.extract()?;
        if !got.getattr("ok")?.is_truthy()? {
            let reasons: Vec<Text> = got.getattr("reasons")?.extract()?;
            let offer: Text = fit("offer")?
                .call1((&needs, got.getattr("machine")?, &got))?
                .extract()?;
            problems.push(say!(
                "step ",
                n,
                " (",
                crate::data::string(&entry)?,
                ") does not fit on ",
                label,
                ": ",
                join("; ", &reasons),
                ". ",
                offer,
                " Tell the person why in one plain sentence, and place it where it fits or leave it on this PC"
            ));
            continue;
        }
        if local {
            s.set_item("machine", "local")?;
            s.set_item("machine_label", "This PC")?;
        } else {
            s.set_item("machine", machine.get_item("id")?.str()?)?;
            s.set_item("machine_label", got.getattr("label")?)?;
        }
    }
    Ok(problems)
}

// Puts the routes and steps of ``steps``, a plan replacing ``before``, where the person put the same ones of that (a
//   route by its name, a step by its number and entry), when they still fit there.
#[pyfunction]
fn keep_places(py: Python<'_>, before: Any<'_>, steps: Vec<Dict<'_>>) -> PyResult<()> {
    for old in dicts(Some(before))? {
        let placed = old.get_item("placed_by")?.is_some_and(|p| is(&p, "you"));
        let Some(machine) = some(&old, "machine")?.filter(|_| placed) else {
            continue;
        };
        let route = some(&old, "route")?;
        for s in &steps {
            let its = s.get_item("route")?;
            let mine = match &route {
                Some(route) => same(its.as_ref(), Some(route))?,
                None => {
                    at(s, "n")?.eq(at(&old, "n")?)?
                        && at(s, "entry")?.eq(at(&old, "entry")?)?
                        && its.is_none_or(|r| r.is_none())
                }
            };
            if !mine || on(s, "machine")? || on(s, "owner")? {
                continue;
            }
            let mut fits = false;
            for c in dicts(Some(call(
                py,
                "harness.machines.beside",
                "choices",
                (vec![s],),
            )?))? {
                fits = fits || at(&c, "id")?.eq(&machine)? && at(&c, "fits")?.is_truthy()?;
            }
            if fits {
                s.set_item("machine", &machine)?;
                let label = some(&old, "machine_label")?;
                s.set_item(
                    "machine_label",
                    label.unwrap_or_else(|| PyString::new(py, "").into_any()),
                )?;
                s.set_item("placed_by", "you")?;
            }
        }
    }
    Ok(())
}

// ------------------------------------------------------------------ models

// Returns: The models of ``works`` to name in place of ``want``: those of its connection (at most INSTEAD), else the
//   first of each connection.
fn instead(want: &Text, works: Vec<Text>) -> Vec<Text> {
    let route = say!(want.before("/"), "/");
    let of = |r: &Text| {
        let (r, route): (&[u8], &[u8]) = (r.as_ref(), route.as_ref());
        r.starts_with(route)
    };
    if works.iter().any(of) {
        return works.into_iter().filter(of).take(INSTEAD).collect();
    }
    let mut firsts: IndexMap<Text, Text> = IndexMap::new();
    for r in works {
        firsts.entry(r.before("/")).or_insert(r);
    }
    firsts.into_values().collect()
}

// Returns: The models a run can be set to: ``given``, or those of the person's connections (none, where they cannot be
//   read).
fn connected(py: Python<'_>, given: Option<Vec<Text>>) -> PyResult<Vec<Text>> {
    if let Some(given) = given {
        return Ok(given);
    }
    let read = call(py, PLANNER, "_offered", ()).and_then(|r| r.extract());
    Ok(quiet(py, read)?.unwrap_or_default())
}

// What step ``s``'s entry runs on: its manifest, None where its entry is not known here (the run says so if it cannot).
struct Speaks<'py>(Option<Any<'py>>);

impl<'py> Speaks<'py> {
    fn of(s: &Dict<'py>) -> PyResult<Self> {
        let py = s.py();
        let read = || -> PyResult<Option<Any<'py>>> {
            let e = call(
                py,
                "harness.entries.registry",
                "get",
                (text_at(s, "entry")?,),
            )?;
            Ok(if e.is_none() {
                None
            } else {
                Some(e.getattr("manifest")?)
            })
        };
        Ok(Speaks(quiet(py, read())?.flatten()))
    }

    fn on(&self, model: &Text) -> PyResult<bool> {
        let Some(m) = &self.0 else { return Ok(true) };
        let py = m.py();
        let runs = call(py, "harness.entries.support", "runs_on", (m, model));
        Ok(quiet(py, runs.and_then(|r| r.is_truthy()))?.unwrap_or(true))
    }

    fn of_all(&self, all: &[Text]) -> PyResult<Vec<Text>> {
        let mut out = Vec::new();
        for model in all {
            if self.on(model)? {
                out.push(model.clone());
            }
        }
        Ok(out)
    }
}

fn or_none(all: &[Text], none: &str) -> Text {
    if all.is_empty() {
        none.into()
    } else {
        join(", ", all)
    }
}

// Puts on each checked step of ``steps`` the model its raw step pins (harness.haskap_agents.planner.step_models).
// Returns: The problems found, with models that would work instead.
#[pyfunction]
fn step_models(
    py: Python<'_>,
    raw: Any<'_>,
    steps: Vec<Dict<'_>>,
    offered: Option<Vec<Text>>,
) -> PyResult<Vec<Text>> {
    let mut asked = false;
    if let Ok(raw) = raw.cast::<PyList>() {
        for s in raw.iter().filter_map(|s| as_dict(&s)) {
            asked |= !text_at(&s, "model")?.trimmed().is_empty();
        }
    }
    if !asked {
        return Ok(Vec::new());
    }
    let offered = connected(py, offered)?;
    let mut problems = Vec::new();
    for s in &steps {
        let want = match raw_of(&raw, s)? {
            Some(r) => text_at(&r, "model")?.trimmed(),
            None => continue,
        };
        if want.is_empty() {
            continue;
        }
        let speaks = Speaks::of(s)?;
        let n = word(s, "n")?;
        if !offered.contains(&want) {
            let works = instead(&want, speaks.of_all(&offered)?);
            problems.push(say!(
                "step ",
                n,
                ": ",
                want,
                " is not one of the connected models; the ones this step can use are: ",
                or_none(&works, "none")
            ));
        } else if !speaks.on(&want)? {
            let works = instead(&want, speaks.of_all(&offered)?);
            problems.push(say!(
                "step ",
                n,
                " (",
                word(s, "entry")?,
                ") cannot use ",
                want,
                "; the connected models it can use are: ",
                or_none(&works, "none (say which connection would make it work)")
            ));
        } else {
            s.set_item("model", want)?;
            for k in ["spread", "model_why"] {
                if s.contains(k)? {
                    s.del_item(k)?;
                }
            }
        }
    }
    Ok(problems)
}

// Checks the model each raw step names for the second agent that tries it (its "race"), as step_models does a step's own.
// Returns: The problems found.
#[pyfunction]
fn race_models(
    py: Python<'_>,
    steps: Vec<Dict<'_>>,
    offered: Option<Vec<Text>>,
) -> PyResult<Vec<Text>> {
    let mut out = Vec::new();
    for s in &steps {
        let Some(r) = s.get_item("race")?.and_then(|r| as_dict(&r)) else {
            continue;
        };
        if !on(&r, "model")? {
            continue;
        }
        let second = if on(&r, "entry")? {
            r.copy()?
        } else {
            let own = PyDict::new(py);
            for k in ["entry", "entry_point", "agent"] {
                own.set_item(k, s.get_item(k)?)?;
            }
            own
        };
        second.set_item("n", 1)?;
        let named = PyList::new(py, [dict!(py, {"model" => at(&r, "model")?})])?;
        for w in step_models(py, named.into_any(), vec![second], offered.clone())? {
            out.push(say!(
                "step ",
                word(s, "n")?,
                ", its second agent: ",
                unnumbered(&w)
            ));
        }
    }
    Ok(out)
}

// Returns: Problem ``w`` of a plan of one step without that step's number before it.
pub fn unnumbered(w: &Text) -> Text {
    let mut rest: &[u8] = w.as_ref();
    for start in ["step 1: ", "step 1 "] {
        rest = rest.strip_prefix(start.as_bytes()).unwrap_or(rest);
    }
    Text::part(rest)
}

// Returns: For a plan whose person chose Mix (setup "model_mix"), the problem of each step whose entry calls a model and
//   has none pinned (harness.haskap_agents.planner.mix_problems).
#[pyfunction]
fn mix_problems(
    py: Python<'_>,
    setup: Option<Dict<'_>>,
    steps: Vec<Dict<'_>>,
    offered: Option<Vec<Text>>,
) -> PyResult<Vec<Text>> {
    let mixes = setup
        .map(|s| on(&s, "model_mix"))
        .transpose()?
        .unwrap_or(false);
    if !mixes {
        return Ok(Vec::new());
    }
    let offered = connected(py, offered)?;
    let mut out = Vec::new();
    for s in &steps {
        if on(s, "model")? {
            continue;
        }
        let speaks = Speaks::of(s)?;
        let calls = match &speaks.0 {
            Some(m) => {
                let calls = call(py, "harness.entries.manifest", "calls_model", (m,));
                quiet(py, calls.and_then(|c| c.is_truthy()))?.unwrap_or(false)
            }
            None => false,
        };
        if calls {
            out.push(say!(
                "step ",
                word(s, "n")?,
                ": the person chose Mix, so give it a model (route/model) suited to what it does and worth its cost; \
                 the connected models it can use are: ",
                or_none(&speaks.of_all(&offered)?, "none")
            ));
        }
    }
    Ok(out)
}

// ------------------------------------------------------------------ the project's facts

// Returns: Whether a step of ``raw`` names facts of the project's memory.
#[pyfunction]
fn names_memory(raw: Any<'_>) -> PyResult<bool> {
    let Ok(raw) = raw.cast::<PyList>() else {
        return Ok(false);
    };
    for s in raw.iter().filter_map(|s| as_dict(&s)) {
        if on(&s, "memory")? {
            return Ok(true);
        }
    }
    Ok(false)
}

// Puts on each checked step of ``steps`` the facts its raw step names ("memory"), each one of ``have``.
// Returns: The problems found.
#[pyfunction]
fn step_memory(raw: Any<'_>, steps: Vec<Dict<'_>>, have: HashSet<Text>) -> PyResult<Vec<Text>> {
    let mut problems = Vec::new();
    for s in &steps {
        let named = match raw_of(&raw, s)? {
            Some(r) => some(&r, "memory")?,
            None => None,
        };
        let Some(named) = named else { continue };
        let n = word(s, "n")?;
        let refs: Option<Vec<Text>> = named
            .cast::<PyList>()
            .ok()
            .and_then(|l| l.iter().map(|r| r.extract().ok()).collect());
        let Some(refs) = refs else {
            problems.push(say!("step ", n, ": 'memory' lists fact ids such as \"m3\""));
            continue;
        };
        let bad: Vec<Text> = refs
            .iter()
            .filter(|r| !have.contains(*r))
            .cloned()
            .collect();
        if !bad.is_empty() {
            problems.push(say!(
                "step ",
                n,
                ": ",
                join(", ", &bad),
                " is not a current fact of this project's memory"
            ));
            continue;
        }
        let once: indexmap::IndexSet<Text> = refs.into_iter().collect();
        s.set_item("memory", once.into_iter().collect::<Vec<_>>())?;
    }
    Ok(problems)
}

// Returns: The steps the plan of ``steps`` puts on a machine other than this PC, as Haskap is told them.
pub fn placed(steps: &[Dict<'_>]) -> PyResult<Vec<Text>> {
    let mut out = Vec::new();
    for s in steps {
        if there(s, "machine")?.is_some_and(|m| !is(&m, "") && !is(&m, "local")) {
            out.push(say!(
                "step ",
                word(s, "n")?,
                " on ",
                word(s, "machine_label")?
            ));
        }
    }
    Ok(out)
}

// Returns: The items of ``value`` as dicts, those that are none left out.
pub fn only_dicts<'py>(value: &Any<'py>) -> PyResult<Vec<Dict<'py>>> {
    Ok(items(value)?.iter().filter_map(as_dict).collect())
}

// Returns: ``value`` as a dict, an empty one for what is none.
pub fn or_empty<'py>(value: Option<Any<'py>>, py: Python<'py>) -> PyResult<Dict<'py>> {
    match value {
        Some(v) if as_dict(&v).is_some() => dict_of(v),
        _ => Ok(PyDict::new(py)),
    }
}

// What harness/haskap_agents/planner.py calls.
#[pymodule(name = "plan_checks")]
pub mod part {
    #[pymodule_export]
    use super::{
        keep_places, mix_problems, names_memory, race_models, step_machines, step_memory,
        step_models,
    };
}
