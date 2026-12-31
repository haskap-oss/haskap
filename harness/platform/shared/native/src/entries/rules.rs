// harness/platform/shared/native/src/entries/rules.rs
// Purpose: What the checks of a manifest are made of: a name of plain characters, a path that stays in its
//   folder, a name given twice, the form of a version or an image, and a text or a list written into a refusal as Python's repr() writes it.
// Used by: entries/manifest_checks.rs, entries/entry_graph.rs, entries/injection.rs, entries/signal_rules.rs.

use std::collections::HashSet;
use std::hash::Hash;

use pyo3::exceptions::PyIndexError;
use pyo3::prelude::*;
use pyo3::types::PyString;

use crate::bad;
use crate::model::{Bad, Sound};

// Returns: Whether ``b`` is one of ``class``, written as a pattern's brackets have it ("a-z0-9_-").
fn is_of(class: &[u8], b: u8) -> bool {
    let mut i = 0;
    while i < class.len() {
        if i + 2 < class.len() && class[i + 1] == b'-' {
            if (class[i]..=class[i + 2]).contains(&b) {
                return true;
            }
            i += 3;
        } else {
            if class[i] == b {
                return true;
            }
            i += 1;
        }
    }
    false
}

// Returns: Whether ``name`` starts with one of ``first`` and goes on with ``rest``, ``most`` characters at most.
pub fn named(name: &str, first: &str, rest: &str, most: usize) -> bool {
    let b = name.as_bytes();
    !b.is_empty()
        && b.len() <= most
        && is_of(first.as_bytes(), b[0])
        && b[1..].iter().all(|b| is_of(rest.as_bytes(), *b))
}

// Returns: ``text`` as a pattern that ends in "$" sees it: without one line end at its end.
pub fn line(text: &str) -> &str {
    text.strip_suffix('\n').unwrap_or(text)
}

// Returns: Whether ``text`` is ``n`` lower-case hex digits.
pub fn hex(text: &str, n: usize) -> bool {
    text.len() == n && named(text, "0-9a-f", "0-9a-f", n)
}

// Returns: Whether ``name`` is a variable's name (A-Z, digits and _).
pub fn is_variable(name: &str) -> bool {
    named(name, "A-Z", "A-Z0-9_", 64)
}

// A form a text has whole: Python's pattern for it, and the same for a text of plain ASCII.
pub struct Form(&'static str, fn(&str) -> bool);

const WORD: &str = "A-Za-z0-9_.-";

fn digits(text: &str, least: usize, most: usize) -> bool {
    text.len() >= least && named(text, "0-9", "0-9", most)
}

fn some(text: &str, class: &str) -> bool {
    named(text, class, class, usize::MAX)
}

fn is_hub(text: &str) -> bool {
    text.split_once('/').is_some_and(|(org, rest)| {
        let (repo, commit) = rest.split_once('@').unwrap_or_default();
        named(org, "A-Za-z0-9", WORD, usize::MAX) && some(repo, WORD) && hex(commit, 40)
    })
}

fn is_hub_file(text: &str) -> bool {
    let mut parts = text.splitn(8, '/');
    let mut next = || parts.next().unwrap_or_default();
    let host = next() == "https:" && next().is_empty() && next() == "huggingface.co";
    let repo = some(next(), WORD) && some(next(), WORD) && next() == "resolve" && hex(next(), 40);
    let file = next();
    host && repo && !file.is_empty() && !file.contains(crate::py::is_space)
}

// Whether ``text`` is a registry's name, with a port or without, then a path of names that hold one or two
// of . _ - between their letters.
fn is_image(text: &str) -> bool {
    let Some((registry, path)) = text.split_once('/') else {
        return false;
    };
    let (host, port) = registry.split_once(':').unwrap_or((registry, "1"));
    let own = |c: &str| {
        let runs = c.split(['.', '_', '-']);
        let mut ends = !c.starts_with(['.', '_', '-']) && !c.ends_with(['.', '_', '-']);
        let mut empty = false;
        for run in runs {
            // (An empty run is between two separators; two of them, between three.)
            ends &= !(run.is_empty() && empty);
            empty = run.is_empty();
            ends &= empty || some(run, "a-z0-9");
        }
        ends && !c.is_empty()
    };
    named(host, "a-z0-9", "a-z0-9.-", usize::MAX)
        && !host.ends_with(['.', '-'])
        && digits(port, 1, 5)
        && path.split('/').all(own)
}

pub const SHARED_LIBRARY: Form = Form("[A-Za-z0-9_./+-]+", |t| some(t, "A-Za-z0-9_./+-"));
pub const HUB: Form = Form(r"[A-Za-z0-9][\w.-]*/[\w.-]+@[0-9a-f]{40}", is_hub);
pub const HUB_REF: Form = Form(r"[A-Za-z0-9][\w.-]{0,99}", |t| {
    named(t, "A-Za-z0-9", WORD, 100)
});
pub const HUB_FILE: Form = Form(
    r"https://huggingface\.co/[\w.-]+/[\w.-]+/resolve/[0-9a-f]{40}/\S+",
    is_hub_file,
);
pub const IMAGE: Form = Form(
    r"([a-z0-9]([a-z0-9.-]*[a-z0-9])?(:[0-9]{1,5})?)/([a-z0-9]+([._-]{1,2}[a-z0-9]+)*(/[a-z0-9]+([._-]{1,2}[a-z0-9]+)*)*)",
    is_image,
);
pub const CUDA: Form = Form(r"[0-9]+\.[0-9]+", |t| {
    let most = usize::MAX;
    t.split_once('.')
        .is_some_and(|(a, b)| digits(a, 1, most) && digits(b, 1, most))
});
pub const PYTHON: Form = Form(r"3\.\d{1,2}", |t| {
    t.strip_prefix("3.")
        .is_some_and(|minor| digits(minor, 1, 2))
});
pub const DAY: Form = Form(r"\d{4}-\d{2}-\d{2}", |t| {
    let parts: Vec<&str> = t.split('-').collect();
    matches!(parts[..], [y, m, d] if digits(y, 4, 4) && digits(m, 2, 2) && digits(d, 2, 2))
});

impl Form {
    // Returns: Whether all of ``text`` has this form. (What Python's own patterns see otherwise, a text that is
    //   not plain ASCII, is asked of Python.)
    pub fn is(&self, text: &str) -> PyResult<bool> {
        if text
            .bytes()
            .all(|b| b.is_ascii() && !(0x1c..0x20).contains(&b))
        {
            return Ok(self.1(text));
        }
        self.in_python(text)
    }

    fn in_python(&self, text: &str) -> PyResult<bool> {
        Python::attach(|py| {
            let re = py.import("re")?;
            let found = re.call_method1("fullmatch", (self.0, text))?;
            Ok(!found.is_none())
        })
    }
}

// Returns: ``text`` as Python's repr() writes it.
pub fn repr(text: &str) -> String {
    if !text.bytes().all(|b| (b' '..0x7f).contains(&b)) {
        let own =
            Python::attach(|py| -> PyResult<String> { PyString::new(py, text).repr()?.extract() });
        return own.unwrap_or_else(|_| format!("{text:?}"));
    }
    let quote = if text.contains('\'') && !text.contains('"') {
        '"'
    } else {
        '\''
    };
    let mut out = String::with_capacity(text.len() + 2);
    out.push(quote);
    for c in text.chars() {
        if c == quote || c == '\\' {
            out.push('\\');
        }
        out.push(c);
    }
    out.push(quote);
    out
}

// Returns: ``all`` as Python writes a list of texts.
pub fn list<T: AsRef<str>>(all: impl IntoIterator<Item = T>) -> String {
    let said: Vec<String> = all.into_iter().map(|x| repr(x.as_ref())).collect();
    format!("[{}]", said.join(", "))
}

// Returns: ``all`` in order, each once.
pub fn sorted<'a>(all: impl IntoIterator<Item = &'a str>) -> Vec<&'a str> {
    let mut all: Vec<&str> = all.into_iter().collect();
    all.sort_unstable();
    all.dedup();
    all
}

// Returns: Whether one of ``all`` is there twice.
pub fn twice<T: Eq + Hash>(all: impl IntoIterator<Item = T>) -> bool {
    let mut seen = HashSet::new();
    all.into_iter().any(|x| !seen.insert(x))
}

// Returns: Whether ``text`` has something besides spaces.
pub fn says(text: &str) -> bool {
    !text.trim_matches(crate::py::is_space).is_empty()
}

fn is_slash(c: char) -> bool {
    c == '/' || (cfg!(windows) && c == '\\')
}

// Returns: The parts of path ``v``, read as the / path it is.
pub fn parts(v: &str) -> impl Iterator<Item = &str> {
    v.split('/').filter(|p| !p.is_empty() && *p != ".")
}

// Returns: The parts of path ``v``, read as this computer reads a path.
pub fn own_parts(v: &str) -> impl Iterator<Item = &str> {
    v.split(is_slash).filter(|p| !p.is_empty() && *p != ".")
}

// Returns: The last part of path ``v`` ("" for none).
pub fn name(v: &str) -> &str {
    own_parts(v).last().unwrap_or("")
}

// Returns: Whether path ``v`` is in folder ``folder`` (below it, never the folder itself).
pub fn is_below(v: &str, folder: &str) -> bool {
    let same = |a: &str, b: &str| a == b || (cfg!(windows) && a.to_lowercase() == b.to_lowercase());
    let mut left = own_parts(v);
    own_parts(folder).all(|p| left.next().is_some_and(|q| same(p, q))) && left.next().is_some()
}

// Returns: Whether manifest path ``v`` (written with /) is absolute or climbs out with "..": read as the / path
//   it is, and as this computer reads a path too (on Windows a drive, or a "\\" separator).
pub fn escapes(v: &str) -> bool {
    let drive = v.chars().nth(1) == Some(':') || v.starts_with("\\\\") || v.starts_with("\\/");
    v.starts_with('/') || own_parts(v).any(|p| p == "..") || (cfg!(windows) && drive)
}

// Returns: The first part of path ``v``. Errors: Python's own (an IndexError) for one that has none ("."), as
//   these checks always met it.
pub fn first(v: &str) -> Result<&str, Bad> {
    let none = || Bad::Raised(PyIndexError::new_err("tuple index out of range"));
    parts(v).next().ok_or_else(none)
}

// Checks that ``v`` is a relative path that stays inside the folder it is relative to (no "..", not absolute,
//   nothing of Haskap's own marker files).
pub fn inside(v: &str, what: &str) -> Sound {
    if v.is_empty() || escapes(v) || first(v)?.starts_with(".haskap") {
        bad!(
            "{what} must be a relative path inside the installation: {}",
            repr(v)
        );
    }
    Ok(())
}

// Returns: ``posixpath.normpath(v)``.
pub fn normal(v: &str) -> String {
    if v.is_empty() {
        return ".".into();
    }
    let root = if v.starts_with("//") && !v.starts_with("///") {
        "//"
    } else if v.starts_with('/') {
        "/"
    } else {
        ""
    };
    let mut out: Vec<&str> = Vec::new();
    for p in parts(v) {
        if p != ".." || (root.is_empty() && out.is_empty()) || out.last() == Some(&"..") {
            out.push(p);
        } else {
            out.pop();
        }
    }
    let made = format!("{root}{}", out.join("/"));
    if made.is_empty() { ".".into() } else { made }
}

#[cfg(test)]
mod tests {
    use super::*;

    // Each form is what Python's pattern for it says, on texts made of the pieces such texts are made of.
    #[test]
    fn a_form_is_what_python_says() {
        let commit = "0123456789abcdef0123456789abcdef01234567";
        let file = format!("https://huggingface.co/a/b.c/resolve/{commit}/x/y z");
        let hub = format!("org/repo@{commit}");
        let pieces = [
            commit,
            &commit[1..],
            &file,
            &file[..file.len() - 2],
            &hub,
            "https:",
            "/",
            "/",
            "huggingface.co",
            "resolve",
            "@",
            ":",
            "80",
            "123456",
            "docker.io",
            "library",
            "a",
            "B",
            "3",
            ".",
            ".",
            "-",
            "-",
            "_",
            "12",
            "2024-01-02",
            "3.12",
            " ",
            "\n",
            "+",
            "",
        ];
        let forms = [
            SHARED_LIBRARY,
            HUB,
            HUB_REF,
            HUB_FILE,
            IMAGE,
            CUDA,
            PYTHON,
            DAY,
        ];
        let mut seed = 7_u32;
        let mut pick = |n: usize| {
            seed = seed.wrapping_mul(1_664_525).wrapping_add(1_013_904_223);
            (seed >> 8) as usize % n
        };
        Python::initialize();
        for _ in 0..4000 {
            let text: String = (0..1 + pick(6))
                .map(|_| pieces[pick(pieces.len())])
                .collect();
            for form in &forms {
                assert_eq!(
                    form.is(&text).unwrap(),
                    form.in_python(&text).unwrap(),
                    "{} {text:?}",
                    form.0
                );
            }
        }
    }
}
