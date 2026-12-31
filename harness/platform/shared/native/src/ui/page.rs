// harness/platform/shared/native/src/ui/page.rs
// Purpose: The page as it is served, put together from its files with a version on each picture, font and sound it
//   names, and compressed: what the first load of Haskap waits for.
// Used by: harness/ui/server.py and harness/ui/asset_version.py, through harness/platform/shared/native/src/lib.rs.

use std::collections::HashMap;
use std::fmt::Write as _;
use std::fs;
use std::io::{self, Write as _};
use std::path::{Path, PathBuf};
use std::sync::{Mutex, PoisonError};
use std::time::SystemTime;

use flate2::{Compression, GzBuilder};
use memchr::memmem;
use pyo3::prelude::*;
use pyo3::pybacked::PyBackedBytes;
use pyo3::types::PyBytes;
use sha2::{Digest, Sha256};

// Returns: The first ``size`` bytes of the SHA-256 of ``bytes``, in hex.
fn hash(bytes: &[u8], size: usize) -> String {
    let mut out = String::with_capacity(size * 2);
    for byte in Sha256::digest(bytes).iter().take(size) {
        let _ = write!(out, "{byte:02x}");
    }
    out
}

// Returns: The first 12 hex digits of the SHA-256 of ``file``, read again when its size or time changes.
fn version(file: &Path) -> io::Result<String> {
    type Known = HashMap<PathBuf, (u64, SystemTime, String)>;
    static KNOWN: Mutex<Option<Known>> = Mutex::new(None);
    let about = fs::metadata(file)?;
    let (size, changed) = (about.len(), about.modified()?);
    let held = || KNOWN.lock().unwrap_or_else(PoisonError::into_inner);
    if let Some((s, c, version)) = held().get_or_insert_default().get(file)
        && (*s, *c) == (size, changed)
    {
        return Ok(version.clone());
    }
    let version = hash(&fs::read(file)?, 6);
    let row = (size, changed, version.clone());
    held().get_or_insert_default().insert(file.into(), row);
    Ok(version)
}

// The files the page may name, by their name under /assets/, and the versions of those that are made, not kept.
type Files = HashMap<String, PathBuf>;
type Versions = HashMap<String, String>;

const ASSETS: &[u8] = b"/assets/";
const ICON: &[u8] = b"/favicon.ico";

// Returns: ``page`` with "?v=<version>" after each asset it names, between quotes or in url(...), that is one of
//   ``files`` or ``versions``; a name with a query already, or of no such asset, is left as it is.
fn versioned(page: &[u8], files: &Files, versions: &Versions) -> io::Result<Vec<u8>> {
    let mut out = Vec::with_capacity(page.len() + 4096);
    let mut done = 0;
    for slash in memchr::memchr_iter(b'/', page) {
        if slash < done || slash == 0 || !matches!(page[slash - 1], b'"' | b'\'' | b'(') {
            continue;
        }
        let rest = &page[slash..];
        let (name, end) = if rest.starts_with(ASSETS) {
            let is_name = |b: &u8| b.is_ascii_alphanumeric() || b"._/-".contains(b);
            let size = rest[ASSETS.len()..].iter().take_while(|b| is_name(b));
            let end = ASSETS.len() + size.count();
            (&rest[ASSETS.len()..end], end)
        } else if rest.starts_with(ICON) {
            (&ICON[1..], ICON.len())
        } else {
            continue;
        };
        if name.is_empty() || !matches!(rest.get(end), Some(b'"' | b'\'' | b')')) {
            continue;
        }
        let name = String::from_utf8_lossy(name);
        let version = match files.get(name.as_ref()) {
            Some(file) => version(file)?,
            None => match versions.get(name.as_ref()) {
                Some(version) => version.clone(),
                None => continue,
            },
        };
        out.extend_from_slice(&page[done..slash + end]);
        out.extend_from_slice(b"?v=");
        out.extend_from_slice(version.as_bytes());
        done = slash + end;
    }
    out.extend_from_slice(&page[done..]);
    Ok(out)
}

// Returns: ``html`` with ``banner`` (when there is one) before the app and each of ``parts`` as an inline script at
//   the end of its body. ("</script" inside a part would end it: written "<\/script".)
fn assembled(html: &[u8], banner: &[u8], parts: &[PathBuf]) -> io::Result<Vec<u8>> {
    let mut scripts = Vec::new();
    for part in parts {
        let part = fs::read(part)?;
        scripts.extend_from_slice(b"<script>\n");
        let mut done = 0;
        for at in memmem::find_iter(&part, b"</script") {
            scripts.extend_from_slice(&part[done..at]);
            scripts.extend_from_slice(b"<\\/script");
            done = at + b"</script".len();
        }
        scripts.extend_from_slice(&part[done..]);
        scripts.extend_from_slice(b"\n</script>\n");
    }
    let app = memmem::find(html, b"<div class=\"app\">").filter(|_| !banner.is_empty());
    let (before, rest) = html.split_at(app.unwrap_or(0));
    let body = memmem::rfind(rest, b"</body>").filter(|_| !parts.is_empty());
    let (page, end) = rest.split_at(body.unwrap_or(rest.len()));
    let banner = if app.is_some() { banner } else { b"" };
    Ok([before, banner, page, &scripts, end].concat())
}

// Returns: (the page as served, its ETag): ``assembled``, then ``versioned``. Errors: OSError for a file that cannot
//   be read.
#[pyfunction]
fn page<'py>(
    py: Python<'py>,
    html: PyBackedBytes,
    banner: PyBackedBytes,
    parts: Vec<PathBuf>,
    files: Files,
    versions: Versions,
) -> PyResult<(Bound<'py, PyBytes>, String)> {
    let (page, etag) = py.detach(|| -> io::Result<_> {
        let page = versioned(&assembled(&html, &banner, &parts)?, &files, &versions)?;
        let etag = format!("\"{}\"", hash(&page, 16));
        Ok((page, etag))
    })?;
    Ok((PyBytes::new(py, &page), etag))
}

// Returns: (``body`` compressed with gzip, the ETag of what is sent).
#[pyfunction]
fn gzipped<'py>(py: Python<'py>, body: PyBackedBytes) -> PyResult<(Bound<'py, PyBytes>, String)> {
    let (made, etag) = py.detach(|| -> io::Result<_> {
        let out = Vec::with_capacity(body.len() / 3);
        let mut gzip = GzBuilder::new().mtime(0).write(out, Compression::new(6));
        gzip.write_all(&body)?;
        let made = gzip.finish()?;
        let etag = format!("\"{}\"", hash(&made, 16));
        Ok((made, etag))
    })?;
    Ok((PyBytes::new(py, &made), etag))
}

#[pyfunction]
fn digest(file: PathBuf) -> PyResult<String> {
    Ok(version(&file)?)
}

#[pyfunction(name = "versioned")]
fn with_versions<'py>(
    py: Python<'py>,
    page: &[u8],
    files: Files,
    versions: Versions,
) -> PyResult<Bound<'py, PyBytes>> {
    Ok(PyBytes::new(py, &versioned(page, &files, &versions)?))
}

// What harness/ui/server.py and harness/ui/asset_version.py call.
#[pymodule(name = "page")]
pub mod part {
    #[pymodule_export]
    use super::{digest, gzipped, page, with_versions};
}
