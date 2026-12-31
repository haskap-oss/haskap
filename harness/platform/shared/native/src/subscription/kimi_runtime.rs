// harness/platform/shared/native/src/subscription/kimi_runtime.rs
// Purpose: What the Kimi Code CLI says in ACP mode, line by line, and what comes of it: permissions answered, a turn
//   followed to its end from the CLI's updates and its own record of the session, requests and tokens counted, the tools
//   and searches it used checked, the answer read, and what a failed turn was. Starting the CLI, its sandbox, its pipes and
//   the threads that read them are Python (harness/subscription/kimi_runtime.py), as are the callbacks called from here.
// Used by: harness/subscription/kimi_runtime.py, through harness/platform/shared/native/src/lib.rs.

use std::borrow::Cow;
use std::collections::{BTreeSet, HashMap, HashSet, VecDeque};
use std::ffi::OsString;
use std::io::{Read, Seek, SeekFrom};
use std::path::{Path, PathBuf};
use std::sync::LazyLock;
use std::time::Instant;

use memchr::memmem;
use pyo3::exceptions::{PyIndexError, PyTypeError, PyValueError};
use pyo3::intern;
use pyo3::prelude::*;
use pyo3::types::{PyBytes, PyDict, PyInt, PyList, PyString, PyTuple};
use regex::Regex;
use serde::Deserialize;

use crate::data::{Any, Dict, as_dict, dict, int, is, items, string, text};
use crate::py::{Text, dumps, get, loads};
use crate::subscription::classify::{
    AMBIGUOUS, AUTH, BOUND, Failure, REFUSED, ROLE, idle_failure, near, number,
};
use crate::subscription::idle_bound::{self, Watch};
use crate::subscription::search_cap::{self, Allowance, Stopped, stopped_item, whole_cap};
use crate::subscription::search_gate::{self, Search, locked};
use crate::subscription::{
    Keyed, among, answer_text, ask, byte_lines, dict_at, first, haskaps, is_number, length,
    or_else, or_empty, pattern, say, schema, seconds, soft, strip, there, wait,
};

const MCP_SERVER: &str = "haskap";
// How the CLI names a tool of Haskap's server.
const TOOL_PREFIX: &str = "mcp__haskap__";
// The CLI's own web search.
const SEARCH_TOOL: &str = "WebSearch";
const UNASKED: &str = "a search ran without asking Haskap's search hook";

// ---- the role

// Returns: The agent file the CLI reads the role ``instructions`` from: Haskap's tools only, and the CLI's WebSearch when
//   ``search`` is granted. (A placeholder of the CLI's own in the text is kept from being filled in.)
#[pyfunction]
fn agent_file(py: Python<'_>, instructions: Text, search: bool) -> PyResult<Text> {
    static PLACEHOLDER: LazyLock<Regex> =
        LazyLock::new(|| Regex::new(r"\$\{([A-Za-z_][A-Za-z0-9_]*)\}").expect("a pattern"));
    let asked = strip(&instructions);
    let found = soft(&asked);
    let mut body = Text::default();
    let mut from = 0;
    for one in PLACEHOLDER.find_iter(&found) {
        body.push(&asked.as_ref()[from..=one.start()]);
        body.push("\u{2060}");
        from = one.start() + 1;
    }
    body.push(&asked.as_ref()[from..]);
    if body.is("") {
        body = "Follow the instructions in the message.".into();
    }
    let mut tools = vec![format!("{TOOL_PREFIX}*")];
    if search {
        tools.push(SEARCH_TOOL.into());
    }
    let tools: Text = dumps(&tools.into_pyobject(py)?.into_any())?.extract()?;
    Ok(say!(
        "---\nname: agent\ndescription: A Haskap role, with Haskap's tools only\noverride: true\ntools: ",
        tools,
        "\nsubagents: []\n---\n",
        body,
        "\n"
    ))
}

// Returns: The models the account lists for a session as ``opened``, and which of them ``model`` is (None: none of them, or
//   more than one).
#[pyfunction]
fn listed<'py>(model: Text, opened: &Any<'py>) -> PyResult<(Vec<Text>, Option<Text>)> {
    let mut values = Vec::new();
    for option in items(&get(&or_empty(opened.clone())?, "configOptions")?)? {
        if is(&get(&option, "id")?, "model") {
            for value in items(&get(&or_empty(option)?, "options")?)? {
                values.push(string(&get(&value, "value")?)?);
            }
            break;
        }
    }
    if values.is_empty() || values.contains(&model) {
        return Ok((values, Some(model)));
    }
    // The CLI lists each model under its provider ("kimi-code/kimi-for-coding"); a re-hosted entry's client names it bare
    // ("kimi-for-coding"), as its request's model: the one listed model of that name is the one meant.
    let mut same = values.iter().filter(|value| {
        let raw = value.as_ref();
        raw.rsplit(|b| *b == b'/').next() == Some(model.as_ref())
    });
    let one = same.next().cloned().filter(|_| same.next().is_none());
    drop(same);
    Ok((values, one))
}

// ---- one line

// The prompts sent and not answered yet, so what the CLI says is taken for the prompt it belongs to.
#[pyclass]
#[derive(Default)]
struct Prompts {
    // The unanswered ones of each session, oldest first.
    open: HashMap<Text, VecDeque<i64>>,
    unanswered: HashSet<i64>,
    session: HashMap<i64, Text>,
    // The last one answered of each session.
    answered: HashMap<Text, i64>,
}

#[pymethods]
impl Prompts {
    #[new]
    fn new() -> Self {
        Prompts::default()
    }

    // Keeps prompt ``id`` of session ``session`` as sent.
    fn sent(&mut self, id: i64, session: Text) {
        self.unanswered.insert(id);
        self.session.insert(id, session.clone());
        self.open.entry(session).or_default().push_back(id);
    }

    // Takes prompt ``id`` for answered or never sent. Returns: Whether it was waited for.
    fn settle(&mut self, id: i64) -> bool {
        if !self.unanswered.remove(&id) {
            return false;
        }
        for ids in self.open.values_mut() {
            if let Some(at) = ids.iter().position(|one| *one == id) {
                ids.remove(at);
            }
        }
        true
    }

    // Forgets every one: the CLI is gone.
    fn clear(&mut self) {
        self.open.clear();
        self.unanswered.clear();
    }
}

impl Prompts {
    // Returns: The prompt an update of session ``session`` belongs to; with none open, the one after whose answer it came.
    fn mark(&self, session: &Text) -> (Option<i64>, Option<i64>) {
        match self.open.get(session).and_then(|ids| ids.front()) {
            Some(id) => (Some(*id), None),
            None => (None, self.answered.get(session).copied()),
        }
    }
}

// A piece of the model's text or thought, as far as the turn reads it.
#[derive(Deserialize)]
struct Piece<'a> {
    #[serde(borrow)]
    method: Cow<'a, str>,
    #[serde(borrow)]
    params: Keyed<Params<'a>>,
    #[serde(default, deserialize_with = "there")]
    id: bool,
}

#[derive(Deserialize)]
#[serde(rename_all = "camelCase")]
struct Params<'a> {
    #[serde(borrow)]
    session_id: Cow<'a, str>,
    #[serde(borrow)]
    update: Keyed<Update<'a>>,
}

#[derive(Deserialize)]
#[serde(rename_all = "camelCase")]
struct Update<'a> {
    #[serde(borrow)]
    session_update: Cow<'a, str>,
    #[serde(borrow)]
    content: Keyed<Content<'a>>,
}

#[derive(Deserialize)]
struct Content<'a> {
    #[serde(borrow, rename = "type")]
    kind: Cow<'a, str>,
    #[serde(borrow, default)]
    text: Option<Cow<'a, str>>,
}

// Such a piece as it waits in the session's ``_events`` for the turn to take it.
#[pyclass(frozen)]
struct Chunk {
    prompt: Option<i64>,
    // The model's text; None for a thought, which only says that the CLI is alive.
    text: Option<String>,
}

const MESSAGE: &str = "agent_message_chunk";
const THOUGHT: &str = "agent_thought_chunk";

// Returns: The session and the text of the piece ``line`` holds; None when it is anything else or an odd one, for Python's
//   json to read. Most lines of a turn are these: no Python object is made of them.
fn piece(line: &str) -> Option<(Text, Option<String>)> {
    memmem::find(line.as_bytes(), b"_chunk\"")?;
    let Keyed(read) = serde_json::from_str::<Keyed<Piece<'_>>>(line).ok()?;
    let Keyed(params) = read.params;
    let Keyed(update) = params.update;
    if read.id || read.method != "session/update" {
        return None;
    }
    let text = match &*update.session_update {
        MESSAGE if update.content.0.kind == "text" => {
            Some(update.content.0.text.unwrap_or_default().into_owned())
        }
        THOUGHT => None,
        _ => return None,
    };
    Some((Text::from(&*params.session_id), text))
}

// Returns: ``value`` as a prompt's number, when it is one (1.0 is 1 to Python).
fn prompt_id(value: &Any<'_>) -> Option<i64> {
    value.extract::<i64>().ok().or_else(|| {
        let part = value.extract::<f64>().ok()?;
        (part.fract() == 0.0 && part.abs() < 1e15).then_some(part as i64)
    })
}

// Takes one line of the CLI of session ``server``: answers what it asks of Haskap, hands an answer to who waits for it, and
//   puts every update in ``_events``, marked with the prompt it belongs to.
#[pyfunction]
fn take(server: &Any<'_>, prompts: &Bound<'_, Prompts>, line: &Any<'_>) -> PyResult<()> {
    let py = server.py();
    let put = |event: Any<'_>| -> PyResult<()> {
        server
            .getattr(intern!(py, "_events"))?
            .call_method1(intern!(py, "put"), (event,))?;
        Ok(())
    };
    if let Ok(line) = line.cast::<PyString>()
        && let Ok(line) = line.to_str()
        && let Some((session, text)) = piece(line)
    {
        let (prompt, _) = prompts.borrow().mark(&session);
        return put(Bound::new(py, Chunk { prompt, text })?.into_any());
    }
    let msg = match loads(line) {
        Ok(msg) => msg,
        Err(e) if e.is_instance_of::<PyValueError>(py) => return Ok(()),
        Err(e) => return Err(e),
    };
    let Some(msg) = as_dict(&msg) else {
        return Ok(());
    };
    if let Some(id) = msg.get_item("id")? {
        if msg.contains("method")? {
            return answer(server, &msg);
        }
        if let Some(prompt) = prompt_id(&id) {
            let mut prompts = prompts.borrow_mut();
            if prompts.settle(prompt) {
                if let Some(session) = prompts.session.remove(&prompt) {
                    prompts.answered.insert(session, prompt);
                }
                drop(prompts);
                let event = dict!(py, {"method" => "_answered", "id" => id, "message" => msg});
                return put(event.into_any());
            }
        }
        let waiting = server
            .getattr("_pending")?
            .call_method1("pop", (id, py.None()))?;
        if !waiting.is_none() {
            waiting.get_item(1)?.call_method1("append", (&msg,))?;
            waiting.get_item(0)?.call_method0("set")?;
        }
        return Ok(());
    }
    if is(&get(&msg, "method")?, "session/update") {
        let session = text(&get(&or_empty(get(&msg, "params")?)?, "sessionId")?)?;
        let (prompt, after) = prompts.borrow().mark(&session);
        msg.set_item("_prompt", prompt)?;
        msg.set_item("_after", after)?;
    }
    put(msg.into_any())
}

// Answers request ``msg`` of the CLI: a permission for one of Haskap's tools is approved once, unless the turn has sent its
//   whole grant (then the turn is cancelled and the permission answered ``cancelled``, so the tool never runs and no
//   request follows); every other permission is rejected, and any other method gets error -32601.
#[pyfunction]
fn answer(server: &Any<'_>, msg: &Dict<'_>) -> PyResult<()> {
    let py = server.py();
    let send = |key: &str, value: Dict<'_>| -> PyResult<()> {
        let id = msg.as_any().get_item("id")?;
        let sent = dict!(py, {"jsonrpc" => "2.0", "id" => id, key => value});
        server.call_method1("_send", (sent,))?;
        Ok(())
    };
    let method = msg
        .get_item("method")?
        .unwrap_or_else(|| PyString::new(py, "").into_any());
    let params = or_empty(get(msg, "params")?)?;
    let declined = server.getattr("declined")?;
    if !is(&method, "session/request_permission") {
        declined.call_method1("append", (method,))?;
        let error = dict!(py, {"code" => -32601, "message" => "not supported by Haskap"});
        return send("error", error);
    }
    let title = text(&get(&or_empty(get(&params, "toolCall")?)?, "title")?)?;
    let ours = title.starts_with(TOOL_PREFIX);
    if ours && past_grant(server, &params)? {
        // The turn has sent all it was granted and the model asked for a tool: the turn is cancelled and the tool never
        // runs, so no request follows it (ACP: a client answers a permission it holds at a cancel with ``cancelled``).
        server.call_method1("interrupt", (text(&get(&params, "sessionId")?)?,))?;
        let outcome = dict!(py, {"outcome" => "cancelled"});
        return send("result", dict!(py, {"outcome" => outcome}));
    }
    if !ours {
        if title.is("") {
            declined.call_method1("append", (method,))?;
        } else {
            declined.call_method1("append", (title,))?;
        }
    }
    let mut offered = Vec::new();
    for option in items(&get(&params, "options")?)? {
        offered.push(get(&option, "optionId")?);
    }
    let has = |name: &str| offered.iter().any(|one| is(one, name));
    let asked = if ours { "approve_once" } else { "reject" };
    let option = if has(asked) {
        PyString::new(py, asked).into_any()
    } else {
        match offered.first() {
            Some(other) if !has("reject") => other.clone(),
            _ => PyString::new(py, "reject").into_any(),
        }
    };
    let outcome = dict!(py, {"outcome" => "selected", "optionId" => option});
    send("result", dict!(py, {"outcome" => outcome}))
}

// Returns: Whether the turn asking for a tool has already sent its grant: the ``llm.request`` records in the CLI's session
//   record before this permission's ``interaction.request`` (waited for up to ``RECORD_WAIT``; without it, the requests
//   recorded by then). Once true it stays true for the turn.
fn past_grant(server: &Any<'_>, params: &Any<'_>) -> PyResult<bool> {
    let py = server.py();
    let grant = server.getattr("_grant")?;
    if grant.is_none()
        || !grant
            .get_item("thread")?
            .eq(text(&get(params, "sessionId")?)?)?
    {
        return Ok(false);
    }
    if grant.get_item("held")?.is_truthy()? {
        return Ok(true);
    }
    let call = text(&get(&or_empty(get(params, "toolCall")?)?, "toolCallId")?)?;
    let call = match memchr::memchr(b':', call.as_ref()) {
        Some(at) => Text::part(&call.as_ref()[at + 1..]),
        None => call,
    };
    let offset: u64 = grant.get_item("offset")?.extract()?;
    let until = Instant::now() + seconds(&server.getattr("RECORD_WAIT")?)?;
    let sent = loop {
        let raw = match journal_of(server, &grant.get_item("thread")?)? {
            Some(path) => py.detach(|| after(&path, offset)).unwrap_or_default(),
            None => Vec::new(),
        };
        let (mut sent, mut found) = (0_i64, false);
        for line in byte_lines(&raw) {
            let of = |kind: &[u8]| memmem::find(line, kind).is_some();
            if !of(b"interaction.request") && !of(b"llm.request") && !of(b"\\u") {
                continue;
            }
            let record = match loads(PyBytes::new(py, line).as_any()) {
                Ok(record) => record,
                Err(e) if e.is_instance_of::<PyValueError>(py) => continue,
                Err(e) => return Err(e),
            };
            let kind = get(&record, "type")?;
            if is(&kind, "interaction.request") && string(&get(&record, "toolCallId")?)? == call {
                found = true;
                break;
            }
            sent += i64::from(is(&kind, "llm.request"));
        }
        if found || Instant::now() >= until {
            break sent;
        }
        wait(py, 0.005);
    };
    let held = grant.get_item("n")?.le(sent)?;
    grant.set_item("held", held)?;
    Ok(held)
}

// Answers the search hook's questions in ``here`` until ``stop`` is set (subscription/search_gate.rs).
#[pyfunction]
fn gate(server: &Any<'_>, here: PathBuf, stop: &Any<'_>) -> PyResult<()> {
    search_gate::answer(server, &here, stop, |question| {
        let args = dict_at(question, "tool_input")?;
        Ok(Search {
            id: call_id(&get(question, "tool_call_id")?)?,
            asked: is(&get(question, "tool_name")?, SEARCH_TOOL),
            count: 1,
            query: match args {
                Some(args) => text(&get(&args, "query")?)?,
                None => Text::default(),
            },
        })
    })
}

// Returns: A tool call's id as the CLI's record has it (its ACP id without the ``<step>:`` prefix).
fn call_id(acp: &Any<'_>) -> PyResult<Text> {
    let id = text(acp)?;
    let raw = id.as_ref();
    let Some(at) = memchr::memchr(b':', raw) else {
        return Ok(id);
    };
    let step = Text::part(&raw[..at]).into_pyobject(acp.py())?;
    if step.call_method0("isdigit")?.is_truthy()? {
        return Ok(Text::part(&raw[at + 1..]));
    }
    Ok(id)
}

// ---- the CLI's record of a session

// Returns: The CLI's own record of session ``thread_id`` (its ``wire.jsonl``) under ``sessions``, or None.
#[pyfunction]
fn journal(py: Python<'_>, sessions: PathBuf, thread_id: OsString) -> Option<PathBuf> {
    py.detach(|| {
        let mut folders: Vec<PathBuf> = std::fs::read_dir(&sessions)
            .ok()?
            .flatten()
            .map(|one| one.path())
            .collect();
        folders.sort_unstable();
        folders.into_iter().find_map(|folder| {
            let mut record = folder.into_os_string();
            record.push("/");
            record.push(&thread_id);
            record.push("/agents/main/wire.jsonl");
            Some(PathBuf::from(record)).filter(|record| record.exists())
        })
    })
}

// Returns: What ``server.journal`` gives for session ``thread_id``.
fn journal_of(server: &Any<'_>, thread_id: &Any<'_>) -> PyResult<Option<PathBuf>> {
    let path = server.call_method1(intern!(server.py(), "journal"), (thread_id,))?;
    if path.is_none() {
        Ok(None)
    } else {
        path.extract().map(Some)
    }
}

// Returns: What file ``path`` holds from byte ``offset`` on.
fn after(path: &Path, offset: u64) -> std::io::Result<Vec<u8>> {
    let mut file = std::fs::File::open(path)?;
    file.seek(SeekFrom::Start(offset))?;
    let mut raw = Vec::new();
    file.read_to_end(&mut raw)?;
    Ok(raw)
}

// What a line of the record is, before all of it is read.
#[derive(Deserialize)]
struct Head<'a> {
    #[serde(borrow, rename = "type")]
    kind: Cow<'a, str>,
    #[serde(borrow, default)]
    event: Option<Keyed<Event<'a>>>,
}

#[derive(Deserialize)]
struct Event<'a> {
    #[serde(borrow, rename = "type")]
    kind: Cow<'a, str>,
}

const LOOP_EVENT: &str = "context.append_loop_event";
// The records and the events of the CLI's loop a turn is read from.
const KINDS: [&str; 5] = [
    "turn.prompt",
    "turn.ended",
    "llm.tools_snapshot",
    "full_compaction.begin",
    "context.apply_compaction",
];
const EVENTS: [&str; 4] = ["step.end", "content.part", "tool.call", "tool.result"];

// Returns: The kind of the record ``line`` is, when nothing else of it is read.
fn passed_over(line: &[u8]) -> Option<Text> {
    let Keyed(head) = serde_json::from_slice::<Keyed<Head<'_>>>(line).ok()?;
    let read = if head.kind == LOOP_EVENT {
        head.event
            .is_none_or(|Keyed(event)| EVENTS.contains(&&*event.kind))
    } else {
        head.kind == "llm.request" || KINDS.contains(&&*head.kind)
    };
    (!read).then(|| (&*head.kind).into())
}

// What the CLI wrote of one turn (and of what stood there with it), in its order.
#[derive(Default)]
struct Records<'py> {
    all: Vec<Any<'py>>,
    // How many model requests, and the ends of its steps.
    requests: usize,
    ends: Vec<Any<'py>>,
}

impl<'py> Records<'py> {
    // Returns: The records of Python list ``all``.
    fn of(all: &Any<'py>) -> PyResult<Self> {
        let mut records = Records::default();
        for one in all.try_iter()? {
            records.push(one?)?;
        }
        Ok(records)
    }

    // Adds ``record``, when a turn is read from its kind.
    fn push(&mut self, record: Any<'py>) -> PyResult<()> {
        let kind = get(&record, "type")?;
        if is(&kind, "llm.request") {
            self.requests += 1;
        } else if is(&kind, LOOP_EVENT) {
            if let Some(end) = step_end(&record)? {
                self.ends.push(end);
            }
            self.all.push(record);
        } else if among(&kind, &KINDS) {
            self.all.push(record);
        }
        Ok(())
    }

    // Reads the whole lines written to ``path`` since byte ``offset``. Returns: Where the next ones start, and the kind of
    //   the last one read, as the turn's last sign of life (None: nothing new).
    fn read(&mut self, py: Python<'py>, path: &Path, offset: u64) -> PyResult<(u64, Option<Text>)> {
        let Ok(raw) = py.detach(|| after(path, offset)) else {
            return Ok((offset, None));
        };
        let Some(end) = memchr::memrchr(b'\n', &raw) else {
            return Ok((offset, None));
        };
        let mut last = None;
        for line in byte_lines(&raw[..end]) {
            if let Some(kind) = passed_over(line) {
                last = Some(kind);
                continue;
            }
            let record = match loads(PyBytes::new(py, line).as_any()) {
                Ok(record) => record,
                Err(e) if e.is_instance_of::<PyValueError>(py) => continue,
                Err(e) => return Err(e),
            };
            last = Some(text(&get(&record, "type")?)?);
            self.push(record)?;
        }
        let last = last.map(|kind| {
            if kind.is("") {
                "a record of the session".into()
            } else {
                kind
            }
        });
        Ok((offset + end as u64 + 1, last))
    }

    // Returns: The records of kind ``kind``.
    fn kind(&self, kind: &str) -> impl DoubleEndedIterator<Item = &Any<'py>> {
        self.all
            .iter()
            .filter(move |record| get(record, "type").is_ok_and(|of| is(&of, kind)))
    }

    // Returns: The events of the CLI's loop, in order.
    fn events(&self) -> PyResult<Vec<Any<'py>>> {
        self.kind(LOOP_EVENT)
            .map(|record| get(record, "event"))
            .collect()
    }
}

// Returns: The ``step.end`` event a record carries, or None.
fn step_end<'py>(record: &Any<'py>) -> PyResult<Option<Any<'py>>> {
    let event = get(record, "event")?;
    Ok(
        if event.is_instance_of::<PyDict>() && is(&get(&event, "type")?, "step.end") {
            Some(event)
        } else {
            None
        },
    )
}

// The number the CLI gave a turn, and that number as a text.
#[derive(Clone)]
struct Number<'py>(Any<'py>, Text);

impl<'py> Number<'py> {
    fn of(value: Any<'py>) -> PyResult<Option<Self>> {
        if value.is_none() {
            return Ok(None);
        }
        let said = string(&value)?;
        Ok(Some(Number(value, said)))
    }

    // Returns: Whether ``held`` (a record or an event) names this turn.
    fn named(&self, held: &Any<'py>) -> PyResult<bool> {
        Ok(string(&get(held, "turnId")?)? == self.1)
    }
}

// Returns: The CLI's number for the turn whose prompt held ``said`` (its ``turn.prompt`` record), else the first turn begun
//   in ``records``; None when none has begun.
fn turn_of<'py>(records: &Records<'py>, said: &Any<'py>) -> PyResult<Option<Number<'py>>> {
    let mut begun = None;
    for record in records.kind("turn.prompt") {
        let Some(number) = record.cast::<PyDict>()?.get_item("turnId")? else {
            continue;
        };
        for block in items(&get(record, "input")?)? {
            if block.is_instance_of::<PyDict>()
                && said.is_truthy()?
                && get(&block, "text")?.eq(said)?
            {
                return Number::of(number);
            }
        }
        begun = begun.or(Some(number));
    }
    begun.map_or(Ok(None), Number::of)
}

// Returns: The ``turn.ended`` record of turn ``turn``, or None.
fn ended<'py>(records: &Records<'py>, turn: Option<&Number<'py>>) -> PyResult<Option<Any<'py>>> {
    let Some(turn) = turn else {
        return Ok(None);
    };
    for record in records.kind("turn.ended") {
        if turn.named(record)? {
            return Ok(Some(record.clone()));
        }
    }
    Ok(None)
}

// Returns: The texts the model gave in turn ``turn``, each with its step, in order (reasoning is a ``think`` part, not text).
fn texts<'py>(records: &Records<'py>, turn: &Text) -> PyResult<Vec<(Any<'py>, Text)>> {
    let mut out = Vec::new();
    for event in records.events()? {
        if !event.is_instance_of::<PyDict>()
            || !is(&get(&event, "type")?, "content.part")
            || string(&get(&event, "turnId")?)? != *turn
        {
            continue;
        }
        let part = or_empty(get(&event, "part")?)?;
        let said = get(&part, "text")?;
        if is(&get(&part, "type")?, "text") && said.is_instance_of::<PyString>() {
            out.push((get(&event, "step")?, said.extract()?));
        }
    }
    Ok(out)
}

// Returns: ``parts`` put together, with ``between`` between two.
fn joined<'a>(parts: impl IntoIterator<Item = &'a Text>, between: &str) -> Text {
    let mut out = Text::default();
    for (n, part) in parts.into_iter().enumerate() {
        if n > 0 {
            out.push(between);
        }
        out.push(part);
    }
    out
}

// Returns: What was said around the answer, and the answer, of turn ``turn``'s recorded text ``all``, for a role that
//   answers in one JSON object: the whole text when it is one; else the last step's text when it is one and the steps make
//   up the whole; else the one JSON object the last step gives with a few words around it (subscription/answer_text.rs);
//   else ("", the whole text).
fn answer_in(py: Python<'_>, said: Vec<(Any<'_>, Text)>, all: Text) -> PyResult<(Text, Text)> {
    let is_json = |text: &Text| -> PyResult<bool> {
        match schema::json_of(&strip(text).into_pyobject(py)?.into_any()) {
            Ok(_) => Ok(true),
            Err(e) if e.is_instance_of::<PyValueError>(py) => Ok(false),
            Err(e) => Err(e),
        }
    };
    let around = |parts: &[Text]| {
        let parts: Vec<Text> = parts.iter().map(strip).filter(|p| !p.is("")).collect();
        joined(&parts, "\n\n")
    };
    if is_json(&all)? {
        return Ok((Text::default(), all));
    }
    let mut steps: Vec<(Text, Text)> = Vec::new();
    let mut unnumbered = false;
    for (step, text) in said {
        if step.is_none() {
            unnumbered = true;
            break;
        }
        let step = string(&step)?;
        match steps.iter_mut().find(|(known, _)| *known == step) {
            Some((_, before)) => before.push(text),
            None => steps.push((step, text)),
        }
    }
    let mut texts: Vec<Text> = if unnumbered {
        vec![all.clone()]
    } else {
        steps.into_iter().map(|(_, text)| text).collect()
    };
    if joined(&texts, "") != all {
        return Ok((Text::default(), all));
    }
    let Some(last) = texts.pop() else {
        return Ok((Text::default(), all));
    };
    if !texts.is_empty() && is_json(&last)? {
        return Ok((around(&texts), last));
    }
    // Words and the JSON in the same step (Kimi often says what it did first).
    let (answer, before, after, _) = answer_text::find(py, last)?;
    if answer.is("") {
        return Ok((Text::default(), all));
    }
    texts.push(before);
    texts.push(after);
    Ok((around(&texts), answer))
}

#[pyfunction]
fn answer_step<'py>(records: &Any<'py>, turn_no: &Any<'py>, text: Text) -> PyResult<(Text, Text)> {
    let said = texts(&Records::of(records)?, &string(turn_no)?)?;
    answer_in(records.py(), said, text)
}

// Returns: The CLI's WebSearch calls in its session record (``tool.call`` and ``tool.result`` events), of turn ``turn`` when
//   given, as ``webSearch`` items: query, the text the model was given (at most 20,000 characters), and whether it failed.
fn searches<'py>(
    py: Python<'py>,
    records: &Records<'py>,
    turn: Option<&Number<'py>>,
) -> PyResult<Vec<(Text, Dict<'py>)>> {
    let mut calls: Vec<(Text, Dict<'py>)> = Vec::new();
    for event in records.events()? {
        let event = or_empty(event)?;
        let kind = get(&event, "type")?;
        if is(&kind, "tool.call") && is(&get(&event, "name")?, SEARCH_TOOL) {
            if let Some(turn) = turn
                && !turn.named(&event)?
            {
                continue;
            }
            let id = text(&get(&event, "toolCallId")?)?;
            let args = dict_at(&event, "args")?.unwrap_or_else(|| PyDict::new(py));
            let item = dict!(py, {
                "type" => "webSearch", "id" => &id, "tool" => SEARCH_TOOL, "query" => text(&get(&args, "query")?)?,
                "arguments" => args, "status" => "inProgress", "error" => py.None(), "text" => "",
            });
            // (One asked for twice under one id is the later one, where each was.)
            for (_, known) in calls.iter_mut().filter(|(known, _)| *known == id) {
                *known = item.clone();
            }
            calls.push((id, item));
        } else if is(&kind, "tool.result") {
            let id = text(&get(&event, "toolCallId")?)?;
            let Some((_, item)) = calls.iter().find(|(known, _)| *known == id) else {
                continue;
            };
            let result = dict_at(&event, "result")?.unwrap_or_else(|| PyDict::new(py));
            let output = get(&result, "output")?;
            let said: Text = if output.is_instance_of::<PyString>() {
                output.extract()?
            } else {
                dumps(&output)?.extract()?
            };
            let said = first(&said, 20_000);
            item.set_item("text", &said)?;
            let error = get(&result, "error")?;
            let failed = get(&result, "isError")?.is_truthy()? || error.is_truthy()?;
            item.set_item("status", if failed { "failed" } else { "completed" })?;
            if failed {
                let why = if error.is_truthy()? {
                    string(&error)?
                } else {
                    said
                };
                item.set_item("error", dict!(py, {"message" => first(&why, 400)}))?;
            }
        }
    }
    Ok(calls)
}

#[pyfunction]
#[pyo3(signature = (records, turn_no = None))]
fn search_items<'py>(records: &Any<'py>, turn_no: Option<Any<'py>>) -> PyResult<Vec<Dict<'py>>> {
    let turn = turn_no.map_or(Ok(None), Number::of)?;
    let found = searches(records.py(), &Records::of(records)?, turn.as_ref())?;
    Ok(found.into_iter().map(|(_, item)| item).collect())
}

// ---- the turn

// Records a ``usage_update``: the context token count (``used``) and the model's context size (``size``) when positive.
fn context_report(out: &Any<'_>, update: &Any<'_>) -> PyResult<()> {
    for (key, name) in [("used", "last_input_tokens"), ("size", "context_window")] {
        let count = get(update, key)?;
        if is_number(&count) && count.gt(0)? {
            out.getattr("context")?.set_item(name, int(&count, 0)?)?;
        }
    }
    Ok(())
}

// Adds ``item`` to the turn's items and passes it on.
fn add<'py>(server: &Any<'py>, out: &Any<'py>, item: &Any<'py>) -> PyResult<()> {
    out.getattr("items")?.call_method1("append", (item,))?;
    let on_item = server.getattr("on_item")?;
    if !on_item.is_none() {
        on_item.call1((item,))?;
    }
    Ok(())
}

// How the CLI's prompt ended.
#[derive(Clone, Copy, PartialEq)]
enum Answered {
    Ok,
    Error,
    Exit,
    // Asked to stop, and no answer: given up on.
    Never,
}

// Why Haskap stopped a turn: "bound", "cancelled", "timeout", "idle" or "search_gate" ("": it did not).
type Why = &'static str;

// One turn being followed.
struct Turn<'a, 'py> {
    server: &'a Any<'py>,
    thread_id: &'a Any<'py>,
    out: &'a Any<'py>,
    prompt: i64,
    watch: Bound<'py, Watch>,
    draft: Option<&'a Any<'py>>,
    // The most model requests the turn may send (None: not bounded here).
    most: Option<i64>,
    offset: u64,
    records: Records<'py>,
    // The tool calls seen: the tool and its arguments, by the CLI's id.
    calls: HashMap<Text, (Any<'py>, Any<'py>)>,
    streamed: Text,
    foreign: usize,
    why: Why,
    since: Instant,
}

impl<'py> Turn<'_, 'py> {
    fn py(&self) -> Python<'py> {
        self.server.py()
    }

    // Reads what the CLI added to its record. Returns: The kind of the last record, None without a new one.
    fn read(&mut self) -> PyResult<Option<Text>> {
        let Some(path) = journal_of(self.server, self.thread_id)? else {
            return Ok(None);
        };
        let (offset, last) = self.records.read(self.py(), &path, self.offset)?;
        self.offset = offset;
        Ok(last)
    }

    // Cancels the turn and notes why and when.
    fn stop(&mut self, why: Why) -> PyResult<()> {
        self.server.call_method1("interrupt", (self.thread_id,))?;
        self.stopped(why);
        Ok(())
    }

    fn stopped(&mut self, why: Why) {
        self.why = why;
        self.since = Instant::now();
    }

    // Returns: Whether the turn reached its request bound and the model asked for more: as many step ends as the bound, the
    //   last for a tool (for a bound of one, any tool call), read from every step end read so far.
    fn at_bound(&mut self, most: i64, fresh: bool) -> PyResult<bool> {
        if fresh {
            self.read()?;
            if most == 1 {
                return Ok(true);
            }
        }
        if (self.records.ends.len() as i64) < most {
            return Ok(false);
        }
        let Some(last) = self.records.ends.last() else {
            return Err(PyIndexError::new_err("list index out of range"));
        };
        Ok(is(&get(last, "finishReason")?, "tool_use"))
    }

    // Returns: Whether the grant of the turn was used up where Haskap held a tool's permission (``past_grant``).
    fn held(&self) -> PyResult<bool> {
        let grant = self.server.getattr("_grant")?;
        Ok(!grant.is_none() && grant.get_item("held")?.is_truthy()?)
    }

    // Returns: Whether the CLI's record holds the result of a search Haskap was not asked about (the hook failed open).
    fn unasked(&self) -> PyResult<bool> {
        let server = self.server;
        let (permitted, refused) = locked(server, || {
            Ok((server.getattr("_permitted")?, server.getattr("_refused")?))
        })?;
        for (id, item) in searches(self.py(), &self.records, None)? {
            if !is(&get(&item, "status")?, "inProgress")
                && !permitted.contains(&id)?
                && !refused.contains(&id)?
            {
                return Ok(true);
            }
        }
        Ok(false)
    }

    // Takes one queued piece of the model's text or thought.
    fn chunk(&mut self, chunk: &Chunk) -> PyResult<()> {
        if chunk.prompt != Some(self.prompt) {
            self.foreign += 1;
            return Ok(());
        }
        let kind = if chunk.text.is_some() {
            MESSAGE
        } else {
            THOUGHT
        };
        self.watch.borrow_mut().heard(self.py(), kind.into())?;
        if let Some(text) = &chunk.text {
            self.streamed.push(text);
            if let Some(draft) = self.draft {
                draft.call_method1("add", (text,))?;
            }
        }
        Ok(())
    }

    // Takes one queued update of this prompt: text chunks, tool calls (stopping the turn at the bound before a tool runs),
    //   tool results as ``mcpToolCall`` items, and context reports. Updates of other prompts are counted as foreign.
    fn update(&mut self, msg: &Any<'py>) -> PyResult<()> {
        let (py, server) = (self.py(), self.server);
        if !is(&get(msg, "method")?, "session/update") {
            return Ok(());
        }
        if !get(msg, "_prompt")?.eq(self.prompt)? {
            // Another prompt's (one given up on before its answer came), or no prompt's: a replayed history, a report
            // after an answer.
            self.foreign += 1;
            return Ok(());
        }
        let update = or_empty(get(&or_empty(get(msg, "params")?)?, "update")?)?;
        let kind = get(&update, "sessionUpdate")?;
        let heard = if kind.is_truthy()? {
            string(&kind)?
        } else {
            "session/update".into()
        };
        self.watch.borrow_mut().heard(py, heard)?;
        let id = get(&update, "toolCallId")?;
        let title = get(&update, "title")?;
        let given = dict_at(&update, "rawInput")?;
        if is(&kind, "tool_call") {
            let name = string(&id)?;
            if id.is_truthy()? {
                self.watch.borrow_mut().tool_started(&id)?;
                if let Some(most) = self.most
                    && self.why.is_empty()
                    && self.at_bound(most, true)?
                {
                    // A tool call past the bound: stopped now, before it runs and before another request (a quick tool
                    // would let the CLI go on before the turn's loop reads its record).
                    self.stop("bound")?;
                }
            }
            let title = or_else(title, PyString::new(py, "").into_any())?;
            let none = PyDict::new(py).into_any();
            self.calls.insert(name.clone(), (title.clone(), none));
            let on_started = server.getattr("on_started")?;
            if !on_started.is_none() && id.is_truthy()? {
                let item = dict!(py, {
                    "type" => "mcpToolCall", "id" => name, "tool" => bare(&title)?,
                    "arguments" => given.unwrap_or_else(|| PyDict::new(py)), "status" => "inProgress",
                });
                on_started.call1((item,))?;
            }
        } else if is(&kind, "tool_call_update") {
            let name = string(&id)?;
            let status = get(&update, "status")?;
            let done = among(&status, &["completed", "failed"]);
            if done {
                self.watch.borrow_mut().tool_ended(&id)?;
            }
            let call = self.calls.entry(name.clone()).or_insert_with(|| {
                let none = PyDict::new(py).into_any();
                (PyString::new(py, "").into_any(), none)
            });
            if title.is_truthy()? {
                call.0 = title;
            }
            if let Some(given) = given {
                let refused = server
                    .getattr("_refused")?
                    .call_method1("get", (call_id(&id)?,))?;
                if !refused.is_none() {
                    refused.set_item("query", text(&get(&given, "query")?)?)?;
                }
                call.1 = given.into_any();
            }
            if !done {
                return Ok(());
            }
            let raw = get(&update, "rawOutput")?;
            let error = if is(&status, "completed") {
                None
            } else {
                Some(dict!(py, {"message" => first(&string(&raw)?, 400)}))
            };
            let said = dict!(py, {"type" => "text", "text" => first(&text(&raw)?, 4000)});
            let item = dict!(py, {
                "type" => "mcpToolCall", "server" => MCP_SERVER, "id" => name, "tool" => bare(&call.0)?,
                "arguments" => or_empty(call.1.clone())?, "status" => status, "error" => error,
                "result" => dict!(py, {"content" => [said]}),
            });
            add(server, self.out, &item)?;
        } else if is(&kind, MESSAGE) {
            let content = or_empty(get(&update, "content")?)?;
            if is(&get(&content, "type")?, "text") {
                let said = get(&content, "text")?;
                if said.is_truthy()? {
                    let said: Text = said.extract()?;
                    self.streamed.push(said);
                }
                if let Some(draft) = self.draft {
                    draft.call_method1("add", (said,))?;
                }
            }
        } else if is(&kind, "usage_update") {
            context_report(self.out, &update)?;
        }
        Ok(())
    }

    // Reads the turn up to the CLI's answer to its prompt: the reader queues that answer behind every update the CLI sent
    //   before it. Stops it on the way when it must be.
    fn follow(
        &mut self,
        deadline: Instant,
        cancelled: &Any<'py>,
    ) -> PyResult<(Answered, Any<'py>)> {
        let (py, server) = (self.py(), self.server);
        let empty = haskaps(py, "queue", "Empty")?;
        let soon = dict!(py, {"timeout" => 0.2});
        let grace = seconds(&server.getattr("STOP_GRACE")?)?;
        loop {
            let now = Instant::now();
            if cancelled.call0()?.is_truthy()? && self.why.is_empty() {
                self.stop("cancelled")?;
            }
            if now > deadline && self.why != "timeout" {
                self.stop("timeout")?;
            }
            if !self.why.is_empty() && now.saturating_duration_since(self.since) > grace {
                // Asked to stop and still no answer: given up on. Its prompt stays open, so whatever it still sends is
                // bound to it and never read as another turn's.
                return Ok((Answered::Never, PyDict::new(py).into_any()));
            }
            if let Some(kind) = self.read()? {
                self.watch.borrow_mut().heard(py, kind)?;
                if server.getattr("search")?.is_truthy()?
                    && server.getattr("search_strict")?.is_truthy()?
                    && self.why.is_empty()
                    && self.unasked()?
                {
                    // Strict limits: a search ran without asking the hook (it failed open). Stopped here, before the
                    // model can start another; search is off for the session's later turns.
                    server.setattr("_gate_failed", UNASKED)?;
                    self.stop("search_gate")?;
                }
            }
            if self.why.is_empty() && self.watch.borrow_mut().due(py)? {
                // No word of the turn for the idle bound: ended as a dropped connection, as the provider's own drop would
                // end it.
                let fired = self.watch.borrow_mut().fire(py)?;
                server.getattr("boundary")?.set_item("idle", fired)?;
                self.stop("idle")?;
            }
            // The bound is reached and the model asked for more: no request after this one.
            if self.why.is_empty() && self.held()? {
                // Cancelled where Haskap held a tool's permission (``answer``).
                self.stopped("bound");
            }
            if let Some(most) = self.most
                && self.why.is_empty()
                && self.at_bound(most, false)?
            {
                self.stop("bound")?;
            }
            // The last chunk of a burst, passed on once its quarter second is up.
            if let Some(draft) = self.draft {
                draft.call_method0("tick")?;
            }
            let mut msg =
                match server
                    .getattr(intern!(py, "_events"))?
                    .call_method("get", (), Some(&soon))
                {
                    Ok(msg) => msg,
                    Err(e) if e.matches(py, &empty)? => continue,
                    Err(e) => return Err(e),
                };
            loop {
                if let Ok(chunk) = msg.cast::<Chunk>() {
                    self.chunk(chunk.get())?;
                } else {
                    let method = get(&msg, "method")?;
                    if is(&method, "_exit") {
                        // For every later turn too.
                        server.getattr("_events")?.call_method1("put", (msg,))?;
                        return Ok((Answered::Exit, PyDict::new(py).into_any()));
                    }
                    if !is(&method, "_answered") {
                        self.update(&msg)?;
                    } else if get(&msg, "id")?.eq(self.prompt)? {
                        let said = or_empty(get(&msg, "message")?)?;
                        return Ok(if said.contains("error")? {
                            (Answered::Error, get(&said, "error")?)
                        } else {
                            (Answered::Ok, get(&said, "result")?)
                        });
                    }
                    // (Else an earlier prompt's answer, after its turn gave up on it.)
                }
                let events = server.getattr(intern!(py, "_events"))?;
                msg = match events.call_method0(intern!(py, "get_nowait")) {
                    Ok(msg) => msg,
                    Err(e) if e.matches(py, &empty)? => break,
                    Err(e) => return Err(e),
                };
            }
        }
    }

    // Takes what the CLI sent after answering the prompt: its context report (``usage_update``) is this turn's; nothing else
    //   after an answer belongs to a turn. The ``_exit`` marker is put back for later turns.
    // Returns: Whether the report was there.
    fn after_answer(&self) -> PyResult<bool> {
        let py = self.py();
        let empty = haskaps(py, "queue", "Empty")?;
        let mut reported = false;
        loop {
            let events = self.server.getattr("_events")?;
            let msg = match events.call_method0("get_nowait") {
                Ok(msg) => msg,
                Err(e) if e.matches(py, &empty)? => return Ok(reported),
                Err(e) => return Err(e),
            };
            if msg.is_instance_of::<Chunk>() {
                continue;
            }
            let method = get(&msg, "method")?;
            if is(&method, "_exit") {
                events.call_method1("put", (msg,))?;
                return Ok(reported);
            }
            if !is(&method, "session/update") {
                continue;
            }
            let update = or_empty(get(&or_empty(get(&msg, "params")?)?, "update")?)?;
            if is(&get(&update, "sessionUpdate")?, "usage_update")
                && get(&msg, "_after")?.eq(self.prompt)?
            {
                context_report(self.out, &update)?;
                reported = true;
            }
        }
    }
}

// Returns: Tool ``title`` as Haskap names it.
fn bare(title: &Any<'_>) -> PyResult<Text> {
    let title = text(title)?;
    let raw = title.as_ref();
    Ok(Text::part(
        raw.strip_prefix(TOOL_PREFIX.as_bytes()).unwrap_or(raw),
    ))
}

// Follows the turn of prompt ``prompt`` to its end and completes ``out`` (harness/subscription/kimi_runtime.py,
//   ``run_turn``). ``said`` is the prompt's first text; ``offset`` where the CLI's record stood before it; ``objects``
//   whether the role answers in one JSON object. ``done`` is called once no search is allowed any more.
#[pyfunction]
#[expect(clippy::too_many_arguments, reason = "each is one setting of the turn")]
fn follow<'py>(
    server: &Any<'py>,
    thread_id: &Any<'py>,
    out: &Any<'py>,
    prompt: i64,
    said: &Any<'py>,
    offset: u64,
    objects: bool,
    most: Option<Any<'py>>,
    timeout: &Any<'py>,
    cancelled: &Any<'py>,
    watch: Bound<'py, Watch>,
    draft: &Any<'py>,
    done: &Any<'py>,
) -> PyResult<()> {
    let py = server.py();
    let shown = !draft.getattr("on_text")?.is_none();
    let mut turn = Turn {
        server,
        thread_id,
        out,
        prompt,
        watch,
        draft: shown.then_some(draft),
        most: most.as_ref().map(near).transpose()?,
        offset,
        records: Records::default(),
        calls: HashMap::new(),
        streamed: Text::default(),
        foreign: 0,
        why: "",
        since: Instant::now(),
    };
    let (answered, value) = turn.follow(Instant::now() + seconds(timeout)?, cancelled)?;
    if turn.why.is_empty() && turn.held()? {
        // Held at a tool's permission just before the CLI answered.
        turn.stopped("bound");
    }
    // The CLI's own record of the turn: its number, its message and how it ended (``turn.ended``), written as the turn ends;
    // waited for, a bounded time, once the CLI has answered.
    let is_answer = matches!(answered, Answered::Ok | Answered::Error);
    let mut until = Instant::now();
    if is_answer {
        until += seconds(&server.getattr("RECORD_GRACE")?)?;
    }
    // The turn's context report follows the answer (``usage_update``): waited for a short while once the turn's end is on
    // record.
    let mut reported = answered != Answered::Ok;
    let mut report_until: Option<Instant> = None;
    let mut number: Option<Number<'py>> = None;
    let mut end;
    loop {
        turn.read()?;
        if number.is_none() {
            number = turn_of(&turn.records, said)?;
        }
        end = ended(&turn.records, number.as_ref())?;
        reported |= turn.after_answer()?;
        if end.is_some() && report_until.is_none() {
            report_until = Some(Instant::now() + seconds(&server.getattr("REPORT_GRACE")?)?);
        }
        let now = Instant::now();
        let gone = server.getattr("_gone")?;
        if (end.is_some() && (reported || report_until.is_some_and(|until| now >= until)))
            || now >= until
            || gone.call_method0("is_set")?.is_truthy()?
            || (answered == Answered::Error && number.is_none())
        {
            break;
        }
        gone.call_method1("wait", (0.02,))?;
    }
    if end.is_none()
        && server
            .getattr("_gone")?
            .call_method0("is_set")?
            .is_truthy()?
    {
        turn.read()?;
        if number.is_none() {
            number = turn_of(&turn.records, said)?;
        }
        end = ended(&turn.records, number.as_ref())?;
    }
    let parts = match &number {
        Some(number) => texts(&turn.records, &number.1)?,
        None => Vec::new(),
    };
    let recorded = joined(parts.iter().map(|(_, text)| text), "");
    let reason = match &end {
        Some(end) => get(end, "reason")?,
        None => py.None().into_bound(py),
    };
    let complete = is(&reason, "completed") && answered == Answered::Ok;
    let kept = complete && !recorded.is("");
    // A completed turn's answer is the message the CLI recorded for it; the stream is its progress, checked against it.
    // Otherwise (stopped, failed, no record) what was streamed is what there is.
    let mut text = if kept {
        recorded.clone()
    } else {
        turn.streamed.clone()
    };
    // A role that must answer in one JSON object: its answer is the last step's text when the whole turn's is not one (what
    // it said between its tool calls comes first; otherwise the role is asked for its answer again, one more request with
    // all its context).
    let mut narration = Text::default();
    if objects && kept {
        (narration, text) = answer_in(py, parts, text)?;
    }
    let matches = (!recorded.is("")).then(|| strip(&turn.streamed) == strip(&recorded));
    let collection = dict!(py, {
        "source" => if kept { "record" } else { "stream" }, "turn" => number.as_ref().map(|n| &n.0),
        "answered" => is_answer, "turn_ended" => reason, "streamed_chars" => length(&turn.streamed),
        "recorded_chars" => length(&recorded), "stream_matches_record" => matches,
        "foreign_updates" => turn.foreign,
    });
    if !narration.is("") {
        collection.set_item("answer_from_last_step", true)?;
    }
    // No search is allowed once the turn is over.
    done.call0()?;
    server.setattr("_grant", py.None())?;
    let ended = Ended {
        answered,
        value,
        why: turn.why,
        record: end,
        number,
    };
    finish(
        server,
        out,
        &turn.records,
        ended,
        &text,
        &collection,
        &narration,
    )
}

// How a turn ended: the CLI's answer to its prompt, why Haskap stopped it, the CLI's record of its end and its number.
struct Ended<'py> {
    answered: Answered,
    value: Any<'py>,
    why: Why,
    record: Option<Any<'py>>,
    number: Option<Number<'py>>,
}

// Completes ``out`` from the turn's records: the answer and what was said around it, compactions, request count and usage,
//   tool and search items (searches refused when the hook asked, or run without asking), the tools offered (anything but
//   Haskap's and a granted ``WebSearch`` fails the turn as ``haskapToolBoundary``), and the status and error from how the
//   turn ended or was stopped.
fn finish<'py>(
    server: &Any<'py>,
    out: &Any<'py>,
    records: &Records<'py>,
    ended: Ended<'py>,
    text: &Text,
    collection: &Dict<'py>,
    narration: &Text,
) -> PyResult<()> {
    let py = server.py();
    let boundary = server.getattr("boundary")?;
    let answer = strip(text);
    out.setattr("text", &answer)?;
    out.setattr("collection", collection)?;
    boundary.set_item("collection", collection)?;
    // (What it said before its answer is kept on the record as said.)
    for said in [narration, &answer] {
        if !said.is("") {
            let item = dict!(py, {"type" => "agentMessage", "text" => said});
            add(server, out, &item)?;
        }
    }
    let begun: Vec<_> = records
        .all
        .iter()
        .filter(|record| {
            get(record, "type").is_ok_and(|kind| {
                among(
                    &kind,
                    &["full_compaction.begin", "context.apply_compaction"],
                )
            })
        })
        .collect();
    if !begun.is_empty() {
        let begun = PyList::new(py, begun)?;
        let found = ask(
            "harness.context.observe",
            "kimi_compactions",
            begun.as_any(),
        )?;
        if found.is_truthy()? {
            out.getattr("context")?
                .call_method1("setdefault", ("compactions", PyList::empty(py)))?
                .call_method1("extend", (found,))?;
        }
    }
    out.setattr("requests", records.requests)?;
    let usage = out.getattr("usage")?;
    for end in &records.ends {
        if let Some(number) = &ended.number
            && !number.named(end)?
        {
            continue;
        }
        let Some(used) = dict_at(end, "usage")? else {
            continue;
        };
        let count = |key: &str| int(&get(&used, key)?, 0);
        let input = count("inputOther")?
            .add(count("inputCacheRead")?)?
            .add(count("inputCacheCreation")?)?;
        let one = dict!(py, {
            "inputTokens" => input, "cachedInputTokens" => count("inputCacheRead")?, "outputTokens" => count("output")?,
        });
        out.getattr("request_usage")?
            .call_method1("append", (&one,))?;
        for (key, more) in one.iter() {
            let before = usage.call_method1("get", (&key, 0))?;
            usage.set_item(key, before.add(more)?)?;
        }
    }
    let search = server.getattr("search")?.is_truthy()?;
    let mut foreign: BTreeSet<Text> = BTreeSet::new();
    let offered = match records.kind("llm.tools_snapshot").next_back() {
        Some(record) => get(record, "tools")?,
        None => py.None().into_bound(py),
    };
    if !offered.is_none() {
        let mut names = Vec::new();
        for tool in offered.try_iter()? {
            let tool = tool?;
            if tool.is_instance_of::<PyDict>() {
                names.push(string(&get(&tool, "name")?)?);
            }
        }
        let ours = names.iter().any(|name| name.starts_with(TOOL_PREFIX));
        boundary.set_item("tools_offered", &names)?;
        server
            .getattr("mcp_servers")?
            .set_item(MCP_SERVER, if ours { "connected" } else { "no tools" })?;
        // Haskap's tools, and the CLI's WebSearch only when granted: any other tool offered fails the turn.
        foreign.extend(
            names
                .into_iter()
                .filter(|name| !name.starts_with(TOOL_PREFIX) && !(search && name.is(SEARCH_TOOL))),
        );
    }
    let refused = as_dict(&server.getattr("_refused")?)
        .ok_or_else(|| PyTypeError::new_err("the refused searches are a dict"))?
        .copy()?;
    let allowance = server.getattr("allowance")?.cast_into::<Allowance>()?;
    let cap = whole_cap(&allowance)?;
    let tool = PyString::new(py, SEARCH_TOOL).into_any();
    let permitted = server.getattr("_permitted")?;
    let strict = server.getattr("search_strict")?.is_truthy()?;
    let asked = |started: &Any<'py>| -> PyResult<Stopped> {
        Ok(Stopped {
            asked: true,
            run: get(started, "run")?.is_truthy()?,
            ..Stopped::default()
        })
    };
    for (id, item) in searches(py, records, ended.number.as_ref())? {
        if !search {
            foreign.insert(SEARCH_TOOL.into());
        }
        let item = if let Some(started) = refused.get_item(&id)? {
            // Refused when the CLI's search hook asked (``gate``): never sent.
            refused.del_item(&id)?;
            let how = asked(&started)?;
            let item = item.copy()?;
            item.call_method1("update", (started,))?;
            stopped_item(&item, &cap, &tool, how)?
        } else if search && !permitted.contains(&id)? && strict {
            // Strict limits: run without asking the hook (it failed open); its results unused, the turn stopped
            // (``search_cap.GATE_MESSAGE``), search off from now on.
            server.setattr("_gate_failed", UNASKED)?;
            let how = Stopped {
                gate: true,
                ..Stopped::default()
            };
            stopped_item(&item, &cap, &tool, how)?
        } else if search && !permitted.contains(&id)? {
            // Run without asking Haskap first: outside the session's limits.
            foreign.insert(format!("{SEARCH_TOOL} (not asked)").into());
            item
        } else {
            Allowance::stamp(&allowance, item, Text::default())?
        };
        add(server, out, &item)?;
    }
    for started in refused.values() {
        // Refused when the CLI asked, and not in its record of the turn.
        let item = stopped_item(&started, &cap, &tool, asked(&started)?)?;
        add(server, out, &item)?;
    }
    if allowance.getattr("stopped")?.is_truthy()? {
        let view = Allowance::view(&allowance)?;
        view.set_item("enforced_by", "hook")?;
        boundary.set_item("search_allowance", view)?;
    }
    if !foreign.is_empty() {
        let names: Vec<&Text> = foreign.iter().collect();
        boundary.set_item("foreign_tools", names)?;
    }
    let mut record = ended.record;
    if record.is_none() && ended.number.is_none() {
        // No record names this turn (an older CLI record): its last end.
        record = records.kind("turn.ended").next_back().cloned();
    }
    let fail = |error: Dict<'py>| -> PyResult<()> {
        out.setattr("status", "failed")?;
        out.setattr("error", error)
    };
    let said = |message: Text, code: &str| -> PyResult<()> {
        fail(dict!(py, {"message" => message, "code" => code}))
    };
    if !foreign.is_empty() {
        let names = joined(&foreign, ", ");
        let message = say!(
            "the Kimi Code CLI offered or ran tools other than Haskap's: ",
            names
        );
        return said(message, "haskapToolBoundary");
    }
    let gate_failed = server.getattr("_gate_failed")?;
    if gate_failed.is_truthy()? && strict {
        boundary.set_item("search_gate", say!("failed: ", string(&gate_failed)?))?;
        return said(search_cap::GATE_MESSAGE.into(), search_cap::CODE);
    }
    let value = or_empty(ended.value.clone())?;
    let reason = match &record {
        Some(record) => Some(get(record, "reason")?),
        None => None,
    };
    let is_ok = ended.answered == Answered::Ok;
    match ended.why {
        "idle" => {
            let fired = or_empty(get(&boundary, "idle")?)?;
            let bound = get(&fired, "bound_seconds")?;
            let bound = if bound.is_truthy()? {
                crate::subscription::float(&bound)?
            } else {
                0.0
            };
            return fail(dict!(py, {
                "message" => idle_bound::message(bound), "code" => idle_bound::CODE, "haskapIdle" => fired,
            }));
        }
        "bound" => {
            let message = format!("stopped at the request bound of {}", records.requests);
            return said(message.into(), "haskap_request_bound");
        }
        "timeout" => return said("the turn exceeded its time limit".into(), "haskapTimeout"),
        _ => (),
    }
    if ended.answered == Answered::Exit {
        let message = get(&value, "message")?;
        let gone = PyString::new(py, "the Kimi Code CLI exited").into_any();
        let error =
            dict!(py, {"message" => or_else(message, gone)?, "code" => "haskapRuntimeExited"});
        return fail(error);
    }
    if ended.why == "cancelled" || (is_ok && is(&get(&value, "stopReason")?, "cancelled")) {
        return out.setattr("status", "interrupted");
    }
    let complete = match &reason {
        Some(reason) => is_ok && is(reason, "completed"),
        None => is_ok && is(&get(&value, "stopReason")?, "end_turn") && records.requests > 0,
    };
    if complete {
        return out.setattr("status", "completed");
    }
    let error = match &record {
        Some(record) => get(record, "error")?,
        None => py.None().into_bound(py),
    };
    let mut message = get(&or_empty(error.clone())?, "message")?;
    if !message.is_truthy()? {
        message = get(&value, "message")?;
    }
    let message = if message.is_truthy()? {
        string(&message)?
    } else {
        say!("the turn ended: ", string(&get(&value, "stopReason")?)?)
    };
    let rpc = (ended.answered == Answered::Error).then_some(&ended.value);
    fail(dict!(py, {"journal" => error, "rpc" => rpc, "message" => message}))
}

// Completes ``out`` as ``finish`` does, from Python's own data: ``answer`` is ("ok", "error", "exit" or "unanswered", what
//   the CLI answered), ``stop_note`` why Haskap stopped the turn ({"kind"}, or empty), ``ended`` the CLI's record of its end.
#[pyfunction]
#[expect(
    clippy::too_many_arguments,
    reason = "each is one part of what the turn gave"
)]
fn result<'py>(
    server: &Any<'py>,
    out: &Any<'py>,
    records: &Any<'py>,
    answer: &Bound<'py, PyTuple>,
    text: Text,
    stop_note: &Any<'py>,
    ended: Option<Any<'py>>,
    collection: &Dict<'py>,
    turn_no: Any<'py>,
    narration: Text,
) -> PyResult<()> {
    let kind = answer.get_item(0)?;
    let why = get(stop_note, "kind")?;
    let ended = Ended {
        answered: if is(&kind, "ok") {
            Answered::Ok
        } else if is(&kind, "error") {
            Answered::Error
        } else if is(&kind, "exit") {
            Answered::Exit
        } else {
            Answered::Never
        },
        value: answer.get_item(1)?,
        why: ["bound", "cancelled", "timeout", "idle", "search_gate"]
            .into_iter()
            .find(|one| is(&why, one))
            .unwrap_or_default(),
        record: ended,
        number: Number::of(turn_no)?,
    };
    let records = Records::of(records)?;
    finish(server, out, &records, ended, &text, collection, &narration)
}

// ---- what a failed turn was

// A failure this file knows, or the one harness/providers/limits.py read of the plan's HTTP status.
#[derive(IntoPyObject)]
enum Known<'py> {
    Here(Failure<'py>),
    Plan(Any<'py>),
}

impl<'py> Known<'py> {
    fn here(
        kind: &'static str,
        detail: impl Into<Text>,
        status: Option<Any<'py>>,
        code: &'static str,
    ) -> Self {
        Known::Here(Failure::new(kind, detail, status, code))
    }
}

// Returns: What a turn that failed with the CLI's own ``error`` (its record's) or ``rpc`` error (its answer's) was: a refused
//   sign-in, a bound, what the HTTP status says of the plan, else unknown.
#[pyfunction]
#[pyo3(signature = (error, rpc = None))]
fn classify_turn<'py>(error: &Any<'py>, rpc: Option<&Any<'py>>) -> PyResult<Known<'py>> {
    static STATUS: LazyLock<Regex> = LazyLock::new(|| pattern(r"(?s)^(\d{3})\s+(.*)$"));
    let py = error.py();
    let error = or_empty(error.clone())?;
    let mut status = get(&or_empty(get(&error, "details")?)?, "statusCode")?;
    let mut message = text(&get(&error, "message")?)?;
    let answered = || match rpc {
        Some(rpc) => get(&or_empty(rpc.clone())?, "message"),
        None => Ok(py.None().into_bound(py)),
    };
    if status.is_none() && rpc.is_some_and(|rpc| rpc.is_truthy().unwrap_or(false)) {
        let said = text(&answered()?)?;
        let raw = said.as_ref();
        let from = memmem::find(raw, b": ").map_or(0, |at| at + 2);
        let last = Text::part(&raw[from..]);
        if let Some(found) = STATUS.captures(&soft(&last)) {
            status = py.get_type::<PyInt>().call1((&found[1],))?;
            message = last;
        }
    }
    let name = get(&error, "name")?;
    let code = get(&error, "code")?;
    let code_says = text(&code)?;
    if is(&name, "OAuthUnauthorizedError")
        || (status.is_none() && soft(&code_says).to_lowercase().contains("auth"))
    {
        return Ok(Known::here(
            AUTH,
            "The Kimi sign-in was refused; sign in again with Continue with Kimi.",
            Some(number(py, 401)),
            "kimi_signin_refused",
        ));
    }
    if is(&code, "haskap_request_bound") {
        return Ok(Known::here(BOUND, message, None, "haskapRequestBound"));
    }
    if status.is_instance_of::<PyInt>() {
        let words = match STATUS.captures(&soft(&message)) {
            Some(found) => {
                let at = found.get(2).map_or(0, |rest| rest.start());
                Text::part(&message.as_ref()[at..])
            }
            None => message.clone(),
        };
        let body = dict!(py, {"error" => dict!(py, {"message" => words})});
        let found = haskaps(py, "harness.providers.limits", "classify_http")?.call1((
            "kimi-code",
            &status,
            body,
        ))?;
        if !found.is_none() {
            return Ok(Known::Plan(found));
        }
    }
    if among(&code, &["max_steps", "loop.max_steps_exceeded"]) || is(&name, "MaxStepsReached") {
        let detail = say!("stopped at the request bound: ", message);
        return Ok(Known::here(BOUND, detail, None, "haskapRequestBound"));
    }
    let mut detail = message;
    if detail.is("") {
        let said = answered()?;
        detail = if said.is_truthy()? {
            string(&said)?
        } else {
            "the turn failed without a reason".into()
        };
    }
    Ok(Known::here(AMBIGUOUS, first(&detail, 400), None, ""))
}

// Returns: What failed turn ``result`` was: Haskap's own stop codes first (request bound, time limit, idle bound, runtime
//   exited, tool boundary, search limit), else ``classify_turn`` from the CLI's record and its answer's error. None for a
//   completed turn.
#[pyfunction]
fn failure_of<'py>(result: &Any<'py>) -> PyResult<Option<Known<'py>>> {
    if is(&result.getattr("status")?, "completed") {
        return Ok(None);
    }
    let error = or_empty(result.getattr("error")?)?;
    let code = get(&error, "code")?;
    if is(&code, idle_bound::CODE) {
        return Ok(Some(Known::Here(idle_failure(&error)?)));
    }
    let own = [
        ("haskap_request_bound", BOUND, "haskapRequestBound"),
        ("haskapTimeout", ROLE, "haskapTimeout"),
        ("haskapRuntimeExited", AMBIGUOUS, "haskapRuntimeExited"),
        ("haskapToolBoundary", REFUSED, "haskapToolBoundary"),
        (search_cap::CODE, ROLE, search_cap::CODE),
    ];
    for (of, kind, named) in own {
        if is(&code, of) {
            let message = error.get_item("message")?.extract()?;
            let message: Text = message;
            return Ok(Some(Known::Here(Failure::new(kind, message, None, named))));
        }
    }
    let rpc = get(&error, "rpc")?;
    classify_turn(&get(&error, "journal")?, Some(&rpc)).map(Some)
}

// What harness/subscription/kimi_runtime.py calls.
#[pymodule(name = "kimi_runtime")]
pub mod part {
    #[pymodule_export]
    use super::{
        Prompts, agent_file, answer, answer_step, classify_turn, failure_of, follow, gate, journal,
        listed, result, search_items, take,
    };
}
