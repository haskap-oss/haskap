// harness/platform/shared/native/src/record/jsonl.rs
// Purpose: The records of a run's JSON Lines files as Python data, a piece of the file at a time: its text is
//   read while the server's other work goes on, and only the records themselves are held.
// Used by: lib.rs (harness/record/jsonl.py, whose header says what a record is and what is not one).

use std::borrow::Cow;
use std::path::PathBuf;

use pyo3::prelude::*;
use pyo3::types::{PyBytes, PyDict, PyList, PyString};

use crate::chars;
use crate::files;
use crate::py::Text;
use crate::val::{self, Names, Val};

// How much of the text is read before the records in it are made.
const PIECE: usize = 1 << 20;

// What is wrong with a completed line.
const NOT_JSON: &str = "is not JSON";
const NO_OBJECT: &str = "is not a JSON object";

type Line = (usize, Result<Val, &'static str>);

// Goes over the completed lines of ``text``, blank ones left out, handing ``each`` a line's number (from 1)
//   and its object, or what is wrong with it.
// Returns: Whether a write that is not finished follows them. Errors: ``each``'s; Python's own.
fn lines<'py>(
    py: Python<'py>,
    text: &[u8],
    mut each: impl FnMut(&mut Names<'py>, Line) -> PyResult<()>,
) -> PyResult<bool> {
    let (mut left, mut n) = (text, 0);
    let mut names = Names::default();
    loop {
        // (Up to the end of a line, the last one unfinished left for the end.)
        let near = left.len().min(PIECE);
        let end = match memchr::memrchr(b'\n', &left[..near]) {
            Some(end) => end + 1,
            None => match memchr::memchr(b'\n', &left[near..]) {
                Some(end) => near + end + 1,
                None => return Ok(!chars::strip(left).is_empty()),
            },
        };
        let piece = &left[..end - 1];
        left = &left[end..];
        // (What Python raises for a line comes after what is said of the lines before it.)
        let (read, odd) = py.detach(|| {
            let mut out: Vec<Line> = Vec::new();
            for line in chars::split(piece, b'\n') {
                n += 1;
                if chars::strip(line).is_empty() {
                    continue;
                }
                let found = match val::loaded(line) {
                    Ok(Some(object @ Val::Dict(_))) => Ok(object),
                    Ok(Some(_)) => Err(NO_OBJECT),
                    Ok(None) => Err(NOT_JSON),
                    Err(error) => return (out, Some(error)),
                };
                out.push((n, found));
            }
            (out, None)
        });
        for line in read {
            each(&mut names, line)?;
        }
        if let Some(error) = odd {
            return Err(error);
        }
    }
}

// Returns: (the completed records of ``text``, whether an incomplete write follows them).
// Errors: CorruptRecord for a completed line that is not JSON or not a JSON object.
fn strict<'py>(
    py: Python<'py>,
    text: &[u8],
    place: &Bound<'py, PyAny>,
) -> PyResult<(Bound<'py, PyList>, bool)> {
    let out = PyList::empty(py);
    let torn = lines(py, text, |names, (n, line)| match line {
        Ok(record) => out.append(names.python(py, &record)?),
        Err(why) => {
            let error = py
                .import("harness.record.jsonl")?
                .getattr("CorruptRecord")?;
            Err(PyErr::from_value(error.call1((place, n, why))?))
        }
    })?;
    Ok((out, torn))
}

// Returns: The text of ``data``, UTF-8 with what is none of it replaced.
fn decoded(data: &[u8]) -> Cow<'_, [u8]> {
    match String::from_utf8_lossy(data) {
        Cow::Borrowed(text) => Cow::Borrowed(text.as_bytes()),
        Cow::Owned(text) => Cow::Owned(text.into_bytes()),
    }
}

#[pymodule(name = "jsonl")]
pub mod part {
    use super::{
        Bound, Cow, Names, PathBuf, PyAny, PyBytes, PyDict, PyList, PyResult, PyString, Python,
        Text, decoded, files, lines, strict,
    };
    use pyo3::prelude::*;

    #[pyfunction]
    fn read_text(py: Python<'_>, path: PathBuf, cap: u64) -> PyResult<Bound<'_, PyString>> {
        let data = files::artifact(py, &path, cap)?;
        Ok(PyString::new(py, &String::from_utf8_lossy(&data)))
    }

    // Returns: strict's of ``text`` (text, or the bytes of a file); ``place`` names it in an error.
    #[pyfunction]
    fn parse<'py>(
        py: Python<'py>,
        text: &Bound<'py, PyAny>,
        place: &Bound<'py, PyAny>,
    ) -> PyResult<(Bound<'py, PyList>, bool)> {
        if let Ok(data) = text.cast::<PyBytes>() {
            return strict(py, &decoded(data.as_bytes()), place);
        }
        strict(py, text.extract::<Text>()?.as_ref(), place)
    }

    // Returns: strict's of file ``path``. Errors: read_text's, CorruptRecord.
    #[pyfunction]
    fn read<'py>(py: Python<'py>, path: PathBuf, cap: u64) -> PyResult<(Bound<'py, PyList>, bool)> {
        let data = files::artifact(py, &path, cap)?;
        let place = files::shown(py, &path)?.into_pyobject(py)?;
        strict(py, &decoded(&data), place.as_any())
    }

    type Tolerant<'py> = (Bound<'py, PyList>, Bound<'py, PyList>, Vec<usize>, bool);

    fn tolerant<'py>(py: Python<'py>, text: Cow<'_, [u8]>) -> PyResult<Tolerant<'py>> {
        let (records, problems, mut at) = (PyList::empty(py), PyList::empty(py), Vec::new());
        let torn = lines(py, &text, |names: &mut Names<'py>, (n, line)| match line {
            Ok(record) => {
                at.push(n);
                records.append(names.python(py, &record)?)
            }
            Err(why) => {
                let one = PyDict::new(py);
                one.set_item("line", n)?;
                one.set_item("why", why)?;
                problems.append(one)
            }
        })?;
        Ok((records, problems, at, torn))
    }

    // Returns: (every completed record of ``text`` that parses, [{"line", "why"}] of the lines that do not, the
    //   line of each record, whether an unfinished line follows).
    #[pyfunction]
    fn parse_tolerant(py: Python<'_>, text: Text) -> PyResult<Tolerant<'_>> {
        tolerant(py, Cow::Borrowed(text.as_ref()))
    }

    // Returns: parse_tolerant's of file ``path``. Errors: read_text's.
    #[pyfunction]
    fn read_tolerant(py: Python<'_>, path: PathBuf, cap: u64) -> PyResult<Tolerant<'_>> {
        let data = files::artifact(py, &path, cap)?;
        tolerant(py, decoded(&data))
    }
}
