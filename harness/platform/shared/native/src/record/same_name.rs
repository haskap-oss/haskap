// harness/platform/shared/native/src/record/same_name.rs
// Purpose: The next free name of a file whose name is taken ("data (1).tar.gz"), and a name's parts that it is made of.
// Used by: lib.rs (harness/record/same_name.py).

use std::collections::HashSet;

use pyo3::prelude::*;

use crate::chars;
use crate::data;
use crate::files;
use crate::py::{Text, joined};
use crate::sre::{Subject, pattern};

// Extensions of more than one part, kept whole when a number is put before them.
const MULTI: [&str; 7] = [
    ".tar.gz",
    ".tar.xz",
    ".tar.bz2",
    ".tar.zst",
    ".tar.lz",
    ".tar.lzma",
    ".env.example",
];
// A number already at the end of a name's stem: "budget (2)".
pattern!(NUMBERED, r"^(.*\S) \((\d{1,6})\)$");

// Returns: (stem, extension) of ``name``.
fn split(name: &Text) -> PyResult<(Text, Text)> {
    let base = files::name(name)?;
    let all = base.as_ref();
    let long = MULTI.iter().find(|ext| {
        let from = all.len().checked_sub(ext.len()).filter(|at| *at > 0);
        from.is_some_and(|at| all[at..].eq_ignore_ascii_case(ext.as_bytes()))
    });
    let at = match long {
        Some(ext) => Some(all.len() - ext.len()),
        None => memchr::memrchr(b'.', all).filter(|at| *at > 0),
    };
    let (stem, ext) = all.split_at(at.unwrap_or(all.len()));
    Ok((Text::part(stem), Text::part(ext)))
}

// Returns: Stem ``stem`` without the copy number at its end, and that number (" (2)", or nothing).
fn cut(stem: &Text) -> (Text, Text) {
    let of = Subject::new(stem.as_ref());
    let found = NUMBERED.at_start(&of).and_then(|m| m.group(1));
    let at = found.map_or(of.len(), |(_, end)| end);
    (
        Text::part(of.slice(0, at)),
        Text::part(of.slice(at, of.len())),
    )
}

// Returns: ``name`` with ``number`` in place of the one it has.
fn with_number(name: &Text, number: &str) -> PyResult<Text> {
    let (stem, ext) = split(name)?;
    Ok(joined(&[&cut(&stem).0, &number, &ext]))
}

fn with(name: &Text, n: u64) -> PyResult<Text> {
    with_number(name, &format!(" ({n})"))
}

// Returns: ``name`` within ``limit`` characters, its copy number and its extension kept where they fit.
fn fitted(name: Text, limit: Option<usize>) -> PyResult<Text> {
    let Some(limit) = limit.filter(|limit| chars::len(name.as_ref()) > *limit) else {
        return Ok(name);
    };
    let (stem, ext) = split(&name)?;
    let (stem, number) = cut(&stem);
    Ok(within(stem, &number, ext, limit))
}

// Returns: ``stem``, ``number`` and ``ext`` as one name of at most ``limit`` characters, or as long as ``number``.
fn within(mut stem: Text, number: &Text, mut ext: Text, limit: usize) -> Text {
    let long = |of: &Text| chars::len(of.as_ref());
    if long(number) + long(&ext) >= limit {
        // (An extension too long to fit must still leave a name of its own to each copy.)
        stem = joined(&[&stem, &ext]);
        ext = Text::default();
    }
    let room = limit.saturating_sub(long(number) + long(&ext));
    let stem = Text::part(chars::cut(stem.as_ref(), room)).trimmed_end();
    joined(&[&stem, number, &ext])
}

// Returns: ``name`` without the copy number at its end.
pub fn unnumbered(name: &Text) -> PyResult<Text> {
    with_number(name, "")
}

#[pymodule(name = "same_name")]
pub mod part {
    use super::*;

    #[pyfunction]
    #[pyo3(name = "split")]
    fn parts(name: Text) -> PyResult<(Text, Text)> {
        split(&name)
    }

    #[pyfunction]
    fn unnumbered(name: Text) -> PyResult<Text> {
        super::unnumbered(&name)
    }

    #[pyfunction]
    fn fit(name: Text, limit: Option<usize>) -> PyResult<Text> {
        fitted(name, limit)
    }

    #[pyfunction]
    fn numbered(name: Text, n: u64) -> PyResult<Text> {
        with(&name, n)
    }

    // Returns: ``name`` where no name in ``taken`` is the same, else the first "name (n).ext" that is free.
    #[pyfunction]
    fn free_name(
        py: Python<'_>,
        name: Text,
        taken: Bound<'_, PyAny>,
        limit: Option<usize>,
    ) -> PyResult<Text> {
        let mut have = HashSet::new();
        for one in taken.try_iter()? {
            have.insert(data::string(&one?)?.lower(py)?);
        }
        let name = fitted(name, limit)?;
        let (stem, ext) = split(&name)?;
        let (stem, mut free, mut n) = (cut(&stem).0, name, 0u64);
        while have.contains(&free.lower(py)?) {
            n += 1;
            let number: Text = format!(" ({n})").into();
            free = joined(&[&stem, &number, &ext]);
            if let Some(limit) = limit.filter(|limit| chars::len(free.as_ref()) > *limit) {
                // (Cut with its number kept, whatever the name has in it: each one tried is another.)
                free = within(stem.clone(), &number, ext.clone(), limit);
            }
        }
        Ok(free)
    }
}

#[cfg(test)]
mod tests {
    use super::*;

    #[test]
    fn a_name_is_cut_at_its_extension_and_its_number() {
        let all = [
            ("data.TAR.gz", "data", ".TAR.gz"),
            (".tar.gz", ".tar", ".gz"),
            (".env", ".env", ""),
            ("README", "README", ""),
            ("a/b.c/", "b", ".c"),
            ("x.", "x", "."),
        ];
        for (name, stem, ext) in all {
            assert_eq!(
                split(&name.into()).unwrap(),
                (stem.into(), ext.into()),
                "{name}"
            );
        }
        for (stem, name, number) in [
            ("a (2)", "a", " (2)"),
            ("a  (2)", "a  (2)", ""),
            ("(2)", "(2)", ""),
        ] {
            assert_eq!(cut(&stem.into()), (name.into(), number.into()), "{stem}");
        }
    }
}
