// harness/platform/shared/native/src/runtime/git_index.rs
// Purpose: Git's index of a working copy, written so that git reads the files it must and no others. The index knows each
//   file by what the system says of it (its times, its number on the disk). In a new copy of a working copy all of that is
//   new, and git would read every file again at every status there (settle); and git compares times by the second alone,
//   so a change made in the second it last looked, as long as it was and with its old time put back, passes it by (distrust).
// Used by: harness/runtime/plain_copy.py (settle_indexes), harness/host/own_view.py (its own index).
//
// settle: only what git itself would take for unchanged in the copied folder, without reading it, and what has not changed
// since the copying began, is written for its copy; all else stays as it is, and git reads those files. The index is the
// agents' own, so whatever it holds can come to nothing worse than an entry left alone. The copies are held back until
// the second they were made in is over: one wait for all of them. That is worth it only with many files; the index of a
// small project is left as it is, and read again in no time (as git_ops.settle_index has it). It is done on Linux
// alone, on the file systems whose times are this computer's own clock's: a network disk has another, FAT knows no such
// time, and on Windows git takes the time a file was made for it.

use std::fs::{FileTimes, Metadata, OpenOptions, symlink_metadata};
use std::io::{Read, Write};
use std::os::unix::ffi::OsStrExt;
use std::os::unix::fs::{MetadataExt, OpenOptionsExt};
use std::path::{Component, Path, PathBuf};

use pyo3::prelude::*;

// The smallest index settled, about 2,000 files (git_ops._MANY), and the largest read (a million files take about 100 MB).
#[cfg(target_os = "linux")]
const LEAST: u64 = 200_000;
const MOST: u64 = 256 << 20;
// An entry: what the system said of its file (ten numbers), the SHA-1 of its content, its flags; then its path.
const STAT: usize = 40;
const SUM: usize = 20;
const FIXED: usize = STAT + SUM + 2;
// The flag of an entry that has two bytes of flags more.
const EXTENDED: u8 = 0x40;

// Returns: The four bytes of ``data`` at ``at`` as the number they are.
fn number(data: &[u8], at: usize) -> Option<u32> {
    Some(u32::from_be_bytes(data.get(at..at + 4)?.try_into().ok()?))
}

// Returns: What an index holds of a file that ``about`` tells of, the kind of file it is left out (0): each number as
//   git cuts it to 32 bits.
fn stat_of(about: &Metadata) -> [u32; 10] {
    [
        about.ctime() as u32,
        about.ctime_nsec() as u32,
        about.mtime() as u32,
        about.mtime_nsec() as u32,
        about.dev() as u32,
        about.ino() as u32,
        0,
        about.uid(),
        about.gid(),
        about.size() as u32,
    ]
}

// The places of the device and the kind of file in it. (Git does not compare the one, and does so itself with the other.)
const DEVICE: usize = 4;
const MODE: usize = 6;

// Returns: How many bytes the entry before gives less to the next one's path (version 4), and how many bytes said so.
fn shared(data: &[u8]) -> Option<(usize, usize)> {
    let mut at = 0;
    let mut value = (*data.first()? & 0x7f) as usize;
    while data[at] & 0x80 != 0 {
        at += 1;
        let next = *data.get(at)?;
        value = value.checked_add(1)?.checked_mul(128)? + (next & 0x7f) as usize;
    }
    Some((value, at + 1))
}

// Returns: ``path`` of an index as a path in a folder; None for one that could lead out of it.
fn inside(path: &[u8]) -> Option<&Path> {
    let path = Path::new(std::ffi::OsStr::from_bytes(path));
    let plain = path.components().all(|c| matches!(c, Component::Normal(_)));
    plain.then_some(path)
}

// Returns: What an index holds of the file ``about`` tells of, were it to say so of ``held``: what git does not compare,
//   or compares by itself, as it is there.
fn beside(about: &Metadata, held: &[u32; 10]) -> [u32; 10] {
    let mut now = stat_of(about);
    now[DEVICE] = held[DEVICE];
    now[MODE] = held[MODE];
    now
}

// Goes over the entries of index ``data`` and writes what ``new`` gives for one (its path, what is held of its file).
// Returns: Whether any was written. (None: it is no index this reads; what was written until then is nothing to keep.)
fn rewrite(
    data: &mut [u8],
    mut new: impl FnMut(&Path, &[u32; 10]) -> Option<[u32; 10]>,
) -> Option<bool> {
    let end = data.len().checked_sub(SUM)?;
    let (version, count) = (number(data, 4)?, number(data, 8)?);
    let unsummed = data[end..].iter().all(|b| *b == 0);
    if !data.starts_with(b"DIRC")
        || !(2..=4).contains(&version)
        || !(unsummed || sha1_smol::Sha1::from(&data[..end]).digest().bytes() == data[end..])
    {
        return None;
    }
    let (mut at, mut path, mut any) = (12, Vec::new(), false);
    for _ in 0..count {
        let long = *data.get(at + STAT + SUM)? & EXTENDED != 0;
        let mut name = at + FIXED + if long { 2 } else { 0 };
        if version == 4 {
            let (less, said) = shared(data.get(name..end)?)?;
            path.truncate(path.len().checked_sub(less)?);
            name += said;
        } else {
            path.clear();
        }
        let its = data.get(name..end)?;
        let n = memchr::memchr(0, its)?;
        path.extend_from_slice(&its[..n]);
        let mut held = [0; 10];
        for (i, held) in held.iter_mut().enumerate() {
            *held = number(data, at + 4 * i)?;
        }
        if let Some(new) = inside(&path).and_then(|path| new(path, &held)) {
            for (i, new) in new.iter().enumerate() {
                data[at + 4 * i..at + 4 * i + 4].copy_from_slice(&new.to_be_bytes());
            }
            any = true;
        }
        // (Up to version 3 an entry ends with one to eight zeros, at a multiple of eight.)
        at = match version {
            4 => name + n + 1,
            _ => at + ((name + n - at) / 8 + 1) * 8,
        };
    }
    if any && !unsummed {
        let sum = sha1_smol::Sha1::from(&data[..end]).digest().bytes();
        data[end..].copy_from_slice(&sum);
    }
    Some(any)
}

// Returns: What the system says of the index at ``place``, and what it holds; None where there is none of at least
//   ``least`` bytes that this may read (a link, one more name of another file).
fn read(place: &Path, least: u64) -> Option<(Metadata, Vec<u8>)> {
    let about = symlink_metadata(place).ok()?;
    if !about.is_file() || about.nlink() != 1 || !(least..=MOST).contains(&about.size()) {
        return None;
    }
    let mut data = Vec::with_capacity(about.size() as usize + 1);
    let mut how = OpenOptions::new();
    let how = how.read(true).custom_flags(libc::O_NOFOLLOW);
    let mut file = how.open(place).ok()?;
    file.read_to_end(&mut data).ok()?;
    Some((about, data))
}

// Puts index ``data`` in the place of the one at ``place`` that ``about`` tells of, with its mode and its time, whole or
//   not at all.
// Returns: Whether it is there.
fn put(place: &Path, about: &Metadata, data: &[u8]) -> bool {
    let new = place.with_file_name("index.haskap-new");
    let write = || -> std::io::Result<()> {
        let mut how = OpenOptions::new();
        let mut file = how
            .write(true)
            .create_new(true)
            .mode(about.mode() & 0o777)
            .open(&new)?;
        file.write_all(data)?;
        file.set_times(FileTimes::new().set_modified(about.modified()?))?;
        std::fs::rename(&new, place)
    };
    let done = write().is_ok();
    if !done {
        let _ = std::fs::remove_file(&new);
    }
    done
}

// Returns: Whether the times of files in ``folder`` are this computer's own clock's (known on Linux alone).
pub fn by_its_clock(folder: &Path) -> bool {
    #[cfg(target_os = "linux")]
    return linux::by_its_clock(folder);
    #[cfg(not(target_os = "linux"))]
    return folder.as_os_str().is_empty();
}

#[cfg(target_os = "linux")]
mod linux {
    use super::*;
    use std::time::{Duration, SystemTime, UNIX_EPOCH};

    // How long after a second no file gets a time in it: what the system stamps a file with can lag behind the clock.
    const LAG: Duration = Duration::from_millis(50);
    // The file systems whose times are this computer's own: ext2 to ext4, Btrfs, XFS, F2FS, tmpfs, ZFS, bcachefs, and
    //   overlayfs, which is on one of them (linux/magic.h).
    const OWN_CLOCK: [u32; 8] = [
        0xef53,
        0x9123_683e,
        0x5846_5342,
        0xf2f5_2010,
        0x0102_1994,
        0x2fc1_2fc1,
        0xca45_1a4e,
        0x794c_7630,
    ];

    pub fn by_its_clock(folder: &Path) -> bool {
        rustix::fs::statfs(folder).is_ok_and(|on| OWN_CLOCK.contains(&(on.f_type as u32)))
    }

    // Has the entries of index ``data``, written in the second ``made``, hold for ``to``, a copy of ``from`` whose making
    //   began in the second ``began``.
    // Returns: The second the newest of the copies it now holds for was made in. (None: it holds for none, or is no
    //   index this reads.)
    pub fn follow(data: &mut [u8], from: &Path, to: &Path, made: i64, began: i64) -> Option<i64> {
        let mut newest = None;
        rewrite(data, |path, held| {
            let was = symlink_metadata(from.join(path)).ok()?;
            // (A file as new as the index may have changed after it was written: git reads such a one. One changed since
            // the copying began may have been copied before that.)
            if beside(&was, held) != *held || was.mtime() >= made || was.ctime() >= began {
                return None;
            }
            let copy = symlink_metadata(to.join(path)).ok()?;
            let same = copy.file_type() == was.file_type()
                && copy.size() == was.size()
                && (copy.mtime(), copy.mtime_nsec()) == (was.mtime(), was.mtime_nsec());
            same.then(|| {
                newest = newest.max(Some(copy.ctime()));
                let mut its = stat_of(&copy);
                its[MODE] = held[MODE];
                its
            })
        })?;
        newest
    }

    // Waits until the ``second`` is over, which is this one or one before it.
    // Returns: Whether it is. (A file from a later time than now, on a clock that was put back: no wait for that.)
    pub fn over(second: i64) -> bool {
        let end = u64::try_from(second + 1).map(|s| UNIX_EPOCH + Duration::from_secs(s) + LAG);
        let left = end.map(|end| end.duration_since(SystemTime::now()).unwrap_or_default());
        match left {
            Ok(left) if left <= Duration::from_secs(1) + LAG => {
                std::thread::sleep(left);
                true
            }
            _ => false,
        }
    }

    // As the module's settle, of (a working copy, its copy, when the copying began, in seconds since 1970).
    pub fn settle(copies: &[(PathBuf, PathBuf, f64)]) {
        let mut ready = Vec::new();
        for (from, to, began) in copies {
            let folder = to.join(".git");
            let place = folder.join("index");
            let plain = symlink_metadata(&folder).is_ok_and(|m| m.is_dir());
            if !plain || !by_its_clock(from) || !by_its_clock(to) {
                continue;
            }
            let Some((about, mut data)) = read(&place, LEAST) else {
                continue;
            };
            let began = (began - LAG.as_secs_f64()).floor() as i64;
            if let Some(second) = follow(&mut data, from, to, about.mtime(), began) {
                ready.push((place, about, data, second));
            }
        }
        if ready.iter().map(|r| r.3).max().is_some_and(over) {
            for (place, about, data, _) in &ready {
                put(place, about, data);
            }
        }
    }
}

// Has git read every file of working copy ``work`` again that index ``place`` does not hold exactly as it is, by the
//   nanosecond, or that changed at ``since`` (in nanoseconds since 1970) or later.
// Returns: Whether the index can be used so; false for one this cannot read or write.
fn distrust(place: &Path, work: &Path, since: i64) -> bool {
    let Some((about, mut data)) = read(place, 0) else {
        return false;
    };
    let any = rewrite(&mut data, |path, held| {
        let now = symlink_metadata(work.join(path)).ok()?;
        let changed = now
            .ctime()
            .checked_mul(1_000_000_000)
            .and_then(|s| s.checked_add(now.ctime_nsec()));
        let as_it_was = beside(&now, held) == *held && changed.is_some_and(|at| at < since);
        // (No file has these: git compares its content.)
        (!as_it_was && held[..4] != [0; 4]).then(|| {
            let mut none = [0; 10];
            none[MODE] = held[MODE];
            none
        })
    });
    any.is_some_and(|any| !any || put(place, &about, &data))
}

// Returns: The paths index ``place`` holds as another project's folder (a submodule); none where it cannot be read.
fn inner(place: &Path) -> Vec<PathBuf> {
    let mut out = Vec::new();
    if let Some((_, mut data)) = read(place, 0) {
        rewrite(&mut data, |path, held| {
            if held[MODE] & 0o170_000 == 0o160_000 {
                out.push(path.to_path_buf());
            }
            None
        });
    }
    out
}

#[pymodule(name = "git_index")]
pub mod part {
    use super::*;

    // Has the index of each new copy of a working copy that nothing has run in yet hold for the files there, with the time
    //   it had; for that it waits up to a second, once. ``copies``: (the working copy, its copy, when the copying began,
    //   in seconds since 1970). Leaves alone a small index, none this reads, and one that cannot be written.
    #[pyfunction]
    fn settle(py: Python<'_>, copies: Vec<(PathBuf, PathBuf, f64)>) {
        #[cfg(target_os = "linux")]
        py.detach(|| linux::settle(&copies));
        #[cfg(not(target_os = "linux"))]
        let _ = (py, copies);
    }

    #[pyfunction]
    fn distrust(py: Python<'_>, index: PathBuf, work: PathBuf, since: i64) -> bool {
        py.detach(|| super::distrust(&index, &work, since))
    }

    #[pyfunction]
    fn inner(py: Python<'_>, index: PathBuf) -> Vec<PathBuf> {
        py.detach(|| super::inner(&index))
    }
}

#[cfg(test)]
mod tests {
    use super::*;

    #[test]
    fn no_index_is_left_alone_and_never_read_past_its_end() {
        for data in [
            &b""[..],
            b"DIRC",
            &[0; 40],
            b"DIRC\0\0\0\x02\xff\xff\xff\xff",
        ] {
            assert_eq!(rewrite(&mut data.to_vec(), |_, _| Some([0; 10])), None);
        }
        // (Its sum left out, as git can, and more entries said than there are, of every version.)
        for version in 2..=4 {
            for fill in [0, 1, 0x80, 0xff] {
                let mut data = [b"DIRC\0\0\0", &[version][..], b"\0\0\x01\0"].concat();
                data.extend([fill; 300]);
                data.extend([0; SUM]);
                rewrite(&mut data, |_, _| Some([0; 10]));
            }
        }
    }

    #[cfg(target_os = "linux")]
    #[test]
    fn a_wait_is_for_this_second_only() {
        use linux::over;
        use std::time::{Duration, SystemTime, UNIX_EPOCH};
        let now = SystemTime::now().duration_since(UNIX_EPOCH).unwrap();
        let now = now.as_secs() as i64;
        assert!(over(now) && SystemTime::now() >= UNIX_EPOCH + Duration::from_secs(now as u64 + 1));
        assert!(over(now - 100) && !over(now + 100) && !over(i64::from(u32::MAX) * 2));
    }

    #[test]
    fn how_much_of_the_path_before_is_shared() {
        assert_eq!(shared(&[5]), Some((5, 1)));
        assert_eq!(shared(&[0x80, 0]), Some((128, 2)));
        assert_eq!(shared(&[0x80]), None);
        assert_eq!(shared(&[0xff; 40]), None);
    }
}
