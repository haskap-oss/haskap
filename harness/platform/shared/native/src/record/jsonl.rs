// harness/platform/shared/native/src/record/jsonl.rs
// Purpose: The records of a run's JSON Lines files as Python data, a piece of the file at a time: its text is
//   read while the server's other work goes on, and only the records themselves are held.
// Used by: lib.rs (harness/record/jsonl.py and audit.py; the first's header says what a record is and what is not one).

use std::borrow::Cow;
use std::path::{Path, PathBuf};

use pyo3::exceptions::PyValueError;
use pyo3::prelude::*;
use pyo3::types::{PyBytes, PyDict, PyList, PyString};

use crate::chars;
use crate::files;
use crate::py::Text;
use crate::record::added::{Added, flush as flush_to_disk};
use crate::val::{self, Bad, Names, Val};

// How much of the text is read before the records in it are made.
const PIECE: usize = 1 << 20;

// What is wrong with a completed line.
const NOT_JSON: &str = "is not JSON";
const NO_OBJECT: &str = "is not a JSON object";

// What a completed line holds.
enum Found {
    One(Val),
    // Something nested so deep that Python has to read it: its text.
    Deep(Vec<u8>),
    Wrong(&'static str),
}

impl Found {
    fn of(line: &[u8]) -> Found {
        match val::parse(line) {
            Ok(object @ Val::Dict(_)) => Found::One(object),
            Ok(_) => Found::Wrong(NO_OBJECT),
            Err(Bad::NotJson) => Found::Wrong(NOT_JSON),
            Err(Bad::TooDeep) => Found::Deep(line.into()),
        }
    }

    // Returns: The object as Python has it, or what is wrong with the line. Errors: Python's own others.
    fn python<'py>(
        self,
        py: Python<'py>,
        names: &mut Names<'py>,
    ) -> PyResult<Result<Bound<'py, PyAny>, &'static str>> {
        let text = match self {
            Found::One(object) => return names.python(py, &object).map(Ok),
            Found::Wrong(why) => return Ok(Err(why)),
            Found::Deep(text) => Text::part(&text).into_pyobject(py)?,
        };
        Ok(match crate::py::loads(text.as_any()) {
            Ok(object) if object.is_instance_of::<PyDict>() => Ok(object),
            Ok(_) => Err(NO_OBJECT),
            Err(e) if val::is_no_json(py, &e) => Err(NOT_JSON),
            Err(e) => return Err(e),
        })
    }
}

type Line = (usize, Found);

// Goes over the completed lines of ``text``, blank ones left out, handing ``each`` a line's number (from 1)
//   and its object, or what is wrong with it.
// Returns: Whether a write that is not finished follows them. Errors: ``each``'s.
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
        let read = py.detach(|| {
            let mut out: Vec<Line> = Vec::new();
            for line in chars::split(piece, b'\n') {
                n += 1;
                if !chars::strip(line).is_empty() {
                    out.push((n, Found::of(line)));
                }
            }
            out
        });
        for line in read {
            each(&mut names, line)?;
        }
    }
}

// Hands ``one`` every completed record of file ``path``. Errors: files::artifact's; ValueError for a completed line that
//   is not a JSON object, or is nested too deep to be read here; ``one``'s.
pub fn each(
    py: Python<'_>,
    path: &Path,
    cap: u64,
    mut one: impl FnMut(Val) -> PyResult<()>,
) -> PyResult<()> {
    let data = files::artifact(py, path, cap)?;
    lines(py, &decoded(&data), |_, (_, line)| match line {
        Found::One(object) => one(object),
        Found::Deep(_) => Err(PyValueError::new_err(NOT_JSON)),
        Found::Wrong(why) => Err(PyValueError::new_err(why)),
    })?;
    Ok(())
}

// Returns: (the completed records of ``text``, whether an incomplete write follows them).
// Errors: CorruptRecord for a completed line that is not JSON or not a JSON object.
fn strict<'py>(
    py: Python<'py>,
    text: &[u8],
    place: &Bound<'py, PyAny>,
) -> PyResult<(Bound<'py, PyList>, bool)> {
    let out = PyList::empty(py);
    let torn = lines(py, text, |names, (n, line)| {
        match line.python(py, names)? {
            Ok(record) => out.append(record),
            Err(why) => {
                let error = py
                    .import("harness.record.jsonl")?
                    .getattr("CorruptRecord")?;
                Err(PyErr::from_value(error.call1((place, n, why))?))
            }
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
        Added, Bound, Cow, Names, PathBuf, PyAny, PyBytes, PyDict, PyList, PyResult, PyString,
        Python, Text, decoded, files, flush_to_disk, lines, strict,
    };
    use pyo3::prelude::*;
    use std::fs::OpenOptions;
    use std::io::{Read, Seek, SeekFrom};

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

    // Adds ``data``, whole lines, to file ``path`` (made for ``mode`` where there is none), after a line end of its own
    // where the last line there was cut off: all of it or nothing (added.rs). Where ``flush``, it is safe as this returns.
    // Errors: Python's own OSError, also where a link is there.
    #[pyfunction]
    fn add(py: Python<'_>, path: PathBuf, data: &[u8], mode: u32, flush: bool) -> PyResult<()> {
        let add = || {
            let record = Added::open(&path, mode)?;
            record.add_apart(data)?;
            if flush {
                flush_to_disk(&record.file)?;
            }
            Ok(())
        };
        py.detach(add).map_err(|e| files::raised(py, &e, &path))
    }

    // Cuts file ``path`` back to its last completed line. Returns: How many bytes went, 0 where nothing did.
    // Errors: Python's own OSError.
    #[pyfunction]
    fn cut_unfinished(py: Python<'_>, path: PathBuf) -> PyResult<u64> {
        let cut = || -> std::io::Result<u64> {
            let mut file = OpenOptions::new().read(true).write(true).open(&path)?;
            let size = file.metadata()?.len();
            // (From the end: a long record's last line is all that is read of it.)
            let (mut end, mut piece) = (size, vec![0; 1 << 16]);
            while end > 0 {
                let start = end.saturating_sub(piece.len() as u64);
                let piece = &mut piece[..(end - start) as usize];
                file.seek(SeekFrom::Start(start))?;
                file.read_exact(piece)?;
                if let Some(i) = memchr::memrchr(b'\n', piece) {
                    end = start + i as u64 + 1;
                    break;
                }
                end = start;
            }
            if end < size {
                file.set_len(end)?;
            }
            Ok(size - end)
        };
        py.detach(cut).map_err(|e| files::raised(py, &e, &path))
    }

    type Tolerant<'py> = (Bound<'py, PyList>, Bound<'py, PyList>, Vec<usize>, bool);

    fn tolerant<'py>(py: Python<'py>, text: Cow<'_, [u8]>) -> PyResult<Tolerant<'py>> {
        let (records, problems, mut at) = (PyList::empty(py), PyList::empty(py), Vec::new());
        let torn = lines(py, &text, |names: &mut Names<'py>, (n, line)| {
            match line.python(py, names)? {
                Ok(record) => {
                    at.push(n);
                    records.append(record)
                }
                Err(why) => {
                    let one = PyDict::new(py);
                    one.set_item("line", n)?;
                    one.set_item("why", why)?;
                    problems.append(one)
                }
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
