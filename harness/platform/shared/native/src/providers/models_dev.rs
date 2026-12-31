// harness/platform/shared/native/src/providers/models_dev.rs
// Purpose: The pinned models.dev snapshot (config/models-dev.json), held here once it is read: a model's
//   record, and what Haskap shows of it.
// Used by: harness/providers/models_dev.py.

use pyo3::IntoPyObjectExt;
use pyo3::prelude::*;
use pyo3::types::{PyDict, PyFloat, PyInt, PyList};
use serde_json::Value;

use crate::data::{Any, Dict, as_dict, dict, dict_at, items_at, some};
use crate::py::{Text, object, value_of};

// Haskap's model family (the part before "/" in a model reference) and models.dev's provider.
const PROVIDER: &[(&str, &str)] = &[
    ("anthropic", "anthropic"),
    ("openai", "openai"),
    ("openrouter", "openrouter"),
    ("kimi", "moonshotai"),
    ("kimi-code", "moonshotai"),
    ("glm", "zai"),
    ("glm-coding", "zai"),
];

// The snapshot's document, {} without a sound one.
#[pyclass(frozen)]
struct Snapshot(Value);

#[pymethods]
impl Snapshot {
    // Inputs: text is what the file holds. Errors: ValueError for text that is no JSON.
    #[new]
    fn new(text: &Bound<'_, PyAny>) -> PyResult<Self> {
        let read = text
            .extract::<&str>()
            .ok()
            .and_then(|t| serde_json::from_str(t).ok());
        let doc = match read {
            Some(doc) => doc,
            None => value_of(&crate::py::loads(text)?)?,
        };
        Ok(Snapshot(if doc.is_object() {
            doc
        } else {
            Value::Object(Default::default())
        }))
    }

    // Returns: What the document has for ``key``, or None.
    fn get<'py>(&self, py: Python<'py>, key: &str) -> PyResult<Any<'py>> {
        object(py, self.0.get(key).unwrap_or(&Value::Null))
    }
}

// Returns: models.dev's record of ``model`` (a reference "family/id", or a bare id with ``family``) in
//   ``snapshot`` (a Snapshot, or a document as Python has it), a dict of its own, or None.
#[pyfunction]
fn record<'py>(snapshot: &Any<'py>, model: Text, family: Text) -> PyResult<Option<Dict<'py>>> {
    let halves = model.halves().filter(|(_, id)| !id.is_empty());
    let (head, id) = halves.unwrap_or((family, model));
    let Some((_, provider)) = PROVIDER.iter().find(|(name, _)| head.is(name)) else {
        return Ok(None);
    };
    if let Ok(held) = snapshot.cast::<Snapshot>() {
        let models = held.get().0.get("providers").and_then(|p| p.get(provider));
        let models = models.and_then(|m| m.get("models"));
        let got = id.plain().and_then(|id| models?.get(id));
        return match got {
            Some(got @ Value::Object(_)) => Ok(as_dict(&object(snapshot.py(), got)?)),
            _ => Ok(None),
        };
    }
    let Some(doc) = as_dict(snapshot) else {
        return Ok(None);
    };
    let known = dict_at(&dict_at(&dict_at(&doc, "providers")?, provider)?, "models")?;
    let got = known.get_item(id)?.and_then(|r| as_dict(&r));
    got.map(|r| r.copy()).transpose()
}

// Returns: What Haskap shows of a model from its ``record``, with ``source`` as where it is from.
#[pyfunction]
fn facts<'py>(record: &Bound<'py, PyDict>, source: Text) -> PyResult<Dict<'py>> {
    let py = record.py();
    let (limit, cost) = (dict_at(record, "limit")?, dict_at(record, "cost")?);
    let caps = PyList::empty(py);
    if some(record, "tool_call")?.is_some() {
        caps.append("tool_calls")?;
    }
    if items_at(record, "input")?
        .iter()
        .any(|i| crate::data::is(i, "image"))
    {
        caps.append("vision")?;
    }
    let out = dict!(py, {
        "context" => limit.get_item("context")?,
        "max_output" => limit.get_item("output")?,
        "released" => some(record, "release_date")?.map_or_else(|| "".into_bound_py_any(py), Ok)?,
        "caps" => caps,
        "source" => source,
    });
    let number = |key: &str| -> PyResult<Option<Any<'py>>> {
        let is = |v: &Any<'_>| v.is_instance_of::<PyInt>() || v.is_instance_of::<PyFloat>();
        Ok(cost.get_item(key)?.filter(is))
    };
    if let (Some(input), Some(output)) = (number("input")?, number("output")?) {
        let price = dict!(py, {"input" => input, "output" => output});
        for key in ["cache_read", "cache_write"] {
            if let Some(n) = number(key)? {
                price.set_item(key, n)?;
            }
        }
        out.set_item("price", price)?;
    }
    Ok(out)
}

// What harness/providers/models_dev.py calls.
#[pymodule(name = "models_dev")]
pub mod part {
    #[pymodule_export]
    use super::{Snapshot, facts, record};
}
