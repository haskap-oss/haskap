// harness/platform/shared/native/src/subscription/draft_text.rs
// Purpose: A turn's reply so far, and when it is due to be shown (harness/subscription/draft_text.py says how
//   each runtime uses it).
// Used by: harness/subscription/draft_text.py, through harness/platform/shared/native/src/lib.rs.

use pyo3::prelude::*;

use crate::data::Any;
use crate::py::Text;
use crate::subscription::first;

// The longest draft passed on (characters); a longer one is passed on cut to this.
const MOST: usize = 200_000;

#[pyclass]
#[derive(Default)]
pub struct Reply {
    // The message the text is of, as the runtime names it.
    key: Option<Py<PyAny>>,
    text: Text,
    last: f64,
    said: Text,
}

#[pymethods]
impl Reply {
    #[new]
    fn new() -> Self {
        Reply::default()
    }

    // Adds ``chunk`` to message ``key``'s text: a different key starts a new message.
    fn add(&mut self, chunk: Text, key: &Any<'_>) -> PyResult<()> {
        let py = key.py();
        let same = match &self.key {
            Some(before) => !key.ne(before.bind(py))?,
            None => key.is_none(),
        };
        if !same {
            self.key = Some(key.clone().unbind());
            self.text = Text::default();
        }
        // (What is past the longest draft is never shown: a character has at most four bytes.)
        if self.text.as_ref().len() <= 4 * MOST {
            self.text.push(&chunk);
        }
        Ok(())
    }

    fn restart(&mut self) {
        self.text = Text::default();
    }

    #[getter]
    fn text(&self) -> Text {
        first(&self.text, MOST)
    }

    // Returns: The text to pass on at ``now``: None when it did not change, or ``every`` seconds have not gone by
    //   since the last time.
    fn due(&mut self, now: f64, every: f64) -> Option<Text> {
        if now - self.last < every {
            return None;
        }
        let text = self.text();
        if text == self.said {
            return None;
        }
        self.last = now;
        self.said = text.clone();
        Some(text)
    }
}

// What harness/subscription/draft_text.py calls.
#[pymodule(name = "draft_text")]
pub mod part {
    #[pymodule_export]
    use super::Reply;
}
