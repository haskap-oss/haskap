// harness/platform/shared/native/src/providers/search.rs
// Purpose: What a subscription runtime's own web search found, asked and cites, read from the runtime's report, and
//   what a failed search was. The report is not to be trusted: it is only read for titles, addresses and snippets.
// Used by: harness/providers/search/native.py and refusals.py, through harness/platform/shared/native/src/lib.rs.

use std::collections::{HashMap, HashSet};
use std::sync::LazyLock;

use pyo3::exceptions::PyValueError;
use pyo3::prelude::*;
use pyo3::sync::PyOnceLock;
use pyo3::types::{PyDict, PyList, PyString};
use regex::Regex;

use crate::data::{Any, Dict, as_dict, below, is, items};
use crate::py::{cut, get, is_space, loads, str_of, words};

const MAX_HITS: usize = 20;
// (\s and what else Python takes for white space.)
static URL: LazyLock<Regex> =
    LazyLock::new(|| Regex::new(r#"https?://[^\s\x1c-\x1f<>"')\]]+"#).unwrap());
// A markdown link's target, whose own parentheses are kept
// (``[Python](https://en.wikipedia.org/wiki/Python_(language))``).
static MD_LINK: LazyLock<Regex> = LazyLock::new(|| {
    Regex::new(r"\]\((https?://(?:[^()\s\x1c-\x1f]|\([^()\s\x1c-\x1f]*\))+)\)").unwrap()
});
static LINKS: LazyLock<Regex> = LazyLock::new(|| Regex::new(r"Links:[\s\x1c-\x1f]*").unwrap());
static BLANK_LINE: LazyLock<Regex> = LazyLock::new(|| Regex::new(r"\n[\s\x1c-\x1f]*\n").unwrap());

// Returns: ``str(value or "")``.
fn text(value: &Any<'_>) -> PyResult<String> {
    if value.is_truthy()? {
        str_of(value)
    } else {
        Ok(String::new())
    }
}

// Returns: ``text`` as one line of at most ``cap`` characters.
fn one_line(text: &str, cap: usize) -> String {
    let line = words(text).collect::<Vec<_>>().join(" ");
    cut(&line, cap).into()
}

// A result as the record keeps it: title, address, snippet, date, the site's name
// (harness/providers/search/search.py, Hit).
type Hit = (String, String, String, String, String);

// Returns: The hit of what one result says, cut to the record's lengths; None for an address that is not http(s).
fn hit(title: &str, url: &str, snippet: &str, site: &str, date: &str) -> Option<Hit> {
    let url = url.trim_matches(is_space);
    (url.starts_with("http://") || url.starts_with("https://")).then(|| {
        (
            one_line(title, 300),
            cut(url, 2000).into(),
            one_line(snippet, 1000),
            one_line(date, 40),
            one_line(site, 120),
        )
    })
}

// Returns: The first of ``keys`` that says something, as text.
fn first(held: &Dict<'_>, keys: &[&str]) -> PyResult<String> {
    for key in keys {
        let value = get(held, key)?;
        if value.is_truthy()? {
            return str_of(&value);
        }
    }
    Ok(String::new())
}

// Adds the hits of result objects, by the field names the runtimes use.
fn add(hits: &mut Vec<Hit>, results: Vec<Any<'_>>) -> PyResult<()> {
    for result in results {
        let Some(one) = as_dict(&result) else {
            continue;
        };
        hits.extend(hit(
            &first(&one, &["title", "name"])?,
            &first(&one, &["url", "link", "href"])?,
            &first(&one, &["snippet", "content", "summary", "text"])?,
            &first(&one, &["site_name", "media", "source"])?,
            &first(&one, &["date", "publish_date", "page_age"])?,
        ));
    }
    Ok(())
}

// Adds the result objects in a nested list (and in a list under an item's "content") or under a known list key; an
// object without one is itself a result. Errors: ``below``'s.
fn flatten<'py>(out: &mut Vec<Any<'py>>, value: &Any<'py>, depth: usize) -> PyResult<()> {
    let depth = below(depth)?;
    if let Ok(list) = value.cast::<PyList>() {
        for one in list {
            if one.is_instance_of::<PyList>() {
                flatten(out, &one, depth)?;
                continue;
            }
            let content = as_dict(&one).map(|one| get(&one, "content")).transpose()?;
            out.push(one);
            if let Some(content) = content.filter(|c| c.is_instance_of::<PyList>()) {
                flatten(out, &content, depth)?;
            }
        }
    } else if let Some(held) = as_dict(value) {
        for key in [
            "results",
            "search_result",
            "search_results",
            "links",
            "data",
            "items",
        ] {
            let under = get(&held, key)?;
            if under.is_instance_of::<PyList>() {
                return flatten(out, &under, depth);
            }
        }
        out.push(value.clone());
    }
    Ok(())
}

// Returns: The JSON value ``text`` starts with and how many characters it is, None when it starts with none.
fn json_at<'py>(py: Python<'py>, text: &str) -> PyResult<Option<(Any<'py>, usize)>> {
    static DECODER: PyOnceLock<Py<PyAny>> = PyOnceLock::new();
    let decoder = DECODER.get_or_try_init(py, || {
        py.import("json")?
            .getattr("JSONDecoder")?
            .call0()
            .map(Into::into)
    })?;
    match decoder.bind(py).call_method1("raw_decode", (text,)) {
        Ok(read) => Ok(Some(read.extract()?)),
        Err(e) if e.is_instance_of::<PyValueError>(py) => Ok(None),
        Err(e) => Err(e),
    }
}

// Adds the hits of every JSON value that stands right after a "Links:" (or at the start of a text without one). JSON
// given as a JSON string (an MCP server's text, encoded twice) is read again.
fn add_json(py: Python<'_>, hits: &mut Vec<Hit>, text: &str) -> PyResult<()> {
    let mut starts: Vec<usize> = LINKS.find_iter(text).map(|m| m.end()).collect();
    if starts.is_empty() {
        starts.push(0);
    }
    for start in starts {
        let chunk = text[start..].trim_start_matches(is_space);
        if !chunk.starts_with(['[', '{', '"']) {
            continue;
        }
        let Some((mut value, _)) = json_at(py, chunk)? else {
            continue;
        };
        if value.is_instance_of::<PyString>() {
            value = match loads(&value) {
                Err(e) if e.is_instance_of::<PyValueError>(py) => continue,
                read => read?,
            };
        }
        let mut results = Vec::new();
        flatten(&mut results, &value, 0)?;
        add(hits, results)?;
    }
    Ok(())
}

// Returns: The hits of "Title: / URL: / Snippet:" blocks with a blank line between them (the Kimi Code CLI's).
fn blocks(text: &str) -> Vec<Hit> {
    let ends = |c: char| {
        matches!(
            c,
            '\n' | '\r' | '\x0b' | '\x0c' | '\x1c'..='\x1e' | '\u{85}' | '\u{2028}' | '\u{2029}'
        )
    };
    let block = |block: &str| {
        let mut fields: HashMap<String, &str> = HashMap::new();
        for line in block.split(ends) {
            if let Some((key, value)) = line.split_once(':') {
                fields.insert(
                    key.trim_matches(is_space).to_lowercase(),
                    value.trim_matches(is_space),
                );
            }
        }
        let field = |name: &str| fields.get(name).copied().unwrap_or_default();
        hit(
            field("title"),
            field("url"),
            field("snippet"),
            field("site"),
            field("date"),
        )
    };
    BLANK_LINE.split(text).filter_map(block).collect()
}

#[pyfunction]
fn hits(item: &Any<'_>) -> PyResult<Vec<Hit>> {
    let mut hits = Vec::new();
    for (key, one_result) in [("results", false), ("structured", true)] {
        let given = get(item, key)?;
        if given.is_instance_of::<PyList>() || (one_result && given.is_instance_of::<PyDict>()) {
            let mut results = Vec::new();
            flatten(&mut results, &given, 0)?;
            add(&mut hits, results)?;
        }
    }
    if hits.is_empty() {
        let text = text(&get(item, "text")?)?;
        add_json(item.py(), &mut hits, &text)?;
        if hits.is_empty() {
            hits = blocks(&text);
        }
        if hits.is_empty() {
            hits.extend(
                URL.find_iter(&text)
                    .filter_map(|m| hit("", m.as_str(), "", "", "")),
            );
        }
    }
    let mut seen = HashSet::new();
    hits.retain(|hit| seen.insert(hit.1.clone()));
    hits.truncate(MAX_HITS);
    Ok(hits)
}

// ``cap``: the longest query a record keeps.
#[pyfunction]
fn query(item: &Any<'_>, cap: usize) -> PyResult<String> {
    let mut query = text(&get(item, "query")?)?;
    if query.is_empty()
        && let Some(action) = as_dict(&get(item, "action")?)
    {
        query = first(&action, &["query"])?;
        if query.is_empty() {
            let all = items(&get(&action, "queries")?)?;
            let all: Vec<String> = all.iter().map(str_of).collect::<PyResult<_>>()?;
            query = all.join(" | ");
        }
    }
    if query.is_empty()
        && let Some(arguments) = as_dict(&get(item, "arguments")?)
    {
        query = first(&arguments, &["query", "search_query"])?;
    }
    Ok(one_line(&query, cap))
}

#[pyfunction]
fn is_search(item: &Any<'_>) -> PyResult<bool> {
    let kind = match as_dict(&get(item, "action")?) {
        Some(action) => get(&action, "type")?,
        None => item.py().None().into_bound(item.py()),
    };
    let searches = kind.is_none() || is(&kind, "search") || is(&kind, "other");
    Ok(searches && is(&get(item, "type")?, "webSearch"))
}

// Returns: ``url`` as two addresses are compared: no fragment, no slash or punctuation at its end, its scheme and
//   host in lower case.
fn same(url: &str) -> String {
    let url = url.split('#').next().unwrap_or_default();
    let url = url.trim_end_matches(['.', ',', ';', ':', '!', '?', '\'', '"', '*', '_', '>']);
    let (head, rest) = url.split_once("://").unwrap_or((url, ""));
    let sep = if head.len() == url.len() { "" } else { "://" };
    let (host, path) = rest.split_at(rest.find('/').unwrap_or(rest.len()));
    let whole = format!("{}{sep}{}{path}", head.to_lowercase(), host.to_lowercase());
    whole.trim_end_matches('/').into()
}

// Returns: Which of ``urls`` one of ``texts`` names, as plain text or as a markdown link.
#[pyfunction]
fn cited(texts: Vec<Any<'_>>, urls: Vec<Any<'_>>) -> PyResult<Vec<bool>> {
    let mut named = HashSet::new();
    for one in &texts {
        let one = text(one)?;
        named.extend(URL.find_iter(&one).map(|m| same(m.as_str())));
        named.extend(MD_LINK.captures_iter(&one).map(|m| same(&m[1])));
    }
    urls.iter()
        .map(|url| Ok(named.contains(&same(&text(url)?))))
        .collect()
}

#[pyfunction]
fn cited_texts(item: &Any<'_>) -> PyResult<Vec<String>> {
    let mut out = Vec::new();
    let given = text(&get(item, "text")?)?;
    for m in LINKS.find_iter(&given) {
        let chunk = given[m.end()..].trim_start_matches(is_space);
        if let Some((_, end)) = json_at(item.py(), chunk)? {
            let end = chunk
                .char_indices()
                .nth(end)
                .map_or(chunk.len(), |(i, _)| i);
            out.push(chunk[end..].into());
        }
    }
    if let Some(held) = as_dict(&get(item, "structured")?)
        && let Ok(results) = get(&held, "results")?.cast::<PyList>()
    {
        for one in results {
            if one.is_instance_of::<PyString>() {
                out.push(str_of(&one)?);
            }
        }
    }
    Ok(out)
}

// ---- a search that failed

static ANSI: LazyLock<Regex> = LazyLock::new(|| Regex::new(r"\x1b\[[0-9;]*[A-Za-z]").unwrap());
// (The line's part up to its message: a colon or the line's end must follow.)
static HTTP: LazyLock<Regex> = LazyLock::new(|| {
    Regex::new(r"(?i)\bhttp (\d{3})((?: [A-Za-z]+)*)(?::|[\s\x1c-\x1f]*$)").unwrap()
});
static FIELD: LazyLock<Regex> = LazyLock::new(|| {
    Regex::new(
        r#"\\*"(message|type|code)\\*"[\s\x1c-\x1f]*:[\s\x1c-\x1f]*\\*"((?:[^"\\]|\\.)*?)\\*""#,
    )
    .unwrap()
});
static STATUS: LazyLock<Regex> =
    LazyLock::new(|| Regex::new(r"\b(?:http |status[: ]+)?(401|403|429)\b").unwrap());

// Returns: The reason in the last of ``lines`` that names an HTTP status, "" when none does: "http <status> <text>:
//   <message> (type ..., code ...)", not yet cleaned of what may not be shown.
#[pyfunction]
fn reason_from(lines: Vec<Any<'_>>) -> PyResult<String> {
    for line in lines.iter().rev() {
        let line = text(line)?;
        let line = ANSI.replace_all(&line, "");
        let Some(m) = HTTP.captures(&line) else {
            continue;
        };
        let said = m.get(2).map_or("", |said| said.as_str());
        let mut fields: HashMap<&str, String> = HashMap::new();
        let rest = m.get(2).map_or(line.len(), |said| said.end());
        for field in FIELD.captures_iter(&line[rest..]) {
            let (_, [key, value]) = field.extract();
            fields.entry(key).or_insert_with(|| {
                let plain = value.replace("\\\"", "\"");
                plain.trim_matches(is_space).into()
            });
        }
        let field = |key: &str| fields.get(key).filter(|value| !value.is_empty());
        let mut out = format!("http {}", &m[1]);
        out.extend(
            [" ", said.trim()]
                .into_iter()
                .filter(|_| !said.trim().is_empty()),
        );
        if let Some(message) = field("message") {
            out.extend([": ", message]);
        }
        let tail: Vec<String> = ["type", "code"]
            .iter()
            .filter_map(|key| Some(format!("{key} {}", field(key)?)))
            .collect();
        if !tail.is_empty() {
            out.extend([" (", &tail.join(", "), ")"]);
        }
        return Ok(out);
    }
    Ok(String::new())
}

#[pyfunction]
fn kind_of(message: &Any<'_>) -> PyResult<&'static str> {
    let message = text(message)?.to_lowercase();
    let says = |words: &[&str]| words.iter().any(|word| message.contains(word));
    let status = STATUS
        .captures(&message)
        .map_or("", |m| m.extract::<1>().1[0]);
    Ok(
        if matches!(status, "401" | "403")
            || says(&[
                "rejected_by_hardened_oauth_boundary",
                "not_eligible",
                "unauthorized",
                "forbidden",
                "not authorized",
            ])
        {
            "refused"
        } else if says(&["timed out", "timeout", "deadline", "time limit"]) {
            "timeout"
        } else if status == "429"
            || says(&[
                "quota",
                "limit",
                "too many",
                "too_many_requests",
                "exhausted",
                "1308",
                "1113",
            ])
        {
            "quota"
        } else if says(&["cancel", "interrupt", "stopped"]) {
            "cancelled"
        } else if says(&[
            "denied",
            "refused",
            "not allowed",
            "permission",
            "disabled by your organization",
        ]) {
            "refused"
        } else {
            "failed"
        },
    )
}

// What harness/providers/search/native.py and refusals.py call.
#[pymodule(name = "search")]
pub mod part {
    #[pymodule_export]
    use super::{cited, cited_texts, hits, is_search, kind_of, query, reason_from};
}
