// harness/platform/shared/native/src/record/kept.rs
// Purpose: What was read of the records looked at last, kept for the next look at them.
// Used by: entries/signals.rs, host/requests.rs, host/runs.rs, record/conversations.rs, record/library.rs, record/rows.rs.

use std::path::{Path, PathBuf};
use std::sync::{Arc, Mutex};
#[cfg(unix)]
use std::time::{Duration, SystemTime};

use pyo3::prelude::*;
use pyo3::sync::MutexExt;

// (The last is how many bytes it is said to take.)
type Entry<T> = (PathBuf, Arc<Mutex<T>>, usize);

// What is kept of the last ``most`` records, and of no more than take ``bytes`` in all, each with a lock of its own.
pub struct Kept<T> {
    most: usize,
    bytes: usize,
    all: Mutex<Vec<Entry<T>>>,
}

impl<T: Default> Kept<T> {
    pub const fn new(most: usize) -> Self {
        Self::within(most, usize::MAX)
    }

    pub const fn within(most: usize, bytes: usize) -> Self {
        Kept {
            most,
            bytes,
            all: Mutex::new(Vec::new()),
        }
    }

    // Returns: What is kept of the record (or run folder) at ``path``, new where nothing is.
    pub fn of(&self, py: Python<'_>, path: &Path) -> Arc<Mutex<T>> {
        let mut all = self
            .all
            .lock_py_attached(py)
            .unwrap_or_else(|e| e.into_inner());
        let had = all.iter().position(|(p, ..)| p == path);
        let one = had.map_or_else(|| (path.into(), Arc::default(), 0), |i| all.remove(i));
        let got = one.1.clone();
        all.push(one);
        let over = all.len().saturating_sub(self.most);
        let gone: Vec<_> = all.drain(..over).collect();
        // (What goes may be Python's: not while others wait here.)
        drop(all);
        drop(gone);
        got
    }

    // Takes note that what is kept of the record at ``path`` takes ``bytes``, and lets go of those looked at longest ago
    //   while all take too much; the one looked at last always stays.
    pub fn weighs(&self, py: Python<'_>, path: &Path, bytes: usize) {
        let mut all = self
            .all
            .lock_py_attached(py)
            .unwrap_or_else(|e| e.into_inner());
        if let Some(one) = all.iter_mut().find(|(p, ..)| p == path) {
            one.2 = bytes;
        }
        let mut left: usize = all.iter().map(|one| one.2).sum();
        let mut over = 0;
        while left > self.bytes && over + 1 < all.len() {
            left -= all[over].2;
            over += 1;
        }
        let gone: Vec<_> = all.drain(..over).collect();
        drop(all);
        drop(gone);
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

// What the system says of a file: which it is, how long, when it was written and changed.
#[derive(Clone, PartialEq, Eq)]
pub struct Look([u64; 7]);

impl Look {
    // Returns: What is said of file ``path``; None where a write could follow that this does not tell apart (one
    //   within the system clock's own step, a system that does not number its files).
    #[cfg(unix)]
    pub fn at(path: &Path) -> Option<Look> {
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
    pub fn at(_: &Path) -> Option<Look> {
        None
    }

    // Returns: How many bytes the file has.
    pub fn size(&self) -> u64 {
        self.0[2]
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
        let look = py.detach(|| Look::at(path));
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
        if look.is_some() && look == py.detach(|| Look::at(path)) {
            *held = File {
                was: look,
                read: Some(made.clone()),
            };
        }
        Ok(made)
    }
}

#[cfg(test)]
mod tests {
    use super::*;

    #[test]
    fn those_looked_at_longest_ago_go_first_and_the_last_one_stays() {
        Python::initialize();
        Python::attach(|py| {
            let all: Kept<u8> = Kept::within(3, 10);
            let look = |name: &str, bytes| {
                let path = Path::new(name);
                *all.of(py, path).lock().unwrap() = 1;
                all.weighs(py, path, bytes);
            };
            let left = || -> Vec<String> {
                let all = all.all.lock().unwrap();
                all.iter().map(|one| one.0.display().to_string()).collect()
            };
            look("a", 4);
            look("b", 4);
            look("a", 4);
            look("c", 4);
            assert_eq!(left(), ["a", "c"]);
            look("d", 1000);
            assert_eq!(left(), ["d"]);
            for name in ["e", "f", "g", "h"] {
                look(name, 0);
            }
            assert_eq!(left(), ["f", "g", "h"]);
        });
    }
}
