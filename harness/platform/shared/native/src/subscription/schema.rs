// harness/platform/shared/native/src/subscription/schema.rs
// Purpose: Reads a model's final message as JSON: the whole message, or one fenced block that is the whole
//   message. Never JSON taken out of prose or out of one of several blocks.
// Used by: harness/subscription/schema.py, through harness/platform/shared/native/src/lib.rs;
//   subscription/kimi_runtime.rs.

use std::sync::LazyLock;

use pyo3::exceptions::PyValueError;
use pyo3::prelude::*;
use regex::Regex;

use crate::data::Any;
use crate::py::{Text, loads};
use crate::subscription::{pattern, soft};

// A whole message that is one fenced code block, untagged or tagged ``json``, with nothing but whitespace around it.
static FENCED: LazyLock<Regex> =
    LazyLock::new(|| pattern(r"(?is)\A\s*```(?:json)?[ \t]*\r?\n(.*?)\r?\n[ \t]*```\s*\z"));
static FENCE_LINE: LazyLock<Regex> = LazyLock::new(|| pattern(r"(?m)^[ \t]*```"));

// Returns: The message as JSON. Errors: ValueError when it is neither.
#[pyfunction]
pub fn json_of<'py>(text: &Any<'py>) -> PyResult<Any<'py>> {
    let py = text.py();
    match loads(text) {
        Err(e) if e.is_instance_of::<PyValueError>(py) => (),
        read => return read,
    }
    let all: Text = text.extract()?;
    let read = soft(&all);
    let body = FENCED.captures(&read).and_then(|m| m.get(1));
    // One block: no fence line inside it (a fence inside a JSON string, on the string's own line, is not one).
    match body.filter(|body| !FENCE_LINE.is_match(body.as_str())) {
        Some(body) => {
            let body = Text::part(&all.as_ref()[body.range()]);
            loads(body.into_pyobject(py)?.as_any())
        }
        None => Err(PyValueError::new_err("not a JSON answer")),
    }
}

// What harness/subscription/schema.py calls.
#[pymodule(name = "schema")]
pub mod part {
    #[pymodule_export]
    use super::json_of;
}
