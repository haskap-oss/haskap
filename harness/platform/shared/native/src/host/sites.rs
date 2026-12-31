// harness/platform/shared/native/src/host/sites.rs
// Purpose: The web page a step built, looked for in the run's working copy, told from what was there before, and copied:
//   before and after every step, in projects of any size. The run wrote all of it, so no link in it is followed.
// Used by: lib.rs (harness/host/sites.py, whose header says what counts as a page).

use std::collections::HashSet;
use std::io::{self, Read};
use std::path::{Path, PathBuf};
use std::sync::atomic::{AtomicU64, Ordering};
use std::time::{SystemTime, UNIX_EPOCH};

use pyo3::exceptions::{PyTypeError, PyUnicodeEncodeError};
use pyo3::prelude::*;
use sha2::{Digest, Sha256};

use crate::files::{self, raised};
use crate::py::Text;
use crate::pyre::{Lazy, Re};
use crate::val::Val;

// The most of a page that is looked at for what a build has still to make, in characters.
const LOOKED_AT: usize = 200_000;

// What counts as a page (harness/host/sites.py: BUILT, NESTS, SKIPPED, TYPES, _SOURCES, MAX_FILES and MAX_BYTES).
#[derive(FromPyObject)]
#[pyo3(from_item_all)]
struct Rules {
    built: HashSet<String>,
    nests: HashSet<String>,
    skipped: HashSet<String>,
    types: HashSet<String>,
    most_files: usize,
    most_bytes: u64,
}

// A page that a build has still to make: its scripts are sources, or it is a template.
static SOURCES: Lazy = Lazy::new(|| {
    Re::new(
        r#"<script[^>]+src=["'](?:/?src/|[^"']+\.(?:tsx?|jsx|vue|svelte)["'])|%PUBLIC_URL%|\{\{|<%"#,
        "i",
    )
});

fn python(error: &io::Error, path: &Path) -> PyErr {
    Python::attach(|py| raised(py, error, path))
}

// Returns: File ``path`` open to be read, None for what is no plain file. Errors: The system's.
fn plain(path: &Path) -> io::Result<Option<std::fs::File>> {
    let file = files::open(path)?;
    Ok(file.metadata()?.is_file().then_some(file))
}

// Returns: The start of the page in ``path`` as Python reads text, None when there is none.
fn page(path: &Path) -> Option<String> {
    let mut data = Vec::new();
    // (A character takes four bytes at most, "\r\n" two.)
    let most = LOOKED_AT as u64 * 4 + 4;
    plain(path).ok()??.take(most).read_to_end(&mut data).ok()?;
    let text = String::from_utf8_lossy(&data);
    let text = text.replace("\r\n", "\n").replace('\r', "\n");
    Some(crate::py::cut(&text, LOOKED_AT).to_owned())
}

// Returns: Whether the index.html of folder ``at`` is a page a browser can open as it is (``alone``: it is no build's
//   folder, so a project beside it that has a build of its own is not built yet).
// Errors: Python's TypeError for a package.json whose scripts are a number.
fn is_ready(at: &Path, alone: bool) -> PyResult<bool> {
    let index = at.join("index.html");
    if !index.symlink_metadata().is_ok_and(|m| m.is_file()) {
        return Ok(false);
    }
    if page(&index).is_none_or(|text| SOURCES.is_in(&text)) {
        return Ok(false);
    }
    let package = at.join("package.json");
    let Some(about) = package.symlink_metadata().ok().filter(|_| alone) else {
        return Ok(true);
    };
    if about.is_symlink() {
        return Ok(false);
    }
    if !about.is_file() {
        return Ok(true);
    }
    let Some(doc) = files::json(&package)? else {
        return Ok(false);
    };
    Ok(match doc.get("scripts").filter(|s| s.truthy()) {
        None => true,
        Some(Val::Dict(d)) => crate::val::get(d, "build").is_none(),
        Some(Val::List(all)) => !all.iter().any(|v| v.is("build")),
        Some(Val::Str(text)) => !text.contains("build"),
        Some(other) => {
            let what = match other {
                Val::Bool(_) => "bool",
                Val::Float(_) => "float",
                _ => "int",
            };
            let words = format!("argument of type '{what}' is not iterable");
            return Err(PyTypeError::new_err(words));
        }
    })
}

fn has_name(path: &Path, names: &HashSet<String>) -> bool {
    let name = path.file_name().and_then(|n| n.to_str());
    name.is_some_and(|n| names.contains(n))
}

fn is_hidden(name: &std::ffi::OsStr) -> bool {
    name.as_encoded_bytes().starts_with(b".")
}

// Returns: The folders directly in ``at`` that may hold a page or an app (no links, nothing hidden).
fn folders(at: &Path, rules: &Rules) -> Vec<PathBuf> {
    let wanted = |entry: &std::fs::DirEntry| {
        entry.file_type().is_ok_and(|k| k.is_dir())
            && !is_hidden(&entry.file_name())
            && !has_name(&entry.path(), &rules.skipped)
    };
    files::listed(at, wanted).unwrap_or_default()
}

// Returns: The folder of the page in ``workspace`` a browser can open: a build's, the latest built when there are
//   several, else a plain site's; None for none.
fn find(workspace: &Path, rules: &Rules) -> PyResult<Option<PathBuf>> {
    let tops = folders(workspace, rules);
    let mut homes = vec![workspace.to_owned()];
    homes.extend(tops.iter().cloned());
    for top in tops.iter().filter(|t| has_name(t, &rules.nests)) {
        homes.extend(folders(top, rules));
    }
    let mut latest: Option<(f64, PathBuf)> = None;
    for home in &homes {
        let all = folders(home, rules);
        for at in all.into_iter().filter(|d| has_name(d, &rules.built)) {
            // (Some builds put the page a folder or two down: dist/<app>/browser.)
            let mut places = vec![at.clone(), at.join("client"), at.join("browser")];
            for deeper in folders(&at, rules) {
                let browser = deeper.join("browser");
                places.extend([deeper, browser]);
            }
            for place in places {
                if place.is_symlink() || !is_ready(&place, false)? {
                    continue;
                }
                let when = changed(&place.join("index.html"))?;
                if latest.as_ref().is_none_or(|(was, _)| when > *was) {
                    latest = Some((when, place));
                }
                break;
            }
        }
    }
    if let Some((_, place)) = latest {
        return Ok(Some(place));
    }
    for home in homes {
        if is_ready(&home, true)? {
            return Ok(Some(home));
        }
    }
    Ok(None)
}

// Returns: When ``path`` was last written, in the seconds Python has it in.
fn changed(path: &Path) -> PyResult<f64> {
    let when = path.symlink_metadata().and_then(|m| m.modified());
    let when = when.map_err(|e| python(&e, path))?;
    let since = when.duration_since(UNIX_EPOCH);
    Ok(since.map_or_else(|e| -e.duration().as_secs_f64(), |d| d.as_secs_f64()))
}

// One file of a page: where it is, its path in the page, its size.
struct Kept {
    path: PathBuf,
    rel: Text,
    size: u64,
}

// Returns: The files of the page in ``site``, in order; None for one too large to keep.
fn contents(site: &Path, rules: &Rules) -> Option<Vec<Kept>> {
    let (mut out, mut total) = (Vec::new(), 0);
    let mut todo = vec![(site.to_owned(), Text::default())];
    while let Some((here, before)) = todo.pop() {
        let seen = |entry: &std::fs::DirEntry| !is_hidden(&entry.file_name());
        let mut inside = Vec::new();
        for path in files::listed(&here, seen).unwrap_or_default() {
            let Ok(about) = path.symlink_metadata() else {
                continue;
            };
            let name = path.file_name().unwrap_or_default();
            let mut rel = before.clone();
            rel.push(files::named(name));
            if about.is_dir() {
                if !has_name(&path, &rules.skipped) {
                    rel.push("/");
                    inside.push((path, rel));
                }
            } else if about.is_file() && is_of(name, rules) {
                total += about.len();
                let size = about.len();
                out.push(Kept { path, rel, size });
                if out.len() > rules.most_files || total > rules.most_bytes {
                    return None;
                }
            }
        }
        todo.extend(inside.into_iter().rev());
    }
    Some(out)
}

// Returns: Whether file name ``name`` ends as something a page is made of (Path.suffix.lower()).
fn is_of(name: &std::ffi::OsStr, rules: &Rules) -> bool {
    let name = name.as_encoded_bytes();
    let Some(dot) = memchr::memrchr(b'.', name).filter(|i| *i + 1 < name.len()) else {
        return false;
    };
    let suffix = crate::chars::lowered(&name[dot..]);
    std::str::from_utf8(&suffix).is_ok_and(|s| rules.types.contains(s))
}

// A page as it is now: the folder it is in, that folder's path in the working copy, its files and what tells it from
//   itself changed.
struct Now {
    from: Text,
    files: Vec<Kept>,
    digest: String,
}

// Returns: The page in ``workspace`` as it is now, None when it has none. Errors: Python's own OSError for a file that
//   cannot be read, UnicodeEncodeError for a name that is no text.
fn now(workspace: &Path, rules: &Rules) -> PyResult<Option<Now>> {
    let Some(site) = find(workspace, rules)? else {
        return Ok(None);
    };
    let Some(files) = contents(&site, rules).filter(|f| !f.is_empty()) else {
        return Ok(None);
    };
    let from = site.strip_prefix(workspace).unwrap_or(&site);
    let mut said = Text::default();
    for part in from.iter() {
        if !said.is_empty() {
            said.push("/");
        }
        said.push(files::named(part));
    }
    if said.is_empty() {
        said.push(".");
    }
    let mut whole = Sha256::new();
    whole.update(encoded(&said)?);
    for file in &files {
        whole.update(b"\0");
        whole.update(encoded(&file.rel)?);
        whole.update(b"\0");
        let mut one = Sha256::new();
        let read = opened(&file.path).and_then(|mut f| {
            let mut piece = vec![0; 1 << 16];
            loop {
                match f.read(&mut piece)? {
                    0 => return Ok(()),
                    n => one.update(&piece[..n]),
                }
            }
        });
        read.map_err(|e| python(&e, &file.path))?;
        whole.update(one.finalize());
    }
    let digest = whole.finalize();
    let digest = digest.iter().map(|b| format!("{b:02x}")).collect();
    Ok(Some(Now {
        from: said,
        files,
        digest,
    }))
}

// Returns: ``text.encode()``. Errors: Python's UnicodeEncodeError.
fn encoded(text: &Text) -> PyResult<&[u8]> {
    if text.plain().is_some() {
        return Ok(text.as_ref());
    }
    Err(Python::attach(|py| {
        let made = text.into_pyobject(py)?.call_method0("encode");
        PyResult::Ok(match made {
            Err(e) => e,
            Ok(_) => PyUnicodeEncodeError::new_err("not text"),
        })
    })
    .unwrap_or_else(|e| e))
}

// Returns: Plain file ``path`` open to be read. Errors: The system's, and for what is none any more.
fn opened(path: &Path) -> io::Result<std::fs::File> {
    let gone = || io::Error::from(io::ErrorKind::NotFound);
    plain(path)?.ok_or_else(gone)
}

// (See part::copied.)
type Copied = (PathBuf, String, Text, usize, u64);

// Returns: A new folder in ``home`` that this user alone can look into.
fn new_folder(home: &Path) -> io::Result<PathBuf> {
    static MADE: AtomicU64 = AtomicU64::new(0);
    std::fs::create_dir_all(home)?;
    let since = SystemTime::now().duration_since(UNIX_EPOCH);
    let time = since.map_or(0, |d| d.as_nanos());
    let n = MADE.fetch_add(1, Ordering::Relaxed);
    let made = home.join(format!(".new-{}-{n}-{time}", std::process::id()));
    #[cfg_attr(not(unix), allow(unused_mut))]
    let mut how = std::fs::DirBuilder::new();
    #[cfg(unix)]
    std::os::unix::fs::DirBuilderExt::mode(&mut how, 0o700);
    how.create(&made)?;
    Ok(made)
}

// Copies ``files`` into folder ``to``. Errors: Python's own OSError.
fn copy(files: &[Kept], to: &Path) -> PyResult<()> {
    for file in files {
        // (A name that is no text has no digest, so it does not come here.)
        let at = to.join(file.rel.plain().unwrap_or_default());
        let made = at.parent().map_or(Ok(()), std::fs::create_dir_all);
        made.map_err(|e| python(&e, &at))?;
        let mut from = opened(&file.path).map_err(|e| python(&e, &file.path))?;
        let written = std::fs::File::create_new(&at);
        written
            .and_then(|mut out| io::copy(&mut from, &mut out))
            .map_err(|e| python(&e, &at))?;
    }
    Ok(())
}

#[pymodule(name = "sites")]
pub mod part {
    use super::*;

    #[pyfunction]
    fn find(py: Python<'_>, workspace: PathBuf, rules: Rules) -> PyResult<Option<PathBuf>> {
        py.detach(|| super::find(&workspace, &rules))
    }

    // Returns: What tells the page in ``workspace`` as it is now from itself changed, or "" when it has none.
    #[pyfunction]
    fn digest(py: Python<'_>, workspace: PathBuf, rules: Rules) -> PyResult<String> {
        let now = py.detach(|| super::now(&workspace, &rules))?;
        Ok(now.map(|n| n.digest).unwrap_or_default())
    }

    // Copies the page in ``workspace`` into a new folder in ``home``, when it is not the one that was there (``before``).
    // Returns: (that folder, the page's digest, its folder in the project, how many files it has, their bytes); None when
    //   there is nothing to keep. Errors: As super::now's, and those of writing.
    #[pyfunction]
    fn copied(
        py: Python<'_>,
        workspace: PathBuf,
        before: &str,
        home: PathBuf,
        rules: Rules,
    ) -> PyResult<Option<Copied>> {
        py.detach(|| {
            let now = super::now(&workspace, &rules)?.filter(|n| n.digest != before);
            let Some(now) = now else {
                return Ok(None);
            };
            let made = new_folder(&home).map_err(|e| python(&e, &home))?;
            if let Err(e) = copy(&now.files, &made.join("files")) {
                let _ = std::fs::remove_dir_all(&made);
                return Err(e);
            }
            let bytes = now.files.iter().map(|f| f.size).sum();
            Ok(Some((made, now.digest, now.from, now.files.len(), bytes)))
        })
    }
}
