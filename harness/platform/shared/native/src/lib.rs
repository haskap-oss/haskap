// harness/platform/shared/native/src/lib.rs
// Purpose: The Python module haskap_native: each part of Haskap's backend that is in Rust, as Python
//   functions. A part has the name of the Python module that stands in front of it and calls it
//   (kinds: harness/entries/kinds.py); that module is what everything else in Haskap, and every
//   adapter, imports. Values cross as plain data (text, lists, dicts), never as Haskap's Python objects.
// Used by: harness/platform/native.py, which loads it.

#![forbid(unsafe_code)]

mod entries;

use pyo3::exceptions::PyRuntimeError;
use pyo3::prelude::*;
use pythonize::{depythonize, pythonize};
use serde::{Serialize, de::DeserializeOwned};

// Returns: ``value`` as Python data. Errors: ``value``'s own, raised (see raised).
fn given<T: Serialize>(py: Python<'_>, value: Result<T, String>) -> PyResult<Bound<'_, PyAny>> {
    Ok(pythonize(py, &value.map_err(raised)?)?)
}

// Returns: The Python data ``value`` as the record a rule takes. Errors: TypeError or ValueError for
//   data of another shape.
fn taken<T: DeserializeOwned>(value: &Bound<'_, PyAny>) -> PyResult<T> {
    Ok(depythonize(value)?)
}

// Returns: The exception a rule's error stands for.
fn raised(error: String) -> PyErr {
    PyRuntimeError::new_err(error)
}

#[pymodule]
mod haskap_native {
    use pyo3::prelude::*;

    #[pymodule]
    mod kinds {
        use pyo3::prelude::*;

        use crate::entries::kinds as rules;
        use crate::{given, raised};

        #[pyfunction]
        fn rows(py: Python<'_>) -> PyResult<Bound<'_, PyAny>> {
            given(py, rules::rows())
        }

        #[pyfunction]
        fn accepts(py: Python<'_>) -> PyResult<Bound<'_, PyAny>> {
            given(py, rules::accepts())
        }

        #[pyfunction]
        fn viewer_formats() -> PyResult<Vec<String>> {
            rules::viewer_formats().map_err(raised)
        }

        #[pyfunction]
        fn words(kid: String) -> PyResult<String> {
            rules::words(kid).map_err(raised)
        }

        #[pyfunction]
        fn satisfies(have: String, want: String) -> PyResult<bool> {
            rules::satisfies(have, want).map_err(raised)
        }

        #[pyfunction]
        fn viewable(kid: String) -> PyResult<bool> {
            rules::viewable(kid).map_err(raised)
        }

        #[pyfunction]
        fn agent_output_problem(kid: String) -> PyResult<String> {
            rules::agent_output_problem(kid).map_err(raised)
        }

        #[pyfunction]
        fn format_problem(kid: String, ext: String) -> PyResult<String> {
            rules::format_problem(kid, ext).map_err(raised)
        }

        #[pyfunction]
        fn content_problem(
            kid: String,
            ext: String,
            head: Vec<u8>,
            parts: Option<Vec<String>>,
        ) -> PyResult<String> {
            rules::content_problem(kid, ext, head, parts).map_err(raised)
        }
    }

    #[pymodule]
    mod overlaps {
        use pyo3::prelude::*;

        use crate::entries::overlaps as rules;
        use crate::{given, raised, taken};

        #[pyfunction]
        fn needs(py: Python<'_>) -> PyResult<Bound<'_, PyAny>> {
            given(py, rules::needs())
        }

        #[pyfunction]
        fn near(
            own: String,
            mine: Vec<String>,
            entries: &Bound<'_, PyAny>,
        ) -> PyResult<Vec<String>> {
            rules::near(own, mine, taken(entries)?).map_err(raised)
        }
    }

    #[pymodule]
    mod target {
        use pyo3::prelude::*;

        use crate::entries::target as rules;
        use crate::{given, raised, taken};

        #[pyfunction]
        fn takes(target: String, inputs: &Bound<'_, PyAny>, pack: bool) -> PyResult<String> {
            rules::takes(target, taken(inputs)?, pack).map_err(raised)
        }

        #[pyfunction]
        fn web(word: String) -> PyResult<String> {
            rules::web(word).map_err(raised)
        }

        #[pyfunction]
        fn address(how: String, text: String) -> PyResult<String> {
            rules::address(how, text).map_err(raised)
        }

        #[pyfunction]
        fn of_step(
            step: &Bound<'_, PyAny>,
            goal: String,
            points: &Bound<'_, PyAny>,
        ) -> PyResult<String> {
            rules::of_step(taken(step)?, goal, taken(points)?).map_err(raised)
        }

        #[pyfunction]
        fn fill(
            steps: &Bound<'_, PyAny>,
            words: String,
            points: &Bound<'_, PyAny>,
        ) -> PyResult<Vec<String>> {
            rules::fill(taken(steps)?, words, taken(points)?).map_err(raised)
        }

        #[pyfunction]
        fn opened<'py>(
            py: Python<'py>,
            steps: &Bound<'py, PyAny>,
            points: &Bound<'py, PyAny>,
        ) -> PyResult<Bound<'py, PyAny>> {
            given(py, rules::opened(taken(steps)?, taken(points)?))
        }

        #[pyfunction]
        fn note(how: String, given: String, text: String, alone: bool) -> PyResult<String> {
            rules::note(how, given, text, alone).map_err(raised)
        }
    }
}
