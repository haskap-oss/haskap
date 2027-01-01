// harness/platform/shared/native/src/record/filled.rs
// Purpose: What a saved workflow's inputs are given for its runs: what the person said, else each one's default.
// Used by: record/schedules.rs, record/before_merge.rs.

use pyo3::exceptions::PyKeyError;
use pyo3::prelude::*;

use crate::providers::kept;
use crate::py::Text;
use crate::val::{Dict, Val, each_held, get, held, text_of};

// The inputs that have a value, each its name and that value; the names of those with none.
pub struct Filled {
    values: Vec<(Val, Val)>,
    missing: Vec<Text>,
}

// Returns: The inputs of saved workflow ``rec`` with what ``given`` says of them (whatever the case of a name), each text
//   made by ``clean``. Errors: Python's own, for a workflow that is none.
pub fn of(
    py: Python<'_>,
    rec: &Val,
    given: Option<&Val>,
    clean: impl Fn(&Val) -> PyResult<Text>,
) -> PyResult<Filled> {
    let mut said = std::collections::HashMap::new();
    if let Some(given) = given.filter(|g| g.truthy()) {
        for (name, value) in held(given)? {
            said.insert(name.trimmed().lower(py)?, clean(value)?);
        }
    }
    let (mut values, mut missing) = (vec![], vec![]);
    for input in each_held(get(held(rec)?, "inputs"))? {
        let name = input
            .get("name")
            .ok_or_else(|| PyKeyError::new_err("name"))?;
        let text = text_of(name)?;
        let given = said.get(&text.lower(py)?).filter(|v| !v.is_empty());
        let value = given.cloned().map(Val::Str);
        let value = value.or_else(|| input.get("default").filter(|v| v.truthy()).cloned());
        match value {
            Some(value) => values.push((name.clone(), value)),
            None => missing.push(text),
        }
    }
    Ok(Filled { values, missing })
}

impl Filled {
    // Returns: ([{"name", "value"}], the names of those with none).
    pub fn both(self) -> (Vec<Val>, Vec<Text>) {
        let row = |(name, value)| Val::Dict(kept::of([("name", name), ("value", value)]));
        (self.values.into_iter().map(row).collect(), self.missing)
    }

    // Returns: {<name>: <value>}.
    pub fn by_name(self) -> Val {
        let text = |name: &Val| text_of(name).unwrap_or_default();
        let all = self.values.into_iter().map(|(k, v)| (text(&k), v));
        Val::Dict(all.collect::<Dict>())
    }

    // Returns: Which inputs have no value, said as the reason why it cannot be kept; None when all have one.
    pub fn asks(&self) -> Option<Text> {
        let (first, rest) = self.missing.split_first()?;
        let mut out = Text::from("it asks for ");
        out.push(first);
        for name in rest {
            out.push(", ");
            out.push(name);
        }
        Some(out)
    }
}
