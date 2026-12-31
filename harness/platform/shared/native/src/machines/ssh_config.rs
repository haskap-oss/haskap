// harness/platform/shared/native/src/machines/ssh_config.rs
// Purpose: What the person's own SSH settings say of each computer they name, read as ssh reads them: which Host
//   and Match blocks apply to a name, the files they include, and the first word on its address, user and port.
//   What a way through another machine or another key's name is, is never kept, only that there is one; no
//   command in the settings is run, and every option not looked at is passed over unread.
// Used by: harness/platform/shared/native/src/lib.rs, for harness/machines/ssh_config.py.

use std::path::{Path, PathBuf};

use indexmap::IndexSet;
use pyo3::exceptions::{PyOSError, PyValueError};
use pyo3::prelude::*;
use pyo3::types::{PyList, PyTuple};

use crate::pyre;
use crate::{data::below, files};

// How deep files may include one another, as in ssh.
const DEEPEST: usize = 16;
// The options that say how a machine is reached, with what each is of it.
const KEPT: [(&str, &str); 6] = [
    ("hostname", "host"),
    ("user", "user"),
    ("port", "port"),
    ("proxyjump", "way"),
    ("proxycommand", "way"),
    ("hostkeyalias", "alias"),
];

// A line of the settings that is looked at: how it begins and its words, or for an Include the lines of each file.
struct Line {
    word: &'static str,
    words: Vec<String>,
    files: Vec<Vec<Line>>,
}

// Returns: What the option ``word`` is of a machine, or "" for a block's beginning.
fn of(word: &str) -> &'static str {
    KEPT.iter().find(|(w, _)| *w == word).map_or("", |(_, o)| o)
}

// Returns: The refusal of a settings file ssh itself would not take.
fn wrong(why: &'static str) -> PyErr {
    PyValueError::new_err(why)
}

// Returns: Line ``text`` as (its first word in small letters, the rest), when it has both.
fn halves(text: &str) -> Option<(String, &str)> {
    let text = text.trim_start_matches(pyre::is_space);
    let end = text
        .find(|c: char| !c.is_ascii_alphabetic())
        .unwrap_or(text.len());
    let (word, after) = text.split_at(end);
    let rest = after.trim_start_matches(pyre::is_space);
    let rest = match rest.strip_prefix('=') {
        Some(rest) => rest.trim_start_matches(pyre::is_space),
        None if rest.len() < after.len() => rest,
        None => return None,
    };
    (!word.is_empty()).then(|| (word.to_ascii_lowercase(), rest))
}

// Returns: The words of ``text`` as a shell parts them (Python's shlex.split), up to a "#"; as in ssh, a backslash
//   stands for itself but before a quote, a space or another (C:\Users).
// Errors: ValueError when a quote is not closed or nothing follows the last backslash.
fn words(text: &str) -> PyResult<Vec<String>> {
    let mut doubled = Vec::with_capacity(text.len());
    let mut all = text.chars().peekable();
    while let Some(c) = all.next() {
        doubled.push(c);
        if c == '\\' && !all.peek().is_some_and(|n| "\\\"' ".contains(*n)) {
            doubled.push(c);
        }
    }
    let mut out = Vec::new();
    // (The word so far: None between two.)
    let mut word: Option<String> = None;
    let mut quote: Option<char> = None;
    let mut left = doubled.into_iter();
    while let Some(c) = left.next() {
        match (quote, c) {
            (Some(q), c) if c == q => quote = None,
            (Some('"') | None, '\\') => {
                let next = left.next().ok_or_else(|| wrong("nothing is escaped"))?;
                let word = word.get_or_insert_default();
                // (In quotes it is for a quote like them or another backslash alone.)
                if quote.is_some() && next != '"' && next != '\\' {
                    word.push(c);
                }
                word.push(next);
            }
            (Some(_), c) => word.get_or_insert_default().push(c),
            (None, ' ' | '\t' | '\r' | '\n') => out.extend(word.take()),
            (None, '#') => break,
            (None, '"' | '\'') => {
                quote = Some(c);
                word.get_or_insert_default();
            }
            (None, c) => word.get_or_insert_default().push(c),
        }
    }
    if quote.is_some() {
        return Err(wrong("a quote is not closed"));
    }
    out.extend(word);
    Ok(out)
}

// Returns: The lines of settings file ``path`` that are looked at, in order. ``within`` are the files it is
//   included from.
// Errors: ValueError for a file ssh would refuse; OSError when it cannot be read.
fn lines(py: Python<'_>, path: &Path, within: &mut Vec<PathBuf>) -> PyResult<Vec<Line>> {
    if within.iter().any(|w| w == path) || within.len() > DEEPEST {
        return Err(wrong("included too deep"));
    }
    let raw = files::whole(py, path)?;
    let mut out = Vec::new();
    for text in pyre::lines(&String::from_utf8_lossy(&raw)) {
        let Some((word, rest)) = halves(text) else {
            continue;
        };
        let blocks = ["host", "match", "include"];
        let options = KEPT.iter().map(|(w, _)| *w);
        let Some(word) = blocks.into_iter().chain(options).find(|w| *w == word) else {
            continue;
        };
        let mut line = Line {
            word,
            words: Vec::new(),
            files: Vec::new(),
        };
        // (A way through another machine is kept as whether there is one, not as what it is.)
        if matches!(of(word), "way" | "alias") {
            let none = pyre::strip(rest)
                .trim_matches('"')
                .eq_ignore_ascii_case("none");
            line.words.push(if none { "none" } else { "set" }.into());
            out.push(line);
            continue;
        }
        let named = words(rest)?;
        if named.is_empty() {
            return Err(wrong("a line says nothing"));
        }
        if word == "include" {
            within.push(path.into());
            line.files = included(py, &named, within)?;
            within.pop();
        } else {
            line.words = named;
        }
        out.push(line);
    }
    Ok(out)
}

// Returns: The lines of each file the patterns ``names`` of an Include name; one that is not there or cannot be
//   read is passed over, as ssh does.
fn included(
    py: Python<'_>,
    names: &[String],
    within: &mut Vec<PathBuf>,
) -> PyResult<Vec<Vec<Line>>> {
    let place = py.import("os.path")?;
    let own = within[0].parent().unwrap_or(Path::new("")).to_path_buf();
    let mut out = Vec::new();
    for name in names {
        let full = place.call_method1(
            "join",
            (own.as_os_str(), place.call_method1("expanduser", (name,))?),
        )?;
        let found = py.import("glob")?.call_method1("glob", (full,))?;
        let sorted = py.import("builtins")?.call_method1("sorted", (found,))?;
        for path in sorted.try_iter()? {
            let path: PathBuf = path?.extract()?;
            if !path.is_file() {
                continue;
            }
            match lines(py, &path, within) {
                Ok(got) => out.push(got),
                Err(e) if e.is_instance_of::<PyOSError>(py) => {}
                Err(e) => return Err(e),
            }
        }
    }
    Ok(out)
}

// Returns: Whether ``name`` is what ``pattern`` (with * and ?) says.
fn like(name: &str, pattern: &str) -> bool {
    let (name, pattern): (Vec<char>, Vec<char>) =
        (name.chars().collect(), pattern.chars().collect());
    let (mut n, mut p) = (0, 0);
    // The last * seen, and how much of the name it has taken.
    let mut star: Option<(usize, usize)> = None;
    while n < name.len() {
        if pattern.get(p) == Some(&'*') {
            star = Some((p, n));
            p += 1;
        } else if pattern.get(p).is_some_and(|c| *c == '?' || *c == name[n]) {
            (n, p) = (n + 1, p + 1);
        } else if let Some((at, taken)) = star {
            star = Some((at, taken + 1));
            (n, p) = (taken + 1, at + 1);
        } else {
            return false;
        }
    }
    pattern[p..].iter().all(|c| *c == '*')
}

// Returns: Whether ``name`` fits one of ssh's ``patterns``, and none of those after a "!".
fn fits<'a>(name: &str, patterns: impl Iterator<Item = &'a str>) -> bool {
    let mut hit = false;
    for p in patterns {
        let (no, body) = p.strip_prefix('!').map_or((false, p), |b| (true, b));
        if like(name, body) {
            if no {
                return false;
            }
            hit = true;
        }
    }
    hit
}

// Returns: Whether a Match block with the criteria ``words`` applies to ``alias``, whose address so far is
//   ``host``: None when that is not known without asking ssh (a command to run, a user, a network).
fn matching(words: &[String], alias: &str, host: &str) -> Option<bool> {
    let mut known = Some(true);
    let mut left: Vec<&str> = words.iter().rev().map(String::as_str).collect();
    while let Some(next) = left.pop() {
        let (word, rest) = next
            .split_once('=')
            .map_or((next, None), |(w, r)| (w, Some(r)));
        left.extend(rest);
        let word = pyre::lower(word);
        let (no, word) = word
            .strip_prefix('!')
            .map_or((false, &*word), |w| (true, w));
        let hit = match word {
            "all" => true,
            "host" | "originalhost" if !left.is_empty() => {
                let of = if word == "host" { host } else { alias };
                fits(of, left.pop().unwrap_or("").split(','))
            }
            _ => {
                known = None;
                if word != "canonical" && word != "final" {
                    left.pop();
                }
                continue;
            }
        };
        if hit == no {
            return Some(false);
        }
    }
    known
}

// What the settings say of one name: the first word on each thing counting, as in ssh.
#[derive(Default)]
struct Got {
    // Its "host", "user" and "port", its "way" and "alias" ("set" or "none").
    said: Vec<(&'static str, String)>,
    // Whether a Host entry names it as it is.
    named: bool,
    // Whether a block that may or may not apply would have said something.
    unsure: bool,
}

impl Got {
    fn get(&self, what: &str) -> Option<&str> {
        let said = self.said.iter().find(|(w, _)| *w == what);
        said.map(|(_, v)| v.as_str())
    }

    // Returns: The address ssh goes to for ``alias``: its HostName with %h the alias, else the alias.
    fn address(&self, alias: &str) -> String {
        let host = self.get("host").filter(|h| !h.is_empty()).unwrap_or(alias);
        let mut out = String::new();
        let mut left = host;
        while let Some(at) = left.find('%') {
            out.push_str(&left[..at]);
            let rest = &left[at + 1..];
            let (put, used) = match rest.as_bytes().first() {
                Some(b'h') => (alias, 1),
                Some(b'%') => ("%", 1),
                _ => ("%", 0),
            };
            out.push_str(put);
            left = &rest[used..];
        }
        out + left
    }

    // Takes what ``lines`` say of ``alias``. ``within``: whether what the lines stand in applies (None: not known),
    // which each block of theirs needs too.
    fn read(
        &mut self,
        lines: &[Line],
        alias: &str,
        within: Option<bool>,
        depth: usize,
    ) -> PyResult<()> {
        let depth = below(depth)?;
        let mut on = within;
        for line in lines {
            match line.word {
                "host" => {
                    let is = fits(alias, line.words.iter().map(String::as_str));
                    on = if is { within } else { Some(false) };
                    if line.words.iter().any(|w| w == alias) {
                        match on {
                            Some(true) => self.named = true,
                            Some(false) => {}
                            None => self.unsure = true,
                        }
                    }
                }
                "match" => {
                    let hit = matching(&line.words, alias, &self.address(alias));
                    on = match (within, hit) {
                        (Some(false), _) | (_, Some(false)) => Some(false),
                        (Some(true), Some(true)) => Some(true),
                        _ => None,
                    };
                }
                "include" => {
                    for inner in &line.files {
                        self.read(inner, alias, on, depth)?;
                    }
                }
                word if on != Some(false) && self.get(of(word)).is_none() => {
                    if on.is_none() {
                        self.unsure = true;
                    } else {
                        self.said.push((of(word), line.words[0].clone()));
                    }
                }
                _ => {}
            }
        }
        Ok(())
    }
}

// Adds every name the Host entries of ``lines`` give that is one machine, not a pattern, in order.
fn names<'a>(lines: &'a [Line], out: &mut IndexSet<&'a str>) {
    for line in lines {
        if line.word == "host" {
            let plain = |w: &&str| !w.contains(['*', '?', '!']);
            out.extend(line.words.iter().map(String::as_str).filter(plain));
        }
        for inner in &line.files {
            names(inner, out);
        }
    }
}

// Returns: ``lines`` as Python has them: [(keyword, its words)], an Include's words being the same of each file.
fn told<'py>(py: Python<'py>, lines: &[Line]) -> PyResult<Bound<'py, PyList>> {
    let out = PyList::empty(py);
    for line in lines {
        let words = if line.word == "include" {
            let inner = line.files.iter().map(|f| told(py, f));
            PyList::new(py, inner.collect::<PyResult<Vec<_>>>()?)?
        } else {
            PyList::new(py, &line.words)?
        };
        out.append(PyTuple::new(
            py,
            [line.word.into_pyobject(py)?.into_any(), words.into_any()],
        )?)?;
    }
    Ok(out)
}

// Returns: The lines of settings file ``path`` that are looked at (told).
#[pyfunction(name = "lines")]
fn python_lines(py: Python<'_>, path: PathBuf) -> PyResult<Bound<'_, PyList>> {
    told(py, &lines(py, &path, &mut Vec::new())?)
}

// Returns: Each computer that settings file ``path`` names and that is reached by its address alone, in the file's
//   order: (the Host entry's name, its address, its user, its port), "" for a user or port the settings do not say.
// Errors: ValueError for a file ssh would refuse; OSError when it cannot be read.
#[pyfunction]
fn reached(py: Python<'_>, path: PathBuf) -> PyResult<Vec<(String, String, String, String)>> {
    let read = lines(py, &path, &mut Vec::new())?;
    let mut all = IndexSet::new();
    names(&read, &mut all);
    let mut out = Vec::new();
    for name in all {
        let mut got = Got::default();
        got.read(&read, name, Some(true), 0)?;
        if !got.named || got.unsure || [got.get("way"), got.get("alias")].contains(&Some("set")) {
            continue;
        }
        let say = |what| got.get(what).unwrap_or("").to_owned();
        out.push((name.into(), got.address(name), say("user"), say("port")));
    }
    Ok(out)
}

// What harness/machines/ssh_config.py calls.
#[pymodule(name = "ssh_config")]
pub mod part {
    #[pymodule_export]
    use super::{python_lines, reached};
}
