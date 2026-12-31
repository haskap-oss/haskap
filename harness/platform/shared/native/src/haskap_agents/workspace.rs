// harness/platform/shared/native/src/haskap_agents/workspace.rs
// Purpose: Haskap's own workspace looked through: its files listed, measured and searched. No link in it is followed,
//   and a file is read only when it is still inside the workspace once it is open (a command may be changing the
//   folder meanwhile).
// Used by: harness/haskap_agents/workspace.py, through harness/platform/shared/native/src/lib.rs.

use std::ffi::OsString;
use std::fs::{self, File, Metadata, OpenOptions};
use std::io::{self, Read};
use std::path::{Path, PathBuf};
use std::time::UNIX_EPOCH;

use pyo3::prelude::*;
use pyo3::types::PyBytes;
use regex::Regex;

use crate::py::{cut, str_of};
use crate::pyre::{lines, strip};

// How much of a file's start tells what it is, and whether it is text.
const HEAD: usize = 1024;
const LOOKED_AT: usize = 8192;
// The most of a matching line that is shown, in characters.
const LINE: usize = 300;

// One folder's content, each kind in order of its names. A link to a folder is among the folders, and not looked into.
struct Inside {
    folders: Vec<OsString>,
    files: Vec<OsString>,
}

fn inside(folder: &Path) -> Inside {
    let (mut folders, mut files) = (Vec::new(), Vec::new());
    for item in fs::read_dir(folder).into_iter().flatten().flatten() {
        let is_folder = match item.file_type() {
            Ok(kind) if kind.is_symlink() => item.path().is_dir(),
            Ok(kind) => kind.is_dir(),
            Err(_) => false,
        };
        if is_folder { &mut folders } else { &mut files }.push(item.file_name());
    }
    folders.sort();
    files.sort();
    Inside { folders, files }
}

// Runs ``each`` with every folder at ``top`` and below, and its content: a folder before those in it.
// Returns: False when ``each`` ended it by answering false.
fn walk(top: &Path, mut each: impl FnMut(&Path, &Inside) -> bool) -> bool {
    let mut left = vec![top.to_path_buf()];
    while let Some(folder) = left.pop() {
        let content = inside(&folder);
        if !each(&folder, &content) {
            return false;
        }
        let below = content.folders.iter().rev().map(|name| folder.join(name));
        left.extend(below.filter(|p| fs::symlink_metadata(p).is_ok_and(|m| !m.is_symlink())));
    }
    true
}

// Returns: ``path`` as it is named from ``top``, with "/" between its parts.
fn named(path: &Path, top: &Path) -> OsString {
    let mut out = OsString::new();
    for part in path.strip_prefix(top).unwrap_or(path) {
        if !out.is_empty() {
            out.push("/");
        }
        out.push(part);
    }
    out
}

fn size_of(about: &Metadata) -> u64 {
    if about.is_file() { about.len() } else { 0 }
}

// Returns: File ``path`` open to be read: never through a link, and only when it is in folder ``real`` (its links
//   followed) once it is open.
fn open(path: &Path, real: &Path) -> io::Result<File> {
    let mut how = OpenOptions::new();
    how.read(true);
    #[cfg(unix)]
    std::os::unix::fs::OpenOptionsExt::custom_flags(&mut how, libc::O_NOFOLLOW | libc::O_NONBLOCK);
    let file = how.open(path)?;
    #[cfg(target_os = "linux")]
    let held = {
        use std::os::fd::AsRawFd;
        fs::read_link(format!("/proc/self/fd/{}", file.as_raw_fd()))
    };
    #[cfg(not(target_os = "linux"))]
    let held = Err::<PathBuf, _>(io::Error::from(io::ErrorKind::Unsupported));
    let held = held.or_else(|_| fs::canonicalize(path))?;
    if held.starts_with(real) {
        Ok(file)
    } else {
        Err(io::Error::from(io::ErrorKind::PermissionDenied))
    }
}

// Returns: The files (their names from ``top``) at ``top`` and below, at most ``most``, and how many bytes all of them
//   have.
#[pyfunction]
fn files_below(py: Python<'_>, top: PathBuf, most: usize) -> (Vec<OsString>, u64) {
    py.detach(|| {
        let (mut names, mut bytes) = (Vec::new(), 0);
        walk(&top, |folder, content| {
            for name in &content.files {
                let path = folder.join(name);
                bytes += fs::symlink_metadata(&path).map_or(0, |m| size_of(&m));
                if names.len() < most {
                    names.push(named(&path, &top));
                }
            }
            true
        });
        (names, bytes)
    })
}

// A file or folder as it is listed: its path from the workspace, its name, whether it is a folder, a link, a plain
// file; its size, when it was changed, and the first bytes of a plain file.
type Row<'py> = (
    OsString,
    OsString,
    (bool, bool, bool),
    u64,
    f64,
    Bound<'py, PyBytes>,
);

// What is listed: at most ``limit`` rows, how many files and bytes there are, and how many rows were left out.
type Listed<'py> = (Vec<Row<'py>>, usize, u64, usize);

fn changed(about: &Metadata) -> f64 {
    let Ok(at) = about.modified() else { return 0.0 };
    match at.duration_since(UNIX_EPOCH) {
        Ok(t) => t.as_secs() as f64 + 1e-9 * f64::from(t.subsec_nanos()),
        Err(e) => -e.duration().as_secs_f64(),
    }
}

// Returns: What is at ``base`` in workspace ``top``: that file, or all in that folder and below, a folder's folders
//   first, then its files.
#[pyfunction]
fn listing(py: Python<'_>, top: PathBuf, base: PathBuf, limit: usize) -> PyResult<Listed<'_>> {
    let (rows, files, bytes, more) = py.detach(|| {
        let real = fs::canonicalize(&top).unwrap_or_else(|_| top.clone());
        let (mut rows, mut files, mut bytes, mut more) = (Vec::new(), 0, 0, 0);
        let mut take = |path: PathBuf| {
            let Ok(about) = fs::symlink_metadata(&path) else {
                return;
            };
            if !about.is_dir() {
                files += 1;
                bytes += size_of(&about);
            }
            if rows.len() >= limit {
                more += 1;
                return;
            }
            let mut head = Vec::new();
            if about.is_file()
                && let Ok(file) = open(&path, &real)
                && file.take(HEAD as u64).read_to_end(&mut head).is_err()
            {
                head.clear();
            }
            rows.push((path, about, head));
        };
        if base.is_file() {
            take(base);
        } else {
            walk(&base, |folder, content| {
                let names = content.folders.iter().chain(&content.files);
                names.for_each(|name| take(folder.join(name)));
                true
            });
        }
        (rows, files, bytes, more)
    });
    let row = |(path, about, head): (PathBuf, Metadata, Vec<u8>)| {
        (
            named(&path, &top),
            path.file_name().unwrap_or_default().to_owned(),
            (about.is_dir(), about.is_symlink(), about.is_file()),
            size_of(&about),
            changed(&about),
            PyBytes::new(py, &head),
        )
    };
    Ok((rows.into_iter().map(row).collect(), files, bytes, more))
}

// What each line is searched for: words, or a pattern of Python's, which is asked itself.
enum Sought {
    Words(Regex),
    Pattern(Py<PyAny>),
}

impl Sought {
    // Returns: The words ``text``, in any case (as Python's re has it: the four i's of Turkish are one).
    fn words(text: &str) -> Result<Self, regex::Error> {
        let mut pattern = String::from("(?i)");
        for c in text.chars() {
            match c {
                'i' | 'I' | 'ı' | 'İ' => pattern.push_str("[iIıİ]"),
                _ => pattern.push_str(&regex::escape(c.encode_utf8(&mut [0; 4]))),
            }
        }
        regex::RegexBuilder::new(&pattern)
            .size_limit(1 << 28)
            .build()
            .map(Sought::Words)
    }

    // Returns: The numbers of the first ``most`` lines of ``text`` that hold it, from 1, each with its line.
    fn lines<'t>(&self, text: &'t str, most: usize) -> PyResult<Vec<(usize, &'t str)>> {
        let all = lines(text)
            .into_iter()
            .enumerate()
            .map(|(n, line)| (n + 1, line));
        match self {
            // (A text without the words has no line with them.)
            Sought::Words(words) if !words.is_match(text) => Ok(Vec::new()),
            Sought::Words(words) => Ok(all.filter(|(_, l)| words.is_match(l)).take(most).collect()),
            Sought::Pattern(pattern) => Python::attach(|py| {
                let search = pattern.bind(py).getattr("search")?;
                let mut out = Vec::new();
                for (n, line) in all {
                    if out.len() >= most {
                        break;
                    }
                    if !search.call1((line,))?.is_none() {
                        out.push((n, line));
                    }
                }
                Ok(out)
            }),
        }
    }
}

// Returns: The lines of the text files at ``base`` in workspace ``top`` that hold ``text`` (or what ``pattern``, one of
//   Python's, finds), "path:line: text", at most ``most``; how many files were searched, and how many were not: no
//   text, no plain file, or larger than ``largest``.
#[pyfunction]
#[pyo3(signature = (top, base, text, pattern, most, largest))]
fn search(
    py: Python<'_>,
    top: PathBuf,
    base: PathBuf,
    text: &Bound<'_, PyAny>,
    pattern: Option<Py<PyAny>>,
    most: usize,
    largest: u64,
) -> PyResult<(Vec<OsString>, usize, usize)> {
    let sought = match pattern {
        Some(pattern) => Sought::Pattern(pattern),
        None => Sought::words(&str_of(text)?)
            .map_err(|e| pyo3::exceptions::PyValueError::new_err(e.to_string()))?,
    };
    py.detach(|| {
        let real = fs::canonicalize(&top).unwrap_or_else(|_| top.clone());
        let (mut hits, mut searched, mut skipped) = (Vec::new(), 0, 0);
        let mut failed = None;
        let mut take = |path: PathBuf| {
            let Ok(about) = fs::symlink_metadata(&path) else {
                return true;
            };
            if !about.is_file() || about.len() > largest {
                skipped += 1;
                return true;
            }
            let mut data = Vec::with_capacity(about.len() as usize);
            // (One that grew since it was measured is read as far as the largest is.)
            let read = open(&path, &real).and_then(|f| f.take(largest).read_to_end(&mut data));
            if read.is_err() {
                return true;
            }
            if data[..data.len().min(LOOKED_AT)].contains(&0) {
                skipped += 1;
                return true;
            }
            searched += 1;
            match sought.lines(&String::from_utf8_lossy(&data), most - hits.len()) {
                Err(e) => failed = Some(e),
                Ok(found) => hits.extend(found.into_iter().map(|(n, line)| {
                    let mut hit = named(&path, &top);
                    hit.push(format!(":{n}: {}", cut(strip(line), LINE)));
                    hit
                })),
            }
            failed.is_none() && hits.len() < most
        };
        if base.is_file() {
            take(base);
        } else {
            walk(&base, |folder, content| {
                content.files.iter().all(|name| take(folder.join(name)))
            });
        }
        failed.map_or(Ok((hits, searched, skipped)), Err)
    })
}

// What harness/haskap_agents/workspace.py calls.
#[pymodule(name = "workspace")]
pub mod part {
    #[pymodule_export]
    use super::{files_below, listing, search};
}
