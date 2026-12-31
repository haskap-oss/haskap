// harness/platform/shared/native/src/entries/file_watch.rs
// Purpose: The files a running entry writes: what is in its folders, looked at again every two seconds, and of each that
//   was added, changed or removed since the last look its size and the lines added and removed.
// Used by: harness/entries/signals.py (FileWatch), through harness/platform/shared/native/src/lib.rs.
//
// Of a file's text only a mark of each line is kept: which lines are the same is all that is ever asked of it. The next
// step in a folder begins with the marks the last one ended with, so of a whole project only what changed is read again.

use std::collections::HashMap;
use std::ffi::OsStr;
use std::io::Read;
use std::path::{Path, PathBuf};
use std::sync::{Arc, LazyLock, Mutex, PoisonError};

use indexmap::IndexMap;
use pyo3::prelude::*;
use pyo3::types::PyDict;

use crate::hash::Marks;
use crate::py::Text;
use crate::walk::{self, About, Folder, Kind, Walk};

// The most files looked at; the largest file whose text is read, and how much text in all.
const MAX_FILES: usize = 5000;
const TEXT_BYTES: u64 = 512 * 1024;
const TEXT_TOTAL: u64 = 32 * 1024 * 1024;
const SKIP: [&str; 5] = [".git", "node_modules", "__pycache__", ".venv", ".haskap"];
// How many folders' last look is kept for the next watch of them, and the most lines of them all.
const FOLDERS_KEPT: usize = 4;
const LINES_KEPT: usize = 2 << 20;

static MARKS: LazyLock<Marks> = LazyLock::new(Marks::new);

// A mark of each line of a text.
type Lines = Arc<[u64]>;

// What was seen of a file.
struct Seen {
    // Its size and time of writing: another of these is a change.
    now: (u64, i128),
    // Which file it is, and when its status last changed.
    itself: (u64, i128),
    // The text the next change is counted from.
    text: Option<Lines>,
    // Its text as it is now, or that it has none; None where that is not kept.
    knows: Option<Option<Lines>>,
}

// The files of each folder that has some, by name, in order.
type Files = HashMap<Text, Vec<(Text, Seen)>>;

// The last look at folders whose watch has ended, the latest last.
static LAST: Mutex<Vec<(PathBuf, Files)>> = Mutex::new(Vec::new());

// What changed in one file.
struct Change {
    path: Text,
    how: &'static str,
    size: u64,
    added: usize,
    removed: usize,
}

// Returns: The lines of ``raw`` (Python's splitlines) as marks, or None for what is no text.
fn lines_of(raw: &[u8]) -> Option<Lines> {
    if raw[..raw.len().min(4096)].contains(&0) {
        return None;
    }
    std::str::from_utf8(raw).ok()?;
    let (mut out, mut from, mut i) = (Vec::with_capacity(raw.len() / 32), 0, 0);
    while i < raw.len() {
        let end = match raw[i] {
            b'\r' if raw.get(i + 1) == Some(&b'\n') => 2,
            0x0a..=0x0d | 0x1c..=0x1e => 1,
            0xc2 if raw[i + 1] == 0x85 => 2,
            0xe2 if raw[i + 1] == 0x80 && matches!(raw[i + 2], 0xa8 | 0xa9) => 3,
            _ => 0,
        };
        if end > 0 {
            out.push(MARKS.quick(&raw[from..i]));
            from = i + end;
        }
        i += end.max(1);
    }
    if from < raw.len() {
        out.push(MARKS.quick(&raw[from..]));
    }
    Some(out.into())
}

// Returns: The lines of file ``name`` in ``folder``, or None for one that is too large, is no text or cannot be read.
fn read(folder: &Folder, name: &OsStr, about: &About) -> Option<Lines> {
    if about.size > TEXT_BYTES || about.kind != Kind::File {
        return None;
    }
    let mut raw = Vec::with_capacity(about.size as usize + 1);
    folder.file(name).ok()?.read_to_end(&mut raw).ok()?;
    lines_of(&raw)
}

// Returns: How many lines of ``a`` and ``b`` are the same ones, as Python's difflib.SequenceMatcher(None, a, b) finds
//   them.
fn matching(a: &[u64], b: &[u64]) -> usize {
    let mut places: HashMap<u64, Vec<u32>> = HashMap::new();
    for (j, line) in b.iter().enumerate() {
        places.entry(*line).or_default().push(j as u32);
    }
    if b.len() >= 200 {
        // (A line that is there very often starts no match.)
        places.retain(|_, at| at.len() <= b.len() / 100 + 1);
    }
    let a_places: Vec<&[u32]> = a
        .iter()
        .map(|x| places.get(x).map_or(&[][..], |at| at))
        .collect();
    // How long the match is that ends at each line of b, for the last line of a and for this one.
    let (mut before, mut here) = (vec![0u32; b.len() + 1], vec![0u32; b.len() + 1]);
    let (mut left, mut same) = (vec![(0, a.len(), 0, b.len())], 0);
    while let Some((a0, a1, b0, b1)) = left.pop() {
        let (mut i, mut j, mut n) = (a0, b0, 0);
        let mut set: &[u32] = &[];
        for (x, at) in a_places.iter().enumerate().take(a1).skip(a0) {
            let from = at.partition_point(|&y| (y as usize) < b0);
            let to = at.partition_point(|&y| (y as usize) < b1);
            let mine = &at[from..to];
            for &y in mine {
                let (y, k) = (y as usize, before[y as usize] + 1);
                here[y + 1] = k;
                if k as usize > n {
                    n = k as usize;
                    (i, j) = (x + 1 - n, y + 1 - n);
                }
            }
            for &y in set {
                before[y as usize + 1] = 0;
            }
            std::mem::swap(&mut before, &mut here);
            set = mine;
        }
        for &y in set {
            before[y as usize + 1] = 0;
        }
        while i > a0 && j > b0 && a[i - 1] == b[j - 1] {
            (i, j, n) = (i - 1, j - 1, n + 1);
        }
        while i + n < a1 && j + n < b1 && a[i + n] == b[j + n] {
            n += 1;
        }
        if n > 0 {
            same += n;
            if a0 < i && b0 < j {
                left.push((a0, i, b0, j));
            }
            if i + n < a1 && j + n < b1 {
                left.push((i + n, a1, j + n, b1));
            }
        }
    }
    same
}

// The files under some folders, seen again and again.
#[pyclass(module = "haskap_native.file_watch")]
struct FileWatch {
    // Each folder's name in what is said of it, where it is, and what was seen in it.
    roots: Vec<(Text, PathBuf, Files)>,
    looks: Looks,
}

// How a watch looks at its files.
#[derive(Default)]
struct Looks {
    // Whether this is its first look: what is there already is only taken in.
    first: bool,
    // How many files it has looked at this time, and whether there were too many: what is left then counts as gone.
    files: usize,
    full: bool,
    // How much text it has kept, from its first look on.
    kept: u64,
}

impl Looks {
    // Returns: What is seen of file ``name`` in ``folder``, which is as ``about`` says, and how many of its lines were
    //   added and removed since ``before`` (in the first look: what an earlier watch saw of it).
    fn at(
        &mut self,
        folder: &Folder,
        name: &OsStr,
        about: &About,
        before: Option<Seen>,
    ) -> (Seen, (usize, usize)) {
        let (now, itself) = ((about.size, about.changed), (about.ino, about.altered));
        let (mut text, mut known, mut is_new) = (None, None, true);
        if let Some(seen) = before {
            if self.first {
                known = seen
                    .knows
                    .filter(|_| seen.now == now && seen.itself == itself);
            } else {
                (text, is_new) = (seen.text, false);
            }
        }
        let fits = self.kept + about.size <= TEXT_TOTAL;
        let counts = !self.first && (is_new || text.is_some());
        if !fits && !counts {
            return (
                Seen {
                    now,
                    itself,
                    text,
                    knows: None,
                },
                (0, 0),
            );
        }
        let Some(lines) = known.unwrap_or_else(|| read(folder, name, about)) else {
            return (
                Seen {
                    now,
                    itself,
                    text,
                    knows: Some(None),
                },
                (0, 0),
            );
        };
        let changed = match &text {
            Some(old) => {
                let same = matching(old, &lines);
                (lines.len() - same, old.len() - same)
            }
            None if is_new => (lines.len(), 0),
            None => (0, 0),
        };
        if !fits {
            return (
                Seen {
                    now,
                    itself,
                    text,
                    knows: None,
                },
                changed,
            );
        }
        self.kept += about.size;
        let (text, knows) = (Some(lines.clone()), Some(Some(lines)));
        (
            Seen {
                now,
                itself,
                text,
                knows,
            },
            changed,
        )
    }

    // Looks at the files of the folder at ``path``, where ``had`` was seen last; ``tell`` is given what changed.
    // Returns: What it sees there now.
    fn over(&mut self, path: &Path, mut had: Files, tell: &mut impl FnMut(Change)) -> Files {
        let mut now = Files::with_capacity(had.len());
        // (A folder that is not there has no files.)
        let root = Folder::open(path).ok().filter(|_| !self.full);
        let mut todo = root.map(|root| Walk::new(root, Text::default()));
        let mut gone = |above: &Text, name: &Text| {
            let path = walk::within(above, name);
            tell(Change {
                path,
                how: "removed",
                size: 0,
                added: 0,
                removed: 0,
            });
        };
        let mut told = Vec::new();
        while let Some((above, folder)) = todo.as_mut().and_then(Iterator::next) {
            let Ok(folder) = folder else { continue };
            let Ok(names) = folder.list() else { continue };
            let (mut files, mut folders) = (Vec::with_capacity(names.len()), Vec::new());
            for (name, kind) in names {
                let text = walk::text(&name);
                if kind == Kind::Folder {
                    if !SKIP.iter().any(|s| text.is(s)) {
                        folders.push((text, name));
                    }
                } else if kind != Kind::Link || !folder.leads_to_folder(&name) {
                    files.push((text, name));
                }
            }
            files.sort();
            folders.sort();
            let mut before = had
                .remove(&above)
                .unwrap_or_default()
                .into_iter()
                .peekable();
            let mut here = Vec::with_capacity(files.len());
            for (text, name) in files {
                self.files += 1;
                if self.files > MAX_FILES {
                    self.full = true;
                    break;
                }
                while let Some((name, _)) = before.next_if(|(name, _)| *name < text) {
                    gone(&above, &name);
                }
                // (A pipe, a socket or a device a program keeps there is not a file it wrote.)
                let about = folder.about(&name).ok();
                let Some(about) = about.filter(|a| matches!(a.kind, Kind::File | Kind::Link))
                else {
                    continue;
                };
                let was = before
                    .next_if(|(name, _)| *name == text)
                    .map(|(_, seen)| seen);
                let is_same = |seen: &Seen| seen.now == (about.size, about.changed);
                let seen = match was {
                    Some(mut seen) if !self.first && is_same(&seen) => {
                        let itself = (about.ino, about.altered);
                        seen.knows = seen.knows.filter(|_| seen.itself == itself);
                        Seen { itself, ..seen }
                    }
                    was => {
                        let how = if was.is_some() { "changed" } else { "added" };
                        let (seen, (added, removed)) = self.at(&folder, &name, &about, was);
                        if !self.first {
                            let path = walk::within(&above, &text);
                            told.push(Change {
                                path,
                                how,
                                size: about.size,
                                added,
                                removed,
                            });
                        }
                        seen
                    }
                };
                here.push((text, seen));
            }
            before.for_each(|(name, _)| gone(&above, &name));
            for (text, name) in folders.into_iter().rev() {
                if let Some(todo) = todo.as_mut().filter(|_| !self.full) {
                    todo.push(&folder, name, walk::within(&above, &text));
                }
            }
            if !here.is_empty() {
                now.insert(above, here);
            }
            if self.full {
                break;
            }
        }
        for (above, files) in &had {
            files.iter().for_each(|(name, _)| gone(above, name));
        }
        told.into_iter().for_each(tell);
        now
    }
}

impl FileWatch {
    // Looks at every folder. Returns: What changed since the last look, the files that are gone last.
    fn look(&mut self, first: bool) -> Vec<Change> {
        (self.looks.first, self.looks.files, self.looks.full) = (first, 0, false);
        let (mut out, mut gone) = (Vec::new(), Vec::new());
        for (label, path, files) in &mut self.roots {
            let mut tell = |change: Change| {
                let path = walk::within(label, &change.path);
                let to = if change.how == "removed" {
                    &mut gone
                } else {
                    &mut out
                };
                to.push(Change { path, ..change });
            };
            *files = self.looks.over(path, std::mem::take(files), &mut tell);
        }
        gone.sort_by(|a, b| a.path.cmp(&b.path));
        out.append(&mut gone);
        out
    }
}

#[pymethods]
impl FileWatch {
    // Takes the first look at ``roots``: {a folder's name in what is said of it: where it is}, those with none left out.
    #[new]
    fn new(py: Python<'_>, roots: IndexMap<Text, Option<PathBuf>>) -> Self {
        py.detach(|| {
            let mut last = LAST.lock().unwrap_or_else(PoisonError::into_inner);
            let mut of = |path: &PathBuf| {
                let at = last.iter().position(|(p, _)| p == path)?;
                Some(last.remove(at).1)
            };
            let roots = roots.into_iter().filter_map(|(label, path)| {
                let path = path?;
                let files = of(&path).unwrap_or_default();
                Some((label, path, files))
            });
            let roots = roots.collect();
            drop(last);
            let mut watch = FileWatch {
                roots,
                looks: Looks::default(),
            };
            watch.look(true);
            watch
        })
    }

    // Returns: What changed since the last look: [{"path", "change" (added, changed or removed), "size", "lines_added",
    //   "lines_removed"}].
    fn scan<'py>(&mut self, py: Python<'py>) -> PyResult<Vec<Bound<'py, PyDict>>> {
        let changes = py.detach(|| self.look(false));
        let told = |c: Change| {
            let out = PyDict::new(py);
            out.set_item("path", c.path)?;
            out.set_item("change", c.how)?;
            out.set_item("size", c.size)?;
            out.set_item("lines_added", c.added)?;
            out.set_item("lines_removed", c.removed)?;
            Ok(out)
        };
        changes.into_iter().map(told).collect()
    }

    // Returns: The files it saw last, each with its folder's name before it.
    #[getter]
    fn seen(&self) -> Vec<Text> {
        let of = |(label, _, files): &(Text, PathBuf, Files)| -> Vec<Text> {
            let of = |(above, names): (&Text, &Vec<(Text, Seen)>)| -> Vec<Text> {
                let folder = walk::within(label, above);
                let folder = if above.is_empty() { label } else { &folder };
                names
                    .iter()
                    .map(|(name, _)| walk::within(folder, name))
                    .collect()
            };
            files.iter().flat_map(of).collect()
        };
        let mut all: Vec<Text> = self.roots.iter().flat_map(of).collect();
        all.sort();
        all
    }
}

impl Drop for FileWatch {
    // Keeps what it saw for the next watch of the same folders.
    fn drop(&mut self) {
        let lines = |files: &Files| -> usize {
            let texts = files
                .values()
                .flatten()
                .flat_map(|(_, f)| [f.text.as_ref(), f.knows.as_ref().and_then(Option::as_ref)]);
            texts.flatten().map(|t| t.len()).sum()
        };
        let mut last = LAST.lock().unwrap_or_else(PoisonError::into_inner);
        for (_, path, mut files) in self
            .roots
            .drain(..)
            .filter(|(_, _, files)| !files.is_empty())
        {
            for (_, file) in files.values_mut().flatten() {
                file.text = None;
            }
            last.retain(|(p, _)| *p != path);
            last.push((path, files));
        }
        while last.len() > FOLDERS_KEPT
            || last.iter().map(|(_, files)| lines(files)).sum::<usize>() > LINES_KEPT
        {
            last.remove(0);
        }
    }
}

// What harness/entries/signals.py takes from here.
#[pymodule(name = "file_watch")]
pub mod part {
    #[pymodule_export]
    use super::FileWatch;
}
