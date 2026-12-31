// harness/platform/shared/native/src/obj.rs
// Purpose: Python's own data (dicts, lists, text) read and made in few words, for the parts that pass it on
//   as it is.
// Used by: catalog, providers and runtime (the parts beside this file).

use std::cell::RefCell;
use std::collections::HashMap;
use std::hash::Hash;

use pyo3::exceptions::PyException;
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

// Returns: ``value`` when it is a whole number and no True or False.
pub fn whole<'py>(value: Option<Any<'py>>) -> Option<Any<'py>> {
    value.filter(|v| v.is_instance_of::<PyInt>() && !v.is_instance_of::<PyBool>())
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

// Returns: The items of ``value or []``. Errors: Python's own, for what has none.
pub fn items<'py>(value: &Any<'py>) -> PyResult<Vec<Any<'py>>> {
    if value.is_truthy()? {
        value.try_iter()?.collect()
    } else {
        Ok(Vec::new())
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
