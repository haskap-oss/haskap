// harness/platform/shared/native/src/copied.rs
// Purpose: copy.deepcopy for Haskap's own data (what json and yaml read: dicts, lists, text, numbers), many
//   times faster: a page's answer copies its conversation, its plan and the pinned tools many times over.
//   A value with anything else in it is Python's to copy, all of it.
// Used by: harness/platform/shared/native/src/lib.rs (harness/runtime/data_copy.py).

use std::collections::HashMap;

use pyo3::prelude::*;
use pyo3::sync::PyOnceLock;
use pyo3::types::{PyBool, PyDict, PyFloat, PyInt, PyList, PyString};

// How deep it goes: what is deeper is Python's to copy, or to refuse.
const DEEPEST: usize = 200;

type Any<'py> = Bound<'py, PyAny>;

// What was copied, by its address (the caller holds the original all the while): what is in the data twice
// is in the copy twice, and what holds itself still does.
type Copies<'py> = HashMap<usize, Any<'py>>;

// Whether ``value`` is never changed, and so is its own copy.
fn is_fixed(value: &Any<'_>) -> bool {
    value.is_exact_instance_of::<PyString>()
        || value.is_none()
        || value.is_exact_instance_of::<PyInt>()
        || value.is_exact_instance_of::<PyBool>()
        || value.is_exact_instance_of::<PyFloat>()
}

// Returns: The copy of ``value``, or None when it is, or holds, what is not plain data.
fn copy<'py>(value: &Any<'py>, made: &mut Copies<'py>, depth: usize) -> PyResult<Option<Any<'py>>> {
    if is_fixed(value) {
        return Ok(Some(value.clone()));
    }
    let at = value.as_ptr() as usize;
    if let Some(copy) = made.get(&at) {
        return Ok(Some(copy.clone()));
    }
    if depth == DEEPEST {
        return Ok(None);
    }
    if let Ok(dict) = value.cast_exact::<PyDict>() {
        let out = PyDict::new(value.py());
        made.insert(at, out.clone().into_any());
        for (key, value) in dict.iter() {
            if !is_fixed(&key) {
                return Ok(None);
            }
            let Some(value) = copy(&value, made, depth + 1)? else {
                return Ok(None);
            };
            out.set_item(key, value)?;
        }
        return Ok(Some(out.into_any()));
    }
    if let Ok(list) = value.cast_exact::<PyList>() {
        let out = PyList::empty(value.py());
        made.insert(at, out.clone().into_any());
        for value in list.iter() {
            let Some(value) = copy(&value, made, depth + 1)? else {
                return Ok(None);
            };
            out.append(value)?;
        }
        return Ok(Some(out.into_any()));
    }
    Ok(None)
}

// Returns: ``copy.deepcopy(value)``. Errors: Python's own.
#[pyfunction]
pub fn copied<'py>(value: &Any<'py>) -> PyResult<Any<'py>> {
    static DEEPCOPY: PyOnceLock<Py<PyAny>> = PyOnceLock::new();
    match copy(value, &mut Copies::new(), 0)? {
        Some(copy) => Ok(copy),
        None => DEEPCOPY
            .import(value.py(), "copy", "deepcopy")?
            .call1((value,)),
    }
}

// What harness/runtime/data_copy.py calls.
#[pymodule(name = "data_copy")]
pub mod part {
    #[pymodule_export]
    use super::copied;
}
