// harness/platform/shared/native/src/host/kept_copies.rs
// Purpose: Looks over a run's working copy, which may hold tens of thousands of files, without holding up the rest of
//   the program: keeps it as it is, each file by its content and only what changed read again, tells what of a kept
//   one cannot be had back, and takes the snapshot two moments of it are told apart by.
// Used by: lib.rs (harness/host/kept_copies.py, whose header says what is kept and how; harness/host/run_files.py: snapshot).

use std::collections::{HashMap, HashSet};
use std::fs::{File, OpenOptions};
use std::io::{self, Read, Write};
use std::path::{Path, PathBuf};
use std::sync::atomic::{AtomicU64, Ordering};
use std::time::{SystemTime, UNIX_EPOCH};

use indexmap::IndexMap;
use pyo3::exceptions::{PyOSError, PyValueError};
use pyo3::prelude::*;
use pyo3::types::{PyBytes, PyDict};
use sha2::{Digest, Sha256};

use crate::files::{self, raised, shown};
use crate::py::Text;
use crate::val::{self, Dict, TIGHT, Val};

// How much of a file is read at once.
const CHUNK: usize = 1 << 20;
// A file changed this shortly before it was read may have changed again with the same times.
const RACY_NS: i128 = 20_000_000;

// What the system says of a file, never of what a link names.
struct About {
    mode: u32,
    size: u64,
    changed: i128,
    // Its status' own change (Windows: when it was made).
    altered: i128,
    ino: u64,
    kind: Kind,
}

#[derive(Clone, Copy, PartialEq)]
enum Kind {
    File,
    Folder,
    Link,
    // A pipe, a socket or a device.
    Other,
}

#[cfg(unix)]
fn about(path: &Path) -> io::Result<About> {
    use std::os::unix::fs::MetadataExt;
    let m = path.symlink_metadata()?;
    let ns = |s: i64, n: i64| i128::from(s) * 1_000_000_000 + i128::from(n);
    let kind = m.file_type();
    Ok(About {
        mode: m.mode() & 0o7777,
        size: m.len(),
        changed: ns(m.mtime(), m.mtime_nsec()),
        altered: ns(m.ctime(), m.ctime_nsec()),
        ino: m.ino(),
        kind: if kind.is_file() {
            Kind::File
        } else if kind.is_dir() {
            Kind::Folder
        } else if kind.is_symlink() {
            Kind::Link
        } else {
            Kind::Other
        },
    })
}

// (Which file one is, Windows tells Python alone.)
#[cfg(not(unix))]
fn about(path: &Path) -> io::Result<About> {
    let told = |py: Python<'_>| -> PyResult<About> {
        let m = py.import("os")?.call_method1("lstat", (path,))?;
        let (mode, of) = (m.getattr("st_mode")?.extract::<u32>()?, |k: &str| {
            m.getattr(k)
        });
        Ok(About {
            mode: mode & 0o7777,
            size: of("st_size")?.extract()?,
            changed: of("st_mtime_ns")?.extract()?,
            altered: of("st_ctime_ns")?.extract()?,
            ino: of("st_ino")?.extract()?,
            kind: match mode & 0o170_000 {
                0o100_000 => Kind::File,
                0o040_000 => Kind::Folder,
                0o120_000 => Kind::Link,
                _ => Kind::Other,
            },
        })
    };
    Python::attach(told).map_err(io::Error::other)
}

// Returns: What the link ``path`` names, as Python has it. Errors: Python's own.
fn target(path: &Path) -> PyResult<Text> {
    Python::attach(|py| {
        if cfg!(windows) {
            return py
                .import("os")?
                .call_method1("readlink", (path,))?
                .extract();
        }
        let to = path.read_link().map_err(|e| raised(py, &e, path))?;
        shown(py, &to)
    })
}

// Returns: ``error`` of ``path`` as Python raises it.
fn python(error: &io::Error, path: &Path) -> PyErr {
    Python::attach(|py| raised(py, error, path))
}

// One thing in a folder: its name, and whether it is a folder, or a link to one.
struct Item {
    name: Text,
    path: PathBuf,
    folder: bool,
}

// Returns: What is in folder ``at``, in the order the system gives it. Errors: The folder's.
fn listed(at: &Path) -> io::Result<Vec<Item>> {
    let mut out = Vec::new();
    for entry in std::fs::read_dir(at)? {
        let entry = entry?;
        let path = entry.path();
        let kind = entry.file_type();
        let mut folder = kind.as_ref().is_ok_and(|k| k.is_dir());
        if !folder && kind.is_ok_and(|k| k.is_symlink()) {
            folder = path.is_dir() && !is_junction(&path);
        }
        let name = entry.file_name();
        let name = match name.to_str() {
            Some(name) => name.into(),
            None => Python::attach(|py| shown(py, Path::new(&name))).unwrap_or_default(),
        };
        out.push(Item { name, path, folder });
    }
    Ok(out)
}

// Returns: Whether ``path`` is a Windows junction, which Python takes for no folder and no link.
fn is_junction(path: &Path) -> bool {
    cfg!(windows)
        && Python::attach(|py| {
            let told = py.import("os.path")?.call_method1("isjunction", (path,))?;
            told.is_truthy()
        })
        .unwrap_or(false)
}

fn within(folder: &Text, name: &Text) -> Text {
    let mut out = folder.clone();
    if !out.is_empty() {
        out.push("/");
    }
    out.push(name);
    out
}

fn hex(digest: impl AsRef<[u8]>) -> String {
    digest.as_ref().iter().map(|b| format!("{b:02x}")).collect()
}

// Hands ``each`` file ``path`` a piece at a time.
fn pieces(path: &Path, mut each: impl FnMut(&[u8])) -> io::Result<()> {
    let mut file = File::open(path)?;
    let mut piece = Vec::with_capacity(CHUNK.min(1 << 16));
    loop {
        piece.clear();
        if { &mut file }.take(CHUNK as u64).read_to_end(&mut piece)? == 0 {
            return Ok(());
        }
        each(&piece);
    }
}

fn sha_of(path: &Path) -> io::Result<String> {
    let mut sha = Sha256::new();
    pieces(path, |p| sha.update(p))?;
    Ok(hex(sha.finalize()))
}

// ---------------------------------------------------------------- a snapshot

// Returns: Every file under ``root`` (no link followed, .git left out) by its path in it: its sha256, "link:<target>" for a
//   link, "special" for what is no file, "unreadable"; at most ``most`` of them.
fn snapshot(root: &Path, most: usize) -> IndexMap<Text, Text> {
    let mut out = IndexMap::new();
    let mut todo = vec![(root.to_owned(), Text::default())];
    while let Some((here, rel)) = todo.pop() {
        let (mut folders, mut names): (Vec<Item>, Vec<Item>) = match listed(&here) {
            Ok(all) => all.into_iter().partition(|i| i.folder),
            Err(_) => continue,
        };
        names.sort_by(|a, b| a.name.cmp(&b.name));
        for item in names {
            let said = match about(&item.path) {
                Ok(a) if a.kind == Kind::Link => target(&item.path).map(|to| {
                    let mut said = Text::from("link:");
                    said.push(to);
                    said
                }),
                Ok(a) if a.kind == Kind::File => match sha_of(&item.path) {
                    Ok(sha) => Ok(sha.into()),
                    Err(e) => Err(python(&e, &item.path)),
                },
                Ok(_) => Ok("special".into()),
                Err(e) if is_gone(&e) => Ok("special".into()),
                Err(e) => Err(python(&e, &item.path)),
            };
            let said = said.unwrap_or_else(|_| "unreadable".into());
            out.insert(within(&rel, &item.name), said);
            if out.len() >= most {
                return out;
            }
        }
        // (The last put on is the next looked into.)
        folders.sort_by(|a, b| b.name.cmp(&a.name));
        for item in folders.into_iter().filter(|i| !i.name.is(".git")) {
            if !item.path.is_symlink() {
                todo.push((item.path, within(&rel, &item.name)));
            }
        }
    }
    out
}

// Returns: Whether ``error`` is one Python's Path.is_file() takes for "there is none".
fn is_gone(error: &io::Error) -> bool {
    use io::ErrorKind::{NotADirectory, NotFound};
    matches!(error.kind(), NotFound | NotADirectory)
}

// ---------------------------------------------------------------- what is kept

// What a file was when it was last read.
struct Seen {
    size: u64,
    changed: i128,
    altered: i128,
    ino: u64,
    sha: String,
    // How its content is kept: "s" here, "g" as the project's own commit has it, "l" only listed.
    how: String,
}

// What was read of a working copy before: when, and each file by its path in it.
#[derive(Default)]
struct Index {
    at: i128,
    files: IndexMap<Text, Seen>,
}

impl Index {
    // Reads the index in ``path``: a file that is none has nothing.
    fn read(path: &Path) -> Index {
        let Some(doc @ Val::Dict(_)) = unzipped(path) else {
            return Index::default();
        };
        let at = doc.get("at").and_then(Val::whole).unwrap_or(0);
        let mut files = IndexMap::new();
        if let Some(Val::Dict(all)) = doc.get("files") {
            for (rel, row) in all {
                let Some([size, changed, altered, ino, Val::Str(sha), rest @ ..]) = row.list()
                else {
                    continue;
                };
                let whole = |v: &Val| v.whole();
                let numbers = (whole(size), whole(changed), whole(altered), whole(ino));
                let (Some(size), Some(changed), Some(altered), Some(ino)) = numbers else {
                    continue;
                };
                let (Ok(size), Ok(ino)) = (size.try_into(), ino.try_into()) else {
                    continue;
                };
                let how = match rest.last() {
                    Some(Val::Str(how)) => how.plain().unwrap_or_default().to_owned(),
                    _ => String::new(),
                };
                let sha = sha.plain().unwrap_or_default().to_owned();
                let seen = Seen {
                    size,
                    changed,
                    altered,
                    ino,
                    sha,
                    how,
                };
                files.insert(rel.clone(), seen);
            }
        }
        Index { at, files }
    }

    // Returns: What file ``rel`` was when it was last read, None when it may have changed since.
    fn known(&self, rel: &Text, now: &About) -> Option<&Seen> {
        let was = self.files.get(rel)?;
        let same = was.size == now.size
            && was.changed == now.changed
            && was.altered == now.altered
            && was.ino == now.ino;
        (same && now.changed.max(now.altered) < self.at - RACY_NS).then_some(was)
    }
}

// Returns: The JSON gzip file ``path`` holds, None where there is none.
fn unzipped(path: &Path) -> Option<Val> {
    let data = std::fs::read(path).ok()?;
    let text: Vec<u8> = Python::attach(|py| {
        let gzip = py.import("gzip")?;
        gzip.call_method1("decompress", (PyBytes::new(py, &data),))?
            .extract::<&[u8]>()
            .map(Vec::from)
            .map_err(PyErr::from)
    })
    .ok()?;
    val::loaded_bytes(&text).ok()?
}

// Where the contents are kept, and how one is put there (Python's zlib: a kept file is its very bytes).
struct Store {
    objects: PathBuf,
}

impl Store {
    fn path(&self, sha: &str) -> PathBuf {
        self.objects.join(sha.get(..2).unwrap_or(sha)).join(sha)
    }

    fn has(&self, sha: &str) -> bool {
        !sha.is_empty() && self.path(sha).is_file()
    }

    // Keeps the content ``chunks`` hands on a piece at a time, whole or not at all.
    // Returns: Its sha256. Errors: Python's own OSError.
    fn put(
        &self,
        chunks: impl FnOnce(&mut dyn FnMut(&[u8])) -> io::Result<()>,
    ) -> PyResult<String> {
        static TAKEN: AtomicU64 = AtomicU64::new(0);
        let failed = |e: io::Error| python(&e, &self.objects);
        std::fs::create_dir_all(&self.objects).map_err(failed)?;
        let n = TAKEN.fetch_add(1, Ordering::Relaxed);
        let time = SystemTime::now()
            .duration_since(UNIX_EPOCH)
            .map_or(0, |d| d.subsec_nanos());
        let beside = format!(".new-{}-{n}-{time}", std::process::id());
        let beside = self.objects.join(beside);
        let mut how = OpenOptions::new();
        how.write(true).create_new(true);
        #[cfg(unix)]
        std::os::unix::fs::OpenOptionsExt::mode(&mut how, 0o600);
        let mut file = how.open(&beside).map_err(failed)?;
        let write = || {
            let zip = Python::attach(|py| {
                let made = py.import("zlib")?.call_method1("compressobj", (1,))?;
                PyResult::Ok(made.unbind())
            })?;
            let mut zipped = |name: &str, piece: Option<&[u8]>| {
                let data = Python::attach(|py| {
                    let zip = zip.bind(py);
                    let out = match piece {
                        Some(piece) => zip.call_method1(name, (PyBytes::new(py, piece),))?,
                        None => zip.call_method0(name)?,
                    };
                    PyResult::Ok(out.cast::<PyBytes>()?.as_bytes().to_vec())
                })?;
                file.write_all(&data).map_err(failed)
            };
            let (mut sha, mut wrong) = (Sha256::new(), None);
            chunks(&mut |piece| {
                sha.update(piece);
                if wrong.is_none() {
                    wrong = zipped("compress", Some(piece)).err();
                }
            })
            .map_err(failed)?;
            wrong.map_or(Ok(()), Err)?;
            zipped("flush", None)?;
            Ok(hex(sha.finalize()))
        };
        let kept = write().and_then(|sha: String| {
            let to = self.path(&sha);
            if let Some(folder) = to.parent().filter(|f| !f.is_dir()) {
                std::fs::create_dir_all(folder).map_err(failed)?;
            }
            rename(&beside, &to)?;
            Ok(sha)
        });
        if kept.is_err() {
            let _ = std::fs::remove_file(&beside);
        }
        kept
    }

    // Keeps ``data``. Returns: Its sha256.
    fn put_data(&self, data: &[u8]) -> PyResult<String> {
        let sha = hex(Sha256::digest(data));
        if self.has(&sha) {
            return Ok(sha);
        }
        self.put(|each| {
            each(data);
            Ok(())
        })
    }

    fn put_json(&self, doc: Dict) -> PyResult<String> {
        self.put_data(&val::dumps(&Val::Dict(doc), TIGHT.sorted()))
    }
}

// Puts file ``from`` in place of ``to`` (harness.runtime.file_lock.replace).
fn rename(from: &Path, to: &Path) -> PyResult<()> {
    if cfg!(windows) {
        return Python::attach(|py| {
            let lock = py.import("harness.runtime.file_lock")?;
            lock.call_method1("replace", (from, to)).map(drop)
        });
    }
    std::fs::rename(from, to).map_err(|e| python(&e, to))
}

// The sizes above which a folder .gitignore names, or a file, is only listed.
#[derive(FromPyObject, Clone, Copy)]
#[pyo3(from_item_all)]
struct Limits {
    group_bytes: u64,
    group_files: usize,
    file_bytes: u64,
}

// Returns: The one of ``groups`` path ``rel`` is, or is in; None for none.
fn group_of<'a>(rel: &'a Text, groups: &HashSet<Text>) -> Option<&'a [u8]> {
    if groups.is_empty() {
        return None;
    }
    let rel: &[u8] = rel.as_ref();
    let ends = memchr::memrchr_iter(b'/', rel).filter(|i| *i > 0);
    std::iter::once(rel.len())
        .chain(ends)
        .map(|end| &rel[..end])
        .find(|at| groups.contains(&Text::part(at)))
}

// Returns: (its sha256, whether it is Git's blob ``oid``) of file ``path``, ``size`` bytes long.
fn digests(path: &Path, size: u64, oid: &str) -> io::Result<(String, bool)> {
    let head = format!("blob {size}\0");
    let mut sha = Sha256::new();
    let of_git = match oid.len() {
        40 => {
            let mut git = sha1_smol::Sha1::from(&head);
            pieces(path, |p| {
                sha.update(p);
                git.update(p);
            })?;
            git.digest().to_string()
        }
        64 => {
            let mut git = Sha256::new_with_prefix(&head);
            pieces(path, |p| {
                sha.update(p);
                git.update(p);
            })?;
            hex(git.finalize())
        }
        _ => {
            pieces(path, |p| sha.update(p))?;
            String::new()
        }
    };
    let is_git = !oid.is_empty() && of_git == oid;
    Ok((hex(sha.finalize()), is_git))
}

// What a working copy holds: each path in it.
#[derive(Default)]
struct Found {
    files: IndexMap<Text, About>,
    links: Dict,
    folders: Dict,
    unread: Vec<Text>,
}

// Goes over working copy ``ws``, but for the files ``apart`` says of. Errors: Python's own OSError, for what was there and is
//   gone again.
fn found(ws: &Path, apart: impl Fn(&Text) -> bool) -> PyResult<Found> {
    let mut out = Found::default();
    let mut todo = vec![(ws.to_owned(), Text::default())];
    while let Some((here, rel)) = todo.pop() {
        let Ok(all) = listed(&here) else {
            out.unread
                .push(if rel.is_empty() { ".".into() } else { rel });
            continue;
        };
        let (folders, names): (Vec<Item>, Vec<Item>) = all.into_iter().partition(|i| i.folder);
        let mut inside = Vec::new();
        for item in folders {
            let rel = within(&rel, &item.name);
            let now = about(&item.path).map_err(|e| python(&e, &item.path))?;
            if now.kind == Kind::Link {
                out.links.insert(rel, Val::Str(target(&item.path)?));
            } else {
                out.folders.insert(rel.clone(), Val::Int(now.mode.into()));
                inside.push((item.path, rel));
            }
        }
        for item in names {
            let rel = within(&rel, &item.name);
            if apart(&rel) {
                continue;
            }
            let now = about(&item.path).map_err(|e| python(&e, &item.path))?;
            match now.kind {
                Kind::Link => {
                    out.links.insert(rel, Val::Str(target(&item.path)?));
                }
                Kind::File => {
                    out.files.insert(rel, now);
                }
                // (A running program's, not the project's.)
                Kind::Folder | Kind::Other => {}
            }
        }
        todo.extend(inside.into_iter().rev());
    }
    Ok(out)
}

fn number(n: i128) -> Val {
    i64::try_from(n).map_or_else(|_| Val::Big(n.to_string().into()), Val::Int)
}

fn row(all: impl IntoIterator<Item = i128>, sha: &str, how: &str) -> Val {
    let mut row: Vec<Val> = all.into_iter().map(number).collect();
    row.extend([Val::str(sha), Val::str(how)]);
    Val::List(row)
}

// What is asked of keep: the working copy, the commit it was cloned at, where the index of it is, that commit's own
//   files and the names of the project's Git objects (gzip files), what .gitignore keeps out of it.
#[derive(FromPyObject)]
#[pyo3(from_item_all)]
struct Asked {
    ws: PathBuf,
    base: Text,
    index: PathBuf,
    tree: Option<PathBuf>,
    own: PathBuf,
    ignored: Vec<Text>,
    limits: Limits,
    began: i64,
}

// Keeps working copy ``ws`` as it is now; ``instead``: files at its top whose content is not kept as it is there, but as
//   given (None: left out).
// Returns: The sha256 of its list, and the index of what was read. Errors: Python's own OSError.
fn keep(
    store: &Store,
    asked: &Asked,
    instead: &[(Text, Option<Vec<u8>>)],
) -> PyResult<(String, Vec<u8>)> {
    let index = Index::read(&asked.index);
    let own: HashSet<Text> = match unzipped(&asked.own) {
        Some(Val::List(all)) => { all.into_iter() }
            .filter_map(|v| match v {
                Val::Str(name) => Some(name),
                _ => None,
            })
            .collect(),
        _ => HashSet::new(),
    };
    let tree = asked.tree.as_ref().and_then(|t| unzipped(t));
    let oid = |rel: &Text| match tree.as_ref()?.dict()?.get(rel)? {
        Val::Str(oid) => Some(oid.plain().unwrap_or_default()),
        _ => None,
    };
    let Found {
        files,
        links,
        folders,
        mut unread,
    } = found(&asked.ws, |rel| {
        own.contains(rel) || instead.iter().any(|(name, _)| name == rel)
    })?;
    let groups = large(&asked.ignored, &files, asked.limits);
    let (mut rows, mut seen) = (
        Dict::with_capacity(files.len()),
        Dict::with_capacity(files.len()),
    );
    for (rel, now) in &files {
        let listed = group_of(rel, &groups).is_some() || now.size > asked.limits.file_bytes;
        let was = index.known(rel, now).filter(|w| match &*w.how {
            _ if w.sha.is_empty() => false,
            "" => false,
            "s" => store.has(&w.sha),
            "l" => listed,
            _ => true,
        });
        let (sha, how) = match was {
            Some(was) => (was.sha.clone(), was.how.clone()),
            None => {
                let path = place(&asked.ws, rel)?;
                let read = digests(&path, now.size, oid(rel).unwrap_or(""));
                let Ok((mut sha, is_git)) = read else {
                    unread.push(rel.clone());
                    continue;
                };
                let how = if is_git {
                    "g"
                } else if listed {
                    "l"
                } else {
                    "s"
                };
                if how == "s" && !store.has(&sha) {
                    match store.put(|each| pieces(&path, each)) {
                        Ok(kept) => sha = kept,
                        Err(e) if Python::attach(|py| e.is_instance_of::<PyOSError>(py)) => {
                            unread.push(rel.clone());
                            continue;
                        }
                        Err(e) => return Err(e),
                    }
                }
                (sha, how.to_owned())
            }
        };
        let (mode, size, ino) = (now.mode.into(), now.size.into(), now.ino.into());
        rows.insert(rel.clone(), row([mode, size, now.changed], &sha, &how));
        let what = [size, now.changed, now.altered, ino];
        seen.insert(rel.clone(), row(what, &sha, &how));
    }
    for (rel, data) in instead {
        if let Some(data) = data {
            let sha = store.put_data(data)?;
            let what = [0o600, data.len() as i128, asked.began.into()];
            rows.insert(rel.clone(), row(what, &sha, "s"));
        }
    }
    let known = Val::Dict(Dict::from_iter([
        ("at".into(), Val::Int(asked.began)),
        ("files".into(), Val::Dict(seen)),
    ]));
    let known = val::dumps(&known, TIGHT);
    // (A folder that is only listed has a list of its own, kept once while it does not change.)
    let parts = [("files", rows), ("links", links), ("dirs", folders)];
    let mut whole = Dict::new();
    let mut apart: IndexMap<Text, Dict> = groups.iter().map(|g| (g.clone(), Dict::new())).collect();
    for (name, all) in parts {
        let mut mine = Dict::new();
        for part in apart.values_mut() {
            part.insert(name.into(), Val::Dict(Dict::new()));
        }
        for (rel, one) in all {
            // (One in a folder in another is in both.)
            let mut any = false;
            for (group, part) in &mut apart {
                if is_under(&rel, group)
                    && let Some(Val::Dict(d)) = val::get_mut(part, name)
                {
                    d.insert(rel.clone(), one.clone());
                    any = true;
                }
            }
            if !any {
                mine.insert(rel, one);
            }
        }
        whole.insert(name.into(), Val::Dict(mine));
    }
    let mut lists = Dict::new();
    for (group, part) in apart {
        lists.insert(group, Val::str(store.put_json(part)?));
    }
    unread.sort();
    unread.dedup();
    whole.insert("groups".into(), Val::Dict(lists));
    whole.insert("base".into(), Val::Str(asked.base.clone()));
    let unread = unread.into_iter().map(Val::Str).collect();
    whole.insert("unread".into(), Val::List(unread));
    Ok((store.put_json(whole)?, known))
}

// Returns: Whether path ``rel`` is ``group`` or in it.
fn is_under(rel: &Text, group: &Text) -> bool {
    let rest = rel.as_ref().strip_prefix(group.as_ref());
    rest.is_some_and(|r| r.is_empty() || r[0] == b'/')
}

// Returns: Those of ``ignored`` too large to be kept whole.
fn large(ignored: &[Text], files: &IndexMap<Text, About>, limits: Limits) -> HashSet<Text> {
    let names: HashSet<Text> = ignored.iter().cloned().collect();
    let mut sizes: HashMap<Text, (u64, usize)> = HashMap::new();
    for (rel, now) in files {
        if let Some(group) = group_of(rel, &names) {
            let size = sizes.entry(Text::part(group)).or_default();
            size.0 += now.size;
            size.1 += 1;
        }
    }
    let over = |(b, n): (u64, usize)| b > limits.group_bytes || n > limits.group_files;
    let over = sizes.into_iter().filter(|(_, s)| over(*s));
    over.map(|(group, _)| group).collect()
}

// Returns: Where path ``rel`` of a working copy is in ``ws``.
fn place(ws: &Path, rel: &Text) -> PyResult<PathBuf> {
    match std::str::from_utf8(rel.as_ref()) {
        Ok(rel) => Ok(ws.join(rel)),
        Err(_) => Python::attach(|py| files::within(py, ws, rel)),
    }
}

// Returns: The paths of ``rows`` (a list's files) that are not to be had: neither kept in ``store`` (one that is to be, for
//   ``kept``) nor as they were in one of the working copies ``sources``, each with the index of it; with how each was kept.
fn missing(
    store: &Store,
    rows: &Dict,
    kept: bool,
    sources: &[(PathBuf, Index)],
) -> PyResult<Vec<(Text, Text)>> {
    let mut out = Vec::new();
    for (rel, row) in rows {
        let Some([_, size, _, Val::Str(sha), Val::Str(how)]) = row.list() else {
            return Err(PyValueError::new_err("not a list Haskap keeps"));
        };
        if kept && how.is("s") && store.has(sha.plain().unwrap_or_default()) {
            continue;
        }
        let mut there = false;
        for (ws, index) in sources {
            let path = place(ws, rel)?;
            let Ok(now) = about(&path) else {
                continue;
            };
            if now.kind != Kind::File || size.whole() != Some(now.size.into()) {
                continue;
            }
            let same = match index.known(rel, &now) {
                Some(was) if !was.sha.is_empty() => sha.is(&was.sha),
                _ => sha_of(&path).is_ok_and(|is| sha.is(&is)),
            };
            if same {
                there = true;
                break;
            }
        }
        if !there {
            out.push((rel.clone(), how.clone()));
        }
    }
    Ok(out)
}

#[pymodule(name = "kept_copies")]
pub mod part {
    use super::*;

    // Returns: (path, what it is) of every file under ``root``, at most ``most`` of them.
    #[pyfunction]
    fn snapshot(py: Python<'_>, root: PathBuf, most: usize) -> PyResult<Bound<'_, PyDict>> {
        let out = PyDict::new(py);
        for (rel, said) in py.detach(|| super::snapshot(&root, most)) {
            out.set_item(rel, said)?;
        }
        Ok(out)
    }

    // Returns: (the sha256 of the list of the working copy ``asked`` names, the index of it as JSON).
    #[pyfunction]
    fn keep<'py>(
        py: Python<'py>,
        objects: PathBuf,
        asked: Asked,
        instead: Vec<(Text, Option<Vec<u8>>)>,
    ) -> PyResult<(String, Bound<'py, PyBytes>)> {
        let (sha, index) = py.detach(|| super::keep(&Store { objects }, &asked, &instead))?;
        Ok((sha, PyBytes::new(py, &index)))
    }

    // Returns: The names of the files under folder ``root``, each after ``before``.
    #[pyfunction]
    fn names(py: Python<'_>, root: PathBuf, before: Text) -> PyResult<Vec<Text>> {
        let mut out: Vec<Text> = Vec::new();
        let mut todo = vec![(root, before)];
        py.detach(|| {
            while let Some((here, rel)) = todo.pop() {
                for item in listed(&here).unwrap_or_default() {
                    let rel = within(&rel, &item.name);
                    if !item.folder {
                        out.push(rel);
                    } else if !item.path.is_symlink() {
                        todo.push((item.path, rel));
                    }
                }
            }
        });
        out.sort();
        Ok(out)
    }

    // Returns: super::missing's; ``sources``: each working copy with where the index of it is.
    #[pyfunction]
    fn missing(
        py: Python<'_>,
        objects: PathBuf,
        rows: Val,
        kept: bool,
        sources: Vec<(PathBuf, PathBuf)>,
    ) -> PyResult<Vec<(Text, Text)>> {
        let Val::Dict(rows) = rows else {
            return Err(PyValueError::new_err("not a list Haskap keeps"));
        };
        py.detach(|| {
            let read = |(ws, index): (PathBuf, PathBuf)| (ws, Index::read(&index));
            let sources: Vec<_> = sources.into_iter().map(read).collect();
            super::missing(&Store { objects }, &rows, kept, &sources)
        })
    }
}
