// harness/platform/shared/native/src/record/trash.rs
// Purpose: The journal of conversations moved to Trash, brought back and deleted for good, and which
//   conversations are hidden by it: read once and held while the file stays the same.
// Used by: lib.rs (harness/record/conversation_trash.py, whose header says what a line of it is).

use std::collections::HashSet;
use std::path::Path;
use std::sync::Arc;

use pyo3::exceptions::PyOSError;
use pyo3::prelude::*;

use crate::chars;
use crate::files;
use crate::py::Text;
use crate::record::kept::{File, Kept};
use crate::val::{self, Val};

// Returns: The journal's lines in ``data`` in order, a damaged one skipped.
// Errors: Python's own, for one nested too deep.
fn lines(data: &[u8]) -> PyResult<Vec<Val>> {
    let text = String::from_utf8_lossy(data);
    let mut out = Vec::new();
    for line in chars::lines(text.as_bytes()) {
        if let Some(line) = val::loaded(line)?
            && line.get("id").and_then(Val::text).is_some()
        {
            out.push(line);
        }
    }
    Ok(out)
}

// Returns: What ``read`` makes of the journal at ``path``, nothing of one that cannot be read.
fn unless_absent<T: Default>(py: Python<'_>, read: PyResult<T>) -> PyResult<T> {
    match read {
        Err(e) if e.is_instance_of::<PyOSError>(py) => Ok(T::default()),
        read => read,
    }
}

// Returns: The ids of the conversations deleted permanently (a "deleted" line of the journal at ``path``).
fn deleted(py: Python<'_>, path: &Path) -> PyResult<Arc<HashSet<Text>>> {
    static HELD: Kept<File<HashSet<Text>>> = Kept::new(4);
    let read = HELD.file(py, path, |data| {
        let gone = |l: &Val| l.get("event").is_some_and(|e| e.is("deleted"));
        let id = |l: Val| l.get("id").and_then(Val::text).map(Text::part);
        Ok(lines(&data)?
            .into_iter()
            .filter(gone)
            .filter_map(id)
            .collect())
    });
    unless_absent(py, read)
}

#[pymodule(name = "conversation_trash")]
pub mod part {
    use super::*;
    use std::path::PathBuf;

    #[pyfunction]
    fn journal(py: Python<'_>, path: PathBuf) -> PyResult<Vec<Val>> {
        unless_absent(py, files::whole(py, &path).and_then(|data| lines(&data)))
    }

    #[pyfunction]
    fn deleted_ids(py: Python<'_>, path: PathBuf) -> PyResult<HashSet<Text>> {
        Ok((*deleted(py, &path)?).clone())
    }

    // Returns: The ids of the conversations in Trash, as the store under ``root`` has them, and of those deleted
    //   permanently.
    #[pyfunction]
    fn hidden_ids(py: Python<'_>, root: PathBuf, path: PathBuf) -> PyResult<HashSet<Text>> {
        let mut out = crate::record::conversations::trashed(py, &root)?;
        out.extend(deleted(py, &path)?.iter().cloned());
        Ok(out)
    }
}
