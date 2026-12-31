// harness/platform/shared/native/src/host/sites.rs
// Purpose: The web page a step built, looked for in the run's working copy, told from what was there before, and copied:
//   before and after every step, in projects of any size. The run wrote all of it, so no link in it is followed (walk.rs).
// Used by: lib.rs (harness/host/sites.py, whose header says what counts as a page).

use std::collections::HashSet;
use std::ffi::OsStr;
use std::io::{self, Read};
use std::path::{Path, PathBuf};
use std::sync::atomic::{AtomicU64, Ordering};
use std::time::{Duration, SystemTime, UNIX_EPOCH};

use pyo3::exceptions::{PyTypeError, PyUnicodeEncodeError};
use pyo3::prelude::*;
use sha2::{Digest, Sha256};

use crate::files;
use crate::py::Text;
use crate::pyre::{Lazy, Re};
use crate::val::Val;
use crate::walk::{self, Folder, Kind, Reader, Walk, python};

// The most of a page that is looked at for what a build has still to make, in characters.
const LOOKED_AT: usize = 200_000;
const INDEX: &str = "index.html";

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

// Returns: The start of the page ``index.html`` in ``at`` as Python reads text, None when there is none.
fn page(at: &Folder) -> Option<String> {
    let mut data = Vec::new();
    // (A character takes four bytes at most, "\r\n" two.)
    let most = LOOKED_AT as u64 * 4 + 4;
    let file = at.file(OsStr::new(INDEX)).ok()?;
    file.take(most).read_to_end(&mut data).ok()?;
    let text = String::from_utf8_lossy(&data);
    let text = text.replace("\r\n", "\n").replace('\r', "\n");
    Some(crate::py::cut(&text, LOOKED_AT).to_owned())
}

// Returns: Whether the index.html of folder ``at`` is a page a browser can open as it is (``alone``: it is no build's
//   folder, so a project beside it that has a build of its own is not built yet).
// Errors: Python's TypeError for a package.json whose scripts are a number.
fn is_ready(at: &Folder, alone: bool) -> PyResult<bool> {
    if page(at).is_none_or(|text| SOURCES.is_in(&text)) {
        return Ok(false);
    }
    let package = OsStr::new("package.json");
    let Some(about) = at.about(package).ok().filter(|_| alone) else {
        return Ok(true);
    };
    match about.kind {
        Kind::File => {}
        Kind::Link => return Ok(false),
        Kind::Folder | Kind::Other => return Ok(true),
    }
    let mut data = Vec::new();
    let read = at.file(package);
    if read.and_then(|mut f| f.read_to_end(&mut data)).is_err()
        || std::str::from_utf8(&data).is_err()
    {
        return Ok(false);
    }
    let Some(doc) = crate::val::loaded(&data)? else {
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

fn has_name(name: &OsStr, names: &HashSet<String>) -> bool {
    name.to_str().is_some_and(|n| names.contains(n))
}

fn is_hidden(name: &OsStr) -> bool {
    name.as_encoded_bytes().starts_with(b".")
}

// Returns: The folders directly in folder ``at`` of ``root`` that may hold a page or an app (no links, nothing hidden).
fn folders(root: &Folder, at: &Path, rules: &Rules) -> Vec<PathBuf> {
    let all = root.at(at).and_then(|at| at.sorted()).unwrap_or_default();
    all.into_iter()
        .filter(|(name, kind)| {
            *kind == Kind::Folder && !is_hidden(name) && !has_name(name, &rules.skipped)
        })
        .map(|(name, _)| at.join(name))
        .collect()
}

// Returns: The folder in working copy ``root`` of the page a browser can open: a build's, the latest built when there are
//   several, else a plain site's; None for none.
fn find(root: &Folder, rules: &Rules) -> PyResult<Option<PathBuf>> {
    let is_one_of = |at: &Path, names| at.file_name().is_some_and(|n| has_name(n, names));
    let tops = folders(root, Path::new(""), rules);
    let mut homes = vec![PathBuf::new()];
    homes.extend(tops.iter().cloned());
    for top in tops.iter().filter(|t| is_one_of(t, &rules.nests)) {
        homes.extend(folders(root, top, rules));
    }
    let mut latest: Option<(f64, PathBuf)> = None;
    for home in &homes {
        let all = folders(root, home, rules);
        for at in all.into_iter().filter(|d| is_one_of(d, &rules.built)) {
            // (Some builds put the page a folder or two down: dist/<app>/browser.)
            let mut places = vec![at.clone(), at.join("client"), at.join("browser")];
            for deeper in folders(root, &at, rules) {
                let browser = deeper.join("browser");
                places.extend([deeper, browser]);
            }
            for place in places {
                let Ok(there) = root.at(&place) else {
                    continue;
                };
                if !is_ready(&there, false)? {
                    continue;
                }
                let when = changed(&there)?;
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
        if root.at(&home).map_or(Ok(false), |at| is_ready(&at, true))? {
            return Ok(Some(home));
        }
    }
    Ok(None)
}

// Returns: When the page in ``at`` was last written, in the seconds Python has it in.
fn changed(at: &Folder) -> PyResult<f64> {
    let about = at.about(OsStr::new(INDEX));
    let about = about.map_err(|e| python(&e, &at.path.join(INDEX)))?;
    // (As its whole seconds and the rest are added up in std's Duration, before 1970 too.)
    let whole = about.changed.unsigned_abs();
    let since = Duration::new(
        (whole / 1_000_000_000) as u64,
        (whole % 1_000_000_000) as u32,
    );
    let since = since.as_secs_f64();
    Ok(if about.changed < 0 { -since } else { since })
}

// One file of a page: where it is in the page, its size.
struct Kept {
    rel: Text,
    size: u64,
}

// Returns: The files of the page in ``site``, in order; None for one too large to keep.
fn contents(site: Folder, rules: &Rules) -> Option<Vec<Kept>> {
    let (mut out, mut total) = (Vec::new(), 0);
    let mut todo = Walk::new(site, Text::default());
    while let Some((before, at)) = todo.next() {
        let Ok((at, all)) = at.and_then(|at| at.sorted().map(|all| (at, all))) else {
            continue;
        };
        let mut inside = Vec::new();
        for (name, _) in all.into_iter().filter(|(name, _)| !is_hidden(name)) {
            let Ok(about) = at.about(&name) else {
                continue;
            };
            let rel = walk::within(&before, &files::named(&name));
            if about.kind == Kind::Folder {
                if !has_name(&name, &rules.skipped) {
                    inside.push((name, rel));
                }
            } else if about.kind == Kind::File && is_of(&name, rules) {
                let size = about.size;
                total += size;
                out.push(Kept { rel, size });
                if out.len() > rules.most_files || total > rules.most_bytes {
                    return None;
                }
            }
        }
        for (name, rel) in inside.into_iter().rev() {
            todo.push(&at, name, rel);
        }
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
    // What its files are read from.
    site: Reader,
}

// Returns: The page in ``workspace`` as it is now, None when it has none. Errors: Python's own OSError for a file that
//   cannot be read, UnicodeEncodeError for a name that is no text.
fn now(workspace: &Path, rules: &Rules) -> PyResult<Option<Now>> {
    let Ok(root) = Folder::open(workspace) else {
        return Ok(None);
    };
    let Some(from) = find(&root, rules)? else {
        return Ok(None);
    };
    let Ok(site) = root.at(&from) else {
        return Ok(None);
    };
    let mut site = Reader::new(site);
    let Some(files) = contents(site.root()?, rules).filter(|f| !f.is_empty()) else {
        return Ok(None);
    };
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
        let path = walk::path_of(&file.rel)?;
        whole.update(encoded(&file.rel)?);
        whole.update(b"\0");
        let mut one = Sha256::new();
        let read = site.file(&path).and_then(|mut f| {
            let mut piece = vec![0; 1 << 16];
            loop {
                match f.read(&mut piece)? {
                    0 => return Ok(()),
                    n => one.update(&piece[..n]),
                }
            }
        });
        read.map_err(|e| python(&e, &workspace.join(&from).join(&path)))?;
        whole.update(one.finalize());
    }
    let digest = whole.finalize();
    let digest = digest.iter().map(|b| format!("{b:02x}")).collect();
    Ok(Some(Now {
        from: said,
        files,
        digest,
        site,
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

// Copies the files of page ``now`` into folder ``to``. Errors: Python's own OSError.
fn copy(now: &mut Now, to: &Path) -> PyResult<()> {
    for file in &now.files {
        let path = walk::path_of(&file.rel)?;
        let at = to.join(&path);
        let made = at.parent().map_or(Ok(()), std::fs::create_dir_all);
        made.map_err(|e| python(&e, &at))?;
        let from = now.site.file(&path);
        let mut from = from.map_err(|e| python(&e, &path))?;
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
        py.detach(|| {
            let Ok(root) = Folder::open(&workspace) else {
                return Ok(None);
            };
            let found = super::find(&root, &rules)?;
            Ok(found.map(|at| match at.as_os_str().is_empty() {
                true => workspace,
                false => workspace.join(at),
            }))
        })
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
            let Some(mut now) = now else {
                return Ok(None);
            };
            let made = new_folder(&home).map_err(|e| python(&e, &home))?;
            if let Err(e) = copy(&mut now, &made.join("files")) {
                let _ = std::fs::remove_dir_all(&made);
                return Err(e);
            }
            let bytes = now.files.iter().map(|f| f.size).sum();
            Ok(Some((made, now.digest, now.from, now.files.len(), bytes)))
        })
    }
}
