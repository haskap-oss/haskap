// harness/platform/shared/native/src/entries/rehost.rs
// Purpose: Reads a model client's request in any of its four protocols (Chat Completions, Anthropic Messages, the
//   Responses API, Google's Gemini API) into one neutral form, and writes an answer back in the client's own, whole
//   or streamed (harness/entries/rehost.py says what each is for). Requests and answers are Python's own data.
// Used by: harness/entries/rehost.py, through harness/platform/shared/native/src/lib.rs.

use std::collections::{HashMap, HashSet};
use std::sync::LazyLock;
use std::time::{SystemTime, UNIX_EPOCH};

use pyo3::exceptions::PyValueError;
use pyo3::prelude::*;
use pyo3::sync::PyOnceLock;
use pyo3::types::{PyBytes, PyDict, PyInt, PyList, PyString};
use regex::Regex;

use crate::data::{Any, Dict, as_dict, below, dict, int, is, is_bool, items, string, text};
use crate::py::{Text, dumps, get, is_space, loads, or};

// The pictures a user message may carry to the session, and the largest of each.
const MAX_IMAGES: usize = 8;
const IMAGE_BYTES: usize = 8 * 1024 * 1024;
const IMAGE_TYPES: &[&str] = &["image/png", "image/jpeg", "image/webp", "image/gif"];
// Codex's namespace for tools given without one (codex-rs/protocol/src/tool_name.rs).
const DEFAULT_NAMESPACE: &str = "functions";

// (id, name, arguments)
type Call = (Text, Text, Text);
// (media type, its bytes)
type Image<'py> = (Text, Bound<'py, PyBytes>);
// (role, text, calls, the call it answers, pictures): harness/entries/rehost.py, Msg.
type Msg<'py> = (&'static str, Text, Vec<Call>, Text, Vec<Image<'py>>);
// (name, description, schema, freeform, grammar, namespace, inner name): Tool.
type Tool<'py> = (Text, Text, Any<'py>, bool, Text, Text, Text);
// (the instructions, the messages, the tools)
type Read<'py> = (Text, Vec<Msg<'py>>, Vec<Tool<'py>>);

fn msg<'py>(role: &'static str, text: Text) -> Msg<'py> {
    (role, text, Vec::new(), Text::default(), Vec::new())
}

fn result<'py>(text: Text, call: Text) -> Msg<'py> {
    ("tool", text, Vec::new(), call, Vec::new())
}

fn joined(texts: &[Text], between: &str) -> Text {
    let mut out = Text::default();
    for (n, text) in texts.iter().enumerate() {
        if n > 0 {
            out.push(between);
        }
        out.push(text);
    }
    out
}

// Returns: ``texts`` that say something, one a line.
fn said(texts: &[Text]) -> Text {
    let some: Vec<Text> = texts.iter().filter(|t| !t.is("")).cloned().collect();
    joined(&some, "\n")
}

// Returns: The one name of tool ``name`` in ``namespace`` ("mcp__haskap" and "note" give "mcp__haskap__note");
//   ``name`` itself when it has none or Codex's default one.
fn in_namespace(namespace: &Text, name: Text) -> Text {
    if namespace.is("") || namespace.is(DEFAULT_NAMESPACE) {
        return name;
    }
    let mut out = namespace.clone();
    if !namespace.ends_with("_") {
        out.push("__");
    }
    out.push(&name);
    out
}

// Returns: ``value or {}``.
fn or_empty<'py>(value: Any<'py>) -> PyResult<Any<'py>> {
    if value.is_truthy()? {
        Ok(value)
    } else {
        Ok(PyDict::new(value.py()).into_any())
    }
}

// Returns: ``json.dumps(value, sort_keys=True)``.
fn sorted(value: &Any<'_>) -> PyResult<Text> {
    static DUMPS: PyOnceLock<Py<PyAny>> = PyOnceLock::new();
    let py = value.py();
    let how = dict!(py, {"sort_keys" => true});
    DUMPS
        .import(py, "json", "dumps")?
        .call((value,), Some(&how))?
        .extract()
}

fn one_of(value: &Any<'_>, names: &[&str]) -> bool {
    names.iter().any(|name| is(value, name))
}

// ---- reading requests

// Returns: The text of a content value: a text, or the text parts of a list of parts. A picture is a mark in the
//   text: one of ``images`` where it is given to the session, else one that it cannot be shown.
fn content<'py>(value: &Any<'py>, images: Option<&mut Vec<Image<'py>>>) -> PyResult<Text> {
    if value.is_instance_of::<PyString>() {
        return value.extract();
    }
    if let Ok(parts) = value.cast::<PyList>() {
        let mut images = images;
        let mut out = Vec::new();
        for part in parts {
            out.extend(content_part(&part, images.as_deref_mut())?);
        }
        return Ok(joined(&out, "\n"));
    }
    if value.is_none() {
        Ok(Text::default())
    } else {
        string(value)
    }
}

fn content_part<'py>(
    part: &Any<'py>,
    images: Option<&mut Vec<Image<'py>>>,
) -> PyResult<Option<Text>> {
    if part.is_instance_of::<PyString>() {
        return Ok(Some(part.extract()?));
    }
    let Some(part) = as_dict(part) else {
        return Ok(None);
    };
    let kind = get(&part, "type")?;
    if one_of(&kind, &["text", "input_text", "output_text"]) {
        return Ok(Some(text(&get(&part, "text")?)?));
    }
    if !one_of(&kind, &["image", "image_url", "input_image"]) {
        return Ok(None);
    }
    if let Some(images) = images.filter(|images| images.len() < MAX_IMAGES)
        && let Some(got) = image(&part)?
    {
        images.push(got);
        let note = format!("[picture {} is attached to this message]", images.len());
        return Ok(Some(note.into()));
    }
    let note = "[an image was given here; it cannot be shown in this session]";
    Ok(Some(note.into()))
}

fn find(text: &[u8], what: &[u8]) -> Option<usize> {
    memchr::memmem::find(text, what)
}

// Returns: (media type, bytes) of a picture part given inline (Chat Completions' and the Responses API's data:
//   URL, Messages' base64 source) of a type in IMAGE_TYPES and at most IMAGE_BYTES; None for any other (a link to
//   a picture is never fetched).
fn image<'py>(part: &Dict<'py>) -> PyResult<Option<Image<'py>>> {
    let py = part.py();
    let source = if is(&get(part, "type")?, "image") {
        as_dict(&get(part, "source")?)
    } else {
        None
    };
    let (media, data) = if let Some(source) = source {
        let media = text(&get(&source, "media_type")?)?;
        let data = get(&source, "data")?;
        if !is(&get(&source, "type")?, "base64") || !data.is_instance_of::<PyString>() {
            return Ok(None);
        }
        (media, data.extract::<Text>()?)
    } else {
        let mut url = get(part, "image_url")?;
        if let Some(held) = as_dict(&url) {
            url = get(&held, "url")?;
        }
        if !url.is_instance_of::<PyString>() {
            return Ok(None);
        }
        let url: Text = url.extract()?;
        let Some(rest) = url.as_ref().strip_prefix(b"data:") else {
            return Ok(None);
        };
        let Some(at) = find(rest, b";base64,") else {
            return Ok(None);
        };
        (
            Text::part(&rest[..at]),
            Text::part(&rest[at + ";base64,".len()..]),
        )
    };
    let data = data.into_pyobject(py)?;
    if !IMAGE_TYPES.iter().any(|known| media.is(known)) || data.len()? > IMAGE_BYTES * 4 / 3 + 4 {
        return Ok(None);
    }
    let strictly = dict!(py, {"validate" => true});
    let raw = py
        .import("base64")?
        .call_method("b64decode", (data,), Some(&strictly));
    let raw = match raw {
        Ok(raw) => raw.cast_into::<PyBytes>()?,
        Err(e) if e.is_instance_of::<PyValueError>(py) => return Ok(None),
        Err(e) => return Err(e),
    };
    let size = raw.as_bytes().len();
    Ok((0 < size && size <= IMAGE_BYTES).then_some((media, raw)))
}

fn user<'py>(content_of: &Any<'py>) -> PyResult<Msg<'py>> {
    let mut images = Vec::new();
    let text = content(content_of, Some(&mut images))?;
    Ok(("user", text, Vec::new(), Text::default(), images))
}

// Returns: The ``type: function`` tool ``held`` describes, its parameters under ``schema``.
fn tool<'py>(held: &Any<'py>, schema: &str) -> PyResult<Tool<'py>> {
    Ok((
        string(&get(held, "name")?)?,
        text(&get(held, "description")?)?,
        get(held, schema)?,
        false,
        Text::default(),
        Text::default(),
        Text::default(),
    ))
}

fn dicts<'py>(value: &Any<'py>) -> PyResult<impl Iterator<Item = Dict<'py>>> {
    Ok(items(value)?.into_iter().filter_map(|one| as_dict(&one)))
}

fn from_chat_request<'py>(doc: &Any<'py>) -> PyResult<Read<'py>> {
    let (mut system, mut msgs, mut tools) = (Vec::new(), Vec::new(), Vec::new());
    for m in dicts(&get(doc, "messages")?)? {
        let role = get(&m, "role")?;
        let body = get(&m, "content")?;
        if one_of(&role, &["system", "developer"]) {
            system.push(content(&body, None)?);
        } else if is(&role, "assistant") {
            let mut made = msg("assistant", content(&body, None)?);
            for call in dicts(&get(&m, "tool_calls")?)? {
                let function = or_empty(get(&call, "function")?)?;
                made.2.push((
                    text(&get(&call, "id")?)?,
                    string(&get(&function, "name")?)?,
                    string(&or(&get(&function, "arguments")?, "{}")?)?,
                ));
            }
            msgs.push(made);
        } else if is(&role, "tool") {
            let call = text(&get(&m, "tool_call_id")?)?;
            msgs.push(result(content(&body, None)?, call));
        } else {
            msgs.push(user(&body)?);
        }
    }
    for t in dicts(&get(doc, "tools")?)? {
        if is(&get(&t, "type")?, "function") {
            tools.push(tool(&or_empty(get(&t, "function")?)?, "parameters")?);
        }
    }
    Ok((joined(&system, "\n\n"), msgs, tools))
}

fn from_messages_request<'py>(doc: &Any<'py>) -> PyResult<Read<'py>> {
    let py = doc.py();
    let system = content(&get(doc, "system")?, None)?;
    let (mut msgs, mut tools) = (Vec::new(), Vec::new());
    for m in dicts(&get(doc, "messages")?)? {
        let body = get(&m, "content")?;
        let blocks: Vec<Any<'_>> = match body.cast::<PyList>() {
            Ok(list) => list.iter().collect(),
            Err(_) => vec![dict!(py, {"type" => "text", "text" => body}).into_any()],
        };
        if is(&get(&m, "role")?, "assistant") {
            let mut made = msg("assistant", Text::default());
            for block in blocks.iter().filter_map(as_dict) {
                let kind = get(&block, "type")?;
                if is(&kind, "text") {
                    made.1.push(text(&get(&block, "text")?)?);
                } else if is(&kind, "tool_use") {
                    made.2.push((
                        text(&get(&block, "id")?)?,
                        string(&get(&block, "name")?)?,
                        sorted(&or_empty(get(&block, "input")?)?)?,
                    ));
                }
            }
            msgs.push(made);
            continue;
        }
        let (mut texts, mut images) = (Vec::new(), Vec::new());
        for block in blocks {
            let answered = match as_dict(&block) {
                Some(b) if is(&get(&b, "type")?, "tool_result") => Some(b),
                _ => None,
            };
            if let Some(block) = answered {
                let out = content(&get(&block, "content")?, None)?;
                let mut told = Text::from(if get(&block, "is_error")?.is_truthy()? {
                    "[error] "
                } else {
                    ""
                });
                told.push(&out);
                msgs.push(result(told, text(&get(&block, "tool_use_id")?)?));
            } else {
                texts.push(content_part(&block, Some(&mut images))?.unwrap_or_default());
            }
        }
        let texts = said(&texts);
        if !texts.is("") {
            msgs.push(("user", texts, Vec::new(), Text::default(), images));
        }
    }
    for t in dicts(&get(doc, "tools")?)? {
        let kind = get(&t, "type")?;
        if kind.is_none() || is(&kind, "custom") {
            tools.push(tool(&t, "input_schema")?);
        }
    }
    Ok((system, msgs, tools))
}

// Adds a Responses API tool (one of ``namespace``) to ``tools``.
fn add_tool<'py>(
    tools: &mut Vec<Tool<'py>>,
    t: &Dict<'py>,
    namespace: &Text,
    named: bool,
) -> PyResult<()> {
    let name = string(&get(t, "name")?)?;
    let kind = get(t, "type")?;
    let spaced = named && !namespace.is(DEFAULT_NAMESPACE);
    let (space, inner) = if spaced {
        (namespace.clone(), name.clone())
    } else {
        Default::default()
    };
    if is(&kind, "function") {
        let mut made = tool(t, "parameters")?;
        (made.0, made.5, made.6) = (in_namespace(namespace, name), space, inner);
        tools.push(made);
    } else if is(&kind, "custom") {
        let format = or_empty(get(t, "format")?)?;
        tools.push((
            in_namespace(namespace, name),
            text(&get(t, "description")?)?,
            t.py().None().into_bound(t.py()),
            true,
            text(&get(&format, "definition")?)?,
            space,
            inner,
        ));
    } else if is(&kind, "namespace") && !named {
        let space = text(&get(t, "name")?)?;
        for inner in dicts(&get(t, "tools")?)? {
            add_tool(tools, &inner, &space, !space.is(""))?;
        }
    }
    Ok(())
}

fn from_responses_request<'py>(doc: &Any<'py>) -> PyResult<Read<'py>> {
    let instructions = get(doc, "instructions")?;
    let mut system = Vec::new();
    if instructions.is_truthy()? {
        system.push(content(&instructions, None)?);
    }
    let mut msgs: Vec<Msg<'_>> = Vec::new();
    let mut given: Vec<Dict<'_>> = Vec::new();
    let input = get(doc, "input")?;
    if input.is_instance_of::<PyString>() {
        msgs.push(user(&input)?);
    } else {
        for it in dicts(&input)? {
            let mut kind = get(&it, "type")?;
            if !kind.is_truthy()? {
                let role = get(&it, "role")?.is_truthy()?;
                kind = PyString::new(doc.py(), if role { "message" } else { "" }).into_any();
            }
            let argument = match () {
                () if is(&kind, "function_call") => Some(("arguments", "{}")),
                () if is(&kind, "custom_tool_call") => Some(("input", "")),
                () => None,
            };
            if is(&kind, "message") {
                let role = get(&it, "role")?;
                let body = get(&it, "content")?;
                if one_of(&role, &["system", "developer"]) {
                    system.push(content(&body, None)?);
                } else if is(&role, "assistant") {
                    msgs.push(msg("assistant", content(&body, None)?));
                } else {
                    msgs.push(user(&body)?);
                }
            } else if let Some((argument, none)) = argument {
                let space = text(&get(&it, "namespace")?)?;
                let call = (
                    text(&get(&it, "call_id")?)?,
                    in_namespace(&space, string(&get(&it, "name")?)?),
                    string(&or(&get(&it, argument)?, none)?)?,
                );
                match msgs.last_mut() {
                    Some(last) if last.0 == "assistant" => last.2.push(call),
                    _ => {
                        let mut made = msg("assistant", Text::default());
                        made.2.push(call);
                        msgs.push(made);
                    }
                }
            } else if one_of(&kind, &["function_call_output", "custom_tool_call_output"]) {
                let out = content(&get(&it, "output")?, None)?;
                msgs.push(result(out, text(&get(&it, "call_id")?)?));
            } else if is(&kind, "additional_tools") {
                // Codex's lighter requests give their tools here, in namespaces.
                given.extend(dicts(&get(&it, "tools")?)?);
            }
        }
    }
    let mut tools = Vec::new();
    for t in dicts(&get(doc, "tools")?)?.chain(given) {
        add_tool(&mut tools, &t, &Text::default(), false)?;
    }
    Ok((joined(&system, "\n\n"), msgs, tools))
}

// Returns: ``schema`` (a Gemini function's parameters, whose types may be its OpenAPI names in capitals: "OBJECT",
//   "STRING") as JSON Schema, with lower-case types. Errors: ``below``'s.
fn json_schema<'py>(schema: &Any<'py>, depth: usize) -> PyResult<Any<'py>> {
    let py = schema.py();
    let depth = below(depth)?;
    if let Ok(list) = schema.cast::<PyList>() {
        let out: Vec<_> = list
            .iter()
            .map(|one| json_schema(&one, depth))
            .collect::<PyResult<_>>()?;
        return Ok(PyList::new(py, out)?.into_any());
    }
    let Some(schema) = as_dict(schema) else {
        return Ok(schema.clone());
    };
    let out = PyDict::new(py);
    for (key, value) in schema {
        out.set_item(key, json_schema(&value, depth)?)?;
    }
    let kind = get(&out, "type")?;
    if kind.is_instance_of::<PyString>() {
        out.set_item("type", kind.call_method0("lower")?)?;
    }
    Ok(out.into_any())
}

// Returns: The text a Gemini function result is given back as: its "output" (or "content") when it is text, else the
//   whole result as JSON.
fn gemini_result(response: &Any<'_>) -> PyResult<Text> {
    if let Some(held) = as_dict(response) {
        if held.len() == 1 {
            for key in ["output", "content", "result"] {
                let value = get(&held, key)?;
                if value.is_instance_of::<PyString>() {
                    return value.extract();
                }
            }
        }
        let error = get(&held, "error")?;
        if error.is_instance_of::<PyString>() {
            let mut out = Text::from("[error] ");
            out.push(error.extract::<Text>()?);
            return Ok(out);
        }
    }
    sorted(response)
}

// Tools Haskap cannot give a model on another provider: Gemini's own search grounding, its URL context and its code
// execution (served only by Gemini itself).
const GEMINI_NATIVE_TOOLS: &[&str] = &[
    "googleSearch",
    "google_search",
    "googleSearchRetrieval",
    "google_search_retrieval",
    "urlContext",
    "url_context",
    "codeExecution",
    "code_execution",
];

// Returns: The first tool in Gemini request ``doc`` that only Gemini serves, "" for none.
#[pyfunction]
fn gemini_tool(doc: &Any<'_>) -> PyResult<&'static str> {
    for t in dicts(&get(doc, "tools")?)? {
        for (key, _) in t {
            if let Some(own) = GEMINI_NATIVE_TOOLS.iter().find(|own| is(&key, own)) {
                return Ok(own);
            }
        }
    }
    Ok("")
}

// Returns: ``held.get(one) or held.get(other)``.
fn either<'py>(held: &Any<'py>, one: &str, other: &str) -> PyResult<Any<'py>> {
    let value = get(held, one)?;
    if value.is_truthy()? {
        Ok(value)
    } else {
        get(held, other)
    }
}

fn from_gemini_request<'py>(doc: &Any<'py>) -> PyResult<Read<'py>> {
    let py = doc.py();
    let system = or_empty(either(doc, "systemInstruction", "system_instruction")?)?;
    let system = match as_dict(&system) {
        Some(held) => {
            let parts: Vec<Text> = dicts(&get(&held, "parts")?)?
                .map(|part| text(&get(&part, "text")?))
                .collect::<PyResult<_>>()?;
            joined(&parts, "\n")
        }
        None => content(&system, None)?,
    };
    let (mut msgs, mut tools) = (Vec::new(), Vec::new());
    // Its calls in order, with the ids Gemini gave (or one made from where each is), so a result without an id
    // answers the earliest unanswered call of its name.
    let mut calls = 0;
    let mut open: Vec<(Text, Text)> = Vec::new();
    for c in dicts(&get(doc, "contents")?)? {
        let parts: Vec<Dict<'_>> = dicts(&get(&c, "parts")?)?.collect();
        if is(&get(&c, "role")?, "model") {
            let mut made = msg("assistant", Text::default());
            for part in parts {
                if is_bool(&get(&part, "thought")?, true) {
                    continue;
                }
                made.1.push(text(&get(&part, "text")?)?);
                if let Some(call) = as_dict(&either(&part, "functionCall", "function_call")?) {
                    calls += 1;
                    let id = or(&get(&call, "id")?, &format!("gemini-call-{calls}"))?;
                    let (id, name) = (string(&id)?, string(&get(&call, "name")?)?);
                    let args = sorted(&or_empty(get(&call, "args")?)?)?;
                    made.2.push((id.clone(), name.clone(), args));
                    open.push((id, name));
                }
            }
            msgs.push(made);
            continue;
        }
        let (mut texts, mut images) = (Vec::new(), Vec::new());
        for part in parts {
            if let Some(answer) = as_dict(&either(&part, "functionResponse", "function_response")?)
            {
                let mut id = text(&get(&answer, "id")?)?;
                let name = string(&get(&answer, "name")?)?;
                if id.is("") || !open.iter().any(|(known, _)| *known == id) {
                    id = match open.iter().find(|(_, called)| *called == name) {
                        Some((known, _)) => known.clone(),
                        None if id.is("") => name,
                        None => id,
                    };
                }
                open.retain(|(known, _)| *known != id);
                msgs.push(result(gemini_result(&get(&answer, "response")?)?, id));
            } else if part.contains("text")? {
                texts.push(text(&get(&part, "text")?)?);
            } else if let Some(data) = as_dict(&either(&part, "inlineData", "inline_data")?) {
                let media = text(&either(&data, "mimeType", "mime_type")?)?;
                let source = dict!(py, {
                    "type" => "base64", "media_type" => media, "data" => get(&data, "data")?,
                });
                let picture = dict!(py, {"type" => "image", "source" => source});
                let mark = content_part(&picture, Some(&mut images))?;
                texts.push(mark.unwrap_or_default());
            }
        }
        let texts = said(&texts);
        if !texts.is("") {
            msgs.push(("user", texts, Vec::new(), Text::default(), images));
        }
    }
    for t in dicts(&get(doc, "tools")?)? {
        for f in dicts(&either(
            &t,
            "functionDeclarations",
            "function_declarations",
        )?)? {
            let schema = either(&f, "parametersJsonSchema", "parameters")?;
            let mut made = tool(&f, "parameters")?;
            made.2 = if schema.is_instance_of::<PyDict>() {
                json_schema(&schema, 0)?
            } else {
                py.None().into_bound(py)
            };
            tools.push(made);
        }
    }
    Ok((system, msgs, tools))
}

// Returns: (the instructions, the messages, the tools) of request ``doc`` in ``protocol``, None for a protocol it
//   does not read.
#[pyfunction]
fn read<'py>(protocol: &str, doc: &Any<'py>) -> PyResult<Option<Read<'py>>> {
    Ok(Some(match protocol {
        "openai_chat" => from_chat_request(doc)?,
        "anthropic_messages" => from_messages_request(doc)?,
        "openai_responses" => from_responses_request(doc)?,
        "gemini_generate" => from_gemini_request(doc)?,
        _ => return Ok(None),
    }))
}

// Returns: The folders ``text`` says its client works in, in order, each with whether it is written with HTML's
//   character references (harness/entries/rehost.py, works_in, says who writes which).
#[pyfunction]
fn folders_named(text: &Any<'_>) -> PyResult<Vec<(bool, Text)>> {
    static WORKS_IN: LazyLock<Regex> = LazyLock::new(|| {
        Regex::new(concat!(
            r"(?i)<(?:cwd|working-directory)>([^<\n]+)</",
            r"|(?:working directory(?: is|:)|working in the directory:",
            r"|\*\*workspace directories:\*\*[ \t]*\n[ \t]*-)[ \t]*",
            r"(?:`([^`\n]+)`|([^`\s\x1c-\x1f][^\n]*))",
            r"|current workspace directory \(([^\n]+)\) files",
        ))
        .expect("a pattern of this file")
    });
    let text = string(text)?;
    Ok(WORKS_IN
        .captures_iter(&text.seen())
        .filter_map(|found| {
            let (n, place) = (1..=4).find_map(|n| Some((n, found.get(n)?)))?;
            // (Cut from the text itself: a folder's name may be no text Rust can hold.)
            let named = place.as_str().trim_start_matches(is_space);
            let from = place.end() - named.len();
            let to = from + named.trim_end_matches(is_space).len();
            Some((n == 1, Text::part(&text.as_ref()[from..to])))
        })
        .collect())
}

// ---- answers

// What an answer is written from: the request's model and tools, and the turn's text, calls and tokens.
struct Answer<'a, 'py> {
    model: &'a Bound<'py, PyString>,
    text: &'a Bound<'py, PyString>,
    calls: &'a [Call],
    prompt: &'a Any<'py>,
    output: &'a Any<'py>,
}

fn token(py: Python<'_>, before: &str, bytes: u8) -> PyResult<String> {
    static TOKEN: PyOnceLock<Py<PyAny>> = PyOnceLock::new();
    let made = TOKEN.import(py, "secrets", "token_hex")?.call1((bytes,))?;
    Ok(format!("{before}{}", made.extract::<String>()?))
}

fn now() -> u64 {
    SystemTime::now()
        .duration_since(UNIX_EPOCH)
        .map_or(0, |d| d.as_secs())
}

// Returns: A call's arguments as an object: raw text, and anything that is none, under "input".
fn args_object<'py>(py: Python<'py>, arguments: &Text) -> PyResult<Dict<'py>> {
    let given = if arguments.is("") {
        PyString::new(py, "{}")
    } else {
        arguments.into_pyobject(py)?
    };
    match loads(&given) {
        Ok(read) => match as_dict(&read) {
            Some(read) => Ok(read),
            None => Ok(dict!(py, {"input" => read})),
        },
        Err(e) if e.is_instance_of::<PyValueError>(py) => Ok(dict!(py, {"input" => arguments})),
        Err(e) => Err(e),
    }
}

fn or_object(arguments: &Text) -> Text {
    if arguments.is("") {
        "{}".into()
    } else {
        arguments.clone()
    }
}

impl<'py> Answer<'_, 'py> {
    fn total(&self) -> PyResult<Any<'py>> {
        self.prompt.add(self.output)
    }

    fn chat(&self) -> PyResult<Dict<'py>> {
        let py = self.text.py();
        let message = dict!(py, {"role" => "assistant", "content" => self.text});
        if !self.calls.is_empty() {
            let calls = PyList::empty(py);
            for (id, name, args) in self.calls {
                let function = dict!(py, {"name" => name, "arguments" => or_object(args)});
                calls.append(
                    dict!(py, {"id" => id, "type" => "function", "function" => function}),
                )?;
            }
            message.set_item("tool_calls", calls)?;
        }
        let why = if self.calls.is_empty() {
            "stop"
        } else {
            "tool_calls"
        };
        let choice = dict!(py, {"index" => 0, "message" => message, "finish_reason" => why});
        let usage = dict!(py, {
            "prompt_tokens" => self.prompt, "completion_tokens" => self.output, "total_tokens" => self.total()?,
        });
        Ok(dict!(py, {
            "id" => token(py, "chatcmpl-", 8)?, "object" => "chat.completion", "created" => now(),
            "model" => self.model, "choices" => [choice], "usage" => usage,
        }))
    }

    fn messages(&self) -> PyResult<Dict<'py>> {
        let py = self.text.py();
        let blocks = PyList::empty(py);
        if self.text.is_truthy()? {
            blocks.append(dict!(py, {"type" => "text", "text" => self.text}))?;
        }
        for (id, name, args) in self.calls {
            blocks.append(dict!(py, {
                "type" => "tool_use", "id" => id, "name" => name, "input" => args_object(py, args)?,
            }))?;
        }
        let why = if self.calls.is_empty() {
            "end_turn"
        } else {
            "tool_use"
        };
        let usage = dict!(py, {
            "input_tokens" => self.prompt, "output_tokens" => self.output,
            "cache_creation_input_tokens" => 0, "cache_read_input_tokens" => 0,
        });
        Ok(dict!(py, {
            "id" => token(py, "msg_", 12)?, "type" => "message", "role" => "assistant", "model" => self.model,
            "content" => blocks, "stop_reason" => why, "stop_sequence" => py.None(), "usage" => usage,
        }))
    }

    // ``freeform``: the names of the tools whose argument is raw text; ``spaced``: the namespace and own name of
    // each tool that was given in one (it is called back in it).
    fn responses(
        &self,
        freeform: &HashSet<Text>,
        spaced: &HashMap<Text, (Text, Text)>,
    ) -> PyResult<Dict<'py>> {
        let py = self.text.py();
        let output = PyList::empty(py);
        if self.text.is_truthy()? {
            let part = dict!(py, {
                "type" => "output_text", "text" => self.text, "annotations" => PyList::empty(py),
            });
            output.append(dict!(py, {
                "type" => "message", "id" => token(py, "msg_", 12)?, "status" => "completed",
                "role" => "assistant", "content" => [part],
            }))?;
        }
        for (id, name, args) in self.calls {
            let item = if freeform.contains(name) {
                dict!(py, {
                    "type" => "custom_tool_call", "id" => token(py, "ctc_", 12)?, "call_id" => id,
                    "name" => name, "input" => args, "status" => "completed",
                })
            } else {
                dict!(py, {
                    "type" => "function_call", "id" => token(py, "fc_", 12)?, "call_id" => id,
                    "name" => name, "arguments" => or_object(args), "status" => "completed",
                })
            };
            if let Some((space, inner)) = spaced.get(name) {
                item.set_item("namespace", space)?;
                item.set_item("name", inner)?;
            }
            output.append(item)?;
        }
        let usage = dict!(py, {
            "input_tokens" => self.prompt, "output_tokens" => self.output, "total_tokens" => self.total()?,
            "input_tokens_details" => dict!(py, {"cached_tokens" => 0}),
            "output_tokens_details" => dict!(py, {"reasoning_tokens" => 0}),
        });
        Ok(dict!(py, {
            "id" => token(py, "resp_", 12)?, "object" => "response", "created_at" => now(),
            "status" => "completed", "model" => self.model, "output" => output, "usage" => usage,
        }))
    }

    fn gemini(&self) -> PyResult<Dict<'py>> {
        let py = self.text.py();
        let parts = PyList::empty(py);
        if self.text.is_truthy()? {
            parts.append(dict!(py, {"text" => self.text}))?;
        }
        for (id, name, args) in self.calls {
            let call = dict!(py, {"id" => id, "name" => name, "args" => args_object(py, args)?});
            parts.append(dict!(py, {"functionCall" => call}))?;
        }
        let body = dict!(py, {"role" => "model", "parts" => parts});
        let candidate = dict!(py, {"content" => body, "finishReason" => "STOP", "index" => 0});
        let usage = dict!(py, {
            "promptTokenCount" => self.prompt, "candidatesTokenCount" => self.output,
            "totalTokenCount" => self.total()?,
        });
        Ok(dict!(py, {
            "candidates" => [candidate], "usageMetadata" => usage, "modelVersion" => self.model,
            "responseId" => token(py, "resp-", 8)?,
        }))
    }
}

// Server-sent events, one after the other.
#[derive(Default)]
struct Events(String);

impl Events {
    fn add(&mut self, name: &str, data: &Dict<'_>) -> PyResult<()> {
        if !name.is_empty() {
            self.0.push_str(&format!("event: {name}\n"));
        }
        self.0
            .push_str(&format!("data: {}\n\n", dumps(data)?.to_str()?));
        Ok(())
    }

    // Adds ``data``, whose type is the event's name.
    fn typed(&mut self, data: &Dict<'_>) -> PyResult<()> {
        let name: String = get(data, "type")?.extract()?;
        self.add(&name, data)
    }
}

// Returns: ``held`` with each of ``changes`` put in.
fn with<'py>(held: &Any<'py>, changes: &Dict<'py>) -> PyResult<Dict<'py>> {
    let out = held.cast::<PyDict>()?.copy()?;
    out.update(changes.as_mapping())?;
    Ok(out)
}

fn chat_stream(answer: &Dict<'_>) -> PyResult<String> {
    let py = answer.py();
    let choice = get(answer, "choices")?.get_item(0)?;
    let message = get(&choice, "message")?;
    let delta =
        dict!(py, {"role" => "assistant", "content" => or(&get(&message, "content")?, "")?});
    let calls = items(&get(&message, "tool_calls")?)?;
    if !calls.is_empty() {
        let numbered: Vec<_> = calls
            .iter()
            .enumerate()
            .map(|(n, call)| with(call, &dict!(py, {"index" => n})))
            .collect::<PyResult<_>>()?;
        delta.set_item("tool_calls", numbered)?;
    }
    let chunk = |delta: Dict<'_>, finish: Any<'_>| -> PyResult<_> {
        let choice = dict!(py, {"index" => 0, "delta" => delta, "finish_reason" => finish});
        Ok(dict!(py, {
            "id" => get(answer, "id")?, "object" => "chat.completion.chunk",
            "created" => get(answer, "created")?, "model" => get(answer, "model")?, "choices" => [choice],
        }))
    };
    let mut events = Events::default();
    events.add("", &chunk(delta, py.None().into_bound(py))?)?;
    let last = chunk(PyDict::new(py), get(&choice, "finish_reason")?)?;
    last.set_item("usage", get(answer, "usage")?)?;
    events.add("", &last)?;
    events.0.push_str("data: [DONE]\n\n");
    Ok(events.0)
}

fn messages_stream(answer: &Dict<'_>) -> PyResult<String> {
    let py = answer.py();
    let usage = get(answer, "usage")?;
    let start = with(
        answer,
        &dict!(py, {
            "content" => PyList::empty(py), "stop_reason" => py.None(),
            "usage" => with(&usage, &dict!(py, {"output_tokens" => 0}))?,
        }),
    )?;
    let mut events = Events::default();
    events.typed(&dict!(py, {"type" => "message_start", "message" => start}))?;
    for (n, block) in items(&get(answer, "content")?)?.iter().enumerate() {
        let (empty, delta) = if is(&get(block, "type")?, "text") {
            (
                dict!(py, {"type" => "text", "text" => ""}),
                dict!(py, {"type" => "text_delta", "text" => get(block, "text")?}),
            )
        } else {
            let input = dumps(&get(block, "input")?)?;
            (
                with(block, &dict!(py, {"input" => PyDict::new(py)}))?,
                dict!(py, {"type" => "input_json_delta", "partial_json" => input}),
            )
        };
        events.typed(
            &dict!(py, {"type" => "content_block_start", "index" => n, "content_block" => empty}),
        )?;
        events
            .typed(&dict!(py, {"type" => "content_block_delta", "index" => n, "delta" => delta}))?;
        events.typed(&dict!(py, {"type" => "content_block_stop", "index" => n}))?;
    }
    let delta = dict!(py, {
        "stop_reason" => get(answer, "stop_reason")?, "stop_sequence" => py.None(),
    });
    let usage = dict!(py, {"output_tokens" => get(&usage, "output_tokens")?});
    events.typed(&dict!(py, {"type" => "message_delta", "delta" => delta, "usage" => usage}))?;
    events.typed(&dict!(py, {"type" => "message_stop"}))?;
    Ok(events.0)
}

fn responses_stream(answer: &Dict<'_>) -> PyResult<String> {
    let py = answer.py();
    let mut events = Events::default();
    let mut number = 0;
    // Adds event ``kind`` with ``more`` in it, the next in number.
    let mut add = |kind: &str, more: &Dict<'_>| -> PyResult<()> {
        let event = dict!(py, {"type" => kind, "sequence_number" => number});
        event.update(more.as_mapping())?;
        number += 1;
        events.typed(&event)
    };
    let pending = with(
        answer,
        &dict!(py, {"status" => "in_progress", "output" => PyList::empty(py)}),
    )?;
    let pending = dict!(py, {"response" => pending});
    add("response.created", &pending)?;
    add("response.in_progress", &pending)?;
    for (n, item) in items(&get(answer, "output")?)?.iter().enumerate() {
        let started = with(item, &dict!(py, {"status" => "in_progress"}))?;
        let message = is(&get(item, "type")?, "message");
        if message {
            started.set_item("content", PyList::empty(py))?;
        }
        add(
            "response.output_item.added",
            &dict!(py, {"output_index" => n, "item" => started}),
        )?;
        if message {
            let part = get(item, "content")?.get_item(0)?;
            let said = get(&part, "text")?;
            let empty = dict!(py, {
                "type" => "output_text", "text" => "", "annotations" => PyList::empty(py),
            });
            for (kind, key, value) in [
                ("response.content_part.added", "part", empty.into_any()),
                ("response.output_text.delta", "delta", said.clone()),
                ("response.output_text.done", "text", said),
                ("response.content_part.done", "part", part),
            ] {
                add(
                    kind,
                    &dict!(py, {
                        "item_id" => get(item, "id")?, "output_index" => n, "content_index" => 0,
                        key => value,
                    }),
                )?;
            }
        }
        add(
            "response.output_item.done",
            &dict!(py, {"output_index" => n, "item" => item}),
        )?;
    }
    add("response.completed", &dict!(py, {"response" => answer}))?;
    Ok(events.0)
}

// Returns: (the answer in ``protocol`` as a document, the bytes to send): whole JSON, or with ``stream`` the
//   protocol's server-sent events.
// Inputs: ``tools``, (name, freeform, namespace, inner name) of each tool of the request.
#[pyfunction]
#[expect(
    clippy::too_many_arguments,
    reason = "a request's and a turn's fields, which are records in Python"
)]
fn write<'py>(
    protocol: &str,
    model: &Bound<'py, PyString>,
    tools: Vec<(Text, bool, Text, Text)>,
    stream: bool,
    text: &Bound<'py, PyString>,
    calls: Vec<Call>,
    prompt: &Any<'py>,
    output: &Any<'py>,
) -> PyResult<Option<(Dict<'py>, Bound<'py, PyBytes>)>> {
    let py = text.py();
    let turn = Answer {
        model,
        text,
        calls: &calls,
        prompt,
        output,
    };
    let answer = match protocol {
        "openai_chat" => turn.chat()?,
        "anthropic_messages" => turn.messages()?,
        "openai_responses" => {
            let freeform = tools.iter().filter(|t| t.1).map(|t| t.0.clone()).collect();
            let spaced = tools.into_iter().filter(|t| !t.2.is(""));
            turn.responses(&freeform, &spaced.map(|t| (t.0, (t.2, t.3))).collect())?
        }
        "gemini_generate" => turn.gemini()?,
        _ => return Ok(None),
    };
    let sent = if !stream {
        dumps(&answer)?.to_str()?.to_owned()
    } else {
        match protocol {
            "openai_chat" => chat_stream(&answer)?,
            "anthropic_messages" => messages_stream(&answer)?,
            "openai_responses" => responses_stream(&answer)?,
            // Gemini's stream (?alt=sse): one event holding the whole answer.
            _ => format!("data: {}\n\n", dumps(&answer)?.to_str()?),
        }
    };
    Ok(Some((answer, PyBytes::new(py, sent.as_bytes()))))
}

// ---- translation

// Returns: A request in the neutral form as an unstreamed Chat Completions request; ``doc`` is the request it was
//   read from.
#[pyfunction]
fn to_chat<'py>(
    model: &Bound<'py, PyString>,
    system: &Bound<'py, PyString>,
    messages: Vec<(Text, Text, Vec<Call>, Text)>,
    tools: Vec<(Text, Text, Any<'py>, bool, Text)>,
    doc: &Any<'py>,
) -> PyResult<Dict<'py>> {
    let py = model.py();
    let freeform: HashSet<&Text> = tools.iter().filter(|t| t.3).map(|t| &t.0).collect();
    let out = PyList::empty(py);
    if system.is_truthy()? {
        out.append(dict!(py, {"role" => "system", "content" => system}))?;
    }
    for (role, text, calls, call) in &messages {
        if role.is("tool") {
            out.append(dict!(py, {"role" => "tool", "tool_call_id" => call, "content" => text}))?;
        } else if role.is("assistant") {
            let content = Some(text).filter(|text| !text.is(""));
            let message = dict!(py, {"role" => "assistant", "content" => content});
            if !calls.is_empty() {
                let made = PyList::empty(py);
                for (id, name, args) in calls {
                    let args: Text = if freeform.contains(name) {
                        let given = dict!(py, {"input" => args});
                        dumps(&given)?.extract()?
                    } else {
                        or_object(args)
                    };
                    let function = dict!(py, {"name" => name, "arguments" => args});
                    made.append(
                        dict!(py, {"id" => id, "type" => "function", "function" => function}),
                    )?;
                }
                message.set_item("tool_calls", made)?;
            }
            out.append(message)?;
        } else {
            out.append(dict!(py, {"role" => "user", "content" => text}))?;
        }
    }
    let body = dict!(py, {"model" => model, "messages" => out});
    if !tools.is_empty() {
        let made = PyList::empty(py);
        for (name, description, schema, raw, grammar) in &tools {
            let parameters = if *raw {
                let mut how = Text::from("The raw input text");
                if !grammar.is("") {
                    how.push(", matching this grammar:\n");
                    how.push(grammar);
                }
                let input = dict!(py, {"type" => "string", "description" => how});
                dict!(py, {
                    "type" => "object", "required" => ["input"],
                    "properties" => dict!(py, {"input" => input}),
                })
            } else {
                as_dict(schema)
                    .filter(|schema| !schema.is_empty())
                    .map_or_else(|| PyResult::Ok(dict!(py, {"type" => "object"})), Ok)?
            };
            let function = dict!(py, {
                "name" => name, "description" => description, "parameters" => parameters,
            });
            made.append(dict!(py, {"type" => "function", "function" => function}))?;
        }
        body.set_item("tools", made)?;
    }
    let mut limit = either(doc, "max_tokens", "max_output_tokens")?;
    if !limit.is_truthy()? {
        limit = match as_dict(&get(doc, "generationConfig")?) {
            Some(config) => get(&config, "maxOutputTokens")?,
            None => py.None().into_bound(py),
        };
    }
    if limit.is_instance_of::<PyInt>() && limit.gt(0)? {
        body.set_item("max_tokens", limit)?;
    }
    Ok(body)
}

// Returns: (the text, the calls, the prompt's tokens, the output's) of Chat Completions ``answer``; a call of a
//   ``freeform`` tool has its ``input`` back as its raw text.
#[pyfunction]
fn from_chat<'py>(
    answer: &Any<'py>,
    freeform: HashSet<Text>,
) -> PyResult<(Text, Vec<Call>, Any<'py>, Any<'py>)> {
    let py = answer.py();
    let choices = get(answer, "choices")?;
    let choice = if choices.is_truthy()? {
        or_empty(choices.get_item(0)?)?
    } else {
        PyDict::new(py).into_any()
    };
    let message = or_empty(get(&choice, "message")?)?;
    let mut calls = Vec::new();
    for call in items(&get(&message, "tool_calls")?)? {
        let function = or_empty(get(&call, "function")?)?;
        let name = string(&get(&function, "name")?)?;
        let mut args = string(&or(&get(&function, "arguments")?, "{}")?)?;
        if freeform.contains(&name) {
            let given = args_object(py, &args)?;
            args = text(&get(&given, "input")?)?;
        }
        let id = get(&call, "id")?;
        let id = if id.is_truthy()? {
            string(&id)?
        } else {
            token(py, "call_", 12)?.into()
        };
        calls.push((id, name, args));
    }
    let usage = or_empty(get(answer, "usage")?)?;
    Ok((
        content(&get(&message, "content")?, None)?,
        calls,
        int(&get(&usage, "prompt_tokens")?, 0)?,
        int(&get(&usage, "completion_tokens")?, 0)?,
    ))
}

// What harness/entries/rehost.py calls.
#[pymodule(name = "rehost")]
pub mod part {
    #[pymodule_export]
    use super::{folders_named, from_chat, gemini_tool, read, to_chat, write};
}
