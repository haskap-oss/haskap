// harness/platform/shared/native/src/catalog/files.rs
// Purpose: The files of a folder with when each last changed: what tells the agent library and the person's own agents
//   that a file was added, removed or edited.
// Used by: harness/catalog/__init__.py, harness/catalog/custom.py.

use std::ffi::{OsStr, OsString};
use std::path::{Path, PathBuf};
use std::time::UNIX_EPOCH;

use pyo3::prelude::*;

// (a file's name, when it last changed in nanoseconds, its size)
type Row = (OsString, i128, u64);

// Returns: When the file at ``path`` (the one a link leads to) last changed and its size, None when it cannot be read.
fn changed(path: &Path) -> Option<(i128, u64)> {
    let found = std::fs::metadata(path).ok()?;
    let nanos = |d: std::time::Duration| i128::try_from(d.as_nanos()).unwrap_or(i128::MAX);
    let at = match found.modified().ok()?.duration_since(UNIX_EPOCH) {
        Ok(after) => nanos(after),
        Err(before) => -nanos(before.duration()),
    };
    Some((at, found.len()))
}

// Returns: Whether ``name`` ends with ``ending``, whatever its case where the system's names have none.
fn ends(name: &OsStr, ending: &str) -> bool {
    let name = name.as_encoded_bytes();
    if cfg!(windows) {
        name.to_ascii_lowercase().ends_with(ending.as_bytes())
    } else {
        name.ends_with(ending.as_bytes())
    }
}

// Returns: Each file of ``folder`` whose name ends with ``ending`` (in lower case; "" for all), by name; without those
//   that cannot be looked at, and nothing for a folder that is not there.
#[pyfunction]
fn listed(py: Python<'_>, folder: PathBuf, ending: &str) -> Vec<Row> {
    py.detach(|| {
        let files = std::fs::read_dir(&folder).into_iter().flatten().flatten();
        let named = files.filter(|f| ends(&f.file_name(), ending));
        let mut rows: Vec<Row> = named
            .filter_map(|f| changed(&f.path()).map(|(at, size)| (f.file_name(), at, size)))
            .collect();
        rows.sort();
        rows
    })
}

// What harness/catalog calls of a folder's files.
#[pymodule(name = "files")]
pub mod part {
    #[pymodule_export]
    use super::listed;
}
