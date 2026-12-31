// harness/platform/shared/native/src/ui/kept.rs
// Purpose: What the page is told that asks for the same again and again (the sidebar's lists, an open conversation, a
//   run): that it has the answer, from how the files it is made of look now, without making it, or once it is made; or
//   only what of it is new.
// Used by: harness/ui/server.py, through harness/platform/shared/native/src/lib.rs.

use std::fs::{self, Metadata};
use std::path::{Path, PathBuf};
use std::sync::{Mutex, PoisonError};
use std::time::{Duration, Instant, UNIX_EPOCH};

use pyo3::prelude::*;
use pyo3::types::PyBytes;
use sha2::{Digest, Sha256};

use super::parts::{self, Part};
use crate::hash::{self, Marks};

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

// An answer the browser may name by its ETag: its parts, what it was made of (mark), when.
struct Answer {
    key: String,
    mark: Option<String>,
    etag: String,
    at: Instant,
    part: Part,
    many: usize,
}

// What was answered last to each question, never the answers themselves.
#[pyclass(frozen)]
struct Kept {
    marks: Marks,
    all: Mutex<Vec<Answer>>,
}

#[pymethods]
impl Kept {
    #[new]
    fn new() -> Self {
        Kept {
            marks: Marks::new(),
            all: Mutex::default(),
        }
    }

    // Returns: Whether the browser that says it has ``known`` (its If-None-Match) has the answer to ``key`` still:
    //   made at most ``seconds`` ago from what has the same ``mark`` now.
    fn stands(&self, key: &str, mark: &str, known: &str, seconds: f64) -> bool {
        let all = self.all.lock().unwrap_or_else(PoisonError::into_inner);
        let limit = Duration::try_from_secs_f64(seconds).unwrap_or_default();
        let made = |a: &Answer| a.key == key && a.mark.as_deref() == Some(mark);
        all.iter()
            .any(|a| made(a) && a.etag == known && a.at.elapsed() < limit)
    }

    // Notes ``answer`` as the one to ``key``, made from what had this ``mark`` before it was (None: not to be told
    //   again without making it). ``clock``: where in it the time it was made is, which alone is no change.
    // Returns: What to send the browser that has ``known``, and the answer's ETag: b"" when it has this one;
    //   {"haskap_parts": what of it is new (parts::changed)} when it has another that is known here and much is the
    //   same; else the answer.
    // Errors: parts::written's.
    fn answer<'py>(
        &self,
        py: Python<'py>,
        key: String,
        mark: Option<String>,
        answer: &Bound<'py, PyAny>,
        known: &str,
        clock: Vec<String>,
    ) -> PyResult<(Bound<'py, PyBytes>, String)> {
        let clock = Some(&*clock).filter(|c| !c.is_empty());
        let (body, part) = parts::written(answer, clock, &self.marks)?;
        let etag = format!("\"{:032x}\"", part.mark);
        let send = {
            let mut all = self.all.lock().unwrap_or_else(PoisonError::into_inner);
            let had = all.iter().find(|a| a.key == key && a.etag == known);
            let send = match had {
                Some(_) if etag == known => Vec::new(),
                Some(had) => {
                    let mut new = b"{\"haskap_parts\":".to_vec();
                    parts::changed(&mut new, &had.part, &part, &body, clock);
                    new.push(b'}');
                    if new.len() < body.len() / 4 * 3 {
                        new
                    } else {
                        body
                    }
                }
                None if etag == known => Vec::new(),
                None => body,
            };
            keep(&mut all, key, mark, etag.clone(), part);
            send
        };
        Ok((PyBytes::new(py, &send), etag))
    }
}

// The most answers held to one question (two browser tabs may have one each), and the most parts of all of them.
const EACH: usize = 2;
const PARTS: usize = 40_000;

fn keep(all: &mut Vec<Answer>, key: String, mark: Option<String>, etag: String, part: Part) {
    all.retain(|a| a.key != key || a.etag != etag);
    while all.iter().filter(|a| a.key == key).count() >= EACH
        && let Some(i) = all.iter().position(|a| a.key == key)
    {
        all.remove(i);
    }
    let at = Instant::now();
    let many = part.many();
    all.push(Answer {
        key,
        mark,
        etag,
        at,
        part,
        many,
    });
    while all.len() > MOST || all.len() > 1 && all.iter().map(|a| a.many).sum::<usize>() > PARTS {
        all.remove(0);
    }
}

// What harness/ui/server.py calls.
#[pymodule(name = "kept")]
pub mod part {
    #[pymodule_export]
    use super::{Kept, mark};
}
