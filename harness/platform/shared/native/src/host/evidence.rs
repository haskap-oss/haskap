// harness/platform/shared/native/src/host/evidence.rs
// Purpose: Whether what an agent asked for by its tool calls, or what Haskap's own guards saw run, names a project: read
//   from the agent's record of events and the guards' records a line at a time.
// Used by: lib.rs (harness/host/evidence.py, whose header says what is told from it).

use std::fs::File;
use std::io::{BufRead, BufReader, Read, Seek, SeekFrom};
use std::path::Path;

use pyo3::exceptions::{PyRecursionError, PyValueError};
use pyo3::prelude::*;

use crate::chars;
use crate::py::Text;
use crate::sre::{self, IGNORECASE, Regex, pattern};
use crate::val::{self, Val, text_of};

// What an event of a tool being called is named.
pattern!(
    CALL,
    r"tool[_\-. ]?(?:use|call|execution)|function[_-]?call|command[_-]?execution",
    IGNORECASE
);
pattern!(
    RESULT,
    r"result|output|response|complete|end$|finish",
    IGNORECASE
);
// The keys of a tool call that hold what came back, not what was asked.
const BACK: [&str; 10] = [
    "output",
    "result",
    "results",
    "response",
    "content",
    "aggregated_output",
    "stdout",
    "stderr",
    "error",
    "metadata",
];
// The keys of an event that hold no call made now.
const APART: [&str; 5] = ["output", "result", "tools", "mcp_servers", "skills"];
// How deep a call is looked for in an event, and a text in a call.
const DEEP: usize = 8;

// Adds every text in ``v``, but for what a tool gave back, to ``out``, a line each.
fn texts(v: &Val, depth: usize, out: &mut Vec<u8>) {
    match v {
        Val::Str(text) => {
            out.extend_from_slice(text.as_ref());
            out.push(b'\n');
        }
        Val::Dict(d) if depth <= DEEP => {
            for (k, x) in d.iter().filter(|(k, _)| !BACK.iter().any(|b| k.is(b))) {
                let _ = k;
                texts(x, depth + 1, out);
            }
        }
        Val::List(all) if depth <= DEEP => all.iter().for_each(|x| texts(x, depth + 1, out)),
        _ => {}
    }
}

// Returns: Every text in ``v``, but for what a tool gave back, a line each.
fn said(v: &Val) -> Vec<u8> {
    let mut out = Vec::new();
    texts(v, 0, &mut out);
    out.pop();
    out
}

// Hands ``each`` what every tool call in event ``e`` asked (its name and arguments, as one text).
fn calls(e: &Val, depth: usize, each: &mut impl FnMut(&[u8])) -> PyResult<()> {
    if depth > DEEP {
        return Ok(());
    }
    if let Some(all) = e.list() {
        return all.iter().try_for_each(|x| calls(x, depth + 1, each));
    }
    let Some(event) = e.dict() else {
        return Ok(());
    };
    let named = ["type", "event", "kind"]
        .iter()
        .find_map(|k| e.get(k).filter(|v| v.truthy()));
    let kind = named.map_or(Ok(Text::default()), text_of)?;
    let made = e
        .get("function")
        .is_some_and(|f| f.dict().is_some() && f.get("arguments").is_some());
    if CALL.is_in(kind.as_ref()) && !RESULT.is_in(kind.as_ref()) || made {
        each(&said(e));
        return Ok(());
    }
    let inside = event.iter().filter(|(k, _)| !APART.iter().any(|a| k.is(a)));
    for (_, v) in inside {
        calls(v, depth + 1, each)?;
    }
    Ok(())
}

// Returns: What finds one of ``names`` as a word of its own, whatever its case; None for no names. Errors: ValueError for one
//   that cannot be looked for.
fn finder(names: &[String]) -> PyResult<Option<Regex>> {
    if names.is_empty() {
        return Ok(None);
    }
    let any: Vec<_> = names.iter().map(|n| sre::escape(n)).collect();
    let find = format!(r"(?<![\w-])(?:{})(?![\w-])", any.join("|"));
    Regex::new(&find, IGNORECASE)
        .map(Some)
        .map_err(PyValueError::new_err)
}

// What the record of an agent's events tells: how many tool calls it has, whether it holds turns of the agent's, whether one
//   of its calls names what was looked for.
type Told = (usize, bool, bool);

// Reads an agent's record ``path``, none longer than ``most`` bytes; one that cannot be read tells nothing.
fn tool_calls(path: &Path, names: &[String], most: u64) -> PyResult<Told> {
    let find = finder(names)?;
    let about = path.metadata();
    if path.is_symlink() || !about.is_ok_and(|a| a.len() <= most) {
        return Ok((0, false, false));
    }
    let Ok(file) = File::open(path) else {
        return Ok((0, false, false));
    };
    let (mut file, mut data) = (BufReader::with_capacity(1 << 18, file), Vec::new());
    let (mut n, mut turns, mut named) = (0, false, false);
    loop {
        data.clear();
        match file.read_until(b'\n', &mut data) {
            Err(_) => return Ok((0, false, false)),
            Ok(0) => return Ok((n, turns, named)),
            Ok(_) => {}
        }
        let text = String::from_utf8_lossy(&data);
        // (Python's text files end a line at \r too.)
        for line in text.split(['\n', '\r']) {
            let e = match val::loaded(line.as_bytes()) {
                Ok(Some(e @ Val::Dict(_))) => e,
                Err(e) if !Python::attach(|py| e.is_instance_of::<PyRecursionError>(py)) => {
                    return Err(e);
                }
                _ => continue,
            };
            let is = |any: &[&str]| e.get("type").is_some_and(|t| any.iter().any(|a| t.is(a)));
            if is(&["system", "init", "session"]) {
                continue;
            }
            let was = n;
            calls(&e, 0, &mut |asked| {
                n += 1;
                named = named || find.as_ref().is_some_and(|f| f.is_in(asked));
            })?;
            turns = turns
                || n > was
                || chars::has(chars::cut(line.as_bytes(), 4000), "assistant")
                || is(&["text", "result", "message"]);
        }
    }
}

// Returns: Whether a guard's record ``path`` names one of ``names`` from byte ``start`` on, in the ``most`` bytes read of it.
//   One that cannot be read names none.
fn guarded(path: &Path, names: &[String], start: u64, most: u64) -> PyResult<bool> {
    let Some(find) = finder(names)? else {
        return Ok(false);
    };
    let mut data = Vec::new();
    let read = File::open(path).and_then(|mut f| {
        f.seek(SeekFrom::Start(start))?;
        f.take(most).read_to_end(&mut data)
    });
    if read.is_err() {
        return Ok(false);
    }
    for line in chars::lines(String::from_utf8_lossy(&data).as_bytes()) {
        if let Some(row) = val::loaded(line)?
            && find.is_in(&said(&row))
        {
            return Ok(true);
        }
    }
    Ok(false)
}

#[pymodule(name = "evidence")]
pub mod part {
    use super::*;
    use std::path::PathBuf;

    #[pyfunction]
    fn tool_calls(py: Python<'_>, path: PathBuf, names: Vec<String>, most: u64) -> PyResult<Told> {
        py.detach(|| super::tool_calls(&path, &names, most))
    }

    #[pyfunction]
    fn guarded(
        py: Python<'_>,
        path: PathBuf,
        names: Vec<String>,
        start: u64,
        most: u64,
    ) -> PyResult<bool> {
        py.detach(|| super::guarded(&path, &names, start, most))
    }
}

#[cfg(test)]
mod tests {
    #[test]
    fn every_pattern_is_one_that_is_read() {
        assert!(super::CALL.is_in(b"tool_use") && !super::RESULT.is_in(b"tool_use"));
    }
}
