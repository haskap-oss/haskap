// harness/platform/shared/native/src/ui/data.rs
// Purpose: Python's own data (what its json read) as the pages' parts read and make it: a value by its name, its
//   text as str() gives it, a piece of a text. An odd value (half of an emoji, a number where a text was
//   meant) is answered as Python's own code would.
// Used by: ui/run_steps.rs, ui/run_events.rs, ui/words.rs.

use std::path::Path;

use pyo3::exceptions::{PyException, PyValueError};
use pyo3::prelude::*;
use pyo3::types::{PyList, PyString};

use crate::chars;
pub(crate) use crate::data::dict;
pub use crate::data::{Any, Dict, is as is_text, items_at as items, some, string, text_at as text};
use crate::py::{self, Text};

// Returns: ``d.get(key)``, or None where that is None too.
pub fn at<'py>(d: &Dict<'py>, key: &str) -> PyResult<Option<Any<'py>>> {
    Ok(d.get_item(key)?.filter(|v| !v.is_none()))
}

// Returns: ``d.get(key)``.
pub fn raw<'py>(d: &Dict<'py>, key: &str) -> PyResult<Any<'py>> {
    let found = d.get_item(key)?;
    Ok(found.unwrap_or_else(|| d.py().None().into_bound(d.py())))
}

// Returns: ``str(d.get(key))``.
pub fn named(d: &Dict<'_>, key: &str) -> PyResult<Text> {
    string(&raw(d, key)?)
}

// Returns: Whether ``d.get(key)`` is the text ``text``.
pub fn is(d: &Dict<'_>, key: &str, text: &str) -> PyResult<bool> {
    Ok(d.get_item(key)?.is_some_and(|v| is_text(&v, text)))
}

// Returns: Whether ``value`` is the text ``text``.
pub fn same(value: &Any<'_>, text: &Text) -> bool {
    value.is_instance_of::<PyString>() && value.extract::<Text>().is_ok_and(|v| v == *text)
}

// Returns: The dicts among the items of ``d.get(key) or []``.
pub fn dicts<'py>(d: &Dict<'py>, key: &str) -> PyResult<Vec<Dict<'py>>> {
    let all = items(d, key)?;
    Ok(all.into_iter().filter_map(|v| v.cast_into().ok()).collect())
}

// Returns: ``int(d.get(key) or other)``. Errors: Python's own, for what is no number.
pub fn int<'py>(d: &Dict<'py>, key: &str, other: i64) -> PyResult<Any<'py>> {
    crate::data::int(&raw(d, key)?, other)
}

// Returns: What ``made`` is, ``other`` where it could not be made: a file of a run that an agent or a bad disk left
//   another than Haskap writes takes its own part from what is shown, which is counted (harness.runtime.damaged).
// Errors: what is no Exception (a program being stopped).
pub fn or<T>(py: Python<'_>, made: PyResult<T>, other: T) -> PyResult<T> {
    match made {
        Err(why) if why.is_instance_of::<PyException>(py) => {
            crate::data::call(py, "harness.runtime.damaged", "left_out", (why,))?;
            Ok(other)
        }
        made => made,
    }
}

// Returns: ``text[:n]``.
pub fn cut(text: Text, n: usize) -> Text {
    let kept = chars::cut(text.as_ref(), n);
    if kept.len() == text.as_ref().len() {
        return text;
    }
    Text::part(kept)
}

// Returns: ``text.rstrip(ends)``, each of ``ends`` plain ASCII.
pub fn rstrip(text: &Text, ends: &[u8]) -> Text {
    let bytes = text.as_ref();
    let end = bytes.iter().rposition(|b| !ends.contains(b));
    Text::part(&bytes[..end.map_or(0, |i| i + 1)])
}

// Returns: The JSON in the file at ``path``, or None where there is none to read. Errors: Python's own, for
//   one nested too deep.
pub fn read<'py>(py: Python<'py>, path: &Path) -> PyResult<Option<Any<'py>>> {
    let Some(text) = crate::files::bytes(path)
        .ok()
        .and_then(|b| String::from_utf8(b).ok())
    else {
        return Ok(None);
    };
    match py::loads(PyString::new(py, &text).as_any()) {
        Err(e) if e.is_instance_of::<PyValueError>(py) => Ok(None),
        read => read.map(|v| Some(v).filter(|v| !v.is_none())),
    }
}

// Returns: A list of what ``of`` makes of each of ``all``.
pub fn listed<'py, T>(
    py: Python<'py>,
    all: impl IntoIterator<Item = T>,
    mut of: impl FnMut(T) -> PyResult<Dict<'py>>,
) -> PyResult<Bound<'py, PyList>> {
    let out = PyList::empty(py);
    for one in all {
        out.append(of(one)?)?;
    }
    Ok(out)
}
