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
const MOST: usize = 8;
// A file written this shortly before it was read may be written again with the same times (some disks tell whole seconds).
const SETTLED_NS: i128 = 2_000_000_000;

pub type Sha = [u8; 32];

struct Seen {
    size: u64,
    changed: i128,
    altered: i128,
    sha: Sha,
}

// What was read of a working copy: when that began, and each file by what the disk calls it.
#[derive(Default)]
struct Before {
    at: i128,
    files: HashMap<u64, Seen>,
}

static HELD: Mutex<Vec<(PathBuf, Arc<Before>)>> = Mutex::new(Vec::new());

// One going over of a working copy.
pub struct Reading {
    was: Arc<Before>,
    now: Before,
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
            files: HashMap::with_capacity(was.files.len()),
        };
        Reading { was, now }
    }

    // Returns: The sha256 of plain file ``name`` in ``at``, of which the system says ``about``. Errors: Folder::file's.
    pub fn sha(&mut self, at: &Folder, name: &OsStr, about: &About) -> io::Result<Sha> {
        let settled = about.changed.max(about.altered) < self.was.at - SETTLED_NS;
        let was = self.was.files.get(&about.ino).filter(|was| {
            settled
                && (was.size, was.changed, was.altered)
                    == (about.size, about.changed, about.altered)
        });
        let sha = match was {
            Some(was) => was.sha,
            None => {
                let mut sha = Sha256::new();
                super::kept_copies::pieces(at.file(name)?, |piece| sha.update(piece))?;
                sha.finalize().into()
            }
        };
        let (size, changed, altered) = (about.size, about.changed, about.altered);
        let seen = Seen {
            size,
            changed,
            altered,
            sha,
        };
        self.now.files.insert(about.ino, seen);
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
