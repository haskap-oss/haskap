// harness/platform/shared/native/src/entries/shared.rs
// Purpose: One pass over an installation's files that keeps each one also held by another installation on disk once (by
//   the store of shared files), and the store's own upkeep. Why a file may share another's blocks or be a second name
//   for it, and when it may not, is told at the top of the Python module. Files are read and compared with Python free
//   to work on.
// Used by: harness/platform/shared/native/src/lib.rs, for harness/entries/shared_files.py.

use std::collections::HashSet;
use std::fs;
use std::io::{self, Read};
use std::path::{Path, PathBuf};

use pyo3::exceptions::{PyKeyError, PyOSError, PyTypeError, PyValueError};
use pyo3::prelude::*;
use pyo3::types::{PyBytes, PyString};

use crate::data::{Any, Dict, string};
use crate::disk::{bytes_of, path_of, refused_at};
use crate::py::Text;

const CHUNK: usize = 1 << 20;

// Returns: File ``path`` opened for reading, never through a link at ``path`` itself.
fn open(path: &Path) -> io::Result<fs::File> {
    let mut how = fs::OpenOptions::new();
    how.read(true);
    #[cfg(unix)]
    std::os::unix::fs::OpenOptionsExt::custom_flags(&mut how, libc::O_NOFOLLOW);
    how.open(path)
}

// Fills ``into`` from ``file`` as far as the file goes. Returns: The bytes read.
fn fill(file: &mut fs::File, into: &mut Vec<u8>) -> io::Result<usize> {
    into.clear();
    file.take(CHUNK as u64).read_to_end(into)
}

// Returns: The sha256 of the regular file at ``path`` (hex), read without following a link. Errors: OSError.
#[pyfunction]
fn sha256<'py>(py: Python<'py>, path: PathBuf) -> PyResult<Bound<'py, PyString>> {
    let refused = |e: io::Error| refused_at(&e, &path);
    let mut file = py.detach(|| open(&path)).map_err(refused)?;
    let hasher = py.import("hashlib")?.call_method0("sha256")?;
    let mut held = Vec::new();
    while py.detach(|| fill(&mut file, &mut held)).map_err(refused)? > 0 {
        hasher.call_method1("update", (PyBytes::new(py, &held),))?;
    }
    Ok(hasher.call_method0("hexdigest")?.cast_into()?)
}

// Returns: Whether the files at ``a`` and ``b`` hold the same bytes (neither followed as a link). Errors: OSError.
#[pyfunction]
fn same_bytes(py: Python<'_>, a: PathBuf, b: PathBuf) -> PyResult<bool> {
    py.detach(|| {
        let mut one = open(&a).map_err(|e| (e, &a))?;
        let mut two = open(&b).map_err(|e| (e, &b))?;
        let (mut x, mut y) = (Vec::new(), Vec::new());
        loop {
            let n = fill(&mut one, &mut x).map_err(|e| (e, &a))?;
            fill(&mut two, &mut y).map_err(|e| (e, &b))?;
            if x != y || n == 0 {
                return Ok(x == y);
            }
        }
    })
    .map_err(|(e, path): (io::Error, &PathBuf)| refused_at(&e, path))
}

// Returns: Whether ``path`` is a folder, a link to one too. Errors: OSError where that cannot be told.
fn is_dir(path: &Path) -> PyResult<bool> {
    match fs::metadata(path) {
        Ok(is) => Ok(is.is_dir()),
        Err(e) if e.kind() == io::ErrorKind::PermissionDenied => Err(refused_at(&e, path)),
        Err(_) => Ok(false),
    }
}

fn is_link(path: &Path) -> bool {
    fs::symlink_metadata(path).is_ok_and(|is| is.is_symlink())
}

// Returns: Whether ``path`` is a file itself, not a link to one.
fn is_plain_file(path: &Path) -> bool {
    fs::symlink_metadata(path).is_ok_and(|is| is.is_file())
}

// Returns: The paths in ``folder``. Errors: OSError.
fn listed(folder: &Path) -> PyResult<Vec<PathBuf>> {
    let all = fs::read_dir(folder).and_then(|all| all.map(|e| Ok(e?.path())).collect());
    all.map_err(|e| refused_at(&e, folder))
}

fn name_of(path: &Path) -> Vec<u8> {
    path.file_name().map(bytes_of).unwrap_or_default()
}

// Returns: Each installation under ``entries`` (<id>/<pin>/ with its ``marker``), in order; ``is_writable`` tells which
//   folders of an entry a confined process may write, which are never one. Errors: OSError.
#[pyfunction]
fn installations(
    entries: PathBuf,
    marker: PathBuf,
    is_writable: &Any<'_>,
) -> PyResult<Vec<PathBuf>> {
    let mut all = Vec::new();
    if !is_dir(&entries)? {
        return Ok(all);
    }
    let folders = |of: &Path| -> PyResult<Vec<PathBuf>> {
        let mut found = Vec::new();
        for path in listed(of)? {
            if !name_of(&path).starts_with(b".") && !is_link(&path) && is_dir(&path)? {
                found.push(path);
            }
        }
        found.sort();
        Ok(found)
    };
    for entry in folders(&entries)? {
        for place in folders(&entry)? {
            let name = place.file_name().unwrap_or_default();
            if !is_writable.call1((name,))?.is_truthy()? && place.join(&marker).is_file() {
                all.push(place);
            }
        }
    }
    Ok(all)
}

// Returns: The store's files that the places there still are use, from the records in ``folder``; the record of a place
//   that is gone (its folder, or each of its ``markers``) is removed, as is one that cannot be read.
// Errors: OSError when the folder cannot be read.
fn live_uses(py: Python<'_>, folder: &Path, markers: &[PathBuf]) -> PyResult<HashSet<Text>> {
    let mut live = HashSet::new();
    if !is_dir(folder)? {
        return Ok(live);
    }
    let read = |path: &Path| -> PyResult<(PathBuf, Vec<Text>)> {
        let held = fs::read(path).map_err(|e| refused_at(&e, path))?;
        let held = PyBytes::new(py, &held).call_method1("decode", ("utf-8",))?;
        let held = crate::py::loads(&held)?;
        let place = held.get_item("place")?.cast_into::<PyString>()?;
        let objects = held.get_item("objects")?.try_iter()?;
        let objects = objects.map(|o| string(&o?)).collect::<PyResult<_>>()?;
        Ok((path_of(place.extract::<Text>()?.as_ref()), objects))
    };
    for path in listed(folder)? {
        match read(&path) {
            Ok((place, objects)) if markers.iter().any(|m| is_plain_file(&place.join(m))) => {
                live.extend(objects);
            }
            Err(e)
                if !(e.is_instance_of::<PyOSError>(py)
                    || e.is_instance_of::<PyValueError>(py)
                    || e.is_instance_of::<PyTypeError>(py)
                    || e.is_instance_of::<PyKeyError>(py)) =>
            {
                return Err(e);
            }
            _ => drop(fs::remove_file(&path)),
        }
    }
    Ok(live)
}

// Returns: The permission bits of ``is``, those that change whom a program runs as included.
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

fn names_of(is: &fs::Metadata) -> u64 {
    #[cfg(unix)]
    return std::os::unix::fs::MetadataExt::nlink(is);
    #[cfg(not(unix))]
    return u64::from(is.len() < u64::MAX);
}

// Removes each file of the store ``objects`` that nothing uses any more: one with no other name that no place there still
//   is records (``uses``: the records' folder; ``markers``: what a place holds), one whose mode is no longer the one its
//   name says, and what a stopped pass left (a name starting with ``temporary``).
// Returns: How many were removed. Errors: OSError when a folder of the store cannot be read.
#[pyfunction]
fn prune(
    py: Python<'_>,
    objects: PathBuf,
    uses: PathBuf,
    markers: Vec<PathBuf>,
    temporary: &str,
) -> PyResult<usize> {
    let live = live_uses(py, &uses, &markers)?;
    py.detach(|| {
        let mut n = 0;
        for sub in listed(&objects)? {
            if is_link(&sub) || !is_dir(&sub)? {
                continue;
            }
            for path in listed(&sub)? {
                let Some(is) = fs::symlink_metadata(&path).ok().filter(|is| is.is_file()) else {
                    continue;
                };
                let name = name_of(&path);
                let mode = name.rsplit(|b| *b == b'-').next().unwrap_or_default();
                let goes = name.starts_with(temporary.as_bytes())
                    || mode != format!("{:o}", mode_of(&is)).as_bytes()
                    || (names_of(&is) == 1 && !live.contains(&store_name(&path)));
                if goes && fs::remove_file(&path).is_ok() {
                    n += 1;
                }
            }
        }
        Ok(n)
    })
}

// Returns: The store's name for its file ``path`` as the records hold it (<2>/<sha256>-<mode>).
fn store_name(path: &Path) -> Text {
    let of = path.parent().map(name_of).unwrap_or_default();
    Text::part(&[&of, &b"/"[..], &name_of(path)].concat())
}

// What a pass is told by its Python module.
#[derive(FromPyObject)]
struct Rules {
    #[pyo3(item)]
    objects: PathBuf,
    #[pyo3(item)]
    uid: u64,
    #[pyo3(item)]
    smallest: u64,
    #[pyo3(item)]
    own: Vec<String>,
    #[pyo3(item)]
    temporary: String,
}

#[cfg(unix)]
mod pass {
    use pyo3::types::PyDict;
    use std::collections::{BTreeSet, HashMap};
    use std::hash::{BuildHasher, RandomState};
    use std::os::unix::fs::{MetadataExt, PermissionsExt};

    use super::*;

    #[derive(Clone, Copy)]
    enum Done {
        Cloned,
        Linked,
        Left(&'static str),
    }

    // One share pass.
    pub struct Pass<'a, 'py> {
        // harness.entries.shared_files: what makes a clone and reads extended attributes is asked there by name.
        module: &'a Any<'py>,
        rules: &'a Rules,
        // Whether each device makes clones, as far as it is known.
        clones: HashMap<u64, bool>,
        files: usize,
        cloned: usize,
        linked: usize,
        saved: u64,
        left: Dict<'py>,
        used: BTreeSet<Text>,
    }

    // Returns: What tells a file changed since it was read.
    fn seen(is: &fs::Metadata) -> (u64, u64, i64, i64) {
        (is.ino(), is.size(), is.mtime(), is.mtime_nsec())
    }

    impl<'a, 'py> Pass<'a, 'py> {
        pub fn new(module: &'a Any<'py>, rules: &'a Rules) -> Self {
            Pass {
                module,
                rules,
                clones: HashMap::new(),
                files: 0,
                cloned: 0,
                linked: 0,
                saved: 0,
                left: PyDict::new(module.py()),
                used: BTreeSet::new(),
            }
        }

        fn py(&self) -> Python<'py> {
            self.module.py()
        }

        fn leave(&mut self, why: &str) -> PyResult<()> {
            let n: usize = self
                .left
                .get_item(why)?
                .map_or(Ok(0), |held| held.extract())?;
            self.left.set_item(why, n + 1)
        }

        // Returns: What the module's own ``name`` answers to ``of``, when it is a yes; None when it raised an OSError.
        fn ask(&self, name: &str, of: &[&Path]) -> PyResult<Option<bool>> {
            let of = of.iter().map(|p| p.as_os_str());
            let of = pyo3::types::PyTuple::new(self.py(), of.collect::<Vec<_>>())?;
            match self.module.getattr(name)?.call1(of) {
                Ok(answer) => Ok(Some(answer.is_truthy()?)),
                Err(e) if e.is_instance_of::<PyOSError>(self.py()) => Ok(None),
                Err(e) => Err(e),
            }
        }

        // Makes ``to`` a clone of ``from``, where device ``on`` makes them. Returns: Whether it did; None on an error.
        fn clone(&mut self, on: u64, from: &Path, to: &Path) -> PyResult<Option<bool>> {
            if self.clones.get(&on) == Some(&false) {
                return Ok(Some(false));
            }
            let made = self.ask("_clone", &[from, to])?;
            if made == Some(false) {
                self.clones.insert(on, false);
            }
            Ok(made)
        }

        // Makes ``to`` a second name for ``from``, where that is allowed.
        fn link(&self, from: &Path, to: &Path) -> PyResult<Done> {
            if self.ask("_links_allowed", &[])? != Some(true) {
                return Ok(Done::Left("no clones here"));
            }
            Ok(match fs::hard_link(from, to) {
                Ok(()) => Done::Linked,
                Err(_) => Done::Left("error"),
            })
        }

        fn temporary(&self, beside: &Path) -> PathBuf {
            let any = RandomState::new().hash_one(beside) >> 16;
            beside.with_file_name(format!("{}{any:012x}", self.rules.temporary))
        }

        // Makes the store's file ``object`` for the file at ``path`` (as ``is`` when read): a clone of it where the file
        //   system makes clones, else, where allowed, a second name for it.
        fn adopt(&mut self, path: &Path, object: &Path, is: &fs::Metadata) -> PyResult<Done> {
            let files = self.py().import("harness.runtime.file_lock")?;
            let how = PyDict::new(self.py());
            how.set_item("parents", true)?;
            how.set_item("exist_ok", true)?;
            let folder = object.parent().unwrap_or(object).as_os_str();
            files.call_method("mkdir_private", (folder,), Some(&how))?;
            let temporary = self.temporary(object);
            let finish = || -> io::Result<Done> {
                fs::set_permissions(&temporary, fs::Permissions::from_mode(mode_of(is)))?;
                if seen(&fs::symlink_metadata(path)?) != seen(is) {
                    fs::remove_file(&temporary)?;
                    return Ok(Done::Left("changed"));
                }
                fs::rename(&temporary, object)?;
                Ok(Done::Cloned)
            };
            let done = match self.clone(is.dev(), path, &temporary)? {
                Some(false) => return self.link(path, object),
                Some(true) => finish().ok(),
                None => None,
            };
            Ok(done.unwrap_or_else(|| {
                let _ = fs::remove_file(&temporary);
                Done::Left("error")
            }))
        }

        // Replaces the file at ``path`` (as ``is`` when read) by a clone of, or a hard link to, the store's ``object``:
        //   made at a temporary name beside it, then renamed over it only if it is unchanged. A clone gets the file's
        //   own mode and times.
        fn swap(&mut self, object: &Path, path: &Path, is: &fs::Metadata) -> PyResult<Done> {
            let temporary = self.temporary(path);
            let as_it_was = || -> io::Result<()> {
                fs::set_permissions(&temporary, fs::Permissions::from_mode(mode_of(is)))?;
                let times = fs::FileTimes::new();
                let times = times.set_accessed(is.accessed()?);
                open(&temporary)?.set_times(times.set_modified(is.modified()?))
            };
            let failed = || {
                let _ = fs::remove_file(&temporary);
                Ok(Done::Left("error"))
            };
            let how = match self.clone(is.dev(), object, &temporary)? {
                Some(true) if as_it_was().is_ok() => Done::Cloned,
                Some(false) => match self.link(object, &temporary)? {
                    Done::Linked => Done::Linked,
                    left => return Ok(left),
                },
                _ => return failed(),
            };
            let finish = || -> io::Result<Done> {
                let now = fs::symlink_metadata(path)?;
                if seen(&now) != seen(is) || now.nlink() != 1 {
                    fs::remove_file(&temporary)?;
                    return Ok(Done::Left("changed"));
                }
                fs::rename(&temporary, path)?;
                Ok(how)
            };
            finish().or_else(|_| failed())
        }

        // Shares the file at ``path``. Errors: Python's own, where asking the module failed.
        fn file(&mut self, path: &Path) -> PyResult<()> {
            let name = name_of(path);
            if name.starts_with(self.rules.temporary.as_bytes()) {
                // Left by a pass that was stopped between its link and its rename.
                let _ = fs::remove_file(path);
                return Ok(());
            }
            if self
                .rules
                .own
                .iter()
                .any(|own| name.starts_with(own.as_bytes()))
            {
                return Ok(());
            }
            let Some(is) = fs::symlink_metadata(path).ok().filter(|is| is.is_file()) else {
                return Ok(());
            };
            self.files += 1;
            let mode = mode_of(&is);
            let why = if is.size() < self.rules.smallest {
                "small"
            } else if u64::from(is.uid()) != self.rules.uid {
                "not this user's"
            } else if mode & 0o7000 != 0 {
                "special mode"
            } else if is.nlink() != 1 {
                "already linked"
            } else if self.has_attributes(path)? {
                "extended attributes"
            } else {
                ""
            };
            if !why.is_empty() {
                return self.leave(why);
            }
            let digest = match sha256(self.py(), path.into()) {
                Ok(digest) => digest.extract::<String>()?,
                Err(e) if e.is_instance_of::<PyOSError>(self.py()) => {
                    return self.leave("unreadable");
                }
                Err(e) => return Err(e),
            };
            let of = self.rules.objects.join(&digest[..2]);
            let object = of.join(format!("{digest}-{mode:o}"));
            let kept = match fs::symlink_metadata(&object) {
                Ok(kept) => Some(kept),
                Err(e) if e.kind() == io::ErrorKind::NotFound => None,
                Err(_) => return self.leave("error"),
            };
            if let Some(kept) = kept {
                let fits = |of: &fs::Metadata| (of.dev(), of.uid(), mode_of(of), of.size());
                if kept.is_file()
                    && fits(&kept) == fits(&is)
                    && self.ask("_same_bytes", &[&object, path])? == Some(true)
                    && !self.has_attributes(&object)?
                {
                    match self.swap(&object, path, &is)? {
                        Done::Left(why) => return self.leave(why),
                        Done::Cloned => self.cloned += 1,
                        Done::Linked => self.linked += 1,
                    }
                    self.saved += is.blocks() * 512;
                    self.used.insert(store_name(&object));
                    return Ok(());
                }
                // The store's file is not what its name says (changed since it was kept): never linked to; this file is
                // kept in its place.
                self.leave("differs")?;
                let _ = fs::remove_file(&object);
            }
            match self.adopt(path, &object, &is)? {
                Done::Left(why) => self.leave(why),
                _ => {
                    self.used.insert(store_name(&object));
                    Ok(())
                }
            }
        }

        // Returns: Whether file ``path`` has extended attributes that count, or they cannot be read.
        fn has_attributes(&self, path: &Path) -> PyResult<bool> {
            Ok(self.ask("_has_xattrs", &[path])?.unwrap_or(true))
        }

        // Shares every file in ``top`` and the folders in it.
        pub fn folder(&mut self, top: PathBuf) -> PyResult<()> {
            let mut waiting = vec![top];
            while let Some(folder) = waiting.pop() {
                self.py().check_signals()?;
                let (mut folders, mut files) = (Vec::new(), Vec::new());
                let all = fs::read_dir(&folder)
                    .into_iter()
                    .flatten()
                    .map_while(Result::ok);
                for one in all {
                    // (A link to a folder is neither followed nor a file.)
                    let path = one.path();
                    match one.file_type() {
                        Ok(is) if is.is_dir() => folders.push(path),
                        Ok(is) if is.is_file() => files.push(path),
                        // (A link, by whose name what a stopped pass left may still go.)
                        _ if !path.is_dir() => files.push(path),
                        _ => {}
                    }
                }
                for file in files {
                    self.file(&file)?;
                }
                // A GPU environment being made (envs/.<name>.partial) is not finished: left.
                folders.retain(|path| !name_of(path).ends_with(b".partial"));
                waiting.extend(folders.into_iter().rev());
            }
            Ok(())
        }

        pub fn said(self) -> PyResult<Dict<'py>> {
            let py = self.py();
            Ok(crate::data::dict!(py, {
                "files" => self.files,
                "cloned" => self.cloned,
                "linked" => self.linked,
                "saved" => self.saved,
                "left" => self.left,
                "used" => pyo3::types::PySet::new(py, self.used)?,
            }))
        }
    }
}

// Shares the files of ``top`` (an installation's real path) through the store, for ``module``
//   (harness.entries.shared_files) by its ``rules``. A file that cannot be read or replaced is left as it is.
// Returns: What was done, as the module's Report has it. Errors: Python's own, where asking the module failed.
#[pyfunction]
fn share<'py>(module: &Any<'py>, top: PathBuf, rules: Rules) -> PyResult<Dict<'py>> {
    #[cfg(unix)]
    {
        let mut pass = pass::Pass::new(module, &rules);
        pass.folder(top)?;
        pass.said()
    }
    #[cfg(not(unix))]
    {
        let _ = (
            top,
            rules.objects,
            rules.uid,
            rules.smallest,
            rules.own,
            rules.temporary,
        );
        Err(PyOSError::new_err(format!("{module} shares no files here")))
    }
}

// What harness/entries/shared_files.py calls.
#[pymodule(name = "shared")]
pub mod part {
    #[pymodule_export]
    use super::{installations, prune, same_bytes, sha256, share};
}
