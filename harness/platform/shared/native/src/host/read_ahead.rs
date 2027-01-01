// harness/platform/shared/native/src/host/read_ahead.rs
// Purpose: Asks the system for all files a program is about to load at once, before it loads them one after another: a
//   hard disk then fetches them in the order they lie on it, rather than going back and forth for each. What to ask for
//   is what the last load used, kept in a list in Haskap's own folder.
// Used by: harness/platform/shared/native/src/lib.rs (harness/host/read_ahead.py).
//
// The list only ever makes things faster: one that is missing, damaged or not this account's own is as if there was none,
// and a file of it that is gone, changed or not below one of the folders given is passed over. Nothing of a file is
// handed on: the system reads it into the memory it keeps files in, as it does when the program opens it.

use std::path::PathBuf;

use pyo3::prelude::*;

// One file of the list: its path, its size, and the parts of it that were used (start, length); none: all of it.
#[cfg(target_os = "linux")]
type Row = (PathBuf, u64, Vec<(u64, u64)>);

#[cfg(target_os = "linux")]
mod linux {
    use std::collections::BTreeMap;
    use std::fs::{File, OpenOptions, metadata, read_to_string, symlink_metadata};
    use std::io::{Read, Write};
    use std::num::NonZeroU64;
    use std::os::unix::fs::{FileExt, MetadataExt, OpenOptionsExt};
    use std::path::{Component, Path, PathBuf};
    use std::sync::Mutex;
    use std::sync::atomic::{AtomicUsize, Ordering};

    use rustix::fs::{Advice, fadvise};

    use super::Row;

    // The largest list read, in bytes. (One is about 200 KB.)
    const MOST: u64 = 4 << 20;
    // How many files are looked up at the same time: the more a hard disk is asked for, the better it can order it.
    const AT_ONCE: usize = 32;
    // The most the system takes of one request to read ahead may be this little; what is over it is left out unsaid.
    const PIECE: u64 = 128 << 10;
    // Parts of a file nearer to each other than this are one: a disk is faster passing over it than asked twice.
    const NEAR: u64 = 64 << 10;

    // Returns: Whether ``path`` lies below one of ``roots`` as it is written.
    fn below(roots: &[PathBuf], path: &Path) -> bool {
        let plain = |c| matches!(c, Component::RootDir | Component::Normal(_));
        path.components().all(plain) && roots.iter().any(|root| path.starts_with(root))
    }

    // Returns: The list at ``place``; none when there is no whole one of this account's own.
    fn read(place: &Path) -> Option<Vec<Row>> {
        let file = crate::files::open(place).ok()?;
        let about = file.metadata().ok()?;
        let own = about.uid() == rustix::process::geteuid().as_raw() && about.mode() & 0o022 == 0;
        if !about.is_file() || !own || about.size() > MOST {
            return None;
        }
        let mut data = Vec::new();
        file.take(MOST).read_to_end(&mut data).ok()?;
        serde_json::from_slice(&data).ok()
    }

    // Does ``work`` for each of ``items``, AT_ONCE at a time; all of its threads have ended once it returns.
    fn each<'a, T: Sync>(items: &'a [T], work: impl Fn(&'a T) + Sync) {
        let next = AtomicUsize::new(0);
        let go = || {
            while let Some(item) = items.get(next.fetch_add(1, Ordering::Relaxed)) {
                work(item);
            }
        };
        std::thread::scope(|scope| {
            // (One that cannot be started is done without.)
            let start = |_| {
                let new = std::thread::Builder::new().stack_size(128 << 10);
                new.spawn_scoped(scope, go).ok()
            };
            let others: Vec<_> = (1..AT_ONCE.min(items.len())).filter_map(start).collect();
            go();
            // (Waited for one by one: the scope itself ends before the threads are gone, and this process may be forked.)
            for other in others {
                let _ = other.join();
            }
        });
    }

    // Returns: The source a compiled Python file was made of: Python looks at it before it takes the compiled one.
    fn source(path: &Path) -> Option<PathBuf> {
        let folder = path.parent().filter(|f| f.ends_with("__pycache__"))?;
        let name = path.file_name()?.to_str()?.split('.').next()?;
        Some(folder.parent()?.join(format!("{name}.py")))
    }

    // Returns: How many files of the list at ``place`` the system was asked for.
    pub fn ask(place: &Path, roots: &[PathBuf]) -> usize {
        let mut rows = read(place).unwrap_or_default();
        rows.retain(|(path, ..)| below(roots, path));
        let there = Mutex::new(BTreeMap::new());
        each(&rows, |row| {
            if let Some(source) = source(&row.0) {
                let _ = metadata(source);
            }
            if let Ok(about) = symlink_metadata(&row.0)
                && about.is_file()
                && (row.2.is_empty() || about.size() == row.1)
            {
                let mut there = there.lock().unwrap_or_else(|held| held.into_inner());
                there.insert((about.ino(), &row.0), (about.size(), &row.2));
            }
        });
        // (In the order of what the disk calls them, which is mostly the one they lie in.)
        let there = there.into_inner().unwrap_or_else(|held| held.into_inner());
        let mut asked = 0;
        for ((_, path), (size, parts)) in there {
            let Ok(file) = crate::files::open(path) else {
                continue;
            };
            let all = [(0, size)];
            let parts = if parts.is_empty() { &all[..] } else { parts };
            for &(at, long) in parts {
                let end = at.saturating_add(long).min(size);
                for at in (at..end).step_by(PIECE as usize) {
                    let long = NonZeroU64::new(PIECE.min(end - at));
                    let _ = fadvise(&file, at, long, Advice::WillNeed);
                }
            }
            asked += 1;
        }
        asked
    }

    // Returns: The parts of each file below ``roots`` that this process has mapped and used, with the file's size.
    // (/proc/self/maps and pagemap, proc(5): a page's highest two bits say that it is in memory or swapped out.)
    fn mapped(roots: &[PathBuf], page: u64) -> BTreeMap<PathBuf, (u64, Vec<(u64, u64)>)> {
        let mut out: BTreeMap<PathBuf, (u64, Vec<(u64, u64)>)> = BTreeMap::new();
        let Ok(pages) = File::open("/proc/self/pagemap") else {
            return out;
        };
        for line in read_to_string("/proc/self/maps")
            .unwrap_or_default()
            .lines()
        {
            let mut words = line.splitn(6, ' ');
            let (Some(range), Some(_), Some(from)) = (words.next(), words.next(), words.next())
            else {
                continue;
            };
            let path = Path::new(words.nth(2).unwrap_or_default().trim_start());
            let hex = |word| u64::from_str_radix(word, 16).ok();
            let Some((Some(start), Some(end))) =
                range.split_once('-').map(|(a, b)| (hex(a), hex(b)))
            else {
                continue;
            };
            let (Some(from), true) = (hex(from), below(roots, path)) else {
                continue;
            };
            let Ok(about) = symlink_metadata(path) else {
                continue;
            };
            let mut said = vec![0; ((end - start) / page * 8) as usize];
            if pages.read_exact_at(&mut said, start / page * 8).is_err() {
                continue;
            }
            let (_, parts) = out
                .entry(path.to_owned())
                .or_insert_with(|| (about.size(), Vec::new()));
            for (n, said) in said.as_chunks::<8>().0.iter().enumerate() {
                let at = from + n as u64 * page;
                if u64::from_le_bytes(*said) >> 62 != 0 && at < about.size() {
                    parts.push((at, page));
                }
            }
        }
        for (_, parts) in out.values_mut() {
            parts.sort_unstable();
            let mut whole: Vec<(u64, u64)> = Vec::new();
            for &(at, long) in parts.iter() {
                match whole.last_mut() {
                    Some(last) if at <= last.0 + last.1 + NEAR => {
                        last.1 = last.1.max(at + long - last.0);
                    }
                    _ => whole.push((at, long)),
                }
            }
            *parts = whole;
        }
        out.retain(|_, (_, parts)| !parts.is_empty());
        out
    }

    // Keeps the list of ``files`` and of what this process has mapped, at ``place``, unless it stands there already.
    // Returns: Whether it was written.
    pub fn keep(place: &Path, roots: &[PathBuf], files: Vec<PathBuf>, page: u64) -> bool {
        let mapped = mapped(roots, page);
        let mut names: Vec<&PathBuf> = files.iter().filter(|path| below(roots, path)).collect();
        names.extend(mapped.keys());
        names.sort_unstable();
        names.dedup();
        // (Which parts of a file were used differs a little each time; what tells another list is its files.)
        let was = read(place).unwrap_or_default();
        let same = |((path, size, _), name): (&Row, &&PathBuf)| {
            path == *name && mapped.get(path).is_none_or(|(now, _)| now == size)
        };
        if was.len() == names.len() && was.iter().zip(&names).all(same) {
            return false;
        }
        let row = |name: &PathBuf| match mapped.get(name) {
            Some((size, parts)) => (name.clone(), *size, parts.clone()),
            None => (name.clone(), 0, Vec::new()),
        };
        let rows: Vec<Row> = names.into_iter().map(row).collect();
        let new = place.with_extension(format!("new-{}", std::process::id()));
        let write = || -> std::io::Result<()> {
            let mut how = OpenOptions::new();
            let how = how.write(true).create_new(true).mode(0o600);
            how.open(&new)?.write_all(&serde_json::to_vec(&rows)?)?;
            std::fs::rename(&new, place)
        };
        let done = write().is_ok();
        if !done {
            let _ = std::fs::remove_file(&new);
        }
        done
    }
}

#[pymodule(name = "read_ahead")]
pub mod part {
    use super::*;

    // Returns: How many files of the list at ``place``, each below one of ``roots``, the system was asked for (0 but on
    //   Linux). It waits until it knows where they are, not until they are read, and leaves no thread behind.
    #[pyfunction]
    fn ask(py: Python<'_>, place: PathBuf, roots: Vec<PathBuf>) -> usize {
        py.detach(|| {
            #[cfg(target_os = "linux")]
            return linux::ask(&place, &roots);
            #[cfg(not(target_os = "linux"))]
            {
                let _ = (place, roots);
                0
            }
        })
    }

    // Keeps ``files`` and the parts of libraries this process uses, those below one of ``roots``, as the list at
    //   ``place`` for the next time; ``page``: how large a page of this computer's memory is.
    // Returns: Whether it was written: not when it names the same files already, or cannot be.
    #[pyfunction]
    fn keep(
        py: Python<'_>,
        place: PathBuf,
        roots: Vec<PathBuf>,
        files: Vec<PathBuf>,
        page: u64,
    ) -> bool {
        py.detach(|| {
            #[cfg(target_os = "linux")]
            return page > 0 && linux::keep(&place, &roots, files, page);
            #[cfg(not(target_os = "linux"))]
            {
                let _ = (place, roots, files, page);
                false
            }
        })
    }
}
