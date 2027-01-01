// harness/platform/shared/native/src/custom_entries/folder.rs
// Purpose: The folder of a custom entry: which files it holds (or the first that may not be there), their
//   content, its hash (kept until a file changes), a clean copy of it or of the program it is made from,
//   and where it names somebody's home folder. It is read as hostile: names, links, special files and
//   sizes are judged before anything is taken, and what cannot be read is refused.
// Used by: harness/platform/shared/native/src/lib.rs, for harness/custom_entries (folder, store, sharing, kit).
//   The limits, the names left out and the words of a refusal are folder.py's.

use std::collections::{HashMap, HashSet};
use std::fs::{self, File, Metadata};
use std::io::{self, Read, Write};
use std::path::{Component, Path, PathBuf};
use std::sync::{LazyLock, Mutex, PoisonError};

use memchr::memmem;
use pyo3::exceptions::PyOSError;
use pyo3::prelude::*;
use pyo3::types::{PyBytes, PyDict};
use sha2::{Digest, Sha256};

use crate::disk::{refused_at, set_mode};
use crate::files::{self, named};
use crate::py::Text;
use crate::pyre;

// The Python module whose limits, names and sentences these are.
const FRONT: &str = "harness.custom_entries.folder";

// Why the entry is not taken.
enum Stop {
    // File ``.1`` may not be in an entry, for the reason (folder._why) ``.0``.
    Refused(&'static str, Text),
    // The folder cannot be listed.
    Unlisted(io::Error, PathBuf),
    // The file ``.0`` (at ``.2``) cannot be read.
    Unread(Text, io::Error, PathBuf),
    // Python's own OSError for the path.
    Os(io::Error, PathBuf),
}

impl Stop {
    // Returns: It as Python raises it.
    fn raised(self, py: Python<'_>) -> PyErr {
        let made = || -> PyResult<PyErr> {
            let front = py.import(FRONT)?;
            // (Anything but the system's refusal, such as a zero byte in a name, is raised as it is.)
            let words = |error: &io::Error, path: &Path| -> PyResult<Py<PyAny>> {
                let error = files::raised(py, error, path);
                if !error.is_instance_of::<PyOSError>(py) {
                    return Err(error);
                }
                Ok(error.value(py).getattr("strerror")?.unbind())
            };
            Ok(PyErr::from_value(match self {
                Stop::Refused(why, rel) => front.call_method1("refused", (rel, why))?,
                Stop::Unlisted(e, path) => front.call_method1("_unlisted", (words(&e, &path)?,))?,
                Stop::Unread(rel, e, path) => {
                    front.call_method1("_unread", (rel, words(&e, &path)?))?
                }
                Stop::Os(e, path) => return Ok(refused_at(&e, &path)),
            }))
        };
        made().unwrap_or_else(|e| e)
    }
}

// What an entry's folder may hold (folder.py's own names of these).
struct Limits {
    ignored: HashSet<String>,
    top: HashSet<String>,
    files: usize,
    bytes: u64,
    file: u64,
    depth: usize,
}

impl Limits {
    fn now(py: Python<'_>) -> PyResult<Self> {
        let front = py.import(FRONT)?;
        Ok(Limits {
            ignored: front.getattr("IGNORED")?.extract()?,
            top: front.getattr("TOP")?.extract()?,
            files: front.getattr("MAX_FILES")?.extract()?,
            bytes: front.getattr("MAX_BYTES")?.extract()?,
            file: front.getattr("MAX_FILE")?.extract()?,
            depth: front.getattr("MAX_DEPTH")?.extract()?,
        })
    }
}

// One file of an entry: its path in the folder (with /), where it is, and what the system says of it.
struct Found {
    rel: Text,
    at: PathBuf,
    is: Metadata,
}

impl Found {
    // Returns: Whether it may be run. (Windows' listing of a folder never says so.)
    fn runs(&self) -> bool {
        mode(&self.is) & 0o111 != 0
    }
}

#[cfg(unix)]
fn mode(is: &Metadata) -> u32 {
    std::os::unix::fs::PermissionsExt::mode(&is.permissions())
}

#[cfg(not(unix))]
fn mode(_is: &Metadata) -> u32 {
    0
}

// Returns: Whether every computer allows a file called ``name`` (one part of a path).
fn allowed(name: &Text) -> bool {
    let Some(name) = name.plain() else {
        return false;
    };
    if matches!(name, "" | "." | "..")
        || pyre::len(name) > 120
        || name.ends_with([' ', '.'])
        || name.contains(|c: char| c.is_ascii_control() || "\\/:*?\"<>|".contains(c))
    {
        return false;
    }
    // (A device to Windows, whatever its ending.)
    let stem = name.split('.').next().unwrap_or(name).to_ascii_lowercase();
    let device = match stem.as_bytes() {
        b"con" | b"prn" | b"aux" | b"nul" => true,
        [b'c', b'o', b'm', n] | [b'l', b'p', b't', n] => n.is_ascii_digit(),
        _ => false,
    };
    !device && (name.is_ascii() || everywhere(name))
}

// Returns: Whether ``name`` is in its one normal form and has no character that is not seen or means
//   nothing everywhere, by the Unicode of the Python that runs; not so when it cannot be told.
fn everywhere(name: &str) -> bool {
    pyre::normal("NFC", name) == name
        && Python::attach(|py| -> PyResult<bool> {
            let of = py.import("unicodedata")?.getattr("category")?;
            for c in name.chars().filter(|c| !c.is_ascii()) {
                let kind = of.call1((c,))?;
                if matches!(kind.extract::<&str>()?, "Cf" | "Cc" | "Co" | "Cs") {
                    return Ok(false);
                }
            }
            Ok(true)
        })
        .unwrap_or(false)
}

// Returns: The files of the entry in folder ``root``, sorted by path.
// Errors: The first thing that may not be there: a link or another special file, a name not every
//   computer allows, two names that differ only by case, a file outside the folder's own layout (when
//   ``layout``), or more than the limits allow.
fn found(root: &Path, limits: &Limits, layout: bool) -> Result<Vec<Found>, Stop> {
    let mut all = Walk {
        limits,
        layout,
        out: Vec::new(),
        total: 0,
    };
    all.folder(root, &Text::default(), 0)?;
    all.out.sort_by(|a, b| a.rel.cmp(&b.rel));
    Ok(all.out)
}

struct Walk<'a> {
    limits: &'a Limits,
    layout: bool,
    out: Vec<Found>,
    total: u64,
}

impl Walk<'_> {
    fn folder(&mut self, d: &Path, rel: &Text, depth: usize) -> Result<(), Stop> {
        if depth > self.limits.depth {
            return Err(Stop::Refused("size", rel.clone()));
        }
        let unlisted = |e| Stop::Unlisted(e, d.into());
        let mut rows = Vec::new();
        for row in fs::read_dir(d).map_err(unlisted)? {
            let row = row.map_err(unlisted)?;
            rows.push((named(&row.file_name()), row));
        }
        rows.sort_by(|a, b| a.0.cmp(&b.0));
        // (Two paths differ only by case when their folders are one and their names do.)
        let mut seen: HashSet<String> = HashSet::with_capacity(rows.len());
        for (name, row) in rows {
            let plain = name.plain().unwrap_or("");
            if self.limits.ignored.contains(plain) {
                continue;
            }
            let mut path = rel.clone();
            path.push(&name);
            if !allowed(&name) || !seen.insert(pyre::casefold(plain)) {
                return Err(Stop::Refused("name", path));
            }
            let at = row.path();
            let is = match fs::symlink_metadata(&at) {
                Ok(is) => is,
                Err(e) => return Err(Stop::Os(e, at)),
            };
            let outside = self.layout && depth == 0;
            if outside && !self.limits.top.contains(plain) {
                return Err(Stop::Refused("layout", path));
            }
            if is.is_dir() {
                path.push("/");
                self.folder(&at, &path, depth + 1)?;
                continue;
            }
            if !is.is_file() {
                return Err(Stop::Refused("link", path));
            }
            if outside && matches!(plain, "tool" | "adapter" | "tests") {
                return Err(Stop::Refused("layout", path));
            }
            self.total = self.total.saturating_add(is.len());
            if is.len() > self.limits.file || self.total > self.limits.bytes {
                return Err(Stop::Refused("size", path));
            }
            if self.out.len() == self.limits.files {
                return Err(Stop::Refused("size", path));
            }
            self.out.push(Found { rel: path, at, is });
        }
        Ok(())
    }
}

// Returns: The file at ``path`` (``rel`` in its entry) open to be read, without following a link.
// Errors: One that is no plain file, or cannot be opened.
fn opened(path: &Path, rel: &Text) -> Result<File, Stop> {
    let unread = |e| Stop::Unread(rel.clone(), e, path.into());
    let file = files::open(path).map_err(unread)?;
    let is = file.metadata().map_err(unread)?;
    if is.is_dir() {
        // (What Python says of a folder opened as a file.)
        #[cfg(unix)]
        return Err(unread(io::Error::from_raw_os_error(libc::EISDIR)));
    }
    if !is.is_file() {
        return Err(Stop::Refused("link", rel.clone()));
    }
    Ok(file)
}

// Gives the bytes of the file at ``path`` to ``each``, piece after piece.
// Errors: As opened, ``each``'s own, and one that has more than ``most`` bytes.
fn pieces(
    path: &Path,
    rel: &Text,
    most: u64,
    buffer: &mut [u8],
    mut each: impl FnMut(&[u8]) -> Result<(), Stop>,
) -> Result<(), Stop> {
    let mut file = opened(path, rel)?;
    let mut left = most;
    loop {
        let n = match file.read(buffer) {
            Ok(0) => return Ok(()),
            Ok(n) => n,
            Err(e) if e.kind() == io::ErrorKind::Interrupted => continue,
            Err(e) => return Err(Stop::Unread(rel.clone(), e, path.into())),
        };
        left = left
            .checked_sub(n as u64)
            .ok_or_else(|| Stop::Refused("size", rel.clone()))?;
        each(&buffer[..n])?;
    }
}

// Returns: The bytes of the file at ``path``. Errors: As pieces.
fn content(path: &Path, rel: &Text, most: u64) -> Result<Vec<u8>, Stop> {
    let mut file = opened(path, rel)?.take(most.saturating_add(1));
    let mut out = Vec::new();
    file.read_to_end(&mut out)
        .map_err(|e| Stop::Unread(rel.clone(), e, path.into()))?;
    if out.len() as u64 > most {
        return Err(Stop::Refused("size", rel.clone()));
    }
    Ok(out)
}

fn buffer() -> Vec<u8> {
    vec![0; 1 << 17]
}

// Returns: The sha256 of the content of each of ``rows``.
fn hashed(rows: &[Found], limits: &Limits) -> Result<Vec<String>, Stop> {
    let mut buffer = buffer();
    let each = |f: &Found| {
        let mut sum = Sha256::new();
        pieces(&f.at, &f.rel, limits.file, &mut buffer, |b| {
            sum.update(b);
            Ok(())
        })?;
        Ok(hex(sum))
    };
    rows.iter().map(each).collect()
}

fn hex(sum: Sha256) -> String {
    use std::fmt::Write;
    let mut out = String::with_capacity(64);
    for b in sum.finalize() {
        let _ = write!(out, "{b:02x}");
    }
    out
}

// Returns: The hash of an entry: every path, whether it may be run and its content.
fn summed(rows: &[Found], limits: &Limits) -> Result<String, Stop> {
    let mut sum = Sha256::new();
    sum.update(b"haskap-custom-entry/1\n");
    for (f, sha) in rows.iter().zip(hashed(rows, limits)?) {
        sum.update(&f.rel);
        sum.update(if f.runs() { "\0exec\0" } else { "\0file\0" });
        sum.update(sha);
        sum.update("\n");
    }
    Ok(hex(sum))
}

// What tells that a file changed: its path, whether it may be run, its size, when it was written and
// changed (or made, on Windows), and which file it is.
type Mark = (Text, bool, u64, i128, i128, u64);

#[cfg(unix)]
fn mark(f: &Found) -> Mark {
    use std::os::unix::fs::MetadataExt;
    let at = |s: i64, n: i64| i128::from(s) * 1_000_000_000 + i128::from(n);
    let (is, rel) = (&f.is, f.rel.clone());
    let (written, changed) = (
        at(is.mtime(), is.mtime_nsec()),
        at(is.ctime(), is.ctime_nsec()),
    );
    (rel, f.runs(), is.len(), written, changed, is.ino())
}

#[cfg(not(unix))]
fn mark(f: &Found) -> Mark {
    let at = |t: io::Result<std::time::SystemTime>| {
        let since = t.ok()?.duration_since(std::time::UNIX_EPOCH).ok()?;
        i128::try_from(since.as_nanos()).ok()
    };
    // (Python knows a file by its number there; Rust's own library does not yet.)
    let own = Python::attach(|py| -> PyResult<u64> {
        let is = py
            .import("os")?
            .call_method1("lstat", (f.at.as_os_str(),))?;
        is.getattr("st_ino")?.extract()
    });
    (
        f.rel.clone(),
        f.runs(),
        f.is.len(),
        at(f.is.modified()).unwrap_or_default(),
        at(f.is.created()).unwrap_or_default(),
        own.unwrap_or_default(),
    )
}

// Returns: ``nanoseconds`` since 1970 as Python's st_mtime has them.
fn seconds(nanoseconds: i128) -> f64 {
    let whole = nanoseconds.div_euclid(1_000_000_000);
    let part = nanoseconds.rem_euclid(1_000_000_000);
    whole as f64 + 1e-9 * part as f64
}

// Runs ``work`` on the files of the entry in ``root`` without holding Python back. Errors: As found, raised.
fn with<T: Send>(
    py: Python<'_>,
    root: &Path,
    layout: bool,
    work: impl FnOnce(Vec<Found>, &Limits) -> Result<T, Stop> + Send,
) -> PyResult<T> {
    let limits = Limits::now(py)?;
    py.detach(|| work(found(root, &limits, layout)?, &limits))
        .map_err(|stop| stop.raised(py))
}

#[pyfunction]
fn name_ok(name: Text) -> bool {
    allowed(&name)
}

// Returns: The files of the entry in ``root``, sorted: (path, whether it may be run, size).
#[pyfunction]
#[pyo3(name = "files")]
fn listed(py: Python<'_>, root: PathBuf, layout: bool) -> PyResult<Vec<(Text, bool, u64)>> {
    with(py, &root, layout, |rows, _| {
        let row = |f: Found| (f.rel.clone(), f.runs(), f.is.len());
        Ok(rows.into_iter().map(row).collect())
    })
}

// Returns: When a file of the entry in ``root`` was last written or changed (0.0 for an empty folder).
#[pyfunction]
fn touched(py: Python<'_>, root: PathBuf) -> PyResult<f64> {
    with(py, &root, true, |rows, _| {
        let last = rows
            .iter()
            .map(mark)
            .map(|m| seconds(m.3).max(seconds(m.4)));
        Ok(last.reduce(f64::max).unwrap_or(0.0))
    })
}

// Returns: The content of file ``rel`` of the entry in ``root``. Errors: Python's, as folder.py's read.
pub fn whole(py: Python<'_>, root: &Path, rel: &str) -> PyResult<Vec<u8>> {
    let (most, path, rel) = (Limits::now(py)?.file, root.join(rel), Text::from(rel));
    py.detach(|| content(&path, &rel, most))
        .map_err(|stop| stop.raised(py))
}

// Returns: The bytes of the file at ``path``, ``rel`` in its entry.
#[pyfunction]
fn read<'py>(py: Python<'py>, path: PathBuf, rel: Text) -> PyResult<Bound<'py, PyBytes>> {
    let most = Limits::now(py)?.file;
    let data = py
        .detach(|| content(&path, &rel, most))
        .map_err(|stop| stop.raised(py))?;
    Ok(PyBytes::new(py, &data))
}

// Returns: {path: (whether it may be run, sha256 of its content)} of the entry in ``root``.
#[pyfunction]
fn listing(py: Python<'_>, root: PathBuf) -> PyResult<Bound<'_, PyDict>> {
    let (rows, sums) = with(py, &root, true, |rows, limits| {
        let sums = hashed(&rows, limits)?;
        Ok((rows, sums))
    })?;
    let out = PyDict::new(py);
    for (f, sha) in rows.iter().zip(sums) {
        out.set_item(&f.rel, (f.runs(), sha))?;
    }
    Ok(out)
}

#[pyfunction]
fn digest(py: Python<'_>, root: PathBuf) -> PyResult<String> {
    with(py, &root, true, |rows, limits| summed(&rows, limits))
}

// The last hash of each folder by what the system says of its files.
type Hashed = HashMap<PathBuf, (Vec<Mark>, String)>;
static HASHED: LazyLock<Mutex<Hashed>> = LazyLock::new(Mutex::default);

// Returns: The hash of the entry in ``root``, read again only when a file changed since the last time.
#[pyfunction]
fn quick_digest(py: Python<'_>, root: PathBuf) -> PyResult<String> {
    with(py, &root, true, |rows, limits| {
        let kept = || HASHED.lock().unwrap_or_else(PoisonError::into_inner);
        let marks: Vec<Mark> = rows.iter().map(mark).collect();
        if let Some((was, digest)) = kept().get(&root)
            && *was == marks
        {
            return Ok(digest.clone());
        }
        let digest = summed(&rows, limits)?;
        let mut kept = kept();
        if kept.len() > 256 {
            kept.clear();
        }
        kept.insert(root.clone(), (marks, digest.clone()));
        Ok(digest)
    })
}

// Opens the new file ``to``, making its folders: 0755 when it may be run (``runs``), else 0644.
// Errors: OSError when it is there already or cannot be made.
fn made(to: &Path, runs: bool) -> Result<File, Stop> {
    if let Some(folder) = to.parent() {
        fs::create_dir_all(folder).map_err(|e| Stop::Os(e, folder.into()))?;
    }
    let mut how = fs::OpenOptions::new();
    how.write(true).create_new(true);
    let bits = if runs { 0o755 } else { 0o644 };
    #[cfg(unix)]
    {
        use std::os::unix::fs::OpenOptionsExt;
        how.mode(bits).custom_flags(libc::O_NOFOLLOW);
    }
    let file = how.open(to).map_err(|e| Stop::Os(e, to.into()))?;
    let _ = set_mode(&file, bits);
    Ok(file)
}

// Writes ``data`` to the new file ``to``, making its folders.
#[pyfunction]
fn write(py: Python<'_>, to: PathBuf, data: &[u8], runs: bool) -> PyResult<()> {
    py.detach(|| {
        made(&to, runs)?
            .write_all(data)
            .map_err(|e| Stop::Os(e, to.clone()))
    })
    .map_err(|stop| stop.raised(py))
}

// Copies the entry in ``root`` to ``to`` (made here, for the person alone).
#[pyfunction]
fn copy(py: Python<'_>, root: PathBuf, to: PathBuf) -> PyResult<()> {
    with(py, &root, true, |rows, limits| {
        let os = |e| Stop::Os(e, to.clone());
        #[cfg_attr(not(unix), allow(unused_mut))]
        let mut how = fs::DirBuilder::new();
        #[cfg(unix)]
        std::os::unix::fs::DirBuilderExt::mode(&mut how, 0o700);
        if let Err(e) = how.create(&to) {
            match to.parent() {
                Some(above) if e.kind() == io::ErrorKind::NotFound => {
                    fs::create_dir_all(above).map_err(|e| Stop::Os(e, above.into()))?;
                    how.create(&to).map_err(os)?;
                }
                _ => return Err(os(e)),
            }
        }
        let mut buffer = buffer();
        for f in &rows {
            // (Sound text all of it, else found would have refused it.)
            let to = to.join(f.rel.plain().unwrap_or(""));
            let mut new: Option<File> = None;
            pieces(&f.at, &f.rel, limits.file, &mut buffer, |b| {
                let file = match &mut new {
                    Some(file) => file,
                    None => new.insert(made(&to, f.runs())?),
                };
                file.write_all(b).map_err(|e| Stop::Os(e, to.clone()))
            })?;
            if new.is_none() {
                made(&to, f.runs())?;
            }
        }
        Ok(())
    })
}

// Returns: The names in ``root`` an entry's folder can have (folder.SLUG), of folders that are no links, sorted.
#[pyfunction]
fn slugs(root: PathBuf) -> Vec<String> {
    let Ok(rows) = fs::read_dir(root) else {
        return Vec::new();
    };
    let own = |row: fs::DirEntry| {
        let name = row.file_name().into_string().ok()?;
        // (As Python's $ has it, a line break at its end is let pass.)
        let slug = name.strip_suffix('\n').unwrap_or(&name).as_bytes();
        let plain = |b: &u8| b.is_ascii_lowercase() || b.is_ascii_digit();
        let is = (2..=48).contains(&slug.len())
            && plain(&slug[0])
            && slug.iter().all(|b| plain(b) || *b == b'-');
        (is && row.file_type().is_ok_and(|t| t.is_dir())).then_some(name)
    };
    let mut out: Vec<String> = rows.flatten().filter_map(own).collect();
    out.sort();
    out
}

// Someone's home folder in a text, and whose it is.
static HOME: pyre::Lazy = LazyLock::new(|| {
    pyre::Re::new(
        r#"(/home/|/Users/|[A-Za-z]:\\+Users\\+)([^/\\\s\"'<>]+)"#,
        "",
    )
});
// Whose home folder may be named: nobody's.
const NOBODY: [&str; 8] = [
    "user", "you", "me", "name", "username", "example", "alice", "bob",
];

// Returns: The number of the first line of ``text`` that has one of ``homes``, or whose first home folder is
//   somebody's.
fn personal(text: &str, homes: &[memmem::Finder<'_>]) -> Option<usize> {
    let bytes = text.as_bytes();
    let line = |at: usize| memchr::memchr_iter(b'\n', &bytes[..at]).count() + 1;
    let own = homes.iter().filter_map(|h| h.find(bytes)).min().map(line);
    let mut last = 0;
    let mut somebodys = None;
    if memmem::find(bytes, b"/home/").is_some() || memmem::find(bytes, b"Users").is_some() {
        for home in HOME.all(text) {
            let n = line(home.span().0);
            // (Only a line's first one is looked at.)
            if n != last && !NOBODY.contains(&home.text(2).to_ascii_lowercase().as_str()) {
                somebodys = Some(n);
                break;
            }
            last = n;
        }
    }
    own.into_iter().chain(somebodys).min()
}

// Returns: Where the entry in ``root`` names one of ``homes`` or somebody's home folder: [(file, line)], the first
//   line of each file that does.
#[pyfunction]
fn personal_paths(py: Python<'_>, root: PathBuf, homes: Vec<Text>) -> PyResult<Vec<(Text, usize)>> {
    with(py, &root, true, |rows, limits| {
        // (A line never has a home folder with a line break in its name.)
        let homes: Vec<_> = homes
            .iter()
            .filter(|h| !h.contains("\n"))
            .map(memmem::Finder::new)
            .collect();
        let mut out = Vec::new();
        for f in rows {
            let data = content(&f.at, &f.rel, limits.file)?;
            if let Some(n) = personal(&String::from_utf8_lossy(&data), &homes) {
                out.push((f.rel, n));
            }
        }
        Ok(out)
    })
}

// Files that hold a person's secrets, whatever program they are beside, by how they end.
const SECRET: [&str; 12] = [
    ".env",
    ".pem",
    ".key",
    ".p12",
    ".pfx",
    ".keystore",
    "id_rsa",
    "id_ed25519",
    "credentials.json",
    ".netrc",
    ".npmrc",
    ".pypirc",
];

fn is_secret(name: &str) -> bool {
    let low = pyre::lower(name);
    low.starts_with(".env") || SECRET.iter().any(|end| low.ends_with(end))
}

// Returns: Whether a file called ``name`` is one that usually holds a secret.
#[pyfunction]
fn secret_name(name: Text) -> bool {
    is_secret(&name.seen())
}

// Adds the files of the program in folder ``d`` (``rel`` in it) to ``out``: a folder's own files first, then
//   those of the folders in it, both by name; no link to a folder, none of ``ignored``; what cannot be listed is
//   passed over. Stops when there are more than ``most``.
fn program(
    d: &Path,
    rel: &Path,
    ignored: &HashSet<String>,
    most: usize,
    depth: usize,
    out: &mut Vec<PathBuf>,
) {
    let Ok(rows) = fs::read_dir(d) else {
        return;
    };
    let (mut inner, mut own) = (Vec::new(), Vec::new());
    for row in rows {
        // (As Python's walk: a folder whose listing breaks off is passed over whole.)
        let Ok(row) = row else { return };
        let name = row.file_name();
        if name.to_str().is_some_and(|n| ignored.contains(n)) {
            continue;
        }
        let link = row.file_type().is_ok_and(|t| t.is_symlink());
        if fs::metadata(row.path()).is_ok_and(|is| is.is_dir()) {
            if !link {
                inner.push((named(&name), name));
            }
        } else {
            own.push((named(&name), name));
        }
    }
    inner.sort();
    own.sort();
    out.extend(own.into_iter().map(|(_, name)| rel.join(name)));
    for (_, name) in inner {
        if out.len() > most || depth == 0 {
            return;
        }
        program(
            &d.join(&name),
            &rel.join(&name),
            ignored,
            most,
            depth - 1,
            out,
        );
    }
}

// Copies the program in ``from`` to ``to``: plain files alone (``only`` these when given), no link, no file that
//   usually holds a secret, none a tool leaves behind.
// Returns: How many files were copied, or None when they are more than ``most`` or have more than ``most_bytes``.
#[pyfunction]
fn copy_program(
    py: Python<'_>,
    from: PathBuf,
    to: PathBuf,
    only: Option<Vec<PathBuf>>,
    most: usize,
    most_bytes: u64,
) -> PyResult<Option<usize>> {
    let ignored = Limits::now(py)?.ignored;
    let work = || -> Result<Option<usize>, Stop> {
        let only = only.unwrap_or_else(|| {
            let mut out = Vec::new();
            // (Deeper than any path the system takes.)
            program(&from, Path::new(""), &ignored, most, 4096, &mut out);
            out
        });
        let (mut n, mut size) = (0, 0u64);
        for rel in only {
            // (Parted and put together again, as Python's paths are: no slash stays at an end.)
            let at: PathBuf = from.join(&rel).components().collect();
            let Ok(is) = fs::symlink_metadata(&at) else {
                continue;
            };
            let name = match at.components().next_back() {
                Some(Component::Normal(name)) => named(name),
                _ => Text::default(),
            };
            let linked =
                |p: &Path| fs::symlink_metadata(p).is_ok_and(|is| is.file_type().is_symlink());
            let mut above = at.ancestors().skip(1);
            if !is.is_file()
                || is_secret(&name.seen())
                || above
                    .by_ref()
                    .take_while(|p| *p != from && p.starts_with(&from))
                    .any(linked)
            {
                continue;
            }
            n += 1;
            size = size.saturating_add(is.len());
            if n > most || size > most_bytes {
                return Ok(None);
            }
            let new: PathBuf = to.join(&rel).components().collect();
            if let Some(folder) = new.parent() {
                fs::create_dir_all(folder).map_err(|e| Stop::Os(e, folder.into()))?;
            }
            let mut old = files::open(&at).map_err(|e| Stop::Os(e, at.clone()))?;
            let os = |e| Stop::Os(e, new.clone());
            let mut file = File::create(&new).map_err(os)?;
            io::copy(&mut old, &mut file).map_err(os)?;
            let runs = mode(&is) & 0o100 != 0;
            set_mode(&file, if runs { 0o755 } else { 0o644 }).map_err(os)?;
        }
        Ok(Some(n))
    };
    py.detach(work).map_err(|stop| stop.raised(py))
}

// What the modules of harness/custom_entries call.
#[pymodule(name = "custom_entry_folder")]
pub mod part {
    #[pymodule_export]
    use super::{
        copy, copy_program, digest, listed, listing, name_ok, personal_paths, quick_digest, read,
        secret_name, slugs, touched, write,
    };
}
