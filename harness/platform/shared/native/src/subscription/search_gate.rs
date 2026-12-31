// harness/platform/shared/native/src/subscription/search_gate.rs
// Purpose: Answers what a runtime's search hook asks before each search (harness/subscription/search_gate_hook.py says
//   how it asks: a file for each question, a file for its answer).
// Used by: subscription/codex_runtime.rs, kimi_runtime.rs.

use std::path::{Path, PathBuf};

use pyo3::exceptions::PyValueError;
use pyo3::prelude::*;
use pyo3::types::{PyDict, PyString};

use crate::data::{Any, dict};
use crate::py::{Text, loads};
use crate::subscription::haskaps;
use crate::subscription::search_cap::Allowance;

// A search a hook asks about: its call id, whether it is the runtime's own search tool at all, how many searches it sends,
// and its query.
pub struct Search {
    pub id: Text,
    pub asked: bool,
    pub count: i64,
    pub query: Text,
}

// Returns: What ``work`` gives, done while the search gate of session ``server`` is locked.
pub fn locked<T>(server: &Any<'_>, work: impl FnOnce() -> PyResult<T>) -> PyResult<T> {
    let lock = server.getattr("_gate_lock")?;
    lock.call_method0("acquire")?;
    let done = work();
    lock.call_method0("release")?;
    done
}

// Returns: The questions in folder ``here`` that have no answer yet, in the order of their names: each one's file and its
//   answer's.
fn questions(here: &Path) -> Vec<(PathBuf, PathBuf)> {
    let Ok(all) = std::fs::read_dir(here) else {
        return Vec::new();
    };
    let mut names: Vec<String> = all
        .flatten()
        .filter_map(|one| one.file_name().into_string().ok())
        .filter(|name| name.len() >= "ask-.json".len())
        .filter(|name| name.starts_with("ask-") && name.ends_with(".json"))
        .collect();
    names.sort_unstable();
    names
        .into_iter()
        .map(|name| {
            let id = &name["ask-".len()..name.len() - ".json".len()];
            (here.join(&name), here.join(format!("answer-{id}")))
        })
        .filter(|(_, answer)| !answer.exists())
        .collect()
}

// Answers the questions of session ``server`` in ``here``, each once, until ``stop`` is set: yes (counted against the
//   session's allowance) for a search within it, else why not. ``read`` says what a question asks.
pub fn answer<'py>(
    server: &Any<'py>,
    here: &Path,
    stop: &Any<'py>,
    read: impl Fn(&Any<'py>) -> PyResult<Search>,
) -> PyResult<()> {
    let py = server.py();
    loop {
        for (asked, answer) in py.detach(|| questions(here)) {
            let Ok(raw) = std::fs::read_to_string(&asked) else {
                continue;
            };
            let question = match loads(PyString::new(py, &raw).as_any()) {
                Ok(question) => question,
                Err(e) if e.is_instance_of::<PyValueError>(py) => continue,
                Err(e) => return Err(e),
            };
            let said = decide(server, &asked, &read(&question)?)?;
            let tmp = answer.with_extension("tmp");
            std::fs::write(&tmp, said)?;
            std::fs::rename(&tmp, &answer)?;
        }
        if stop.call_method1("wait", (0.02,))?.is_truthy()? {
            return Ok(());
        }
    }
}

// Returns: The answer to the question in file ``asked`` about ``search``.
fn decide(server: &Any<'_>, asked: &Path, search: &Search) -> PyResult<Text> {
    let py = server.py();
    let allowance = server.getattr("allowance")?.cast_into::<Allowance>()?;
    let id = &search.id;
    let (ok, left) = locked(server, || {
        let (permitted, refused) = (server.getattr("_permitted")?, server.getattr("_refused")?);
        // Too late for the hook to read a yes: refused, nothing taken.
        let late = haskaps(py, "harness.subscription.search_gate_check", "late")?;
        let ok = !late.call1((asked,))?.is_truthy()?
            && search.asked
            && !id.is("")
            && !permitted.contains(id)?
            && !refused.contains(id)?
            && Allowance::allows(&allowance, id, search.count)?;
        if ok {
            permitted.call_method1("add", (id,))?;
        } else if !id.is("") {
            let run = allowance.borrow().stopped_by_run();
            refused.set_item(
                id,
                dict!(py, {"id" => id, "query" => &search.query, "run" => run}),
            )?;
        }
        let left = if !ok && search.count > 1 {
            Allowance::left(&allowance)?
        } else {
            Some(0)
        };
        Ok((ok, left))
    })?;
    if ok {
        Ok("allow".into())
    } else {
        allowance.borrow().note(py, left)
    }
}
