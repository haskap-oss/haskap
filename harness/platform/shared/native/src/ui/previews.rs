// harness/platform/shared/native/src/ui/previews.rs
// Purpose: The live preview of an entry's page in the person's browser: which ports a run's bridge lists now, and the
//   one the person opened, served on the same port of this computer. A connection is joined to the bridge only for a
//   browser that opened Haskap's one-time address (it holds this preview's cookie); anything else is refused.
// Used by: harness/ui/previews.py, through harness/platform/shared/native/src/lib.rs.

use std::io::{self, Read, Write};
use std::net::{Ipv4Addr, Shutdown, SocketAddr, TcpListener, TcpStream};
use std::path::{Path, PathBuf};
use std::sync::{Arc, Condvar, LazyLock, Mutex, PoisonError};
use std::thread::{self, Builder};
use std::time::{Duration, SystemTime};

use pyo3::prelude::*;
use pyo3::pybacked::PyBackedBytes;
use pyo3::types::{PyBytes, PyDict};
use regex::bytes::Regex;

use crate::entries::bridge::SOCKET;
use crate::val::Val;
use crate::{disk, files, py, url, urls};

// The longest list of ports that is read.
const LONGEST_LIST: u64 = 1 << 20;
const LONGEST_HEAD: usize = 64 * 1024;
// How often a preview looks whether its run's bridge is still there.
const LOOK: Duration = Duration::from_secs(1);
// How long a browser may stall while its request's head is read and Haskap's own answers are sent.
const STALLED: Duration = Duration::from_secs(30);
// The stack of a connection's thread: some call Python.
const STACK: usize = 4 << 20;

static COOKIES: LazyLock<Regex> =
    LazyLock::new(|| Regex::new(r"(?im-u)^cookie:\s*(.+)$").expect("a pattern of this file"));

// ---------------------------------------------------------------- what a run lists

// Returns: The seconds since 1970 now.
fn now() -> f64 {
    let since = SystemTime::now().duration_since(SystemTime::UNIX_EPOCH);
    since.map_or(0.0, |d| d.as_secs_f64())
}

// Returns: The JSON object in the file at ``path`` when it was said within ``fresh`` seconds of ``now``, else None.
fn fresh(path: &Path, now: f64, fresh: f64) -> Option<Val> {
    // (The jail can write there: no link is followed, nothing waited for, and no more read than a list takes.)
    let mut data = Vec::new();
    let file = files::open(path)
        .ok()
        .filter(|f| f.metadata().is_ok_and(|m| m.is_file()))?;
    file.take(LONGEST_LIST).read_to_end(&mut data).ok()?;
    let doc = crate::val::loaded_bytes(&data).ok()??;
    let at = doc.get("at").and_then(Val::number).unwrap_or(0.0);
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

// Returns: The ports listed in ``folder``'s ports.json.
fn listed(folder: &Path, now: f64, within: f64) -> Vec<u16> {
    let doc = fresh(&folder.join("ports.json"), now, within);
    if doc.is_none() || !bridged(folder) {
        return Vec::new();
    }
    let ports = doc.as_ref().and_then(|d| d.get("ports"));
    let ports = ports.and_then(Val::list).unwrap_or_default();
    ports.iter().filter_map(|p| port_of(p, 1024)).collect()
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

// Returns: What each step of the run in ``folder`` exposes to this computer now, said in the file ``said`` of its
//   preview folder (``name``) within ``fresh`` seconds: only an address of this computer itself.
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
            Some((step, self::fresh(&there.join(said), now, fresh)?))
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
#[derive(Clone)]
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

fn refuse(browser: &TcpStream) -> io::Result<()> {
    let plain = [("Content-Type", "text/plain")];
    let words = "Open this preview from its run in Haskap.\n";
    reply(browser, "403 Forbidden", &plain, words)
}

// Returns: The head of a request as it came, with what followed it in the same pieces; None when the browser ended.
fn head_of(browser: &TcpStream) -> io::Result<Option<Vec<u8>>> {
    let (mut head, mut piece) = (Vec::new(), [0; 4096]);
    let mut from = browser;
    while memchr::memmem::find(&head, b"\r\n\r\n").is_none() && head.len() < LONGEST_HEAD {
        match from.read(&mut piece) {
            Ok(0) => return Ok(None),
            Ok(n) => head.extend_from_slice(&piece[..n]),
            Err(e) if e.kind() == io::ErrorKind::Interrupted => {}
            Err(e) => return Err(e),
        }
    }
    Ok(Some(head))
}

// Returns: ``bytes`` as text, a character for each (latin-1).
fn wide(bytes: &[u8]) -> String {
    bytes.iter().copied().map(char::from).collect()
}

// Returns: The value of the cookie ``name`` in a request's head, the last one given; "" for none.
fn cookie(head: &[u8], name: &str) -> String {
    let end = memchr::memmem::find(head, b"\r\n\r\n").unwrap_or(head.len());
    let mut out = String::new();
    for found in COOKIES.captures_iter(&head[..end]) {
        let all = wide(&found[1]);
        for one in all.split(';') {
            let one = one.trim_matches(py::is_space);
            let (key, value) = one.split_once('=').unwrap_or((one, ""));
            if key == name {
                out = value.into();
            }
        }
    }
    out
}

// Copies ``read``'s bytes to ``send`` until either ends, then ends both.
fn piped(
    mut read: impl FnMut(&mut [u8]) -> io::Result<usize>,
    mut send: impl FnMut(&[u8]) -> io::Result<()>,
    browser: &TcpStream,
    bridge: &Bridge,
) {
    let mut piece = vec![0; 64 * 1024];
    while let Ok(n @ 1..) = read(&mut piece) {
        if send(&piece[..n]).is_err() {
            break;
        }
    }
    let _ = browser.shutdown(Shutdown::Both);
    bridge.end();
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

    // Returns: The bridge this page is reached over, and the head it is given.
    fn way(&self, head: Vec<u8>) -> io::Result<(Bridge, Vec<u8>)> {
        // (A terminal of the person's own, or a page with a key: over the run's own bridge, a terminal's with the word
        // that opens it.)
        if self.kept.exists() {
            let own = Python::attach(|py| {
                let at = (&self.folder, self.port);
                let bridge = self.words.call_method1(py, "bridge", at)?;
                let at = (&self.folder, self.port, PyBytes::new(py, &head));
                let head = self.words.call_method1(py, "head_for", at)?;
                let head = head.extract::<PyBackedBytes>(py)?.to_vec();
                let bridge = (!bridge.is_none(py)).then(|| Bridge::Python(Arc::new(bridge)));
                Ok((bridge, head))
            });
            let (bridge, head) = own.map_err(|e| Python::attach(|py| from_python(py, e)))?;
            return Ok((bridge.map_or_else(|| self.connected(), Ok)?, head));
        }
        Ok((self.connected()?, head))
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

    // Serves one connection: its request's head is read; the one-time address sets the cookie and sends the browser on;
    // with the cookie it is joined to the jail; else it is refused.
    fn served(&self, browser: TcpStream) -> io::Result<()> {
        browser.set_read_timeout(Some(STALLED))?;
        browser.set_write_timeout(Some(STALLED))?;
        let Some(head) = head_of(&browser)? else {
            return Ok(());
        };
        let end = memchr::memmem::find(&head, b"\r\n").unwrap_or(head.len());
        let line = wide(&head[..end]);
        let Some(asked) = url::split(line.split(' ').nth(1).unwrap_or("/")) else {
            return refuse(&browser);
        };
        let given = urls::pairs(&asked.query);
        if let Some(given) = urls::last(&given, &self.query) {
            if !same(given, &self.token) {
                return refuse(&browser);
            }
            return self.opened(&browser, &asked);
        }
        if !same(&cookie(&head, &self.cookie), &self.token) {
            return refuse(&browser);
        }
        let (bridge, head) = self.way(head)?;
        bridge.send(&[format!("{}\n", self.port).as_bytes(), &head].concat())?;
        browser.set_read_timeout(None)?;
        browser.set_write_timeout(None)?;
        let browser = Arc::new(browser);
        let (from, to) = (browser.clone(), bridge.clone());
        let up = Builder::new().spawn(move || {
            piped(
                |piece| (&*from).read(piece),
                |data| to.send(data),
                &from,
                &to,
            );
        });
        if up.is_ok() {
            let there = |data: &[u8]| (&*browser).write_all(data);
            piped(|piece| bridge.recv(piece), there, &browser, &bridge);
        }
        Ok(())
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
                    let _ = page.served(browser);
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
    use super::{Served, exposed, of_run, ports};
}

#[cfg(test)]
mod tests {
    use super::*;

    #[test]
    fn a_cookie_is_the_last_one_of_its_name() {
        let head =
            b"GET / HTTP/1.1\r\nHost: x\r\nCOOKIE: a=1; p=2;p=3 \r\ncookie:q=9\r\n\r\ncookie: p=7";
        assert_eq!(cookie(head, "p"), "3");
        assert_eq!(cookie(head, "q"), "9");
        assert_eq!(cookie(head, "none"), "");
        assert_eq!(cookie(b"GET / HTTP/1.1\r\nx-cookie: p=1\r\n\r\n", "p"), "");
    }

    #[test]
    fn only_the_same_word_is_the_same() {
        assert!(same("abc", "abc"));
        assert!(!same("abd", "abc") && !same("ab", "abc") && !same("", "abc"));
    }
}
