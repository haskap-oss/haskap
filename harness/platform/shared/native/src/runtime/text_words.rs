// harness/platform/shared/native/src/runtime/text_words.rs
// Purpose: The words of a text in any language: runs of letters and digits, and of Chinese, Japanese and
//   Korean characters, which are written without spaces (cut into overlapping pairs).
// Used by: harness/runtime/text_words.py; context/project_index.rs, context/project_sources.rs,
//   haskap_agents/tool_search.rs.

use std::borrow::Cow;

use pyo3::prelude::*;

use crate::py;
use crate::pyre::{casefold, is_word, normal};

// Han (with its extensions and compatibility block), Hiragana, Katakana, Hangul.
const CJK: [(char, char); 7] = [
    ('\u{1100}', '\u{11ff}'),
    ('\u{3040}', '\u{30ff}'),
    ('\u{31f0}', '\u{31ff}'),
    ('\u{3400}', '\u{4dbf}'),
    ('\u{4e00}', '\u{9fff}'),
    ('\u{ac00}', '\u{d7af}'),
    ('\u{f900}', '\u{faff}'),
];

fn cjk(c: char) -> bool {
    c >= '\u{1100}' && CJK.iter().any(|(a, b)| (*a..=*b).contains(&c))
}

// Whether ``c`` is a mark a word is written with that is no letter to Python's \w: an accent written apart,
// and the vowel signs and other marks of the Indian scripts (Devanagari to Sinhala, without the danda that
// ends a sentence) and Thai.
fn is_mark(c: char) -> bool {
    matches!(c, '\u{300}'..='\u{36f}' | '\u{900}'..='\u{963}' | '\u{966}'..='\u{dff}' | '\u{e00}'..='\u{e7f}')
}

// Returns: Whether ``word`` is written in a script without spaces between words.
pub fn is_cjk(word: &str) -> bool {
    word.chars().any(cjk)
}

// Runs ``each`` with every run of ``text``: letters, digits and their marks, or Chinese, Japanese and Korean
// characters (true).
fn runs<'t>(text: &'t str, mut each: impl FnMut(&'t str, bool)) {
    let kind = |c: char| {
        if cjk(c) {
            return Some(true);
        }
        ((c != '_' && is_word(c)) || is_mark(c)).then_some(false)
    };
    let mut run: Option<(usize, bool)> = None;
    for (at, c) in text.char_indices() {
        let now = kind(c);
        if run.map(|r| r.1) == now {
            continue;
        }
        if let Some((from, cjk)) = run {
            each(&text[from..at], cjk);
        }
        run = now.map(|cjk| (at, cjk));
    }
    if let Some((from, cjk)) = run {
        each(&text[from..], cjk);
    }
}

// Runs ``each`` with each word of ``text``, lower case (casefold, after NFKC): each run, a run of Chinese,
// Japanese or Korean of three characters and more as its overlapping pairs.
pub fn words_of(text: &str, mut each: impl FnMut(&str)) {
    let plain = casefold(&normal("NFKC", text));
    runs(&plain, |run, cjk| {
        if cjk && run.chars().nth(2).is_some() {
            let ends = run.char_indices().skip(2).map(|(at, _)| at);
            let starts = run.char_indices().map(|(at, _)| at);
            for (a, b) in starts.zip(ends.chain([run.len()])) {
                each(&run[a..b]);
            }
        } else {
            each(run);
        }
    });
}

// Returns: The words of ``text`` (words_of).
pub fn words(text: &str) -> Vec<String> {
    let mut out = vec![];
    words_of(text, |word| out.push(word.into()));
    out
}

// Returns: How many words ``text`` has: a run counts one; a run of Chinese, Japanese or Korean characters
//   one for every two of them, at least one.
pub fn word_count(text: &str) -> usize {
    let mut count = 0;
    runs(&normal("NFKC", text), |run, cjk| {
        count += if cjk {
            (run.chars().count() / 2).max(1)
        } else {
            1
        };
    });
    count
}

// Returns: Whether ``c`` is a mark that combines with the letter before it (Python's unicodedata.combining).
fn combines(c: char) -> bool {
    matches!(c, '\u{300}'..='\u{34e}' | '\u{350}'..='\u{36f}')
        || Python::attach(|py| -> PyResult<bool> {
            py.import("unicodedata")?
                .call_method1("combining", (c,))?
                .is_truthy()
        })
        .unwrap_or(false)
}

// Returns: ``word`` with its accents dropped when it is written in Latin letters; one of another script as
//   it is.
pub fn latin_folded(word: &str) -> Cow<'_, str> {
    if word.is_ascii() {
        return word.into();
    }
    let apart = normal("NFKD", word);
    let bare: String = apart.chars().filter(|c| c.is_ascii()).collect();
    // (What is dropped is a mark that combines; any other character past ASCII keeps the word as it is.)
    if apart.chars().all(|c| c.is_ascii() || combines(c)) {
        bare.into()
    } else {
        word.into()
    }
}

// Returns: The Chinese, Japanese and Korean words of ``text``, one space between.
pub fn pairs(text: &str) -> String {
    let words = words(text).into_iter().filter(|w| is_cjk(w));
    words.collect::<Vec<_>>().join(" ")
}

// Returns: One pattern (for pyre, case ignored) that finds any of ``items``, fixed phrases of letters and spaces, each
//   as harness.runtime.text_words.phrases has it: only as whole words where words are written apart.
pub fn phrases(items: &[&str]) -> String {
    let glue = r"\w\u0300-\u036f\u0900-\u0963\u0966-\u0dff\u0e00-\u0e7f";
    let one = |p: &&str| {
        let apart = |c: Option<char>| c.is_some_and(|c| !cjk(c) && (is_word(c) || is_mark(c)));
        let body = crate::py::words(p).collect::<Vec<_>>().join(r"\s+");
        let left = apart(p.chars().next()).then(|| format!("(?<![{glue}])"));
        let right = apart(p.chars().next_back()).then(|| format!("(?![{glue}])"));
        left.unwrap_or_default() + &body + &right.unwrap_or_default()
    };
    items.iter().map(one).collect::<Vec<_>>().join("|")
}

// Returns: ``str(text or "")``, half of a pair (no word, and in none) as the replacement character.
pub fn said(text: &Bound<'_, PyAny>) -> PyResult<String> {
    if text.is_truthy()? {
        py::str_of(text)
    } else {
        Ok(String::new())
    }
}

// What harness/runtime/text_words.py calls.
#[pymodule(name = "text_words")]
pub mod part {
    use pyo3::prelude::*;

    use pyo3::types::PyString;

    use super::said;
    use crate::py;

    #[pyfunction]
    fn is_cjk(word: &Bound<'_, PyString>) -> PyResult<bool> {
        Ok(super::is_cjk(&py::str_of(word)?))
    }

    #[pyfunction]
    fn words(text: &Bound<'_, PyAny>) -> PyResult<Vec<String>> {
        Ok(super::words(&said(text)?))
    }

    #[pyfunction]
    fn word_count(text: &Bound<'_, PyAny>) -> PyResult<usize> {
        Ok(super::word_count(&said(text)?))
    }

    #[pyfunction]
    fn pairs(text: &Bound<'_, PyAny>) -> PyResult<String> {
        Ok(super::pairs(&said(text)?))
    }

    #[pyfunction]
    fn latin_folded(word: Bound<'_, PyString>) -> PyResult<Bound<'_, PyString>> {
        match word.to_str() {
            Ok(text) if !text.is_ascii() => {
                Ok(PyString::new(word.py(), &super::latin_folded(text)))
            }
            _ => Ok(word),
        }
    }
}
