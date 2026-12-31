// harness/platform/shared/native/src/ui/front.rs
// Purpose: The front of Haskap's page server: it takes each connection, reads the request's head, answers the page's
//   pictures, fonts and sounds itself, and hands every other request to Python whole, with what its answer needs to be
//   sent. A request written in any unusual way is not judged here: Python's own http.server reads it, byte for byte.
//   Only this computer can connect (the address given is 127.0.0.1).
// Used by: harness/ui/server.py, through harness/platform/shared/native/src/lib.rs.

use std::collections::HashMap;
use std::io::{self, Read, Write};
use std::net::{IpAddr, Shutdown, SocketAddr, TcpListener, TcpStream};
use std::path::PathBuf;
use std::sync::atomic::{AtomicBool, Ordering};
use std::sync::{Arc, Condvar, Mutex, MutexGuard, PoisonError};
use std::thread::{self, Builder, JoinHandle};
use std::time::{Duration, Instant};

use pyo3::exceptions::{PyTimeoutError, PyValueError};
use pyo3::prelude::*;
use pyo3::pybacked::PyBackedBytes;
use pyo3::types::{PyBytes, PyString};

use super::page::{self, Pages};
use crate::{disk, py, url};

// The longest head read here; a longer one is left to Python, which says what is wrong with it.
const LONGEST: usize = 64 * 1024;
// The most lines of headers Python reads, the empty line that ends them counted.
const MOST_LINES: usize = 100;
// The stack of a request's thread, as large as Python gives its own on any system (used only as far as it is needed).
const STACK: usize = 16 << 20;
// How long a head may take before Python is asked how long it may.
const AT_ONCE: Duration = Duration::from_millis(50);
// How long the connection that wakes a waiting accept may take, where only a connection does.
#[cfg(not(target_os = "linux"))]
const TO_WAKE: Duration = Duration::from_secs(1);
// How long an answer of this file's own may stall.
const STALLED: Duration = Duration::from_secs(60);

const LOOPBACK: [&str; 4] = ["127.0.0.1", "localhost", "[::1]", "::1"];

fn held<T>(lock: &Mutex<T>) -> MutexGuard<'_, T> {
    lock.lock().unwrap_or_else(PoisonError::into_inner)
}

// Returns: Whether a Host header names this computer itself: ``host.rsplit(":", 1)[0]`` is one of LOOPBACK.
fn loopback(host: &str) -> bool {
    let name = host.rsplit_once(':').map_or(host, |(name, _)| name);
    LOOPBACK.contains(&name)
}

// A request's headers, in their order.
#[pyclass(frozen)]
struct Headers(Vec<(String, String)>);

impl Headers {
    // Returns: The first header called ``name``, in any case.
    fn first(&self, name: &str) -> Option<&str> {
        let found = self.0.iter().find(|(k, _)| k.eq_ignore_ascii_case(name));
        found.map(|(_, v)| &**v)
    }
}

#[pymethods]
impl Headers {
    #[pyo3(signature = (name, default=None))]
    fn get<'py>(
        &self,
        py: Python<'py>,
        name: &str,
        default: Option<Bound<'py, PyAny>>,
    ) -> Option<Bound<'py, PyAny>> {
        let found = self.first(name);
        found.map_or(default, |v| Some(PyString::new(py, v).into_any()))
    }

    // (None for one that is not there, as Python's own headers answer.)
    fn __getitem__(&self, name: &str) -> Option<&str> {
        self.first(name)
    }

    fn __contains__(&self, name: &str) -> bool {
        self.first(name).is_some()
    }

    fn __len__(&self) -> usize {
        self.0.len()
    }

    fn items(&self) -> Vec<(String, String)> {
        self.0.clone()
    }

    fn keys(&self) -> Vec<&str> {
        self.0.iter().map(|(k, _)| &**k).collect()
    }
}

// The head of a request written as browsers write them.
#[derive(Debug, PartialEq)]
struct Head {
    line: String,
    command: String,
    path: String,
    version: String,
    headers: Vec<(String, String)>,
}

// Returns: Where the head that starts ``bytes`` ends (after its empty line), looked for from ``from`` on; None while it
//   does not.
fn end_of_head(bytes: &[u8], from: usize) -> Option<usize> {
    // (An empty first line is all there is of a request to Python.)
    for empty in [&b"\n"[..], b"\r\n"] {
        if bytes.starts_with(empty) {
            return Some(empty.len());
        }
    }
    let mut at = from.saturating_sub(3);
    while let Some(found) = memchr::memchr(b'\n', &bytes[at..]) {
        at += found + 1;
        for empty in [&b"\n"[..], b"\r\n"] {
            if bytes[at..].starts_with(empty) {
                return Some(at + empty.len());
            }
        }
    }
    None
}

// Returns: The head in ``bytes`` (all of them, its empty line included), or None when any of it is written in a way that
//   takes Python's own reader: a character that is not plain ASCII, a line continued or ended by a carriage return
//   alone, a header without a name, another version, more lines than it reads.
fn plain(bytes: &[u8]) -> Option<Head> {
    let text = std::str::from_utf8(bytes).ok()?;
    let mut lines = text.strip_suffix('\n')?.split('\n').map(|line| {
        let line = line.strip_suffix('\r').unwrap_or(line);
        let sound = |b: u8| (b' '..=b'~').contains(&b) || b == b'\t';
        line.bytes().all(sound).then_some(line)
    });
    let line = lines.next()??;
    let mut words = line.split(' ').filter(|w| !w.is_empty());
    let (command, path, version) = (words.next()?, words.next()?, words.next()?);
    if words.next().is_some() || line.contains('\t') || !matches!(version, "HTTP/1.1" | "HTTP/1.0")
    {
        return None;
    }
    let mut headers = Vec::new();
    for line in lines {
        let line = line?;
        if line.is_empty() {
            break;
        }
        let (name, value) = line.split_once(':')?;
        if name.is_empty() || !name.bytes().all(|b| b.is_ascii_graphic()) {
            return None;
        }
        headers.push((name.into(), value.trim_start_matches([' ', '\t']).into()));
    }
    if headers.len() >= MOST_LINES {
        return None;
    }
    // (http.server: a path of several slashes would read as another computer's address.)
    let path = if path.starts_with("//") {
        format!("/{}", path.trim_start_matches('/'))
    } else {
        path.into()
    };
    Some(Head {
        line: line.into(),
        command: command.into(),
        path,
        version: version.into(),
        headers,
    })
}

// What a browser may ask for by name, each file with its content type; and what every answer says of the server.
struct Files {
    assets: HashMap<String, (PathBuf, String)>,
    server: String,
}

// Returns: The name under /assets/ and the version ("" for none) that ``path`` asks for, or None when it asks for
//   anything else, or in any other form.
fn asset(path: &str) -> Option<(&str, &str)> {
    let (path, query) = path.split_once('?').unwrap_or((path, ""));
    let name = path.strip_prefix("/assets/").or(match path {
        "/favicon.ico" => Some("favicon.ico"),
        _ => None,
    })?;
    let version = if query.is_empty() {
        ""
    } else {
        query.strip_prefix("v=")?
    };
    let named = |b: u8| b.is_ascii_alphanumeric() || b"._-/".contains(&b);
    (name.bytes().all(named) && version.bytes().all(|b| b.is_ascii_alphanumeric()))
        .then_some((name, version))
}

// A connection, with what was read of it and not yet given to whoever reads the request.
struct Wire {
    stream: TcpStream,
    peer: SocketAddr,
    here: SocketAddr,
    ahead: Mutex<(Vec<u8>, usize)>,
}

fn timed_out(error: &io::Error) -> bool {
    matches!(
        error.kind(),
        io::ErrorKind::WouldBlock | io::ErrorKind::TimedOut
    )
}

impl Wire {
    // Reads more into ``to``. Returns: How much; 0 at the end.
    fn more(&self, to: &mut [u8]) -> io::Result<usize> {
        loop {
            match (&self.stream).read(to) {
                Err(e) if e.kind() == io::ErrorKind::Interrupted => {}
                got => return got,
            }
        }
    }

    // Sends ``parts``, in ``limit`` altogether. Errors: The system's; TimedOut.
    fn send(&self, parts: &[&[u8]], limit: Duration) -> io::Result<()> {
        let until = Instant::now() + limit;
        // (In one piece where that is small: one packet, one wake of the browser.)
        let joined;
        let parts = if parts.iter().map(|p| p.len()).sum::<usize>() <= LONGEST {
            joined = parts.concat();
            &[&*joined][..]
        } else {
            parts
        };
        for part in parts {
            let mut rest = *part;
            while !rest.is_empty() {
                let left = until.saturating_duration_since(Instant::now());
                if left.is_zero() {
                    return Err(io::ErrorKind::TimedOut.into());
                }
                self.stream.set_write_timeout(Some(left))?;
                match (&self.stream).write(rest) {
                    Ok(0) => return Err(io::ErrorKind::WriteZero.into()),
                    Ok(n) => rest = &rest[n..],
                    Err(e) if e.kind() == io::ErrorKind::Interrupted => {}
                    Err(e) => return Err(e),
                }
            }
        }
        Ok(())
    }
}

// Returns: The first lines of an answer: its status, then ``fields``, then an empty line.
fn head_of(status: u16, reason: &str, server: &str, fields: &[(&str, &str)]) -> Vec<u8> {
    let now = std::time::SystemTime::now()
        .duration_since(std::time::UNIX_EPOCH)
        .map_or(0, |d| d.as_secs() as i64);
    let mut out = format!(
        "HTTP/1.0 {status} {reason}\r\nServer: {server}\r\nDate: {}\r\n",
        py::http_date(now)
    );
    for (name, value) in fields {
        out.extend([name, ": ", value, "\r\n"]);
    }
    out.push_str("\r\n");
    // (As http.server sends a header: one byte a character, which the caller has seen to.)
    if out.is_ascii() {
        out.into()
    } else {
        out.chars().map(|c| c as u8).collect()
    }
}

// Sends the asset ``path`` asks for. Returns: Whether it was one of the files, asked for as the page asks.
fn asset_sent(wire: &Wire, files: &Files, head: &Head) -> bool {
    let first = |name: &str| {
        let found = head
            .headers
            .iter()
            .find(|(k, _)| k.eq_ignore_ascii_case(name));
        found.map_or("", |(_, v)| &**v)
    };
    // (A page's own request, which names its language, goes to Python, which notes it.)
    if head.command != "GET" || !loopback(first("Host")) || !first("X-Haskap-Language").is_empty() {
        return false;
    }
    let Some((name, asked)) = asset(&head.path) else {
        return false;
    };
    let Some((file, kind)) = files.assets.get(name) else {
        return false;
    };
    let Ok(version) = page::version(file) else {
        return false;
    };
    let etag = format!("\"{version}\"");
    let cache = if asked == version {
        "public, max-age=31536000, immutable"
    } else {
        "no-cache"
    };
    if first("If-None-Match").trim_matches(py::is_space) == etag {
        let fields = [("ETag", &*etag), ("Cache-Control", cache)];
        let head = head_of(304, "Not Modified", &files.server, &fields);
        let _ = wire.send(&[&head], STALLED);
        return true;
    }
    let Ok(body) = std::fs::read(file) else {
        return false;
    };
    let size = body.len().to_string();
    let fields = [
        ("Content-Type", &**kind),
        ("Content-Length", &size),
        ("X-Frame-Options", "DENY"),
        ("X-Content-Type-Options", "nosniff"),
        ("Referrer-Policy", "no-referrer"),
        ("Cache-Control", cache),
        ("ETag", &etag),
    ];
    let head = head_of(200, "OK", &files.server, &fields);
    let _ = wire.send(&[&head, &body], STALLED);
    true
}

// One request handed to Python: what it asks, the rest of it to read, and the way its answer goes back. It stands for
// the connection's socket and its two files where Python's http.server has them.
#[pyclass(frozen)]
pub struct Exchange {
    wire: Arc<Wire>,
    files: Arc<Files>,
    // None for a head Python reads itself.
    head: Option<(Head, Py<Headers>)>,
    limit: Duration,
}

// Returns: Python's error for ``error`` of a connection.
fn broken(error: &io::Error) -> PyErr {
    if timed_out(error) {
        return PyTimeoutError::new_err("timed out");
    }
    let said = io::Error::new(error.kind(), error.to_string());
    said.into()
}

// Returns: ``text`` as a header may carry it. Errors: UnicodeEncodeError for a character past latin-1.
fn sendable(text: &Bound<'_, PyString>) -> PyResult<()> {
    if !text.to_str().is_ok_and(str::is_ascii) {
        text.call_method1("encode", ("latin-1", "strict"))?;
    }
    Ok(())
}

// Returns: What ``headers`` (these, or http.server's own) say as ``name``, "" for nothing.
fn asked(headers: &Bound<'_, PyAny>, name: &str) -> PyResult<String> {
    let said: Option<String> = headers.call_method1("get", (name,))?.extract()?;
    Ok(said.unwrap_or_default())
}

impl Exchange {
    pub fn answer(
        &self,
        py: Python<'_>,
        status: u16,
        reason: &str,
        fields: &[(&str, &str)],
        body: &[u8],
    ) -> PyResult<()> {
        for (_, value) in fields {
            if !value.is_ascii() {
                sendable(&PyString::new(py, value))?;
            }
        }
        let head = head_of(status, reason, &self.files.server, fields);
        py.detach(|| self.wire.send(&[&head, body], self.limit))
            .map_err(|e| broken(&e))
    }
}

#[pymethods]
impl Exchange {
    // Returns: (the request's first line, its method, path and version, its headers), or None when Python is to read
    //   them itself.
    fn head(&self, py: Python<'_>) -> Option<(&str, &str, &str, &str, Py<Headers>)> {
        let (head, headers) = self.head.as_ref()?;
        Some((
            &head.line,
            &head.command,
            &head.path,
            &head.version,
            headers.clone_ref(py),
        ))
    }

    fn getpeername(&self) -> (String, u16) {
        (self.wire.peer.ip().to_string(), self.wire.peer.port())
    }

    fn getsockname(&self) -> (String, u16) {
        (self.wire.here.ip().to_string(), self.wire.here.port())
    }

    #[getter]
    fn family<'py>(&self, py: Python<'py>) -> PyResult<Bound<'py, PyAny>> {
        py.import("socket")?.getattr("AF_INET")
    }

    // Returns: The next ``size`` bytes of the request, fewer at its end; all of it for a size below 0.
    // Errors: TimeoutError, or the system's.
    #[pyo3(signature = (size=-1))]
    fn read<'py>(&self, py: Python<'py>, size: i64) -> PyResult<Bound<'py, PyBytes>> {
        let wanted = usize::try_from(size).unwrap_or(usize::MAX);
        let got = py.detach(|| self.taken(wanted, false));
        Ok(PyBytes::new(py, &got.map_err(|e| broken(&e))?))
    }

    // Returns: The next line of the request with its end, at most ``size`` bytes of it.
    #[pyo3(signature = (size=-1))]
    fn readline<'py>(&self, py: Python<'py>, size: i64) -> PyResult<Bound<'py, PyBytes>> {
        let wanted = usize::try_from(size).unwrap_or(usize::MAX);
        let got = py.detach(|| self.taken(wanted, true));
        Ok(PyBytes::new(py, &got.map_err(|e| broken(&e))?))
    }

    // Sends ``data`` as it is. Errors: TimeoutError, or the system's.
    fn write(&self, py: Python<'_>, data: PyBackedBytes) -> PyResult<usize> {
        py.detach(|| self.wire.send(&[&data], self.limit))
            .map_err(|e| broken(&e))?;
        Ok(data.len())
    }

    fn flush(&self) {}

    // Sends an answer whole: the headers every answer of the page server carries, and ``body``.
    #[pyo3(signature = (status, reason, body, kind, *, policy="", cache="no-store", encoding="", etag="", vary="",
                        more=None))]
    #[allow(clippy::too_many_arguments)]
    fn send(
        &self,
        py: Python<'_>,
        status: u16,
        reason: &str,
        body: PyBackedBytes,
        kind: &str,
        policy: &str,
        cache: &str,
        encoding: &str,
        etag: &str,
        vary: &str,
        more: Option<(String, String)>,
    ) -> PyResult<()> {
        let size = body.len().to_string();
        let about = About {
            kind,
            policy,
            cache,
            encoding,
            etag,
            vary,
        };
        let mut fields = about.fields(Some(&size));
        if let Some((name, value)) = &more {
            fields.push((name, value));
        }
        self.answer(py, status, reason, &fields, &body)
    }

    // Sends ``body`` as a file the browser saves as ``name``.
    fn download(
        &self,
        py: Python<'_>,
        body: PyBackedBytes,
        name: &str,
        kind: &str,
    ) -> PyResult<()> {
        let safe = |c: char| c.is_ascii_alphanumeric() || "._-".contains(c);
        let name: String = name
            .chars()
            .map(|c| if safe(c) { c } else { '_' })
            .collect();
        let size = body.len().to_string();
        let fields = [
            ("Content-Type", kind),
            ("Content-Length", &size),
            (
                "Content-Disposition",
                &format!("attachment; filename=\"{name}\""),
            ),
            ("X-Content-Type-Options", "nosniff"),
            ("Referrer-Policy", "no-referrer"),
            ("Cache-Control", "no-store"),
        ];
        self.answer(py, 200, "OK", &fields, &body)
    }

    // Sends one file of a frame the page embeds, under the frame's own ``policy``: compressed for a browser that takes
    // it, or a bodyless 304 for one that has it. ``cors``: readable by the frame's opaque origin.
    fn frame(
        &self,
        py: Python<'_>,
        headers: &Bound<'_, PyAny>,
        body: PyBackedBytes,
        kind: &str,
        policy: &str,
        cors: bool,
    ) -> PyResult<()> {
        let squeeze = page::compressible(kind)
            && body.len() >= 512
            && page::accepts_gzip(py, &asked(headers, "Accept-Encoding")?)?;
        let small = if squeeze {
            let small = py.detach(|| page::squeezed(&body))?;
            Some(small).filter(|s| s.len() < body.len())
        } else {
            None
        };
        let sent = small.as_deref().map_or(&*body, |s| s);
        let etag = py.detach(|| page::etag(sent));
        let mut frame = vec![
            ("X-Frame-Options", "SAMEORIGIN"),
            ("X-Content-Type-Options", "nosniff"),
            ("Referrer-Policy", "no-referrer"),
            ("Cache-Control", "no-cache"),
            ("ETag", &*etag),
            ("Vary", "Accept-Encoding"),
        ];
        if cors {
            // Its opaque origin loads these module scripts as cross-origin requests.
            frame.push(("Access-Control-Allow-Origin", "*"));
        }
        frame.push(("Content-Security-Policy", policy));
        if page::has(&asked(headers, "If-None-Match")?, &etag) {
            return self.answer(py, 304, "Not Modified", &frame, b"");
        }
        let size = sent.len().to_string();
        let mut fields = vec![("Content-Type", kind)];
        if small.is_some() {
            fields.push(("Content-Encoding", "gzip"));
        }
        fields.push(("Content-Length", &size));
        fields.extend(frame);
        self.answer(py, 200, "OK", &fields, sent)
    }

    // Sends the page kept in ``pages`` for ``demo`` and ``lang`` (see Pages.get), compressed for a browser that takes it,
    // or a bodyless 304 for one that has it.
    // Returns: The status sent.
    #[allow(clippy::too_many_arguments)]
    fn page(
        &self,
        py: Python<'_>,
        headers: &Bound<'_, PyAny>,
        pages: &Pages,
        of: page::Sources,
        demo: &str,
        lang: &str,
        made: &Bound<'_, PyAny>,
        policy: &str,
        vary: &str,
    ) -> PyResult<u16> {
        let gzip = page::accepts_gzip(py, &asked(headers, "Accept-Encoding")?)?;
        let (body, etag) = pages.kept(py, &of, demo, lang, made, gzip)?;
        let about = About {
            kind: "text/html; charset=utf-8",
            policy,
            cache: "no-cache",
            encoding: if gzip { "gzip" } else { "" },
            etag: &etag,
            vary,
        };
        if page::has(&asked(headers, "If-None-Match")?, &etag) {
            self.answer(py, 304, "Not Modified", &about.fields(None), b"")?;
            return Ok(304);
        }
        let body = PyBackedBytes::from(body.into_bound(py));
        let size = body.len().to_string();
        self.answer(py, 200, "OK", &about.fields(Some(&size)), &body)?;
        Ok(200)
    }
}

// What an answer says of itself, beside its length.
struct About<'a> {
    kind: &'a str,
    policy: &'a str,
    cache: &'a str,
    encoding: &'a str,
    etag: &'a str,
    vary: &'a str,
}

impl<'a> About<'a> {
    // Returns: The headers every answer carries: nothing here is meant to be embedded anywhere else, sniffed as another
    //   type, or to leak its address onward.
    fn fields(&self, size: Option<&'a str>) -> Vec<(&'a str, &'a str)> {
        let mut out = vec![("Content-Type", self.kind)];
        if !self.encoding.is_empty() {
            out.push(("Content-Encoding", self.encoding));
        }
        if !self.vary.is_empty() {
            out.push(("Vary", self.vary));
        } else if !self.encoding.is_empty() {
            out.push(("Vary", "Accept-Encoding"));
        }
        if !self.etag.is_empty() {
            out.push(("ETag", self.etag));
        }
        if let Some(size) = size {
            out.push(("Content-Length", size));
        }
        out.extend([
            ("X-Frame-Options", "DENY"),
            ("X-Content-Type-Options", "nosniff"),
            ("Referrer-Policy", "no-referrer"),
            ("Cache-Control", self.cache),
        ]);
        if !self.policy.is_empty() {
            out.push(("Content-Security-Policy", self.policy));
        }
        out
    }
}

impl Exchange {
    // Returns: The next ``wanted`` bytes, or with ``line`` those up to a line's end.
    fn taken(&self, wanted: usize, line: bool) -> io::Result<Vec<u8>> {
        let mut out = Vec::new();
        let mut ahead = held(&self.wire.ahead);
        self.wire.stream.set_read_timeout(Some(self.limit))?;
        while out.len() < wanted {
            let (bytes, at) = &mut *ahead;
            if *at == bytes.len() {
                bytes.resize(LONGEST.min(wanted - out.len()).max(8192), 0);
                *at = 0;
                let got = self.wire.more(bytes);
                bytes.truncate(*got.as_ref().unwrap_or(&0));
                if got? == 0 {
                    break;
                }
            }
            let mut piece = &bytes[*at..];
            piece = &piece[..piece.len().min(wanted - out.len())];
            let end = memchr::memchr(b'\n', piece).filter(|_| line);
            piece = &piece[..end.map_or(piece.len(), |i| i + 1)];
            out.extend_from_slice(piece);
            *at += piece.len();
            if end.is_some() {
                break;
            }
        }
        Ok(out)
    }
}

// The requests under way, counted, and whether to stop taking more.
#[derive(Default)]
struct Under {
    stop: AtomicBool,
    count: Mutex<usize>,
    done: Condvar,
}

// Counts one request while it lives.
struct Counted(Arc<Under>);

impl Drop for Counted {
    fn drop(&mut self) {
        *held(&self.0.count) -= 1;
        self.0.done.notify_all();
    }
}

// Reads one request from ``stream`` and answers it, through ``server.attend`` unless it is one of ``files``.
fn attended(stream: TcpStream, files: &Arc<Files>, server: &Py<PyAny>) {
    let _ = stream.set_nodelay(true);
    let (Ok(peer), Ok(here)) = (stream.peer_addr(), stream.local_addr()) else {
        return;
    };
    let wire = Arc::new(Wire {
        stream,
        peer,
        here,
        ahead: Mutex::default(),
    });
    // Returns: How long a request may stall now (server.Handler.timeout). None when Python is gone.
    let allowed = || {
        Python::try_attach(|py| {
            let seconds = server.bind(py).getattr("timeout");
            let seconds = seconds.and_then(|s| s.extract::<f64>());
            let seconds = seconds
                .ok()
                .and_then(|s| Duration::try_from_secs_f64(s).ok());
            seconds.filter(|s| !s.is_zero()).unwrap_or(STALLED)
        })
    };
    let (mut bytes, mut waited) = (Vec::with_capacity(2048), false);
    let _ = wire.stream.set_read_timeout(Some(AT_ONCE));
    let head = loop {
        let mut room = [0; 4096];
        match wire.more(&mut room) {
            Ok(0) if bytes.is_empty() => return,
            Ok(0) => break None,
            Ok(n) => {
                let from = bytes.len();
                bytes.extend_from_slice(&room[..n]);
                if let Some(end) = end_of_head(&bytes, from) {
                    break plain(&bytes[..end]).map(|head| (head, end));
                }
                if bytes.len() > LONGEST {
                    break None;
                }
            }
            Err(e) if timed_out(&e) && !waited => {
                waited = true;
                let Some(limit) = allowed() else { return };
                let _ = wire.stream.set_read_timeout(Some(limit));
            }
            Err(_) => return,
        }
    };
    let head = match head {
        Some((head, _)) if asset_sent(&wire, files, &head) => return,
        Some((head, end)) => {
            *held(&wire.ahead) = (bytes, end);
            Some(head)
        }
        None => {
            *held(&wire.ahead) = (bytes, 0);
            None
        }
    };
    let Some(limit) = allowed() else { return };
    Python::try_attach(|py| {
        let exchange = || {
            let head = match head {
                Some(mut head) => {
                    let headers = Py::new(py, Headers(std::mem::take(&mut head.headers)))?;
                    Some((head, headers))
                }
                None => None,
            };
            let (wire, files) = (wire.clone(), files.clone());
            let exchange = Exchange {
                wire,
                files,
                head,
                limit,
            };
            server.call_method1(py, "attend", (exchange,))
        };
        if let Err(e) = exchange() {
            e.write_unraisable(py, Some(server.bind(py)));
        }
    });
    let _ = wire.stream.shutdown(Shutdown::Write);
}

// The port, and what has a thread that waits for a connection there give up.
struct Port {
    listener: Arc<TcpListener>,
    // (The same socket again, as what can be shut: made with the port, for a time when no file can be opened.)
    #[cfg(target_os = "linux")]
    same: TcpStream,
}

impl Port {
    // Takes ``port`` of ``host``. Errors: The system's.
    fn new(host: IpAddr, port: u16) -> io::Result<Self> {
        let listener = TcpListener::bind((host, port))?;
        Ok(Port {
            #[cfg(target_os = "linux")]
            same: std::os::fd::OwnedFd::from(listener.try_clone()?).into(),
            listener: Arc::new(listener),
        })
    }

    // Wakes the thread that waits for a connection. Linux does as the socket is shut. Elsewhere it takes a
    // connection, which may not come about: no file can be opened, or the system drops it.
    // Returns: Whether the thread is sure to wake.
    #[cfg(target_os = "linux")]
    fn wake(&self) -> bool {
        self.same.shutdown(Shutdown::Both).is_ok()
    }

    #[cfg(not(target_os = "linux"))]
    fn wake(&self) -> bool {
        let address = self.listener.local_addr();
        address.is_ok_and(|a| TcpStream::connect_timeout(&a, TO_WAKE).is_ok())
    }
}

// The server's address, and the connections it takes.
#[pyclass(frozen)]
struct Front {
    port: Mutex<Option<Port>>,
    taking: Mutex<Option<JoinHandle<()>>>,
    address: SocketAddr,
    files: Arc<Files>,
    under: Arc<Under>,
}

// Takes connections until ``under`` says stop, each answered in a thread of its own.
fn take(listener: &TcpListener, files: &Arc<Files>, under: &Arc<Under>, server: &Arc<Py<PyAny>>) {
    while !under.stop.load(Ordering::SeqCst) {
        let taken = listener.accept();
        if under.stop.load(Ordering::SeqCst) {
            break;
        }
        let Ok((stream, _)) = taken else {
            // (Too many files open, or a caller already gone.)
            thread::sleep(AT_ONCE);
            continue;
        };
        *held(&under.count) += 1;
        let counted = Counted(under.clone());
        let (files, server) = (files.clone(), server.clone());
        // (A thread the system refuses: the connection closes, as Python's own server has it.)
        let _ = Builder::new().stack_size(STACK).spawn(move || {
            let _counted = counted;
            attended(stream, &files, &server);
            // (The server is let go of before the request counts as ended.)
            drop(server);
        });
    }
}

#[pymethods]
impl Front {
    // Takes ``port`` (0: any free one) of ``host``. ``assets``: each file under /assets/ by its name, with its content
    // type; ``server``: what an answer says this server is.
    // Errors: OSError when the port is taken.
    #[new]
    fn new(
        py: Python<'_>,
        host: IpAddr,
        port: u16,
        assets: HashMap<String, (PathBuf, String)>,
        server: String,
    ) -> PyResult<Self> {
        let taken = py.detach(|| {
            let port = Port::new(host, port)?;
            let address = port.listener.local_addr()?;
            Ok((port, address))
        });
        let place = PathBuf::from(format!("{host}:{port}"));
        let (port, address) = taken.map_err(|e: io::Error| disk::refused_at(&e, &place))?;
        Ok(Front {
            port: Mutex::new(Some(port)),
            taking: Mutex::default(),
            address,
            files: Arc::new(Files { assets, server }),
            under: Arc::default(),
        })
    }

    #[getter]
    fn address(&self) -> (String, u16) {
        (self.address.ip().to_string(), self.address.port())
    }

    // Starts taking connections, until ``stop``: a picture of the page is answered at once, every other request through
    // ``server.attend(exchange)``, a stall allowed for ``server.timeout`` seconds.
    // Errors: ValueError when the port was given up; OSError when no thread can be started.
    fn serve(&self, server: Py<PyAny>) -> PyResult<()> {
        let listener = held(&self.port).as_ref().map(|p| p.listener.clone());
        let listener = listener.ok_or_else(|| PyValueError::new_err("this server is closed"))?;
        let (files, under) = (self.files.clone(), self.under.clone());
        let server = Arc::new(server);
        let taking = Builder::new().spawn(move || take(&listener, &files, &under, &server))?;
        *held(&self.taking) = Some(taking);
        Ok(())
    }

    // Takes no more connections, for good, and gives the port up. The requests under way go on.
    fn stop(&self, py: Python<'_>) {
        self.under.stop.store(true, Ordering::SeqCst);
        let (port, taking) = (held(&self.port).take(), held(&self.taking).take());
        py.detach(|| {
            if let (Some(port), Some(taking)) = (port, taking) {
                // (One that nothing woke ends with the next connection, or with the process.)
                if port.wake() {
                    let _ = taking.join();
                }
            }
        });
    }

    // Waits at most ``seconds`` for the requests under way. Returns: Whether all ended.
    fn finish(&self, py: Python<'_>, seconds: f64) -> bool {
        let limit = Duration::try_from_secs_f64(seconds).unwrap_or_default();
        py.detach(|| {
            let count = held(&self.under.count);
            let left = self
                .under
                .done
                .wait_timeout_while(count, limit, |n| *n > 0)
                .unwrap_or_else(PoisonError::into_inner);
            *left.0 == 0
        })
    }
}

// Returns: Why a write that says it comes from ``origin`` is refused, "" when it is the page's own: an address of this
//   computer on this server's ``port``, sent as JSON unless ``json`` is false. The page's own fetch always is; a page
//   elsewhere can post to 127.0.0.1 with a simple request, which never is.
// Errors: ValueError for an origin that cannot be read: nothing is let through.
#[pyfunction]
fn write_refusal(
    py: Python<'_>,
    origin: Option<&str>,
    kind: Option<&str>,
    port: u16,
    json: bool,
) -> PyResult<String> {
    let shown = |text: &str| py::str_of(PyString::new(py, text).repr()?.as_any());
    match origin.unwrap_or_default() {
        "" => {}
        "null" => return Ok("opaque origin".into()),
        origin => {
            let read = url::split(origin)
                .ok_or_else(|| PyValueError::new_err("an origin that cannot be read"))?;
            let host = read.host();
            if !LOOPBACK.contains(&&*host) {
                let named = if host.is_empty() { origin } else { &host };
                return Ok(format!("cross-site request from {}", shown(named)?));
            }
            // Loopback on another port is another site: a dev server an agent started, say.
            let theirs = read
                .port()
                .map_err(|()| PyValueError::new_err("an origin whose port is none"))?;
            if theirs != Some(port) {
                let theirs = theirs.map_or("None".into(), |p| p.to_string());
                return Ok(format!("cross-site request from port {theirs}"));
            }
        }
    }
    let kind = kind.unwrap_or_default().split(';').next().unwrap_or("");
    let kind = kind.trim_matches(py::is_space).to_lowercase();
    if json && kind != "application/json" {
        let named = if kind.is_empty() { "nothing" } else { &kind };
        return Ok(format!(
            "a write must be application/json, not {}",
            shown(named)?
        ));
    }
    Ok(String::new())
}

// Returns: Whether a Host header (None: there is none) names this computer itself.
#[pyfunction]
fn is_loopback(host: Option<&str>) -> bool {
    loopback(host.unwrap_or_default())
}

// What harness/ui/server.py calls.
#[pymodule(name = "front")]
pub mod part {
    #[pymodule_export]
    use super::{Exchange, Front, Headers, is_loopback, write_refusal};
}

#[cfg(test)]
mod tests {
    use super::*;

    #[test]
    fn a_plain_head_is_read_and_an_odd_one_left_to_python() {
        let head = plain(b"GET //a?b HTTP/1.1\r\nHost: x:1\r\nA:\t b \r\n\r\n").unwrap();
        assert_eq!((&*head.path, &*head.line), ("/a?b", "GET //a?b HTTP/1.1"));
        assert_eq!(head.headers[1], ("A".into(), "b ".into()));
        for odd in [
            &b"GET / HTTP/2.0\r\n\r\n"[..],
            b"GET /\r\n\r\n",
            b"\r\n",
            b"GET / HTTP/1.1\r\nHost: a\rHost: b\r\n\r\n",
            b"GET / HTTP/1.1\r\nHost: a\r\n b\r\n\r\n",
            b"GET / HTTP/1.1\r\nHost : a\r\n\r\n",
            b"GET / HTTP/1.1\r\n: a\r\n\r\n",
            b"GET / HTTP/1.1\r\nHost\r\n\r\n",
            b"GET / HTTP/1.1\r\nA: \xe9\r\n\r\n",
        ] {
            assert_eq!(plain(odd), None, "{odd:?}");
        }
    }

    #[test]
    fn a_head_ends_at_its_empty_line() {
        assert_eq!(
            end_of_head(b"GET / HTTP/1.1\r\nA: b\r\n\r\nrest", 0),
            Some(24)
        );
        assert_eq!(end_of_head(b"GET / HTTP/1.1\n\nrest", 0), Some(16));
        assert_eq!(end_of_head(b"GET / HTTP/1.1\r\nA: b\r\n\r", 0), None);
        assert_eq!(end_of_head(b"GET / HTTP/1.1\r\nA: b\r\n\r\n", 23), Some(24));
        assert_eq!(end_of_head(b"\r\nGET", 0), Some(2));
    }

    #[test]
    fn only_the_forms_the_page_uses_name_an_asset() {
        assert_eq!(
            asset("/assets/a/b.woff2?v=12ab"),
            Some(("a/b.woff2", "12ab"))
        );
        assert_eq!(asset("/favicon.ico"), Some(("favicon.ico", "")));
        for other in [
            "/assets/a%2e",
            "/assets/a?w=1",
            "/assets/a?v=1&v=2",
            "/assets/a;b",
            "/x",
        ] {
            assert_eq!(asset(other), None);
        }
    }
}
