// harness/platform/shared/native/src/haskap_agents/ledger.rs
// Purpose: A conversation's ledger brought up to what happened: each kind of event applied to it (a decision, the plan,
//   a run), the events its conversation's record stands for, and those of a run's own record. The ledger is the dict its
//   file holds (harness/haskap_agents/ledger.py says what is in it).
// Used by: harness/haskap_agents/ledger.py, through harness/platform/shared/native/src/lib.rs.

use std::collections::{HashMap, HashSet};
use std::path::PathBuf;
use std::time::UNIX_EPOCH;

use pyo3::exceptions::PyValueError;
use pyo3::prelude::*;
use pyo3::types::{PyBool, PyDict, PyFloat, PyInt, PyList};

use crate::chars;
use crate::data::{
    Any, Dict, as_dict, call, dict, dict_at, int, is, items_at, some, string, text, text_at,
};
use crate::haskap_agents::ledger_text;
use crate::py::{Text, joined};
use crate::ui::data::{cut, raw};
use crate::ui::run_steps::run_rows;

const LEDGER: &str = "harness.haskap_agents.ledger";
// The most characters kept of what a person or an agent said.
const ANSWER: usize = 300;

// Returns: ``held[key]``. Errors: KeyError.
pub fn must<'py>(held: &Dict<'py>, key: &str) -> PyResult<Any<'py>> {
    held.as_any().get_item(key)
}

// Returns: The rows of ``held[key]``.
pub fn rows<'py>(held: &Dict<'py>, key: &str) -> PyResult<Vec<Dict<'py>>> {
    let all = must(held, key)?.try_iter()?;
    all.map(|r| Ok(r?.cast_into()?)).collect()
}

fn list<'py>(held: &Dict<'py>, key: &str) -> PyResult<Bound<'py, PyList>> {
    Ok(must(held, key)?.cast_into()?)
}

// Returns: The first of ``rows`` that ``which`` says yes to.
fn first<'py>(
    rows: Vec<Dict<'py>>,
    which: impl Fn(&Dict<'py>) -> PyResult<bool>,
) -> PyResult<Option<Dict<'py>>> {
    for row in rows {
        if which(&row)? {
            return Ok(Some(row));
        }
    }
    Ok(None)
}

// Returns: Whether ``held.get(key) == value``.
fn same<'py>(held: &Dict<'py>, key: &str, value: impl IntoPyObject<'py>) -> PyResult<bool> {
    raw(held, key)?.eq(value)
}

// Returns: Whether ``held`` has all of ``with`` already.
fn has_all(held: &Dict<'_>, with: &Dict<'_>) -> PyResult<bool> {
    for (k, v) in with {
        let had = held.get_item(k)?;
        if !had.map_or_else(|| Ok(v.is_none()), |h| h.eq(&v))? {
            return Ok(false);
        }
    }
    Ok(true)
}

pub fn active(row: &Dict<'_>) -> PyResult<bool> {
    Ok(is(&raw(row, "status")?, "active"))
}

// Returns: ``str(held.get(key) or "")[:n]``.
fn short(held: &Dict<'_>, key: &str, n: usize) -> PyResult<Text> {
    Ok(cut(text_at(held, key)?, n))
}

// Returns: The same with every gap in it one space.
fn flat(held: &Dict<'_>, key: &str, n: usize) -> PyResult<Text> {
    Ok(cut(text_at(held, key)?.squeezed(), n))
}

// Returns: ``text`` as two that say the same are compared: small letters, single spaces, no marks around it.
fn norm(text: &Text) -> Vec<u8> {
    let small = chars::flat(&chars::lowered(text.as_ref()));
    let mark = |c: u32| char::from_u32(c).is_some_and(|c| " .!?;:,\"'“”‘’".contains(c));
    chars::rstrip(chars::lstrip(&small, mark), mark).to_vec()
}

// Returns: The local date of ``at``.
fn said(py: Python<'_>, at: f64) -> PyResult<Any<'_>> {
    call(py, LEDGER, "said", (at,))
}

// Returns: ``value`` as a number, None for what is no number.
fn number(value: &Any<'_>) -> PyResult<Option<f64>> {
    if value.is_instance_of::<PyFloat>() || value.is_instance_of::<PyInt>() {
        return value.extract().map(Some);
    }
    Ok(None)
}

// Returns: ``float(held.get(key) or other)``.
pub fn float_at(held: &Dict<'_>, key: &str, other: f64) -> PyResult<f64> {
    match some(held, key)? {
        Some(v) => held
            .py()
            .get_type::<PyFloat>()
            .call1((v,))?
            .extract::<f64>(),
        None => Ok(other),
    }
}

// Returns: The first of ``held``'s ``keys`` with something in it, as text.
fn either(held: &Dict<'_>, keys: [&str; 2]) -> PyResult<Text> {
    match some(held, keys[0])? {
        Some(v) => string(&v),
        None => text_at(held, keys[1]),
    }
}

// Returns: The next id of ``rows``: "d4" after "d3".
fn next_id(rows: &[Dict<'_>], prefix: &str) -> PyResult<String> {
    let mut top = 0;
    for r in rows {
        let id = text_at(r, "id")?;
        let digits = &id.as_ref()[chars::at(id.as_ref(), 1)..];
        if digits.iter().all(u8::is_ascii_digit) {
            let n = std::str::from_utf8(digits)
                .ok()
                .and_then(|d| d.parse().ok());
            top = top.max(n.unwrap_or(0u64));
        }
    }
    Ok(format!("{prefix}{}", top + 1))
}

// Returns: Each of ``held.get(key) or []`` as text, at most ``most``.
fn texts(held: &Dict<'_>, key: &str, most: usize) -> PyResult<Vec<Text>> {
    let all = items_at(held, key)?;
    all.iter().take(most).map(string).collect()
}

fn task(led: &Dict<'_>, ev: &Dict<'_>) -> PyResult<bool> {
    let py = led.py();
    let new = match as_dict(&raw(ev, "task")?) {
        None => py.None().into_bound(py),
        Some(t) => {
            let saved = py.import("harness.record.saved_workflows")?;
            let most: usize = saved.getattr("MAX_LINES")?.extract()?;
            dict!(py, {
                "version" => int(&raw(&t, "version")?, 0)?,
                "title" => text_at(&t, "title")?,
                "goal" => text_at(&t, "goal")?,
                "request" => short(&t, "request", 600)?,
                "done_when" => texts(&t, "done_when", most)?,
                "kill_criteria" => texts(&t, "kill_criteria", 8)?,
            })
            .into_any()
        }
    };
    if same(led, "task", &new)? {
        return Ok(false);
    }
    led.set_item("task", new)?;
    Ok(true)
}

fn decision(led: &Dict<'_>, ev: &Dict<'_>, at: f64) -> PyResult<bool> {
    let words = flat(ev, "text", 400)?;
    if words.is_empty() {
        return Ok(false);
    }
    let key = text_at(ev, "key")?;
    let had = rows(led, "decisions")?;
    let mine = norm(&words);
    for d in &had {
        let twin = if key.is_empty() {
            norm(&text(&must(d, "text")?)?) == mine
        } else {
            same(d, "key", &key)?
        };
        if twin {
            return Ok(false);
        }
    }
    let by = text_at(ev, "by")?;
    let row = dict!(led.py(), {
        "id" => next_id(&had, "d")?,
        "key" => key,
        "text" => words,
        "by" => if by.is_empty() { "person".into() } else { by },
        "source" => text_at(ev, "source")?,
        "said" => said(led.py(), at)?,
        "at" => at,
    });
    if let Some(sets) = some(ev, "sets")? {
        row.set_item("sets", string(&sets)?)?;
    }
    list(led, "decisions")?.append(&row)?;
    led.set_item("last", must(&row, "id")?)?;
    Ok(true)
}

fn standing(led: &Dict<'_>, ev: &Dict<'_>, at: f64) -> PyResult<bool> {
    let py = led.py();
    let words = flat(ev, "text", ANSWER)?;
    if words.is_empty() {
        return Ok(false);
    }
    let had = rows(led, "standing")?;
    let mine = norm(&words);
    let twin = first(had.clone(), |r| {
        Ok(active(r)? && norm(&text(&must(r, "text")?)?) == mine)
    })?;
    if let Some(twin) = twin {
        led.set_item("last", must(&twin, "id")?)?;
        return Ok(false);
    }
    let (when, by) = (text_at(ev, "said")?, text_at(ev, "by")?);
    let row = dict!(py, {
        "id" => next_id(&had, "r")?,
        "text" => &words,
        "said" => if when.is_empty() { said(py, at)?.extract()? } else { when },
        "at" => float_at(ev, "said_at", at)?,
        "kept" => at,
        "by" => if by.is_empty() { "person".into() } else { by },
        "status" => "active",
    });
    list(led, "standing")?.append(&row)?;
    let left = PyList::empty(py);
    for p in items_at(led, "proposed")? {
        let p = p.cast_into::<PyDict>()?;
        let its = norm(&text_at(&p, "text")?);
        if !chars::has(&mine, &its) && !chars::has(&its, &mine) {
            left.append(p)?;
        }
    }
    led.set_item("proposed", left)?;
    led.set_item("last", must(&row, "id")?)?;
    Ok(true)
}

fn forget(led: &Dict<'_>, ev: &Dict<'_>, at: f64) -> PyResult<bool> {
    let id = raw(ev, "id")?;
    let row = first(rows(led, "standing")?, |r| {
        Ok(must(r, "id")?.eq(&id)? && active(r)?)
    })?;
    let Some(row) = row else { return Ok(false) };
    row.set_item("status", "forgotten")?;
    row.set_item("forgotten_at", at)?;
    row.set_item("forgotten", said(led.py(), at)?)?;
    led.set_item("last", must(&row, "id")?)?;
    Ok(true)
}

fn proposed(led: &Dict<'_>, ev: &Dict<'_>, at: f64) -> PyResult<bool> {
    let py = led.py();
    let mut had = HashSet::new();
    for r in rows(led, "standing")? {
        if active(&r)? {
            had.insert(norm(&text(&must(&r, "text")?)?));
        }
    }
    let new = PyList::empty(py);
    for p in items_at(ev, "items")? {
        let Some(p) = as_dict(&p) else { continue };
        if some(&p, "text")?.is_none() {
            continue;
        }
        let (words, when) = (flat(&p, "text", ANSWER)?, text_at(&p, "said")?);
        let when = if when.is_empty() {
            said(py, at)?.extract()?
        } else {
            when
        };
        let at = float_at(&p, "at", at)?;
        if !had.contains(&norm(&words)) {
            new.append(dict!(py, {"text" => words, "said" => when, "at" => at}))?;
        }
    }
    if same(led, "proposed", &new)? {
        return Ok(false);
    }
    led.set_item("proposed", new)?;
    Ok(true)
}

fn proposed_clear(led: &Dict<'_>) -> PyResult<bool> {
    if some(led, "proposed")?.is_none() {
        return Ok(false);
    }
    led.set_item("proposed", PyList::empty(led.py()))?;
    Ok(true)
}

fn question(led: &Dict<'_>, ev: &Dict<'_>, at: f64) -> PyResult<bool> {
    let key = text_at(ev, "key")?;
    if key.is_empty() {
        return Ok(false);
    }
    let answered = is(&raw(ev, "state")?, "answered");
    let state = if answered { "answered" } else { "open" };
    let answer = short(ev, "answer", ANSWER)?;
    let row = first(rows(led, "questions")?, |q| must(q, "key")?.eq(&key))?;
    let Some(row) = row else {
        list(led, "questions")?.append(dict!(led.py(), {
            "key" => key,
            "text" => short(ev, "text", ANSWER)?,
            "state" => state,
            "answer" => answer,
            "at" => at,
        }))?;
        return Ok(true);
    };
    if is(&must(&row, "state")?, state) && (!answered || same(&row, "answer", &answer)?) {
        return Ok(false);
    }
    row.set_item("state", state)?;
    row.set_item("answer", answer)?;
    row.set_item("at", at)?;
    Ok(true)
}

// The person's answers that set something of the plan, and what the run is set up with.
struct Setup<'py> {
    setup: Dict<'py>,
    words: Dict<'py>,
    picked: HashMap<Text, Dict<'py>>,
}

impl<'py> Setup<'py> {
    fn of(led: &Dict<'py>, ev: &Dict<'py>) -> PyResult<Self> {
        let dict_of = |held: Any<'py>| as_dict(&held).unwrap_or_else(|| PyDict::new(led.py()));
        let setup = dict_of(raw(ev, "setup")?);
        let mut picked = HashMap::new();
        for d in rows(led, "decisions")? {
            if let Some(sets) = some(&d, "sets")? {
                picked.insert(string(&sets)?, d);
            }
        }
        let words = dict_of(raw(&setup, "words")?);
        Ok(Setup {
            setup,
            words,
            picked,
        })
    }

    // Returns: Whether the whole plan runs on another machine.
    fn machine(&self) -> PyResult<bool> {
        let machine = some(&self.setup, "machine")?;
        Ok(machine.is_some_and(|m| !is(&m, "local")))
    }

    // Returns: What the person chose for ``key``, in their words or its own.
    fn chosen(&self, key: &str) -> PyResult<Text> {
        let words = text_at(&self.words, key)?;
        if words.is_empty() {
            return string(&must(&self.setup, key)?);
        }
        Ok(words)
    }

    // Returns: That they chose it, and when.
    fn you_chose(&self, key: &str) -> PyResult<Text> {
        let mut out = joined(&[&"you chose “", &self.chosen(key)?, &"”"]);
        if let Some(d) = self.picked.get(&Text::from(key)) {
            out.push(" on ");
            out.push(string(&must(d, "said")?)?);
        }
        Ok(out)
    }

    // Returns: Why step ``s`` has the model and machine it has: the person's answers that set them, its own needs
    //   and the standing requests it follows (``asked``).
    fn why(&self, s: &Dict<'py>, asked: &[(Text, Text)]) -> PyResult<Dict<'py>> {
        let picked = some(s, "spread")?.is_some() || some(s, "saved_agent")?.is_some();
        let model = match some(s, "model_why")? {
            // (Spread models picked it, or it is one of the person's saved agents on its own list of models.)
            Some(why) if picked => string(&why)?,
            _ if some(s, "model")?.is_some() => "the plan step names it".into(),
            _ if some(&self.setup, "model")?.is_some() => self.you_chose("model")?,
            _ => "chosen when the plan starts".into(),
        };
        let mut machine = Text::default();
        for (when, words) in asked.iter().filter(|(_, words)| !words.is_empty()) {
            if !machine.is_empty() {
                machine.push("; ");
            }
            machine.push(joined(&[&"you asked on ", when, &": “", words, &"”"]));
        }
        if machine.is_empty() {
            let own = some(s, "machine")?.is_some();
            machine = match some(s, "needs_words")? {
                Some(needs) if own => joined(&[&"it needs ", &string(&needs)?]),
                _ if own => "Haskap placed it there and checked it fits".into(),
                _ if self.machine()? => self.you_chose("machine")?,
                _ => "this PC, the default".into(),
            };
        }
        Ok(dict!(s.py(), {"model" => model, "machine" => machine}))
    }
}

// What a step of the plan is told of the run's step for it.
const RAN: [&str; 6] = [
    "state",
    "spend_usd",
    "requests",
    "started",
    "ended",
    "minutes",
];

// Returns: The steps of the ledger's plan.
pub fn plan_steps<'py>(led: &Dict<'py>) -> PyResult<Vec<Dict<'py>>> {
    let steps = items_at(&dict_at(led, "plan")?, "steps")?;
    steps.into_iter().map(|s| Ok(s.cast_into()?)).collect()
}

fn plan(led: &Dict<'_>, ev: &Dict<'_>) -> PyResult<bool> {
    let py = led.py();
    let setup = Setup::of(led, ev)?;
    let conn = text_at(ev, "connection")?;
    let old = PyDict::new(py);
    for s in plan_steps(led)? {
        old.set_item((must(&s, "n")?, must(&s, "entry")?), s)?;
    }
    let steps = PyList::empty(py);
    for s in items_at(ev, "steps")? {
        let Some(s) = as_dict(&s) else { continue };
        let entry = text_at(&s, "entry")?;
        if entry.is_empty() {
            continue;
        }
        let model = match text_at(&s, "model")? {
            m if m.is_empty() => text_at(&setup.setup, "model")?,
            m => m,
        };
        let machine = match either(&s, ["machine_label", "machine"])? {
            m if !m.is_empty() => m,
            _ if setup.machine()? => setup.chosen("machine")?,
            _ => "This PC".into(),
        };
        let (asked, mut told) = (PyList::empty(py), Vec::new());
        for a in items_at(&s, "asked")? {
            let Some(a) = as_dict(&a) else { continue };
            let (words, when) = (text_at(&a, "text")?, text_at(&a, "said")?);
            asked.append(
                dict!(py, {"id" => text_at(&a, "id")?, "text" => &words, "said" => &when}),
            )?;
            told.push((when, words));
        }
        let row = dict!(py, {
            "n" => int(&raw(&s, "n")?, steps.len() as i64 + 1)?,
            "entry" => &entry,
            "agent" => either(&s, ["agent", "entry"])?,
            "does" => short(&s, "does", 240)?,
            "model" => &model,
            "connection" => if model.is_empty() { &conn } else { &model }.before("/"),
            "machine" => machine,
            "asked" => asked,
            // (Spread's pick and its reason, as the step records them: spread.assign_steps.)
            "spread" => some(&s, "spread")?.is_some(),
            "model_why" => text_at(&s, "model_why")?,
            "state" => "planned",
            "spend_usd" => py.None(),
            "requests" => py.None(),
            "started" => "",
            "ended" => "",
            "minutes" => py.None(),
            "why" => setup.why(&s, &told)?,
        });
        if let Some(was) = old.get_item((must(&row, "n")?, &entry))? {
            let was = was.cast_into::<PyDict>()?;
            for k in RAN {
                if let Some(v) = was.get_item(k)? {
                    row.set_item(k, v)?;
                }
            }
        }
        steps.append(row)?;
    }
    let new = dict!(py, {"task_version" => int(&raw(ev, "task_version")?, 0)?, "steps" => steps});
    if same(led, "plan", &new)? {
        return Ok(false);
    }
    led.set_item("plan", new)?;
    Ok(true)
}

// Has each step of the plan take the state, spend, requests and time of the run's step for it (``steps``).
// Returns: Whether that changed one.
fn plan_ran<'py>(led: &Dict<'py>, steps: &Bound<'py, PyList>) -> PyResult<bool> {
    let py = led.py();
    if steps.is_empty() || some(led, "plan")?.is_none() {
        return Ok(false);
    }
    let (by_node, by_entry) = (PyDict::new(py), PyDict::new(py));
    for s in steps {
        by_node.set_item(s.get_item("node")?, &s)?;
        by_entry.set_item(s.get_item("entry")?, &s)?;
    }
    let mut changed = false;
    for p in plan_steps(led)? {
        let id = call(py, "harness.haskap_agents.planner", "_nid", (&p,))?;
        let ran = match by_node.get_item(id)? {
            None => by_entry.get_item(must(&p, "entry")?)?,
            found => found,
        };
        let Some(ran) = ran else { continue };
        let ran = ran.cast_into::<PyDict>()?;
        let ended = must(&ran, "ended")?;
        let new = dict!(py, {
            "state" => match some(&ran, "state")? {
                Some(state) => state,
                None => must(&p, "state")?,
            },
            "spend_usd" => must(&ran, "usd")?,
            "requests" => must(&ran, "requests")?,
            "started" => must(&ran, "started")?,
            "ended" => &ended,
            "minutes" => if ended.is_truthy()? {
                call(py, LEDGER, "_minutes", (must(&ran, "started")?, &ended))?
            } else {
                py.None().into_bound(py)
            },
        });
        if !has_all(&p, &new)? {
            p.update(new.as_mapping())?;
            changed = true;
        }
    }
    Ok(changed)
}

fn run(led: &Dict<'_>, ev: &Dict<'_>, at: f64) -> PyResult<bool> {
    let py = led.py();
    let rid = text_at(ev, "run_id")?;
    if rid.is_empty() {
        return Ok(false);
    }
    let steps = PyList::empty(py);
    for s in items_at(ev, "steps")? {
        let Some(s) = as_dict(&s) else { continue };
        steps.append(dict!(py, {
            "node" => text_at(&s, "node")?,
            "entry" => text_at(&s, "entry")?,
            "state" => text_at(&s, "state")?,
            "requests" => raw(&s, "requests")?,
            "usd" => raw(&s, "usd")?,
            "started" => text_at(&s, "started")?,
            "ended" => text_at(&s, "ended")?,
        }))?;
    }
    let (row, mut changed) = match first(rows(led, "runs")?, |r| must(r, "run_id")?.eq(&rid))? {
        Some(row) => (row, false),
        None => {
            let row = dict!(py, {
                "run_id" => &rid, "state" => "starting", "outcome" => "", "model" => "",
                "spent_usd" => py.None(), "max_usd" => py.None(), "started" => "", "at" => at,
                "sig" => "", "steps" => PyList::empty(py),
            });
            list(led, "runs")?.append(&row)?;
            (row, true)
        }
    };
    let mut set = |k: &str, new: &Any<'_>, had: Any<'_>| -> PyResult<()> {
        if !had.eq(new)? {
            row.set_item(k, new)?;
            changed = true;
        }
        Ok(())
    };
    for k in [
        "state",
        "outcome",
        "model",
        "spent_usd",
        "max_usd",
        "started",
        "sig",
    ] {
        if let Some(v) = ev.get_item(k)? {
            set(k, &v, raw(&row, k)?)?;
        }
    }
    if ev.contains("drove")? {
        let had = PyList::empty(py).into_any();
        let new = PyList::new(py, items_at(ev, "drove")?)?.into_any();
        set("drove", &new, some(&row, "drove")?.unwrap_or(had))?;
    }
    if ev.contains("steps")? {
        set("steps", steps.as_any(), raw(&row, "steps")?)?;
    }
    changed |= plan_ran(led, &steps)?;
    for d in items_at(ev, "deliverables")? {
        changed |= deliverable(led, &d.cast_into()?, &rid, at)?;
    }
    for d in items_at(ev, "decisions")? {
        if let Some(d) = as_dict(&d) {
            changed |= approval(led, &d, &rid, at)?;
        }
    }
    if let Some(pr) = as_dict(&raw(ev, "pull_request")?) {
        changed |= pull_request(led, &pr, &rid, at)?;
    }
    Ok(changed)
}

fn deliverable(led: &Dict<'_>, ev: &Dict<'_>, rid: &Text, at: f64) -> PyResult<bool> {
    let id = either(ev, ["id", "name"])?;
    if id.is_empty() {
        return Ok(false);
    }
    let name = text_at(ev, "name")?;
    let row = dict!(led.py(), {
        "id" => &id,
        "run_id" => rid,
        "entry" => text_at(ev, "entry")?,
        "name" => if name.is_empty() { &id } else { &name },
        "kind" => text_at(ev, "kind")?,
        "version" => int(&raw(ev, "version")?, 1)?,
        "check" => text_at(ev, "check")?,
        "where" => short(ev, "where", ANSWER)?,
    });
    let old = first(rows(led, "deliverables")?, |d| {
        Ok(must(d, "run_id")?.eq(rid)? && must(d, "id")?.eq(&id)?)
    })?;
    if let Some(old) = old {
        if has_all(&old, &row)? {
            return Ok(false);
        }
        old.update(row.as_mapping())?;
        old.set_item("at", at)?;
        return Ok(true);
    }
    row.set_item("at", at)?;
    list(led, "deliverables")?.append(row)?;
    Ok(true)
}

fn approval(led: &Dict<'_>, ev: &Dict<'_>, rid: &Text, at: f64) -> PyResult<bool> {
    let py = led.py();
    let key = text_at(ev, "key")?;
    if key.is_empty() || first(rows(led, "approvals")?, |a| same(a, "key", &key))?.is_some() {
        return Ok(false);
    }
    let what = text_at(ev, "what")?;
    let (took, note) = (text_at(ev, "decision")?, short(ev, "note", ANSWER)?);
    list(led, "approvals")?.append(dict!(py, {
        "key" => &key, "run_id" => rid, "what" => &what, "decision" => &took, "note" => &note,
        "at" => at, "said" => said(py, at)?,
    }))?;
    let what = if what.is_empty() {
        joined(&[&"Run ", rid])
    } else {
        what
    };
    let mut words = joined(&[&what, &": ", &took]);
    if !note.is_empty() {
        words.push(joined(&[&" (", &note, &")"]));
    }
    let told = dict!(py, {
        "key" => joined(&[&"approval:", &key]), "by" => "person", "source" => "approval",
        "text" => words,
    });
    decision(led, &told, at)?;
    Ok(true)
}

fn pull_request(led: &Dict<'_>, ev: &Dict<'_>, rid: &Text, at: f64) -> PyResult<bool> {
    let checks = texts(ev, "checks", 10)?;
    let checks: Vec<Text> = checks.into_iter().map(|c| cut(c, 200)).collect();
    let row = dict!(led.py(), {
        "run_id" => rid,
        "repo" => text_at(ev, "repo")?,
        "number" => raw(ev, "number")?,
        "url" => text_at(ev, "url")?,
        "state" => text_at(ev, "state")?,
        "draft" => some(ev, "draft")?.is_some(),
        "branch" => text_at(ev, "branch")?,
        "checks" => checks,
    });
    if let Some(old) = as_dict(&raw(led, "pull_request")?)
        && has_all(&old, &row)?
    {
        return Ok(false);
    }
    row.set_item("at", at)?;
    led.set_item("pull_request", row)?;
    Ok(true)
}

// Returns: The row of the agent ``id`` that is in the chat now.
fn here<'py>(led: &Dict<'py>, id: &Any<'py>) -> PyResult<Option<Dict<'py>>> {
    first(rows(led, "chat")?, |a| {
        Ok(must(a, "id")?.eq(id)? && some(a, "left")?.is_none())
    })
}

fn agent_joined(led: &Dict<'_>, ev: &Dict<'_>, at: f64) -> PyResult<bool> {
    let py = led.py();
    let id = text_at(ev, "id")?;
    if id.is_empty() {
        return Ok(false);
    }
    let its = dict!(py, {
        "name" => either(ev, ["name", "id"])?,
        "model" => text_at(ev, "model")?,
        "connection" => text_at(ev, "connection")?,
    });
    let id = id.into_pyobject(py)?.into_any();
    if let Some(row) = here(led, &id)? {
        if has_all(&row, &its)? {
            return Ok(false);
        }
        row.update(its.as_mapping())?;
        return Ok(true);
    }
    let row = dict!(py, {"id" => id});
    row.update(its.as_mapping())?;
    row.set_item("joined", at)?;
    row.set_item("left", py.None())?;
    list(led, "chat")?.append(row)?;
    Ok(true)
}

fn agent_left<'py>(led: &Dict<'py>, id: &Any<'py>, at: f64) -> PyResult<bool> {
    let row = here(led, id)?;
    if let Some(row) = &row {
        row.set_item("left", at)?;
    }
    Ok(row.is_some())
}

fn roster(led: &Dict<'_>, ev: &Dict<'_>, at: f64) -> PyResult<bool> {
    let (mut changed, mut ids) = (false, HashSet::new());
    for a in items_at(ev, "agents")? {
        let Some(a) = as_dict(&a) else { continue };
        let id = text_at(&a, "id")?;
        if !id.is_empty() {
            changed |= agent_joined(led, &a, at)?;
            ids.insert(id);
        }
    }
    for a in rows(led, "chat")? {
        let id = must(&a, "id")?;
        if some(&a, "left")?.is_none() && !id.extract().is_ok_and(|id: Text| ids.contains(&id)) {
            changed |= agent_left(led, &id, at)?;
        }
    }
    Ok(changed)
}

// The Library items the conversation holds for its next run, as its record has them now.
fn library(led: &Dict<'_>, ev: &Dict<'_>) -> PyResult<bool> {
    let py = led.py();
    let new = PyList::empty(py);
    for x in items_at(ev, "items")? {
        let Some(x) = as_dict(&x) else { continue };
        if some(&x, "id")?.is_none() {
            continue;
        }
        let by = text_at(&x, "by")?;
        new.append(dict!(py, {
            "id" => text_at(&x, "id")?,
            "name" => text_at(&x, "name")?,
            "words" => text_at(&x, "words")?,
            "by" => if by.is_empty() { "person".into() } else { by },
            "read" => text_at(&x, "read")?,
            "said" => match number(&raw(&x, "at")?)? {
                Some(at) => said(py, at)?.extract()?,
                None => Text::default(),
            },
        }))?;
    }
    if must(led, "library")?.eq(&new)? {
        return Ok(false);
    }
    led.set_item("library", new)?;
    Ok(true)
}

// A Library item given to a step of a run, as an input of that step.
fn input(led: &Dict<'_>, ev: &Dict<'_>, at: f64) -> PyResult<bool> {
    let py = led.py();
    let (rid, node, item) = (
        text_at(ev, "run_id")?,
        text_at(ev, "node")?,
        text_at(ev, "item")?,
    );
    let twin = |r: &Dict<'_>| -> PyResult<bool> {
        Ok(must(r, "run_id")?.eq(&rid)?
            && must(r, "node")?.eq(&node)?
            && must(r, "item")?.eq(&item)?)
    };
    if rid.is_empty() || item.is_empty() || first(rows(led, "inputs")?, twin)?.is_some() {
        return Ok(false);
    }
    let step = raw(ev, "step")?;
    list(led, "inputs")?.append(dict!(py, {
        "run_id" => &rid,
        "node" => &node,
        "step" => if step.is_instance_of::<PyInt>() { step } else { py.None().into_bound(py) },
        "entry" => text_at(ev, "entry")?,
        "item" => &item,
        "name" => text_at(ev, "name")?,
        "item_kind" => text_at(ev, "item_kind")?,
        "port" => text_at(ev, "port")?,
        "at" => at,
        "said" => said(py, at)?,
    }))?;
    Ok(true)
}

// What Haskap's workspace holds now (harness.haskap_agents.workspace.Workspace.summary), capped.
fn workspace(led: &Dict<'_>, ev: &Dict<'_>) -> PyResult<bool> {
    let py = led.py();
    let s = as_dict(&raw(ev, "summary")?).unwrap_or_else(|| PyDict::new(py));
    let lines = texts(&s, "lines", 12)?;
    let lines: Vec<Text> = lines.iter().map(|x| cut(x.squeezed(), ANSWER)).collect();
    let new = if some(&s, "files")?.is_some() || !lines.is_empty() {
        dict!(py, {
            "files" => int(&raw(&s, "files")?, 0)?,
            "bytes" => int(&raw(&s, "bytes")?, 0)?,
            "lines" => lines,
        })
        .into_any()
    } else {
        py.None().into_bound(py)
    };
    if same(led, "workspace", &new)? {
        return Ok(false);
    }
    led.set_item("workspace", new)?;
    Ok(true)
}

fn seen(led: &Dict<'_>, ev: &Dict<'_>) -> PyResult<bool> {
    let (key, value) = (text_at(ev, "key")?, raw(ev, "value")?);
    let had = must(led, "seen")?.cast_into::<PyDict>()?;
    if key.is_empty()
        || had
            .get_item(&key)?
            .map_or_else(|| Ok(value.is_none()), |h| h.eq(&value))?
    {
        return Ok(false);
    }
    had.set_item(key, value)?;
    Ok(true)
}

// Applies event ``ev`` of kind ``kind`` to ledger ``led``.
// Returns: Whether it changed it, or None for a kind that is none.
fn applied(led: &Dict<'_>, kind: &str, ev: &Dict<'_>, at: f64) -> PyResult<Option<bool>> {
    let rid = || text_at(ev, "run_id");
    Ok(Some(match kind {
        "task" => task(led, ev)?,
        "decision" => decision(led, ev, at)?,
        "standing" => standing(led, ev, at)?,
        "forget" => forget(led, ev, at)?,
        "proposed" => proposed(led, ev, at)?,
        "proposed_clear" => proposed_clear(led)?,
        "question" => question(led, ev, at)?,
        "plan" => plan(led, ev)?,
        "run" => run(led, ev, at)?,
        "deliverable" => deliverable(led, ev, &rid()?, at)?,
        "approval" => approval(led, ev, &rid()?, at)?,
        "pull_request" => pull_request(led, ev, &rid()?, at)?,
        "agent_joined" => agent_joined(led, ev, at)?,
        "agent_left" => agent_left(led, &raw(ev, "id")?, at)?,
        "roster" => roster(led, ev, at)?,
        "seen" => seen(led, ev)?,
        "library" => library(led, ev)?,
        "input" => input(led, ev, at)?,
        "workspace" => workspace(led, ev)?,
        _ => return Ok(None),
    }))
}

// Applies ``events`` to ledger ``led``, in order; one without its time ("at") is now's.
// Returns: Whether that changed it. Errors: ValueError for an event that is not one.
#[pyfunction]
fn apply<'py>(led: &Dict<'py>, events: Vec<Any<'py>>) -> PyResult<bool> {
    let py = led.py();
    let mut changed = false;
    for given in events {
        let mut done = None;
        if let Some(ev) = as_dict(&given)
            && let Ok(kind) = raw(&ev, "kind")?.extract::<Text>()
            && let Some(kind) = kind.plain()
        {
            let at = match number(&raw(&ev, "at")?)? {
                Some(at) => at,
                None => call(py, LEDGER, "_now", ())?.extract()?,
            };
            done = applied(led, kind, &ev, at)?;
        }
        match done {
            None => {
                let why = joined(&[&"not a ledger event: ", &given.repr()?.extract::<Text>()?]);
                return Err(PyValueError::new_err((cut(why, 200),)));
            }
            Some(false) => {}
            Some(true) => {
                changed = true;
                led.set_item("events", int(&raw(led, "events")?, 0)?.add(1)?)?;
            }
        }
    }
    Ok(changed)
}

// Returns: The events of the questions asked in the conversation (``d``), and what the person answered.
fn answers<'py>(d: &Dict<'py>, out: &Bound<'py, PyList>) -> PyResult<()> {
    let py = d.py();
    // A question, with its answer when it has one.
    let ask = |key: &Text, q: &Dict<'py>, state: &str, answer: Option<Any<'py>>| {
        let ev = dict!(py, {
            "kind" => "question", "key" => key, "text" => raw(q, "question")?, "state" => state,
        });
        if let Some(answer) = answer {
            ev.set_item("answer", answer)?;
        }
        out.append(ev)
    };
    let decided = |key: &Text, q: &Dict<'py>, answer: Any<'py>| -> PyResult<Dict<'py>> {
        let words = joined(&[&string(&raw(q, "question")?)?, &" ", &string(&answer)?]);
        Ok(dict!(py, {
            "kind" => "decision", "key" => key, "by" => "person", "source" => "answer",
            "text" => words,
        }))
    };
    for s in items_at(d, "surveys")? {
        let Some(s) = as_dict(&s) else { continue };
        let given = items_at(&s, "answers").unwrap_or_default();
        let which = string(&raw(&s, "n")?)?;
        for (i, q) in items_at(&s, "questions")?.into_iter().enumerate() {
            let q = q.cast_into::<PyDict>()?;
            let n = match q.get_item("n")? {
                Some(n) => string(&n)?,
                None => (i + 1).to_string().into(),
            };
            let key = joined(&[&"survey:", &which, &":", &n]);
            if some(&s, "rejected")?.is_some() {
                let words = "(the person rejected these)".into_pyobject(py)?.into_any();
                ask(&key, &q, "answered", Some(words))?;
                continue;
            }
            let Some(a) = given.get(i).and_then(as_dict) else {
                ask(&key, &q, "open", None)?;
                continue;
            };
            let label = raw(&a, "label")?;
            ask(&key, &q, "answered", Some(label.clone()))?;
            let ev = decided(&key, &q, label)?;
            ev.set_item("sets", text_at(&q, "sets")?)?;
            out.append(ev)?;
        }
    }
    for q in items_at(d, "questions")? {
        let Some(q) = as_dict(&q) else { continue };
        let Some(n) = some(&q, "n")? else { continue };
        let key = joined(&[&"question:", &string(&n)?]);
        let answer = raw(&q, "answer")?;
        if answer.is_none() {
            ask(&key, &q, "open", None)?;
        } else {
            ask(&key, &q, "answered", Some(answer.clone()))?;
            out.append(decided(&key, &q, answer)?)?;
        }
    }
    Ok(())
}

// Returns: Who is in the chat by the record ``d``: Haskap on ``conn``, and its guests.
fn chat<'py>(d: &Dict<'py>, conn: &Text) -> PyResult<Bound<'py, PyList>> {
    let py = d.py();
    let one = |id: Text, name: Text, model: Text| -> PyResult<Dict<'py>> {
        let link = model.before("/");
        Ok(dict!(py, {"id" => id, "name" => name, "model" => model, "connection" => link}))
    };
    let out = PyList::new(py, [one("haskap".into(), "Haskap".into(), conn.clone())?])?;
    for g in items_at(d, "guests")? {
        let Some(g) = as_dict(&g) else { continue };
        let id = text_at(&g, "id")?;
        if !id.is_empty() {
            out.append(one(
                id,
                either(&g, ["name", "id"])?,
                text_at(&g, "connection")?,
            )?)?;
        }
    }
    Ok(out)
}

// Returns: The events that bring ledger ``led`` up to its conversation's record (``d``: its parts): the task, the
//   answers and the questions still open, the plan with the run's setup, the Library items held, who is in the chat,
//   and a change of Haskap's model or of project memory.
#[pyfunction]
fn from_record<'py>(d: &Dict<'py>, led: &Dict<'py>) -> PyResult<Bound<'py, PyList>> {
    let py = d.py();
    let out = PyList::empty(py);
    let conn = text_at(d, "connection")?;
    if let Some(task) = some(d, "task")? {
        out.append(dict!(py, {"kind" => "task", "task" => task}))?;
    }
    answers(d, &out)?;
    if let Some(steps) = some(d, "plan")? {
        // (After the answers, whose dates say why a step's model and machine were chosen.)
        out.append(dict!(py, {
            "kind" => "plan",
            "task_version" => raw(&dict_at(d, "task")?, "version")?,
            "steps" => steps,
            "setup" => raw(d, "setup")?,
            "connection" => &conn,
        }))?;
    }
    let held = raw(d, "library")?;
    if held.is_instance_of::<PyList>() {
        out.append(dict!(py, {"kind" => "library", "items" => held}))?;
    }
    out.append(dict!(py, {"kind" => "roster", "agents" => chat(d, &conn)?}))?;
    // (The key counts what was decided when this began.)
    let count = list(led, "decisions")?.len();
    let known = must(led, "seen")?.cast_into::<PyDict>()?;
    let decided = |key: String, source: &str, words: String| {
        out.append(dict!(py, {
            "kind" => "decision", "key" => key, "by" => "person", "source" => source,
            "text" => words,
        }))
    };
    if !conn.is_empty() {
        if let Some(before) = some(&known, "connection")?
            && !before.eq(&conn)?
        {
            out.append(dict!(py, {
                "kind" => "decision",
                "key" => joined(&[&format!("model:{count}:"), &conn]),
                "by" => "person",
                "source" => "model",
                "text" => joined(&[&"Haskap's model changed to ", &conn]),
            }))?;
        }
        out.append(dict!(py, {"kind" => "seen", "key" => "connection", "value" => &conn}))?;
    }
    let memory = raw(d, "memory")?;
    if let Ok(on) = memory.cast::<PyBool>()
        && !same(&known, "memory", on)?
    {
        if known.contains("memory")? {
            let turned = if on.is_true() { "on" } else { "off" };
            decided(
                format!("memory:{count}"),
                "memory",
                format!("Project memory turned {turned} for this conversation"),
            )?;
        }
        out.append(dict!(py, {"kind" => "seen", "key" => "memory", "value" => on}))?;
    }
    Ok(out)
}

// Returns: ``a + b``, None counting as nothing; None when both are.
fn both<'py>(a: &Any<'py>, b: &Any<'py>) -> PyResult<Any<'py>> {
    if a.is_none() && b.is_none() {
        return Ok(a.clone());
    }
    let zero = |v: &Any<'py>| -> PyResult<Any<'py>> {
        if v.is_truthy()? {
            return Ok(v.clone());
        }
        Ok(0i64.into_pyobject(v.py())?.into_any())
    };
    zero(a)?.add(zero(b)?)
}

// The steps of a run in the order they began, by their ids.
#[derive(Default)]
struct Steps<'py> {
    at: HashMap<Text, usize>,
    all: Vec<Dict<'py>>,
}

impl<'py> Steps<'py> {
    fn get(&self, node: &Text) -> Option<&Dict<'py>> {
        self.at.get(node).map(|i| &self.all[*i])
    }

    fn set(&mut self, node: Text, step: Dict<'py>) {
        let i = *self.at.entry(node).or_insert(self.all.len());
        if i == self.all.len() {
            self.all.push(step);
        } else {
            self.all[i] = step;
        }
    }
}

// Returns: ``steps`` with the two attempts at a step two agents try (``tries``: {an attempt: (its step, which)}) as
//   that one step: at work until one is picked (``ended``: {step: the row that says so}), with what both spent.
fn raced<'py>(
    steps: Steps<'py>,
    tries: &Dict<'py>,
    ended: &HashMap<Text, Dict<'py>>,
) -> PyResult<Steps<'py>> {
    let mut out = Steps::default();
    for s in steps.all {
        let node: Text = must(&s, "node")?.extract()?;
        let step = match tries.get_item(&node)? {
            Some(of) => of.get_item(0)?.extract()?,
            None => node.clone(),
        };
        if step == node {
            out.set(node, s);
            continue;
        }
        let end = ended.get(&step);
        s.set_item("node", &step)?;
        let won = end.map(|e| some(e, "winner")).transpose()?.flatten();
        let state = match end {
            None => "running",
            Some(_) if won.is_some() => "completed",
            Some(_) => "failed",
        };
        s.set_item("state", state)?;
        s.set_item(
            "ended",
            end.map_or_else(|| Ok(Text::default()), |e| text_at(e, "ts"))?,
        )?;
        if let Some(was) = out.get(&step) {
            let s_ = was.copy()?;
            for k in ["requests", "usd"] {
                s_.set_item(k, both(&must(was, k)?, &must(&s, k)?)?)?;
            }
            for k in ["state", "ended"] {
                s_.set_item(k, must(&s, k)?)?;
            }
            out.set(step, s_);
        } else {
            out.set(step, s);
        }
    }
    Ok(out)
}

// Returns: What the record of run ``folder`` says of it: {"steps" (each with its state, times, and requests and
//   dollars from ``usage``, harness.host.estimate's rows; two attempts at a step as one: raced), "raced" (whose work
//   went on and why), "decisions" (the person's, since it last went back to a step)}.
#[pyfunction]
fn of_run<'py>(
    py: Python<'py>,
    folder: PathBuf,
    run_id: Text,
    usage: Vec<Dict<'py>>,
    tries: &Dict<'py>,
    cap: u64,
) -> PyResult<Dict<'py>> {
    let mut spent = HashMap::new();
    for u in usage {
        spent.insert(
            (string(&must(&u, "node")?)?, string(&must(&u, "entry")?)?),
            u,
        );
    }
    let mut steps = Steps::default();
    let (mut ended, mut ends) = (HashMap::new(), Vec::new());
    let mut people = Vec::new();
    for r in run_rows(py, &folder, cap)? {
        let node = || either(&r, ["state", "node"]);
        let event = raw(&r, "event")?;
        let Some(event) = event.extract::<Text>().ok() else {
            continue;
        };
        match event.plain().unwrap_or_default() {
            "adapter_started" => {
                let node = node()?;
                let step = dict!(py, {
                    "node" => &node,
                    "entry" => text_at(&r, "entry_id")?,
                    "state" => "running",
                    "started" => text_at(&r, "ts")?,
                    "ended" => "",
                });
                steps.set(node, step);
            }
            "adapter_finished" => {
                if let Some(step) = steps.get(&node()?) {
                    let state = text_at(&r, "status")?;
                    step.set_item(
                        "state",
                        if state.is_empty() {
                            "ended".into()
                        } else {
                            state
                        },
                    )?;
                    step.set_item("ended", text_at(&r, "ts")?)?;
                }
            }
            "host_race" => {
                let step = string(&raw(&r, "node")?)?;
                if ended.insert(step.clone(), r).is_none() {
                    ends.push(step);
                }
            }
            // (What was decided before it went back to a step is the run's it went back in: harness.host.go_back.)
            "host_went_back" => people.clear(),
            "host_step" if is(&raw(&r, "node_type")?, "person") => people.push(r),
            _ => {}
        }
    }
    for s in &steps.all {
        let key = (must(s, "node")?.extract()?, must(s, "entry")?.extract()?);
        let used = spent.get(&key);
        for k in ["requests", "usd"] {
            let v = used.map_or_else(|| Ok(py.None().into_bound(py)), |u| raw(u, k))?;
            s.set_item(k, v)?;
        }
    }
    let told = PyList::empty(py);
    if !tries.is_empty() {
        steps = raced(steps, tries, &ended)?;
        for step in ends {
            let why = text_at(&ended[&step], "why")?;
            let did = cut(joined(&[&"had two agents try it: ", &why]), 500);
            told.append(dict!(py, {"at" => step, "did" => did}))?;
        }
    }
    let decisions = PyList::empty(py);
    for (k, r) in people.iter().enumerate() {
        decisions.append(dict!(py, {
            "key" => joined(&[&run_id, &format!(":{k}")]),
            "what" => joined(&[&"Your decision on run ", &run_id]),
            "decision" => text_at(r, "outcome")?,
            "note" => text_at(r, "detail")?,
        }))?;
    }
    Ok(dict!(py, {"steps" => steps.all, "raced" => told, "decisions" => decisions}))
}

// What a run's records are read from again when one of them changed.
const RECORDS: [&str; 6] = [
    "audit.jsonl",
    "host/status.json",
    "host/ledger.json",
    "proxy.jsonl",
    "host/driving/log.jsonl",
    "host/proposals.json",
];

// Returns: What changes when run ``folder``'s records change (their sizes and times).
#[pyfunction]
fn signature(folder: PathBuf) -> String {
    let stamp = |name: &&str| {
        let m = std::fs::metadata(folder.join(name)).ok()?;
        let time = m.modified().ok()?;
        let ns = match time.duration_since(UNIX_EPOCH) {
            Ok(after) => after.as_nanos() as i128,
            Err(before) => -(before.duration().as_nanos() as i128),
        };
        Some(format!("{}:{ns}", m.len()))
    };
    let all: Vec<String> = RECORDS
        .iter()
        .map(|name| stamp(name).unwrap_or_else(|| "-".into()))
        .collect();
    all.join("|")
}

// What harness/haskap_agents/ledger.py calls.
#[pymodule(name = "ledger")]
pub mod part {
    #[pymodule_export]
    use super::ledger_text::{changes, render};
    #[pymodule_export]
    use super::{apply, from_record, of_run, signature};
}
