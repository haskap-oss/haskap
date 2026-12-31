// harness/platform/shared/native/src/custom_entries/manifest.rs
// Purpose: Reads the text of a custom entry's manifest, which another person wrote, as plain data.
// Used by: harness/custom_entries/manifest.py, through harness/platform/shared/native/src/lib.rs.

use pyo3::prelude::*;

use crate::model::value::Texts;
use crate::model::yaml;

// Returns: What manifest ``raw`` holds and whether a YAML alias (*name) stands in it, or None when PyYAML has to
//   read it, or refuse it.
#[pyfunction]
fn document<'py>(py: Python<'py>, raw: &[u8]) -> PyResult<Option<(Bound<'py, PyAny>, bool)>> {
    let read = |text| yaml::read_told(text, &mut Texts::default());
    let Some((made, aliased)) = std::str::from_utf8(raw).ok().and_then(read) else {
        return Ok(None);
    };
    Ok(Some((made.object(py)?, aliased)))
}

// What harness/custom_entries/manifest.py calls.
#[pymodule(name = "custom_entry_manifest")]
pub mod part {
    #[pymodule_export]
    use super::document;
}
