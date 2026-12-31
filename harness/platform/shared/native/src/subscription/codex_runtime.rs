// harness/platform/shared/native/src/subscription/codex_runtime.rs
// Purpose: What Codex's app-server says, line by line, and what comes of it: requests declined, a turn followed to its
//   end, its requests and tokens counted, its searches allowed, settled from the thread's record or marked stopped, the
//   search hook's questions answered; and what Haskap reads of Codex's model list and gives it on its command line.
//   Starting Codex, its sandbox, its pipes and the threads that read them are Python
//   (harness/subscription/codex_runtime.py), as are the callbacks called from here.
// Used by: harness/subscription/codex_runtime.py, through harness/platform/shared/native/src/lib.rs.

use std::borrow::Cow;
use std::collections::HashSet;
use std::io::{Read, Seek, SeekFrom};
use std::path::{Path, PathBuf};
use std::thread::sleep;
use std::time::{Duration, Instant};

use memchr::memmem;
use pyo3::exceptions::PyValueError;
use pyo3::intern;
use pyo3::prelude::*;
use pyo3::types::{PyBytes, PyDict, PyFloat, PyInt, PyList, PyString};
use serde::Deserialize;

use crate::data::{Any, Dict, as_dict, dict, int, is, items, string, text};
use crate::py::{Text, dumps, get, loads};
use crate::subscription::idle_bound::{self, Watch};
use crate::subscription::search_cap::{self, Allowance, Stopped, stopped_item, whole_cap};
use crate::subscription::search_gate::{self, Search, locked};
use crate::subscription::{Keyed, dict_at, first, float, haskaps, or_else, or_empty, say, strip};

// A turn's items that are not a tool call: any other started item means the model asked for a tool, and so for another
// request after its result. A ``contextCompaction`` is the runtime condensing the thread (the pinned 0.160.0 sends it as
// an item; its ``thread/compacted`` notification is deprecated and never sent).
const ANSWER_ITEMS: [&str; 4] = ["userMessage", "agentMessage", "reasoning", COMPACTION_ITEM];
const COMPACTION_ITEM: &str = "contextCompaction";
const SEARCH_ITEM: &str = "webSearch";
// A search the provider refused, or that failed.
const SEARCH_FAILED: &str = "haskapSearchFailed";
// Codex's web search as its hook names it.
const GATE_TOOL: &str = "webrun";
// Haskap's own reasons to end a turn, kept over what the runtime reports of the interrupt they caused.
const HASKAP_STOPS: [&str; 3] = ["haskapRequestBound", idle_bound::CODE, search_cap::CODE];
// The most of a thread's record read at once.
const RECORD_READ_BYTES: u64 = 8 * 1024 * 1024;
const SEARCH: &str = "harness.providers.search";

// Returns: Whether ``value`` is one of ``texts``.
fn among(value: &Any<'_>, texts: &[&str]) -> bool {
    texts.iter().any(|one| is(value, one))
}

// Returns: ``method`` of Haskap's Python module ``module``, called with ``given``.
fn ask<'py>(module: &str, method: &str, given: &Any<'py>) -> PyResult<Any<'py>> {
    haskaps(given.py(), module, method)?.call1((given,))
}

// ---- one line

// A notification that adds a piece to an item, as far as the turn reads it.
#[derive(Deserialize)]
struct Piece<'a> {
    #[serde(borrow)]
    method: Cow<'a, str>,
    #[serde(borrow)]
    params: Keyed<Parts<'a>>,
    #[serde(default)]
    id: Option<serde::de::IgnoredAny>,
}

#[derive(Deserialize)]
#[serde(rename_all = "camelCase")]
struct Parts<'a> {
    #[serde(borrow, default)]
    thread_id: Option<Cow<'a, str>>,
    #[serde(borrow, default)]
    turn_id: Option<Cow<'a, str>>,
    #[serde(borrow, default)]
    item_id: Option<Cow<'a, str>>,
    #[serde(borrow, default)]
    delta: Option<Cow<'a, str>>,
    #[serde(default)]
    item: Option<serde::de::IgnoredAny>,
}

// Such a notification as it waits in the session's ``_events`` for the turn to take it.
#[pyclass(frozen)]
struct Added {
    method: String,
    thread: Option<String>,
    turn: Option<String>,
    // The agent's message it adds to and the words it adds (None: another kind of item's piece, which only says that
    // Codex is alive).
    item: Option<String>,
    words: Option<String>,
}

// Returns: The notification ``line`` is, when it adds a piece to an item; None when it is anything else or an odd one, for
//   Python's json to read. Most lines of a turn are these: no Python object is made of them.
fn added(line: &str) -> Option<Added> {
    memmem::find(line.as_bytes(), b"elta\"")?;
    let Keyed(read) = serde_json::from_str::<Keyed<Piece<'_>>>(line).ok()?;
    let of = read.params.0;
    // (Python's "id" in msg is true for a null one too, which reads here as none.)
    let asks = memmem::find(line.as_bytes(), b"\"id\"").is_some() || line.contains("\\u00");
    if !read.method.starts_with("item/") || asks || read.id.is_some() || of.item.is_some() {
        return None;
    }
    let owned = |text: Option<Cow<'_, str>>| text.map(Cow::into_owned);
    let words = owned(of.delta).filter(|_| read.method == "item/agentMessage/delta");
    Some(Added {
        method: read.method.into_owned(),
        thread: owned(of.thread_id),
        turn: owned(of.turn_id),
        item: owned(of.item_id),
        words,
    })
}

// Takes one line of the app-server ``server``: declines what it asks of Haskap, hands an answer to who waits for it, keeps
//   what a notification says of the session, and puts every notification in ``events``.
#[pyfunction]
fn take(server: &Any<'_>, events: &Any<'_>, line: &Any<'_>) -> PyResult<()> {
    let py = server.py();
    if let Ok(line) = line.cast::<PyString>()
        && let Ok(line) = line.to_str()
        && let Some(piece) = added(line)
    {
        events.call_method1("put", (piece,))?;
        return Ok(());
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
        let waiting = server
            .getattr("_pending")?
            .call_method1("pop", (id, py.None()))?;
        if !waiting.is_none() {
            waiting.get_item(1)?.call_method1("append", (&msg,))?;
            waiting.get_item(0)?.call_method0("set")?;
        }
        return Ok(());
    }
    let method = get(&msg, "method")?;
    if is(&method, "mcpServer/startupStatus/updated") {
        let said = or_empty(get(&msg, "params")?)?;
        server.getattr("mcp_servers")?.set_item(
            string(&get(&said, "name")?)?,
            string(&get(&said, "status")?)?,
        )?;
    }
    if is(&method, "account/rateLimits/updated") {
        let said = or_empty(get(&or_empty(get(&msg, "params")?)?, "rateLimits")?)?;
        let new = py.get_type::<PyDict>().call1((said,))?;
        let before = server.getattr("rate_limits")?;
        // A response without rate-limit headers reports its windows as null; the window an earlier response in this
        // session reported (an absolute reset time) is kept.
        for window in ["primary", "secondary"] {
            let was = get(&before, window)?;
            if get(&new, window)?.is_none() && was.is_truthy()? {
                new.set_item(window, was)?;
            }
        }
        server.setattr("rate_limits", new)?;
    }
    events.call_method1("put", (msg,))?;
    Ok(())
}

// Declines request ``msg`` of the app-server, in the form its method expects: nothing Codex asks of Haskap is granted.
#[pyfunction]
fn answer(server: &Any<'_>, msg: &Dict<'_>) -> PyResult<()> {
    let py = server.py();
    let method = msg
        .get_item("method")?
        .unwrap_or_else(|| PyString::new(py, "").into_any());
    server
        .getattr("declined")?
        .call_method1("append", (&method,))?;
    let result = if among(
        &method,
        &[
            "item/commandExecution/requestApproval",
            "item/fileChange/requestApproval",
        ],
    ) {
        dict!(py, {"decision" => "decline"})
    } else if among(&method, &["execCommandApproval", "applyPatchApproval"]) {
        dict!(py, {"decision" => "denied"})
    } else if is(&method, "item/permissions/requestApproval") {
        dict!(py, {"permissions" => PyDict::new(py)})
    } else if is(&method, "mcpServer/elicitation/request") {
        dict!(py, {"action" => "decline"})
    } else if is(&method, "item/tool/requestUserInput") {
        dict!(py, {"answers" => PyDict::new(py)})
    } else if is(&method, "item/tool/call") {
        let said = dict!(py, {"type" => "inputText", "text" => "This tool is not available."});
        dict!(py, {"success" => false, "contentItems" => [said]})
    } else {
        let error = dict!(py, {"code" => -32601, "message" => "not supported by Haskap"});
        let sent =
            dict!(py, {"jsonrpc" => "2.0", "id" => msg.as_any().get_item("id")?, "error" => error});
        server.call_method1("_send", (sent,))?;
        return Ok(());
    };
    let sent =
        dict!(py, {"jsonrpc" => "2.0", "id" => msg.as_any().get_item("id")?, "result" => result});
    server.call_method1("_send", (sent,))?;
    Ok(())
}

// ---- the app-server's session

// The Python app-server whose turn is followed, with what is read and kept of it here.
#[derive(Clone, Copy)]
struct Server<'a, 'py>(&'a Any<'py>);

impl<'py> Server<'_, 'py> {
    fn py(&self) -> Python<'py> {
        self.0.py()
    }

    fn at(&self, name: &str) -> PyResult<Any<'py>> {
        self.0.getattr(name)
    }

    fn allowance(&self) -> PyResult<Bound<'py, Allowance>> {
        Ok(self.at("allowance")?.cast_into::<Allowance>()?)
    }

    fn interrupt(&self, thread_id: &Any<'py>, out: &Any<'py>) -> PyResult<()> {
        self.0
            .call_method1("interrupt", (thread_id, out.getattr("turn_id")?))?;
        Ok(())
    }

    // Passes ``item`` to ``on_item``, when the session has one.
    fn on_item(&self, item: &Any<'py>) -> PyResult<()> {
        let on_item = self.at("on_item")?;
        if !on_item.is_none() {
            on_item.call1((item,))?;
        }
        Ok(())
    }

    // Adds ``item`` to the turn's items and passes it on.
    fn add(&self, item: &Any<'py>, out: &Any<'py>) -> PyResult<()> {
        out.getattr("items")?.call_method1("append", (item,))?;
        self.on_item(item)
    }

    // Counts one more under ``name`` of what the turn has seen.
    fn seen(&self, name: &str) -> PyResult<()> {
        let seen = self.at("_seen")?;
        seen.set_item(name, seen.get_item(name)?.add(1)?)
    }

    // Records the allowance as it stands, and what kept it.
    fn note_allowance(&self, by: &str) -> PyResult<()> {
        let boundary = self.at("boundary")?;
        let view = self.allowance()?;
        let made = PyDict::new(self.py());
        let before = get(&boundary, "search_allowance")?;
        if boundary.contains("search_allowance")? {
            made.call_method1("update", (before,))?;
        }
        made.update(Allowance::view(&view)?.as_mapping())?;
        made.set_item("enforced_by", by)?;
        boundary.set_item("search_allowance", made)
    }
}

// Waits ``seconds``, letting other Python threads run.
fn wait(py: Python<'_>, seconds: f64) {
    py.detach(|| sleep(Duration::from_secs_f64(seconds)));
}

// ---- the search hook's questions

// Returns: How many searches a standalone search call sends: one per query in ``search_query`` (one request carries them
//   all, each a search of its own), else one.
fn gate_queries(args: &Dict<'_>) -> PyResult<i64> {
    let asked = get(args, "search_query")?;
    Ok(match asked.cast::<PyList>() {
        Ok(asked) => (asked
            .iter()
            .filter(|q| q.is_instance_of::<PyDict>())
            .count() as i64)
            .max(1),
        Err(_) => 1,
    })
}

// Returns: The query a standalone search call names, as one line of at most 400 characters.
fn gate_query(args: &Dict<'_>) -> PyResult<Text> {
    let asked = get(args, "search_query")?;
    let Ok(asked) = asked.cast::<PyList>() else {
        return Ok(first(&text(&get(args, "query")?)?, 400));
    };
    let mut out = Text::default();
    let mut any = false;
    for one in asked.iter().filter(|q| q.is_instance_of::<PyDict>()) {
        if any {
            out.push("; ");
        }
        any = true;
        out.push(text(&get(&one, "q")?)?);
    }
    Ok(first(&out, 400))
}

// Answers the search hook's questions in ``here`` until ``stop`` is set (subscription/search_gate.rs).
#[pyfunction]
fn gate(server: &Any<'_>, here: PathBuf, stop: &Any<'_>) -> PyResult<()> {
    search_gate::answer(server, &here, stop, |question| {
        let args = dict_at(question, "tool_input")?.unwrap_or_else(|| PyDict::new(question.py()));
        Ok(Search {
            id: text(&get(question, "tool_call_id")?)?,
            asked: is(&get(question, "tool_name")?, GATE_TOOL),
            count: gate_queries(&args)?,
            query: gate_query(&args)?,
        })
    })
}

// Records each search the hook was refused this turn, as one that was not sent.
#[pyfunction]
fn gate_refusals(server: &Any<'_>, out: &Any<'_>) -> PyResult<()> {
    let (py, me) = (server.py(), Server(server));
    let refused = locked(server, || {
        let refused = me.at("_refused")?;
        server.setattr("_refused", PyDict::new(py))?;
        Ok(refused)
    })?;
    let refused = refused.cast::<PyDict>()?.copy()?;
    for started in refused.values() {
        let how = Stopped {
            asked: true,
            run: get(&started, "run")?.is_truthy()?,
            ..Stopped::default()
        };
        let none = py.None().into_bound(py);
        let item = stopped_item(&started, &whole_cap(&me.allowance()?)?, &none, how)?;
        me.add(&item, out)?;
    }
    if !refused.is_empty() {
        me.note_allowance("hook")?;
    }
    Ok(())
}

// ---- the turn's searches

// Returns: Whether a web search the runtime started may go on (harness/subscription/codex_runtime.py).
fn allowed<'py>(
    me: Server<'_, 'py>,
    started: &Any<'py>,
    out: &Any<'py>,
    thread_id: &Any<'py>,
) -> PyResult<bool> {
    let py = me.py();
    if !ask(&format!("{SEARCH}.native"), "is_search", started)?.is_truthy()? {
        // A page opened or searched within: not a search.
        return Ok(true);
    }
    let id = text(&get(started, "id")?)?;
    let boundary = me.at("boundary")?;
    let going = || -> PyResult<bool> {
        Ok(!out.getattr("error")?.is_truthy()? && is(&out.getattr("status")?, "inProgress"))
    };
    let stop = |message: &str| -> PyResult<()> {
        me.interrupt(thread_id, out)?;
        let error = dict!(py, {"message" => message, "codexErrorInfo" => search_cap::CODE});
        out.setattr("error", error)
    };
    let allowance = me.allowance()?;
    // (None: neither allowed nor stopped by the hook; the allowance decided against it.)
    let decided = locked(me.0, || {
        if me.at("_permitted")?.contains(&id)? {
            // Allowed (and counted) when the hook asked.
            return Ok(Some(true));
        }
        let gated = me.at("gate")?.is_truthy()?;
        if gated {
            // Run without asking the hook: OpenAI's hosted search, or a hook Codex could not run. Counted here.
            let before = boundary.call_method1("setdefault", ("search_gate_unasked", 0))?;
            boundary.set_item("search_gate_unasked", before.add(1)?)?;
        }
        if gated && me.at("search_strict")?.is_truthy()? {
            // Strict limits, where only a hook-asking model searches: the hook failed open. The turn stops here, its
            // results unused, and the session's search is turned off (``run_turn``).
            let why = "a search ran without asking Haskap's search hook";
            me.0.setattr("_gate_failed", why)?;
            let kept = py.get_type::<PyDict>().call1((started,))?;
            kept.set_item("gate", true)?;
            me.at("_over")?.set_item(&id, kept)?;
            boundary.set_item("search_gate", format!("failed: {why}"))?;
            if going()? {
                stop(search_cap::GATE_MESSAGE)?;
            }
            return Ok(Some(false));
        }
        Ok(Allowance::allows(&allowance, &id, 1)?.then_some(true))
    })?;
    if let Some(decided) = decided {
        return Ok(decided);
    }
    // On the record when the turn ends (``stopped_searches``), with the query if the runtime reports it after the stop
    // (a started item names none).
    let kept = py.get_type::<PyDict>().call1((started,))?;
    me.at("_over")?.set_item(&id, &kept)?;
    me.note_allowance("interrupt")?;
    kept.set_item("run", allowance.borrow().stopped_by_run())?;
    if going()? {
        stop(&search_cap::message(&whole_cap(&allowance)?))?;
    }
    Ok(false)
}

// Adds each search stopped past the allowance this turn to the items, with its query when known.
#[pyfunction]
fn stopped_searches(server: &Any<'_>, out: &Any<'_>) -> PyResult<()> {
    let (py, me) = (server.py(), Server(server));
    let over = me.at("_over")?;
    server.setattr("_over", PyDict::new(py))?;
    for started in over.cast::<PyDict>()?.values() {
        let how = Stopped {
            run: get(&started, "run")?.is_truthy()?,
            gate: get(&started, "gate")?.is_truthy()?,
            ..Stopped::default()
        };
        let none = py.None().into_bound(py);
        let item = stopped_item(&started, &whole_cap(&me.allowance()?)?, &none, how)?;
        me.add(&item, out)?;
    }
    Ok(())
}

// Adds each web search the runtime started this turn and never completed as a failed one, with the provider's reason from
//   the lines written to stderr since line ``mark`` (waited for a short while), else from the turn's error.
#[pyfunction]
fn search_failures(server: &Any<'_>, out: &Any<'_>, mark: i64) -> PyResult<()> {
    let (py, me) = (server.py(), Server(server));
    let left = me.at("_searching")?;
    server.setattr("_searching", PyDict::new(py))?;
    let left = left.cast::<PyDict>()?;
    if left.is_empty() {
        return Ok(());
    }
    let refusals = format!("{SEARCH}.refusals");
    let reason = || -> PyResult<Any<'_>> {
        let new = me.at("stderr_lines")?.extract::<i64>()? - mark;
        let said = me.at("stderr_tail")?;
        let said = said.cast::<PyList>()?;
        let new = usize::try_from(new).unwrap_or(0).min(said.len());
        let since = said.get_slice(said.len() - new, said.len());
        ask(&refusals, "reason_from", since.as_any())
    };
    let mut why = reason()?;
    let deadline = Instant::now() + seconds(&me.at("SEARCH_REASON_WAIT_SECONDS")?)?;
    while !why.is_truthy()? && Instant::now() < deadline {
        wait(py, 0.1);
        why = reason()?;
    }
    if !why.is_truthy()? {
        let error = or_empty(out.getattr("error")?)?;
        let said = text(&get(&error, "message")?)?
            .into_pyobject(py)?
            .into_any();
        why = ask(&refusals, "clean", &said)?;
        if !why.is_truthy()? {
            why = PyString::new(
                py,
                "the search never completed and Codex reported no reason",
            )
            .into_any();
        }
    }
    for started in left.values() {
        let error = dict!(py, {"message" => &why, "codexErrorInfo" => "haskapSearchIncomplete"});
        let empty = PyString::new(py, "").into_any();
        let item = dict!(py, {
            "type" => SEARCH_ITEM, "id" => get(&started, "id")?, "query" => or_else(get(&started, "query")?, empty)?,
            "action" => get(&started, "action")?, "results" => py.None(), "status" => "failed", "error" => error,
        });
        let item = Allowance::stamp(&me.allowance()?, item, Text::default())?;
        me.add(&item, out)?;
    }
    Ok(())
}

// Returns: ``value`` (seconds) as a time to wait.
fn seconds(value: &Any<'_>) -> PyResult<Duration> {
    Ok(Duration::from_secs_f64(float(value)?.clamp(0.0, 1e9)))
}

// Returns: The lines of bytes ``raw``, as bytes.splitlines() gives them.
fn byte_lines(raw: &[u8]) -> impl Iterator<Item = &[u8]> {
    // (Of "\r\n" the "\n" ends an empty line of its own here, which no JSON is.)
    raw.split(|b| matches!(b, b'\n' | b'\r'))
        .filter(|line| !line.is_empty())
}

// Returns: The response items added to thread ``thread_id``'s record since it was last read (its last line only once it is
//   whole); none when it cannot be read.
fn record_lines<'py>(me: Server<'_, 'py>, thread_id: &Any<'py>) -> PyResult<Vec<Dict<'py>>> {
    let py = me.py();
    let path = me.at("_records")?.call_method1("get", (thread_id,))?;
    if path.is_none() {
        return Ok(Vec::new());
    }
    let path: PathBuf = path.extract()?;
    let read_to = me.at("_read_to")?;
    let start: u64 = read_to.call_method1("get", (thread_id, 0))?.extract()?;
    let read = py.detach(|| -> std::io::Result<Vec<u8>> {
        let mut file = std::fs::File::open(&path)?;
        file.seek(SeekFrom::Start(start))?;
        let mut raw = Vec::new();
        file.take(RECORD_READ_BYTES).read_to_end(&mut raw)?;
        Ok(raw)
    });
    let Ok(read) = read else {
        return Ok(Vec::new());
    };
    let Some(end) = memchr::memrchr(b'\n', &read) else {
        return Ok(Vec::new());
    };
    read_to.set_item(thread_id, start + end as u64 + 1)?;
    let mut out = Vec::new();
    for line in byte_lines(&read[..end]) {
        // (A line that names no response item is not one, unless it writes its letters as numbers.)
        if memmem::find(line, b"response_item").is_none() && memmem::find(line, b"\\u").is_none() {
            continue;
        }
        let line = match loads(PyBytes::new(py, line).as_any()) {
            Ok(line) => line,
            Err(e) if e.is_instance_of::<PyValueError>(py) => continue,
            Err(e) => return Err(e),
        };
        if line.is_instance_of::<PyDict>()
            && is(&get(&line, "type")?, "response_item")
            && let Some(payload) = dict_at(&line, "payload")?
        {
            out.push(payload);
        }
    }
    Ok(out)
}

// Returns: Why a search failed, from the ``output`` its call was given: the error text, or what else it holds.
fn search_error<'py>(output: &Any<'py>) -> PyResult<Any<'py>> {
    let py = output.py();
    let said = if output.is_instance_of::<PyString>() {
        output.clone()
    } else {
        let all: Text = dumps(output)?.extract()?;
        first(&all, 2000).into_pyobject(py)?.into_any()
    };
    let refusals = format!("{SEARCH}.refusals");
    let one = PyList::new(py, [&said])?;
    let why = ask(&refusals, "reason_from", one.as_any())?;
    if why.is_truthy()? {
        return Ok(why);
    }
    let gave_none = PyString::new(py, "the search failed and Codex gave no reason").into_any();
    or_else(ask(&refusals, "clean", &said)?, gave_none)
}

// Returns: ``url`` without the mark OpenAI adds to each link it cites.
fn unmarked(url: &[u8]) -> Text {
    const MARK: &[u8] = b"utm_source=openai";
    let mut out = Text::default();
    let mut at = 0;
    while at < url.len() {
        let rest = &url[at..];
        if matches!(rest[0], b'?' | b'&') && rest[1..].starts_with(MARK) {
            let after = &rest[1 + MARK.len()..];
            if after.first() == Some(&b'&') {
                out.push(&rest[..1]);
                at += MARK.len() + 2;
                continue;
            }
            if after.is_empty() || after == b"\n" {
                at += MARK.len() + 1;
                continue;
            }
        }
        out.push(&rest[..1]);
        at += 1;
    }
    out
}

// Returns: The links an assistant ``message`` of the record cites, each once with its title.
fn cited<'py>(message: &Dict<'py>) -> PyResult<Vec<Dict<'py>>> {
    let py = message.py();
    let mut out: Vec<Dict<'py>> = Vec::new();
    let mut known: HashSet<Text> = HashSet::new();
    for part in items(&get(message, "content")?)? {
        if !part.is_instance_of::<PyDict>() {
            continue;
        }
        for one in items(&get(&part, "annotations")?)? {
            if !one.is_instance_of::<PyDict>() || !is(&get(&one, "type")?, "url_citation") {
                continue;
            }
            let url = unmarked(text(&get(&one, "url")?)?.as_ref());
            if (url.starts_with("http://") || url.starts_with("https://"))
                && known.insert(url.clone())
            {
                out.push(dict!(py, {"title" => text(&get(&one, "title")?)?, "url" => url}));
            }
        }
    }
    Ok(out)
}

// Says how search ``id`` ended, once: it ran, or it failed for ``why``. Its item is passed on then.
fn settled<'py>(me: Server<'_, 'py>, id: &Any<'py>, why: Option<&Any<'py>>) -> PyResult<()> {
    let py = me.py();
    let item = me.at("_unsettled")?.call_method1("pop", (id, py.None()))?;
    if item.is_none() {
        return Ok(());
    }
    match why {
        None => item.set_item("status", "completed")?,
        Some(why) => {
            item.set_item("status", "failed")?;
            let error = dict!(py, {"message" => why, "codexErrorInfo" => SEARCH_FAILED});
            item.set_item("error", error)?;
        }
    }
    me.on_item(&item)
}

// Reads how the searches Codex completed with no results ended, from the thread's record
//   (harness/subscription/codex_runtime.py says what stands there). Waits up to ``most`` seconds for it; with ``last``,
//   what is still not said after that is recorded as failed, never as a search that ran.
#[pyfunction]
fn settle<'py>(
    server: &Any<'py>,
    thread_id: &Any<'py>,
    most: &Any<'py>,
    last: bool,
) -> PyResult<()> {
    let (py, me) = (server.py(), Server(server));
    let unsettled = server.getattr(intern!(py, "_unsettled"))?;
    if !unsettled.is_truthy()? {
        return Ok(());
    }
    let unsettled = unsettled.cast::<PyDict>()?;
    let hosted = me.at("_hosted_done")?;
    let hosted = hosted.cast::<PyList>()?;
    let deadline = Instant::now() + seconds(most)?;
    loop {
        for payload in record_lines(me, thread_id)? {
            let kind = get(&payload, "type")?;
            if is(&kind, "function_call_output") {
                let id = text(&get(&payload, "call_id")?)?
                    .into_pyobject(py)?
                    .into_any();
                let output = get(&payload, "output")?;
                if !unsettled.contains(&id)? {
                    continue;
                }
                if output.is_instance_of::<PyList>() {
                    settled(me, &id, None)?;
                } else {
                    settled(me, &id, Some(&search_error(&output)?))?;
                }
            } else if is(&kind, "web_search_call") {
                let id = text(&get(&payload, "id")?)?.into_pyobject(py)?.into_any();
                let status = text(&get(&payload, "status")?)?;
                if !unsettled.contains(&id)? {
                    continue;
                }
                if status.is("completed") {
                    if !hosted.contains(&id)? {
                        hosted.append(id)?;
                    }
                } else if !status.is("") {
                    let why = say!("OpenAI's hosted search ended ", &status);
                    settled(me, &id, Some(&why.into_pyobject(py)?.into_any()))?;
                }
            } else if is(&kind, "message") && is(&get(&payload, "role")?, "assistant") {
                let cites = me.at("_citations")?;
                for one in cited(&payload)? {
                    cites.call_method1("append", (one,))?;
                }
            }
        }
        let mut left = false;
        for id in unsettled.keys() {
            left |= !hosted.contains(id)?;
        }
        if Instant::now() >= deadline
            || (!left && (me.at("_citations")?.is_truthy()? || hosted.is_empty()))
        {
            break;
        }
        wait(py, 0.05);
    }
    if !last {
        return Ok(());
    }
    // The links OpenAI cited are the results of the turn's first hosted search. (A page the model opened within the
    // hosted tool is no search: no results of its own.)
    for id in hosted.iter() {
        let item = or_empty(unsettled.call_method1("get", (&id,))?)?;
        if ask(&format!("{SEARCH}.native"), "is_search", &item)?.is_truthy()? {
            if !id.is_truthy()? {
                break;
            }
            let cites = PyList::new(
                py,
                me.at("_citations")?
                    .try_iter()?
                    .collect::<PyResult<Vec<_>>>()?,
            )?;
            unsettled
                .as_any()
                .get_item(&id)?
                .set_item("results", cites)?;
            break;
        }
    }
    for id in hosted.iter() {
        settled(me, &id, None)?;
    }
    let why = "Codex reported this search with no results and recorded no outcome for it";
    let why = PyString::new(py, why).into_any();
    for id in unsettled.keys() {
        settled(me, &id, Some(&why))?;
    }
    Ok(())
}

// ---- the turn

// One turn being followed.
struct Turn<'a, 'py> {
    me: Server<'a, 'py>,
    thread_id: &'a Any<'py>,
    out: &'a Any<'py>,
    watch: Watch,
    // The reply so far (None: nobody asked for it).
    draft: Option<&'a Any<'py>>,
    // The thread's and the turn's names, as a piece of an item names them.
    names: [Option<String>; 2],
    // The most model requests the turn may send (None: not bounded here), and whether the turn is at it.
    most: Option<&'a Any<'py>>,
    at_bound: bool,
    // The tokens the thread had used before the turn.
    before: Option<Dict<'py>>,
    // While a compaction runs: the thread's total then. The runtime sends three usage updates for its one request: the
    // last one again, the compaction's, and a reset of ``last`` (observed with 0.160.0); only one whose total grew is a
    // request.
    compacting: Option<Any<'py>>,
    // Whether the last request asked for a tool.
    acted: bool,
}

impl<'py> Turn<'_, 'py> {
    fn py(&self) -> Python<'py> {
        self.out.py()
    }

    // Returns: Whether the turn goes on and nothing has stopped it.
    fn going(&self) -> PyResult<bool> {
        Ok(!self.out.getattr("error")?.is_truthy()?
            && is(&self.out.getattr("status")?, "inProgress"))
    }

    fn error(&self, message: &Any<'py>, code: &str) -> PyResult<Dict<'py>> {
        let error = dict!(self.py(), {"message" => message, "codexErrorInfo" => code});
        self.out.setattr("error", &error)?;
        Ok(error)
    }

    // Ends the turn as failed with ``message``.
    fn fail(&self, message: &str, code: &str) -> PyResult<()> {
        self.out.setattr("status", "failed")?;
        self.error(PyString::new(self.py(), message).as_any(), code)?;
        Ok(())
    }

    // Interrupts the turn at the request bound, once.
    fn stop_at_bound(&self) -> PyResult<()> {
        if self.going()?
            && let Some(most) = self.most
        {
            self.me.interrupt(self.thread_id, self.out)?;
            let said = say!("stopped at the request bound of ", string(most)?);
            let said = said.into_pyobject(self.py())?.into_any();
            self.error(&said, "haskapRequestBound")?;
        }
        Ok(())
    }

    fn rate_limits(&self) -> PyResult<()> {
        let limits = self.me.at("rate_limits")?;
        let limits = self.py().get_type::<PyDict>().call1((limits,))?;
        self.out.setattr("rate_limits", limits)
    }

    // Takes one piece of an item.
    fn piece(&mut self, piece: &Added) -> PyResult<()> {
        let py = self.py();
        let other = |named: &Option<String>, own: &Option<String>| named.is_some() && named != own;
        if other(&piece.thread, &self.names[0]) {
            return Ok(());
        }
        if other(&piece.turn, &self.names[1]) {
            return self.me.seen("foreign_updates");
        }
        self.watch.heard(py, piece.method.as_str().into())?;
        if let (Some(draft), Some(words)) = (self.draft, &piece.words) {
            draft.call_method1("add", (words, &piece.item))?;
        }
        Ok(())
    }

    // Takes one notification. Returns: Whether the turn is over.
    fn take(&mut self, msg: &Any<'py>) -> PyResult<bool> {
        if let Ok(piece) = msg.cast::<Added>() {
            return self.piece(piece.get()).map(|()| false);
        }
        let (py, me, out) = (self.py(), self.me, self.out);
        let method = get(msg, "method")?;
        let params = or_empty(get(msg, "params")?)?;
        if is(&method, "_exit") {
            out.setattr("status", "failed")?;
            if !out.getattr("error")?.is_truthy()? {
                let said = PyString::new(py, "the Codex runtime exited").into_any();
                self.error(&said, "haskapRuntimeExited")?;
            }
            return Ok(true);
        }
        let thread = get(&params, "threadId")?;
        if !thread.is_none() && !thread.eq(self.thread_id)? {
            return Ok(false);
        }
        let turn = get(&params, "turnId")?;
        if !turn.is_none() && !turn.eq(out.getattr("turn_id")?)? {
            // An earlier turn's, sent after that turn stopped waiting for it (its time limit): every item, usage and
            // error notification names its turn (the pinned app-server's schema requires ``turnId``), so none is taken
            // as this turn's.
            me.seen("foreign_updates")?;
            return Ok(false);
        }
        let item = or_empty(get(&params, "item")?)?;
        let kind = get(&item, "type")?;
        let heard = say!(string(&method)?, " ", text(&kind)?);
        self.watch.heard(py, strip(&heard))?;
        let id = get(&item, "id")?;
        if is(&method, "item/started") {
            if !among(&kind, &ANSWER_ITEMS) && id.is_truthy()? {
                self.watch.tool_started(&id)?;
            }
            self.started(&item, &kind, &id)?;
        } else if is(&method, "item/completed") {
            if id.is_truthy()? {
                self.watch.tool_ended(&id)?;
            }
            return self.completed(&item, &kind, &id);
        } else if is(&method, "item/agentMessage/delta") {
            if let Some(draft) = self.draft {
                draft.call_method1("add", (get(&params, "delta")?, get(&params, "itemId")?))?;
            }
        } else if is(&method, "thread/tokenUsage/updated") {
            self.used(&or_empty(get(&params, "tokenUsage")?)?)?;
        } else if is(&method, "error") {
            out.setattr("error", or_empty(get(&params, "error")?)?)?;
        } else if is(&method, "turn/completed") {
            return self.ended(&or_empty(get(&params, "turn")?)?);
        }
        Ok(false)
    }

    fn started(&mut self, item: &Any<'py>, kind: &Any<'py>, id: &Any<'py>) -> PyResult<()> {
        let (py, me) = (self.py(), self.me);
        if is(kind, COMPACTION_ITEM) {
            let total = me.at("_totals")?.call_method1("get", (self.thread_id,))?;
            self.compacting = Some(total);
            return Ok(());
        }
        if among(kind, &ANSWER_ITEMS) {
            return Ok(());
        }
        if is(kind, SEARCH_ITEM) {
            if me.at("search")?.is_truthy()? && !allowed(me, item, self.out, self.thread_id)? {
                return Ok(());
            }
            if id.is_truthy()? {
                let kept = py.get_type::<PyDict>().call1((item,))?;
                me.at("_searching")?.set_item(string(id)?, kept)?;
            }
        }
        self.acted = true;
        if self.at_bound {
            self.stop_at_bound()?;
        }
        let on_started = me.at("on_started")?;
        if !on_started.is_none() && id.is_truthy()? {
            on_started.call1((item,))?;
        }
        Ok(())
    }

    // Returns: Whether the turn is over (a search the session was not granted ends it).
    fn completed(&mut self, item: &Any<'py>, kind: &Any<'py>, id: &Any<'py>) -> PyResult<bool> {
        let (py, me, out) = (self.py(), self.me, self.out);
        if is(kind, COMPACTION_ITEM) {
            self.compacting = None;
            let given = dict!(py, {"trigger" => "auto", "pre_tokens" => py.None()});
            let said =
                haskaps(py, "harness.context.observe", "compaction")?.call((), Some(&given))?;
            out.getattr("context")?
                .call_method1("setdefault", ("compactions", PyList::empty(py)))?
                .call_method1("append", (said,))?;
        }
        let search = is(kind, SEARCH_ITEM);
        let name = text(id)?;
        if search {
            let over = me.at("_over")?;
            if over.contains(&name)? {
                // The search stopped at the allowance, reported after the stop: its query is kept, nothing else.
                let query = ask(&format!("{SEARCH}.native"), "query_of", item)?;
                over.get_item(&name)?.set_item("query", query)?;
                let boundary = me.at("boundary")?;
                let noted =
                    boundary.call_method1("setdefault", ("search_allowance", PyDict::new(py)))?;
                let before = int(&get(&noted, "reported_after_stop")?, 0)?;
                noted.set_item("reported_after_stop", before.add(1)?)?;
                return Ok(false);
            }
        }
        let mut unsettled = false;
        if search {
            me.at("_searching")?
                .call_method1("pop", (&name, py.None()))?;
            // Completed: Codex's item says so only by arriving. One with results ran; one without may have been refused or
            // failed (``settle``).
            unsettled = me.at("search")?.is_truthy()?
                && get(item, "results")?.is_none()
                && !item.contains("status")?
                && id.is_truthy()?;
            item.call_method1("setdefault", ("status", "completed"))?;
            let item = item.cast::<PyDict>()?.clone();
            Allowance::stamp(&me.allowance()?, item, Text::default())?;
        }
        out.getattr("items")?.call_method1("append", (item,))?;
        if unsettled {
            me.at("_unsettled")?.set_item(&name, item)?;
            self.settle()?;
            return Ok(false);
        }
        if search && !me.at("search")?.is_truthy()? {
            // A search this session was not granted: the turn is stopped and fails; nothing of it is taken as an answer.
            me.at("declined")?.call_method1("append", (SEARCH_ITEM,))?;
            me.at("boundary")?.set_item("ungranted_search", true)?;
            me.interrupt(self.thread_id, out)?;
            self.fail(
                "Codex ran a web search this session was not granted",
                "haskapToolBoundary",
            )?;
            me.on_item(item)?;
            return Ok(true);
        }
        if is(kind, "agentMessage") {
            let none = PyString::new(py, "").into_any();
            out.setattr("text", or_else(get(item, "text")?, none)?)?;
            me.seen("messages")?;
        }
        me.on_item(item)?;
        Ok(false)
    }

    // Reads the turn's usage so far: one more model request, unless a compaction repeats the last one.
    fn used(&mut self, usage: &Any<'py>) -> PyResult<()> {
        let (py, out) = (self.py(), self.out);
        let total = or_empty(get(usage, "total")?)?;
        let last = or_empty(get(usage, "last")?)?;
        let grand = int(&get(&total, "totalTokens")?, 0)?;
        let request = match &self.compacting {
            None => true,
            Some(before) if before.is_none() => grand.gt(-1)?,
            Some(before) => grand.gt(before)?,
        };
        self.me.at("_totals")?.set_item(self.thread_id, &grand)?;
        if self.compacting.is_some() {
            self.compacting = Some(grand);
        }
        let window = get(usage, "modelContextWindow")?;
        if window.is_truthy()? {
            out.getattr("context")?
                .set_item("context_window", int(&window, 0)?)?;
        }
        let total = total.cast::<PyDict>()?;
        if self.before.is_none() {
            let before = PyDict::new(py);
            for (key, value) in total.iter() {
                let mut had = int(&value, 0)?;
                if request {
                    had = had.sub(int(&last.call_method1("get", (&key,))?, 0)?)?;
                }
                before.set_item(key, had)?;
            }
            self.before = Some(before);
        }
        let now = PyDict::new(py);
        for (key, value) in total.iter() {
            let had = match &self.before {
                Some(before) => before.get_item(&key)?,
                None => None,
            };
            let value = int(&value, 0)?;
            now.set_item(key, had.map_or(Ok(value.clone()), |had| value.sub(had))?)?;
        }
        out.setattr("usage", now)?;
        if !request {
            return Ok(());
        }
        let requests = out.getattr("requests")?.add(1)?;
        out.setattr("requests", &requests)?;
        if let Some(most) = self.most
            && requests.ge(most)?
        {
            // The turn may still end with this request's answer; it is stopped once the request asked for a tool, since
            // the model's next request would follow the tool's result.
            self.at_bound = true;
            if self.acted || requests.gt(most)? {
                self.stop_at_bound()?;
            }
        }
        self.acted = false;
        // The request's whole input (``cachedInputTokens`` is part of ``inputTokens``, as the Responses API reports it).
        let one = PyDict::new(py);
        for (key, value) in last.cast::<PyDict>()?.iter() {
            if value.is_instance_of::<PyInt>() || value.is_instance_of::<PyFloat>() {
                one.set_item(key, int(&value, 0)?)?;
            }
        }
        out.getattr("request_usage")?
            .call_method1("append", (one,))?;
        out.getattr("context")?
            .set_item("last_input_tokens", int(&get(&last, "inputTokens")?, 0)?)
    }

    // Reads how turn ``turn`` ended. Returns: Whether it is this one.
    fn ended(&self, turn: &Any<'py>) -> PyResult<bool> {
        let (py, out) = (self.py(), self.out);
        let id = get(turn, "id")?;
        if !id.is_none() && !id.eq(out.getattr("turn_id")?)? {
            self.me.seen("foreign_updates")?;
            return Ok(false);
        }
        self.me.at("_seen")?.set_item("completed", true)?;
        let status = or_else(get(turn, "status")?, PyString::new(py, "failed").into_any())?;
        out.setattr("status", &status)?;
        let why = get(&or_empty(out.getattr("error")?)?, "codexErrorInfo")?;
        // Haskap's own stop: the interrupt it sent is not the person's. (A turn that completed before the interrupt took
        // effect keeps its answer.)
        let stopped = among(&why, &HASKAP_STOPS);
        let error = get(turn, "error")?;
        if error.is_truthy()? && !stopped {
            out.setattr("error", error)?;
        }
        if stopped && is(&status, "interrupted") {
            out.setattr("status", "failed")?;
        }
        self.rate_limits()?;
        Ok(true)
    }

    fn settle(&self) -> PyResult<()> {
        let none = 0_i64.into_pyobject(self.py())?.into_any();
        settle(self.me.0, self.thread_id, &none, false)
    }

    // Interrupts a turn of which nothing was heard for its idle bound; it ends as a dropped connection. Its
    //   ``turn/completed`` is waited for a short while, so what it finished is on the record.
    // Returns: When it is waited for no more.
    fn silent(&mut self) -> PyResult<Instant> {
        let py = self.py();
        let fired = self.watch.fire(py)?;
        self.me.at("boundary")?.set_item("idle", &fired)?;
        self.me.interrupt(self.thread_id, self.out)?;
        let bound: f64 = fired.as_any().get_item("bound_seconds")?.extract()?;
        let said = PyString::new(py, &idle_bound::message(bound)).into_any();
        self.error(&said, idle_bound::CODE)?
            .set_item("haskapIdle", fired)?;
        Ok(Instant::now() + seconds(&self.me.at("IDLE_SETTLE_SECONDS")?)?)
    }
}

// Follows the turn ``out`` names to its end (harness/subscription/codex_runtime.py, ``_run_turn``): every notification in
//   the server's ``_events``, one by one, and between them whether the person cancelled, the provider went silent or the
//   time is up.
// Errors: Python's own, of the callbacks and of a notification in a shape no Codex sends.
#[pyfunction]
#[expect(clippy::too_many_arguments, reason = "each is one setting of the turn")]
fn follow<'py>(
    server: &Any<'py>,
    thread_id: &Any<'py>,
    out: &Any<'py>,
    idle_seconds: &Any<'py>,
    draft: &Any<'py>,
    cancelled: &Any<'py>,
    timeout: &Any<'py>,
    max_requests: Option<&Any<'py>>,
) -> PyResult<()> {
    let py = server.py();
    let deadline = Instant::now() + seconds(timeout)?;
    let none = haskaps(py, "queue", "Empty")?;
    let wait = dict!(py, {"timeout" => 1});
    let shown = !draft.getattr("on_text")?.is_none();
    let mut turn = Turn {
        me: Server(server),
        thread_id,
        out,
        watch: Watch::new(py, idle_seconds, None)?,
        draft: shown.then_some(draft),
        names: [thread_id.clone(), out.getattr("turn_id")?].map(|name| {
            let name = name.cast_into::<PyString>().ok()?;
            Some(name.to_str().ok()?.to_owned())
        }),
        most: max_requests,
        at_bound: false,
        before: None,
        compacting: None,
        acted: false,
    };
    let mut cancelled = Some(cancelled);
    let mut settle_until: Option<Instant> = None;
    loop {
        if let Some(ask) = cancelled
            && ask.call0()?.is_truthy()?
        {
            turn.me.interrupt(thread_id, out)?;
            cancelled = None;
        }
        if turn.watch.due(py)? && turn.going()? {
            settle_until = Some(turn.silent()?);
        }
        if settle_until.is_some_and(|until| Instant::now() > until) {
            out.setattr("status", "failed")?;
            return turn.rate_limits();
        }
        turn.settle()?;
        // The last delta of a burst, passed on once its quarter second is up.
        if let Some(draft) = turn.draft {
            draft.call_method0("tick")?;
        }
        let events = server.getattr(intern!(py, "_events"))?;
        let msg = match events.call_method(intern!(py, "get"), (), Some(&wait)) {
            Ok(msg) => msg,
            Err(e) if e.matches(py, &none)? => {
                if Instant::now() > deadline {
                    turn.me.interrupt(thread_id, out)?;
                    return turn.fail("the turn exceeded its time limit", "haskapTimeout");
                }
                continue;
            }
            Err(e) => return Err(e),
        };
        if turn.take(&msg)? {
            return Ok(());
        }
    }
}

// ---- Codex's model list

// Returns: Whether ``catalog`` has the form of Codex's model list.
fn known_form(catalog: &Any<'_>) -> PyResult<bool> {
    let Ok(catalog) = catalog.cast::<PyDict>() else {
        return Ok(false);
    };
    let models = get(catalog, "models")?;
    Ok(models.is_none()
        || models
            .cast::<PyList>()
            .is_ok_and(|all| all.iter().all(|one| one.is_instance_of::<PyDict>())))
}

// Returns: The model list Codex printed (``text``) with the tools and instructions of its own that Haskap turns off taken
//   out of each model, as it is written for Codex to read; None when it is no such list.
#[pyfunction]
fn catalog<'py>(text: &Any<'py>, hosted: bool) -> PyResult<Option<Any<'py>>> {
    let py = text.py();
    let catalog = match loads(text) {
        Ok(catalog) => catalog,
        Err(e) if e.is_instance_of::<PyValueError>(py) => return Ok(None),
        Err(e) => return Err(e),
    };
    if !known_form(&catalog)? {
        return Ok(None);
    }
    for model in items(&get(&catalog, "models")?)? {
        for off in ["tool_mode", "multi_agent_version", "apply_patch_tool_type"] {
            model.set_item(off, py.None())?;
        }
        for off in [
            "supports_search_tool",
            "include_skills_usage_instructions",
            "include_apps_usage_instructions",
            "include_plugin_usage_instructions",
        ] {
            model.set_item(off, false)?;
        }
        if hosted {
            model.set_item("use_responses_lite", false)?;
        }
        if let Some(messages) = dict_at(&model, "model_messages")? {
            for off in [
                "multi_agent",
                "collaboration_modes",
                "auto_review",
                "guardian_v2",
                "token_budget",
            ] {
                messages.call_method1("pop", (off, py.None()))?;
            }
        }
    }
    Ok(Some(dumps(&catalog)?.into_any()))
}

// Returns: What Haskap reads of each model of the list ``text``, by its name; {} for what is no such list.
#[pyfunction]
fn known_models<'py>(text: &Any<'py>) -> PyResult<Dict<'py>> {
    let py = text.py();
    let out = PyDict::new(py);
    let catalog = match loads(text) {
        Ok(catalog) => catalog,
        Err(e) if e.is_instance_of::<PyValueError>(py) => return Ok(out),
        Err(e) => return Err(e),
    };
    if !known_form(&catalog)? {
        return Ok(out);
    }
    for model in items(&get(&catalog, "models")?)? {
        let slug = get(&model, "slug")?;
        if !slug.is_truthy()? {
            continue;
        }
        let mut inputs = items(&get(&model, "input_modalities")?)?;
        if inputs.is_empty() && !get(&model, "input_modalities")?.is_truthy()? {
            inputs.push(PyString::new(py, "text").into_any());
        }
        let efforts = items(&get(&model, "supported_reasoning_levels")?)?
            .iter()
            .map(|level| get(level, "effort"))
            .collect::<PyResult<Vec<_>>>()?;
        let shown = match model.cast::<PyDict>()?.get_item("visibility")? {
            Some(shown) => shown,
            None => PyString::new(py, "list").into_any(),
        };
        let kept = dict!(py, {
            "display_name" => or_else(get(&model, "display_name")?, slug.clone())?, "input_modalities" => inputs,
            "context_window" => get(&model, "context_window")?, "reasoning" => efforts, "visibility" => shown,
        });
        out.set_item(slug, kept)?;
    }
    Ok(out)
}

// Returns: The part of program ``path`` that starts with the JSON object its model list is; None when it has none.
fn embedded(path: &Path) -> std::io::Result<Option<Vec<u8>>> {
    const KEY: &[u8] = b"\"available_in_plans\"";
    const BLOCK: usize = 1 << 20;
    let mut file = std::fs::File::open(path)?;
    if file.metadata()?.len() == 0 {
        return Err(std::io::Error::new(
            std::io::ErrorKind::InvalidInput,
            "cannot mmap an empty file",
        ));
    }
    let find = memmem::Finder::new(KEY);
    let mut held: Vec<u8> = Vec::with_capacity(BLOCK + KEY.len());
    let mut from: u64 = 0;
    let at = loop {
        let read = file.by_ref().take(BLOCK as u64).read_to_end(&mut held)?;
        if let Some(at) = find.find(&held) {
            break from + at as u64;
        }
        if read == 0 {
            return Ok(None);
        }
        let done = held.len().saturating_sub(KEY.len() - 1);
        held.drain(..done);
        from += done as u64;
    };
    // The list starts at most a million bytes before its first plan.
    let start = at.saturating_sub(1_000_000);
    file.seek(SeekFrom::Start(start))?;
    held.clear();
    file.by_ref().take(at - start).read_to_end(&mut held)?;
    let Some(begin) =
        memmem::rfind(&held, b"\"models\"").and_then(|head| memchr::memrchr(b'{', &held[..head]))
    else {
        return Ok(None);
    };
    file.seek(SeekFrom::Start(start + begin as u64))?;
    held.clear();
    file.take(8_000_000).read_to_end(&mut held)?;
    Ok(Some(held))
}

// Returns: The plans each model of the list built into program ``path`` is offered in, by the model's name; {} when none is
//   found. Errors: OSError when the program cannot be read.
#[pyfunction]
fn embedded_plans<'py>(py: Python<'py>, path: PathBuf) -> PyResult<Dict<'py>> {
    let out = PyDict::new(py);
    let Some(raw) = py.detach(|| embedded(&path))? else {
        return Ok(out);
    };
    let text = PyString::new(py, &String::from_utf8_lossy(&raw));
    drop(raw);
    let decoder = haskaps(py, "json", "JSONDecoder")?.call0()?;
    let list = match decoder.call_method1("raw_decode", (text,)) {
        Ok(read) => read.get_item(0)?,
        Err(e) if e.is_instance_of::<PyValueError>(py) => return Ok(out),
        Err(e) => return Err(e),
    };
    if !known_form(&list)? {
        return Ok(out);
    }
    for model in items(&get(&list, "models")?)? {
        let (slug, plans) = (get(&model, "slug")?, get(&model, "available_in_plans")?);
        if let Ok(plans) = plans.cast::<PyList>()
            && slug.is_truthy()?
        {
            let plans = plans
                .iter()
                .map(|plan| plan.str()?.call_method0("lower"))
                .collect::<PyResult<Vec<_>>>()?;
            out.set_item(string(&slug)?, plans)?;
        }
    }
    Ok(out)
}

// ---- its command line

// What Haskap settles for one session of Codex.
#[derive(FromPyObject)]
#[pyo3(from_item_all)]
struct Settings<'py> {
    base_url: Any<'py>,
    catalog: Text,
    mcp: Any<'py>,
    search: bool,
    mode: Text,
    gate: Any<'py>,
    hosted: bool,
    compaction: Any<'py>,
    provider: Text,
    provider_name: Any<'py>,
    features_off: Vec<String>,
    hook_timeout: i64,
    tool_timeout: i64,
    mcp_server: String,
}

// Returns: Codex's ``-c`` arguments for the settings ``given`` (harness/subscription/codex_runtime.py, ``config_args``):
//   everything it runs with, each a line of its TOML configuration.
#[pyfunction]
fn config_args<'py>(py: Python<'py>, given: Settings<'py>) -> PyResult<Vec<Text>> {
    let toml = |value: &Any<'py>| -> PyResult<Text> { dumps(value)?.extract() };
    let quoted = |value: &str| toml(PyString::new(py, value).as_any());
    let yes = |value: bool| if value { "true" } else { "false" };
    let Settings { search, hosted, .. } = given;
    let gate = search && given.gate.is_truthy()?;
    let p = say!("model_providers.", &given.provider);
    let name = given.catalog.into_pyobject(py)?.into_any();
    let mode = if search {
        given.mode
    } else {
        "disabled".into()
    };
    let mut over: Vec<Text> = vec![
        say!("model_provider=\"", &given.provider, "\""),
        say!(&p, ".name=", toml(&given.provider_name)?),
        say!(&p, ".base_url=", toml(&given.base_url)?),
        say!(&p, ".env_key=\"ACCESS_TOKEN\""),
        say!(&p, ".wire_api=\"responses\""),
        say!(&p, ".requires_openai_auth=false"),
        say!(&p, ".supports_websockets=false"),
        // Haskap's proxy sends each request on; Codex repeats none itself.
        say!(&p, ".request_max_retries=0"),
        say!(&p, ".stream_max_retries=0"),
        "approval_policy=\"never\"".into(),
        "sandbox_mode=\"read-only\"".into(),
        say!("web_search=\"", mode, "\""),
        say!(
            &p,
            ".supports_standalone_web_search=",
            yes(search && !hosted)
        ),
    ];
    over.extend(
        [
            "agents.enabled=false",
            "include_apps_instructions=false",
            "include_collaboration_mode_instructions=false",
            "include_permissions_instructions=false",
            "include_environment_context=false",
            "project_doc_max_bytes=0",
            "skills.include_instructions=false",
            "skills.bundled.enabled=false",
            "tools.experimental_request_user_input.enabled=false",
            "check_for_update_on_startup=false",
            "analytics.enabled=false",
            "history.persistence=\"none\"",
            "shell_environment_policy.inherit=\"none\"",
        ]
        .map(Text::from),
    );
    over.push(say!("model_catalog_json=", toml(&name)?));
    if given.compaction.is_truthy()? {
        let set = PyList::new(
            py,
            given
                .compaction
                .call_method0("items")?
                .try_iter()?
                .collect::<PyResult<Vec<_>>>()?,
        )?;
        set.sort()?;
        for one in set {
            let value = py.get_type::<PyInt>().call1((one.get_item(1)?,))?;
            over.push(say!(string(&one.get_item(0)?)?, "=", string(&value)?));
        }
    }
    for off in &given.features_off {
        if !(gate && off == "hooks") {
            over.push(say!("features.", off, "=false"));
        }
    }
    if gate {
        over.push("features.hooks=true".into());
        over.push(say!(
            "hooks.PreToolUse=[{matcher=",
            quoted(&format!("^{GATE_TOOL}$"))?,
            ", hooks=[{type=\"command\", command=",
            toml(&given.gate)?,
            ", timeout=",
            given.hook_timeout.to_string(),
            "}]}]"
        ));
    }
    let mcp = &given.mcp;
    if mcp.is_truthy()? {
        let s = say!("mcp_servers.", &given.mcp_server);
        let url = get(mcp, "url")?;
        if url.is_truthy()? {
            over.push(say!(&s, ".url=", toml(&url)?));
            let name = mcp.get_item("bearer_token_env_var")?;
            over.push(say!(&s, ".bearer_token_env_var=", toml(&name)?));
        } else {
            over.push(say!(&s, ".command=", toml(&mcp.get_item("command")?)?));
            let args = mcp.call_method1("get", ("args", PyList::empty(py)))?;
            over.push(say!(&s, ".args=", toml(&args)?));
        }
        over.push(say!(&s, ".required=true"));
        over.push(say!(&s, ".default_tools_approval_mode=\"approve\""));
        over.push(say!(&s, ".startup_timeout_sec=60"));
        let most = given.tool_timeout.to_string();
        over.push(say!(&s, ".tool_timeout_sec=", most));
        let env = get(mcp, "env")?;
        if env.is_truthy()? {
            for one in env.call_method0("items")?.try_iter()? {
                let one = one?;
                let (name, value) = (string(&one.get_item(0)?)?, toml(&one.get_item(1)?)?);
                over.push(say!(&s, ".env.", name, "=", value));
            }
        }
    }
    Ok(over
        .into_iter()
        .flat_map(|one| ["-c".into(), one])
        .collect())
}

// What harness/subscription/codex_runtime.py calls.
#[pymodule(name = "codex_runtime")]
pub mod part {
    #[pymodule_export]
    const COMPACTION_ITEM: &str = super::COMPACTION_ITEM;
    #[pymodule_export]
    const GATE_TOOL: &str = super::GATE_TOOL;
    #[pymodule_export]
    const SEARCH_FAILED: &str = super::SEARCH_FAILED;
    #[pymodule_export]
    const SEARCH_ITEM: &str = super::SEARCH_ITEM;
    #[pymodule_export]
    use super::{
        answer, catalog, config_args, embedded_plans, follow, gate, gate_refusals, known_models,
        search_failures, settle, stopped_searches, take,
    };
}

#[cfg(test)]
mod tests {
    use super::*;

    #[test]
    fn openais_mark_is_taken_from_a_link() {
        let of = |url: &str| unmarked(url.as_bytes());
        assert!(of("https://a.b/?utm_source=openai").is("https://a.b/"));
        assert!(of("https://a.b/?utm_source=openai&x=1").is("https://a.b/?x=1"));
        assert!(of("https://a.b/?x=1&utm_source=openai\n").is("https://a.b/?x=1\n"));
        assert!(of("https://a.b/?utm_source=openais").is("https://a.b/?utm_source=openais"));
    }
}
