// harness/platform/shared/native/src/data.rs
// Purpose: Python's own dicts, lists and texts read and written the way Python code does (``x or ""``, str(), int()),
//   for the parts that pass a request or an answer on as the objects it is made of.
// Used by: the parts in catalog/, entries/, providers/, record/ and runtime/ that work on Python's own objects.

use std::cell::RefCell;
use std::collections::HashMap;
use std::hash::Hash;

use pyo3::exceptions::{PyException, PyRecursionError};
use pyo3::prelude::*;
use pyo3::types::{PyBool, PyDict, PyInt, PyString};

use crate::py::Text;

pub type Any<'py> = Bound<'py, PyAny>;
pub type Dict<'py> = Bound<'py, PyDict>;

// A dict of the given keys and values, in their order.
macro_rules! dict {
    ($py:expr, {$($key:expr => $value:expr),* $(,)?}) => {{
        let made = pyo3::types::PyDict::new($py);
        $(made.set_item($key, $value)?;)*
        made
    }};
}
pub(crate) use dict;

// Returns: ``value`` when it is a dict.
pub fn as_dict<'py>(value: &Any<'py>) -> Option<Dict<'py>> {
    value.cast::<PyDict>().ok().cloned()
}

// Returns: Whether ``value`` is the text ``text``.
pub fn is(value: &Any<'_>, text: &str) -> bool {
    value
        .cast::<PyString>()
        .is_ok_and(|s| s.to_str().is_ok_and(|s| s == text))
}

// Returns: Whether ``value`` is True (or False) itself.
pub fn is_bool(value: &Any<'_>, which: bool) -> bool {
    value.cast::<PyBool>().is_ok_and(|b| b.is_true() == which)
}

// Returns: ``str(value)``.
pub fn string(value: &Any<'_>) -> PyResult<Text> {
    value.str()?.extract()
}

// Returns: ``str(value or "")``.
pub fn text(value: &Any<'_>) -> PyResult<Text> {
    if value.is_truthy()? {
        string(value)
    } else {
        Ok(Text::default())
    }
}

// Returns: ``int(value or other)``. Errors: Python's own, for what is no number.
pub fn int<'py>(value: &Any<'py>, other: i64) -> PyResult<Any<'py>> {
    let py = value.py();
    if value.is_truthy()? {
        py.get_type::<PyInt>().call1((value,))
    } else {
        Ok(other.into_pyobject(py)?.into_any())
    }
}

// Returns: The items of ``value or []``. Errors: Python's own, for what has none.
pub fn items<'py>(value: &Any<'py>) -> PyResult<Vec<Any<'py>>> {
    if value.is_truthy()? {
        value.try_iter()?.collect()
    } else {
        Ok(Vec::new())
    }
}

// Returns: ``value`` when it is a whole number and no True or False.
pub fn whole<'py>(value: Option<Any<'py>>) -> Option<Any<'py>> {
    value.filter(|v| v.is_instance_of::<PyInt>() && !v.is_instance_of::<PyBool>())
}

// Returns: ``str(value)``, "" for none.
pub fn text_if(value: Option<Any<'_>>) -> PyResult<Text> {
    value.map_or_else(|| Ok(Text::default()), |v| string(&v))
}

// Returns: ``str(held.get(key) or "")``.
pub fn text_at(held: &Dict<'_>, key: &str) -> PyResult<Text> {
    held.get_item(key)?
        .map_or_else(|| Ok(Text::default()), |v| text(&v))
}

// Returns: What ``held`` has for ``key``, None where Python takes it for false.
pub fn some<'py>(held: &Dict<'py>, key: impl IntoPyObject<'py>) -> PyResult<Option<Any<'py>>> {
    match held.get_item(key)? {
        Some(v) if v.is_truthy()? => Ok(Some(v)),
        _ => Ok(None),
    }
}

// Returns: The items of ``held.get(key) or []``.
pub fn items_at<'py>(held: &Dict<'py>, key: &str) -> PyResult<Vec<Any<'py>>> {
    held.get_item(key)?
        .map_or_else(|| Ok(Vec::new()), |v| items(&v))
}

// Returns: ``held.get(key) or {}``. Errors: Python's AttributeError or TypeError, for what is no dict.
pub fn dict_at<'py>(held: &Dict<'py>, key: impl IntoPyObject<'py>) -> PyResult<Dict<'py>> {
    match some(held, key)? {
        None => Ok(PyDict::new(held.py())),
        Some(v) => Ok(v.cast_into()?),
    }
}

// Returns: What ``held`` keeps for ``key``: made by ``make`` when it has nothing.
pub fn once<K: Hash + Eq + Clone, V: Clone>(
    held: &RefCell<HashMap<K, V>>,
    key: &K,
    make: impl FnOnce() -> PyResult<V>,
) -> PyResult<V> {
    if let Some(had) = held.borrow().get(key) {
        return Ok(had.clone());
    }
    let made = make()?;
    held.borrow_mut().insert(key.clone(), made.clone());
    Ok(made)
}

// Returns: ``value.name``, None where that is nothing to Python.
pub fn attr<'py>(value: &Any<'py>, name: &str) -> PyResult<Option<Any<'py>>> {
    let got = value.getattr(name)?;
    Ok(if got.is_truthy()? { Some(got) } else { None })
}

// Returns: What the function ``name`` of the Python module ``module`` answers: the one that has the name
//   now, so a stand-in for it answers here too. Errors: its own.
pub fn call<'py>(
    py: Python<'py>,
    module: &str,
    name: &str,
    given: impl pyo3::call::PyCallArgs<'py>,
) -> PyResult<Any<'py>> {
    py.import(module)?.getattr(name)?.call1(given)
}

// Returns: ``got``, or None for an error that is an Exception. Errors: Any other (a KeyboardInterrupt).
pub fn quiet<T>(py: Python<'_>, got: PyResult<T>) -> PyResult<Option<T>> {
    match got {
        Ok(v) => Ok(Some(v)),
        Err(e) if e.is_instance_of::<PyException>(py) => Ok(None),
        Err(e) => Err(e),
    }
}

// How deep a function that follows data into itself goes: far past what a request or a schema holds, and within the
// smallest stack a thread of Haskap may have.
const DEEPEST: usize = 400;

// Returns: One level below ``depth``. Errors: Python's RecursionError once that is too deep.
pub fn below(depth: usize) -> PyResult<usize> {
    if depth >= DEEPEST {
        return Err(PyRecursionError::new_err(
            "maximum recursion depth exceeded",
        ));
    }
    Ok(depth + 1)
}

// Returns: The lines of a server-sent event: only a line feed, a carriage return or both end one. The
//   other characters Unicode ends a line at (U+2028, U+0085) may stand in an answer's text.
pub fn lines(text: &str) -> impl Iterator<Item = &str> {
    // (Of "\r\n" the "\n" ends an empty line of its own, which holds no data.)
    text.split(['\n', '\r'])
}
