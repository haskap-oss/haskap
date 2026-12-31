// harness/platform/shared/native/src/subscription/answer_text.rs
// Purpose: Takes a role's JSON answer out of a final message with words around it, only when it is unambiguous
//   (harness/subscription/answer_text.py says when that is).
// Used by: harness/subscription/answer_text.py, through harness/platform/shared/native/src/lib.rs;
//   subscription/kimi_runtime.rs.

use std::ops::Range;
use std::sync::LazyLock;

use pyo3::exceptions::PyValueError;
use pyo3::prelude::*;
use pyo3::sync::PyOnceLock;
use pyo3::types::{IntoPyDict, PyDict};
use regex::Regex;

use crate::data::Any;
use crate::py::{Text, is_space, loads};
use crate::subscription::{any_case, pattern, soft, strip};

// A fenced block: its tag (a language, or none) and its text.
static FENCE: LazyLock<Regex> = LazyLock::new(|| {
    pattern(r"(?ms)^[ \t]*```([A-Za-z0-9_+.-]*)[ \t]*\r?\n(.*?)\r?\n[ \t]*```[ \t]*$")
});
// Words that present what follows as an example, not as the answer. ("e.g." ends a word only before a letter.)
static EXAMPLE: LazyLock<Regex> = LazyLock::new(|| {
    let words = any_case(
        "for example|for instance|example|such as|something like|like this|sample|template|\
         would look like|placeholder",
    );
    pattern(&format!(r"<(?:{words}>|(?i:e\.g\.)[\p{{L}}\p{{N}}_])"))
});
// What may follow the answer: a short remark, with no code and no other JSON.
const AFTER_CHARS: usize = 300;
// How much of the words before the answer is read for an example's words: the end of its last paragraph.
const BEFORE_CHARS: usize = 200;

// The answer as written with the words before and after it, or (last) why there is none.
type Found = (Text, Text, Text, String);

// One JSON text of the message: where it stands and what it holds.
struct Block<'py> {
    at: Range<usize>,
    answer: Range<usize>,
    value: Any<'py>,
}

fn why(text: impl Into<String>) -> PyResult<Found> {
    Ok((
        Text::default(),
        Text::default(),
        Text::default(),
        text.into(),
    ))
}

// Returns: ``value`` as JSON with its keys in order: two values equal but for the order of their keys give the same.
fn ordered(value: &Any<'_>) -> PyResult<Text> {
    static DUMPS: PyOnceLock<Py<PyAny>> = PyOnceLock::new();
    let py = value.py();
    let how = [("sort_keys", true)].into_py_dict(py)?;
    DUMPS
        .import(py, "json", "dumps")?
        .call((value,), Some(&how))?
        .extract()
}

// Returns: The JSON value ``text`` begins with and where it ends (in bytes), None when it is none.
fn value_at<'py>(py: Python<'py>, text: Text) -> PyResult<Option<(Any<'py>, usize)>> {
    static DECODER: PyOnceLock<Py<PyAny>> = PyOnceLock::new();
    let decoder = DECODER.get_or_try_init(py, || {
        Ok::<_, PyErr>(py.import("json")?.getattr("JSONDecoder")?.call0()?.unbind())
    })?;
    match decoder.bind(py).call_method1("raw_decode", (&text,)) {
        Ok(read) => {
            let (value, chars): (Any<'py>, usize) = read.extract()?;
            Ok(Some((
                value,
                crate::subscription::first(&text, chars).as_ref().len(),
            )))
        }
        Err(e) if e.is_instance_of::<PyValueError>(py) => Ok(None),
        Err(e) => Err(e),
    }
}

#[pyfunction]
pub fn find(py: Python<'_>, text: Text) -> PyResult<Found> {
    let read = soft(&text);
    let part = |at: Range<usize>| Text::part(&text.as_ref()[at]);
    let mut blocks: Vec<Block<'_>> = Vec::new();
    let mut fenced: Vec<Range<usize>> = Vec::new();
    for m in FENCE.captures_iter(&read) {
        let (Some(all), Some(tag), Some(body)) = (m.get(0), m.get(1), m.get(2)) else {
            continue;
        };
        fenced.push(all.range());
        let tag = tag.as_str().to_ascii_lowercase();
        let object = body.as_str().trim_start_matches(is_space).starts_with('{');
        if !(tag == "json" || tag.is_empty() && object) {
            continue; // code of another kind, not an answer
        }
        let value = match loads(part(body.range()).into_pyobject(py)?.as_any()) {
            Ok(value) => value,
            Err(e) if e.is_instance_of::<PyValueError>(py) => {
                return why("a JSON block in it does not parse");
            }
            Err(e) => return Err(e),
        };
        blocks.push(Block {
            at: all.range(),
            answer: body.range(),
            value,
        });
    }
    // An object written straight into the message: a line that begins with "{".
    let lines = std::iter::once(0).chain(read.match_indices('\n').map(|(at, _)| at + 1));
    for at in lines.filter(|at| read[*at..].starts_with('{')) {
        if fenced.iter().any(|f| f.contains(&at)) || blocks.iter().any(|b| b.at.contains(&at)) {
            continue;
        }
        let Some((value, long)) = value_at(py, part(at..read.len()))? else {
            return why("a JSON object in it does not parse");
        };
        let end = at + long;
        let rest = read[end..].split('\n').next().unwrap_or_default();
        if !rest.trim_matches(is_space).is_empty() {
            continue; // words go on after it on its line: part of a sentence
        }
        blocks.push(Block {
            at: at..end,
            answer: at..end,
            value,
        });
    }
    let mut objects: Vec<&Block<'_>> = blocks
        .iter()
        .filter(|b| b.value.is_instance_of::<PyDict>())
        .collect();
    objects.sort_by_key(|b| b.at.start);
    let (Some(earliest), Some(last)) = (objects.first(), objects.last()) else {
        return why("no JSON object stands on its own in it");
    };
    if objects.len() > 1 {
        let same = ordered(&last.value)?;
        for one in &objects {
            if ordered(&one.value)? != same {
                return why(format!("it holds {} different JSON objects", objects.len()));
            }
        }
    }
    if blocks.iter().any(|b| b.at.start > last.at.start) {
        return why("other JSON follows the answer");
    }
    let after = read[last.at.end..].trim_matches(is_space);
    if after.chars().count() > AFTER_CHARS || after.contains("```") || after.contains('{') {
        return why("more than a short remark follows the JSON");
    }
    let lead = read[..earliest.at.start].trim_end_matches(is_space);
    let lead = lead.rsplit("\n\n").next().unwrap_or_default();
    let from = lead.char_indices().rev().nth(BEFORE_CHARS - 1);
    if EXAMPLE.is_match(&lead[from.map_or(0, |(at, _)| at)..]) {
        return why("the words before the JSON give it as an example");
    }
    let answer = part(last.answer.clone());
    // (A fenced one is given without the space around it.)
    let answer = if last.at == last.answer {
        answer
    } else {
        strip(&answer)
    };
    Ok((
        answer,
        strip(&part(0..last.at.start)),
        strip(&part(last.at.end..read.len())),
        String::new(),
    ))
}

// What harness/subscription/answer_text.py calls.
#[pymodule(name = "answer_text")]
pub mod part {
    #[pymodule_export]
    use super::find;
}
