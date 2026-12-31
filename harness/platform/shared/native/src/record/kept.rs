// harness/platform/shared/native/src/record/kept.rs
// Purpose: What was read of the records looked at last, kept for the next look at them.
// Used by: entries/signals.rs, record/conversations.rs, record/rows.rs.

use std::path::{Path, PathBuf};
use std::sync::{Arc, Mutex};
#[cfg(unix)]
use std::time::{Duration, SystemTime};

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

// What a file that is written anew as a whole each time was read as, with what the system says of the file it was.
pub struct File<T> {
    was: Option<Look>,
    read: Option<Arc<T>>,
}

impl<T> Default for File<T> {
    fn default() -> Self {
        File {
            was: None,
            read: None,
        }
    }
}

#[derive(PartialEq, Eq)]
struct Look([u64; 7]);

impl Look {
    // Returns: What is said of file ``path``; None where a write could follow that this does not tell apart (one
    //   within the system clock's own step, a system that does not number its files).
    #[cfg(unix)]
    fn at(path: &Path) -> Option<Look> {
        use std::os::unix::fs::MetadataExt;
        let m = path.metadata().ok()?;
        let nanos = |s: i64, n: i64| (s as u64, n as u64);
        let (ms, mn) = nanos(m.mtime(), m.mtime_nsec());
        let (cs, cn) = nanos(m.ctime(), m.ctime_nsec());
        let since = SystemTime::now()
            .duration_since(SystemTime::UNIX_EPOCH)
            .ok()?;
        let still = Duration::new(cs, cn as u32) + Duration::from_millis(50) < since;
        still.then_some(Look([m.dev(), m.ino(), m.len(), ms, mn, cs, cn]))
    }

    #[cfg(not(unix))]
    fn at(_: &Path) -> Option<Look> {
        None
    }
}

impl<T: Send + Sync> Kept<File<T>> {
    // Returns: What ``read`` makes of the bytes of file ``path``, read again only once the file is another.
    // Errors: The file's own (files::whole); ``read``'s.
    pub fn file(
        &self,
        py: Python<'_>,
        path: &Path,
        read: impl FnOnce(Vec<u8>) -> PyResult<T>,
    ) -> PyResult<Arc<T>> {
        let one = self.of(py, path);
        let look = Look::at(path);
        let mut held = one.lock_py_attached(py).unwrap_or_else(|e| e.into_inner());
        if let Some(read) = &held.read
            && look.is_some()
            && held.was == look
        {
            return Ok(read.clone());
        }
        *held = File::default();
        let made = Arc::new(read(crate::files::whole(py, path)?)?);
        // (Kept only where the file is still what it was before it was read.)
        if look.is_some() && look == Look::at(path) {
            *held = File {
                was: look,
                read: Some(made.clone()),
            };
        }
        Ok(made)
    }
}
