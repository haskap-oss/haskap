// harness/platform/shared/native/src/entries/entry_cache.rs
// Purpose: What an entry's model cache holds, seen and put in order before and after a run that could write anything in
//   it: only the pinned revisions' files as the Hugging Face Hub keeps them stay, each as it was recorded, and the folders
//   those are in (every project's runs see them: a folder left there could say something to another's, and so could the
//   text of a link, or an extended attribute, an access list, a flag, the permissions, a time or the room of anything), and of its other
//   downloads only the Hub's own layout. Each folder is opened from the one it is in, so no link is followed and
//   nothing is too deep to be found, whatever a run left.
// Used by: harness/platform/shared/native/src/lib.rs, for harness/entries/entry_cache.py, which reads the files.

use std::collections::{HashMap, HashSet};
use std::ffi::{OsStr, OsString};
use std::io;
use std::path::{Path, PathBuf};

use pyo3::prelude::*;
use pyo3::types::PyDict;

use crate::data::dict;
use crate::disk;
use crate::files;
use crate::py::{Text, joined};
use crate::val::{self, Dict, Val};
use crate::walk::{Folder, Kind, python, text};

// How deep a snapshot's folders may go.
const DEEPEST: usize = 32;
// How many folders there are down to a revision's own: its repository's, SNAPSHOTS and the one named after it.
const TO_REVISION: usize = 3;
// What the Hugging Face Hub client writes at the top of its cache on every download.
const HOUSEKEEPING: [&str; 2] = [".locks", "CACHEDIR.TAG"];
const SNAPSHOTS: &str = "snapshots";
const BLOBS: &str = "blobs";

// ------------------------------------------------------------------ one thing in a folder

struct Seen {
    kind: Kind,
    // How many names it has.
    names: u64,
    #[cfg(unix)]
    mode: u32,
    // What tells it as it is now: its inode, size, modification and change times (the change time cannot be set back by a
    // program, so any write changes it).
    now: [i128; 4],
}

impl Seen {
    fn is_own_file(&self) -> bool {
        self.kind == Kind::File && self.names == 1
    }
}

#[cfg(unix)]
mod system {
    use super::*;
    #[cfg(not(target_vendor = "apple"))]
    use rustix::fs::fdatasync;
    use rustix::fs::{
        AtFlags, Mode, OFlags, Timespec, Timestamps, chmodat, flistxattr, fremovexattr, fstat,
        fstatvfs, ftruncate, mkdirat, openat, renameat, statat, unlinkat, utimensat,
    };
    // (A Mac has no call that leaves the times out.)
    #[cfg(target_vendor = "apple")]
    use rustix::fs::fsync as fdatasync;
    use rustix::io::{Errno, pread, pwrite};
    use std::os::fd::AsFd;

    // Returns: What ``name`` in ``at`` is itself, None when it cannot be looked at.
    // (The widths of these differ from one system to another.)
    #[allow(clippy::unnecessary_cast)]
    pub fn seen(at: &Folder, name: &OsStr) -> Option<Seen> {
        let is = statat(at, name, AtFlags::SYMLINK_NOFOLLOW).ok()?;
        let ns = |s: i128, n: i128| s * 1_000_000_000 + n;
        let mode = is.st_mode as u32;
        Some(Seen {
            kind: match mode & 0o170_000 {
                0o100_000 => Kind::File,
                0o040_000 => Kind::Folder,
                0o120_000 => Kind::Link,
                _ => Kind::Other,
            },
            names: is.st_nlink as u64,
            mode: mode & 0o7777,
            now: [
                is.st_ino as i128,
                is.st_size as i128,
                ns(is.st_mtime as i128, is.st_mtime_nsec as i128),
                ns(is.st_ctime as i128, is.st_ctime_nsec as i128),
            ],
        })
    }

    // Returns: The folder ``name`` in ``at``, its permissions given back where a run took them away; None for what is no
    //   folder of its own.
    pub fn folder(at: &Folder, name: &OsStr) -> Option<Folder> {
        let is = seen(at, name).filter(|is| is.kind == Kind::Folder)?;
        if is.mode & 0o700 != 0o700 {
            let mode = Mode::from_raw_mode((is.mode | 0o700) as _);
            let _ = chmodat(at, name, mode, AtFlags::empty());
        }
        at.folder(name).ok()
    }

    // When everything was last written and read, in seconds: the first day of 2000.
    const WRITTEN: i64 = 946_684_800;
    // The longest list of the names of a file's extended attributes (Linux's own bound).
    const NAMES: usize = 64 << 10;

    // What the copy of a file is called while it is made, and in a folder that is made anew what is to be in its place; and
    //   that, whole, beside the folder, which is empty by then: with the inode of that one after it.
    const ANEW: &str = "haskap-anew";
    const WHOLE: &str = "haskap-whole-";

    pub fn full() -> io::Error {
        Errno::NOSPC.into()
    }

    // Returns: Whether the disk had no room for it (or the person no more of it, or of files).
    fn is_full(e: &Errno) -> bool {
        matches!(*e, Errno::NOSPC | Errno::DQUOT)
    }

    // Returns: Whether that was done, or the disk had no room for it: nothing a run closed to Haskap.
    fn or_full<T>(done: Result<T, Errno>) -> bool {
        done.err().is_none_or(|e| is_full(&e))
    }

    // Gives ``name`` in ``at``, a link, a file or a folder of its own, the permissions and times all have, no extended
    //   attribute, access list or flag, and no more room than it needs. Returns: Whether it has only those now.
    // (``copies``: cut's.)
    pub fn plain(at: &Folder, name: &OsStr, copies: &mut Copies) -> bool {
        let Some(is) = seen(at, name) else {
            return true;
        };
        let bits = if is.kind == Kind::Folder {
            0o755
        } else {
            0o644
        };
        let mode = || {
            or_full(chmodat(
                at,
                name,
                Mode::from_raw_mode(bits),
                AtFlags::empty(),
            ))
        };
        let bare = match is.kind {
            // (One has neither.)
            Kind::Link => true,
            // (An access list is one of its attributes; without it the permissions are what they say.)
            Kind::File => {
                let only = |f| unflagged(&f) && bare(&f);
                // (First: a new one has what its folder gives it.)
                mode() && cut(at, name, copies) && at.file(name).is_ok_and(only) && mode()
            }
            Kind::Folder => {
                let only = |f| clear(&f) && bare(&f);
                // (It may have kept the size it had with many names, or tell its names in the order they came.)
                anew(at, name, &mut copies.is_left)
                    && mode()
                    && at.folder(name).is_ok_and(only)
                    && mode()
            }
            Kind::Other => false,
        };
        let on = Timespec {
            tv_sec: WRITTEN as _,
            tv_nsec: 0,
        };
        let times = Timestamps {
            last_access: on,
            last_modification: on,
        };
        bare && or_full(utimensat(at, name, &times, AtFlags::SYMLINK_NOFOLLOW))
    }

    // Puts a copy of the plain file ``name`` in ``at`` in its place, but for one of ``copies``, where the new one is then too:
    //   how a file lies on the disk is told to whoever may read it, and a program can choose that, block by block, its holes
    //   and the room that is reserved after its end. Where there is no room for a copy, it stays, with its holes filled and
    //   that room given back. Returns: Whether it is as long as it was, and such.
    fn cut(at: &Folder, name: &OsStr, copies: &mut Copies) -> bool {
        let how = OFlags::RDWR | OFlags::NOFOLLOW | OFlags::NONBLOCK | OFlags::CLOEXEC;
        let Ok(file) = openat(at, name, how, Mode::empty()) else {
            return false;
        };
        let Ok(is) = fstat(&file) else { return false };
        if copies.made.contains(&(is.st_ino as i128)) {
            return true;
        }
        let had = is.st_size as u64;
        if let Ok(inode) = copied(at, name, &file, had) {
            return copies.made.insert(inode);
        }
        // (Some disks do nothing where the length stays the same. A full one may refuse the second change after the first,
        // until what it holds back is written.)
        let _ = ftruncate(&file, had + 1);
        let is_back = |_| {
            let _ = ftruncate(&file, had);
            fstat(&file).is_ok_and(|is| is.st_size as u64 == had) || {
                let _ = fdatasync(&file);
                false
            }
        };
        (0..5).any(is_back) && filled(&file, had)
    }

    // Writes the zeros that ``file``, ``size`` long, says it has where it has no room of its own, when there is enough on the
    //   disk. Returns: Whether it has room for all of it now.
    // (A disk that knows of no such place says that there is one at its end, or nothing.)
    #[cfg(target_os = "linux")]
    fn filled(file: impl AsFd, size: u64) -> bool {
        use rustix::fs::{SeekFrom, seek};

        let holes = || {
            let (mut all, mut from) = (Vec::new(), 0);
            while let Ok(hole) = seek(&file, SeekFrom::Hole(from)) {
                if hole >= size {
                    break;
                }
                // (No data after it: it goes on to the end.)
                from = seek(&file, SeekFrom::Data(hole)).unwrap_or(size).min(size);
                all.push((hole, from));
            }
            all
        };
        let had = holes();
        if !has_room(&file, had.iter().map(|(hole, end)| end - hole).sum()) {
            return had.is_empty();
        }
        let zeros = vec![0; 1 << 20];
        for (mut at, end) in had {
            while at < end {
                let most = zeros.len().min((end - at) as usize);
                match pwrite(&file, &zeros[..most], at) {
                    Ok(put) if put > 0 => at += put as u64,
                    _ => return false,
                }
            }
        }
        // (A full disk may say so only as it is written there.)
        fdatasync(&file).is_ok() && holes().is_empty()
    }

    #[cfg(not(target_os = "linux"))]
    fn filled(_file: impl AsFd, _size: u64) -> bool {
        true
    }

    // What stays free on the disk beside a copy, in bytes, and less beside a small one: other programs need it meanwhile.
    const SPARE: u64 = 1 << 30;

    // Returns: Whether the disk ``of`` is on has room for ``size`` bytes more.
    #[allow(clippy::unnecessary_cast)]
    fn has_room(of: impl AsFd, size: u64) -> bool {
        let free = |d: rustix::fs::StatVfs| (d.f_bavail as u64).saturating_mul(d.f_frsize as u64);
        fstatvfs(of).is_ok_and(|disk| free(disk) >= size.saturating_add(size.min(SPARE)))
    }

    // Puts a copy of ``file``, ``size`` long, in its place as ``name`` in ``at``. Returns: Its inode. Errors: The system's.
    // (Each part is read and written: the disk itself would have both lie in one place.)
    #[allow(clippy::unnecessary_cast)]
    fn copied(at: &Folder, name: &OsStr, file: impl AsFd, size: u64) -> io::Result<i128> {
        if !has_room(at, size) || !gone(at, ANEW.as_ref()) {
            return Err(Errno::NOSPC.into());
        }
        let how =
            OFlags::WRONLY | OFlags::CREATE | OFlags::EXCL | OFlags::NOFOLLOW | OFlags::CLOEXEC;
        let new = openat(at, ANEW, how, Mode::from_raw_mode(0o644))?;
        let all = || -> io::Result<i128> {
            let (mut part, mut done) = (vec![0; 1 << 20], 0);
            while done < size {
                let got = pread(&file, &mut *part, done)?;
                if got == 0 {
                    return Err(io::ErrorKind::UnexpectedEof.into());
                }
                let mut left = &part[..got];
                while !left.is_empty() {
                    let put = pwrite(&new, left, done)?;
                    (left, done) = (&left[put..], done + put as u64);
                }
            }
            renameat(at, ANEW, at, name)?;
            Ok(fstat(&new)?.st_ino as i128)
        };
        all().inspect_err(|_| remove(at, ANEW.as_ref()))
    }

    // Removes the file or empty folder ``name`` in ``at``. Returns: Whether nothing is there now.
    fn gone(at: &Folder, name: &OsStr) -> bool {
        let _ = unlinkat(at, name, AtFlags::empty());
        let _ = unlinkat(at, name, AtFlags::REMOVEDIR);
        seen(at, name).is_none()
    }

    // Returns: What the whole of folder ``of`` is called beside it (WHOLE).
    fn beside(of: &Seen) -> OsString {
        format!("{WHOLE}{}", of.now[0]).into()
    }

    // Puts a new folder with all that is in it in the place of folder ``name`` in ``at``. Returns: Whether it is there, or the
    //   disk had no room for it: then the folder is as it was, or ``is_left`` says that part of it is still elsewhere.
    // (Haskap may end at any moment: ``whole`` puts together what is there then.)
    fn anew(at: &Folder, name: &OsStr, is_left: &mut bool) -> bool {
        let (Some(is), Ok(old)) = (seen(at, name), at.folder(name)) else {
            return false;
        };
        let up = beside(&is);
        if !gone(&old, ANEW.as_ref()) || !gone(at, &up) {
            *is_left = true;
            return true;
        }
        let moved = || -> io::Result<()> {
            make(&old, ANEW.as_ref())?;
            let new = old.folder(ANEW.as_ref())?;
            let mut all: Vec<_> = super::names(&old).filter(|n| n != ANEW).collect();
            all.sort();
            for n in &all {
                renameat(&old, n, &new, n)?;
            }
            renameat(&old, ANEW, at, &*up)?;
            Ok(renameat(at, &*up, at, name)?)
        };
        let Err(why) = moved() else { return true };
        // (In one step: what is in it is never in two places.)
        let _ = renameat(at, &*up, &old, ANEW);
        *is_left |= !back(&old) || seen(at, &up).is_some();
        *is_left || Errno::from_io_error(&why).is_some_and(|e| is_full(&e))
    }

    // Puts back in ``at`` what was moved to the folder that was to be in its place. Returns: Whether nothing is left there:
    //   a full disk may refuse that, and then it stays where it is.
    fn back(at: &Folder) -> bool {
        if let Some(new) = folder(at, ANEW.as_ref()) {
            for n in super::names(&new) {
                // (A name that is taken, or a folder that cannot be moved with all the permissions it can have: a run made it.)
                let no_one = |e: Errno| matches!(e, Errno::ACCESS | Errno::PERM);
                let put = || {
                    folder(&new, &n);
                    renameat(&new, &n, at, &n)
                };
                if seen(at, &n).is_some() || put().is_err_and(no_one) {
                    remove(&new, &n);
                }
            }
        }
        gone(at, ANEW.as_ref())
    }

    // Puts folder ``at`` and those below it together again, where Haskap ended while it made one of them anew. ``only``: the
    //   one of those below it that may be meant, when it holds others, which are left alone.
    // Errors: The disk is so full that this cannot be done now. Nothing is lost then.
    pub fn whole(at: &Folder, depth: usize, only: Option<&OsStr>) -> io::Result<()> {
        let done = |is: bool| is.then_some(()).ok_or_else(full);
        done(back(at))?;
        let (up, below): (Vec<_>, Vec<_>) =
            super::names(at).partition(|n| n.as_encoded_bytes().starts_with(WHOLE.as_bytes()));
        let may = |n: &&OsString| only.is_none_or(|only| *n == only);
        for new in up {
            // (The folder it belongs to is empty.)
            let is_its = |n: &&OsString| {
                seen(at, n).is_some_and(|is| beside(&is) == new)
                    && folder(at, n).is_some_and(|f| f.list().is_ok_and(|all| all.is_empty()))
            };
            let its = below.iter().filter(may).find(is_its);
            match its.filter(|_| folder(at, &new).is_some()) {
                Some(its) => done(renameat(at, &*new, at, &**its).is_ok())?,
                None => remove(at, &new),
            }
        }
        if only.is_none() && depth < super::TO_REVISION + super::DEEPEST {
            for inner in below.iter().filter_map(|n| folder(at, n)) {
                whole(&inner, depth + 1, None)?;
            }
        }
        Ok(())
    }

    // Takes a folder's flags away, before anything is made in it: what is made there gets them from it. Returns: Whether
    //   none is left.
    pub fn clear(of: impl AsFd) -> bool {
        // (On btrfs: what is written there is not written anew elsewhere. A file that has something in it keeps that.)
        const NO_COW: u32 = 0x0080_0000;
        without(of, GIVEN | NO_COW)
    }

    fn unflagged(of: impl AsFd) -> bool {
        without(of, GIVEN)
    }

    const GIVEN: u32 = 0x2243_84cf;

    // Takes away the flags a program can give what is its own (no dump, no time of reading, sync, compressed, past its end,
    //   straight to the disk, the project of its folder and the like).
    //   Returns: Whether none of ``these`` is left.
    #[cfg(target_os = "linux")]
    fn without(of: impl AsFd, these: u32) -> bool {
        use rustix::fs::{IFlags, ioctl_getflags, ioctl_setflags};

        let Ok(had) = ioctl_getflags(&of) else {
            // (This disk keeps none.)
            return true;
        };
        if had.bits() & these == 0 {
            return true;
        }
        let _ = ioctl_setflags(&of, IFlags::from_bits_retain(had.bits() & !these));
        ioctl_getflags(&of).is_ok_and(|now| now.bits() & these == 0)
    }

    #[cfg(not(target_os = "linux"))]
    fn without(_of: impl AsFd, _these: u32) -> bool {
        true
    }

    // Takes away the extended attributes of ``of``. Returns: Whether only the system's own are left.
    fn bare(of: impl AsFd) -> bool {
        let list = || {
            let mut all = vec![0; NAMES];
            match flistxattr(&of, &mut *all) {
                Ok(n) => {
                    all.truncate(n);
                    Some(all)
                }
                // (This disk keeps none.)
                Err(Errno::NOTSUP) => Some(Vec::new()),
                Err(_) => None,
            }
        };
        let names = |all: &[u8]| -> Vec<Vec<u8>> {
            let all = all.split(|b| *b == 0).filter(|n| !n.is_empty());
            all.map(<[u8]>::to_vec).collect()
        };
        let Some(had) = list() else { return false };
        for name in names(&had) {
            let _ = fremovexattr(&of, &*name);
        }
        // (A label a security module of the system put there, which a run cannot write, unlike a program's capabilities.)
        let systems = |n: &Vec<u8>| n.starts_with(b"security.") && n != b"security.capability";
        list().is_some_and(|left| names(&left).iter().all(systems))
    }

    pub fn make(at: &Folder, name: &OsStr) -> io::Result<()> {
        Ok(mkdirat(at, name, Mode::from_raw_mode(0o777))?)
    }

    // Removes ``name`` in ``at``, a folder with everything in it, as far as it can be.
    pub fn remove(at: &Folder, name: &OsStr) {
        let Some(top) = folder(at, name) else {
            let _ = unlinkat(at, name, AtFlags::empty());
            let _ = unlinkat(at, name, AtFlags::REMOVEDIR);
            return;
        };
        // (What lay too deep is brought up, and gone over again.)
        let mut count = 0;
        while empty(&top, &top, 0, &mut count) {}
        let _ = unlinkat(at, name, AtFlags::REMOVEDIR);
    }

    // Removes all that is in ``at``, ``depth`` folders below ``top``; a folder too deep to hold open all those above it is
    // moved into ``top``. Returns: Whether one was.
    fn empty(at: &Folder, top: &Folder, depth: usize, count: &mut u64) -> bool {
        let mut moved = false;
        for (name, _) in at.list().unwrap_or_default() {
            if let Some(below) = folder(at, &name) {
                if depth >= DEEPEST {
                    // (A name that is taken there is passed over.)
                    for _ in 0..1000 {
                        *count += 1;
                        let to = format!("haskap-{count}");
                        if seen(top, to.as_ref()).is_none() {
                            moved |= renameat(at, &name, top, &*to).is_ok();
                            break;
                        }
                    }
                    continue;
                }
                moved |= empty(&below, top, depth + 1, count);
                let _ = unlinkat(at, &name, AtFlags::REMOVEDIR);
            } else {
                let _ = unlinkat(at, &name, AtFlags::empty());
            }
        }
        moved
    }
}

#[cfg(not(unix))]
mod system {
    use super::*;

    // (How many names a file has, and a junction, Windows tells Python alone.)
    pub fn seen(at: &Folder, name: &OsStr) -> Option<Seen> {
        let path = at.path.join(name);
        Python::attach(|py| -> PyResult<Seen> {
            let is = py.import("os")?.call_method1("lstat", (&path,))?;
            let number = |k: &str| is.getattr(k)?.extract::<i128>();
            let leads = is
                .getattr("st_reparse_tag")
                .is_ok_and(|t| t.is_truthy().unwrap_or(true));
            let kind = match number("st_mode")? & 0o170_000 {
                0o100_000 => Kind::File,
                0o040_000 if !leads => Kind::Folder,
                0o120_000 => Kind::Link,
                _ => Kind::Other,
            };
            Ok(Seen {
                kind,
                names: is.getattr("st_nlink")?.extract()?,
                now: [
                    number("st_ino")?,
                    number("st_size")?,
                    number("st_mtime_ns")?,
                    number("st_ctime_ns")?,
                ],
            })
        })
        .ok()
    }

    pub fn folder(at: &Folder, name: &OsStr) -> Option<Folder> {
        seen(at, name).filter(|is| is.kind == Kind::Folder)?;
        at.folder(name).ok()
    }

    pub fn plain(_at: &Folder, _name: &OsStr, _copies: &mut Copies) -> bool {
        true
    }

    // (No folder is made anew there, and none has such flags.)
    pub fn whole(_at: &Folder, _depth: usize, _only: Option<&OsStr>) -> io::Result<()> {
        Ok(())
    }

    pub fn full() -> io::Error {
        io::ErrorKind::StorageFull.into()
    }

    pub fn clear(_of: &Folder) -> bool {
        true
    }

    pub fn make(at: &Folder, name: &OsStr) -> io::Result<()> {
        std::fs::create_dir(at.path.join(name))
    }

    pub fn remove(at: &Folder, name: &OsStr) {
        let path = at.path.join(name);
        if let Some(below) = folder(at, name) {
            for (name, _) in below.list().unwrap_or_default() {
                remove(&below, &name);
            }
        } else if std::fs::remove_file(&path).is_ok() {
            return;
        }
        // (A junction, or a link to a folder: the link itself, never what it leads to. One that may only be read is
        // made writable first.)
        if std::fs::remove_dir(&path).is_err() && path.symlink_metadata().is_ok_and(|m| m.is_file())
        {
            let _ = Python::attach(|py| {
                py.import("os")?
                    .call_method1("chmod", (&path, 0o600))
                    .map(|_| ())
            });
            let _ = std::fs::remove_file(&path);
        }
    }
}

use system::{folder, remove, seen};

#[derive(Default)]
struct Copies {
    // Files that are as Haskap copied them (system::cut), by their inodes.
    made: HashSet<i128>,
    // Whether the disk was so full that a folder is in two parts (system::anew): nothing may be removed then.
    is_left: bool,
}
// What the record of such a file says.
const COPIED: &str = "copied";

// Returns: What is in folder ``at``, none when it cannot be read.
fn names(at: &Folder) -> impl Iterator<Item = OsString> {
    at.list().unwrap_or_default().into_iter().map(|(n, _)| n)
}

// Returns: Where a link in ``at`` that says ``to`` leads by its own text, below ``top``, which holds ``at``; None for one
//   that leads out of it, or says a whole path.
fn lands(at: &Folder, to: &Path, top: &Folder) -> Option<PathBuf> {
    if to.is_absolute() {
        return None;
    }
    #[cfg(unix)]
    let normal = |p: &Path| Some(disk::path_of(&disk::normal(&disk::bytes_of(p.as_os_str()))));
    #[cfg(not(unix))]
    let normal = |p: &Path| -> Option<PathBuf> {
        Python::attach(|py| {
            let path = py.import("os.path")?;
            path.call_method1("normpath", (p,))?.extract()
        })
        .ok()
    };
    let lands = normal(&at.path.join(to))?;
    let below = lands.strip_prefix(normal(&top.path)?).ok()?;
    Some(below.to_owned()).filter(|p| !p.as_os_str().is_empty())
}

// ------------------------------------------------------------------ its pinned files

// A pinned revision: its repository's folder in the Hub's cache, its own, and what its files' keys in the record begin with.
struct Revision {
    repo: OsString,
    name: OsString,
    key: Text,
}

impl Revision {
    fn new(kind: &str, repo: &str, revision: &str) -> Self {
        Revision {
            repo: format!("{kind}s--{}", repo.replace('/', "--")).into(),
            name: revision.into(),
            key: format!("{kind}:{repo}@{revision}/").into(),
        }
    }
}

// A file of a pinned revision: its key in the record, its place in the snapshot and that of the file itself, both below the
// folder that was looked through.
struct Kept {
    key: Text,
    snap: PathBuf,
    blob: PathBuf,
}

struct Prune<'a> {
    kept: Vec<Kept>,
    removed: u64,
    // The folder it looks through.
    files: &'a Folder,
}

impl Prune<'_> {
    fn gone(&mut self, at: &Folder, name: &OsStr) {
        remove(at, name);
        self.removed += 1;
    }

    // Goes through repository ``repo``, which ``revision`` is of.
    fn repo(&mut self, repo: &Folder, revision: &Revision) {
        for part in names(repo) {
            let own = part == SNAPSHOTS || part == BLOBS;
            if !own || folder(repo, &part).is_none() {
                self.gone(repo, &part);
            }
        }
        let blobs = folder(repo, BLOBS.as_ref());
        if let Some(snapshots) = folder(repo, SNAPSHOTS.as_ref()) {
            for name in names(&snapshots) {
                match folder(&snapshots, &name) {
                    Some(snapshot) if name == revision.name => {
                        let key = revision.key.clone();
                        self.snapshot(&snapshot, &key, blobs.as_ref(), 0);
                    }
                    _ => self.gone(&snapshots, &name),
                }
            }
        }
        if let Some(blobs) = blobs {
            let here = below(&blobs.path, self.files);
            let used: HashSet<PathBuf> = self.kept.iter().map(|k| k.blob.clone()).collect();
            for name in names(&blobs) {
                if !used.contains(&here.join(&name)) {
                    self.gone(&blobs, &name);
                }
            }
        }
    }

    // Keeps each file below folder ``at`` of a snapshot, ``key`` what their keys begin with: a link to one of ``blobs`` by
    // its own text, or a file with one name. All else is removed, a folder that holds none of those too (one thing, with
    // what was in it).
    fn snapshot(&mut self, at: &Folder, key: &Text, blobs: Option<&Folder>, depth: usize) {
        for name in names(at) {
            let Some(is) = seen(at, &name) else { continue };
            let own = joined(&[key, &text(&name)]);
            if is.kind == Kind::Folder && depth < DEEPEST {
                match folder(at, &name) {
                    Some(inner) => {
                        let (kept, removed) = (self.kept.len(), self.removed);
                        self.snapshot(&inner, &joined(&[&own, &"/"]), blobs, depth + 1);
                        if self.kept.len() == kept {
                            self.removed = removed;
                            self.gone(at, &name);
                        }
                    }
                    None => self.gone(at, &name),
                }
                continue;
            }
            let snap = below(&at.path, self.files).join(&name);
            let blob = match is.kind {
                Kind::Link => blobs.and_then(|blobs| blob_of(at, &name, blobs, self.files)),
                _ => is.is_own_file().then(|| snap.clone()),
            };
            match blob {
                Some(blob) => self.kept.push(Kept {
                    key: own,
                    snap,
                    blob,
                }),
                None => self.gone(at, &name),
            }
        }
    }
}

// Returns: ``path``, which was found below ``top``, as from there.
fn below(path: &Path, top: &Folder) -> PathBuf {
    path.strip_prefix(&top.path).unwrap_or(path).to_owned()
}

// Returns: The file directly in ``blobs`` that the link ``name`` in ``at`` leads to, below ``files``; None when it leads
//   to none with one name, or says it in other words than the Hub's client does ("../../blobs/<name>").
fn blob_of(at: &Folder, name: &OsStr, blobs: &Folder, files: &Folder) -> Option<PathBuf> {
    let said = at.link(name).ok()?;
    let to = lands(at, &said, blobs)?;
    let mut parts = to.components();
    let (Some(only), None) = (parts.next(), parts.next()) else {
        return None;
    };
    let only = only.as_os_str();
    let way = at.path.strip_prefix(blobs.path.parent()?).ok()?;
    let mut whole: PathBuf = way.components().map(|_| "..").collect();
    whole.push(BLOBS);
    whole.push(only);
    if said.as_os_str() != whole.as_os_str() {
        return None;
    }
    seen(blobs, only)
        .filter(Seen::is_own_file)
        .map(|_| below(&blobs.path, files).join(only))
}

// Removes from folder ``files`` everything that is not a file of ``revisions`` as the Hub keeps it:
//   models--<org>--<name>/snapshots/<revision>/ holding links to blobs/<name> of the same folder (or the files themselves).
//   Other repositories, other revisions, refs, locks, partial downloads, blobs no kept link leads to, links leading
//   anywhere else, and anything that is not a folder, a link or a regular file with one link go.
// Returns: (the files kept, how many things were removed).
fn prune(files: &Folder, revisions: &[Revision]) -> (Vec<Kept>, u64) {
    let mut all = Prune {
        kept: Vec::new(),
        removed: 0,
        files,
    };
    for name in names(files) {
        let pinned = revisions.iter().rev().find(|r| r.repo == name);
        match pinned.and_then(|r| Some((folder(files, &name)?, r))) {
            Some((repo, revision)) => all.repo(&repo, revision),
            None => {
                remove(files, &name);
                // (The Hub client's own, made anew on every download, are not counted as something the run left.)
                all.removed += u64::from(!HOUSEKEEPING.iter().any(|h| name == *h));
            }
        }
    }
    (all.kept, all.removed)
}

// Has all that stayed in ``at`` say nothing but what it holds (system::plain); what cannot be made so is removed.
// Returns: How many things were.
fn plain(at: &Folder, depth: usize, copies: &mut Copies) -> u64 {
    let mut removed = 0;
    system::clear(at);
    for name in names(at) {
        if depth < TO_REVISION + DEEPEST
            && let Some(inner) = folder(at, &name)
        {
            removed += plain(&inner, depth + 1, copies);
        }
        if copies.is_left {
            break;
        }
        if !system::plain(at, &name, copies) {
            remove(at, &name);
            removed += 1;
        }
    }
    removed
}

// ------------------------------------------------------------------ its other downloads

// Returns: Whether ``name`` is a repository's folder in the Hub's cache ("models--org--name", a dataset's or a Space's).
fn is_repo(name: &OsStr) -> bool {
    let Some(name) = name.to_str() else {
        return false;
    };
    let kinds = ["models--", "datasets--", "spaces--"];
    let rest = kinds.iter().find_map(|kind| name.strip_prefix(kind));
    // (Python's "$" lets one line end stand after it.)
    rest.map(|r| r.strip_suffix('\n').unwrap_or(r))
        .is_some_and(|r| {
            let fits = |b: &u8| b.is_ascii_alphanumeric() || b"._-".contains(b);
            !r.is_empty() && r.as_bytes().iter().all(fits)
        })
}

// Keeps in folder ``hub`` only the Hub's own layout: each repository's folder with its folders, its regular files with one
//   link (never a partial download) and links that lead, by their own text, to such a file in the same repository's folder;
//   the place of each pinned repository (``pinned``) an empty folder, over which its checked files are bound.
// Returns: How many things were removed. Errors: The system's when such a place cannot be made.
fn tidy(hub: &Folder, pinned: &[OsString]) -> Result<u64, (io::Error, PathBuf)> {
    let mut removed = 0;
    let mut gone = |at: &Folder, name: &OsStr| {
        remove(at, name);
        removed += 1;
    };
    for name in names(hub) {
        if HOUSEKEEPING.iter().any(|h| name == *h) {
            remove(hub, &name);
            continue;
        }
        let is_pinned = pinned.contains(&name);
        match folder(hub, &name) {
            Some(repo) if is_pinned => names(&repo).for_each(|inner| gone(&repo, &inner)),
            Some(repo) if is_repo(&name) => tidy_repo(&repo, &repo, 0, &mut gone),
            _ => gone(hub, &name),
        }
    }
    for name in pinned {
        if folder(hub, name).is_none() {
            system::make(hub, name).map_err(|e| (e, hub.path.join(name)))?;
        }
    }
    Ok(removed)
}

fn tidy_repo(at: &Folder, top: &Folder, depth: usize, gone: &mut impl FnMut(&Folder, &OsStr)) {
    for name in names(at) {
        let Some(is) = seen(at, &name) else { continue };
        if is.kind == Kind::Folder && depth < DEEPEST {
            match folder(at, &name) {
                Some(inner) => tidy_repo(&inner, top, depth + 1, gone),
                None => gone(at, &name),
            }
            continue;
        }
        let partial = disk::bytes_of(&name).ends_with(b".incomplete");
        let stays = match is.kind {
            Kind::Link => is_inside(at, &name, top),
            _ => is.is_own_file() && !partial,
        };
        if !stays {
            gone(at, &name);
        }
    }
}

// Returns: Whether the link ``name`` in ``at`` leads, by its own text, to a regular file with one link inside ``top``, each
//   folder on its way a folder and not a link.
fn is_inside(at: &Folder, name: &OsStr, top: &Folder) -> bool {
    let to = at.link(name).ok().and_then(|to| lands(at, &to, top));
    let Some(to) = to else { return false };
    let Some((way, last)) = to.parent().zip(to.file_name()) else {
        return false;
    };
    let mut held: Option<Folder> = None;
    for part in way.components() {
        match folder(held.as_ref().unwrap_or(top), part.as_os_str()) {
            Some(next) => held = Some(next),
            None => return false,
        }
    }
    seen(held.as_ref().unwrap_or(top), last).is_some_and(|is| is.is_own_file())
}

// ------------------------------------------------------------------ against the record

// How a person reads the record key ``key`` ("ratschlab/DeepSpotM/model.safetensors").
fn shown(key: &Text) -> Text {
    let key = key.as_ref();
    let after = |text: &[u8], mark: u8| text.iter().position(|b| *b == mark).map(|at| at + 1);
    let key = &key[after(key, b':').unwrap_or(0)..];
    let repo = key.iter().position(|b| *b == b'@').unwrap_or(key.len());
    let rest = key.get(repo + 1..).unwrap_or_default();
    let rel = &rest[after(rest, b'/').unwrap_or(rest.len())..];
    joined(&[&&key[..repo], &"/", &rel])
}

fn number(n: i128) -> Val {
    i64::try_from(n).map_or_else(|_| Val::Big(n.to_string().into()), Val::Int)
}

fn mark(now: &[i128; 4]) -> Val {
    Val::List(now.iter().map(|n| number(*n)).collect())
}

// A file as Python read it: its sha256, what told it then, and the keys it is the pinned revision's file for.
#[derive(FromPyObject)]
struct Read(Text, [i128; 4], HashSet<Text>);

type Files = HashMap<PathBuf, Option<Read>>;

fn said<'a>(record: &'a Dict, key: &Text) -> Option<&'a Dict> {
    record.get(key).and_then(Val::dict)
}

fn is_recorded(rec: &Dict, got: Option<&Read>) -> bool {
    got.is_some_and(|got| val::get(rec, "sha256").and_then(Val::text) == Some(got.0.as_ref()))
}

// What of a cache stayed when it was gone through.
struct Found {
    files: PathBuf,
    kept: Vec<Kept>,
    removed: u64,
    copies: Copies,
}

// What a run's start or end found, and the record after it.
#[derive(Default)]
struct Told {
    replaced: Vec<Text>,
    unrecorded: Vec<Text>,
    foreign: Vec<Text>,
    missing: Vec<Text>,
    changed: Vec<Text>,
    new: Vec<(Text, Text, i128)>,
    record: Dict,
}

impl Found {
    // Returns: Its files by their keys.
    fn sorted(&self) -> Vec<&Kept> {
        let mut all: Vec<&Kept> = self.kept.iter().collect();
        all.sort_by(|a, b| a.key.as_ref().cmp(b.key.as_ref()));
        all
    }

    fn open(&self) -> Option<Folder> {
        opened(&self.files).ok()
    }

    // Returns: Those that nobody changed since ``record`` says Haskap copied them.
    fn copied(top: &Folder, kept: &[Kept], record: &Dict) -> Copies {
        let as_it_was = |k: &Kept| {
            let rec = said(record, &k.key).filter(|rec| val::get(rec, COPIED).is_some())?;
            let now = Found::now(Some(top), &k.blob)?;
            val::same(val::get(rec, "stat")?, &mark(&now)).then_some(now[0])
        };
        Copies {
            made: kept.iter().filter_map(as_it_was).collect(),
            is_left: false,
        }
    }

    // Returns: What tells the file ``blob`` now.
    fn now(top: Option<&Folder>, blob: &Path) -> Option<[i128; 4]> {
        let (at, name) = top?.way(blob).ok()?;
        seen(&at, name).map(|is| is.now)
    }

    // Removes every file of a snapshot that leads to one of ``bad``, and those, and the folders of the snapshot that held
    // nothing else; ``each`` is told of each first.
    fn clear(&self, bad: &HashSet<&Path>, mut each: impl FnMut(&Text)) {
        let top = self.open();
        let gone = |path: &Path| {
            if let Some((at, name)) = top.as_ref().and_then(|top| top.way(path).ok()) {
                remove(&at, name);
            }
        };
        for k in self.kept.iter().filter(|k| bad.contains(&*k.blob)) {
            each(&k.key);
            gone(&k.snap);
            if k.blob != k.snap {
                gone(&k.blob);
            }
            let above = k.snap.ancestors().skip(1);
            for above in above.take_while(|p| p.components().count() > TO_REVISION) {
                let way = top.as_ref().and_then(|top| top.way(above).ok());
                let is_empty = |(at, name): &(Folder, &OsStr)| {
                    folder(at, name).is_some_and(|f| f.list().is_ok_and(|all| all.is_empty()))
                };
                let Some((at, name)) = way.filter(is_empty) else {
                    break;
                };
                remove(&at, name);
            }
        }
    }

    // Before a run: each file against its record ``record``, one that changed, that Haskap never recorded or that is not
    // its pinned revision's deleted, so that the run downloads it again.
    fn begin(&self, mut record: Dict, files: &Files) -> Told {
        let mut told = Told::default();
        let here: HashSet<&Text> = self.kept.iter().map(|k| &k.key).collect();
        let missing = record.keys().filter(|k| !here.contains(k)).map(shown);
        told.missing = missing.collect();
        let mut bad = HashSet::new();
        for k in self.sorted() {
            let got = files.get(&k.blob).and_then(Option::as_ref);
            let rec = record.get_mut(&k.key).and_then(|rec| match rec {
                Val::Dict(rec) => Some(rec),
                _ => None,
            });
            let to = match (rec, got) {
                (Some(rec), Some(got)) if is_recorded(rec, Some(got)) => {
                    if got.2.contains(&k.key) {
                        rec.insert("stat".into(), mark(&got.1));
                        rec.shift_remove(&Text::from(COPIED));
                        if self.copies.made.contains(&got.1[0]) {
                            rec.insert(COPIED.into(), Val::Bool(true));
                        }
                        continue;
                    }
                    // (An earlier version recorded whatever the first run had left.)
                    &mut told.foreign
                }
                (Some(_), _) => &mut told.replaced,
                (None, _) => &mut told.unrecorded,
            };
            to.push(shown(&k.key));
            bad.insert(&*k.blob);
        }
        self.clear(&bad, |key| {
            // (One that matched its record went with the file it shares: it is missing now.)
            let name = shown(key);
            let is_said = told.replaced.contains(&name) || told.foreign.contains(&name);
            if record.shift_remove(key).is_some() && !is_said {
                told.missing.push(name);
            }
        });
        record.retain(|k, _| here.contains(k));
        told.missing.sort_by(|a, b| a.as_ref().cmp(b.as_ref()));
        told.record = record;
        told
    }

    // After a run: a file that changed meanwhile or is not its revision's deleted, each new one recorded (``at``).
    fn finish(&self, mut record: Dict, files: &Files, at: f64) -> Told {
        let mut told = Told::default();
        let here: HashSet<&Text> = self.kept.iter().map(|k| &k.key).collect();
        record.retain(|k, _| here.contains(k));
        let top = self.open();
        let mut bad = HashSet::new();
        for k in self.sorted() {
            let Some(now) = Found::now(top.as_ref(), &k.blob) else {
                bad.insert(&*k.blob);
                continue;
            };
            let got = files.get(&k.blob).and_then(Option::as_ref);
            if let Some(Val::Dict(rec)) = record.get_mut(&k.key) {
                if val::get(rec, "stat").is_some_and(|s| val::same(s, &mark(&now))) {
                    continue;
                }
                if let Some(got) = got.filter(|got| is_recorded(rec, Some(got))) {
                    rec.insert("stat".into(), mark(&got.1));
                    rec.shift_remove(&Text::from(COPIED));
                    continue;
                }
                told.changed.push(shown(&k.key));
            } else if let Some(got) = got {
                if got.2.contains(&k.key) {
                    let mut rec = Dict::new();
                    rec.insert("sha256".into(), Val::Str(got.0.clone()));
                    rec.insert("size".into(), number(got.1[1]));
                    rec.insert("recorded_at".into(), Val::Float(at));
                    rec.insert("stat".into(), mark(&got.1));
                    record.insert(k.key.clone(), Val::Dict(rec));
                    told.new.push((shown(&k.key), got.0.clone(), got.1[1]));
                    continue;
                }
                told.foreign.push(shown(&k.key));
            } else {
                told.changed.push(shown(&k.key));
            }
            bad.insert(&*k.blob);
        }
        self.clear(&bad, |key| {
            let name = shown(key);
            told.new.retain(|n| n.0 != name);
            if record.shift_remove(key).is_some() && !told.changed.contains(&name) {
                told.changed.push(name);
            }
        });
        told.record = record;
        told
    }
}

// Returns: Folder ``path`` itself, its permissions given back. Errors: The system's; for a link, too.
fn opened(path: &Path) -> io::Result<Folder> {
    let (above, name) = (path.parent(), path.file_name());
    let (Some(above), Some(name)) = (above, name) else {
        return Err(io::ErrorKind::InvalidInput.into());
    };
    let above = Folder::open(above)?;
    folder(&above, name).ok_or_else(|| io::ErrorKind::NotADirectory.into())
}

#[pymodule(submodule, name = "entry_cache")]
pub mod part {
    use super::*;

    #[pymodule_export]
    use super::Cache;

    // Removes ``path`` (a link or file alone; a folder with everything in it, made writable first where a run took its
    // permissions away), as far as it can be. Links are removed, never followed; so is a junction.
    #[pyfunction]
    fn remove(py: Python<'_>, path: PathBuf) {
        py.detach(|| {
            if let (Some(above), Some(name)) = (path.parent(), path.file_name())
                && let Ok(above) = Folder::open(above)
            {
                super::remove(&above, name);
            }
        });
    }

    // Returns: tidy's for folder ``hub`` and the pinned repositories' folder names ``pinned``. Errors: OSError.
    #[pyfunction]
    fn tidy(py: Python<'_>, hub: PathBuf, pinned: Vec<OsString>) -> PyResult<u64> {
        py.detach(|| {
            let folder = opened(&hub).map_err(|e| (e, hub));
            folder.and_then(|hub| super::tidy(&hub, &pinned))
        })
        .map_err(|(e, path)| python(&e, &path))
    }

    // Returns: The record in file ``path``: {key: {"sha256", "size", "recorded_at", "stat"}}; an empty one when there is
    //   none or it cannot be read.
    #[pyfunction]
    fn record(py: Python<'_>, path: PathBuf) -> PyResult<Bound<'_, PyDict>> {
        let held = files::json(&path).ok().flatten();
        let all = held.as_ref().and_then(|d| d.get("files"));
        let mut out = all.and_then(Val::dict).cloned().unwrap_or_default();
        out.retain(|_, v| matches!(v, Val::Dict(_)));
        val::as_dict(py, &out)
    }
}

// An entry's folder of checked files as it is once all that is not of its pinned revisions is removed.
#[pyclass(frozen)]
pub struct Cache(Found);

#[pymethods]
impl Cache {
    // That of folder ``files`` and ``revisions`` [(kind, repository, revision)]; ``given``: the record of it, when it is to be
    //   given to a run, which finds nothing there but what the files hold. Errors: OSError, one too where the disk is so
    //   full that it cannot be put in order now: nothing of it is lost then, and the next one does that.
    #[new]
    #[pyo3(signature = (files, revisions, given=None))]
    fn new(
        py: Python<'_>,
        files: PathBuf,
        revisions: Vec<(String, String, String)>,
        given: Option<Val>,
    ) -> PyResult<Self> {
        let all: Vec<_> = revisions
            .iter()
            .map(|(k, r, v)| Revision::new(k, r, v))
            .collect();
        let given = given.as_ref().and_then(Val::dict);
        let found = py.detach(|| {
            let (above, name) = (files.parent(), files.file_name());
            let above = above.and_then(|above| Folder::open(above).ok());
            if let Some(above) = &above {
                system::whole(above, 0, name)?;
            }
            let top = opened(&files)?;
            system::whole(&top, 0, None)?;
            let (kept, mut removed) = prune(&top, &all);
            let mut copies = Copies::default();
            if let Some(record) = given {
                copies = Found::copied(&top, &kept, record);
                removed += plain(&top, 0, &mut copies);
                if let (Some(above), Some(name), false) = (&above, name, copies.is_left) {
                    system::plain(above, name, &mut copies);
                }
                if copies.is_left {
                    return Err(system::full());
                }
            }
            Ok((kept, removed, copies))
        });
        let (kept, removed, copies) = found.map_err(|e| python(&e, &files))?;
        Ok(Cache(Found {
            files,
            kept,
            removed,
            copies,
        }))
    }

    // How many things were removed.
    #[getter]
    fn removed(&self) -> u64 {
        self.0.removed
    }

    // Returns: [(the file below its folder, its keys)] of all there are, in the order of their keys; with ``record``,
    //   without those that are as that says.
    #[pyo3(signature = (record=None))]
    fn files(&self, record: Option<Val>) -> Vec<(PathBuf, Vec<Text>)> {
        let record = record.as_ref().and_then(Val::dict);
        let top = self.0.open();
        let as_said = |k: &Kept| {
            let rec = record.and_then(|all| said(all, &k.key))?;
            let now = mark(&Found::now(top.as_ref(), &k.blob)?);
            Some(val::same(val::get(rec, "stat")?, &now))
        };
        let mut out: indexmap::IndexMap<PathBuf, Vec<Text>> = Default::default();
        for k in self.0.sorted() {
            if as_said(k) != Some(true) {
                out.entry(k.blob.clone()).or_default().push(k.key.clone());
            }
        }
        out.into_iter().collect()
    }

    // Holds them against ``record`` before a run: what was ``read`` of them ({file: (its sha256, [its inode, size,
    //   modification and change times], the keys it is the pinned revision's file for), None for one that cannot be}).
    // Returns: ({"checked", "unchanged", "replaced", "unrecorded", "foreign", "missing", "removed"}, the record now).
    fn begin<'py>(
        &self,
        py: Python<'py>,
        record: Val,
        read: Files,
    ) -> PyResult<(Bound<'py, PyDict>, Bound<'py, PyDict>)> {
        let pinned: Dict = record.dict().cloned().unwrap_or_default();
        let told = py.detach(|| self.0.begin(pinned, &read));
        let out = dict!(py, {
            "checked" => self.0.kept.len(), "unchanged" => told.record.len(), "replaced" => told.replaced,
            "unrecorded" => told.unrecorded, "foreign" => told.foreign, "missing" => told.missing,
            "removed" => self.0.removed,
        });
        Ok((out, val::as_dict(py, &told.record)?))
    }

    // The same after a run, at ``at`` (time.time()).
    // Returns: ({"recorded": [{"file", "sha256", "size"}], "changed", "foreign", "removed", "files"}, the record now).
    fn finish<'py>(
        &self,
        py: Python<'py>,
        record: Val,
        read: Files,
        at: f64,
    ) -> PyResult<(Bound<'py, PyDict>, Bound<'py, PyDict>)> {
        let held: Dict = record.dict().cloned().unwrap_or_default();
        let told = py.detach(|| self.0.finish(held, &read, at));
        let new = told.new.iter().map(|(file, sha, size)| {
            Ok(dict!(py, {"file" => file, "sha256" => sha, "size" => size}))
        });
        let out = dict!(py, {
            "recorded" => new.collect::<PyResult<Vec<_>>>()?, "changed" => told.changed, "foreign" => told.foreign,
            "removed" => self.0.removed, "files" => told.record.len(),
        });
        Ok((out, val::as_dict(py, &told.record)?))
    }
}
