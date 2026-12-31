// harness/platform/shared/native/src/ui/previews.rs
// Purpose: The live preview of an entry's page in the person's browser: which ports a run's bridge lists now, and the
//   one the person opened, served on the same port of this computer. A connection is joined to the bridge only for a
//   browser that opened Haskap's one-time address (it holds this preview's cookie); anything else is refused. A
//   browser uses one connection for many requests and sends its cookies to every port of a computer, so each request
//   is read: whose page asks it, and that no page's server is given a cookie that opens a preview.
// Used by: harness/ui/previews.py, through harness/platform/shared/native/src/lib.rs.

use std::collections::HashMap;
use std::ffi::OsStr;
use std::io::{self, Read, Write};
use std::net::{Ipv4Addr, Shutdown, SocketAddr, TcpListener, TcpStream};
use std::path::{Path, PathBuf};
use std::sync::{Arc, Condvar, LazyLock, Mutex, PoisonError};
use std::thread::{self, Builder};
use std::time::{Duration, SystemTime};

use pyo3::prelude::*;
use pyo3::pybacked::PyBackedBytes;
use pyo3::sync::MutexExt;
use pyo3::types::{PyBytes, PyDict};

use crate::entries::bridge::SOCKET;
use crate::val::Val;
use crate::walk::Folder;
use crate::{disk, files, py, url, urls};

// The longest list of ports a bridge writes (every port there is), in bytes.
const LONGEST_LIST: u64 = 1 << 19;
// The longest head of a request: it is judged whole or not at all.
const LONGEST_HEAD: usize = 64 * 1024;
// How the cookies that open previews begin (harness.ui.previews.Preview).
const OURS: &[u8] = b"haskap_preview_";
// How often a preview looks whether its run's bridge is still there.
const LOOK: Duration = Duration::from_secs(1);
// How long a browser may stall while its request's head is read and Haskap's own answers are sent.
const STALLED: Duration = Duration::from_secs(30);
// The stack of a connection's thread: some call Python.
const STACK: usize = 4 << 20;

// Whose page each port of this computer showed last: its preview folder. (A page stays open in the browser when its run
// is over.)
static SHOWED: LazyLock<Mutex<HashMap<u16, PathBuf>>> = LazyLock::new(Mutex::default);

// Notes whose page each port showed before Haskap's last start (``before``: port and preview folder), where it showed
// none since.
#[pyfunction]
fn showed_before(py: Python<'_>, before: Vec<(u16, PathBuf)>) {
    let showed = SHOWED.lock_py_attached(py);
    let mut showed = showed.unwrap_or_else(PoisonError::into_inner);
    for (port, folder) in before {
        showed.entry(port).or_insert(folder);
    }
}

// ---------------------------------------------------------------- what a run lists

// Returns: The seconds since 1970 now.
fn now() -> f64 {
    let since = SystemTime::now().duration_since(SystemTime::UNIX_EPOCH);
    since.map_or(0.0, |d| d.as_secs_f64())
}

// Returns: The JSON object in ``file`` when it was said within ``fresh`` seconds of ``now``, else None.
fn fresh(file: io::Result<std::fs::File>, now: f64, fresh: f64) -> Option<Val> {
    let file = file.ok()?;
    let mut data = Vec::new();
    if !file.metadata().ok()?.is_file() {
        return None;
    }
    file.take(LONGEST_LIST).read_to_end(&mut data).ok()?;
    let doc = crate::val::loaded_bytes(&data).ok()??;
    let at = doc.get("at").and_then(Val::number)?;
    (doc.dict().is_some() && now - at <= fresh).then_some(doc)
}

// Returns: The number ``value`` holds when it is a port from ``least`` up.
fn port_of(value: &Val, least: i128) -> Option<u16> {
    let held = value.whole().filter(|p| *p >= least);
    held.and_then(|p| u16::try_from(p).ok())
}

// Returns: Whether the bridge's socket is in ``folder``. (A link in its place is none: the jail can write there.)
fn bridged(folder: &Path) -> bool {
    folder
        .join(SOCKET)
        .symlink_metadata()
        .is_ok_and(|m| !m.is_symlink())
}

// Returns: The list a bridge left in ``folder``. The jail can write there and put another in the folder's own place: no
//   link is followed on the way to it, and nothing is waited for.
fn list_in(folder: &Path) -> io::Result<std::fs::File> {
    let missing = || io::Error::from(io::ErrorKind::NotFound);
    let own = folder.file_name().ok_or_else(missing)?;
    let scratch = folder.parent().ok_or_else(missing)?;
    let step = scratch.parent().filter(|s| !s.as_os_str().is_empty());
    let step = Folder::open(step.unwrap_or(Path::new(".")))?;
    let scratch = step.folder(scratch.file_name().ok_or_else(missing)?)?;
    scratch.folder(own)?.file(OsStr::new("ports.json"))
}

// Returns: The ports listed in ``folder``'s ports.json, each once, in order.
fn listed(folder: &Path, now: f64, within: f64) -> Vec<u16> {
    let doc = fresh(list_in(folder), now, within);
    if doc.is_none() || !bridged(folder) {
        return Vec::new();
    }
    let ports = doc.as_ref().and_then(|d| d.get("ports"));
    let ports = ports.and_then(Val::list).unwrap_or_default();
    let mut out: Vec<u16> = ports.iter().filter_map(|p| port_of(p, 1024)).collect();
    out.sort_unstable();
    out.dedup();
    out
}

// Returns: The ports the bridge in ``folder`` lists now, within ``fresh`` seconds; none when its list is old, missing
//   or no list, or its socket is gone.
#[pyfunction]
#[pyo3(signature = (folder, now, fresh))]
fn ports(py: Python<'_>, folder: PathBuf, now: Option<f64>, fresh: f64) -> Vec<u16> {
    py.detach(|| listed(&folder, now.unwrap_or_else(self::now), fresh))
}

// Returns: The preview folders (called ``name``) of the steps of the run in ``folder``, by their steps' names in order.
fn steps(folder: &Path, name: &str) -> Vec<(PathBuf, PathBuf)> {
    let nodes = folder.join("host").join("nodes");
    let Ok(all) = std::fs::read_dir(&nodes) else {
        return Vec::new();
    };
    let names = all.flatten().map(|e| PathBuf::from(e.file_name()));
    let mut out: Vec<(PathBuf, PathBuf)> = names
        .map(|step| {
            let there = nodes.join(&step).join("scratch").join(name);
            (step, there)
        })
        // (Not a link: the jail can put one in its folder's place.)
        .filter(|(_, there)| there.symlink_metadata().is_ok_and(|m| m.is_dir()))
        .collect();
    out.sort();
    out
}

// Returns: Of each step of the run in ``folder`` with a preview folder (``name``): (its name, that folder, the ports it
//   lists now).
#[pyfunction]
fn of_run(py: Python<'_>, folder: PathBuf, name: &str, fresh: f64) -> Vec<Listed> {
    py.detach(|| {
        let now = now();
        let all = steps(&folder, name).into_iter();
        all.map(|(step, there)| {
            let ports = listed(&there, now, fresh);
            (step.into_os_string(), there, ports)
        })
        .collect()
    })
}

type Listed = (std::ffi::OsString, PathBuf, Vec<u16>);

// Returns: What each step of the run in ``folder`` with a preview folder (``name``) exposes to this computer now, said in
//   the file ``said`` beside its scratch folder, where no jail can write, within ``fresh`` seconds: only an address of
//   this computer itself.
#[pyfunction]
#[pyo3(signature = (folder, name, said, now, fresh))]
fn exposed<'py>(
    py: Python<'py>,
    folder: PathBuf,
    name: &str,
    said: &str,
    now: Option<f64>,
    fresh: f64,
) -> PyResult<Vec<Bound<'py, PyDict>>> {
    let all: Vec<_> = py.detach(|| {
        let now = now.unwrap_or_else(self::now);
        let steps = steps(&folder, name).into_iter();
        let read = |(step, there): (PathBuf, PathBuf)| {
            let beside = there.parent()?.with_file_name(said);
            Some((step, self::fresh(files::open(&beside), now, fresh)?))
        };
        steps.filter_map(read).collect()
    });
    let mut out = Vec::new();
    for (step, doc) in &all {
        let host = ["127.0.0.1", "::1"]
            .into_iter()
            .find(|h| doc.get("host").is_some_and(|v| v.is(h)));
        let port = doc.get("port").and_then(|p| port_of(p, 1));
        let (Some(host), Some(port)) = (host, port) else {
            continue;
        };
        let what = crate::val::word(doc.get("what"))?;
        let row = PyDict::new(py);
        row.set_item("step", step.as_os_str())?;
        row.set_item("what", py::cut(&what.seen(), 200))?;
        let address = SocketAddr::new(host.parse()?, port);
        row.set_item("address", address.to_string())?;
        row.set_item("port", port)?;
        let inside = doc.get("inside").and_then(Val::whole).unwrap_or(0);
        row.set_item("inside", inside)?;
        out.push(row);
    }
    Ok(out)
}

// ---------------------------------------------------------------- one served here

// The other end of a preview's connection: the bridge's socket as Rust opened it, or as Python did (a terminal's own
// bridge; Windows, whose Unix sockets Rust does not open).
enum Bridge {
    #[cfg(unix)]
    Own(Arc<std::os::unix::net::UnixStream>),
    Python(Arc<Py<PyAny>>),
}

fn from_python(py: Python<'_>, error: PyErr) -> io::Error {
    drop(error.into_value(py));
    io::ErrorKind::Other.into()
}

impl Bridge {
    fn recv(&self, to: &mut [u8]) -> io::Result<usize> {
        match self {
            #[cfg(unix)]
            Bridge::Own(s) => loop {
                match (&**s).read(to) {
                    Err(e) if e.kind() == io::ErrorKind::Interrupted => {}
                    got => return got,
                }
            },
            Bridge::Python(s) => Python::attach(|py| {
                let got = s.call_method1(py, "recv", (to.len(),));
                let got = got.and_then(|b| Ok(b.extract::<PyBackedBytes>(py)?));
                let got = got.map_err(|e| from_python(py, e))?;
                to[..got.len()].copy_from_slice(&got);
                Ok(got.len())
            }),
        }
    }

    fn send(&self, data: &[u8]) -> io::Result<()> {
        match self {
            #[cfg(unix)]
            Bridge::Own(s) => (&**s).write_all(data),
            Bridge::Python(s) => Python::attach(|py| {
                let sent = s.call_method1(py, "sendall", (PyBytes::new(py, data),));
                sent.map(drop).map_err(|e| from_python(py, e))
            }),
        }
    }

    fn end(&self) {
        match self {
            #[cfg(unix)]
            Bridge::Own(s) => drop(s.shutdown(Shutdown::Both)),
            Bridge::Python(s) => Python::attach(|py| {
                // (2: both ways, on every system.)
                if let Err(e) = s.call_method1(py, "shutdown", (2,)) {
                    drop(from_python(py, e));
                }
            }),
        }
    }
}

// What a preview is made of: the bridge's folder, the port, this preview's cookie with its word, and what of Python it
// asks for a page that has a word or a key of its own (harness.entries.terminal_words).
struct Page {
    folder: PathBuf,
    port: u16,
    query: String,
    cookie: String,
    token: String,
    // The file Haskap keeps for such a page: most have none, and then Python is never asked.
    kept: PathBuf,
    words: Py<PyAny>,
    stop: Mutex<Stage>,
    changed: Condvar,
}

// Where a preview is: serving, told to stop, or its port given up.
#[derive(Clone, Copy, PartialEq)]
enum Stage {
    Serving,
    Stopping,
    Ended,
}

// Returns: Whether the two are the same, in a time that does not tell where they differ.
fn same(given: &str, kept: &str) -> bool {
    let (given, kept) = (given.as_bytes(), kept.as_bytes());
    let differ = given.iter().zip(kept).fold(0, |all, (a, b)| all | (a ^ b));
    given.len() == kept.len() && std::hint::black_box(differ) == 0
}

// Sends one of Haskap's own answers, and closes.
fn reply(browser: &TcpStream, status: &str, fields: &[(&str, &str)], body: &str) -> io::Result<()> {
    let mut said = format!("HTTP/1.1 {status}\r\n");
    for (name, value) in fields {
        said += &format!("{name}: {value}\r\n");
    }
    said += &format!(
        "Content-Length: {}\r\nConnection: close\r\n\r\n",
        body.len()
    );
    said += body;
    let mut to = browser;
    to.write_all(said.as_bytes())
}

fn refused(browser: &TcpStream, status: &str, words: &str) -> io::Result<()> {
    reply(browser, status, &[("Content-Type", "text/plain")], words)
}

fn refuse(browser: &TcpStream) -> io::Result<()> {
    let words = "Open this preview from its run in Haskap.\n";
    refused(browser, "403 Forbidden", words)
}

// What follows a request's head on its connection: so many bytes, or pieces that each say their length.
#[derive(Debug, PartialEq)]
enum Follows {
    Bytes(u64),
    Pieces,
}

// Returns: Whether the byte ``b`` is white space, as Python's bytes.strip takes it.
fn is_blank(b: &u8) -> bool {
    matches!(b, b' ' | b'\t'..=b'\r')
}

fn stripped(mut bytes: &[u8]) -> &[u8] {
    while let [first, rest @ ..] = bytes
        && is_blank(first)
    {
        bytes = rest;
    }
    while let [rest @ .., last] = bytes
        && is_blank(last)
    {
        bytes = rest;
    }
    bytes
}

// Returns: The values of the fields ``name`` in a request's head, in order.
fn values<'a>(head: &'a [u8], name: &str) -> impl Iterator<Item = &'a [u8]> {
    let lines = head.split(|b| *b == b'\n').skip(1);
    lines.filter_map(move |line| {
        let at = line.iter().position(|b| *b == b':')?;
        let is = stripped(&line[..at]).eq_ignore_ascii_case(name.as_bytes());
        is.then(|| stripped(&line[at + 1..]))
    })
}

// Returns: ``head`` with each field that goes on in the next line in one line.
fn unfolded(head: Vec<u8>) -> Vec<u8> {
    let folds = |w: &[u8]| w[0] == b'\n' && matches!(w[1], b' ' | b'\t');
    if !head.windows(2).any(folds) {
        return head;
    }
    let mut out: Vec<u8> = Vec::with_capacity(head.len());
    for line in head.split_inclusive(|b| *b == b'\n') {
        if matches!(line, [b' ' | b'\t', ..]) {
            while matches!(out.last(), Some(b'\r' | b'\n')) {
                out.pop();
            }
        }
        out.extend_from_slice(line);
    }
    out
}

// Returns: A request's head without the cookies that open previews: a page's server has no use for them, and another
//   run's is among them.
fn cleaned(head: &[u8]) -> Vec<u8> {
    let mut out = Vec::with_capacity(head.len());
    for (n, line) in head.split_inclusive(|b| *b == b'\n').enumerate() {
        let at = line.iter().position(|b| *b == b':').filter(|_| n > 0);
        let named = |at: &usize| stripped(&line[..*at]).eq_ignore_ascii_case(b"cookie");
        let Some(at) = at.filter(named) else {
            out.extend_from_slice(line);
            continue;
        };
        let last = line.iter().rposition(|b| !matches!(b, b'\r' | b'\n'));
        let (field, end) = line.split_at(last.map_or(0, |e| e + 1));
        let all = field[at + 1..].split(|b| *b == b';');
        let kept: Vec<&[u8]> = all.filter(|c| !stripped(c).starts_with(OURS)).collect();
        if kept.is_empty() {
            continue;
        }
        out.extend_from_slice(&line[..=at]);
        out.push(b' ');
        out.extend_from_slice(stripped(&kept.join(&b';')));
        out.extend_from_slice(end);
    }
    out
}

// Returns: A request ``head``, with what follows it, without the cookies that open previews.
#[pyfunction]
fn without_ours<'py>(py: Python<'py>, head: &[u8]) -> Bound<'py, PyBytes> {
    let end = memchr::memmem::find(head, b"\r\n\r\n").map_or(head.len(), |e| e + 4);
    PyBytes::new(py, &[&cleaned(&head[..end]), &head[end..]].concat())
}

// Returns: What follows the head of a request; None where it does not say so clearly, as what comes after it could
//   then not be told from the next request.
fn follows(head: &[u8]) -> Option<Follows> {
    // (Some servers take any empty line for the end of the head.)
    let fields = head.strip_suffix(b"\r\n\r\n").unwrap_or(head);
    if fields
        .split(|b| *b == b'\n')
        .any(|line| matches!(line, [] | [b'\r']))
    {
        return None;
    }
    let sizes: Vec<_> = values(head, "content-length").collect();
    let coded: Vec<_> = values(head, "transfer-encoding").collect();
    match (&*sizes, &*coded) {
        ([], []) => Some(Follows::Bytes(0)),
        ([], [coded]) => coded
            .eq_ignore_ascii_case(b"chunked")
            .then_some(Follows::Pieces),
        ([size], []) if size.iter().all(u8::is_ascii_digit) => {
            let size = std::str::from_utf8(size).ok()?.parse();
            size.ok().map(Follows::Bytes)
        }
        _ => None,
    }
}

// What a browser asks on one connection, read request by request.
struct Asked<'a> {
    browser: &'a TcpStream,
    // What was read and not handed on.
    held: Vec<u8>,
}

impl Asked<'_> {
    // Reads on. Returns: Whether there was more.
    fn more(&mut self) -> io::Result<bool> {
        let mut piece = [0; 16 * 1024];
        loop {
            match self.browser.read(&mut piece) {
                Ok(n) => {
                    self.held.extend_from_slice(&piece[..n]);
                    return Ok(n > 0);
                }
                Err(e) if e.kind() == io::ErrorKind::Interrupted => {}
                Err(e) => return Err(e),
            }
        }
    }

    // Returns: What is held up to the end of the first ``mark``, taken out; None when the browser ends first.
    // Errors: InvalidData when that is more than LONGEST_HEAD bytes.
    fn until(&mut self, mark: &[u8]) -> io::Result<Option<Vec<u8>>> {
        let mut seen = 0;
        loop {
            let found = memchr::memmem::find(&self.held[seen..], mark);
            let end = found.map(|at| seen + at + mark.len());
            if end.unwrap_or(self.held.len()) > LONGEST_HEAD {
                return Err(io::ErrorKind::InvalidData.into());
            }
            if let Some(end) = end {
                let rest = self.held.split_off(end);
                return Ok(Some(std::mem::replace(&mut self.held, rest)));
            }
            seen = self.held.len().saturating_sub(mark.len() - 1);
            if !self.more()? {
                return Ok(None);
            }
        }
    }

    // Returns: The head of the next request, whole; None when the browser ended.
    fn head(&mut self) -> io::Result<Option<Vec<u8>>> {
        // (An empty line before a request says nothing.)
        loop {
            if self.held.starts_with(b"\r\n") {
                self.held.drain(..2);
            } else if self.held.len() > 1 {
                break;
            } else if !self.more()? {
                return Ok(None);
            }
        }
        Ok(self.until(b"\r\n\r\n")?.map(unfolded))
    }

    // Returns: The next line without its end; None when the browser ended. Errors: InvalidData for one with half a line end in it.
    fn line(&mut self) -> io::Result<Option<Vec<u8>>> {
        let Some(mut line) = self.until(b"\r\n")? else {
            return Ok(None);
        };
        line.truncate(line.len() - 2);
        if memchr::memchr2(b'\r', b'\n', &line).is_some() {
            return Err(io::ErrorKind::InvalidData.into());
        }
        Ok(Some(line))
    }

    // Hands on the next ``n`` bytes. Returns: Whether they all came.
    fn pass(&mut self, mut n: u64, to: &Bridge) -> io::Result<bool> {
        while n > 0 {
            if self.held.is_empty() && !self.more()? {
                return Ok(false);
            }
            let now = usize::try_from(n).map_or(self.held.len(), |n| n.min(self.held.len()));
            to.send(&self.held[..now])?;
            self.held.drain(..now);
            n -= now as u64;
        }
        Ok(true)
    }

    // Hands on what follows a request's head. Returns: Whether it all came.
    fn rest(&mut self, what: &Follows, to: &Bridge) -> io::Result<bool> {
        if let Follows::Bytes(n) = what {
            return self.pass(*n, to);
        }
        // (Said again in this proxy's own words: a line of it with more than its size, or a line end some servers take for
        //   one and others not, could hold what one of them reads as a next request.)
        while let Some(line) = self.line()? {
            let size = line.split(|b| *b == b';').next();
            let size = size.and_then(|s| std::str::from_utf8(stripped(s)).ok());
            let size = size.filter(|s| s.bytes().all(|b| b.is_ascii_hexdigit()));
            let size = size.and_then(|s| u64::from_str_radix(s, 16).ok());
            let size = size.ok_or(io::ErrorKind::InvalidData)?;
            to.send(format!("{size:x}\r\n").as_bytes())?;
            if size > 0 {
                // (Its own line end after it.)
                if !self.pass(size, to)? {
                    return Ok(false);
                }
                match self.line()? {
                    Some(end) if end.is_empty() => to.send(b"\r\n")?,
                    Some(_) => return Err(io::ErrorKind::InvalidData.into()),
                    None => return Ok(false),
                }
                continue;
            }
            // (The fields after the last piece, which no browser sends, are not handed on.)
            while let Some(line) = self.line()? {
                if line.is_empty() {
                    to.send(b"\r\n")?;
                    return Ok(true);
                }
            }
        }
        Ok(false)
    }
}

// How the page's server answers a request that asks to speak something else than HTTP from here on (a WebSocket).
#[derive(Clone, Copy, PartialEq)]
enum Turn {
    // No such request waits for its answer.
    None,
    Asked,
    // It answered 101: what follows is no request.
    Taken,
}

// The page's server at the other end of the bridge, and how it answers such a request.
struct Joined {
    bridge: Bridge,
    turn: Mutex<Turn>,
    said: Condvar,
}

// Returns: Whether what a server ``said`` answers 101; None while that cannot be told.
fn takes_turn(said: &[u8]) -> Option<bool> {
    let mut rest = said;
    loop {
        let Some(end) = memchr::memmem::find(rest, b"\r\n\r\n") else {
            return (rest.len() > LONGEST_HEAD).then_some(false);
        };
        let is_http = rest.starts_with(b"HTTP/1.") && rest.get(8) == Some(&b' ');
        match rest.get(9..12).filter(|_| is_http) {
            Some(b"101") => return Some(true),
            // (Others before its answer: go on, early hints.)
            Some([b'1', ..]) => rest = &rest[end + 4..],
            _ => return Some(false),
        }
    }
}

impl Joined {
    fn turn(&self) -> std::sync::MutexGuard<'_, Turn> {
        self.turn.lock().unwrap_or_else(PoisonError::into_inner)
    }

    fn turn_is(&self, turn: Turn) {
        *self.turn() = turn;
        self.said.notify_all();
    }

    // Returns: Whether the server took the turn it was asked for, once it has answered.
    fn taken(&self) -> bool {
        let turn = self.turn();
        let turn = self.said.wait_while(turn, |t| *t == Turn::Asked);
        *turn.unwrap_or_else(PoisonError::into_inner) == Turn::Taken
    }

    // Gives the browser what the server says until either ends, then ends both.
    fn answer(&self, browser: &TcpStream) {
        let (mut piece, mut to) = (vec![0; 64 * 1024], browser);
        let mut said = Vec::new();
        while let Ok(n @ 1..) = self.bridge.recv(&mut piece) {
            if *self.turn() == Turn::Asked {
                said.extend_from_slice(&piece[..n]);
                if let Some(taken) = takes_turn(&said) {
                    said = Vec::new();
                    self.turn_is(if taken { Turn::Taken } else { Turn::None });
                }
            }
            if to.write_all(&piece[..n]).is_err() {
                break;
            }
        }
        self.end(browser);
    }

    fn end(&self, browser: &TcpStream) {
        let _ = browser.shutdown(Shutdown::Both);
        self.bridge.end();
        if *self.turn() == Turn::Asked {
            self.turn_is(Turn::None);
        }
    }
}

// Returns: ``bytes`` as text, a character for each (latin-1).
fn wide(bytes: &[u8]) -> String {
    bytes.iter().copied().map(char::from).collect()
}

// Returns: The value of the cookie ``name`` in a request's head, the last one given; "" for none.
fn cookie(head: &[u8], name: &str) -> String {
    let mut out = String::new();
    for all in values(head, "cookie") {
        for one in wide(all).split(';') {
            let one = one.trim_matches(py::is_space);
            let (key, value) = one.split_once('=').unwrap_or((one, ""));
            if key == name {
                out = value.into();
            }
        }
    }
    out
}

// Returns: The port of this computer that the page at address ``page`` is on, 0 for a page of elsewhere; None when it
//   names no page ("null").
// Errors: InvalidInput when it cannot be read.
fn asker(page: &[u8]) -> io::Result<Option<u16>> {
    let page = wide(page);
    let unread = || io::Error::from(io::ErrorKind::InvalidInput);
    let from = url::split(page.trim_matches(py::is_space)).ok_or_else(unread)?;
    match &*from.host() {
        "" => Ok(None),
        "localhost" | "127.0.0.1" | "::1" => {
            let port = from.port().map_err(|()| unread())?;
            Ok(Some(port.filter(|p| *p > 0).unwrap_or(80)))
        }
        _ => Ok(Some(0)),
    }
}

impl Page {
    fn alive(&self) -> bool {
        self.stage() == Stage::Serving && bridged(&self.folder)
    }

    fn stage(&self) -> Stage {
        *self.stop.lock().unwrap_or_else(PoisonError::into_inner)
    }

    fn become_(&self, stage: Stage) {
        let mut now = self.stop.lock().unwrap_or_else(PoisonError::into_inner);
        if *now != Stage::Ended {
            *now = stage;
        }
        self.changed.notify_all();
    }

    // Sends the browser that opened the one-time address on without it, with this preview's cookie, and with the key
    // of the page's own server when it has one.
    fn opened(&self, browser: &TcpStream, asked: &url::Split) -> io::Result<()> {
        let key: Vec<(String, String)> = if self.kept.exists() {
            Python::attach(|py| {
                let key = self
                    .words
                    .call_method1(py, "opening", (&self.folder, self.port));
                let key = key.and_then(|k| {
                    k.bind(py)
                        .call_method0("items")?
                        .try_iter()?
                        .map(|x| x?.extract())
                        .collect()
                });
                key.map_err(|e: PyErr| from_python(py, e))
            })?
        } else {
            Vec::new()
        };
        let own = urls::pairs(&asked.query);
        let own = own
            .iter()
            .filter(|(k, _)| *k != self.query && !key.iter().any(|(own, _)| own == k));
        let form = |text: &str| urls::quote(text.as_bytes(), " ").replace(' ', "+");
        let rest: Vec<String> = own
            .chain(&key)
            .map(|(k, v)| format!("{}={}", form(k), form(v)))
            .collect();
        let mut to = asked.path.clone();
        if !rest.is_empty() {
            to = format!("{to}?{}", rest.join("&"));
        }
        let to = if to.is_empty() { "/" } else { &to };
        let set = format!(
            "{}={}; Path=/; HttpOnly; SameSite=Strict",
            self.cookie, self.token
        );
        let fields = [
            ("Location", to),
            ("Cache-Control", "no-store"),
            ("Set-Cookie", &set),
        ];
        reply(browser, "302 Found", &fields, "")
    }

    // Returns: What terminal_words' ``call`` says of this page, where Haskap keeps something for one of this run's.
    fn asked<T>(
        &self,
        call: &str,
        head: Option<&[u8]>,
        read: impl FnOnce(&Bound<'_, PyAny>) -> PyResult<T>,
    ) -> io::Result<Option<T>> {
        if !self.kept.exists() {
            return Ok(None);
        }
        Python::attach(|py| {
            let (words, at) = (self.words.bind(py), (&self.folder, self.port));
            let said = match head {
                None => words.call_method1(call, at),
                Some(h) => words.call_method1(call, (at.0, at.1, PyBytes::new(py, h))),
            };
            let said = said.and_then(|s| read(&s));
            said.map(Some).map_err(|e| from_python(py, e))
        })
    }

    // Returns: Whether the page that made the request with head ``head`` may ask this one anything. The page's own may;
    //   another run's never, nor for a page that is kept for the person alone (a terminal's) any other that says its
    //   Origin, or that shows a preview.
    fn may_ask(&self, head: &[u8]) -> io::Result<bool> {
        let ports = |name| -> Option<Vec<u16>> {
            let pages = values(head, name).filter_map(|page| asker(page).transpose());
            pages.collect::<Result<_, _>>().ok()
        };
        let (Some(named), Some(pages)) = (ports("origin"), ports("referer")) else {
            return Ok(false);
        };
        let (own, showed) = (|p: &u16| *p == self.port, |p: &u16| self.showed(*p));
        let mut others = named.iter().chain(&pages).filter(|p| !own(p));
        if others.any(|p| showed(p) == Some(false)) {
            return Ok(false);
        }
        // (A browser says no Origin with a picture, a script, a style, a frame or a link, and "null" with the form of
        // a page that keeps back which it is.)
        let other = if named.is_empty() {
            pages.iter().any(|p| !own(p) && showed(p).is_some())
        } else {
            !named.iter().all(own)
        };
        if other && self.is_kept()? {
            return Ok(false);
        }
        if !named.is_empty() || pages.iter().any(|p| own(p) || showed(p).is_some()) {
            return Ok(true);
        }
        let from: Vec<_> = values(head, "sec-fetch-site").collect();
        let near = |site: &&[u8]| matches!(*site, b"same-origin" | b"none");
        if !from.is_empty() && from.iter().all(near) {
            return Ok(true);
        }
        let nobody = values(head, "origin").next().is_some();
        if nobody || !pages.is_empty() || from.is_empty() {
            return Ok(!nobody);
        }
        // By a page that keeps back which: only a page opened by itself, as Haskap's own page, which says no Referer,
        // opens a preview. (One that another run's page opens so, with its Referer kept back, cannot be told from it.
        // That page can read nothing of it.)
        let is = |name, value: &[u8]| values(head, name).eq([value]);
        Ok(head.starts_with(b"GET ")
            && is("sec-fetch-mode", b"navigate")
            && is("sec-fetch-dest", b"document"))
    }

    // Returns: Whether what ``port`` of this computer showed last was this run's; None when it showed no preview.
    fn showed(&self, port: u16) -> Option<bool> {
        let showed = SHOWED.lock().unwrap_or_else(PoisonError::into_inner);
        showed.get(&port).map(|f| *f == self.folder)
    }

    // Returns: Whether this page is the person's alone.
    fn is_kept(&self) -> io::Result<bool> {
        let kept = self.asked("is_kept", None, |said| said.is_truthy())?;
        Ok(kept.unwrap_or(false))
    }

    // Returns: The bridge this page is reached over: for a terminal of the person's own, or a page with a key, the one
    //   the run began with.
    fn way(&self) -> io::Result<Bridge> {
        let own = self.asked("bridge", None, |b| {
            Ok((!b.is_none()).then(|| Bridge::Python(Arc::new(b.clone().unbind()))))
        })?;
        own.flatten().map_or_else(|| self.connected(), Ok)
    }

    #[cfg(unix)]
    fn connected(&self) -> io::Result<Bridge> {
        let there = crate::entries::bridge::own::reach(&self.folder, None)?;
        Ok(Bridge::Own(Arc::new(there)))
    }

    #[cfg(not(unix))]
    fn connected(&self) -> io::Result<Bridge> {
        Python::attach(|py| {
            let there = self.words.call_method1(py, "reach", (&self.folder,));
            let there = there.map_err(|e| from_python(py, e))?;
            Ok(Bridge::Python(Arc::new(there)))
        })
    }

    // Serves one connection, each request on it by itself: its head is read; the one-time address sets the cookie and
    // sends the browser on; with the cookie, and from a page that may ask, it is handed to the jail; else it is refused.
    fn served(&self, browser: &Arc<TcpStream>) -> io::Result<()> {
        browser.set_read_timeout(Some(STALLED))?;
        browser.set_write_timeout(Some(STALLED))?;
        let mut joined = None;
        let done = self.requests(browser, &mut joined);
        if let Some(there) = &joined {
            there.end(browser);
        }
        done
    }

    fn requests(
        &self,
        browser: &Arc<TcpStream>,
        joined: &mut Option<Arc<Joined>>,
    ) -> io::Result<()> {
        let held = Vec::new();
        let mut asks = Asked { browser, held };
        loop {
            let head = match asks.head() {
                Err(e) if e.kind() == io::ErrorKind::InvalidData => {
                    let status = "431 Request Header Fields Too Large";
                    return refused(browser, status, "This request is too long.\n");
                }
                head => head?,
            };
            let Some(head) = head else { return Ok(()) };
            let line = wide(head.split(|b| *b == b'\r').next().unwrap_or_default());
            let Some(asked) = url::split(line.split(' ').nth(1).unwrap_or("/")) else {
                return refuse(browser);
            };
            let given = urls::pairs(&asked.query);
            if let Some(given) = urls::last(&given, &self.query) {
                if !same(given, &self.token) {
                    return refuse(browser);
                }
                return self.opened(browser, &asked);
            }
            if !same(&cookie(&head, &self.cookie), &self.token) {
                return refuse(browser);
            }
            if !self.may_ask(&head)? {
                let words = "Another page asked for this one.\n";
                return refused(browser, "403 Forbidden", words);
            }
            let Some(follows) = follows(&head) else {
                let words = "How long this request is cannot be told.\n";
                return refused(browser, "400 Bad Request", words);
            };
            let turns = values(&head, "upgrade").next().is_some();
            let head = cleaned(&head);
            // (A terminal's with the word that opens it.)
            let worded = |h: &Bound<'_, PyAny>| Ok(h.extract::<PyBackedBytes>()?.to_vec());
            let worded = self.asked("head_for", Some(&head), worded)?;
            let head = worded.unwrap_or(head);
            let turn = if turns { Turn::Asked } else { Turn::None };
            let there = match &*joined {
                Some(there) => {
                    there.turn_is(turn);
                    there.bridge.send(&head)?;
                    there.clone()
                }
                None => {
                    let bridge = self.way()?;
                    bridge.send(&[format!("{}\n", self.port).as_bytes(), &head].concat())?;
                    browser.set_read_timeout(None)?;
                    browser.set_write_timeout(None)?;
                    let there = Arc::new(Joined {
                        bridge,
                        turn: Mutex::new(turn),
                        said: Condvar::new(),
                    });
                    *joined = Some(there.clone());
                    let (from, to) = (there.clone(), browser.clone());
                    let answering = Builder::new().stack_size(STACK);
                    answering.spawn(move || from.answer(&to))?;
                    there
                }
            };
            if !asks.rest(&follows, &there.bridge)? {
                return Ok(());
            }
            if turns {
                // (What the browser says next is no request only once the server took the turn.)
                if asks.held.is_empty() && !asks.more()? {
                    return Ok(());
                }
                if there.taken() {
                    asks.pass(u64::MAX, &there.bridge)?;
                    return Ok(());
                }
            }
        }
    }
}

// Takes connections until the preview is to end, then gives its port up.
fn taking(listener: TcpListener, page: &Arc<Page>) {
    loop {
        let taken = listener.accept();
        if page.stage() != Stage::Serving {
            break;
        }
        match taken {
            Ok((browser, _)) => {
                let page = page.clone();
                let _ = Builder::new().stack_size(STACK).spawn(move || {
                    // (A connection that breaks ends there.)
                    let _ = page.served(&Arc::new(browser));
                    drop(page);
                });
            }
            Err(_) => thread::sleep(Duration::from_millis(50)),
        }
    }
    drop(listener);
    page.become_(Stage::Ended);
}

// Ends the preview when it is told to, or its run's bridge is gone.
fn watching(page: &Page) {
    loop {
        let stage = page.stop.lock().unwrap_or_else(PoisonError::into_inner);
        let waited = page
            .changed
            .wait_timeout_while(stage, LOOK, |s| *s == Stage::Serving);
        drop(waited);
        if !page.alive() {
            break;
        }
    }
    page.become_(Stage::Stopping);
    // (It waits for a connection: this one.)
    let own = SocketAddr::from((Ipv4Addr::LOCALHOST, page.port));
    while page.stage() != Stage::Ended {
        drop(TcpStream::connect_timeout(&own, LOOK));
        let stage = page.stop.lock().unwrap_or_else(PoisonError::into_inner);
        let waited = page
            .changed
            .wait_timeout_while(stage, LOOK, |s| *s != Stage::Ended);
        drop(waited);
    }
}

// One preview served on this computer's port, until it is closed or its run is gone.
#[pyclass(frozen)]
struct Served(Arc<Page>);

#[pymethods]
impl Served {
    // Serves ``port``: ``folder`` holds its bridge, ``query`` names the one-time part of its address, ``cookie`` and
    // ``token`` are its cookie's name and word; ``words`` is harness.entries.terminal_words, ``kept`` the file it keeps
    // for a page with a word or key of its own.
    // Errors: OSError when the port is taken.
    #[new]
    #[expect(
        clippy::too_many_arguments,
        reason = "each is one of the preview's own"
    )]
    fn new(
        py: Python<'_>,
        folder: PathBuf,
        port: u16,
        query: String,
        cookie: String,
        token: String,
        kept: PathBuf,
        words: Py<PyAny>,
    ) -> PyResult<Self> {
        let place = PathBuf::from(format!("127.0.0.1:{port}"));
        let listener = TcpListener::bind((Ipv4Addr::LOCALHOST, port));
        let listener = listener.map_err(|e| disk::refused_at(&e, &place))?;
        // (Port 0: a free one.)
        let port = listener.local_addr()?.port();
        let showed = SHOWED.lock_py_attached(py);
        let mut showed = showed.unwrap_or_else(PoisonError::into_inner);
        showed.insert(port, folder.clone());
        drop(showed);
        let page = Arc::new(Page {
            folder,
            port,
            query,
            cookie,
            token,
            kept,
            words,
            stop: Mutex::new(Stage::Serving),
            changed: Condvar::new(),
        });
        py.detach(|| {
            let (one, two) = (page.clone(), page.clone());
            Builder::new().spawn(move || taking(listener, &one))?;
            Builder::new().spawn(move || watching(&two))
        })?;
        Ok(Served(page))
    }

    // Whether it is served, its run's bridge still there.
    fn alive(&self) -> bool {
        self.0.alive()
    }

    // Gives its port up. The connections open in the browser go on as long as the bridge does.
    fn close(&self, py: Python<'_>) {
        self.0.become_(Stage::Stopping);
        py.detach(|| {
            let stage = self.0.stop.lock().unwrap_or_else(PoisonError::into_inner);
            let ended = |s: &mut Stage| *s != Stage::Ended;
            drop(self.0.changed.wait_timeout_while(stage, LOOK * 2, ended));
        });
    }
}

#[pymodule(name = "previews")]
pub mod part {
    #[pymodule_export]
    const MAX_HEAD: usize = super::LONGEST_HEAD;
    #[pymodule_export]
    use super::{Served, exposed, of_run, ports, showed_before, without_ours};
}

#[cfg(test)]
mod tests {
    use super::*;

    #[test]
    fn a_cookie_is_the_last_one_of_its_name() {
        let head = b"GET / HTTP/1.1\r\nHost: x\r\nCOOKIE: a=1; p=2;p=3 \r\ncookie:q=9\r\n\r\n";
        assert_eq!(cookie(head, "p"), "3");
        assert_eq!(cookie(head, "q"), "9");
        assert_eq!(cookie(head, "none"), "");
        assert_eq!(cookie(b"GET / HTTP/1.1\r\nx-cookie: p=1\r\n\r\n", "p"), "");
    }

    fn clean(head: &str) -> String {
        wide(&cleaned(head.as_bytes()))
    }

    #[test]
    fn no_server_is_given_a_cookie_that_opens_a_preview() {
        let had = "GET / HTTP/1.1\r\nCOOKIE:haskap_preview_1=a;own=1; b=2\r\ncookie : haskap_preview_2=b\r\nX: y\r\n\r\n";
        let left = "GET / HTTP/1.1\r\nCOOKIE: own=1; b=2\r\nX: y\r\n\r\n";
        assert_eq!(clean(had), left);
        // (A field that goes on in the next line.)
        let folded = "GET / HTTP/1.1\r\nCookie: own=1;\r\n\thaskap_preview_1=a\r\nX: y\r\n\r\n";
        let one = unfolded(folded.into());
        assert_eq!(cookie(&one, "haskap_preview_1"), "a");
        let left = "GET / HTTP/1.1\r\nCookie: own=1\r\nX: y\r\n\r\n";
        assert_eq!(clean(&wide(&one)), left);
        // (A name that only holds it is the page's own.)
        let own = "GET / HTTP/1.1\r\nCookie: my_haskap_preview_1=a\r\nX-Cookie: haskap_preview_1=a\r\n\r\n";
        assert_eq!(clean(own), own);
    }

    #[test]
    fn what_follows_a_head_is_said_or_refused() {
        let of = |fields: &str| follows(format!("POST / HTTP/1.1\r\n{fields}\r\n").as_bytes());
        assert_eq!(of(""), Some(Follows::Bytes(0)));
        assert_eq!(of("content-LENGTH: 12\r\n"), Some(Follows::Bytes(12)));
        assert_eq!(of("Transfer-Encoding: Chunked\r\n"), Some(Follows::Pieces));
        assert_eq!(of("Transfer-Encoding: gzip, chunked\r\n"), None);
        for odd in [
            "Content-Length: 12\r\nContent-Length: 13\r\n",
            "Content-Length: +12\r\n",
            "Content-Length:\r\n",
            "Content-Length: 99999999999999999999\r\n",
            "Transfer-Encoding: gzip\r\n",
            "Content-Length: 3\r\nTransfer-Encoding: chunked\r\n",
            "A: b\n\nGET /two HTTP/1.1\r\n",
            "A: b\n\r\nGET /two HTTP/1.1\r\n",
        ] {
            assert_eq!(of(odd), None, "{odd}");
        }
    }

    #[test]
    fn only_a_101_takes_the_turn() {
        assert_eq!(takes_turn(b"HTTP/1.1 101 Switching Protocols\r\n"), None);
        assert_eq!(
            takes_turn(b"HTTP/1.1 101 Switching Protocols\r\n\r\nx"),
            Some(true)
        );
        assert_eq!(
            takes_turn(b"HTTP/1.1 103 Hints\r\n\r\nHTTP/1.1 101 x\r\n\r\n"),
            Some(true)
        );
        assert_eq!(
            takes_turn(b"HTTP/1.1 200 OK\r\nX: 101\r\n\r\nHTTP/1.1 101 x\r\n\r\n"),
            Some(false)
        );
        assert_eq!(takes_turn(b"HTTP/1.1 100 Go on\r\n\r\n"), None);
        assert_eq!(takes_turn(b"odd\r\n\r\n"), Some(false));
    }

    #[test]
    fn only_the_same_word_is_the_same() {
        assert!(same("abc", "abc"));
        assert!(!same("abd", "abc") && !same("ab", "abc") && !same("", "abc"));
    }
}
