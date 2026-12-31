// harness/platform/shared/native/src/data.rs
// Purpose: Python's own dicts, lists and texts read and written the way Python code does (``x or ""``, str(), int()),
//   for the parts that pass a request or an answer on as the objects it is made of.
// Used by: entries/rehost.rs, providers/chat_messages.rs, providers/wire.rs, runtime/proxy.rs.

use pyo3::exceptions::PyRecursionError;
use pyo3::prelude::*;
use pyo3::types::{PyBool, PyDict, PyInt, PyString};

use crate::py::Text;

pub type Any<'py> = Bound<'py, PyAny>;
pub type Dict<'py> = Bound<'py, PyDict>;

// A dict of the given keys and values, in their order.
macro_rules! dict {
    ($py:expr, {$($key:expr => $value:expr),* $(,)?}) => {{
        let made = PyDict::new($py);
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
