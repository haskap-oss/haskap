// harness/platform/shared/native/src/host/deliverables.rs
// Purpose: A git patch by file, as the pages show a change; and the files a step has written so far, from the run's record.
// Used by: lib.rs (harness/host/deliverables.py).

use std::path::Path;

use indexmap::IndexMap;
use pyo3::prelude::*;
use pyo3::types::{PyDict, PyInt, PyList};

use crate::chars::{self, cut, strip};
use crate::files::MAX_ARTIFACT;
use crate::py::Text;
use crate::record::{jsonl, rows};
use crate::val::{Val, word};

#[derive(Clone, Copy, PartialEq)]
enum Kind {
    Added,
    Removed,
    Same,
    Note,
}

// A line shown: what it is, its number before and after (none for one that has none), its text.
struct Line<'a>(Kind, Option<i128>, Option<i128>, &'a [u8]);

struct Hunk<'a> {
    header: &'a [u8],
    lines: Vec<Line<'a>>,
}

// A file of a patch. ``left_out``: how many of its lines are past the most shown.
struct Changed<'a> {
    path: &'a [u8],
    old_path: &'a [u8],
    status: &'static str,
    binary: bool,
    added: usize,
    removed: usize,
    left_out: usize,
    hunks: Vec<Hunk<'a>>,
}

// Returns: The path a patch names as ``text``, without the ``prefix`` git gives it.
fn path_of<'a>(text: &'a [u8], prefix: &str) -> &'a [u8] {
    let mut text = strip(text);
    if text.starts_with(b"\"") && text.ends_with(b"\"") {
        text = text.get(1..text.len() - 1).unwrap_or_default();
    }
    text.strip_prefix(prefix.as_bytes()).unwrap_or(text)
}

// Returns: The line number ``text`` ("-12,3", "+12") begins with; None for none.
fn number(text: &[u8], sign: u8) -> PyResult<Option<i128>> {
    let start = text.iter().position(|b| *b != sign).unwrap_or(text.len());
    let digits = text[start..]
        .split(|b| *b == b',')
        .next()
        .unwrap_or_default();
    if (1..=30).contains(&digits.len()) && digits.iter().all(u8::is_ascii_digit) {
        return Ok(std::str::from_utf8(digits)
            .ok()
            .and_then(|d| d.parse().ok()));
    }
    // (Whatever else int() takes: "1_000", the digits of another script.)
    Python::attach(
        |py| match py.get_type::<PyInt>().call1((Text::part(digits),)) {
            Ok(n) => Ok(n.extract().ok()),
            Err(e) if e.is_instance_of::<pyo3::exceptions::PyValueError>(py) => Ok(None),
            Err(e) => Err(e),
        },
    )
}

// Returns: Where the lines of the hunk that ``line`` begins start, before and after; (0, 0) when it does not say.
fn starts(line: &[u8]) -> PyResult<(i128, i128)> {
    let said = &line[2..];
    let said = &said[..chars::find(said, b"@@").unwrap_or(said.len())];
    let mut parts = chars::words(said);
    let (Some(old), Some(new)) = (parts.next(), parts.next()) else {
        return Ok((0, 0));
    };
    Ok(number(old, b'-')?.zip(number(new, b'+')?).unwrap_or((0, 0)))
}

// Returns: ``patch`` (a git unified diff) by file, at most ``files`` of them, each with at most ``shown`` lines.
fn parsed(patch: &[u8], files: usize, shown: usize) -> PyResult<Vec<Changed<'_>>> {
    let mut out: Vec<Changed> = Vec::new();
    let (mut old, mut new, mut have) = (0, 0, 0);
    for line in chars::lines(patch) {
        if let Some(rest) = line.strip_prefix(b"diff --git ") {
            if out.len() >= files {
                break;
            }
            let (a, b) = match chars::find(rest, b" b/") {
                Some(i) => (&rest[..i], &rest[i + 3..]),
                None => (rest, rest),
            };
            have = 0;
            out.push(Changed {
                path: b,
                old_path: path_of(a, "a/"),
                status: "changed",
                binary: false,
                added: 0,
                removed: 0,
                left_out: 0,
                hunks: Vec::new(),
            });
            continue;
        }
        let Some(file) = out.last_mut() else {
            continue;
        };
        let kind = match line.first() {
            Some(b' ') => Some(Kind::Same),
            Some(b'+') => Some(Kind::Added),
            Some(b'-') => Some(Kind::Removed),
            Some(b'\\') => Some(Kind::Note),
            _ => None,
        };
        let (Some(kind), Some(hunk)) = (kind, file.hunks.last_mut()) else {
            if line.starts_with(b"new file mode") {
                file.status = "added";
            } else if line.starts_with(b"deleted file mode") {
                file.status = "removed";
            } else if line.starts_with(b"Binary files ") || line.starts_with(b"GIT binary patch") {
                file.binary = true;
            } else if let Some(name) = line.strip_prefix(b"--- ") {
                if strip(name) != b"/dev/null" {
                    file.old_path = path_of(name, "a/");
                }
            } else if let Some(name) = line.strip_prefix(b"+++ ") {
                if strip(name) != b"/dev/null" {
                    file.path = path_of(name, "b/");
                }
            } else if line.starts_with(b"@@") {
                (old, new) = starts(line)?;
                file.hunks.push(Hunk {
                    header: cut(line, 300),
                    lines: Vec::new(),
                });
            }
            continue;
        };
        let text = &line[1..];
        let (was, is) = (kind != Kind::Added, kind != Kind::Removed);
        let numbered = kind != Kind::Note;
        file.added += usize::from(!was);
        file.removed += usize::from(!is);
        if have >= shown {
            file.left_out += 1;
        } else {
            have += 1;
            let of = |has: bool, n: i128| (has && numbered).then_some(n);
            let text = if numbered { text } else { strip(text) };
            hunk.lines.push(Line(kind, of(was, old), of(is, new), text));
        }
        if numbered {
            old += i128::from(was);
            new += i128::from(is);
        }
    }
    Ok(out)
}

// Returns: The files under outputs/ that the steps ``states`` have written from time ``since`` on and not removed again, by
//   the live signals of audit record ``path``: each with its size as it was said. None at all for a record that
//   is not sound.
fn written(
    py: Python<'_>,
    path: &Path,
    states: &[Text],
    since: &Text,
) -> PyResult<IndexMap<Text, Val>> {
    let mut out = IndexMap::new();
    let mut add = |state: &Text, ts: &Text, removed: bool, path: &Text, size: &Val| {
        if !states.contains(state) || ts.as_ref() < since.as_ref() {
            return;
        }
        if removed {
            out.shift_remove(path);
        } else if path.starts_with("outputs/") {
            out.insert(path.clone(), size.clone());
        }
    };
    let kept = rows::files(py, path, MAX_ARTIFACT, |f| {
        add(&f.state, &f.ts, f.removed, &f.path, &f.size);
    });
    if kept {
        return Ok(out);
    }
    let sound = jsonl::each(py, path, MAX_ARTIFACT, |row| {
        let is = |key: &str, text: &str| row.get(key).is_some_and(|v| v.is(text));
        if is("event", rows::SIGNAL) && is("signal", "file") {
            let Some(Val::Str(state)) = row.get("state") else {
                return Ok(());
            };
            let size = row.get("size").unwrap_or(&Val::None);
            let (ts, path) = (word(row.get("ts"))?, word(row.get("path"))?);
            add(state, &ts, is("change", "removed"), &path, size);
        }
        Ok(())
    });
    match sound {
        Ok(()) => Ok(out),
        Err(e)
            if e.is_instance_of::<pyo3::exceptions::PyOSError>(py)
                || e.is_instance_of::<pyo3::exceptions::PyValueError>(py) =>
        {
            Ok(IndexMap::new())
        }
        Err(e) => Err(e),
    }
}

#[pymodule(name = "deliverables")]
pub mod part {
    use super::*;
    use std::path::PathBuf;

    #[pyfunction]
    fn parse_patch<'py>(
        py: Python<'py>,
        patch: Text,
        files: usize,
        shown: usize,
    ) -> PyResult<Bound<'py, PyList>> {
        let read = py.detach(|| parsed(patch.as_ref(), files, shown))?;
        let out = PyList::empty(py);
        for f in read {
            let hunks = PyList::empty(py);
            for h in f.hunks {
                let lines = PyList::empty(py);
                for Line(kind, old, new, text) in h.lines {
                    let kind = match kind {
                        Kind::Added => pyo3::intern!(py, "add"),
                        Kind::Removed => pyo3::intern!(py, "del"),
                        Kind::Same => pyo3::intern!(py, "ctx"),
                        Kind::Note => pyo3::intern!(py, "note"),
                    };
                    let line = PyList::empty(py);
                    line.append(kind)?;
                    line.append(old)?;
                    line.append(new)?;
                    line.append(Text::part(text))?;
                    lines.append(line)?;
                }
                let one = PyDict::new(py);
                one.set_item("header", Text::part(h.header))?;
                one.set_item("lines", lines)?;
                hunks.append(one)?;
            }
            let one = PyDict::new(py);
            one.set_item("path", Text::part(f.path))?;
            one.set_item("old_path", Text::part(f.old_path))?;
            one.set_item("status", f.status)?;
            one.set_item("binary", f.binary)?;
            one.set_item("added", f.added)?;
            one.set_item("removed", f.removed)?;
            one.set_item("hunks", hunks)?;
            one.set_item("cut", f.left_out)?;
            out.append(one)?;
        }
        Ok(out)
    }

    #[pyfunction]
    fn written(
        py: Python<'_>,
        path: PathBuf,
        states: Vec<Text>,
        since: Text,
    ) -> PyResult<Vec<(Text, Val)>> {
        Ok(super::written(py, &path, &states, &since)?
            .into_iter()
            .collect())
    }
}
