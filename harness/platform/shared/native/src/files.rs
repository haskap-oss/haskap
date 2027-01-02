// harness/platform/shared/native/src/files.rs
// Purpose: Haskap's files as its Python reads them: the same bytes, the same refusals (the error Python's own
//   call gives, its class and words with it), the order Python lists a folder in. What is given ``py`` lets Python go on
//   while the disk is asked: one that does not answer holds up who asked, not all of Haskap.
// Used by: the parts in record/ and host/ that read files.

use std::fs::{File, OpenOptions};
use std::io::{self, Read};
use std::path::{Path, PathBuf};

use pyo3::exceptions::{PyFileExistsError, PyOSError, PyPermissionError, PyValueError};
use pyo3::prelude::*;
use pyo3::types::PyBytes;

use crate::py::Text;
use crate::val::{Dict, Val};

// The most read of a run artifact: far above any real run's, low enough that a planted multi-GB file cannot
// take the UI's memory with it (harness.record.jsonl.MAX_ARTIFACT).
pub const MAX_ARTIFACT: u64 = 128 << 20;

// Returns: ``error`` of ``path`` as Python raises it: OSError(errno, its words, the path), of the class its
//   number has.
pub fn raised(py: Python<'_>, error: &io::Error, path: &Path) -> PyErr {
    let Some(code) = error.raw_os_error() else {
        // (A path no system call takes: one with a zero byte in it.)
        return match error.kind() {
            io::ErrorKind::InvalidInput => {
                PyValueError::new_err("open: embedded null character in path")
            }
            io::ErrorKind::AlreadyExists => PyFileExistsError::new_err(error.to_string()),
            _ => PyOSError::new_err(error.to_string()),
        };
    };
    let made = || {
        let os = py.get_type::<PyOSError>();
        if cfg!(windows) {
            let words = py.import("ctypes")?.call_method1("FormatError", (code,))?;
            return os.call1((0, words, path.as_os_str(), code));
        }
        let words = py.import("os")?.call_method1("strerror", (code,))?;
        os.call1((code, words, path.as_os_str()))
    };
    made().map_or_else(|e: PyErr| e, PyErr::from_value)
}

// Returns: ``error`` as Python raises it of a file that is open: without the file's name.
pub fn unnamed(py: Python<'_>, error: &io::Error) -> PyErr {
    let named = raised(py, error, Path::new(""));
    let args = || {
        named
            .value(py)
            .getattr("args")?
            .extract::<(Py<PyAny>, Py<PyAny>)>()
    };
    args().map_or(named.clone_ref(py), PyOSError::new_err)
}

// Returns: ``path`` as Python's str() of a Path has it, a name that is no text with its halves in it.
pub fn shown(py: Python<'_>, path: &Path) -> PyResult<Text> {
    match path.to_str() {
        Some(text) => Ok(text.into()),
        None => path.as_os_str().into_pyobject(py)?.extract(),
    }
}

// Returns: The name ``name`` as Python has it: on Linux and macOS a byte that is no text as the half of a pair.
pub fn named(name: &std::ffi::OsStr) -> Text {
    let raw = name.as_encoded_bytes();
    if cfg!(windows) || std::str::from_utf8(raw).is_ok() {
        return Text::part(raw);
    }
    let mut out = Text::default();
    for chunk in raw.utf8_chunks() {
        out.push(chunk.valid());
        for b in chunk.invalid() {
            // (U+DC00 and the byte, in UTF-8's own way.)
            out.push([0xED, 0xB0 | (b >> 6), 0x80 | (b & 0x3F)]);
        }
    }
    out
}

// Returns: File ``path`` open to be read: never through a link, never one that waits.
pub fn open(path: &Path) -> io::Result<File> {
    let mut how = OpenOptions::new();
    how.read(true);
    #[cfg(unix)]
    std::os::unix::fs::OpenOptionsExt::custom_flags(&mut how, libc::O_NOFOLLOW | libc::O_NONBLOCK);
    how.open(path)
}

// Returns: File ``path`` (or the one a link there names) open to be read, at once: a named pipe or a device in its place is
//   an error, where opening one to read waits until somebody writes.
pub fn regular(path: &Path) -> io::Result<File> {
    let mut how = OpenOptions::new();
    how.read(true);
    #[cfg(unix)]
    std::os::unix::fs::OpenOptionsExt::custom_flags(&mut how, libc::O_NONBLOCK);
    let file = how.open(path)?;
    let about = file.metadata()?;
    if about.is_file() {
        return Ok(file);
    }
    #[cfg(unix)]
    if about.is_dir() {
        return Err(io::Error::from_raw_os_error(libc::EISDIR));
    }
    Err(io::Error::other("it is no regular file"))
}

// Returns: The bytes of file ``path``. Errors: regular's.
pub fn bytes(path: &Path) -> io::Result<Vec<u8>> {
    let mut file = regular(path)?;
    let mut data = Vec::with_capacity(file.metadata()?.len() as usize + 1);
    file.read_to_end(&mut data)?;
    Ok(data)
}

// Returns: The bytes of file ``path``; on Windows as Python reads one that another program may just be replacing
//   (harness.runtime.file_lock.read_bytes).
// Errors: Python's own OSError.
pub fn whole(py: Python<'_>, path: &Path) -> PyResult<Vec<u8>> {
    if cfg!(windows) {
        let lock = py.import("harness.runtime.file_lock")?;
        return lock.call_method1("read_bytes", (path,))?.extract();
    }
    py.detach(|| bytes(path)).map_err(|e| raised(py, &e, path))
}

// Reads a run artifact the way the host must read files agents could have written: never through a symlink,
//   never from a FIFO or device, never more than ``cap`` bytes.
// Errors: FileNotFoundError when absent; OSError for a symlink or anything that is not a regular file;
//   ValueError when larger than ``cap`` (or it grew past ``cap`` while read); PermissionError when
//   access stays refused.
// Side effects: On PermissionError for a file under one of the harness's roots, restores owner access once
//   (harness.record.reclaim.after_denied) and tries again.
pub fn artifact(py: Python<'_>, path: &Path, cap: u64) -> PyResult<Vec<u8>> {
    let file = match py.detach(|| open(path)) {
        Ok(file) => file,
        Err(e) => {
            let error = raised(py, &e, path);
            let denied = error.is_instance_of::<PyPermissionError>(py);
            if !denied
                || !py
                    .import("harness.record.reclaim")?
                    .call_method1("after_denied", (path,))?
                    .is_truthy()?
            {
                return Err(error);
            }
            py.detach(|| open(path)).map_err(|e| raised(py, &e, path))?
        }
    };
    let told = |words: &str, error: fn(Py<PyAny>) -> PyErr| -> PyErr {
        let made = || -> PyResult<Py<PyAny>> {
            let mut text = shown(py, path)?;
            text.push(words);
            Ok(text.into_pyobject(py)?.into_any().unbind())
        };
        made().map_or_else(|e| e, error)
    };
    // (All of it in one go: closing the file can wait for the disk too.)
    let read = py.detach(move || {
        let about = file.metadata().map_err(|e| (e, true))?;
        let mut data = Vec::new();
        if about.is_file() && about.len() <= cap {
            data.reserve(about.len() as usize + 1);
            file.take(cap + 1)
                .read_to_end(&mut data)
                .map_err(|e| (e, false))?;
        }
        Ok((about, data))
    });
    let (about, data) = read.map_err(|(e, named): (std::io::Error, bool)| match named {
        true => raised(py, &e, path),
        false => unnamed(py, &e),
    })?;
    if !about.is_file() {
        return Err(told(" is not a regular file", PyOSError::new_err));
    }
    if about.len() > cap {
        let words = format!(" is {} bytes, more than {cap}", about.len());
        return Err(told(&words, PyValueError::new_err));
    }
    if data.len() as u64 > cap {
        return Err(told(
            &format!(" grew past {cap} bytes"),
            PyValueError::new_err,
        ));
    }
    Ok(data)
}

// Returns: The sha256 of file ``path``. Errors: The file's.
pub fn sha(py: Python<'_>, path: &Path) -> PyResult<Text> {
    let digest = py.import("hashlib")?.call_method0("sha256")?;
    let mut file = py
        .detach(|| File::open(path))
        .map_err(|e| raised(py, &e, path))?;
    let mut piece = vec![0; 1 << 20];
    let mut all = || {
        loop {
            let n = py
                .detach(|| file.read(&mut piece))
                .map_err(|e| raised(py, &e, path))?;
            if n == 0 {
                return digest.call_method0("hexdigest")?.extract();
            }
            digest.call_method1("update", (PyBytes::new(py, &piece[..n]),))?;
        }
    };
    let sha = all();
    // (Closing it can wait for the disk too.)
    py.detach(|| drop(file));
    sha
}

// Returns: The JSON file ``path`` holds, None where it cannot be read, is none or is nested too deep. (What Python's
//   ``json.loads(file_lock.read_text(path, encoding="utf-8"))`` gives without its OSError and ValueError.)
// Errors: Python's own others.
pub fn json(path: &Path) -> PyResult<Option<Val>> {
    let read = match cfg!(windows) {
        true => Python::attach(|py| whole(py, path)).ok(),
        false => bytes(path).ok(),
    };
    let Some(data) = read else {
        return Ok(None);
    };
    match std::str::from_utf8(&data) {
        Ok(text) => crate::val::loaded(text.as_bytes()),
        Err(_) => Ok(None),
    }
}

// Returns: The JSON object ``path`` holds, an empty one where there is none.
pub fn json_dict(path: &Path) -> PyResult<Dict> {
    Ok(match json(path)? {
        Some(Val::Dict(d)) => d,
        _ => Dict::new(),
    })
}

// Returns: What is called ``name`` in ``folder``. Errors: UnicodeEncodeError, as Python says it of the whole path, for
//   a name no file has.
pub fn within(py: Python<'_>, folder: &Path, name: &Text) -> PyResult<PathBuf> {
    if let Ok(name) = std::str::from_utf8(name.as_ref()) {
        return Ok(folder.join(name));
    }
    let mut path = shown(py, folder)?;
    path.push("/");
    path.push(name);
    path.into_pyobject(py)?.extract()
}

// Returns: ``Path(path).name``.
pub fn name(path: &Text) -> PyResult<Text> {
    if cfg!(windows) {
        return Python::attach(|py| {
            let path = py.import("pathlib")?.getattr("Path")?.call1((path,))?;
            path.getattr("name")?.extract()
        });
    }
    let parts = crate::chars::split(path.as_ref(), b'/');
    let last = parts.filter(|p| !p.is_empty() && *p != b".").last();
    Ok(Text::part(last.unwrap_or(b"")))
}

// Returns: ``Path(path).resolve()``, without Python.
pub fn real(path: &Path) -> io::Result<PathBuf> {
    match path.canonicalize() {
        Ok(real) if cfg!(unix) => Ok(real),
        // (One that is not there, or is a loop: as Python has it.)
        _ => crate::disk::real(path),
    }
}

// Returns: ``Path(path).resolve()``. Errors: Python's own.
pub fn resolve(py: Python<'_>, path: &Path) -> PyResult<PathBuf> {
    if cfg!(unix)
        && let Ok(real) = py.detach(|| path.canonicalize())
    {
        return Ok(real);
    }
    // (One that is not there, or is a loop: as Python has it.)
    py.import("pathlib")?
        .getattr("Path")?
        .call1((path,))?
        .call_method0("resolve")?
        .extract()
}

// Returns: The names in folder ``path`` that ``wanted`` takes, in Python's order of paths.
pub fn listed(
    path: &Path,
    wanted: impl Fn(&std::fs::DirEntry) -> bool,
) -> io::Result<Vec<PathBuf>> {
    let mut all = Vec::new();
    for entry in std::fs::read_dir(path)? {
        let entry = entry?;
        if wanted(&entry) {
            all.push(entry.file_name());
        }
    }
    all.sort_by_cached_key(|name| order(name));
    Ok(all.into_iter().map(|name| path.join(name)).collect())
}

// Returns: What file name ``name`` is sorted by: its characters (Windows: whatever their case).
pub fn order(name: &std::ffi::OsStr) -> Text {
    let text = named(name);
    if cfg!(windows) {
        return Text::part(&crate::chars::lowered(text.as_ref()));
    }
    text
}
