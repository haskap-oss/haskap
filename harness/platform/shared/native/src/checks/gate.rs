// harness/platform/shared/native/src/checks/gate.rs
// Purpose: The path rules of the approval gate: a changed file's path in one spelling, the denylist's globs, the
//   protected inputs, and what is outside the declared files. Fail-closed: an ambiguous glob matches (blocks).
// Used by: harness/checks/gate.py.

use std::borrow::Cow;
use std::collections::{HashMap, HashSet};
use std::sync::{Arc, LazyLock, Mutex};

use pyo3::exceptions::PyValueError;
use pyo3::prelude::*;
use unicode_normalization::UnicodeNormalization;

use crate::pyre::{Halves, Re, casefold, escaped, strip};

// Returns: The pattern (Python's re) of the gitignore-style glob ``glob``: `**` crosses directory separators, `*`
//   and `?` do not, a pattern without "/" matches at any depth, and a trailing "/**" also matches the directory
//   itself. "[ab]" is one of the characters in it, and also just what it says: a file can have that name. Each choice
//   errs toward blocking. It is read with "s": a name may have a line feed in it.
fn pattern(glob: &str) -> String {
    let glob = strip(glob).replace('\\', "/");
    let anywhere = !glob.trim_end_matches('/').contains('/');
    let (mut out, mut rest) = (String::new(), glob.as_str());
    while let Some(c) = rest.chars().next() {
        if let Some(more) = rest.strip_prefix("**/") {
            out.push_str("(?:.*/)?");
            rest = more;
            continue;
        }
        if let Some(more) = rest.strip_prefix("**") {
            out.push_str(".*");
            rest = more;
            continue;
        }
        match c {
            '*' => out.push_str("[^/]*"),
            '?' => out.push_str("[^/]"),
            '[' if let Some((class, more)) = class(rest) => {
                out.push_str(&class);
                rest = more;
                continue;
            }
            c => out.push_str(&escaped(c.encode_utf8(&mut [0; 4]))),
        }
        rest = &rest[c.len_utf8()..];
    }
    // (So a denylisted directory cannot be sidestepped by naming it bare. A glob that ends in two of them,
    // "**/**", loses the end of the first instead: it matches only what is in a folder.)
    if glob.ends_with("/**") {
        out.truncate(out.len() - "/.*".len());
        out.push_str("(?:/.*)?");
    }
    let prefix = if anywhere { "(?:.*/)?" } else { "" };
    // (Python's $ also stands before a line's end that closes the text.)
    format!(r"^{prefix}{out}\n?\Z")
}

// Returns: The pattern of the set of characters ``glob`` begins with ("[a-c]", "[!x]") or of the same text as it stands,
//   and what follows it; None where it begins with none.
fn class(glob: &str) -> Option<(String, &str)> {
    let inside = glob.strip_prefix('[')?;
    let (not, set) = match inside.strip_prefix(['!', '^']) {
        Some(set) => (true, set),
        None => (false, inside),
    };
    // (A "]" that comes first is one of the set.)
    let end = set.char_indices().skip(1).find(|(_, c)| *c == ']')?.0;
    let chars: Vec<char> = set[..end].chars().collect();
    if chars.contains(&'/') {
        return None;
    }
    let one = |c: char| escaped(c.encode_utf8(&mut [0; 4]));
    let (mut out, mut i) = (String::new(), 0);
    while i < chars.len() {
        if let [from, '-', to, ..] = chars[i..] {
            if from <= to {
                out.push_str(&format!("{}-{}", one(from), one(to)));
            }
            i += 3;
        } else {
            out.push_str(&one(chars[i]));
            i += 1;
        }
    }
    let more = &set[end + 1..];
    let same = escaped(&glob[..glob.len() - more.len()]);
    Some(match (not, out.is_empty()) {
        (true, _) => (format!("(?:{same}|[^/{out}])"), more),
        (false, false) => (format!("(?:{same}|[{out}])"), more),
        (false, true) => (same, more),
    })
}

// Returns: ``glob`` as what a path is held against, without case on purpose: on a case-insensitive filesystem
//   ".GITHUB" and ".github" are the same directory, and over-matching is the fail-closed direction: a false block
//   costs a run, a false pass ships.
// Errors: A glob that cannot be read, so none is ever left out.
fn matcher(glob: &str) -> Result<Arc<Re>, String> {
    static MADE: LazyLock<Mutex<HashMap<String, Arc<Re>>>> = LazyLock::new(Mutex::default);
    let mut made = MADE.lock().unwrap_or_else(|e| e.into_inner());
    if made.len() > 500 {
        made.clear();
    }
    if let Some(known) = made.get(glob) {
        return Ok(known.clone());
    }
    let new = Arc::new(Re::read(&pattern(glob), "is")?);
    made.insert(glob.into(), new.clone());
    Ok(new)
}

// Undoes git's C-quoting of a path (core.quotePath prints names with non-ASCII bytes, quotes or control characters
//   quoted, which would otherwise fall outside every pattern).
// Returns: The unquoted path; a path not wrapped in double quotes unchanged; invalid UTF-8 as the replacement
//   character.
fn unquoted(path: &str) -> String {
    let inside = path.strip_prefix('"').and_then(|p| p.strip_suffix('"'));
    let Some(body) = inside.map(str::as_bytes) else {
        return path.into();
    };
    let (mut out, mut i) = (vec![], 0);
    while let Some(c) = body.get(i) {
        let next = (*c == b'\\').then(|| body.get(i + 1)).flatten();
        if let Some(next) = next {
            let octal = body.get(i + 1..i + 4);
            if let Some(octal) = octal.filter(|o| o.iter().all(|d| (b'0'..=b'7').contains(d))) {
                let value = octal.iter().fold(0u32, |n, d| n * 8 + u32::from(d - b'0'));
                out.push((value & 0xff) as u8);
                i += 4;
                continue;
            }
            let escaped = match next {
                b'a' => Some(7),
                b'b' => Some(8),
                b't' => Some(9),
                b'n' => Some(10),
                b'v' => Some(11),
                b'f' => Some(12),
                b'r' => Some(13),
                b'"' | b'\\' => Some(*next),
                _ => None,
            };
            if let Some(escaped) = escaped {
                out.push(escaped);
                i += 2;
                continue;
            }
        }
        out.push(*c);
        i += 1;
    }
    String::from_utf8_lossy(&out).into_owned()
}

// Returns: A repository-relative path with git quoting, leading "./" and "/" removed and backslashes turned into
//   "/".
fn normalised(path: &str) -> String {
    let path = unquoted(strip(path)).replace('\\', "/");
    path.trim_start_matches("./").trim_start_matches('/').into()
}

// Returns: ``path`` in one spelling, relative to the repository: normalised, then "." and ".." parts resolved
//   (never above the top) and doubled or trailing "/" removed; "" for none.
fn canonical(path: &str) -> String {
    let path = normalised(path);
    let mut out: Vec<&str> = vec![];
    for part in path.split('/') {
        match part {
            "" | "." => {}
            ".." => {
                out.pop();
            }
            part => out.push(part),
        }
    }
    out.join("/")
}

// Returns: Whether ``path`` is ``entry`` or under it.
fn covers(entry: &str, path: &str) -> bool {
    let under = path.strip_prefix(entry);
    under.is_some_and(|rest| rest.is_empty() || rest.starts_with('/'))
}

// Returns: ``text`` in the one form paths are compared in: without case, and an accent written as part of its letter,
//   however it was typed or is stored.
fn same(text: &str) -> String {
    if text.is_ascii() {
        return text.to_ascii_lowercase();
    }
    let whole: String = text.nfc().collect();
    casefold(&whole).nfc().collect()
}

// What a run may not change: each entry as canonical (``names``), as it is compared, and its glob where it is one.
struct Kept {
    names: Vec<String>,
    same: Vec<String>,
    globs: Vec<Option<Arc<Re>>>,
    // The first entry each folder asked about is under by a glob (``names``' length for none).
    folders: HashMap<String, usize>,
    // The bytes of their names: a file deep down has many of them, and what is remembered is let go past FOLDERS.
    bytes: usize,
}

const FOLDERS: usize = 16 << 20;

impl Kept {
    // (One that names the project's own folder, "." or "/", is all of it; an empty one is none.)
    // Errors: matcher's.
    fn of(protected: &[String]) -> Result<Kept, String> {
        let (mut names, mut each, mut globs) = (vec![], vec![], vec![]);
        for entry in protected.iter().filter(|p| !strip(p).is_empty()) {
            let name = canonical(entry);
            let glob = name.contains(['*', '?', '[']).then(|| {
                let whole: String = name.nfc().collect();
                matcher(&whole)
            });
            globs.push(glob.transpose()?);
            each.push(same(&name));
            names.push(if name.is_empty() { ".".into() } else { name });
        }
        Ok(Kept {
            names,
            same: each,
            globs,
            folders: HashMap::new(),
            bytes: 0,
        })
    }

    // Returns: Whether entry ``at`` is for ``path`` (whole: an accent part of its letter) by its glob.
    fn globbed(&self, at: usize, path: &str) -> bool {
        self.globs[at]
            .as_ref()
            .is_some_and(|g| g.may_be_in(path) != Some(false))
    }

    // Returns: The first entry whose glob is for folder ``path`` or one it is in.
    fn folder(&mut self, path: &str) -> usize {
        if let Some(known) = self.folders.get(path) {
            return *known;
        }
        // (From the top down, so that no depth of folders is gone into.)
        let ends = path.match_indices('/').map(|(i, _)| i);
        let mut first = self.names.len();
        for end in ends.chain([path.len()]) {
            first = match self.folders.get(&path[..end]) {
                Some(known) => *known,
                None => {
                    let own = (0..first).find(|at| self.globbed(*at, &path[..end]));
                    let first = own.unwrap_or(first);
                    if self.bytes > FOLDERS {
                        self.folders.clear();
                        self.bytes = 0;
                    }
                    self.folders.insert(path[..end].into(), first);
                    self.bytes += end;
                    first
                }
            };
        }
        first
    }

    // Returns: The first entry that protects ``path`` (canonical): it is the path, a folder the path is in, or a glob
    //   for one of them; or it is in the path (a link, or another repository, put in the place of its folder).
    fn first(&mut self, path: &str) -> Option<usize> {
        let whole: Cow<str> = if path.is_ascii() {
            path.into()
        } else {
            path.nfc().collect::<String>().into()
        };
        let folded = same(path);
        let above = whole
            .rfind('/')
            .map_or(self.names.len(), |i| self.folder(&whole[..i]));
        let own = (0..above).find(|at| {
            let entry = &self.same[*at];
            entry.is_empty()
                || covers(entry, &folded)
                || covers(&folded, entry)
                || self.globbed(*at, &whole)
        });
        own.or(Some(above)).filter(|at| *at < self.names.len())
    }
}

// Returns: (file, protected entry) for each changed file that a protected entry is for (Kept::first), both canonical:
//   an entry spelled another way ("./Config//", "src/../config") still protects, and so does a file written in other
//   letters.
// Errors: matcher's.
fn protected_hits(files: &[String], protected: &[String]) -> Result<Vec<(String, String)>, String> {
    let mut kept = Kept::of(protected)?;
    let paths = files.iter().map(|f| canonical(f)).filter(|p| !p.is_empty());
    let hit = |path: String| kept.first(&path).map(|at| (path, kept.names[at].clone()));
    Ok(paths.filter_map(hit).collect())
}

// Returns: The places of those of ``protected`` that are for none of ``files``, all files of a repository.
// Errors: matcher's.
fn matching_none(files: &[String], protected: &[String]) -> Result<Vec<usize>, String> {
    let whole = |p: String| if p.is_ascii() { p } else { p.nfc().collect() };
    let paths = files.iter().map(|f| canonical(f)).filter(|p| !p.is_empty());
    let paths: HashSet<String> = paths.map(whole).collect();
    // (Each folder once, however many files are in it.)
    let ends = paths
        .iter()
        .flat_map(|p| p.match_indices('/').map(|(i, _)| &p[..i]));
    let folders: HashSet<&str> = ends.collect();
    let mut there: Vec<String> = paths.iter().map(|p| same(p)).collect();
    there.sort_unstable();
    let is_there = |p: &str| there.binary_search_by(|t| t.as_str().cmp(p)).is_ok();
    let folder = |p: &str| {
        let p = format!("{p}/");
        let next = there.partition_point(|t| *t < p);
        there.get(next).is_some_and(|t| t.starts_with(&p))
    };
    let kept = Kept::of(protected)?;
    let mut seen: Vec<bool> = kept
        .same
        .iter()
        .map(|entry| {
            let mut above = entry.match_indices('/').map(|(i, _)| &entry[..i]);
            entry.is_empty() && !paths.is_empty()
                || is_there(entry)
                || folder(entry)
                || above.any(is_there)
        })
        .collect();
    for path in folders.iter().copied().chain(paths.iter().map(|p| &**p)) {
        for (at, seen) in seen.iter_mut().enumerate() {
            *seen = *seen || kept.globbed(at, path);
        }
    }
    let mut seen = seen.into_iter();
    // (One with nothing written in it is for none, and not among the kept.)
    let none = |entry: &String| strip(entry).is_empty() || !seen.next().unwrap_or(false);
    let none: Vec<bool> = protected.iter().map(none).collect();
    Ok((0..none.len()).filter(|at| none[*at]).collect())
}

// Returns: The changed files that are neither one of ``declared`` nor under it (a folder covers what is under it).
fn outside(files: &[String], declared: &[String]) -> Vec<String> {
    let entries = declared.iter().map(|p| normalised(p));
    let entries: Vec<String> = entries
        .map(|e| e.trim_end_matches('/').to_string())
        .filter(|e| !e.is_empty())
        .collect();
    let paths = files.iter().map(|f| normalised(f));
    paths
        .filter(|p| !p.is_empty() && !entries.iter().any(|e| covers(e, p)))
        .collect()
}

// Returns: (file, place of the pattern) for each changed file matching a glob of ``denylist``, the first one.
// Errors: matcher's.
fn denylisted(files: &[String], denylist: &[String]) -> Result<Vec<(String, usize)>, String> {
    let globs = denylist.iter().map(|g| matcher(g));
    let globs = globs.collect::<Result<Vec<_>, _>>()?;
    // (The file is given back as it was named: its part of the patch is left out by that name.)
    let hit = |file: &String| {
        let path = Some(normalised(file)).filter(|p| !p.is_empty())?;
        let at = globs
            .iter()
            .position(|g| g.may_be_in(&path) != Some(false))?;
        Some((file.clone(), at))
    };
    Ok(files.iter().filter_map(hit).collect())
}

// What harness/checks/gate.py calls.
#[pymodule(name = "gate")]
pub mod part {
    use super::*;

    type Texts<'py> = Vec<Bound<'py, PyAny>>;

    // Returns: ``one`` and ``two`` as Rust reads them.
    fn both(one: Texts<'_>, two: Texts<'_>) -> PyResult<(Halves, Vec<String>, Vec<String>)> {
        let split = one.len();
        let all: Vec<_> = one.into_iter().chain(two).collect();
        let (halves, mut one) = Halves::many(&all)?;
        let two = one.split_off(split);
        Ok((halves, one, two))
    }

    #[pyfunction]
    fn canonical_path<'py>(path: &Bound<'py, PyAny>) -> PyResult<Bound<'py, PyAny>> {
        let (halves, [read]) = Halves::of([path])?;
        halves.back(path.py(), &super::canonical(&read))
    }

    #[pyfunction]
    fn protected_hits<'py>(
        py: Python<'py>,
        files: Texts<'py>,
        protected: Texts<'py>,
    ) -> PyResult<Vec<(Bound<'py, PyAny>, Bound<'py, PyAny>)>> {
        let (halves, files, protected) = both(files, protected)?;
        let hits = super::protected_hits(&files, &protected).map_err(PyValueError::new_err)?;
        let hits = hits.into_iter();
        hits.map(|(f, p)| Ok((halves.back(py, &f)?, halves.back(py, &p)?)))
            .collect()
    }

    #[pyfunction]
    fn matching_none(files: Texts<'_>, protected: Texts<'_>) -> PyResult<Vec<usize>> {
        let (_halves, files, protected) = both(files, protected)?;
        super::matching_none(&files, &protected).map_err(PyValueError::new_err)
    }

    #[pyfunction]
    fn outside<'py>(
        py: Python<'py>,
        files: Texts<'py>,
        declared: Texts<'py>,
    ) -> PyResult<Texts<'py>> {
        let (halves, files, declared) = both(files, declared)?;
        let paths = super::outside(&files, &declared).into_iter();
        paths.map(|p| halves.back(py, &p)).collect()
    }

    #[pyfunction]
    fn denylisted<'py>(
        py: Python<'py>,
        files: Texts<'py>,
        denylist: Texts<'py>,
    ) -> PyResult<Vec<(Bound<'py, PyAny>, usize)>> {
        let (halves, files, denylist) = both(files, denylist)?;
        let hits = super::denylisted(&files, &denylist).map_err(PyValueError::new_err)?;
        let each = hits.into_iter();
        each.map(|(f, at)| Ok((halves.back(py, &f)?, at))).collect()
    }
}
