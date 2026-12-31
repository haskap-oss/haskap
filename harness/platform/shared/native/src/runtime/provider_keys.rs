// harness/platform/shared/native/src/runtime/provider_keys.rs
// Purpose: Reads the saved provider keys and the last check of one of them out of their files, without building what the
//   caller does not ask for (a check holds every model a provider lists).
// Used by: harness/runtime/provider_keys.py, through harness/platform/shared/native/src/lib.rs.

use std::path::PathBuf;

use pyo3::exceptions::PyValueError;
use pyo3::prelude::*;
use pyo3::types::{PyDict, PyString};

use crate::py::loads;
use crate::raw::{Object, under};

// Returns: What ``pick`` takes out of what is under ``names`` in the JSON file ``path`` (one within the other): nothing
//   when there is none, or the file is missing, unreadable or malformed.
fn read<T: Default>(
    py: Python<'_>,
    path: &PathBuf,
    names: &[&str],
    pick: impl Fn(&str) -> PyResult<T>,
) -> PyResult<T> {
    let text = py.detach(|| {
        std::fs::read(path)
            .ok()
            .and_then(|b| String::from_utf8(b).ok())
    });
    let Some(mut text) = text else {
        return Ok(T::default());
    };
    let mut found = py.detach(|| under(&text, names));
    if found.is_none() {
        // (No object somewhere on the way, or what Python reads and this does not, a NaN: written again without what is
        // odd in how it is written.)
        text = match loads(PyString::new(py, &text).as_any()) {
            Err(e) if e.is_instance_of::<PyValueError>(py) => return Ok(T::default()),
            Err(e) => return Err(e),
            Ok(read) => written(&read)?,
        };
        found = under(&text, names);
    }
    found.flatten().map_or(Ok(T::default()), pick)
}

// Returns: ``value`` as JSON in which a number JSON cannot write is null.
fn written(value: &Bound<'_, PyAny>) -> PyResult<String> {
    Ok(crate::py::value_of(value)?.to_string())
}

fn load<'py>(py: Python<'py>, raw: &str) -> PyResult<Bound<'py, PyAny>> {
    loads(PyString::new(py, raw).as_any())
}

// Returns: The key an entry of the key file holds, as it is written there; None when it holds none.
fn value_of(entry: &str) -> Option<&str> {
    let raw = Object::of(entry)?.get("value")?;
    raw.starts_with('"').then_some(raw)
}

// Returns: {variable: key} of every key saved in ``path``.
#[pyfunction]
fn values(py: Python<'_>, path: PathBuf) -> PyResult<Py<PyDict>> {
    let out = PyDict::new(py);
    read(py, &path, &["keys"], |keys| {
        let keys = Object::of(keys).unwrap_or_default();
        for (env, (_, entry)) in &keys.0 {
            if let Some(value) = value_of(entry) {
                out.set_item(&**env, load(py, value)?)?;
            }
        }
        Ok(())
    })?;
    Ok(out.unbind())
}

// Returns: The entry of the key saved under ``env`` in ``path``, None when there is none.
#[pyfunction]
fn entry<'py>(py: Python<'py>, path: PathBuf, env: &str) -> PyResult<Option<Bound<'py, PyAny>>> {
    read(py, &path, &["keys", env], |entry| {
        value_of(entry).map(|_| load(py, entry)).transpose()
    })
}

// Returns: The fields ``names`` of the check recorded for ``env`` in ``path``, None when there is none.
#[pyfunction]
fn check<'py>(
    py: Python<'py>,
    path: PathBuf,
    env: &str,
    names: Vec<String>,
) -> PyResult<Option<Bound<'py, PyDict>>> {
    read(py, &path, &["checks", env], |check| {
        let Some(found) = Object::of(check) else {
            return Ok(None);
        };
        let out = PyDict::new(py);
        for name in &names {
            if let Some(raw) = found.get(name) {
                out.set_item(name, load(py, raw)?)?;
            }
        }
        Ok(Some(out))
    })
}

// What harness/runtime/provider_keys.py calls.
#[pymodule(name = "provider_keys")]
pub mod part {
    #[pymodule_export]
    use super::{check, entry, values};
}
