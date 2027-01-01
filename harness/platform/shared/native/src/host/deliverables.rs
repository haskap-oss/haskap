// harness/platform/shared/native/src/host/deliverables.rs
// Purpose: A git patch by file, as the pages show a change; and the files a step has written so far, from the run's record.
// Used by: haskap_agents/actions.rs, lib.rs (harness/host/deliverables.py).

use std::borrow::Cow;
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
    path: Cow<'a, [u8]>,
    old_path: Cow<'a, [u8]>,
    status: &'static str,
    binary: bool,
    added: usize,
    removed: usize,
    left_out: usize,
    hunks: Vec<Hunk<'a>>,
}

// Returns: ``text``, the inside of a name git put in quotes, as the name is: git writes a quote, a backslash, a control
//   character and (as it is set) every byte that is no ASCII in another way there.
fn unquoted(text: &[u8]) -> Vec<u8> {
    let mut out = Vec::with_capacity(text.len());
    let mut at = 0;
    while let Some(&byte) = text.get(at) {
        at += 1;
        if byte != b'\\' {
            out.push(byte);
            continue;
        }
        let digits = text.get(at..at + 3).unwrap_or_default();
        if let [a @ b'0'..=b'3', b @ b'0'..=b'7', c @ b'0'..=b'7'] = digits {
            out.push((a - b'0') * 64 + (b - b'0') * 8 + (c - b'0'));
            at += 3;
            continue;
        }
        let Some(&named) = text.get(at) else {
            out.push(byte);
            break;
        };
        at += 1;
        out.push(match named {
            b'a' => 7,
            b'b' => 8,
            b't' => b'\t',
            b'n' => b'\n',
            b'v' => 11,
            b'f' => 12,
            b'r' => b'\r',
            other => other,
        });
    }
    out
}

// Returns: The path a patch names as ``text``, without the ``prefix`` git gives it.
pub fn path_of<'a>(text: &'a [u8], prefix: &str) -> Cow<'a, [u8]> {
    // (Git puts a tab behind a name with a space in it; a space at its end is the name's own.)
    let text = text.strip_suffix(b"\t").unwrap_or(text);
    let prefix = prefix.as_bytes();
    if text.len() > 1 && text.starts_with(b"\"") && text.ends_with(b"\"") {
        let within = &text[1..text.len() - 1];
        let name = unquoted(within);
        // (A name that is no text stays as git wrote it.)
        if std::str::from_utf8(&name).is_ok() {
            return Cow::Owned(name.strip_prefix(prefix).unwrap_or(&name).to_vec());
        }
        return Cow::Borrowed(within.strip_prefix(prefix).unwrap_or(within));
    }
    Cow::Borrowed(text.strip_prefix(prefix).unwrap_or(text))
}

// Returns: The two paths of a file's first line, ``rest`` of it after "diff --git ". (They are one path but for a file
//   that was renamed, so one half of the line each, whatever is in the path.)
pub fn both(rest: &[u8]) -> (Cow<'_, [u8]>, Cow<'_, [u8]>) {
    let half = rest.len() / 2;
    if rest.get(half) == Some(&b' ') {
        let (a, b) = (
            path_of(&rest[..half], "a/"),
            path_of(&rest[half + 1..], "b/"),
        );
        if a == b {
            return (a, b);
        }
    }
    match chars::find(rest, b" b/") {
        Some(i) => (path_of(&rest[..i], "a/"), Cow::Borrowed(&rest[i + 3..])),
        None => (path_of(rest, "a/"), Cow::Borrowed(rest)),
    }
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

// Returns: Line ``text`` of a file with each character nobody sees (chars::unseen) written out ("<U+000D>").
fn seen(text: &[u8]) -> Cow<'_, [u8]> {
    let (mut out, mut from, mut at) = (Vec::new(), 0, 0);
    while at < text.len() {
        let Some((long, which)) = chars::unseen(text, at) else {
            at += 1;
            continue;
        };
        out.extend_from_slice(&text[from..at]);
        out.extend_from_slice(format!("<U+{which:04X}>").as_bytes());
        at += long;
        from = at;
    }
    if from == 0 {
        return Cow::Borrowed(text);
    }
    out.extend_from_slice(&text[from..]);
    Cow::Owned(out)
}

// Returns: ``patch`` (a git unified diff) by file, at most ``files`` of them, each with at most ``shown`` lines.
fn parsed(patch: &[u8], files: usize, shown: usize) -> PyResult<Vec<Changed<'_>>> {
    let mut out: Vec<Changed> = Vec::new();
    let (mut old, mut new, mut have) = (0, 0, 0);
    // (A line ends as git ends one, and at nothing else: what an agent wrote could go on after a lone carriage return as
    // a patch does, and all below it would pass for another file's.)
    let ends = patch.len() - usize::from(patch.ends_with(b"\n"));
    for line in patch[..ends].split(|b| *b == b'\n') {
        let line = line.strip_suffix(b"\r").unwrap_or(line);
        if let Some(rest) = line.strip_prefix(b"diff --git ") {
            if out.len() >= files {
                break;
            }
            let (old_path, path) = both(rest);
            have = 0;
            out.push(Changed {
                path,
                old_path,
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

// Returns: ``text`` with each such character written out but the end of a line, as git or as Windows ends one.
fn visible(text: &[u8]) -> Vec<u8> {
    let mut out = Vec::with_capacity(text.len());
    for (n, line) in text.split(|b| *b == b'\n').enumerate() {
        if n > 0 {
            out.push(b'\n');
        }
        let (line, end) = line.split_at(line.len() - usize::from(line.ends_with(b"\r")));
        out.extend_from_slice(&seen(line));
        out.extend_from_slice(end);
    }
    out
}

// Returns: Patch ``patch`` by file as harness/host/deliverables.py parse_patch says, at most ``files`` of them with at most
//   ``shown`` lines each.
pub fn read<'py>(
    py: Python<'py>,
    patch: &[u8],
    files: usize,
    shown: usize,
) -> PyResult<Bound<'py, PyList>> {
    let read = py.detach(|| parsed(patch, files, shown))?;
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
                line.append(Text::part(&seen(text)))?;
                lines.append(line)?;
            }
            let one = PyDict::new(py);
            one.set_item("header", Text::part(h.header))?;
            one.set_item("lines", lines)?;
            hunks.append(one)?;
        }
        let one = PyDict::new(py);
        one.set_item("path", Text::part(&f.path))?;
        one.set_item("old_path", Text::part(&f.old_path))?;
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
        read(py, patch.as_ref(), files, shown)
    }

    #[pyfunction]
    fn visible(py: Python<'_>, text: Text) -> Text {
        Text::part(&py.detach(|| super::visible(text.as_ref())))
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

#[cfg(test)]
mod tests {
    use super::*;

    #[test]
    fn a_name_is_read_as_git_writes_it() {
        let of = |line: &'static str| {
            let (a, b) = both(line.as_bytes());
            let text = |t: Cow<[u8]>| String::from_utf8(t.into_owned()).unwrap();
            (text(a), text(b))
        };
        let same = |t: &str| (t.to_string(), t.to_string());
        assert_eq!(of("a/x.py b/x.py"), same("x.py"));
        assert_eq!(of("a/an b/in it b/an b/in it"), same("an b/in it"));
        assert_eq!(of("a/x  b/x "), same("x "));
        assert_eq!(path_of(b"b/x \t", "b/").as_ref(), b"x ");
        assert_eq!(of("\"a/\\303\\251\" \"b/\\303\\251\""), same("é"));
        assert_eq!(of("\"a/q\\\"\\\\\\t\" \"b/q\\\"\\\\\\t\""), same("q\"\\\t"));
        assert_eq!(of("a/one b/two"), ("one".into(), "two".into()));
        // (No text: left as git wrote it. And what is cut off in the middle.)
        assert_eq!(of("\"a/\\377\" \"b/\\377\""), same("\\377"));
        assert_eq!(unquoted(b"x\\"), b"x\\");
        assert_eq!(unquoted(b"x\\30"), b"x30");
        for line in ["", " ", "\"", "\" \"", "a/ b/"] {
            both(line.as_bytes());
        }
    }

    #[test]
    fn what_nobody_sees_is_written_out() {
        let of = |t: &str| String::from_utf8(seen(t.as_bytes()).into_owned()).unwrap();
        assert_eq!(of("a\tb é 👩\u{200d}🚀"), "a\tb é 👩\u{200d}🚀");
        assert_eq!(
            of("a\rb\u{85}\u{2028}c\u{202e}"),
            "a<U+000D>b<U+0085><U+2028>c<U+202E>"
        );
        assert_eq!(of("\u{feff}\u{2066}\u{200b}"), "<U+FEFF><U+2066><U+200B>");
        assert_eq!(
            of("a\u{ad}\u{3164}\u{e0041}\u{61c}x\u{fe0f}\0"),
            "a<U+00AD><U+3164><U+E0041><U+061C>x<U+FE0F><U+0000>"
        );
        // (An emoji's own is left; a second one after it, or a digit's that makes no key of it, is not.)
        assert_eq!(
            of("❤\u{fe0f} 1\u{fe0f}\u{20e3}"),
            "❤\u{fe0f} 1\u{fe0f}\u{20e3}"
        );
        assert_eq!(
            of("❤\u{fe0f}\u{fe0f}1\u{fe0f}"),
            "❤\u{fe0f}<U+FE0F>1<U+FE0F>"
        );
        assert_eq!(of("می\u{200c}خ id\u{200d}x"), "می\u{200c}خ id<U+200D>x");
        assert_eq!(visible(b"+a\rb\r\n+c\n"), b"+a<U+000D>b\r\n+c\n");
        assert_eq!(visible(b""), b"");
    }
}
