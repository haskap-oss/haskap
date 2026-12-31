// harness/platform/shared/native/src/runtime/browser_relay.rs
// Purpose: What passes between an entry and the browser Haskap runs for it: each message of either side read, held to
//   the relay's rules and told apart (whose it is, what it counts as, what a person is asked), with the state that
//   takes: the browser's pages and frames, who opened which session, what was counted and what waits for a person.
//   The programs, sockets and files stay with the Python module, which does what a message comes to (Act).
// Used by: harness/runtime/browser_relay.py, through harness/platform/shared/native/src/lib.rs.
//
// A message is read one level at a time and what the relay does not look at is passed on as it was written. Of a name
// an entry's command has twice, only the last is read and only that one is sent, so that the browser cannot read
// another value than the one that was checked.

use std::borrow::Cow;
use std::collections::{HashMap, HashSet};
use std::fmt;
use std::sync::{LazyLock, Mutex, MutexGuard};
use std::time::{Duration, Instant};

use indexmap::IndexMap;
use pyo3::exceptions::{PyRuntimeError, PyTypeError, PyValueError};
use pyo3::prelude::*;
use pyo3::types::{PyBytes, PyDict, PyList, PyString};
use regex::Regex;
use serde::de::{Deserialize, Deserializer, MapAccess, Visitor};
use serde_json::value::RawValue;

use crate::py::{self, is_space, loads, str_of};
use crate::runtime::proxy::unquoted;
use crate::url;

// The relay's own world in every page, and what the guard in it calls (browser_guard.js).
const WORLD: &str = "haskap-guard";
const BINDING: &str = "__haskapGuard";
// The most fields a request body is read for; a body naming more is held as sensitive.
const FIELD_LIMIT: usize = 1000;
// The most of a request's body, and the most of its pieces, that are read.
const MAX_BODY: usize = 1_000_000;
const MAX_ENTRIES: usize = 64;

// The entry's commands refused whole, with why.
const REFUSED: &[(&str, &str)] = &[
    (
        "Target.exposeDevToolsProtocol",
        "the protocol is not exposed to pages",
    ),
    (
        "Target.setRemoteLocations",
        "the browser connects to no other debugging location",
    ),
    ("Tethering.bind", "the browser opens no port"),
    (
        "Browser.close",
        "Haskap closes this browser when the run ends",
    ),
    (
        "Browser.crash",
        "Haskap closes this browser when the run ends",
    ),
    (
        "Browser.crashGpuProcess",
        "Haskap closes this browser when the run ends",
    ),
    (
        "Browser.executeBrowserCommand",
        "the browser's own commands are not run",
    ),
    (
        "Security.setIgnoreCertificateErrors",
        "certificate errors are never ignored",
    ),
];
const OUTSIDE: &str = "a page is given files only from the run's own upload folders";
const OWN_CONTEXT: &str = "that context is Haskap's own";

// ---- a message, read one level at a time

fn unreadable(what: &str) -> PyErr {
    PyValueError::new_err(format!("{what} cannot be read"))
}

// An object's names (as written, and as read) with their values as written: of a name given twice the last value, in
// the place of the first, as Python reads one.
#[derive(Default)]
struct Object<'a>(IndexMap<Cow<'a, str>, (&'a str, &'a str)>);

impl<'de> Deserialize<'de> for Object<'de> {
    fn deserialize<D: Deserializer<'de>>(from: D) -> Result<Self, D::Error> {
        struct Read;
        impl<'de> Visitor<'de> for Read {
            type Value = Object<'de>;

            fn expecting(&self, f: &mut fmt::Formatter<'_>) -> fmt::Result {
                f.write_str("an object")
            }

            fn visit_map<A: MapAccess<'de>>(self, mut map: A) -> Result<Self::Value, A::Error> {
                let mut out = IndexMap::new();
                while let Some((key, value)) = map.next_entry::<&RawValue, &RawValue>()? {
                    out.insert(word(key.get()), (key.get(), value.get()));
                }
                Ok(Object(out))
            }
        }
        from.deserialize_map(Read)
    }
}

impl<'a> Object<'a> {
    // Returns: The object ``raw`` holds, or None when it holds none that can be read.
    fn of(raw: &'a str) -> Option<Self> {
        serde_json::from_str(raw).ok()
    }

    // Returns: The object under ``name``, an empty one when there is nothing. Errors: ValueError for anything else.
    fn within(&self, name: &str) -> PyResult<Object<'a>> {
        match self.get(name) {
            Some(raw) if truthy(raw) => Object::of(raw).ok_or_else(|| unreadable(name)),
            _ => Ok(Object::default()),
        }
    }

    fn get(&self, name: &str) -> Option<&'a str> {
        self.0.get(name).map(|(_, value)| *value)
    }

    fn has(&self, name: &str) -> bool {
        self.get(name).is_some_and(truthy)
    }

    // Returns: ``str(x or "")`` of what is under ``name``.
    fn text(&self, name: &str) -> String {
        self.get(name).map(said).unwrap_or_default()
    }

    // Returns: ``int(x or 0)`` of what is under ``name``. Errors: ValueError for what is no number.
    fn whole(&self, name: &str) -> PyResult<i64> {
        self.get(name)
            .map_or(Some(0), whole)
            .ok_or_else(|| unreadable(name))
    }

    // Returns: The object written again without the names in ``drop``, with the values of ``more``: in their place, or
    //   after the others.
    fn written(&self, drop: &[&str], more: &[(&str, &str)]) -> String {
        let mut out = String::from("{");
        for (known, (name, value)) in self.0.iter().filter(|(n, _)| !drop.contains(&&***n)) {
            let new = more.iter().find(|(name, _)| name == known);
            field(&mut out, name, new.map_or(value, |(_, value)| value));
        }
        for (name, value) in more {
            if drop.contains(name) || !self.0.contains_key(*name) {
                field(&mut out, &json(name), value);
            }
        }
        out.push('}');
        out
    }
}

fn field(out: &mut String, name: &str, value: &str) {
    if out.len() > 1 {
        out.push(',');
    }
    out.push_str(name);
    out.push(':');
    out.push_str(value);
}

fn json(text: &str) -> String {
    serde_json::Value::from(text).to_string()
}

// Returns: The text the JSON string ``raw`` holds. (Half of an emoji in it, which Rust's text cannot hold, as Python's
//   text read by crate::py::str_of.)
fn word(raw: &str) -> Cow<'_, str> {
    if let Some(plain) = raw.strip_prefix('"').and_then(|r| r.strip_suffix('"'))
        && !plain.contains('\\')
    {
        return plain.into();
    }
    serde_json::from_str::<String>(raw)
        .ok()
        .or_else(|| Python::attach(|py| str_of(&loads(PyString::new(py, raw).as_any()).ok()?).ok()))
        .unwrap_or_default()
        .into()
}

// Returns: Whether Python takes the JSON value ``raw`` for true.
fn truthy(raw: &str) -> bool {
    match raw.as_bytes().first() {
        None | Some(b'n' | b'f') => false,
        Some(b't') => true,
        Some(b'"') => raw != "\"\"",
        Some(b'[' | b'{') => !raw[1..raw.len() - 1].trim().is_empty(),
        _ => raw.parse::<f64>() != Ok(0.0),
    }
}

fn said(raw: &str) -> String {
    match raw.as_bytes().first() {
        _ if !truthy(raw) => String::new(),
        Some(b'"') => word(raw).into(),
        Some(b't') => "True".into(),
        _ => raw.into(),
    }
}

fn whole(raw: &str) -> Option<i64> {
    if !truthy(raw) {
        return Some(0);
    }
    if raw == "true" {
        return Some(1);
    }
    if raw.starts_with('"') {
        return word(raw).trim().parse().ok();
    }
    raw.parse().ok().or_else(|| {
        let n: f64 = raw.parse().ok()?;
        (n.abs() < 9e18).then_some(n as i64)
    })
}

fn cut(text: &str, n: usize) -> String {
    py::cut(text, n).into()
}

// ---- what a request would do

// (Python's own reading of letters whatever their case takes the Turkish ones for an i; Rust's does not.)
static PASSWORD_FIELD: LazyLock<Regex> =
    LazyLock::new(|| pattern(r"(?i)(^|[^a-z])(pass(word)?|passwd|pwd|passcode|pin)([^a-z]|$)"));
static CARD_FIELD: LazyLock<Regex> = LazyLock::new(|| {
    pattern(
        r"(?i)(card.?num|cc.?num|cc-?number|cardnumber|^cvc\n?$|^cvv2?\n?$|^csc\n?$|security.?code|card.?code|cc-?csc|cc-?exp)",
    )
});
static PURCHASE_PATH: LazyLock<Regex> = LazyLock::new(|| {
    pattern(
        r"(?i)/(checkout|check-out|purchase|place[-_]?order|orders?|payments?|pay|buy|donate|cart/submit)(/|\n?$|\?|\.)",
    )
});
static PART_NAME: LazyLock<Regex> = LazyLock::new(|| {
    pattern(r#"(?im)^content-d[iıİ]spos[iıİ]t[iıİ]on:.*?;[\s\x1c-\x1f]*name="([^"]*)""#)
});

fn pattern(text: &str) -> Regex {
    Regex::new(text).expect("a pattern of this file")
}

fn names_one(of: &Regex, name: &str) -> bool {
    of.is_match(&name.replace(['ı', 'İ'], "i"))
}

type Fields = Vec<(String, bool)>;

// Returns: The names in a multipart body with ``boundary`` and whether each has a value; None when it cannot be read.
fn parts(body: &str, boundary: &str) -> Option<Fields> {
    let mark = format!("--{boundary}");
    let mut all = body.split(&mark);
    all.next();
    let mut out = Vec::new();
    let mut any = false;
    for part in all {
        any = true;
        if part.starts_with("--") {
            break;
        }
        let (head, value) = part
            .trim_start_matches(['\r', '\n'])
            .split_once("\r\n\r\n")
            .or_else(|| part.trim_start_matches('\n').split_once("\n\n"))?;
        let name = PART_NAME.captures(head)?[1].to_owned();
        out.push((name, !value.trim_end_matches(['\r', '\n']).is_empty()));
        if out.len() > FIELD_LIMIT {
            return None;
        }
    }
    (any || body.trim_matches(is_space).is_empty()).then_some(out)
}

// Adds to ``out`` the names in the JSON ``doc``, however deep, and whether each has a value.
// Returns: False when it names too many to read.
fn names_in(doc: &Bound<'_, PyAny>, out: &mut Fields) -> PyResult<bool> {
    let empty = |v: &Bound<'_, PyAny>| -> PyResult<bool> {
        let holds = v.is_instance_of::<PyString>()
            || v.is_instance_of::<PyList>()
            || v.is_instance_of::<PyDict>();
        Ok(v.is_none() || holds && !v.is_truthy()?)
    };
    let mut todo = vec![doc.clone()];
    while let Some(d) = todo.pop() {
        if let Ok(d) = d.cast::<PyDict>() {
            for (k, v) in d.iter() {
                out.push((str_of(&k)?, !empty(&v)?));
                todo.push(v);
            }
        } else if let Ok(d) = d.cast::<PyList>() {
            todo.extend(d.iter());
        }
        if out.len() + todo.len() > FIELD_LIMIT {
            return Ok(false);
        }
    }
    Ok(true)
}

// Returns: The field names ``body`` names, read as its ``content_type`` says (multipart/form-data with its boundary,
//   application/json, else form-encoded, and JSON too when the body is a JSON object or list), with whether each has
//   a value; None for a body that cannot be read so, or that names more than FIELD_LIMIT fields.
// Errors: Python's own, for JSON nested too deep to read.
fn fields(py: Python<'_>, body: &str, content_type: &str) -> PyResult<Option<Fields>> {
    // (Python's own reading of a content type, as it always was.)
    let msg = py.import("email.message")?.getattr("Message")?.call0()?;
    let plain = "application/x-www-form-urlencoded";
    let given = if content_type.is_empty() {
        plain
    } else {
        content_type
    };
    msg.set_item("content-type", given)?;
    let kind: String = msg.call_method0("get_content_type")?.extract()?;
    if kind == "multipart/form-data" {
        let boundary = msg.call_method1("get_param", ("boundary",))?;
        return Ok(match boundary.cast::<PyString>() {
            Ok(b) if !b.is_empty()? => parts(body, &str_of(&boundary)?),
            _ => None,
        });
    }
    let mut out = Vec::new();
    let text = body.trim_matches(is_space);
    let is_json = kind == "application/json";
    if is_json || text.starts_with(['{', '[']) {
        if !text.is_empty() {
            match loads(PyString::new(py, text).as_any()) {
                Ok(doc) if !names_in(&doc, &mut out)? => return Ok(None),
                Ok(_) => {}
                Err(e) if !e.is_instance_of::<PyValueError>(py) => return Err(e),
                Err(_) if is_json => return Ok(None),
                Err(_) => {}
            }
        }
        if is_json {
            return Ok(Some(out));
        }
    }
    if body.is_empty() {
        return Ok(Some(out));
    }
    if body.matches('&').count() >= FIELD_LIMIT {
        return Ok(None);
    }
    for pair in body.split('&').filter(|pair| !pair.is_empty()) {
        let (name, value) = pair.split_once('=').unwrap_or((pair, ""));
        let name = unquoted(&name.replace('+', " "));
        out.push((String::from_utf8_lossy(&name).into(), !value.is_empty()));
    }
    Ok(Some(out))
}

// Returns: "login", "payment", "purchase" or "" for a request the browser is about to send: one that is not a GET, HEAD
//   or OPTIONS whose body (read as its ``content_type`` says) names a password field with a value (login) or a card
//   field (payment), or that goes to a checkout, order, payment or purchase address (purchase). A body that cannot be
//   read, or names too many fields to read, counts as a login.
fn sensitive(
    py: Python<'_>,
    method: &str,
    url: &str,
    body: &str,
    content_type: &str,
) -> PyResult<&'static str> {
    let method = if method.is_empty() { "GET" } else { method };
    if ["GET", "HEAD", "OPTIONS"].contains(&&*method.to_uppercase()) {
        return Ok("");
    }
    let Some(names) = fields(py, body, content_type)? else {
        return Ok("login");
    };
    let filled = |of: &Regex| names.iter().any(|(n, filled)| *filled && names_one(of, n));
    Ok(if filled(&CARD_FIELD) {
        "payment"
    } else if filled(&PASSWORD_FIELD) {
        "login"
    } else if url::split(url).is_some_and(|u| PURCHASE_PATH.is_match(&u.path)) {
        "purchase"
    } else {
        ""
    })
}

#[pyfunction]
fn sensitive_request(
    py: Python<'_>,
    method: Option<&Bound<'_, PyString>>,
    url: &Bound<'_, PyString>,
    body: Option<&Bound<'_, PyString>>,
    content_type: Option<&Bound<'_, PyString>>,
) -> PyResult<&'static str> {
    let read =
        |x: Option<&Bound<'_, PyString>>| x.map_or(Ok(String::new()), |x| str_of(x.as_any()));
    let (method, url) = (read(method)?, str_of(url.as_any())?);
    sensitive(py, &method, &url, &read(body)?, &read(content_type)?)
}

// Returns: A paused request's Content-Type header ("" for none).
fn content_type(request: &Object<'_>) -> String {
    let headers = request.get("headers").and_then(Object::of);
    let found = headers.as_ref().and_then(|h| {
        h.0.iter()
            .find(|(name, _)| name.to_lowercase() == "content-type")
    });
    // (A header's value is text; anything else is told as it is written.)
    found.map_or(String::new(), |(_, (_, value))| match *value {
        raw if raw.starts_with('"') => word(raw).into(),
        raw => raw.into(),
    })
}

#[pyfunction]
fn content_type_of(request: &str) -> String {
    Object::of(request).map_or(String::new(), |r| content_type(&r))
}

// Returns: The text of a paused request's body, from its postDataEntries or postData ("" for none).
fn body_of(py: Python<'_>, request: &Object<'_>) -> PyResult<String> {
    let entries = request
        .get("postDataEntries")
        .filter(|x| x.starts_with('['));
    let entries: Vec<&RawValue> = entries
        .and_then(|x| serde_json::from_str(x).ok())
        .unwrap_or_default();
    if entries.is_empty() {
        return Ok(cut(&request.text("postData"), MAX_BODY));
    }
    let decode = py.import("binascii")?.getattr("a2b_base64")?;
    let mut out = String::new();
    for entry in entries.iter().take(MAX_ENTRIES) {
        let entry = Object::of(entry.get());
        let Some(raw) = entry.and_then(|e| e.get("bytes").filter(|b| b.starts_with('"'))) else {
            continue;
        };
        if let Ok(bytes) = decode.call1((word(raw),)) {
            out.push_str(&String::from_utf8_lossy(bytes.extract()?));
        }
    }
    Ok(cut(&out, MAX_BODY))
}

// Returns: ``url``'s origin (scheme, host and port), or "" for one that cannot be read.
fn origin(url: &str) -> String {
    let Some(u) = url::split(url) else {
        return String::new();
    };
    let (Ok(port), host) = (u.port(), u.host()) else {
        return String::new();
    };
    if u.scheme.is_empty() || host.is_empty() {
        return String::new();
    }
    let usual = match &*u.scheme {
        "http" => 80,
        "https" => 443,
        _ => 0,
    };
    let port = port.filter(|p| *p != 0).unwrap_or(usual);
    format!("{}://{}:{port}", u.scheme, host.to_lowercase())
}

// ---- what a message comes to

enum Cell {
    Text(String),
    Number(i64),
    Yes(bool),
}

impl From<&str> for Cell {
    fn from(text: &str) -> Self {
        Cell::Text(text.into())
    }
}
impl From<String> for Cell {
    fn from(text: String) -> Self {
        Cell::Text(text)
    }
}
impl From<i64> for Cell {
    fn from(n: i64) -> Self {
        Cell::Number(n)
    }
}

type Row = Vec<(&'static str, Cell)>;

macro_rules! row {
    ($($key:literal: $value:expr),* $(,)?) => { vec![$(($key, Cell::from($value))),*] };
}

fn dict<'py>(py: Python<'py>, row: &Row) -> PyResult<Bound<'py, PyDict>> {
    let out = PyDict::new(py);
    for (key, value) in row {
        match value {
            Cell::Text(text) => out.set_item(key, text)?,
            Cell::Number(n) => out.set_item(key, n)?,
            Cell::Yes(yes) => out.set_item(key, yes)?,
        }
    }
    Ok(out)
}

// One thing the Python module is to do.
enum Act {
    // Send the relay's own command to the browser, in the relay's session ("" for the browser's own).
    Command(&'static str, Row, String),
    // Let a paused answer go on (as a request where the browser takes it for one).
    Answered(String),
    // Send an entry's command (number, message) to the browser.
    Forward(u64, Vec<u8>),
    // Send a message to an entry's connection.
    Send(u64, String),
    // Give the browser's answer to the relay's own command to whoever waits for it.
    Told(u64, String),
    // Add a row to the run's record.
    Record(Row),
    // The same for a finished download, once its file is read.
    Downloaded(String, Row),
    // Remove what was downloaded of a refused download.
    Remove(String),
    // Picture the page of a session while an approval waits.
    Picture(String, String),
    // Tell the run.
    Event(Row),
    // The run's page limit is reached: why, and the limit.
    Limit(String, i64),
}

impl Act {
    fn give<'py>(&self, py: Python<'py>) -> PyResult<Bound<'py, PyAny>> {
        Ok(match self {
            Act::Command(method, params, session) => {
                { ("command", *method, dict(py, params)?, session).into_pyobject(py)? }.into_any()
            }
            Act::Answered(id) => ("answered", id).into_pyobject(py)?.into_any(),
            Act::Forward(n, data) => ("forward", n, PyBytes::new(py, data))
                .into_pyobject(py)?
                .into_any(),
            Act::Send(to, text) => ("send", to, text).into_pyobject(py)?.into_any(),
            Act::Told(n, text) => ("told", n, text).into_pyobject(py)?.into_any(),
            Act::Record(row) => ("record", dict(py, row)?).into_pyobject(py)?.into_any(),
            Act::Downloaded(guid, row) => ("downloaded", guid, dict(py, row)?)
                .into_pyobject(py)?
                .into_any(),
            Act::Remove(guid) => ("remove", guid).into_pyobject(py)?.into_any(),
            Act::Picture(id, session) => ("picture", id, session).into_pyobject(py)?.into_any(),
            Act::Event(row) => ("event", dict(py, row)?).into_pyobject(py)?.into_any(),
            Act::Limit(why, n) => ("limit", why, n).into_pyobject(py)?.into_any(),
        })
    }
}

fn given<'py>(py: Python<'py>, acts: &[Act]) -> PyResult<Bound<'py, PyList>> {
    let acts: Vec<_> = acts.iter().map(|a| a.give(py)).collect::<PyResult<_>>()?;
    PyList::new(py, acts)
}

// ---- the relay

// A page, frame or worker: its id and what kind it is.
#[derive(Clone, Default)]
struct Target {
    id: String,
    kind: String,
}

impl Target {
    fn of(info: &Object<'_>) -> Self {
        Target {
            id: info.text("targetId"),
            kind: info.text("type"),
        }
    }
}

// Who waits for the browser's answer to a command.
enum Waiting {
    // The relay, in Python; or nobody.
    Own(bool),
    // An entry's connection: its own number for the command (as it wrote it), the session it named, and, for a
    // command that opens a session, the target that is to be of.
    Entry {
        client: u64,
        id: String,
        session: String,
        opens: Option<String>,
    },
}

// One entry connection: its session on the browser target, and those it opened since, each with its target.
struct Client {
    root: String,
    sessions: HashMap<String, String>,
}

// What waits for the person: what they are asked about, and what it holds.
struct Held {
    action: String,
    url: String,
    origin: String,
    what: What,
}

enum What {
    Request(String),
    Page {
        session: String,
        context: i64,
        guard: i64,
    },
}

struct Download {
    url: String,
    name: String,
    ended: bool,
}

#[derive(Default)]
struct State {
    // What came from the browser and was not taken yet, how much of it was, and how far a message's end was sought.
    buffer: Vec<u8>,
    at: usize,
    sought: usize,
    last: u64,
    waiting: HashMap<u64, Waiting>,
    // The relay's own sessions, and every target.
    own: IndexMap<String, Target>,
    targets: HashMap<String, Target>,
    // The contexts of the relay's own world: (target, context), and their unique ids.
    guards: HashSet<(String, i64)>,
    guard_ids: HashSet<String>,
    visits: i64,
    // The network ids of the pages counted, the frames recorded and the answers recorded.
    counted: HashSet<String>,
    framed: HashSet<String>,
    answered: HashSet<String>,
    downloads: HashMap<String, Download>,
    approvals: IndexMap<String, Held>,
    // Until when an action's own requests to an origin pass.
    passes: HashMap<(String, String), Instant>,
    clients: IndexMap<u64, Client>,
    joined: u64,
}

// What the relay knows of one browser and the entry it is run for (harness/runtime/browser_relay.py, BrowserService).
#[pyclass(frozen)]
struct Relay {
    // The guard every page and frame is given, the folder downloads go to (as JSON), and the limits.
    guard: String,
    downloads: String,
    max_pages: i64,
    max_download: i64,
    approved_for: Duration,
    state: Mutex<State>,
}

impl Relay {
    fn state(&self) -> PyResult<MutexGuard<'_, State>> {
        self.state
            .lock()
            .map_err(|_| PyRuntimeError::new_err("the relay's state is lost"))
    }

    // Returns: What the browser's message ``raw`` comes to; nothing for one that cannot be read. ``host`` is the
    //   Python service, asked whether a page may be opened (its url_refusal).
    fn message(&self, py: Python<'_>, raw: &str, host: &Bound<'_, PyAny>) -> PyResult<Vec<Act>> {
        let Some(msg) = py.detach(|| Object::of(raw)) else {
            return Ok(Vec::new());
        };
        if let Some(id) = msg.get("id") {
            return self.answer_of(raw, id, &msg);
        }
        let sid = msg.text("sessionId");
        if sid.is_empty() || self.state()?.own.contains_key(&sid) {
            return self.own_event(py, &sid, &msg.text("method"), &msg.within("params")?, host);
        }
        let mut state = self.state()?;
        let found = state
            .clients
            .iter_mut()
            .find(|(_, c)| c.root == sid || c.sessions.contains_key(&sid));
        let Some((key, client)) = found else {
            return Ok(Vec::new());
        };
        match &*msg.text("method") {
            // (The sessions its auto-attach opens are its own.)
            "Target.attachedToTarget" => {
                let p = msg.within("params")?;
                if p.has("sessionId") {
                    let target = p.within("targetInfo")?.text("targetId");
                    client.sessions.insert(p.text("sessionId"), target);
                }
            }
            "Target.detachedFromTarget" => {
                let session = msg.within("params")?.text("sessionId");
                client.sessions.remove(&session);
            }
            _ => {}
        }
        // (Its session on the browser target is left out.)
        let text = if sid == client.root {
            msg.written(&["sessionId"], &[])
        } else {
            raw.into()
        };
        Ok(vec![Act::Send(*key, text)])
    }

    // The browser's answer to a command: the relay's own, or an entry's, given back under the entry's own number (and
    // the session it was sent on, unless that was its session on the browser target).
    fn answer_of(&self, raw: &str, id: &str, msg: &Object<'_>) -> PyResult<Vec<Act>> {
        let Ok(n) = id.parse::<u64>() else {
            return Ok(Vec::new());
        };
        let mut state = self.state()?;
        Ok(match state.waiting.remove(&n) {
            None | Some(Waiting::Own(false)) => Vec::new(),
            Some(Waiting::Own(true)) => vec![Act::Told(n, raw.into())],
            Some(Waiting::Entry {
                client,
                id,
                session,
                opens,
            }) => {
                if let (Some(target), Some(c)) = (opens, state.clients.get_mut(&client)) {
                    let opened = msg.within("result")?.text("sessionId");
                    if !opened.is_empty() {
                        c.sessions.insert(opened, target);
                    }
                }
                let session = json(&session);
                let mut more = vec![("id", &*id)];
                if session.len() > 2 {
                    more.push(("sessionId", &session));
                }
                vec![Act::Send(client, msg.written(&["id", "sessionId"], &more))]
            }
        })
    }

    fn own_event(
        &self,
        py: Python<'_>,
        sid: &str,
        method: &str,
        p: &Object<'_>,
        host: &Bound<'_, PyAny>,
    ) -> PyResult<Vec<Act>> {
        match method {
            "Target.targetCreated" | "Target.targetInfoChanged" => {
                let info = Target::of(&p.within("targetInfo")?);
                if !info.id.is_empty() {
                    self.state()?.targets.insert(info.id.clone(), info);
                }
            }
            "Target.targetDestroyed" => {
                self.state()?.targets.remove(&p.text("targetId"));
            }
            "Target.attachedToTarget" => return self.attached(p),
            "Target.detachedFromTarget" => {
                self.state()?.own.shift_remove(&p.text("sessionId"));
            }
            "Fetch.requestPaused" if sid.is_empty() => return self.paused_one(py, p, host),
            "Runtime.executionContextCreated" if !sid.is_empty() => {
                let ctx = p.within("context")?;
                if ctx.text("name") == WORLD {
                    let mut state = self.state()?;
                    let target = state.own.get(sid).map_or(String::new(), |t| t.id.clone());
                    state.guards.insert((target, ctx.whole("id")?));
                    if ctx.has("uniqueId") {
                        state.guard_ids.insert(ctx.text("uniqueId"));
                    }
                }
            }
            "Runtime.bindingCalled" if !sid.is_empty() && p.text("name") == BINDING => {
                return self.asked_in_page(py, sid, p);
            }
            "Browser.downloadWillBegin" => return self.download_began(p),
            "Browser.downloadProgress" => return self.download_progress(p),
            _ => {}
        }
        Ok(Vec::new())
    }

    // A page, frame or worker the relay attached to (waiting for it): a page or frame is given the relay's world before
    // it runs, and its own frames are attached the same way; then it runs.
    fn attached(&self, p: &Object<'_>) -> PyResult<Vec<Act>> {
        let sid = p.text("sessionId");
        let info = Target::of(&p.within("targetInfo")?);
        // (A session on the browser target is an entry connection's own, never the relay's.)
        if sid.is_empty() || info.kind == "browser" {
            return Ok(Vec::new());
        }
        let mut acts = Vec::new();
        let mut tell = |method, params| acts.push(Act::Command(method, params, sid.clone()));
        if ["page", "iframe"].contains(&&*info.kind) {
            tell(
                "Runtime.addBinding",
                row! {"name": BINDING, "executionContextName": WORLD},
            );
            tell("Runtime.enable", Vec::new());
            // (The page's scripts to evaluate on a new document run only with its Page domain on, in this session.)
            tell("Page.enable", Vec::new());
            let mut params = row! {"source": &*self.guard, "worldName": WORLD};
            params.push(("runImmediately", Cell::Yes(true)));
            tell("Page.addScriptToEvaluateOnNewDocument", params);
            let on = ["autoAttach", "waitForDebuggerOnStart", "flatten"];
            tell(
                "Target.setAutoAttach",
                on.map(|name| (name, Cell::Yes(true))).into(),
            );
        }
        tell("Runtime.runIfWaitingForDebugger", Vec::new());
        let mut state = self.state()?;
        if !info.id.is_empty() {
            let known = state.targets.entry(info.id.clone());
            known.or_insert_with(|| info.clone());
        }
        state.own.insert(sid, info);
        Ok(acts)
    }

    // A request the browser paused: a document's load is checked, counted when it is a tab's page, and recorded; a
    // request that would log in, pay or buy is held for the person's approval; the rest go on.
    fn paused_one(
        &self,
        py: Python<'_>,
        p: &Object<'_>,
        host: &Bound<'_, PyAny>,
    ) -> PyResult<Vec<Act>> {
        let rid = p.text("requestId");
        let req = p.within("request")?;
        let url = cut(&req.text("url"), 4000);
        let kind = p.text("resourceType");
        let net = Some(p.text("networkId")).filter(|n| !n.is_empty());
        let net = net.unwrap_or_else(|| rid.clone());
        let mut acts = Vec::new();
        let blocked = |acts: &mut Vec<Act>| {
            let params = row! {"requestId": &*rid, "errorReason": "BlockedByClient"};
            acts.push(Act::Command("Fetch.failRequest", params, String::new()));
        };
        if p.get("responseStatusCode").is_some() || p.get("responseErrorReason").is_some() {
            let mut state = self.state()?;
            if kind == "Document"
                && state.counted.contains(&net)
                && state.answered.insert(net.clone())
            {
                let mut row = row! {
                    "kind": "page", "status": "answered", "url": url, "request": net,
                    "http_status": p.whole("responseStatusCode")?,
                };
                if p.has("responseErrorReason") {
                    row.push(("error", p.text("responseErrorReason").into()));
                }
                acts.push(Act::Record(row));
            }
            acts.push(Act::Answered(rid));
            return Ok(acts);
        }
        if kind == "Document" {
            let frame = p.text("frameId");
            let page = {
                let state = self.state()?;
                state.targets.get(&frame).is_some_and(|t| t.kind == "page")
            };
            let what = if page { "page" } else { "frame" };
            let why: String = host.call_method1("_page_refusal", (&url,))?.extract()?;
            if !why.is_empty() {
                let row = row! {"kind": what, "status": "refused", "url": url, "why": why};
                acts.push(Act::Record(row));
                blocked(&mut acts);
                return Ok(acts);
            }
            let mut state = self.state()?;
            if page && !state.counted.contains(&net) {
                let most = self.max_pages;
                if state.visits >= most {
                    let why = format!(
                        "the run's page-visit limit is reached ({most} of {most}); this page was not opened and the run is stopped"
                    );
                    acts.push(Act::Record(row! {
                        "kind": "page", "status": "refused", "url": url, "why": &*why, "limit": most,
                    }));
                    blocked(&mut acts);
                    acts.push(Act::Limit(why, most));
                    return Ok(acts);
                }
                state.visits += 1;
                acts.push(Act::Record(row! {
                    "kind": "page", "status": "opened", "url": &*url, "request": &*net,
                    "n": state.visits, "limit": most,
                }));
                state.counted.insert(net);
            } else if !page && !state.framed.contains(&net) {
                acts.push(Act::Record(row! {
                    "kind": "frame", "status": "opened", "url": &*url, "request": &*net,
                }));
                state.framed.insert(net);
            }
        }
        let method = req.text("method");
        let action = sensitive(py, &method, &url, &body_of(py, &req)?, &content_type(&req))?;
        if !action.is_empty() {
            let pass = (action.to_owned(), origin(&url));
            let passes = self.state()?.passes.get(&pass).copied();
            if passes.is_none_or(|until| Instant::now() > until) {
                let what = cut(&format!("{} {url}", method.to_uppercase()), 300);
                self.ask(py, &mut acts, What::Request(rid), action, &url, &what, &url)?;
                return Ok(acts);
            }
        }
        let params = row! {"requestId": rid};
        acts.push(Act::Command("Fetch.continueRequest", params, String::new()));
        Ok(acts)
    }

    // An action the page's guard held (its world's binding): asked of the person.
    fn asked_in_page(&self, py: Python<'_>, sid: &str, p: &Object<'_>) -> PyResult<Vec<Act>> {
        let payload = p.text("payload");
        let Some(doc) = Object::of(&payload) else {
            return Ok(Vec::new());
        };
        let action = doc.text("kind");
        if !["login", "payment", "purchase"].contains(&&*action) {
            return Ok(Vec::new());
        }
        let context = p.whole("executionContextId")?;
        {
            let state = self.state()?;
            let target = state.own.get(sid).map_or(String::new(), |t| t.id.clone());
            if !state.guards.contains(&(target, context)) {
                return Ok(Vec::new());
            }
        }
        let what = What::Page {
            session: sid.into(),
            context,
            guard: doc.whole("id")?,
        };
        let mut acts = Vec::new();
        let (url, target) = (cut(&doc.text("url"), 2000), cut(&doc.text("target"), 2000));
        let says = cut(&doc.text("what"), 300);
        self.ask(py, &mut acts, what, &action, &url, &says, &target)?;
        Ok(acts)
    }

    // Holds ``held`` for the person's approval: recorded, the page pictured, and asked.
    #[expect(clippy::too_many_arguments, reason = "one question, in its parts")]
    fn ask(
        &self,
        py: Python<'_>,
        acts: &mut Vec<Act>,
        held: What,
        action: &str,
        url: &str,
        what: &str,
        target: &str,
    ) -> PyResult<()> {
        let id = py.import("uuid")?.getattr("uuid4")?.call0()?;
        let id: String = id.getattr("hex")?.extract()?;
        let mut state = self.state()?;
        let id = format!("b{}-{}", state.approvals.len() + 1, &id[..6]);
        let row =
            || row! {"id": &*id, "action": action, "url": url, "what": what, "target": target};
        let mut told = row! {"kind": "approval", "status": "asked"};
        told.extend(row());
        acts.push(Act::Record(told));
        // (The page that asked, else the relay's first.)
        let session = match &held {
            What::Page { session, .. } => session.clone(),
            What::Request(_) => {
                let mut own = state.own.iter();
                own.find(|(_, t)| t.kind == "page")
                    .map_or(String::new(), |(sid, _)| sid.clone())
            }
        };
        if !session.is_empty() {
            acts.push(Act::Picture(id.clone(), session));
        }
        let mut event = row! {"event": "browser_approval"};
        event.extend(row());
        acts.push(Act::Event(event));
        let held = Held {
            action: action.into(),
            url: url.into(),
            origin: origin(if target.is_empty() { url } else { target }),
            what: held,
        };
        state.approvals.insert(id, held);
        Ok(())
    }

    fn download_began(&self, p: &Object<'_>) -> PyResult<Vec<Act>> {
        let guid = p.text("guid");
        if !(1..=80).contains(&guid.len())
            || !guid.bytes().all(|b| b.is_ascii_alphanumeric() || b == b'-')
        {
            return Ok(Vec::new());
        }
        let url = cut(&p.text("url"), 4000);
        let name = cut(&p.text("suggestedFilename"), 200);
        let row = row! {
            "kind": "download", "status": "started", "url": &*url, "guid": &*guid, "name": &*name,
        };
        let ended = false;
        let download = Download { url, name, ended };
        self.state()?.downloads.insert(guid, download);
        Ok(vec![Act::Record(row)])
    }

    fn download_progress(&self, p: &Object<'_>) -> PyResult<Vec<Act>> {
        let guid = p.text("guid");
        let mut state = self.state()?;
        let Some(d) = state.downloads.get_mut(&guid).filter(|d| !d.ended) else {
            return Ok(Vec::new());
        };
        let status = p.text("state");
        let mut got = p.whole("receivedBytes")?;
        if status == "inProgress" {
            got = got.max(p.whole("totalBytes")?);
        }
        if got.max(0) > self.max_download {
            d.ended = true;
            let why = format!("larger than {} bytes", self.max_download);
            return Ok(vec![
                Act::Command(
                    "Browser.cancelDownload",
                    row! {"guid": &*guid},
                    String::new(),
                ),
                Act::Record(row! {
                    "kind": "download", "status": "refused", "url": &*d.url, "guid": &*guid, "why": why,
                }),
                Act::Remove(guid),
            ]);
        }
        if !["completed", "canceled"].contains(&&*status) {
            return Ok(Vec::new());
        }
        d.ended = true;
        let row = row! {
            "kind": "download", "status": &*status, "url": &*d.url, "guid": &*guid, "name": &*d.name,
        };
        Ok(vec![if status == "completed" {
            Act::Downloaded(guid, row)
        } else {
            Act::Record(row)
        }])
    }

    // Returns: Why the entry's command may not be sent ("" when it may), and its parameters as they were read.
    // Errors: ValueError or TypeError for parameters that cannot be read: the connection is then ended.
    fn checked(
        &self,
        client: u64,
        sid: &str,
        method: &str,
        raw: &str,
        host: &Bound<'_, PyAny>,
    ) -> PyResult<(String, String)> {
        let params = Object::of(raw).unwrap_or_default();
        let mut sent = params.written(&[], &[]);
        let why = match method {
            _ if REFUSED.iter().any(|(m, _)| *m == method) => {
                let found = REFUSED.iter().find(|(m, _)| *m == method);
                found.map_or("", |(_, why)| why)
            }
            "Page.navigate" | "Target.createTarget" => {
                let why = host.call_method1("_navigation_refusal", (params.text("url"),))?;
                return Ok((why.extract()?, sent));
            }
            "Page.navigateToHistoryEntry" => "",
            "DOM.setFileInputFiles" if outside(params.get("files"), host)? => OUTSIDE,
            "Input.dispatchDragEvent" => {
                let data = params.within("data")?;
                if params.has("data") {
                    // (What was read is what is sent, here too.)
                    sent = params.written(&[], &[("data", &data.written(&[], &[]))]);
                }
                if outside(data.get("files"), host)? {
                    OUTSIDE
                } else {
                    ""
                }
            }
            "DOM.setFileInputFiles" => "",
            "Network.setRequestInterception" | "Network.continueInterceptedRequest" => {
                "Haskap intercepts the browser's requests itself"
            }
            _ if method.starts_with("Fetch.") => "Haskap intercepts the browser's requests itself",
            "Target.createBrowserContext"
                if params.has("proxyServer") || params.has("proxyBypassList") =>
            {
                "the browser's way out is Haskap's; a context sets no proxy of its own"
            }
            "Page.createIsolatedWorld" | "Page.addScriptToEvaluateOnNewDocument"
                if params.text("worldName") == WORLD =>
            {
                "that world is Haskap's own"
            }
            "Runtime.addBinding"
                if params.text("executionContextName") == WORLD
                    || params.text("name") == BINDING =>
            {
                "that binding is Haskap's own"
            }
            "Target.detachFromTarget" if params.has("sessionId") => {
                let state = self.state()?;
                let own = state.clients.get(&client);
                let session = params.get("sessionId").filter(|s| s.starts_with('"'));
                if session.is_some_and(|s| own.is_some_and(|c| c.sessions.contains_key(&*word(s))))
                {
                    ""
                } else {
                    "that session is not this connection's"
                }
            }
            _ if method.starts_with("Runtime.") || method.starts_with("Debugger.") => {
                let state = self.state()?;
                let own = state.clients.get(&client);
                let target = own.and_then(|c| c.sessions.get(sid)).cloned();
                let target = target.unwrap_or_default();
                let mut why = "";
                for name in ["contextId", "executionContextId"] {
                    if params.get(name).is_some()
                        && state
                            .guards
                            .contains(&(target.clone(), params.whole(name)?))
                    {
                        why = OWN_CONTEXT;
                    }
                }
                if state.guard_ids.contains(&params.text("uniqueContextId")) {
                    why = OWN_CONTEXT;
                }
                why
            }
            _ => "",
        };
        Ok((why.into(), sent))
    }

    // Returns: A download setting held to the run's folder: "deny" kept, anything else saved by guid in the
    //   downloads folder.
    fn download_setting(&self, params: &str) -> String {
        let params = Object::of(params).unwrap_or_default();
        let names = params.0.keys().map(|name| &**name);
        let drop: Vec<&str> = names
            .filter(|name| !["eventsEnabled", "browserContextId"].contains(name))
            .collect();
        if params.text("behavior") == "deny" {
            return params.written(&drop, &[("behavior", "\"deny\"")]);
        }
        let more = [
            ("behavior", "\"allowAndName\""),
            ("downloadPath", &*self.downloads),
        ];
        params.written(&drop, &more)
    }

    // Returns: What the message ``raw`` of entry connection ``key`` comes to: refused with why (answered at once,
    //   nothing sent), or sent on in its own session, its parameters held to the run's places where they name one.
    fn command_of(&self, key: u64, raw: &str, host: &Bound<'_, PyAny>) -> PyResult<Vec<Act>> {
        let Some(msg) = host.py().detach(|| Object::of(raw)) else {
            return Ok(Vec::new());
        };
        let id = msg.get("id").unwrap_or("null").to_owned();
        let mut method = msg.text("method");
        let params = msg.get("params").filter(|p| p.starts_with('{'));
        let params = params.unwrap_or("{}");
        let session = msg.text("sessionId");
        let root = {
            let state = self.state()?;
            let Some(client) = state.clients.get(&key) else {
                return Ok(Vec::new());
            };
            if !session.is_empty() && !client.sessions.contains_key(&session) {
                let says = json(&format!("Session with given id not found: {session}"));
                return Ok(vec![Act::Send(
                    key,
                    format!(
                        "{{\"id\":{id},\"sessionId\":{},\"error\":{{\"code\":-32001,\"message\":{says}}}}}",
                        json(&session)
                    ),
                )]);
            }
            client.root.clone()
        };
        let (why, mut params) = self.checked(key, &session, &method, params, host)?;
        if !why.is_empty() {
            let says = json(&format!("Haskap refused {method}: {why}"));
            let mut out = format!("{{\"id\":{id},\"error\":{{\"code\":-32000,\"message\":{says}}}");
            if !session.is_empty() {
                out += &format!(",\"sessionId\":{}", json(&session));
            }
            out.push('}');
            let method = cut(&method, 100);
            let row = row! {"kind": "command", "status": "refused", "method": method, "why": why};
            return Ok(vec![Act::Record(row), Act::Send(key, out)]);
        }
        if ["Browser.setDownloadBehavior", "Page.setDownloadBehavior"].contains(&&*method) {
            params = self.download_setting(&params);
            method = "Browser.setDownloadBehavior".into();
        }
        let opens = (method == "Target.attachToTarget")
            .then(|| Object::of(&params).unwrap_or_default().text("targetId"));
        let to = json(if session.is_empty() { &root } else { &session });
        let n = {
            let mut state = self.state()?;
            state.last += 1;
            let n = state.last;
            let waiting = Waiting::Entry {
                client: key,
                id,
                session,
                opens,
            };
            state.waiting.insert(n, waiting);
            n
        };
        let message = format!(
            "{{\"id\":{n},\"method\":{},\"params\":{params},\"sessionId\":{to}}}\0",
            json(&method)
        );
        Ok(vec![Act::Forward(n, message.into_bytes())])
    }
}

// Returns: Whether a file in the list ``files`` is outside the run's upload folders (``host``'s _uploadable).
// Errors: TypeError for what is no list.
fn outside(files: Option<&str>, host: &Bound<'_, PyAny>) -> PyResult<bool> {
    let Some(files) = files.filter(|f| truthy(f)) else {
        return Ok(false);
    };
    let files: Vec<&RawValue> = match files.as_bytes()[0] {
        b'[' => serde_json::from_str(files).map_err(|_| unreadable("files"))?,
        b'"' | b'{' => return Ok(true),
        _ => return Err(PyTypeError::new_err("the files are no list")),
    };
    for file in files {
        let own = file.get().starts_with('"')
            && host
                .call_method1("_uploadable", (word(file.get()),))?
                .is_truthy()?;
        if !own {
            return Ok(true);
        }
    }
    Ok(false)
}

#[pymethods]
impl Relay {
    #[new]
    fn new(
        guard: String,
        downloads: String,
        max_pages: i64,
        max_download: i64,
        approved_for: f64,
    ) -> PyResult<Self> {
        Ok(Relay {
            guard,
            downloads,
            max_pages,
            max_download,
            approved_for: Duration::try_from_secs_f64(approved_for)
                .map_err(|e| PyValueError::new_err(e.to_string()))?,
            state: Mutex::default(),
        })
    }

    // Takes ``data`` as it came from the browser.
    fn feed(&self, data: &[u8]) -> PyResult<()> {
        let mut state = self.state()?;
        let at = std::mem::take(&mut state.at);
        state.buffer.drain(..at);
        state.sought -= at;
        state.buffer.extend_from_slice(data);
        Ok(())
    }

    // Returns: What the next whole message that was fed comes to; None when there is none. A message that cannot be
    //   read, or that a rule fails on, comes to nothing: one never ends the relay.
    fn next<'py>(
        &self,
        py: Python<'py>,
        host: &Bound<'py, PyAny>,
    ) -> PyResult<Option<Bound<'py, PyList>>> {
        let raw = {
            let mut state = self.state()?;
            let from = state.sought.max(state.at);
            let Some(end) = memchr::memchr(0, &state.buffer[from..]) else {
                state.sought = state.buffer.len();
                return Ok(None);
            };
            let end = from + end;
            let raw = state.buffer[state.at..end].to_vec();
            (state.at, state.sought) = (end + 1, end + 1);
            raw
        };
        let acts = match std::str::from_utf8(&raw) {
            Ok(raw) => self.message(py, raw, host).unwrap_or_default(),
            // (Half of an emoji written as it stands: Python reads one, and writes it as text can hold it.)
            Err(_) => loads(PyBytes::new(py, &raw).as_any())
                .and_then(|msg| self.message(py, py::dumps(&msg)?.to_str()?, host))
                .unwrap_or_default(),
        };
        given(py, &acts).map(Some)
    }

    // Returns: What a paused request (Fetch.requestPaused's parameters, as JSON) comes to.
    fn paused<'py>(
        &self,
        py: Python<'py>,
        params: &str,
        host: &Bound<'py, PyAny>,
    ) -> PyResult<Bound<'py, PyList>> {
        let params = Object::of(params).ok_or_else(|| unreadable("the request"))?;
        given(py, &self.paused_one(py, &params, host)?)
    }

    // Returns: Why an entry's command may not be sent, or "".
    fn refusal(
        &self,
        client: u64,
        session: &str,
        method: &str,
        params: &str,
        host: &Bound<'_, PyAny>,
    ) -> PyResult<String> {
        Ok(self.checked(client, session, method, params, host)?.0)
    }

    // Returns: What the message ``raw`` of entry connection ``client`` comes to.
    // Errors: ValueError or TypeError for a command whose parameters cannot be read.
    fn command<'py>(
        &self,
        py: Python<'py>,
        client: u64,
        raw: &str,
        host: &Bound<'py, PyAny>,
    ) -> PyResult<Bound<'py, PyList>> {
        given(py, &self.command_of(client, raw, host)?)
    }

    // Returns: (its number, the message) of the relay's own command, ``params`` as JSON. Its answer is told when
    //   ``waits``.
    fn own<'py>(
        &self,
        py: Python<'py>,
        method: &str,
        params: &str,
        session: &str,
        waits: bool,
    ) -> PyResult<(u64, Bound<'py, PyBytes>)> {
        let mut state = self.state()?;
        state.last += 1;
        let n = state.last;
        state.waiting.insert(n, Waiting::Own(waits));
        let mut out = format!(
            "{{\"id\":{n},\"method\":{},\"params\":{params}",
            json(method)
        );
        if !session.is_empty() {
            out += &format!(",\"sessionId\":{}", json(session));
        }
        out.push_str("}\0");
        Ok((n, PyBytes::new(py, out.as_bytes())))
    }

    // Returns: (its connection, the answer) an entry is given for command ``n``, which could not be sent, or None.
    fn unsent(&self, n: u64) -> PyResult<Option<(u64, String)>> {
        Ok(match self.state()?.waiting.remove(&n) {
            Some(Waiting::Entry { client, id, .. }) => Some((
                client,
                format!(
                    "{{\"id\":{id},\"error\":{{\"code\":-32000,\"message\":\"the browser is closed\"}}}}"
                ),
            )),
            _ => None,
        })
    }

    // Returns: The number of a new entry connection, whose session on the browser target is ``root``.
    fn join(&self, root: String) -> PyResult<u64> {
        let mut state = self.state()?;
        state.joined += 1;
        let (key, sessions) = (state.joined, HashMap::new());
        state.clients.insert(key, Client { root, sessions });
        Ok(key)
    }

    fn leave(&self, client: u64) -> PyResult<()> {
        self.state()?.clients.shift_remove(&client);
        Ok(())
    }

    // Returns: (id, action, url) of each approval still waiting.
    fn waiting(&self) -> PyResult<Vec<(String, String, String)>> {
        let state = self.state()?;
        let all = state.approvals.iter();
        Ok(all
            .map(|(id, h)| (id.clone(), h.action.clone(), h.url.clone()))
            .collect())
    }

    fn waits(&self, id: &str) -> PyResult<bool> {
        Ok(self.state()?.approvals.contains_key(id))
    }

    // Returns: What the person's answer to approval ``id`` comes to: approved, what it held is sent on (a page's action
    //   done again as it was asked; a held request continued), and that action's own requests (the same kind, to the
    //   origin it was asked for) pass for a while; refused, nothing is sent. None when no such approval waits.
    fn answer<'py>(
        &self,
        py: Python<'py>,
        id: &str,
        approved: bool,
        by: &str,
    ) -> PyResult<Option<Bound<'py, PyList>>> {
        let mut state = self.state()?;
        let Some(held) = state.approvals.shift_remove(id) else {
            return Ok(None);
        };
        let status = if approved { "approved" } else { "declined" };
        let row = row! {
            "kind": "approval", "status": status, "id": id, "action": &*held.action, "url": held.url, "by": by,
        };
        if approved
            && !held.origin.is_empty()
            && let Some(until) = Instant::now().checked_add(self.approved_for)
        {
            state.passes.insert((held.action, held.origin), until);
        }
        drop(state);
        let command = match held.what {
            What::Request(rid) if approved => Act::Command(
                "Fetch.continueRequest",
                row! {"requestId": rid},
                String::new(),
            ),
            What::Request(rid) => Act::Command(
                "Fetch.failRequest",
                row! {"requestId": rid, "errorReason": "BlockedByClient"},
                String::new(),
            ),
            What::Page {
                session,
                context,
                guard,
            } => Act::Command(
                "Runtime.evaluate",
                row! {
                    "expression": format!("globalThis.__haskapGuardRelease({guard}, {approved})"),
                    "contextId": context,
                },
                session,
            ),
        };
        given(py, &[Act::Record(row), command]).map(Some)
    }
}

// What harness/runtime/browser_relay.py calls.
#[pymodule(name = "browser_relay")]
pub mod part {
    #[pymodule_export]
    use super::{Relay, content_type_of, sensitive_request};
}
