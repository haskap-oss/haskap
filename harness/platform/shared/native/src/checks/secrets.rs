// harness/platform/shared/native/src/checks/secrets.rs
// Purpose: The scan for what looks like a secret in a unified diff: its added lines, the shapes, and the
//   entropy test of a generic assignment.
// Used by: harness/checks/secrets.py, which holds the shapes and the words that make a value a placeholder.

use pyo3::exceptions::PyValueError;
use pyo3::prelude::*;

use crate::chars;
use crate::checks::whole;
use crate::pyre::{Halves, Lazy, Re, len, strip};

static HUNK: Lazy = Lazy::new(|| Re::new(r"^@@+ -\d+(?:,(\d+))? \+(\d+)(?:,(\d+))? @@", ""));
static STARTS_AT: Lazy = Lazy::new(|| Re::new(r"\+(\d+)", ""));

// Returns: The Shannon entropy of ``text`` in bits per character (0.0 for "").
fn entropy(text: &str) -> f64 {
    let mut counts: Vec<(char, u32)> = vec![];
    let mut total = 0u32;
    for c in text.chars() {
        total += 1;
        match counts.iter_mut().find(|n| n.0 == c) {
            Some(n) => n.1 += 1,
            None => counts.push((c, 1)),
        }
    }
    if total == 0 {
        return 0.0;
    }
    let each = counts.iter().map(|(_, n)| {
        let part = f64::from(*n) / f64::from(total);
        part * part.log2()
    });
    // (Added up as Python's sum does, which carries what each step rounds off.)
    let (mut sum, mut lost) = (0.0f64, 0.0f64);
    for part in each {
        let next = sum + part;
        lost += if sum.abs() >= part.abs() {
            (sum - next) + part
        } else {
            (part - next) + sum
        };
        sum = next;
    }
    -(sum + lost)
}

// Returns: (file, new line number, text) for each added line of a unified diff; the file is the "+++ " header's
//   path without its a/ or b/ prefix ("<unknown>" before any header).
// Lines are split at "\n" only, as git writes them. Inside a hunk (the line counts its "@@" header gives) every
// line is content, so an added line whose text starts with "++ " is scanned like any other; "--- " and "+++ "
// are file headers only between hunks. A line starting with "+" outside a hunk is scanned too.
fn added_lines(patch: &str) -> Vec<(&str, usize, &str)> {
    let mut out = vec![];
    let (mut current, mut at) = ("<unknown>", 0usize);
    let (mut old_left, mut new_left) = (0usize, 0usize);
    for raw in patch.split('\n') {
        if old_left > 0 || new_left > 0 {
            if let Some(text) = raw.strip_prefix('+') {
                out.push((current, at, text));
                at = at.saturating_add(1);
                new_left = new_left.saturating_sub(1);
            } else if raw.starts_with('-') {
                old_left = old_left.saturating_sub(1);
            } else if !raw.starts_with('\\') {
                at = at.saturating_add(1);
                old_left = old_left.saturating_sub(1);
                new_left = new_left.saturating_sub(1);
            }
            continue;
        }
        if let Some(path) = raw.strip_prefix("+++ ") {
            let path = strip(path);
            let bare = path.strip_prefix("a/").or(path.strip_prefix("b/"));
            current = bare.unwrap_or(path);
        } else if raw.starts_with("--- ") {
        } else if raw.starts_with("@@") {
            if let Some(m) = HUNK.search(raw) {
                old_left = whole(m.get(1).unwrap_or("1"));
                at = whole(m.text(2));
                new_left = whole(m.get(3).unwrap_or("1"));
            } else {
                at = STARTS_AT.search(raw).map_or(0, |m| whole(m.text(1)));
            }
        } else if let Some(text) = raw.strip_prefix('+') {
            out.push((current, at, text));
            at = at.saturating_add(1);
        } else if !raw.starts_with('-') {
            at = at.saturating_add(1);
        }
    }
    out
}

// The shapes a scan looks for, and the words that make a value a placeholder.
#[pyclass(frozen)]
pub struct Scanner {
    pub shapes: Vec<(String, Re)>,
    allowed: Re,
}

impl Scanner {
    // Returns: The first shape that ``text`` has, or None. Only a generic assignment is subject to the
    //   placeholder words and the entropy test: neither may ever suppress a structural match (an AWS key id, a
    //   private key block), or naming a real credential "example_key" would walk it past the scanner.
    pub fn shape(&self, text: &str, threshold: f64) -> Option<&str> {
        let found = self.shapes.iter().find(|(kind, shape)| {
            // (A line that takes too much to look through is held as one that has it.)
            if shape.may_be_in(text) == Some(false) {
                return false;
            }
            if kind != "generic_assignment" {
                return true;
            }
            if self.allowed.is_in(text) {
                return false;
            }
            // (Only a value of high entropy, so `password = "not a secret"` does not drown the signal.)
            let value = text.rsplit('=').next().unwrap_or_default();
            let value = value.rsplit(':').next().unwrap_or_default();
            entropy(value.trim_matches([' ', '\'', '"'])) >= threshold
        });
        found.map(|(kind, _)| kind.as_str())
    }
}

type Finding<'py> = (String, Bound<'py, PyAny>, usize, Bound<'py, PyAny>);

#[pymethods]
impl Scanner {
    // Errors: ValueError for a shape that cannot be read, so none is ever left out.
    #[new]
    pub fn new(shapes: Vec<(String, String)>, allowed: &str) -> PyResult<Scanner> {
        let read = |shape: &str| Re::read(shape, "").map_err(PyValueError::new_err);
        let each = shapes.into_iter();
        let each = each.map(|(kind, shape)| Ok((kind, read(&shape)?)));
        Ok(Scanner {
            shapes: each.collect::<PyResult<_>>()?,
            allowed: read(allowed)?,
        })
    }

    // Returns: (kind, file, line number, excerpt) of every suspected secret on the added lines of ``patch``, at
    //   most one a line: "run_key" for one that holds a text of ``known`` (its place in ``known`` as the excerpt),
    //   else the first shape it has. A line with a character nobody sees in it is looked at without them too: one in the
    //   middle of a key would hide it.
    fn scan<'py>(
        &self,
        py: Python<'py>,
        patch: &Bound<'py, PyAny>,
        threshold: f64,
        known: Vec<Bound<'py, PyAny>>,
    ) -> PyResult<Vec<Finding<'py>>> {
        let mut texts = known;
        texts.push(patch.clone());
        let (halves, mut texts) = Halves::many(&texts)?;
        let patch = texts.pop().unwrap_or_default();
        let found = py.detach(|| {
            let mut found = vec![];
            for (file, at, text) in added_lines(&patch) {
                let bare = chars::bare(text);
                let bare = bare.as_deref();
                let has = |v: &str| text.contains(v) || bare.is_some_and(|b| b.contains(v));
                let key = texts.iter().position(|v| !v.is_empty() && has(v));
                let shape = |of| self.shape(of, threshold);
                if let Some(key) = key {
                    found.push(("run_key", file, at, key.to_string()));
                } else if let Some(kind) = shape(text).or_else(|| bare.and_then(shape)) {
                    let mut said: String = strip(text).into();
                    if len(text) > 60 {
                        said = strip(text).chars().take(60).chain("...".chars()).collect();
                    }
                    found.push((kind, file, at, said));
                }
            }
            found
        });
        let each = found.into_iter().map(|(kind, file, at, said)| {
            Ok((
                kind.into(),
                halves.back(py, file)?,
                at,
                halves.back(py, &said)?,
            ))
        });
        each.collect()
    }
}

// What harness/checks/secrets.py calls.
#[pymodule(name = "secrets")]
pub mod part {
    use super::*;

    #[pymodule_export]
    use super::Scanner;

    #[pyfunction]
    fn entropy(text: &Bound<'_, PyAny>) -> PyResult<f64> {
        Ok(super::entropy(&Halves::of([text])?.1[0]))
    }
}
