// harness/platform/shared/native/src/entries/places.rs
// Purpose: The files of a run on another machine, on this side: the digest a tree is kept there by, whether a file to be
//   sent holds an account key, and what came back: judged (no link that leads out of its place, no folder moved from
//   under a place the jail could not change) and put back on the person's own files.
// Used by: harness/platform/shared/native/src/lib.rs, for harness/entries/remote.py.

use std::collections::{BTreeSet, HashMap, HashSet};
use std::ffi::OsString;
use std::fs;
use std::io::{self, Read};
use std::path::{Path, PathBuf};
use std::sync::Mutex;
use std::time::{Duration, SystemTime};

use indexmap::IndexMap;
use pyo3::prelude::*;
use pyo3::sync::MutexExt;

use crate::data::Any;
use crate::disk::{bytes_of, joined, normal, path_of, python_name, refused_at};
use crate::hash;

// The folders neither sent nor counted in a tree's digest (harness.entries.remote_agent.SKIP).
const SKIP: &[u8] = b"__pycache__";

// Returns: The permission bits of ``is``.
fn mode_of(is: &fs::Metadata) -> u32 {
    #[cfg(unix)]
    return std::os::unix::fs::PermissionsExt::mode(&is.permissions()) & 0o7777;
    #[cfg(not(unix))]
    return if is.permissions().readonly() {
        0o444
    } else {
        0o666
    };
}

fn set_mode(path: &Path, mode: u32) -> PyResult<()> {
    #[cfg(unix)]
    let to = <fs::Permissions as std::os::unix::fs::PermissionsExt>::from_mode(mode);
    #[cfg(not(unix))]
    let to = {
        let mut to = fs::metadata(path)
            .map_err(|e| refused_at(&e, path))?
            .permissions();
        to.set_readonly(mode & 0o200 == 0);
        to
    };
    fs::set_permissions(path, to).map_err(|e| refused_at(&e, path))
}

fn is_link(path: &Path) -> bool {
    fs::symlink_metadata(path).is_ok_and(|is| is.is_symlink())
}

// Returns: Whether anything is at ``path``, a link that leads nowhere too.
fn is_there(path: &Path) -> bool {
    fs::symlink_metadata(path).is_ok()
}

fn link_of(path: &Path) -> PyResult<Vec<u8>> {
    let to = fs::read_link(path).map_err(|e| refused_at(&e, path))?;
    Ok(bytes_of(to.as_os_str()))
}

fn whole(path: &Path) -> PyResult<Vec<u8>> {
    fs::read(path).map_err(|e| refused_at(&e, path))
}

// Returns: The names in ``folder`` as the system lists them, each with whether it is a folder (a link to one too).
fn names(folder: &Path) -> io::Result<Vec<(Vec<u8>, bool)>> {
    let each = |one: io::Result<fs::DirEntry>| {
        let one = one?;
        let is_folder = match one.file_type() {
            Ok(is) if !is.is_symlink() => is.is_dir(),
            _ => one.path().is_dir(),
        };
        Ok((bytes_of(&one.file_name()), is_folder))
    };
    fs::read_dir(folder)?.map(each).collect()
}

fn under(folder: &Path, name: &[u8]) -> PathBuf {
    folder.join(path_of(name))
}

fn after(rel: &[u8], name: &[u8]) -> Vec<u8> {
    if rel.is_empty() {
        name.into()
    } else {
        [rel, b"/", name].concat()
    }
}

// --- a tree's digest --------------------------------------------------------------------------------------------------

// Tells ``each`` every folder, file and link of the tree at ``top`` that is sent, with its name in the tree, in the order
// its digest has them.
fn walk(top: &Path, each: &mut impl FnMut(&[u8], &Path) -> PyResult<()>) -> PyResult<()> {
    each(b".", top)?;
    if is_link(top) || !top.is_dir() {
        return Ok(());
    }
    let mut waiting = vec![(Vec::new(), top.to_path_buf())];
    while let Some((rel, folder)) = waiting.pop() {
        let mut all = names(&folder).unwrap_or_default();
        all.retain(|(name, is_folder)| !(*is_folder && name == SKIP));
        all.sort();
        let mut inside = Vec::new();
        for (name, is_folder) in all {
            let (rel, path) = (after(&rel, &name), under(&folder, &name));
            each(&rel, &path)?;
            if is_folder && !is_link(&path) {
                inside.push((rel, path));
            }
        }
        waiting.extend(inside.into_iter().rev());
    }
    Ok(())
}

// What a tree is now, told without reading its files, or None when something in it changed only just now (it could
// change again and look the same).
fn state(py: Python<'_>, top: &Path) -> PyResult<Option<String>> {
    let (said, is_settled) = look(py, top)?;
    Ok(is_settled.then_some(said))
}

// Returns: What a tree is now, told without reading its files. Errors: OSError.
#[pyfunction]
fn mark(py: Python<'_>, top: PathBuf) -> PyResult<String> {
    Ok(look(py, &top)?.0)
}

// Returns: (what a tree is now, told without reading its files; whether nothing in it changed only just now).
fn look(py: Python<'_>, top: &Path) -> PyResult<(String, bool)> {
    py.detach(|| {
        let now = SystemTime::now();
        let mut is_settled = true;
        let mut said = Vec::new();
        walk(top, &mut |rel, path| {
            let is = fs::symlink_metadata(path).map_err(|e| refused_at(&e, path))?;
            #[cfg(unix)]
            let (own, changed) = {
                use std::os::unix::fs::MetadataExt;
                let (seconds, part) = (is.ctime(), is.ctime_nsec());
                let at = Duration::new(seconds.unsigned_abs(), part.unsigned_abs() as u32);
                (
                    format!("{} {} {seconds}.{part}", is.dev(), is.ino()),
                    SystemTime::UNIX_EPOCH + at,
                )
            };
            // (No time here that a program could not set back: read each time.)
            #[cfg(not(unix))]
            let (own, changed) = (String::new(), now);
            let age = now.duration_since(changed).unwrap_or_default();
            is_settled &= age > Duration::from_secs(2);
            let at = is.modified().ok();
            said.extend(rel);
            said.extend(format!("\0{} {:o} {at:?} {own}\0", is.len(), mode_of(&is)).bytes());
            Ok(())
        })?;
        Ok((hash::hex(&hash::sha256(&said)), is_settled))
    })
}

// What a tree that is sent holds, in the order its digest has it.
enum Held {
    Folder,
    // What it leads to.
    Link(Vec<u8>),
    // Whether it may be run, how long it was when it was looked at, and the digest of what was read.
    File(bool, u64, String),
}

// Returns: Every folder, file and link of the tree at ``top`` that is sent, by its name in the tree. Errors: OSError.
fn held(top: &Path) -> PyResult<Vec<(Vec<u8>, Held)>> {
    let mut all = Vec::new();
    let mut files = Vec::new();
    walk(top, &mut |rel, path| {
        let is = fs::symlink_metadata(path).map_err(|e| refused_at(&e, path))?;
        if is.is_symlink() {
            all.push((rel.to_vec(), Held::Link(link_of(path)?)));
        } else if is.is_dir() {
            all.push((rel.to_vec(), Held::Folder));
        } else if is.is_file() {
            let runs = mode_of(&is) & 0o111 != 0;
            all.push((rel.to_vec(), Held::File(runs, is.len(), String::new())));
            files.push(path.to_path_buf());
        }
        // Anything else (a socket, a pipe, a device) is neither digested nor shipped.
        Ok(())
    })?;
    let mut digests = files.iter().zip(hash::of_files(&files));
    for (_, what) in &mut all {
        if let Held::File(_, _, digest) = what
            && let Some((path, read)) = digests.next()
        {
            *digest = read.map_err(|e| refused_at(&e, path))?;
        }
    }
    Ok(all)
}

// Returns: The digest of a tree that holds ``all``.
fn digest_of(all: &[(Vec<u8>, Held)]) -> String {
    let mut said = Vec::new();
    for (rel, what) in all {
        match what {
            Held::Folder => said.extend([&b"D\0"[..], rel, b"\0"].concat()),
            Held::Link(to) => said.extend([&b"L\0"[..], rel, b"\0", to, b"\0"].concat()),
            Held::File(runs, _, digest) => {
                let runs = if *runs { b"x" } else { b"-" };
                said.extend([&b"F\0"[..], rel, b"\0", runs, digest.as_bytes(), b"\0"].concat());
            }
        }
    }
    hash::hex(&hash::sha256(&said))
}

// Returns: The digest of the tree at ``top``. Errors: OSError.
fn digest(top: &Path) -> PyResult<String> {
    Ok(digest_of(&held(top)?))
}

// What ``seen`` tells of one thing: what it is ("folder", "link", "file" or, one that may be run, "program"), how long a
// file is, and its digest (of a link, what it leads to).
type Seen = (&'static str, u64, Told);

// What SQLite keeps in memory of a database's log, in a file beside it that every program with the database open shares.
const SHARED: &[u8] = b"-shm";

// Makes what SQLite shares beside each database of ``all``, the tree at ``top``, an empty file. (It changes at any moment
// without the file's times saying so, and SQLite makes it anew of the log, also in an empty one of a folder that cannot be
// written, but not without one there.) A file that only has such a name stays as it is.
fn without_shared(top: &Path, all: &mut [(Vec<u8>, Held)]) {
    let files: HashSet<&[u8]> = all
        .iter()
        .filter(|(_, what)| matches!(what, Held::File(..)))
        .map(|(rel, _)| rel.as_slice())
        .collect();
    let of_databases: Vec<usize> = (0..all.len())
        .filter(|&i| {
            let rel = all[i].0.as_slice();
            let db = rel.strip_suffix(SHARED);
            files.contains(rel)
                && db.is_some_and(|db| files.contains(db) && is_database(&under(top, db)))
        })
        .collect();
    for i in of_databases {
        if let Held::File(_, long, digest) = &mut all[i].1 {
            (*long, *digest) = (0, hash::hex(&hash::sha256(b"")));
        }
    }
}

// Returns: Whether the file at ``path`` is a SQLite database.
fn is_database(path: &Path) -> bool {
    let mut first = [0; 16];
    fs::File::open(path).is_ok_and(|mut f| f.read_exact(&mut first).is_ok())
        && &first == b"SQLite format 3\0"
}

// Returns: (the digest of the tree at ``top``, {the name in it of every folder, file and link that is sent: what it is}),
//   what SQLite shares beside a database as the empty file that is sent of it; nothing of ``left``, names in it that stay
//   here, nor of what is in those. Errors: OSError.
#[pyfunction]
#[pyo3(signature = (top, left=vec![]))]
fn seen<'py>(
    py: Python<'py>,
    top: PathBuf,
    left: Vec<PathBuf>,
) -> PyResult<(String, Bound<'py, pyo3::types::PyDict>)> {
    let all = py.detach(|| {
        let mut all = held(&top)?;
        for name in left.iter().map(|p| bytes_of(p.as_os_str())) {
            let is_in = |rel: &[u8]| {
                rel.strip_prefix(&name[..])
                    .is_some_and(|rest| rest.is_empty() || rest[0] == b'/')
            };
            all.retain(|(rel, _)| !is_in(rel));
        }
        without_shared(&top, &mut all);
        Ok::<_, PyErr>(all)
    })?;
    let digest = digest_of(&all);
    let out = pyo3::types::PyDict::new(py);
    for (rel, what) in all {
        let told: Seen = match what {
            Held::Folder => ("folder", 0, Told(Vec::new())),
            Held::Link(to) => ("link", 0, Told(to)),
            Held::File(runs, long, digest) => (
                if runs { "program" } else { "file" },
                long,
                Told(digest.into_bytes()),
            ),
        };
        out.set_item(Told(rel), told)?;
    }
    Ok((digest, out))
}

// The digests of the trees read so far, each while every file in it is as it was.
#[pyclass(frozen)]
#[derive(Default)]
struct Digests(Mutex<HashMap<PathBuf, (String, String)>>);

#[pymethods]
impl Digests {
    #[new]
    fn new() -> Self {
        Digests::default()
    }

    // Returns: The digest of the tree at ``path``, as harness.entries.remote_agent.tree_digest makes it on the machine.
    // Errors: OSError.
    fn of(&self, py: Python<'_>, path: PathBuf) -> PyResult<String> {
        let lock = || {
            let held = self.0.lock_py_attached(py);
            held.unwrap_or_else(|e| e.into_inner())
        };
        let now = state(py, &path)?;
        if let Some(now) = &now
            && let Some((was, digest)) = lock().get(&path)
            && was == now
        {
            return Ok(digest.clone());
        }
        let digest = py.detach(|| digest(&path))?;
        if now.is_some() && state(py, &path)? == now {
            let mut held = lock();
            // (A few hundred are the trees of all that is installed; more are copies long gone.)
            if held.len() >= 512 {
                held.clear();
            }
            held.insert(path, (now.unwrap_or_default(), digest.clone()));
        }
        Ok(digest)
    }
}

// --- account keys -----------------------------------------------------------------------------------------------------

// Returns: Whether the file at ``path`` holds one of ``keys``. (One that cannot be read is not sent either.)
fn holds(path: &Path, keys: &[memchr::memmem::Finder<'_>], longest: usize) -> bool {
    let Ok(mut file) = fs::File::open(path) else {
        return false;
    };
    let mut held = Vec::new();
    loop {
        let had = held.len();
        let Ok(read) = (&mut file).take(1 << 20).read_to_end(&mut held) else {
            return false;
        };
        if keys.iter().any(|key| key.find(&held).is_some()) {
            return true;
        }
        if read == 0 {
            return false;
        }
        // (A key may stand across two pieces.)
        let keep = longest.saturating_sub(1).min(had + read);
        held.drain(..had + read - keep);
    }
}

// Returns: Whether a file in ``src`` (or ``src`` itself) holds one of ``keys``.
#[pyfunction]
fn holds_key(py: Python<'_>, src: PathBuf, keys: Vec<Vec<u8>>) -> bool {
    py.detach(|| {
        let find: Vec<_> = keys.iter().map(memchr::memmem::Finder::new).collect();
        let longest = keys.iter().map(Vec::len).max().unwrap_or(0);
        if is_link(&src) {
            return false;
        }
        if !src.is_dir() {
            return src.is_file() && holds(&src, &find, longest);
        }
        let mut waiting = vec![src];
        while let Some(folder) = waiting.pop() {
            for (name, _) in names(&folder).unwrap_or_default() {
                if name == SKIP {
                    continue;
                }
                let path = under(&folder, &name);
                match fs::symlink_metadata(&path) {
                    Ok(is) if is.is_dir() => waiting.push(path),
                    Ok(is) if is.is_file() && holds(&path, &find, longest) => return true,
                    _ => {}
                }
            }
        }
        false
    })
}

type Swaps = Vec<(Vec<u8>, Vec<u8>)>;

// Returns: ``data`` with each of ``what`` in it now ``with``.
fn replaced(data: Vec<u8>, what: &[u8], with: &[u8]) -> Vec<u8> {
    let mut out = Vec::new();
    let mut from = 0;
    for at in memchr::memmem::find_iter(&data, what) {
        out.extend(&data[from..at]);
        out.extend(with);
        from = at + what.len();
    }
    if from == 0 {
        return data;
    }
    out.extend(&data[from..]);
    out
}

// Writes ``data`` over the file at ``path``, whatever its permissions, which it keeps.
fn write_over(path: &Path, data: &[u8]) -> PyResult<()> {
    let is = fs::metadata(path).map_err(|e| refused_at(&e, path))?;
    let mode = mode_of(&is);
    set_mode(path, mode | 0o200)?;
    fs::write(path, data).map_err(|e| refused_at(&e, path))?;
    set_mode(path, mode)
}

// Replaces each key of ``swaps`` in the files of ``copy`` (a folder or a file, not a link) by what stands for it.
// Errors: OSError.
#[pyfunction]
fn take_keys_out(py: Python<'_>, copy: PathBuf, swaps: Swaps) -> PyResult<()> {
    py.detach(|| {
        if is_link(&copy) {
            return Ok(());
        }
        let mut waiting = vec![copy];
        while let Some(path) = waiting.pop() {
            let is = fs::symlink_metadata(&path).map_err(|e| refused_at(&e, &path))?;
            if is.is_dir() {
                let all = names(&path).unwrap_or_default();
                waiting.extend(all.iter().map(|(name, _)| under(&path, name)));
            } else if is.is_file() {
                let data = whole(&path)?;
                let kept = swaps
                    .iter()
                    .fold(data.clone(), |data, (key, by)| replaced(data, key, by));
                if kept != data {
                    write_over(&path, &kept)?;
                }
            }
        }
        Ok(())
    })
}

// Puts the person's own files back as they were in ``got`` (a place as brought back) where the machine did not change
// them: harness.entries.remote._unscrub tells how. Errors: OSError.
#[pyfunction]
fn put_keys_back(py: Python<'_>, got: PathBuf, here: PathBuf, swaps: Swaps) -> PyResult<()> {
    py.detach(|| {
        let mut waiting = vec![(got, here)];
        while let Some((got, here)) = waiting.pop() {
            let Some(is) = fs::symlink_metadata(&got)
                .ok()
                .filter(|is| !is.is_symlink())
            else {
                continue;
            };
            let own = fs::symlink_metadata(&here)
                .ok()
                .filter(|own| !own.is_symlink());
            let Some(own) = own else {
                continue;
            };
            if is.is_dir() && own.is_dir() {
                let all = names(&got).map_err(|e| refused_at(&e, &got))?;
                waiting.extend(
                    all.iter()
                        .map(|(name, _)| (under(&got, name), under(&here, name))),
                );
            } else if is.is_file() && own.is_file() {
                put_back_in(&got, &here, &swaps)?;
            }
        }
        Ok(())
    })
}

fn put_back_in(got: &Path, here: &Path, swaps: &Swaps) -> PyResult<()> {
    let Ok(own) = fs::read(here) else {
        return Ok(());
    };
    let held = swaps
        .iter()
        .filter(|(key, _)| memchr::memmem::find(&own, key).is_some());
    let held: Vec<_> = held.collect();
    if held.is_empty() {
        return Ok(());
    }
    let data = whole(got)?;
    let shipped = swaps
        .iter()
        .fold(own.clone(), |data, (key, by)| replaced(data, key, by));
    let kept = if shipped == data {
        own
    } else {
        // (Only into the keys that this file held: a key goes back only where it already was.)
        let back = held.iter().filter(|(_, by)| !by.is_empty());
        back.fold(data.clone(), |data, (key, by)| replaced(data, by, key))
    };
    if kept == data {
        Ok(())
    } else {
        write_over(got, &kept)
    }
}

// --- what came back ---------------------------------------------------------------------------------------------------

type Parts = Vec<Vec<u8>>;

// Returns: The parts of relative path ``rel``, normal; on ``windows`` a "\" parts it too.
fn parts_of(rel: &Path, windows: bool) -> Parts {
    let mut rel = bytes_of(rel.as_os_str());
    if windows {
        rel.iter_mut()
            .filter(|b| **b == b'\\')
            .for_each(|b| *b = b'/');
    }
    let rel = normal(&rel);
    let all = rel
        .split(|b| *b == b'/')
        .filter(|part| !part.is_empty() && *part != b".");
    all.map(<[u8]>::to_vec).collect()
}

fn shown(parts: &[Vec<u8>]) -> Vec<u8> {
    joined(&parts.iter().map(Vec::as_slice).collect::<Vec<_>>())
}

// What is said of a place, names in it as the system has them; for Python, as os.fsdecode has them.
#[derive(Default)]
struct Told(Vec<u8>);

impl<'py> IntoPyObject<'py> for Told {
    type Target = PyAny;
    type Output = Bound<'py, PyAny>;
    type Error = PyErr;

    fn into_pyobject(self, py: Python<'py>) -> PyResult<Self::Output> {
        python_name(py, &self.0)
    }
}

fn told(pieces: &[&[u8]]) -> Told {
    Told(pieces.concat())
}

fn at_parts(root: &Path, parts: &[Vec<u8>]) -> PathBuf {
    parts
        .iter()
        .fold(root.to_path_buf(), |at, part| under(&at, part))
}

// Returns: "" or why the folders on the way to the ``kept`` places (relative paths) in tree ``root`` are not the folders
//   they were: ``root`` or one of them is a link, is not a folder, or is missing. Errors: OSError.
#[pyfunction]
fn way_problem(root: PathBuf, kept: Vec<PathBuf>, windows: bool) -> PyResult<Told> {
    for rel in &kept {
        let own = &bytes_of(rel.as_os_str())[..];
        let parts = parts_of(rel, windows);
        if is_absolute(own, windows) || parts.iter().any(|part| part == b"..") {
            return Ok(told(&[own, b" is not a place inside it"]));
        }
        for n in 0..parts.len() {
            let path = at_parts(&root, &parts[..n]);
            let why: &[u8] = match fs::symlink_metadata(&path) {
                Err(e) if e.kind() == io::ErrorKind::NotFound => b"did not come back",
                Err(e) => return Err(refused_at(&e, &path)),
                Ok(is) if is.is_symlink() => b"came back as a link",
                Ok(is) if !is.is_dir() => b"came back as something other than a folder",
                Ok(_) => continue,
            };
            let name = if n == 0 {
                b"the place itself".to_vec()
            } else {
                shown(&parts[..n])
            };
            let holds = b", a place the entry could not change) ";
            return Ok(told(&[&name, b" (which holds ", own, holds, why]));
        }
    }
    Ok(Told::default())
}

// Returns: Whether link target ``target`` names a place from the top of a file system: "/" first, or on Windows also a
//   drive or "\" first.
fn is_absolute(target: &[u8], windows: bool) -> bool {
    target.starts_with(b"/") || (windows && (target.starts_with(b"\\") || target.contains(&b':')))
}

// The links of a tree: those of a folder, or those an archive holds.
enum Links<'a> {
    In(&'a Path),
    Of(&'a IndexMap<Parts, Vec<u8>>),
}

impl Links<'_> {
    // Returns: Where the link at ``parts`` leads; None when no link is there.
    fn at(&self, parts: &Parts) -> PyResult<Option<Vec<u8>>> {
        match self {
            Links::Of(all) => Ok(all.get(parts).cloned()),
            Links::In(root) => {
                let path = at_parts(root, parts);
                is_link(&path).then(|| link_of(&path)).transpose()
            }
        }
    }
}

// Returns: The parts (from the tree's top) that ``target`` leads to from folder ``at``, the links on the way followed; None
//   when it leaves the tree on the way, goes through an absolute link, through too many links, or into one of the
//   ``kept`` places.
fn resolved(
    links: &Links<'_>,
    at: &[Vec<u8>],
    target: &[u8],
    depth: usize,
    kept: &[Parts],
    windows: bool,
) -> PyResult<Option<Parts>> {
    if depth > 40 {
        return Ok(None);
    }
    let mut parts = at.to_vec();
    for step in target.split(|b| *b == b'/' || (windows && *b == b'\\')) {
        match step {
            b"" | b"." => continue,
            b".." => {
                if parts.pop().is_none() {
                    return Ok(None);
                }
                continue;
            }
            _ => parts.push(step.to_vec()),
        }
        if kept
            .iter()
            .any(|place| !place.is_empty() && parts.starts_with(place))
        {
            return Ok(None);
        }
        if let Some(to) = links.at(&parts)? {
            parts.pop();
            if is_absolute(&to, windows) {
                return Ok(None);
            }
            let Some(led) = resolved(links, &parts, &to, depth + 1, kept, windows)? else {
                return Ok(None);
            };
            parts = led;
        }
    }
    Ok(Some(parts))
}

// Returns: "" or why tree ``root`` (an unpacked copy of a place) may not be put back on the place: it is itself a link (the
//   place would become one), or a link in it is absolute or leads out of it, followed the way the system will follow it
//   once it is the place, or leads into one of the ``kept`` places (left out of the copy: what they hold here was never
//   judged). Errors: OSError.
#[pyfunction]
fn link_problem(
    py: Python<'_>,
    root: PathBuf,
    kept: Vec<PathBuf>,
    windows: bool,
) -> PyResult<Told> {
    py.detach(|| {
        if is_link(&root) {
            let to = link_of(&root)?;
            return Ok(told(&[
                b"the place itself came back as a link (to ",
                &to,
                b")",
            ]));
        }
        if !root.is_dir() {
            return Ok(Told::default());
        }
        let kept: Vec<Parts> = kept.iter().map(|rel| parts_of(rel, windows)).collect();
        let mut waiting: Vec<Parts> = vec![Vec::new()];
        while let Some(folder) = waiting.pop() {
            let mut all = names(&at_parts(&root, &folder)).unwrap_or_default();
            // (Folders first, each kind as the system lists them.)
            all.sort_by_key(|(_, is_folder)| !is_folder);
            let mut inside = Vec::new();
            for (name, is_folder) in all {
                let place = [&folder[..], &[name]].concat();
                let path = at_parts(&root, &place);
                if !is_link(&path) {
                    if is_folder {
                        inside.push(place);
                    }
                    continue;
                }
                let to = link_of(&path)?;
                let links = Links::In(&root);
                if is_absolute(&to, windows)
                    || resolved(&links, &folder, &to, 0, &kept, windows)?.is_none()
                {
                    let leads = b" is a link that leads out of the place (";
                    return Ok(told(&[&shown(&place), leads, &to, b")"]));
                }
            }
            waiting.extend(inside.into_iter().rev());
        }
        Ok(Told::default())
    })
}

// Returns: "" or why an archive of what came back (each path's copy "<index>/...") may not be unpacked, judged from its
//   ``members`` (tarfile's) as way_problem and link_problem judge the unpacked copy. ``covered``: the places of each path
//   the jail could not change; a link inside one is left out.
#[pyfunction]
fn archived_problem(
    members: &Any<'_>,
    covered: HashMap<usize, Vec<PathBuf>>,
    windows: bool,
) -> PyResult<Told> {
    let places: HashMap<usize, Vec<Parts>> = covered
        .iter()
        .map(|(n, all)| (*n, all.iter().map(|rel| parts_of(rel, windows)).collect()))
        .collect();
    let index = |name: &[u8]| {
        let name = std::str::from_utf8(name).ok()?;
        name.bytes()
            .all(|b| b.is_ascii_digit())
            .then(|| name.parse::<usize>().ok())?
    };
    let kept_of = |name: &[u8]| index(name).and_then(|n| places.get(&n));
    let mut links: IndexMap<Vec<u8>, IndexMap<Parts, Vec<u8>>> = IndexMap::new();
    for member in members.try_iter()? {
        let member = member?;
        let name: OsString = member.getattr("name")?.extract()?;
        let name = bytes_of(&name);
        let mut parts = name
            .split(|b| *b == b'/')
            .filter(|part| !matches!(*part, b"" | b"."));
        let Some(first) = parts.next() else {
            continue;
        };
        let rel: Parts = parts.map(<[u8]>::to_vec).collect();
        let to = match member.call_method0("issym")?.is_truthy()? {
            true => Some(member.getattr("linkname")?.extract::<OsString>()?),
            false => None,
        };
        let is_covered = |place: &Parts| !place.is_empty() && rel.starts_with(place);
        if to.is_some() && kept_of(first).is_some_and(|all| all.iter().any(is_covered)) {
            continue;
        }
        let of = links.entry(first.into()).or_default();
        match to {
            Some(to) => {
                of.insert(rel, bytes_of(&to));
            }
            None => {
                of.shift_remove(&rel);
            }
        }
    }
    for (first, all) in &links {
        if let Some(to) = all.get(&Vec::new()) {
            return Ok(told(&[
                b"the place itself came back as a link (to ",
                to,
                b")",
            ]));
        }
        let none = Vec::new();
        let kept = kept_of(first).unwrap_or(&none);
        let said = index(first)
            .and_then(|n| covered.get(&n))
            .into_iter()
            .flatten();
        for (place, said) in kept.iter().zip(said) {
            for n in 1..place.len() {
                if all.contains_key(&place[..n]) {
                    let why = b", a place the entry could not change) came back as a link";
                    let name = shown(&place[..n]);
                    let said = bytes_of(said.as_os_str());
                    return Ok(told(&[&name, b" (which holds ", &said, why]));
                }
            }
        }
        for (rel, to) in all {
            let at = &rel[..rel.len().saturating_sub(1)];
            if is_absolute(to, windows)
                || resolved(&Links::Of(all), at, to, 0, kept, windows)?.is_none()
            {
                let leads = b" is a link that leads out of the place (";
                return Ok(told(&[&shown(rel), leads, to, b")"]));
            }
        }
    }
    Ok(Told::default())
}

// Removes what is at ``path``, a folder with all in it. Errors: OSError.
fn remove(path: &Path) -> PyResult<()> {
    let is = fs::symlink_metadata(path).map_err(|e| refused_at(&e, path))?;
    if is.is_dir() {
        return Python::attach(|py| {
            crate::data::call(py, "harness.runtime.file_lock", "rmtree", (path,)).map(drop)
        });
    }
    let gone = fs::remove_file(path);
    // (A link to a folder is one, to Windows.)
    #[cfg(not(unix))]
    let gone = gone.or_else(|_| fs::remove_dir(path));
    gone.map_err(|e| refused_at(&e, path))
}

#[pyfunction(name = "remove")]
fn remove_there(py: Python<'_>, path: PathBuf) -> PyResult<()> {
    if is_there(&path) {
        py.detach(|| remove(&path))
    } else {
        Ok(())
    }
}

// Returns: Whether files ``a`` and ``b`` hold the same.
fn is_same(a: &Path, b: &Path) -> PyResult<bool> {
    let read = |path: &Path, file: &mut fs::File, into: &mut Vec<u8>| {
        into.clear();
        let read = file.take(1 << 20).read_to_end(into);
        read.map_err(|e| refused_at(&e, path))
    };
    let size = |path: &Path| fs::metadata(path).map_err(|e| refused_at(&e, path));
    let (one, two) = (size(a)?, size(b)?);
    if !one.is_file() || !two.is_file() || one.len() != two.len() {
        return Ok(false);
    }
    let mut from = fs::File::open(a).map_err(|e| refused_at(&e, a))?;
    let mut other = fs::File::open(b).map_err(|e| refused_at(&e, b))?;
    let (mut x, mut y) = (Vec::new(), Vec::new());
    loop {
        let n = read(a, &mut from, &mut x)?;
        read(b, &mut other, &mut y)?;
        if x != y || n == 0 {
            return Ok(x == y);
        }
    }
}

// A copy of a place being put back on it.
struct Back {
    // The places in it the jail could not change: left as they are here.
    kept: BTreeSet<Vec<u8>>,
}

impl Back {
    // Returns: Whether folder ``rel`` ("" for the place itself) holds one of the kept places.
    fn holds_kept(&self, rel: &[u8]) -> bool {
        let start = [rel, b"/"].concat();
        self.kept
            .iter()
            .any(|place| rel.is_empty() || place.starts_with(&start))
    }

    fn refuse(rel: &[u8]) -> PyErr {
        let name = if rel.is_empty() { b"the place" } else { rel };
        let start = b"what the entry wrote was not put back: ";
        let why = Told(
            [
                &start[..],
                name,
                b" holds a place the entry could not change",
            ]
            .concat(),
        );
        Python::attach(|py| {
            let class = py
                .import("harness.entries.remote")
                .and_then(|m| m.getattr("RemoteRefused"));
            class
                .and_then(|class| class.call1((why,)))
                .map_or_else(|e| e, PyErr::from_value)
        })
    }

    fn put(&self, src: &Path, dst: &Path, rel: &[u8], depth: usize) -> PyResult<()> {
        let depth = crate::data::below(depth)?;
        let is = fs::symlink_metadata(src).map_err(|e| refused_at(&e, src))?;
        let had = fs::symlink_metadata(dst).ok();
        let is_folder = had.as_ref().is_some_and(fs::Metadata::is_dir);
        if had.is_some() && self.holds_kept(rel) && !(is.is_dir() && is_folder) {
            // (Never reached after link_problem's and way_problem's checks; a folder here holding a kept place is never
            // removed or replaced.)
            return Err(Self::refuse(rel));
        }
        if is.is_dir() {
            if had.is_some() && !is_folder {
                remove(dst)?;
            }
            if !is_folder {
                let mut how = fs::DirBuilder::new();
                how.recursive(false);
                #[cfg(unix)]
                std::os::unix::fs::DirBuilderExt::mode(&mut how, 0o700);
                how.create(dst).map_err(|e| refused_at(&e, dst))?;
            }
            let all = |folder: &Path| -> PyResult<BTreeSet<Vec<u8>>> {
                let all = names(folder).map_err(|e| refused_at(&e, folder))?;
                Ok(all.into_iter().map(|(name, _)| name).collect())
            };
            let new = all(src)?;
            for name in all(dst)? {
                let place = after(rel, &name);
                if new.contains(&name) || name == SKIP || self.kept.contains(&place) {
                    continue;
                }
                if self.holds_kept(&place) {
                    return Err(Self::refuse(&place));
                }
                let path = under(dst, &name);
                let was = fs::symlink_metadata(&path).map_err(|e| refused_at(&e, &path))?;
                if was.is_file() || was.is_dir() || was.is_symlink() {
                    remove(&path)?;
                }
            }
            for name in new {
                let place = after(rel, &name);
                if !self.kept.contains(&place) {
                    self.put(&under(src, &name), &under(dst, &name), &place, depth)?;
                }
            }
            return set_mode(dst, mode_of(&is) | 0o700);
        }
        if is.is_symlink() {
            let to = link_of(src)?;
            let is_link = had.as_ref().is_some_and(fs::Metadata::is_symlink);
            if is_link && link_of(dst)? == to {
                return Ok(());
            }
            if had.is_some() {
                remove(dst)?;
            }
            return Python::attach(|py| {
                crate::data::call(py, "os", "symlink", (python_name(py, &to)?, dst)).map(drop)
            });
        }
        if had.as_ref().is_some_and(fs::Metadata::is_file) && is_same(src, dst)? {
            return Ok(());
        }
        if had.is_some() {
            remove(dst)?;
        }
        Python::attach(|py| {
            let how = pyo3::types::PyDict::new(py);
            how.set_item("follow_symlinks", false)?;
            py.import("shutil")?
                .call_method("copy2", (src, dst), Some(&how))
                .map(drop)
        })
    }
}

// Makes ``dst`` (here) what ``src`` (a copy already judged) is: files written, links made, what is no longer there removed
//   (byte-code caches and what was never shipped kept, and the ``kept`` places); links in ``dst`` are never followed.
// Errors: RemoteRefused for a kept place in the way; OSError.
#[pyfunction]
fn put_back(
    py: Python<'_>,
    src: PathBuf,
    dst: PathBuf,
    kept: Vec<PathBuf>,
    windows: bool,
) -> PyResult<()> {
    let kept = kept
        .iter()
        .map(|rel| shown(&parts_of(rel, windows)))
        .collect();
    py.detach(|| Back { kept }.put(&src, &dst, b"", 0))
}

// What harness/entries/remote.py calls.
#[pymodule(name = "places")]
pub mod part {
    #[pymodule_export]
    use super::{
        Digests, archived_problem, holds_key, link_problem, mark, put_back, put_keys_back,
        remove_there, seen, take_keys_out, way_problem,
    };
}
