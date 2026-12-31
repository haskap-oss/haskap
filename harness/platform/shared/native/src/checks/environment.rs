// harness/platform/shared/native/src/checks/environment.rs
// Purpose: What a repository is made of, from its files' names: its main languages and how many test files it has.
//   Nothing in a file is read.
// Used by: harness/checks/environment.py.

use std::ffi::OsString;
use std::fs;
use std::path::{Path, PathBuf};

use pyo3::prelude::*;

use crate::pyre;

// The ends of a test file's name; one that starts with "test_" is one too.
const TESTS: [&str; 6] = [
    "_test.py",
    ".test.js",
    ".spec.js",
    ".test.ts",
    ".test.mjs",
    ".test.cjs",
];

// Returns: What of ``name`` is its ending (".py"), "" for none, as os.path.splitext has it.
fn ending(name: &str) -> &str {
    let bare = name.trim_start_matches('.');
    bare.rfind('.').map_or("", |at| &bare[at..])
}

// What a walk counts: the test files, and the files of each language in the order they were first met.
#[derive(Default)]
struct Shape {
    files: usize,
    tests: usize,
    languages: Vec<(usize, usize)>,
}

// Walks ``repo``, each folder's files before its folders, both by name; the folders ``skip`` names are not entered, a
//   link to a folder is not followed, and after ``most`` files it ends. ``languages`` gives a language's name by a
//   file's ending. Returns: The number of test files, and up to four languages, the one with most files first.
fn shape(
    repo: PathBuf,
    skip: &[String],
    languages: &[(String, String)],
    most: usize,
) -> (usize, Vec<String>) {
    let mut out = Shape::default();
    let mut left = vec![repo];
    while let Some(here) = left.pop() {
        let (mut folders, mut files): (Vec<OsString>, Vec<OsString>) = (vec![], vec![]);
        for entry in fs::read_dir(&here).into_iter().flatten().flatten() {
            let name = entry.file_name();
            let kind = entry.file_type();
            if kind.as_ref().is_ok_and(fs::FileType::is_dir) {
                if !skip.iter().any(|s| name == s.as_str()) {
                    folders.push(name);
                }
            } else if kind.is_ok_and(|k| k.is_file()) || here.join(&name).is_file() {
                files.push(name);
            }
        }
        files.sort();
        for name in files {
            out.take(&name.to_string_lossy(), languages);
            if out.files >= most {
                left.clear();
                folders.clear();
                break;
            }
        }
        folders.sort();
        left.extend(folders.iter().rev().map(|name| Path::new(&here).join(name)));
    }
    // (One met earlier stands before another with as many files.)
    out.languages
        .sort_by_key(|(_, count)| std::cmp::Reverse(*count));
    let named = out.languages.iter().take(4);
    let named = named.map(|(at, _)| languages[*at].1.clone()).collect();
    (out.tests, named)
}

impl Shape {
    fn take(&mut self, name: &str, languages: &[(String, String)]) {
        self.files += 1;
        let low = pyre::lower(name);
        if low.starts_with("test_") || TESTS.iter().any(|end| low.ends_with(end)) {
            self.tests += 1;
        }
        let end = pyre::lower(ending(name));
        let Some(said) = languages.iter().find(|(e, _)| *e == end) else {
            return;
        };
        // (Several endings may be one language: it is counted under the first of them.)
        let at = languages.iter().position(|(_, l)| *l == said.1);
        let at = at.unwrap_or_default();
        match self.languages.iter_mut().find(|(l, _)| *l == at) {
            Some((_, count)) => *count += 1,
            None => self.languages.push((at, 1)),
        }
    }
}

#[pymodule(name = "environment")]
pub mod part {
    use super::*;

    #[pyfunction(name = "shape")]
    fn of(
        py: Python<'_>,
        repo: PathBuf,
        skip: Vec<String>,
        languages: Vec<(String, String)>,
        most: usize,
    ) -> (usize, Vec<String>) {
        py.detach(|| shape(repo, &skip, &languages, most))
    }
}
