// harness/platform/shared/native/src/entries/file_watch.rs
// Purpose: The files under some folders, seen again and again while an entry works there: what was added, changed or
//   removed since the last look, with the lines each text file gained and lost. No link is followed and no pipe or device
//   opened (walk.rs), whatever the entry puts in a folder's place meanwhile.
//   Bounded: at most MAX_FILES files are looked at, and lines kept for files of at most TEXT_BYTES, TEXT_TOTAL in all. Of
//   a line only a number that tells it from others is kept, never its text.
// Used by: lib.rs (harness/entries/signals.py: FileWatch).

use std::collections::HashMap;
use std::ffi::{OsStr, OsString};
use std::hash::{DefaultHasher, Hash, Hasher};
use std::io::Read;
use std::path::PathBuf;
use std::sync::{Mutex, PoisonError};

use pyo3::prelude::*;
use pyo3::sync::MutexExt;
use pyo3::types::PyDict;

use crate::chars;
use crate::data::dict;
use crate::py::Text;
use crate::walk::{Folder, Kind, Walk, text, within};

const MAX_FILES: usize = 5000;
const TEXT_BYTES: u64 = 512 << 10;
const TEXT_TOTAL: u64 = 32 << 20;
const SKIP: [&str; 5] = [".git", "node_modules", "__pycache__", ".venv", ".haskap"];

// What was seen of a file: its size and when it was last written, and the lines it had.
struct Seen {
    size: u64,
    changed: i128,
    kept: Option<Lines>,
    // The look it was last seen in.
    look: u64,
}

// A text file's lines, a number for each, and how many bytes of TEXT_TOTAL they count for.
struct Lines {
    all: Box<[u64]>,
    bytes: u64,
}

// What became of a file since the look before.
struct Change {
    path: Text,
    what: &'static str,
    size: u64,
    added: usize,
    removed: usize,
}

struct Watch {
    roots: Vec<(Text, PathBuf)>,
    seen: HashMap<Text, Seen>,
    looks: u64,
    // How many bytes the lines kept count for.
    kept: u64,
}

// Returns: The lines of file ``name`` in ``at``, a number for each; None for one that is no text, too large or gone.
fn read(at: &Folder, name: &OsStr) -> Option<Box<[u64]>> {
    let mut data = Vec::new();
    let file = at.file(name).ok()?;
    // (It may grow meanwhile.)
    file.take(TEXT_BYTES + 1).read_to_end(&mut data).ok()?;
    if data.len() as u64 > TEXT_BYTES || data[..data.len().min(4096)].contains(&0) {
        return None;
    }
    std::str::from_utf8(&data).ok()?;
    let number = |line: &[u8]| {
        let mut hasher = DefaultHasher::new();
        line.hash(&mut hasher);
        hasher.finish()
    };
    Some(chars::lines(&data).map(number).collect())
}

// Returns: How many lines of ``a`` and ``b`` are the same ones, matched as Python's difflib.SequenceMatcher matches them:
//   the longest run of lines that both have, then again on either side of it; a line that is more than a hundredth of a
//   ``b`` of 200 lines or more begins no run.
fn same(a: &[u64], b: &[u64]) -> usize {
    if a == b {
        return a.len();
    }
    // Where each line is in ``b``.
    let mut places: HashMap<u64, Vec<usize>> = HashMap::new();
    for (j, line) in b.iter().enumerate() {
        places.entry(*line).or_default().push(j);
    }
    if b.len() >= 200 {
        places.retain(|_, at| at.len() <= b.len() / 100 + 1);
    }
    let places: Vec<&[usize]> = a
        .iter()
        .map(|line| places.get(line).map_or(&[][..], Vec::as_slice))
        .collect();
    // How long the run is that ends with the line of ``a`` before and line j - 1 of ``b``, and with this one and line j.
    let (mut last, mut now) = (vec![0; b.len() + 1], vec![0; b.len() + 1]);
    // (Each with the longest a run in it can be: no part of what was gone over has a longer one than the whole had.)
    let (mut out, mut todo) = (0, vec![(0..a.len(), 0..b.len(), usize::MAX)]);
    while let Some((of_a, of_b, most)) = todo.pop() {
        let (mut i, mut j, mut n) = (of_a.start, of_b.start, 0);
        let mut before: &[usize] = &[];
        for at in of_a.clone() {
            let all = places[at];
            let all = &all[all.partition_point(|p| *p < of_b.start)..];
            let all = &all[..all.partition_point(|p| *p < of_b.end)];
            for &p in all {
                let run = last[p] + 1;
                now[p + 1] = run;
                if run > n {
                    (i, j, n) = (at + 1 - run, p + 1 - run, run);
                    if n == most {
                        break;
                    }
                }
            }
            for &p in before {
                last[p + 1] = 0;
            }
            std::mem::swap(&mut last, &mut now);
            before = all;
            if n == most {
                break;
            }
        }
        let most = n;
        for &p in before {
            last[p + 1] = 0;
        }
        while i > of_a.start && j > of_b.start && a[i - 1] == b[j - 1] {
            (i, j, n) = (i - 1, j - 1, n + 1);
        }
        while i + n < of_a.end && j + n < of_b.end && a[i + n] == b[j + n] {
            n += 1;
        }
        if n == 0 {
            continue;
        }
        out += n;
        if of_a.start < i && of_b.start < j {
            todo.push((of_a.start..i, of_b.start..j, most));
        }
        if i + n < of_a.end && j + n < of_b.end {
            todo.push((i + n..of_a.end, j + n..of_b.end, most));
        }
    }
    out
}

impl Watch {
    // Looks at the files as they are now. Returns: What changed since the last look: the files there in the order they are
    //   gone over, then those that are gone.
    fn look(&mut self) -> Vec<Change> {
        self.looks += 1;
        let (mut out, mut files) = (Vec::new(), 0);
        'roots: for (label, root) in self.roots.clone() {
            let Ok(root) = Folder::open(&root) else {
                continue;
            };
            let mut todo = Walk::new(root, label);
            while let Some((rel, at)) = todo.next() {
                let Ok((at, all)) = at.and_then(|at| at.list().map(|all| (at, all))) else {
                    continue;
                };
                // (Each with its name as Python has it, in the order Python puts them in.)
                let mut all: Vec<(Text, OsString, Kind)> = all
                    .into_iter()
                    .map(|(name, kind)| (text(&name), name, kind))
                    .collect();
                all.sort_unstable_by(|(a, ..), (b, ..)| a.as_ref().cmp(b.as_ref()));
                let mut folders = Vec::new();
                for (shown, name, kind) in all {
                    match kind {
                        Kind::Folder => {
                            folders.push((within(&rel, &shown), name));
                            continue;
                        }
                        // (A link to a folder is neither a file nor gone into.)
                        Kind::Link if at.leads_to_folder(&name) => continue,
                        _ => {}
                    }
                    files += 1;
                    if files > MAX_FILES {
                        break 'roots;
                    }
                    out.extend(self.file(&at, &name, within(&rel, &shown)));
                }
                for (rel, name) in folders.into_iter().rev() {
                    if !SKIP.iter().any(|skip| name == *skip) {
                        todo.push(&at, name, rel);
                    }
                }
            }
        }
        let look = self.looks;
        let gone = self.seen.extract_if(|_, was| was.look != look);
        let mut gone: Vec<_> = gone.collect();
        gone.sort_unstable_by(|(a, _), (b, _)| a.as_ref().cmp(b.as_ref()));
        for (path, was) in gone {
            self.kept -= was.kept.map_or(0, |lines| lines.bytes);
            out.push(Change {
                path,
                what: "removed",
                size: 0,
                added: 0,
                removed: 0,
            });
        }
        out
    }

    // Returns: What became of file ``name`` in ``at``, called ``path``, since the last look; None for nothing, and for a
    //   pipe, a socket or a device, which is no file that was written.
    fn file(&mut self, at: &Folder, name: &OsStr, path: Text) -> Option<Change> {
        let about = at.about(name).ok()?;
        if !matches!(about.kind, Kind::File | Kind::Link) {
            return None;
        }
        let was = self.seen.get_mut(&path);
        if let Some(was) = was
            && was.size == about.size
            && was.changed == about.changed
        {
            was.look = self.looks;
            return None;
        }
        let was = self.seen.remove(&path);
        let what = if was.is_none() { "added" } else { "changed" };
        let mut kept = was.and_then(|was| was.kept);
        let is_text = about.kind == Kind::File && about.size <= TEXT_BYTES;
        let (mut added, mut removed) = (0, 0);
        if let Some(all) = if is_text { read(at, name) } else { None } {
            match &kept {
                Some(old) => {
                    let same = same(&old.all, &all);
                    (added, removed) = (all.len() - same, old.all.len() - same);
                }
                None if what == "added" => added = all.len(),
                None => {}
            }
            self.kept -= kept.map_or(0, |old| old.bytes);
            let bytes = about.size;
            kept = (self.kept + bytes <= TEXT_TOTAL).then_some(Lines { all, bytes });
            self.kept += kept.as_ref().map_or(0, |new| new.bytes);
        }
        let now = Seen {
            size: about.size,
            changed: about.changed,
            kept,
            look: self.looks,
        };
        self.seen.insert(path.clone(), now);
        Some(Change {
            path,
            what,
            size: about.size,
            added,
            removed,
        })
    }
}

#[pymodule(name = "file_watch")]
pub mod part {
    use super::*;

    // (Each look is one at a time.)
    #[pyclass(frozen)]
    struct FileWatch(Mutex<Watch>);

    #[pymethods]
    impl FileWatch {
        // One of the files under ``roots`` ([(what it is called, folder)]) as they are now.
        #[new]
        fn new(py: Python<'_>, roots: Vec<(Text, PathBuf)>) -> FileWatch {
            let mut watch = Watch {
                roots,
                seen: HashMap::new(),
                looks: 0,
                kept: 0,
            };
            py.detach(|| watch.look());
            FileWatch(Mutex::new(watch))
        }

        // Returns: What changed since the last look: [{"path", "change", "size", "lines_added", "lines_removed"}].
        fn scan<'py>(&self, py: Python<'py>) -> PyResult<Vec<Bound<'py, PyDict>>> {
            let mut watch = self
                .0
                .lock_py_attached(py)
                .unwrap_or_else(PoisonError::into_inner);
            let watch = &mut *watch;
            let all = py.detach(|| watch.look());
            let row = |of: Change| {
                Ok(dict!(py, {
                    "path" => of.path,
                    "change" => of.what,
                    "size" => of.size,
                    "lines_added" => of.added,
                    "lines_removed" => of.removed,
                }))
            };
            all.into_iter().map(row).collect()
        }
    }

    // Returns: same's, of two lists of lines.
    #[pyfunction]
    fn same(a: Vec<u64>, b: Vec<u64>) -> usize {
        super::same(&a, &b)
    }
}
