// harness/platform/shared/native/src/runtime/licences.rs
// Purpose: What an installed tools folder says of its licences, held to Haskap's policy: each Python distribution's
//   declared licence (or the one its texts are), plain copyleft texts, and the native libraries there and those
//   they need, read from the files themselves (only the parts of a program that name them). Nothing is run.
// Used by: harness/platform/shared/native/src/lib.rs, for harness/runtime/licences.py.

use std::collections::{BTreeSet, HashMap};
use std::fs::{self, File};
use std::io::{self, Read, Seek, SeekFrom};
use std::path::{Path, PathBuf};
use std::sync::LazyLock;

use pyo3::exceptions::PyOverflowError;
use pyo3::prelude::*;
use pyo3::types::PyDict;

use crate::data::some;
use crate::disk::Pattern;
use crate::files::{self, named};
use crate::py::{Text, joined};
use crate::pyre::{self, Lazy, Re};

type Names = BTreeSet<String>;

// The licence policy (config/licences.yaml), as far as a folder is held to it.
struct Policy {
    // Licences allowed as they are, and those allowed only beside one of others.
    allowed: Names,
    strong: HashMap<String, Vec<String>>,
    aliases: HashMap<String, String>,
    // The names of native libraries that are allowed whatever is blocked, and that are blocked.
    native_allow: Vec<Pattern>,
    native_block: Vec<Pattern>,
    // The words, all of them, that make a text a licence's; and those that make a GPL text a permitted one.
    marks: Vec<(String, Vec<String>)>,
    exceptions: Vec<String>,
}

impl Policy {
    fn of(policy: &Bound<'_, PyDict>) -> PyResult<Self> {
        let list = |key: &str| -> PyResult<Vec<String>> {
            some(policy, key)?.map_or(Ok(Vec::new()), |v| v.extract())
        };
        let mut allowed = Names::new();
        for key in ["permissive", "upstream_separate", "exceptions"] {
            allowed.extend(list(key)?);
        }
        let mut strong = HashMap::new();
        if let Some(rows) = some(policy, "strong_with_exception")? {
            for (licence, beside) in rows.cast::<PyDict>()?.iter() {
                let beside: Option<Vec<String>> = beside.extract()?;
                strong.insert(licence.extract()?, beside.unwrap_or_default());
            }
        }
        let mut marks = Vec::new();
        if let Some(rows) = some(policy, "text_identifiers")? {
            for (licence, words) in rows.cast::<PyDict>()?.iter() {
                let words: Vec<String> = words.extract()?;
                let words = words.iter().map(|w| pyre::casefold(w)).collect();
                marks.push((licence.extract()?, words));
            }
        }
        Ok(Policy {
            allowed,
            strong,
            aliases: some(policy, "aliases")?.map_or(Ok(HashMap::new()), |v| v.extract())?,
            native_allow: list("native_allow")?
                .iter()
                .map(|p| Pattern::new(p))
                .collect(),
            native_block: list("native_block")?
                .iter()
                .map(|p| Pattern::new(&pyre::lower(p)))
                .collect(),
            marks,
            exceptions: list("text_exceptions")?
                .iter()
                .map(|w| pyre::casefold(w))
                .collect(),
        })
    }

    // Returns: Those of the licences ``ids`` the policy does not allow; None when they are allowed, which no
    //   licence at all is not.
    fn refuses(&self, ids: &Names) -> Option<String> {
        let bad: Vec<&str> = ids
            .iter()
            .filter(|id| {
                let beside = self.strong.get(*id);
                !self.allowed.contains(*id)
                    && !beside.is_some_and(|b| b.iter().any(|x| ids.contains(x)))
            })
            .map(String::as_str)
            .collect();
        match (ids.is_empty(), bad.is_empty()) {
            (false, true) => None,
            (_, true) => Some("none".into()),
            _ => Some(bad.join(", ")),
        }
    }

    // Returns: Whether the native library ``name`` is blocked.
    fn blocks(&self, name: &str) -> bool {
        let is = |all: &[Pattern], name: &str| all.iter().any(|p| p.matches(name.as_bytes()));
        !is(&self.native_allow, name) && is(&self.native_block, &pyre::lower(name))
    }

    fn alias(&self, name: &str) -> String {
        self.aliases
            .get(name)
            .map_or(name, String::as_str)
            .to_owned()
    }

    // Returns: The licences a distribution's METADATA text declares.
    fn declared(&self, metadata: &str) -> Names {
        static EXPRESSION: Lazy = LazyLock::new(|| Re::new(r"^License-Expression:\s*(.+)$", "m"));
        static CLASSIFIER: Lazy =
            LazyLock::new(|| Re::new(r"^Classifier: License :: OSI Approved :: (.+)$", "m"));
        static FIELD: Lazy = LazyLock::new(|| Re::new(r"^License:\s*(.+)$", "m"));
        if let Some(found) = EXPRESSION.search(metadata) {
            return identifiers(pyre::strip(found.text(1)));
        }
        let found: Names = CLASSIFIER
            .all(metadata)
            .iter()
            .map(|m| self.alias(pyre::strip(m.text(1))))
            .collect();
        if !found.is_empty() {
            return found;
        }
        let field = FIELD.search(metadata);
        identifiers(&self.alias(pyre::strip(field.as_ref().map_or("", |m| m.text(1)))))
    }
}

// Returns: The licences of the expression ``text``, without its operators and brackets.
fn identifiers(text: &str) -> Names {
    let parts = text.split(|c| pyre::is_space(c) || c == '(' || c == ')');
    parts
        .filter(|p| !p.is_empty() && !matches!(&*p.to_uppercase(), "AND" | "OR" | "WITH"))
        .map(str::to_owned)
        .collect()
}

// Returns: The text of file ``path`` as Python's read_text(errors="replace") gives it.
fn text(path: &Path) -> io::Result<String> {
    let raw = fs::read(path)?;
    let text = String::from_utf8_lossy(&raw);
    if !text.contains('\r') {
        return Ok(text.into_owned());
    }
    Ok(text.replace("\r\n", "\n").replace('\r', "\n"))
}

// Something in a folder: where it is, and whether it is itself a folder.
struct Row {
    at: PathBuf,
    folder: bool,
}

// Returns: All that is in ``root`` and the folders in it, no link followed, in the order Python's rglob has them;
//   what cannot be listed is passed over.
fn all(root: &Path) -> Vec<Row> {
    let list = |at: &Path| -> Vec<Row> {
        let rows = fs::read_dir(at).and_then(|rows| {
            rows.map(|row| {
                let row = row?;
                Ok(Row {
                    at: row.path(),
                    folder: row.file_type().is_ok_and(|t| t.is_dir()),
                })
            })
            .collect::<io::Result<Vec<Row>>>()
        });
        rows.unwrap_or_default()
    };
    let mut out = list(root);
    // (A folder's own folders come one after the other, and then those in the first of them.)
    let folders = |rows: &[Row]| -> Vec<PathBuf> {
        let dirs = rows.iter().filter(|r| r.folder);
        dirs.map(|r| r.at.clone()).collect()
    };
    let mut left = vec![folders(&out)];
    while let Some(dirs) = left.pop() {
        let mut inner = Vec::new();
        for dir in dirs {
            let rows = list(&dir);
            inner.push(folders(&rows));
            out.extend(rows);
        }
        left.extend(inner.into_iter().rev());
    }
    out
}

// Returns: The folders of the distributions among ``rows``, sorted.
fn distributions(rows: &[Row]) -> Vec<&Path> {
    let is = |at: &&Path| {
        let name = at.file_name().unwrap_or_default().to_string_lossy();
        let end = name.len().saturating_sub(".dist-info".len());
        let end = name.get(end..).unwrap_or("");
        end == ".dist-info" || (cfg!(windows) && end.eq_ignore_ascii_case(".dist-info"))
    };
    let mut out: Vec<&Path> = rows.iter().map(|r| &*r.at).filter(is).collect();
    out.sort();
    out
}

fn is_named(path: &Path, name: &str) -> bool {
    path.file_name().is_some_and(|n| n == name)
}

// Returns: The licences of the distribution whose folder is ``dist`` (from its texts when it declares none), and its
//   files but its RECORD, sorted.
fn distribution(dist: &Path, policy: &Policy) -> io::Result<(Names, Vec<PathBuf>)> {
    let mut ids = policy.declared(&text(&dist.join("METADATA"))?);
    let mut own: Vec<PathBuf> = all(dist)
        .into_iter()
        .map(|r| r.at)
        .filter(|p| p.is_file() && !is_named(p, "RECORD"))
        .collect();
    own.sort();
    if ids.is_empty() {
        for path in own.iter().filter(|p| !is_named(p, "METADATA")) {
            let folded = pyre::casefold(&text(path)?);
            for (id, words) in &policy.marks {
                if words.iter().all(|w| folded.contains(w.as_str())) {
                    ids.insert(id.clone());
                }
            }
        }
    }
    Ok((ids, own))
}

// Returns: What is wrong with licence text ``text``, "" for nothing.
fn text_problem(text: &str, policy: &Policy) -> &'static str {
    let folded = pyre::casefold(text);
    let has = |title: &str| {
        folded
            .split('\n')
            .any(|line| line.contains(title) && pyre::strip(line) == title)
    };
    if has("gnu affero general public license") {
        return " holds a GNU AFFERO GENERAL PUBLIC LICENSE text";
    }
    let excepted = || {
        policy
            .exceptions
            .iter()
            .any(|w| folded.contains(w.as_str()))
    };
    if has("gnu general public license") && !excepted() {
        return " holds a GNU GENERAL PUBLIC LICENSE text without a permitted exception";
    }
    ""
}

// Why a program's own tables could not be read.
enum Unread {
    // They are not sound, or end too early.
    Broken,
    // They point further than any file reaches.
    TooFar,
}

impl From<io::Error> for Unread {
    fn from(_: io::Error) -> Self {
        Unread::Broken
    }
}

// Returns: The ``N`` bytes of ``file`` at ``at``.
fn bytes<const N: usize>(file: &mut File, at: u128) -> Result<[u8; N], Unread> {
    let at = i64::try_from(at).map_err(|_| Unread::TooFar)?;
    file.seek(SeekFrom::Start(at.unsigned_abs()))?;
    let mut out = [0; N];
    file.read_exact(&mut out)?;
    Ok(out)
}

fn number(of: &[u8], at: usize, len: usize) -> u64 {
    let part = of.get(at..at + len).unwrap_or(&[]);
    part.iter().rev().fold(0, |n, b| n << 8 | u64::from(*b))
}

// Returns: The libraries the program or library at ``path`` needs (its DT_NEEDED); none when it is no 64-bit
//   little-endian ELF file, cannot be read or its tables are broken.
fn needed(path: &Path) -> Result<Vec<String>, Unread> {
    let Ok(mut file) = files::open(path) else {
        return Ok(Vec::new());
    };
    let Ok(head) = bytes::<64>(&mut file, 0) else {
        return Ok(Vec::new());
    };
    if &head[..4] != b"\x7fELF" || head[4] != 2 || head[5] != 1 {
        return Ok(Vec::new());
    }
    let (first, size) = (
        u128::from(number(&head, 0x28, 8)),
        number(&head, 0x3A, 2) as u128,
    );
    let mut sections = Vec::new();
    for i in 0..number(&head, 0x3C, 2) {
        sections.push(bytes::<64>(&mut file, first + u128::from(i) * size)?);
    }
    let mut out = Vec::new();
    // (Where a section's content begins and how long it is.)
    let place = |s: &[u8]| (u128::from(number(s, 24, 8)), u128::from(number(s, 32, 8)));
    for section in sections.iter().filter(|s| number(*s, 4, 4) == 6) {
        let names = sections.get(number(section, 40, 4) as usize);
        let (names, _) = place(names.ok_or(Unread::Broken)?);
        let (start, long) = place(section);
        let mut at = start;
        while at < start + long {
            let row = bytes::<16>(&mut file, at)?;
            match number(&row, 0, 8) {
                0 => break,
                1 => out.push(word(&mut file, names + u128::from(number(&row, 8, 8)))?),
                _ => {}
            }
            at += 16;
        }
    }
    Ok(out)
}

// Returns: The text of ``file`` at ``at``, up to a zero byte.
fn word(file: &mut File, at: u128) -> Result<String, Unread> {
    let at = u64::try_from(at).map_err(|_| Unread::Broken)?;
    file.seek(SeekFrom::Start(at))?;
    let mut out = Vec::new();
    let mut part = [0; 256];
    loop {
        let n = file.read(&mut part)?;
        if n == 0 {
            return Err(Unread::Broken);
        }
        if let Some(end) = part[..n].iter().position(|b| *b == 0) {
            out.extend(&part[..end]);
            return Ok(String::from_utf8_lossy(&out).into_owned());
        }
        out.extend(&part[..n]);
    }
}

// Returns: ``path`` as it is said, from ``home``.
fn below(home: &Path, path: &Path) -> Text {
    named(path.strip_prefix(home).unwrap_or(path).as_os_str())
}

fn unlicensed(who: Text, bad: &str) -> Text {
    let end = ", which is outside the declared policy";
    joined(&[&who, &" declares the licence ", &bad, &end])
}

// Returns: What is wrong with the native library or program at ``path``, called ``name``: that it is blocked, and each
//   blocked library it needs.
fn library_problems(path: &Path, name: &str, policy: &Policy) -> Result<Vec<String>, Unread> {
    let before = |name: &str| name.split(".so").next().unwrap_or("").to_owned();
    let shared = name.contains(".so");
    // (Its ending as Python's Path.suffix has it.)
    let ending = match name.rfind('.') {
        Some(at) if 0 < at && at < name.len() - 1 => &name[at..],
        _ => "",
    };
    let mut out = Vec::new();
    if (shared || matches!(ending, ".a" | "")) && policy.blocks(&before(name)) {
        out.push(" is a native library outside the declared policy".into());
    }
    if shared || matches!(ending, "" | ".node") {
        let needs = match needed(path) {
            Err(Unread::Broken) => Vec::new(),
            needs => needs?,
        };
        for library in needs.iter().filter(|l| policy.blocks(&before(l))) {
            out.push(format!(
                " needs {library}, which is outside the declared policy"
            ));
        }
    }
    Ok(out)
}

// Returns: One exact problem for each thing in folder ``home`` that ``policy`` does not allow, the viewer's packages
//   ``viewer`` (name, declared licence) last. Errors: OSError when a licence text cannot be read.
#[pyfunction]
fn scan(
    py: Python<'_>,
    home: PathBuf,
    viewer: Vec<(Text, String)>,
    policy: &Bound<'_, PyDict>,
) -> PyResult<Vec<Text>> {
    let policy = Policy::of(policy)?;
    let work = || -> Result<Vec<Text>, Result<(io::Error, PathBuf), Unread>> {
        let mut out = Vec::new();
        let rows = all(&home);
        for dist in distributions(&rows) {
            let who = || named(dist.file_name().unwrap_or_default());
            let Ok((ids, own)) = distribution(dist, &policy) else {
                out.push(joined(&[&who(), &" has no readable METADATA"]));
                continue;
            };
            if let Some(bad) = policy.refuses(&ids) {
                out.push(unlicensed(who(), &bad));
            }
            for path in own.iter().filter(|p| !is_named(p, "METADATA")) {
                let text = text(path).map_err(|e| Ok((e, path.clone())))?;
                let problem = text_problem(&text, &policy);
                if !problem.is_empty() {
                    out.push(joined(&[&below(&home, path), &problem]));
                }
            }
        }
        for row in rows.iter().filter(|r| !r.folder) {
            let own = fs::symlink_metadata(&row.at).is_ok_and(|is| is.is_file());
            if !own {
                continue;
            }
            let name = named(row.at.file_name().unwrap_or_default());
            for problem in library_problems(&row.at, &name.seen(), &policy).map_err(Err)? {
                out.push(joined(&[&below(&home, &row.at), &problem]));
            }
        }
        for (name, licence) in viewer {
            if let Some(bad) = policy.refuses(&identifiers(&licence)) {
                out.push(unlicensed(joined(&[&"the viewer package ", &name]), &bad));
            }
        }
        Ok(out)
    };
    py.detach(work).map_err(|e| match e {
        Ok((e, path)) => files::raised(py, &e, &path),
        Err(_) => PyOverflowError::new_err("Python int too large to convert to C ssize_t"),
    })
}

// Returns: The distributions installed in folder ``home``, sorted: (name, its licences, its files as paths there).
// Errors: OSError when one's METADATA cannot be read.
#[pyfunction]
fn components(
    py: Python<'_>,
    home: PathBuf,
    policy: &Bound<'_, PyDict>,
) -> PyResult<Vec<(Text, Names, Vec<Text>)>> {
    let policy = Policy::of(policy)?;
    let work = || -> Result<_, (io::Error, PathBuf)> {
        let mut out = Vec::new();
        for dist in distributions(&all(&home)) {
            let (ids, own) = distribution(dist, &policy).map_err(|e| (e, dist.join("METADATA")))?;
            let name = named(dist.file_name().unwrap_or_default());
            let own_name = name.as_ref();
            let name = Text::part(own_name.strip_suffix(b".dist-info").unwrap_or(own_name));
            out.push((name, ids, own.iter().map(|p| slashed(&home, p)).collect()));
        }
        Ok(out)
    };
    py.detach(work)
        .map_err(|(e, path)| files::raised(py, &e, &path))
}

// Returns: ``path`` from ``home``, with "/" between its names.
fn slashed(home: &Path, path: &Path) -> Text {
    let mut out = Text::default();
    for part in path.strip_prefix(home).unwrap_or(path).components() {
        if !out.is_empty() {
            out.push("/");
        }
        out.push(named(part.as_os_str()));
    }
    out
}

// Returns: The files in folder ``at`` and below, sorted, as paths from ``home``.
#[pyfunction]
fn texts(py: Python<'_>, home: PathBuf, at: PathBuf) -> Vec<Text> {
    py.detach(|| {
        let mut own: Vec<PathBuf> = all(&at)
            .into_iter()
            .map(|r| r.at)
            .filter(|p| p.is_file())
            .collect();
        own.sort();
        own.iter().map(|p| slashed(&home, p)).collect()
    })
}

// Returns: The licences of the expression ``text``.
#[pyfunction(name = "identifiers")]
fn python_identifiers(text: String) -> Names {
    identifiers(&text)
}

// What harness/runtime/licences.py calls.
#[pymodule(name = "licences")]
pub mod part {
    #[pymodule_export]
    use super::{components, python_identifiers, scan, texts};
}
