// harness/platform/shared/native/src/runtime/flushed.rs
// Purpose: One flush to the disk for all who wait for one: threads that add lines to a file and may go on only
//   once their own line is safe share the next flush, where each made its own after the others'. A flush can take
//   a tenth of a second and more on a slow or busy disk.
// Used by: runtime/proxy_state.rs.

use std::sync::atomic::{AtomicU64, Ordering};
use std::sync::{Condvar, Mutex, PoisonError};

use pyo3::prelude::*;

// How far a file is flushed: its lines are counted as they are written.
#[derive(Default)]
pub struct Flushed {
    written: AtomicU64,
    state: Mutex<Now>,
    ended: Condvar,
}

#[derive(Default)]
struct Now {
    safe: u64,
    // Whether a thread has the turn.
    taken: bool,
}

// The turn to flush the file or to close it: no other thread does either until this is dropped.
pub struct Turn<'a>(&'a Flushed);

impl Turn<'_> {
    // Notes that every line there is now is safe. (Called while none is written.)
    pub fn all_safe(&self) {
        self.safe(self.0.written.load(Ordering::SeqCst));
    }

    // Notes that the first ``lines`` lines are safe.
    fn safe(&self, lines: u64) {
        let mut now = self.0.state.lock().unwrap_or_else(PoisonError::into_inner);
        now.safe = now.safe.max(lines);
    }
}

impl Drop for Turn<'_> {
    fn drop(&mut self) {
        let mut now = self.0.state.lock().unwrap_or_else(PoisonError::into_inner);
        now.taken = false;
        self.0.ended.notify_all();
    }
}

impl Flushed {
    // Counts a line that is now in the file. Returns: Its number. (Called by one thread at a time.)
    pub fn wrote(&self) -> u64 {
        self.written.fetch_add(1, Ordering::SeqCst) + 1
    }

    // Waits for the turn. Returns: It; None once line ``line`` is safe.
    fn turn(&self, py: Python<'_>, line: u64) -> Option<Turn<'_>> {
        py.detach(|| {
            let mut now = self.state.lock().unwrap_or_else(PoisonError::into_inner);
            while now.safe < line {
                if !now.taken {
                    now.taken = true;
                    return Some(Turn(self));
                }
                now = self.ended.wait(now).unwrap_or_else(PoisonError::into_inner);
            }
            None
        })
    }

    // Returns once line ``line`` is safe: by another thread's flush that began after it was written, or by
    //   ``flush``, called here for every line there is by then.
    // Errors: ``flush``'s; each other thread then tries for itself.
    pub fn wait(
        &self,
        py: Python<'_>,
        line: u64,
        flush: impl FnOnce() -> PyResult<()>,
    ) -> PyResult<()> {
        if let Some(turn) = self.turn(py, line) {
            let lines = self.written.load(Ordering::SeqCst);
            flush()?;
            turn.safe(lines);
        }
        Ok(())
    }

    // Waits for the turn, for a thread that closes the file. Returns: It.
    pub fn alone(&self, py: Python<'_>) -> Option<Turn<'_>> {
        self.turn(py, u64::MAX)
    }
}

#[cfg(test)]
mod tests {
    use super::*;
    use std::sync::atomic::AtomicUsize;
    use std::time::Duration;

    // Threads that write at once share flushes, and each goes on only after a flush that began after its line.
    #[test]
    fn lines_written_at_once_share_a_flush() {
        Python::initialize();
        let (all, file, safe) = (Flushed::default(), Mutex::new(0), AtomicU64::new(0));
        let flushes = AtomicUsize::new(0);
        let write = || {
            for _ in 0..20 {
                let line = {
                    let mut file = file.lock().unwrap();
                    *file += 1;
                    all.wrote()
                };
                let flush = || {
                    let there = *file.lock().unwrap();
                    flushes.fetch_add(1, Ordering::SeqCst);
                    std::thread::sleep(Duration::from_millis(2));
                    safe.fetch_max(there, Ordering::SeqCst);
                    Ok(())
                };
                Python::attach(|py| all.wait(py, line, || py.detach(flush))).unwrap();
                assert!(safe.load(Ordering::SeqCst) >= line);
            }
        };
        std::thread::scope(|s| (0..8).for_each(|_| drop(s.spawn(write))));
        assert_eq!(safe.load(Ordering::SeqCst), 160);
        let flushes = flushes.load(Ordering::SeqCst);
        assert!((20..100).contains(&flushes), "{flushes}");
    }

    // A flush that fails is no other thread's: the next tries again.
    #[test]
    fn a_flush_that_fails_is_tried_by_the_next() {
        Python::initialize();
        Python::attach(|py| {
            let all = Flushed::default();
            let (first, second) = (all.wrote(), all.wrote());
            let fails = || Err(pyo3::exceptions::PyOSError::new_err("full"));
            assert!(all.wait(py, first, fails).is_err());
            let mut tried = false;
            all.wait(py, second, || {
                tried = true;
                Ok(())
            })
            .unwrap();
            assert!(tried);
            all.wait(py, first, || panic!("it is safe already"))
                .unwrap();
            let (turn, last) = (all.alone(py).unwrap(), all.wrote());
            turn.all_safe();
            drop(turn);
            all.wait(py, last, || panic!("it is safe already")).unwrap();
        });
    }
}
