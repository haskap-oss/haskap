// harness/platform/shared/native/src/providers/wire.rs
// Purpose: Reads and writes the wire protocols the proxy forwards: usage, output-limit stops, refusals, output-limit
//   fields and streams of server-sent events. A request and an answer are Python's own data, as its json
//   read them (see providers/chat_messages.rs).
// Used by: harness/providers/wire.py, through harness/platform/shared/native/src/lib.rs.

use pyo3::exceptions::PyValueError;
use pyo3::prelude::*;
use pyo3::types::{PyBytes, PyDict, PyInt, PySlice, PyString};

use crate::data::{Any, Dict, as_dict, dict, int, is, is_bool, items, lines, string, text};
use crate::py::{Text, dumps, get, is_space, loads};

#[derive(Clone, Copy, PartialEq, Eq)]
pub enum Protocol {
    Anthropic,
    Chat,
    Responses,
    Codex,
}

impl Protocol {
    // Returns: The protocol of a protocol's or a provider's name.
    pub fn of(name: &Any<'_>) -> Self {
        [
            ("anthropic", Protocol::Anthropic),
            ("anthropic_messages", Protocol::Anthropic),
            ("openai_responses", Protocol::Responses),
            ("codex_appserver", Protocol::Codex),
        ]
        .into_iter()
        .find(|(known, _)| is(name, known))
        .map_or(Protocol::Chat, |(_, protocol)| protocol)
    }

    pub fn name(self) -> &'static str {
        match self {
            Protocol::Anthropic => "anthropic_messages",
            Protocol::Chat => "openai_chat",
            Protocol::Responses => "openai_responses",
            Protocol::Codex => "codex_appserver",
        }
    }
}

#[pyfunction]
fn protocol_of(name: &Any<'_>) -> &'static str {
    Protocol::of(name).name()
}

// Returns: Key ``key`` of ``held`` when it is a dict.
fn dict_at<'py>(held: &Dict<'py>, key: &str) -> PyResult<Option<Dict<'py>>> {
    Ok(as_dict(&get(held, key)?))
}

// Returns: Key ``key`` of ``held`` when it is a dict with something in it.
fn full_at<'py>(held: &Dict<'py>, key: &str) -> PyResult<Option<Dict<'py>>> {
    Ok(dict_at(held, key)?.filter(|d| !d.is_empty()))
}

// Returns: ``int(held.get(key) or 0)``, 0 without ``held``. Errors: Python's own, for what is no number.
fn count<'py>(py: Python<'py>, held: Option<&Dict<'py>>, key: &str) -> PyResult<Any<'py>> {
    match held {
        Some(held) => int(&get(held, key)?, 0),
        None => Ok(PyInt::new(py, 0).into_any()),
    }
}

// Returns: ``held.get(key) or {}``. Errors: Python's own, for a value that has no keys.
fn details<'py>(held: &Dict<'py>, key: &str) -> PyResult<Any<'py>> {
    let value = get(held, key)?;
    if value.is_truthy()? {
        Ok(value)
    } else {
        Ok(PyDict::new(held.py()).into_any())
    }
}

// An answer's tokens: the prompt's, those read from the cache, written to it (and written for an hour), the
// output's (harness/providers/wire.py, Counts).
type Counts<'py> = (Any<'py>, Any<'py>, Any<'py>, Any<'py>, Any<'py>);

#[pyfunction]
pub fn usage<'py>(protocol: &Any<'py>, body: &Any<'py>) -> PyResult<Option<Counts<'py>>> {
    let py = body.py();
    let Some(body) = as_dict(body) else {
        return Ok(None);
    };
    let mut found = full_at(&body, "usage")?;
    if found.is_none()
        && let Some(inner) = dict_at(&body, "response")?
    {
        // An error or event body may carry the response it is about.
        found = full_at(&inner, "usage")?;
    }
    let Some(u) = found else {
        return Ok(None);
    };
    let none = || PyInt::new(py, 0).into_any();
    if Protocol::of(protocol) == Protocol::Anthropic {
        let write = count(py, Some(&u), "cache_creation_input_tokens")?;
        let hour = count(
            py,
            dict_at(&u, "cache_creation")?.as_ref(),
            "ephemeral_1h_input_tokens",
        )?;
        let read = count(py, Some(&u), "cache_read_input_tokens")?;
        let prompt = count(py, Some(&u), "input_tokens")?
            .add(&write)?
            .add(&read)?;
        let output = count(py, Some(&u), "output_tokens")?;
        return Ok(Some((prompt, read, write.sub(&hour)?, hour, output)));
    }
    if u.contains("input_tokens")? {
        // Responses
        let d = details(&u, "input_tokens_details")?;
        let prompt = count(py, Some(&u), "input_tokens")?;
        let read = int(&get(&d, "cached_tokens")?, 0)?;
        let output = count(py, Some(&u), "output_tokens")?;
        return Ok(Some((prompt, read, none(), none(), output)));
    }
    // Chat Completions. Kimi also reports `cached_tokens` beside the counts, and the cache writes its newer
    // models bill (`cache_write_tokens`).
    let d = details(&u, "prompt_tokens_details")?;
    let mut cached = get(&d, "cached_tokens")?;
    if !cached.is_truthy()? {
        cached = get(&u, "cached_tokens")?;
    }
    let read = int(&cached, 0)?;
    let prompt = count(py, Some(&u), "prompt_tokens")?;
    let write = int(&get(&d, "cache_write_tokens")?, 0)?;
    let output = count(py, Some(&u), "completion_tokens")?;
    Ok(Some((prompt, read, write, none(), output)))
}

#[pyfunction]
pub fn total_tokens<'py>(body: &Any<'py>) -> PyResult<Any<'py>> {
    let py = body.py();
    let found = match as_dict(body) {
        Some(body) => dict_at(&body, "usage")?,
        None => None,
    };
    let Some(u) = found else {
        return Ok(PyInt::new(py, 0).into_any());
    };
    let total = get(&u, "total_tokens")?;
    if total.is_truthy()? {
        return int(&total, 0);
    }
    let mut sum = count(py, Some(&u), "input_tokens")?;
    for key in [
        "output_tokens",
        "cache_read_input_tokens",
        "cache_creation_input_tokens",
    ] {
        sum = sum.add(count(py, Some(&u), key)?)?;
    }
    Ok(sum)
}

#[pyfunction]
pub fn truncated(protocol: &Any<'_>, body: &Any<'_>) -> PyResult<bool> {
    let Some(body) = as_dict(body) else {
        return Ok(false);
    };
    if Protocol::of(protocol) == Protocol::Anthropic {
        return Ok(is(&get(&body, "stop_reason")?, "max_tokens"));
    }
    if let Some(why) = dict_at(&body, "incomplete_details")?
        && is(&get(&why, "reason")?, "max_output_tokens")
    {
        return Ok(true);
    }
    for choice in items(&get(&body, "choices")?)? {
        if let Some(choice) = as_dict(&choice)
            && is(&get(&choice, "finish_reason")?, "length")
        {
            return Ok(true);
        }
    }
    Ok(false)
}

#[pyfunction]
pub fn refusal(protocol: &Any<'_>, body: &Any<'_>) -> PyResult<&'static str> {
    let Some(body) = as_dict(body) else {
        return Ok("");
    };
    if Protocol::of(protocol) == Protocol::Anthropic || is(&get(&body, "type")?, "message") {
        let refused = is(&get(&body, "stop_reason")?, "refusal");
        return Ok(if refused { "refusal" } else { "" });
    }
    for choice in items(&get(&body, "choices")?)? {
        let Some(choice) = as_dict(&choice) else {
            continue;
        };
        let finish = get(&choice, "finish_reason")?;
        for why in ["content_filter", "sensitive"] {
            if is(&finish, why) {
                return Ok(why);
            }
        }
        if let Some(message) = dict_at(&choice, "message")?
            && get(&message, "refusal")?.is_truthy()?
        {
            return Ok("refusal");
        }
    }
    let answer = dict_at(&body, "response")?.unwrap_or(body);
    if let Some(why) = dict_at(&answer, "incomplete_details")?
        && is(&get(&why, "reason")?, "content_filter")
    {
        return Ok("content_filter");
    }
    for item in items(&get(&answer, "output")?)? {
        let Some(item) = as_dict(&item) else {
            continue;
        };
        if !is(&get(&item, "type")?, "message") {
            continue;
        }
        for part in items(&get(&item, "content")?)? {
            if let Some(part) = as_dict(&part)
                && is(&get(&part, "type")?, "refusal")
            {
                return Ok("refusal");
            }
        }
    }
    Ok("")
}

#[pyfunction]
pub fn set_output_limit(protocol: &Any<'_>, doc: &Dict<'_>, limit: &Any<'_>) -> PyResult<()> {
    let protocol = Protocol::of(protocol);
    if protocol == Protocol::Anthropic {
        doc.set_item("max_tokens", limit)
    } else if protocol == Protocol::Responses
        || doc.contains("input")?
        || doc.contains("max_output_tokens")?
    {
        doc.set_item("max_output_tokens", limit)
    } else {
        if doc.contains("max_tokens")? {
            doc.del_item("max_tokens")?;
        }
        doc.set_item("max_completion_tokens", limit)
    }
}

#[pyfunction]
pub fn answered_model(body: &Any<'_>) -> PyResult<Text> {
    let Some(body) = as_dict(body) else {
        return Ok(Text::default());
    };
    let model = get(&body, "model")?;
    if !model.is_truthy()?
        && let Some(inner) = dict_at(&body, "response")?
    {
        return text(&get(&inner, "model")?);
    }
    text(&model)
}

#[pyfunction]
pub fn asks_for_stream(protocol: &Any<'_>, doc: &Any<'_>) -> PyResult<bool> {
    let Some(doc) = as_dict(doc) else {
        return Ok(false);
    };
    Ok(is_bool(&get(&doc, "stream")?, true) && Protocol::of(protocol) != Protocol::Codex)
}

#[pyfunction]
pub fn ask_for_stream_usage(protocol: &Any<'_>, doc: &Dict<'_>) -> PyResult<bool> {
    if Protocol::of(protocol) != Protocol::Chat {
        return Ok(false);
    }
    let options = match dict_at(doc, "stream_options")? {
        Some(options) if is_bool(&get(&options, "include_usage")?, true) => return Ok(false),
        Some(options) => options.copy()?,
        None => PyDict::new(doc.py()),
    };
    options.set_item("include_usage", true)?;
    doc.set_item("stream_options", options)?;
    Ok(true)
}

#[pyfunction]
pub fn stream_error<'py>(
    protocol: &Any<'py>,
    message: &Bound<'py, PyString>,
    code: &Bound<'py, PyString>,
) -> PyResult<Bound<'py, PyBytes>> {
    let py = message.py();
    let error = || {
        PyResult::Ok(
            dict!(py, {"message" => message, "type" => "stream_interrupted", "code" => code}),
        )
    };
    let (event, body) = match Protocol::of(protocol) {
        Protocol::Anthropic => {
            let error = dict!(py, {"type" => "api_error", "message" => message});
            (
                "event: error\n",
                dict!(py, {"type" => "error", "error" => error}),
            )
        }
        Protocol::Responses => (
            "event: error\n",
            dict!(py, {
                "type" => "error", "code" => code, "message" => message, "param" => py.None(), "error" => error()?,
            }),
        ),
        Protocol::Chat | Protocol::Codex => ("", dict!(py, {"error" => error()?})),
    };
    let sent = format!("{event}data: {}\n\n", dumps(&body)?.to_str()?);
    Ok(PyBytes::new(py, sent.as_bytes()))
}

#[pyfunction]
pub fn error_message<'py>(body: &Any<'py>) -> PyResult<Any<'py>> {
    let py = body.py();
    let nothing = PyString::new(py, "").into_any();
    let Some(body) = as_dict(body) else {
        return Ok(nothing);
    };
    let error = get(&body, "error")?;
    let said = if let Some(error) = as_dict(&error) {
        let message = get(&error, "message")?;
        if message.is_truthy()? {
            message
        } else {
            get(&error, "type")?
        }
    } else if error.is_instance_of::<PyString>() {
        error
    } else {
        get(&body, "message")?
    };
    if !said.is_truthy()? {
        return Ok(nothing);
    }
    said.str()?.get_item(PySlice::new(py, 0, 500, 1))
}

// Returns: Where the first complete event of ``held`` ends (after its blank line), looked for from ``from`` on.
fn event_end(held: &[u8], from: usize) -> Option<usize> {
    let mut at = from;
    while let Some(next) = held[at..].iter().position(|b| matches!(b, b'\n' | b'\r')) {
        at += next;
        for blank in [&b"\n\n"[..], b"\r\n\r\n", b"\r\r"] {
            if held[at..].starts_with(blank) {
                return Some(at + blank.len());
            }
        }
        at += 1;
    }
    None
}

// An answer read as it streams past (harness/providers/wire.py says what it reads and why).
#[pyclass]
pub struct StreamTally {
    kind: Protocol,
    // What of the stream is no complete event yet, and up to where it was looked through for an end.
    held: Vec<u8>,
    seen: usize,
    #[pyo3(get)]
    model: Text,
    #[pyo3(get)]
    usage: Option<Py<PyDict>>,
    #[pyo3(get)]
    pub r#final: bool,
    #[pyo3(get)]
    pub stop: Text,
    #[pyo3(get)]
    response: Option<Py<PyDict>>,
    #[pyo3(get)]
    pub error: Option<Py<PyDict>>,
    #[pyo3(get)]
    events: u64,
    #[pyo3(get)]
    pub ended: bool,
    #[pyo3(get)]
    pub garbled: bool,
}

#[pymethods]
impl StreamTally {
    #[new]
    pub fn new(protocol: &Any<'_>) -> Self {
        StreamTally {
            kind: Protocol::of(protocol),
            held: Vec::new(),
            seen: 0,
            model: Text::default(),
            usage: None,
            r#final: false,
            stop: Text::default(),
            response: None,
            error: None,
            events: 0,
            ended: false,
            garbled: false,
        }
    }

    #[getter]
    fn protocol(&self) -> &'static str {
        self.kind.name()
    }

    // Returns: Whether the stream so far is a whole answer: its documented end arrived, with nothing unreadable
    //   and no error event before it.
    fn complete(&self) -> bool {
        self.ended && !self.garbled && self.error.is_none()
    }

    // Adds ``data``.
    // Returns: The events now complete, byte for byte, each read into the tally.
    pub fn feed<'py>(
        &mut self,
        py: Python<'py>,
        data: &[u8],
    ) -> PyResult<Vec<Bound<'py, PyBytes>>> {
        self.held.extend_from_slice(data);
        let mut out = Vec::new();
        while let Some(end) = event_end(&self.held, self.seen) {
            let raw: Vec<u8> = self.held.drain(..end).collect();
            self.seen = 0;
            self.read(py, &raw)?;
            out.push(PyBytes::new(py, &raw));
        }
        // (The longest blank line is four bytes: its first three may be here already.)
        self.seen = self.held.len().saturating_sub(3);
        Ok(out)
    }

    // Returns: What is left when the stream ends: a cut-off event, read for what it carries (it never ended, so
    //   that it does not parse does not mark the stream garbled), as it is.
    pub fn rest<'py>(&mut self, py: Python<'py>) -> PyResult<Bound<'py, PyBytes>> {
        let raw = std::mem::take(&mut self.held);
        self.seen = 0;
        let garbled = self.garbled;
        self.read(py, &raw)?;
        self.garbled = garbled;
        Ok(PyBytes::new(py, &raw))
    }

    // Returns: What the stream said, shaped as the unstreamed answer, with no ``usage`` unless the stream's final
    //   usage arrived.
    pub fn answer<'py>(&self, py: Python<'py>) -> PyResult<Dict<'py>> {
        let stop = Some(&self.stop).filter(|stop| !stop.is(""));
        let doc = match self.kind {
            Protocol::Anthropic => {
                dict!(py, {"type" => "message", "model" => &self.model, "stop_reason" => stop})
            }
            Protocol::Responses => {
                let base = match &self.response {
                    Some(response) => response.bind(py).copy()?,
                    None => PyDict::new(py),
                };
                if base.contains("usage")? {
                    base.del_item("usage")?;
                }
                if !get(&base, "model")?.is_truthy()? {
                    base.set_item("model", &self.model)?;
                }
                base
            }
            Protocol::Chat | Protocol::Codex => {
                let choice = dict!(py, {"index" => 0, "finish_reason" => stop});
                dict!(py, {"object" => "chat.completion", "model" => &self.model, "choices" => [choice]})
            }
        };
        if let Some(usage) = &self.usage
            && self.r#final
            && !usage.bind(py).is_empty()
        {
            doc.set_item("usage", usage)?;
        }
        Ok(doc)
    }
}

impl StreamTally {
    // Reads one event's data: ``[DONE]`` and empty data are ignored, JSON that does not parse marks the stream
    // garbled, an error event is kept as ``error``, anything else goes to the protocol's reader.
    fn read(&mut self, py: Python<'_>, raw: &[u8]) -> PyResult<()> {
        let raw = String::from_utf8_lossy(raw);
        let data: Vec<&str> = lines(&raw)
            .filter_map(|line| line.strip_prefix("data:"))
            .map(|line| line.strip_prefix(' ').unwrap_or(line))
            .collect();
        let data = data.join("\n");
        if data.is_empty() || data.trim_matches(is_space) == "[DONE]" {
            return Ok(());
        }
        let event = match loads(PyString::new(py, &data).as_any()) {
            Ok(event) => event,
            Err(e) if e.is_instance_of::<PyValueError>(py) => {
                self.garbled = true;
                return Ok(());
            }
            Err(e) => return Err(e),
        };
        let Some(event) = as_dict(&event) else {
            return Ok(());
        };
        self.events += 1;
        let error = get(&event, "error")?;
        if error.is_instance_of::<PyDict>()
            || error.is_instance_of::<PyString>()
            || is(&get(&event, "type")?, "error")
        {
            self.error = Some(event.unbind());
            return Ok(());
        }
        match self.kind {
            Protocol::Anthropic => self.anthropic(&event),
            Protocol::Responses => self.responses(&event),
            Protocol::Chat | Protocol::Codex => self.chat(&event),
        }
    }

    // Keeps the model ``said`` names, when it names one.
    fn named(&mut self, said: &Dict<'_>) -> PyResult<()> {
        let model = get(said, "model")?;
        if model.is_truthy()? {
            self.model = string(&model)?;
        }
        Ok(())
    }

    fn closed(&mut self, usage: &Dict<'_>) -> PyResult<()> {
        self.usage = Some(usage.copy()?.unbind());
        self.r#final = true;
        Ok(())
    }

    // A Chat Completions chunk: model, ``finish_reason`` (the end) and usage (also from the last choice, as
    // Moonshot's older stream format reports it).
    fn chat(&mut self, event: &Dict<'_>) -> PyResult<()> {
        self.named(event)?;
        let mut usage = get(event, "usage")?;
        for choice in items(&get(event, "choices")?)? {
            let Some(choice) = as_dict(&choice) else {
                continue;
            };
            let why = get(&choice, "finish_reason")?;
            if why.is_truthy()? {
                self.stop = string(&why)?;
                self.ended = true;
            }
            let own = get(&choice, "usage")?;
            if own.is_instance_of::<PyDict>() && !usage.is_truthy()? {
                usage = own;
            }
        }
        match as_dict(&usage).filter(|u| !u.is_empty()) {
            Some(usage) => self.closed(&usage),
            None => Ok(()),
        }
    }

    // A Messages event: model and usage from ``message_start``, stop reason and final cumulative usage from
    // ``message_delta``, the end at ``message_stop``.
    fn anthropic(&mut self, event: &Dict<'_>) -> PyResult<()> {
        let kind = get(event, "type")?;
        if is(&kind, "message_start") {
            if let Some(message) = dict_at(event, "message")? {
                self.named(&message)?;
                if let Some(usage) = dict_at(&message, "usage")? {
                    self.usage = Some(usage.copy()?.unbind());
                }
            }
        } else if is(&kind, "message_delta") {
            if let Some(delta) = dict_at(event, "delta")? {
                let why = get(&delta, "stop_reason")?;
                if why.is_truthy()? {
                    self.stop = string(&why)?;
                }
            }
            if let Some(usage) = dict_at(event, "usage")? {
                // Cumulative: what it reports replaces what message_start did.
                let sum = match &self.usage {
                    Some(before) => before.bind(event.py()).copy()?,
                    None => PyDict::new(event.py()),
                };
                for (key, value) in usage {
                    if !value.is_none() {
                        sum.set_item(key, value)?;
                    }
                }
                self.usage = Some(sum.unbind());
                self.r#final = true;
            }
        } else if is(&kind, "message_stop") {
            self.ended = true;
        }
        Ok(())
    }

    // A Responses API event: the terminal events (completed, incomplete, failed: each a documented end that says
    // so itself, and the client reads it as such) end it and carry the response and its usage.
    fn responses(&mut self, event: &Dict<'_>) -> PyResult<()> {
        let Some(response) = dict_at(event, "response")? else {
            return Ok(());
        };
        self.named(&response)?;
        let kind = get(event, "type")?;
        if [
            "response.completed",
            "response.incomplete",
            "response.failed",
        ]
        .iter()
        .any(|end| is(&kind, end))
        {
            self.ended = true;
            let usage = full_at(&response, "usage")?;
            self.response = Some(response.unbind());
            if let Some(usage) = usage {
                self.closed(&usage)?;
            }
        }
        Ok(())
    }
}

// What harness/providers/wire.py calls.
#[pymodule(name = "wire")]
pub mod part {
    #[pymodule_export]
    use super::{
        StreamTally, answered_model, ask_for_stream_usage, asks_for_stream, error_message,
        protocol_of, refusal, set_output_limit, stream_error, total_tokens, truncated, usage,
    };
}

#[cfg(test)]
mod tests {
    use super::event_end;

    #[test]
    fn an_event_ends_at_its_first_blank_line() {
        assert_eq!(event_end(b"data: 1\n\ndata: 2\n\n", 0), Some(9));
        assert_eq!(event_end(b"data: 1\r\n\r\nrest", 0), Some(11));
        assert_eq!(event_end(b"a\r\rb\n\n", 0), Some(3));
        assert_eq!(event_end(b"a\nb\r\nc", 0), None);
        assert_eq!(event_end(b"data: 1\r\n\r\n", 8), None);
        assert_eq!(event_end(b"data: 1\r\n\r\n", 7), Some(11));
    }
}
