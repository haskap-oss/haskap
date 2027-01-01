// harness/platform/shared/native/src/walk.rs
// Purpose: Goes over a folder that an agent may be changing at that very moment, each folder and file opened from the one
//   it is in and never through a link: one put in the place of a folder or file after it was listed leads nowhere.
//   A pipe or a device is never waited for.
// Used by: crews/copies.rs, entries/file_watch.rs, entries/places.rs, entries/sizes.rs, host/kept_copies.rs, host/read_before.rs,
//   host/sites.rs, runtime/plain_copy.rs, ui/previews.rs.
// (Windows opens nothing from an open folder here: there each is found by its whole path, a link told by what it is.)

use std::ffi::{OsStr, OsString};
use std::fs::File;
use std::io;
use std::path::{Component, Path, PathBuf};
use std::sync::Arc;

use pyo3::prelude::*;

use crate::files::{self, raised, shown};
use crate::py::Text;

// How many folders deep a Walk holds open what it comes back to (a program may hold no more than some hundred files open):
// it finds a deeper one again from where it began.
const HELD: usize = 32;

// How long a path the system opens may be. A folder further in is not gone into: nothing in it can be opened by its path,
// and the paths of folders put in one another for ever would take all of the memory there is.
#[cfg(unix)]
const PATH_BYTES: usize = 4096;

// What the system says of a file, never of what a link names.
pub struct About {
    pub mode: u32,
    pub size: u64,
    pub changed: i128,
    // Its status' own change (Windows: when it was made).
    pub altered: i128,
    pub ino: u64,
    pub kind: Kind,
}

#[derive(Clone, Copy, Debug, PartialEq)]
pub enum Kind {
    File,
    Folder,
    Link,
    // A pipe, a socket or a device.
    Other,
}

impl Kind {
    fn of(mode: u32) -> Kind {
        match mode & 0o170_000 {
            0o100_000 => Kind::File,
            0o040_000 => Kind::Folder,
            0o120_000 => Kind::Link,
            _ => Kind::Other,
        }
    }
}

// Returns: ``error`` of ``path`` as Python raises it.
pub fn python(error: &io::Error, path: &Path) -> PyErr {
    Python::attach(|py| raised(py, error, path))
}

// Returns: Whether ``error`` says that what was asked for is not there, or is not what it was: a link, no folder, no plain
//   file.
pub fn is_gone(error: &io::Error) -> bool {
    use io::ErrorKind::{InvalidInput, NotADirectory, NotFound};
    #[cfg(unix)]
    if error.raw_os_error() == Some(libc::ELOOP) {
        return true;
    }
    matches!(error.kind(), NotFound | NotADirectory | InvalidInput)
}

fn not_plain() -> io::Error {
    io::Error::new(io::ErrorKind::InvalidInput, "not a plain file")
}

// A folder that is held open; ``path``: where it was found, for what is said of it.
pub struct Folder {
    pub path: PathBuf,
    depth: usize,
    #[cfg(unix)]
    held: std::os::fd::OwnedFd,
}

#[cfg(unix)]
mod system {
    use super::*;
    use rustix::fs::{AtFlags, CWD, Dir, Mode, OFlags, Stat, openat, readlinkat, statat};
    use std::os::unix::ffi::{OsStrExt, OsStringExt};

    impl About {
        // (The widths of these differ from one system to another.)
        #[allow(clippy::unnecessary_cast)]
        pub fn of(m: &Stat) -> About {
            let ns = |s: i128, n: i128| s * 1_000_000_000 + n;
            let mode = m.st_mode as u32;
            About {
                mode: mode & 0o7777,
                size: m.st_size as u64,
                changed: ns(m.st_mtime as i128, m.st_mtime_nsec as i128),
                altered: ns(m.st_ctime as i128, m.st_ctime_nsec as i128),
                ino: m.st_ino as u64,
                kind: Kind::of(mode),
            }
        }
    }

    impl Folder {
        // Returns: Folder ``path``, where the walk begins. Errors: The system's.
        pub fn open(path: &Path) -> io::Result<Folder> {
            let how = OFlags::RDONLY | OFlags::DIRECTORY | OFlags::CLOEXEC;
            Ok(Folder {
                path: path.into(),
                depth: 0,
                held: openat(CWD, path, how, Mode::empty())?,
            })
        }

        // Returns: What the system says of it. Errors: The system's.
        pub fn metadata(&self) -> io::Result<std::fs::Metadata> {
            File::from(self.held.try_clone()?).metadata()
        }

        // Returns: The folder ``name`` in it. Errors: The system's; for a link, or what is no folder, too.
        pub fn folder(&self, name: &OsStr) -> io::Result<Folder> {
            let how = OFlags::RDONLY | OFlags::DIRECTORY | OFlags::NOFOLLOW | OFlags::CLOEXEC;
            Ok(Folder {
                path: self.path.join(name),
                depth: self.depth + 1,
                held: openat(&self.held, name, how, Mode::empty())?,
            })
        }

        // Returns: The plain file ``name`` in it, open to be read. Errors: The system's; for a link, or what is no
        //   plain file, too.
        pub fn file(&self, name: &OsStr) -> io::Result<File> {
            let how = OFlags::RDONLY | OFlags::NOFOLLOW | OFlags::NONBLOCK | OFlags::CLOEXEC;
            let file = File::from(openat(&self.held, name, how, Mode::empty())?);
            file.metadata()?
                .is_file()
                .then_some(file)
                .ok_or_else(not_plain)
        }

        // Returns: The names in it with what each is, in the order the system gives them. Errors: The system's.
        pub fn list(&self) -> io::Result<Vec<(OsString, Kind)>> {
            use rustix::fs::FileType;
            let mut all = Dir::new(self.held.try_clone()?)?;
            all.rewind();
            let mut out = Vec::new();
            for entry in all {
                let entry = entry?;
                let name = OsStr::from_bytes(entry.file_name().to_bytes());
                if name == "." || name == ".." {
                    continue;
                }
                let kind = match entry.file_type() {
                    FileType::RegularFile => Kind::File,
                    FileType::Directory => Kind::Folder,
                    FileType::Symlink => Kind::Link,
                    // (Some file systems do not say it here.)
                    FileType::Unknown => self.about(name).map_or(Kind::Other, |a| a.kind),
                    _ => Kind::Other,
                };
                out.push((name.to_owned(), kind));
            }
            Ok(out)
        }

        // Returns: What the system says of ``name`` in it. Errors: The system's.
        pub fn about(&self, name: &OsStr) -> io::Result<About> {
            Ok(About::of(&statat(
                &self.held,
                name,
                AtFlags::SYMLINK_NOFOLLOW,
            )?))
        }

        // Returns: Whether ``name`` in it is a folder or a link to one.
        pub fn leads_to_folder(&self, name: &OsStr) -> bool {
            let about = statat(&self.held, name, AtFlags::empty());
            about.is_ok_and(|m| About::of(&m).kind == Kind::Folder)
        }

        // Returns: What the link ``name`` in it names. Errors: The system's.
        pub fn link(&self, name: &OsStr) -> io::Result<PathBuf> {
            let to = readlinkat(&self.held, name, Vec::new())?;
            Ok(OsString::from_vec(to.into_bytes()).into())
        }

        // Moves ``name`` in it, as itself, to ``to``, where nothing is. Errors: The system's.
        pub fn hand_over(&self, name: &OsStr, to: &Path) -> io::Result<()> {
            Ok(rustix::fs::renameat(&self.held, name, CWD, to)?)
        }
    }

    impl std::os::fd::AsFd for Folder {
        fn as_fd(&self) -> std::os::fd::BorrowedFd<'_> {
            self.held.as_fd()
        }
    }
}

#[cfg(not(unix))]
mod system {
    use super::*;

    // Returns: What ``os.path``'s or os' ``call`` says of ``path``.
    fn asked<T>(
        module: &str,
        call: &str,
        path: &Path,
        read: impl FnOnce(Bound<'_, PyAny>) -> PyResult<T>,
    ) -> PyResult<T> {
        Python::attach(|py| read(py.import(module)?.call_method1(call, (path,))?))
    }

    // Returns: Whether ``path`` is a junction, which Python takes for no folder and no link.
    fn is_junction(path: &Path) -> bool {
        asked("os.path", "isjunction", path, |told| told.is_truthy()).unwrap_or(false)
    }

    impl Folder {
        pub fn open(path: &Path) -> io::Result<Folder> {
            Ok(Folder {
                path: path.into(),
                depth: 0,
            })
        }

        pub fn folder(&self, name: &OsStr) -> io::Result<Folder> {
            let path = self.path.join(name);
            if !path.symlink_metadata()?.is_dir() || is_junction(&path) {
                return Err(io::ErrorKind::NotADirectory.into());
            }
            let depth = self.depth + 1;
            Ok(Folder { path, depth })
        }

        pub fn file(&self, name: &OsStr) -> io::Result<File> {
            let path = self.path.join(name);
            if !path.symlink_metadata()?.is_file() {
                return Err(not_plain());
            }
            let file = files::open(&path)?;
            file.metadata()?
                .is_file()
                .then_some(file)
                .ok_or_else(not_plain)
        }

        pub fn list(&self) -> io::Result<Vec<(OsString, Kind)>> {
            let mut out = Vec::new();
            for entry in std::fs::read_dir(&self.path)? {
                let entry = entry?;
                let kind = match entry.file_type() {
                    Ok(k) if k.is_file() => Kind::File,
                    Ok(k) if k.is_dir() => Kind::Folder,
                    Ok(k) if k.is_symlink() => Kind::Link,
                    _ => Kind::Other,
                };
                out.push((entry.file_name(), kind));
            }
            Ok(out)
        }

        // (Which file one is, Windows tells Python alone.)
        pub fn about(&self, name: &OsStr) -> io::Result<About> {
            asked("os", "lstat", &self.path.join(name), |m| {
                let mode: u32 = m.getattr("st_mode")?.extract()?;
                Ok(About {
                    mode: mode & 0o7777,
                    size: m.getattr("st_size")?.extract()?,
                    changed: m.getattr("st_mtime_ns")?.extract()?,
                    altered: m.getattr("st_ctime_ns")?.extract()?,
                    ino: m.getattr("st_ino")?.extract()?,
                    kind: Kind::of(mode),
                })
            })
            .map_err(io::Error::other)
        }

        pub fn leads_to_folder(&self, name: &OsStr) -> bool {
            let path = self.path.join(name);
            path.is_dir() && !is_junction(&path)
        }

        pub fn link(&self, name: &OsStr) -> io::Result<PathBuf> {
            asked("os", "readlink", &self.path.join(name), |to| to.extract())
                .map_err(io::Error::other)
        }

        pub fn hand_over(&self, name: &OsStr, to: &Path) -> io::Result<()> {
            std::fs::rename(self.path.join(name), to)
        }
    }
}

impl Folder {
    // Returns: The folder that holds ``rel``, a path in this one, and its last name. Errors: folder's; InvalidInput for a
    //   path that leads out of it.
    pub fn way<'a>(&self, rel: &'a Path) -> io::Result<(Folder, &'a OsStr)> {
        let mut names = Vec::new();
        for part in rel.components() {
            match part {
                Component::Normal(name) => names.push(name),
                Component::CurDir => {}
                _ => return Err(io::ErrorKind::InvalidInput.into()),
            }
        }
        let last = names.pop().ok_or(io::ErrorKind::InvalidInput)?;
        let mut at = self.again()?;
        for name in names {
            at = at.folder(name)?;
        }
        Ok((at, last))
    }

    // Returns: Folder ``path``, where the walk begins, unless it is a link itself. Errors: The system's.
    #[cfg(unix)]
    pub fn open_itself(path: &Path) -> io::Result<Folder> {
        match (path.parent(), path.file_name()) {
            (Some(above), Some(name)) if !above.as_os_str().is_empty() => {
                Folder::open(above)?.folder(name)
            }
            _ => Folder::open(path),
        }
    }

    // Returns: Folder ``rel`` in this one ("" for itself). Errors: way's.
    pub fn at(&self, rel: &Path) -> io::Result<Folder> {
        if rel.as_os_str().is_empty() {
            return self.again();
        }
        let (above, name) = self.way(rel)?;
        above.folder(name)
    }

    // Returns: It once more.
    fn again(&self) -> io::Result<Folder> {
        Ok(Folder {
            path: self.path.clone(),
            depth: self.depth,
            #[cfg(unix)]
            held: self.held.try_clone()?,
        })
    }

    // Returns: list's, in Python's order of paths.
    pub fn sorted(&self) -> io::Result<Vec<(OsString, Kind)>> {
        let mut all = self.list()?;
        all.sort_by_cached_key(|(name, _)| Python::attach(|py| files::order(py, name)));
        Ok(all)
    }
}

// Errors: The system's own, for folder ``name`` in the one at ``above`` whose path is too long to be opened. (Windows says so
//   itself: there each is opened by its path.)
#[cfg(unix)]
fn short_enough(above: &Path, name: &OsStr) -> io::Result<()> {
    if above.as_os_str().len() + name.len() + 1 < PATH_BYTES {
        return Ok(());
    }
    Err(io::Error::from_raw_os_error(libc::ENAMETOOLONG))
}

#[cfg(not(unix))]
fn short_enough(_: &Path, _: &OsStr) -> io::Result<()> {
    Ok(())
}

// Returns: Name ``name`` as Python has it.
pub fn text(name: &OsStr) -> Text {
    match name.to_str() {
        Some(name) => name.into(),
        None => Python::attach(|py| shown(py, Path::new(name))).unwrap_or_default(),
    }
}

// Returns: ``rel``, a path with "/" as Python has it, as the system does. Errors: Python's UnicodeEncodeError for one no
//   file has.
pub fn path_of(rel: &Text) -> PyResult<PathBuf> {
    if let Ok(rel) = std::str::from_utf8(rel.as_ref()) {
        return Ok(rel.into());
    }
    let from = Path::new("x");
    let path = Python::attach(|py| files::within(py, from, rel))?;
    Ok(path.strip_prefix(from).map(Path::to_owned).unwrap_or(path))
}

pub fn within(folder: &Text, name: &Text) -> Text {
    let mut out = folder.clone();
    if !out.is_empty() {
        out.push("/");
    }
    out.push(name);
    out
}

// Where a folder that is still to be gone into is.
enum Above {
    // It is where the walk begins.
    None,
    Held(Arc<Folder>),
    // In the folder at this path, which is opened again.
    Far(PathBuf),
}

// The folders that are still to be gone into; the last put on is the next. Only those with something left to go into are
// held open, and of the deep ones (HELD) only the last.
pub struct Walk {
    todo: Vec<(Above, OsString, Text)>,
    root: Arc<Folder>,
    last: Option<Arc<Folder>>,
}

impl Walk {
    // One that begins with ``root``, called ``rel``.
    pub fn new(root: Folder, rel: Text) -> Walk {
        Walk {
            todo: vec![(Above::None, OsString::new(), rel)],
            root: Arc::new(root),
            last: None,
        }
    }

    // Has folder ``name`` in ``above``, called ``rel``, gone into.
    pub fn push(&mut self, above: &Arc<Folder>, name: OsString, rel: Text) {
        let at = if above.depth <= self.root.depth + HELD {
            Above::Held(above.clone())
        } else {
            self.last = Some(above.clone());
            Above::Far(above.path.clone())
        };
        self.todo.push((at, name, rel));
    }

    // Returns: The folder at ``path``, a deep one, no link followed on the way to it. Errors: Folder::at's.
    fn again(&mut self, path: &Path) -> io::Result<Arc<Folder>> {
        if let Some(last) = self.last.take_if(|last| last.path == path) {
            return Ok(last);
        }
        let rel = path.strip_prefix(&self.root.path);
        let rel = rel.map_err(|_| io::ErrorKind::InvalidInput)?;
        self.root.at(rel).map(Arc::new)
    }
}

impl Iterator for Walk {
    // Its path in the root, and it, or why it cannot be gone into.
    type Item = (Text, io::Result<Arc<Folder>>);

    fn next(&mut self) -> Option<Self::Item> {
        let (above, name, rel) = self.todo.pop()?;
        let at = match above {
            Above::None => Ok(self.root.clone()),
            Above::Held(above) => short_enough(&above.path, &name)
                .and_then(|()| above.folder(&name))
                .map(Arc::new),
            Above::Far(path) => self.again(&path).and_then(|above| {
                let at = short_enough(&path, &name).and_then(|()| above.folder(&name));
                self.last = Some(above);
                at.map(Arc::new)
            }),
        };
        Some((rel, at))
    }
}

// Opens files of one folder one after another: the folder of the last is held for the next.
pub struct Reader {
    root: Folder,
    last: Option<(PathBuf, Folder)>,
}

impl Reader {
    pub fn new(root: Folder) -> Reader {
        Reader { root, last: None }
    }

    // Returns: The folder it reads from, once more. Errors: Python's own OSError.
    pub fn root(&self) -> PyResult<Folder> {
        self.root.again().map_err(|e| python(&e, &self.root.path))
    }

    // Returns: The folder that holds ``rel``, and its last name. Errors: Folder::way's.
    pub fn way<'a>(&mut self, rel: &'a Path) -> io::Result<(&Folder, &'a OsStr)> {
        let name = rel.file_name().ok_or(io::ErrorKind::InvalidInput)?;
        let above = rel.parent().unwrap_or(Path::new(""));
        let at = match self.last.take() {
            Some((was, at)) if was == above => at,
            _ => self.root.at(above)?,
        };
        Ok((&self.last.insert((above.into(), at)).1, name))
    }

    // Returns: Plain file ``rel``, open to be read. Errors: way's, Folder::file's.
    pub fn file(&mut self, rel: &Path) -> io::Result<File> {
        let (at, name) = self.way(rel)?;
        at.file(name)
    }
}
