// harness/platform/shared/native/src/entries/sizes.rs
// Purpose: What folders take on this computer's disk, walked without following a link: an entry's
//   installation, source and images with a file they share counted once, what an entry that left the catalog
//   left behind, and how large and how new what an entry keeps is.
// Used by: harness/entries/sizes.py, leftovers.py and setup.py, through
//   harness/platform/shared/native/src/lib.rs.

use std::collections::HashSet;
use std::fs::{self, Metadata};
use std::path::PathBuf;
use std::time::UNIX_EPOCH;

use pyo3::prelude::*;

// What stands at a path: which file it is, the bytes it takes on the disk, and whether it is a folder of its
// own.
struct Seen {
    file: (u64, u64),
    bytes: u64,
    folder: bool,
}

#[cfg(unix)]
fn bytes_of(m: &Metadata) -> u64 {
    use std::os::unix::fs::MetadataExt;
    m.blocks() * 512
}

#[cfg(not(unix))]
fn bytes_of(m: &Metadata) -> u64 {
    m.len()
}

#[cfg(unix)]
fn seen(path: &PathBuf) -> Option<Seen> {
    use std::os::unix::fs::MetadataExt;
    let m = fs::symlink_metadata(path).ok()?;
    Some(Seen {
        file: (m.dev(), m.ino()),
        bytes: bytes_of(&m),
        folder: m.is_dir(),
    })
}

// (Windows tells which file it is only through a handle, which Python's lstat opens.)
#[cfg(not(unix))]
fn seen(path: &PathBuf) -> Option<Seen> {
    let of = |py: Python<'_>| -> PyResult<Seen> {
        let os = py.import("os")?;
        let st = os.call_method1("lstat", (path,))?;
        let at = os.getattr("path")?;
        let link: bool = at.call_method1("islink", (path,))?.extract()?;
        Ok(Seen {
            file: (
                st.getattr("st_dev")?.extract()?,
                st.getattr("st_ino")?.extract()?,
            ),
            bytes: st.getattr("st_size")?.extract()?,
            folder: !link && at.call_method1("isdir", (path,))?.extract()?,
        })
    };
    Python::attach(of).ok()
}

// Returns: The bytes of the disk what is at and below ``paths`` takes, each file counted once however many
//   ways lead to it.
fn usage(paths: Vec<PathBuf>) -> u64 {
    let mut known = HashSet::new();
    let mut total = 0;
    let mut left = paths;
    while let Some(path) = left.pop() {
        let Some(at) = seen(&path) else { continue };
        if !known.insert(at.file) {
            continue;
        }
        total += at.bytes;
        if at.folder {
            left.extend(
                fs::read_dir(path)
                    .into_iter()
                    .flatten()
                    .flatten()
                    .map(|e| e.path()),
            );
        }
    }
    total
}

// Calls ``each`` with all that is below ``folder``. What cannot be read is passed over.
fn below(folder: PathBuf, mut each: impl FnMut(&Metadata)) {
    let mut left = vec![folder];
    while let Some(at) = left.pop() {
        for entry in fs::read_dir(at).into_iter().flatten().flatten() {
            let Ok(m) = fs::symlink_metadata(entry.path()) else {
                continue;
            };
            each(&m);
            if m.is_dir() {
                left.push(entry.path());
            }
        }
    }
}

#[pymodule(submodule, name = "sizes")]
pub mod part {
    use super::*;

    #[pyfunction]
    fn usage(py: Python<'_>, paths: Vec<PathBuf>) -> u64 {
        py.detach(|| super::usage(paths))
    }

    // Returns: The bytes of the disk all below ``folder`` takes, links left out.
    #[pyfunction]
    fn held(py: Python<'_>, folder: PathBuf) -> u64 {
        py.detach(|| {
            let mut total = 0;
            below(folder, |m| {
                if !m.is_symlink() {
                    total += bytes_of(m);
                }
            });
            total
        })
    }

    // Returns: (how long the files below ``folder`` are together, when the newest was changed; 0 for none).
    #[pyfunction]
    fn files(py: Python<'_>, folder: PathBuf) -> (u64, f64) {
        py.detach(|| {
            let (mut total, mut newest) = (0, 0.0);
            below(folder, |m| {
                if m.is_dir() || m.is_symlink() {
                    return;
                }
                total += m.len();
                let changed = m.modified().ok();
                if let Some(at) = changed.and_then(|t| t.duration_since(UNIX_EPOCH).ok()) {
                    let at = at.as_secs() as f64 + 1e-9 * f64::from(at.subsec_nanos());
                    newest = f64::max(newest, at);
                }
            });
            (total, newest)
        })
    }
}
