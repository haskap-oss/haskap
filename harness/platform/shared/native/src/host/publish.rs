// harness/platform/shared/native/src/host/publish.rs
// Purpose: What a pull request says of a run, from its records: the entries that did the work, the model requests and
//   searches it took; and the journal of its publishing.
// Used by: lib.rs (harness/host/publish.py, which says it in words).

use std::path::Path;

use indexmap::IndexMap;
use pyo3::prelude::*;
use pyo3::types::{PyBytes, PyInt};

use crate::chars;
use crate::py::Text;
use crate::val::{self, Val, text_of, word};

// Returns: The text of file ``path``, none for one that cannot be read. Errors: Python's UnicodeDecodeError for one that is
//   not UTF-8.
fn text(path: &Path) -> PyResult<Vec<u8>> {
    let data = crate::files::bytes(path).unwrap_or_default();
    if std::str::from_utf8(&data).is_err() {
        Python::attach(|py| {
            PyBytes::new(py, &data)
                .call_method1("decode", ("utf-8",))
                .map(|_| ())
        })?;
    }
    Ok(data)
}

// Hands ``each`` the objects of record ``path``, one a line as str.splitlines has them, that name ``event`` (all for "").
//   One that cannot be read is passed over. Errors: text's; ``each``'s.
pub fn rows(path: &Path, event: &str, mut each: impl FnMut(Val) -> PyResult<()>) -> PyResult<()> {
    for line in chars::lines(&text(path)?) {
        // (A line that does not name it, with nothing written as \u..., is of another.)
        if !event.is_empty() && !chars::has(line, event) && !chars::has(line, "\\u") {
            continue;
        }
        if let Some(row @ Val::Dict(_)) = val::loaded(line)?
            && (event.is_empty() || row.get("event").is_some_and(|e| e.is(event)))
        {
            each(row)?;
        }
    }
    Ok(())
}

// Returns: Whether proxy row ``row`` was answered: its status is 200, as int() reads it.
fn is_answered(row: &Val) -> PyResult<bool> {
    match row.get("status") {
        Some(Val::Int(n)) => Ok(*n == 200),
        Some(status) if status.truthy() => {
            Python::attach(|py| py.get_type::<PyInt>().call1((status,))?.eq(200))
        }
        _ => Ok(false),
    }
}

// The first time an entry was started: its id, and the commit, connection, model and host it ran with.
type Start = (Text, Text, Text, Text, Text);

#[pymodule(name = "publish")]
pub mod part {
    use super::*;
    use std::path::PathBuf;

    // Returns: Every object of record ``path``.
    #[pyfunction]
    #[pyo3(name = "rows")]
    fn listed(py: Python<'_>, path: PathBuf) -> PyResult<Vec<Val>> {
        let mut out = Vec::new();
        py.detach(|| {
            rows(&path, "", |row| {
                out.push(row);
                Ok(())
            })
        })?;
        Ok(out)
    }

    // Returns: The first start of each entry in audit record ``path``, in their order.
    #[pyfunction]
    fn starts(py: Python<'_>, path: PathBuf) -> PyResult<Vec<Start>> {
        let mut out: IndexMap<Text, Start> = IndexMap::new();
        py.detach(|| {
            rows(&path, "adapter_started", |row| {
                let id = word(row.get("entry_id"))?;
                if !id.is("") && !out.contains_key(&id) {
                    let of = |key| word(row.get(key));
                    let one = (
                        id.clone(),
                        of("commit")?,
                        of("connection")?,
                        of("model")?,
                        of("host")?,
                    );
                    out.insert(id, one);
                }
                Ok(())
            })
        })?;
        Ok(out.into_values().collect())
    }

    // Returns: (the requests of proxy record ``path`` that were answered, by model in the order they came; how many of
    //   them a subscription plan paid for).
    #[pyfunction]
    fn requests(py: Python<'_>, path: PathBuf) -> PyResult<(Vec<(Text, usize)>, usize)> {
        let (mut models, mut plan): (IndexMap<Text, usize>, usize) = Default::default();
        py.detach(|| {
            rows(&path, "", |row| {
                if !is_answered(&row)? {
                    return Ok(());
                }
                if let Some(model) = row.get("model").filter(|m| m.truthy()) {
                    *models.entry(text_of(model)?).or_default() += 1;
                    plan += usize::from(row.get("billing").is_some_and(|b| b.is("subscription")));
                }
                Ok(())
            })
        })?;
        Ok((models.into_iter().collect(), plan))
    }

    // Returns: How many lines of record ``path`` say that a search was made.
    #[pyfunction]
    fn searches(py: Python<'_>, path: PathBuf) -> PyResult<usize> {
        py.detach(|| {
            let made = |line: &&[u8]| chars::has(line, r#""status": "searched""#);
            Ok(chars::lines(&text(&path)?).filter(made).count())
        })
    }
}
