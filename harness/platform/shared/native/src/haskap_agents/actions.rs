// harness/platform/shared/native/src/haskap_agents/actions.rs
// Purpose: What a call of an agent's tool is said with in its conversation: what kind of work it is, what it acts on, which of
//   its arguments may be shown and what its answer says, each in a few words; a command's last lines; an edit's
//   changed lines. Everything is cleaned of secrets before it is cut.
// Used by: lib.rs (harness/haskap_agents/activity.py, whose header says what an action has).

use std::borrow::Cow;
use std::io::{Read, Seek, SeekFrom};
use std::path::Path;
use std::sync::LazyLock;

use pyo3::exceptions::{PyAttributeError, PyKeyError, PyTypeError, PyValueError};
use pyo3::prelude::*;
use pyo3::types::{PyDict, PyFloat, PyInt, PyList, PyString};
use regex::Regex;

use crate::data::{
    Any, Dict, as_dict, call, is_bool, items, items_at, some, string, text, text_at,
};
use crate::py::{self, Text, joined};
use crate::record::private_key;
use crate::record::redaction::{self, Redactor};
use crate::{chars, files, host, text_diff, url};

// What each tool is, for the page: (tool, kind, group). One not here is a "tool", of no group.
const KINDS: [(&str, &str, &str); 54] = [
    ("workspace_list", "list", ""),
    ("workspace_read", "read", "read"),
    ("workspace_search", "search", ""),
    ("workspace_write", "write", ""),
    ("workspace_edit", "edit", ""),
    ("workspace_delete", "delete", ""),
    ("workspace_copy_in", "copy_in", ""),
    ("workspace_extract", "extract", ""),
    ("workspace_run", "run", ""),
    ("workspace_give", "give", ""),
    ("read_document", "read", "read"),
    ("query_data", "query", ""),
    ("inspect_archive", "archive", "read"),
    ("list_entries", "list_entries", "look"),
    ("read_entry", "read_entry", "look"),
    ("compare_entries", "read_entry", "look"),
    ("search_tools", "search_tools", "look"),
    ("list_agents", "list_agents", "look"),
    ("list_saved_agents", "list_agents", "look"),
    ("list_machines", "list_machines", "look"),
    ("check_fit", "check_fit", "look"),
    ("find_library", "library", ""),
    ("search_memory", "memory", ""),
    ("web_search", "web_search", "web"),
    ("read_page", "read_page", "web"),
    ("research_report", "deep_research", ""),
    ("ask_questions", "ask_questions", ""),
    ("propose_task", "propose_task", ""),
    ("propose_workflow", "propose_workflow", ""),
    ("invite_guest", "invite_guest", ""),
    ("propose_agent", "propose_agent", ""),
    ("remember", "remember", ""),
    ("give_verdict", "give_verdict", ""),
    ("remember_request", "standing", ""),
    ("forget_request", "standing", ""),
    ("show_deliverable", "show_deliverable", ""),
    ("propose_change", "propose_change", ""),
    ("tell_step", "tell_step", ""),
    // Reusable workflows (harness.haskap_agents.workflow_recipes).
    ("propose_reusable_workflow", "propose_reusable_workflow", ""),
    ("save_proposed_workflow", "save_proposed_workflow", ""),
    ("list_saved_workflows", "list_saved_workflows", "look"),
    ("read_saved_workflow", "read_saved_workflow", "look"),
    // The workflow before a project's merges (harness.haskap_agents.merge_workflow).
    ("set_before_merge", "set_before_merge", ""),
    // A saved workflow at set times (harness.haskap_agents.schedule_workflow).
    ("schedule_workflow", "schedule_workflow", ""),
    // A chat of its own for another goal (harness.haskap_agents.new_chat).
    ("suggest_new_chat", "suggest_new_chat", ""),
    // Its chat opened to agents that join by themselves, or its places (places.py).
    ("set_places", "set_places", ""),
    // Offering to save something as the person asked (harness.haskap_agents.saving).
    ("propose_save", "propose_save", ""),
    // Having one of the person's custom entries do something (harness.haskap_agents.entry_tools).
    ("use_custom_entry", "custom_entry", ""),
    // A voice call's: asking the person to approve an action, or to confirm one (Yes or No).
    ("ask_person", "ask_yes", ""),
    ("ask_to_do", "ask_yes", ""),
    // Haskap's own, not a tool: its turn waiting for an install the person chose (planner).
    ("wait_install", "wait_install", ""),
    // Haskap's own, not a tool: an agent moving to the next model on its list when its model failed
    // (harness.haskap_agents.groupchat.on_backups), said only in its turn's steps.
    ("model_switch", "model_switch", ""),
    // Helpers an agent asked (harness.haskap_agents.helpers), each kept on the action ("helpers").
    ("ask_helpers", "ask_helpers", ""),
    ("report", "report", ""),
];

// The arguments of each tool that may be shown in a few words; of one not here, those of GENERIC that are a short text, a
// number or a flag. Every other is left out (a file's text, an edit's find and replace) or only counted.
const SAFE: [(&str, &[&str]); 32] = [
    ("workspace_list", &["path"]),
    ("workspace_read", &["path", "offset"]),
    ("workspace_search", &["text", "path", "regex"]),
    ("workspace_write", &["path", "append", "about"]),
    ("workspace_edit", &["path", "all"]),
    ("workspace_delete", &["path"]),
    (
        "workspace_copy_in",
        &["item", "attachment", "into", "about"],
    ),
    ("workspace_extract", &["path", "into"]),
    ("workspace_run", &["command", "seconds"]),
    ("workspace_give", &["paths"]),
    ("read_document", &["path", "pages", "sheet", "range"]),
    ("query_data", &["sources", "sql", "max_rows"]),
    ("inspect_archive", &["command", "path", "entry"]),
    ("read_entry", &["id"]),
    ("compare_entries", &["entries"]),
    ("check_fit", &["entry", "machine"]),
    ("search_tools", &["query", "needs", "k"]),
    ("find_library", &["words", "kind", "days", "attach"]),
    ("search_memory", &["query", "scope"]),
    ("web_search", &["query"]),
    ("read_page", &["url"]),
    ("research_report", &["question"]),
    ("invite_guest", &["guest"]),
    ("give_verdict", &["verdict"]),
    ("propose_task", &["title"]),
    ("propose_agent", &["name"]),
    ("propose_save", &["name"]),
    ("use_custom_entry", &["tool"]),
    ("wait_install", &["entry", "name"]),
    ("model_switch", &["from", "to", "why"]),
    ("ask_helpers", &[]),
    ("report", &[]),
];
const GENERIC: [&str; 12] = [
    "id", "name", "path", "query", "entry", "guest", "machine", "topic", "kind", "step", "node",
    "title",
];

// One value of an argument summary has at most this many characters, and a list of files this many.
const ARG_CHARS: usize = 300;
const FILES_SHOWN: usize = 10;
// A path or an address, and a web result's title and site; how many of those an action keeps.
const PATH_CHARS: usize = 200;
const TITLE_CHARS: usize = 120;
const SITE_CHARS: usize = 80;
const WEB_RESULTS: usize = 8;
// An entry's name.
const NAME_CHARS: usize = 80;
// A command's last lines: at most so many, of so many characters each, and so many in all.
const TAIL_LINES: usize = 40;
const LINE_CHARS: usize = 400;
const TAIL_CHARS: usize = 6000;
// What stands in a command's kept output before what it printed as errors.
const ERRORS_AFTER: &str = "--- what it printed as errors ---";

fn pattern(of: &str) -> Regex {
    Regex::new(of).expect("a pattern of this file")
}

// What says where a read file's piece is, how many rows or files there are.
static PIECE: LazyLock<Regex> =
    LazyLock::new(|| pattern(r"\A.*?: characters ([\d,]+) to ([\d,]+) of ([\d,]+)"));
static MATCHING: LazyLock<Regex> = LazyLock::new(|| pattern(r"\A(\d+) matching line"));
static OF_CHARACTERS: LazyLock<Regex> =
    LazyLock::new(|| pattern(r"characters (\d+)-(\d+) of (\d+)"));
static TABLE: LazyLock<Regex> = LazyLock::new(|| pattern(r"(\d+) rows x (\d+) columns"));
static ROWS: LazyLock<Regex> = LazyLock::new(|| pattern(r"Result: (\d+) row"));
static IN_ARCHIVE: LazyLock<Regex> = LazyLock::new(|| pattern(r"(\d[\d,]*) (?:entries|files)"));

// Returns: ``n`` things: "1 match", "3 matches" (``one`` and ``more`` the words).
fn counted(n: usize, one: &str, more: &str) -> String {
    format!("{n} {}", if n == 1 { one } else { more })
}

// Returns: Whole number ``digits`` with a comma after every three digits (f"{n:,}").
fn thousands(digits: &str) -> String {
    let (sign, digits) = digits
        .strip_prefix('-')
        .map_or(("", digits), |rest| ("-", rest));
    let mut out = String::from(sign);
    for (i, c) in digits.chars().enumerate() {
        if i > 0 && (digits.len() - i) % 3 == 0 {
            out.push(',');
        }
        out.push(c);
    }
    out
}

// Returns: ``value or 0`` as a number with its commas. Errors: Python's own, for what is none.
fn number(value: Option<Any<'_>>, py: Python<'_>) -> PyResult<String> {
    let value = value.unwrap_or_else(|| py.None().into_bound(py));
    Ok(thousands(crate::data::int(&value, 0)?.str()?.to_str()?))
}

// Returns: The number ``digits`` (of any script, with commas) is. Errors: ValueError, for none.
fn read<'py>(py: Python<'py>, digits: &str) -> PyResult<Any<'py>> {
    py.get_type::<PyInt>().call1((digits.replace(',', ""),))
}

// Returns: The object that begins at the first "{" of ``text`` and ends with it; None without one.
fn object_in<'py>(py: Python<'py>, text: &[u8]) -> PyResult<Option<Any<'py>>> {
    let Some(at) = chars::find(text, b"{") else {
        return Ok(None);
    };
    match py::loads(Text::part(&text[at..]).into_pyobject(py)?.as_any()) {
        Err(e) if e.is_instance_of::<PyValueError>(py) => Ok(None),
        read => read.map(Some),
    }
}

// Returns: ``text`` after its first line, all of it where it has but one.
fn after_first(text: &[u8]) -> &[u8] {
    memchr::memchr(b'\n', text).map_or(text, |i| &text[i + 1..])
}

fn first(text: &[u8]) -> &[u8] {
    &text[..memchr::memchr(b'\n', text).unwrap_or(text.len())]
}

// Returns: ``sep.join(str(x) for x in value or [])``, of no more than texts where ``plain``. Errors: Python's own.
fn all_of(value: Option<Any<'_>>, sep: &str, plain: bool) -> PyResult<Text> {
    let mut out = Text::default();
    for (i, x) in value
        .map_or_else(|| Ok(Vec::new()), |v| items(&v))?
        .iter()
        .enumerate()
    {
        if i > 0 {
            out.push(sep);
        }
        out.push(if plain {
            x.extract::<Text>()?
        } else {
            string(x)?
        });
    }
    Ok(out)
}

fn quoted(what: &Text) -> Text {
    if what.is_empty() {
        Text::default()
    } else {
        joined(&[&"“", what, &"”"])
    }
}

// Returns: ``text[:n]``.
fn cut(text: &Text, n: usize) -> Text {
    Text::part(chars::cut(text.as_ref(), n))
}

// What goes over every text for secrets before it is shown.
#[pyclass(frozen)]
struct Actions {
    redactor: Py<Redactor>,
}

impl Actions {
    // Returns: ``text`` without what looks like a secret; itself where that cannot be looked for.
    fn clean<'a>(&self, py: Python<'_>, text: &'a [u8]) -> Cow<'a, [u8]> {
        if let Ok(sound) = std::str::from_utf8(text) {
            return match self.redactor.get().cleaned(sound) {
                Cow::Borrowed(same) => Cow::Borrowed(same.as_bytes()),
                Cow::Owned(new) => Cow::Owned(new.into_bytes()),
            };
        }
        // (One with half an emoji in it, which Rust's own text cannot hold.)
        let given = (Text::part(text),);
        let done = call(py, "harness.record.redaction", "redact", given)
            .and_then(|new| new.extract::<Text>());
        done.map_or(Cow::Borrowed(text), |new| Cow::Owned(new.as_ref().to_vec()))
    }

    // Returns: ``text`` cleaned, its spaces folded where ``fold``, no longer than ``most`` characters ("…" says it was).
    fn safe(&self, py: Python<'_>, text: &[u8], most: usize, fold: bool) -> Text {
        let folded = if fold {
            Cow::Owned(chars::flat(text))
        } else {
            Cow::Borrowed(text)
        };
        let clean = self.clean(py, &folded);
        // (As many bytes are at least as many characters.)
        if clean.len() <= most || chars::len(&clean) <= most {
            return Text::part(&clean);
        }
        joined(&[&chars::cut(&clean, most.saturating_sub(1)), &"…"])
    }

    // Returns: A path as the person reads it: a workspace path without its prefix, an attached file by its name.
    fn path(&self, raw: &Any<'_>) -> PyResult<Text> {
        let held = text(raw)?;
        let mut path = chars::strip(held.as_ref());
        if let Some(rest) = path.strip_prefix(b"@workspace/") {
            path = rest;
        } else if path.starts_with(b"@attachments/") {
            path = &path[memchr::memrchr(b'/', path).map_or(0, |i| i + 1)..];
        }
        Ok(self.safe(raw.py(), path, PATH_CHARS, true))
    }

    // Returns: A web address without its query or fragment (where a token could be): host and path.
    fn address(&self, raw: &Any<'_>) -> PyResult<Text> {
        let held = text(raw)?.trimmed();
        let Some(parts) = url::split(&held.seen()).filter(|parts| !parts.place.is_empty()) else {
            return Ok(Text::default());
        };
        let shown = format!("{}{}", parts.place, parts.path);
        Ok(self.safe(raw.py(), shown.as_bytes(), PATH_CHARS, true))
    }

    // Puts what argument ``value`` called ``name`` is shown as into ``out``. ``listed``: whether its tool names what may be.
    fn argument(
        &self,
        out: &Dict<'_>,
        name: &Any<'_>,
        value: &Any<'_>,
        listed: bool,
    ) -> PyResult<()> {
        let py = out.py();
        let key = name.extract::<Text>().unwrap_or_default();
        let key = key.plain().unwrap_or_default();
        if value.is_instance_of::<PyInt>() || value.is_instance_of::<PyFloat>() {
            return out.set_item(name, value);
        }
        match key {
            "path" | "attachment" | "into" => return out.set_item(name, self.path(value)?),
            "url" => return out.set_item(name, self.address(value)?),
            "paths" | "sources" => {
                if let Ok(all) = value.cast::<PyList>() {
                    let shown = PyList::empty(py);
                    for one in all.iter().take(FILES_SHOWN) {
                        let of = match as_dict(&one).filter(|_| key == "sources") {
                            Some(d) => crate::ui::data::raw(&d, "path")?,
                            None => one,
                        };
                        shown.append(self.path(&of)?)?;
                    }
                    return out.set_item(name, shown);
                }
            }
            _ => {}
        }
        if let Ok(said) = value.cast::<PyString>()
            && (listed || said.len()? <= 80)
        {
            let said = said.extract::<Text>()?;
            out.set_item(name, self.safe(py, said.as_ref(), ARG_CHARS, true))?;
        }
        Ok(())
    }

    // Puts what the answer ``said`` of ``tool`` says into ``out``: "meta" (a few words), "result" (counts), "target", "results".
    // Errors: Python's own, for an answer that is not as its tool gives one (what was put is kept).
    fn answer<'py>(&self, tool: &str, said: &[u8], out: &Dict<'py>) -> PyResult<()> {
        let py = out.py();
        let whole = || py::loads(Text::part(said).into_pyobject(py)?.as_any());
        let seen = String::from_utf8_lossy(said);
        let meta = |words: &str| out.set_item("meta", words);
        let result = |name: &str, n: Any<'py>| -> PyResult<()> {
            let counts = PyDict::new(py);
            counts.set_item(name, n)?;
            out.set_item("result", counts)
        };
        let many = |n: usize| -> PyResult<Any<'py>> { Ok(n.into_pyobject(py)?.into_any()) };
        match tool {
            "workspace_list" => {
                let read = if said.starts_with(b"{") {
                    Some(whole()?).filter(|d| d.is_truthy().unwrap_or(false))
                } else {
                    None
                };
                let Some(d) = read.as_ref().and_then(as_dict) else {
                    return meta("empty");
                };
                let files = number(some(&d, "files")?, py)?;
                let shown = joined(&[&files, &" files · ", &text_at(&d, "bytes")?]);
                let ends = chars::one_of(" ");
                let ends = |c| ends(c) || c == u32::from('·');
                let shown = chars::rstrip(chars::lstrip(shown.as_ref(), ends), ends);
                out.set_item("meta", Text::part(shown))?;
                let files = some(&d, "files")?.map_or_else(|| many(0), Ok)?;
                result("files", files)?;
            }
            "workspace_read" => {
                let Some(m) = PIECE.captures(&seen) else {
                    return Ok(());
                };
                let (total, start, end) = (read(py, &m[3])?, read(py, &m[1])?, read(py, &m[2])?);
                let shown = |n: &Any<'_>| -> PyResult<String> { Ok(thousands(n.str()?.to_str()?)) };
                if start.eq(0)? && end.ge(&total)? {
                    meta(&format!("{} characters", shown(&total)?))?;
                } else {
                    let (start, end, total) = (shown(&start)?, shown(&end)?, shown(&total)?);
                    meta(&format!("characters {start}–{end} of {total}"))?;
                }
                result("chars", end.sub(start)?)?;
            }
            "workspace_search" => {
                let Some(m) = MATCHING.captures(&seen) else {
                    meta("no matches")?;
                    return result("matches", many(0)?);
                };
                let n = read(py, &m[1])?;
                let word = if n.eq(1)? { "match" } else { "matches" };
                meta(&format!("{} {word}", n.str()?.to_str()?))?;
                result("matches", n)?;
            }
            "read_document" => {
                let line = String::from_utf8_lossy(first(said));
                if let Some(m) = OF_CHARACTERS.captures(&line) {
                    let all = read(py, &m[3])?;
                    return meta(&format!("{} characters", thousands(all.str()?.to_str()?)));
                }
                let rows = TABLE.captures(&line).map(|m| format!("{} rows", &m[1]));
                meta(&rows.unwrap_or_default())?;
            }
            "query_data" => {
                let m = ROWS.captures(&seen);
                let shown = m.as_ref().map(|m| format!("{} rows", &m[1]));
                meta(shown.as_deref().unwrap_or("tables listed"))?;
                result("rows", m.map_or_else(|| many(0), |m| read(py, &m[1]))?)?;
            }
            "inspect_archive" => {
                let m = IN_ARCHIVE.captures(&seen);
                meta(&m.map(|m| format!("{} entries", &m[1])).unwrap_or_default())?;
            }
            "list_entries" | "list_agents" | "list_machines" | "list_saved_agents" => {
                let d = whole()?;
                let mut rows = Some(d.clone());
                if let Some(d) = as_dict(&d) {
                    rows = None;
                    for name in ["entries", "machines", "agents"] {
                        rows = rows.map_or_else(|| some(&d, name), |had| Ok(Some(had)))?;
                    }
                }
                let n = rows.and_then(|r| r.cast::<PyList>().map(|r| r.len()).ok());
                let word = match tool {
                    "list_entries" => "entries",
                    "list_machines" => "machines",
                    _ => "agents",
                };
                let shown = n.filter(|n| *n > 0).map(|n| format!("{n} {word}"));
                meta(&shown.unwrap_or_default())?;
            }
            "read_entry" => {
                let Some(d) = as_dict(&whole()?) else {
                    return Ok(());
                };
                let name = self.safe(py, text_at(&d, "name")?.as_ref(), NAME_CHARS, true);
                if !name.is_empty() {
                    out.set_item("target", name)?;
                }
                let is = |which| -> PyResult<bool> {
                    Ok(d.get_item("installed")?.is_some_and(|v| is_bool(&v, which)))
                };
                meta(if is(true)? {
                    "installed here"
                } else if is(false)? {
                    "not installed here"
                } else {
                    ""
                })?;
            }
            "search_tools" => {
                let mut n = 0;
                let counted_in = |d: &Dict<'_>| -> PyResult<usize> {
                    some(d, "results")?.map_or(Ok(0), |found| found.len())
                };
                if let Some(d) = as_dict(&whole()?) {
                    n += counted_in(&d)?;
                    for need in items_at(&d, "needs")?.iter().filter_map(as_dict) {
                        n += counted_in(&need)?;
                    }
                }
                meta(&counted(n, "skill", "skills"))?;
                result("skills", many(n)?)?;
            }
            "check_fit" => {
                let d = object_in(py, said)?;
                if let Some(fits) = d.as_ref().and_then(as_dict).map(|d| d.get_item("fits")) {
                    match fits? {
                        Some(yes) if yes.is_truthy()? => meta("fits")?,
                        Some(_) => meta("does not fit")?,
                        None => {}
                    }
                }
            }
            "web_search" => {
                let d = object_in(py, after_first(said))?.as_ref().and_then(as_dict);
                let hits = d.map_or(Ok(None), |d| some(&d, "results"))?;
                let n = hits.as_ref().map_or(Ok(0), |hits| hits.len())?;
                meta(&counted(n, "result", "results"))?;
                let shown = PyList::empty(py);
                if let Some(hits) = &hits {
                    if hits.is_instance_of::<PyDict>() {
                        return Err(PyKeyError::new_err("results"));
                    }
                    for hit in hits.try_iter()?.take(WEB_RESULTS) {
                        let Some(hit) = as_dict(&hit?) else { continue };
                        let one = PyDict::new(py);
                        for (name, most) in [("title", TITLE_CHARS), ("site", SITE_CHARS)] {
                            let said = text_at(&hit, name)?;
                            one.set_item(name, self.safe(py, said.as_ref(), most, true))?;
                        }
                        shown.append(one)?;
                    }
                }
                out.set_item("results", shown)?;
                result("results", many(n)?)?;
            }
            "read_page" => {
                let d = object_in(py, after_first(said))?;
                if let Some(d) = d.as_ref().and_then(as_dict) {
                    let title = text_at(&d, "title")?;
                    let title = if title.is_empty() {
                        "1 page".into()
                    } else {
                        title
                    };
                    out.set_item("meta", self.safe(py, title.as_ref(), TITLE_CHARS, true))?;
                }
            }
            "find_library" => {
                let d = object_in(py, said)?;
                let found = d.as_ref().and_then(as_dict).map(|d| d.get_item("items"));
                if let Some(found) = found.transpose()?.flatten()
                    && let Ok(found) = found.cast::<PyList>()
                {
                    meta(&counted(found.len(), "item", "items"))?;
                }
            }
            "ask_questions" => meta("the plan waits for your answers")?,
            _ => {}
        }
        Ok(())
    }

    // Returns: The last of ``lines`` (each: whether it is an error's, its text) as they are shown. (Only what is shown is
    //   gone over for secrets: a command may print a hundred thousand lines.)
    fn last(&self, py: Python<'_>, lines: &[(bool, &[u8])]) -> Vec<Text> {
        let shown = lines[lines.len().saturating_sub(TAIL_LINES)..].iter();
        shown
            .map(|(error, line)| {
                let line = self.safe(py, line, LINE_CHARS, false);
                if *error { joined(&[&"!", &line]) } else { line }
            })
            .collect()
    }
}

// Returns: ``text`` without its private keys: gone over as one text, since none of a key's lines but the first and the last says
//   what it is.
fn without_keys(text: &[u8]) -> Cow<'_, [u8]> {
    private_key::without(text).map_or(Cow::Borrowed(text), |(new, _)| Cow::Owned(new))
}

// Returns: The end of a running command's output ``path`` (at most ``most`` bytes) without its private keys, also without one that
//   begins before it, and whether there is more before it.
fn end_without_keys(path: &Path, most: u64) -> (Vec<u8>, bool) {
    let (text, size) = end_of(path, most);
    let more = size > text.len() as u64;
    if !(more && private_key::may_be_amid(&text)) {
        return (without_keys(&text).into_owned(), more);
    }
    let (text, _) = end_of(path, most + private_key::MOST as u64);
    let text = without_keys(&text);
    let cut = text.len().saturating_sub(most as usize);
    let cut = cut
        + memchr::memchr(b'\n', &text[cut..])
            .filter(|_| cut > 0)
            .map_or(0, |i| i + 1);
    (text[cut..].to_vec(), more)
}

// Returns: The end of file ``path`` (at most ``most`` bytes; never through a link, only a plain file) as text, and its size;
//   nothing of one that cannot be read.
fn end_of(path: &Path, most: u64) -> (Vec<u8>, u64) {
    let read = || -> std::io::Result<(Vec<u8>, u64)> {
        let mut file = files::open(path)?;
        let about = file.metadata()?;
        if !about.is_file() {
            return Ok((Vec::new(), 0));
        }
        let size = about.len();
        file.seek(SeekFrom::Start(size.saturating_sub(most)))?;
        let mut data = Vec::new();
        file.take(most).read_to_end(&mut data)?;
        let mut text = String::from_utf8_lossy(&data).into_owned().into_bytes();
        // (The first line read may be cut.)
        if size > most
            && let Some(i) = memchr::memchr(b'\n', &text)
        {
            text.drain(..=i);
        }
        Ok((text, size))
    };
    read().unwrap_or_default()
}

#[pymethods]
impl Actions {
    #[new]
    fn new(redactor: Py<Redactor>) -> Self {
        Actions { redactor }
    }

    // Returns: ``text`` without secrets, its spaces folded where ``fold``, cut to ``limit`` characters with "…".
    #[pyo3(name = "safe", signature = (text, limit=ARG_CHARS, *, fold=true))]
    fn safe_text(&self, text: &Any<'_>, limit: usize, fold: bool) -> PyResult<Text> {
        if text.is_none() {
            return Ok(Text::default());
        }
        Ok(self.safe(text.py(), string(text)?.as_ref(), limit, fold))
    }

    // Returns: The first line of an answer, cut as ``safe`` cuts.
    fn first_line(&self, text: &Any<'_>, limit: usize) -> PyResult<Text> {
        let said = self::text(text)?;
        let said = without_keys(said.as_ref());
        let line = chars::lines(chars::strip(&said)).next();
        Ok(self.safe(text.py(), line.unwrap_or_default(), limit, true))
    }

    // Returns: What of a call's ``args`` to ``tool`` may be shown: each value in a few words, a path as the person reads it, a
    //   web address without what follows its path; of a text or a list that may not, how much it is ("text_chars"); nothing of
    //   one whose name says it is a secret.
    fn arguments<'py>(&self, tool: Text, args: &Any<'py>) -> PyResult<Dict<'py>> {
        let out = PyDict::new(args.py());
        let Some(args) = as_dict(args) else {
            return Ok(out);
        };
        let listed = SAFE.iter().find(|(name, _)| tool.is(name)).map(|x| x.1);
        for (name, value) in args {
            let key = string(&name)?;
            if redaction::secret_key(key.as_ref())? {
                continue;
            }
            if listed.unwrap_or(&GENERIC).iter().any(|k| key.is(k)) {
                self.argument(&out, &name, &value, listed.is_some())?;
            } else if let Ok(said) = value.cast::<PyString>() {
                out.set_item(joined(&[&key, &"_chars"]), said.len()?)?;
            } else if value.is_instance_of::<PyList>() || value.is_instance_of::<PyDict>() {
                out.set_item(joined(&[&key, &"_count"]), value.len()?)?;
            }
        }
        Ok(out)
    }

    // Returns: What the answer ``text`` to a call of ``tool`` says, in a few words and counts; {} for a failure's, and what
    //   could be read of one that is not as its tool gives it.
    fn result<'py>(
        &self,
        py: Python<'py>,
        tool: Text,
        text: Text,
        error: bool,
    ) -> PyResult<Dict<'py>> {
        let out = PyDict::new(py);
        if error {
            return Ok(out);
        }
        match self.answer(tool.plain().unwrap_or_default(), text.as_ref(), &out) {
            Err(e)
                if !(e.is_instance_of::<PyValueError>(py)
                    || e.is_instance_of::<PyTypeError>(py)
                    || e.is_instance_of::<PyAttributeError>(py)
                    || e.is_instance_of::<PyKeyError>(py)) =>
            {
                Err(e)
            }
            _ => Ok(out),
        }
    }

    // Returns: A finished command's last lines from its answer ``stdout`` and ``stderr`` (each the start of its output) and, when
    //   the whole of it was kept, that file's end ``saved``: {"lines", "total", "more"}.
    #[pyo3(signature = (stdout, stderr, saved, total=None))]
    fn tail<'py>(
        &self,
        stdout: &Any<'py>,
        stderr: &Any<'py>,
        saved: &Any<'py>,
        total: Option<Any<'py>>,
    ) -> PyResult<Dict<'py>> {
        let py = stdout.py();
        let (stdout, stderr, saved) = (text(stdout)?, text(stderr)?, text(saved)?);
        let body = if saved.is_empty() { &stdout } else { &saved };
        // (The kept file holds its errors, after a line that says so.)
        let errors = if saved.contains(ERRORS_AFTER) {
            &[]
        } else {
            stderr.as_ref()
        };
        let said = [body.as_ref(), errors].map(without_keys);
        let mut lines: Vec<_> = chars::lines(&said[0]).map(|x| (false, x)).collect();
        lines.extend(chars::lines(&said[1]).map(|x| (true, x)));
        // (How many lines were a key's, which is one now.)
        let mut hidden = 0;
        for (was, is) in [body.as_ref(), errors].into_iter().zip(&said) {
            if private_key::is_named(was) {
                hidden += chars::lines(was).count() - chars::lines(is).count();
            }
        }
        let mut shown = self.last(py, &lines);
        let total = match total {
            Some(total) => total,
            None => (lines.len() + hidden).into_pyobject(py)?.into_any(),
        };
        let mut more = total.gt(shown.len() + hidden)?;
        let mut long: usize = shown.iter().map(|x| chars::len(x.as_ref()) + 1).sum();
        let mut gone = 0;
        while gone < shown.len() && long > TAIL_CHARS {
            long -= chars::len(shown[gone].as_ref()) + 1;
            gone += 1;
            more = true;
        }
        shown.drain(..gone);
        let out = PyDict::new(py);
        out.set_item("lines", shown)?;
        out.set_item("total", total)?;
        if more {
            out.set_item("more", true)?;
        }
        Ok(out)
    }

    // Returns: The last lines of a command still running, from its worker's folder ``scratch`` (stdout.txt, stderr.txt):
    //   {"lines", "more", "running"}.
    fn running_tail<'py>(
        &self,
        py: Python<'py>,
        scratch: std::path::PathBuf,
    ) -> PyResult<Dict<'py>> {
        let ends = py.detach(|| {
            ["stdout.txt", "stderr.txt"]
                .map(|name| end_without_keys(&scratch.join(name), 2 * TAIL_CHARS as u64))
        });
        let mut lines = Vec::new();
        let mut more = false;
        for (i, (text, before)) in ends.iter().enumerate() {
            more |= before;
            lines.extend(chars::lines(text).map(|x| (i == 1, x)));
        }
        let out = PyDict::new(py);
        out.set_item("lines", self.last(py, &lines))?;
        out.set_item("more", more || lines.len() > TAIL_LINES)?;
        out.set_item("running", true)?;
        Ok(out)
    }

    // Returns: (the change of workspace file ``path`` from what ``was_is`` has first (None: it was new) to its second (None: deleted) as the page shows
    //   a patch's file (host/deliverables.rs), with at most ``shown`` lines ("cut" says how many more); the whole of it as
    //   text, at most ``most`` characters).
    // ``of_patch``: the most files and lines of one that a patch is read for.
    fn diff<'py>(
        &self,
        py: Python<'py>,
        path: Text,
        was_is: (Option<Text>, Option<Text>),
        shown: usize,
        most: usize,
        of_patch: (usize, usize),
    ) -> PyResult<(Any<'py>, Text)> {
        let (old, new) = was_is;
        let mut whole = joined(&[&"diff --git a/", &path, &" b/", &path]);
        if old.is_none() {
            whole.push("\nnew file mode 100600");
        } else if new.is_none() {
            whole.push("\ndeleted file mode 100600");
        }
        let name = |side: &str, there: bool| {
            if there {
                joined(&[&side, &path])
            } else {
                "/dev/null".into()
            }
        };
        let (from, to) = (name("a/", old.is_some()), name("b/", new.is_some()));
        let (old, new) = (old.unwrap_or_default(), new.unwrap_or_default());
        // (A change inside a private key shows neither its first line nor its last: both files say which lines are one's.)
        let keys = [&old, &new].map(|text| private_key::lines(text.as_ref()));
        for line in
            py.detach(|| text_diff::unified(old.as_ref(), new.as_ref(), &from, &to, 3, &keys))
        {
            whole.push("\n");
            whole.push(line);
        }
        let whole = self.safe(py, whole.as_ref(), most, false);
        let files = host::deliverables::read(py, whole.as_ref(), of_patch.0, of_patch.1)?;
        let file = files.get_item(0)?.cast_into::<PyDict>()?;
        file.del_item("old_path")?;
        let mut cut: usize = file.get_item("cut")?.map_or(Ok(0), |n| n.extract())?;
        let (mut had, hunks) = (0, PyList::empty(py));
        for hunk in items_at(&file, "hunks")? {
            let hunk = hunk.cast_into::<PyDict>()?;
            let lines = hunk
                .get_item("lines")?
                .expect("its lines")
                .cast_into::<PyList>()?;
            let keep = lines.len().min(shown - had);
            cut += lines.len() - keep;
            had += keep;
            if keep > 0 || (had < shown && lines.is_empty()) {
                hunk.set_item("lines", lines.get_slice(0, keep))?;
                hunks.append(hunk)?;
            }
        }
        file.set_item("hunks", hunks)?;
        file.set_item("cut", cut)?;
        file.set_item("path", Text::part(&self.clean(py, path.as_ref())))?;
        Ok((file.into_any(), whole))
    }
}

// Returns: What a call to ``tool`` acts on, in a few words, from what may be shown of its arguments.
fn target<'py>(tool: &str, a: &Dict<'py>) -> PyResult<Any<'py>> {
    let py = a.py();
    let given = |text: Text| -> PyResult<Any<'py>> { Ok(text.into_pyobject(py)?.into_any()) };
    let plain = |text: &str| given(text.into());
    // (A value as it is, or these words.)
    let own = |name: &str, other: &str| some(a, name)?.map_or_else(|| plain(other), Ok);
    let word = |name: &str, other: &str| -> PyResult<Any<'py>> {
        match some(a, name)? {
            Some(v) => given(string(&v)?),
            None => plain(other),
        }
    };
    let in_quotes = |name: &str| -> PyResult<Text> { Ok(quoted(&text_at(a, name)?)) };
    let how_many = |name: &str, one: &str| -> PyResult<Any<'py>> {
        match some(a, name)? {
            None => plain(&format!("{one}s")),
            Some(n) => {
                let end = if n.eq(1)? { "" } else { "s" };
                given(joined(&[&string(&n)?, &" ", &one, &end]))
            }
        }
    };
    match tool {
        "workspace_list" => own("path", "the workspace"),
        "workspace_read" | "workspace_write" | "workspace_edit" | "workspace_delete"
        | "workspace_extract" | "read_document" | "inspect_archive" => own("path", ""),
        "workspace_search" => given(in_quotes("text")?),
        "workspace_copy_in" => match (some(a, "attachment")?, some(a, "item")?) {
            (Some(attachment), _) => Ok(attachment),
            (None, Some(item)) => given(joined(&[&"Library item ", &cut(&string(&item)?, 12)])),
            _ => plain("a file"),
        },
        "workspace_run" => own("command", ""),
        "workspace_give" => given(all_of(a.get_item("paths")?, ", ", true)?),
        "query_data" => {
            let all = all_of(a.get_item("sources")?, ", ", true)?;
            given(if all.is_empty() { "data".into() } else { all })
        }
        // (A search per need: the needs, one after another.)
        "search_tools" if some(a, "needs")?.is_some() => {
            let mut all = Text::default();
            for need in items_at(a, "needs")? {
                if need.is_truthy()? {
                    if !all.is_empty() {
                        all.push("; ");
                    }
                    all.push(string(&need)?);
                }
            }
            given(cut(&all, ARG_CHARS))
        }
        "search_tools" | "web_search" | "search_memory" => given(in_quotes("query")?),
        "read_entry" => word("id", ""),
        "compare_entries" => given(all_of(a.get_item("entries")?, ", ", false)?),
        "wait_install" => match some(a, "name")? {
            Some(name) => given(string(&name)?),
            None => word("entry", ""),
        },
        "model_switch" => {
            let mut all = joined(&[&text_at(a, "from")?, &" → ", &text_at(a, "to")?]);
            if let Some(why) = some(a, "why")? {
                all.push(" · ");
                all.push(string(&why)?);
            }
            given(all)
        }
        "use_custom_entry" => word("tool", ""),
        "check_fit" => {
            given(joined(&[&text_at(a, "entry")?, &" on ", &text_at(a, "machine")?]).trimmed())
        }
        "list_entries" => plain("catalog entries"),
        "list_agents" => plain("agents in the catalog"),
        "list_saved_agents" => plain("your saved agents"),
        "list_machines" => plain("machines"),
        "find_library" => match (in_quotes("words")?, some(a, "attach")?) {
            (words, _) if !words.is_empty() => given(words),
            (_, Some(item)) => given(joined(&[&"item ", &cut(&string(&item)?, 12)])),
            _ => plain("your Library"),
        },
        "read_page" => own("url", ""),
        "research_report" => given(in_quotes("question")?),
        "invite_guest" => word("guest", "a guest"),
        "propose_task" => word("title", "a plan"),
        "suggest_new_chat" => word("title", "another goal"),
        "schedule_workflow" => word("when", "a workflow"),
        "propose_agent" => word("name", "an agent"),
        "give_verdict" => word("verdict", "its verdict"),
        "ask_helpers" => how_many("helpers_count", "helper"),
        "ask_questions" => how_many("questions_count", "question"),
        _ => {
            for name in ["path", "query", "id", "name"] {
                if let Some(v) = some(a, name)? {
                    return given(string(&v)?);
                }
            }
            plain("")
        }
    }
}

// What harness/haskap_agents/activity.py calls.
#[pymodule(name = "actions")]
pub mod part {
    use super::*;

    #[pymodule_export]
    use super::Actions;

    // Returns: What tool ``tool`` is, for the page: (kind, group).
    #[pyfunction]
    fn kind(tool: Text) -> (&'static str, &'static str) {
        let found = KINDS.iter().find(|(name, ..)| tool.is(name));
        found.map_or(("tool", ""), |(_, kind, group)| (kind, group))
    }

    #[pyfunction]
    fn target<'py>(tool: Text, args: &Dict<'py>) -> PyResult<Any<'py>> {
        super::target(tool.plain().unwrap_or_default(), args)
    }

    // Returns: The end of file ``path`` as text (at most ``most`` bytes; never through a link, only a plain file); "" for one
    //   that cannot be read.
    #[pyfunction]
    fn end_of(py: Python<'_>, path: std::path::PathBuf, most: u64) -> Text {
        Text::part(&py.detach(|| super::end_of(&path, most)).0)
    }
}
