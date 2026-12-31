// harness/platform/shared/native/src/record/disk_line.rs
// Purpose: What a run still has to get safe on the disk, done one after another beside the run: lines added to its
//   records, files written over whole. A flush can take a tenth of a second and more on a slow or busy disk, and a step
//   needs a dozen; here all that waits shares one, and only who may not go on before it is safe waits for it.
// Used by: harness/record/audit.py, harness/host/{checkpoint,graph,journal,run_files}.py.
//
// What is asked for is done in rounds: all there is by then, first every line and every new content, then the files put
// in their places in the order they were asked for. So a file is never there without the lines asked for before it.
//
// What fails is told to all who wait for it, and to all who wait later for as long as it is not safe:
//   * A file that could not be written is written again, whole and as a new file, with every later round, and those
//     asked for after it wait for their places behind it. Once it is there, it is safe, and nobody is told any more.
//   * Lines whose flush failed stay lost for as long as this line lasts: the system may have dropped them and call the
//     next flush of the same file good, so none proves anything. No file is put in its place from then on (the run
//     stands on the disk where it last was safe), and whoever waits is told.

use std::collections::hash_map::RandomState;
use std::fs::{File, OpenOptions};
use std::hash::BuildHasher;
use std::io::{self, Read, Seek, SeekFrom, Write};
use std::path::{Path, PathBuf};
use std::sync::{Arc, Condvar, Mutex, MutexGuard, PoisonError};
use std::time::{Duration, Instant};

use pyo3::exceptions::PyValueError;
use pyo3::prelude::*;
use pyo3::types::PyBytes;

use crate::files;

// How long a file another program holds is tried again on Windows, and how often (harness.runtime.file_lock).
const RETRY: Duration = Duration::from_secs(5);
const RETRY_EVERY: Duration = Duration::from_millis(50);

// A file that is to be written over: its new content, whether its folder is flushed after it, and whether its asker may
// not go on without it.
struct Whole {
    path: PathBuf,
    data: Vec<u8>,
    folder: bool,
    must: bool,
}

#[derive(Default)]
struct Work {
    lines: Vec<(PathBuf, Arc<File>)>,
    wholes: Vec<Whole>,
    // Whether it is done at once, and not only with what comes next.
    now: bool,
}

// What went wrong with a round, and whether lines were lost with it.
struct Failed {
    code: Option<i32>,
    words: String,
    path: PathBuf,
    lines: bool,
}

impl Failed {
    fn of(error: &io::Error, path: &Path) -> Failed {
        Failed {
            code: error.raw_os_error(),
            words: error.to_string(),
            path: path.into(),
            lines: false,
        }
    }

    // Returns: It as an error again.
    fn error(&self) -> io::Error {
        match self.code {
            Some(code) => io::Error::from_raw_os_error(code),
            None => io::Error::other(self.words.clone()),
        }
    }
}

#[derive(Default)]
struct Now {
    // How many things were asked for, and how many of them are done.
    asked: u64,
    done: u64,
    work: Work,
    // Whether a round is going on.
    busy: bool,
    // What the latest round that failed failed with (where lines were lost, the one that lost them), how many of what
    // was asked for were in it, and how many rounds have failed.
    failed: Option<Failed>,
    failed_upto: u64,
    failures: u64,
    // Whether something that failed is still to be done again, and whether lines were lost.
    again: bool,
    lost: bool,
}

#[derive(Default)]
struct Line {
    now: Mutex<Now>,
    ended: Condvar,
}

// Flushes ``file`` to the disk.
fn flush(file: &File) -> io::Result<()> {
    #[cfg(unix)]
    return rustix::fs::fsync(file).map_err(Into::into);
    #[cfg(not(unix))]
    file.sync_all()
}

// Returns: Whether ``a`` and ``b`` are one file (a record that was opened twice is flushed once).
fn same(a: &Arc<File>, b: &Arc<File>) -> bool {
    #[cfg(unix)]
    {
        use std::os::unix::fs::MetadataExt;
        if let (Ok(a), Ok(b)) = (a.metadata(), b.metadata()) {
            return (a.dev(), a.ino()) == (b.dev(), b.ino());
        }
    }
    Arc::ptr_eq(a, b)
}

// Flushes the folder ``path``, so that what was put in it by name stays there. (Windows has no such flush.)
fn flush_folder(path: &Path) -> io::Result<()> {
    if cfg!(windows) {
        return Ok(());
    }
    flush(&File::open(path)?)
}

// Puts file ``from`` in the place of ``to`` (on Windows tried again while another program holds ``to``).
fn put(from: &Path, to: &Path) -> io::Result<()> {
    let until = Instant::now() + RETRY;
    loop {
        match std::fs::rename(from, to) {
            Err(e)
                if cfg!(windows)
                    && e.kind() == io::ErrorKind::PermissionDenied
                    && Instant::now() < until =>
            {
                std::thread::sleep(RETRY_EVERY);
            }
            done => return done,
        }
    }
}

// Makes a new file of its own beside ``path``, for this person alone, holding ``data``. (Never through a link planted
//   at its name.) Returns: Its path and it.
fn beside(path: &Path, data: &[u8]) -> io::Result<(PathBuf, File)> {
    let name = path.file_name().unwrap_or_default().to_string_lossy();
    loop {
        let any = RandomState::new().hash_one(path) >> 16;
        let at = path.with_file_name(format!(".{name}.{any:012x}"));
        let mut how = OpenOptions::new();
        how.write(true).create_new(true);
        #[cfg(unix)]
        std::os::unix::fs::OpenOptionsExt::mode(&mut how, 0o600);
        let mut file = match how.open(&at) {
            Err(e) if e.kind() == io::ErrorKind::AlreadyExists => continue,
            made => made?,
        };
        if let Err(e) = file.write_all(data) {
            let _ = std::fs::remove_file(&at);
            return Err(e);
        }
        return Ok((at, file));
    }
}

// Flushes ``all`` files, at the same time: a disk makes many flushes at once nearly as fast as one.
// Returns: How each went.
fn flush_all(all: &[&File]) -> Vec<io::Result<()>> {
    let Some((first, others)) = all.split_first() else {
        return Vec::new();
    };
    std::thread::scope(|s| {
        let start = |file| {
            let how = std::thread::Builder::new();
            (file, how.spawn_scoped(s, move || flush(file)))
        };
        let others: Vec<_> = others.iter().copied().map(start).collect();
        let mut out = vec![flush(first)];
        out.extend(others.into_iter().map(|(file, thread)| {
            match thread {
                Ok(thread) => thread
                    .join()
                    .unwrap_or_else(|_| Err(io::Error::other("a flush broke off"))),
                // (Where no thread can be had, it is done in this one.)
                Err(_) => flush(file),
            }
        }));
        out
    })
}

impl Work {
    // Does it all; where lines were ``lost`` before, no more than the lines. A file that need not be written (its asker
    // goes on without it) is left as it was where it cannot be.
    // Errors: What failed first, lost lines before all else, and the files that are to be written again.
    fn done(mut self, lost: bool) -> Result<(), (Failed, Vec<Whole>)> {
        if lost {
            self.wholes.clear();
        }
        // (Each file's new one beside it, or why there is none.)
        let made: Vec<_> = self
            .wholes
            .iter()
            .map(|whole| beside(&whole.path, &whole.data))
            .collect();
        let new = made.iter().flatten().map(|(_, file)| file);
        let lines = self.lines.iter().map(|(_, file)| &**file);
        let mut flushed = flush_all(&lines.chain(new).collect::<Vec<_>>()).into_iter();
        let mut out = None;
        for ((path, _), how) in self.lines.iter().zip(&mut flushed) {
            if let (Err(e), None) = (how, &out) {
                let lines = true;
                out = Some(Failed {
                    lines,
                    ..Failed::of(&e, path)
                });
            }
        }
        let mut again = Vec::new();
        let mut placed: Vec<Whole> = Vec::new();
        for (whole, made) in self.wholes.into_iter().zip(made) {
            let how = made.and_then(|(at, file)| {
                let flushed = flushed.next().unwrap_or(Ok(()));
                // (Closed first: Windows moves no file that is open.)
                drop(file);
                // (Behind one that failed, none is put in its place.)
                let how = flushed.and_then(|()| match out {
                    None => put(&at, &whole.path).map(|()| true),
                    Some(_) => Ok(false),
                });
                if !matches!(how, Ok(true)) {
                    let _ = std::fs::remove_file(&at);
                }
                how
            });
            match how {
                Ok(true) => placed.push(whole),
                Ok(false) => again.push(whole),
                Err(e) if whole.must => {
                    out.get_or_insert_with(|| Failed::of(&e, &whole.path));
                    again.push(whole);
                }
                Err(_) => (),
            }
        }
        let mut folders: Vec<PathBuf> = placed
            .iter()
            .filter(|w| w.folder)
            .filter_map(|w| w.path.parent().map(Into::into))
            .collect();
        folders.sort_unstable();
        folders.dedup();
        for folder in folders {
            if let Err(e) = flush_folder(&folder) {
                out.get_or_insert_with(|| Failed::of(&e, &folder));
                // (Put there anew, so that the folder has something to flush again.)
                let (theirs, others) = std::mem::take(&mut placed)
                    .into_iter()
                    .partition(|w| w.folder && w.path.parent() == Some(&*folder));
                placed = others;
                again.splice(0..0, theirs);
            }
        }
        match out {
            Some(failed) => Err((failed, again)),
            None => Ok(()),
        }
    }
}

impl Line {
    fn now(&self) -> MutexGuard<'_, Now> {
        self.now.lock().unwrap_or_else(PoisonError::into_inner)
    }

    // Asks for what ``add`` puts to the work. Returns: Its number.
    fn ask(&self, add: impl FnOnce(&mut Work)) -> u64 {
        let mut now = self.now();
        now.asked += 1;
        add(&mut now.work);
        now.asked
    }

    // Asks for file ``whole.path`` to be written over, at once or with what comes next. Returns: Its number.
    fn whole(&self, whole: Whole, soon: bool) -> u64 {
        self.ask(|work| {
            work.now |= soon;
            work.wholes.retain(|w| w.path != whole.path);
            work.wholes.push(whole);
        })
    }

    // Does a round of all there is by now. (Called by who set ``busy``.)
    fn round(&self) {
        let (upto, work, lost) = {
            let mut now = self.now();
            (now.asked, std::mem::take(&mut now.work), now.lost)
        };
        let out = work.done(lost);
        let mut now = self.now();
        now.done = upto;
        now.again = false;
        if let Err((failed, mut again)) = out {
            now.failures += 1;
            now.failed_upto = upto;
            if !now.lost {
                now.lost = failed.lines;
                now.failed = Some(failed);
            }
            if !now.lost {
                // (One asked for anew meanwhile takes the place of its older content.)
                again.retain(|w| now.work.wholes.iter().all(|new| new.path != w.path));
                now.again = true;
                now.work.wholes.splice(0..0, again);
            }
        }
        self.ended.notify_all();
    }

    // Has what is to be done at once done beside its asker, unless a round is going on, which goes on with it.
    fn start(self: &Arc<Self>) {
        let mut now = self.now();
        if now.busy || !now.work.now {
            return;
        }
        now.busy = true;
        drop(now);
        let this = self.clone();
        let rounds = move || loop {
            this.round();
            let mut now = this.now();
            if !now.work.now {
                now.busy = false;
                this.ended.notify_all();
                break;
            }
        };
        if std::thread::Builder::new()
            .name("disk-line".into())
            .spawn(rounds)
            .is_err()
        {
            // (No thread to be had: the next who waits does it.)
            self.now().busy = false;
            self.ended.notify_all();
        }
    }

    // Returns once the first ``n`` things asked for are safe, this thread doing them where no other is, and again what
    // failed before.
    // Errors: What a round they were in failed with while this waited, whatever went well after it; and what is not safe
    // still.
    fn wait(self: &Arc<Self>, n: u64) -> Result<(), (io::Error, PathBuf)> {
        let mut now = self.now();
        let before = now.failures;
        let failed = loop {
            let done = now.done >= n;
            if done && now.lost || now.failures > before && n <= now.failed_upto {
                break true;
            }
            if done && !now.again {
                break false;
            }
            if now.busy {
                now = self.ended.wait(now).unwrap_or_else(PoisonError::into_inner);
                continue;
            }
            now.busy = true;
            drop(now);
            self.round();
            now = self.now();
            now.busy = false;
            self.ended.notify_all();
        };
        let out = match now.failed.as_ref().filter(|_| failed) {
            Some(failed) => Err((failed.error(), failed.path.clone())),
            None => Ok(()),
        };
        drop(now);
        // (What others asked for meanwhile.)
        self.start();
        out
    }

    fn safe(self: &Arc<Self>, py: Python<'_>, n: u64) -> PyResult<()> {
        py.detach(|| self.wait(n))
            .map_err(|(e, path)| files::raised(py, &e, &path))
    }

    // Asks for a flush of ``file`` at ``path``, whose lines are in it. Returns: Its number.
    fn wrote(&self, path: &Path, file: &Arc<File>) -> u64 {
        self.ask(|work| {
            work.now = true;
            if !work.lines.iter().any(|(_, f)| same(f, file)) {
                work.lines.push((path.into(), file.clone()));
            }
        })
    }
}

// Opens ``path`` to be read and added to, made for ``mode`` where there is none; never through a link.
fn opened(path: &Path, mode: u32) -> io::Result<File> {
    let mut how = OpenOptions::new();
    how.read(true).append(true).create(true);
    #[cfg(unix)]
    {
        use std::os::unix::fs::OpenOptionsExt;
        how.mode(mode).custom_flags(libc::O_NOFOLLOW);
    }
    #[cfg(not(unix))]
    let _ = mode;
    how.open(path)
}

// A run's disk line. All that is written through it is there for every reader at once (a file written over once its
// new content is safe); wait() returns once it is safe from a power cut as well.
#[pyclass(frozen)]
#[derive(Default)]
struct DiskLine {
    line: Arc<Line>,
}

#[pymethods]
impl DiskLine {
    #[new]
    fn new() -> Self {
        Self::default()
    }

    // Returns: Record ``path``, open to be added to (made for ``mode`` where there is none).
    // Errors: Python's own OSError, also where a link is there.
    fn open(&self, py: Python<'_>, path: PathBuf, mode: u32) -> PyResult<Record> {
        let file = py
            .detach(|| opened(&path, mode))
            .map_err(|e| files::raised(py, &e, &path))?;
        Ok(Record {
            line: self.line.clone(),
            file: Arc::new(file),
            path,
            turn: Mutex::default(),
        })
    }

    // Adds ``data``, whole lines, to file ``path`` (made where there is none, for this person alone), after a line end
    // of its own where the last line there was cut off. Returns once it is safe, or at once where ``wait`` is false.
    // Errors: Python's own OSError, also where a link is there.
    fn append(&self, py: Python<'_>, path: PathBuf, data: &[u8], wait: bool) -> PyResult<()> {
        let add = || -> io::Result<File> {
            let mut file = opened(&path, 0o600)?;
            let mut last = *b"\n";
            if file.metadata()?.len() > 0 {
                file.seek(SeekFrom::End(-1))?;
                file.read_exact(&mut last)?;
            }
            let all = [if last == *b"\n" { b"" } else { &b"\n"[..] }, data].concat();
            file.write_all(&all)?;
            Ok(file)
        };
        let added = py.detach(|| {
            let n = self.line.wrote(&path, &Arc::new(add()?));
            if !wait {
                self.line.start();
            }
            Ok(n)
        });
        let n = added.map_err(|e: io::Error| files::raised(py, &e, &path))?;
        if wait { self.line.safe(py, n) } else { Ok(()) }
    }

    // Has file ``path`` written over with ``data`` (a new file for this person alone, flushed, then put in its place), and
    // where ``folder`` is true its folder flushed. Returns at once: it is done with what is asked for beside it, or where
    // ``soon`` is false only with what is asked for next (what is asked for the same file before that takes its place).
    // Where ``must`` is false, one that cannot be written is left as it was and nobody is told.
    #[pyo3(signature = (path, data, *, folder=false, soon=true, must=true))]
    fn replace(
        &self,
        py: Python<'_>,
        path: PathBuf,
        data: &[u8],
        folder: bool,
        soon: bool,
        must: bool,
    ) {
        let whole = Whole {
            path,
            data: data.into(),
            folder,
            must,
        };
        py.detach(|| {
            self.line.whole(whole, soon);
            self.line.start();
        });
    }

    // Returns once all that was asked for is safe.
    // Errors: The OSError of what failed: told to all who wait until it was done again, and for lost lines ever after.
    fn wait(&self, py: Python<'_>) -> PyResult<()> {
        let n = py.detach(|| self.line.now().asked);
        self.line.safe(py, n)
    }
}

// A record that is kept open: lines are added to it, and it is read, whatever becomes of its name or its mode.
#[pyclass(frozen)]
struct Record {
    line: Arc<Line>,
    file: Arc<File>,
    path: PathBuf,
    // Its place in the file is one for all who read and write it.
    turn: Mutex<()>,
}

#[pymethods]
impl Record {
    // Adds ``data``, whole lines. They get safe beside the caller where ``beside``, else once it waits (DiskLine.wait).
    // Errors: Python's own OSError.
    fn append(&self, py: Python<'_>, data: &[u8], beside: bool) -> PyResult<()> {
        py.detach(|| {
            let turn = self.turn.lock().unwrap_or_else(PoisonError::into_inner);
            (&*self.file).write_all(data)?;
            drop(turn);
            self.line.wrote(&self.path, &self.file);
            if beside {
                self.line.start();
            }
            Ok(())
        })
        .map_err(|e: io::Error| files::raised(py, &e, &self.path))
    }

    // Returns: All that is in it. Errors: ValueError where that is more than ``cap``; Python's own OSError.
    fn read<'py>(&self, py: Python<'py>, cap: u64) -> PyResult<Bound<'py, PyBytes>> {
        let read = || -> io::Result<Result<Vec<u8>, u64>> {
            let _turn = self.turn.lock().unwrap_or_else(PoisonError::into_inner);
            let mut file = &*self.file;
            let size = file.metadata()?.len();
            if size > cap {
                return Ok(Err(size));
            }
            let mut out = Vec::with_capacity(size as usize);
            file.seek(SeekFrom::Start(0))?;
            file.take(size).read_to_end(&mut out)?;
            Ok(Ok(out))
        };
        match py.detach(read) {
            Ok(Ok(data)) => Ok(PyBytes::new(py, &data)),
            Ok(Err(size)) => Err(PyValueError::new_err(format!(
                "record is {size} bytes, more than {cap}"
            ))),
            Err(e) => Err(files::raised(py, &e, &self.path)),
        }
    }
}

#[pymodule(name = "disk_line")]
pub mod part {
    #[pymodule_export]
    use super::{DiskLine, Record};
}

#[cfg(test)]
mod tests {
    use super::*;

    fn folder(name: &str) -> PathBuf {
        let at = std::env::temp_dir().join(format!("disk-line-{name}-{}", std::process::id()));
        let _ = std::fs::remove_dir_all(&at);
        std::fs::create_dir_all(&at).unwrap();
        at
    }

    fn whole(line: &Arc<Line>, path: &Path, data: &[u8], soon: bool) -> u64 {
        let whole = Whole {
            path: path.into(),
            data: data.into(),
            folder: true,
            must: !path.ends_with("optional"),
        };
        let n = line.whole(whole, soon);
        line.start();
        n
    }

    // What is asked for is done without anyone waiting; what may come later is done with the next, and the newest of
    // a file's contents is the one that stays.
    #[test]
    fn it_is_done_beside_its_asker() {
        let (at, line) = (folder("beside"), Arc::new(Line::default()));
        let (a, b) = (at.join("a"), at.join("b"));
        whole(&line, &a, b"one", false);
        assert!(!a.exists());
        whole(&line, &a, b"two", false);
        let n = whole(&line, &b, b"three", true);
        let until = Instant::now() + Duration::from_secs(20);
        while line.now().done < n && Instant::now() < until {
            std::thread::sleep(Duration::from_millis(1));
        }
        assert_eq!(std::fs::read(&a).unwrap(), b"two");
        assert_eq!(std::fs::read(&b).unwrap(), b"three");
        whole(&line, &a, b"four", false);
        line.wait(n + 1).unwrap();
        assert_eq!(std::fs::read(&a).unwrap(), b"four");
        assert_eq!(std::fs::read_dir(&at).unwrap().count(), 2);
        std::fs::remove_dir_all(at).unwrap();
    }

    // Many threads at once, each waiting for its own: none goes on before its own is there.
    #[test]
    fn who_waits_finds_its_own_done() {
        let (at, line) = (folder("many"), Arc::new(Line::default()));
        std::thread::scope(|s| {
            for i in 0..8 {
                let (line, path) = (&line, at.join(i.to_string()));
                s.spawn(move || {
                    for k in 0..20 {
                        let data = format!("{i}-{k}");
                        let n = whole(line, &path, data.as_bytes(), k % 3 > 0);
                        if k % 2 > 0 {
                            line.wait(n).unwrap();
                            assert_eq!(std::fs::read_to_string(&path).unwrap(), data);
                        }
                    }
                });
            }
        });
        std::fs::remove_dir_all(at).unwrap();
    }

    // What fails is told until it was done again, holds back what was asked for after it, and leaves nothing behind.
    #[test]
    fn a_failure_is_told_until_it_was_done_again() {
        let (at, line) = (folder("fails"), Arc::new(Line::default()));
        whole(&line, &at.join("gone/a"), b"x", true);
        for data in [b"y", b"z"] {
            let n = whole(&line, &at.join("b"), data, true);
            let (e, path) = line.wait(n).unwrap_err();
            assert_eq!(
                (e.kind(), path),
                (io::ErrorKind::NotFound, at.join("gone/a"))
            );
        }
        assert_eq!(std::fs::read_dir(&at).unwrap().count(), 0);
        std::fs::create_dir(at.join("gone")).unwrap();
        line.wait(1).unwrap();
        assert_eq!(std::fs::read(at.join("gone/a")).unwrap(), b"x");
        assert_eq!(std::fs::read(at.join("b")).unwrap(), b"z");
        // (One that need not be written is no failure, and what is asked for beside it is done.)
        whole(&line, &at.join("none/optional"), b"x", false);
        let n = whole(&line, &at.join("b"), b"w", true);
        line.wait(n).unwrap();
        assert_eq!(std::fs::read(at.join("b")).unwrap(), b"w");
        assert_eq!(std::fs::read_dir(&at).unwrap().count(), 2);
        std::fs::remove_dir_all(at).unwrap();
    }

    // Lines whose flush failed (a device's always does) are told to all who wait from then on, whatever goes well after
    // them, and no file is put in its place any more.
    #[cfg(target_os = "linux")]
    #[test]
    fn lost_lines_stay_lost_for_all() {
        let (at, line) = (folder("lost"), Arc::new(Line::default()));
        let null = Arc::new(opened(Path::new("/dev/null"), 0o600).unwrap());
        let good = Arc::new(opened(&at.join("good"), 0o600).unwrap());
        let n = line.wrote(Path::new("/dev/null"), &null);
        std::thread::scope(|s| {
            for _ in 0..16 {
                s.spawn(|| {
                    for _ in 0..50 {
                        let other = line.wrote(&at.join("good"), &good);
                        assert!(line.wait(other).is_err() && line.wait(n).is_err());
                    }
                });
            }
        });
        let n = whole(&line, &at.join("b"), b"x", true);
        assert_eq!(line.wait(n).unwrap_err().1, Path::new("/dev/null"));
        assert!(!at.join("b").exists());
        std::fs::remove_dir_all(at).unwrap();
    }
}
