// harness/platform/shared/native/src/subscription/claude_runtime.rs
// Purpose: What one turn of Claude Code says, line by line, and what comes of it: each printed line read, the turn's
//   state, Haskap's boundary checked, requests and tokens counted, searches allowed or refused, the ended turn's
//   result, and what a failed one was. Starting Claude Code, its sandbox, its pipes and the loop that waits on it are
//   Python (harness/subscription/claude_runtime.py), as are the callbacks called from here.
// Used by: harness/subscription/claude_runtime.py, through harness/platform/shared/native/src/lib.rs.

use std::borrow::Cow;
use std::collections::{HashMap, HashSet};
use std::path::PathBuf;
use std::sync::LazyLock;

use memchr::memmem;
use pyo3::exceptions::PyValueError;
use pyo3::prelude::*;
use pyo3::types::{PyBytes, PyDict, PyInt, PyList, PyString};
use regex::Regex;
use serde::Deserialize;
use serde::de::IgnoredAny;

use crate::data::{Any, Dict, as_dict, dict, int, is, items, string, text};
use crate::providers::zai;
use crate::py::{Text, dumps, get, loads};
use crate::subscription::classify::{
    AMBIGUOUS, AUTH, BOUND, EXHAUSTED, Failure, OUTAGE, RATE_UNKNOWN, REFUSED, ROLE, UNSUPPORTED,
    near, number,
};
use crate::subscription::search_cap::{Allowance, Stopped, stopped_item, whole_cap};
use crate::subscription::{
    Keyed, dict_at, first, float, haskaps, is_flag, is_number, or_else, or_empty, pattern, say,
    split_lines, strip, tail_of,
};

const MCP_SERVER: &str = "haskap";
const TOOL_PREFIX: &str = "mcp__haskap__";
// The tool Claude Code gives a structured answer through.
const ANSWER_TOOL: &str = "StructuredOutput";
// The model Claude Code names on its own notices, which are not requests.
const SYNTHETIC: &str = "<synthetic>";
const GLM_SEARCH_SERVER: &str = "web-search-prime";
const GLM_SEARCH_TOOLS: [&str; 2] = [
    "mcp__web-search-prime__web_search_prime",
    "mcp__web-search-prime__webSearchPrime",
];
// The two inert plugins the supported native Claude Code reports even with customizations disabled.
const BUILTIN_PLUGINS: [&str; 2] = ["cc-plugin-agents-md", "cc-plugin-plugin-authoring"];

// ---- one line

// A partial message of Claude Code (``--include-partial-messages``), as far as the reply so far needs it.
#[derive(Deserialize)]
struct Line<'a> {
    #[serde(borrow, rename = "type")]
    kind: Cow<'a, str>,
    #[serde(borrow)]
    event: Keyed<Partial<'a>>,
    parent_tool_use_id: Option<IgnoredAny>,
}

#[derive(Deserialize)]
struct Partial<'a> {
    #[serde(borrow, rename = "type")]
    kind: Cow<'a, str>,
    #[serde(borrow, default)]
    delta: Option<Keyed<Piece<'a>>>,
    #[serde(borrow, default)]
    content_block: Option<Keyed<Piece<'a>>>,
}

#[derive(Deserialize)]
struct Piece<'a> {
    #[serde(borrow, default, rename = "type")]
    kind: Option<Cow<'a, str>>,
    #[serde(borrow, default)]
    text: Option<Cow<'a, str>>,
    #[serde(borrow, default)]
    name: Option<Cow<'a, str>>,
}

// Returns: The partial message ``line`` is, with only what ``partial`` reads of it (None inside for one it passes
//   over: thinking, a tool call's arguments, a sub-agent's); None when the line is anything else or an odd one, for
//   Python's json to read. Most lines of a turn are these: they are read here without making Python's objects of them.
fn partial_line<'py>(py: Python<'py>, line: &[u8]) -> PyResult<Option<Option<Any<'py>>>> {
    if memmem::find(line, b"\"stream_event\"").is_none() {
        return Ok(None);
    }
    let Ok(Keyed(read)) = std::str::from_utf8(line)
        .map_err(|_| ())
        .and_then(|line| serde_json::from_str::<Keyed<Line<'_>>>(line).map_err(|_| ()))
    else {
        return Ok(None);
    };
    if read.kind != "stream_event" {
        return Ok(None);
    }
    if read.parent_tool_use_id.is_some() {
        return Ok(Some(None));
    }
    let of = |piece: &Option<Keyed<Piece<'_>>>, kind: &str| {
        piece
            .as_ref()
            .is_some_and(|piece| piece.0.kind.as_deref() == Some(kind))
    };
    let read = read.event.0;
    let event = match &*read.kind {
        "message_start" => dict!(py, {"type" => "message_start"}),
        "content_block_start" if of(&read.content_block, "tool_use") => {
            let name = read.content_block.and_then(|block| block.0.name);
            let block = dict!(py, {"type" => "tool_use", "name" => name.as_deref()});
            dict!(py, {"type" => "content_block_start", "content_block" => block})
        }
        "content_block_delta" if of(&read.delta, "text_delta") => {
            let text = read.delta.and_then(|delta| delta.0.text);
            let delta = dict!(py, {"type" => "text_delta", "text" => text.as_deref()});
            dict!(py, {"type" => "content_block_delta", "delta" => delta})
        }
        _ => return Ok(Some(None)),
    };
    let made = dict!(py, {"type" => "stream_event", "event" => event});
    Ok(Some(Some(made.into_any())))
}

// Returns: The event one printed line holds, None for one that is none or says nothing the turn reads.
#[pyfunction]
fn read<'py>(line: &Any<'py>) -> PyResult<Option<Any<'py>>> {
    let py = line.py();
    if let Ok(raw) = line.cast::<PyBytes>()
        && let Some(partial) = partial_line(py, raw.as_bytes())?
    {
        return Ok(partial);
    }
    match loads(line) {
        Ok(event) => Ok(Some(event).filter(|event| event.is_instance_of::<PyDict>())),
        Err(e) if e.is_instance_of::<PyValueError>(py) => Ok(None),
        Err(e) => Err(e),
    }
}

// ---- the turn

// What one turn has seen so far.
#[pyclass]
pub struct Turn {
    // The session's last ``cost-state`` before the turn (``cost_state``).
    #[pyo3(get, set)]
    prior: Option<Py<PyAny>>,
    // The model responses read, by message id, in the order of the result's ``request_usage``.
    #[pyo3(get, set)]
    ids: Py<PyList>,
    // The tool calls with no result yet: the tool and its arguments, by call id.
    calls: HashMap<Text, (Text, Py<PyAny>)>,
    // The assistant's texts, put together, and how many they were.
    text: Text,
    texts: usize,
    #[pyo3(get, set)]
    result: Option<Py<PyAny>>,
    rate: Option<Py<PyDict>>,
    error: Text,
    retries: u64,
    retry_error: Text,
    retry_status: Option<Py<PyAny>>,
    #[pyo3(get, set)]
    stop: Option<String>,
    #[pyo3(get, set)]
    sigint: bool,
    #[pyo3(get, set)]
    killed: bool,
    #[pyo3(get)]
    credits: bool,
    #[pyo3(get)]
    boundary_broken: bool,
    initialized: bool,
    #[pyo3(get)]
    boundary_detail: Text,
    #[pyo3(get, set)]
    eof: bool,
    // Claude Code's API-error notice, when it is the turn's last word on a model response: the error category, else
    // "". And whether the last model response carried an answer (text or the StructuredOutput call), not only a tool
    // call.
    cut: Text,
    answered: bool,
    // The searches asked for past the session's allowance, by call id; and those Haskap allowed when Claude Code
    // asked (``permission``).
    over: HashSet<Text>,
    permitted: HashSet<Text>,
    // The model requests the allowed ``WebSearch`` calls sent (Claude subscription), and the turn's request bound
    // they share with its loop (None: not bounded here).
    #[pyo3(get, set)]
    search_requests: usize,
    #[pyo3(get, set)]
    bound: Option<i64>,
    // The reply so far, for the turn's ``on_text`` (harness.subscription.draft_text.Draft; None: nobody asked).
    #[pyo3(get, set)]
    draft: Option<Py<PyAny>>,
}

#[pymethods]
impl Turn {
    #[new]
    fn new(py: Python<'_>) -> Self {
        Turn {
            prior: None,
            ids: PyList::empty(py).unbind(),
            calls: HashMap::new(),
            text: Text::default(),
            texts: 0,
            result: None,
            rate: None,
            error: Text::default(),
            retries: 0,
            retry_error: Text::default(),
            retry_status: None,
            stop: None,
            sigint: false,
            killed: false,
            credits: false,
            boundary_broken: false,
            initialized: false,
            boundary_detail: Text::default(),
            eof: false,
            cut: Text::default(),
            answered: false,
            over: HashSet::new(),
            permitted: HashSet::new(),
            search_requests: 0,
            bound: None,
            draft: None,
        }
    }

    // Decides, after event ``ev`` was taken, whether the turn is to be stopped: at its request bound, outside
    // Haskap's boundary, or on usage credits when ``stop_on_credits``. (One already stopped stays as it is.)
    fn after(&mut self, ev: &Any<'_>, stop_on_credits: bool) -> PyResult<()> {
        let why = if self.stop.is_some() {
            return Ok(());
        } else if self.at_bound(ev)? {
            "bound"
        } else if self.boundary_broken {
            "boundary"
        } else if self.credits && stop_on_credits {
            "credits"
        } else {
            return Ok(());
        };
        self.stop = Some(why.into());
        Ok(())
    }

    // Returns: Whether the turn stops at its request bound at this event: the loop asks for a tool other than the
    //   answer, at least one search was allowed, and the loop's requests plus its searches' reach the bound they
    //   share. Claude Code's ``--max-turns`` counts only the loop's, and holds the bound alone when no search was
    //   made.
    fn at_bound(&self, ev: &Any<'_>) -> PyResult<bool> {
        if !is(&get(ev, "type")?, "assistant") || !get(ev, "parent_tool_use_id")?.is_none() {
            return Ok(false);
        }
        let Some(message) = dict_at(ev, "message")? else {
            return Ok(false);
        };
        let mut goes_on = false;
        for block in items(&get(&message, "content")?)? {
            if let Some(block) = as_dict(&block)
                && is(&get(&block, "type")?, "tool_use")
                && !is(&get(&block, "name")?, ANSWER_TOOL)
            {
                goes_on = true;
                break;
            }
        }
        let Some(bound) = self.bound.filter(|_| goes_on && self.search_requests > 0) else {
            return Ok(false);
        };
        Ok(self.requests(ev.py()) as i64 >= bound)
    }
}

// The runtime the turn is of: Python's ClaudeRuntime, whose names these are.
struct Runtime<'a, 'py>(&'a Any<'py>);

impl<'py> Runtime<'_, 'py> {
    fn get(&self, name: &str) -> PyResult<Any<'py>> {
        self.0.getattr(name)
    }

    fn is(&self, name: &str) -> PyResult<bool> {
        self.get(name)?.is_truthy()
    }

    // Returns: The record of what the session was held to.
    fn boundary(&self) -> PyResult<Dict<'py>> {
        Ok(self.get("boundary")?.cast_into()?)
    }

    fn allowance(&self) -> PyResult<Bound<'py, Allowance>> {
        Ok(self.get("allowance")?.cast_into()?)
    }

    // Tells ``listener`` (``on_item``, ``on_started``) of ``item``, when somebody listens.
    fn tell(&self, listener: &str, item: &Dict<'py>) -> PyResult<()> {
        let listener = self.get(listener)?;
        if !listener.is_none() {
            listener.call1((item,))?;
        }
        Ok(())
    }

    fn declined(&self, tool: &Text) -> PyResult<()> {
        self.get("declined")?.call_method1("append", (tool,))?;
        Ok(())
    }

    // Adds ``n`` to number ``key`` of the boundary record.
    fn add(&self, key: &str, n: usize) -> PyResult<()> {
        let boundary = self.boundary()?;
        boundary.set_item(key, int(&get(&boundary, key)?, 0)?.add(n)?)
    }

    // Returns: The search this turn was granted, "" for none.
    fn granted(&self) -> PyResult<Granted> {
        Ok(match self.get("search_tool")?.extract::<Text>()? {
            tool if tool.is("") => Granted::Nothing,
            tool if tool.is(GLM_SEARCH_TOOLS[0]) => Granted::Zai,
            tool => Granted::Tool(tool),
        })
    }
}

// The one search tool a turn may run beside Haskap's tools: none, Z.ai's (either of its names), or the one named.
enum Granted {
    Nothing,
    Zai,
    Tool(Text),
}

impl Granted {
    fn is(&self, name: &Text) -> bool {
        match self {
            Granted::Nothing => false,
            Granted::Zai => GLM_SEARCH_TOOLS.iter().any(|tool| name.is(tool)),
            Granted::Tool(tool) => !name.is("") && name == tool,
        }
    }
}

fn native_enabled(py: Python<'_>) -> PyResult<bool> {
    haskaps(py, "harness.subscription.native_claude", "enabled")?
        .call0()?
        .is_truthy()
}

// Returns: ``text`` without ``start`` before it.
fn without(text: &Text, start: &str) -> Text {
    match text.as_ref().strip_prefix(start.as_bytes()) {
        Some(rest) => Text::part(rest),
        None => text.clone(),
    }
}

// Returns: ``{"message": ...}`` with at most 400 characters of ``text``, or None when nothing failed.
fn failure_message<'py>(py: Python<'py>, failed: bool, text: &Text) -> PyResult<Any<'py>> {
    Ok(if failed {
        dict!(py, {"message" => first(text, 400)}).into_any()
    } else {
        py.None().into_bound(py)
    })
}

impl Turn {
    // Returns: The requests sent so far: the loop's and the searches' own.
    fn requests(&self, py: Python<'_>) -> usize {
        self.ids.bind(py).len() + self.search_requests
    }

    fn broken(&mut self, detail: Text) {
        self.boundary_broken = true;
        self.boundary_detail = detail;
    }

    // Takes one stream-json event into the turn: ``system/init`` checked against Haskap's boundary, each model
    // response's usage and text (Claude Code's own notices not counted; a cut-response notice remembered), tool
    // results as items (searches as ``webSearch`` items; a search not asked about, or a foreign tool that ran, breaks
    // the boundary), rate-limit and usage-credit reports, compactions, retries, permission requests (``permission``)
    // and the final ``result``.
    fn take<'py>(&mut self, rt: &Runtime<'_, 'py>, ev: &Any<'py>, out: &Any<'py>) -> PyResult<()> {
        let kind = get(ev, "type")?;
        if is(&kind, "stream_event") {
            // Read for the reply so far only. Every check below reads the complete ``assistant`` event that follows,
            // as without partial messages.
            self.partial(ev)
        } else if is(&kind, "assistant") {
            self.assistant(rt, ev, out)
        } else if is(&kind, "user") {
            self.results(rt, ev, out)
        } else if is(&kind, "rate_limit_event") {
            self.limits(ev, out)
        } else if is(&kind, "control_request") {
            self.permission(rt, ev, out)
        } else if is(&kind, "result") {
            self.result = Some(ev.clone().unbind());
            Ok(())
        } else if is(&kind, "system") {
            let which = get(ev, "subtype")?;
            if is(&which, "init") {
                self.started(rt, ev)
            } else if is(&which, "compact_boundary") {
                compacted(ev, out)
            } else if is(&which, "api_retry") {
                self.retries += 1;
                self.retry_error = text(&get(ev, "error")?)?;
                self.retry_status = Some(get(ev, "error_status")?.unbind());
                Ok(())
            } else {
                Ok(())
            }
        } else {
            Ok(())
        }
    }

    // Takes one partial message (a Messages API stream event) into the reply so far: a ``message_start`` begins a new
    // model response, whose draft starts again (the turn's answer is its last response), each text delta adds its
    // text, and the start of a ``tool_use`` block says which tool the model is writing a call to (Draft.tool: the page
    // shows it until the call runs, since a long call, a whole plan, prints no text). Anything else, a sub-agent's, or
    // one not of that shape is passed over.
    fn partial(&self, ev: &Any<'_>) -> PyResult<()> {
        let event = get(ev, "event")?;
        let Some(draft) = self.draft.as_ref().map(|draft| draft.bind(ev.py())) else {
            return Ok(());
        };
        if !get(ev, "parent_tool_use_id")?.is_none() || !event.is_instance_of::<PyDict>() {
            return Ok(());
        }
        let kind = get(&event, "type")?;
        if is(&kind, "message_start") {
            draft.call_method0("restart")?;
        } else if is(&kind, "content_block_start") {
            if let Some(block) = dict_at(&event, "content_block")?
                && is(&get(&block, "type")?, "tool_use")
            {
                draft.call_method1("tool", (text(&get(&block, "name")?)?,))?;
            }
        } else if is(&kind, "content_block_delta")
            && let Some(delta) = dict_at(&event, "delta")?
            && is(&get(&delta, "type")?, "text_delta")
        {
            draft.call_method1("add", (get(&delta, "text")?,))?;
        }
        Ok(())
    }

    // Takes ``system/init``: what Claude Code says it runs with, held against Haskap's boundary.
    fn started(&mut self, rt: &Runtime<'_, '_>, ev: &Any<'_>) -> PyResult<()> {
        let py = ev.py();
        self.initialized = true;
        let init = PyDict::new(py);
        for key in [
            "session_id",
            "model",
            "tools",
            "mcp_servers",
            "apiKeySource",
            "claude_code_version",
            "permissionMode",
        ] {
            init.set_item(key, get(ev, key)?)?;
        }
        let how_many = |key: &str| -> PyResult<usize> {
            let value = get(ev, key)?;
            if value.is_truthy()? {
                value.len()
            } else {
                Ok(0)
            }
        };
        let (agents, skills) = (how_many("agents")?, how_many("skills")?);
        init.set_item("agents", agents)?;
        init.set_item("skills", skills)?;
        let plugins = items(&get(ev, "plugins")?)?;
        let names: Vec<_> = plugins
            .iter()
            .filter(|plugin| plugin.is_instance_of::<PyDict>())
            .map(|plugin| get(plugin, "name"))
            .collect::<PyResult<_>>()?;
        init.set_item("plugins", names)?;
        rt.get("inits")?.call_method1("append", (init,))?;

        let servers = PyDict::new(py);
        for server in items(&get(ev, "mcp_servers")?)? {
            if server.is_instance_of::<PyDict>() {
                servers.set_item(
                    string(&get(&server, "name")?)?,
                    string(&get(&server, "status")?)?,
                )?;
            }
        }
        rt.0.setattr("mcp_servers", &servers)?;
        let tools: Vec<Text> = items(&get(ev, "tools")?)?
            .iter()
            .map(string)
            .collect::<PyResult<_>>()?;
        let source = get(ev, "apiKeySource")?;
        let record = rt.boundary()?;
        record.set_item("tools_offered", &tools)?;
        record.set_item("api_key_source", &source)?;
        record.set_item("session", get(ev, "session_id")?)?;
        record.set_item("model", get(ev, "model")?)?;
        record.set_item("cli_version_reported", get(ev, "claude_code_version")?)?;
        record.set_item("mcp_servers", servers.copy()?)?;

        // Claude Code's tool pool. Its inert placeholder is added to a request only, never here: a tool of that name
        // here is a tool, foreign as any other (claude_placeholder).
        let granted = rt.granted()?;
        let foreign: Vec<&Text> = tools
            .iter()
            .filter(|tool| {
                !tool.starts_with(TOOL_PREFIX) && !tool.is(ANSWER_TOOL) && !granted.is(tool)
            })
            .collect();
        let zais = !matches!(granted, Granted::Nothing) && rt.is("glm")?;
        let others: Vec<Text> = servers
            .keys()
            .iter()
            .map(|name| string(&name))
            .collect::<PyResult<_>>()?;
        let others: Vec<&Text> = others
            .iter()
            .filter(|name| !name.is(MCP_SERVER) && !(zais && name.is(GLM_SEARCH_SERVER)))
            .collect();
        let sourced = !source.is_none() && !is(&source, "none");
        if sourced || !foreign.is_empty() || !others.is_empty() {
            let listed = |names: &[&Text]| -> PyResult<Text> {
                if names.is_empty() {
                    Ok("only Haskap\u{2019}s".into())
                } else {
                    string(PyList::new(py, names)?.as_any())
                }
            };
            self.broken(say![
                "api key source ",
                source.repr()?.extract::<Text>()?,
                ", tools ",
                listed(&foreign)?,
                ", servers ",
                listed(&others)?,
            ]);
        }
        if native_enabled(py)? {
            // The supported CLI reports two inert builtin plugins even with customizations disabled. They must offer
            // no skills or agents; any user/plugin tool or server still fails the checks above.
            let mut unknown = skills > 0 || agents > 0;
            for plugin in &plugins {
                let inert = match as_dict(plugin) {
                    Some(plugin) => {
                        let name = get(&plugin, "name")?;
                        is(&get(&plugin, "path")?, "builtin")
                            && BUILTIN_PLUGINS.iter().any(|known| is(&name, known))
                    }
                    None => false,
                };
                unknown |= !inert;
            }
            if unknown {
                self.broken("native Claude loaded unexpected customizations".into());
            }
        }
        Ok(())
    }

    // Takes one ``assistant`` event: one content block of a model response, or a notice of Claude Code's own.
    fn assistant<'py>(
        &mut self,
        rt: &Runtime<'_, 'py>,
        ev: &Any<'py>,
        out: &Any<'py>,
    ) -> PyResult<()> {
        let py = ev.py();
        let message = or_empty(get(ev, "message")?)?;
        let notice = is(&get(&message, "model")?, SYNTHETIC);
        let own = get(ev, "parent_tool_use_id")?.is_none();
        let id = get(&message, "id")?;
        let response = !notice && id.is_truthy()?;
        if response && own {
            let ids = self.ids.bind(py);
            let usage = or_empty(get(&message, "usage")?)?;
            let count = |key: &str| int(&get(&usage, key)?, 0);
            if !ids.contains(&id)? {
                ids.append(&id)?;
                // (Its searches are counted from the session's usage, which holds the WebSearch side requests too:
                // ``finish``.)
                let cached = count("cache_read_input_tokens")?;
                let input = count("input_tokens")?
                    .add(&cached)?
                    .add(count("cache_creation_input_tokens")?)?;
                let one = dict!(py, {
                    "inputTokens" => &input, "cachedInputTokens" => cached,
                    "outputTokens" => count("output_tokens")?,
                });
                out.getattr("request_usage")?
                    .call_method1("append", (one,))?;
                // The context the request was given: its whole input.
                out.getattr("context")?
                    .set_item("last_input_tokens", input)?;
            } else {
                // Another content block of the same response: its output so far, where Claude Code reports more than
                // before.
                let one = out.getattr("request_usage")?.get_item(ids.index(&id)?)?;
                let (before, now) = (one.get_item("outputTokens")?, count("output_tokens")?);
                one.set_item("outputTokens", if now.gt(&before)? { now } else { before })?;
            }
        }
        let error = get(ev, "error")?;
        if error.is_truthy()? {
            self.error = string(&error)?;
        }
        let blocks = get(&message, "content")?;
        if own {
            // Whether the turn's last word on a model response is Claude Code's own report that the request failed
            // (its API-error notice): from 2.1.288 Claude Code goes on from a response cut mid-stream ("Connection
            // lost mid-response. The response above may be incomplete") and still ends the turn in success, with
            // whatever of the answer had arrived. A later response clears it.
            if get(ev, "is_api_error_message")?.is_truthy()? || notice && error.is_truthy()? {
                self.cut = if error.is_truthy()? {
                    string(&error)?
                } else {
                    "api_error".into()
                };
            } else if response {
                self.cut = Text::default();
                // Whether this response carries an answer (text, or the StructuredOutput call) rather than only a
                // tool call.
                self.answered = false;
                for block in items(&blocks)? {
                    if let Some(block) = as_dict(&block)
                        && (is(&get(&block, "type")?, "text")
                            || is(&get(&block, "name")?, ANSWER_TOOL))
                    {
                        self.answered = true;
                        break;
                    }
                }
            }
        }
        for block in items(&blocks)? {
            let Some(block) = as_dict(&block) else {
                continue;
            };
            let kind = get(&block, "type")?;
            if is(&kind, "tool_use") {
                let name = text(&get(&block, "name")?)?;
                if name.is(ANSWER_TOOL) {
                    continue;
                }
                let call = string(&get(&block, "id")?)?;
                let arguments = or_empty(get(&block, "input")?)?;
                let started = dict!(py, {
                    "type" => "mcpToolCall", "id" => &call, "tool" => without(&name, TOOL_PREFIX),
                    "arguments" => &arguments, "status" => "inProgress",
                });
                // (One refused when Claude Code asked, ``permission``, is on the record already, and was never sent.)
                let refused = self.over.contains(&call);
                self.calls.insert(call, (name, arguments.unbind()));
                if !refused {
                    rt.tell("on_started", &started)?;
                }
            } else if is(&kind, "text") && !notice {
                self.text.push(text(&get(&block, "text")?)?);
                self.texts += 1;
            }
        }
        Ok(())
    }

    // Takes one ``user`` event: the results of tool calls, each an item of the turn.
    fn results<'py>(
        &mut self,
        rt: &Runtime<'_, 'py>,
        ev: &Any<'py>,
        out: &Any<'py>,
    ) -> PyResult<()> {
        let message = or_empty(get(ev, "message")?)?;
        let content = get(&message, "content")?;
        let Ok(content) = content.cast::<PyList>() else {
            return Ok(());
        };
        for block in content {
            let Some(block) = as_dict(&block) else {
                continue;
            };
            if !is(&get(&block, "type")?, "tool_result") {
                continue;
            }
            let id = string(&get(&block, "tool_use_id")?)?;
            // (A search past the allowance is on the record already, with no results, whatever its result says.)
            if let Some((tool, arguments)) = self.calls.remove(&id)
                && !self.over.contains(&id)
            {
                let arguments = arguments.into_bound(ev.py());
                let item = self.result_item(rt, ev, &block, id, &tool, arguments)?;
                out.getattr("items")?.call_method1("append", (&item,))?;
                rt.tell("on_item", &item)?;
            }
        }
        Ok(())
    }

    // Returns: The item of one finished call to ``tool``. A search not asked about and a tool of Claude Code's own
    //   that ran break the boundary.
    fn result_item<'py>(
        &mut self,
        rt: &Runtime<'_, 'py>,
        ev: &Any<'py>,
        block: &Dict<'py>,
        id: Text,
        tool: &Text,
        arguments: Any<'py>,
    ) -> PyResult<Dict<'py>> {
        let py = ev.py();
        let content = get(block, "content")?;
        let said = match content.cast::<PyList>() {
            Ok(parts) => {
                let mut said = Text::default();
                let mut first = true;
                for part in parts {
                    if let Some(part) = as_dict(&part) {
                        if !first {
                            said.push(" ");
                        }
                        first = false;
                        said.push(text(&get(&part, "text")?)?);
                    }
                }
                said
            }
            Err(_) => text(&content)?,
        };
        let failed = get(block, "is_error")?.is_truthy()?;
        let status = if failed { "failed" } else { "completed" };
        if rt.granted()?.is(tool) {
            if !self.permitted.contains(&id) {
                // A search Claude Code ran without asking Haskap first: outside the session's limits, whatever it
                // returned.
                let tool = tool.into_pyobject(py)?.repr()?.extract::<Text>()?;
                self.broken(say![
                    "it ran ",
                    tool,
                    " without asking Haskap, which allows each search before it is sent",
                ]);
            }
            // The search this session was granted, run by Claude Code (or, on the GLM plan, by Z.ai's server): the
            // role's search, on the record as one (harness.providers.search.native).
            let mut query = get(&arguments, "query")?;
            if !query.is_truthy()? {
                query = get(&arguments, "search_query")?;
            }
            let item = dict!(py, {
                "type" => "webSearch", "id" => id, "tool" => tool, "query" => text(&query)?,
                "arguments" => arguments, "status" => status,
                "error" => failure_message(py, failed, &said)?, "text" => first(&said, 20_000),
            });
            let structured = get(ev, "tool_use_result")?;
            if structured.is_instance_of::<PyDict>() || structured.is_instance_of::<PyList>() {
                // Claude Code's own structured account of the tool's result, beside the text the model was given.
                item.set_item("structured", &structured)?;
                let why = search_error(&structured)?;
                if !failed && !why.is("") {
                    // Answered without an error, but what it holds is the search's failure (2.1.296 lists Anthropic's
                    // ``web_search_tool_result_error`` as "Web search error: <code>"): a failed search, never an
                    // empty one.
                    item.set_item("status", "failed")?;
                    item.set_item("error", failure_message(py, true, &why)?)?;
                }
            }
            return Allowance::stamp(&rt.allowance()?, item, Text::default());
        }
        if !tool.starts_with(TOOL_PREFIX) {
            rt.declined(tool)?;
            if !failed {
                // Answered as run: Claude Code ran a tool of its own.
                let tool = tool.into_pyobject(py)?.repr()?.extract::<Text>()?;
                self.broken(say![
                    "it ran the model's call to ",
                    tool,
                    ", which is not one of Haskap's tools",
                ]);
            } else if haskaps(py, "harness.subscription.claude_placeholder", "NAME")?.eq(tool)? {
                // Its inert placeholder, refused by Claude Code itself (claude_placeholder): recorded as such on the
                // call.
                rt.add("placeholder_calls", 1)?;
            }
        }
        let given = dict!(py, {"type" => "text", "text" => first(&said, 4000)});
        Ok(dict!(py, {
            "type" => "mcpToolCall", "server" => MCP_SERVER, "id" => id, "tool" => without(tool, TOOL_PREFIX),
            "arguments" => arguments, "status" => status, "error" => failure_message(py, failed, &said)?,
            "result" => dict!(py, {"content" => [given]}),
        }))
    }

    // Takes a report of the plan's limits.
    fn limits(&mut self, ev: &Any<'_>, out: &Any<'_>) -> PyResult<()> {
        let py = ev.py();
        let info = or_empty(get(ev, "rate_limit_info")?)?;
        let info: Dict<'_> = py.get_type::<PyDict>().call1((info,))?.cast_into()?;
        out.setattr("rate_limits", &info)?;
        // Claude answered from usage credits (the pinned version reports ``isUsingOverage``, and ``overageInUse``,
        // with the request's rate-limit status): that request is billed to them already; no further one is sent
        // unless the run allows it.
        if get(&info, "isUsingOverage")?.is_truthy()? || get(&info, "overageInUse")?.is_truthy()? {
            self.credits = true;
        }
        self.rate = Some(info.unbind());
        Ok(())
    }

    // Answers Claude Code asking before it runs a tool it was not given up front: the session's search tool is allowed
    // while the turn's request bound has room for it and the session's allowance (and the run's shared searches) has
    // one left, taken before anything is sent; past it the search is recorded as refused; anything else is denied.
    // Other control requests get an error answer.
    fn permission<'py>(
        &mut self,
        rt: &Runtime<'_, 'py>,
        ev: &Any<'py>,
        out: &Any<'py>,
    ) -> PyResult<()> {
        let py = ev.py();
        let send = |response: Dict<'py>| -> PyResult<()> {
            let answer = dict!(py, {"type" => "control_response", "response" => response});
            rt.0.call_method1("_send", (answer,))?;
            Ok(())
        };
        let request = dict_at(ev, "request")?.unwrap_or_else(|| PyDict::new(py));
        let asked = text(&get(ev, "request_id")?)?;
        if asked.is("") {
            return Ok(());
        }
        if !is(&get(&request, "subtype")?, "can_use_tool") {
            return send(dict!(py, {
                "subtype" => "error", "request_id" => asked, "error" => "not supported by Haskap",
            }));
        }
        let name = text(&get(&request, "tool_name")?)?;
        let id = text(&get(&request, "tool_use_id")?)?;
        let arguments = dict_at(&request, "input")?.unwrap_or_else(|| PyDict::new(py));
        let search = rt.granted()?.is(&name) && !id.is("") && !self.over.contains(&id);
        let room = self
            .bound
            .is_none_or(|bound| self.requests(py) as i64 + 2 <= bound);
        let answer = if search && room && Allowance::allows(&rt.allowance()?, &id, 1)? {
            self.permitted.insert(id.clone());
            if !rt.is("glm")? {
                // Its own model request, sent once allowed.
                self.search_requests += 1;
            }
            dict!(py, {"behavior" => "allow", "updatedInput" => arguments, "toolUseID" => id})
        } else {
            let message = if search {
                self.over_allowance(rt, &id, &arguments, out)?;
                rt.allowance()?.borrow().note(py, None)?
            } else {
                rt.declined(&if name.is("") {
                    "can_use_tool".into()
                } else {
                    name
                })?;
                "Haskap did not give this session that tool.".into()
            };
            dict!(py, {"behavior" => "deny", "message" => message, "toolUseID" => id})
        };
        send(dict!(py, {"subtype" => "success", "request_id" => asked, "response" => answer}))
    }

    // Records a search asked for past the session's allowance (or the run's shared searches) as refused before it was
    // sent, with no results.
    fn over_allowance<'py>(
        &mut self,
        rt: &Runtime<'_, 'py>,
        id: &Text,
        arguments: &Dict<'py>,
        out: &Any<'py>,
    ) -> PyResult<()> {
        let py = arguments.py();
        self.over.insert(id.clone());
        let mut query = get(arguments, "query")?;
        if !query.is_truthy()? {
            query = get(arguments, "search_query")?;
        }
        let allowance = rt.allowance()?;
        let started = dict!(py, {"id" => id, "query" => query, "arguments" => arguments});
        let how = Stopped {
            asked: true,
            run: allowance.borrow().stopped_by_run(),
            ..Stopped::default()
        };
        let item = stopped_item(
            &started,
            &whole_cap(&allowance)?,
            &rt.get("search_tool")?,
            how,
        )?;
        let view = Allowance::view(&allowance)?;
        view.set_item("enforced_by", "permission")?;
        rt.boundary()?.set_item("search_allowance", view)?;
        out.getattr("items")?.call_method1("append", (&item,))?;
        rt.tell("on_item", &item)
    }

    // Completes ``out`` from the ended turn: request count (the loop's plus allowed searches'), the turn's usage (the
    // session's ``modelUsage`` less what it held before), the answer text and how it was collected, the boundary
    // record, and the status and error. An answer Claude Code marked as cut is not taken; sub-agents of its own fail
    // the turn. ``code`` is what Claude Code exited with, None while it has not.
    fn finish<'py>(
        &mut self,
        rt: &Runtime<'_, 'py>,
        out: &Any<'py>,
        code: Option<Any<'py>>,
        refused: impl FnOnce() -> Text,
    ) -> PyResult<()> {
        let py = out.py();
        if native_enabled(py)? && !self.initialized {
            self.stop = Some("boundary".into());
            self.boundary_detail = "native Claude did not report its tool initialization".into();
        }
        let res = match &self.result {
            Some(result) => or_empty(result.bind(py).clone())?,
            None => PyDict::new(py).into_any(),
        };
        // The loop's requests and the searches' own, the latter also kept apart, labelled, for the record
        // (``plan_call.runtime``).
        let requests = self.requests(py);
        out.setattr("requests", requests)?;
        if self.search_requests > 0 {
            rt.add("search_requests", self.search_requests)?;
        }
        let model = rt.get("model")?;
        let used = self.usage(rt, out, &or_empty(get(&res, "modelUsage")?)?, &model)?;

        let structured = get(&res, "structured_output")?;
        let said = get(&res, "result")?;
        let mut answer = if !structured.is_none() {
            dumps(&structured)?.extract()?
        } else if said.is_truthy()? {
            strip(&string(&said)?)
        } else {
            strip(&self.text)
        };
        // How the answer was collected: Claude Code's ``result`` (its structured output, or its final text), else the
        // assistant text read; and whether its output was read to its end or to its result.
        let source = if !structured.is_none() {
            "structured_output"
        } else if said.is_truthy()? {
            "result"
        } else if self.texts > 0 {
            "assistant_text"
        } else {
            "none"
        };
        let collection = dict!(py, {
            "source" => source, "chars" => (&answer).into_pyobject(py)?.len()?,
            "result_read" => self.result.is_some(), "output_ended" => self.eof, "assistant_texts" => self.texts,
        });
        out.setattr("collection", &collection)?;
        rt.boundary()?.set_item("collection", &collection)?;
        // An answer that came with Claude Code's own notice that its response was cut (``cut``), no HTTP status: never
        // taken. 2.1.296 ends such a turn in success; 2.1.285 as an error, but with the cut answer as its structured
        // output. An error with an HTTP status (a limit, a refusal, an outage) and a cut before any answer are handled
        // by the other branches of ``ended``.
        let success = is(&get(&res, "subtype")?, "success");
        let errored = get(&res, "is_error")?.is_truthy()?;
        let incomplete = !self.cut.is("")
            && success
            && get(&res, "api_error_status")?.is_none()
            && (!errored || self.answered);
        if structured.is_none() && self.texts > 0 && !incomplete {
            let item = dict!(py, {"type" => "agentMessage", "text" => strip(&self.text)});
            out.getattr("items")?.call_method1("append", (&item,))?;
            rt.tell("on_item", &item)?;
        }
        self.record(rt, out, &res, requests, &used)?;

        let (status, error) = self.ended(rt, &res, incomplete, code)?;
        out.setattr("status", status)?;
        let untaken = match &error {
            Some(error) => is(&get(error, "code")?, "claude_incomplete_response"),
            None => false,
        };
        if untaken {
            answer = Text::default();
            collection.set_item("incomplete", true)?;
        }
        out.setattr("text", answer)?;
        if let Some(error) = error {
            if status == "failed" && is(&get(&res, "terminal_reason")?, "api_error") {
                let body = refused();
                if !body.is("") {
                    error.set_item("detail", body)?;
                }
            }
            out.setattr("error", error)?;
        }
        let record = rt.boundary()?;
        if get(&record, "subagents_spawned")?.is_truthy()? {
            out.setattr("status", "failed")?;
            let message = "Claude Code started sub-agents of its own";
            out.setattr(
                "error",
                dict!(py, {"code" => "haskap_boundary", "message" => message}),
            )?;
        }
        let mut others = Vec::new();
        for name in used.try_iter()? {
            let name = name?;
            if name.ne(&model)? {
                others.push(name);
            }
        }
        if !others.is_empty() {
            record.set_item("auxiliary_models", others)?;
        }
        Ok(())
    }

    // Reads what the turn used, by model, out of the session's ``modelUsage``.
    // Returns: That usage less what the session held before the turn.
    fn usage<'py>(
        &self,
        rt: &Runtime<'_, 'py>,
        out: &Any<'py>,
        session: &Any<'py>,
        model: &Any<'py>,
    ) -> PyResult<Any<'py>> {
        let py = out.py();
        let context = out.getattr("context")?;
        let mut main = PyDict::new(py).into_any();
        if session.is_truthy()? {
            main = session.call_method1("get", (model,))?;
            if !main.is_truthy()?
                && let Some(first) = session.try_iter()?.next()
            {
                main = or_empty(session.call_method1("get", (first?,))?)?;
            }
        }
        let main = or_empty(main)?;
        let window = get(&main, "contextWindow")?;
        if window.is_instance_of::<PyInt>() && window.gt(0)? {
            context.set_item("context_window", window)?;
        }
        // And its output limit for the model (``modelUsage[model].maxOutputTokens``).
        let most = get(&main, "maxOutputTokens")?;
        if most.is_instance_of::<PyInt>() && !is_flag(&most) && most.gt(0)? {
            context.set_item("max_output_tokens", most)?;
        }
        // The size of this call's context is the last request's own input (``assistant``), never a session total; the
        // turn's usage is the session's ``modelUsage`` less what it held before the turn.
        context.set_item("size_method", "last_request_usage")?;
        let prior = match &self.prior {
            Some(prior) => or_empty(prior.bind(py).clone())?,
            None => PyDict::new(py).into_any(),
        };
        let method = if prior.is_truthy()? {
            "modelUsage_delta"
        } else {
            "modelUsage_first_turn"
        };
        context.set_item("usage_method", method)?;
        let before = or_empty(get(&prior, "modelUsage")?)?;
        let turn = if before.is_truthy()? {
            less(session, &before)?
        } else {
            session.clone()
        };

        let zero = || number(py, 0);
        let (mut input, mut cached, mut output, mut searched) = (zero(), zero(), zero(), zero());
        let mut any = false;
        for name in turn.try_iter()? {
            any = true;
            let one = turn.get_item(name?)?;
            let count = |key: &str| int(&get(&one, key)?, 0);
            let searches = if one.is_instance_of::<PyDict>() {
                get(&one, "webSearchRequests")?
            } else {
                zero()
            };
            if searches.is_instance_of::<PyInt>() {
                searched = searched.add(int(&searches, 0)?)?;
            }
            let read = count("cacheReadInputTokens")?;
            input = input
                .add(count("inputTokens")?.add(&read)?)?
                .add(count("cacheCreationInputTokens")?)?;
            cached = cached.add(read)?;
            output = output.add(count("outputTokens")?)?;
        }
        // The searches Anthropic reports running for this turn (its web search tool's own usage,
        // ``webSearchRequests``): a WebSearch call's side request is not one of the loop's messages, so only the
        // session's usage carries it. The provider's count, beside Claude Code's own ``searchCount`` of each call
        // (``search_usage.backend_of``).
        if searched.gt(0)? {
            let record = rt.boundary()?;
            let sum = int(&get(&record, "web_search_requests")?, 0)?.add(searched)?;
            record.set_item("web_search_requests", sum)?;
        }
        let requests = out.getattr("request_usage")?;
        if any {
            // Claude Code's stream gives each response's usage as it stood when the response began: its output tokens
            // are then a handful (a long structured answer was counted at 3). The turn's own usage has the whole; what
            // the stream did not say is put on the turn's last request, so its requests add up to the turn's output in
            // the run's ledger (harness.subscription.request_limit.note_tokens).
            let mut short = output.clone();
            let mut last = None;
            for one in requests.try_iter()? {
                let one = one?;
                short = short.sub(int(&get(&one, "outputTokens")?, 0)?)?;
                last = Some(one);
            }
            if let Some(last) = last
                && short.gt(0)?
            {
                last.set_item("outputTokens", last.get_item("outputTokens")?.add(short)?)?;
            }
            out.setattr(
                "usage",
                dict!(py, {"inputTokens" => input, "cachedInputTokens" => cached, "outputTokens" => output}),
            )?;
            return Ok(turn);
        }
        let sums = PyDict::new(py);
        for key in ["inputTokens", "cachedInputTokens", "outputTokens"] {
            let mut sum = zero();
            for one in requests.try_iter()? {
                sum = sum.add(one?.call_method1("get", (key, 0))?)?;
            }
            sums.set_item(key, sum)?;
        }
        out.setattr("usage", sums)?;
        Ok(turn)
    }

    // Notes the ended turn on the session's boundary record.
    fn record<'py>(
        &self,
        rt: &Runtime<'_, 'py>,
        out: &Any<'py>,
        res: &Any<'py>,
        requests: usize,
        used: &Any<'py>,
    ) -> PyResult<()> {
        let py = out.py();
        let stats = dict_at(res, "subagent_stats")?;
        let spawned = match &stats {
            Some(stats) => int(&get(stats, "spawned")?, 0)?,
            None => number(py, 0),
        };
        // Claude Code prices what it reads at Anthropic's rates, which is not what Z.ai charges or counts: not
        // recorded for the GLM plan.
        let cost = if rt.is("glm")? {
            py.None().into_bound(py)
        } else {
            let prior = self.prior.as_ref().map(|prior| prior.bind(py).clone());
            turn_cost(&get(res, "total_cost_usd")?, prior)?
        };
        let denials = get(res, "permission_denials")?;
        let denials = if denials.is_truthy()? {
            denials.len()?
        } else {
            0
        };
        let names = PyList::empty(py);
        for name in used.try_iter()? {
            names.append(name?)?;
        }
        names.sort()?;
        let record = rt.boundary()?;
        record.set_item("requests", requests)?;
        record.set_item("retries", self.retries)?;
        record.set_item("models_used", names)?;
        record.set_item("estimated_cost_usd", cost)?;
        record.set_item(
            "usage_method",
            get(&out.getattr("context")?, "usage_method")?,
        )?;
        record.set_item("subagents_spawned", spawned)?;
        record.set_item("terminal_reason", get(res, "terminal_reason")?)?;
        record.set_item("num_turns", get(res, "num_turns")?)?;
        record.set_item("permission_denials", denials)?;
        let gate = rt.get("gate")?;
        if !gate.is_none() {
            record.set_item("network_reached", gate.call_method0("reached")?)?;
            record.set_item("network_refused", gate.call_method0("refused")?)?;
        }
        if let Some(rate) = self.rate.as_ref().filter(|rate| !rate.bind(py).is_empty()) {
            record.set_item("rate_limit", rate)?;
        }
        if rt.is("session")? {
            rt.0.call_method0("_note_session")?;
        }
        Ok(())
    }

    // Returns: How the turn ended: its status, and its error when it has one.
    fn ended<'py>(
        &self,
        rt: &Runtime<'_, 'py>,
        res: &Any<'py>,
        incomplete: bool,
        code: Option<Any<'py>>,
    ) -> PyResult<(&'static str, Option<Dict<'py>>)> {
        let py = res.py();
        let rate = || -> Any<'py> {
            match &self.rate {
                Some(rate) => rate.bind(py).clone().into_any(),
                None => PyDict::new(py).into_any(),
            }
        };
        let of = |key: &str| get(res, key);
        let error = match self.stop.as_deref() {
            Some("boundary") => dict!(py, {
                "code" => "haskap_boundary",
                "message" => say!["Claude Code started outside Haskap\u{2019}s limits: ", &self.boundary_detail],
            }),
            Some("credits") => dict!(py, {
                "code" => "claude_usage_credits", "message" => "Claude reported that a request used usage credits",
                "rate" => rate(),
            }),
            Some("timeout") => dict!(py, {
                "code" => "haskapTimeout", "message" => "the turn exceeded its time limit",
                "retrying" => &self.retry_error, "http_status" => &self.retry_status,
            }),
            Some("cancelled") => return Ok(("interrupted", None)),
            Some("bound") => {
                let bound = self.bound.map_or("None".into(), |bound| bound.to_string());
                let message = format!(
                    "stopped at the request bound of {bound} (the session's {} web search request(s) counted)",
                    self.search_requests
                );
                dict!(py, {"code" => "haskapRequestBound", "message" => message})
            }
            _ if !res.is_truthy()? => {
                let mut message = Text::from("Claude Code exited without a result");
                if let Some(code) = code {
                    message.push(say![" (exit ", string(&code)?, ")"]);
                }
                if let Some(last) = rt.get("stderr_tail")?.cast_into::<PyList>()?.iter().last() {
                    message.push(say![": ", string(&last)?]);
                }
                dict!(py, {"code" => "haskapRuntimeExited", "message" => message})
            }
            _ if is(&of("stop_reason")?, "refusal") => dict!(py, {
                "code" => "claude_refusal", "stop_reason" => "refusal", "message" => "the model declined the request",
            }),
            // A response the connection cut is never the role's answer, however Claude Code ended the turn: a
            // connection fault, and the turn is asked again (Haskap's resume never repeats a finished tool call).
            _ if incomplete => dict!(py, {
                "code" => "claude_incomplete_response", "category" => &self.cut, "stop_reason" => of("stop_reason")?,
                "terminal_reason" => of("terminal_reason")?,
                "message" => "Claude Code reported the connection lost during the model's response; the answer may be \
                              incomplete and was not taken",
            }),
            _ if is(&of("subtype")?, "success") && !of("is_error")?.is_truthy()? => {
                return Ok(("completed", None));
            }
            _ => {
                let mut message = of("result")?;
                if !message.is_truthy()? {
                    let errors = or_else(of("errors")?, PyList::empty(py).into_any())?;
                    let mut said = Text::default();
                    // (``errors[:2]``: a list's first two, a text's first two characters.)
                    let two = errors.get_item(pyo3::types::PySlice::new(py, 0, 2, 1))?;
                    for (n, one) in two.try_iter()?.enumerate() {
                        if n > 0 {
                            said.push("; ");
                        }
                        said.push(string(&one?)?);
                    }
                    message = said.into_pyobject(py)?.into_any();
                }
                let message = or_else(message, of("terminal_reason")?)?;
                let message = if message.is_truthy()? {
                    string(&message)?
                } else {
                    "the turn failed".into()
                };
                dict!(py, {
                    "code" => text(&of("subtype")?)?, "category" => &self.error,
                    "http_status" => of("api_error_status")?, "terminal_reason" => of("terminal_reason")?,
                    "stop_reason" => of("stop_reason")?, "rate" => rate(), "message" => first(&message, 400),
                })
            }
        };
        Ok(("failed", Some(error)))
    }
}

// Takes a report that Claude Code condensed the session (2.1.285 and the pinned 2.1.296: ``compact_metadata`` trigger,
// pre_tokens, post_tokens) into the result's context. Its summary request is not an ``assistant`` event.
fn compacted(ev: &Any<'_>, out: &Any<'_>) -> PyResult<()> {
    let py = ev.py();
    let found = haskaps(py, "harness.context.observe", "claude_compaction")?.call1((ev,))?;
    if !found.is_none() {
        out.getattr("context")?
            .call_method1("setdefault", ("compactions", PyList::empty(py)))?
            .call_method1("append", (found,))?;
    }
    Ok(())
}

// Returns: ``session``'s usage less ``before``'s, model by model and count by count; what is no number as it is.
fn less<'py>(session: &Any<'py>, before: &Any<'py>) -> PyResult<Any<'py>> {
    let py = session.py();
    let out = PyDict::new(py);
    for name in session.try_iter()? {
        let name = name?;
        let counts = session.get_item(&name)?;
        let made = PyDict::new(py);
        for key in counts.try_iter()? {
            let key = key?;
            let value = counts.call_method1("get", (&key,))?;
            let value = if is_number(&value) {
                let held = or_empty(before.call_method1("get", (&name,))?)?;
                int(&value, 0)?.sub(int(&held.call_method1("get", (&key,))?, 0)?)?
            } else {
                value
            };
            made.set_item(key, value)?;
        }
        out.set_item(name, made)?;
    }
    Ok(out.into_any())
}

// Returns: This turn's estimated cost: the session's total less its total before; None without a total.
fn turn_cost<'py>(total: &Any<'py>, prior: Option<Any<'py>>) -> PyResult<Any<'py>> {
    let py = total.py();
    if !is_number(total) {
        return Ok(py.None().into_bound(py));
    }
    let before = match prior {
        Some(prior) => get(&or_empty(prior)?, "totalCostUSD")?,
        None => return Ok(total.clone()),
    };
    if !is_number(&before) {
        return Ok(total.clone());
    }
    py.import("builtins")?
        .getattr("round")?
        .call1((total.sub(before)?, 6))
}

#[pyfunction]
fn event<'py>(
    turn: &Bound<'py, Turn>,
    runtime: &Any<'py>,
    ev: &Any<'py>,
    out: &Any<'py>,
) -> PyResult<()> {
    turn.borrow_mut().take(&Runtime(runtime), ev, out)
}

// Completes ``out`` (see Turn.finish); ``debug`` is Claude Code's debug log on the GLM plan, where a refused request's
// body is.
#[pyfunction]
fn finish<'py>(
    turn: &Bound<'py, Turn>,
    runtime: &Any<'py>,
    out: &Any<'py>,
    code: Option<Any<'py>>,
    debug: Option<PathBuf>,
) -> PyResult<()> {
    let refused = || debug.map_or_else(Text::default, |log| refused_body(log, 262_144).into());
    turn.borrow_mut()
        .finish(&Runtime(runtime), out, code, refused)
}

// ---- what Claude Code wrote down

// Returns: The failure a ``WebSearch`` result of Claude Code 2.1.296 reports in place of results, or "": a structured
//   result with no links that holds Anthropic's "Web search error: <code>", or Claude Code's own "Web search was not
//   performed" refusal.
#[pyfunction]
fn search_error(structured: &Any<'_>) -> PyResult<Text> {
    let Some(structured) = as_dict(structured) else {
        return Ok(Text::default());
    };
    let results = get(&structured, "results")?;
    let Ok(results) = results.cast::<PyList>() else {
        return Ok(Text::default());
    };
    for one in results {
        if let Some(one) = as_dict(&one)
            && get(&one, "content")?.is_truthy()?
        {
            return Ok(Text::default());
        }
    }
    for one in results
        .iter()
        .filter(|one| one.is_instance_of::<PyString>())
    {
        let said: Text = one.extract()?;
        if said.starts_with("Web search error:") {
            let why = strip(&without(&said, "Web search error:"));
            return Ok(say!["Anthropic's web search failed: ", why]);
        }
        if said.starts_with("Web search was not performed") {
            return Ok(say![
                "Claude Code did not run the search: ",
                first(&said, 300)
            ]);
        }
    }
    Ok(Text::default())
}

// Returns: The last refusal Claude Code logged at ``path``, as ``"<status> <body>"``, or "". Claude Code's result drops
//   the body's ``code``, which is where Z.ai says what the refusal was; its debug log keeps the body. Only the last
//   ``tail`` bytes are read.
#[pyfunction]
#[pyo3(signature = (path, tail = 262_144))]
fn refused_body(path: PathBuf, tail: u64) -> String {
    static REFUSED_LINE: LazyLock<Regex> =
        LazyLock::new(|| pattern(r"Error in API request: (\d{3}) (\{.*\})\s*$"));
    let log = tail_of(&path, tail).unwrap_or_default();
    split_lines(&log)
        .iter()
        .rev()
        .find_map(|line| REFUSED_LINE.captures(line))
        .map_or_else(String::new, |m| format!("{} {}", &m[1], &m[2]))
}

// Returns: The last ``cost-state`` line of the transcript at ``path`` (written at the end of each turn with the
//   session's ``modelUsage`` and ``totalCostUSD``; observed with 2.1.285 and 2.1.296), or None for a session with no
//   turn yet. Only the last ``tail`` bytes are read.
#[pyfunction]
fn cost_state<'py>(py: Python<'py>, path: PathBuf, tail: u64) -> PyResult<Option<Any<'py>>> {
    let kept = py.detach(|| {
        let log = tail_of(&path, tail).unwrap_or_default();
        let lines = split_lines(&log).into_iter().rev();
        lines
            .filter(|line| line.contains("\"cost-state\""))
            .map(str::to_owned)
            .collect::<Vec<_>>()
    });
    for line in kept {
        match loads(PyString::new(py, &line).as_any()) {
            Ok(row) if row.is_instance_of::<PyDict>() && is(&get(&row, "type")?, "cost-state") => {
                return Ok(Some(row));
            }
            Err(e) if !e.is_instance_of::<PyValueError>(py) => return Err(e),
            _ => (),
        }
    }
    Ok(None)
}

// ---- what a failed turn was

// Returns: What a failed GLM Coding Plan turn was, from the Z.ai business code in the error texts (Claude Code prints
//   the refusal's body); None when the turn carries no known code.
#[pyfunction]
fn glm_failure<'py>(result: &Any<'py>) -> PyResult<Option<Failure<'py>>> {
    let py = result.py();
    let error = or_empty(result.getattr("error")?)?;
    let mut said = Text::default();
    for key in ["message", "category", "detail", "terminal_reason"] {
        let value = get(&error, key)?;
        if value.is_truthy()? {
            if !said.is("") {
                said.push(" ");
            }
            said.push(string(&value)?);
        }
    }
    let body = (&said).into_pyobject(py)?.into_any();
    if zai::known(&zai::error_of(&body)?.0).is_none() {
        return Ok(None);
    }
    let status = get(&error, "http_status")?;
    let status = if is_number(&status) {
        Some(int(&status, 0)?)
    } else {
        zai::status_of(py, Some(said))?
    };
    let status = match status {
        Some(status) if status.is_truthy()? => status,
        _ => number(py, 429),
    };
    zai::classify(Some(status), &body, "glm-coding", None, None)
}

// Returns: What a failed turn was, from what Claude Code reported: Haskap's own stop codes first; for the GLM plan its
//   Z.ai code; then the ``rate_limit_event`` (``rejected`` or ``credits_required`` is a subscription limit with
//   ``resetsAt``), the assistant error category, the result's ``api_error_status`` and ``stop_reason``. Message text is
//   shown, never read for a decision here. None for a completed turn.
#[pyfunction]
fn failure_of<'py>(result: &Any<'py>, route: &str) -> PyResult<Option<Failure<'py>>> {
    let py = result.py();
    if is(&result.getattr("status")?, "completed") {
        return Ok(None);
    }
    let error = or_empty(result.getattr("error")?)?;
    let of = |key: &str| get(&error, key);
    let code = text(&of("code")?)?;
    let message = of("message")?;
    let message = if message.is_truthy()? {
        string(&message)?
    } else {
        "the turn failed".into()
    };
    let one_of = |code: &Text, names: &[&str]| names.iter().any(|name| code.is(name));
    let given = Failure::new;
    if code.is("haskapSearchLimit") {
        return Ok(Some(given(ROLE, message, None, code)));
    }
    if one_of(&code, &["haskapRequestBound", "error_max_turns"]) {
        let detail = say!["stopped at the request bound: ", message];
        return Ok(Some(given(
            BOUND,
            detail,
            None,
            "haskapRequestBound".into(),
        )));
    }
    if code.is("error_max_structured_output_retries") {
        // Claude Code asked for the role's answer in its schema and did not get one: the role did not finish, nothing
        // about the service.
        let detail = say![
            "the agent did not give its answer in the required form: ",
            message
        ];
        return Ok(Some(given(
            ROLE,
            detail,
            None,
            "claude_structured_output".into(),
        )));
    }
    if code.is("error_max_budget_usd") {
        return Ok(Some(given(ROLE, message, None, "claude_budget".into())));
    }
    if code.is("haskapTimeout") {
        let retrying = of("retrying")?;
        for kept in ["overloaded", "server_error"] {
            if is(&retrying, kept) {
                // Claude Code was still retrying a failing service when the time limit came: the service, not the
                // role.
                let detail = format!(
                    "Anthropic's service kept failing ({kept}) until the turn's time limit"
                );
                let status = Some(of("http_status")?).filter(|status| !status.is_none());
                let code = format!("claude_{kept}");
                return Ok(Some(given(OUTAGE, detail.into(), status, code.into())));
            }
        }
        if is(&retrying, "rate_limit") {
            let detail =
                "requests were still being refused with a rate limit at the turn's time limit";
            let status = Some(number(py, 429));
            return Ok(Some(given(
                RATE_UNKNOWN,
                detail.into(),
                status,
                "claude_rate_limit".into(),
            )));
        }
        return Ok(Some(given(ROLE, message, None, code)));
    }
    let own = [
        ("haskapRuntimeExited", AMBIGUOUS),
        ("haskapRuntimeUnavailable", AMBIGUOUS),
        ("claude_incomplete_response", AMBIGUOUS),
        ("haskap_boundary", REFUSED),
        ("claude_credit_billed", UNSUPPORTED),
        ("claude_refusal", REFUSED),
    ];
    if let Some((_, kind)) = own.iter().find(|(own, _)| code.is(own)) {
        return Ok(Some(given(kind, message, None, code)));
    }
    if route == "glm-coding"
        && let Some(found) = glm_failure(result)?
    {
        return Ok(Some(found));
    }
    let rate = or_else(of("rate")?, result.getattr("rate_limits")?)?;
    let rate = or_empty(rate)?;
    let reset = get(&rate, "resetsAt")?;
    let reset = if reset.is_truthy()? {
        let at = float(&reset)?;
        Some(if at > 1e11 { at / 1000.0 } else { at / 1.0 })
    } else {
        None
    };
    if code.is("claude_usage_credits") {
        // The plan's included usage is used; Claude moved to usage credits.
        let detail = "Claude reported that a request used usage credits, so the plan's included usage is used up";
        let status = Some(number(py, 429));
        let failure = given(EXHAUSTED, detail.into(), status, code);
        return Ok(Some(failure.until(py, reset)));
    }
    let status = of("http_status")?;
    if is(&get(&rate, "status")?, "rejected") || is(&get(&rate, "errorCode")?, "credits_required") {
        let kind = or_else(get(&rate, "rateLimitType")?, get(&rate, "errorCode")?)?;
        let kind = if kind.is_truthy()? {
            string(&kind)?
        } else {
            "limit".into()
        };
        let failure = given(
            EXHAUSTED,
            message,
            Some(int(&status, 429)?),
            say!["claude_", kind],
        );
        return Ok(Some(failure.until(py, reset)));
    }
    let category = text(&of("category")?)?;
    let status = if is_number(&status) {
        Some(status.py().get_type::<PyInt>().call1((status,))?)
    } else {
        None
    };
    let http = status.as_ref().map(near).transpose()?;
    let failure = if category.is("authentication_failed") || http == Some(401) {
        let status = match status {
            Some(status) if status.is_truthy()? => status,
            _ => number(py, 401),
        };
        given(AUTH, message, Some(status), "claude_auth".into())
    } else if one_of(
        &category,
        &[
            "oauth_org_not_allowed",
            "account_on_hold",
            "billing_error",
            "verification_required",
        ],
    ) {
        given(REFUSED, message, status, say!["claude_", category])
    } else if category.is("rate_limit") || http == Some(429) {
        let status = Some(number(py, 429));
        given(RATE_UNKNOWN, message, status, "claude_rate_limit".into())
    } else if one_of(&category, &["overloaded", "server_error"])
        || http.is_some_and(|http| http >= 500)
    {
        let category = if category.is("") {
            "server".into()
        } else {
            category
        };
        given(OUTAGE, message, status, say!["claude_", category])
    } else if category.is("model_not_found") || http == Some(404) {
        let code = "claude_model_not_found".into();
        given(UNSUPPORTED, message, status, code)
    } else if category.is("invalid_request") || http == Some(400) {
        given(REFUSED, message, status, "claude_invalid_request".into())
    } else if is(&of("stop_reason")?, "refusal") {
        let detail = "the model declined the request".into();
        given(REFUSED, detail, None, "claude_refusal".into())
    } else if category.is("max_output_tokens") {
        given(ROLE, message, None, "claude_max_output_tokens".into())
    } else if code.is("success") && status.is_none() {
        // Claude Code's own API-error ending with no HTTP status (its result says ``success`` with ``is_error``): the
        // request ended without an answer from the service, as when its stream watchdog aborts a silent stream. A
        // connection fault, not the result's subtype.
        given(AMBIGUOUS, message, None, "claude_no_response".into())
    } else {
        let code = if code.is("") {
            "claude_unknown".into()
        } else {
            code
        };
        given(AMBIGUOUS, message, status, code)
    };
    Ok(Some(failure))
}

// What harness/subscription/claude_runtime.py calls.
#[pymodule(name = "claude_runtime")]
pub mod part {
    #[pymodule_export]
    use super::{
        Turn, cost_state, event, failure_of, finish, glm_failure, read, refused_body, search_error,
    };
}
