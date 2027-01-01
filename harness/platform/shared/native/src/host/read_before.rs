// harness/platform/shared/native/src/host/read_before.rs
// Purpose: Remembers what each file of a working copy held when it was last read in this program, so that a copy that is
//   gone over before and after every step of a run is not read whole each time: a file is read again once its size, its
//   times or what the disk calls it is another, or when it was written just before it was read.
// Used by: host/kept_copies.rs (snapshot, mark), host/sites.rs.

use std::collections::HashMap;
use std::ffi::OsStr;
use std::io;
use std::path::{Path, PathBuf};
use std::sync::{Arc, Mutex, PoisonError};
use std::time::{SystemTime, UNIX_EPOCH};

use sha2::{Digest, Sha256};

use crate::walk::{About, Folder};

// The working copies remembered: a run's own, and those of its routes at work at the same time.
pub const MOST: usize = 8;
// A file written this shortly before it was read may be written again with the same times: some disks tell whole seconds,
//   and a network disk's clock is another's.
const SETTLED_NS: i128 = 2_000_000_000;
// The same on a disk of this computer's that tells them finer: more than what its times lag behind the clock.
const LAG_NS: i128 = 50_000_000;

pub type Sha = [u8; 32];

#[derive(Clone, Copy)]
struct Seen {
    ino: u64,
    size: u64,
    changed: i64,
    altered: i64,
    sha: Sha,
}

// What was read of a working copy: when that began, and each file, by what the disk calls it, in the order they were read.
#[derive(Default)]
struct Before {
    at: i128,
    files: Vec<Seen>,
}

static HELD: Mutex<Vec<(PathBuf, Arc<Before>)>> = Mutex::new(Vec::new());

// One going over of a working copy.
pub struct Reading {
    lag: i128,
    was: Arc<Before>,
    now: Before,
    // Which of ``was`` is most likely the next, and where each of them is, for when it is not.
    next: usize,
    places: Option<HashMap<u64, usize>>,
}

impl Reading {
    // One that takes what was read of the working copy ``root`` before for what it still is; ``anew``: that reads all.
    pub fn of(root: &Path, anew: bool) -> Reading {
        let held = HELD.lock().unwrap_or_else(PoisonError::into_inner);
        let was = held.iter().find(|(of, _)| of == root && !anew);
        let was = was.map(|(_, was)| was.clone()).unwrap_or_default();
        let at = SystemTime::now().duration_since(UNIX_EPOCH);
        let at = at.map_or(0, |at| at.as_nanos() as i128);
        let now = Before {
            at,
            files: Vec::with_capacity(was.files.len()),
        };
        #[cfg(unix)]
        let own = crate::runtime::git_index::by_its_clock(root);
        #[cfg(not(unix))]
        let own = false;
        let lag = if own { LAG_NS } else { SETTLED_NS };
        Reading {
            lag,
            was,
            now,
            next: 0,
            places: None,
        }
    }

    // Returns: What was read of file ``ino`` before (of the last of its names, when it has several).
    fn before(&mut self, ino: u64) -> Option<Seen> {
        let all = &self.was.files;
        let is_it = |n: &usize| all.get(*n).is_some_and(|was| was.ino == ino);
        let n = Some(self.next).filter(is_it).or_else(|| {
            let places = || all.iter().enumerate().map(|(n, s)| (s.ino, n)).collect();
            self.places.get_or_insert_with(places).get(&ino).copied()
        })?;
        self.next = n + 1;
        all.get(n).copied()
    }

    // Returns: The sha256 of plain file ``name`` in ``at``, of which the system says ``about``. Errors: Folder::file's.
    pub fn sha(&mut self, at: &Folder, name: &OsStr, about: &About) -> io::Result<Sha> {
        // (A time without a part of a second is one the disk may have cut.)
        let lag = if about.altered % 1_000_000_000 == 0 {
            SETTLED_NS
        } else {
            self.lag
        };
        let settled = about.changed.max(about.altered) < self.was.at - lag;
        let was = self.before(about.ino).filter(|was| {
            settled
                && was.size == about.size
                && i128::from(was.changed) == about.changed
                && i128::from(was.altered) == about.altered
        });
        let sha = match was {
            Some(was) => was.sha,
            None => {
                let mut sha = Sha256::new();
                super::kept_copies::pieces(at.file(name)?, |piece| sha.update(piece))?;
                sha.finalize().into()
            }
        };
        // (One with a time past the year 2262 is read each time.)
        if let (Ok(changed), Ok(altered)) = (about.changed.try_into(), about.altered.try_into()) {
            self.now.files.push(Seen {
                ino: about.ino,
                size: about.size,
                changed,
                altered,
                sha,
            });
        }
        Ok(sha)
    }

    // Remembers what was read, all of the working copy ``root``, in place of what was read of it before.
    pub fn keep(self, root: &Path) {
        let mut held = HELD.lock().unwrap_or_else(PoisonError::into_inner);
        held.retain(|(of, _)| of != root);
        if held.len() >= MOST {
            held.remove(0);
        }
        held.push((root.into(), Arc::new(self.now)));
    }
}
