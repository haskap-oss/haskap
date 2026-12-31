// harness/platform/shared/native/src/runtime/proxy.rs
// Purpose: What Haskap's model proxy reads and changes in a request before it is sent: which hosted tools it asks
//   for, the model it names, its messages, tools, output limit, thinking and stream fields as its provider
//   takes them; and which requests of Codex Security's Cloud and ChatGPT's Apps server may pass.
//   harness/runtime/proxy.py says why each is so. A request nothing is changed in is sent as the bytes it came as.
// Used by: harness/runtime/proxy.py, through harness/platform/shared/native/src/lib.rs.

use std::borrow::Cow;
use std::collections::HashSet;
use std::sync::LazyLock;

use memchr::memmem;
use pyo3::exceptions::{PyRecursionError, PyTypeError, PyValueError};
use pyo3::prelude::*;
use pyo3::types::{PyBool, PyBytes, PyDict, PyInt, PyList, PyString};
use regex::Regex;

use crate::data::{Any, Dict, as_dict, below, dict, is, text};
use crate::providers::wire::{self, Protocol};
use crate::py::{Text, dumps, get, loads};

type Body<'py> = Bound<'py, PyBytes>;

// Returns: What the JSON ``body`` holds, or None when it is no JSON.
fn read<'py>(body: &Body<'py>) -> PyResult<Option<Any<'py>>> {
    let py = body.py();
    match loads(body) {
        Ok(doc) => Ok(Some(doc)),
        Err(e)
            if e.is_instance_of::<PyValueError>(py)
                || e.is_instance_of::<PyTypeError>(py)
                || e.is_instance_of::<PyRecursionError>(py) =>
        {
            Ok(None)
        }
        Err(e) => Err(e),
    }
}

// Returns: The JSON object ``body`` is, or None when it is none.
fn object<'py>(body: &Body<'py>) -> PyResult<Option<Dict<'py>>> {
    Ok(read(body)?.as_ref().and_then(as_dict))
}

fn written<'py>(doc: &Any<'py>) -> PyResult<Body<'py>> {
    Ok(PyBytes::new(doc.py(), dumps(doc)?.to_str()?.as_bytes()))
}

// Returns: Whether ``body`` has one of ``names`` in it as a JSON text. (Most requests have none, and are then
//   not read at all.)
fn has_word<T: AsRef<str>>(body: &Body<'_>, names: &[T]) -> bool {
    names.iter().any(|name| {
        let quoted = format!("\"{}\"", name.as_ref());
        memmem::find(body.as_bytes(), quoted.as_bytes()).is_some()
    })
}

// Returns: ``value`` when it is a whole number (True and False are none).
fn whole<'a, 'py>(value: &'a Any<'py>) -> Option<&'a Bound<'py, PyInt>> {
    (!value.is_instance_of::<PyBool>())
        .then(|| value.cast::<PyInt>().ok())
        .flatten()
}

// ---- Codex Security's Cloud and ChatGPT's Apps server

const APPS_CONNECTOR: &str = "connector_openai_defense_factory";
const APPS_TOOLS: &[&str] = &[
    "defense_factory_bootstrap",
    "defense_factory_github_search",
    "defense_factory_github_repositories",
    "defense_factory_github_get",
    "defense_factory_workflow_repositories",
    "defense_factory_findings_list",
    "defense_factory_findings_get",
    "defense_factory_findings_evidence_read",
    "defense_factory_workflow_get",
    "defense_factory_workflow_output",
    "defense_factory_workflow_artifact_read",
    "defense_factory_scan_history",
    "defense_factory_workflow_list",
    "defense_factory_monitoring_scan_get",
];
const APPS_METHODS: &[&str] = &[
    "initialize",
    "notifications/initialized",
    "notifications/cancelled",
    "ping",
    "tools/list",
    "tools/call",
];

// The requests the pinned Codex Security CLI makes of its Cloud.
static AARDVARK_PATHS: LazyLock<Vec<(&str, Regex)>> = LazyLock::new(|| {
    [
        ("POST", "/cli/findings"),
        ("GET", "/external/repositories"),
        (
            "GET",
            "/external(?:/v2)?/repository_connectors/SEG/repositories/SEG/source_reports(?:/SEG)?",
        ),
        ("POST", "/external(?:/v2)?/finding_imports"),
        ("GET", "/finding-imports/context"),
        ("POST", "/finding-imports/files"),
        ("GET", "/finding-imports/file-requests/SEG"),
        ("POST", "/finding-imports/jobs"),
        ("GET", "/finding-imports/jobs/SEG"),
    ]
    .into_iter()
    .map(|(method, path)| {
        let path = path.replace("SEG", "[^/?#]+");
        (
            method,
            Regex::new(&format!("^(?:{path})$")).expect("a pattern of this file"),
        )
    })
    .collect()
});

fn one_of(value: &Any<'_>, names: &[&str]) -> bool {
    names.iter().any(|name| is(value, name))
}

#[pyfunction]
fn apps_refusal(doc: &Any<'_>) -> PyResult<Text> {
    let doc = as_dict(doc);
    let Some(doc) = doc.filter(|doc| get(doc, "jsonrpc").is_ok_and(|v| is(&v, "2.0"))) else {
        return Ok("not one JSON-RPC message".into());
    };
    let quoted = |before: &str, value: &Any<'_>, after: &str| {
        let mut out = Text::from(before);
        out.push(value.repr()?.extract::<Text>()?);
        out.push(after);
        PyResult::Ok(out)
    };
    let method = get(&doc, "method")?;
    if !one_of(&method, APPS_METHODS) {
        return quoted("", &method, " is not part of an MCP session's reads");
    }
    if is(&method, "tools/call") {
        let name = match as_dict(&get(&doc, "params")?) {
            Some(params) => get(&params, "name")?,
            None => doc.py().None().into_bound(doc.py()),
        };
        if !one_of(&name, APPS_TOOLS) {
            return quoted(
                "the tool ",
                &name,
                " is not one of the Codex Security Cloud reads its $cloud-findings skill makes",
            );
        }
    }
    Ok(Text::default())
}

#[pyfunction]
fn apps_filtered<'py>(doc: &Any<'py>) -> PyResult<Any<'py>> {
    let result = match as_dict(doc) {
        Some(doc) => as_dict(&get(&doc, "result")?),
        None => None,
    };
    let Some(result) = result else {
        return Ok(doc.clone());
    };
    let tools = get(&result, "tools")?;
    let Ok(tools) = tools.cast::<PyList>() else {
        return Ok(doc.clone());
    };
    let kept = PyList::empty(doc.py());
    for tool in tools {
        let Some(row) = as_dict(&tool) else {
            continue;
        };
        let connector = match as_dict(&get(&row, "_meta")?) {
            Some(meta) => meta.get_item("connector_id")?,
            None => None,
        };
        if one_of(&get(&row, "name")?, APPS_TOOLS)
            && connector.is_none_or(|c| is(&c, APPS_CONNECTOR))
        {
            kept.append(tool)?;
        }
    }
    let result = result.copy()?;
    result.set_item("tools", kept)?;
    let doc = doc.cast::<PyDict>()?.copy()?;
    doc.set_item("result", result)?;
    Ok(doc.into_any())
}

#[pyfunction]
fn apps_listing<'py>(out: &Body<'py>, kind: &str) -> PyResult<Body<'py>> {
    let py = out.py();
    let unread = || {
        let error = dict!(py, {
            "code" => -32603, "message" => "Haskap could not read the connectors' tool list",
        });
        let answer = dict!(py, {"jsonrpc" => "2.0", "id" => py.None(), "error" => error});
        written(&answer)
    };
    // Returns: ``json`` filtered, None when it is no JSON.
    let filtered = |json: &Any<'py>| match loads(json) {
        Ok(doc) => Ok(Some(dumps(&apps_filtered(&doc)?)?)),
        Err(e) if e.is_instance_of::<PyValueError>(py) => Ok(None),
        Err(e) => Err(e),
    };
    if !kind.contains("text/event-stream") {
        return match filtered(out)? {
            Some(json) => Ok(PyBytes::new(py, json.to_str()?.as_bytes())),
            None => unread(),
        };
    }
    let sent = String::from_utf8_lossy(out.as_bytes()).replace("\r\n", "\n");
    let mut events = Vec::new();
    for event in sent.split("\n\n") {
        let (data, others): (Vec<&str>, Vec<&str>) = event
            .split('\n')
            .partition(|line| line.starts_with("data:"));
        let data: Vec<&str> = data
            .iter()
            .map(|line| line["data:".len()..].trim_start_matches(' '))
            .collect();
        let data = data.join("\n");
        if data.is_empty() {
            events.push(event.to_owned());
            continue;
        }
        let Some(json) = filtered(PyString::new(py, &data).as_any())? else {
            return unread();
        };
        let mut lines: Vec<String> = others.into_iter().map(str::to_owned).collect();
        lines.push(format!("data: {}", json.to_str()?));
        events.push(lines.join("\n"));
    }
    Ok(PyBytes::new(py, events.join("\n\n").as_bytes()))
}

// Returns: ``text`` with each %XX in it as the byte it stands for.
pub fn unquoted(text: &str) -> Vec<u8> {
    let raw = text.as_bytes();
    let digit = |at: usize| raw.get(at).and_then(|b| char::from(*b).to_digit(16));
    let mut out = Vec::with_capacity(raw.len());
    let mut at = 0;
    while at < raw.len() {
        if raw[at] == b'%'
            && let (Some(high), Some(low)) = (digit(at + 1), digit(at + 2))
        {
            out.push((high * 16 + low) as u8);
            at += 3;
        } else {
            out.push(raw[at]);
            at += 1;
        }
    }
    out
}

#[pyfunction]
fn aardvark_allowed(method: &str, sub: &str) -> bool {
    let plain = sub.split('/').skip(1).all(|segment| {
        let segment = unquoted(segment);
        segment != b"." && segment != b".." && !segment.iter().any(|b| matches!(b, b'/' | b'\\'))
    });
    plain
        && AARDVARK_PATHS
            .iter()
            .any(|(m, path)| *m == method && path.is_match(sub))
}

// ---- what a request asks for

// What a request's tools are given in. (Only these are read to their depth: a conversation is long, and holds none.)
const GIVES_TOOLS: [&[u8]; 3] = [b"tools", b"plugins", b"mcp_servers"];

// Returns: The text of the JSON string ``inside`` its quotes, as bytes.
fn unescaped(inside: &[u8]) -> Cow<'_, [u8]> {
    if !inside.contains(&b'\\') {
        return inside.into();
    }
    let quoted = [b"\"", inside, b"\""].concat();
    // (One with half an emoji in it is no tool's key: compared as it is written.)
    serde_json::from_slice::<String>(&quoted).map_or(inside.into(), |text| text.into_bytes().into())
}

// Returns: Whether the JSON object ``body``, which Python has read, names each key once: at its top, and at every
//   depth of what its tools are given in. Of a key named twice Python takes the last, and what a provider takes is
//   not known: what was checked would not be what it reads.
fn names_keys_once(body: &[u8]) -> bool {
    // The keys met in each object that is open, None for a list or an object that is not looked at.
    let mut open: Vec<Option<HashSet<Cow<'_, [u8]>>>> = Vec::new();
    let (mut at, mut in_tools) = (0, false);
    while let Some(&byte) = body.get(at) {
        at += 1;
        match byte {
            // (UTF-16 or 32, which Python reads as well and no provider's API is given.)
            0 => return false,
            b'{' => open.push((open.is_empty() || in_tools).then(HashSet::new)),
            b'[' => open.push(None),
            b'}' | b']' => {
                open.pop();
            }
            b'"' => {
                let from = at;
                while body.get(at).is_some_and(|b| *b != b'"') {
                    at += if body[at] == b'\\' { 2 } else { 1 };
                }
                let Some(text) = body.get(from..at) else {
                    return false;
                };
                at += 1;
                let mut next = body[at.min(body.len())..].iter();
                let is_key = next.find(|b| !b.is_ascii_whitespace()) == Some(&b':');
                let top = open.len() == 1;
                if is_key && let Some(Some(keys)) = open.last_mut() {
                    let key = unescaped(text);
                    if top {
                        in_tools = GIVES_TOOLS.contains(&key.as_ref());
                    }
                    if !keys.insert(key) {
                        return false;
                    }
                }
            }
            _ => {}
        }
    }
    true
}

// Returns: The hosted tools ``body`` asks for, or None when it cannot be read, or could be read otherwise than here:
//   what it asks for is then not known.
#[pyfunction]
fn hosted_tools_in(protocol: &str, body: &Body<'_>) -> PyResult<Option<Vec<&'static str>>> {
    let mut found = Vec::new();
    let Some(doc) = read(body)? else {
        return Ok(None);
    };
    let Some(doc) = as_dict(&doc) else {
        return Ok(Some(found));
    };
    if !names_keys_once(body.as_bytes()) {
        return Ok(None);
    }
    let mut add = |name| {
        if !found.contains(&name) {
            found.push(name);
        }
    };
    // (By its exact name: a Gemini request is none of these.)
    let is = |known: Protocol| protocol == known.name();
    if let Ok(tools) = get(&doc, "tools")?.cast::<PyList>() {
        for tool in tools {
            let Some(tool) = as_dict(&tool) else {
                continue;
            };
            let kind = text(&get(&tool, "type")?)?;
            let known = if is(Protocol::Anthropic) {
                ["web_search", "web_fetch", "code_execution"]
                    .into_iter()
                    .find(|name| kind.starts_with(name))
            } else if !is(Protocol::Responses) {
                None
            } else if kind.starts_with("web_search") {
                Some("web_search")
            } else if kind.is("code_interpreter") {
                Some("code_execution")
            } else {
                ["file_search", "image_generation", "mcp"]
                    .into_iter()
                    .find(|name| kind.is(name))
            };
            if let Some(known) = known {
                add(known);
            }
        }
    }
    if is(Protocol::Anthropic) && get(&doc, "mcp_servers")?.is_truthy()? {
        add("mcp");
    }
    if is(Protocol::Chat) && doc.contains("web_search_options")? {
        add("web_search");
    }
    Ok(Some(found))
}

#[pyfunction]
fn model_named(body: &Body<'_>, serves: &str) -> PyResult<Text> {
    let Some(doc) = object(body)? else {
        return Ok(Text::default());
    };
    let model = get(&doc, "model")?;
    if !model.is_instance_of::<PyString>() || !model.is_truthy()? {
        return Ok(Text::default());
    }
    let model: Text = model.extract()?;
    if serves.is_empty() || model.starts_with(&format!("{serves}/")) {
        return Ok(model);
    }
    let mut whole = Text::from(format!("{serves}/"));
    whole.push(&model);
    Ok(whole)
}

// Returns: The model a request names, as text ("" for none), or None when it is no JSON object.
#[pyfunction]
fn model_of(body: &Body<'_>) -> PyResult<Option<Text>> {
    match object(body)? {
        Some(doc) => Ok(Some(text(&get(&doc, "model")?)?)),
        None => Ok(None),
    }
}

#[pyfunction]
fn extract_usage<'py>(body: &Any<'py>) -> PyResult<Any<'py>> {
    let py = body.py();
    match loads(body) {
        Ok(doc) => wire::total_tokens(&doc),
        Err(e) if e.is_instance_of::<PyValueError>(py) || e.is_instance_of::<PyTypeError>(py) => {
            Ok(PyInt::new(py, 0).into_any())
        }
        Err(e) => Err(e),
    }
}

// ---- what is changed in a request

// Returns: An output as a list of parts: text as one input_text part, a list as it is, anything else as none.
fn parts<'py>(value: &Any<'py>) -> PyResult<Vec<Any<'py>>> {
    if value.is_instance_of::<PyString>() && value.is_truthy()? {
        let part = dict!(value.py(), {"type" => "input_text", "text" => value});
        return Ok(vec![part.into_any()]);
    }
    Ok(value
        .cast::<PyList>()
        .map(|l| l.iter().collect())
        .unwrap_or_default())
}

#[pyfunction]
fn one_output_per_call(doc: &Any<'_>) -> PyResult<bool> {
    let Some(doc) = as_dict(doc) else {
        return Ok(false);
    };
    let input = get(&doc, "input")?;
    let Ok(input) = input.cast::<PyList>() else {
        return Ok(false);
    };
    let mut merged: Vec<Any<'_>> = Vec::with_capacity(input.len());
    let mut changed = false;
    let output = |item: Option<&Any<'_>>| -> PyResult<_> {
        let item = item.and_then(as_dict);
        Ok(match item {
            Some(item) if is(&get(&item, "type")?, "function_call_output") => {
                Some((get(&item, "call_id")?.unbind(), item.unbind()))
            }
            _ => None,
        })
    };
    for item in input {
        if let Some((call, this)) = output(Some(&item))?
            && let Some((before, last)) = output(merged.last())?
            && before.bind(item.py()).eq(&call)?
        {
            let last = last.bind(item.py());
            let mut all = parts(&get(last, "output")?)?;
            all.extend(parts(&get(this.bind(item.py()), "output")?)?);
            last.set_item("output", all)?;
            changed = true;
        } else {
            merged.push(item);
        }
    }
    if changed {
        doc.set_item("input", merged)?;
    }
    Ok(changed)
}

#[pyfunction]
fn documented_tool_outputs<'py>(body: &Body<'py>) -> PyResult<Body<'py>> {
    match read(body)? {
        Some(doc) if one_output_per_call(&doc)? => written(&doc),
        _ => Ok(body.clone()),
    }
}

// Returns: ``body`` with its model read as the one ``names`` has for it.
#[pyfunction]
fn named_model<'py>(body: &Body<'py>, names: &Dict<'py>) -> PyResult<Body<'py>> {
    if let Some(doc) = object(body)?
        && let Some(model) = names.get_item(get(&doc, "model")?)?
    {
        doc.set_item("model", model)?;
        return written(&doc);
    }
    Ok(body.clone())
}

// Returns: A tool's JSON Schema without the keywords ``names``, at every depth. Errors: ``below``'s.
fn plain_schema<'py>(schema: &Any<'py>, names: &[String], depth: usize) -> PyResult<Any<'py>> {
    let py = schema.py();
    let depth = below(depth)?;
    if let Ok(list) = schema.cast::<PyList>() {
        let out: Vec<_> = list
            .iter()
            .map(|one| plain_schema(&one, names, depth))
            .collect::<PyResult<_>>()?;
        return Ok(PyList::new(py, out)?.into_any());
    }
    let Some(schema) = as_dict(schema) else {
        return Ok(schema.clone());
    };
    let out = PyDict::new(py);
    for (key, value) in schema {
        if names.iter().any(|name| is(&key, name)) {
            continue;
        }
        // (What stands under these is named by the schema's writer: a property may be called as a keyword is.)
        let own_names = ["properties", "patternProperties", "$defs", "definitions"];
        let value = match as_dict(&value).filter(|_| one_of(&key, &own_names)) {
            Some(held) => {
                let made = PyDict::new(py);
                for (name, under) in held {
                    made.set_item(name, plain_schema(&under, names, depth)?)?;
                }
                made.into_any()
            }
            None => plain_schema(&value, names, depth)?,
        };
        out.set_item(key, value)?;
    }
    Ok(out.into_any())
}

#[pyfunction]
fn without_schema_keywords<'py>(body: &Body<'py>, names: Vec<String>) -> PyResult<Body<'py>> {
    if !has_word(body, &names) {
        return Ok(body.clone());
    }
    let Some(doc) = object(body)? else {
        return Ok(body.clone());
    };
    let tools = get(&doc, "tools")?;
    let Ok(tools) = tools.cast::<PyList>() else {
        return Ok(body.clone());
    };
    for tool in tools {
        let Some(function) = as_dict(&tool)
            .map(|tool| get(&tool, "function"))
            .transpose()?
            .as_ref()
            .and_then(as_dict)
        else {
            continue;
        };
        let schema = get(&function, "parameters")?;
        if schema.is_instance_of::<PyDict>() {
            let plain = match plain_schema(&schema, &names, 0) {
                // (Too deep to follow: sent as it is, for the provider to judge.)
                Err(e) if e.is_instance_of::<PyRecursionError>(body.py()) => {
                    return Ok(body.clone());
                }
                plain => plain?,
            };
            function.set_item("parameters", plain)?;
        }
    }
    written(&doc)
}

// Returns: ``parts`` with a blank line between them. Errors: Python's own, for what is no text.
fn joined<'py>(py: Python<'py>, parts: Vec<Any<'py>>) -> PyResult<Any<'py>> {
    PyString::new(py, "\n\n").call_method1("join", (parts,))
}

// Returns: The text of a message's content.
fn said<'py>(content: &Any<'py>) -> PyResult<Any<'py>> {
    let py = content.py();
    if content.is_instance_of::<PyString>() {
        return Ok(content.clone());
    }
    let Ok(list) = content.cast::<PyList>() else {
        return Ok(PyString::new(py, "").into_any());
    };
    let mut texts = Vec::new();
    for part in list {
        if let Some(part) = as_dict(&part)
            && is(&get(&part, "type")?, "text")
        {
            let text = part.get_item("text")?;
            texts.push(text.unwrap_or_else(|| PyString::new(py, "").into_any()));
        }
    }
    joined(py, texts)
}

#[pyfunction]
fn one_system_message<'py>(body: &Body<'py>) -> PyResult<Body<'py>> {
    let py = body.py();
    if !has_word(body, &["system", "developer"]) {
        return Ok(body.clone());
    }
    let Some(doc) = object(body)? else {
        return Ok(body.clone());
    };
    let messages = get(&doc, "messages")?;
    let Ok(messages) = messages.cast::<PyList>() else {
        return Ok(body.clone());
    };
    // Each message, with whether it is a system or a developer one.
    let messages: Vec<(Any<'_>, Option<Dict<'_>>)> = messages
        .iter()
        .map(|message| {
            let system = match as_dict(&message) {
                Some(m) if one_of(&get(&m, "role")?, &["system", "developer"]) => Some(m),
                _ => None,
            };
            Ok((message, system))
        })
        .collect::<PyResult<_>>()?;
    let lead = messages.iter().take_while(|(_, s)| s.is_some()).count();
    let first = match messages.first() {
        Some((_, Some(first))) => is(&get(first, "role")?, "system"),
        _ => true,
    };
    if lead <= 1 && first && messages[lead..].iter().all(|(_, s)| s.is_none()) {
        return Ok(body.clone());
    }
    let out = PyList::empty(py);
    if lead > 0 {
        let mut texts = Vec::new();
        for message in messages[..lead].iter().filter_map(|(_, s)| s.as_ref()) {
            let text = said(&get(message, "content")?)?;
            if text.is_truthy()? {
                texts.push(text);
            }
        }
        out.append(dict!(py, {"role" => "system", "content" => joined(py, texts)?}))?;
    }
    for (message, system) in &messages[lead..] {
        match system {
            Some(system) => {
                let as_user = system.copy()?;
                as_user.set_item("role", "user")?;
                out.append(as_user)?;
            }
            None => out.append(message)?,
        }
    }
    doc.set_item("messages", out)?;
    written(&doc)
}

#[pyfunction]
fn own_limit_field<'py>(body: &Body<'py>) -> PyResult<Body<'py>> {
    if !has_word(body, &["max_tokens"]) {
        return Ok(body.clone());
    }
    let Some(doc) = object(body)? else {
        return Ok(body.clone());
    };
    let Some(limit) = doc.get_item("max_tokens")? else {
        return Ok(body.clone());
    };
    if limit.is_none() || !get(&doc, "max_completion_tokens")?.is_none() {
        doc.del_item("max_tokens")?;
    } else if whole(&limit).is_some() {
        let chat = PyString::new(body.py(), "openai_chat").into_any();
        wire::set_output_limit(&chat, &doc, &limit)?;
    } else {
        return Ok(body.clone());
    }
    written(&doc)
}

// A request's own reasoning controls: one that sets any is sent as it came.
const REASONING_FIELDS: &[&str] = &[
    "thinking_budget_tokens",
    "reasoning_budget_tokens",
    "thinking_token_budget",
    "reasoning_effort",
    "chat_template_kwargs",
    "reasoning",
    "thinking",
];

#[pyfunction]
fn thinking_capped<'py>(body: &Body<'py>, field: &str, window: i64) -> PyResult<Body<'py>> {
    let py = body.py();
    if field.is_empty() {
        return Ok(body.clone());
    }
    let Some(doc) = object(body)? else {
        return Ok(body.clone());
    };
    for own in REASONING_FIELDS {
        if doc.contains(own)? {
            return Ok(body.clone());
        }
    }
    let mut limit = get(&doc, "max_tokens")?;
    if !limit.is_truthy()? {
        limit = get(&doc, "max_completion_tokens")?;
    }
    if limit.is_none() && window >= 8 {
        limit = PyInt::new(py, window / 4).into_any();
    }
    match whole(&limit) {
        Some(limit) if limit.ge(2)? => {
            doc.set_item(field, limit.floor_div(2)?)?;
            written(&doc)
        }
        _ => Ok(body.clone()),
    }
}

// Returns: ``body`` with ``fields`` set in it, and with ``off`` its model's thinking switched off.
#[pyfunction]
fn with_settings<'py>(body: &Body<'py>, fields: &Dict<'py>, off: bool) -> PyResult<Body<'py>> {
    let Some(doc) = object(body)? else {
        return Ok(body.clone());
    };
    doc.update(fields.as_mapping())?;
    if off {
        let switches =
            as_dict(&get(&doc, "chat_template_kwargs")?).unwrap_or_else(|| PyDict::new(body.py()));
        switches.set_item("enable_thinking", false)?;
        doc.set_item("chat_template_kwargs", switches)?;
    }
    written(&doc)
}

// The sampling and thinking fields read back from a forwarded Local request to record what it was sent with.
const SAMPLING_KEYS: &[&str] = &[
    "temperature",
    "top_p",
    "top_k",
    "min_p",
    "max_tokens",
    "thinking_budget_tokens",
    "thinking_token_budget",
];

#[pyfunction]
fn sampling_record<'py>(body: &Body<'py>, set_by_panel: Vec<String>) -> PyResult<Dict<'py>> {
    let py = body.py();
    let out = PyDict::new(py);
    let Some(doc) = object(body)? else {
        return Ok(out);
    };
    let sent = PyDict::new(py);
    for key in SAMPLING_KEYS {
        if let Some(value) = doc.get_item(key)? {
            sent.set_item(key, value)?;
        }
    }
    if let Some(switches) = as_dict(&get(&doc, "chat_template_kwargs")?)
        && let Some(thinking) = switches.get_item("enable_thinking")?
    {
        sent.set_item("enable_thinking", thinking)?;
    }
    if sent.is_empty() && set_by_panel.is_empty() {
        return Ok(out);
    }
    out.set_item("effective", sent)?;
    if !set_by_panel.is_empty() {
        out.set_item("set_by_panel", set_by_panel)?;
    }
    Ok(out)
}

#[pyfunction]
fn without_fields<'py>(body: &Body<'py>, names: Vec<String>) -> PyResult<Body<'py>> {
    if !has_word(body, &names) {
        return Ok(body.clone());
    }
    let Some(doc) = object(body)? else {
        return Ok(body.clone());
    };
    let mut changed = false;
    for name in &names {
        if doc.contains(name)? {
            doc.del_item(name)?;
            changed = true;
        }
    }
    if changed {
        written(&doc)
    } else {
        Ok(body.clone())
    }
}

#[pyfunction]
fn stream_request<'py>(
    protocol: &Any<'py>,
    body: &Body<'py>,
    ask_usage: bool,
    tool_stream: bool,
) -> PyResult<(bool, Body<'py>)> {
    if !has_word(body, &["stream"]) {
        return Ok((false, body.clone()));
    }
    let Some(doc) = object(body)? else {
        return Ok((false, body.clone()));
    };
    if !wire::asks_for_stream(protocol, &doc)? {
        return Ok((false, body.clone()));
    }
    let mut changed = false;
    if ask_usage {
        changed = wire::ask_for_stream_usage(protocol, &doc)?;
    } else if let Some(options) = doc.get_item("stream_options")? {
        // A provider that reports the usage unasked documents no such option (Z.ai): the client library's own is
        // not forwarded.
        doc.del_item("stream_options")?;
        changed = !options.is_none();
    }
    if tool_stream && get(&doc, "tools")?.is_truthy()? && !doc.contains("tool_stream")? {
        doc.set_item("tool_stream", true)?;
        changed = true;
    }
    Ok((
        true,
        if changed {
            written(&doc)?
        } else {
            body.clone()
        },
    ))
}

// What harness/runtime/proxy.py calls.
#[pymodule(name = "proxy")]
pub mod part {
    #[pymodule_export]
    use super::{
        aardvark_allowed, apps_filtered, apps_listing, apps_refusal, documented_tool_outputs,
        extract_usage, hosted_tools_in, model_named, model_of, named_model, one_output_per_call,
        one_system_message, own_limit_field, sampling_record, stream_request, thinking_capped,
        with_settings, without_fields, without_schema_keywords,
    };
}

#[cfg(test)]
mod tests {
    use super::{aardvark_allowed, unquoted};

    #[test]
    fn only_the_clis_own_requests_reach_its_cloud() {
        assert!(aardvark_allowed("GET", "/finding-imports/jobs/a%20b"));
        assert!(aardvark_allowed(
            "GET",
            "/external/v2/repository_connectors/a/repositories/b/source_reports"
        ));
        for (method, sub) in [
            ("POST", "/finding-imports/jobs/a"),
            ("GET", "/finding-imports/jobs/.."),
            ("GET", "/finding-imports/jobs/%2e%2E"),
            ("GET", "/finding-imports/jobs/a%2fb"),
            ("GET", "/finding-imports/jobs/a%5cb"),
            ("GET", "/finding-imports/jobs/a/b"),
            ("GET", "/finding-imports/jobs"),
            ("GET", "x/external/repositories"),
        ] {
            assert!(!aardvark_allowed(method, sub), "{method} {sub}");
        }
    }

    #[test]
    fn a_percent_sign_that_stands_for_nothing_stays() {
        assert_eq!(unquoted("a%2Fb%zz%4"), b"a/b%zz%4");
    }
}
