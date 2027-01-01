// harness/platform/shared/native/src/host/kept_copies.rs
// Purpose: Looks over a run's working copy, which may hold tens of thousands of files, without holding up the rest of
//   the program: keeps it as it is, each file by its content and only what changed read again, tells what of a kept
//   one cannot be had back, and takes the snapshot two moments of it are told apart by.
// Used by: lib.rs (harness/host/kept_copies.py, whose header says what is kept and how; harness/host/run_files.py: snapshot).

use std::cell::LazyCell;
use std::collections::{BTreeMap, BTreeSet, HashMap, HashSet};
use std::ffi::{OsStr, OsString};
use std::fs::{File, OpenOptions};
use std::io::{self, Read, Write};
use std::path::{Path, PathBuf};
use std::sync::atomic::{AtomicU64, Ordering};
use std::sync::{Mutex, PoisonError};
use std::time::{SystemTime, UNIX_EPOCH};

use indexmap::IndexMap;
use pyo3::exceptions::{PyOSError, PyValueError};
use pyo3::prelude::*;
use pyo3::types::{PyBytes, PyDict};
use sha2::{Digest, Sha256};

use super::read_before::{MOST, Reading, Sha};
use crate::files::shown;
use crate::py::Text;
use crate::val::{self, Dict, TIGHT, Val};
use crate::walk::{self, About, Folder, Kind, Reader, Walk, python, within};

// How much of a file is read at once.
const CHUNK: usize = 1 << 20;
// A file changed this shortly before it was read may have changed again with the same times.
const RACY_NS: i128 = 20_000_000;
// A list that differs from the last whole one in no more than one file of this many is not written whole.
const PART: usize = 8;
// The index on disk is written again once one file of this many is another than in it, or files this large together.
const SAVED: usize = 16;
const SAVED_BYTES: u64 = 8 << 20;

// Returns: What the link ``name`` in ``at`` names, as Python has it. Errors: Python's own.
fn target(at: &Folder, name: &OsStr) -> PyResult<Text> {
    let to = at.link(name).map_err(|e| python(&e, &at.path.join(name)))?;
    Python::attach(|py| shown(py, &to))
}

// One thing in a folder: its name, as Python has it too, and whether it is a folder, or a link to one.
struct Item {
    name: Text,
    own: OsString,
    folder: bool,
    link: bool,
}

// Returns: What is in folder ``at``, in the order the system gives it. Errors: The folder's.
fn listed(at: &Folder) -> io::Result<Vec<Item>> {
    let all = at.list()?.into_iter().map(|(own, kind)| Item {
        name: walk::text(&own),
        folder: kind == Kind::Folder || kind == Kind::Link && at.leads_to_folder(&own),
        link: kind == Kind::Link,
        own,
    });
    Ok(all.collect())
}

fn hex(digest: impl AsRef<[u8]>) -> String {
    digest.as_ref().iter().map(|b| format!("{b:02x}")).collect()
}

// Hands ``each`` what is in ``file`` a piece at a time.
pub fn pieces(mut file: File, mut each: impl FnMut(&[u8])) -> io::Result<()> {
    let mut piece = Vec::with_capacity(CHUNK.min(1 << 16));
    loop {
        piece.clear();
        if { &mut file }.take(CHUNK as u64).read_to_end(&mut piece)? == 0 {
            return Ok(());
        }
        each(&piece);
    }
}

fn sha_of(file: File) -> io::Result<Sha> {
    let mut sha = Sha256::new();
    pieces(file, |p| sha.update(p))?;
    Ok(sha.finalize().into())
}

// ---------------------------------------------------------------- a snapshot

// What is said of a file.
enum Said {
    Holds(Sha),
    // A link, and what it names.
    Link(Text),
    // What is no file.
    Special,
    Unreadable,
}

impl Said {
    // Returns: It in words.
    fn text(self) -> Text {
        match self {
            Said::Holds(sha) => hex(sha).into(),
            Said::Link(to) => {
                let mut said = Text::from("link:");
                said.push(to);
                said
            }
            Said::Special => "special".into(),
            Said::Unreadable => "unreadable".into(),
        }
    }
}

// Tells ``each`` what every file under ``root`` is (no link followed, .git left out), by its path in it, at most ``most`` of
//   them. ``anew``: each file is read, else those that are as they were when they were last read are not.
fn snapshot(from: &Path, most: usize, anew: bool, mut each: impl FnMut(&Text, Said)) {
    let Ok(root) = Folder::open(from) else {
        return;
    };
    let mut reading = Reading::of(from, anew);
    let mut todo = Walk::new(root, Text::default());
    let mut left = most;
    'all: while let Some((rel, at)) = todo.next() {
        let Ok((at, all)) = at.and_then(|at| listed(&at).map(|all| (at, all))) else {
            continue;
        };
        let (mut folders, mut names): (Vec<Item>, Vec<Item>) =
            all.into_iter().partition(|i| i.folder);
        names.sort_unstable_by(|a, b| a.name.cmp(&b.name));
        for item in names {
            let said = match at.about(&item.own) {
                Ok(a) if a.kind == Kind::Link => target(&at, &item.own).ok().map(Said::Link),
                Ok(a) if a.kind == Kind::File => {
                    reading.sha(&at, &item.own, &a).ok().map(Said::Holds)
                }
                Ok(_) => Some(Said::Special),
                Err(e) => is_gone(&e).then_some(Said::Special),
            };
            each(&within(&rel, &item.name), said.unwrap_or(Said::Unreadable));
            left = left.saturating_sub(1);
            if left == 0 {
                break 'all;
            }
        }
        // (The last put on is the next looked into.)
        folders.sort_unstable_by(|a, b| b.name.cmp(&a.name));
        for item in folders
            .into_iter()
            .filter(|i| !i.name.is(".git") && !i.link)
        {
            let rel = within(&rel, &item.name);
            todo.push(&at, item.own, rel);
        }
    }
    reading.keep(from);
}

// Returns: Whether ``error`` is one Python's Path.is_file() takes for "there is none".
fn is_gone(error: &io::Error) -> bool {
    use io::ErrorKind::{NotADirectory, NotFound};
    matches!(error.kind(), NotFound | NotADirectory)
}

// ---------------------------------------------------------------- what is kept

// How a file's content is kept.
#[derive(Clone, Copy, PartialEq)]
enum How {
    // In the store.
    Here,
    // As the project's own commit has it.
    Project,
    // Only listed.
    Listed,
}

impl How {
    fn letter(self) -> &'static str {
        match self {
            How::Here => "s",
            How::Project => "g",
            How::Listed => "l",
        }
    }
}

// What a file was when it was last read.
#[derive(Clone, Copy)]
struct Seen {
    size: u64,
    changed: i128,
    altered: i128,
    ino: u64,
    mode: u32,
    how: How,
    sha: Sha,
}

impl Seen {
    // Returns: Its row in a list.
    fn row(&self) -> Val {
        let numbers = [self.mode.into(), self.size.into(), self.changed];
        row(numbers, &hex(self.sha), self.how.letter())
    }

    // Returns: Whether its row in a list is that of ``other``.
    fn is_as(&self, other: &Seen) -> bool {
        let row = |s: &Seen| (s.mode, s.size, s.changed, s.sha, s.how);
        row(self) == row(other)
    }
}

// What was read of a working copy before: when, and each file by its path in it, in the order they were come upon.
#[derive(Default)]
struct Index {
    at: i128,
    // The paths, one after another, and where each ends.
    names: Vec<u8>,
    ends: Vec<usize>,
    files: Vec<Seen>,
}

impl Index {
    fn push(&mut self, rel: &Text, seen: Seen) {
        self.names.extend_from_slice(rel.as_ref());
        self.ends.push(self.names.len());
        self.files.push(seen);
    }

    fn name(&self, n: usize) -> &[u8] {
        let from = n.checked_sub(1).map_or(0, |n| self.ends[n]);
        &self.names[from..self.ends[n]]
    }

    // Reads the index in ``path``: a file that is none has nothing.
    fn read(path: &Path) -> Index {
        let mut out = Index::default();
        let Some(doc @ Val::Dict(_)) = unzipped(path) else {
            return out;
        };
        out.at = doc.get("at").and_then(Val::whole).unwrap_or(0);
        let Some(Val::Dict(all)) = doc.get("files") else {
            return out;
        };
        for (rel, row) in all {
            let Some([size, changed, altered, ino, sha, how]) = row.list() else {
                continue;
            };
            let how = [How::Here, How::Project, How::Listed]
                .into_iter()
                .find(|h| how.is(h.letter()));
            let sha = sha.text().and_then(unhex);
            let whole = (size.whole(), changed.whole(), altered.whole(), ino.whole());
            let (Some(size), Some(changed), Some(altered), Some(ino)) = whole else {
                continue;
            };
            let (Ok(size), Ok(ino), Some(sha), Some(how)) =
                (size.try_into(), ino.try_into(), sha, how)
            else {
                continue;
            };
            let seen = Seen {
                size,
                changed,
                altered,
                ino,
                mode: 0,
                how,
                sha,
            };
            out.push(rel, seen);
        }
        out
    }

    // Returns: It as the JSON read() reads.
    fn text(&self) -> Vec<u8> {
        let mut files = Dict::with_capacity(self.files.len());
        for (n, seen) in self.files.iter().enumerate() {
            let what = [
                seen.size.into(),
                seen.changed,
                seen.altered,
                seen.ino.into(),
            ];
            let row = row(what, &hex(seen.sha), seen.how.letter());
            files.insert(Text::part(self.name(n)), row);
        }
        let whole = Val::Dict(Dict::from_iter([
            ("at".into(), number(self.at)),
            ("files".into(), Val::Dict(files)),
        ]));
        val::dumps(&whole, TIGHT)
    }

    // Returns: Whether file ``n``, which is ``now`` so, is as it was when it was last read; false when it may have changed since.
    fn is_known(&self, n: usize, now: &About) -> bool {
        let was = &self.files[n];
        let same = was.size == now.size
            && was.changed == now.changed
            && was.altered == now.altered
            && was.ino == now.ino;
        same && now.changed.max(now.altered) < self.at - RACY_NS
    }
}

// Finds files in an index: those asked for in its own order at once.
struct Finder<'a> {
    of: &'a Index,
    next: usize,
    by_name: Option<HashMap<&'a [u8], usize>>,
}

impl<'a> Finder<'a> {
    fn new(of: &'a Index) -> Finder<'a> {
        Finder {
            of,
            next: 0,
            by_name: None,
        }
    }

    // Returns: Which one file ``rel`` is.
    fn find(&mut self, rel: &Text) -> Option<usize> {
        let of = self.of;
        let rel: &[u8] = rel.as_ref();
        if self.next < of.files.len() && of.name(self.next) == rel {
            self.next += 1;
            return Some(self.next - 1);
        }
        let all = || (0..of.files.len()).map(|n| (of.name(n), n)).collect();
        let n = *self.by_name.get_or_insert_with(all).get(rel)?;
        self.next = n + 1;
        Some(n)
    }
}

// Returns: The 32 bytes that ``text`` writes in hexadecimal digits.
fn unhex(text: &[u8]) -> Option<Sha> {
    let digit = |c: u8| (c as char).to_digit(16).map(|d| d as u8);
    let mut out = [0; 32];
    if text.len() != 64 {
        return None;
    }
    for (to, [a, b]) in out.iter_mut().zip(text.as_chunks::<2>().0) {
        *to = digit(*a)? << 4 | digit(*b)?;
    }
    Some(out)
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
    fn put(&self, chunks: impl FnOnce(&mut dyn FnMut(&[u8])) -> io::Result<()>) -> PyResult<Sha> {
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
            Ok(sha.finalize().into())
        };
        let kept = write().and_then(|sha: Sha| {
            let to = self.path(&hex(sha));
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
    fn put_data(&self, data: &[u8]) -> PyResult<Sha> {
        let sha = crate::hash::sha256(data);
        if self.has(&hex(sha)) {
            return Ok(sha);
        }
        self.put(|each| {
            each(data);
            Ok(())
        })
    }

    fn put_json(&self, doc: Dict) -> PyResult<String> {
        let sha = self.put_data(&val::dumps(&Val::Dict(doc), TIGHT.sorted()));
        sha.map(hex)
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

// Tells which of some folders and files a path is, or is in; those in one folder, asked for one after another, at once.
struct Among<'a> {
    groups: &'a HashSet<Text>,
    // The folder last asked for, and which one it is in.
    folder: Vec<u8>,
    within: Option<&'a Text>,
}

impl<'a> Among<'a> {
    fn new(groups: &'a HashSet<Text>) -> Among<'a> {
        Among {
            groups,
            folder: Vec::new(),
            within: None,
        }
    }

    // Returns: The one path ``rel`` is, or is in, the nearest of several; None for none.
    fn of(&mut self, rel: &Text) -> Option<&'a Text> {
        if self.groups.is_empty() {
            return None;
        }
        let rel: &[u8] = rel.as_ref();
        let last = memchr::memrchr(b'/', rel).filter(|i| *i > 0);
        let folder = last.map_or(&[][..], |i| &rel[..i]);
        if self.folder != folder {
            let ends = memchr::memrchr_iter(b'/', folder).filter(|i| *i > 0);
            self.within = std::iter::once(folder.len())
                .chain(ends)
                .find_map(|end| self.groups.get(&folder[..end]));
            self.folder = folder.to_vec();
        }
        self.groups.get(rel).or(self.within)
    }
}

// Returns: (its sha256, whether it is Git's blob ``oid``) of ``file``, ``size`` bytes long.
fn digests(file: File, size: u64, oid: &str) -> io::Result<(Sha, bool)> {
    let head = format!("blob {size}\0");
    let mut sha = Sha256::new();
    let of_git = match oid.len() {
        40 => {
            let mut git = sha1_smol::Sha1::from(&head);
            pieces(file, |p| {
                sha.update(p);
                git.update(p);
            })?;
            git.digest().to_string()
        }
        64 => {
            let mut git = Sha256::new_with_prefix(&head);
            pieces(file, |p| {
                sha.update(p);
                git.update(p);
            })?;
            hex(git.finalize())
        }
        _ => {
            pieces(file, |p| sha.update(p))?;
            String::new()
        }
    };
    let is_git = !oid.is_empty() && of_git == oid;
    Ok((sha.finalize().into(), is_git))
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
    let Ok(root) = Folder::open(ws) else {
        out.unread.push(".".into());
        return Ok(out);
    };
    let mut todo = Walk::new(root, Text::default());
    while let Some((rel, at)) = todo.next() {
        let Ok((at, all)) = at.and_then(|at| listed(&at).map(|all| (at, all))) else {
            out.unread
                .push(if rel.is_empty() { ".".into() } else { rel });
            continue;
        };
        let (folders, names): (Vec<Item>, Vec<Item>) = all.into_iter().partition(|i| i.folder);
        let about = |item: &Item| {
            let now = at.about(&item.own);
            now.map_err(|e| python(&e, &at.path.join(&item.own)))
        };
        let mut inside = Vec::new();
        for item in folders {
            let rel = within(&rel, &item.name);
            let now = about(&item)?;
            if now.kind == Kind::Link {
                out.links.insert(rel, Val::Str(target(&at, &item.own)?));
            } else {
                out.folders.insert(rel.clone(), Val::Int(now.mode.into()));
                inside.push((item.own, rel));
            }
        }
        for item in names {
            let rel = within(&rel, &item.name);
            if apart(&rel) {
                continue;
            }
            let now = about(&item)?;
            match now.kind {
                Kind::Link => {
                    out.links.insert(rel, Val::Str(target(&at, &item.own)?));
                }
                Kind::File => {
                    out.files.insert(rel, now);
                }
                // (A running program's, not the project's.)
                Kind::Folder | Kind::Other => {}
            }
        }
        for (name, rel) in inside.into_iter().rev() {
            todo.push(&at, name, rel);
        }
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
    // (Called when it is needed.)
    ignored: Py<PyAny>,
    limits: Limits,
    began: i64,
}

// ---------------------------------------------------------------- the lists of a working copy

// A list as it was last kept, of the whole working copy or of a folder that is only listed.
struct Part {
    // The last one written whole, how many files it has, and its links and folders (marks of them).
    on: String,
    size: usize,
    aside: [Sha; 2],
    // What is another than there: the rows of files, and files that are gone.
    rows: BTreeMap<Text, Val>,
    gone: BTreeSet<Text>,
    // The last one, and all of it but its files (a mark).
    last: String,
    said: Sha,
    // Whether a file is another than in the last one.
    is_new: bool,
}

impl Part {
    fn new() -> Part {
        Part {
            on: String::new(),
            size: 0,
            aside: [[0; 32]; 2],
            rows: BTreeMap::new(),
            gone: BTreeSet::new(),
            last: String::new(),
            said: [0; 32],
            is_new: true,
        }
    }

    fn set(&mut self, rel: &Text, row: Val) {
        self.gone.remove(rel);
        self.rows.insert(rel.clone(), row);
        self.is_new = true;
    }

    fn drop(&mut self, rel: Text) {
        self.rows.remove(&rel);
        self.gone.insert(rel);
        self.is_new = true;
    }

    // Keeps the list as it is now: ``links`` and ``folders`` in it, ``more``, and ``files``: all its rows, for one written
    //   whole. One that is as the last was is not written again, and one that is much as the last whole one tells only what is
    //   another: {"on": that one, "changed": {path: row}, "gone": [path]}, and what of the rest is another.
    // Returns: Its sha256. Errors: Python's own OSError.
    fn kept(
        &mut self,
        store: &Store,
        [links, folders]: [Dict; 2],
        more: Dict,
        files: impl FnOnce() -> Dict,
    ) -> PyResult<String> {
        let mark = |of: &Val| crate::hash::sha256(&val::dumps(of, TIGHT.sorted()));
        let (links, folders, more) = (Val::Dict(links), Val::Dict(folders), Val::Dict(more));
        let aside = [mark(&links), mark(&folders)];
        let said = crate::hash::sha256(&[aside[0], aside[1], mark(&more)].concat());
        let is_there = store.has(&self.on);
        if !self.is_new && said == self.said && is_there && store.has(&self.last) {
            return Ok(self.last.clone());
        }
        let Val::Dict(mut doc) = more else {
            return Err(PyValueError::new_err("not a list Haskap keeps"));
        };
        let is_little = (self.rows.len() + self.gone.len()) * PART <= self.size;
        let is_whole = !is_little || !is_there;
        if is_whole {
            let files = files();
            self.size = files.len();
            doc.insert("files".into(), Val::Dict(files));
        } else {
            let rows = self
                .rows
                .iter()
                .map(|(rel, row)| (rel.clone(), row.clone()));
            let gone = self.gone.iter().cloned().map(Val::Str).collect();
            doc.insert("on".into(), Val::str(&self.on));
            doc.insert("changed".into(), Val::Dict(rows.collect()));
            doc.insert("gone".into(), Val::List(gone));
        }
        for (n, (name, all)) in [("links", links), ("dirs", folders)]
            .into_iter()
            .enumerate()
        {
            if is_whole || aside[n] != self.aside[n] {
                doc.insert(name.into(), all);
            }
        }
        let sha = store.put_json(doc)?;
        if is_whole {
            (self.on, self.aside) = (sha.clone(), aside);
            (self.rows, self.gone) = (BTreeMap::new(), BTreeSet::new());
        }
        (self.last, self.said, self.is_new) = (sha.clone(), said, false);
        Ok(sha)
    }
}

// What this program knows of a working copy it kept: what was read of it, and the lists of it.
#[derive(Default)]
struct Held {
    read: Index,
    // The list of the whole, and that of each folder that is only listed; none when a program before this one kept it.
    whole: Option<Part>,
    groups: BTreeMap<Text, Part>,
    // The files last kept as given, not as they were there.
    given: Vec<Text>,
    // How many files, and bytes, are another than in the index on disk.
    unsaved: (usize, u64),
}

// The working copies known, each by the index of it, the latest last.
static HELD: Mutex<Vec<(PathBuf, Held)>> = Mutex::new(Vec::new());

// Keeps working copy ``ws`` as it is now; ``instead``: files at its top whose content is not kept as it is there, but as
//   given (None: left out).
// Returns: The sha256 of its list, and the index of what was read, None when the one on disk will do: what it does not
//   know is read once more by a program that begins with it. Errors: Python's own OSError.
fn keep(
    store: &Store,
    asked: &Asked,
    instead: &[(Text, Option<Vec<u8>>)],
) -> PyResult<(String, Option<Vec<u8>>)> {
    let held = {
        let mut all = HELD.lock().unwrap_or_else(PoisonError::into_inner);
        let at = all.iter().position(|(index, _)| *index == asked.index);
        at.map(|at| all.remove(at).1)
    };
    let mut held = held.unwrap_or_else(|| Held {
        read: Index::read(&asked.index),
        ..Held::default()
    });
    let own: HashSet<Text> = match unzipped(&asked.own) {
        Some(Val::List(all)) => { all.into_iter() }
            .filter_map(|v| match v {
                Val::Str(name) => Some(name),
                _ => None,
            })
            .collect(),
        _ => HashSet::new(),
    };
    // (Read only when a file changed.)
    let tree = LazyCell::new(|| asked.tree.as_ref().and_then(|t| unzipped(t)));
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
    let root = Folder::open(&asked.ws).map_err(|e| python(&e, &asked.ws))?;
    let mut reader = Reader::new(root);
    let old = std::mem::take(&mut held.read);
    let mut finder = Finder::new(&old);
    let was: Vec<Option<usize>> = files.keys().map(|rel| finder.find(rel)).collect();
    let groups = asked.groups(&files, |n, now| {
        was[n].is_some_and(|w| old.files[w].how == How::Project && old.is_known(w, now))
    })?;
    // (Other folders are only listed than before: every list is written whole.)
    let is_same =
        held.groups.len() == groups.len() && groups.iter().all(|g| held.groups.contains_key(g));
    let is_going_on = held.whole.is_some() && is_same;
    let mut whole = held.whole.take().unwrap_or_else(Part::new);
    let mut parts = std::mem::take(&mut held.groups);
    if !is_going_on {
        whole = Part::new();
        parts = groups.iter().map(|g| (g.clone(), Part::new())).collect();
    }
    let mut read = Index {
        at: asked.began.into(),
        names: Vec::with_capacity(old.names.len()),
        ends: Vec::with_capacity(files.len()),
        files: Vec::with_capacity(files.len()),
    };
    let mut among = Among::new(&groups);
    // Does ``what`` to each list path ``rel`` is in.
    let mut each = |rel: &Text, what: &mut dyn FnMut(&mut Part)| {
        if among.of(rel).is_none() {
            return what(&mut whole);
        }
        // (One in a folder in another is in both.)
        let inside = parts.iter_mut().filter(|(group, _)| is_under(rel, group));
        inside.for_each(|(_, part)| what(part));
    };
    let mut is_there = vec![false; old.files.len()];
    let mut rows = Vec::new();
    let mut listed_in = Among::new(&groups);
    for ((rel, now), was) in files.iter().zip(was) {
        let listed = listed_in.of(rel).is_some() || now.size > asked.limits.file_bytes;
        let known = was.filter(|w| old.is_known(*w, now));
        let known = known.map(|w| old.files[w]).filter(|w| match w.how {
            How::Here => store.has(&hex(w.sha)),
            How::Listed => listed,
            How::Project => true,
        });
        let (sha, how) = match known {
            Some(was) => (was.sha, was.how),
            None => {
                let path = walk::path_of(rel)?;
                let file = reader.file(&path);
                let file = file.and_then(|f| digests(f, now.size, oid(rel).unwrap_or("")));
                let Ok((mut sha, is_git)) = file else {
                    unread.push(rel.clone());
                    continue;
                };
                let how = if is_git {
                    How::Project
                } else if listed {
                    How::Listed
                } else {
                    How::Here
                };
                if how == How::Here && !store.has(&hex(sha)) {
                    match store.put(|each| pieces(reader.file(&path)?, each)) {
                        Ok(kept) => sha = kept,
                        Err(e) if Python::attach(|py| e.is_instance_of::<PyOSError>(py)) => {
                            unread.push(rel.clone());
                            continue;
                        }
                        Err(e) => return Err(e),
                    }
                }
                (sha, how)
            }
        };
        let seen = Seen {
            size: now.size,
            changed: now.changed,
            altered: now.altered,
            ino: now.ino,
            mode: now.mode,
            how,
            sha,
        };
        if let Some(was) = was {
            is_there[was] = true;
        }
        if known.is_none() {
            held.unsaved.0 += 1;
            held.unsaved.1 += now.size;
        }
        if !was.is_some_and(|w| old.files[w].is_as(&seen)) {
            rows.push((rel, seen.row()));
        }
        read.push(rel, seen);
    }
    if is_going_on {
        let gone = is_there.iter().enumerate().filter(|(_, there)| !**there);
        for rel in gone.map(|(n, _)| Text::part(old.name(n))) {
            held.unsaved.0 += 1;
            each(&rel, &mut |part| part.drop(rel.clone()));
        }
        for rel in std::mem::take(&mut held.given) {
            each(&rel, &mut |part| part.drop(rel.clone()));
        }
        for (rel, row) in rows {
            each(rel, &mut |part| part.set(rel, row.clone()));
        }
    }
    let mut given = Vec::new();
    for (rel, data) in instead {
        if let Some(data) = data {
            let sha = store.put_data(data)?;
            let what = [0o600, data.len() as i128, asked.began.into()];
            given.push((rel.clone(), row(what, &hex(sha), How::Here.letter())));
        }
    }
    for (rel, row) in &given {
        each(rel, &mut |part| part.set(rel, row.clone()));
    }
    held.given = given.iter().map(|(rel, _)| rel.clone()).collect();
    // The rows of every file in the list of ``group``, or of the whole.
    let rows_of = |group: Option<&Text>| -> Dict {
        let mut among = Among::new(&groups);
        let mut is_in = |rel: &Text| match group {
            Some(group) => is_under(rel, group),
            None => among.of(rel).is_none(),
        };
        let all = (0..read.files.len()).map(|n| (Text::part(read.name(n)), &read.files[n]));
        let mut rows: Dict = { all.filter(|(rel, _)| is_in(rel)) }
            .map(|(rel, seen)| (rel, seen.row()))
            .collect();
        rows.extend(given.iter().filter(|(rel, _)| is_in(rel)).cloned());
        rows
    };
    // (A folder that is only listed has a list of its own, kept once while it does not change.)
    let mut aside: BTreeMap<Text, [Dict; 2]> = { groups.iter() }
        .map(|g| (g.clone(), Default::default()))
        .collect();
    let mut mine: [Dict; 2] = Default::default();
    let mut among = Among::new(&groups);
    for (n, all) in [links, folders].into_iter().enumerate() {
        for (rel, one) in all {
            if among.of(&rel).is_none() {
                mine[n].insert(rel, one);
                continue;
            }
            for (_, part) in aside.iter_mut().filter(|(group, _)| is_under(&rel, group)) {
                part[n].insert(rel.clone(), one.clone());
            }
        }
    }
    let mut lists = Dict::new();
    for (group, part) in &mut parts {
        let aside = aside.remove(group).unwrap_or_default();
        let sha = part.kept(store, aside, Dict::new(), || rows_of(Some(group)))?;
        lists.insert(group.clone(), Val::str(sha));
    }
    unread.sort();
    unread.dedup();
    let unread = unread.into_iter().map(Val::Str).collect();
    let more = Dict::from_iter([
        ("groups".into(), Val::Dict(lists)),
        ("base".into(), Val::Str(asked.base.clone())),
        ("unread".into(), Val::List(unread)),
    ]);
    let sha = whole.kept(store, mine, more, || rows_of(None))?;
    let (files, bytes) = held.unsaved;
    let is_much = files * SAVED > read.files.len() || bytes > SAVED_BYTES;
    let index = (is_much || !asked.index.is_file()).then(|| read.text());
    if index.is_some() {
        held.unsaved = (0, 0);
    }
    (held.read, held.whole, held.groups) = (read, Some(whole), parts);
    let mut all = HELD.lock().unwrap_or_else(PoisonError::into_inner);
    if all.len() >= MOST {
        all.remove(0);
    }
    all.push((asked.index.clone(), held));
    Ok((sha, index))
}

impl Asked {
    // Returns: The folders and files .gitignore keeps out of the project that are too large to be kept whole, of the
    //   ``files`` there are. ``is_project``: whether file n is as the project's own commit has it. (Git is asked only when what
    //   is not the project's own is, all of it together, more than one of them may be.)
    // Errors: What asking gives.
    fn groups(
        &self,
        files: &IndexMap<Text, About>,
        is_project: impl Fn(usize, &About) -> bool,
    ) -> PyResult<HashSet<Text>> {
        let (mut most_files, mut most_bytes) = (0, 0);
        for (n, (rel, now)) in files.iter().enumerate() {
            if !rel.starts_with(".git/") && !is_project(n, now) {
                most_files += 1;
                most_bytes += now.size;
            }
        }
        if most_files <= self.limits.group_files && most_bytes <= self.limits.group_bytes {
            return Ok(HashSet::new());
        }
        let ignored: Vec<Text> = Python::attach(|py| self.ignored.bind(py).call0()?.extract())?;
        Ok(large(&ignored, files, self.limits))
    }
}

// Returns: Whether path ``rel`` is ``group`` or in it.
fn is_under(rel: &Text, group: &Text) -> bool {
    let rest = rel.as_ref().strip_prefix(group.as_ref());
    rest.is_some_and(|r| r.is_empty() || r[0] == b'/')
}

// Returns: Those of ``ignored`` too large to be kept whole.
fn large(ignored: &[Text], files: &IndexMap<Text, About>, limits: Limits) -> HashSet<Text> {
    let names: HashSet<Text> = ignored.iter().cloned().collect();
    let mut sizes: HashMap<&Text, (u64, usize)> = HashMap::new();
    let mut among = Among::new(&names);
    for (rel, now) in files {
        if let Some(group) = among.of(rel) {
            let size = sizes.entry(group).or_default();
            size.0 += now.size;
            size.1 += 1;
        }
    }
    let over = |(b, n): (u64, usize)| b > limits.group_bytes || n > limits.group_files;
    let over = sizes.into_iter().filter(|(_, s)| over(*s));
    over.map(|(group, _)| group.clone()).collect()
}

// Returns: The paths of ``rows`` (a list's files) that are not to be had: neither kept in ``store`` (one that is to be, for
//   ``kept``) nor as they were in one of the working copies ``sources``, each with the index of it; with how each was kept.
fn missing<'a>(
    store: &Store,
    rows: &Dict,
    kept: bool,
    sources: &'a [(PathBuf, Index)],
) -> PyResult<Vec<(Text, Text)>> {
    let mut out = Vec::new();
    let open = |(ws, index): &'a (PathBuf, Index)| {
        Some((
            Reader::new(Folder::open(ws).ok()?),
            index,
            Finder::new(index),
        ))
    };
    let mut sources: Vec<_> = sources.iter().filter_map(open).collect();
    for (rel, row) in rows {
        let Some([_, size, _, Val::Str(sha), Val::Str(how)]) = row.list() else {
            return Err(PyValueError::new_err("not a list Haskap keeps"));
        };
        if kept && how.is("s") && store.has(sha.plain().unwrap_or_default()) {
            continue;
        }
        let mut there = false;
        let path = walk::path_of(rel)?;
        for (reader, index, finder) in &mut sources {
            let now = reader.way(&path).and_then(|(at, name)| at.about(name));
            let Ok(now) = now else {
                continue;
            };
            if now.kind != Kind::File || size.whole() != Some(now.size.into()) {
                continue;
            }
            let is = match finder.find(rel).filter(|n| index.is_known(*n, &now)) {
                Some(n) => Ok(index.files[n].sha),
                None => reader.file(&path).and_then(sha_of),
            };
            let same = is.is_ok_and(|is| sha.is(&hex(is)));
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

// Copies plain file ``name`` in ``at`` to ``to``, handing each piece to ``each``. Returns: Its bytes. Errors: The system's.
fn copy(at: &Folder, name: &OsStr, to: &Path, mut each: impl FnMut(&[u8])) -> io::Result<u64> {
    let from = at.file(name)?;
    let (mut out, mut wrong, mut size) = (File::create(to)?, None, 0);
    pieces(from, |piece| {
        each(piece);
        size += piece.len() as u64;
        if wrong.is_none() {
            wrong = out.write_all(piece).err();
        }
    })?;
    wrong.map_or(Ok(size), Err)
}

#[pymodule(name = "kept_copies")]
pub mod part {
    use super::*;

    // Returns: (path, what it is) of every file under ``root``, at most ``most`` of them.
    #[pyfunction]
    fn snapshot(py: Python<'_>, root: PathBuf, most: usize) -> PyResult<Bound<'_, PyDict>> {
        let out = PyDict::new(py);
        let mut all = Vec::new();
        py.detach(|| super::snapshot(&root, most, true, |rel, said| all.push((rel.clone(), said))));
        for (rel, said) in all {
            out.set_item(rel, said.text())?;
        }
        Ok(out)
    }

    // Returns: What tells folder ``root`` as it is now from itself changed: the sha256 of its snapshot, for which only the
    //   files that changed since the last one are read.
    #[pyfunction]
    fn mark(py: Python<'_>, root: PathBuf, most: usize) -> String {
        py.detach(|| {
            let mut whole = Sha256::new();
            super::snapshot(&root, most, false, |rel, said| {
                let (kind, said) = match &said {
                    Said::Holds(sha) => (0, &sha[..]),
                    Said::Link(to) => (1, to.as_ref()),
                    Said::Special => (2, &[][..]),
                    Said::Unreadable => (3, &[][..]),
                };
                let rel: &[u8] = rel.as_ref();
                for of in [rel.len(), said.len(), kind] {
                    whole.update((of as u64).to_le_bytes());
                }
                whole.update(rel);
                whole.update(said);
            });
            hex(whole.finalize())
        })
    }

    // Returns: (the sha256 of the list of the working copy ``asked`` names, the index of it as JSON, None when the one on
    //   disk will do).
    #[pyfunction]
    fn keep<'py>(
        py: Python<'py>,
        objects: PathBuf,
        asked: Asked,
        instead: Vec<(Text, Option<Vec<u8>>)>,
    ) -> PyResult<(String, Option<Bound<'py, PyBytes>>)> {
        let (sha, index) = py.detach(|| super::keep(&Store { objects }, &asked, &instead))?;
        Ok((sha, index.map(|index| PyBytes::new(py, &index))))
    }

    // Returns: The names of the files under folder ``rel`` of ``ws``, each after ``rel``; none where that is no folder, or a
    //   link is on the way to it.
    #[pyfunction]
    fn names(py: Python<'_>, ws: PathBuf, rel: Text) -> PyResult<Vec<Text>> {
        let mut out: Vec<Text> = Vec::new();
        let path = walk::path_of(&rel)?;
        py.detach(|| {
            let Ok(root) = Folder::open(&ws).and_then(|ws| ws.at(&path)) else {
                return;
            };
            let mut todo = Walk::new(root, rel);
            while let Some((rel, at)) = todo.next() {
                let Ok((at, all)) = at.and_then(|at| listed(&at).map(|all| (at, all))) else {
                    continue;
                };
                for item in all {
                    let rel = within(&rel, &item.name);
                    if !item.folder {
                        out.push(rel);
                    } else if !item.link {
                        todo.push(&at, item.own, rel);
                    }
                }
            }
        });
        out.sort();
        Ok(out)
    }

    // Copies the plain files under folder ``rel`` of ``ws`` to ``dest``, but for those it has already.
    // Errors: Python's own OSError.
    #[pyfunction]
    fn add(py: Python<'_>, ws: PathBuf, rel: Text, dest: PathBuf) -> PyResult<()> {
        let path = walk::path_of(&rel)?;
        py.detach(|| {
            let Ok(root) = Folder::open(&ws).and_then(|ws| ws.at(&path)) else {
                return Ok(());
            };
            let mut todo = Walk::new(root, Text::default());
            while let Some((rel, at)) = todo.next() {
                let Ok((at, all)) = at.and_then(|at| at.list().map(|all| (at, all))) else {
                    continue;
                };
                let to = dest.join(walk::path_of(&rel)?);
                std::fs::create_dir_all(&to).map_err(|e| python(&e, &to))?;
                for (name, kind) in all {
                    let to = to.join(&name);
                    if kind == Kind::Folder {
                        let rel = within(&rel, &walk::text(&name));
                        todo.push(&at, name, rel);
                    } else if kind == Kind::File && !to.exists() {
                        copy(&at, &name, &to, |_| ()).map_err(|e| python(&e, &to))?;
                    }
                }
            }
            Ok(())
        })
    }

    // Copies file ``rel`` of ``ws`` to ``to`` when it is a plain file of ``size`` bytes and sha256 ``sha``.
    // Returns: Whether it was; nothing is left at ``to`` when not.
    #[pyfunction]
    fn take(
        py: Python<'_>,
        ws: PathBuf,
        rel: Text,
        to: PathBuf,
        size: u64,
        sha: &str,
    ) -> PyResult<bool> {
        let path = walk::path_of(&rel)?;
        Ok(py.detach(|| {
            let Ok(ws) = Folder::open(&ws) else {
                return false;
            };
            let Ok((at, name)) = ws.way(&path) else {
                return false;
            };
            if at
                .about(name)
                .is_ok_and(|a| a.kind != Kind::File || a.size != size)
            {
                return false;
            }
            let mut read = Sha256::new();
            let copied = copy(&at, name, &to, |piece| read.update(piece));
            if copied.is_ok_and(|n| n == size) && hex(read.finalize()) == sha {
                return true;
            }
            let _ = std::fs::remove_file(&to);
            false
        }))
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
