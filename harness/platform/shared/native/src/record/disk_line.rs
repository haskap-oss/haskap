// harness/platform/shared/native/src/record/disk_line.rs
// Purpose: What a run still has to get safe on the disk, done one after another beside the run: lines added to its
//   records, files written over whole. A flush can take a tenth of a second and more on a slow or busy disk, and a step
//   needs a dozen; here all that waits shares one, and only who may not go on before it is safe waits for it.
// Used by: harness/record/audit.py, harness/host/{checkpoint,graph,journal,run_files}.py.
//
// What is asked for is done in rounds: all there is by then, first every line and every new content, then the files put
// in their places in the order they were asked for. So a file is never there without the lines asked for before it. A
// round that fails is told to whoever waits next, however many went well meanwhile.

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

// What went wrong with a round, and whether one who waited was told.
struct Failed {
    code: Option<i32>,
    words: String,
    path: PathBuf,
    told: bool,
}

impl Failed {
    fn of(error: &io::Error, path: &Path) -> Failed {
        Failed {
            code: error.raw_os_error(),
            words: error.to_string(),
            path: path.into(),
            told: false,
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
    failed: Option<Failed>,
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
    // Does it all. A file that need not be written (its asker goes on without it) is left as it was where it cannot be.
    // Errors: What failed first: then every line is flushed that can be, and no file is put in its place.
    fn done(&self) -> Result<(), Failed> {
        let (mut made, mut out) = (Vec::new(), Ok(()));
        let mut went = |how: io::Result<()>, path: &Path, must: bool| {
            let fine = how.is_ok();
            if let (Err(e), true, true) = (how, must, out.is_ok()) {
                out = Err(Failed::of(&e, path));
            }
            fine
        };
        for whole in &self.wholes {
            match beside(&whole.path, &whole.data) {
                Ok((at, file)) => made.push((at, file, whole)),
                Err(e) => _ = went(Err(e), &whole.path, whole.must),
            }
        }
        let lines = self.lines.iter().map(|(_, file)| &**file);
        let all: Vec<_> = lines.chain(made.iter().map(|(_, file, _)| file)).collect();
        let mut flushed = flush_all(&all).into_iter();
        for ((path, _), how) in self.lines.iter().zip(&mut flushed) {
            went(how, path, true);
        }
        made = made
            .into_iter()
            .zip(flushed)
            .filter_map(|(one, how)| {
                let fine = went(how, &one.2.path, one.2.must);
                if !fine {
                    let _ = std::fs::remove_file(&one.0);
                }
                fine.then_some(one)
            })
            .collect();
        let mut folders: Vec<&Path> = Vec::new();
        let mut made = made.into_iter();
        while out.is_ok()
            && let Some((at, file, whole)) = made.next()
        {
            // (Closed first: Windows moves no file that is open.)
            drop(file);
            match put(&at, &whole.path) {
                Ok(()) => folders.extend(whole.path.parent().filter(|_| whole.folder)),
                Err(e) => {
                    let _ = std::fs::remove_file(&at);
                    if whole.must {
                        out = Err(Failed::of(&e, &whole.path));
                    }
                }
            }
        }
        for (at, _, _) in made {
            let _ = std::fs::remove_file(at);
        }
        folders.sort_unstable();
        folders.dedup();
        for folder in folders {
            if let (Err(e), true) = (flush_folder(folder), out.is_ok()) {
                out = Err(Failed::of(&e, folder));
            }
        }
        out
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
        let (upto, work) = {
            let mut now = self.now();
            (now.asked, std::mem::take(&mut now.work))
        };
        let out = work.done();
        let mut now = self.now();
        now.done = upto;
        match out {
            Err(failed) => now.failed = Some(failed),
            Ok(()) if now.failed.as_ref().is_some_and(|f| f.told) => now.failed = None,
            Ok(()) => (),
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

    // Returns once the first ``n`` things asked for are done, this thread doing them where no other is.
    // Errors: What a round failed with; once that was told, the next one that goes well ends it.
    fn wait(self: &Arc<Self>, n: u64) -> Result<(), (io::Error, PathBuf)> {
        let mut now = self.now();
        while now.done < n {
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
        }
        let out = match &mut now.failed {
            Some(failed) => {
                failed.told = true;
                Err((failed.error(), failed.path.clone()))
            }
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
    // Errors: The OSError of what failed, told until something asked for later was done.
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

    // What fails is told to who waits next, and leaves nothing behind.
    #[test]
    fn a_failure_is_told() {
        let (at, line) = (folder("fails"), Arc::new(Line::default()));
        whole(&line, &at.join("gone/a"), b"x", true);
        let n = whole(&line, &at.join("b"), b"y", true);
        let (e, path) = line.wait(n).unwrap_err();
        assert_eq!(
            (e.kind(), path),
            (io::ErrorKind::NotFound, at.join("gone/a"))
        );
        let n = whole(&line, &at.join("b"), b"z", true);
        line.wait(n).unwrap();
        // (One that need not be written is no failure, and what is asked for beside it is done.)
        whole(&line, &at.join("gone/optional"), b"x", false);
        let n = whole(&line, &at.join("b"), b"z", true);
        line.wait(n).unwrap();
        assert_eq!(std::fs::read(at.join("b")).unwrap(), b"z");
        assert_eq!(std::fs::read_dir(&at).unwrap().count(), 1);
        std::fs::remove_dir_all(at).unwrap();
    }
}
