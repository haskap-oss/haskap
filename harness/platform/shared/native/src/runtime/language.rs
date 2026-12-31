// harness/platform/shared/native/src/runtime/language.rs
// Purpose: The person's language as saved (language.json), read again only when the file changes: every
//   sentence the server says asks for it.
// Used by: harness/runtime/language.py (choice, current).

use std::fs;
use std::path::PathBuf;
use std::sync::Mutex;
use std::time::{Instant, SystemTime};

use pyo3::intern;
use pyo3::prelude::*;
use pyo3::sync::PyOnceLock;
use serde_json::Value;

use super::recent;
use crate::py;

const AUTO: &str = "auto";

// The choice last read, the file it was read from as it was then, and when it was last looked at.
struct Read {
    at: Instant,
    path: PathBuf,
    // (Its size and when it changed; None where there is no file.)
    stamp: Option<(u64, Option<SystemTime>)>,
    choice: String,
}

// The saved choice: the file ``name`` in Haskap's settings folder, one of ``codes`` or "auto".
#[pyclass(frozen)]
pub struct Choice {
    name: String,
    codes: Vec<String>,
    read: Mutex<Option<Read>>,
}

impl Choice {
    fn saved(&self, py: Python<'_>) -> PyResult<String> {
        // (Never held while Python runs, so it cannot wait on itself.)
        let lock = || self.read.lock().unwrap_or_else(|e| e.into_inner());
        let last = lock().as_ref().map(|r| (r.at, r.choice.clone()));
        if let Some((at, choice)) = last
            && recent(py, at)?
        {
            return Ok(choice);
        }
        static SETTINGS: PyOnceLock<Py<PyModule>> = PyOnceLock::new();
        let settings = SETTINGS.get_or_try_init(py, || {
            py.import("harness.runtime.private_json").map(Bound::unbind)
        })?;
        let folder = settings.bind(py).call_method0(intern!(py, "config_dir"))?;
        let path = folder.extract::<PathBuf>()?.join(&self.name);
        let now = fs::metadata(&path)
            .ok()
            .map(|m| (m.len(), m.modified().ok()));
        if let Some(r) = lock().as_mut()
            && r.path == path
            && now.is_some()
            && r.stamp == now
        {
            r.at = Instant::now();
            return Ok(r.choice.clone());
        }
        let text = fs::read(&path).ok().and_then(|b| String::from_utf8(b).ok());
        let doc = text.map_or(Ok(None), |t| py::row(&t))?;
        let choice = match doc.as_ref().and_then(|d| d.get("language")) {
            Some(Value::String(code)) if self.codes.contains(code) => code.clone(),
            _ => AUTO.into(),
        };
        *lock() = Some(Read {
            at: Instant::now(),
            path,
            stamp: now,
            choice: choice.clone(),
        });
        Ok(choice)
    }
}

#[pymethods]
impl Choice {
    #[new]
    fn new(name: String, codes: Vec<String>) -> Self {
        Choice {
            name,
            codes,
            read: Mutex::default(),
        }
    }

    // Returns: The saved choice: "auto" or a code.
    fn choice(&self, py: Python<'_>) -> PyResult<String> {
        self.saved(py)
    }

    // Returns: The language in force: the saved one, or with "auto" the browser's (English when none that
    //   Haskap offers was seen yet).
    fn current(&self, py: Python<'_>) -> PyResult<Py<PyAny>> {
        static LANGUAGE: PyOnceLock<Py<PyModule>> = PyOnceLock::new();
        let code = self.saved(py)?;
        if code != AUTO {
            return Ok(code.into_pyobject(py)?.into_any().unbind());
        }
        let language = LANGUAGE.get_or_try_init(py, || {
            py.import("harness.runtime.language").map(Bound::unbind)
        })?;
        let browser = language.bind(py).getattr(intern!(py, "_browser"))?;
        Ok(py::or(&browser, "en")?.unbind())
    }

    // The next look reads the file again (one just saved, on a filesystem whose times do not move).
    fn forget(&self) {
        *self.read.lock().unwrap_or_else(|e| e.into_inner()) = None;
    }
}

// What harness/runtime/language.py calls.
#[pymodule(name = "language")]
pub mod part {
    #[pymodule_export]
    use super::Choice;
}
