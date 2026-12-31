// harness/platform/shared/native/src/runtime/text_words.rs
// Purpose: The words of a text in any script, for search and topics: letters and digits with their marks, and text
//   written without spaces (Chinese, Japanese, Korean) as overlapping pairs of characters.
// Used by: harness/runtime/text_words.py, through harness/platform/shared/native/src/lib.rs;
//   haskap_agents/tool_search.rs.

use std::borrow::Cow;
use std::sync::LazyLock;

use pyo3::IntoPyObjectExt;
use pyo3::prelude::*;
use regex::Regex;
use unicode_normalization::UnicodeNormalization;
use unicode_normalization::char::canonical_combining_class;

use crate::py::str_of;

// Han (with its extensions and compatibility block), Hiragana, Katakana, Hangul.
fn is_cjk_char(c: char) -> bool {
    matches!(c,
        '\u{3040}'..='\u{30ff}' | '\u{31f0}'..='\u{31ff}' | '\u{3400}'..='\u{4dbf}' | '\u{4e00}'..='\u{9fff}'
        | '\u{f900}'..='\u{faff}' | '\u{ac00}'..='\u{d7af}' | '\u{1100}'..='\u{11ff}')
}

// Returns: Whether ``word`` is written in a script without spaces between words.
pub fn is_cjk(word: &str) -> bool {
    word.chars().any(is_cjk_char)
}

// The marks a word is written with that are not letters: accents written apart, and the vowel signs and other marks
// of the Indian scripts (Devanagari to Sinhala, without the danda that ends a sentence) and Thai.
const MARKS: &str = r"\u{300}-\u{36f}\u{900}-\u{963}\u{966}-\u{dff}\u{e00}-\u{e7f}";
const CJK: &str = r"\u{3040}-\u{30ff}\u{31f0}-\u{31ff}\u{3400}-\u{4dbf}\u{4e00}-\u{9fff}\u{f900}-\u{faff}\u{ac00}-\u{d7af}\u{1100}-\u{11ff}";
static RUN: LazyLock<Regex> = LazyLock::new(|| {
    Regex::new(&format!(
        r"[{CJK}]+|(?:[\p{{L}}\p{{N}}&&[^{CJK}]]|[{MARKS}])+"
    ))
    .expect("a pattern of this file")
});

// Gives each word of ``text`` (lower case, its letters composed) to ``each``.
pub fn words_of<'a>(text: &'a str, mut each: impl FnMut(&'a str)) {
    for run in RUN.find_iter(text) {
        let run = run.as_str();
        let ends = || run.char_indices().map(|(at, c)| at + c.len_utf8());
        if !run.starts_with(is_cjk_char) || run.chars().count() <= 2 {
            each(run);
            continue;
        }
        // (Each character with the one after it.)
        for ((from, _), to) in run.char_indices().zip(ends().skip(1)) {
            each(&run[from..to]);
        }
    }
}

// Returns: ``word`` without its accents when it is written in Latin letters, else as it is.
pub fn latin_folded(word: &str) -> Cow<'_, str> {
    if word.is_ascii() {
        return word.into();
    }
    let bare: String = word
        .nfkd()
        .filter(|c| canonical_combining_class(*c) == 0)
        .collect();
    if bare.is_ascii() {
        bare.into()
    } else {
        word.into()
    }
}

#[pyfunction]
fn words(text: &Bound<'_, PyAny>) -> PyResult<Vec<String>> {
    let text = str_of(text)?;
    let mut out = Vec::new();
    words_of(&text, |word| out.push(word.to_owned()));
    Ok(out)
}

// Returns: How many words ``text`` has: one a run, of Chinese, Japanese or Korean one for every two characters.
#[pyfunction]
fn word_count(text: &Bound<'_, PyAny>) -> PyResult<usize> {
    let text = str_of(text)?;
    let count = |run: &str| match run.starts_with(is_cjk_char) {
        true => (run.chars().count() / 2).max(1),
        false => 1,
    };
    Ok(RUN.find_iter(&text).map(|run| count(run.as_str())).sum())
}

#[pyfunction(name = "is_cjk")]
fn has_cjk(word: &Bound<'_, PyAny>) -> PyResult<bool> {
    Ok(is_cjk(&str_of(word)?))
}

#[pyfunction(name = "latin_folded")]
fn folded<'py>(word: &Bound<'py, PyAny>) -> PyResult<Bound<'py, PyAny>> {
    let given = str_of(word)?;
    match latin_folded(&given) {
        Cow::Borrowed(_) => Ok(word.clone()),
        Cow::Owned(bare) => bare.into_bound_py_any(word.py()),
    }
}

// What harness/runtime/text_words.py calls.
#[pymodule(name = "text_words")]
pub mod part {
    #[pymodule_export]
    use super::{folded, has_cjk, word_count, words};
}
