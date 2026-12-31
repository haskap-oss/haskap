// harness/platform/shared/native/src/ui/kept.rs
// Purpose: Whether an answer the page asks for again and again (the sidebar's lists) would be the one it has: from
//   how the files it is made of look now, without making it.
// Used by: harness/ui/server.py, through harness/platform/shared/native/src/lib.rs.

use std::fs::{self, Metadata};
use std::path::{Path, PathBuf};
use std::sync::{Mutex, PoisonError};
use std::time::{Duration, Instant, UNIX_EPOCH};

use pyo3::prelude::*;
use pyo3::pybacked::PyBackedBytes;
use sha2::{Digest, Sha256};

use super::page;
use crate::hash;

// The most answers known (a few lists for each browser signed in).
const MOST: usize = 64;

// Adds a file's name, size, times and number to ``out``: a file written again, or replaced, differs in one of them.
fn seen(out: &mut Sha256, path: &Path, about: &Metadata) {
    let time = |t: std::io::Result<std::time::SystemTime>| {
        let since = t.ok().and_then(|t| t.duration_since(UNIX_EPOCH).ok());
        since.map_or(0, |d| d.as_nanos()).to_le_bytes()
    };
    out.update(path.as_os_str().as_encoded_bytes());
    out.update([0]);
    out.update(about.len().to_le_bytes());
    out.update(time(about.modified()));
    #[cfg(unix)]
    {
        use std::os::unix::fs::MetadataExt;
        out.update(about.ino().to_le_bytes());
        out.update(about.ctime().to_le_bytes());
        out.update(about.ctime_nsec().to_le_bytes());
    }
}

// Adds every file under ``at`` that ``parts`` lead to: each a name, or one that ends in "*" for all that start so.
fn walk(out: &mut Sha256, at: &Path, parts: &[&str]) {
    let Some((first, rest)) = parts.split_first() else {
        if let Ok(about) = fs::metadata(at) {
            seen(out, at, &about);
        }
        return;
    };
    let Some(start) = first.strip_suffix('*') else {
        return walk(out, &at.join(first), rest);
    };
    let entries = fs::read_dir(at).into_iter().flatten().flatten();
    let mut names: Vec<_> = entries.map(|e| e.file_name()).collect();
    names.retain(|n| n.as_encoded_bytes().starts_with(start.as_bytes()));
    names.sort_unstable();
    for name in names {
        walk(out, &at.join(name), rest);
    }
}

// Returns: A mark of how the files look now, another one once any was written, made, replaced or removed. Each of
//   ``places`` is a folder and which files under it, their names apart by "/" ("*/audit.jsonl": of each folder in it).
#[pyfunction]
fn mark(py: Python<'_>, places: Vec<(PathBuf, String)>) -> String {
    py.detach(|| {
        let mut out = Sha256::new();
        for (at, files) in &places {
            walk(&mut out, at, &files.split('/').collect::<Vec<_>>());
            out.update([1]);
        }
        hash::hex(&out.finalize())
    })
}

struct Answer {
    key: String,
    mark: String,
    etag: String,
    at: Instant,
}

// What was answered last to each question, by its ETag alone.
#[pyclass(frozen)]
struct Kept(Mutex<Vec<Answer>>);

#[pymethods]
impl Kept {
    #[new]
    fn new() -> Self {
        Kept(Mutex::default())
    }

    // Returns: Whether the browser that says it has ``known`` (its If-None-Match) has the answer to ``key`` still:
    //   made at most ``seconds`` ago from what has the same ``mark`` now.
    fn stands(&self, key: &str, mark: &str, known: &str, seconds: f64) -> bool {
        let all = self.0.lock().unwrap_or_else(PoisonError::into_inner);
        let limit = Duration::try_from_secs_f64(seconds).unwrap_or_default();
        all.iter()
            .any(|a| a.key == key && a.mark == mark && a.etag == known && a.at.elapsed() < limit)
    }

    // Notes that ``key`` was answered with ``etag``, made from what had this ``mark`` before it was.
    fn note(&self, key: String, mark: String, etag: String) {
        let mut all = self.0.lock().unwrap_or_else(PoisonError::into_inner);
        all.retain(|a| a.key != key);
        if all.len() >= MOST {
            all.remove(0);
        }
        let at = Instant::now();
        all.push(Answer {
            key,
            mark,
            etag,
            at,
        });
    }
}

// Returns: The ETag of an answer's bytes.
#[pyfunction]
fn etag(py: Python<'_>, body: PyBackedBytes) -> String {
    py.detach(|| page::etag(&body))
}

// What harness/ui/server.py calls.
#[pymodule(name = "kept")]
pub mod part {
    #[pymodule_export]
    use super::{Kept, etag, mark};
}
