// harness/platform/shared/native/src/lib.rs
// Purpose: The Python module haskap_native: each part of Haskap's backend that is in Rust, as Python
//   functions. A part has the name of the Python module that stands in front of it and calls it
//   (kinds: harness/entries/kinds.py); that module is what everything else in Haskap, and every
//   adapter, imports. Values cross as plain data (text, lists, dicts), never as Haskap's Python objects.
// Used by: harness/platform/native.py, which loads it.

#![forbid(unsafe_code)]

mod entries;
mod py;
mod record;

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
    mod signals {
        use std::collections::HashMap;
        use std::path::PathBuf;

        use pyo3::prelude::*;
        use pyo3::types::PyDict;

        use crate::entries::signals::{self as rules, Helpers};
        use crate::entries::steps::{Asked, Place, Rule, Seen};
        use crate::py;

        #[pymodule_export]
        use crate::entries::steps::Graph;

        #[pyfunction]
        fn sources() -> Vec<(&'static str, &'static str)> {
            rules::SOURCES.to_vec()
        }

        #[pyfunction]
        fn epoch(text: &str) -> PyResult<f64> {
            py::epoch(text)
        }

        #[pyfunction]
        fn moment(ts: &Bound<'_, PyAny>) -> PyResult<f64> {
            py::Moment::of(Some(&py::value_of(ts)?))?.epoch()
        }

        // Returns: ``str(ev[key] or "")``.
        fn word(ev: &Bound<'_, PyDict>, key: &str) -> PyResult<String> {
            Ok(match ev.get_item(key)? {
                Some(v) if v.is_truthy()? => py::str_of(&v)?,
                _ => String::new(),
            })
        }

        fn is(ev: &Bound<'_, PyDict>, key: &str) -> PyResult<bool> {
            ev.get_item(key)?.map_or(Ok(false), |v| v.is_truthy())
        }

        // Runs ``go`` with event ``ev`` (as Python has it) as a rule reads it.
        fn with_seen<T>(
            ev: &Bound<'_, PyDict>,
            go: impl FnOnce(&Seen<'_>) -> PyResult<T>,
        ) -> PyResult<T> {
            let [kind, tool, command, text, path, step] =
                ["kind", "tool", "command", "text", "path", "step"].map(|k| word(ev, k));
            let (kind, tool, command, text, path, step) =
                (kind?, tool?, command?, text?, path?, step?);
            let asked: Vec<String> = match ev.get_item("asked")? {
                Some(v) if v.is_truthy()? => v
                    .try_iter()?
                    .map(|x| x?.extract())
                    .collect::<PyResult<_>>()?,
                _ => Vec::new(),
            };
            go(&Seen {
                kind: &kind,
                tool: &tool,
                text: if command.is_empty() { &text } else { &command }.into(),
                path: &path,
                step: &step,
                asked: &asked,
                second: is(ev, "second")?,
                log: is(ev, "log")?,
                web: is(ev, "web")?,
            })
        }

        #[pyfunction]
        fn matches(py: Python<'_>, rule: Rule, ev: &Bound<'_, PyDict>) -> PyResult<bool> {
            with_seen(ev, |seen| rule.matches(py, seen))
        }

        // An entry run followed through its steps as it runs.
        #[pyclass]
        struct Follow(Place);

        #[pymethods]
        impl Follow {
            #[new]
            fn new(graph: Py<Graph>) -> Self {
                Follow(Place::new(graph.into()))
            }

            fn take(&mut self, py: Python<'_>, ev: &Bound<'_, PyDict>) -> PyResult<String> {
                let step = with_seen(ev, |seen| self.0.take(py, seen, &mut Asked::default()))?;
                Ok(step.map_or(String::new(), |s| self.0.graph.get().steps[s].clone()))
            }

            fn end(&mut self, status: &str) {
                self.0.end(status);
            }

            #[getter]
            fn current(&self) -> &str {
                self.0.current.map_or("", |s| &self.0.graph.get().steps[s])
            }

            #[getter]
            fn states(&self) -> Vec<(&str, &str)> {
                self.0
                    .graph
                    .get()
                    .steps
                    .iter()
                    .map(String::as_str)
                    .zip(self.0.states.iter().copied())
                    .collect()
            }

            #[getter]
            fn rounds(&self) -> Vec<(&str, u32)> {
                self.0
                    .graph
                    .get()
                    .steps
                    .iter()
                    .map(String::as_str)
                    .zip(self.0.rounds.iter().copied())
                    .collect()
            }
        }

        #[pyfunction]
        fn read<'py>(
            py: Python<'py>,
            folder: PathBuf,
            seen: Option<HashMap<String, usize>>,
            events: bool,
            helpers: Helpers,
            graph: &Bound<'py, PyAny>,
            said: &Bound<'py, PyAny>,
        ) -> PyResult<Bound<'py, PyDict>> {
            rules::read(py, &folder, seen.as_ref(), events, &helpers, graph, said)
        }

        #[pyfunction]
        fn programs<'py>(
            py: Python<'py>,
            data: &[u8],
            step: &str,
            helpers: Helpers,
        ) -> PyResult<Vec<(Bound<'py, PyAny>, Bound<'py, PyDict>)>> {
            rules::programs(py, data, step, &helpers)
        }
    }

    #[pymodule]
    mod rows {
        use std::path::PathBuf;

        use pyo3::prelude::*;

        use crate::record::rows;

        #[pyfunction]
        fn steps(py: Python<'_>, path: PathBuf, cap: u64) -> Option<Vec<String>> {
            rows::steps(py, &path, cap)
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
