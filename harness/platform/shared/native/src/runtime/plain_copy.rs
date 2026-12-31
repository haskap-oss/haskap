// harness/platform/shared/native/src/runtime/plain_copy.rs
// Purpose: Copies a file or a folder that an agent may be changing at that very moment, no link followed (walk.rs) and no
//   pipe or device waited for: they are left out.
// Used by: lib.rs (harness/runtime/plain_copy.py).

use std::ffi::OsStr;
use std::fs::File;
use std::io;
use std::path::{Path, PathBuf};

use pyo3::prelude::*;

use crate::py::Text;
use crate::walk::{self, Folder, is_gone, python};

// Returns: ``done``'s, None for what is not there (is_gone). Errors: Python's own OSError of ``path``, for others.
fn unless_gone<T>(done: io::Result<T>, path: &Path) -> PyResult<Option<T>> {
    match done {
        Ok(done) => Ok(Some(done)),
        Err(e) if is_gone(&e) => Ok(None),
        Err(e) => Err(python(&e, path)),
    }
}

// Copies plain file ``name`` in ``at``, of at most ``most`` bytes, to ``to``. Returns: Whether it was one.
fn copy_file(at: &Folder, name: &OsStr, to: &Path, most: Option<u64>) -> PyResult<bool> {
    let from = at.path.join(name);
    let Some(mut file) = unless_gone(at.file(name), &from)? else {
        return Ok(false);
    };
    let size = file.metadata().map_err(|e| python(&e, &from))?.len();
    if most.is_some_and(|most| size > most) {
        return Ok(false);
    }
    let write = |file: &mut File| -> io::Result<()> {
        if let Some(above) = to.parent() {
            std::fs::create_dir_all(above)?;
        }
        io::copy(file, &mut File::create(to)?).map(drop)
    };
    write(&mut file).map_err(|e| python(&e, to))?;
    Ok(true)
}

#[cfg(unix)]
mod tree {
    use super::*;
    use std::collections::HashMap;
    use std::ffi::OsString;
    use std::fs::{FileTimes, Metadata, Permissions};
    use std::io::{Seek, SeekFrom};
    use std::os::fd::AsFd;
    use std::os::unix::fs::{DirBuilderExt, MetadataExt, OpenOptionsExt, PermissionsExt};
    use std::sync::Arc;

    use rustix::fs::{AtFlags, CWD, Timespec, Timestamps, XattrFlags};

    use crate::walk::{Kind, Walk};

    // Gives ``to`` what was set on ``from`` besides its mode and times (access lists and the like), where the system lets it.
    fn give(from: impl AsFd, to: impl AsFd) {
        let mut names = vec![0; 1 << 10];
        let read = loop {
            match rustix::fs::flistxattr(&from, &mut names[..]) {
                Ok(n) => break n,
                Err(rustix::io::Errno::RANGE) if names.len() < 1 << 20 => {
                    names.resize(names.len() * 4, 0);
                }
                Err(_) => return,
            }
        };
        for name in names[..read].split(|b| *b == 0).filter(|n| !n.is_empty()) {
            let mut value = vec![0; 1 << 16];
            if let Ok(n) = rustix::fs::fgetxattr(&from, name, &mut value[..]) {
                let _ = rustix::fs::fsetxattr(&to, name, &value[..n], XattrFlags::empty());
            }
        }
    }

    // Sets the mode and times of ``to`` to what ``about`` says.
    fn set(about: &Metadata, to: &File) -> io::Result<()> {
        to.set_permissions(Permissions::from_mode(about.mode() & 0o7777))?;
        let (read, written) = (about.accessed()?, about.modified()?);
        to.set_times(FileTimes::new().set_accessed(read).set_modified(written))
    }

    // Returns: Where the next data of ``file`` from ``at`` on begins, None when there is none, or where the next hole does for
    //   ``hole``. Errors: The system's.
    fn next(file: &File, at: u64, hole: bool) -> io::Result<Option<u64>> {
        use rustix::fs::SeekFrom::{Data, Hole};
        match rustix::fs::seek(file, if hole { Hole(at) } else { Data(at) }) {
            Ok(at) => Ok(Some(at)),
            Err(rustix::io::Errno::NXIO) => Ok(None),
            Err(e) => Err(e.into()),
        }
    }

    // Copies what is in ``from`` to the new file ``to``: shared between both where the file system can, the holes of one
    //   that has some left out. Errors: The system's: nothing that could not be read is left out as a hole.
    fn fill(from: &mut File, to: &mut File) -> io::Result<()> {
        #[cfg(target_os = "linux")]
        if rustix::fs::ioctl_ficlone(&*to, &*from).is_ok() {
            return Ok(());
        }
        let about = from.metadata()?;
        let is_full = about.blocks() * 512 >= about.len();
        // (Not every file system can say where the data is.)
        let first = if is_full {
            None
        } else {
            next(from, 0, false).ok()
        };
        let Some(mut start) = first else {
            from.rewind()?;
            return io::copy(from, to).map(drop);
        };
        while let Some(at) = start {
            // (None where the file was cut shorter meanwhile.)
            let Some(end) = next(from, at, true)? else {
                break;
            };
            from.seek(SeekFrom::Start(at))?;
            to.seek(SeekFrom::Start(at))?;
            let n = io::copy(&mut io::Read::take(&mut *from, end - at), to)?;
            if n < end - at {
                break;
            }
            start = next(from, end, false)?;
        }
        to.set_len(about.len().min(from.metadata()?.len()))
    }

    // Copies plain file ``name`` in ``at`` to the new file ``to``; ``names``: where those that have several names went, by
    //   what tells them apart, so that they do again (None: each name is a file of its own); ``left``: how many bytes may
    //   still be copied (None: any), less it. One that is gone is left out (is_gone).
    // Returns: Whether it was no more than that; it is not copied when not. Errors: Python's own OSError.
    fn file(
        at: &Folder,
        name: &OsStr,
        to: &Path,
        names: Option<&mut HashMap<(u64, u64), PathBuf>>,
        left: &mut Option<u64>,
    ) -> PyResult<bool> {
        let path = at.path.join(name);
        let Some(mut from) = unless_gone(at.file(name), &path)? else {
            return Ok(true);
        };
        let about = from.metadata().map_err(|e| python(&e, &path))?;
        if let Some(most) = left {
            match most.checked_sub(about.len()) {
                Some(rest) => *most = rest,
                None => return Ok(false),
            }
        }
        if let (Some(names), true) = (names, about.nlink() > 1) {
            let was = names.entry((about.dev(), about.ino())).or_insert(to.into());
            if was != to && std::fs::hard_link(was, to).is_ok() {
                return Ok(true);
            }
        }
        let mut how = std::fs::OpenOptions::new();
        let made = how.write(true).create_new(true).mode(0o600).open(to);
        let mut made = made.map_err(|e| python(&e, to))?;
        fill(&mut from, &mut made).map_err(|e| python(&e, &path))?;
        give(&from, &made);
        set(&about, &made).map_err(|e| python(&e, to))?;
        Ok(true)
    }

    // Makes link ``to`` name what ``name`` in ``at`` does, with its times. Errors: The system's.
    fn link(at: &Folder, name: &OsStr, to: &Path) -> io::Result<()> {
        let about = at.about(name)?;
        std::os::unix::fs::symlink(at.link(name)?, to)?;
        let written = Timespec {
            tv_sec: about.changed.div_euclid(1_000_000_000) as _,
            tv_nsec: about.changed.rem_euclid(1_000_000_000) as _,
        };
        let times = Timestamps {
            last_access: written,
            last_modification: written,
        };
        // (A file system that has no times for a link takes none.)
        let _ = rustix::fs::utimensat(CWD, to, &times, AtFlags::SYMLINK_NOFOLLOW);
        Ok(())
    }

    // What of a folder is copied: its links (as links), nothing called as one of ``leave_out``, nothing called as the
    //   second of a pair of ``beside`` that is in one folder with something called as the first, and its files' contents
    //   up to ``most`` bytes in all. A file with several names is one again; not in a copy without links that ``most``
    //   bounds, where each is a file of its own.
    pub struct What {
        pub links: bool,
        pub leave_out: Vec<OsString>,
        pub beside: Vec<(OsString, OsString)>,
        pub most: Option<u64>,
    }

    // Copies folder ``rel`` in ``src`` ("" for itself), no link on the way to it, to ``dest``: its files and folders with
    //   their modes and times. ``dest`` must not exist, but where ``over``: then what is there stays, and a file takes the
    //   place of one of its name. What is gone, or is no more what it was, when its turn comes is left out.
    // Returns: Whether it held no more than ``what.most`` (what was copied until then stays). Errors: Python's own OSError.
    pub fn copy_tree(
        src: &Path,
        rel: &Path,
        dest: &Path,
        what: &What,
        over: bool,
    ) -> PyResult<bool> {
        let mut left = what.most;
        let mut names = HashMap::new();
        // (A folder's mode and times are set last: it may be read only.)
        let mut folders: Vec<(PathBuf, Metadata)> = Vec::new();
        let root = if rel.as_os_str().is_empty() {
            Folder::open_itself(src)
        } else {
            Folder::open(src).and_then(|root| root.at(rel))
        };
        let src = &src.join(rel);
        let root = root.map_err(|e| python(&e, src))?;
        let mut todo = Walk::new(root, Text::default());
        while let Some((rel, at)) = todo.next() {
            let path = walk::path_of(&rel)?;
            let from = src.join(&path);
            let read = |at: Arc<Folder>| Ok((at.list()?, at.metadata()?, at));
            let got = match at.and_then(read) {
                Err(e) if rel.is_empty() => return Err(python(&e, src)),
                got => unless_gone(got, &from)?,
            };
            let Some((all, about, at)) = got else {
                continue;
            };
            let here = if rel.is_empty() {
                dest.into()
            } else {
                dest.join(&path)
            };
            if !(over && here.is_dir()) {
                // (Nobody else's to read until it has its own mode.)
                let made = std::fs::DirBuilder::new().mode(0o700).create(&here);
                made.map_err(|e| python(&e, &here))?;
            }
            if let Ok(made) = File::open(&here) {
                give(&*at, made);
            }
            folders.push((here.clone(), about));
            let is_beside = |name: &OsString| {
                let mut pairs = what.beside.iter().filter(|(_, left)| left == name);
                pairs.any(|(with, _)| all.iter().any(|(other, _)| other == with))
            };
            let unwanted: Vec<bool> = all
                .iter()
                .map(|(name, kind)| {
                    what.leave_out.contains(name)
                        || *kind == Kind::Other
                        || *kind == Kind::Link && !what.links
                        || is_beside(name)
                })
                .collect();
            for ((name, kind), unwanted) in all.into_iter().zip(unwanted) {
                if unwanted {
                    continue;
                }
                let to = here.join(&name);
                if kind == Kind::Folder {
                    let rel = walk::within(&rel, &walk::text(&name));
                    todo.push(&at, name, rel);
                    continue;
                }
                if over {
                    let _ = std::fs::remove_file(&to);
                }
                if kind == Kind::Link {
                    unless_gone(link(&at, &name, &to), &from.join(&name))?;
                    continue;
                }
                let one = what.links || what.most.is_none();
                if !file(&at, &name, &to, one.then_some(&mut names), &mut left)? {
                    return Ok(false);
                }
            }
        }
        for (here, about) in folders.iter().rev() {
            let done = File::open(here).and_then(|made| set(about, &made));
            done.map_err(|e| python(&e, here))?;
        }
        if !over && rel.as_os_str().is_empty() {
            crate::runtime::git_index::follow(src, dest);
        }
        Ok(true)
    }
}

#[pymodule(name = "plain_copy")]
pub mod part {
    use super::*;

    #[cfg(unix)]
    #[pyfunction]
    #[allow(clippy::too_many_arguments)]
    fn copy_tree(
        py: Python<'_>,
        src: PathBuf,
        rel: Text,
        dest: PathBuf,
        links: bool,
        leave_out: Vec<std::ffi::OsString>,
        beside: Vec<(std::ffi::OsString, std::ffi::OsString)>,
        most: Option<u64>,
        over: bool,
    ) -> PyResult<bool> {
        let rel = walk::path_of(&rel)?;
        let what = tree::What {
            links,
            leave_out,
            beside,
            most,
        };
        py.detach(|| tree::copy_tree(&src, &rel, &dest, &what, over))
    }

    // Copies file ``rel`` of folder ``root`` to ``to`` (the folders on the way there made), when it is a plain file of at
    //   most ``most`` bytes and no link is on the way to it. Returns: Whether it was. Errors: Python's own OSError.
    #[pyfunction]
    fn copy_file(
        py: Python<'_>,
        root: PathBuf,
        rel: Text,
        to: PathBuf,
        most: Option<u64>,
    ) -> PyResult<bool> {
        let rel = walk::path_of(&rel)?;
        py.detach(|| {
            let way = Folder::open(&root).and_then(|root| root.way(&rel));
            match unless_gone(way, &root.join(&rel))? {
                Some((at, name)) => super::copy_file(&at, name, &to, most),
                None => Ok(false),
            }
        })
    }

    // Moves folder ``rel`` of folder ``root`` to ``to``, where nothing is (the folders on the way there made), when it is
    //   one (or a link to one, moved as itself) and no link is on the way to it.
    // Returns: Whether it was. Errors: Python's own OSError.
    #[pyfunction]
    fn move_folder(py: Python<'_>, root: PathBuf, rel: Text, to: PathBuf) -> PyResult<bool> {
        let rel = walk::path_of(&rel)?;
        py.detach(|| {
            let from = root.join(&rel);
            let way = Folder::open(&root).and_then(|root| root.way(&rel));
            let Some((at, name)) = unless_gone(way, &from)?.filter(|(at, n)| at.leads_to_folder(n))
            else {
                return Ok(false);
            };
            let above = to.parent().map_or(Ok(()), std::fs::create_dir_all);
            above.map_err(|e| python(&e, &to))?;
            at.hand_over(name, &to).map_err(|e| python(&e, &from))?;
            Ok(true)
        })
    }
}
