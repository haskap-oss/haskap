// harness/platform/shared/native/src/said.rs
// Purpose: Haskap's sentences, filled in here: their English stands in a table of the Python module that
//   says them (SAID: harness/ui/words.py finds each for the translators there), and is named here by its key.
// Used by: providers/availability.rs.

use pyo3::prelude::*;
use pyo3::types::PyDict;

use crate::data::{Any, Dict, call, dict};

pub struct Said<'py>(Dict<'py>);

impl<'py> Said<'py> {
    // Returns: The sentences of the Python module ``module``.
    pub fn of(py: Python<'py>, module: &str) -> PyResult<Self> {
        let table = py.import(module)?.getattr("SAID")?;
        Ok(Said(table.cast_into()?))
    }

    // Returns: Sentence ``key`` with ``values`` in its places, as harness.ui.words.saying gives one.
    pub fn saying(&self, key: &str, values: Dict<'py>) -> PyResult<Dict<'py>> {
        let kept = self.0.as_any().get_item(key)?;
        Ok(dict!(self.0.py(), {"t" => kept.get_item("t")?, "v" => values}))
    }

    // Returns: The same as its English, kept with its saying (harness.runtime.language.kept).
    pub fn kept(&self, key: &str, values: Dict<'py>) -> PyResult<Any<'py>> {
        kept(&self.saying(key, values)?)
    }

    // Returns: The sentence ``key``, which has no places.
    pub fn plain(&self, key: &str) -> PyResult<Any<'py>> {
        self.kept(key, PyDict::new(self.0.py()))
    }
}

// Returns: A saying as its English, kept with it.
pub fn kept<'py>(saying: &Dict<'py>) -> PyResult<Any<'py>> {
    call(saying.py(), "harness.runtime.language", "kept", (saying,))
}

// Returns: The saying a text was kept with, or None for plain text.
pub fn of_text<'py>(text: &Any<'py>) -> PyResult<Option<Dict<'py>>> {
    let say = text.getattr_opt("say")?;
    Ok(say.and_then(|s| crate::data::as_dict(&s)))
}
