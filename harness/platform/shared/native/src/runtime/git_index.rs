// harness/platform/shared/native/src/runtime/git_index.rs
// Purpose: Makes git's index in a new copy of a working copy hold for the copy too. The index knows each file by what the
//   system says of it (its times, its number on the disk), and all of that is new in a copy: git would read every file
//   again at every status there, half a second in a project of a few thousand files.
// Used by: runtime/plain_copy.rs (copy_tree).
//
// Only what git itself would take for unchanged in the copied folder, without reading it, is written for its copy; all
// else stays as it is, and git reads those files. The index is the agents' own, so whatever it holds can come to
// nothing worse than an entry left alone.
//
// Git tells times by the second: a file changed in the second it was copied, as long as it was and with its old time
// put back, would look unchanged. So the copy is held back until that second is over. That is worth it only with many
// files; the index of a small project is left as it is, and read again in no time (as git_ops.settle_index has it).

use std::fs::{FileTimes, Metadata, OpenOptions, symlink_metadata};
use std::io::{Read, Write};
use std::os::unix::ffi::OsStrExt;
use std::os::unix::fs::{MetadataExt, OpenOptionsExt};
use std::path::{Component, Path};
use std::time::{Duration, SystemTime, UNIX_EPOCH};

// The smallest index read, about 2,000 files (git_ops._MANY), and the largest (a million files take about 100 MB).
const LEAST: u64 = 200_000;
const MOST: u64 = 256 << 20;
// How long after the second of the last file no other gets a time in it: what the system stamps a file with can lag
//   behind the clock.
const LAG: Duration = Duration::from_millis(50);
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

// Returns: Whether the file at ``path`` is in ``from`` as the index says (``held``), written before the second ``made``
//   it was, and what the index holds of its copy in ``to``, with the second that was made in.
fn followed(
    from: &Path,
    to: &Path,
    path: &[u8],
    held: &[u32; 10],
    made: i64,
) -> Option<([u32; 10], i64)> {
    let path = Path::new(std::ffi::OsStr::from_bytes(path));
    if !path.components().all(|c| matches!(c, Component::Normal(_))) {
        return None;
    }
    let was = symlink_metadata(from.join(path)).ok()?;
    let mut now = stat_of(&was);
    now[DEVICE] = held[DEVICE];
    now[MODE] = held[MODE];
    // (A file as new as the index may have changed after it was written: git reads such a one.)
    if now != *held || was.mtime() >= made {
        return None;
    }
    let copy = symlink_metadata(to.join(path)).ok()?;
    let same = copy.file_type() == was.file_type()
        && copy.size() == was.size()
        && (copy.mtime(), copy.mtime_nsec()) == (was.mtime(), was.mtime_nsec());
    same.then(|| {
        let mut its = stat_of(&copy);
        its[MODE] = held[MODE];
        (its, copy.ctime())
    })
}

// Has the entries of index ``data``, written in the second ``made``, hold for ``to``, a copy of ``from``.
// Returns: The second the newest of the copies it now holds for was made in. (None: it holds for none, or is no index
//   this reads; what was changed until then is nothing to keep.)
fn follow_in(data: &mut [u8], from: &Path, to: &Path, made: i64) -> Option<i64> {
    let end = data.len().checked_sub(SUM)?;
    let (version, count) = (number(data, 4)?, number(data, 8)?);
    let unsummed = data[end..].iter().all(|b| *b == 0);
    if !data.starts_with(b"DIRC")
        || !(2..=4).contains(&version)
        || !(unsummed || sha1_smol::Sha1::from(&data[..end]).digest().bytes() == data[end..])
    {
        return None;
    }
    let (mut at, mut path, mut newest) = (12, Vec::new(), None);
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
        if let Some((new, second)) = followed(from, to, &path, &held, made) {
            for (i, new) in new.iter().enumerate() {
                data[at + 4 * i..at + 4 * i + 4].copy_from_slice(&new.to_be_bytes());
            }
            newest = newest.max(Some(second));
        }
        // (Up to version 3 an entry ends with one to eight zeros, at a multiple of eight.)
        at = match version {
            4 => name + n + 1,
            _ => at + ((name + n - at) / 8 + 1) * 8,
        };
    }
    if newest.is_some() && !unsummed {
        let sum = sha1_smol::Sha1::from(&data[..end]).digest().bytes();
        data[end..].copy_from_slice(&sum);
    }
    newest
}

// Waits until the ``second`` is over, which is this one or one before it.
// Returns: Whether it is. (A file from a later time than now, on a clock that was put back: no wait for that.)
fn over(second: i64) -> bool {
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

// Has the index of ``to``, a copy of the working copy ``from`` that nothing has run in yet, hold for the files there, with
//   the time it had; for that it waits up to a second. Does nothing where there is none, or a small one, or none this
//   reads, or it cannot be written.
pub fn follow(from: &Path, to: &Path) {
    let folder = to.join(".git");
    let place = folder.join("index");
    let plain = |path: &Path| symlink_metadata(path).ok();
    if !plain(&folder).is_some_and(|m| m.is_dir()) {
        return;
    }
    let Some(about) = plain(&place)
        .filter(|m| m.is_file() && m.nlink() == 1 && (LEAST..=MOST).contains(&m.size()))
    else {
        return;
    };
    let read = || -> std::io::Result<Vec<u8>> {
        let mut data = Vec::with_capacity(about.size() as usize + 1);
        let mut how = OpenOptions::new();
        let mut file = how.read(true).custom_flags(libc::O_NOFOLLOW).open(&place)?;
        file.read_to_end(&mut data)?;
        Ok(data)
    };
    let Ok(mut data) = read() else {
        return;
    };
    if !follow_in(&mut data, from, to, about.mtime()).is_some_and(over) {
        return;
    }
    // (Put in its place whole or not at all.)
    let new = folder.join("index.haskap-new");
    let write = || -> std::io::Result<()> {
        let mut how = OpenOptions::new();
        let mut file = how
            .write(true)
            .create_new(true)
            .mode(about.mode() & 0o777)
            .open(&new)?;
        file.write_all(&data)?;
        file.set_times(FileTimes::new().set_modified(about.modified()?))?;
        std::fs::rename(&new, &place)
    };
    if write().is_err() {
        let _ = std::fs::remove_file(&new);
    }
}

#[cfg(test)]
mod tests {
    use super::*;

    #[test]
    fn no_index_is_left_alone_and_never_read_past_its_end() {
        let here = Path::new("/no-such-folder");
        for data in [
            &b""[..],
            b"DIRC",
            &[0; 40],
            b"DIRC\0\0\0\x02\xff\xff\xff\xff",
        ] {
            assert_eq!(follow_in(&mut data.to_vec(), here, here, 9), None);
        }
        // (Its sum left out, as git can, and more entries said than there are, of every version.)
        for version in 2..=4 {
            for fill in [0, 1, 0x80, 0xff] {
                let mut data = [b"DIRC\0\0\0", &[version][..], b"\0\0\x01\0"].concat();
                data.extend([fill; 300]);
                data.extend([0; SUM]);
                follow_in(&mut data, here, here, 9);
            }
        }
    }

    #[test]
    fn a_wait_is_for_this_second_only() {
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
