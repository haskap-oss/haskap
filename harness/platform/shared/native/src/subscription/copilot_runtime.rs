// harness/platform/shared/native/src/subscription/copilot_runtime.rs
// Purpose: What the GitHub Copilot CLI prints of one turn, line by line, and what comes of it: requests and tokens
//   counted, its searches allowed, its tools checked, the turn stopped at its grant, the answer read, and what a failed
//   turn was. Starting the CLI, its sandbox and the gate its tool calls pass are Python
//   (harness/subscription/copilot_runtime.py), as are the callbacks called from here.
// Used by: harness/subscription/copilot_runtime.py, through harness/platform/shared/native/src/lib.rs.

use std::borrow::Cow;
use std::collections::HashMap;
use std::path::PathBuf;
use std::time::Instant;

use memchr::memmem;
use pyo3::prelude::*;
use pyo3::types::{PyBytes, PyDict, PyList, PyString};
use serde::Deserialize;

use crate::data::{Any, Dict, dict, int, is, items, string, text};
use crate::py::{Text, dumps, get, loads};
use crate::subscription::classify::{
    AMBIGUOUS, AUTH, BOUND, EXHAUSTED, Failure, OUTAGE, RATE_UNKNOWN, REFUSED, ROLE, UNSUPPORTED,
    near, number,
};
use crate::subscription::search_cap::{self, Allowance, Stopped, stopped_item, whole_cap};
use crate::subscription::{
    Keyed, add_item, dict_at, first, haskaps, is_number, line_of, next_of, or_else, or_empty, say,
    seconds, strip, tell, word,
};

const MCP_SERVER: &str = "haskap";
// GitHub's own server, and its web search: the one tool of it a session may be granted.
const SEARCH_SERVER: &str = "github-mcp-server";
const SEARCH_TOOL: &str = "web_search";
const SEARCH: &str = "github-mcp-server/web_search";
// The longest role the CLI reads from an agent file (characters).
const AGENT_PROMPT_MAX: usize = 30_000;

// Returns: The agent file ``name`` of the role ``instructions``: Haskap's tools only when it has any (``tools``), and
//   GitHub's web search when ``search`` is granted.
#[pyfunction]
fn agent_file(
    py: Python<'_>,
    name: Text,
    instructions: Text,
    tools: bool,
    search: bool,
) -> PyResult<Text> {
    let mut body = strip(&instructions);
    if crate::subscription::length(&body) > AGENT_PROMPT_MAX {
        body = "Follow the instructions given at the start of the first message.".into();
    } else if body.is("") {
        body = "Follow the instructions in the message.".into();
    }
    let mut allowed = Vec::new();
    if tools {
        allowed.push(format!("{MCP_SERVER}/*"));
    }
    if search {
        allowed.push(SEARCH.into());
    }
    let allowed: Text = dumps(PyList::new(py, allowed)?.as_any())?.extract()?;
    Ok(say!(
        "---\nname: ",
        name,
        "\ndescription: A Haskap role, with Haskap's tools only\ntools: ",
        allowed,
        "\n---\n",
        body,
        "\n"
    ))
}

// ---- one line

// A piece of the reply, as far as the turn reads it.
#[derive(Deserialize)]
#[serde(rename_all = "camelCase")]
struct Line<'a> {
    #[serde(borrow, rename = "type")]
    kind: Cow<'a, str>,
    #[serde(borrow)]
    data: Keyed<Data<'a>>,
    #[serde(borrow, default)]
    agent_id: Option<Cow<'a, str>>,
}

#[derive(Deserialize)]
#[serde(rename_all = "camelCase")]
struct Data<'a> {
    #[serde(borrow)]
    delta_content: Cow<'a, str>,
    #[serde(borrow, default)]
    message_id: Option<Cow<'a, str>>,
    #[serde(borrow, default)]
    parent_tool_call_id: Option<Cow<'a, str>>,
}

const DELTA: &str = "assistant.message_delta";

// Such a piece: its text (None when it is a sub-agent's) and the message it belongs to.
struct Piece {
    text: Option<String>,
    message: Option<String>,
}

// Returns: The piece of the reply ``line`` holds; None when it is anything else or an odd one, for Python's json to read.
fn piece(line: &[u8]) -> Option<Piece> {
    memmem::find(line, DELTA.as_bytes())?;
    let Keyed(read) =
        serde_json::from_str::<Keyed<Line<'_>>>(std::str::from_utf8(line).ok()?).ok()?;
    if read.kind != DELTA {
        return None;
    }
    let Keyed(data) = read.data;
    let some = |id: &Option<Cow<'_, str>>| id.as_ref().is_some_and(|id| !id.is_empty());
    let own = !some(&read.agent_id) && !some(&data.parent_tool_call_id);
    Some(Piece {
        text: own.then(|| data.delta_content.into_owned()),
        message: data.message_id.map(Cow::into_owned),
    })
}

// ---- the turn

// A tool call the CLI reported: the tool, its server and its arguments.
struct Call<'py> {
    tool: Text,
    server: Text,
    arguments: Any<'py>,
}

// One turn being followed.
struct Turn<'a, 'py> {
    server: &'a Any<'py>,
    out: &'a Any<'py>,
    proc: &'a Any<'py>,
    // Ends the CLI's process: ``end(proc)``, or at once ``end(proc, True)``.
    end: &'a Any<'py>,
    gate: Option<Any<'py>>,
    search: bool,
    // The most model requests the turn may send as given (None: not bounded here), and how many it sent.
    bound: Option<&'a Any<'py>>,
    requests: i64,
    calls: HashMap<Text, Call<'py>>,
    texts: Vec<Text>,
    stop: Option<Dict<'py>>,
    // Why the account's policy keeps GitHub's server, and its search, off ("" when it does not).
    policy: Text,
    result: Option<Dict<'py>>,
    error: Option<Dict<'py>>,
}

impl<'py> Turn<'_, 'py> {
    fn py(&self) -> Python<'py> {
        self.server.py()
    }

    // Stops the turn for ``message``: its process is ended.
    fn halt(&mut self, code: &str, message: impl Into<Text>) -> PyResult<()> {
        let message: Text = message.into();
        self.stop = Some(dict!(self.py(), {"code" => code, "message" => message}));
        self.end.call1((self.proc,))?;
        Ok(())
    }

    fn halt_at_bound(&mut self) -> PyResult<()> {
        let most = match self.bound {
            Some(most) => string(most)?,
            None => "None".into(),
        };
        self.halt(
            "haskapRequestBound",
            say!("stopped at the request bound of ", most),
        )
    }

    // Returns: Whether the turn's requests reached its grant (the next would be past it).
    fn at_grant(&self) -> PyResult<bool> {
        match self.bound {
            Some(most) => {
                let most = near(&self.py().get_type::<pyo3::types::PyInt>().call1((most,))?)?;
                Ok(self.requests >= most.max(1))
            }
            None => Ok(false),
        }
    }

    // Returns: Whether a call of ``server``'s ``tool`` is the web search this session was granted.
    fn is_search(&self, server: &Text, tool: &Text) -> bool {
        self.search && server.is(SEARCH_SERVER) && tool.is(SEARCH_TOOL)
    }

    fn allowance(&self) -> PyResult<Bound<'py, Allowance>> {
        Ok(self.server.getattr("allowance")?.cast_into::<Allowance>()?)
    }

    // Calls the session's ``on_started`` with what ``item`` makes, when it has one.
    fn started(&self, item: impl FnOnce() -> PyResult<Dict<'py>>) -> PyResult<()> {
        let on_started = self.server.getattr("on_started")?;
        if !on_started.is_none() {
            on_started.call1((item()?,))?;
        }
        Ok(())
    }

    // Returns: The record of search ``id``: its query and, when it ran, the pages the CLI reports it found
    //   (``citableSources``), never a link only the answer beside them names; else why not.
    fn searched(
        &self,
        id: &Text,
        arguments: &Any<'py>,
        ok: bool,
        result: &Dict<'py>,
        error: &Any<'py>,
    ) -> PyResult<Dict<'py>> {
        let py = self.py();
        let mut found = Vec::new();
        for source in items(&get(result, "citableSources")?)? {
            if source.is_instance_of::<PyDict>() {
                found.push(dict!(py, {
                    "title" => text(&get(&source, "title")?)?, "url" => text(&get(&source, "url")?)?,
                    "snippet" => text(&get(&source, "content")?)?,
                }));
            }
        }
        let item = dict!(py, {
            "type" => "webSearch", "id" => id, "query" => text(&get(arguments, "query")?)?,
            "action" => dict!(py, {"type" => "search"}), "tool" => SEARCH, "results" => ok.then_some(found),
            "status" => if ok { "completed" } else { "failed" },
        });
        if !ok {
            let mut why = word(py, "");
            if error.is_instance_of::<PyDict>() {
                why = get(error, "message")?;
            }
            let none = "the search failed and the Copilot CLI gave no reason";
            let why = or_else(or_else(why, get(result, "content")?)?, word(py, none))?;
            item.set_item(
                "error",
                dict!(py, {"message" => first(&string(&why)?, 400)}),
            )?;
        }
        Allowance::stamp(&self.allowance()?, item, Text::default())
    }

    // Takes one event of the CLI.
    fn take(&mut self, event: &Dict<'py>) -> PyResult<()> {
        let py = self.py();
        let kind = get(event, "type")?;
        let data = dict_at(event, "data")?.unwrap_or_else(|| PyDict::new(py));
        let has = |key: &str| get(&data, key)?.is_truthy();
        if is(&kind, "assistant.turn_start") {
            self.requests += 1;
            self.out.setattr("requests", self.requests)?;
            if let Some(gate) = &self.gate {
                gate.call_method0("request")?;
            }
            if self.stop.is_some() && self.proc.call_method0("poll")?.is_none() {
                // A request after Haskap's stop: counted, and the process killed at once.
                self.end.call1((self.proc, true))?;
            }
        } else if is(&kind, "assistant.usage") {
            let count = |key: &str| int(&get(&data, key)?, 0);
            let used = dict!(py, {
                "model" => text(&get(&data, "model")?)?, "inputTokens" => count("inputTokens")?,
                "outputTokens" => count("outputTokens")?, "cachedInputTokens" => count("cacheReadTokens")?,
            });
            self.out
                .getattr("request_usage")?
                .call_method1("append", (used,))?;
        } else if is(&kind, "assistant.message") {
            // (What it says after Haskap stopped it is not the turn's answer.)
            if !has("parentToolCallId")? && self.stop.is_none() {
                let said = strip(&text(&get(&data, "content")?)?);
                if !said.is("") {
                    self.texts.push(said);
                }
            }
        } else if is(&kind, "tool.execution_start") {
            self.call(&data)?;
        } else if is(&kind, "tool.execution_complete") {
            self.called(&data)?;
        } else if is(&kind, "session.warning") {
            if is(&get(&data, "warningType")?, "policy") {
                self.policy = first(&text(&get(&data, "message")?)?, 400);
            }
        } else if is(&kind, "session.error") {
            let said = |key: &str| text(&get(&data, key)?);
            let sort = said("errorType")?;
            let named = if sort.is("") {
                "error".into()
            } else {
                sort.clone()
            };
            self.error = Some(dict!(py, {
                "code" => say!("copilot_", named), "message" => first(&said("message")?, 400), "errorType" => sort,
                "errorCode" => said("errorCode")?, "statusCode" => get(&data, "statusCode")?,
            }));
        } else if is(&kind, "result") {
            self.result = Some(event.clone());
        }
        Ok(())
    }

    // Takes a tool call the CLI starts.
    fn call(&mut self, data: &Dict<'py>) -> PyResult<()> {
        let py = self.py();
        let either = |one: &str, other: &str| -> PyResult<Text> {
            text(&or_else(get(data, one)?, get(data, other)?)?)
        };
        let id = text(&get(data, "toolCallId")?)?;
        let server = either("mcpServerName", "mcpConfigServerName")?;
        let tool = either("mcpToolName", "toolName")?;
        let arguments = or_empty(get(data, "arguments")?)?;
        if self.is_search(&server, &tool) {
            let allowance = self.allowance()?;
            if !Allowance::allows(&allowance, &id, 1)? {
                // Started past the session's allowance: no results are taken from it.
                let cap = whole_cap(&allowance)?;
                let started =
                    dict!(py, {"id" => &id, "query" => text(&get(&arguments, "query")?)?});
                let how = Stopped {
                    run: allowance.borrow().stopped_by_run(),
                    ..Stopped::default()
                };
                let item = stopped_item(&started, &cap, &word(py, SEARCH), how)?;
                add_item(self.server, self.out, &item)?;
                self.calls.remove(&id);
                if self.stop.is_none() {
                    self.halt(search_cap::CODE, search_cap::message(&cap))?;
                }
                return Ok(());
            }
            self.started(|| {
                Ok(dict!(py, {
                    "type" => "webSearch", "id" => &id, "status" => "inProgress",
                    "query" => text(&get(&arguments, "query")?)?,
                }))
            })?;
        }
        let ours = server.is(MCP_SERVER);
        if ours && let Some(gate) = &self.gate {
            gate.call_method1("started", (&tool, &arguments))?;
        }
        if !ours && self.stop.is_none() && self.at_grant()? {
            // A call the CLI answers itself, at the grant: its answer would go back in a request past it, with no hop of
            // Haskap's to hold. Ended now (the route's reserve covers a request already on its way).
            self.halt_at_bound()?;
        }
        if ours {
            self.started(|| {
                Ok(dict!(py, {
                    "type" => "mcpToolCall", "id" => &id, "tool" => &tool, "arguments" => &arguments,
                    "status" => "inProgress",
                }))
            })?;
        }
        let call = Call {
            tool,
            server,
            arguments,
        };
        self.calls.insert(id, call);
        Ok(())
    }

    // Takes a tool call that ended.
    fn called(&mut self, data: &Dict<'py>) -> PyResult<()> {
        let py = self.py();
        let id = text(&get(data, "toolCallId")?)?;
        let call = self.calls.remove(&id).unwrap_or_else(|| Call {
            tool: Text::default(),
            server: Text::default(),
            arguments: PyDict::new(py).into_any(),
        });
        let ok = get(data, "success")?.is_truthy()?;
        let result = dict_at(data, "result")?.unwrap_or_else(|| PyDict::new(py));
        let body = text(&get(&result, "content")?)?;
        let error = get(data, "error")?;
        if self.is_search(&call.server, &call.tool) {
            let item = self.searched(&id, &call.arguments, ok, &result, &error)?;
            return add_item(self.server, self.out, &item);
        }
        if !call.server.is(MCP_SERVER) {
            if ok && self.stop.is_none() {
                // A tool of the CLI's own ran: outside what Haskap allows.
                let tool = if call.tool.is("") {
                    "(unnamed)".into()
                } else {
                    call.tool
                };
                let tool: Text = tool.into_pyobject(py)?.repr()?.extract()?;
                let message = say!(
                    "the GitHub Copilot CLI ran its own tool ",
                    tool,
                    ", which Haskap does not allow"
                );
                self.server
                    .getattr("boundary")?
                    .set_item("broken", &message)?;
                self.halt("haskap_boundary", message)?;
            }
            return Ok(());
        }
        let failed = if ok {
            None
        } else {
            let mut why = word(py, "");
            if error.is_instance_of::<PyDict>() {
                why = get(&error, "message")?;
            }
            let why = if why.is_truthy()? {
                string(&why)?
            } else {
                body.clone()
            };
            Some(dict!(py, {"message" => first(&why, 400)}))
        };
        let said = dict!(py, {"type" => "text", "text" => first(&body, 4000)});
        let item = dict!(py, {
            "type" => "mcpToolCall", "server" => MCP_SERVER, "id" => id, "tool" => call.tool,
            "arguments" => call.arguments, "status" => if ok { "completed" } else { "failed" }, "error" => failed,
            "result" => dict!(py, {"content" => [said]}),
        });
        add_item(self.server, self.out, &item)?;
        if self.stop.is_none() && self.at_grant()? {
            // The grant is used: the next request would be past it (a call the gate passed only within the grant; this
            // holds a turn without one).
            self.halt_at_bound()?;
        }
        Ok(())
    }

    // Completes the turn's result once its process has ended.
    fn finish(self, usage_file: &PathBuf, errors: &Bound<'py, PyList>) -> PyResult<()> {
        let (py, out) = (self.py(), self.out);
        if self.search && !self.policy.is("") {
            let mut any = false;
            for item in out.getattr("items")?.try_iter()? {
                any |= is(&get(&item?, "type")?, "webSearch");
            }
            if !any {
                // The account may not use GitHub's server: said as the search it could not run.
                let error = dict!(py, {"message" => &self.policy}).into_any();
                let none = PyDict::new(py);
                let item = self.searched(&"policy".into(), none.as_any(), false, &none, &error)?;
                add_item(self.server, out, &item)?;
            }
        }
        let written = usage_of(py, usage_file)?;
        let usage = PyDict::new(py);
        for key in ["inputTokens", "outputTokens", "cachedInputTokens"] {
            let mut sum = number(py, 0);
            for one in out.getattr("request_usage")?.try_iter()? {
                sum = sum.add(one?.get_item(key)?)?;
            }
            usage.set_item(key, sum)?;
        }
        let reported = match &self.result {
            Some(result) => get(&or_empty(get(result, "usage")?)?, "premiumRequests")?,
            None => py.None().into_bound(py),
        };
        let premium = if reported.is_none() {
            get(&written, "totalPremiumRequestCost")?
        } else {
            reported
        };
        if is_number(&premium) {
            usage.set_item("premiumRequests", premium)?;
        }
        let credits = get(&written, "totalNanoAiu")?;
        if is_number(&credits) && credits.is_truthy()? {
            usage.set_item("aiCredits", credits.div(1e9)?)?;
        }
        out.setattr("usage", usage)?;
        let answer = self.texts.last().cloned().unwrap_or_default();
        out.setattr("text", &answer)?;
        if !self.texts.is_empty() {
            let item = dict!(py, {"type" => "agentMessage", "text" => answer});
            tell(self.server, &item)?;
        }
        let collection = dict!(py, {
            "source" => "copilot-jsonl", "answered" => !self.texts.is_empty(), "messages" => self.texts.len(),
        });
        out.setattr("collection", collection)?;
        if let Some(error) = self.stop.or(self.error) {
            out.setattr("status", "failed")?;
            return out.setattr("error", error);
        }
        let code = match &self.result {
            Some(result) => {
                if int(&get(result, "exitCode")?, 0)?.eq(0)? {
                    return out.setattr("status", "completed");
                }
                result.get_item("exitCode")?
            }
            None => None,
        };
        let code = code.map_or_else(|| self.proc.getattr("returncode"), Ok)?;
        let mut message = say!("the GitHub Copilot CLI ended with code ", string(&code)?);
        if !errors.is_empty() {
            let mut all = Text::default();
            for (n, line) in errors.iter().enumerate() {
                if n > 0 {
                    all.push(" ");
                }
                all.push(string(&line)?);
            }
            message.push(": ");
            message.push(first(&all, 300));
        }
        out.setattr("status", "failed")?;
        out.setattr(
            "error",
            dict!(py, {"code" => "haskapRuntimeExited", "message" => message}),
        )
    }
}

// Returns: The CLI's final usage file (``--usage-output-file``), or {}.
fn usage_of<'py>(py: Python<'py>, path: &PathBuf) -> PyResult<Dict<'py>> {
    let Ok(raw) = std::fs::read_to_string(path) else {
        return Ok(PyDict::new(py));
    };
    let read = line_of(PyString::new(py, &raw).as_any())?;
    Ok(read.unwrap_or_else(|| PyDict::new(py)))
}

// Follows the turn of process ``proc`` to its end and completes ``out`` (harness/subscription/copilot_runtime.py,
//   ``_drive``): its output's lines from ``lines`` (None: the last one), stopped at the request grant, a broken boundary, the time
//   limit or a cancel. ``errors`` holds the last lines of its stderr.
#[pyfunction]
#[expect(clippy::too_many_arguments, reason = "each is one setting of the turn")]
fn follow<'py>(
    server: &Any<'py>,
    proc: &Any<'py>,
    out: &Any<'py>,
    lines: &Any<'py>,
    errors: &Bound<'py, PyList>,
    timeout: &Any<'py>,
    cancelled: &Any<'py>,
    max_requests: Option<&Any<'py>>,
    usage_file: PathBuf,
    draft: &Any<'py>,
    end: &Any<'py>,
) -> PyResult<()> {
    let py = server.py();
    let deadline = Instant::now() + seconds(timeout)?;
    let gate = server.getattr("gate")?;
    let held = if gate.is_none() {
        None
    } else {
        Some(gate.getattr("held")?)
    };
    let shown = !draft.getattr("on_text")?.is_none();
    let mut turn = Turn {
        server,
        out,
        proc,
        end,
        gate: (!gate.is_none()).then_some(gate),
        search: server.getattr("search")?.is_truthy()?,
        bound: max_requests,
        requests: near(&out.getattr("requests")?)?,
        calls: HashMap::new(),
        texts: Vec::new(),
        stop: None,
        policy: Text::default(),
        result: None,
        error: None,
    };
    loop {
        if turn.stop.is_none() {
            if server.getattr("_cut")?.is_truthy()? {
                turn.halt("haskapTurnedOff", "the connection was turned off")?;
            } else if cancelled.call0()?.is_truthy()? {
                turn.halt("haskapCancelled", "the turn was cancelled")?;
            } else if Instant::now() > deadline {
                let limit = string(&py.get_type::<pyo3::types::PyInt>().call1((timeout,))?)?;
                let message = say!("the turn did not end within ", limit, "s");
                turn.halt("haskapTimeout", message)?;
            } else if let Some(held) = &held
                && held.call_method0("is_set")?.is_truthy()?
            {
                // A tool result would have gone back past the grant: held, the turn ends.
                turn.halt_at_bound()?;
            }
        }
        // The last delta of a burst, passed on once its quarter second is up.
        if shown {
            draft.call_method0("tick")?;
        }
        let Some(raw) = next_of(lines, Some(0.25))? else {
            continue;
        };
        if raw.is_none() {
            break;
        }
        if let Ok(line) = raw.cast::<PyBytes>()
            && let Some(piece) = piece(line.as_bytes())
        {
            // The reply so far, for the page only: never the turn's answer.
            if shown && turn.stop.is_none() && piece.text.is_some() {
                draft.call_method1("add", (piece.text, piece.message))?;
            }
            continue;
        }
        let Some(event) = line_of(&raw)? else {
            continue;
        };
        if is(&get(&event, "type")?, DELTA) {
            let data = dict_at(&event, "data")?.unwrap_or_else(|| PyDict::new(py));
            if turn.stop.is_none()
                && !get(&event, "agentId")?.is_truthy()?
                && !get(&data, "parentToolCallId")?.is_truthy()?
            {
                let added = (get(&data, "deltaContent")?, get(&data, "messageId")?);
                draft.call_method1("add", added)?;
            }
        } else {
            turn.take(&event)?;
        }
    }
    let late = haskaps(py, "subprocess", "TimeoutExpired")?;
    let limit = dict!(py, {"timeout" => 10});
    match proc.call_method("wait", (), Some(&limit)) {
        Err(e) if !e.matches(py, late)? => return Err(e),
        _ => (),
    }
    if proc.call_method0("poll")?.is_none() {
        end.call1((proc, true))?;
    }
    turn.finish(&usage_file, errors)
}

// ---- the gate

// Returns: The arguments of the tool call ``line`` asks for ({"name", "arguments"}); None when it asks for none. Errors:
//   Python's own (one nested too deep).
#[pyfunction]
fn tool_call<'py>(line: &Any<'py>) -> PyResult<Option<Dict<'py>>> {
    if let Ok(raw) = line.cast::<PyBytes>()
        && memmem::find(raw.as_bytes(), b"tools/call").is_none()
        && memchr::memchr2(b'\\', 0, raw.as_bytes()).is_none()
    {
        // (No need to read the CLI's own bookkeeping. A backslash may spell the name another way, and a zero byte is one of
        // the wider encodings json reads too.)
        return Ok(None);
    }
    let msg = match loads(line) {
        Ok(msg) => msg,
        Err(e) if e.is_instance_of::<pyo3::exceptions::PyValueError>(line.py()) => return Ok(None),
        Err(e) => return Err(e),
    };
    if !msg.is_instance_of::<PyDict>() || !is(&get(&msg, "method")?, "tools/call") {
        return Ok(None);
    }
    Ok(Some(
        dict_at(&msg, "params")?.unwrap_or_else(|| PyDict::new(line.py())),
    ))
}

// ---- what a failed turn was

// Returns: What failed turn ``result`` was: a Haskap stop by its code; the CLI's ``session.error`` by its ``errorType``
//   (authentication: the sign-in; quota: the plan's allowance; rate_limit: a rate limit without a reset time; authorization
//   or policy: the model is not enabled for the account); else ambiguous. None for a completed turn.
#[pyfunction]
fn failure_of<'py>(result: &Any<'py>) -> PyResult<Option<Failure<'py>>> {
    let py = result.py();
    if is(&result.getattr("status")?, "completed") {
        return Ok(None);
    }
    let error = or_empty(result.getattr("error")?)?;
    let of = |key: &str| text(&get(&error, key)?);
    let code = of("code")?;
    let mut msg = of("message")?;
    if msg.is("") {
        msg = "the turn failed".into();
    }
    let given =
        |kind, msg: Text, status, code: Text| Ok(Some(Failure::new(kind, msg, status, code)));
    for (own, kind) in [
        ("haskapRequestBound", BOUND),
        ("haskap_boundary", REFUSED),
        ("haskapTimeout", ROLE),
        ("haskapCancelled", ROLE),
        ("haskapTurnedOff", REFUSED),
        ("haskapRuntimeExited", AMBIGUOUS),
        ("haskapRuntimeUnavailable", AMBIGUOUS),
    ] {
        if code.is(own) {
            return given(kind, msg, None, code);
        }
    }
    let kind = of("errorType")?;
    let status = get(&error, "statusCode")?;
    let status = status
        .is_instance_of::<pyo3::types::PyInt>()
        .then_some(status);
    let or = |other: i64| -> PyResult<Option<Any<'py>>> {
        Ok(Some(match &status {
            Some(status) if status.is_truthy()? => status.clone(),
            _ => number(py, other),
        }))
    };
    let sub = of("errorCode")?;
    let named = |other: &str| {
        if sub.is("") {
            say!("copilot_", other)
        } else {
            say!("copilot_", &sub)
        }
    };
    if kind.is("authentication") {
        let msg = "GitHub refused the Copilot sign-in; sign in again in Settings, Models.";
        return given(AUTH, msg.into(), or(401)?, "copilot_signin_refused".into());
    }
    if kind.is("quota") {
        return given(EXHAUSTED, msg, or(402)?, named("quota"));
    }
    if kind.is("rate_limit") {
        return given(RATE_UNKNOWN, msg, or(429)?, named("rate_limited"));
    }
    if kind.is("authorization") || kind.is("policy") {
        return given(UNSUPPORTED, msg, or(403)?, "copilot_model_policy".into());
    }
    if kind.is("context_limit") {
        return given(ROLE, msg, status, "haskapContextLimit".into());
    }
    if let Some(at) = &status
        && at.ge(500)?
    {
        return given(OUTAGE, msg, status, "copilot_service".into());
    }
    let code = if code.is("") {
        "copilot_error".into()
    } else {
        code
    };
    given(AMBIGUOUS, first(&msg, 400), status, code)
}

// What harness/subscription/copilot_runtime.py calls.
#[pymodule(name = "copilot_runtime")]
pub mod part {
    #[pymodule_export]
    const AGENT_PROMPT_MAX: usize = super::AGENT_PROMPT_MAX;
    #[pymodule_export]
    use super::{agent_file, failure_of, follow, tool_call};
}
