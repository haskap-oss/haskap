// harness/platform/shared/native/src/ui/page.rs
// Purpose: The page as it is served, put together from its files with a version on each picture, font and sound it
//   names, and compressed: what the first load of Haskap waits for.
// Used by: harness/ui/server.py, harness/ui/asset_version.py and ui/front.rs, through harness/platform/shared/native/src/lib.rs.

use std::borrow::Cow;
use std::collections::HashMap;
use std::fmt::Write as _;
use std::fs;
use std::io::{self, Write as _};
use std::path::{Path, PathBuf};
use std::sync::{Arc, Mutex, MutexGuard, PoisonError};
use std::time::SystemTime;

use flate2::{Compression, GzBuilder};
use memchr::memmem;
use pyo3::prelude::*;
use pyo3::pybacked::PyBackedBytes;
use pyo3::types::PyBytes;
use sha2::{Digest, Sha256};

use crate::py::is_space;

// Returns: The first ``size`` bytes of the SHA-256 of ``bytes``, in hex.
fn hash(bytes: &[u8], size: usize) -> String {
    let mut out = String::with_capacity(size * 2);
    for byte in Sha256::digest(bytes).iter().take(size) {
        let _ = write!(out, "{byte:02x}");
    }
    out
}

// Returns: The first 12 hex digits of the SHA-256 of ``file``, read again when its size or time changes.
pub fn version(file: &Path) -> io::Result<String> {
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

// Returns: The ETag of ``bytes``.
pub fn etag(bytes: &[u8]) -> String {
    format!("\"{}\"", hash(bytes, 16))
}

fn gzip(body: &[u8]) -> io::Result<Vec<u8>> {
    let out = Vec::with_capacity(body.len() / 3);
    let mut gzip = GzBuilder::new().mtime(0).write(out, Compression::new(6));
    gzip.write_all(body)?;
    gzip.finish()
}

fn held<T>(lock: &Mutex<T>) -> MutexGuard<'_, T> {
    lock.lock().unwrap_or_else(PoisonError::into_inner)
}

// Returns: ``body`` compressed with gzip: a frame's file (pdf.js, three.js), once each. The few asked for last are kept,
//   one viewer's files together.
pub fn squeezed(body: &[u8]) -> io::Result<Arc<[u8]>> {
    const KEPT: usize = 4 << 20;
    static MADE: Mutex<Vec<(String, Arc<[u8]>)>> = Mutex::new(Vec::new());
    let key = hash(body, 16);
    let mut made = held(&MADE);
    if let Some(at) = made.iter().position(|(k, _)| *k == key) {
        let had = made.remove(at);
        let out = had.1.clone();
        made.push(had);
        return Ok(out);
    }
    drop(made);
    let out: Arc<[u8]> = gzip(body)?.into();
    let mut made = held(&MADE);
    made.push((key, out.clone()));
    while made.len() > 1 && made.iter().map(|(_, b)| b.len()).sum::<usize>() > KEPT {
        made.remove(0);
    }
    Ok(out)
}

// Returns: Whether a file of this content type is worth compressing: text (HTML, scripts, styles, shaders, licences),
//   JSON and SVG. A font, picture or sound is compressed already.
#[pyfunction]
pub fn compressible(kind: &str) -> bool {
    let kind = kind.split(';').next().unwrap_or_default();
    let kind = kind.trim_matches(is_space).to_lowercase();
    let others = [
        "application/json",
        "application/manifest+json",
        "image/svg+xml",
    ];
    kind.starts_with("text/") || others.contains(&&*kind)
}

// Returns: Whether an Accept-Encoding header accepts gzip: a "gzip" (or "*") entry whose q value is not 0, so
//   "gzip;q=0" is a refusal, not an acceptance.
#[pyfunction]
pub fn accepts_gzip(py: Python<'_>, header: &str) -> PyResult<bool> {
    let (mut gzip, mut any) = (None, None);
    for entry in header.to_lowercase().split(',') {
        let mut parts = entry.split(';');
        let name = parts.next().unwrap_or_default().trim_matches(is_space);
        let mut quality = 1.0;
        for part in parts {
            let part = part.trim_matches(is_space);
            let (key, value) = part.split_once('=').unwrap_or((part, ""));
            if key == "q" {
                // (float() takes forms no browser sends: Python says what they are.)
                let plain =
                    !value.is_empty() && value.bytes().all(|b| b.is_ascii_digit() || b == b'.');
                quality = match value.parse::<f64>() {
                    Ok(q) if plain => q,
                    _ => {
                        let float = py.import("builtins")?.getattr("float")?;
                        let read = float.call1((value,)).and_then(|q| q.extract());
                        read.unwrap_or(0.0)
                    }
                };
            }
        }
        match name {
            "gzip" => gzip = Some(quality),
            "*" => any = Some(quality),
            _ => {}
        }
    }
    Ok(gzip.or(any).unwrap_or(0.0) > 0.0)
}

// Returns: Whether an If-None-Match header names ``etag`` (a list, weak tags and * included, as browsers and caches
//   send them).
pub fn has(header: &str, etag: &str) -> bool {
    header.split(',').any(|tag| {
        let tag = tag.trim_matches(is_space);
        tag == "*" || tag.strip_prefix("W/").unwrap_or(tag) == etag
    })
}

// What the page is made of: its main file, the folder of its parts, the words of its language, the files it may name
// and the versions of those that are made, not kept.
#[derive(FromPyObject)]
#[pyo3(from_item_all)]
pub struct Sources {
    index: PathBuf,
    parts: PathBuf,
    words: Option<PathBuf>,
    files: Files,
    versions: Versions,
}

// A file as it was: its path, size and time; None in place of both for one that is not there.
type Stamp = (PathBuf, Option<(u64, Option<SystemTime>)>);

fn stamp(path: &Path) -> Stamp {
    let about = fs::metadata(path).ok();
    (path.into(), about.map(|m| (m.len(), m.modified().ok())))
}

#[derive(PartialEq)]
struct Signature {
    files: Vec<Stamp>,
    versions: Versions,
}

impl Sources {
    // Returns: The page's parts, in name order.
    fn parts(&self) -> Vec<PathBuf> {
        let all = fs::read_dir(&self.parts).into_iter().flatten().flatten();
        let mut names: Vec<_> = all.map(|e| e.file_name()).collect();
        names.retain(|n| n.as_encoded_bytes().ends_with(b".js"));
        names.sort();
        names.iter().map(|n| self.parts.join(n)).collect()
    }

    // Returns: What the page made now would be made from.
    fn signature(&self) -> Signature {
        let own = [&self.index].into_iter().chain(&self.words);
        let mut files: Vec<Stamp> = own.map(|p| stamp(p)).collect();
        files.extend(self.parts().iter().map(|p| stamp(p)));
        let mut named: Vec<_> = self.files.values().collect();
        named.sort();
        files.extend(named.into_iter().map(|p| stamp(p)));
        Signature {
            files,
            versions: self.versions.clone(),
        }
    }
}

// The page in one form (plain or compressed) with its ETag.
type Form = (Py<PyBytes>, String);

struct Kept {
    demo: String,
    lang: String,
    of: Signature,
    // Plain, then compressed.
    forms: [Option<Form>; 2],
}

// The pages in use (each language's, and a demo's), kept until one of their files changes: making one reads about
// 2.6 MB and compresses it. Of a page only the forms browsers asked for are kept.
#[pyclass(frozen)]
#[derive(Default)]
pub struct Pages(Mutex<Vec<Kept>>);

// The most bytes of them; the one asked for last is kept whatever its size.
const PAGES: usize = 12 << 20;

impl Pages {
    // Returns: The page for ``demo`` (a sentence for its banner, "" for none) and ``lang``, compressed when ``small``,
    //   and its ETag. ``html``: called for the main file's bytes in that language when the page is made.
    // Errors: OSError when one of its files cannot be read.
    pub fn kept(
        &self,
        py: Python<'_>,
        of: &Sources,
        demo: &str,
        lang: &str,
        html: &Bound<'_, PyAny>,
        small: bool,
    ) -> PyResult<Form> {
        let now = py.detach(|| of.signature());
        let which = usize::from(small);
        let copy = |(page, tag): &Form| (page.clone_ref(py), tag.clone());
        let place = |all: &[Kept], as_of: &Signature| {
            let same = |k: &Kept| k.demo == demo && k.lang == lang && k.of == *as_of;
            all.iter().position(same)
        };
        {
            let mut all = held(&self.0);
            if let Some(at) = place(&all, &now)
                && let Some(had) = all[at].forms[which].as_ref().map(copy)
            {
                // (The one asked for last is kept longest.)
                let last = all.remove(at);
                all.push(last);
                return Ok(had);
            }
        }
        let html: PyBackedBytes = html.call0()?.extract()?;
        let (bytes, tag, then) = py.detach(|| -> io::Result<_> {
            let banner = if demo.is_empty() {
                String::new()
            } else {
                let demo = escaped(demo);
                format!("<body class=\"demo\"><div class=\"demo-banner\">{demo}</div>\n")
            };
            let whole = assembled(&html, banner.as_bytes(), &of.parts())?;
            let mut page = versioned(&whole, &of.files, &of.versions)?;
            drop(whole);
            if small {
                page = gzip(&page)?;
            }
            let tag = etag(&page);
            Ok((page, tag, of.signature()))
        })?;
        let made = (PyBytes::new(py, &bytes).unbind(), tag);
        let out = copy(&made);
        // (One whose files changed while it was made is sent, and not kept.)
        if then == now {
            let mut all = held(&self.0);
            let at = place(&all, &now);
            let mut kept = at.map_or_else(
                || Kept {
                    demo: demo.into(),
                    lang: lang.into(),
                    of: now,
                    forms: [None, None],
                },
                |at| all.remove(at),
            );
            kept.forms[which] = Some(made);
            // (An older making of the same page is of no more use.)
            all.retain(|k| k.demo != demo || k.lang != lang);
            all.push(kept);
            let size = |k: &Kept| {
                let forms = k.forms.iter().flatten();
                forms.map(|(p, _)| p.as_bytes(py).len()).sum::<usize>()
            };
            while all.len() > 1 && all.iter().map(size).sum::<usize>() > PAGES {
                all.remove(0);
            }
        }
        Ok(out)
    }
}

#[pymethods]
impl Pages {
    #[new]
    fn new() -> Self {
        Pages::default()
    }

    // Returns: (the page as it is served, uncompressed; its ETag), see kept.
    fn get(
        &self,
        py: Python<'_>,
        of: Sources,
        demo: &str,
        lang: &str,
        html: &Bound<'_, PyAny>,
    ) -> PyResult<Form> {
        self.kept(py, &of, demo, lang, html, false)
    }

    fn clear(&self) {
        held(&self.0).clear();
    }

    fn __len__(&self) -> usize {
        held(&self.0).len()
    }
}

// Returns: ``text`` as it may stand in the page (html.escape).
fn escaped(text: &str) -> Cow<'_, str> {
    if !text.contains(['&', '<', '>', '"', '\'']) {
        return text.into();
    }
    let mut out = String::with_capacity(text.len() + 32);
    for c in text.chars() {
        match c {
            '&' => out.push_str("&amp;"),
            '<' => out.push_str("&lt;"),
            '>' => out.push_str("&gt;"),
            '"' => out.push_str("&quot;"),
            '\'' => out.push_str("&#x27;"),
            c => out.push(c),
        }
    }
    out.into()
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
    use super::{Pages, accepts_gzip, compressible, digest, with_versions};
}
