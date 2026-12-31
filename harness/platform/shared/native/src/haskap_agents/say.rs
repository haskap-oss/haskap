// harness/platform/shared/native/src/haskap_agents/say.rs
// Purpose: What the parts in this folder read of a conversation's record and say to a model, as Python's f-strings,
//   str.strip and ", ".join do.
// Used by: the parts in haskap_agents/.

use pyo3::prelude::*;
use pyo3::types::PyDict;

use crate::data::{self, Any, Dict};
use crate::py::{Text, error_of};

// A text of its parts, one after the other.
macro_rules! say {
    ($($part:expr),* $(,)?) => {{
        #[allow(unused_mut)]
        let mut said = crate::py::Text::default();
        $(said.push(&$part);)*
        said
    }};
}
pub(crate) use say;

// Returns: ``sep.join(all)``.
pub fn join(sep: &str, all: &[Text]) -> Text {
    let mut out = Text::default();
    for (i, one) in all.iter().enumerate() {
        if i > 0 {
            out.push(sep);
        }
        out.push(one);
    }
    out
}

// Returns: ``repr(value)``.
pub fn repr(value: &Any<'_>) -> PyResult<Text> {
    value.repr()?.extract()
}

// Returns: ``format(value, how)``.
pub fn format(value: &Any<'_>, how: &str) -> PyResult<Text> {
    value.call_method1("__format__", (how,))?.extract()
}

// Returns: ``held[key]``. Errors: Python's KeyError.
pub fn at<'py>(held: &Dict<'py>, key: impl IntoPyObject<'py>) -> PyResult<Any<'py>> {
    held.as_any().get_item(key)
}

// Returns: ``str(held[key])``. Errors: Python's KeyError.
pub fn word(held: &Dict<'_>, key: &str) -> PyResult<Text> {
    data::string(&at(held, key)?)
}

// Returns: Whether what ``held`` has under ``key`` is true to Python.
pub fn on(held: &Dict<'_>, key: &str) -> PyResult<bool> {
    Ok(data::some(held, key)?.is_some())
}

// Returns: What ``held`` has under ``key``, None for none and for Python's None.
pub fn there<'py>(held: &Dict<'py>, key: &str) -> PyResult<Option<Any<'py>>> {
    Ok(held.get_item(key)?.filter(|v| !v.is_none()))
}

// Returns: ``value`` as a dict. Errors: Python's TypeError for what is none.
pub fn dict_of<'py>(value: Any<'py>) -> PyResult<Dict<'py>> {
    Ok(value.cast_into::<PyDict>()?)
}

// Returns: The dicts of ``value or []``. Errors: Python's TypeError for one that is none.
pub fn dicts<'py>(value: Option<Any<'py>>) -> PyResult<Vec<Dict<'py>>> {
    let all = value.map_or_else(|| Ok(Vec::new()), |v| data::items(&v))?;
    all.into_iter().map(dict_of).collect()
}

// Returns: The texts of ``held.get(key) or []``. Errors: Python's TypeError for one that is no text.
pub fn texts(held: &Dict<'_>, key: &str) -> PyResult<Vec<Text>> {
    data::items_at(held, key)?
        .iter()
        .map(|t| t.extract())
        .collect()
}

// Returns: ``str(value)`` of each of ``held.get(key) or []``.
pub fn words(held: &Dict<'_>, key: &str) -> PyResult<Vec<Text>> {
    data::items_at(held, key)?
        .iter()
        .map(data::string)
        .collect()
}

// Returns: Whether ``a == b`` to Python, None standing for what is not there.
pub fn same(a: Option<&Any<'_>>, b: Option<&Any<'_>>) -> PyResult<bool> {
    match (a, b) {
        (Some(a), Some(b)) => a.eq(b),
        (Some(one), None) | (None, Some(one)) => Ok(one.is_none()),
        (None, None) => Ok(true),
    }
}

// Returns: Haskap's error for a conversation (harness.haskap_agents.conversation.AgentError), saying ``why``.
pub fn refused(why: &str) -> PyErr {
    error_of("harness.haskap_agents.conversation", "AgentError", why)
}

// Returns: ``value`` as Python counts it: int(value). Errors: Python's own.
pub fn count(value: &Any<'_>) -> PyResult<i64> {
    let int = value.py().get_type::<pyo3::types::PyInt>();
    int.call1((value,))?.extract()
}

// Returns: The first ``n`` characters of ``text``.
pub fn first(text: &Text, n: usize) -> Text {
    Text::part(crate::chars::cut(text.as_ref(), n))
}
