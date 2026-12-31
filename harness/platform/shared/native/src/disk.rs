// harness/platform/shared/native/src/disk.rs
// Purpose: Files and their names as Python's os, pathlib and fnmatch treat them, for the parts that read, write or judge
//   files themselves: the parts of a path, a normal path, where one really leads, a name pattern, and Python's own
//   OSError for what the system refused.
// Used by: entries/archive.rs, entries/unpack.rs and the other parts of entries/ that work on files.

// (Windows makes no link, so what follows them is not used there.)
#![cfg_attr(not(unix), allow(dead_code))]

use std::io;
use std::path::{Path, PathBuf};

use pyo3::exceptions::{PyEOFError, PyOSError};
use pyo3::prelude::*;

// Returns: The bytes of ``name``.
pub fn bytes_of(name: &std::ffi::OsStr) -> Vec<u8> {
    name.as_encoded_bytes().to_vec()
}

// The bytes of a name as the system has them (on Windows its UTF-8, half of a pair as the half it is).
pub type Name = [u8];

// Returns: The path named by the bytes ``name``.
pub fn path_of(name: &Name) -> PathBuf {
    #[cfg(unix)]
    {
        use std::os::unix::ffi::OsStrExt;
        std::ffi::OsStr::from_bytes(name).into()
    }
    #[cfg(not(unix))]
    {
        // (A byte that is no text is the half of a pair Python has for it.)
        let mut units: Vec<u16> = Vec::new();
        for chunk in name.utf8_chunks() {
            units.extend(chunk.valid().encode_utf16());
            units.extend(chunk.invalid().iter().map(|b| 0xDC00 + u16::from(*b)));
        }
        use std::os::windows::ffi::OsStringExt;
        std::ffi::OsString::from_wide(&units).into()
    }
}

// Returns: ``name`` as Python's text (what is no UTF-8 as os.fsdecode has it).
pub fn python_name<'py>(py: Python<'py>, name: &Name) -> PyResult<Bound<'py, PyAny>> {
    if let Ok(sound) = std::str::from_utf8(name) {
        return Ok(sound.into_pyobject(py)?.into_any());
    }
    pyo3::types::PyBytes::new(py, name).call_method1("decode", ("utf-8", "surrogateescape"))
}

// Returns: ``repr()`` of ``name`` as Python has it.
pub fn repr(name: &Name) -> String {
    Python::attach(|py| -> PyResult<String> {
        crate::py::str_of(python_name(py, name)?.repr()?.as_any())
    })
    .unwrap_or_default()
}

// Returns: Python's OSError for ``error`` at ``path``, as its own calls raise it.
pub fn refused_at(error: &io::Error, path: &Path) -> PyErr {
    refused_between(error, path, None)
}

// Returns: As refused_at, for a call with two paths (a link, a rename).
pub fn refused_between(error: &io::Error, path: &Path, to: Option<&Path>) -> PyErr {
    let Some(code) = error.raw_os_error() else {
        return match error.kind() {
            io::ErrorKind::UnexpectedEof => PyEOFError::new_err(error.to_string()),
            _ => PyOSError::new_err(error.to_string()),
        };
    };
    Python::attach(|py| {
        // (On Windows Python's own number for it, and its own words.)
        #[cfg(windows)]
        let made = py
            .import("ctypes")
            .and_then(|c| c.call_method1("WinError", (code,)))
            .map(|e| PyErr::from_value(e));
        #[cfg(not(windows))]
        let made = py
            .import("os")
            .and_then(|os| os.call_method1("strerror", (code,)))
            .map(|said| match to {
                None => PyOSError::new_err((code, said.unbind(), path.as_os_str().to_owned())),
                Some(to) => PyOSError::new_err((
                    code,
                    said.unbind(),
                    path.as_os_str().to_owned(),
                    py.None(),
                    to.as_os_str().to_owned(),
                )),
            });
        let _ = to;
        let _ = path;
        made.unwrap_or_else(|e| e)
    })
}

// Returns: The parts of ``name`` as PurePosixPath has them: its root first when it has one, "." and doubled slashes gone.
pub fn parts(name: &Name) -> Vec<&Name> {
    let slashes = name.iter().take_while(|b| **b == b'/').count();
    let root: Option<&Name> = match slashes {
        0 => None,
        2 => Some(b"//"),
        _ => Some(b"/"),
    };
    let named = name.split(|b| *b == b'/');
    root.into_iter()
        .chain(named.filter(|p| !p.is_empty() && *p != b"."))
        .collect()
}

// Returns: ``parts`` with slashes between them.
pub fn joined(parts: &[&Name]) -> Vec<u8> {
    parts.join(&b'/')
}

// Returns: ``os.path.normpath(name)`` as Linux and macOS have it.
pub fn normal(name: &Name) -> Vec<u8> {
    let slashes = name.iter().take_while(|b| **b == b'/').count();
    let root: &Name = match slashes {
        0 => b"",
        2 => b"//",
        _ => b"/",
    };
    let mut kept: Vec<&Name> = Vec::new();
    for part in name.split(|b| *b == b'/') {
        if part.is_empty() || part == b"." {
            continue;
        }
        let up = part == b"..";
        if !up || (root.is_empty() && kept.is_empty()) || kept.last().is_some_and(|k| *k == b"..") {
            kept.push(part);
        } else {
            kept.pop();
        }
    }
    let mut out = root.to_vec();
    out.extend(joined(&kept));
    if out.is_empty() { b".".to_vec() } else { out }
}

// Returns: ``path`` with every link in it followed, whatever of it exists (os.path.realpath).
pub fn real(path: &Path) -> io::Result<PathBuf> {
    #[cfg(unix)]
    {
        crate::paths::followed(&std::path::absolute(path)?)
    }
    #[cfg(not(unix))]
    {
        Python::attach(|py| -> PyResult<std::ffi::OsString> {
            py.import("os.path")?
                .call_method1("realpath", (path.as_os_str(),))?
                .extract()
        })
        .map(PathBuf::from)
        .map_err(|e| io::Error::other(e.to_string()))
    }
}

// Returns: ``name`` below real folder ``at`` with every link in it followed, as os.path.realpath gives it when only what
//   does not exist is let pass (strict=os.path.ALLOW_MISSING).
// Errors: OSError for what cannot be looked at, and for a link that leads round to itself.
#[cfg(unix)]
pub fn real_below(at: &Path, name: &Name) -> PyResult<PathBuf> {
    use std::collections::HashMap;
    use std::os::unix::ffi::OsStrExt;
    // What is still to follow, last first; None where the path of the link last opened ends.
    fn rest(name: &Name) -> impl Iterator<Item = Option<Vec<u8>>> {
        let named = name.split(|b| *b == b'/').rev();
        named
            .filter(|p| !p.is_empty() && *p != b".")
            .map(|p| Some(p.to_vec()))
    }
    let mut at = if name.starts_with(b"/") {
        PathBuf::from("/")
    } else {
        at.to_path_buf()
    };
    let mut left: Vec<Option<Vec<u8>>> = rest(name).collect();
    // (Where each link led, None while it is followed: links to links, doubled, are else followed for ever.)
    let mut open: Vec<PathBuf> = Vec::new();
    let mut led: HashMap<PathBuf, Option<PathBuf>> = HashMap::new();
    while let Some(part) = left.pop() {
        let Some(part) = part else {
            if let Some(link) = open.pop() {
                led.insert(link, Some(at.clone()));
            }
            continue;
        };
        if part == b".." {
            at.pop();
            continue;
        }
        let here = at.join(path_of(&part));
        match std::fs::symlink_metadata(&here) {
            Err(e) if e.kind() != io::ErrorKind::NotFound => return Err(refused_at(&e, &here)),
            Ok(found) if found.is_symlink() => {
                match led.get(&here) {
                    Some(Some(there)) => {
                        at = there.clone();
                        continue;
                    }
                    Some(None) => {
                        let round = io::Error::from_raw_os_error(libc::ELOOP);
                        return Err(refused_at(&round, &here));
                    }
                    None => {}
                }
                let to = std::fs::read_link(&here).map_err(|e| refused_at(&e, &here))?;
                if to.is_absolute() {
                    at = PathBuf::from("/");
                }
                led.insert(here.clone(), None);
                open.push(here);
                left.push(None);
                left.extend(rest(to.as_os_str().as_bytes()));
            }
            _ => at = here,
        }
    }
    Ok(at)
}

// Returns: Whether ``path``, its links followed, is ``root`` (a real path) or inside it.
pub fn inside(root: &Path, path: &Path) -> bool {
    real(path).is_ok_and(|p| p.starts_with(root))
}

// Returns: File ``path`` opened for writing, made or emptied, never through a link at ``path`` itself.
pub fn open_new(path: &Path) -> io::Result<std::fs::File> {
    let mut how = std::fs::OpenOptions::new();
    how.write(true).create(true).truncate(true);
    #[cfg(unix)]
    {
        use std::os::unix::fs::OpenOptionsExt;
        how.mode(0o644).custom_flags(libc::O_NOFOLLOW);
    }
    how.open(path)
}

// Gives ``file`` the permissions ``mode`` (nothing on Windows, which has none).
pub fn set_mode(file: &std::fs::File, mode: u32) -> io::Result<()> {
    #[cfg(unix)]
    {
        use std::os::unix::fs::PermissionsExt;
        file.set_permissions(std::fs::Permissions::from_mode(mode))
    }
    #[cfg(not(unix))]
    {
        let _ = (file, mode);
        Ok(())
    }
}

// Returns: The characters of ``name``, each byte that is no text as one of its own.
fn characters(name: &Name) -> Vec<u32> {
    let mut out = Vec::with_capacity(name.len());
    for chunk in name.utf8_chunks() {
        out.extend(chunk.valid().chars().map(u32::from));
        out.extend(chunk.invalid().iter().map(|b| 0xDC00 + u32::from(*b)));
    }
    out
}

enum Piece {
    Any,
    One,
    Is(u32),
    Of(bool, Vec<(u32, u32)>),
}

// A file name pattern as fnmatch.fnmatchcase reads one: * any text, ? one character, [abc] or [!a-z] one of them.
pub struct Pattern(Vec<Piece>);

impl Pattern {
    pub fn new(pattern: &str) -> Self {
        let p: Vec<char> = pattern.chars().collect();
        let mut out = Vec::new();
        let mut i = 0;
        while i < p.len() {
            let c = p[i];
            i += 1;
            match c {
                '*' => out.push(Piece::Any),
                '?' => out.push(Piece::One),
                '[' => {
                    let not = p.get(i) == Some(&'!');
                    let start = i + usize::from(not);
                    // (A "]" that comes first is one of the characters.)
                    let from = start + usize::from(p.get(start) == Some(&']'));
                    let Some(end) = (from..p.len()).find(|j| p[*j] == ']') else {
                        out.push(Piece::Is('['.into()));
                        continue;
                    };
                    let (set, mut all, mut k) = (&p[start..end], Vec::new(), 0);
                    while k < set.len() {
                        let wide = k + 2 < set.len() && set[k + 1] == '-';
                        let last = if wide { k + 2 } else { k };
                        all.push((set[k].into(), set[last].into()));
                        k = last + 1;
                    }
                    out.push(Piece::Of(!not, all));
                    i = end + 1;
                }
                other => out.push(Piece::Is(other.into())),
            }
        }
        Pattern(out)
    }

    pub fn matches(&self, name: &Name) -> bool {
        let text = characters(name);
        let fits = |piece: &Piece, c: u32| match piece {
            Piece::Any | Piece::One => true,
            Piece::Is(is) => *is == c,
            Piece::Of(of, all) => all.iter().any(|(a, b)| (*a..=*b).contains(&c)) == *of,
        };
        let (mut at, mut i) = (0, 0);
        // Where to go on from when what follows the last * did not fit.
        let mut again: Option<(usize, usize)> = None;
        while i < text.len() {
            match self.0.get(at) {
                Some(Piece::Any) => {
                    again = Some((at, i));
                    at += 1;
                }
                Some(piece) if fits(piece, text[i]) => (at, i) = (at + 1, i + 1),
                _ => match again {
                    Some((star, from)) => {
                        again = Some((star, from + 1));
                        (at, i) = (star + 1, from + 1);
                    }
                    None => return false,
                },
            }
        }
        self.0[at..].iter().all(|p| matches!(p, Piece::Any))
    }
}

#[cfg(test)]
mod tests {
    use super::*;

    #[test]
    fn a_name_is_matched_as_pythons_fnmatch_does() {
        let yes = |p: &str, n: &str| Pattern::new(p).matches(n.as_bytes());
        for (p, n) in [
            ("*.md", "a/b.md"),
            ("a?c", "a\u{e9}c"),
            ("*a*b", "xayab"),
            ("[!a]x", "bx"),
            ("[]a]", "]"),
            ("[a-c-e]", "-"),
            ("[", "["),
            ("", ""),
        ] {
            assert!(yes(p, n), "{p} {n}");
        }
        for (p, n) in [
            ("*.md", "a.mdx"),
            ("[a-c-e]", "d"),
            ("[z-a]", "z"),
            ("?", ""),
        ] {
            assert!(!yes(p, n), "{p} {n}");
        }
    }

    #[test]
    fn a_path_is_cut_and_made_normal_as_python_does() {
        assert_eq!(parts(b"./a//b/./c/"), [&b"a"[..], b"b", b"c"]);
        assert_eq!(parts(b"//a"), [&b"//"[..], b"a"]);
        assert_eq!(parts(b"///a"), [&b"/"[..], b"a"]);
        for (from, to) in [
            ("a/../../b/.", "../b"),
            ("", "."),
            ("/../a", "/a"),
            ("a/..", "."),
        ] {
            assert_eq!(normal(from.as_bytes()), to.as_bytes());
        }
    }
}
