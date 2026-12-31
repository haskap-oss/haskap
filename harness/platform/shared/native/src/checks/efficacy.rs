// harness/platform/shared/native/src/checks/efficacy.rs
// Purpose: What the revert-and-rerun check reads: which files are tests and which documentation, and the ids of
//   the failing tests that a runner's output names (pytest's and unittest's; node --test's).
// Used by: harness/checks/efficacy.py; harness/checks/failed_tests.py, whose header says what the lines of a
//   failing subtest are.

use std::collections::HashSet;

use pyo3::prelude::*;

use crate::pyre::{Halves, Lazy, Re, lower, strip};

macro_rules! patterns {
    ($($name:ident = $pattern:expr, $flags:expr;)*) => {
        $(static $name: Lazy = Lazy::new(|| Re::new($pattern, $flags));)*
    };
}

// (``\n?\Z`` is Python's $.)
patterns! {
    FAILED = r"^FAILED\s+([^\s(]\S*)", "m";
    SUBFAILED = r"^SUBFAILED[\[(].*?[\])] ([^\s:]+\.py::\S+)", "m";
    SUBFAIL = r"^[\[(].*?[\])] SUBFAIL ([^\s:]+\.py::\S+)", "m";
    UNITTEST = r"^={70}\n(?:FAIL|ERROR): (\w+) \(([\w.]+)\)", "m";
    UNITTEST_RAN = r"^Ran \d+ tests? in ", "m";
    // node --test's spec reporter, after "failing tests:": "test at <file>:<line>:<col>" then
    // "✖ <name> (<duration>)"; its TAP reporter: "not ok <n> - <name>".
    NODE_FAILED = r"^test at (\S+?):\d+:\d+\n\u2716 (.+?)(?: \([\d.]+m?s\))?$", "m";
    TAP_FAILED = r"^\s*not ok \d+ - (.+?)(?: # .*)?$", "m";
    // A file is a test if this matches. Deliberately broad: misclassifying a test as source only makes the check
    // stricter, which is the safe direction.
    TEST_FILE = concat!(
        r"(?:^|/)tests?/|(?:^|/)test_[^/]+\Z|_test\.[a-z]+\n?\Z|(?:^|/)conftest\.py\n?\Z",
        r"|\.spec\.[cm]?[jt]sx?\n?\Z|\.test\.[cm]?[jt]sx?\n?\Z"
    ), "";
    DOC_NAME = concat!(
        r"^(LICEN[CS]E|COPYING|AUTHORS|CHANGELOG|CHANGES|NOTICE|CONTRIBUTORS)",
        r"(\.(md|txt|rst))?\n?\Z"
    ), "i";
}

// What unittest reports as an error that is no test's: a module it could not import, and what is run before and
// after a class's or a module's tests.
const NOT_IMPORTED: &str = "unittest.loader._FailedTest";
const AROUND: [&str; 4] = [
    "setUpClass",
    "tearDownClass",
    "setUpModule",
    "tearDownModule",
];

// Returns: The ids of the tests ``output`` says failed, in the order named, each once. Those of unittest's report
//   are read only when pytest named none.
fn failed(output: &str) -> Vec<String> {
    let mut named = vec![];
    for pattern in [&FAILED, &SUBFAILED, &SUBFAIL] {
        let found = pattern.all(output).into_iter();
        named.extend(found.map(|m| (m.span().0, m.text(1).to_string())));
    }
    named.sort();
    let mut ids: Vec<String> = named.into_iter().map(|n| n.1).collect();
    if ids.is_empty() && UNITTEST_RAN.is_in(output) {
        for m in UNITTEST.all(output) {
            let (name, place) = (m.text(1), m.text(2));
            if place.starts_with(NOT_IMPORTED) || AROUND.contains(&name) {
                continue;
            }
            // (Python 3.11 and later names the test itself there, earlier ones its class.)
            let whole = place.strip_suffix(name).is_some_and(|p| p.ends_with('.'));
            ids.push(if whole {
                place.into()
            } else {
                format!("{place}.{name}")
            });
        }
    }
    let mut seen = HashSet::new();
    ids.retain(|id| seen.insert(id.clone()));
    ids
}

// Returns: The ids of the tests that pytest, unittest (failed) or node --test's spec reporter say failed, else
//   those of its TAP report.
fn failing(output: &str) -> Vec<String> {
    let mut ids = failed(output);
    for m in NODE_FAILED.all(output) {
        ids.push(format!("{}::{}", m.text(1), strip(m.text(2))));
    }
    if ids.is_empty() {
        let found = TAP_FAILED.all(output).into_iter();
        ids.extend(found.map(|m| strip(m.text(1)).to_string()));
    }
    ids
}

fn is_test(path: &str) -> bool {
    TEST_FILE.is_in(&path.replace('\\', "/"))
}

// Returns: Whether ``path`` is prose no test imports or runs (.md, .markdown, .rst, .adoc, LICENSE, CHANGELOG and
//   similar names). Reverting it cannot make a test fail. Requirements files and other `.txt` files are not here:
//   they can change what runs.
fn is_doc(path: &str) -> bool {
    let path = path.replace('\\', "/");
    let ends = [".md", ".markdown", ".rst", ".adoc"];
    let lowered = lower(&path);
    ends.iter().any(|e| lowered.ends_with(e))
        || DOC_NAME.is_in(path.rsplit('/').next().unwrap_or_default())
}

// What harness/checks/efficacy.py and harness/checks/failed_tests.py call.
#[pymodule(name = "efficacy")]
pub mod part {
    use super::*;

    type Ids<'py> = Vec<Bound<'py, PyAny>>;

    fn ids<'py>(output: &Bound<'py, PyAny>, read: fn(&str) -> Vec<String>) -> PyResult<Ids<'py>> {
        let py = output.py();
        let (halves, [output]) = Halves::of([output])?;
        let ids = py.detach(|| read(&output));
        ids.iter().map(|id| halves.back(py, id)).collect()
    }

    #[pyfunction]
    fn failed<'py>(output: &Bound<'py, PyAny>) -> PyResult<Ids<'py>> {
        ids(output, super::failed)
    }

    #[pyfunction]
    fn failing<'py>(output: &Bound<'py, PyAny>) -> PyResult<Ids<'py>> {
        ids(output, super::failing)
    }

    #[pyfunction]
    fn is_test_file(path: &Bound<'_, PyAny>) -> PyResult<bool> {
        Ok(super::is_test(&Halves::of([path])?.1[0]))
    }

    #[pyfunction]
    fn is_doc_file(path: &Bound<'_, PyAny>) -> PyResult<bool> {
        Ok(super::is_doc(&Halves::of([path])?.1[0]))
    }
}
