// harness/platform/shared/native/src/runtime/saved_json.rs
// Purpose: The text of Haskap's JSON files that a person may read (settings, a run's state): sorted and indented, to
//   the byte as Python's json writes it, in a third of the time (Python indents in Python code).
// Used by: harness/runtime/private_json.py, harness/host/run_files.py.

use pyo3::prelude::*;
use pyo3::types::PyDict;

use crate::py::Text;
use crate::val::{Form, Val, dumps};

// Returns: ``json.dumps(doc, indent=1, sort_keys=True)``. What is out of the ordinary (a name that is no text, a thing
//   JSON does not have, one that holds itself) is asked of Python's json itself.
// Errors: Python's own: TypeError, ValueError, RecursionError.
#[pyfunction]
fn text<'py>(doc: &Bound<'py, PyAny>) -> PyResult<Bound<'py, PyAny>> {
    let py = doc.py();
    if let Ok(value) = doc.extract::<Val>() {
        let form = Form::indent(1).sorted();
        return Ok(Text::part(&dumps(&value, form))
            .into_pyobject(py)?
            .into_any());
    }
    let how = PyDict::new(py);
    how.set_item("indent", 1)?;
    how.set_item("sort_keys", true)?;
    py.import("json")?.call_method("dumps", (doc,), Some(&how))
}

// What harness/runtime/private_json.py calls.
#[pymodule(name = "saved_json")]
pub mod part {
    #[pymodule_export]
    use super::text;
}
