// harness/platform/shared/native/src/host/needs_you.rs
// Purpose: What a run that stopped is told about by its records: the last results of its checks and steps, the commands
//   refused as risky, and what the latest candidate's own check found.
// Used by: lib.rs (harness/host/needs_you.py, which says it in words).

use std::path::Path;

use pyo3::exceptions::PyUnicodeEncodeError;
use pyo3::prelude::*;

use crate::files::{self, MAX_ARTIFACT};
use crate::record::rows;
use crate::record::tail;
use crate::val::{self, Val};

// Returns: The objects of record ``path``, one a line as Python reads a text file, whose ``key`` is one of ``wanted``
//   (all of them for none); a line that is no JSON object is passed over, and a file that cannot be read has none.
// Errors: Python's own: UnicodeDecodeError for one that is not UTF-8.
pub fn rows(py: Python<'_>, path: &Path, key: &str, wanted: &[&str]) -> PyResult<Vec<Val>> {
    let mine = |row: &Val| {
        let is = |v: &Val| wanted.iter().any(|w| v.is(w));
        wanted.is_empty() || row.get(key).is_some_and(is)
    };
    let read = |line: &str| match val::loaded(line.as_bytes()) {
        Ok(Some(row @ Val::Dict(_))) if mine(&row) => Some(Ok(row)),
        Ok(_) => None,
        Err(e) => Some(Err(e)),
    };
    if key == "event"
        && !wanted.is_empty()
        && let Some(lines) = rows::of(py, path, MAX_ARTIFACT, wanted)
    {
        return py.detach(|| lines.iter().filter_map(|l| read(l)).collect());
    }
    let Ok(data) = py.detach(|| std::fs::read(path)) else {
        return Ok(Vec::new());
    };
    match std::str::from_utf8(&data) {
        Ok(text) => py.detach(|| tail::lines(text).filter_map(read).collect()),
        // (As Python says it of the file.)
        Err(_) => {
            let open = py.import("io")?.getattr("open")?;
            let kwargs = pyo3::types::PyDict::new(py);
            kwargs.set_item("encoding", "utf-8")?;
            for line in open.call((path,), Some(&kwargs))?.try_iter()? {
                line?;
            }
            Ok(Vec::new())
        }
    }
}

// Returns: The latest checked candidate's checks.json, None for none.
fn candidate(folder: &Path) -> PyResult<Option<Val>> {
    let named = files::json(&folder.join("host/candidate.json"))?;
    let at = named.as_ref().and_then(|c| c.get("folder"));
    let Some(at) = at.filter(|f| f.truthy()) else {
        return Ok(None);
    };
    let at = Python::attach(|py| {
        let path = py.import("pathlib")?.getattr("Path")?.call1((at,))?;
        let path = path.call_method1("joinpath", ("checks.json",))?;
        match path.extract::<std::path::PathBuf>() {
            Ok(path) => Ok(Some(path)),
            // (A name no file can have names no candidate.)
            Err(e) if e.is_instance_of::<PyUnicodeEncodeError>(py) => Ok(None),
            Err(e) => Err(e),
        }
    })?;
    let read = at.map(|at| files::json(&at)).transpose()?.flatten();
    Ok(read.filter(|c| c.dict().is_some()))
}

#[pymodule(name = "needs_you")]
pub mod part {
    use super::*;
    use std::path::PathBuf;

    #[pyfunction]
    #[pyo3(name = "rows")]
    fn read(py: Python<'_>, path: PathBuf, key: &str, wanted: Vec<String>) -> PyResult<Vec<Val>> {
        let wanted: Vec<&str> = wanted.iter().map(|w| &**w).collect();
        rows(py, &path, key, &wanted)
    }

    #[pyfunction]
    fn candidate(folder: PathBuf) -> PyResult<Option<Val>> {
        super::candidate(&folder)
    }
}
