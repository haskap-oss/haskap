// harness/platform/shared/native/src/haskap_agents/workspace.rs
// Purpose: Haskap's own workspace looked through: its files listed, measured, searched and told in a few lines. No link in it is followed,
//   and a file is read only when it is still inside the workspace once it is open (a command may be changing the
//   folder meanwhile).
// Used by: harness/haskap_agents/workspace.py, through harness/platform/shared/native/src/lib.rs.

use std::ffi::OsString;
use std::fs::{self, File, Metadata, OpenOptions};
use std::io::{self, Read};
use std::path::{Path, PathBuf};
use std::time::UNIX_EPOCH;

use indexmap::IndexMap;
use pyo3::prelude::*;
use pyo3::types::{PyDict, PyFloat, PyList};
use regex::Regex;

use super::say::{join, say};
use crate::data::dict;
use crate::documents::file_kinds::file_type;
use crate::py::{Text, cut, str_of};
use crate::pyre::{lines, strip};
use crate::record::inputs::What;
use crate::val::{self, Val};
use crate::{chars, files};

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
fn below(top: &Path, most: usize) -> (Vec<OsString>, u64) {
    let (mut names, mut bytes) = (Vec::new(), 0);
    walk(top, |folder, content| {
        for name in &content.files {
            let path = folder.join(name);
            bytes += fs::symlink_metadata(&path).map_or(0, |m| size_of(&m));
            if names.len() < most {
                names.push(named(&path, top));
            }
        }
        true
    });
    (names, bytes)
}

#[pyfunction]
fn files_below(py: Python<'_>, top: PathBuf, most: usize) -> (Vec<OsString>, u64) {
    py.detach(|| below(&top, most))
}

fn changed(about: &Metadata) -> f64 {
    let Ok(at) = about.modified() else { return 0.0 };
    match at.duration_since(UNIX_EPOCH) {
        Ok(t) => t.as_secs() as f64 + 1e-9 * f64::from(t.subsec_nanos()),
        Err(e) => -e.duration().as_secs_f64(),
    }
}

// What is kept of a workspace (workspace.json): what each file is, and the archives extracted in it.
struct Kept<'a> {
    files: Option<&'a val::Dict>,
    // The folders archives were extracted to, each with what is kept of it: the last word of two of one folder.
    groups: IndexMap<Text, &'a Val>,
}

impl<'a> Kept<'a> {
    fn of(meta: &'a Val) -> PyResult<Self> {
        let groups = val::each_held(meta.get("groups"))?.into_iter();
        let into = |g: &'a Val| {
            let into = g.get("into").and_then(Val::text);
            into.map(|into| (Text::part(into), g))
        };
        Ok(Kept {
            files: meta.get("files").and_then(Val::dict),
            groups: groups.filter_map(into).collect(),
        })
    }

    // Returns: What is kept of file ``rel`` under ``key``, "" for nothing.
    fn word(&self, rel: &Text, key: &str) -> PyResult<Text> {
        val::word(self.files.and_then(|f| f.get(rel)).and_then(|f| f.get(key)))
    }

    // Returns: The archive that folder's group ``group`` was extracted from.
    fn from(group: &Val) -> PyResult<Text> {
        group.get("from").map_or(Ok("None".into()), val::text_of)
    }

    // Returns: Where what is at ``rel`` came from, "" where that is not kept.
    fn origin(&self, rel: &Text, is_folder: bool) -> PyResult<Text> {
        if is_folder && let Some(group) = self.groups.get(rel) {
            return Ok(say!("extracted from ", Self::from(group)?));
        }
        let own = self.word(rel, "origin")?;
        if !own.is_empty() {
            return Ok(own);
        }
        let below = |into: &Text| {
            let rest = rel.as_ref().strip_prefix(into.as_ref());
            !into.is_empty() && rest.is_some_and(|rest| rest.starts_with(b"/"))
        };
        match self.groups.iter().find(|(into, _)| below(into)) {
            Some((_, group)) => Ok(say!("extracted from ", Self::from(group)?)),
            None => Ok(Text::default()),
        }
    }
}

// Returns: ``at`` to a thousandth of a second.
fn to_the_ms(at: f64) -> f64 {
    format!("{at:.3}").parse().unwrap_or(at)
}

// Returns: What is at ``base`` in workspace ``top``: that file, or all in that folder and below, a folder's folders
//   first, then its files: {"rows" (at most ``limit``), "files", "bytes", "more" (how many rows were left out)}.
//   ``meta`` is what is kept of the workspace.
#[pyfunction]
fn listing<'py>(
    py: Python<'py>,
    top: PathBuf,
    base: PathBuf,
    limit: usize,
    meta: Val,
) -> PyResult<Bound<'py, PyDict>> {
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
    let kept = Kept::of(&meta)?;
    let out = PyList::empty(py);
    for (path, about, head) in rows {
        let rel = files::named(&named(&path, &top));
        let name = files::named(path.file_name().unwrap_or_default());
        let row = dict!(py, {
            "path" => &rel, "name" => &name, "folder" => about.is_dir(), "size" => size_of(&about),
            "modified" => to_the_ms(changed(&about)),
        });
        if about.is_symlink() {
            row.set_item("link", true)?;
        }
        if about.is_file() {
            let (label, family) = file_type(py, &name, &head)?;
            row.set_item("type", label)?;
            row.set_item("family", family)?;
            row.set_item("kind", kind_word(py, &name)?)?;
        }
        for (key, said) in [
            ("origin", kept.origin(&rel, about.is_dir())?),
            ("about", kept.word(&rel, "about")?),
        ] {
            if !said.is_empty() {
                row.set_item(key, said)?;
            }
        }
        out.append(row)?;
    }
    Ok(dict!(py, {"rows" => out, "files" => files, "bytes" => bytes, "more" => more}))
}

// ------------------------------------------------------------------ in words

// Returns: Whether all letters of ``word`` are capital ones ("PDF").
fn is_upper(word: &Text) -> bool {
    let word = word.seen();
    word == word.to_uppercase() && word != word.to_lowercase()
}

// Returns: What file ``name`` is, in one word ("spreadsheet", "PDF", "image", "file").
fn kind_word(py: Python<'_>, name: &Text) -> PyResult<Text> {
    let word = What::by_name(name)?.name(py)?;
    let small = word.lower(py)?;
    Ok(if is_upper(&word) { word } else { small })
}

fn plural(word: &Text, n: usize) -> Text {
    let s = if n == 1 { "" } else { "s" };
    if word.is("data") {
        return say!(n.to_string(), " data file", s);
    }
    let hisses = ["s", "x", "sh", "ch"].iter().any(|end| word.ends_with(end));
    let end = if n > 1 && hisses && !is_upper(word) {
        "es"
    } else {
        s
    };
    say!(n.to_string(), " ", word, end)
}

// Returns: The kinds of files ``names`` as words, the most common first ("3 spreadsheets, 10 text documents"), at
//   most three.
fn kinds_of(py: Python<'_>, names: &[Text]) -> PyResult<Text> {
    let mut counts: IndexMap<Text, usize> = IndexMap::new();
    for name in names {
        *counts.entry(kind_word(py, name)?).or_default() += 1;
    }
    let mut order: Vec<_> = counts.into_iter().collect();
    order.sort_by(|a, b| b.1.cmp(&a.1).then_with(|| a.0.cmp(&b.0)));
    let words = order.iter().take(3).map(|(word, n)| plural(word, *n));
    Ok(join(", ", &words.collect::<Vec<_>>()))
}

#[pyfunction]
fn kinds_words(py: Python<'_>, names: Vec<Text>) -> PyResult<Text> {
    kinds_of(py, &names)
}

// Returns: Time ``at`` in seconds, also one written as text; None for what is no number.
fn seconds(py: Python<'_>, at: &Val) -> Option<f64> {
    let Some(text) = at.text() else {
        return at.number();
    };
    let float = py.get_type::<PyFloat>();
    float.call1((Text::part(text),)).ok()?.extract().ok()
}

// What is at the top of a workspace: its name, how it is, and for a folder the files below it (their names from it)
// and their bytes.
type AtTop = (Text, Metadata, Option<(Vec<Text>, u64)>);

// Returns: What is in workspace ``top``, in short: {"files", "bytes", "lines" (at most ``lines``, of ``most``
//   characters in all, the newest first)}. ``meta`` is what is kept of the workspace.
#[pyfunction]
fn summary<'py>(
    py: Python<'py>,
    top: PathBuf,
    meta: Val,
    lines: usize,
    most: usize,
) -> PyResult<Bound<'py, PyDict>> {
    let found: Vec<AtTop> = py.detach(|| {
        let all = fs::read_dir(&top).into_iter().flatten().flatten();
        let mut names: Vec<_> = all.map(|x| x.file_name()).collect();
        names.sort();
        let one = |name: OsString| {
            let path = top.join(&name);
            let about = fs::symlink_metadata(&path).ok()?;
            let below = about.is_dir().then(|| {
                let (names, bytes) = below(&path, usize::MAX);
                (names.iter().map(|n| files::named(n)).collect(), bytes)
            });
            Some((files::named(&name), about, below))
        };
        names.into_iter().filter_map(one).collect()
    });
    let kept = Kept::of(&meta)?;
    let mut said: Vec<(f64, Text)> = Vec::new();
    let (mut files, mut total) = (0, 0);
    for (name, about, below) in &found {
        if name.starts_with(".") && name.contains(".extracting-") {
            continue;
        }
        if let Some((inner, bytes)) = below {
            files += inner.len();
            total += bytes;
            let group = kept.groups.get(name);
            let s = if inner.len() == 1 { "" } else { "s" };
            let mut text = match group {
                Some(g) => say!(Kept::from(g)?, " extracted to "),
                None => Text::default(),
            };
            text.push(say!(name, "/, ", inner.len().to_string(), " file", s));
            if !inner.is_empty() {
                text.push(say!(" (", kinds_of(py, inner)?, ")"));
            }
            let about_it = val::word(group.and_then(|g| g.get("about")))?;
            if !about_it.is_empty() {
                text.push(say!("; ", about_it));
            }
            said.push((changed(about), text));
            // (Files inside it that Haskap said something about.)
            let start = say!(name, "/");
            for (rel, one) in kept.files.into_iter().flatten() {
                let about_it = val::word(one.get("about"))?;
                if rel.as_ref().starts_with(start.as_ref()) && !about_it.is_empty() {
                    let at = one.get("at").filter(|at| at.truthy());
                    let at = at.and_then(|at| seconds(py, at));
                    let at = at.unwrap_or(changed(about));
                    said.push((at, say!(rel, ": ", about_it)));
                }
            }
        } else if about.is_file() {
            files += 1;
            total += about.len();
            let (about_it, origin) = (kept.word(name, "about")?, kept.word(name, "origin")?);
            let more = match (about_it.is_empty(), origin.is_empty()) {
                (false, _) => say!(": ", about_it),
                (_, false) => say!(" (", origin, ")"),
                _ => Text::default(),
            };
            said.push((changed(about), say!(name, more)));
        }
    }
    said.sort_by(|a, b| b.0.total_cmp(&a.0));
    let (all, mut out, mut used) = (said.len(), Vec::new(), 0);
    for (_, text) in said {
        let long = chars::len(text.as_ref());
        if out.len() >= lines || used + long > most {
            break;
        }
        used += long;
        out.push(text);
    }
    if out.len() < all {
        let left = (all - out.len()).to_string();
        out.push(say!(
            "(and ",
            left,
            " more; workspace_list shows everything)"
        ));
    }
    Ok(dict!(py, {"files" => files, "bytes" => total, "lines" => out}))
}

// ------------------------------------------------------------------ searching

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
    use super::{files_below, kinds_words, listing, search, summary};
}
