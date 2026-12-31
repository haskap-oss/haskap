// harness/platform/shared/native/src/runtime/rounds.rs
// Purpose: Many threads that each change the same files under one lock do it in rounds: while one changes them,
//   the others that come are gathered, and one of them then makes all their changes at once, with one lock taken
//   and each file written and flushed once for all of them. None goes on before its own change is made.
// Used by: harness/runtime/key_spend_cap.py.

use std::collections::HashMap;
use std::sync::{Condvar, Mutex, MutexGuard, PoisonError};

use pyo3::exceptions::{PyOSError, PyValueError};
use pyo3::prelude::*;
use pyo3::types::PyList;

// A change asked for: its number, where (the files' folders) and what.
struct Ask {
    n: u64,
    place: String,
    what: Py<PyAny>,
}

#[derive(Default)]
struct Now {
    last: u64,
    asked: Vec<Ask>,
    // What the changes that were made told, for the threads that asked for them; None: their round broke off.
    told: HashMap<u64, Option<Py<PyAny>>>,
    // Whether a round is going on.
    busy: bool,
}

#[pyclass(frozen)]
#[derive(Default)]
struct Rounds {
    now: Mutex<Now>,
    ended: Condvar,
}

impl Rounds {
    fn now(&self) -> MutexGuard<'_, Now> {
        self.now.lock().unwrap_or_else(PoisonError::into_inner)
    }

    // Waits until change ``n`` was made or its thread is to make the next round, with all that is asked for at
    //   ``place``. Returns: What it was told, or the changes of that round.
    fn wait(&self, n: u64, place: &str) -> Result<Option<Py<PyAny>>, Vec<Ask>> {
        let mut now = self.now();
        loop {
            if let Some(told) = now.told.remove(&n) {
                return Ok(told);
            }
            if !now.busy {
                now.busy = true;
                let (mine, others) = std::mem::take(&mut now.asked)
                    .into_iter()
                    .partition(|ask| ask.place == place);
                now.asked = others;
                return Err(mine);
            }
            now = self.ended.wait(now).unwrap_or_else(PoisonError::into_inner);
        }
    }

    // Ends the round of the changes ``of``, each of which was told its own of ``told`` (None: it broke off).
    fn end(&self, of: &[u64], told: Option<Vec<Py<PyAny>>>) {
        let mut each = told.into_iter().flatten();
        let mut now = self.now();
        now.told.extend(of.iter().map(|n| (*n, each.next())));
        now.busy = false;
        self.ended.notify_all();
    }
}

#[pymethods]
impl Rounds {
    #[new]
    fn new() -> Self {
        Self::default()
    }

    // Makes the change ``what`` to the files at ``place``, by ``make`` (called with a list of changes at that place,
    // in the order they came, in one of the threads that asked; it returns what each is told).
    // Returns: What this one is told.
    // Errors: ``make``'s, in the thread that called it; OSError in the others of that round.
    fn change<'py>(
        &self,
        py: Python<'py>,
        place: String,
        what: Py<PyAny>,
        make: &Bound<'py, PyAny>,
    ) -> PyResult<Py<PyAny>> {
        let n = {
            let mut now = self.now();
            now.last += 1;
            let n = now.last;
            let place = place.clone();
            now.asked.push(Ask { n, place, what });
            n
        };
        let round = match py.detach(|| self.wait(n, &place)) {
            Ok(told) => {
                return told.ok_or_else(|| PyOSError::new_err("the round it was in broke off"));
            }
            Err(round) => round,
        };
        let of: Vec<_> = round.iter().map(|ask| ask.n).collect();
        let made = (|| -> PyResult<Vec<Py<PyAny>>> {
            let all = PyList::new(py, round.iter().map(|ask| ask.what.bind(py)))?;
            let told: Vec<_> = make.call1((all,))?.extract()?;
            if told.len() != of.len() {
                return Err(PyValueError::new_err("a round tells each change something"));
            }
            Ok(told)
        })();
        drop(round);
        match made {
            Ok(told) => self.end(&of, Some(told)),
            Err(e) => {
                self.end(&of, None);
                self.now().told.remove(&n);
                return Err(e);
            }
        }
        let told = self.now().told.remove(&n).flatten();
        told.ok_or_else(|| PyValueError::new_err("a round tells each change something"))
    }
}

// What harness/runtime/key_spend_cap.py calls.
#[pymodule(name = "rounds")]
pub mod part {
    #[pymodule_export]
    use super::Rounds;
}
