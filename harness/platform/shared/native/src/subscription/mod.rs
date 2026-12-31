// harness/platform/shared/native/src/subscription/mod.rs
// Purpose: How Haskap runs the plan clients, in Rust: one file for each Python module of harness/subscription
//   whose rules are here, and what those files share.
// Used by: harness/platform/shared/native/src/lib.rs.

pub mod answer_text;
pub mod classify;
pub mod claude_runtime;
pub mod codex_runtime;
pub mod draft_text;
pub mod idle_bound;
pub mod kimi_runtime;
pub mod schema;
pub mod search_cap;
pub mod search_gate;

use std::borrow::Cow;
use std::marker::PhantomData;
use std::time::Duration;

use pyo3::prelude::*;
use pyo3::types::{PyBool, PyDict, PyFloat, PyInt, PyString};
use regex::Regex;
use serde::de::value::MapAccessDeserializer;
use serde::de::{MapAccess, Visitor};
use serde::{Deserialize, Deserializer};

use crate::data::{Any, Dict, as_dict, is};
use crate::py::{Text, get, is_space};

// A text of the given pieces, put together.
macro_rules! say {
    ($($piece:expr),* $(,)?) => {{
        let mut said = $crate::py::Text::default();
        $(said.push($piece);)*
        said
    }};
}
pub(crate) use say;

// Returns: ``text`` with each half of an emoji in it as the replacement character, which is as long: a place
//   found in it is the same place in ``text``.
pub fn soft(text: &Text) -> Cow<'_, str> {
    let raw = text.as_ref();
    if let Ok(sound) = std::str::from_utf8(raw) {
        return Cow::Borrowed(sound);
    }
    let mut out = raw.to_vec();
    for at in 0..out.len().saturating_sub(2) {
        // (Only half of a pair has these two bytes at a character's start.)
        if out[at] == 0xED && out[at + 1] >= 0xA0 {
            out[at..at + 3].copy_from_slice("\u{fffd}".as_bytes());
        }
    }
    Cow::Owned(String::from_utf8_lossy(&out).into_owned())
}

// Returns: ``text.strip()``.
pub fn strip(text: &Text) -> Text {
    let all = soft(text);
    let from = all.len() - all.trim_start_matches(is_space).len();
    let to = all.trim_end_matches(is_space).len();
    Text::part(&text.as_ref()[from..to.max(from)])
}

// Returns: ``text[:n]``.
pub fn first(text: &Text, n: usize) -> Text {
    let raw = text.as_ref();
    if raw.len() <= n {
        return text.clone();
    }
    let ends = raw
        .iter()
        .enumerate()
        .filter(|(_, b)| **b & 0xC0 != 0x80)
        .nth(n);
    Text::part(&raw[..ends.map_or(raw.len(), |(at, _)| at)])
}

// Returns: A pattern as Python's ``re`` reads it with its IGNORECASE: ``i`` stands there for the dotless and
//   the dotted one too, ``\b`` and ``\w`` know letters, digits and ``_``, and ``\s`` the four separators below a
//   space. (Write ``<`` and ``>`` for the edge of a word before and after one: a character of its own here.)
pub fn pattern(python: &str) -> Regex {
    let made = python
        .replace("\\s", "[\\s\\x1c-\\x1f]")
        .replace('<', "(?:^|[^\\p{L}\\p{N}_])")
        .replace('>', "(?:[^\\p{L}\\p{N}_]|$)");
    Regex::new(&made).expect("a pattern of this library")
}

// Returns: ``words`` with each ``i`` as what Python's IGNORECASE takes for one.
pub fn any_case(words: &str) -> String {
    format!("(?i:{})", words.replace(['i', 'I'], "[iıİ]"))
}

// Returns: ``float(value)``. Errors: Python's own.
pub fn float(value: &Any<'_>) -> PyResult<f64> {
    if let Ok(value) = value.cast_exact::<PyFloat>() {
        return Ok(value.value());
    }
    value.py().get_type::<PyFloat>().call1((value,))?.extract()
}

// Returns: Whether ``value`` is a number to Python (True and False are).
pub fn is_number(value: &Any<'_>) -> bool {
    value.is_instance_of::<PyInt>() || value.is_instance_of::<PyFloat>()
}

// Returns: Whether ``value`` is True or False.
pub fn is_flag(value: &Any<'_>) -> bool {
    value.is_instance_of::<PyBool>()
}

// Returns: Key ``key`` of ``held`` when it is a dict.
pub fn dict_at<'py>(held: &Any<'py>, key: &str) -> PyResult<Option<Dict<'py>>> {
    Ok(as_dict(&get(held, key)?))
}

// Returns: ``value or {}``.
pub fn or_empty<'py>(value: Any<'py>) -> PyResult<Any<'py>> {
    if value.is_truthy()? {
        Ok(value)
    } else {
        Ok(PyDict::new(value.py()).into_any())
    }
}

// Returns: Text ``text`` as Python's.
pub fn word<'py>(py: Python<'py>, text: &str) -> Any<'py> {
    PyString::new(py, text).into_any()
}

// Returns: ``value`` when it is no False, None, 0 or empty one, else ``other``.
pub fn or_else<'py>(value: Any<'py>, other: Any<'py>) -> PyResult<Any<'py>> {
    Ok(if value.is_truthy()? { value } else { other })
}

// Returns: What ``name`` of Haskap's Python module ``module`` is now.
pub fn haskaps<'py>(py: Python<'py>, module: &str, name: &str) -> PyResult<Any<'py>> {
    py.import(module)?.getattr(name)
}

// Returns: ``text.splitlines()``.
pub fn split_lines(text: &str) -> Vec<&str> {
    let mut out = Vec::new();
    let mut from = 0;
    let mut marks = text.char_indices().peekable();
    while let Some((at, c)) = marks.next() {
        let mut end = at + c.len_utf8();
        match c {
            '\r' if marks.peek().is_some_and(|(_, next)| *next == '\n') => {
                marks.next();
                end += 1;
            }
            '\n'
            | '\r'
            | '\u{b}'
            | '\u{c}'
            | '\u{1c}'..='\u{1e}'
            | '\u{85}'
            | '\u{2028}'
            | '\u{2029}' => (),
            _ => continue,
        }
        out.push(&text[from..at]);
        from = end;
    }
    if from < text.len() {
        out.push(&text[from..]);
    }
    out
}

// Returns: The last ``most`` bytes of file ``path`` as text, None when it cannot be read.
pub fn tail_of(path: &std::path::Path, most: u64) -> Option<String> {
    use std::io::{Read, Seek, SeekFrom};
    let mut file = std::fs::File::open(path).ok()?;
    let end = file.seek(SeekFrom::End(0)).ok()?;
    file.seek(SeekFrom::Start(end.saturating_sub(most))).ok()?;
    let mut raw = Vec::new();
    file.read_to_end(&mut raw).ok()?;
    Some(String::from_utf8_lossy(&raw).into_owned())
}

// Returns: The seconds since 1970 now, as Python's time.time().
pub fn now() -> f64 {
    std::time::SystemTime::now()
        .duration_since(std::time::UNIX_EPOCH)
        .map_or(0.0, |d| d.as_secs_f64())
}

// Returns: ``len(text)``.
pub fn length(text: &Text) -> usize {
    let raw = text.as_ref();
    raw.iter().filter(|b| **b & 0xC0 != 0x80).count()
}

// Returns: Whether a key of a JSON object is there at all, a null one too (serde's ``deserialize_with``).
pub fn there<'de, D: Deserializer<'de>>(from: D) -> Result<bool, D::Error> {
    serde::de::IgnoredAny::deserialize(from).map(|_| true)
}

// Waits ``seconds``, letting other Python threads run.
pub fn wait(py: Python<'_>, seconds: f64) {
    py.detach(|| std::thread::sleep(Duration::from_secs_f64(seconds)));
}

// Returns: ``value`` (seconds) as a time to wait.
pub fn seconds(value: &Any<'_>) -> PyResult<Duration> {
    Ok(Duration::from_secs_f64(float(value)?.clamp(0.0, 1e9)))
}

// Returns: ``method`` of Haskap's Python module ``module``, called with ``given``.
pub fn ask<'py>(module: &str, method: &str, given: &Any<'py>) -> PyResult<Any<'py>> {
    haskaps(given.py(), module, method)?.call1((given,))
}

// Returns: Whether ``value`` is one of ``texts``.
pub fn among(value: &Any<'_>, texts: &[&str]) -> bool {
    texts.iter().any(|one| is(value, one))
}

// Returns: The lines of bytes ``raw``, as bytes.splitlines() gives them, without the empty ones.
pub fn byte_lines(raw: &[u8]) -> impl Iterator<Item = &[u8]> {
    raw.split(|b| matches!(b, b'\n' | b'\r'))
        .filter(|line| !line.is_empty())
}

// A JSON object read as a ``T``: serde alone takes a list of the values for one too.
pub struct Keyed<T>(pub T);

impl<'de, T: Deserialize<'de>> Deserialize<'de> for Keyed<T> {
    fn deserialize<D: Deserializer<'de>>(from: D) -> Result<Self, D::Error> {
        struct Keys<T>(PhantomData<T>);
        impl<'de, T: Deserialize<'de>> Visitor<'de> for Keys<T> {
            type Value = Keyed<T>;
            fn expecting(&self, f: &mut std::fmt::Formatter<'_>) -> std::fmt::Result {
                f.write_str("an object")
            }
            fn visit_map<A: MapAccess<'de>>(self, map: A) -> Result<Self::Value, A::Error> {
                T::deserialize(MapAccessDeserializer::new(map)).map(Keyed)
            }
        }
        from.deserialize_map(Keys(PhantomData))
    }
}

#[cfg(test)]
mod tests {
    use super::*;

    #[test]
    fn text_is_cut_and_stripped_as_python_does() {
        let half = Text::part(b"\x1c a\xED\xA0\xBDb \n");
        assert_eq!(soft(&half), "\u{1c} a\u{fffd}b \n");
        assert_eq!(strip(&half).as_ref(), b"a\xED\xA0\xBDb");
        assert_eq!(first(&half, 4).as_ref(), b"\x1c a\xED\xA0\xBD");
        assert!(first(&"é".into(), 9).is("é") && strip(&" \t".into()).is(""));
    }

    #[test]
    fn lines_end_where_python_ends_them() {
        assert_eq!(
            split_lines("a\r\nb\rc\u{2028}\nd\u{1c}"),
            ["a", "b", "c", "", "d"]
        );
        assert!(split_lines("").is_empty() && split_lines("\n") == [""]);
    }

    #[test]
    fn a_pattern_knows_the_edges_of_words() {
        let one = pattern(&format!("<{}>", any_case("hit your")));
        assert!(one.is_match("I HıT YOUR.") && one.is_match("hit your"));
        assert!(!one.is_match("hit yours") && !one.is_match("²hit your"));
    }
}
