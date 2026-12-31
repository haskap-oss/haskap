// harness/platform/shared/native/src/entries/file_watch.rs
// Purpose: The files under some folders, seen again and again while an entry works there: what was added, changed or
//   removed since the last look, with the lines each text file gained and lost. No link is followed and no pipe or device
//   opened (walk.rs), whatever the entry puts in a folder's place meanwhile.
//   Bounded: at most MAX_FILES files are looked at, and lines kept for files of at most TEXT_BYTES, TEXT_TOTAL in all. Of
//   a line only a number that tells it from others is kept, never its text. The next watch of a folder begins with what the
//   last one ended with, so the next step in a project reads only the files written in between.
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
use crate::text_diff;
use crate::walk::{Folder, Kind, Walk, text, within};

const MAX_FILES: usize = 5000;
const TEXT_BYTES: u64 = 512 << 10;
const TEXT_TOTAL: u64 = 32 << 20;
const SKIP: [&str; 5] = [".git", "node_modules", "__pycache__", ".venv", ".haskap"];

// How many folders' last look is kept for the next watch of them, and the most lines of them all.
const FOLDERS_KEPT: usize = 4;
const LINES_KEPT: usize = 2 << 20;

type Files = HashMap<Text, Seen>;

// The last look at folders whose watch has ended ([(what the folder is called and where it is, its files)]), the latest
// last.
static LAST: Mutex<Vec<((Text, PathBuf), Files)>> = Mutex::new(Vec::new());

// What was seen of a file: its size and when it was last written, and the lines it had.
struct Seen {
    size: u64,
    changed: i128,
    // Which file it is, and when anything of it last changed, as its lines were read.
    itself: (u64, i128),
    kept: Option<Lines>,
    // Whether it was read and is no text.
    no_text: bool,
    // Which of the watch's folders it is in.
    root: usize,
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
    seen: Files,
    // In the first look: what an earlier watch of the same folders saw.
    earlier: Files,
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

impl Watch {
    // Looks at the files as they are now. Returns: What changed since the last look: the files there in the order they are
    //   gone over, then those that are gone.
    fn look(&mut self) -> Vec<Change> {
        self.looks += 1;
        let (mut out, mut files) = (Vec::new(), 0);
        'roots: for (n, (label, root)) in self.roots.clone().into_iter().enumerate() {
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
                    out.extend(self.file(&at, &name, within(&rel, &shown), n));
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
    //   pipe, a socket or a device, which is no file that was written. ``root``: which of the watch's folders it is in.
    fn file(&mut self, at: &Folder, name: &OsStr, path: Text, root: usize) -> Option<Change> {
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
        let itself = (about.ino, about.altered);
        // (In the first look nothing is told, so what an earlier watch read is as good, and what will not be kept is not
        // read.)
        let earlier = self.earlier.remove(&path).filter(|was| {
            (was.size, was.changed, was.itself) == (about.size, about.changed, itself)
        });
        let is_text = about.kind == Kind::File
            && about.size <= TEXT_BYTES
            && (self.looks > 1 || self.kept + about.size <= TEXT_TOTAL)
            && !earlier.as_ref().is_some_and(|was| was.no_text);
        let (mut added, mut removed) = (0, 0);
        let all = match earlier.and_then(|was| was.kept) {
            Some(lines) if is_text => Some(lines.all),
            _ if is_text => read(at, name),
            _ => None,
        };
        let no_text = all.is_none() && is_text;
        if let Some(all) = all {
            match &kept {
                Some(old) => {
                    let blocks = text_diff::blocks(&old.all, &all);
                    let same: usize = blocks.iter().map(|(_, _, n)| n).sum();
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
            itself,
            kept,
            no_text,
            root,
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

impl Watch {
    // Returns: A watch of ``roots`` as they are now.
    fn new(roots: Vec<(Text, PathBuf)>) -> Watch {
        let mut last = LAST.lock().unwrap_or_else(PoisonError::into_inner);
        let taken = last.extract_if(.., |(of, _)| roots.contains(of));
        let earlier = taken.flat_map(|(_, files)| files).collect();
        drop(last);
        let mut watch = Watch {
            roots,
            seen: Files::new(),
            earlier,
            looks: 0,
            kept: 0,
        };
        watch.look();
        watch.earlier = Files::new();
        watch
    }
}

impl Drop for Watch {
    // Keeps what it saw for the next watch of the same folders.
    fn drop(&mut self) {
        let mut each: Vec<Files> = self.roots.iter().map(|_| Files::new()).collect();
        for (path, was) in self.seen.drain() {
            each[was.root].insert(path, was);
        }
        let lines = |files: &Files| -> usize {
            let kept = files.values().filter_map(|was| was.kept.as_ref());
            kept.map(|lines| lines.all.len()).sum()
        };
        let mut last = LAST.lock().unwrap_or_else(PoisonError::into_inner);
        last.retain(|(of, _)| !self.roots.contains(of));
        let all = self.roots.drain(..).zip(each);
        last.extend(all.filter(|(_, files)| !files.is_empty()));
        while last.len() > FOLDERS_KEPT
            || last.iter().map(|(_, files)| lines(files)).sum::<usize>() > LINES_KEPT
        {
            last.remove(0);
        }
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
            FileWatch(Mutex::new(py.detach(|| Watch::new(roots))))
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
}
