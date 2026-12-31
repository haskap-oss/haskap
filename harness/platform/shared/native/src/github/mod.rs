// harness/platform/shared/native/src/github/mod.rs
// Purpose: The parts of harness/github that are in Rust: they judge and word what GitHub answered. Every
//   request to GitHub is made by Python.
// Used by: lib.rs.

pub mod feedback;
pub mod publishing;

use serde_json::{Map, Value};

// A part of what GitHub answered that is not there.
static NOTHING: Value = Value::Null;

// Returns: ``value[key]``; nothing (null) where ``value`` is no object or has none.
fn at<'a>(value: &'a Value, key: &str) -> &'a Value {
    value.get(key).unwrap_or(&NOTHING)
}

// Returns: The objects of list ``value``.
fn objects(value: &Value) -> impl Iterator<Item = &Map<String, Value>> {
    let all = value.as_array().map(Vec::as_slice).unwrap_or_default();
    all.iter().filter_map(Value::as_object)
}
