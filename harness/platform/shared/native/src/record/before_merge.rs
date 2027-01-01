// harness/platform/shared/native/src/record/before_merge.rs
// Purpose: Which saved workflow each repository's changes go through before they are merged, as its file holds them, and
//   what a new choice makes of it. Nothing here reads or writes the file.
// Used by: lib.rs (harness/record/before_merge.py, whose header says what a choice is).

use pyo3::prelude::*;

use crate::chars;
use crate::providers::kept::{of, put};
use crate::py::{Text, error_of};
use crate::record::filled;
use crate::val::{Dict, Val, get, held, loaded, text_of, word};

// The longest value an input is given, in characters.
const VALUE_MAX: usize = 500;

fn refused(why: &str) -> PyErr {
    error_of("harness.record.before_merge", "BeforeMergeError", why)
}

// Returns: Every repository's choice by its key, as ``data`` (the file's bytes) has them.
fn repos(data: Option<&[u8]>) -> PyResult<Dict> {
    let read = match data.map(std::str::from_utf8) {
        Some(Ok(text)) => loaded(text.as_bytes())?,
        _ => None,
    };
    let Some(Val::Dict(mut all)) = read.and_then(|doc| doc.get("repos").cloned()) else {
        return Ok(Dict::new());
    };
    all.retain(|_, r| r.get("workflow").is_some_and(Val::truthy));
    Ok(all)
}

// Returns: The file's whole text with ``repos``, to be written.
fn doc(repos: Dict) -> Val {
    Val::Dict(of([("version", Val::Int(1)), ("repos", Val::Dict(repos))]))
}

// Returns: Whether ``full`` is a GitHub repository's "owner/name".
fn is_repo(full: &Text) -> bool {
    let is_name = |part: &[u8]| {
        let allowed = |b: &u8| b.is_ascii_alphanumeric() || b"_.-".contains(b);
        !part.is_empty() && part.iter().all(allowed)
    };
    full.halves()
        .is_some_and(|(owner, name)| is_name(owner.as_ref()) && is_name(name.as_ref()))
}

// Returns: ``value`` as one line, no longer than an input's value may be.
fn line(value: &Val) -> PyResult<Text> {
    let text = word(Some(value))?.squeezed();
    Ok(Text::part(chars::cut(text.as_ref(), VALUE_MAX)))
}

#[pymodule(name = "before_merge")]
pub mod part {
    use super::*;

    // Returns: Every choice, by repository name.
    #[pyfunction]
    fn every(py: Python<'_>, data: Option<&[u8]>) -> PyResult<Vec<Val>> {
        let mut all = vec![];
        for (_, row) in repos(data)? {
            all.push((word(row.get("repo"))?.lower(py)?, row));
        }
        all.sort_by(|a, b| a.0.cmp(&b.0));
        Ok(all.into_iter().map(|(_, row)| row).collect())
    }

    // Returns: The choice for repository ``full``, or None.
    #[pyfunction]
    #[pyo3(name = "of")]
    fn one(py: Python<'_>, data: Option<&[u8]>, full: Text) -> PyResult<Option<Val>> {
        Ok(repos(data)?.swap_remove(&full.lower(py)?))
    }

    #[pyfunction]
    #[pyo3(name = "filled")]
    fn filled_of(py: Python<'_>, rec: Val, given: Option<Val>) -> PyResult<(Vec<Val>, Vec<Text>)> {
        Ok(filled::of(py, &rec, given.as_ref(), line)?.both())
    }

    // Has saved workflow ``rec`` (None: there is no such) run before the changes of repository ``full`` are merged.
    // Returns: (the choice as kept, the file as it is to be written).  Errors: BeforeMergeError.
    #[pyfunction]
    #[expect(clippy::too_many_arguments, reason = "what a choice is made of")]
    fn choose(
        py: Python<'_>,
        data: Option<&[u8]>,
        full: Text,
        rec: Option<Val>,
        inputs: Option<Val>,
        path: Text,
        pushes: bool,
        protected: Option<Val>,
        now: f64,
    ) -> PyResult<(Val, Val)> {
        if !is_repo(&full) {
            return Err(refused("choose a GitHub repository (owner/name)"));
        }
        let Some(rec) = rec else {
            return Err(refused("there is no such saved workflow"));
        };
        let found = filled::of(py, &rec, inputs.as_ref(), line)?;
        if let Some(why) = found.asks() {
            return Err(refused(&why.seen()));
        }
        let (mut all, key) = (repos(data)?, full.lower(py)?);
        let old = all.get(&key);
        let had = |name: &str| {
            old.and_then(|r| r.get(name))
                .filter(|v| !matches!(v, Val::None))
        };
        let path = match path.is_empty() {
            true => word(had("path"))?,
            false => path,
        };
        let protected = protected.or_else(|| had("protected").cloned());
        let id = get(held(&rec)?, "id").map_or(Ok(Text::default()), text_of)?;
        let mut row = of([
            ("repo", Val::Str(full)),
            ("workflow", Val::Str(id)),
            ("inputs", found.by_name()),
            ("path", Val::Str(path)),
            ("pushes", Val::Bool(pushes)),
        ]);
        if let Some(protected) = protected {
            put(&mut row, "protected", protected);
        }
        put(&mut row, "at", Val::Float(now));
        let row = Val::Dict(row);
        all.insert(key, row.clone());
        Ok((row, doc(all)))
    }

    // Returns: The file without a choice for repository ``full``, as it is to be written; None when there was none.
    #[pyfunction]
    fn clear(py: Python<'_>, data: Option<&[u8]>, full: Text) -> PyResult<Option<Val>> {
        let mut all = repos(data)?;
        let had = all.shift_remove(&full.lower(py)?);
        Ok(had.map(|_| doc(all)))
    }
}

#[cfg(test)]
mod tests {
    use super::*;

    #[test]
    fn a_repository_is_an_owner_and_a_name() {
        for yes in ["a/b", "A-1/b.c_d", "-/-"] {
            assert!(is_repo(&yes.into()), "{yes}");
        }
        for no in ["", "a", "a/", "/b", "a/b/c", "a b/c", "a/b\n", "\u{e9}/b"] {
            assert!(!is_repo(&no.into()), "{no}");
        }
    }
}
