// harness/platform/shared/native/src/entries/places.rs
// Purpose: The files of a run on another machine, on this side: the digest a tree is kept there by, whether a file to be
//   sent holds an account key, and what came back: judged (which links lead out of their place, whether a folder was moved
//   from under a place the jail could not change) and put back on the person's own files, through no link.
// Used by: harness/platform/shared/native/src/lib.rs, for harness/entries/remote.py.

use std::cell::RefCell;
use std::collections::{BTreeMap, BTreeSet, HashMap, HashSet};
use std::ffi::{OsStr, OsString};
use std::fs;
use std::io::{self, Read};
use std::path::{Component, Path, PathBuf};
use std::sync::Mutex;
use std::time::SystemTime;

use indexmap::{IndexMap, IndexSet};
use pyo3::prelude::*;
use pyo3::sync::MutexExt;

use crate::data::Any;
use crate::disk::{bytes_of, joined, normal, path_of, python_name, refused_at};
use crate::entries::git_sides;
use crate::hash;
use crate::walk::{Folder, Kind, is_gone, python};

// What the names of the files end with that SQLite keeps beside a database, its own (harness.entries.brought_home.WHOLE).
const BESIDE: [&[u8]; 3] = [b"-wal", b"-journal", b"-shm"];

// Returns: The database that file ``rel`` is, or is kept beside.
fn base_of(rel: &[u8]) -> &[u8] {
    let base = BESIDE.iter().find_map(|end| rel.strip_suffix(*end));
    base.filter(|base| !base.is_empty() && !base.ends_with(b"/"))
        .unwrap_or(rel)
}

// Returns: What is database ``base``, its own beside it too, by name.
fn all_of(base: &[u8]) -> impl Iterator<Item = Vec<u8>> + '_ {
    let ends = std::iter::once(&b""[..]).chain(BESIDE);
    ends.map(move |end| [base, end].concat())
}

fn is_file(path: &Path) -> bool {
    fs::symlink_metadata(path).is_ok_and(|is| is.is_file())
}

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

// What the system says of a file, which is another once it was written in: how long it is, when it was changed, when its status
// was, and which one it is (those two not on Windows: a program there can change a file and give it its old time back).
type Stamp = (u64, i128, i128, u64);

fn stamp_of(is: &fs::Metadata) -> Stamp {
    #[cfg(unix)]
    {
        use std::os::unix::fs::MetadataExt;
        let ns = |s: i64, n: i64| i128::from(s) * 1_000_000_000 + i128::from(n);
        let altered = ns(is.ctime(), is.ctime_nsec());
        let changed = ns(is.mtime(), is.mtime_nsec());
        (is.len(), changed, altered, is.ino())
    }
    #[cfg(not(unix))]
    {
        let at = is.modified().ok();
        let at = at.and_then(|at| at.duration_since(SystemTime::UNIX_EPOCH).ok());
        (is.len(), at.map_or(0, |at| at.as_nanos() as i128), 0, 0)
    }
}

fn stamp_at(at: &Folder, name: &OsStr) -> io::Result<Stamp> {
    let is = at.about(name)?;
    Ok(if cfg!(unix) {
        (is.size, is.changed, is.altered, is.ino)
    } else {
        (is.size, is.changed, 0, 0)
    })
}

// What a tree is at one moment, told without reading its files.
#[pyclass(frozen)]
struct Looked {
    #[pyo3(get)]
    mark: String,
    // Whether nothing in it changed only just then: what did could change again and look the same.
    is_settled: bool,
    // Each thing in it, by its name there, None for a folder.
    each: HashMap<Vec<u8>, Option<Stamp>>,
}

// Returns: What the tree at ``top`` is now. (What is gone in that very moment is not in it.) Errors: OSError.
#[pyfunction]
fn look(py: Python<'_>, top: PathBuf) -> PyResult<Looked> {
    py.detach(|| looked(&top, true))
}

// Returns: What tells the tree at ``top`` from any other it was or will be, as Looked has it. Errors: OSError.
#[pyfunction]
fn mark(py: Python<'_>, top: PathBuf) -> PyResult<String> {
    Ok(py.detach(|| looked(&top, false))?.mark)
}

// Returns: What the tree at ``top`` is now; ``is_each``: with each thing in it. Errors: OSError.
fn looked(top: &Path, is_each: bool) -> PyResult<Looked> {
    let now = SystemTime::now().duration_since(SystemTime::UNIX_EPOCH);
    let now = now.unwrap_or_default().as_nanos() as i128;
    let (mut is_settled, mut said, mut each) = (true, Vec::new(), HashMap::new());
    walk(top, &mut |rel, path| {
        let is = match fs::symlink_metadata(path) {
            Err(e) if is_gone(&e) && rel != b"." => {
                is_settled = false;
                return Ok(());
            }
            is => is.map_err(|e| refused_at(&e, path))?,
        };
        let stamp = stamp_of(&is);
        // (On Windows no time that a program could not set back: read each time.)
        is_settled &= cfg!(unix) && now - stamp.2 > 2_000_000_000;
        #[cfg(unix)]
        let disk = std::os::unix::fs::MetadataExt::dev(&is);
        #[cfg(not(unix))]
        let disk = 0;
        said.extend(rel);
        said.extend(format!("\0{:o} {disk} {stamp:?}\0", mode_of(&is)).bytes());
        if is_each {
            each.insert(rel.to_vec(), (!is.is_dir()).then_some(stamp));
        }
        Ok(())
    })?;
    Ok(Looked {
        mark: hash::hex(&hash::sha256(&said)),
        is_settled,
        each,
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
        let is = match fs::symlink_metadata(path) {
            // (Gone in that very moment.)
            Err(e) if is_gone(&e) && rel != b"." => return Ok(()),
            is => is.map_err(|e| refused_at(&e, path))?,
        };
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
            match read {
                Err(e) if is_gone(&e) && path != top => {}
                read => *digest = read.map_err(|e| refused_at(&e, path))?,
            }
        }
    }
    all.retain(|(_, what)| !matches!(what, Held::File(_, _, digest) if digest.is_empty()));
    Ok(all)
}

// Returns: What the digest of a tree that holds ``all`` is of.
fn said_of(all: &[(Vec<u8>, Held)]) -> Vec<u8> {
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
    said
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
    let digest = hash::hex(&hash::sha256(&said_of(&all)));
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

impl Digests {
    // Returns: (the digest of the tree at ``path``; what it was just before that, as mark tells it). What the digest is of is
    //   written to ``to`` when one is given, but not when the tree still has the digest ``had``. Errors: OSError.
    fn read(
        &self,
        py: Python<'_>,
        path: PathBuf,
        to: Option<(&Path, &str)>,
    ) -> PyResult<(String, String)> {
        let lock = || {
            let held = self.0.lock_py_attached(py);
            held.unwrap_or_else(|e| e.into_inner())
        };
        let now = py.detach(|| looked(&path, false))?;
        let (now, is_settled) = (now.mark, now.is_settled);
        if is_settled
            && let Some((was, digest)) = lock().get(&path)
            && *was == now
            && to.is_none_or(|(_, had)| had == digest)
        {
            return Ok((digest.clone(), now));
        }
        let digest = py.detach(|| {
            let said = said_of(&held(&path)?);
            if let Some((to, _)) = to {
                fs::write(to, &said).map_err(|e| refused_at(&e, to))?;
            }
            PyResult::Ok(hash::hex(&hash::sha256(&said)))
        })?;
        if is_settled && py.detach(|| looked(&path, false))?.mark == now {
            let mut held = lock();
            // (A few hundred are the trees of all that is installed; more are copies long gone.)
            if held.len() >= 512 {
                held.clear();
            }
            held.insert(path, (now.clone(), digest.clone()));
        }
        Ok((digest, now))
    }
}

#[pymethods]
impl Digests {
    #[new]
    fn new() -> Self {
        Digests::default()
    }

    // Returns: The digest of the tree at ``path``, as harness.entries.remote_agent.tree_digest makes it on the machine.
    // Errors: OSError.
    fn of(&self, py: Python<'_>, path: PathBuf) -> PyResult<String> {
        Ok(self.read(py, path, None)?.0)
    }

    // Notes in file ``to`` what the tree at ``path`` holds, for meanwhile; ``had``: the digest of what is noted there already, ""
    //   for none. Returns: (its digest, its mark). Errors: OSError.
    fn note(
        &self,
        py: Python<'_>,
        path: PathBuf,
        to: PathBuf,
        had: &str,
    ) -> PyResult<(String, String)> {
        self.read(py, path, Some((&to, had)))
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

// The links of a tree by their names in it, and what each leads to.
type Tree = IndexMap<Parts, Vec<u8>>;

// The links of a tree: those of a folder, those that are named, or those of a folder held open as the system itself finds them
// there (what it said is kept).
enum Links<'a> {
    In(&'a Path),
    Of(&'a Tree),
    Here(&'a Folder, RefCell<HashMap<Parts, Option<Vec<u8>>>>),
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
            Links::Here(root, known) => {
                if let Some(to) = known.borrow().get(parts) {
                    return Ok(to.clone());
                }
                let to = link_at(root, parts);
                known.borrow_mut().insert(parts.clone(), to.clone());
                Ok(to)
            }
        }
    }
}

// How many links the system follows to one place.
const FOLLOWED: usize = 40;

// Returns: Whether the link to ``target`` in folder ``at`` leads out of the tree, the links on the way followed as the system
//   follows them: one of them is absolute, or goes up out of the tree, or it is more than the system follows, or it leads to
//   a place that ``is_shut``.
fn leads_out(
    links: &Links<'_>,
    at: &[Vec<u8>],
    target: &[u8],
    is_shut: &dyn Fn(&[Vec<u8>]) -> bool,
    windows: bool,
) -> PyResult<bool> {
    Ok(way_out(links, at, target, is_shut, windows, None, &mut Vec::new())?.is_some())
}

// What way_out gives for a way of more links than the system follows, as one that goes round in a circle.
const ROUND: &[u8] = b"";

// Returns: Where the link to ``target`` in folder ``at`` leaves the tree (leads_out), as what is left of its way there: None when
//   it does not. The links on the way are added to ``by``. ``root``: for a link of the person's, where the tree is; a way that
//   goes up out of it, or from the top of the disk, and comes back to it by its name there is followed in it again.
fn way_out(
    links: &Links<'_>,
    at: &[Vec<u8>],
    target: &[u8],
    is_shut: &dyn Fn(&[Vec<u8>]) -> bool,
    windows: bool,
    root: Option<&[Vec<u8>]>,
    by: &mut Vec<Parts>,
) -> PyResult<Option<Parts>> {
    // (The steps that are to be taken, the last one first.)
    let steps = |target: &[u8]| -> Vec<Vec<u8>> {
        let all = target.split(|b| *b == b'/' || (windows && *b == b'\\'));
        let all = all.filter(|step| !step.is_empty() && *step != b".");
        all.rev().map(<[u8]>::to_vec).collect()
    };
    let out = |is: &[u8], todo: Vec<Vec<u8>>| {
        let way = [is.to_vec()].into_iter().chain(todo.into_iter().rev());
        Ok(Some(way.collect()))
    };
    let (mut parts, mut todo, mut followed) = (at.to_vec(), steps(target), 1);
    // How many folders above the tree it is.
    let mut up = 0;
    if is_absolute(target, windows) {
        let Some(root) = root else {
            return out(b"/", todo);
        };
        (parts, up) = (Vec::new(), root.len());
    }
    while let Some(step) = todo.pop() {
        if step == b".." {
            if parts.pop().is_none() {
                let Some(root) = root else {
                    return out(b"..", todo);
                };
                up = root.len().min(up + 1);
            }
            continue;
        }
        if let (1.., Some(root)) = (up, root) {
            if root[root.len() - up] != step {
                todo.push(step);
                return out(up.to_string().as_bytes(), todo);
            }
            up -= 1;
            continue;
        }
        parts.push(step);
        if is_shut(&parts) {
            todo.extend(parts.into_iter().rev());
            return out(b".", todo);
        }
        if let Some(to) = links.at(&parts)? {
            by.push(parts.clone());
            parts.pop();
            followed += 1;
            if followed > FOLLOWED {
                return out(ROUND, Vec::new());
            }
            todo.extend(steps(&to));
            if is_absolute(&to, windows) {
                let Some(root) = root else {
                    return out(b"/", todo);
                };
                (parts, up) = (Vec::new(), root.len());
            }
        }
    }
    if up > 0 {
        return out(up.to_string().as_bytes(), todo);
    }
    Ok(None)
}

// Returns: Whether ``parts`` is one of ``places`` or in one of them (none of them is the whole tree).
fn is_in(parts: &[Vec<u8>], places: &[Parts]) -> bool {
    let mut places = places.iter().filter(|place| !place.is_empty());
    places.any(|place| parts.starts_with(place))
}

// Returns: (the links in tree ``root``, an unpacked copy of a place, no link itself, that lead out of it once it is the place,
//   or to a place that ``is_shut``, each with what it leads to; its other links).
#[allow(clippy::type_complexity)]
fn led_out_of(
    root: &Path,
    is_shut: &dyn Fn(&[Vec<u8>]) -> bool,
    windows: bool,
) -> PyResult<(Vec<(Parts, Vec<u8>)>, Tree)> {
    let (mut out, mut rest) = (Vec::new(), Tree::new());
    let mut waiting: Vec<Parts> = vec![Vec::new()];
    while let Some(folder) = waiting.pop() {
        let mut all = names(&at_parts(root, &folder)).unwrap_or_default();
        all.sort();
        for (name, is_folder) in all {
            let place = [&folder[..], &[name]].concat();
            let path = at_parts(root, &place);
            if is_link(&path) {
                let to = link_of(&path)?;
                if leads_out(&Links::In(root), &folder, &to, is_shut, windows)? {
                    out.push((place, to));
                } else {
                    rest.insert(place, to);
                }
            } else if is_folder {
                waiting.push(place);
            }
        }
    }
    Ok((out, rest))
}

// A link, by its name in its place, and what it leads to.
type Led = (Told, Told);

const ITSELF: &[u8] = b"the place itself came back as a link (to ";

// Returns: ("" or why tree ``root`` (an unpacked copy of a place) may not be put back at all: it is itself a link, and the
//   place would become one; the links in it that may not be put back: absolute, or leading out of it, followed the way the
//   system will follow them once it is the place, or into one of the ``kept`` places, left out of the copy: what they hold
//   here was never judged). Errors: OSError.
#[pyfunction]
fn led_out(
    py: Python<'_>,
    root: PathBuf,
    kept: Vec<PathBuf>,
    windows: bool,
) -> PyResult<(Told, Vec<Led>)> {
    py.detach(|| {
        if is_link(&root) {
            return Ok((told(&[ITSELF, &link_of(&root)?, b")"]), Vec::new()));
        }
        if !root.is_dir() {
            return Ok(Default::default());
        }
        let kept: Vec<Parts> = kept.iter().map(|rel| parts_of(rel, windows)).collect();
        let (all, _) = led_out_of(&root, &|parts| is_in(parts, &kept), windows)?;
        let all = all
            .into_iter()
            .map(|(rel, to)| (Told(shown(&rel)), Told(to)));
        Ok((Told::default(), all.collect()))
    })
}

// Returns: Which of a place's ``links`` (their names, and what each leads to) lead out of it.
#[pyfunction]
fn leading_out(links: Vec<(PathBuf, OsString)>, windows: bool) -> PyResult<Vec<Told>> {
    let own = led_out_here(&tree_of(&links, windows), &|_| false, windows)?;
    Ok(own.keys().map(|rel| Told(shown(rel))).collect())
}

// Returns: Which links that were left ``left`` out of tree ``root`` (their names, and what each leads to) stay within it, and
//   what each is to lead to: where the run had the tree at one of the places ``there``, a whole path into it, as the same file
//   from the link's own folder. (But for the links in ``own``, which stay as they are, and what leads to a ``kept`` place.)
#[pyfunction]
fn inward(
    py: Python<'_>,
    root: PathBuf,
    left: Vec<(PathBuf, OsString)>,
    there: Vec<OsString>,
    own: Vec<PathBuf>,
    kept: Vec<PathBuf>,
    windows: bool,
) -> PyResult<Vec<Led>> {
    py.detach(|| {
        let all = |rels: &[PathBuf]| -> Vec<Parts> {
            rels.iter().map(|rel| parts_of(rel, windows)).collect()
        };
        let (own, kept) = (all(&own), all(&kept));
        let there: Vec<Vec<u8>> = there.iter().map(|at| bytes_of(at)).collect();
        // (Cut off as it is written, ".." after it too: that may go through a link.)
        let below = |to: &[u8]| {
            there.iter().filter(|at| at.len() > 1).find_map(|at| {
                let rest = to.strip_prefix(&at[..])?;
                (rest.is_empty() || rest[0] == b'/').then(|| {
                    let start = rest.iter().take_while(|b| **b == b'/').count();
                    rest[start..].to_vec()
                })
            })
        };
        let mut links = links_in(&Folder::open(&root).map_err(|e| python(&e, &root))?, &kept)?;
        let mut tried = Vec::new();
        for (rel, to) in &left {
            let (rel, to) = (parts_of(rel, windows), bytes_of(to));
            if rel.is_empty() {
                continue;
            }
            let to = match below(&to) {
                Some(rest) if !own.contains(&rel) => {
                    let mut to = vec![&b".."[..]; rel.len() - 1];
                    to.extend([&rest[..]].iter().filter(|rest| !rest.is_empty()));
                    if to.is_empty() {
                        b".".to_vec()
                    } else {
                        to.join(&b'/')
                    }
                }
                _ => to,
            };
            links.insert(rel.clone(), to.clone());
            if !own.contains(&rel) {
                tried.push((rel, to));
            }
        }
        let mut out = Vec::new();
        for (rel, to) in tried {
            let at = &rel[..rel.len() - 1];
            if !leads_out(&Links::Of(&links), at, &to, &|at| is_in(at, &kept), windows)? {
                out.push((Told(shown(&rel)), Told(to)));
            }
        }
        Ok(out)
    })
}

// Returns: The links in tree ``root``, the person's own, that lead out of it, and what each leads to. (Nothing is read but
//   the names of what is in its folders.) Errors: OSError.
#[pyfunction]
fn links_out(py: Python<'_>, root: PathBuf, windows: bool) -> PyResult<Vec<Led>> {
    py.detach(|| {
        let root = Folder::open(&root).map_err(|e| python(&e, &root))?;
        let mut own = led_out_here(&links_in(&root, &[])?, &|_| false, windows)?;
        own.sort_keys();
        Ok(told_of(&own))
    })
}

// What an archive of what came back says of itself.
#[derive(Default)]
struct Archive {
    // Each path's links, by its index, and which member each is.
    links: IndexMap<Vec<u8>, IndexMap<Parts, Vec<u8>>>,
    which: HashMap<(Vec<u8>, Parts), usize>,
    // Every name in it, and whether that is a plain file.
    names: HashMap<Parts, bool>,
}

// Returns: ("" or why an archive of what came back (each path's copy "<index>/...") may not be unpacked at all, judged from its
//   ``members`` (tarfile's): one names what is outside, or is twice in it, or a hard link names no file before it, which none
//   that Haskap packs does; or as way_problem and led_out judge the unpacked copy. Which members are links that led_out
//   names: (its number, its path's index, its name there, what it leads to)). ``covered``: the places of each path the jail
//   could not change; a link inside one is not judged.
#[pyfunction]
#[allow(clippy::type_complexity)]
fn archived(
    members: &Any<'_>,
    covered: HashMap<usize, Vec<PathBuf>>,
    windows: bool,
) -> PyResult<(Told, Vec<(usize, usize, Told, Told)>)> {
    let refused = |pieces: &[&[u8]]| Ok((told(pieces), Vec::new()));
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
    let split = |name: &[u8]| -> Parts {
        let parts = name.split(|b| *b == b'/');
        let parts = parts.filter(|part| !matches!(*part, b"" | b"."));
        parts.map(<[u8]>::to_vec).collect()
    };
    let is_outside =
        |name: &[u8]| name.starts_with(b"/") || name.split(|b| *b == b'/').any(|p| p == b"..");
    let mut all = Archive::default();
    for (number, member) in members.try_iter()?.enumerate() {
        let member = member?;
        let is = |call: &str| member.call_method0(call)?.is_truthy();
        let text = |name: &str| -> PyResult<Vec<u8>> {
            Ok(bytes_of(&member.getattr(name)?.extract::<OsString>()?))
        };
        let name = text("name")?;
        if is_outside(&name) {
            return refused(&[&name, b" is a name outside the place"]);
        }
        let parts = split(&name);
        if is("islnk")? {
            let to = text("linkname")?;
            if is_outside(&to) || all.names.get(&split(&to)) != Some(&true) {
                let why = b" is a hard link that leads to no file before it (";
                return refused(&[&name, why, &to, b")"]);
            }
        }
        let is_file = is("isreg")? || is("islnk")?;
        if all.names.insert(parts.clone(), is_file).is_some() {
            return refused(&[&name, b" is in it twice"]);
        }
        if !is("issym")? || parts.is_empty() {
            continue;
        }
        let (first, rel) = (parts[0].clone(), parts[1..].to_vec());
        if kept_of(&first).is_some_and(|all| is_in(&rel, all)) {
            continue;
        }
        let of = all.links.entry(first.clone()).or_default();
        of.insert(rel.clone(), text("linkname")?);
        all.which.insert((first, rel), number);
    }
    let mut out = Vec::new();
    for (first, links) in &all.links {
        if let Some(to) = links.get(&Vec::new()) {
            return refused(&[ITSELF, to, b")"]);
        }
        let none = Vec::new();
        let kept = kept_of(first).unwrap_or(&none);
        let said = index(first)
            .and_then(|n| covered.get(&n))
            .into_iter()
            .flatten();
        for (place, said) in kept.iter().zip(said) {
            for n in 1..place.len() {
                if links.contains_key(&place[..n]) {
                    let why = b", a place the entry could not change) came back as a link";
                    let said = bytes_of(said.as_os_str());
                    return refused(&[&shown(&place[..n]), b" (which holds ", &said, why]);
                }
            }
        }
        for (rel, to) in links {
            let at = &rel[..rel.len() - 1];
            let is_shut = |parts: &[Vec<u8>]| is_in(parts, kept);
            if leads_out(&Links::Of(links), at, to, &is_shut, windows)?
                && let Some(n) = index(first)
                && let Some(number) = all.which.get(&(first.clone(), rel.clone()))
            {
                out.push((*number, n, Told(shown(rel)), Told(to.clone())));
            }
        }
    }
    Ok((Told::default(), out))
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

// Returns: Whether files ``a`` and ``b`` hold the same. Errors: The system's.
fn is_same(a: &mut fs::File, b: &mut fs::File) -> io::Result<bool> {
    if a.metadata()?.len() != b.metadata()?.len() {
        return Ok(false);
    }
    let read = |file: &mut fs::File, into: &mut Vec<u8>| {
        into.clear();
        file.take(1 << 20).read_to_end(into)
    };
    let (mut x, mut y) = (Vec::new(), Vec::new());
    loop {
        let n = read(a, &mut x)?;
        read(b, &mut y)?;
        if x != y || n == 0 {
            return Ok(x == y);
        }
    }
}

// What is done in a folder held open: each by its name in that one, never through a link that is there.
#[cfg(unix)]
mod within {
    use super::*;
    use rustix::fs::{AtFlags, Mode, OFlags, mkdirat, openat, symlinkat, unlinkat};
    use std::os::fd::{AsFd, AsRawFd};
    use std::os::unix::ffi::OsStrExt;

    pub fn make_folder(at: &Folder, name: &OsStr) -> io::Result<()> {
        Ok(mkdirat(at, name, Mode::from_raw_mode(0o700))?)
    }

    pub fn make_link(at: &Folder, name: &OsStr, to: &[u8]) -> PyResult<()> {
        let made = symlinkat(OsStr::from_bytes(to), at, name);
        made.map_err(|e| python(&e.into(), &at.path.join(name)))
    }

    // Copies file ``from`` to the new file ``name``, with its mode and times.
    pub fn make_file(at: &Folder, name: &OsStr, from: &Path) -> PyResult<()> {
        let copy = || -> io::Result<()> {
            let mut from = fs::File::open(from)?;
            let how = OFlags::WRONLY | OFlags::CREATE | OFlags::EXCL;
            let how = how | OFlags::NOFOLLOW | OFlags::CLOEXEC;
            let to = openat(at, name, how, Mode::from_raw_mode(0o600))?;
            let (mut to, about) = (fs::File::from(to), from.metadata()?);
            io::copy(&mut from, &mut to)?;
            to.set_permissions(about.permissions())?;
            let times = fs::FileTimes::new().set_accessed(about.accessed()?);
            to.set_times(times.set_modified(about.modified()?))
        };
        copy().map_err(|e| python(&e, &at.path.join(name)))
    }

    // Removes ``name``, a folder with all in it.
    pub fn remove(at: &Folder, name: &OsStr, kind: Kind) -> PyResult<()> {
        if kind == Kind::Folder {
            return Python::attach(|py| {
                let (from, fd) = ("harness.runtime.file_lock", at.as_fd().as_raw_fd());
                crate::data::call(py, from, "rmtree_at", (name, fd)).map(drop)
            });
        }
        let gone = unlinkat(at, name, AtFlags::empty());
        gone.map_err(|e| python(&e.into(), &at.path.join(name)))
    }

    pub fn set_mode(at: &Folder, mode: u32) -> PyResult<()> {
        let set = rustix::fs::fchmod(at, Mode::from_raw_mode(mode as _));
        set.map_err(|e| python(&e.into(), &at.path))
    }
}

// (Windows opens nothing from an open folder here: each by its whole path, its folder just looked at.)
#[cfg(not(unix))]
mod within {
    use super::*;

    pub fn make_folder(at: &Folder, name: &OsStr) -> io::Result<()> {
        fs::create_dir(at.path.join(name))
    }

    pub fn make_link(at: &Folder, name: &OsStr, to: &[u8]) -> PyResult<()> {
        Python::attach(|py| {
            let (to, path) = (python_name(py, to)?, at.path.join(name));
            crate::data::call(py, "os", "symlink", (to, path)).map(drop)
        })
    }

    pub fn make_file(at: &Folder, name: &OsStr, from: &Path) -> PyResult<()> {
        Python::attach(|py| {
            let to = at.path.join(name);
            crate::data::call(py, "shutil", "copy2", (from, to)).map(drop)
        })
    }

    pub fn remove(at: &Folder, name: &OsStr, _: Kind) -> PyResult<()> {
        super::remove(&at.path.join(name))
    }

    pub fn set_mode(at: &Folder, mode: u32) -> PyResult<()> {
        super::set_mode(&at.path, mode)
    }
}

// Returns: Those of ``links``, a tree's, that lead out of it or to a place that ``is_shut``, none that goes round in a circle.
fn led_out_here(
    links: &Tree,
    is_shut: &dyn Fn(&[Vec<u8>]) -> bool,
    windows: bool,
) -> PyResult<Tree> {
    let mut own = Tree::new();
    for (rel, to) in links {
        let (at, mut by) = (&rel[..rel.len() - 1], Vec::new());
        let out = way_out(&Links::Of(links), at, to, is_shut, windows, None, &mut by)?;
        if out.is_some_and(|way| way != [ROUND]) {
            own.insert(rel.clone(), to.clone());
        }
    }
    Ok(own)
}

// How often what would lead out is looked for once more, as each link that is left out may change the way of others; then all
// that is new is left out.
const PASSES: usize = 50;

// How the links of a place are judged.
struct Rules<'a> {
    // The places in it that no link may lead to.
    kept: &'a [Parts],
    windows: bool,
    // Where it is, as the person names it and as it truly is.
    roots: Vec<Parts>,
}

// The links on the way of one that leads where it should not, now and before, and whether it is a new one itself.
type Wrong = (Vec<Parts>, Vec<Parts>, bool);

impl<'a> Rules<'a> {
    fn of(place: &Path, kept: &'a [Parts], windows: bool) -> Self {
        let named = |path: &Path| -> Parts {
            let all = parts_of(path, windows).into_iter();
            all.filter(|step| !step.is_empty()).collect()
        };
        let mut roots = vec![named(place)];
        roots.extend(fs::canonicalize(place).map(|real| named(&real)));
        roots.dedup();
        Rules {
            kept,
            windows,
            roots,
        }
    }

    // Returns: None when it is right that link ``rel`` leads to ``to`` once the links of the place are those that ``links``
    //   finds: a new one does not lead out, and one that was there ``before`` leads out only as it did.
    fn wrong(
        &self,
        before: &Tree,
        links: &Links<'_>,
        rel: &Parts,
        to: &[u8],
    ) -> PyResult<Option<Wrong>> {
        let is_shut = |parts: &[Vec<u8>]| is_in(parts, self.kept);
        let at = &rel[..rel.len() - 1];
        let is_new = before.get(rel).is_none_or(|had| had != to);
        let roots: Vec<Option<&[Vec<u8>]>> = if is_new {
            vec![None]
        } else {
            self.roots.iter().map(|root| Some(&root[..])).collect()
        };
        for root in roots {
            let (mut by, mut had) = (Vec::new(), Vec::new());
            let out = way_out(links, at, to, &is_shut, self.windows, root, &mut by)?;
            if out.is_none() {
                continue;
            }
            let all = Links::Of(before);
            if is_new || out != way_out(&all, at, to, &is_shut, self.windows, root, &mut had)? {
                return Ok(Some((by, had, is_new)));
            }
        }
        Ok(None)
    }
}

// Returns: Of the links of a place as they are to be (``after``, which ``links`` finds), where one would lead out of it that did
//   not ``before``, or elsewhere than it did: itself when it is new, else what is new on its way (the last of those links; or a
//   link that is no more). Each with what is said of it when it is left out: "link", or "way" for one on the way. Empty when
//   none does. ``known``: what a name on the way is called in them.
fn amiss(
    before: &Tree,
    after: &Tree,
    links: &Links<'_>,
    known: &dyn Fn(&Parts) -> Parts,
    rules: &Rules<'_>,
) -> PyResult<IndexMap<Parts, &'static str>> {
    let mut out = IndexMap::new();
    let is_new = |rel: &Parts| before.get(rel) != after.get(rel);
    for (rel, to) in after {
        if is_in(rel, rules.kept) {
            continue;
        }
        let Some((by, had, is_itself)) = rules.wrong(before, links, rel, to)? else {
            continue;
        };
        if is_itself {
            out.insert(rel.clone(), "link");
        } else {
            let mut by = by.iter().rev().map(known);
            if let Some(new) = by.find(is_new).or_else(|| had.into_iter().find(is_new)) {
                out.entry(new).or_insert("way");
            }
        }
    }
    Ok(out)
}

// Returns: The names that are not the same link, or none, in ``a`` and ``b``, as amiss gives them.
fn unlike(a: &Tree, b: &Tree) -> IndexMap<Parts, &'static str> {
    let all = a.keys().chain(b.keys());
    all.filter(|rel| a.get(*rel) != b.get(*rel))
        .map(|rel| (rel.clone(), "way"))
        .collect()
}

// Returns: Whether ``rel`` or a folder it is in is one that ``is`` tells.
fn within_one(rel: &[Vec<u8>], is: impl Fn(&[Vec<u8>]) -> bool) -> bool {
    (1..=rel.len()).any(|n| is(&rel[..n]))
}

fn link_at(root: &Folder, rel: &[Vec<u8>]) -> Option<Vec<u8>> {
    let rel = path_of(&shown(rel));
    let (at, name) = root.way(&rel).ok()?;
    if at.about(name).ok()?.kind != Kind::Link {
        return None;
    }
    Some(bytes_of(at.link(name).ok()?.as_os_str()))
}

// Puts right in ``root`` what makes a link there lead out of it that did not ``before`` (amiss): one of the links that were
//   ``put`` there goes, and one that was there is back where nothing is in its place. (What was foreseen was right by then: this
//   is for what came otherwise, since something could not be put in place, or the system takes two names for one.)
// Returns: The links that went, and those that lead out all the same ("out").
fn put_right(root: &Folder, before: &Tree, put: &Tree, rules: &Rules<'_>) -> PyResult<Vec<Said>> {
    let (mut said, mut done) = (Vec::new(), HashSet::new());
    let mut now = links_in(root, rules.kept)?;
    if unlike(before, &now).is_empty() {
        return Ok(said);
    }
    for n in 0.. {
        // (The system may take two names for one, "A" and "a": then it is the one that is there.)
        let all = now.keys().chain(before.keys());
        let which: HashMap<u64, Parts> = all
            .filter_map(|rel| Some((file_at(root, &shown(rel))?, rel.clone())))
            .collect();
        let known = |rel: &Parts| {
            if now.contains_key(rel) || before.contains_key(rel) {
                return rel.clone();
            }
            let is = file_at(root, &shown(rel)).and_then(|is| which.get(&is));
            is.unwrap_or(rel).clone()
        };
        // (Not one that another program has made there meanwhile.)
        let came: Tree = put
            .iter()
            .map(|(rel, to)| (known(rel), to.clone()))
            .collect();
        let links = Links::Here(root, RefCell::default());
        let mut wrong = amiss(before, &now, &links, &known, rules)?;
        if n >= PASSES && !wrong.is_empty() {
            wrong = unlike(before, &now);
        }
        wrong.retain(|rel, _| done.insert(rel.clone()));
        if wrong.is_empty() {
            break;
        }
        for (rel, kind) in wrong {
            let path = path_of(&shown(&rel));
            let Ok((at, name)) = root.way(&path) else {
                continue;
            };
            if let Some(to) = now.get(&rel)
                && came.get(&rel) == Some(to)
                && at.about(name).is_ok_and(|is| is.kind == Kind::Link)
            {
                within::remove(&at, name, Kind::Link)?;
                said.push((kind, Told(shown(&rel)), Told(to.clone())));
            }
            if let Some(to) = before.get(&rel)
                && at.about(name).is_err_and(|e| is_gone(&e))
            {
                within::make_link(&at, name, to)?;
            }
        }
        now = links_in(root, rules.kept)?;
    }
    let links = Links::Here(root, RefCell::default());
    for (rel, to) in &now {
        let is_here = before.get(rel) == Some(to);
        if is_here && rules.wrong(before, &links, rel, to)?.is_some() {
            said.push(("out", Told(shown(rel)), Told(to.clone())));
        }
    }
    Ok(said)
}

fn tree_of(links: &[(PathBuf, OsString)], windows: bool) -> Tree {
    let all = links
        .iter()
        .map(|(rel, to)| (parts_of(rel, windows), bytes_of(to)));
    all.filter(|(rel, _)| !rel.is_empty()).collect()
}

// Returns: Folder ``at`` ("" for itself) of ``root``, no link on the way to it followed.
fn place_in(root: &Path, at: &Path) -> io::Result<Folder> {
    Folder::open(root)?.at(at)
}

fn told_of(links: &Tree) -> Vec<Led> {
    let all = links.iter();
    all.map(|(rel, to)| (Told(shown(rel)), Told(to.clone())))
        .collect()
}

// What is to be known before what a run made and took away is put in a place that others change too: the links in the place
// now, and those that came; which of these are left out, as they or others would lead out by
// them; and which that are here stay, as others would lead out without them.
type Foreseen = (Vec<Led>, Vec<Led>, Vec<Said>, Vec<Told>);

// Returns: That of place ``at`` in ``home``, None when no link is made, changed or taken away. ``got``: the copy of it that came
//   back; ``made``, ``gone``: what of it is put there and taken away, where it is still as it was sent (``had``: the links that
//   were sent); ``own``: those of them that lead out. Names are those in the place. Errors: OSError.
#[pyfunction]
#[allow(clippy::too_many_arguments)]
fn foreseen(
    py: Python<'_>,
    home: PathBuf,
    at: PathBuf,
    got: PathBuf,
    made: Vec<PathBuf>,
    gone: Vec<PathBuf>,
    had: Vec<(PathBuf, OsString)>,
    own: Vec<(PathBuf, OsString)>,
    windows: bool,
) -> PyResult<Option<Foreseen>> {
    py.detach(|| {
        let names = |all: &[PathBuf]| -> HashSet<Parts> {
            all.iter().map(|rel| parts_of(rel, windows)).collect()
        };
        let (made, gone) = (names(&made), names(&gone));
        let had = tree_of(&had, windows);
        let root = Folder::open(&got).map_err(|e| python(&e, &got))?;
        let mut new = links_in(&root, &[])?;
        new.retain(|rel, _| made.contains(rel));
        let less = |rel: &&Parts| made.contains(*rel) || gone.contains(*rel);
        let less: Vec<&Parts> = had.keys().filter(less).collect();
        if new.is_empty() && less.is_empty() {
            return Ok(None);
        }
        // (When the place is no folder now, nothing that came gets there.)
        let before =
            place_in(&home, &at).map_or_else(|_| Ok(Tree::new()), |at| links_in(&at, &[]))?;
        let mut own = tree_of(&own, windows);
        own.extend(led_out_here(&before, &|_| false, windows)?);
        let (mut left, mut stays) = (IndexMap::new(), IndexSet::new());
        let rules = Rules::of(&home.join(&at), &[], windows);
        for n in 0.. {
            let is_out = |rel: &[Vec<u8>]| {
                within_one(rel, |rel| {
                    left.contains_key(rel) || stays.contains(rel) || own.contains_key(rel)
                })
            };
            let is_free = |rel: &Parts| before.get(rel) == had.get(rel) && !is_out(rel);
            let mut after = before.clone();
            for rel in less.iter().filter(|rel| is_free(rel)) {
                after.shift_remove(*rel);
            }
            for (rel, to) in new.iter().filter(|(rel, _)| is_free(rel)) {
                after.insert(rel.clone(), to.clone());
            }
            let known = |rel: &Parts| rel.clone();
            let links = Links::Of(&after);
            let mut wrong = amiss(&before, &after, &links, &known, &rules)?;
            if wrong.is_empty() {
                break;
            }
            if n >= PASSES {
                wrong = unlike(&before, &after);
            }
            for (rel, kind) in wrong {
                if before.get(&rel) != after.get(&rel)
                    && let Some(to) = after.get(&rel)
                {
                    left.insert(rel, (kind, to.clone()));
                } else {
                    stays.insert(rel);
                }
            }
        }
        let left = left.into_iter();
        let left = left.map(|(rel, (kind, to))| (kind, Told(shown(&rel)), Told(to)));
        let (left, stays) = (
            left.collect(),
            stays.iter().map(|rel| Told(shown(rel))).collect(),
        );
        Ok(Some((told_of(&before), told_of(&new), left, stays)))
    })
}

// Returns: As put_right, of place ``at`` in ``home``, after foreseen said what its links were ``before``, and those that came
//   (``put``).
#[pyfunction]
fn righted(
    py: Python<'_>,
    home: PathBuf,
    at: PathBuf,
    before: Vec<(PathBuf, OsString)>,
    put: Vec<(PathBuf, OsString)>,
    windows: bool,
) -> PyResult<Vec<Said>> {
    py.detach(|| {
        let tree = |links| tree_of(links, windows);
        place_in(&home, &at).map_or_else(
            |_| Ok(Vec::new()),
            |folder| {
                let rules = Rules::of(&home.join(&at), &[], windows);
                put_right(&folder, &tree(&before), &tree(&put), &rules)
            },
        )
    })
}

// Returns: The links in folder ``root`` but those in the ``kept`` places. Errors: Python's OSError.
fn links_in(root: &Folder, kept: &[Parts]) -> PyResult<Tree> {
    let mut out = IndexMap::new();
    let mut waiting: Vec<Parts> = vec![Vec::new()];
    while let Some(folder) = waiting.pop() {
        let at = root.at(&path_of(&shown(&folder)));
        let Ok((at, all)) = at.and_then(|at| at.list().map(|all| (at, all))) else {
            // (Gone, or not ours to look into: nothing in it is put back either.)
            continue;
        };
        for (name, kind) in all {
            let place = [&folder[..], &[bytes_of(&name)]].concat();
            if is_in(&place, kept) {
                continue;
            }
            if kind == Kind::Link {
                match at.link(&name) {
                    Ok(to) => drop(out.insert(place, bytes_of(to.as_os_str()))),
                    Err(e) if is_gone(&e) => {}
                    Err(e) => return Err(python(&e, &at.path.join(&name))),
                }
            } else if kind == Kind::Folder {
                waiting.push(place);
            }
        }
    }
    Ok(out)
}

// A copy of a place being put back on it.
struct Back<'a> {
    src: &'a Path,
    // The places in it the jail could not change: left as they are here.
    kept: BTreeSet<Vec<u8>>,
    // The links here that lead out of it, which are the person's own, and where each leads: left as they are too.
    own: BTreeMap<Vec<u8>, Vec<u8>>,
    // By folder, the names of the links that came back and may not be put back: what is there here stays.
    left: HashMap<Vec<u8>, Vec<Vec<u8>>>,
    // What changed here while the run was away (meanwhile): it stays.
    mine: BTreeSet<Vec<u8>>,
    // What was here when that was looked for, None when it was not: what is another by now stays too.
    then: Option<&'a HashMap<Vec<u8>, Option<Stamp>>>,
    // The files that were put back so far.
    put: RefCell<HashSet<Vec<u8>>>,
    // The indexes of Git's that come from the run, and what was staged in those here (git_sides.Sides): one whose times alone
    // changed since is not another.
    theirs: HashMap<Vec<u8>, String>,
    // Where what came back in the place of one of those links is kept.
    apart: &'a Path,
    said: Vec<Said>,
}

// What the person should know of what came back: what it is ("link": a link that leads out was left out; "gone": a link here
// that leads out, or is on the way of one that would without it, is not there any more, and stays; "changed": another link is in
// its place there; "apart": files are; "way": a link by which one here would lead out was left out; "out": one here leads out
// now, since what was on its way is another; TWIN, LATE and BOTH), its name in the place, and what it leads to.
type Said = (&'static str, Told, Told);

// What is said of what is not put in its place (Back.aside), of a link and of what is none: of one in whose place a link of the
// person's stays; of one that the system takes for another that came, "A" for "a", or for a link here that stays; of one
// whose name another program gave to something else in that moment; and of one that changed here too while the run was away.
const STAYS: [&str; 2] = ["changed", "apart"];
const TWIN: [&str; 2] = ["twin", "same"];
const LATE: [&str; 2] = ["late", "taken"];
const BOTH: [&str; 2] = ["ours", "both"];

// Returns: Whether folder ``rel`` ("" for the place itself) holds one of ``places``.
fn has_one_in<'a>(mut places: impl Iterator<Item = &'a Vec<u8>>, rel: &[u8]) -> bool {
    let start = [rel, b"/"].concat();
    places.any(|place| rel.is_empty() || place.starts_with(&start))
}

// Returns: Whether folder ``rel`` holds one of ``places``.
fn is_way_to_one(places: &BTreeSet<Vec<u8>>, rel: &[u8]) -> bool {
    let start = [rel, b"/"].concat();
    let first = places.range(start.clone()..).next();
    first.is_some_and(|place| place.starts_with(&start))
}

impl Back<'_> {
    fn refuse(rel: &[u8]) -> PyErr {
        let name = if rel.is_empty() { b"the place" } else { rel };
        let start = b"what the entry wrote was not put back: ";
        let why = told(&[start, name, b" holds a place the entry could not change"]);
        Python::attach(|py| {
            let class = py
                .import("harness.entries.remote")
                .and_then(|m| m.getattr("RemoteRefused"));
            class
                .and_then(|class| class.call1((why,)))
                .map_or_else(|e| e, PyErr::from_value)
        })
    }

    // Returns: Whether ``name`` in ``at``, a ``kind`` called ``rel`` here, or one thing in it, came here or changed since ``then``;
    //   of a database, also what is beside it.
    fn is_late(&self, at: &Folder, name: &OsStr, kind: Kind, rel: &[u8]) -> bool {
        let Some(then) = self.then else {
            return false;
        };
        let is_late = |at: &Folder, kind: Kind, rel: &[u8]| match kind {
            Kind::File if let Some(is) = self.theirs.get(rel) => {
                let last = rel.rsplit(|b| *b == b'/').next().unwrap_or(rel);
                !git_sides::is_staged_as(at, last, is)
            }
            Kind::Folder => !then.contains_key(rel),
            Kind::Link | Kind::File => {
                let ends = if kind == Kind::File { 4 } else { 0 };
                let its = all_of(base_of(rel)).take(ends);
                let its = its.chain([rel.to_vec()]);
                its.filter(|it| !self.put.borrow().contains(it)).any(|it| {
                    let last = it.rsplit(|b| *b == b'/').next().unwrap_or(&it);
                    let is = stamp_at(at, path_of(last).as_os_str());
                    is.is_ok_and(
                        |is| !matches!(then.get(&it), Some(was) if was.is_none_or(|was| was == is)),
                    )
                })
            }
            Kind::Other => false,
        };
        if is_late(at, kind, rel) {
            return true;
        }
        let mut waiting = Vec::new();
        if kind == Kind::Folder {
            waiting.push(bytes_of(name));
        }
        while let Some(folder) = waiting.pop() {
            // (One that cannot be looked into is as it was: nobody else gets in either.)
            let inside = at.at(&path_of(&folder));
            let Ok((inside, all)) = inside.and_then(|at| at.list().map(|all| (at, all))) else {
                continue;
            };
            let start = &folder[bytes_of(name).len()..];
            for (one, kind) in all {
                let one = bytes_of(&one);
                if one == SKIP {
                    continue;
                }
                let rel = after(&[rel, start].concat(), &one);
                if is_late(&inside, kind, &rel) {
                    return true;
                }
                if kind == Kind::Folder {
                    waiting.push(after(&folder, &one));
                }
            }
        }
        false
    }

    // Makes ``name`` in ``at`` what ``from`` is (of a folder, only the folder). ``is_new``: nothing was there a moment ago.
    // Returns: Whether that is a folder; None, and nothing is changed, where what is there is_late. Errors: FileExistsError when something is there all the same, which stays; python's.
    fn one(
        &self,
        at: &Folder,
        name: &OsStr,
        from: &Path,
        rel: &[u8],
        is_new: bool,
    ) -> PyResult<Option<bool>> {
        let is = fs::symlink_metadata(from).map_err(|e| refused_at(&e, from))?;
        let failed = |e: io::Error| python(&e, &at.path.join(name));
        let had = match at.about(name) {
            Ok(_) if is_new => return Err(failed(io::ErrorKind::AlreadyExists.into())),
            Ok(had) => Some(had.kind),
            Err(e) if is_gone(&e) => None,
            Err(e) => return Err(failed(e)),
        };
        if had.is_some()
            && !(is.is_dir() && had == Some(Kind::Folder))
            && has_one_in(self.kept.iter(), rel)
        {
            // (Never reached after led_out's and way_problem's checks; a folder here holding a kept place is never
            // removed or replaced.)
            return Err(Self::refuse(rel));
        }
        if is.is_dir() && had == Some(Kind::Folder) {
            return Ok(Some(true));
        }
        if is.is_symlink() {
            let to = link_of(from)?;
            let is_there = had == Some(Kind::Link)
                && at
                    .link(name)
                    .is_ok_and(|had| bytes_of(had.as_os_str()) == to);
            if is_there {
                return Ok(Some(false));
            }
            if had.is_some_and(|had| self.is_late(at, name, had, rel)) {
                return Ok(None);
            }
            had.map_or(Ok(()), |had| within::remove(at, name, had))?;
            return within::make_link(at, name, &to).map(|()| Some(false));
        }
        if !is.is_dir()
            && had == Some(Kind::File)
            && let Ok(mut mine) = at.file(name)
        {
            let mut new = fs::File::open(from).map_err(|e| refused_at(&e, from))?;
            if is_same(&mut new, &mut mine).map_err(failed)? {
                return Ok(Some(false));
            }
        }
        if had.is_some_and(|had| self.is_late(at, name, had, rel)) {
            return Ok(None);
        }
        had.map_or(Ok(()), |had| within::remove(at, name, had))?;
        if is.is_dir() {
            within::make_folder(at, name).map_err(failed)?;
        } else {
            within::make_file(at, name, from)?;
            self.put.borrow_mut().insert(rel.into());
        }
        Ok(Some(is.is_dir()))
    }

    // Keeps what came back as ``from`` where the person finds it, since ``place`` stays as it is here; of a database, or of what is
    // beside one, all that is there of it. ``why``: as STAYS.
    fn aside(&mut self, from: &Path, place: &[u8], why: [&'static str; 2]) -> PyResult<()> {
        if is_link(from) {
            self.said
                .push((why[0], Told(place.into()), Told(link_of(from)?)));
            return Ok(());
        }
        // (By its name there, or in a folder "2", "3" ... where that is taken, also by one that the system takes for it, or would
        // be beside a database, or the log of one, that is not its own.)
        let base = base_of(place);
        let is_free = |to: &PathBuf| {
            let ways = to.ancestors().skip(1);
            let mut ways = ways.take_while(|way| way.starts_with(self.apart));
            let mut its = all_of(base_of(&bytes_of(to.as_os_str()))).collect::<Vec<_>>();
            its.push(bytes_of(to.as_os_str()));
            !its.iter().any(|it| is_there(&path_of(it)))
                && ways.all(|way| !is_there(way) || !is_link(way) && way.is_dir())
        };
        let first = under(self.apart, place);
        let more = (2..).map(|n| under(&self.apart.join(format!("{n}")), place));
        let to = std::iter::once(first).chain(more).find(is_free);
        let to = to.expect("one of them is free");
        let made = to.parent().map_or(Ok(()), |above| {
            let mut how = fs::DirBuilder::new();
            how.recursive(true);
            #[cfg(unix)]
            std::os::unix::fs::DirBuilderExt::mode(&mut how, 0o700);
            how.create(above)
        });
        made.map_err(|e| refused_at(&e, &to))?;
        let mut its = vec![(from.to_path_buf(), place.to_vec(), to.clone())];
        if is_file(from) {
            let (theirs, there) = (bytes_of(from.as_os_str()), bytes_of(to.as_os_str()));
            let end = place.len() - base.len();
            // (By their names as they are: the system may take those of others for them.)
            let above = from.parent().unwrap_or(from);
            let listed = names(above).map_err(|e| refused_at(&e, above))?;
            let listed: HashSet<Vec<u8>> = listed.into_iter().map(|(name, _)| name).collect();
            let is_its = |path: &[u8]| {
                let path = path_of(path);
                let name = path.file_name().map(bytes_of);
                name.is_some_and(|name| listed.contains(&*name)) && is_file(&path)
            };
            if end == 0 || is_its(&theirs[..theirs.len() - end]) {
                let all = all_of(&theirs[..theirs.len() - end]).zip(all_of(base));
                let all = all.zip(all_of(&there[..there.len() - end]));
                let all = all.filter(|((theirs, _), _)| is_its(theirs));
                its = all
                    .map(|((theirs, place), to)| (path_of(&theirs), place, path_of(&to)))
                    .collect();
            }
        }
        for (from, place, to) in its {
            fs::rename(&from, &to).map_err(|e| refused_at(&e, &to))?;
            self.said
                .push((why[1], Told(place), Told(bytes_of(to.as_os_str()))));
        }
        Ok(())
    }

    // Puts ``theirs`` of the copy, which the system here takes for ``mine`` in it, where the person finds it; of two folders, what
    // is in the one goes into the other, but for what has the name of something there, or is of a database that has.
    fn twin(&mut self, theirs: &[u8], mine: &[u8]) -> PyResult<()> {
        let (from, to) = (under(self.src, theirs), under(self.src, mine));
        let is_folder = |path: &Path| !is_link(path) && path.is_dir();
        if !is_folder(&from) || !is_folder(&to) {
            return self.aside(&from, theirs, TWIN);
        }
        let mut all = names(&from).map_err(|e| refused_at(&e, &from))?;
        all.sort_by_key(|(name, _)| base_of(name) != &name[..]);
        let came: HashSet<Vec<u8>> = all.iter().map(|(name, _)| name.clone()).collect();
        for (name, _) in all {
            let (it, there) = (after(theirs, &name), after(mine, &name));
            let (path, to) = (under(self.src, &it), under(self.src, &there));
            if !is_there(&path) {
                continue;
            }
            let base = base_of(&name);
            let is_another = is_file(&path)
                && if base == &name[..] {
                    let mut its = all_of(&there).skip(1);
                    its.any(|it| is_file(&under(self.src, &it)))
                } else {
                    !came.contains(base) && is_file(&under(self.src, &after(mine, base)))
                };
            if is_there(&to) {
                self.twin(&it, &there)?;
            } else if is_another {
                self.aside(&path, &it, TWIN)?;
            } else {
                fs::rename(&path, &to).map_err(|e| refused_at(&e, &to))?;
            }
        }
        Ok(())
    }

    // Makes folder ``at``, called ``rel`` here, what folder ``from`` of the copy is, but for the folders in it (None: nothing
    // of it came back). Returns: Those: (its name in the copy, None for none; its name here).
    #[allow(clippy::type_complexity)]
    fn folder(
        &mut self,
        at: &Folder,
        from: Option<&[u8]>,
        rel: &[u8],
    ) -> PyResult<Vec<(Option<Vec<u8>>, Vec<u8>)>> {
        let listed = at.list().map_err(|e| python(&e, &at.path))?;
        let here: BTreeMap<Vec<u8>, Kind> = listed
            .into_iter()
            .map(|(name, kind)| (bytes_of(&name), kind))
            .collect();
        // (Where the system takes two names for one, "A" and "a", that is the one here.)
        let real = |name: &Vec<u8>| -> Vec<u8> {
            if here.contains_key(name) {
                return name.clone();
            }
            let Ok(is) = at.about(path_of(name).as_os_str()) else {
                return name.clone();
            };
            let is_it = |other: &&Vec<u8>| {
                let other = at.about(path_of(other).as_os_str());
                other.is_ok_and(|other| other.ino == is.ino && other.kind == is.kind)
            };
            here.keys().find(is_it).unwrap_or(name).clone()
        };
        let (mut new, mut came, mut away) = (BTreeMap::new(), BTreeSet::new(), Vec::new());
        let mut has_logs = false;
        // (Of the links that were left out, where each is here, and those called so here: the person's.)
        let (mut stays, mut links) = (BTreeSet::new(), BTreeSet::new());
        if let Some(from) = from {
            let path = under(self.src, from);
            let all = names(&path).map_err(|e| refused_at(&e, &path))?;
            came.extend(all.into_iter().map(|(name, _)| name));
            // (Of two names that the system takes for one, the one that is called as it is here goes. What is beside a database goes
            // with it: after it, and of no database that came, where none is that the system takes for its own.)
            let is_log = |name: &[u8]| base_of(name) != name;
            let is_its =
                |name: &[u8]| came.contains(base_of(name)) && is_file(&under(&path, base_of(name)));
            let mut all: Vec<_> = came.iter().cloned().collect();
            all.sort_by_key(|name| !here.contains_key(name));
            let (logs, all): (Vec<_>, Vec<_>) = all.into_iter().partition(|name| is_log(name));
            has_logs = !logs.is_empty() || here.keys().any(|name| is_log(name));
            let is_one = |name: &Vec<u8>| is_file(&under(&path, name));
            let (logs, no_files): (Vec<_>, Vec<_>) = logs.into_iter().partition(is_one);
            let (its, lone): (Vec<_>, Vec<_>) = logs.into_iter().partition(|name| is_its(name));
            let mut put = |new: &mut BTreeMap<Vec<u8>, Vec<u8>>, name: Vec<u8>| -> PyResult<()> {
                let here = real(&name);
                if let Some(mine) = new.get(&here) {
                    if is_there(&under(&path, &name)) {
                        self.twin(&after(from, &name), &after(from, mine))?;
                    }
                } else {
                    new.insert(here, name);
                }
                Ok(())
            };
            for name in all {
                put(&mut new, name)?;
            }
            // Returns: What came to the place of its database, by the name here: whether that is called so here too.
            let beside = |new: &BTreeMap<Vec<u8>, Vec<u8>>, name: &[u8]| {
                let base = real(&base_of(name).to_vec());
                let theirs = new
                    .get(&base)
                    .filter(|theirs| is_file(&under(&path, theirs)));
                theirs.map(|theirs| *theirs == base && here.contains_key(&base))
            };
            let is_mine = |name: &Vec<u8>| here.contains_key(name);
            let (mine, no_files): (Vec<_>, Vec<_>) = no_files.into_iter().partition(is_mine);
            let is_first = |name: &Vec<u8>| is_mine(name) && beside(&new, name).is_none();
            let (first, lone): (Vec<_>, Vec<_>) = lone.into_iter().partition(is_first);
            for name in mine.into_iter().chain(first).chain(its) {
                if is_there(&under(&path, &name)) {
                    put(&mut new, name)?;
                }
            }
            for name in lone {
                match beside(&new, &name) {
                    Some(is_here) if !(is_here && is_mine(&name)) => away.push(name),
                    _ => put(&mut new, name)?,
                }
            }
            for name in no_files {
                put(&mut new, name)?;
            }
            for name in away {
                self.aside(&under(&path, &name), &after(from, &name), TWIN)?;
            }
            if has_logs {
                // (Of one that was put aside with what is beside it, what is here stays.)
                let (still, aside) = new
                    .into_iter()
                    .partition(|(_, theirs)| is_there(&under(&path, theirs)));
                new = still;
                stays.extend(BTreeMap::into_keys(aside));
            }
            let left = self.left.get(from).into_iter().flatten();
            links.extend(
                left.clone()
                    .filter(|name| here.contains_key(*name))
                    .cloned(),
            );
            stays.extend(left.map(real));
        }
        let mut inside = Vec::new();
        for (name, kind) in &here {
            let place = after(rel, name);
            if new.contains_key(name)
                || stays.contains(name)
                || name == SKIP
                || *kind == Kind::Other
                || self.kept.contains(&place)
                || self.mine.contains(&place)
            {
                continue;
            }
            if let Some(to) = self.own.get(&place) {
                let to = Told(to.clone());
                self.said.push(("gone", Told(place), to));
            } else if has_one_in(self.kept.iter(), &place) {
                return Err(Self::refuse(&place));
            } else if has_one_in(self.own.keys(), &place) || is_way_to_one(&self.mine, &place) {
                inside.push((None, place));
            } else if !self.is_late(at, path_of(name).as_os_str(), *kind, &place) {
                within::remove(at, path_of(name).as_os_str(), *kind)?;
            } else if *kind == Kind::Folder {
                inside.push((None, place));
            }
        }
        let mut made = HashSet::new();
        // Returns: Whether file ``name``, ``theirs`` in the copy, would be beside a database, or the log of one, that is not its own.
        let is_beside_another = |name: &Vec<u8>, theirs: &Vec<u8>| {
            let is_file = |name: &[u8]| {
                let is = at.about(path_of(name).as_os_str());
                is.is_ok_and(|is| is.kind == Kind::File)
            };
            let base = base_of(theirs);
            if here.get(theirs) == Some(&Kind::File) {
                return false;
            }
            if base != theirs {
                return !came.contains(base) && !here.contains_key(base) && is_file(base);
            }
            BESIDE.iter().any(|end| {
                let (log, its) = ([&name[..], *end].concat(), [&theirs[..], *end].concat());
                let called = real(&log);
                is_file(&log) && called != log && new.get(&called) != Some(&its)
            })
        };
        let (logs, others): (Vec<_>, Vec<_>) = new
            .iter()
            .partition(|(_, theirs)| has_logs && base_of(theirs) != &theirs[..]);
        for (name, theirs) in others.into_iter().chain(logs) {
            let place = after(rel, name);
            if self.kept.contains(&place) {
                continue;
            }
            let of = after(from.unwrap_or_default(), theirs);
            let path = under(self.src, &of);
            let is_folder = !is_link(&path) && path.is_dir();
            let (here_as, is_new) = (path_of(name), !here.contains_key(name));
            if has_logs && !is_there(&path) {
                continue;
            }
            let is_mine =
                self.mine.contains(&place) && !(is_folder && here.get(name) == Some(&Kind::Folder));
            if is_mine || !is_folder && is_way_to_one(&self.mine, &place) {
                self.aside(&path, &after(rel, theirs), BOTH)?;
                continue;
            }
            if links.contains(name) || has_logs && is_file(&path) && is_beside_another(name, theirs)
            {
                // (A link here that came back too, as it was or to be left out, has its name, or a database.)
                self.aside(&path, &after(rel, theirs), TWIN)?;
                continue;
            }
            if self.own.contains_key(&place) || !is_folder && has_one_in(self.own.keys(), &place) {
                self.aside(&path, &place, STAYS)?;
                continue;
            }
            match self.one(at, here_as.as_os_str(), &path, &place, is_new) {
                Ok(Some(true)) => inside.push((Some(of), place)),
                Ok(Some(false)) => {}
                Ok(None) => {
                    self.aside(&path, &after(rel, theirs), BOTH)?;
                    continue;
                }
                // (Made here in the moment after what was here had gone for it.)
                Err(e) if !is_new && is_taken(&e) => {
                    self.aside(&path, &after(rel, theirs), BOTH)?;
                    continue;
                }
                Err(e) if is_taken(&e) => {
                    let is = at.about(here_as.as_os_str()).map(|is| is.ino);
                    let is_twin = is.is_ok_and(|is| made.contains(&is));
                    self.aside(&path, &place, if is_twin { TWIN } else { LATE })?;
                    continue;
                }
                Err(e) => return Err(e),
            }
            if is_new && let Ok(is) = at.about(here_as.as_os_str()) {
                made.insert(is.ino);
            }
        }
        if let Some(from) = from {
            let path = under(self.src, from);
            let is = fs::symlink_metadata(&path).map_err(|e| refused_at(&e, &path))?;
            within::set_mode(at, mode_of(&is) | 0o700)?;
        }
        Ok(inside)
    }

    // Makes ``dst`` what the copy is.
    fn all(&mut self, dst: &Path) -> PyResult<()> {
        let failed = |e: io::Error| python(&e, dst);
        let name = dst.file_name().ok_or(io::ErrorKind::InvalidInput.into());
        let name = name.map_err(failed)?;
        let above = Folder::open(dst.parent().unwrap_or(Path::new("."))).map_err(failed)?;
        if self.one(&above, name, self.src, b"", false)? != Some(true) {
            return Ok(());
        }
        let root = above.folder(name).map_err(failed)?;
        let mut waiting = vec![(Some(Vec::new()), Vec::new())];
        while let Some((from, rel)) = waiting.pop() {
            let path = path_of(&rel);
            let at = root.at(&path).map_err(|e| python(&e, &dst.join(path)))?;
            waiting.extend(self.folder(&at, from.as_deref(), &rel)?);
        }
        Ok(())
    }
}

// Returns: Whether ``e`` is that something is there already.
fn is_taken(e: &PyErr) -> bool {
    Python::attach(|py| e.is_instance_of::<pyo3::exceptions::PyFileExistsError>(py))
}

// Returns: Which file the system takes ``rel`` in ``root`` for, no link on the way to it followed; None for none.
fn file_at(root: &Folder, rel: &[u8]) -> Option<u64> {
    let rel = path_of(rel);
    let (at, name) = root.way(&rel).ok()?;
    at.about(name).ok().map(|is| is.ino)
}

// Returns: The links of a place once the copy, whose links are ``new``, is put back on what is there, whose links are ``here``:
//   what is in ``left``, ``own``, ``mine`` and the ``kept`` places stays as it is here.
fn will_be(
    here: &Tree,
    new: &Tree,
    left: &[(Vec<u8>, Vec<u8>)],
    own: &BTreeMap<Vec<u8>, Vec<u8>>,
    mine: &BTreeSet<Vec<u8>>,
    kept: &[Parts],
) -> Tree {
    if here.is_empty() && own.is_empty() && mine.is_empty() {
        return new.clone();
    }
    let left: HashSet<&Vec<u8>> = left.iter().map(|(rel, _)| rel).collect();
    // (A link that came in the place of a folder with something in it that stays is put aside.)
    let is_over = |rel: &Parts| {
        let start = [&shown(rel)[..], b"/"].concat();
        let mut after = own.range(start.clone()..);
        after.next().is_some_and(|(rel, _)| rel.starts_with(&start))
            || is_way_to_one(mine, &shown(rel))
    };
    let over: HashSet<&Parts> = new.keys().filter(|rel| is_over(rel)).collect();
    let stays = |rel: &[Vec<u8>]| {
        is_in(rel, kept)
            || within_one(rel, |rel| {
                let name = shown(rel);
                rel.last().is_some_and(|name| name == SKIP)
                    || left.contains(&name)
                    || own.contains_key(&name)
                    || mine.contains(&name)
                    || over.contains(&rel.to_vec())
            })
    };
    let here = here.iter().filter(|(rel, _)| stays(rel));
    let new = new.iter().filter(|(rel, _)| !stays(rel));
    here.chain(new)
        .map(|(rel, to)| (rel.clone(), to.clone()))
        .collect()
}

// Makes ``dst`` (here) what ``src`` (a copy, judged by led_out) is: files written, links made, what is no longer there removed
//   (byte-code caches and what was never shipped kept, and the ``kept`` places); links in ``dst`` are never followed. A link
//   here that leads out of ``dst`` stays as it is, whatever came back in its place: what is no link is moved to ``apart``, a
//   folder made for that. ``left``: the links that led_out took out of ``src``, whatever is there here stays too; so are links
//   that lead out here, through one that stays. Where a link that is here already would lead out by what is new on its way
//   (amiss), that is left out, or what was there stays. ``mine``: what changed here while the run was away (meanwhile), which
//   stays too; what came back in its place is moved to ``apart``. ``then``: what ``dst`` was when that was looked for, None when it
//   was not: what changes here while this runs stays as well. ``indexes``: of Git's, those that come from the run (meanwhile).
// Returns: (what the person should know of it, the links here that lead out of ``dst``).
// Errors: RemoteRefused for a kept place in the way; OSError.
#[pyfunction]
#[allow(clippy::too_many_arguments, clippy::type_complexity)]
fn put_back(
    py: Python<'_>,
    src: PathBuf,
    dst: PathBuf,
    kept: Vec<PathBuf>,
    left: Vec<(OsString, OsString)>,
    apart: PathBuf,
    windows: bool,
    mine: Vec<OsString>,
    then: Option<Py<Looked>>,
    indexes: Vec<(OsString, String)>,
) -> PyResult<(Vec<Said>, Vec<Led>)> {
    py.detach(|| {
        let mine: BTreeSet<Vec<u8>> = mine.iter().map(|rel| bytes_of(rel)).collect();
        let kept: Vec<Parts> = kept.iter().map(|rel| parts_of(rel, windows)).collect();
        let is_shut = |parts: &[Vec<u8>]| is_in(parts, &kept);
        let is_folder = |path: &Path| fs::symlink_metadata(path).is_ok_and(|is| is.is_dir());
        let mut own = BTreeMap::new();
        let (mut before, mut theirs, mut put) = (Tree::new(), Tree::new(), Tree::new());
        let (mut ways, mut is_to_check) = (HashSet::new(), false);
        let rules = Rules::of(&dst, &kept, windows);
        let mut left: Vec<(Vec<u8>, Vec<u8>)> = left
            .iter()
            .map(|(rel, to)| (bytes_of(rel), bytes_of(to)))
            .collect();
        if is_folder(&dst) {
            let root = Folder::open(&dst).map_err(|e| python(&e, &dst))?;
            before = links_in(&root, &kept)?;
            theirs = led_out_here(&before, &is_shut, windows)?;
            theirs.sort_keys();
            own.extend(theirs.iter().map(|(rel, to)| (shown(rel), to.clone())));
            if is_folder(&src) {
                let stay = own.keys().cloned().chain(kept.iter().map(|rel| shown(rel)));
                let stay: Vec<Vec<u8>> = stay.filter(|rel| !rel.is_empty()).collect();
                let which: HashSet<u64> =
                    stay.iter().filter_map(|rel| file_at(&root, rel)).collect();
                let stay: HashSet<Vec<u8>> = stay.into_iter().collect();
                let is_shut = |parts: &[Vec<u8>]| {
                    let rel = shown(parts);
                    !stay.is_empty()
                        && (is_in(parts, &kept)
                            || stay.contains(&rel)
                            || file_at(&root, &rel).is_some_and(|is| which.contains(&is)))
                };
                let (out, mut new) = led_out_of(&src, &is_shut, windows)?;
                for (rel, to) in out {
                    remove(&at_parts(&src, &rel))?;
                    left.push((shown(&rel), to));
                }
                for n in 0.. {
                    let after = will_be(&before, &new, &left, &own, &mine, &kept);
                    if after == before {
                        break;
                    }
                    is_to_check = true;
                    let known = |rel: &Parts| rel.clone();
                    let links = Links::Of(&after);
                    let mut wrong = amiss(&before, &after, &links, &known, &rules)?;
                    if wrong.is_empty() {
                        break;
                    }
                    if n >= PASSES {
                        wrong = unlike(&before, &after);
                    }
                    for (rel, kind) in wrong {
                        if before.get(&rel) != after.get(&rel)
                            && let Some(to) = new.shift_remove(&rel)
                        {
                            if kind == "way" {
                                ways.insert(shown(&rel));
                            }
                            remove(&at_parts(&src, &rel))?;
                            left.push((shown(&rel), to));
                        } else if let Some(to) = before.get(&rel) {
                            own.insert(shown(&rel), to.clone());
                        }
                    }
                }
                put = new;
            }
        }
        let is_here = |rel: &[u8]| before.get(&parts_of(&path_of(rel), false));
        let news = left.iter().filter(|(rel, to)| is_here(rel) != Some(to));
        let said = news.map(|(rel, to)| {
            let kind = if ways.contains(rel) { "way" } else { "link" };
            (kind, Told(rel.clone()), Told(to.clone()))
        });
        let said = said.collect();
        let mut by_folder: HashMap<Vec<u8>, Vec<Vec<u8>>> = HashMap::new();
        for (rel, _) in &left {
            let cut = rel.iter().rposition(|b| *b == b'/');
            let (at, name) = cut.map_or((&b""[..], &rel[..]), |n| (&rel[..n], &rel[n + 1..]));
            by_folder.entry(at.into()).or_default().push(name.into());
        }
        let mut back = Back {
            src: &src,
            kept: kept.iter().map(|rel| shown(rel)).collect(),
            own,
            left: by_folder,
            mine,
            put: RefCell::default(),
            then: then.as_ref().map(|then| &then.get().each),
            theirs: indexes
                .into_iter()
                .map(|(rel, is)| (bytes_of(&rel), is))
                .collect(),
            apart: &apart,
            said,
        };
        let done = back.all(&dst);
        if is_to_check && is_folder(&dst) {
            let root = Folder::open(&dst).map_err(|e| python(&e, &dst))?;
            let more = put_right(&root, &before, &put, &rules)?;
            back.said.extend(more);
        }
        done?;
        Ok((back.said, told_of(&theirs)))
    })
}

// --- what changed here while a run was away ---------------------------------------------------------------------------

// What a tree held, by the names in it, as Digests.note wrote it: "D" a folder, "L" and what a link leads to, "F", "x" or "-"
// and its digest of a file.
type Noted = BTreeMap<Vec<u8>, Vec<u8>>;

fn noted(said: &[u8]) -> Noted {
    let (mut out, mut words) = (Noted::new(), said.split(|b| *b == 0));
    while let (Some([kind]), Some(rel)) = (words.next(), words.next()) {
        let more = (*kind != b'D').then(|| words.next()).flatten();
        out.insert(rel.into(), [&[*kind], more.unwrap_or_default()].concat());
    }
    out
}

fn is_noted_file(all: &Noted, rel: &[u8]) -> bool {
    all.get(rel).is_some_and(|is| is.starts_with(b"F"))
}

// Returns: What is at ``rel`` in ``root``, no link on the way to it followed, as Noted has it; None for nothing.
fn noted_at(root: &Folder, rel: &[u8]) -> PyResult<Option<Vec<u8>>> {
    let rel = path_of(rel);
    let Ok((at, name)) = root.way(&rel) else {
        return Ok(None);
    };
    let failed = |e: io::Error| python(&e, &at.path.join(name));
    Ok(Some(match at.about(name) {
        Err(e) if is_gone(&e) => return Ok(None),
        Err(e) => return Err(failed(e)),
        Ok(is) => match is.kind {
            Kind::Folder => b"D".to_vec(),
            Kind::Link => {
                let to = at.link(name).map_err(failed)?;
                [b"L", &bytes_of(to.as_os_str())[..]].concat()
            }
            Kind::File => {
                let mut file = at.file(name).map_err(failed)?;
                let runs = mode_of(&file.metadata().map_err(failed)?) & 0o111 != 0;
                let digest = hash::of_open(&mut file).map_err(failed)?;
                [if runs { &b"Fx"[..] } else { b"F-" }, digest.as_bytes()].concat()
            }
            Kind::Other => Vec::new(),
        },
    }))
}

// Notes in file ``to`` what Git's folders in the tree at ``top`` say, which holds what is noted in ``own`` (Digests.note).
// Errors: OSError.
#[pyfunction]
fn note_git(py: Python<'_>, top: PathBuf, own: PathBuf, to: PathBuf) -> PyResult<()> {
    py.detach(|| {
        let own = noted(&whole(&own)?);
        let files = own.iter().filter(|(_, is)| is.starts_with(b"F"));
        let all = git_sides::folders(files.map(|(rel, _)| rel));
        let mut said = Vec::new();
        if !all.is_empty() {
            let root = Folder::open(&top).map_err(|e| python(&e, &top))?;
            let each = all
                .into_iter()
                .map(|of| (of.clone(), git_sides::state(&root, &of)));
            said = git_sides::said(&each.collect::<Vec<_>>());
        }
        fs::write(&to, said).map_err(|e| refused_at(&e, &to))
    })
}

// Takes folder ``name`` away from ``at``, with the folders in it, when there is nothing else in any of them.
fn remove_empty(at: &Folder, name: &OsStr) -> io::Result<()> {
    let folder = at.folder(name)?;
    for (inner, kind) in folder.list()? {
        if kind != Kind::Folder {
            return Err(io::ErrorKind::DirectoryNotEmpty.into());
        }
        remove_empty(&folder, &inner)?;
    }
    fs::remove_dir(&folder.path)
}

// Makes the file ``rel`` of ``root``, with what is in ``from``, and the folders on the way to it, through no link and never out
// of ``root``. Another file goes for it, and a folder only when no file is in it.
fn put_in(root: &Folder, rel: &[u8], from: &Path) -> PyResult<()> {
    let rel = path_of(rel);
    let failed = |e: io::Error| python(&e, &root.path.join(&rel));
    let mut names = Vec::new();
    for part in rel.components() {
        match part {
            Component::Normal(name) => names.push(name),
            _ => return Err(failed(io::ErrorKind::InvalidInput.into())),
        }
    }
    let name = names
        .pop()
        .ok_or(io::ErrorKind::InvalidInput.into())
        .map_err(failed)?;
    let mut at = root.at(Path::new("")).map_err(failed)?;
    for folder in names {
        match at.about(folder) {
            Err(e) if is_gone(&e) => within::make_folder(&at, folder).map_err(failed)?,
            Err(e) => return Err(failed(e)),
            Ok(_) => {}
        }
        at = at.folder(folder).map_err(failed)?;
    }
    match at.about(name).map(|is| is.kind) {
        Ok(Kind::Folder) => remove_empty(&at, name).map_err(failed)?,
        Ok(kind) => within::remove(&at, name, kind)?,
        Err(_) => {}
    }
    within::make_file(&at, name, from)
}

// Returns: (the names in place ``here`` of what changed there since it was sent, which stays when copy ``got`` is put back
//   (put_back's ``mine``); of those that come back all the same, put_back's ``indexes``; what the person should know of it: what
//   it is, and a name in the place, "kept": changed here, and taken away by the run; "again": the other way round, "keyless"
//   where a key was taken out of it on the way; or as git_sides.Sides has it). A database changes with all that is beside it. What the run did not change of that is taken out of
//   ``got``; what it changed is left there, and comes back where it is gone here.
//   ``own`` and ``was``: what was here then, and what was sent (Digests.note); ``git``: note_git's. ``kept``: as put_back.
// Errors: OSError.
#[pyfunction]
#[allow(clippy::too_many_arguments, clippy::type_complexity)]
fn meanwhile(
    py: Python<'_>,
    own: PathBuf,
    was: PathBuf,
    git: PathBuf,
    here: PathBuf,
    got: PathBuf,
    kept: Vec<PathBuf>,
    windows: bool,
) -> PyResult<(Vec<Told>, Vec<(Told, String)>, Vec<(&'static str, Told)>)> {
    py.detach(|| {
        let (own, was) = (noted(&whole(&own)?), noted(&whole(&was)?));
        let now = noted(&said_of(&held(&here)?));
        let kept: Vec<Parts> = kept.iter().map(|rel| parts_of(rel, windows)).collect();
        let root = Folder::open(&got).map_err(|e| python(&e, &got))?;
        let came_as = |rel: &[u8]| {
            let rel = path_of(rel);
            let (at, name) = root.way(&rel).ok()?;
            at.about(name).ok().map(|is| is.kind)
        };
        // Returns: Whether ``rel`` is or was a file anywhere, and when it ``is_only``, nothing else anywhere.
        let is_file = |rel: &[u8], is_only: bool| {
            let all = [&own, &was, &now];
            let came = came_as(rel);
            (came == Some(Kind::File) || all.iter().any(|all| is_noted_file(all, rel)))
                && !(is_only
                    && (came.is_some_and(|came| came != Kind::File)
                        || all
                            .iter()
                            .any(|all| all.contains_key(rel) && !is_noted_file(all, rel))))
        };
        let all: BTreeSet<&Vec<u8>> = own.keys().chain(now.keys()).collect();
        let changed = all.into_iter().filter(|rel| {
            own.get(*rel) != now.get(*rel)
                && rel[..] != *b"."
                && !is_in(&parts_of(&path_of(rel), false), &kept)
        });
        let whole: BTreeSet<&[u8]> = changed
            .map(|rel| {
                let base = base_of(rel);
                if base.len() < rel.len() && is_file(rel, true) && is_file(base, true) {
                    base
                } else {
                    rel
                }
            })
            .collect();
        let came = git_sides::came(&self::whole(&git)?, &root, &whole);
        let (mut mine, mut folders, mut said) = (Vec::new(), Vec::new(), Vec::new());
        for name in whole {
            let mut its = vec![name.to_vec()];
            if is_file(name, true) {
                its.extend(all_of(name).skip(1).filter(|it| is_file(it, true)));
            }
            let mut is = Vec::new();
            for it in &its {
                is.push(noted_at(&root, it)?);
            }
            let is_as = |all: &Noted| {
                its.iter()
                    .zip(&is)
                    .all(|(it, is)| all.get(it) == is.as_ref())
            };
            if is_as(&now) {
                continue;
            }
            let is_untouched = is_as(&was);
            if is_untouched {
                for it in &its {
                    let path = path_of(it);
                    let Ok((at, last)) = root.way(&path) else {
                        continue;
                    };
                    match at.about(last).map(|is| is.kind) {
                        Ok(Kind::Folder) => folders.push(it.clone()),
                        Ok(kind) => within::remove(&at, last, kind)?,
                        Err(_) => {}
                    }
                }
            } else if !name.split(|b| *b == b'/').any(|part| part == b".git") {
                let is_thing = |is: Option<&Vec<u8>>| is.is_some_and(|is| !is.starts_with(b"D"));
                let (had, sent) = (is_thing(own.get(name)), is_thing(was.get(name)));
                if sent && is[0].is_none() && is_thing(now.get(name)) {
                    said.push(("kept", Told(name.to_vec())));
                } else if had && !now.contains_key(name) && is_thing(is[0].as_ref()) {
                    // (A key was taken out of one that was not sent as it was here: nothing here has it any more.)
                    let is_whole = own.get(name) == was.get(name);
                    let what = if is_whole { "again" } else { "keyless" };
                    said.push((what, Told(name.to_vec())));
                }
            }
            // (What is left here of a database that is gone goes with it where the run changed that, but for what was written in
            // it meanwhile. Where the run did nothing to it, all that is here stays: it may be a file of its own.)
            let is_new = |it: &Vec<u8>| now.contains_key(it) && own.get(it) != now.get(it);
            if now.contains_key(name) || its.iter().any(is_new) {
                mine.extend(its);
            } else if is_untouched {
                mine.extend(its.into_iter().filter(|it| now.contains_key(it)));
            }
        }
        // (Nor does a database come beside what would be its log here and is not.)
        let others = mine.iter().filter(|it| is_noted_file(&now, it));
        let others = others
            .map(|it| base_of(it))
            .filter(|base| !now.contains_key(*base) && came_as(base) == Some(Kind::File));
        let others: Vec<Vec<u8>> = others.map(<[u8]>::to_vec).collect();
        mine.extend(others);
        let place = Folder::open(&here).map_err(|e| python(&e, &here))?;
        let sides = git_sides::sides(came, &place, &mine, &|rel| came_as(rel) == Some(Kind::File));
        for (rel, data) in sides.made {
            let from = git.with_extension("new");
            fs::write(&from, data).map_err(|e| refused_at(&e, &from))?;
            // (As what it is put in the place of here.)
            let path = path_of(&rel);
            let here = place.way(&path).and_then(|(at, name)| at.file(name));
            let mode = here.and_then(|file| file.metadata()).map(|is| mode_of(&is));
            set_mode(&from, mode.unwrap_or(0o644))?;
            put_in(&root, &rel, &from)?;
        }
        mine.retain(|rel| !sides.theirs.iter().any(|(it, _)| it == rel));
        mine.extend(sides.mine);
        said.extend(
            sides
                .said
                .into_iter()
                .map(|(what, name)| (what, Told(name))),
        );
        let theirs = sides
            .theirs
            .into_iter()
            .map(|(rel, is)| (Told(rel), is))
            .collect();
        // (Each after what is in it, and only when nothing is in it any more.)
        for folder in folders.iter().rev() {
            if let Ok((at, last)) = root.way(&path_of(folder)) {
                let _ = fs::remove_dir(at.path.join(last));
            }
        }
        Ok((mine.into_iter().map(Told).collect(), theirs, said))
    })
}

// What harness/entries/remote.py calls.
#[pymodule(name = "places")]
pub mod part {
    #[pymodule_export]
    use super::{
        Digests, archived, foreseen, holds_key, inward, leading_out, led_out, links_out, look,
        mark, meanwhile, note_git, put_back, put_keys_back, remove_there, righted, seen,
        take_keys_out, way_problem,
    };
}
