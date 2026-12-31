// harness/platform/shared/native/src/ui/data.rs
// Purpose: Python's own data (what its json read) as the pages' parts read and make it: a value by its name, its
//   text as str() gives it, a piece of a text. An odd value (half of an emoji, a number where a text was
//   meant) is answered as Python's own code would.
// Used by: ui/run_steps.rs, ui/run_events.rs, ui/words.rs.

use std::path::Path;

use pyo3::exceptions::PyValueError;
use pyo3::prelude::*;
use pyo3::types::{PyDict, PyInt, PyList, PyString};

use crate::py::{self, Text};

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

// Returns: ``d.get(key)``, or None where that is None too.
pub fn at<'py>(d: &Dict<'py>, key: &str) -> PyResult<Option<Any<'py>>> {
    Ok(d.get_item(key)?.filter(|v| !v.is_none()))
}

// Returns: ``d.get(key)`` where Python takes it for true.
pub fn some<'py>(d: &Dict<'py>, key: &str) -> PyResult<Option<Any<'py>>> {
    match d.get_item(key)? {
        Some(v) if v.is_truthy()? => Ok(Some(v)),
        _ => Ok(None),
    }
}

// Returns: ``d.get(key)``.
pub fn raw<'py>(d: &Dict<'py>, key: &str) -> PyResult<Any<'py>> {
    let found = d.get_item(key)?;
    Ok(found.unwrap_or_else(|| d.py().None().into_bound(d.py())))
}

// Returns: ``str(value)``.
pub fn string(value: &Any<'_>) -> PyResult<Text> {
    value.str()?.extract()
}

// Returns: ``str(d.get(key) or "")``.
pub fn text(d: &Dict<'_>, key: &str) -> PyResult<Text> {
    some(d, key)?.map_or(Ok(Text::default()), |v| string(&v))
}

// Returns: ``str(d.get(key))``.
pub fn named(d: &Dict<'_>, key: &str) -> PyResult<Text> {
    string(&raw(d, key)?)
}

// Returns: Whether ``d.get(key)`` is the text ``text``.
pub fn is(d: &Dict<'_>, key: &str, text: &str) -> PyResult<bool> {
    Ok(d.get_item(key)?.is_some_and(|v| is_text(&v, text)))
}

pub fn is_text(value: &Any<'_>, text: &str) -> bool {
    let found = value.cast::<PyString>().ok().and_then(|s| s.to_str().ok());
    found == Some(text)
}

// Returns: Whether ``value`` is the text ``text``.
pub fn same(value: &Any<'_>, text: &Text) -> bool {
    value.is_instance_of::<PyString>() && value.extract::<Text>().is_ok_and(|v| v == *text)
}

// Returns: The items of ``d.get(key) or []``. Errors: Python's own, for what has none.
pub fn items<'py>(d: &Dict<'py>, key: &str) -> PyResult<Vec<Any<'py>>> {
    match some(d, key)? {
        Some(v) => v.try_iter()?.collect(),
        None => Ok(Vec::new()),
    }
}

// Returns: The dicts among the items of ``d.get(key) or []``.
pub fn dicts<'py>(d: &Dict<'py>, key: &str) -> PyResult<Vec<Dict<'py>>> {
    let all = items(d, key)?;
    Ok(all.into_iter().filter_map(|v| v.cast_into().ok()).collect())
}

// Returns: ``int(d.get(key) or other)``. Errors: Python's own, for what is no number.
pub fn int<'py>(d: &Dict<'py>, key: &str, other: i64) -> PyResult<Any<'py>> {
    let py = d.py();
    match some(d, key)? {
        Some(v) => py.get_type::<PyInt>().call1((v,)),
        None => Ok(other.into_pyobject(py)?.into_any()),
    }
}

// Returns: ``text[:n]``.
pub fn cut(mut text: Text, n: usize) -> Text {
    let bytes = text.as_ref();
    if bytes.len() > n {
        // (Each character starts with a byte that does not go on from another.)
        let mut starts = (0..bytes.len()).filter(|i| bytes[*i] & 0xC0 != 0x80);
        if let Some(end) = starts.nth(n) {
            text = Text::part(&bytes[..end]);
        }
    }
    text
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
    let Some(text) = std::fs::read(path)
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
