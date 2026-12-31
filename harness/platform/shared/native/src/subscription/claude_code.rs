// harness/platform/shared/native/src/subscription/claude_code.rs
// Purpose: What Haskap looks for in Claude Code's own files and requests: whether a relayed request has Claude Code's own
//   shape, whether a session has an answer yet, and whether a sandbox still has a process.
// Used by: harness/subscription/{claude_code,claude_relay}.py, through harness/platform/shared/native/src/lib.rs.

use std::io::Read;
use std::path::PathBuf;

use pyo3::exceptions::{PyRecursionError, PyValueError};
use pyo3::prelude::*;

use crate::py::Text;
use crate::subscription::byte_lines;
use crate::val::{Val, loaded_bytes, text_of};

// How much of a session's record is looked through for its first answer.
const RECORD_READ: u64 = 4_000_000;

// Returns: Whether system prompt ``system`` opens with one of ``openings``: itself, or its first block's text.
fn opens_with(system: Option<&Val>, openings: &[Text]) -> PyResult<bool> {
    let first = match system {
        Some(Val::Str(text)) => text.clone(),
        Some(Val::List(blocks)) => match blocks.first() {
            Some(Val::Dict(block)) => match crate::val::get(block, "text") {
                Some(text) if text.truthy() => text_of(text)?,
                _ => Text::default(),
            },
            _ => return Ok(false),
        },
        _ => return Ok(false),
    };
    Ok(openings
        .iter()
        .any(|o| first.as_ref().starts_with(o.as_ref())))
}

// Returns: What of a relayed request's ``body`` is not Claude Code's own: "json" (it is no JSON), "names" (no model or
//   no messages), "system" (its system prompt opens with none of ``openings``, which None leaves unasked), or "".
#[pyfunction]
fn request_fault(
    py: Python<'_>,
    body: &[u8],
    openings: Option<Vec<Text>>,
) -> PyResult<&'static str> {
    let read = py.detach(|| loaded_bytes(if body.is_empty() { b"{}" } else { body }));
    let doc = match read {
        Ok(Some(doc)) => doc,
        Ok(None) => return Ok("json"),
        Err(e)
            if e.is_instance_of::<PyRecursionError>(py) || e.is_instance_of::<PyValueError>(py) =>
        {
            return Ok("json");
        }
        Err(e) => return Err(e),
    };
    if doc.get("model").and_then(Val::text).is_none()
        || doc.get("messages").and_then(Val::list).is_none()
    {
        return Ok("names");
    }
    match openings {
        Some(openings) if !opens_with(doc.get("system"), &openings)? => Ok("system"),
        _ => Ok(""),
    }
}

// Returns: Whether the session record at ``path`` holds an answer of Claude's; False for one that cannot be read,
//   a link and a pipe (a run writes there).
#[pyfunction]
fn has_answer(py: Python<'_>, path: PathBuf) -> bool {
    py.detach(|| {
        let mut raw = Vec::new();
        let read = crate::files::open(&path).and_then(|f| {
            if !f.metadata()?.is_file() {
                return Err(std::io::ErrorKind::InvalidInput.into());
            }
            f.take(RECORD_READ).read_to_end(&mut raw)
        });
        read.is_ok()
            && byte_lines(&raw).any(|line| {
                memchr::memmem::find(line, b"\"assistant\"").is_some()
                    && loaded_bytes(line)
                        .ok()
                        .flatten()
                        .and_then(|row| row.get("type").map(|kind| kind.is("assistant")))
                        .unwrap_or(false)
            })
    })
}

// Returns: Whether a process of this computer is in pid namespace ``ns``; True when that cannot be told.
#[pyfunction]
fn namespace_alive(py: Python<'_>, ns: &str) -> bool {
    py.detach(|| {
        let Ok(all) = std::fs::read_dir("/proc") else {
            return true;
        };
        all.flatten().any(|entry| {
            let name = entry.file_name();
            name.to_str()
                .is_some_and(|n| n.bytes().all(|b| b.is_ascii_digit()))
                && std::fs::read_link(entry.path().join("ns/pid"))
                    .is_ok_and(|link| link.as_os_str() == ns)
        })
    })
}

// What harness/subscription/{claude_code,claude_relay}.py call.
#[pymodule(name = "claude_code")]
pub mod part {
    #[pymodule_export]
    use super::{has_answer, namespace_alive, request_fault};
}
