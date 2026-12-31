// harness/platform/shared/native/src/entries/install.rs
// Purpose: What says that an installation is there: the marker each one carries, read for every card of the Catalog.
// Used by: harness/platform/shared/native/src/lib.rs, for harness/entries/install.py.

use std::fs;
use std::path::PathBuf;

use pyo3::prelude::*;

use crate::val::{self, Key, Val};

#[pymodule(submodule, name = "install")]
pub mod part {
    use super::*;

    // Returns: What marker ``name`` of the installation in ``folder`` says, without its key ``but``; None where there is
    //   none, or none that can be read. Errors: RecursionError for one nested too deep.
    #[pyfunction]
    fn marker(folder: PathBuf, name: &str, but: &str) -> PyResult<Option<Val>> {
        let Ok(text) = fs::read(folder.join(name)) else {
            return Ok(None);
        };
        if std::str::from_utf8(&text).is_err() {
            return Ok(None);
        }
        let mut said = val::loaded(&text)?;
        if let Some(Val::Dict(said)) = &mut said {
            said.shift_remove(&Key(but.as_bytes()));
        }
        Ok(said)
    }
}
