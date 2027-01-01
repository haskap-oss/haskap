// harness/platform/shared/native/src/entries/signals.rs
// Purpose: A run's live signals, read from its own records (harness/entries/signals.py says what they
//   are): every event, the entry run and the step of its own graph it belongs to, and each step's state.
//   A record is read once: what a look finds is kept, small, for the runs looked at last, and the next
//   look reads only what was added since. What depends on other records (whose event it is, its step) is
//   worked out anew when any grew, as a record may tell late of what came before.
// Used by: lib.rs (harness/entries/signals.py: collect, steps, now, stream).

use std::borrow::Cow;
use std::collections::{HashMap, HashSet, VecDeque};
use std::path::Path;
use std::sync::Arc;

use indexmap::IndexMap;
use pyo3::IntoPyObjectExt;
use pyo3::exceptions::{PyAttributeError, PyTypeError, PyValueError};
use pyo3::prelude::*;
use pyo3::sync::MutexExt;
use pyo3::types::{PyDict, PyList};
use serde_json::{Map, Number, Value};

use super::steps::{Asked, Graph, Place, Seen};
use crate::py::{self, Moment, cut, int, string, text, truthy, words};
use crate::record::kept::Kept;
use crate::record::private_key::{self, Open};
use crate::record::redaction::Redactor;
use crate::record::tail::{Look, Tail, lines};

// The sources a stream reads, by their name in an event's id and the cursor, in the order they are read.
pub const SOURCES: [(&str, &str); 6] = [
    ("audit", "audit.jsonl"),
    ("proxy", "proxy.jsonl"),
    ("risk", "risk-checks.jsonl"),
    ("exec", "execve-audit.jsonl"),
    ("search", "searches.jsonl"),
    ("browser", "browser.jsonl"),
];
// The most events one answer gives, and one that gives nothing but older ones, as text.
const MAX_EVENTS: usize = 500;
const MAX_OLDER: usize = 2000;
// The kinds of event a conversation's notes about a run are made of: few, however long it is.
const NOTED: [&str; 4] = ["step", "check", "control", "note"];
// The runs whose records are kept read.
const KEPT_RUNS: usize = 8;

type Record = Map<String, Value>;
type Fields = Vec<(&'static str, Field)>;

// One detail of an event.
enum Field {
    Text(Box<str>),
    Int(Number),
    Float(f64),
    Bool(bool),
    Texts(Vec<String>),
    Data(Value),
}

impl Field {
    fn object<'py>(&self, py: Python<'py>) -> PyResult<Bound<'py, PyAny>> {
        match self {
            Field::Text(s) => s.into_bound_py_any(py),
            Field::Int(n) => py::object(py, &Value::Number(n.clone())),
            Field::Float(n) => n.into_bound_py_any(py),
            Field::Bool(b) => b.into_bound_py_any(py),
            Field::Texts(all) => all.into_bound_py_any(py),
            Field::Data(v) => py::object(py, v),
        }
    }
}

// One detail of an event as it is given: its own, or one worked out.
enum Part<'a> {
    Own(&'a Field),
    // Haskap's own word (an id, a kind).
    Word(Cow<'a, str>),
    Text(Cow<'a, str>),
    Bool(bool),
}

impl Part<'_> {
    fn object<'py>(&self, py: Python<'py>) -> PyResult<Bound<'py, PyAny>> {
        match self {
            Part::Own(field) => field.object(py),
            Part::Word(s) | Part::Text(s) => s.into_bound_py_any(py),
            Part::Bool(b) => b.into_bound_py_any(py),
        }
    }

    // Adds it to ``out`` as JSON, its texts cleaned of secrets by ``clean``.
    fn json(&self, out: &mut Vec<u8>, clean: Option<&Redactor>) -> serde_json::Result<()> {
        match self {
            Part::Word(s) => serde_json::to_writer(out, s),
            Part::Text(s) => put_text(out, s, clean),
            Part::Bool(b) => serde_json::to_writer(out, b),
            Part::Own(field) => match field {
                Field::Text(s) => put_text(out, s, clean),
                Field::Int(n) => serde_json::to_writer(out, n),
                Field::Float(n) => serde_json::to_writer(out, n),
                Field::Bool(b) => serde_json::to_writer(out, b),
                Field::Texts(all) => put_list(out, all, |out, s| put_text(out, s, clean)),
                Field::Data(v) => put_value(out, v, clean),
            },
        }
    }
}

fn put_text(out: &mut Vec<u8>, s: &str, clean: Option<&Redactor>) -> serde_json::Result<()> {
    serde_json::to_writer(out, &clean.map_or(Cow::Borrowed(s), |c| c.cleaned(s)))
}

fn put_list<T>(
    out: &mut Vec<u8>,
    all: impl IntoIterator<Item = T>,
    mut put: impl FnMut(&mut Vec<u8>, T) -> serde_json::Result<()>,
) -> serde_json::Result<()> {
    out.push(b'[');
    for (i, x) in all.into_iter().enumerate() {
        if i > 0 {
            out.push(b',');
        }
        put(out, x)?;
    }
    out.push(b']');
    Ok(())
}

// Adds ``v`` to ``out`` as JSON, every text of it and every name in it cleaned by ``clean``.
fn put_value(out: &mut Vec<u8>, v: &Value, clean: Option<&Redactor>) -> serde_json::Result<()> {
    match v {
        Value::String(s) => put_text(out, s, clean),
        Value::Array(all) => put_list(out, all, |out, x| put_value(out, x, clean)),
        Value::Object(all) => {
            out.push(b'{');
            for (i, (k, x)) in all.iter().enumerate() {
                if i > 0 {
                    out.push(b',');
                }
                put_text(out, k, clean)?;
                out.push(b':');
                put_value(out, x, clean)?;
            }
            out.push(b'}');
            Ok(())
        }
        plain => serde_json::to_writer(out, plain),
    }
}

fn say(s: impl Into<Box<str>>) -> Field {
    Field::Text(s.into())
}

// Whose an event is.
enum Whose {
    Nobody,
    // The entry run at work at this workflow step.
    Step(String),
    // The entry run that holds this grant; ``safety``: else whichever was at work then.
    Grant { id: String, safety: bool },
    // The entry run at work then, of this entry (or host) and workflow step where they are told.
    AtWork { entry: String, step: String },
}

// What an event says. The programs a run starts are most of its events, so they are kept bare and put in
// words when they are given.
enum Body {
    Told(Fields),
    Program {
        allowed: bool,
        tool: Box<str>,
        command: Box<str>,
        reason: Box<str>,
    },
    // A step given to another model: its words are said in the reader's language when they are given.
    Moved {
        fields: Fields,
        say: Option<Value>,
        words: String,
    },
}

struct Event {
    line: usize,
    at: Moment,
    epoch: f64,
    kind: &'static str,
    whose: Whose,
    body: Body,
    asked: Asked,
}

// One entry run, as its records tell it.
struct Run {
    step: String,
    entry: String,
    host: String,
    point: String,
    start: f64,
    end: Option<f64>,
    status: String,
    second: HashSet<String>,
}

// What the audit says of an entry run beginning or ending.
enum Mark {
    Began {
        run: Box<Run>,
        grants: Vec<String>,
    },
    Ended {
        step: Option<String>,
        // None: its line names no time, and it counts as at work still.
        at: Option<f64>,
        status: String,
    },
}

// One record as it was read.
#[derive(Default)]
struct Source {
    tail: Tail,
    // Which reading of the record this is: another number for one read anew.
    made: u64,
    lines: usize,
    events: Vec<Event>,
    marks: Vec<Mark>,
    // How much of the above came from a last line still without its newline (read again next time).
    loose: (usize, usize, usize),
}

// What was worked out from the records: the events in order (source, place in it), each with its entry run
// and own step, and the runs with where each is.
struct Followed {
    order: Vec<(u8, u32)>,
    run: Vec<Option<u32>>,
    own: Vec<Option<u32>>,
    runs: Vec<Run>,
    places: Vec<Option<Place>>,
    graphs: Vec<Option<u64>>,
    // Of which reading of each source it is, how many of its events and marks are in it, and when the last event was.
    of: [Taken; 6],
    last: f64,
    did: Did,
    keys: Keys,
}

// What a step said of a private key in more than one event: none of a key's lines but the first and the last says what it is.
#[derive(Default)]
struct Keys {
    events: usize,
    // The keys that began and did not end, by the workflow step and the detail they are in.
    open: HashMap<(Box<str>, &'static str), Open>,
    // The events, by their place in order, that hold a key's lines: their details as they are shown.
    shown: HashMap<usize, Vec<(&'static str, String)>>,
}

// Which reading of a source, and how many of its events and marks, those of a line that is read again left out.
#[derive(Clone, Copy, PartialEq)]
struct Taken {
    made: u64,
    events: usize,
    marks: usize,
    loose: bool,
}

impl Followed {
    // Returns: Whether what the sources hold ``now`` is what they held then and events more: none taken back, and nothing
    //   new said of the entry runs.
    fn goes_on(&self, now: &[Taken; 6]) -> bool {
        self.of
            .iter()
            .zip(now)
            .all(|(was, now)| was.made == now.made && was.marks == now.marks && !was.loose)
    }
}

// An event as Records.nth gives it.
type Nth<'a> = (&'static str, &'a Event, Option<&'a Run>, &'a str);

#[derive(Default)]
struct Records {
    sources: [Source; 6],
    followed: Option<Followed>,
}

// ------------------------------------------------------------------ what a line says

// Returns: ``r[key] or []`` as Python goes through it: a list, a text's characters, an object's names. Errors:
//   TypeError for what it cannot go through.
fn list<'a>(r: &'a Record, key: &str) -> PyResult<Cow<'a, [Value]>> {
    match r.get(key).filter(|v| truthy(Some(v))) {
        None => Ok(Cow::Borrowed(&[])),
        Some(Value::Array(a)) => Ok(Cow::Borrowed(a)),
        Some(Value::String(s)) => Ok(s.chars().map(|c| c.to_string().into()).collect()),
        Some(Value::Object(o)) => Ok(o.keys().map(|k| k.as_str().into()).collect()),
        Some(_) => Err(PyTypeError::new_err(format!(
            "a record's {key} is not a list"
        ))),
    }
}

fn texts(r: &Record, key: &str) -> PyResult<Vec<String>> {
    list(r, key)?.iter().map(|x| string(Some(x))).collect()
}

// Returns: ``text`` on one line, shortened for the stream's words.
fn one_line(text: &str) -> String {
    let flat = words(text).collect::<Vec<_>>().join(" ");
    if flat.chars().count() <= 200 {
        flat
    } else {
        format!("{}…", cut(&flat, 199))
    }
}

// Returns: The last part of path ``p``, as os.path.basename gives it on this system.
fn basename(p: &str) -> &str {
    p.rsplit(|c| c == '/' || cfg!(windows) && (c == '\\' || c == ':'))
        .next()
        .unwrap_or(p)
}

// Returns: The words of a command line, a list or a text.
fn argv(value: Option<&Value>) -> PyResult<Vec<String>> {
    match value.filter(|v| truthy(Some(v))) {
        Some(Value::Array(a)) => a.iter().map(|x| string(Some(x))).collect(),
        other => Ok(words(&text(other)?).map(String::from).collect()),
    }
}

// Where Haskap's own helpers are in a jail: their folder, and the places of their native form.
#[derive(FromPyObject)]
#[pyo3(from_item_all)]
pub struct Helpers {
    folder: String,
    native: Vec<String>,
}

impl Helpers {
    // Returns: Whether ``argv`` started one of them, directly, through Python (python3 -I <helper> ...) or
    //   their native form (haskap-helper <helper> ...), or as a shell's whole command (sh -c "python3 -I
    //   <helper> ..." with no other command in it).
    fn started(&self, argv: &[String]) -> bool {
        let mut line: Vec<&str> = argv.iter().map(String::as_str).collect();
        if let [shell, "-c", command] = line[..]
            && matches!(basename(shell), "sh" | "bash" | "dash")
        {
            if command.contains([';', '&', '|', '`', '$', '<', '>', '(', ')', '\n']) {
                return false;
            }
            line = words(command).collect();
        }
        let through =
            |p: &str| basename(p).starts_with("python") || self.native.iter().any(|n| n == p);
        let program = match line.split_first() {
            Some((p, rest)) if through(p) => rest.iter().find(|w| !w.starts_with('-')).copied(),
            first => first.map(|(p, _)| *p),
        };
        program.is_some_and(|p| p.starts_with(&self.folder) && !p.contains("/../"))
    }
}

// Returns: What a row of the programs started shows of the entry's work; None for its own launch and
//   Haskap's own helpers.
fn program(r: &Record, helpers: &Helpers) -> PyResult<Option<Body>> {
    let allowed = r.get("decision").and_then(Value::as_str) == Some("allow");
    if r.is_empty() || r.get("via").and_then(Value::as_str) == Some("launch") {
        return Ok(None);
    }
    let line = argv(
        r.get("argv")
            .filter(|v| truthy(Some(v)))
            .or(r.get("program")),
    )?;
    if allowed && helpers.started(&line) {
        return Ok(None);
    }
    Ok(Some(Body::Program {
        allowed,
        tool: line.first().map_or("", |w| basename(w)).into(),
        command: cut(&line.join(" "), 300).into(),
        reason: if allowed {
            "".into()
        } else {
            cut(&text(r.get("reason"))?, 500).into()
        },
    }))
}

// Returns: The entry and the plan's step a row of the programs started names ("<entry>/<step>"; a record
//   made before that names only the entry).
fn started_by(r: &Record) -> PyResult<(String, String)> {
    let agent = text(r.get("agent"))?;
    let (entry, step) = agent.split_once('/').unwrap_or((&agent, ""));
    Ok((entry.into(), step.into()))
}

// Returns: ``n`` with a comma between its thousands.
pub fn thousands(n: &Number) -> String {
    let all = n.to_string();
    let digits = all.trim_start_matches('-');
    let mut out = String::from(if digits.len() < all.len() { "-" } else { "" });
    for (i, c) in digits.chars().enumerate() {
        if i > 0 && (digits.len() - i).is_multiple_of(3) {
            out.push(',');
        }
        out.push(c);
    }
    out
}

// Returns: The connection a proxy row's request went on, in words.
fn connection(r: &Record) -> PyResult<String> {
    let provider = text(r.get("provider"))?;
    Ok(match provider.as_str() {
        "chatgpt" => "ChatGPT plan".into(),
        "claude-code" => "Claude plan".into(),
        "anthropic" => "Anthropic key".into(),
        "openai" => "OpenAI key".into(),
        "openrouter" => "OpenRouter".into(),
        "local" => "Local model".into(),
        _ if r.get("billing").and_then(Value::as_str) == Some("subscription") => provider + " plan",
        _ => provider,
    })
}

// An event as its line tells it: when, its kind, whose, and what it says.
type Said = Option<(Moment, &'static str, Whose, Body)>;

// Returns: ``r[key]``'s member ``inner``. Errors: AttributeError where ``r[key]`` is something, but no record.
fn inside<'a>(r: &'a Record, key: &str, inner: &str) -> PyResult<Option<&'a Value>> {
    match r.get(key).filter(|v| truthy(Some(v))) {
        None => Ok(None),
        Some(Value::Object(o)) => Ok(o.get(inner)),
        Some(_) => Err(PyAttributeError::new_err(format!(
            "a record's {key} is not a record"
        ))),
    }
}

// Reads a line of the audit: what it says of an entry run's beginning or end goes to ``marks``.
// Returns: The event it is, if one.
fn audit(r: &Record, marks: &mut Vec<Mark>) -> PyResult<Said> {
    let Some(event) = r.get("event").and_then(Value::as_str) else {
        return Ok(None);
    };
    let at = Moment::Text(text(r.get("ts"))?.into());
    let whose = if truthy(r.get("state")) {
        Whose::Step(text(r.get("state"))?)
    } else {
        Whose::Nobody
    };
    let short =
        |key: &str, n: usize| -> PyResult<String> { Ok(cut(&text(r.get(key))?, n).to_string()) };
    let whole = |key: &'static str| -> PyResult<(&'static str, Field)> {
        Ok((key, say(text(r.get(key))?)))
    };
    // (An event of a workflow step that is no entry run's own.)
    let of_step = |mut fields: Fields, entry: String| -> PyResult<Fields> {
        fields.insert(0, ("node", say(text(r.get("node"))?)));
        fields.insert(1, ("entry", say(entry)));
        Ok(fields)
    };
    let (kind, whose, fields): (_, _, Fields) = match event {
        "adapter_signal" => match r.get("signal").and_then(Value::as_str) {
            Some("file") => {
                let change = text(r.get("change"))?;
                let did = match string(r.get("change"))?.as_str() {
                    "changed" => "Changed",
                    "removed" => "Removed",
                    _ => "Wrote",
                };
                let mut line = format!("{did} {}", string(r.get("path"))?);
                if truthy(r.get("lines_added")) || truthy(r.get("lines_removed")) {
                    line += &format!(
                        " (+{} −{})",
                        string(r.get("lines_added"))?,
                        string(r.get("lines_removed"))?
                    );
                }
                (
                    "file",
                    whose,
                    vec![
                        whole("path")?,
                        ("change", say(change)),
                        ("size", Field::Int(int(r.get("size"))?)),
                        ("lines_added", Field::Int(int(r.get("lines_added"))?)),
                        ("lines_removed", Field::Int(int(r.get("lines_removed"))?)),
                        ("text", say(line)),
                    ],
                )
            }
            Some("step") => ("told", whose, vec![whole("step")?, whole("text")?]),
            sig => (
                "tool",
                whose,
                vec![
                    whole("tool")?,
                    ("log", Field::Bool(sig == Some("log"))),
                    whole("text")?,
                ],
            ),
        },
        "adapter_steering" => {
            let person = r.get("by").and_then(Value::as_str) == Some("person");
            let how = match r.get("via").and_then(Value::as_str) {
                Some("proxy") => format!(
                    ", added to its model request {}",
                    string(r.get("request_id"))?
                ),
                Some("session") => ", given as a message in its own session".into(),
                _ => ", given before its next command".into(),
            };
            let line = format!(
                "{}{how}: “{}”",
                if person { "Your note" } else { "Haskap's note" },
                short("text", 300)?
            );
            (
                "note",
                whose,
                vec![
                    whole("by")?,
                    whole("note_id")?,
                    whole("via")?,
                    whole("request_id")?,
                    ("text", say(line)),
                    ("note", say(text(r.get("text"))?)),
                ],
            )
        }
        "adapter_question" => {
            // A question it asked the person with its tool (harness.entries.ask_person), and how it ended.
            let status = text(r.get("status"))?;
            let mut line = match status.as_str() {
                "asked" => format!("It asked you: “{}”", short("question", 300)?),
                "answered" => format!("You answered: “{}”", short("answer", 300)?),
                "unanswered" => format!("No answer came to “{}”", short("question", 200)?),
                "withdrawn" => format!("Its question “{}” was withdrawn", short("question", 200)?),
                _ => text(r.get("question"))?,
            };
            if truthy(r.get("why")) {
                line += &format!(" ({})", string(r.get("why"))?);
            }
            (
                "control",
                whose,
                vec![
                    ("control", say("question")),
                    ("status", say(status)),
                    whole("question_id")?,
                    whole("question")?,
                    ("choices", Field::Texts(texts(r, "choices")?)),
                    whole("answer")?,
                    whole("why")?,
                    ("text", say(line)),
                ],
            )
        }
        "adapter_started" => {
            let entry = string(r.get("entry_id"))?;
            // (Python takes no slice of an object.)
            if r.get("connections")
                .and_then(Value::as_object)
                .is_some_and(|o| !o.is_empty())
            {
                return Err(PyTypeError::new_err("a record's connections is not a list"));
            }
            let all = list(r, "connections")?;
            let holds = all
                .iter()
                .map(|c| c.get("grant_id").filter(|g| truthy(Some(g))));
            let holds = holds
                .map(|g| g.map(|g| string(Some(g))).transpose())
                .collect::<PyResult<Vec<_>>>()?;
            let second = holds.iter().skip(1).flatten().cloned().collect();
            let own = r
                .get("grant_id")
                .filter(|g| truthy(Some(g)))
                .map(|g| string(Some(g)))
                .transpose()?;
            marks.push(Mark::Began {
                run: Box::new(Run {
                    step: text(r.get("state"))?,
                    entry: text(r.get("entry_id"))?,
                    host: text(r.get("host"))?,
                    point: text(r.get("entry_point"))?,
                    start: py::epoch(&string(r.get("ts"))?)?,
                    end: None,
                    status: String::new(),
                    second,
                }),
                grants: own.into_iter().chain(holds.into_iter().flatten()).collect(),
            });
            (
                "step",
                whose,
                vec![
                    ("state", say("working")),
                    ("text", say(format!("{entry} started in its sandbox"))),
                ],
            )
        }
        "adapter_finished" => {
            let ts = string(r.get("ts"))?;
            let at = if ts.is_empty() {
                None
            } else {
                Some(py::epoch(&ts)?)
            };
            marks.push(Mark::Ended {
                step: r.get("state").and_then(Value::as_str).map(String::from),
                at,
                status: text(r.get("status"))?,
            });
            let line = format!(
                "{} ended {}",
                string(r.get("entry_id"))?,
                string(r.get("status"))?
            );
            (
                "step",
                whose,
                vec![("state", say(text(r.get("status"))?)), ("text", say(line))],
            )
        }
        "adapter_control" => {
            let control = r.get("control").and_then(Value::as_str).unwrap_or("");
            if !matches!(
                control,
                "pause"
                    | "resume"
                    | "stop"
                    | "gate_refused"
                    | "step_boundary"
                    | "spending_cap"
                    | "web_limit"
            ) {
                return Ok(None);
            }
            let line = format!("{control}: {}", short("reason", 300)?);
            (
                "control",
                whose,
                vec![
                    ("control", say(control)),
                    ("text", say(line.trim_end_matches([':', ' ']))),
                ],
            )
        }
        "host_step_moved" => {
            // A step its model did not do, given to another one or asked about (harness.host.subcycle).
            let fields = vec![
                ("control", say("model_moved")),
                whole("from_model")?,
                whole("to_model")?,
                ("why", say(text(r.get("kind"))?)),
                whole("act")?,
            ];
            let fields = of_step(fields, text(r.get("entry"))?)?;
            let told = r.get("say").filter(|s| s.is_object()).cloned();
            return Ok(Some((
                at,
                "control",
                Whose::Nobody,
                Body::Moved {
                    fields,
                    say: told,
                    words: text(r.get("words"))?,
                },
            )));
        }
        "host_result_check" => {
            let line = format!(
                "Haskap's {} check: {}: {}",
                string(r.get("check"))?,
                string(r.get("status"))?,
                short("detail", 300)?
            );
            let fields = vec![
                whole("check")?,
                ("verdict", say(text(r.get("status"))?)),
                ("text", say(line)),
            ];
            ("check", Whose::Nobody, of_step(fields, String::new())?)
        }
        "host_step" if r.get("node_type").and_then(Value::as_str) == Some("check") => {
            let passed = r.get("outcome").and_then(Value::as_str) == Some("passed");
            let line = format!(
                "Haskap's checks {}",
                if passed { "passed" } else { "did not pass" }
            );
            let fields = vec![
                ("check", say("checks")),
                ("verdict", say(text(r.get("outcome"))?)),
                ("text", say(line)),
            ];
            ("check", Whose::Nobody, of_step(fields, String::new())?)
        }
        _ => return Ok(None),
    };
    Ok(Some((at, kind, whose, Body::Told(fields))))
}

// Returns: The model request a line of the proxy's log is.
fn request(r: &Record) -> PyResult<Said> {
    let is = |key: &str, word: &str| r.get(key).and_then(Value::as_str) == Some(word);
    if r.is_empty() || is("route", "/rehost/turn-end") || is("provider", "haskap-search") {
        return Ok(None);
    }
    let safety = is("role", "risk-checker");
    let usage = r.get("usage").and_then(Value::as_object);
    let used = |key: &str| usage.map_or_else(|| Ok(0.into()), |u| int(u.get(key)));
    let (tokens_in, tokens_out) = (
        py::sum(&[used("prompt")?, used("cache_read")?, used("cache_write")?])?,
        used("output")?,
    );
    // (A tenth of a second, as Python's round gives it.)
    let seconds: f64 = format!("{:.1}", py::float(&int(r.get("elapsed_ms"))?)? / 1000.0)
        .parse()
        .unwrap_or(0.0);
    let (status, model, by) = (int(r.get("status"))?, text(r.get("model"))?, connection(r)?);
    let mut line = format!(
        "{}{by} · {} · {} in / {} out",
        if safety { "Safety check · " } else { "" },
        model
            .split_once('/')
            .map_or(model.as_str(), |(_, name)| name),
        thousands(&tokens_in),
        thousands(&tokens_out),
    );
    if seconds != 0.0 {
        line += &format!(" · {} s", string(Some(&seconds.into()))?);
    }
    if status.as_f64().is_some_and(|s| s >= 400.0) {
        line += &format!(" · refused: {}", cut(&text(r.get("reason"))?, 200));
    }
    let steering = list(r, "steering")?
        .iter()
        .filter(|s| s.is_object())
        .cloned()
        .collect();
    let grant = text(r.get("grant_id"))?;
    Ok(Some((
        Moment::Text(text(r.get("ts"))?.into()),
        "model",
        Whose::Grant { id: grant, safety },
        Body::Told(vec![
            ("connection", say(by)),
            ("model", say(model)),
            ("tokens_in", Field::Int(tokens_in)),
            ("tokens_out", Field::Int(tokens_out)),
            ("seconds", Field::Float(seconds)),
            ("status", Field::Int(status)),
            ("request_id", say(text(r.get("request_id"))?)),
            ("safety", Field::Bool(safety)),
            ("steering", Field::Data(Value::Array(steering))),
            ("asked", Field::Texts(texts(r, "own_steps")?)),
            ("text", say(line)),
        ]),
    )))
}

// Returns: The command check a line of the risk checker's record is.
fn check(r: &Record) -> PyResult<Said> {
    if r.is_empty() {
        return Ok(None);
    }
    let command = text(inside(r, "action", "command")?)?;
    let allowed = r.get("decision").and_then(Value::as_str) == Some("allow");
    let reason = text(r.get("reason"))?;
    let line = format!(
        "{}: {} ({})",
        if allowed { "Allowed" } else { "Refused" },
        one_line(&command),
        cut(&reason, 200)
    );
    let whose = Whose::AtWork {
        entry: text(r.get("agent"))?,
        step: String::new(),
    };
    Ok(Some((
        Moment::of(r.get("ts"))?,
        "command",
        whose,
        Body::Told(vec![
            ("allowed", Field::Bool(allowed)),
            ("command", say(cut(&command, 2000))),
            ("tool", say(words(&command).next().map_or("", basename))),
            ("reason", say(cut(&reason, 500))),
            ("text", say(line)),
        ]),
    )))
}

// Returns: The event a line of a search's (or, ``browser``, a browser's) record is.
fn web(r: &Record, browser: bool) -> PyResult<Said> {
    let is = |key: &str, word: &str| r.get(key).and_then(Value::as_str) == Some(word);
    if r.is_empty() || browser && !(is("kind", "page") && is("status", "opened")) {
        return Ok(None);
    }
    let short =
        |key: &str, n: usize| -> PyResult<String> { Ok(cut(&text(r.get(key))?, n).to_string()) };
    let (tool, line) = if browser {
        (
            "browser",
            format!("Its browser opened {}", short("url", 300)?),
        )
    } else if is("kind", "fetch") {
        (
            "fetch",
            format!(
                "Read the page {} ({})",
                short("url", 300)?,
                string(r.get("status"))?
            ),
        )
    } else {
        (
            "search",
            format!(
                "Searched the web for “{}” ({})",
                short("query", 200)?,
                string(r.get("status"))?
            ),
        )
    };
    let whose = Whose::AtWork {
        entry: String::new(),
        step: String::new(),
    };
    let fields = vec![
        ("web", Field::Bool(true)),
        ("tool", say(tool)),
        ("text", say(line)),
    ];
    Ok(Some((
        Moment::Text(text(r.get("ts"))?.into()),
        "tool",
        whose,
        Body::Told(fields),
    )))
}

impl Source {
    // Adds what line ``line`` of source ``which`` says.
    fn add(&mut self, which: usize, line: &str, helpers: &Helpers) -> PyResult<()> {
        let r = py::row(line)?.unwrap_or_default();
        let said = match which {
            0 => audit(&r, &mut self.marks)?,
            1 => request(&r)?,
            2 => check(&r)?,
            3 => match program(&r, helpers)? {
                None => None,
                Some(body) => {
                    let (entry, step) = started_by(&r)?;
                    let kind = if matches!(body, Body::Program { allowed: true, .. }) {
                        "tool"
                    } else {
                        "command"
                    };
                    Some((
                        Moment::of(r.get("ts"))?,
                        kind,
                        Whose::AtWork { entry, step },
                        body,
                    ))
                }
            },
            _ => web(&r, which == 5)?,
        };
        if let Some((at, kind, whose, body)) = said {
            self.events.push(Event {
                line: self.lines,
                epoch: at.epoch()?,
                at,
                kind,
                whose,
                body,
                asked: Asked::default(),
            });
        }
        self.lines += 1;
        Ok(())
    }

    // Reads what was added to it in run folder ``folder`` since the last look.
    // Returns: Whether anything was. Errors: Python's own, for a line that is not what Haskap writes (the
    //   next look then reads it all again).
    fn look(&mut self, which: usize, folder: &Path, helpers: &Helpers) -> PyResult<bool> {
        let mut grew = false;
        loop {
            let Some(more) = self.piece(which, folder, helpers)? else {
                return Ok(grew);
            };
            grew = true;
            if !more {
                return Ok(grew);
            }
        }
    }

    // Reads the next piece of what was added. Returns: Whether there is more after it; None for none.
    fn piece(&mut self, which: usize, folder: &Path, helpers: &Helpers) -> PyResult<Option<bool>> {
        let Look::More {
            anew,
            whole,
            rest,
            more,
            ..
        } = self.tail.look(&folder.join(SOURCES[which].1))
        else {
            return Ok(None);
        };
        if anew {
            *self = Source {
                tail: std::mem::take(&mut self.tail),
                made: self.made + 1,
                ..Source::default()
            };
        }
        self.lines -= self.loose.0;
        self.events.truncate(self.events.len() - self.loose.1);
        self.marks.truncate(self.marks.len() - self.loose.2);
        let read =
            |me: &mut Self, text: &str| lines(text).try_for_each(|l| me.add(which, l, helpers));
        let done = read(self, &whole).and_then(|()| {
            let was = (self.lines, self.events.len(), self.marks.len());
            // (A last line still being written is no line yet: counted now, its event would be taken for one
            // already given.)
            let written = match lines(&rest).last() {
                Some(last) if py::row(last)?.is_none() => &rest[..rest.len() - last.len()],
                _ => &rest,
            };
            read(self, written)?;
            self.loose = (
                self.lines - was.0,
                self.events.len() - was.1,
                self.marks.len() - was.2,
            );
            Ok(Some(more))
        });
        if done.is_err() {
            *self = Source {
                made: self.made + 1,
                ..Source::default()
            };
        }
        done
    }

    fn taken(&self) -> Taken {
        Taken {
            made: self.made,
            events: self.events.len(),
            marks: self.marks.len(),
            loose: self.loose != (0, 0, 0),
        }
    }
}

// ------------------------------------------------------------------ whose each is, and its step

// Returns: The entry runs the marks of the audit tell of, and which holds each grant.
fn runs_of(marks: &[Mark]) -> (Vec<Run>, HashMap<&str, usize>) {
    let (mut runs, mut holds) = (Vec::<Run>::new(), HashMap::new());
    for mark in marks {
        match mark {
            Mark::Began { run, grants } => {
                holds.extend(grants.iter().map(|g| (g.as_str(), runs.len())));
                runs.push(Run {
                    step: run.step.clone(),
                    entry: run.entry.clone(),
                    host: run.host.clone(),
                    point: run.point.clone(),
                    second: run.second.clone(),
                    status: String::new(),
                    ..**run
                });
            }
            Mark::Ended { step, at, status } => {
                if let Some(run) = runs
                    .iter_mut()
                    .rev()
                    .find(|x| Some(&x.step) == step.as_ref() && x.end.is_none())
                {
                    (run.end, run.status) = (*at, status.clone());
                }
            }
        }
    }
    (runs, holds)
}

// Returns: The entry run of ``entry`` (or its host) at workflow step ``step`` at work at ``t``, each where it
//   is told; else the last of ``entry``.
fn at_work(runs: &[Run], t: f64, entry: &str, step: &str) -> Option<usize> {
    let of = |x: &Run| entry.is_empty() || entry == x.entry || entry == x.host;
    let then = |x: &Run| {
        (step.is_empty() || x.step == step)
            && x.start <= t + 1.0
            && x.end.is_none_or(|end| t <= end + 1.0)
            && (!step.is_empty() || of(x))
    };
    runs.iter()
        .rposition(then)
        .or_else(|| runs.iter().rposition(of))
}

// Returns: What a program that was started, or refused for ``reason``, says in the list of events.
fn program_text(allowed: bool, command: &str, reason: &str) -> String {
    let line = one_line(command);
    if allowed {
        format!("Started {line}")
    } else {
        format!("Refused at the kernel: {line} ({})", cut(reason, 200))
    }
}

impl Event {
    // Returns: The entry run it is of.
    fn run(&self, runs: &[Run], holds: &HashMap<&str, usize>) -> Option<usize> {
        match &self.whose {
            Whose::Nobody => None,
            Whose::Step(step) => runs
                .iter()
                .rposition(|x| x.step == *step && x.start <= self.epoch + 0.001),
            Whose::Grant { id, safety } => holds.get(id.as_str()).copied().or_else(|| {
                if *safety {
                    at_work(runs, self.epoch, "", "")
                } else {
                    None
                }
            }),
            Whose::AtWork { entry, step } => at_work(runs, self.epoch, entry, step),
        }
    }

    // Gives ``put`` each of its details that is text, as it came.
    fn texts(&self, mut put: impl FnMut(&'static str, Cow<'_, str>)) {
        match &self.body {
            Body::Told(fields) | Body::Moved { fields, .. } => {
                for (k, v) in fields {
                    if let Field::Text(s) = v {
                        put(k, Cow::Borrowed(s));
                    }
                }
            }
            Body::Program {
                allowed,
                command,
                reason,
                ..
            } => {
                put("command", Cow::Borrowed(command));
                put("text", program_text(*allowed, command, reason).into());
            }
        }
    }

    // Returns: Its detail ``name`` as Event.texts gives it, None where it has none.
    fn texts_of(&self, name: &str) -> Option<String> {
        let mut found = None;
        self.texts(|k, v| {
            if k == name {
                found = Some(v.into_owned());
            }
        });
        found
    }

    // Returns: Its detail ``name`` as text, or "".
    fn text(&self, name: &str) -> &str {
        match &self.body {
            Body::Told(fields) => fields
                .iter()
                .find_map(|(k, v)| match v {
                    Field::Text(s) if *k == name => Some(&**s),
                    _ => None,
                })
                .unwrap_or(""),
            _ => "",
        }
    }

    // Returns: Whether it is a program that a command started, told beside that command.
    fn is_a_start(&self) -> bool {
        match &self.body {
            Body::Program { allowed, .. } => *allowed,
            _ => self.text("text").starts_with("Started "),
        }
    }

    // Returns: Its detail ``name`` as a whole number, or 0.
    fn number(&self, name: &str) -> Number {
        let Body::Told(fields) = &self.body else {
            return 0.into();
        };
        let found = fields.iter().find_map(|(k, v)| match v {
            Field::Int(n) if *k == name => Some(n.clone()),
            _ => None,
        });
        found.unwrap_or_else(|| 0.into())
    }

    // Returns: The workflow step it is of, "" for none: its own word for it, else the step of ``run``, its entry run.
    fn node<'a>(&'a self, run: Option<&'a Run>) -> &'a str {
        let (Body::Told(fields) | Body::Moved { fields, .. }) = &self.body else {
            return run.map_or("", |r| &r.step);
        };
        let own = fields.iter().find_map(|(k, v)| match v {
            Field::Text(s) if *k == "node" => Some(&**s),
            _ => None,
        });
        own.unwrap_or_else(|| run.map_or("", |r| &r.step))
    }

    fn is(&self, name: &str) -> bool {
        matches!(&self.body, Body::Told(f) if f.iter().any(|(k, v)| *k == name && matches!(v, Field::Bool(true))))
    }

    // Returns: What a rule reads of it, for an entry run whose second connection it is on when ``second``.
    fn seen(&self, second: bool) -> Seen<'_> {
        let mut seen = Seen {
            kind: self.kind,
            second,
            ..Seen::default()
        };
        match &self.body {
            Body::Program {
                allowed,
                tool,
                command,
                reason,
            } => {
                (seen.tool, seen.text) = (
                    tool,
                    match (command.is_empty(), allowed) {
                        (false, _) => Cow::Borrowed(&**command),
                        (true, true) => "Started ".into(),
                        (true, false) => {
                            format!("Refused at the kernel:  ({})", cut(reason, 200)).into()
                        }
                    },
                );
            }
            Body::Told(fields) => {
                let command = self.text("command");
                seen.text = if command.is_empty() {
                    self.text("text")
                } else {
                    command
                }
                .into();
                (seen.tool, seen.path, seen.step) =
                    (self.text("tool"), self.text("path"), self.text("step"));
                (seen.log, seen.web) = (self.is("log"), self.is("web"));
                seen.asked = fields
                    .iter()
                    .find_map(|(k, v)| match v {
                        Field::Texts(all) if *k == "asked" => Some(all.as_slice()),
                        _ => None,
                    })
                    .unwrap_or(&[]);
            }
            Body::Moved { .. } => {}
        }
        seen
    }

    // Returns: Whether it is a request on the second connection of ``run``.
    fn second(&self, run: Option<&Run>) -> bool {
        matches!((&self.whose, run), (Whose::Grant { id, .. }, Some(run)) if run.second.contains(id))
    }

    // Returns: What a step given to another model says, in the reader's language where ``said`` can; "" for any other
    //   event.
    fn told(&self, said: &Bound<'_, PyAny>) -> PyResult<String> {
        let Body::Moved { say, words, .. } = &self.body else {
            return Ok(String::new());
        };
        let told: String = match say {
            Some(s) => py::str_of(&said.call1((py::object(said.py(), s)?,))?)?,
            None => String::new(),
        };
        Ok(cut(if told.is_empty() { words } else { &told }, 900).to_string())
    }

    // Gives ``put`` each detail of it as it is told, its name first; one that comes again stands in for the one
    //   before. ``told`` is what told() gives, ``shown`` what stands in for the details that hold a part of a private key.
    fn each<'a, E>(
        &'a self,
        src: &str,
        run: Option<&'a Run>,
        own: &'a str,
        told: &'a str,
        shown: &'a [(&'static str, String)],
        mut put: impl FnMut(&'static str, Part<'a>) -> Result<(), E>,
    ) -> Result<(), E> {
        let mut put = |k: &'static str, part| match shown.iter().find(|(name, _)| *name == k) {
            Some((_, text)) => put(k, Part::Text(Cow::Borrowed(text))),
            None => put(k, part),
        };
        put("id", Part::Word(format!("{src}:{}", self.line).into()))?;
        put("at", Part::Text(self.at.iso().into()))?;
        put("kind", Part::Word(self.kind.into()))?;
        let mut placed = false;
        match &self.body {
            Body::Told(fields) | Body::Moved { fields, .. } => {
                for (k, v) in fields {
                    placed |= *k == "node";
                    put(k, Part::Own(v))?;
                }
                if matches!(self.body, Body::Moved { .. }) {
                    put("text", Part::Text(told.into()))?;
                }
            }
            Body::Program {
                allowed,
                tool,
                command,
                reason,
            } => {
                if !allowed {
                    put("allowed", Part::Bool(false))?;
                    put("reason", Part::Text((&**reason).into()))?;
                }
                put("tool", Part::Text((&**tool).into()))?;
                put("command", Part::Text((&**command).into()))?;
                let text = program_text(*allowed, command, reason);
                put("text", Part::Text(text.into()))?;
            }
        }
        if self.kind == "model" {
            put("second", Part::Bool(self.second(run)))?;
        }
        if !placed {
            let (step, entry) = run.map_or(("", ""), |r| (&r.step, &r.entry));
            put("node", Part::Text(step.into()))?;
            put("entry", Part::Text(entry.into()))?;
        }
        put("own_step", Part::Text(own.into()))
    }

    // Returns: It as Python gives it.
    fn object<'py>(
        &self,
        py: Python<'py>,
        src: &str,
        run: Option<&Run>,
        own: &str,
        shown: &[(&'static str, String)],
        said: &Bound<'py, PyAny>,
    ) -> PyResult<Bound<'py, PyDict>> {
        let out = PyDict::new(py);
        let told = self.told(said)?;
        self.each(src, run, own, &told, shown, |k, v| {
            out.set_item(k, v.object(py)?)
        })?;
        Ok(out)
    }
}

// One line of what a step is doing now: a model asked, however many times in a row, or another event as it is.
enum Doing {
    Asked {
        model: Box<str>,
        times: usize,
        tokens_in: Number,
        tokens_out: Number,
        refused: bool,
    },
    // Which event in order.
    Told(usize),
}

// What each workflow step did last, as far as the events were gone through.
#[derive(Default)]
struct Did {
    events: usize,
    lines: IndexMap<Box<str>, VecDeque<Doing>>,
    used: IndexMap<Box<str>, Box<str>>,
}

// How many of those lines are given of a step.
const DOING: usize = 5;

impl Doing {
    // Returns: It as Python gives it; ``told`` gives an event in order, its entry run and what is shown of it.
    fn object<'py, 'a>(
        &self,
        py: Python<'py>,
        said: &Bound<'py, PyAny>,
        told: impl Fn(usize) -> (&'a Event, Option<&'a Run>, &'a [(&'static str, String)]),
    ) -> PyResult<Bound<'py, PyDict>> {
        let out = PyDict::new(py);
        match self {
            Doing::Asked {
                model,
                times,
                tokens_in,
                tokens_out,
                refused,
            } => {
                out.set_item("model", &**model)?;
                out.set_item("n", times)?;
                out.set_item("tin", py::object(py, &Value::Number(tokens_in.clone()))?)?;
                out.set_item("tout", py::object(py, &Value::Number(tokens_out.clone()))?)?;
                out.set_item("refused", refused)?;
            }
            Doing::Told(n) => {
                let (ev, run, shown) = told(*n);
                let whole = ev.object(py, "", run, "", shown, said)?;
                out.set_item("text", whole.get_item("text")?)?;
            }
        }
        Ok(out)
    }
}

// How far back the events before a key's last line are gone over for more of it.
const BEFORE: usize = 10_000;

impl Keys {
    // Goes on over what ``f`` holds of ``sources``.
    fn follow(&mut self, sources: &[Source; 6], f: &Followed) {
        let nth = |n: usize| {
            let ((s, i), run) = (f.order[n], f.run[n]);
            let ev = &sources[usize::from(s)].events[i as usize];
            (ev, ev.node(run.map(|r| &f.runs[r as usize])))
        };
        for n in self.events..f.order.len() {
            let (ev, node) = nth(n);
            ev.texts(|name, text| {
                // (Most of them: no key has begun, and none is spoken of.)
                let is_named = private_key::is_named(text.as_bytes());
                if !is_named && self.open.is_empty() {
                    return;
                }
                let of = (Box::from(node), name);
                let mut open = self.open.remove(&of);
                let (shown, ends) = private_key::next(&mut open, text.as_bytes());
                if let Some(open) = open {
                    self.open.insert(of, open);
                }
                if let Some(shown) = shown {
                    self.show(n, name, &shown);
                }
                let Some(before) = ends else { return };
                // What came before it, where the key's first line was not there.
                let (mut first, mut last) = (true, None);
                for n in (n.saturating_sub(BEFORE)..n).rev() {
                    let (ev, of) = nth(n);
                    let Some(text) = ev.texts_of(name).filter(|_| of == node) else {
                        continue;
                    };
                    let Some((at, is_sure)) = private_key::led_up(text.as_bytes(), &before, first)
                    else {
                        break;
                    };
                    first = false;
                    let shown = [&text.as_bytes()[..at], private_key::MARK.as_bytes()].concat();
                    if !is_sure {
                        last = Some((n, shown));
                        continue;
                    }
                    if let Some((n, shown)) = last.take() {
                        self.show(n, name, &shown);
                    }
                    self.show(n, name, &shown);
                    if at > 0 {
                        break;
                    }
                }
            });
        }
        self.events = f.order.len();
    }

    // Returns: What is shown of event ``n`` in the place of what it says.
    fn of(&self, n: usize) -> &[(&'static str, String)] {
        self.shown.get(&n).map_or(&[], |all| all)
    }

    // Has detail ``name`` of event ``n`` shown as ``text``.
    fn show(&mut self, n: usize, name: &'static str, text: &[u8]) {
        let text = String::from_utf8_lossy(text).into_owned();
        let all = self.shown.entry(n).or_default();
        all.retain(|(k, _)| *k != name);
        all.push((name, text));
    }
}

impl Did {
    // Goes on over what ``f`` holds of ``sources``.
    fn follow(&mut self, sources: &[Source; 6], f: &Followed) -> PyResult<()> {
        for (n, ((s, i), run)) in { f.order.iter().zip(&f.run).enumerate() }.skip(self.events) {
            let ev = &sources[usize::from(*s)].events[*i as usize];
            let node = ev.node(run.map(|r| &f.runs[r as usize]));
            let moved = matches!(ev.body, Body::Moved { .. });
            let shown = ["model", "tool", "command", "file", "note", "check"].contains(&ev.kind);
            if node.is_empty() || !(shown || moved) {
                continue;
            }
            let tool = match &ev.body {
                Body::Program { tool, .. } => tool,
                _ => ev.text("tool"),
            };
            if ev.kind == "tool" && !tool.is_empty() {
                match self.used.get_mut(node) {
                    Some(was) if **was == *tool => {}
                    Some(was) => *was = tool.into(),
                    None => drop(self.used.insert(node.into(), tool.into())),
                }
            }
            if !self.lines.contains_key(node) {
                self.lines.insert(node.into(), VecDeque::new());
            }
            let lines = &mut self.lines[node];
            if ev.kind != "model" || ev.is("safety") {
                lines.push_back(Doing::Told(n));
            } else {
                let model = ev.text("model");
                let name = model.split_once('/').map_or(model, |(_, name)| name);
                let (more_in, more_out) = (ev.number("tokens_in"), ev.number("tokens_out"));
                let bad = ev.number("status").as_f64().is_some_and(|s| s >= 400.0);
                match lines.back_mut() {
                    Some(Doing::Asked {
                        model,
                        times,
                        tokens_in,
                        tokens_out,
                        refused,
                    }) if **model == *name => {
                        *times += 1;
                        *tokens_in = py::sum(&[tokens_in.clone(), more_in])?;
                        *tokens_out = py::sum(&[tokens_out.clone(), more_out])?;
                        *refused = bad;
                    }
                    _ => lines.push_back(Doing::Asked {
                        model: name.into(),
                        times: 1,
                        tokens_in: more_in,
                        tokens_out: more_out,
                        refused: bad,
                    }),
                }
            }
            if lines.len() > DOING {
                lines.pop_front();
            }
        }
        self.events = f.order.len();
        Ok(())
    }
}

impl Records {
    // Reads what was added to run folder ``folder``'s records. Returns: Whether anything was.
    fn look(&mut self, folder: &Path, helpers: &Helpers) -> PyResult<bool> {
        let mut grew = false;
        for (which, source) in self.sources.iter_mut().enumerate() {
            grew |= source.look(which, folder, helpers)?;
        }
        Ok(grew)
    }

    // Works out whose each event is and its step, unless nothing it rests on changed. ``graph`` gives an entry
    //   point's graph, or None.
    fn follow(&mut self, py: Python<'_>, grew: bool, graph: &Bound<'_, PyAny>) -> PyResult<()> {
        let (runs, holds) = runs_of(&self.sources[0].marks);
        let graphs = runs.iter().map(|r| -> PyResult<Option<Py<Graph>>> {
            Ok(graph.call1((&r.entry, &r.point))?.extract()?)
        });
        let graphs = graphs.collect::<PyResult<Vec<_>>>()?;
        let ids: Vec<_> = graphs
            .iter()
            .map(|g| g.as_ref().map(|g| g.get().id))
            .collect();
        if !grew && self.followed.as_ref().is_some_and(|f| f.graphs == ids) {
            return Ok(());
        }
        let now = std::array::from_fn(|s| self.sources[s].taken());
        // (Until it is whole, there is none: a rule's pattern can fail.)
        let mut f = self
            .followed
            .take()
            .filter(|f| f.graphs == ids && f.goes_on(&now));
        let mut found = self.in_order(f.as_ref().map(|f| &f.of), &runs, &holds);
        // (One that came late is put where it belongs, among those before.)
        let late = |f: &Followed| {
            let first = found.first();
            first.is_some_and(|x| x.0.total_cmp(&f.last).is_le())
        };
        if f.as_ref().is_some_and(late) {
            f = None;
            found = self.in_order(None, &runs, &holds);
        }
        let mut f = f.unwrap_or_else(|| Followed {
            order: Vec::new(),
            run: Vec::new(),
            own: Vec::new(),
            places: { graphs.into_iter() }
                .map(|g| g.map(|g| Place::new(Arc::new(g))))
                .collect(),
            runs,
            graphs: ids,
            of: now,
            last: f64::NEG_INFINITY,
            did: Did::default(),
            keys: Keys::default(),
        });
        for (_, s, i, _, run) in &found {
            let ev = &mut self.sources[*s].events[*i];
            let place = run.and_then(|r| f.places[r].as_mut());
            let own = match (place, ev.kind) {
                (None, _) | (_, "check" | "control") => None,
                (Some(place), "step") => {
                    let state = ev.text("state");
                    if matches!(state, "completed" | "failed" | "stopped") {
                        place.end(state);
                    }
                    None
                }
                (Some(place), "note") => place.current.map(|s| s as u32),
                (Some(place), _) => {
                    let mut asked = std::mem::take(&mut ev.asked);
                    let second = ev.second(run.map(|r| &f.runs[r]));
                    let step = place.take(py, &ev.seen(second), &mut asked)?;
                    ev.asked = asked;
                    step.map(|s| s as u32)
                }
            };
            f.order.push((*s as u8, *i as u32));
            f.run.push(run.map(|r| r as u32));
            f.own.push(own);
        }
        f.last = found.last().map_or(f.last, |x| x.0);
        f.of = now;
        let mut keys = std::mem::take(&mut f.keys);
        keys.follow(&self.sources, &f);
        f.keys = keys;
        self.followed = Some(f);
        Ok(())
    }

    // Returns: The events that are not in ``of`` yet, in order: when, the source and the place in it, the line, and the
    //   entry run of each.
    fn in_order(
        &self,
        of: Option<&[Taken; 6]>,
        runs: &[Run],
        holds: &HashMap<&str, usize>,
    ) -> Vec<(f64, usize, usize, usize, Option<usize>)> {
        let mut found: Vec<_> = { self.sources.iter().enumerate() }
            .flat_map(|(s, source)| {
                let events = source.events.iter().enumerate();
                let new = events.skip(of.map_or(0, |of| of[s].events));
                new.map(move |(i, ev)| (ev.epoch, s, i, ev.line, ev.run(runs, holds)))
            })
            .collect();
        // (Of two at one moment, by their ids as text: "exec:10" is before "exec:2".)
        found.sort_by(|a, b| {
            a.0.total_cmp(&b.0).then_with(|| {
                SOURCES[a.1]
                    .0
                    .cmp(SOURCES[b.1].0)
                    .then_with(|| a.3.to_string().cmp(&b.3.to_string()))
            })
        });
        found
    }

    // Returns: How many lines of each source ``of`` names.
    fn lines(of: &HashMap<String, usize>) -> [usize; 6] {
        std::array::from_fn(|s| of.get(SOURCES[s].0).copied().unwrap_or(0))
    }

    // Returns: Event ``n`` in order: its source, itself, its entry run and the step of that one's own graph.
    fn nth(&self, n: usize) -> Nth<'_> {
        let f = self.followed.as_ref().expect("the records were followed");
        let (s, i) = f.order[n];
        let run = f.run[n].map(|r| r as usize);
        let place = run.and_then(|r| f.places[r].as_ref());
        let own = f.own[n]
            .zip(place)
            .map_or("", |(step, p)| &p.graph.get().steps[step as usize]);
        let s = usize::from(s);
        let ev = &self.sources[s].events[i as usize];
        (SOURCES[s].0, ev, run.map(|r| &f.runs[r]), own)
    }

    // Returns: What is shown of event ``n`` in order in the place of what it says.
    fn shown(&self, n: usize) -> &[(&'static str, String)] {
        let f = self.followed.as_ref().expect("the records were followed");
        f.keys.of(n)
    }

    // Returns: Every event, oldest first: its place in order, and what Records.nth gives.
    fn found(&self) -> impl DoubleEndedIterator<Item = (usize, Nth<'_>)> {
        let f = self.followed.as_ref().expect("the records were followed");
        (0..f.order.len()).map(|n| (n, self.nth(n)))
    }

    // Returns: Which events are of the lines ``from`` to ``to`` of the sources, in order.
    fn within(&self, from: [usize; 6], to: [usize; 6]) -> impl DoubleEndedIterator<Item = usize> {
        let f = self.followed.as_ref().expect("the records were followed");
        let all = f.order.iter().enumerate();
        all.filter_map(move |(n, (s, i))| {
            let s = usize::from(*s);
            let line = self.sources[s].events[*i as usize].line;
            (from[s]..to[s]).contains(&line).then_some(n)
        })
    }

    // Returns: {"events" (those ``want`` names, in order), "early" (for Newest: the noted ones before them), "steps",
    //   "counts" (the lines read of each source, or as far as these are given a part at a time), "given" (how many of
    //   that are given now, where there are more of them; else 0), "more" (whether there is anything left)}.
    fn answer<'py>(
        &self,
        py: Python<'py>,
        want: &Want<'_>,
        said: &Bound<'py, PyAny>,
    ) -> PyResult<Bound<'py, PyDict>> {
        let (out, steps, counts) = (PyDict::new(py), PyDict::new(py), PyDict::new(py));
        let noted = |n: &usize| NOTED.contains(&self.nth(*n).1.kind);
        let all = std::array::from_fn(|s| self.sources[s].lines);
        let (mut early, mut to, mut before) = (Vec::new(), all, 0);
        let (events, left): (Vec<_>, _) = match want {
            Want::Steps | Want::Now => (Vec::new(), false),
            Want::Events(None) => (self.within([0; 6], all).collect(), false),
            Want::Notes => (self.within([0; 6], all).filter(noted).collect(), false),
            Want::Events(Some(since)) => {
                // (What came meanwhile is not among those being given: it can be of an earlier time than the last of
                // them.)
                (to, before) = (since.to.as_ref().map_or(all, Self::lines), since.given);
                let new = self.within(Self::lines(&since.from), to).skip(before);
                let mut some: Vec<_> = new.take(MAX_EVENTS + 1).collect();
                let left = some.len() > MAX_EVENTS;
                some.truncate(MAX_EVENTS);
                (some, left)
            }
            Want::Newest => {
                let mut some: Vec<_> = self.within([0; 6], all).collect();
                let last = some.split_off(some.len().saturating_sub(MAX_EVENTS));
                let left = !some.is_empty();
                early = some.into_iter().filter(noted).collect();
                (last, left)
            }
        };
        let objects = |which: &[usize]| -> PyResult<Bound<'py, PyList>> {
            let all = PyList::empty(py);
            for n in which {
                let (src, ev, run, own) = self.nth(*n);
                all.append(ev.object(py, src, run, own, self.shown(*n), said)?)?;
            }
            Ok(all)
        };
        for (s, (name, _)) in SOURCES.iter().enumerate() {
            counts.set_item(name, to[s])?;
        }
        let f = self.followed.as_ref().expect("the records were followed");
        for (run, place) in f.runs.iter().zip(&f.places) {
            let (own, rounds, step) = (PyDict::new(py), PyDict::new(py), PyDict::new(py));
            let mut current = "";
            if let Some(p) = place {
                let names = &p.graph.get().steps;
                current = p.current.map_or("", |s| &names[s]);
                for (s, name) in names.iter().enumerate() {
                    own.set_item(name, p.states[s])?;
                    if p.rounds[s] > 0 {
                        rounds.set_item(name, p.rounds[s])?;
                    }
                }
            }
            step.set_item("entry", &run.entry)?;
            step.set_item("entry_point", &run.point)?;
            let ended = if run.status.is_empty() {
                "completed"
            } else {
                &run.status
            };
            step.set_item("state", if run.end.is_none() { "working" } else { ended })?;
            step.set_item("own", own)?;
            step.set_item("current", current)?;
            step.set_item("rounds", rounds)?;
            steps.set_item(&run.step, step)?;
        }
        out.set_item("events", objects(&events)?)?;
        out.set_item("early", objects(&early)?)?;
        out.set_item("steps", steps)?;
        out.set_item("counts", counts)?;
        out.set_item("given", if left { before + events.len() } else { 0 })?;
        let new = { self.sources.iter().zip(to) }.any(|(source, to)| source.lines > to);
        out.set_item("more", left || new)?;
        Ok(out)
    }

    // Returns: The events before the last ``given`` of the lines ``upto`` of the sources, MAX_OLDER of them at most, as
    //   a JSON list in order, their texts cleaned of secrets by ``clean``; and how many are given now (0: all are).
    fn older(
        &mut self,
        py: Python<'_>,
        upto: &HashMap<String, usize>,
        given: usize,
        said: &Bound<'_, PyAny>,
        clean: Option<&Redactor>,
    ) -> PyResult<(Vec<u8>, usize)> {
        let back = self.within([0; 6], Self::lines(upto)).rev().skip(given);
        let mut some: Vec<_> = back.take(MAX_OLDER + 1).collect();
        let left = some.len() > MAX_OLDER;
        some.truncate(MAX_OLDER);
        some.reverse();
        let told = some.iter().map(|n| Ok((*n, self.nth(*n).1.told(said)?)));
        let told = told.collect::<PyResult<Vec<_>>>()?;
        let given = if left { given + told.len() } else { 0 };
        // (Other work of Haskap's goes on while they are written.)
        let me = &mut *self;
        let text = py.detach(|| -> serde_json::Result<_> {
            let mut out = Vec::with_capacity(told.len() * 512);
            put_list(&mut out, &told, |out, (n, told)| {
                let (src, ev, run, own) = me.nth(*n);
                let mut next = b'{';
                ev.each(src, run, own, told, me.shown(*n), |k, v| {
                    out.push(next);
                    next = b',';
                    serde_json::to_writer(&mut *out, k)?;
                    out.push(b':');
                    v.json(out, clean)
                })?;
                out.push(b'}');
                Ok(())
            })?;
            Ok(out)
        });
        let text = text.map_err(|e| PyValueError::new_err(e.to_string()))?;
        Ok((text, given))
    }
}

impl Records {
    // Puts in ``out`` what each workflow step is doing: "doing" ({step: its last lines, DOING at most: {"text"}, or for
    //   requests to one model in a row {"model", "n", "tin", "tout", "refused" (the last one was)}}) and "used" ({step:
    //   the tool it used last}).
    fn doing<'py>(&mut self, out: &Bound<'py, PyDict>, said: &Bound<'py, PyAny>) -> PyResult<()> {
        let py = out.py();
        let f = self.followed.as_mut().expect("the records were followed");
        // (Taken out while it goes on: one that failed is begun anew.)
        let mut did = std::mem::take(&mut f.did);
        did.follow(&self.sources, f)?;
        let told = |n: usize| {
            let (s, i) = f.order[n];
            let ev = &self.sources[usize::from(s)].events[i as usize];
            (ev, f.run[n].map(|r| &f.runs[r as usize]), f.keys.of(n))
        };
        let all = PyDict::new(py);
        for (node, lines) in &did.lines {
            let lines = lines.iter().map(|x| x.object(py, said, told));
            all.set_item(&**node, lines.collect::<PyResult<Vec<_>>>()?)?;
        }
        out.set_item("doing", all)?;
        let used = PyDict::new(py);
        for (node, tool) in &did.used {
            used.set_item(&**node, &**tool)?;
        }
        out.set_item("used", used)?;
        f.did = did;
        Ok(())
    }
}

// Which events are asked for: those of each source from line ``from`` on, up to line ``to`` where they are being given a
//   part at a time, the first ``given`` of them given already. (They are given by their time, and a line can be written
//   late: how far each source was read when the first part was given says which they are, not the last one given.)
#[derive(FromPyObject)]
#[pyo3(from_item_all)]
pub struct Since {
    from: HashMap<String, usize>,
    to: Option<HashMap<String, usize>>,
    given: usize,
}

// What is asked of a run's records.
pub enum Want<'a> {
    // Every event, or the next of these, MAX_EVENTS at most.
    Events(Option<&'a Since>),
    // The last MAX_EVENTS of them, and of those before only the noted ones.
    Newest,
    // Every noted one.
    Notes,
    // Where each entry run is alone.
    Steps,
    // That, and what each step is doing now.
    Now,
}

// The records read, of the runs looked at last (the latest last), each with a lock of its own.
static READ: Kept<Records> = Kept::new(KEPT_RUNS);

// Returns: What ``go`` gives of run folder ``folder``'s records, read and followed as far as they go now. ``graph`` is
//   Python's: an entry point's graph.
fn with_records<T>(
    folder: &Path,
    helpers: &Helpers,
    graph: &Bound<'_, PyAny>,
    go: impl FnOnce(&mut Records) -> PyResult<T>,
) -> PyResult<T> {
    let py = graph.py();
    let records = READ.of(py, folder);
    let mut records = records
        .lock_py_attached(py)
        .unwrap_or_else(|e| e.into_inner());
    let me: &mut Records = &mut records;
    // (Other work of Haskap's goes on while the files are read.)
    let grew = py.detach(|| me.look(folder, helpers));
    let grew = grew.inspect_err(|_| me.followed = None)?;
    me.follow(py, grew, graph)?;
    go(me)
}

// Returns: What Records.answer gives of run folder ``folder``, or for ``want`` Now also what Records.doing puts there.
//   ``said`` is Python's: a saying in words.
pub fn read<'py>(
    folder: &Path,
    want: &Want<'_>,
    helpers: &Helpers,
    graph: &Bound<'py, PyAny>,
    said: &Bound<'py, PyAny>,
) -> PyResult<Bound<'py, PyDict>> {
    with_records(folder, helpers, graph, |me| {
        let out = me.answer(said.py(), want, said)?;
        if matches!(want, Want::Now) {
            me.doing(&out, said)?;
        }
        Ok(out)
    })
}

// Returns: The last ``most`` commands and tool calls of the workflow steps ``nodes`` in run folder ``folder``, oldest
//   first: what a command itself started is left out, unless there is nothing else.
pub fn did<'py>(
    py: Python<'py>,
    folder: &Path,
    nodes: &[String],
    most: usize,
    helpers: &Helpers,
    graph: &Bound<'py, PyAny>,
    said: &Bound<'py, PyAny>,
) -> PyResult<Vec<Bound<'py, PyDict>>> {
    with_records(folder, helpers, graph, |me| {
        let mine = || {
            me.found().rev().filter(|(_, (_, ev, run, _))| {
                matches!(ev.kind, "command" | "tool") && nodes.iter().any(|n| n == ev.node(*run))
            })
        };
        let mut last: Vec<_> = mine().filter(|x| !x.1.1.is_a_start()).take(most).collect();
        if last.is_empty() {
            last = mine().take(most).collect();
        }
        let each = last.into_iter().rev();
        each.map(|(n, (src, ev, run, own))| ev.object(py, src, run, own, me.shown(n), said))
            .collect()
    })
}

// How a workflow step at work goes: how often it began, when it last began and when it last did anything (in seconds),
// and the more of its model requests and its commands since it began.
#[derive(IntoPyObject, Default)]
pub struct Going {
    began: usize,
    since: f64,
    last: f64,
    asked: usize,
}

// Returns: (the steps of run folder ``folder``, as Records.answer gives them; how each of them goes that is at work and
//   has done something).
pub fn going<'py>(
    py: Python<'py>,
    folder: &Path,
    helpers: &Helpers,
    graph: &Bound<'py, PyAny>,
    said: &Bound<'py, PyAny>,
) -> PyResult<(Bound<'py, PyAny>, HashMap<String, Going>)> {
    with_records(folder, helpers, graph, |me| {
        let steps = me
            .answer(py, &Want::Steps, said)?
            .as_any()
            .get_item("steps")?;
        let mut how: HashMap<&str, (Going, [usize; 2])> = HashMap::new();
        for (_, (_, ev, run, _)) in me.found() {
            let (at, node) = (ev.at.iso(), ev.node(run));
            let step = steps.cast::<PyDict>()?.get_item(node)?;
            let state = step.map(|s| s.get_item("state")).transpose()?;
            if at.is_empty() || !state.is_some_and(|s| s.eq("working").unwrap_or(false)) {
                continue;
            }
            let at = py::epoch(&at)?;
            let new = !how.contains_key(node);
            let (go, counts) = how.entry(node).or_default();
            if ev.kind == "step" && ev.text("state") == "working" {
                go.began += 1;
                (go.since, *counts) = (at, [0, 0]);
            } else if new {
                go.since = at;
            }
            go.last = at;
            match ev.kind {
                "model" => counts[0] += 1,
                "command" => counts[1] += 1,
                _ => {}
            }
            go.asked = counts[0].max(counts[1]);
        }
        let how = how.into_iter().map(|(k, (go, _))| (k.into(), go));
        Ok((steps, how.collect()))
    })
}

// Returns: What Records.older gives of run folder ``folder``.
pub fn older(
    folder: &Path,
    (upto, given): (&HashMap<String, usize>, usize),
    helpers: &Helpers,
    graph: &Bound<'_, PyAny>,
    said: &Bound<'_, PyAny>,
    clean: Option<&Redactor>,
) -> PyResult<(Vec<u8>, usize)> {
    with_records(folder, helpers, graph, |me| {
        me.older(said.py(), upto, given, said, clean)
    })
}

// Returns: What plan step ``step`` started, of the whole lines ``data`` of a record of programs: (when, the event
//   a rule reads) each.
pub fn programs<'py>(
    py: Python<'py>,
    data: &[u8],
    step: &str,
    helpers: &Helpers,
) -> PyResult<Vec<(Bound<'py, PyAny>, Bound<'py, PyDict>)>> {
    let mut out = Vec::new();
    for line in data
        .split(|b| matches!(b, b'\n' | b'\r'))
        .filter_map(|l| std::str::from_utf8(l).ok())
    {
        let Some(r) = py::row(line)? else { continue };
        if started_by(&r)?.1 != step {
            continue;
        }
        let Some(Body::Program {
            allowed,
            tool,
            command,
            ..
        }) = program(&r, helpers)?
        else {
            continue;
        };
        let ev = PyDict::new(py);
        ev.set_item("kind", if allowed { "tool" } else { "command" })?;
        if !allowed {
            ev.set_item("allowed", false)?;
        }
        ev.set_item("tool", &*tool)?;
        ev.set_item("command", &*command)?;
        out.push((py::object(py, r.get("ts").unwrap_or(&Value::Null))?, ev));
    }
    Ok(out)
}

#[cfg(test)]
mod tests {
    use super::*;

    #[test]
    fn haskaps_own_helpers_are_told_from_the_agents_programs() {
        let h = Helpers {
            folder: "/h/injail/".into(),
            native: vec!["/h/bin/haskap-helper".into()],
        };
        let ran =
            |line: &[&str]| h.started(&line.iter().map(ToString::to_string).collect::<Vec<_>>());
        assert!(
            ran(&["/h/injail/meter_hook.py"]) && ran(&["python3", "-I", "/h/injail/x.py", "a"])
        );
        assert!(
            ran(&["/h/bin/haskap-helper", "/h/injail/x.py"])
                && ran(&["/bin/sh", "-c", "python3 -I /h/injail/x.py b"])
        );
        assert!(
            !ran(&["sh", "-c", "/h/injail/x.py; rm a"])
                && !ran(&["/h/injail/../x"])
                && !ran(&["ls"])
                && !ran(&[])
        );
    }

    #[test]
    fn numbers_and_lines_read_as_python_writes_them() {
        assert_eq!(
            [
                thousands(&0.into()),
                thousands(&999.into()),
                thousands(&1000.into()),
                thousands(&(-1234567).into()),
                thousands(&"10000000000000000000000000".parse().unwrap())
            ],
            [
                "0",
                "999",
                "1,000",
                "-1,234,567",
                "10,000,000,000,000,000,000,000,000"
            ]
        );
        assert_eq!(one_line(" a\n b "), "a b");
        assert_eq!(one_line(&"é".repeat(201)).chars().count(), 200);
    }
}
