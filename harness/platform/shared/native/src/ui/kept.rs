// harness/platform/shared/native/src/ui/kept.rs
// Purpose: What the page is told that asks for the same again and again (the sidebar's lists, an open conversation, a
//   run): that it has the answer, from how the files it is made of look now, without making it, or once it is made; or
//   only what of it is new.
// Used by: harness/ui/server.py, through harness/platform/shared/native/src/lib.rs.

use std::fs::{self, Metadata};
use std::path::{Path, PathBuf};
use std::sync::atomic::{AtomicU64, Ordering};
use std::sync::{LazyLock, Mutex, PoisonError};
use std::time::{Duration, Instant, SystemTime, UNIX_EPOCH};

use pyo3::exceptions::PyTypeError;
use pyo3::prelude::*;
use pyo3::types::{PyBool, PyBytes, PyDict, PyFloat, PyInt, PyList, PyString, PyTuple};
use sha2::{Digest, Sha256};

use super::parts::{self, Part};
use crate::data;
use crate::hash::{self, Marks};

// The most answers known (a few lists for each browser signed in).
const MOST: usize = 64;

// How long after a file was written it may be written again and have the same time: more than a tick of the clock that
// files are given their times from (at most 16 ms).
const TICK: Duration = Duration::from_millis(40);

// Returns: ``time`` in nanoseconds since 1970, 0 for none.
fn nanos(time: std::io::Result<SystemTime>) -> u128 {
    let since = time.ok().and_then(|t| t.duration_since(UNIX_EPOCH).ok());
    since.map_or(0, |d| d.as_nanos())
}

// Adds a file's name, size, times and number to ``out``: a file written again, or replaced, differs in one of them,
// but for one written just now, whose time a later change may have too: that one is another each time it is looked at.
fn seen(out: &mut Sha256, path: &Path, about: &Metadata) {
    static LOOKS: AtomicU64 = AtomicU64::new(1);
    let time = |t| nanos(t).to_le_bytes();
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
    // (When it changed, which on Unix nobody can set back.)
    #[cfg(unix)]
    let changed = {
        use std::os::unix::fs::MetadataExt;
        let (s, ns) = (about.ctime(), about.ctime_nsec());
        u128::try_from(i128::from(s) * 1_000_000_000 + i128::from(ns)).unwrap_or(0)
    };
    #[cfg(not(unix))]
    let changed = {
        out.update(time(about.created()));
        nanos(about.modified())
    };
    if nanos(Ok(SystemTime::now())).abs_diff(changed) < TICK.as_nanos() {
        out.update(LOOKS.fetch_add(1, Ordering::Relaxed).to_le_bytes());
    }
}

// Adds every file under ``at`` that ``parts`` lead to: each a name, or one with a "*" for all that start
// with what is before it and end with what is after it.
fn walk(out: &mut Sha256, at: &Path, parts: &[&str]) {
    let Some((first, rest)) = parts.split_first() else {
        if let Ok(about) = fs::metadata(at) {
            seen(out, at, &about);
        }
        return;
    };
    let Some((start, end)) = first.split_once('*') else {
        return walk(out, &at.join(first), rest);
    };
    let entries = fs::read_dir(at).into_iter().flatten().flatten();
    let mut names: Vec<_> = entries.map(|e| e.file_name()).collect();
    names.retain(|n| {
        let n = n.as_encoded_bytes();
        n.len() >= start.len() + end.len()
            && n.starts_with(start.as_bytes())
            && n.ends_with(end.as_bytes())
    });
    names.sort_unstable();
    for name in names {
        walk(out, &at.join(name), rest);
    }
}

// Returns: A mark of how the files look now, another one once any was written, made, replaced or removed
//   (and while one was just written: see seen). Each of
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

// Adds what ``any`` says to ``out``: a text by its hash, which Python keeps with it, so a long one is read once.
fn said(out: &mut Vec<u64>, any: &Bound<'_, PyAny>, deep: usize) -> PyResult<()> {
    let long = |n: usize| n as u64;
    if let Ok(s) = any.cast_exact::<PyString>() {
        out.extend([1, s.hash()? as u64]);
    } else if any.is_none() {
        out.push(2);
    } else if let Ok(b) = any.cast::<PyBool>() {
        out.extend([3, u64::from(b.is_true())]);
    } else if let Ok(d) = any.cast_exact::<PyDict>() {
        out.extend([4, long(d.len())]);
        let deep = data::below(deep)?;
        for (k, v) in d.iter() {
            said(out, &k, deep)?;
            said(out, &v, deep)?;
        }
    } else if let Ok(l) = any.cast_exact::<PyList>() {
        out.extend([5, long(l.len())]);
        let deep = data::below(deep)?;
        l.iter().try_for_each(|v| said(out, &v, deep))?;
    } else if let Ok(t) = any.cast_exact::<PyTuple>() {
        out.extend([6, long(t.len())]);
        let deep = data::below(deep)?;
        t.iter().try_for_each(|v| said(out, &v, deep))?;
    } else if let Ok(f) = any.cast_exact::<PyFloat>() {
        out.extend([7, f.value().to_bits()]);
    } else if let Ok(i) = any.extract::<i64>()
        && any.is_exact_instance_of::<PyInt>()
    {
        out.extend([8, i as u64]);
    } else {
        return Err(PyTypeError::new_err("not what a record holds"));
    }
    Ok(())
}

// Returns: A mark of what ``thing`` (texts, numbers, dicts and lists) says now, another one once any of it is another;
//   it holds for this process only.
// Errors: TypeError for one that holds anything else; RecursionError for one nested too deep.
#[pyfunction]
fn stamp(thing: &Bound<'_, PyAny>) -> PyResult<String> {
    static MARKS: LazyLock<Marks> = LazyLock::new(Marks::new);
    let mut all = Vec::new();
    said(&mut all, thing, 0)?;
    Ok(format!("{:032x}", MARKS.of(&all)))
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
    use super::{Kept, mark, stamp};
}
