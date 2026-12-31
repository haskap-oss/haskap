// harness/platform/shared/native/src/entries/packs.rs
// Purpose: The Markdown files a skill pack offers, read: the front matter of a skill, an agent or a slash
//   command, what a skill without one is given, the text after it, the commands of a plugin's folder, and what
//   in its agents and commands does not hold up. A pack may have over a thousand of them, and each launch
//   reads them.
// Used by: harness/entries/packs.py, through harness/platform/shared/native/src/lib.rs.

use std::collections::{HashMap, HashSet};
use std::ffi::{OsStr, OsString};
use std::fs;
use std::path::{Path, PathBuf};
use std::sync::LazyLock;

use pyo3::prelude::*;
use pyo3::types::{PyDict, PyList, PyString};
use regex::Regex;

use crate::model::value::Texts;
use crate::model::yaml;
use crate::py::{Text, is_space};

// A note about a folder of agents or commands, which is neither.
pub const READ_ME: &str = "README.md";
// The most characters of a derived description, and of a derived name.
pub const DESCRIPTION: usize = 1024;
const NAME: usize = 64;
// A skill's name as Claude Code takes it: lower-case letters, digits and hyphens.
pub const PLAIN: &str = "[a-z0-9]+(?:-[a-z0-9]+)*";

fn is_plain(name: &str) -> bool {
    static MADE: LazyLock<Regex> =
        LazyLock::new(|| Regex::new(&format!("^(?:{PLAIN})$")).expect("a pattern of our own"));
    MADE.is_match(name)
}

// Returns: ``name`` as Python has a file's name (os.fsdecode).
fn name_of(name: &OsStr) -> Text {
    let mut out = Text::default();
    for part in name.as_encoded_bytes().utf8_chunks() {
        out.push(part.valid());
        for b in part.invalid() {
            // (What is no text is the half of a pair U+DC00 + the byte.)
            out.push([0xed, 0xb0 | (b >> 6), 0x80 | (b & 0x3f)]);
        }
    }
    out
}

fn pushed(parts: &[&[u8]]) -> Text {
    let mut out = Text::default();
    for p in parts {
        out.push(p);
    }
    out
}

// Returns: ``bytes`` as Python's text files give it: each end of a line one "\n".
pub fn text_of(bytes: &[u8]) -> String {
    let text = String::from_utf8_lossy(bytes);
    if text.contains('\r') {
        text.replace("\r\n", "\n").replace('\r', "\n")
    } else {
        text.into_owned()
    }
}

// Returns: What file ``path`` holds. Errors: Python's own OSError.
fn read(py: Python<'_>, path: &Path) -> PyResult<Vec<u8>> {
    match py.detach(|| fs::read(path)) {
        Ok(got) => Ok(got),
        Err(_) => py
            .import("pathlib")?
            .call_method1("Path", (path,))?
            .call_method0("read_bytes")?
            .extract(),
    }
}

// A Markdown file's front matter: the mapping between its first two "---" lines, at its very start.
type Front<'py> = Option<Bound<'py, PyDict>>;

// Returns: The front matter of ``text``; None when it has none, or it does not read as a mapping.
pub fn front_of<'py>(py: Python<'py>, text: &str) -> PyResult<Front<'py>> {
    let Some((head, _)) = text.strip_prefix("---").and_then(|t| t.split_once("\n---")) else {
        return Ok(None);
    };
    let data = match yaml::read(head, &mut Texts::default()) {
        Some(made) => made.object(py)?,
        None => {
            let yaml = py.import("yaml")?;
            match yaml.call_method1("safe_load", (head,)) {
                Ok(made) => made,
                Err(e) if e.matches(py, yaml.getattr("YAMLError")?)? => return Ok(None),
                Err(e) => return Err(e),
            }
        }
    };
    Ok(data.cast_into().ok())
}

pub fn front<'py>(py: Python<'py>, path: &Path) -> PyResult<Front<'py>> {
    front_of(py, &text_of(&read(py, path)?))
}

// Returns: Whether ``fm`` names its skill and says when to use it.
pub fn is_told(fm: &Bound<'_, PyDict>) -> PyResult<bool> {
    Ok(truthy(fm, "name")? && says(fm)?)
}

pub fn truthy(fm: &Bound<'_, PyDict>, key: &str) -> PyResult<bool> {
    fm.get_item(key)?.map_or(Ok(false), |v| v.is_truthy())
}

// Returns: Whether ``str(fm.get("description") or "").strip()`` holds something.
fn says(fm: &Bound<'_, PyDict>) -> PyResult<bool> {
    let Some(v) = fm.get_item("description")? else {
        return Ok(false);
    };
    Ok(v.is_truthy()? && !v.str()?.call_method0("strip")?.is_empty()?)
}

// Returns: The name and description a SKILL.md ``text`` without front matter is given: the name its first
//   heading makes, and the first paragraph after it that is no heading, code or comment; None without either.
pub fn derived(text: &str) -> Option<(String, String)> {
    // (The lines str.splitlines() gives.)
    let ends =
        |c: char| matches!(c, '\n'..='\r' | '\x1c'..='\x1e' | '\u{85}' | '\u{2028}' | '\u{2029}');
    let text = text.replace("\r\n", "\n");
    let all: Vec<&str> = text.split(ends).collect();
    let is_head = |line: &&str| {
        let rest = line.strip_prefix('#').unwrap_or_default();
        rest.starts_with(is_space) && !rest.trim_matches(is_space).is_empty()
    };
    let head = all.iter().position(is_head)?;
    let title = all[head].trim_start_matches('#').trim_matches(is_space);
    let mut name = String::new();
    for c in title.to_lowercase().chars() {
        if c.is_ascii_lowercase() || c.is_ascii_digit() {
            name.push(c);
        } else if !name.ends_with('-') {
            name.push('-');
        }
    }
    let name = name.trim_matches('-');
    let rest = all[head + 1..].join("\n");
    let said = |p: &&str| {
        let p = p.trim_start_matches(is_space);
        !p.is_empty() && !["#", "```", "<!--"].iter().any(|s| p.starts_with(s))
    };
    let para = rest.split("\n\n").find(said)?;
    let words: Vec<&str> = crate::py::words(para).collect();
    let words = words.join(" ");
    let description = crate::py::cut(&words, DESCRIPTION);
    let name = &name[..name.len().min(NAME)];
    (!name.is_empty()).then(|| (name.into(), description.into()))
}

// Returns: ``text`` (a Markdown file's) after its front matter.
pub fn body(text: &str) -> &str {
    let end = text.strip_prefix("---").and_then(|t| t.find("\n---"));
    end.map_or(text, |i| text[i + 7..].trim_start_matches('\n'))
}

// Returns: A line that says ``fm`` sets keys besides ``keys`` ("['hooks']"), None when it sets none.
fn extra(fm: &Front<'_>, keys: &HashSet<String>) -> PyResult<Option<Text>> {
    let Some(fm) = fm else { return Ok(None) };
    let more = PyList::empty(fm.py());
    for k in fm.keys() {
        let ours = k.extract::<String>().is_ok_and(|k| keys.contains(&k));
        if !ours {
            more.append(k)?;
        }
    }
    if more.is_empty() {
        return Ok(None);
    }
    more.sort()?;
    Ok(Some(more.repr()?.extract()?))
}

pub fn is_markdown(name: &Text) -> bool {
    name.ends_with(".md") && name.as_ref().len() > 3
}

fn is_link(path: &Path) -> bool {
    fs::symlink_metadata(path).is_ok_and(|m| m.file_type().is_symlink())
}

// Returns: A line for each agent file of ``files`` that does not hold up (``said`` names it): a Markdown file
//   with a name, a description, only ``keys``, and no model of its own unless ``any_model``. One whose front
//   matter does not read is sound: Claude Code gives it nothing.
fn agent_problems(
    py: Python<'_>,
    files: &[PathBuf],
    said: &Text,
    any_model: bool,
    keys: &HashSet<String>,
) -> PyResult<Vec<Text>> {
    let mut out = Vec::new();
    for f in files {
        let name = name_of(f.file_name().unwrap_or_default());
        if name.is(READ_ME) {
            continue;
        }
        let mut say = |what: &[&[u8]]| {
            let mut line = pushed(&[said.as_ref(), b" ", name.as_ref(), b": "]);
            for w in what {
                line.push(w);
            }
            out.push(line);
        };
        if !is_markdown(&name) || !f.is_file() || is_link(f) {
            say(&[b"not a Markdown file"]);
            continue;
        }
        let fm = front(py, f)?;
        let Some(own) = &fm else { continue };
        if let Some(more) = extra(&fm, keys)? {
            say(&[b"its front matter sets ", more.as_ref()]);
        }
        if !is_told(own)? {
            say(&[b"it has no name or description"]);
        }
        if !any_model
            && let Some(model) = own.get_item("model")?
            && !model.eq("inherit")?
        {
            let model: Text = model.repr()?.extract()?;
            say(&[b"it picks its own model (", model.as_ref(), b")"]);
        }
    }
    Ok(out)
}

// A slash command: its name after its plugin's ("spec:create"), and its file, by the names of its folders and
// its own below the commands folder.
struct Command {
    name: Text,
    parts: Vec<Text>,
    path: PathBuf,
}

// Returns: What folder ``at`` holds. Errors: Python's own OSError.
fn held(py: Python<'_>, at: &Path) -> PyResult<Vec<OsString>> {
    let read = || fs::read_dir(at)?.map(|e| Ok(e?.file_name())).collect();
    match read() {
        Ok(all) => Ok(all),
        Err(std::io::Error { .. }) => py.import("os")?.call_method1("listdir", (at,))?.extract(),
    }
}

// Returns: The slash commands in ``folder`` at any depth, in the order of their names: each Markdown file, no
//   link followed. Its front matter's name, where that is a plain one, stands in place of its file's.
fn commands(py: Python<'_>, folder: &Path) -> PyResult<Vec<Command>> {
    let mut out = Vec::new();
    let mut left: Vec<(PathBuf, Vec<Text>)> = vec![(folder.into(), Vec::new())];
    while let Some((at, above)) = left.pop() {
        for own in held(py, &at)? {
            let path = at.join(&own);
            let name = name_of(&own);
            if name.is(READ_ME) || is_link(&path) {
                continue;
            }
            let parts = [&above[..], std::slice::from_ref(&name)].concat();
            if path.is_dir() {
                left.push((path, parts));
            } else if is_markdown(&name) && path.is_file() {
                let fm = front(py, &path)?;
                let given = fm.map_or(Ok(None), |fm| fm.get_item("name"))?;
                let given = given.and_then(|g| g.cast_into::<PyString>().ok());
                let given = given.and_then(|g| g.extract::<String>().ok());
                let stem = Text::part(&name.as_ref()[..name.as_ref().len() - 3]);
                let mut full = Text::default();
                for p in &above {
                    full.push(p);
                    full.push(":");
                }
                full.push(given.filter(|g| is_plain(g)).map_or(stem, Text::from));
                out.push(Command {
                    name: full,
                    parts,
                    path,
                });
            }
        }
    }
    out.sort_by(|a, b| (&a.name, &a.parts).cmp(&(&b.name, &b.parts)));
    Ok(out)
}

// Returns: ``parts`` as one path.
fn joined(parts: &[Text]) -> Text {
    let mut out = Text::default();
    for (i, p) in parts.iter().enumerate() {
        if i > 0 {
            out.push(std::path::MAIN_SEPARATOR_STR);
        }
        out.push(p);
    }
    out
}

// Returns: The links in ``folder`` at any depth, none followed, by their paths below it, in order.
fn links(folder: &Path) -> Vec<Text> {
    let mut out = Vec::new();
    let mut left: Vec<(PathBuf, Vec<Text>)> = vec![(folder.into(), Vec::new())];
    while let Some((at, above)) = left.pop() {
        // (A folder that cannot be read has none, as os.walk passes it over.)
        for entry in fs::read_dir(at).into_iter().flatten().flatten() {
            let Ok(kind) = entry.file_type() else {
                continue;
            };
            let parts = [&above[..], &[name_of(&entry.file_name())]].concat();
            if kind.is_symlink() {
                out.push(joined(&parts));
            } else if kind.is_dir() {
                left.push((entry.path(), parts));
            }
        }
    }
    out.sort();
    out
}

// Returns: A line for each slash command in ``folder`` that does not hold up (``said`` names it): a link, two of
//   one name, or front matter with more than ``keys``.
fn command_problems(
    py: Python<'_>,
    folder: &Path,
    said: &Text,
    keys: &HashSet<String>,
) -> PyResult<Vec<Text>> {
    let said = said.as_ref();
    let linked = links(folder);
    let line = |rel: &Text| pushed(&[said, b" ", rel.as_ref(), b": a link, not a file"]);
    let mut out: Vec<Text> = linked.iter().map(line).collect();
    let mut names: HashMap<Text, Text> = HashMap::new();
    for c in commands(py, folder)? {
        let rel = joined(&c.parts);
        if let Some(other) = names.insert(c.name.clone(), rel.clone()) {
            let both: [&[u8]; 7] = [
                said,
                b"s ",
                other.as_ref(),
                b" and ",
                rel.as_ref(),
                b" are both ",
                c.name.as_ref(),
            ];
            out.push(pushed(&both));
        }
        if let Some(more) = extra(&front(py, &c.path)?, keys)? {
            let sets: [&[u8]; 5] = [
                said,
                b" ",
                rel.as_ref(),
                b": its front matter sets ",
                more.as_ref(),
            ];
            out.push(pushed(&sets));
        }
    }
    Ok(out)
}

#[pymodule(submodule, name = "packs")]
pub mod part {
    use super::*;

    #[pymodule_init]
    fn init(module: &Bound<'_, PyModule>) -> PyResult<()> {
        module.add("READ_ME", READ_ME)?;
        module.add("DESCRIPTION", DESCRIPTION)?;
        module.add("PLAIN", PLAIN)
    }

    // Returns: (the front matter of the Markdown file ``path``, {} without one; whether it has one that reads).
    #[pyfunction]
    fn front(py: Python<'_>, path: PathBuf) -> PyResult<(Bound<'_, PyDict>, bool)> {
        let got = super::front(py, &path)?;
        let reads = got.is_some();
        Ok((got.unwrap_or_else(|| PyDict::new(py)), reads))
    }

    // Returns: Which of the skills in ``folders`` have a SKILL.md that names and describes them itself.
    // Errors: OSError for one that cannot be read.
    #[pyfunction]
    fn told(py: Python<'_>, folders: Vec<PathBuf>) -> PyResult<Vec<bool>> {
        let is = |f: PathBuf| {
            super::front(py, &f.join("SKILL.md"))?.map_or(Ok(false), |fm| is_told(&fm))
        };
        folders.into_iter().map(is).collect()
    }

    #[pyfunction]
    fn derived<'py>(py: Python<'py>, text: &str) -> PyResult<Bound<'py, PyDict>> {
        let out = PyDict::new(py);
        if let Some((name, description)) = super::derived(text) {
            out.set_item("name", name)?;
            out.set_item("description", description)?;
        }
        Ok(out)
    }

    // Returns: The text of the Markdown file ``path`` after its front matter, "" when it cannot be read.
    #[pyfunction]
    fn body(path: PathBuf) -> String {
        let sound = fs::read(path)
            .ok()
            .filter(|b| std::str::from_utf8(b).is_ok());
        sound.map_or(String::new(), |b| super::body(&text_of(&b)).into())
    }

    #[pyfunction]
    fn agent_problems(
        py: Python<'_>,
        files: Vec<PathBuf>,
        said: Text,
        any_model: bool,
        keys: HashSet<String>,
    ) -> PyResult<Vec<Text>> {
        super::agent_problems(py, &files, &said, any_model, &keys)
    }

    // Returns: The slash commands in ``folder``, each (its name, its file).
    #[pyfunction]
    fn commands(py: Python<'_>, folder: PathBuf) -> PyResult<Vec<(Text, PathBuf)>> {
        let found = super::commands(py, &folder)?;
        Ok(found.into_iter().map(|c| (c.name, c.path)).collect())
    }

    #[pyfunction]
    fn command_problems(
        py: Python<'_>,
        folder: PathBuf,
        said: Text,
        keys: HashSet<String>,
    ) -> PyResult<Vec<Text>> {
        super::command_problems(py, &folder, &said, &keys)
    }
}
