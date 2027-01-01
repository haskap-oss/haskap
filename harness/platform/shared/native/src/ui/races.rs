// harness/platform/shared/native/src/ui/races.rs
// Purpose: What is shown of a step two agents try at the same time (harness.host.race) in a run: where each attempt
//   stands, what Haskap's checks said of it, what it changed, whose work went on and why. To the rest of the page the
//   step stays one step.
// Used by: run_graph.rs, lib.rs (harness/ui/race_view.py, whose RACE_WORDS are the sentences).

use std::collections::HashSet;
use std::path::{Path, PathBuf};

use indexmap::IndexMap;
use pyo3::prelude::*;
use pyo3::types::{PyDict, PyList};

use super::data::{
    Any, Dict, cut, dict, dicts, int, is, is_text, items, named, raw, read, some, string, text,
};
use super::words::{Sentences, say};
use crate::data::{as_dict, call, dict_at};
use crate::host::workflow;
use crate::py::{Text, joined};
use crate::val::Val;

// What the two attempts at a step are called (harness.host.workflow.TRIES), and where a run keeps them
// (harness.host.race.FOLDER).
pub const TRIES: [&str; 2] = ["try1", "try2"];
const FOLDER: &str = "races";
// The most files of an attempt that are named, and the most characters of what a check says.
const MAX_FILES: usize = 40;
const MAX_DETAIL: usize = 300;

// The attempts of a workflow: each one's step, and which of the two it is part of.
pub struct Tries(IndexMap<Text, (Text, Text)>);

impl Tries {
    pub fn of(wf: &Dict<'_>) -> PyResult<Tries> {
        let wf: Val = wf.extract()?;
        Ok(Tries(workflow::attempts(&wf, &TRIES.map(Text::from))?))
    }

    pub fn is_empty(&self) -> bool {
        self.0.is_empty()
    }

    pub fn has(&self, id: &Text) -> bool {
        self.0.contains_key(id)
    }

    // Returns: The step ``id`` is an attempt at; ``id`` for any other.
    pub fn step_of<'a>(&'a self, mut id: &'a Text) -> &'a Text {
        while let Some((step, _)) = self.0.get(id) {
            id = step;
        }
        id
    }

    pub fn ids(&self) -> impl Iterator<Item = &Text> {
        self.0.keys()
    }
}

// Returns: The id of attempt ``which`` at step ``step``.
fn attempt_id(step: &Text, which: &str) -> Text {
    joined(&[step, &"-", &which])
}

// Returns: The step a record of a run is about: str(r.get("state") or r.get("node") or "").
fn about(r: &Dict<'_>) -> PyResult<Text> {
    let state = text(r, "state")?;
    if state.is_empty() {
        text(r, "node")
    } else {
        Ok(state)
    }
}

// Returns: Records ``rows`` with those of an attempt said as its step's: the step works while either does, and it ends
//   when it is decided, not when one of them ends.
pub fn folded<'py>(rows: &[Dict<'py>], tries: &Tries) -> PyResult<Vec<Dict<'py>>> {
    if tries.is_empty() {
        return Ok(rows.to_vec());
    }
    let mut out = Vec::with_capacity(rows.len());
    for r in rows {
        let id = about(r)?;
        if !tries.has(&id) {
            out.push(r.clone());
        } else if !is(r, "event", "adapter_finished")? && !is(r, "event", "host_step")? {
            let r = r.copy()?;
            let key = if some(&r, "state")?.is_some() {
                "state"
            } else {
                "node"
            };
            r.set_item(key, tries.step_of(&id))?;
            out.push(r);
        }
    }
    Ok(out)
}

// Returns: What attempt ``name`` of ``agent`` is called: its number alone where the two are told apart by one
//   ("Claude Code 1"), as on its card. (Runs recorded before kept the model in it: "Claude Code (Haiku) 1".)
fn called(name: &Text, agent: &Text) -> Text {
    let is_older = !agent.is_empty() && name.as_ref().starts_with(joined(&[agent, &" ("]).as_ref());
    match TRIES
        .iter()
        .zip(["1", "2"])
        .find(|(_, n)| name.ends_with(&format!(") {n}")))
    {
        Some((_, n)) if is_older => joined(&[agent, &" ", &n]),
        _ => name.clone(),
    }
}

// Returns: The model in ``name``, an attempt's told apart by it ("Claude Code (Haiku)"), "" for none.
fn model_in(name: &Text, agent: &Text) -> Text {
    let Some(rest) = name.as_ref().strip_prefix(joined(&[agent, &" ("]).as_ref()) else {
        return Text::default();
    };
    // (Without its last character, of however many bytes.)
    let end = rest.iter().rposition(|b| b & 0xC0 != 0x80).unwrap_or(0);
    Text::part(&rest[..end])
}

// Returns: The ids of the steps the agent of step ``id`` of workflow ``wf`` leads, as a team; none for most.
fn team(wf: &Dict<'_>, id: &Text) -> PyResult<HashSet<Text>> {
    let one = wf.copy()?;
    let nodes = PyList::empty(wf.py());
    for n in dicts(wf, "nodes")? {
        let n = n.copy()?;
        if super::data::same(&raw(&n, "id")?, id) {
            n.set_item("race", PyDict::new(wf.py()))?;
        } else if n.contains("race")? {
            n.del_item("race")?;
        }
        nodes.append(n)?;
    }
    one.set_item("nodes", nodes)?;
    let mut out: HashSet<Text> = Tries::of(&one)?.0.into_values().map(|(k, _)| k).collect();
    out.remove(id);
    Ok(out)
}

// Returns: Whether ``r`` has a true value under ``key``.
fn has(r: &Dict<'_>, key: &str) -> PyResult<bool> {
    Ok(some(r, key)?.is_some())
}

// Returns: Which time at its step record ``r`` is of.
fn visit(r: &Dict<'_>) -> PyResult<i64> {
    int(r, "visit", 0)?.extract()
}

// What a run's races are told from: the run, and what of it is the same for each of them.
struct Run<'a, 'py> {
    folder: &'a Path,
    wf: &'a Dict<'py>,
    rows: &'a [Dict<'py>],
    // Whether it is at work, and the model its steps with none of their own run on.
    on: bool,
    model: &'a Text,
    tries: Tries,
    // {attempt: the model it is on now}.
    given: Dict<'py>,
    // The steps Haskap asks the person to pick at, and the attempts whose own agent, or whose limit, waits for them.
    asked: HashSet<Text>,
    needs: HashSet<Text>,
}

#[pyclass(frozen)]
pub struct Races {
    words: Py<Sentences>,
}

impl Races {
    // Returns: {step: what came of its race} (harness.ui.race_view.of_run) of the run in ``folder`` of workflow ``wf``
    //   from its records ``rows``; a step that has not started is not in it.
    pub fn of<'py>(
        &self,
        folder: &Path,
        wf: &Dict<'py>,
        rows: &[Dict<'py>],
        on: bool,
        model: &Text,
    ) -> PyResult<Dict<'py>> {
        let py = wf.py();
        let out = PyDict::new(py);
        let mut races = dicts(wf, "nodes")?;
        races.retain(|n| raw(n, "race").is_ok_and(|r| !r.is_none()));
        if races.is_empty() {
            return Ok(out);
        }
        let (mut asked, mut needs) = (HashSet::new(), HashSet::new());
        if on {
            for q in call(py, "harness.entries.ask_person", "pending", (folder,))?.try_iter()? {
                let q: Dict<'py> = q?.cast_into()?;
                let step = named(&q, "step")?;
                if !has(&q, "entry_id")? {
                    asked.insert(step.clone());
                }
                needs.insert(step);
            }
        }
        let stands = read(py, &folder.join("host").join("status.json"))?.and_then(|s| as_dict(&s));
        if let Some(stands) = stands
            && is(&stands, "status", "waiting")?
        {
            needs.insert(text(&stands, "node")?);
        }
        let rows_ = PyList::new(py, rows)?;
        let given = call(py, "harness.host.refusals", "models_now", (rows_,))?.cast_into()?;
        let tries = Tries::of(wf)?;
        let run = Run {
            folder,
            wf,
            rows,
            on,
            model,
            tries,
            given,
            asked,
            needs,
        };
        for n in races {
            let id = named(&n, "id")?;
            if let Some(race) = self.one(&run, &n, &id)? {
                out.set_item(id, race)?;
            }
        }
        Ok(out)
    }

    // Returns: What came of the race at step ``n``, called ``id``; None before it started.
    fn one<'py>(
        &self,
        run: &Run<'_, 'py>,
        n: &Dict<'py>,
        id: &Text,
    ) -> PyResult<Option<Dict<'py>>> {
        let py = n.py();
        let (mut told, mut ended, mut last) = (Vec::new(), Vec::new(), 0);
        for r in run.rows {
            let is_told = is(r, "event", "host_route")? && has(r, "race")?;
            if (is_told || is(r, "event", "host_race")?) && super::data::same(&raw(r, "node")?, id)
            {
                let at = visit(r)?;
                last = last.max(at);
                if is_told { &mut told } else { &mut ended }.push((at, r));
            }
        }
        if last == 0 {
            return Ok(None);
        }
        told.retain(|(at, _)| *at == last);
        let end = ended
            .iter()
            .rev()
            .find(|(at, _)| *at == last)
            .map(|(_, r)| *r);
        let folder = joined(&[id, &"-", &last.to_string()]).into_pyobject(py)?;
        let there = run
            .folder
            .join("host")
            .join(FOLDER)
            .join(folder.extract::<PathBuf>()?);
        // (What each attempt came to, as it was kept, and as the race's end has it.)
        let held = read(py, &there.join("state.json"))?.and_then(|h| as_dict(&h));
        let kept = match held {
            Some(held) => dict_at(&held, "attempts")?.copy()?,
            None => PyDict::new(py),
        };
        if let Some(end) = end {
            for a in dicts(end, "attempts")? {
                kept.set_item(named(&a, "id")?, a)?;
            }
        }
        let winner = end.map_or(Ok(Text::default()), |e| text(e, "winner"))?;
        let pair: Vec<Dict<'py>> = match kept.len() < TRIES.len() {
            true => call(py, "harness.ui.race_view", "planned", (n, run.model))?.extract()?,
            false => vec![PyDict::new(py), PyDict::new(py)],
        };
        let team = team(run.wf, id)?;
        let attempts = PyList::empty(py);
        for (which, planned) in TRIES.iter().zip(&pair) {
            let a = dict_at(&kept, *which)?;
            let mine = told
                .iter()
                .rev()
                .find(|(_, r)| is(r, "route", which).unwrap_or(false));
            let made = Attempt {
                which,
                a,
                mine: mine.map(|(_, r)| *r),
                planned,
                end,
                winner: &winner,
            };
            attempts.append(self.attempt(run, id, made, &team, &there)?)?;
        }
        let mut is_done = true;
        for which in TRIES {
            is_done &= has(&kept, which)?;
        }
        let state = match end {
            Some(_) => "decided",
            None if run.asked.contains(id) && is_done => "asking",
            None if is_done => "deciding",
            None => "working",
        };
        let mut words = Text::default();
        for x in end.map_or_else(|| Ok(Vec::new()), |e| items(e, "say"))? {
            let one = string(&self.words.get().saying(&x)?)?;
            if !one.is_empty() {
                if !words.is_empty() {
                    words.push(" ");
                }
                words.push(one);
            }
        }
        Ok(Some(dict!(py, {
            "visit" => last,
            "state" => state,
            "winner" => winner,
            "by" => end.map_or(Ok(Text::default()), |e| text(e, "by"))?,
            "words" => words,
            "said" => self.said(state, &attempts)?,
            "attempts" => attempts,
        })))
    }

    // Returns: One attempt as the page shows it.
    fn attempt<'py>(
        &self,
        run: &Run<'_, 'py>,
        step: &Text,
        one: Attempt<'_, 'py>,
        team: &HashSet<Text>,
        there: &Path,
    ) -> PyResult<Dict<'py>> {
        let Attempt {
            which,
            a,
            mine,
            planned,
            end,
            winner,
        } = one;
        let (py, all, id) = (a.py(), self.words.get(), attempt_id(step, which));
        let how = text(&a, "status")?;
        let is_needed = run.needs.contains(&id);
        let state = match mine {
            _ if how.is("completed") => "completed",
            _ if how.is("skipped") => "skipped",
            _ if !how.is_empty() => "failed",
            None => "planned",
            Some(r) if is_needed || run.on && is(r, "status", "waiting")? => "waiting",
            Some(_) if run.on => "working",
            Some(_) => "stopped",
        };
        let first = |said: Text, other: &dyn Fn() -> PyResult<Text>| match said.is_empty() {
            true => other(),
            false => Ok(said),
        };
        let name = first(text(&a, "name")?, &|| {
            first(
                mine.map_or(Ok(Text::default()), |r| text(r, "title"))?,
                &|| text(planned, "name"),
            )
        })?;
        let agent = first(text(&a, "agent")?, &|| text(planned, "agent"))?;
        let model = first(text(&a, "model")?, &|| {
            some(&run.given, &id)?.map_or(Ok(Text::default()), |m| string(&m))
        })?;
        let model = match model.is_empty() {
            true => model_in(&name, &agent),
            false => call(py, "harness.ui.step_details", "model_name", (model,))?.extract()?,
        };
        let files: Vec<Text> = items(&a, "files")?
            .iter()
            .map(string)
            .collect::<PyResult<_>>()?;
        let checks = PyList::empty(py);
        for c in items(&a, "checks")? {
            checks.append(self.check(&c.cast_into()?)?)?;
        }
        let is_ended = end.is_some();
        let won = is_ended && winner.is(which);
        let line = if is_needed && state == "waiting" {
            say!(all, py, "waits")?
        } else if state != "completed" && state != "skipped" {
            "".into_pyobject(py)?.into_any()
        } else if is_ended && !winner.is_empty() {
            say!(all, py, if won { "went_on" } else { "kept" })?
        } else {
            say!(
                all,
                py,
                if has(&a, "passed")? {
                    "passed_all"
                } else {
                    "not_passed"
                }
            )?
        };
        let out = dict!(py, {
            "id" => which,
            "node" => id,
            "name" => called(&name, &agent),
            "agent" => agent,
            "model" => model,
            "state" => state,
            "won" => won,
            "detail" => if state == "failed" { text(&a, "detail")? } else { Text::default() },
            "files" => &files[..files.len().min(MAX_FILES)],
            "more_files" => files.len().saturating_sub(MAX_FILES),
            "checks" => checks,
            "line" => line,
            "take" => !winner.is_empty() && !winner.is(which) && how.is("completed"),
            "patch" => !files.is_empty() && there.join(format!("{which}.patch")).is_file(),
        });
        if !team.is_empty() {
            let mine = PyDict::new(py);
            for (x, (k, part)) in &run.tries.0 {
                if part.is(which) && k != step && team.contains(k) {
                    mine.set_item(x, k)?;
                }
            }
            out.set_item("team", mine)?;
        }
        Ok(out)
    }

    // Returns: Check ``c`` of an attempt (harness.host.race.judge) as the page says it: how it ended, with why when it
    //   did not pass.
    fn check<'py>(&self, c: &Dict<'py>) -> PyResult<Dict<'py>> {
        let (py, all) = (c.py(), self.words.get());
        let (check, status) = (raw(c, "check")?, text(c, "status")?);
        let known = [
            "outputs",
            "change",
            "protected",
            "secrets",
            "tests",
            "named_tests",
        ];
        let name = match known.iter().find(|k| is_text(&check, k)) {
            Some(known) => all.say(py, &format!("check_{known}"), None)?,
            None => check.str()?.into_any(),
        };
        let ended = match () {
            _ if status.is("passed") => "passed",
            _ if status.is("failed") => "failed",
            _ => "not_told",
        };
        let mut words = say!(all, py, ended)?;
        let detail = cut(text(c, "detail")?.squeezed(), MAX_DETAIL);
        if !detail.is_empty() && !status.is("passed") {
            let said = joined(&[&string(&words)?, &": ", &detail]);
            words = said.into_pyobject(py)?.into_any();
        }
        Ok(dict!(py, {"name" => name, "status" => status, "words" => words}))
    }

    // Returns: What is said of a race on one line: what goes on now, or whose work went on.
    fn said<'py>(&self, state: &str, attempts: &Bound<'py, PyList>) -> PyResult<Any<'py>> {
        let (py, all) = (attempts.py(), self.words.get());
        let said = match state {
            "decided" => {
                for a in attempts {
                    let a: Dict<'py> = a.cast_into()?;
                    if has(&a, "won")? {
                        return say!(all, py, "whose", name = raw(&a, "name")?);
                    }
                }
                "neither"
            }
            "asking" => "pick",
            "deciding" => "compares",
            _ => "trying",
        };
        say!(all, py, said)
    }
}

// One attempt at a step, as it was kept (empty before it ended): the last record of it, what it was to be, and the
// race's end.
struct Attempt<'a, 'py> {
    which: &'static str,
    a: Dict<'py>,
    mine: Option<&'a Dict<'py>>,
    planned: &'a Dict<'py>,
    end: Option<&'a Dict<'py>>,
    winner: &'a Text,
}

// Returns: Where a step whose race stands as ``race`` is until one attempt is picked: "working", "waiting" (the person
//   is to pick, or all that is left waits), "paused", or "" once it is decided.
pub fn step_state(race: &Dict<'_>) -> PyResult<&'static str> {
    if is(race, "state", "decided")? {
        return Ok("");
    }
    let (mut works, mut waits) = (is(race, "state", "deciding")?, is(race, "state", "asking")?);
    let is_asking = waits;
    for a in dicts(race, "attempts")? {
        works |= is(&a, "state", "working")?;
        waits |= is(&a, "state", "waiting")?;
    }
    Ok(match () {
        _ if is_asking => "waiting",
        _ if works => "working",
        _ if waits => "waiting",
        _ => "paused",
    })
}

#[pymethods]
impl Races {
    #[new]
    fn new(words: Py<Sentences>) -> Self {
        Races { words }
    }

    #[pyo3(name = "of_run", signature = (folder, wf, rows, on, model=Text::default()))]
    fn of_run<'py>(
        &self,
        folder: PathBuf,
        wf: Dict<'py>,
        rows: Vec<Dict<'py>>,
        on: bool,
        model: Text,
    ) -> PyResult<Dict<'py>> {
        self.of(&folder, &wf, &rows, on, &model)
    }

    #[staticmethod]
    #[pyo3(name = "called")]
    fn called_by(name: Text, agent: Text) -> Text {
        called(&name, &agent)
    }
}

#[pymodule(name = "races")]
pub mod part {
    #[pymodule_export]
    use super::Races;
}
