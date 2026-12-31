// harness/platform/shared/native/src/record/kept.rs
// Purpose: What was read of the records looked at last, kept for the next look at them.
// Used by: entries/signals.rs, record/rows.rs.

use std::path::{Path, PathBuf};
use std::sync::{Arc, Mutex};

use pyo3::prelude::*;
use pyo3::sync::MutexExt;

type Entry<T> = (PathBuf, Arc<Mutex<T>>);

// What is kept of the last ``most`` records, each with a lock of its own.
pub struct Kept<T> {
    most: usize,
    all: Mutex<Vec<Entry<T>>>,
}

impl<T: Default> Kept<T> {
    pub const fn new(most: usize) -> Self {
        Kept {
            most,
            all: Mutex::new(Vec::new()),
        }
    }

    // Returns: What is kept of the record (or run folder) at ``path``, new where nothing is.
    pub fn of(&self, py: Python<'_>, path: &Path) -> Arc<Mutex<T>> {
        let mut all = self
            .all
            .lock_py_attached(py)
            .unwrap_or_else(|e| e.into_inner());
        let had = all.iter().position(|(p, _)| p == path);
        let one = had.map_or_else(|| (path.into(), Arc::default()), |i| all.remove(i));
        let got = one.1.clone();
        all.push(one);
        let over = all.len().saturating_sub(self.most);
        all.drain(..over);
        got
    }
}
