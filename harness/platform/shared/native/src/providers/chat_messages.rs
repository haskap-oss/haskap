// harness/platform/shared/native/src/providers/chat_messages.rs
// Purpose: Chat Completions to Anthropic Messages and back (what is read from a request, what is not
//   sent and what is refused: harness/providers/chat_messages.py), and what a provider says when a
//   prompt is longer than its model's window. A request and an answer are Python's own data, as its json read
//   them: a tool's schema, a call's input or a picture goes from one to the other as the object it is, never
//   copied, and odd values (half of an emoji, a very large number) stay what they were.
// Used by: harness/providers/chat_messages.py, through harness/platform/shared/native/src/lib.rs.

use std::sync::LazyLock;
use std::time::{SystemTime, UNIX_EPOCH};

use pyo3::exceptions::{PyTypeError, PyValueError};
use pyo3::prelude::*;
use pyo3::types::{PyBool, PyBytes, PyDict, PyInt, PyList, PySlice, PyString};
use regex::Regex;

use crate::py::{Text, dumps, get, loads, or, str_of};

pyo3::create_exception!(
    harness.providers.chat_messages,
    TranslationError,
    PyValueError,
    "What a request asks for that Messages cannot give."
);

// Anthropic's stop reasons as Chat Completions finish reasons ("stop" for any other).
const FINISH: &[(&str, &str)] = &[
    ("end_turn", "stop"),
    ("stop_sequence", "stop"),
    ("pause_turn", "stop"),
    ("max_tokens", "length"),
    ("model_context_window_exceeded", "length"),
    ("tool_use", "tool_calls"),
    ("refusal", "content_filter"),
];
// Effort from reasoning_effort (OpenAI's "minimal" is Anthropic's lowest).
const EFFORT: &[(&str, &str)] = &[
    ("minimal", "low"),
    ("low", "low"),
    ("medium", "medium"),
    ("high", "high"),
    ("xhigh", "xhigh"),
    ("max", "max"),
];
// Anthropic's error types as the OpenAI error types its clients raise on.
const ERROR_TYPES: &[(&str, &str)] = &[
    ("invalid_request_error", "invalid_request_error"),
    ("authentication_error", "authentication_error"),
    ("permission_error", "permission_error"),
    ("not_found_error", "not_found_error"),
    ("request_too_large", "invalid_request_error"),
    ("rate_limit_error", "rate_limit_exceeded"),
    ("api_error", "server_error"),
    ("overloaded_error", "server_error"),
    ("timeout_error", "server_error"),
];
const JSON_OBJECT: &str = "Answer with one JSON object and nothing else.";

type Any<'py> = Bound<'py, PyAny>;
type Dict<'py> = Bound<'py, PyDict>;

// A dict of the given keys and values, in their order.
macro_rules! dict {
    ($py:expr, {$($key:expr => $value:expr),* $(,)?}) => {{
        let made = PyDict::new($py);
        $(made.set_item($key, $value)?;)*
        made
    }};
}

// Returns: The error a client reads as a 400, saying ``why``.
fn refused(why: impl Into<Text>) -> PyErr {
    TranslationError::new_err(why.into())
}

// Returns: Text of ``parts`` one after the other.
fn joined(parts: &[&dyn AsRef<[u8]>]) -> Text {
    let mut out = Text::default();
    for part in parts {
        out.push(part);
    }
    out
}

// Returns: What ``table`` has for ``key``.
fn found(table: &[(&str, &'static str)], key: &Text) -> Option<&'static str> {
    let row = table.iter().find(|(name, _)| key.is(name))?;
    Some(row.1)
}

// Returns: ``value`` when it is a dict.
fn as_dict<'py>(value: &Any<'py>) -> Option<Dict<'py>> {
    value.cast::<PyDict>().ok().cloned()
}

// Returns: Whether ``value`` is the text ``text``.
fn is(value: &Any<'_>, text: &str) -> bool {
    value
        .cast::<PyString>()
        .is_ok_and(|s| s.to_str().is_ok_and(|s| s == text))
}

// Returns: Whether ``value`` is True (or False) itself.
fn is_bool(value: &Any<'_>, which: bool) -> bool {
    value.cast::<PyBool>().is_ok_and(|b| b.is_true() == which)
}

// Returns: ``str(value)``.
fn string(value: &Any<'_>) -> PyResult<Text> {
    value.str()?.extract()
}

// Returns: ``str(value or "")``.
fn text(value: &Any<'_>) -> PyResult<Text> {
    if value.is_truthy()? {
        string(value)
    } else {
        Ok(Text::default())
    }
}

// Returns: ``int(value or other)``. Errors: Python's own, for what is no number.
fn int<'py>(value: &Any<'py>, other: i64) -> PyResult<Any<'py>> {
    let py = value.py();
    if value.is_truthy()? {
        py.get_type::<PyInt>().call1((value,))
    } else {
        Ok(other.into_pyobject(py)?.into_any())
    }
}

// Returns: The items of ``value or []``. Errors: Python's own, for what has none.
fn items<'py>(value: &Any<'py>) -> PyResult<Vec<Any<'py>>> {
    if value.is_truthy()? {
        value.try_iter()?.collect()
    } else {
        Ok(Vec::new())
    }
}

// Returns: The seconds since 1970.
fn now() -> f64 {
    SystemTime::now()
        .duration_since(UNIX_EPOCH)
        .map_or(0.0, |d| d.as_secs_f64())
}

fn text_block<'py>(py: Python<'py>, text: impl IntoPyObject<'py>) -> PyResult<Dict<'py>> {
    Ok(dict!(py, {"type" => "text", "text" => text}))
}

// ---- a request

// Returns: The Messages content blocks of Chat Completions content (text or a list of parts); ``role``
//   says which parts it may hold.
// Errors: TranslationError for a part Messages cannot take.
fn blocks<'py>(content: &Any<'py>, role: &str) -> PyResult<Vec<Dict<'py>>> {
    let py = content.py();
    if content.is_none() {
        return Ok(Vec::new());
    }
    if content.is_instance_of::<PyString>() {
        return if content.is_truthy()? {
            Ok(vec![text_block(py, content)?])
        } else {
            Ok(Vec::new())
        };
    }
    let Ok(parts) = content.cast::<PyList>() else {
        return Err(refused(format!(
            "a {role} message's content must be text or a list of parts"
        )));
    };
    let mut out = Vec::new();
    for part in parts {
        if part.is_instance_of::<PyString>() {
            if part.is_truthy()? {
                out.push(text_block(py, part)?);
            }
            continue;
        }
        let Some(part) = as_dict(&part) else {
            return Err(refused(format!(
                "a {role} message has a part that is not an object"
            )));
        };
        let kind = get(&part, "type")?;
        let refusal = is(&kind, "refusal");
        if refusal
            || ["text", "input_text", "output_text"]
                .iter()
                .any(|k| is(&kind, k))
        {
            let said = get(&part, if refusal { "refusal" } else { "text" })?;
            if said.is_instance_of::<PyString>() && said.is_truthy()? {
                out.push(text_block(py, said)?);
            }
        } else if is(&kind, "image_url") && role == "user" {
            out.push(image(&get(&part, "image_url")?)?);
        } else if is(&kind, "file") && role == "user" {
            out.push(document(&get(&part, "file")?)?);
        } else if is(&kind, "input_audio") {
            return Err(refused("Anthropic's models take no audio input"));
        } else {
            return Err(refused(joined(&[
                &format!("a {role} message's "),
                &kind.repr()?.extract::<Text>()?,
                &" part has no Messages form",
            ])));
        }
    }
    Ok(out)
}

// Returns: (media type, base64 data) of a data: URL, or None for any other URL.
fn data_url(url: &Text) -> Option<(Text, Text)> {
    let rest = url.as_ref().strip_prefix(b"data:")?;
    let comma = rest.iter().position(|b| *b == b',')?;
    let head = rest[..comma].strip_suffix(b";base64")?;
    let media = if head.is_empty() {
        "application/octet-stream".into()
    } else {
        Text::part(head)
    };
    Some((media, Text::part(&rest[comma + 1..])))
}

fn image<'py>(spec: &Any<'py>) -> PyResult<Dict<'py>> {
    let py = spec.py();
    let url = match as_dict(spec) {
        Some(spec) => get(&spec, "url")?,
        None => spec.clone(),
    };
    if !url.is_instance_of::<PyString>() || !url.is_truthy()? {
        return Err(refused("an image part has no URL"));
    }
    let link: Text = url.extract()?;
    let source = if let Some((media, data)) = data_url(&link) {
        dict!(py, {"type" => "base64", "media_type" => media, "data" => data})
    } else if link.starts_with("https://") || link.starts_with("http://") {
        dict!(py, {"type" => "url", "url" => url})
    } else {
        return Err(refused(
            "an image part's URL must be a data: URL or a web link",
        ));
    };
    Ok(dict!(py, {"type" => "image", "source" => source}))
}

fn document<'py>(spec: &Any<'py>) -> PyResult<Dict<'py>> {
    let py = spec.py();
    let spec = as_dict(spec).unwrap_or_else(|| PyDict::new(py));
    let Some((media, data)) = data_url(&text(&get(&spec, "file_data")?)?) else {
        return Err(refused(
            "a file part must carry its file inline (file_data as a data: URL); a file_id names a \
             file Anthropic does not have",
        ));
    };
    let source = if media.is("application/pdf") {
        dict!(py, {"type" => "base64", "media_type" => media, "data" => data})
    } else if media.starts_with("text/") {
        let read = || {
            py.import("base64")?
                .call_method1("b64decode", (data,))?
                .call_method1("decode", ("utf-8",))
        };
        let words = read().map_err(|e| {
            if !e.is_instance_of::<PyValueError>(py) {
                return e;
            }
            let why = refused("a text file part is not UTF-8 text");
            why.set_cause(py, Some(e));
            why
        })?;
        dict!(py, {"type" => "text", "media_type" => "text/plain", "data" => words})
    } else {
        return Err(refused(joined(&[
            &"a file part of type ",
            &media,
            &" has no Messages form (PDF and text files do)",
        ])));
    };
    let block = dict!(py, {"type" => "document", "source" => source});
    let name = get(&spec, "filename")?;
    if name.is_truthy()? {
        block.set_item("title", name.str()?)?;
    }
    Ok(block)
}

// Returns: A tool call's arguments (a JSON object in a string) as the object Messages takes.
fn input<'py>(arguments: &Any<'py>) -> PyResult<Dict<'py>> {
    let py = arguments.py();
    if let Some(given) = as_dict(arguments) {
        return Ok(given);
    }
    match loads(&or(arguments, "{}")?) {
        Ok(got) => match as_dict(&got) {
            Some(got) => Ok(got),
            None => Ok(dict!(py, {"value" => got})),
        },
        Err(e) if e.is_instance_of::<PyValueError>(py) || e.is_instance_of::<PyTypeError>(py) => {
            Ok(dict!(py, {"_raw" => arguments.str()?}))
        }
        Err(e) => Err(e),
    }
}

fn tool_use<'py>(id: impl IntoPyObject<'py>, f: &Dict<'py>) -> PyResult<Dict<'py>> {
    let name = get(f, "name")?.str()?;
    let input = input(&get(f, "arguments")?)?;
    Ok(dict!(f.py(), {"type" => "tool_use", "id" => id, "name" => name, "input" => input}))
}

fn tool_result<'py>(id: impl IntoPyObject<'py>, content: &Any<'py>) -> PyResult<Dict<'py>> {
    let py = content.py();
    let body = if content.is_instance_of::<PyList>() {
        // (A tool's result holds text alone: blocks() refuses any other part of it.)
        let parts = blocks(content, "tool")?;
        if parts.is_empty() {
            PyString::new(py, "").into_any()
        } else {
            PyList::new(py, parts)?.into_any()
        }
    } else if content.is_none() {
        PyString::new(py, "").into_any()
    } else {
        content.str()?.into_any()
    };
    Ok(dict!(py, {"type" => "tool_result", "tool_use_id" => id, "content" => body}))
}

// The turns of a conversation as Messages takes them: what one side says in a row is one turn.
#[derive(Default)]
struct Turns<'py>(Vec<(&'static str, Vec<Dict<'py>>)>);

impl<'py> Turns<'py> {
    fn add(&mut self, role: &'static str, blocks: Vec<Dict<'py>>) {
        if blocks.is_empty() {
            return;
        }
        match self.0.last_mut() {
            Some((last, said)) if *last == role => said.extend(blocks),
            _ => self.0.push((role, blocks)),
        }
    }

    // Returns: Them as a request's messages. Messages begins with the user; a conversation that does not is
    //   given an empty one.
    fn list(mut self, py: Python<'py>) -> PyResult<Bound<'py, PyList>> {
        if self.0.first().is_some_and(|(role, _)| *role != "user") {
            self.0
                .insert(0, ("user", vec![text_block(py, "(continue)")?]));
        }
        let out = PyList::empty(py);
        for (role, blocks) in self.0 {
            out.append(dict!(py, {"role" => role, "content" => blocks}))?;
        }
        Ok(out)
    }
}

type Conversation<'py> = (Vec<Dict<'py>>, Bound<'py, PyList>);

// Returns: (system blocks, messages) of a Chat Completions ``messages`` list.
// Errors: TranslationError for a message Messages cannot take.
fn messages<'py>(all: &Any<'py>) -> PyResult<Conversation<'py>> {
    let all = match all.cast::<PyList>() {
        Ok(all) if !all.is_empty() => all,
        _ => return Err(refused("the request has no messages")),
    };
    let mut system = Vec::new();
    let mut turns = Turns::default();
    // (call id, name) of legacy function calls not answered yet.
    let mut legacy: Vec<(String, Text)> = Vec::new();
    for (n, m) in all.iter().enumerate() {
        let Some(m) = as_dict(&m) else {
            return Err(refused("a message is not an object"));
        };
        let role = get(&m, "role")?;
        let content = get(&m, "content")?;
        if is(&role, "system") || is(&role, "developer") {
            system.extend(blocks(&content, "system")?);
        } else if is(&role, "user") {
            turns.add("user", blocks(&content, "user")?);
        } else if is(&role, "assistant") {
            let mut said = blocks(&content, "assistant")?;
            for call in items(&get(&m, "tool_calls")?)? {
                said.push(tool_call(&call)?);
            }
            if let Some(call) = as_dict(&get(&m, "function_call")?)
                && get(&call, "name")?.is_truthy()?
            {
                let id = format!("call_legacy_{n}");
                said.push(tool_use(&id, &call)?);
                legacy.push((id, string(&get(&call, "name")?)?));
            }
            turns.add("assistant", said);
        } else if is(&role, "tool") {
            let id = get(&m, "tool_call_id")?;
            if !id.is_truthy()? {
                return Err(refused("a tool message has no tool_call_id"));
            }
            turns.add("user", vec![tool_result(id.str()?, &content)?]);
        } else if is(&role, "function") {
            let name = text(&get(&m, "name")?)?;
            let Some(at) = legacy.iter().position(|(_, called)| *called == name) else {
                let name = name.into_pyobject(all.py())?.repr()?;
                return Err(refused(joined(&[
                    &"a function message answers no call of ",
                    &name.extract::<Text>()?,
                ])));
            };
            let (id, _) = legacy.remove(at);
            turns.add("user", vec![tool_result(id, &content)?]);
        } else {
            return Err(refused(joined(&[
                &"a message's role ",
                &role.repr()?.extract::<Text>()?,
                &" has no Messages form",
            ])));
        }
    }
    Ok((system, turns.list(all.py())?))
}

// Returns: The Messages block of one of an assistant's ``tool_calls``.
fn tool_call<'py>(call: &Any<'py>) -> PyResult<Dict<'py>> {
    if let Some(call) = as_dict(call)
        && let Some(f) = as_dict(&get(&call, "function")?)
    {
        let id = get(&call, "id")?;
        if id.is_truthy()? && get(&f, "name")?.is_truthy()? {
            return tool_use(id.str()?, &f);
        }
    }
    Err(refused("an assistant tool call has no id or name"))
}

// Returns: The Messages tool of Chat Completions tool ``t``.
fn tool<'py>(t: &Any<'py>) -> PyResult<Dict<'py>> {
    let given = as_dict(t);
    let kind = match &given {
        Some(t) => t.get_item("type")?,
        None => Some(t.clone()),
    };
    let sound = kind.as_ref().is_none_or(|kind| is(kind, "function"));
    let Some(given) = given.filter(|_| sound) else {
        let kind = kind.unwrap_or_else(|| t.clone()).repr()?;
        return Err(refused(joined(&[
            &"a tool of type ",
            &kind.extract::<Text>()?,
            &" has no Messages form (function tools do)",
        ])));
    };
    function(&as_dict(&get(&given, "function")?).unwrap_or(given))
}

// Returns: The Messages tool of function ``f``.
fn function<'py>(f: &Dict<'py>) -> PyResult<Dict<'py>> {
    let py = f.py();
    let name = get(f, "name")?;
    if !name.is_truthy()? {
        return Err(refused("a tool has no name"));
    }
    let schema = match as_dict(&get(f, "parameters")?) {
        Some(schema) if !schema.is_empty() => schema,
        _ => dict!(py, {"type" => "object", "properties" => PyDict::new(py)}),
    };
    let out = dict!(py, {"name" => name.str()?, "input_schema" => schema});
    let about = get(f, "description")?;
    if about.is_truthy()? {
        out.set_item("description", about.str()?)?;
    }
    if is_bool(&get(f, "strict")?, true) {
        out.set_item("strict", true)?;
    }
    Ok(out)
}

fn tool_choice<'py>(choice: &Any<'py>, parallel: &Any<'py>) -> PyResult<Option<Dict<'py>>> {
    let py = choice.py();
    let kind = [("auto", "auto"), ("none", "none"), ("required", "any")]
        .into_iter()
        .find(|(said, _)| is(choice, said));
    let named = |name: &Any<'py>| -> PyResult<_> {
        Ok(Some(dict!(py, {"type" => "tool", "name" => text(name)?})))
    };
    let out = if choice.is_none() {
        None
    } else if let Some((_, kind)) = kind {
        Some(dict!(py, {"type" => kind}))
    } else if let Some(choice) = as_dict(choice)
        && let Some(f) = as_dict(&get(&choice, "function")?)
    {
        named(&get(&f, "name")?)?
    } else if let Some(choice) = as_dict(choice)
        && get(&choice, "name")?.is_truthy()?
    {
        // (The legacy function_call.)
        named(&get(&choice, "name")?)?
    } else {
        return Err(refused(joined(&[
            &"tool_choice ",
            &choice.repr()?.extract::<Text>()?,
            &" has no Messages form",
        ])));
    };
    if is_bool(parallel, false) && !is(choice, "none") {
        let out = match out {
            Some(out) => out,
            None => dict!(py, {"type" => "auto"}),
        };
        out.set_item("disable_parallel_tool_use", true)?;
        return Ok(Some(out));
    }
    Ok(out)
}

// Returns: Anthropic's own web search tool for a request's ``web_search_options``.
fn web_search<'py>(options: &Dict<'py>) -> PyResult<Dict<'py>> {
    let py = options.py();
    let tool = dict!(py, {"type" => "web_search_20250305", "name" => "web_search"});
    let near = match as_dict(&get(options, "user_location")?) {
        Some(place) => as_dict(&get(&place, "approximate")?),
        None => None,
    };
    if let Some(near) = near.filter(|near| !near.is_empty()) {
        let place = dict!(py, {"type" => "approximate"});
        for (k, v) in near {
            if ["city", "region", "country", "timezone"]
                .iter()
                .any(|key| is(&k, key))
            {
                place.set_item(k, v)?;
            }
        }
        tool.set_item("user_location", place)?;
    }
    Ok(tool)
}

// Returns: The Anthropic Messages request for Chat Completions request ``doc``; ``most`` is the output limit
//   of one that names none.
// Errors: TranslationError (a 400 for the client) for what Messages cannot do.
#[pyfunction]
pub fn request<'py>(doc: &Any<'py>, most: i64) -> PyResult<Dict<'py>> {
    let py = doc.py();
    let Some(doc) = as_dict(doc) else {
        return Err(refused("the request is not a JSON object"));
    };
    let field = |key: &str| get(&doc, key);
    if !int(&field("n")?, 1)?.eq(1)? {
        return Err(refused(
            "Anthropic's models give one answer per request (n must be 1)",
        ));
    }
    if field("logprobs")?.is_truthy()? || field("top_logprobs")?.is_truthy()? {
        return Err(refused("Anthropic's models give no log probabilities"));
    }
    let ways = field("modalities")?;
    if field("audio")?.is_truthy()? || ways.is_truthy()? && ways.contains("audio")? {
        return Err(refused("Anthropic's models give no audio"));
    }
    let (mut system, messages) = messages(&field("messages")?)?;
    let limit = field("max_completion_tokens")?;
    let limit = if limit.is_truthy()? {
        limit
    } else {
        field("max_tokens")?
    };
    let out = dict!(py, {
        "model" => field("model")?, "messages" => messages, "max_tokens" => int(&limit, most)?,
    });
    let format = as_dict(&field("response_format")?).unwrap_or_else(|| PyDict::new(py));
    let kind = get(&format, "type")?;
    if is(&kind, "json_object") {
        system.push(text_block(py, JSON_OBJECT)?);
    }
    if !system.is_empty() {
        out.set_item("system", system)?;
    }
    let stop = field("stop")?;
    let stops = if stop.is_instance_of::<PyString>() {
        vec![stop]
    } else {
        items(&stop)?
    };
    let sound = PyList::empty(py);
    for s in stops {
        if s.is_instance_of::<PyString>() && s.call_method0("strip")?.is_truthy()? {
            sound.append(s)?;
        }
    }
    if !sound.is_empty() {
        out.set_item("stop_sequences", sound)?;
    }
    let mut tools = Vec::new();
    for t in items(&field("tools")?)? {
        tools.push(tool(&t)?);
    }
    for f in items(&field("functions")?)? {
        tools.push(tool(
            dict!(py, {"type" => "function", "function" => f}).as_any(),
        )?);
    }
    if let Some(options) = as_dict(&field("web_search_options")?) {
        tools.push(web_search(&options)?);
    }
    let any_tool = !tools.is_empty();
    if any_tool {
        out.set_item("tools", tools)?;
    }
    let choice = match doc.get_item("tool_choice")? {
        Some(choice) => choice,
        None => field("function_call")?,
    };
    if let Some(chosen) = tool_choice(&choice, &field("parallel_tool_calls")?)?
        && (any_tool || is(&choice, "none"))
    {
        out.set_item("tool_choice", chosen)?;
    }
    let config = PyDict::new(py);
    if is(&kind, "json_schema") {
        let held = get(&format, "json_schema")?;
        let schema = if held.is_truthy()? {
            as_dict(&held.call_method1("get", ("schema",))?)
        } else {
            None
        };
        let Some(schema) = schema else {
            return Err(refused("response_format json_schema has no schema"));
        };
        config.set_item(
            "format",
            dict!(py, {"type" => "json_schema", "schema" => schema}),
        )?;
    }
    if let Some(effort) = found(EFFORT, &text(&field("reasoning_effort")?)?) {
        config.set_item("effort", effort)?;
    }
    if !config.is_empty() {
        out.set_item("output_config", config)?;
    }
    let user = field("user")?;
    if user.is_instance_of::<PyString>() && user.is_truthy()? {
        let id = user.get_item(PySlice::new(py, 0, 256, 1))?;
        out.set_item("metadata", dict!(py, {"user_id" => id}))?;
    }
    if is_bool(&field("stream")?, true) {
        out.set_item("stream", true)?;
    }
    Ok(out)
}

// ---- an answer

// Returns: The Chat Completions usage of Anthropic usage ``u`` (prompt tokens counting the cache's reads
//   and writes, as Chat Completions counts cached tokens in the prompt).
#[pyfunction]
pub fn usage<'py>(u: &Any<'py>) -> PyResult<Dict<'py>> {
    let py = u.py();
    let u = as_dict(u).unwrap_or_else(|| PyDict::new(py));
    let count = |key: &str| int(&get(&u, key)?, 0);
    let read = count("cache_read_input_tokens")?;
    let write = count("cache_creation_input_tokens")?;
    let prompt = count("input_tokens")?.add(&read)?.add(&write)?;
    let output = count("output_tokens")?;
    let total = prompt.add(&output)?;
    let details = dict!(py, {"cached_tokens" => read, "cache_write_tokens" => write});
    Ok(dict!(py, {
        "prompt_tokens" => prompt, "completion_tokens" => output, "total_tokens" => total,
        "prompt_tokens_details" => details,
    }))
}

// Returns: The id of the Chat Completions answer that Messages answer ``id`` is given as.
fn answer_id(id: &Text) -> Text {
    if id.is("") {
        return joined(&[&"chatcmpl-", &((now() * 1000.0) as u64).to_string()]);
    }
    joined(&[&"chatcmpl-", id])
}

// Returns: The Chat Completions finish reason of stop reason ``why``.
fn finish(why: &Text) -> &'static str {
    found(FINISH, why).unwrap_or("stop")
}

// Returns: The Chat Completions answer of a whole Messages answer ``msg``.
#[pyfunction]
pub fn answer<'py>(msg: &Any<'py>) -> PyResult<Dict<'py>> {
    let py = msg.py();
    let field = |key: &str| get(msg, key);
    let (mut said, mut thought, mut calls) = (None, None, Vec::new());
    for b in items(&field("content")?)? {
        let Some(b) = as_dict(&b) else { continue };
        let kind = get(&b, "type")?;
        if is(&kind, "text") {
            said.get_or_insert_with(Text::default)
                .push(text(&get(&b, "text")?)?);
        } else if is(&kind, "thinking") {
            let more = text(&get(&b, "thinking")?)?;
            if get(&b, "thinking")?.is_truthy()? {
                match &mut thought {
                    None => thought = Some(more),
                    Some(thought) => {
                        thought.push("\n");
                        thought.push(more);
                    }
                }
            }
        } else if is(&kind, "tool_use") {
            let given = get(&b, "input")?;
            let given = if given.is_truthy()? {
                given
            } else {
                PyDict::new(py).into_any()
            };
            let f = dict!(py, {"name" => text(&get(&b, "name")?)?, "arguments" => dumps(&given)?});
            calls.push(
                dict!(py, {"id" => text(&get(&b, "id")?)?, "type" => "function", "function" => f}),
            );
        }
    }
    if calls.is_empty() {
        said.get_or_insert_with(Text::default);
    }
    let message = dict!(py, {"role" => "assistant", "content" => said});
    if let Some(thought) = thought {
        message.set_item("reasoning_content", thought)?;
    }
    if !calls.is_empty() {
        message.set_item("tool_calls", calls)?;
    }
    let stop = field("stop_reason")?;
    if is(&stop, "refusal") {
        let details = field("stop_details")?;
        let mut why = Text::default();
        if details.is_truthy()? {
            why = text(&get(&details, "explanation")?)?;
        }
        if why.is("") {
            why = "The model declined to answer.".into();
        }
        message.set_item("refusal", why)?;
    }
    let id = answer_id(&text(&field("id")?)?);
    let model = text(&field("model")?)?;
    let choice =
        dict!(py, {"index" => 0, "message" => message, "finish_reason" => finish(&text(&stop)?)});
    Ok(dict!(py, {
        "id" => id, "object" => "chat.completion", "created" => now() as u64, "model" => model,
        "choices" => [choice], "usage" => usage(&field("usage")?)?,
    }))
}

// ---- an error

// Returns: The JSON object body ``out`` holds, or None for any other body.
fn body<'py>(py: Python<'py>, out: &[u8]) -> PyResult<Option<Dict<'py>>> {
    let out = if out.is_empty() { b"{}" } else { out };
    match loads(PyBytes::new(py, out).as_any()) {
        Ok(doc) => Ok(as_dict(&doc)),
        Err(e) if e.is_instance_of::<PyValueError>(py) => Ok(None),
        Err(e) => Err(e),
    }
}

// Returns: Key ``key`` of ``doc``, None where there is no ``doc``.
fn field_of<'py>(py: Python<'py>, doc: Option<&Dict<'py>>, key: &str) -> PyResult<Any<'py>> {
    match doc {
        Some(doc) => get(doc, key),
        None => Ok(py.None().into_bound(py)),
    }
}

// Returns: ``first``, or where it is empty what ``other`` gives.
fn or_else(first: Text, other: impl FnOnce() -> PyResult<Text>) -> PyResult<Text> {
    if first.is("") { other() } else { Ok(first) }
}

// Returns: The OpenAI-shaped error body of a Messages error ``out`` (any body: one that is not Anthropic's
//   error shape keeps its message).
#[pyfunction]
pub fn error<'py>(py: Python<'py>, status: i64, out: &[u8]) -> PyResult<Bound<'py, PyBytes>> {
    let err = field_of(py, body(py, out)?.as_ref(), "error")?;
    let (kind, message) = match as_dict(&err) {
        Some(err) => {
            let kind = text(&get(&err, "type")?)?;
            let message = or_else(text(&get(&err, "message")?)?, || Ok(kind.clone()))?;
            let message = or_else(message, || Ok(format!("HTTP {status}").into()))?;
            (kind, message)
        }
        None => {
            let message = if err.is_truthy()? {
                string(&err)?
            } else {
                format!("the provider answered HTTP {status}").into()
            };
            (Text::default(), message)
        }
    };
    let code = Some(&kind).filter(|kind| !kind.is(""));
    let shown = match found(ERROR_TYPES, &kind) {
        Some(known) => known.into(),
        None => code.cloned().unwrap_or("api_error".into()),
    };
    let err =
        dict!(py, {"message" => message, "type" => shown, "param" => py.None(), "code" => code});
    encoded(&dict!(py, {"error" => err}))
}

// Returns: ``doc`` as JSON.
fn encoded<'py>(doc: &Dict<'py>) -> PyResult<Bound<'py, PyBytes>> {
    let text = dumps(doc)?;
    Ok(PyBytes::new(doc.py(), text.to_str()?.as_bytes()))
}

// What a provider says when a prompt is longer than its model's context window, as each documents or
// answers it: (pattern, which group is the prompt's tokens, which the window's; 0 where the message gives
// none). llama.cpp's server; vLLM's and OpenAI's; vLLM's other check; Anthropic's; Gemini's; the Kimi
// Platform's; Qwen's (DashScope).
static TOO_LONG: LazyLock<Vec<(Regex, usize, usize)>> = LazyLock::new(|| {
    [
        (
            r"request \((\d+) tokens\) exceeds the available context size \((\d+) tokens\)",
            1,
            2,
        ),
        (
            r"maximum context length is (\d+) tokens\..*?(?:contains|resulted in|requested) (?:at least )?(\d+)",
            2,
            1,
        ),
        (
            r"input length \((\d+)\) exceeds model's maximum context length \((\d+)\)",
            1,
            2,
        ),
        (r"prompt is too long: (\d+) tokens > (\d+) maximum", 1, 2),
        (
            r"input token count \((\d+)\) exceeds the maximum number of tokens allowed \((\d+)\)",
            1,
            2,
        ),
        (r"exceeded model token limit: (\d+)", 0, 1),
        (r"range of input length should be \[1, (\d+)\]", 0, 1),
    ]
    .into_iter()
    .map(|(pattern, n, m)| (Regex::new(&format!("(?is){pattern}")).unwrap(), n, m))
    .collect()
});
// The error codes that say so without a message to read: OpenAI's, llama.cpp's server's, Z.ai's (1261,
// harness.providers.zai) and a finish reason some providers answer with.
const TOO_LONG_CODES: &[&str] = &[
    "context_length_exceeded",
    "exceed_context_size_error",
    "1261",
    "model_context_window_exceeded",
];

type Counts<'py> = (Any<'py>, Any<'py>);

// Returns: (the prompt's tokens, the model's window) when error body ``out`` says the prompt is longer than
//   the model's context window (either 0 when it does not say), else None.
#[pyfunction]
pub fn too_long<'py>(py: Python<'py>, out: &[u8]) -> PyResult<Option<Counts<'py>>> {
    let doc = body(py, out)?;
    let err = as_dict(&field_of(py, doc.as_ref(), "error")?).unwrap_or_else(|| PyDict::new(py));
    let mut message = get(&err, "message")?;
    if !message.is_truthy()? {
        message = field_of(py, doc.as_ref(), "message")?;
    }
    if message.is_truthy()? {
        let message = str_of(&message)?;
        for (pattern, n, m) in TOO_LONG.iter() {
            if let Some(found) = pattern.captures(&message) {
                let count = |group: usize| {
                    let digits = if group == 0 { "0" } else { &found[group] };
                    py.get_type::<PyInt>().call1((digits,))
                };
                match count(*n).and_then(|n| Ok((n, count(*m)?))) {
                    Ok(counts) => return Ok(Some(counts)),
                    // (Digits newer than Python's own list of them are no number to it.)
                    Err(e) if e.is_instance_of::<PyValueError>(py) => {}
                    Err(e) => return Err(e),
                }
            }
        }
    }
    for key in ["code", "type"] {
        let code = get(&err, key)?;
        if code.is_none() {
            continue;
        }
        let code = string(&code)?;
        if TOO_LONG_CODES.iter().any(|known| code.is(known)) {
            let count = |key: &str| int(&get(&err, key)?, 0);
            return Ok(Some((count("n_prompt_tokens")?, count("n_ctx")?)));
        }
    }
    Ok(None)
}

// Returns: Error body ``out`` of a provider that speaks Chat Completions (any body) as the error Anthropic
//   answers with, for a Messages client: a prompt longer than the model's window as Anthropic says it
//   ("prompt is too long: N tokens > M maximum", which Claude Code reads to compact its conversation),
//   anything else with its own message under the status's type (docs.claude.com/en/api/errors).
#[pyfunction]
pub fn messages_error<'py>(
    py: Python<'py>,
    status: i64,
    out: &[u8],
) -> PyResult<Bound<'py, PyBytes>> {
    let doc = body(py, out)?;
    let err = field_of(py, doc.as_ref(), "error")?;
    let message = match as_dict(&err) {
        Some(err) => text(&get(&err, "message")?)?,
        None => text(&err)?,
    };
    let message = or_else(message, || text(&field_of(py, doc.as_ref(), "message")?))?;
    let mut message = or_else(message, || {
        Ok(format!("the provider answered HTTP {status}").into())
    })?;
    let mut kind = match status {
        401 => "authentication_error",
        403 => "permission_error",
        404 => "not_found_error",
        413 => "request_too_large",
        429 => "rate_limit_error",
        529 => "overloaded_error",
        500.. => "api_error",
        _ => "invalid_request_error",
    };
    if let Some((n, m)) = too_long(py, out)? {
        kind = "invalid_request_error";
        message = if n.is_truthy()? && m.is_truthy()? {
            format!("prompt is too long: {n} tokens > {m} maximum").into()
        } else {
            joined(&[&"prompt is too long: ", &message])
        };
    }
    let err = dict!(py, {"type" => kind, "message" => message});
    encoded(&dict!(py, {"type" => "error", "error" => err}))
}

// Returns: Error body ``out`` (OpenAI's shape, or Anthropic's: error()) for a Responses client: as it was,
//   with code context_length_exceeded when it says the prompt is longer than the model's window (the code
//   Codex reads as its window being full).
#[pyfunction]
pub fn responses_error<'py>(
    py: Python<'py>,
    status: i64,
    out: &[u8],
) -> PyResult<Bound<'py, PyBytes>> {
    let long = too_long(py, out)?.is_some();
    let mut doc = body(py, out)?;
    if is(&field_of(py, doc.as_ref(), "type")?, "error") {
        doc = body(py, error(py, status, out)?.as_bytes())?;
    }
    let said = field_of(py, doc.as_ref(), "error")?;
    let err = match as_dict(&said) {
        Some(err) => err,
        None => {
            let message = or_else(text(&said)?, || {
                Ok(format!("the provider answered HTTP {status}").into())
            })?;
            dict!(py, {"message" => message})
        }
    };
    let code = if long {
        PyString::new(py, "context_length_exceeded").into_any()
    } else {
        get(&err, "code")?
    };
    let err = dict!(py, {
        "message" => text(&get(&err, "message")?)?,
        "type" => or(&get(&err, "type")?, "invalid_request_error")?,
        "param" => get(&err, "param")?, "code" => code,
    });
    encoded(&dict!(py, {"error" => err}))
}

// ---- a stream

// Returns: ``doc`` as one server-sent event.
fn event<'py>(json: &Bound<'py, PyBytes>) -> Vec<u8> {
    [b"data: ", json.as_bytes(), b"\n\n"].concat()
}

// Returns: The lines of a server-sent event: only a line feed, a carriage return or both end one. The
//   other characters Unicode ends a line at (U+2028, U+0085) may stand in an answer's text.
fn lines(text: &str) -> impl Iterator<Item = &str> {
    // (Of "\r\n" the "\n" ends an empty line of its own, which holds no data.)
    text.split(['\n', '\r'])
}

// A Messages stream read one server-sent event at a time and given as Chat Completions chunks: its text,
// its thinking (as ``reasoning_content``, which OpenAI-compatible clients read), each tool call (its id and
// name, then its arguments as they stream), the finish reason, the usage (in a last chunk of its own when the
// client asked for it with stream_options.include_usage), then ``[DONE]``; an error event as the error chunk
// Chat Completions clients raise on.
#[pyclass]
pub struct Stream {
    include_usage: bool,
    id: Text,
    model: Text,
    created: u64,
    usage: Py<PyDict>,
    // Content block index -> tool call index.
    tools: Py<PyDict>,
}

#[pymethods]
impl Stream {
    #[new]
    #[pyo3(signature = (include_usage = false))]
    fn new(py: Python<'_>, include_usage: bool) -> Self {
        Stream {
            include_usage,
            id: answer_id(&Text::default()),
            model: Text::default(),
            created: now() as u64,
            usage: PyDict::new(py).unbind(),
            tools: PyDict::new(py).unbind(),
        }
    }

    // Returns: The Chat Completions chunks for one raw Messages event (b"" for none).
    fn event<'py>(&mut self, py: Python<'py>, raw: &[u8]) -> PyResult<Bound<'py, PyBytes>> {
        Ok(PyBytes::new(py, &self.chunks(py, raw)?))
    }
}

impl Stream {
    fn chunk<'py>(
        &self,
        py: Python<'py>,
        choices: Vec<Dict<'py>>,
        usage: Option<Dict<'py>>,
    ) -> PyResult<Vec<u8>> {
        let doc = dict!(py, {
            "id" => &self.id, "object" => "chat.completion.chunk", "created" => self.created,
            "model" => &self.model, "choices" => choices,
        });
        if let Some(usage) = usage {
            doc.set_item("usage", usage)?;
        }
        Ok(event(&encoded(&doc)?))
    }

    fn delta<'py>(&self, delta: Dict<'py>, finish: Option<&str>) -> PyResult<Vec<u8>> {
        let py = delta.py();
        let choice = dict!(py, {"index" => 0, "delta" => delta, "finish_reason" => finish});
        self.chunk(py, vec![choice], None)
    }

    fn chunks(&mut self, py: Python<'_>, raw: &[u8]) -> PyResult<Vec<u8>> {
        let raw = String::from_utf8_lossy(raw);
        let data: Vec<&str> = lines(&raw)
            .filter_map(|line| line.strip_prefix("data:"))
            .map(|line| line.strip_prefix(' ').unwrap_or(line))
            .collect();
        let data = data.join("\n");
        if data.is_empty() {
            return Ok(Vec::new());
        }
        let ev = match loads(PyString::new(py, &data).as_any()) {
            Ok(ev) => as_dict(&ev),
            Err(e) if e.is_instance_of::<PyValueError>(py) => None,
            Err(e) => return Err(e),
        };
        let Some(ev) = ev else {
            return Ok(Vec::new());
        };
        let kind = get(&ev, "type")?;
        // Returns: Key ``key`` of the event when it is an object, else an empty one.
        let part = |key: &str| -> PyResult<_> {
            Ok(as_dict(&get(&ev, key)?).unwrap_or_else(|| PyDict::new(py)))
        };
        if is(&kind, "error") || get(&ev, "error")?.is_instance_of::<PyDict>() {
            return Ok(event(&error(py, 500, encoded(&ev)?.as_bytes())?));
        }
        if is(&kind, "message_start") {
            let msg = part("message")?;
            self.id = answer_id(&text(&get(&msg, "id")?)?);
            self.model = text(&get(&msg, "model")?)?;
            let usage = get(&msg, "usage")?;
            self.usage = if usage.is_truthy()? {
                let made = py.get_type::<PyDict>().call1((usage,))?;
                made.cast_into::<PyDict>()?.unbind()
            } else {
                PyDict::new(py).unbind()
            };
            return self.delta(dict!(py, {"role" => "assistant", "content" => ""}), None);
        }
        if is(&kind, "content_block_start") {
            let block = part("content_block")?;
            let what = get(&block, "type")?;
            if is(&what, "tool_use") {
                let tools = self.tools.bind(py);
                let n = tools.len();
                tools.set_item(int(&get(&ev, "index")?, 0)?, n)?;
                let id = text(&get(&block, "id")?)?;
                let f = dict!(py, {"name" => text(&get(&block, "name")?)?, "arguments" => ""});
                let call =
                    dict!(py, {"index" => n, "id" => id, "type" => "function", "function" => f});
                return self.delta(dict!(py, {"tool_calls" => [call]}), None);
            }
            let said = get(&block, "text")?;
            if is(&what, "text") && said.is_truthy()? {
                return self.delta(dict!(py, {"content" => said.str()?}), None);
            }
        } else if is(&kind, "content_block_delta") {
            let d = part("delta")?;
            let what = get(&d, "type")?;
            for (one, from, to) in [
                ("text_delta", "text", "content"),
                ("thinking_delta", "thinking", "reasoning_content"),
            ] {
                let more = get(&d, from)?;
                if is(&what, one) && more.is_truthy()? {
                    return self.delta(dict!(py, {to => more.str()?}), None);
                }
            }
            if is(&what, "input_json_delta") {
                let n = self.tools.bind(py).get_item(int(&get(&ev, "index")?, 0)?)?;
                let more = get(&d, "partial_json")?;
                if let Some(n) = n
                    && more.is_truthy()?
                {
                    let f = dict!(py, {"arguments" => more.str()?});
                    let call = dict!(py, {"index" => n, "function" => f});
                    return self.delta(dict!(py, {"tool_calls" => [call]}), None);
                }
            }
        } else if is(&kind, "message_delta") {
            let d = part("delta")?;
            for (k, v) in part("usage")? {
                if !v.is_none() {
                    self.usage.bind(py).set_item(k, v)?;
                }
            }
            let why = get(&d, "stop_reason")?;
            if why.is_truthy()? {
                return self.delta(PyDict::new(py), Some(finish(&string(&why)?)));
            }
        } else if is(&kind, "message_stop") {
            let mut tail = if self.include_usage {
                let usage = usage(self.usage.bind(py).as_any())?;
                self.chunk(py, Vec::new(), Some(usage))?
            } else {
                Vec::new()
            };
            tail.extend(b"data: [DONE]\n\n");
            return Ok(tail);
        }
        Ok(Vec::new())
    }
}

// What harness/providers/chat_messages.py calls.
#[pymodule(name = "chat_messages")]
pub mod part {
    #[pymodule_export]
    use super::{
        Stream, TranslationError, answer, error, messages_error, request, responses_error,
        too_long, usage,
    };
}
