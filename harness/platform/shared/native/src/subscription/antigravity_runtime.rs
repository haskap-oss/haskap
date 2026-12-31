// harness/platform/shared/native/src/subscription/antigravity_runtime.rs
// Purpose: What the Antigravity CLI says over the Agent Client Protocol, line by line, and what comes of it: permissions
//   answered within the turn's request grant, the turn followed to its answer, its requests and tokens counted, its tools
//   checked, and what a failed turn was. Starting the CLI, its sandbox and the threads that read its pipes are Python
//   (harness/subscription/antigravity_runtime.py), as are the callbacks called from here.
// Used by: harness/subscription/antigravity_runtime.py, through harness/platform/shared/native/src/lib.rs.

use std::collections::HashMap;
use std::sync::LazyLock;
use std::time::Instant;

use pyo3::intern;
use pyo3::prelude::*;
use pyo3::types::{PyDict, PyInt, PyList, PyString};
use regex::Regex;

use crate::data::{Any, Dict, dict, int, is, items, string, text};
use crate::py::{Text, get};
use crate::subscription::acp::{self, MESSAGE};
use crate::subscription::classify::{
    AMBIGUOUS, AUTH, BOUND, EXHAUSTED, Failure, OUTAGE, REFUSED, ROLE, UNSUPPORTED, idle_failure,
    near, number,
};
use crate::subscription::{
    add_item, dict_at, first, float, hand_over, haskaps, line_of, next_of, or_empty, say, seconds,
    soft, strip, tell, word,
};

const MCP_SERVER: &str = "haskap";
// How the CLI names a tool of Haskap's server.
const TOOL_PREFIX: &str = "mcp_haskap_";
// Tools of the CLI's own the model is offered beside Haskap's (harness/subscription/antigravity_runtime.py): reading
// Haskap's MCP server's resources, and background tasks, which nothing can start. Any other tool of its own that runs
// breaks the boundary.
const OWN_ALLOWED: [&str; 3] = ["list_resources", "read_resource", "manage_task"];
// How long the CLI may take to answer a cancel before its process is ended.
const CANCEL_SECONDS: u64 = 30;

// Returns: The session's agent file: Haskap's role as its whole system prompt, none of the CLI's own prompt sections or
//   tools.
#[pyfunction]
fn agent_file(instructions: Text) -> Text {
    let mut body = strip(&instructions);
    if body.is("") {
        body = "Follow the instructions in the message.".into();
    }
    say!(
        "---\nname: haskap\ndescription: A Haskap role, with Haskap's tools only\ntools: []\n\
         excludeDefaultComponents: true\n---\n",
        body,
        "\n"
    )
}

// ---- one line

// A piece of the model's text or thought as it waits in the session's ``_events`` for the turn to take it.
#[pyclass(frozen)]
struct Piece(acp::Piece);

// Takes one line of the CLI of session ``server``: answers what it asks of Haskap, hands an answer to the request waiting
//   for it, and queues each notification and each prompt's answer in ``_events``.
#[pyfunction]
fn take(server: &Any<'_>, line: &Any<'_>) -> PyResult<()> {
    let py = server.py();
    let put = |event: Any<'_>| -> PyResult<()> {
        server
            .getattr(intern!(py, "_events"))?
            .call_method1(intern!(py, "put"), (event,))?;
        Ok(())
    };
    if let Ok(line) = line.cast::<PyString>()
        && let Ok(line) = line.to_str()
        && let Some(piece) = acp::piece(line)
    {
        return put(Bound::new(py, Piece(piece))?.into_any());
    }
    let Some(msg) = line_of(line)? else {
        return Ok(());
    };
    let Some(id) = msg.get_item("id")? else {
        return put(msg.into_any());
    };
    if msg.contains("method")? {
        return answer(server, &msg);
    }
    if hand_over(server, &id, &msg)? {
        return Ok(());
    }
    put(dict!(py, {"method" => "_answered", "message" => msg}).into_any())
}

// Answers request ``msg`` of the CLI. A permission for one of Haskap's tools is approved once, unless the turn has made its
//   whole grant: then the turn is cancelled and the permission answered ``cancelled``, so the tool never runs and no request
//   follows. Every other permission is rejected; any other method gets error -32601.
#[pyfunction]
fn answer(server: &Any<'_>, msg: &Dict<'_>) -> PyResult<()> {
    let py = server.py();
    let gone = haskaps(
        py,
        "harness.subscription.codex_runtime",
        "RuntimeUnavailable",
    )?;
    // (A CLI that is gone needs no answer.)
    let send = |key: &str, value: Dict<'_>| -> PyResult<()> {
        let id = msg.as_any().get_item("id")?;
        let sent = dict!(py, {"jsonrpc" => "2.0", "id" => id, key => value});
        match server.call_method1("_send", (sent,)) {
            Err(e) if !e.matches(py, &gone)? => Err(e),
            _ => Ok(()),
        }
    };
    let outcome = |outcome: Dict<'_>| send("result", dict!(py, {"outcome" => outcome}));
    let method = msg.get_item("method")?.unwrap_or_else(|| word(py, ""));
    let params = or_empty(get(msg, "params")?)?;
    let declined = server.getattr("declined")?;
    if !is(&method, "session/request_permission") {
        declined.call_method1("append", (method,))?;
        let error = dict!(py, {"code" => -32601, "message" => "not supported by Haskap"});
        return send("error", error);
    }
    let call = or_empty(get(&params, "toolCall")?)?;
    let mut name = text(&get(&call, "name")?)?;
    if name.is("") {
        name = text(&get(&call, "title")?)?;
    }
    let ours = name.starts_with(TOOL_PREFIX);
    let grant = server.getattr("_grant")?;
    if ours && !grant.is_none() {
        let most = grant.get_item("max")?;
        if !most.is_none() && grant.get_item("requests")?.ge(most)? {
            grant.set_item("held", true)?;
            outcome(dict!(py, {"outcome" => "cancelled"}))?;
            server.call_method1("interrupt", (text(&get(&params, "sessionId")?)?,))?;
            return Ok(());
        }
    }
    if !ours {
        if name.is("") {
            declined.call_method1("append", (method,))?;
        } else {
            declined.call_method1("append", (name,))?;
        }
    }
    let mut offered = Vec::new();
    for option in items(&get(&params, "options")?)? {
        if option.is_instance_of::<PyDict>() {
            offered.push((get(&option, "kind")?, get(&option, "optionId")?));
        }
    }
    let (want, start) = if ours {
        ("allow_once", "allow")
    } else {
        ("reject_once", "reject")
    };
    let mut pick = match offered.iter().find(|(kind, _)| is(kind, want)) {
        Some((_, id)) if id.is_truthy()? => Some(id.clone()),
        _ => None,
    };
    if pick.is_none() {
        for (kind, id) in &offered {
            if text(kind)?.starts_with(start) {
                pick = Some(id.clone()).filter(|id| !id.is_none());
                break;
            }
        }
    }
    match pick {
        Some(id) => {
            let id = if id.is_truthy()? { id } else { word(py, "") };
            outcome(dict!(py, {"outcome" => "selected", "optionId" => id}))
        }
        None if ours => outcome(dict!(py, {"outcome" => "selected", "optionId" => ""})),
        None => outcome(dict!(py, {"outcome" => "cancelled"})),
    }
}

// ---- the turn

// Returns: The failure the CLI said in the turn's words ``said``, as {code, message, statusCode, status}, or None when it
//   said none.
#[pyfunction]
fn error_of<'py>(py: Python<'py>, said: Text) -> PyResult<Option<Dict<'py>>> {
    static ERROR: LazyLock<Regex> = LazyLock::new(|| {
        Regex::new(
            r"(?s)agent executor error:.*?Error (\d{3})(?:, Message: (.*?))?(?:, Status: ([A-Z_]+))?(?:, Details:|\n?\z)",
        )
        .expect("a pattern of this library")
    });
    let all = soft(&said);
    if !all.contains("agent executor error") {
        return Ok(None);
    }
    let found = ERROR.captures(&all);
    let status = match &found {
        Some(found) => Some(py.get_type::<PyInt>().call1((&found[1],))?),
        None => None,
    };
    let part = |n: usize| {
        found
            .as_ref()
            .and_then(|found| found.get(n))
            .map(|part| Text::part(&said.as_ref()[part.range()]))
            .unwrap_or_default()
    };
    let mut message = strip(&part(2));
    if message.is("") {
        message = first(&strip(&said), 400);
    }
    Ok(Some(dict!(py, {
        "code" => "antigravity_error", "statusCode" => status, "status" => part(3), "message" => message,
    })))
}

// A tool call the CLI reported.
struct Call<'py> {
    tool: Text,
    arguments: Any<'py>,
    done: bool,
}

// One turn being followed.
struct Turn<'a, 'py> {
    server: &'a Any<'py>,
    session: &'a Any<'py>,
    out: &'a Any<'py>,
    draft: &'a Any<'py>,
    grant: Any<'py>,
    calls: HashMap<Text, Call<'py>>,
    // The model's messages, by the CLI's id, in the order they began.
    messages: Vec<(Text, Text)>,
    // The turn's tokens at the CLI's last report.
    before: [Any<'py>; 3],
    stop: Option<(Dict<'py>, Instant)>,
}

const TOKENS: [(&str, &str); 3] = [
    ("inputTokens", "inputTokens"),
    ("outputTokens", "outputTokens"),
    ("cachedInputTokens", "cachedReadTokens"),
];

impl<'py> Turn<'_, 'py> {
    fn py(&self) -> Python<'py> {
        self.server.py()
    }

    // Stops the turn for ``error``: the CLI is asked to cancel it.
    fn halt(&mut self, error: Dict<'py>) -> PyResult<()> {
        self.server.call_method1("interrupt", (self.session,))?;
        self.stop = Some((error, Instant::now()));
        Ok(())
    }

    // Adds ``words`` to message ``message``.
    fn say(&mut self, message: Text, words: impl AsRef<[u8]>) {
        match self.messages.iter_mut().rfind(|(id, _)| *id == message) {
            Some((_, said)) => said.push(words),
            None => {
                let mut said = Text::default();
                said.push(words);
                self.messages.push((message, said));
            }
        }
    }

    // Takes one queued piece of the model's text.
    fn piece(&mut self, piece: &acp::Piece) -> PyResult<()> {
        let session: Text = piece.session.as_str().into();
        if let Some(words) = &piece.text
            && self.stop.is_none()
            && self.session.eq(session)?
        {
            self.say(piece.message.as_str().into(), words);
            self.draft.call_method1("add", (words, &piece.message))?;
        }
        Ok(())
    }

    // Takes one update of the session.
    fn update(&mut self, update: &Any<'py>) -> PyResult<()> {
        let py = self.py();
        let kind = get(update, "sessionUpdate")?;
        if is(&kind, "usage_update") {
            let meta = or_empty(get(update, "_meta")?)?;
            if let Some(turn) = dict_at(&or_empty(get(&meta, "antigravity")?)?, "turnUsage")? {
                return self.used(&turn);
            }
        } else if is(&kind, MESSAGE) {
            let content = or_empty(get(update, "content")?)?;
            let message = text(&get(update, "messageId")?)?;
            if is(&get(&content, "type")?, "text") && self.stop.is_none() {
                let words = get(&content, "text")?;
                self.say(message.clone(), text(&words)?);
                self.draft.call_method1("add", (words, message))?;
            }
        } else if is(&kind, "tool_call") || is(&kind, "tool_call_update") {
            let id = text(&get(update, "toolCallId")?)?;
            let call = self.calls.entry(id.clone()).or_insert_with(|| Call {
                tool: Text::default(),
                arguments: PyDict::new(py).into_any(),
                done: false,
            });
            let name = get(update, "name")?;
            if name.is_truthy()? {
                call.tool = string(&name)?;
            }
            let name = call.tool.clone();
            if let Some(given) = dict_at(update, "rawInput")? {
                let kept = PyDict::new(py);
                for (key, value) in given.iter() {
                    if !is(&key, "toolSummary") {
                        kept.set_item(key, value)?;
                    }
                }
                call.arguments = kept.into_any();
            }
            let arguments = call.arguments.clone();
            let status = text(&get(update, "status")?)?;
            let ended = (status.is("completed") || status.is("failed")) && !call.done;
            let ours = name.starts_with(TOOL_PREFIX);
            let bare = Text::part(&name.as_ref()[if ours { TOOL_PREFIX.len() } else { 0 }..]);
            if is(&kind, "tool_call") && ours {
                let on_started = self.server.getattr("on_started")?;
                if !on_started.is_none() {
                    on_started.call1((dict!(py, {
                        "type" => "mcpToolCall", "id" => &id, "tool" => &bare, "arguments" => &arguments,
                        "status" => "inProgress",
                    }),))?;
                }
            }
            if !ended {
                return Ok(());
            }
            if let Some(call) = self.calls.get_mut(&id) {
                call.done = true;
            }
            let failed = status.is("failed");
            if !ours {
                let own = OWN_ALLOWED.iter().any(|own| name.is(own));
                if !failed && !own && self.stop.is_none() {
                    let tool = if name.is("") {
                        "(unnamed)".into()
                    } else {
                        name
                    };
                    let tool: Text = tool.into_pyobject(py)?.repr()?.extract()?;
                    let message = say!(
                        "the Antigravity CLI ran its own tool ",
                        tool,
                        ", which Haskap does not allow"
                    );
                    self.server
                        .getattr("boundary")?
                        .set_item("broken", &message)?;
                    self.halt(dict!(py, {"code" => "haskap_boundary", "message" => message}))?;
                }
                return Ok(());
            }
            let mut body = Text::default();
            for block in items(&get(update, "content")?)? {
                if block.is_instance_of::<PyDict>() {
                    body.push(text(&get(&or_empty(get(&block, "content")?)?, "text")?)?);
                }
            }
            let error = if failed {
                Some(dict!(py, {"message" => first(&body, 400)}))
            } else {
                None
            };
            let said = dict!(py, {"type" => "text", "text" => first(&body, 4000)});
            let item = dict!(py, {
                "type" => "mcpToolCall", "server" => MCP_SERVER, "id" => id, "tool" => bare,
                "arguments" => arguments, "status" => status, "error" => error,
                "result" => dict!(py, {"content" => [said]}),
            });
            add_item(self.server, self.out, &item)?;
        }
        Ok(())
    }

    // Counts one more model request that ended: each report ``turn`` is the turn's total so far.
    fn used(&mut self, turn: &Dict<'py>) -> PyResult<()> {
        let (py, out) = (self.py(), self.out);
        let one = dict!(py, {"model" => self.server.getattr("model")?});
        let mut now = Vec::with_capacity(3);
        for (_, theirs) in TOKENS {
            now.push(int(&get(turn, theirs)?, 0)?);
        }
        let requests = out.getattr("requests")?.add(1)?;
        out.setattr("requests", &requests)?;
        self.grant.set_item("requests", requests)?;
        for ((name, _), (now, before)) in TOKENS.iter().zip(now.iter().zip(&self.before)) {
            let more = now.sub(before)?;
            one.set_item(name, if more.lt(0)? { number(py, 0) } else { more })?;
        }
        out.getattr("request_usage")?
            .call_method1("append", (one,))?;
        if let Ok(now) = now.try_into() {
            self.before = now;
        }
        Ok(())
    }

    // Completes the turn's result, once the CLI answered with ``answer`` (None: it ended before).
    fn finish(self, answer: Option<Dict<'py>>) -> PyResult<()> {
        let (py, out) = (self.py(), self.out);
        let texts: Vec<Text> = self
            .messages
            .iter()
            .map(|(_, said)| strip(said))
            .filter(|said| !said.is(""))
            .collect();
        let said = texts.last().cloned().unwrap_or_default();
        let failure = error_of(py, said.clone())?;
        let answered = failure.is_none() && !said.is("");
        out.setattr("text", if answered { said.clone() } else { "".into() })?;
        if answered {
            let item = dict!(py, {"type" => "agentMessage", "text" => said});
            tell(self.server, &item)?;
        }
        let usage = PyDict::new(py);
        for (key, _) in TOKENS {
            let mut sum = number(py, 0);
            for one in out.getattr("request_usage")?.try_iter()? {
                sum = sum.add(int(&get(&one?, key)?, 0)?)?;
            }
            usage.set_item(key, sum)?;
        }
        out.setattr("usage", usage)?;
        out.setattr(
            "collection",
            dict!(py, {"source" => "antigravity-acp", "answered" => answered, "messages" => texts.len()}),
        )?;
        let fail = |error: Dict<'py>| -> PyResult<()> {
            out.setattr("status", "failed")?;
            out.setattr("error", error)
        };
        if let Some((stop, _)) = self.stop {
            return fail(stop);
        }
        if get(&self.grant, "held")?.is_truthy()? {
            let most = string(&get(&self.grant, "max")?)?;
            let message = say!("stopped at the request bound of ", most);
            return fail(dict!(py, {"code" => "haskapRequestBound", "message" => message}));
        }
        if let Some(failure) = failure {
            return fail(failure);
        }
        let result = match &answer {
            Some(answer) => dict_at(answer, "result")?,
            None => None,
        };
        let reason = match &result {
            Some(result) => get(result, "stopReason")?,
            None => py.None().into_bound(py),
        };
        if is(&reason, "end_turn") {
            return out.setattr("status", "completed");
        }
        if let Some(answer) = &answer
            && answer.contains("error")?
        {
            let error = or_empty(get(answer, "error")?)?;
            let message = first(&text(&get(&error, "message")?)?, 400);
            return fail(dict!(py, {
                "code" => "antigravity_error", "message" => message, "statusCode" => py.None(), "status" => "",
            }));
        }
        if result.is_some() {
            let message = say!("the Antigravity CLI ended the turn: ", string(&reason)?);
            return fail(dict!(py, {"code" => "antigravity_stopped", "message" => message}));
        }
        let tail = self.server.getattr("stderr_tail")?;
        let mut message: Text = "the Antigravity CLI ended before it answered".into();
        if tail.is_truthy()? {
            let tail = tail.cast::<PyList>()?;
            let mut last = Text::default();
            for (n, line) in tail.iter().skip(tail.len().saturating_sub(3)).enumerate() {
                if n > 0 {
                    last.push(" ");
                }
                last.push(string(&line)?);
            }
            message.push(": ");
            message.push(first(&last, 300));
        }
        fail(dict!(py, {"code" => "haskapRuntimeExited", "message" => message}))
    }
}

// Follows the turn of prompt ``prompt`` to the CLI's answer and completes ``out`` (harness/subscription/
//   antigravity_runtime.py, ``_drive``), stopping it at a broken boundary, the time limit, a cancel or the connection turned
//   off.
#[pyfunction]
#[expect(clippy::too_many_arguments, reason = "each is one setting of the turn")]
fn follow<'py>(
    server: &Any<'py>,
    prompt: i64,
    session: &Any<'py>,
    out: &Any<'py>,
    timeout: &Any<'py>,
    cancelled: &Any<'py>,
    idle_seconds: &Any<'py>,
    draft: &Any<'py>,
) -> PyResult<()> {
    let py = server.py();
    let whole = |value: &Any<'py>| string(&py.get_type::<PyInt>().call1((value,))?);
    let deadline = Instant::now() + seconds(timeout)?;
    let idle = if idle_seconds.is_truthy()? {
        Some(float(idle_seconds)?)
    } else {
        None
    };
    let mut last = Instant::now();
    let mut turn = Turn {
        server,
        session,
        out,
        draft,
        grant: or_empty(server.getattr("_grant")?)?,
        calls: HashMap::new(),
        messages: Vec::new(),
        before: [0, 0, 0].map(|n| number(py, n)),
        stop: None,
    };
    let shown = !draft.getattr("on_text")?.is_none();
    let answer = loop {
        match &turn.stop {
            None => {
                let mut stop = None;
                if server.getattr("_cut")?.is_truthy()? {
                    stop = Some(("haskapTurnedOff", "the connection was turned off".into()));
                } else if cancelled.call0()?.is_truthy()? {
                    stop = Some(("haskapCancelled", "the turn was cancelled".into()));
                } else if Instant::now() > deadline {
                    let message = say!("the turn did not end within ", whole(timeout)?, "s");
                    stop = Some(("haskapTimeout", message));
                } else if idle.is_some_and(|idle| last.elapsed().as_secs_f64() > idle) {
                    let message = say!("nothing came for ", whole(idle_seconds)?, "s");
                    stop = Some(("haskapStreamIdle", message));
                }
                if let Some((code, message)) = stop {
                    let error = dict!(py, {"code" => code, "message" => message});
                    if code == "haskapStreamIdle" {
                        error.set_item("idle_seconds", idle_seconds)?;
                    }
                    turn.halt(error)?;
                }
            }
            Some((_, since)) if since.elapsed().as_secs() >= CANCEL_SECONDS => {
                // The CLI did not answer the cancel: its process is ended.
                server.call_method0("cut_process")?;
            }
            Some(_) => (),
        }
        if shown {
            draft.call_method0("tick")?;
        }
        let events = server.getattr(intern!(py, "_events"))?;
        let Some(event) = next_of(&events, Some(0.25))? else {
            continue;
        };
        last = Instant::now();
        if let Ok(piece) = event.cast::<Piece>() {
            turn.piece(&piece.get().0)?;
            continue;
        }
        let method = get(&event, "method")?;
        if is(&method, "_exit") {
            break None;
        }
        if is(&method, "_answered") {
            let msg = or_empty(get(&event, "message")?)?;
            if get(&msg, "id")?.eq(prompt)? {
                break Some(msg.cast_into::<PyDict>()?);
            }
            continue;
        }
        if !is(&method, "session/update") {
            continue;
        }
        let params = or_empty(get(&event, "params")?)?;
        if session.eq(text(&get(&params, "sessionId")?)?)? {
            turn.update(&or_empty(get(&params, "update")?)?)?;
        }
    };
    turn.finish(answer)
}

// Returns: The kind of failure turn ``result`` is, for the broker and the connection chain; None for a completed one.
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
    if code.is("haskapStreamIdle") {
        return idle_failure(&error).map(Some);
    }
    for (own, kind) in [
        ("haskapRequestBound", BOUND),
        ("haskap_boundary", REFUSED),
        ("haskapTurnedOff", REFUSED),
        ("haskapTimeout", ROLE),
        ("haskapCancelled", ROLE),
        ("haskapRuntimeExited", AMBIGUOUS),
        ("haskapRuntimeUnavailable", AMBIGUOUS),
        ("antigravity_stopped", AMBIGUOUS),
    ] {
        if code.is(own) {
            return given(kind, msg, None, code);
        }
    }
    let status = get(&error, "statusCode")?;
    let status = status.is_instance_of::<PyInt>().then_some(status);
    let http = match &status {
        Some(status) => near(status)?,
        None => 0,
    };
    let kind = of("status")?;
    let at = |status: i64| Some(number(py, status));
    if http == 401 || kind.is("UNAUTHENTICATED") {
        let msg = "Google refused the Antigravity sign-in; sign in again in Settings, Models.";
        return given(
            AUTH,
            msg.into(),
            at(401),
            "antigravity_signin_refused".into(),
        );
    }
    if http == 429 || kind.is("RESOURCE_EXHAUSTED") {
        return given(EXHAUSTED, msg, at(429), "antigravity_quota".into());
    }
    if http == 403 || kind.is("PERMISSION_DENIED") {
        return given(UNSUPPORTED, msg, at(403), "antigravity_permission".into());
    }
    if http >= 500 {
        return given(OUTAGE, msg, status, "antigravity_outage".into());
    }
    let code = if code.is("") {
        "antigravity_error".into()
    } else {
        code
    };
    given(AMBIGUOUS, msg, status, code)
}

// What harness/subscription/antigravity_runtime.py calls.
#[pymodule(name = "antigravity_runtime")]
pub mod part {
    #[pymodule_export]
    const OWN_ALLOWED: [&str; 3] = super::OWN_ALLOWED;
    #[pymodule_export]
    use super::{agent_file, answer, error_of, failure_of, follow, take};
}
