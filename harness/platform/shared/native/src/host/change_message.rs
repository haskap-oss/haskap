// harness/platform/shared/native/src/host/change_message.rs
// Purpose: The words of a change's message: checked (nothing of how it was made), told plainly when there is no draft,
//   a step's own without the lines that say who made it, and its body wrapped and unwrapped.
// Used by: lib.rs (harness/host/change_message.py, which has it drafted and keeps it).

use std::sync::LazyLock;

use pyo3::exceptions::PyKeyError;
use pyo3::prelude::*;

use crate::chars;
use crate::data::{Dict as PyData, dict};
use crate::py::{Text, joined};
use crate::record::conversations::request_title;
use crate::sre::{DOTALL, IGNORECASE, MULTILINE, Regex, Subject};
use crate::val::{self, Val, text_of, word};

const MAX_SUBJECT: usize = 72;
const MAX_BODY: usize = 4000;
// The plain message's body names at most this many files.
const MAX_FILES: usize = 12;

fn read(pattern: &str, flags: u8) -> Regex {
    Regex::new(pattern, flags).unwrap_or_else(|why| panic!("{pattern}: {why}"))
}

// How a message says it was made: never in the project's history unless the change is about it.
static MADE: LazyLock<Regex> = LazyLock::new(|| {
    let pattern = concat!(
        r"\b(?:ai|llm|model|assistant|bot)[- ](?:generated|assisted|written)\b",
        r"|\b(?:generated|written|created|made|authored|produced)\s+(?:by|with|via|using)\s+",
        r"(?:an?\s+)?(?:ai|llm|language model|model|assistant|bot|automation)\b",
        r"|^\s*(?:co-authored-by|signed-off-by|generated-by|assisted-by)\s*:",
        "|\u{1F916}"
    );
    read(pattern, IGNORECASE | MULTILINE)
});
// What a line that says who or what made a commit names (own_words).
static AI: LazyLock<Regex> = LazyLock::new(|| {
    let pattern = concat!(
        r"\b(?:ai|llm|language model|assistant|bot|agent|haskap|claude|anthropic|codex|chatgpt|gpt|openai|copilot",
        r"|gemini|aider|cursor|qwen|opencode|openhands|devin|goose|kimi|jules|windsurf|cline|roo|jcode|hermes",
        r"|mistral|llama|deepseek|grok)\b"
    );
    read(pattern, IGNORECASE)
});
static BY: LazyLock<Regex> = LazyLock::new(|| {
    read(
        r"^\s*(?:co-authored-by|signed-off-by|generated-by|assisted-by)\s*:",
        IGNORECASE,
    )
});
static TRAILER: LazyLock<Regex> = LazyLock::new(|| {
    let pattern = concat!(
        r"^\s*(?:[\w-]*-(?:by|with|session|agent|model|tool|version|id|url)|agent|model|assistant",
        r"|tool)\s*:\s*\S"
    );
    read(pattern, IGNORECASE)
});
static MADE_LINE: LazyLock<Regex> = LazyLock::new(|| {
    let pattern = concat!(
        r"^\W*(?:generated|written|created|made|authored|co-authored|produced|built|assisted|powered)\s+",
        r"(?:by|with|via|using)\b",
        r"|^\W*(?:ai|llm|model|assistant|bot)[- ](?:generated|assisted|written)\W*$"
    );
    read(pattern, IGNORECASE)
});
static REF: LazyLock<Regex> =
    LazyLock::new(|| read(r"(?<![\w&/])(?:#|gh-)\d+\b|https?://\S+", IGNORECASE));
static BULLET: LazyLock<Regex> = LazyLock::new(|| read(r"^\s*(?:[-*•]|\d+[.)])\s+", 0));
static FENCE: LazyLock<Regex> = LazyLock::new(|| read(r"^```(?:json)?\s*(.*?)\s*```$", DOTALL));
static GAPS: LazyLock<Regex> = LazyLock::new(|| read(r"\n{3,}", 0));
static BETWEEN: LazyLock<Regex> = LazyLock::new(|| read(r"\n\s*\n", 0));

// Returns: ``text`` up to its last space, all of it without one.
fn before_last_space(text: &[u8]) -> &[u8] {
    &text[..memchr::memrchr(b' ', text).unwrap_or(text.len())]
}

// Returns: ``lines`` as one text without blank lines at its ends, no two of them in a row.
fn tidied(lines: &[&[u8]]) -> Vec<u8> {
    chars::strip(&GAPS.put(&lines.join(&b'\n'), "\n\n")).to_vec()
}

#[pymodule(name = "change_message")]
pub mod part {
    use super::*;

    #[pymodule_init]
    fn init(m: &Bound<'_, PyModule>) -> PyResult<()> {
        m.add("MAX_SUBJECT", MAX_SUBJECT)?;
        m.add("MAX_BODY", MAX_BODY)?;
        m.add("MAX_FILES", MAX_FILES)
    }

    // Returns: ``msg``'s subject and body tidied, or why it cannot be used ({"why"}): a word of how it was made, one of
    //   ``names``, an issue or a link that is not in ``known`` (what was asked, and the change).
    #[pyfunction]
    fn check<'py>(
        py: Python<'py>,
        msg: Val,
        names: Vec<Text>,
        known: Text,
    ) -> PyResult<PyData<'py>> {
        let no = |why: &[&dyn AsRef<[u8]>]| Ok(dict!(py, {"why" => joined(why)}));
        let Val::Dict(msg) = msg else {
            return no(&[&"the answer was not a message"]);
        };
        let subject = word(val::get(&msg, "subject"))?.squeezed();
        let mut subject = chars::rstrip(subject.as_ref(), chars::one_of(" .")).to_vec();
        let body = word(val::get(&msg, "body"))?;
        let lines = chars::lines(chars::strip(body.as_ref()));
        let lines: Vec<&[u8]> = lines.map(|ln| chars::rstrip(ln, chars::is_space)).collect();
        let body = tidied(&lines);
        if subject.is_empty() {
            return no(&[&"it had no subject"]);
        }
        if chars::len(&subject) > MAX_SUBJECT {
            let cut = before_last_space(chars::cut(&subject, MAX_SUBJECT + 1));
            subject = chars::rstrip(cut, chars::one_of(" ,;:.-")).to_vec();
        }
        if chars::len(&body) > MAX_BODY {
            return no(&[&"its body was too long"]);
        }
        let whole = [&subject[..], &body[..]].join(&b'\n');
        let known = chars::lowered(known.as_ref());
        if MADE.is_in(&whole) {
            return no(&[&"it said how the change was made"]);
        }
        let small = chars::lowered(&whole);
        for name in names.iter().filter(|n| !n.is_empty()) {
            let one = chars::lowered(name.as_ref());
            if chars::has(&small, &one) && !chars::has(&known, &one) {
                return no(&[&"it named ", name]);
            }
        }
        let text = Subject::new(&whole);
        for found in REF.all(&text) {
            let one = text.slice(found.start(), found.end());
            if !chars::has(&known, chars::lowered(one)) {
                return no(&[&"it referred to ", &one, &", which the request does not"]);
            }
        }
        Ok(dict!(py, {"subject" => Text::part(&subject), "body" => Text::part(&body)}))
    }

    #[pyfunction]
    fn own_words(message: Val, names: Vec<Text>, known: Text) -> PyResult<Text> {
        let named: Vec<Vec<u8>> = names
            .iter()
            .filter(|n| !n.is_empty())
            .map(|n| chars::lowered(n.as_ref()))
            .collect();
        let haskap = chars::has(&chars::lowered(known.as_ref()), "haskap");
        let message = chars::replace(word(Some(&message))?.as_ref(), b"\r\n", b"\n");
        let message = chars::replace(&message, b"\0", b"");
        let mut out: Vec<&[u8]> = Vec::new();
        let mut gone = false;
        for ln in chars::split(&message, b'\n') {
            let is_empty = chars::strip(ln).is_empty();
            // (A trailer goes on in lines that begin with a space.)
            if gone && !out.is_empty() && matches!(ln.first(), Some(b' ' | b'\t')) && !is_empty {
                continue;
            }
            let small = chars::lowered(ln);
            let maker = AI.is_in(ln) || named.iter().any(|n| chars::has(&small, n));
            gone = BY.begins(ln) || maker && TRAILER.begins(ln);
            let is_made = || maker && MADE_LINE.begins(ln);
            if !gone && !is_made() && (haskap || !chars::has(&small, "haskap")) {
                out.push(chars::rstrip(ln, chars::is_space));
            }
        }
        let mut kept = tidied(&out);
        if !kept.is_empty() {
            kept.push(b'\n');
        }
        Ok(Text::part(&kept))
    }

    // Returns: The plain message of a change to ``files`` that was asked for with ``asked``.
    #[pyfunction]
    fn plain<'py>(py: Python<'py>, asked: Val, files: Vec<Val>) -> PyResult<PyData<'py>> {
        let title = request_title(word(Some(&asked))?.as_ref())?;
        let title = chars::rstrip(title.as_ref(), |c| c == u32::from('…'));
        let mut subject = chars::rstrip(title, chars::one_of(" ."));
        if subject.is_empty() {
            subject = b"Update the project";
        }
        if chars::len(subject) > MAX_SUBJECT {
            subject = before_last_space(chars::cut(subject, MAX_SUBJECT + 1));
        }
        let mut body = Text::from(if files.is_empty() { "" } else { "Changes:" });
        for x in files.iter().take(MAX_FILES) {
            let of = |key: &'static str| {
                let value = x.get(key).ok_or_else(|| PyKeyError::new_err(key))?;
                text_of(value)
            };
            body.push("\n- ");
            body.push(of("path")?);
            if x.get("added").is_some() {
                let counted = joined(&[&" (+", &of("added")?, &" -", &of("removed")?, &")"]);
                body.push(counted);
            }
        }
        if files.len() > MAX_FILES {
            body.push(format!("\n- and {} more files", files.len() - MAX_FILES));
        }
        Ok(dict!(py, {"subject" => Text::part(subject), "body" => body}))
    }

    // Returns: The one JSON object of a model's answer (a fenced one too), or None.
    #[pyfunction]
    fn json_of(answer: Val) -> PyResult<Option<Val>> {
        let answer = word(Some(&answer))?;
        let answer = chars::strip(answer.as_ref());
        let text = Subject::new(answer);
        let fenced = FENCE.at_start(&text);
        let of = fenced.and_then(|m| m.text(1, &text)).unwrap_or(answer);
        match (memchr::memchr(b'{', of), memchr::memrchr(b'}', of)) {
            (Some(start), Some(end)) if end > start => val::loaded(&of[start..=end]),
            _ => Ok(None),
        }
    }

    #[pyfunction]
    fn unwrap(body: Val) -> PyResult<Text> {
        let body = word(Some(&body))?;
        let mut out: Vec<Vec<u8>> = Vec::new();
        for para in BETWEEN.split(chars::strip(body.as_ref()), 0) {
            let mut text: Vec<u8> = Vec::new();
            for ln in chars::lines(para) {
                let words = chars::strip(ln);
                if words.is_empty() {
                    continue;
                }
                if !text.is_empty() && !BULLET.begins(ln) {
                    text.push(b' ');
                    text.extend(words);
                } else {
                    if !text.is_empty() {
                        text.push(b'\n');
                    }
                    text.extend(chars::rstrip(ln, chars::is_space));
                }
            }
            if !text.is_empty() {
                out.push(text);
            }
        }
        Ok(Text::part(&out.join(&b"\n\n"[..])))
    }

    #[pyfunction]
    fn wrap(body: Val, width: usize) -> PyResult<Text> {
        let body = chars::replace(word(Some(&body))?.as_ref(), b"\r\n", b"\n");
        let mut out: Vec<Vec<u8>> = Vec::new();
        for ln in chars::split(&body, b'\n') {
            if chars::len(ln) <= width {
                out.push(chars::rstrip(ln, chars::is_space).to_vec());
                continue;
            }
            let text = Subject::new(ln);
            match BULLET.at_start(&text) {
                Some(bullet) => out.push(filled(ln, width, bullet.end())),
                None => out.push(filled(chars::strip(ln), width, 0)),
            }
        }
        Ok(Text::part(chars::strip(&out.join(&b'\n'))))
    }
}

// Returns: ``text``, one line, as lines of at most ``width`` characters, each after the first begun with ``indent``
//   spaces; a word longer than that stays whole on a line of its own. (Python's textwrap.fill, which cuts no word and
//   takes a word of other spaces than the plain ones for a space where a line ends.)
fn filled(text: &[u8], width: usize, indent: usize) -> Vec<u8> {
    // (Its tabs as the spaces they are shown as.)
    let mut plain = Vec::with_capacity(text.len());
    let mut column = 0;
    for (at, c) in chars::each(text) {
        match c {
            9 => {
                let more = 8 - column % 8;
                plain.resize(plain.len() + more, b' ');
                column += more;
                continue;
            }
            11..=13 => plain.push(b' '),
            _ => plain.extend(chars::cut(&text[at..], 1)),
        }
        column = if c == 13 { 0 } else { column + 1 };
    }
    // Its words and the spaces between them.
    let mut parts = plain
        .chunk_by(|a, b| (*a == b' ') == (*b == b' '))
        .peekable();
    let is_space = |part: &[u8]| chars::strip(part).is_empty();
    let mut out: Vec<Vec<u8>> = Vec::new();
    while parts.peek().is_some() {
        let first = out.is_empty();
        let start = if first { 0 } else { indent };
        let room = width.saturating_sub(start);
        if !first {
            parts.next_if(|part| is_space(part));
        }
        let (mut line, mut len): (Vec<&[u8]>, usize) = (Vec::new(), 0);
        while let Some(part) = parts.next_if(|part| len + chars::len(part) <= room) {
            len += chars::len(part);
            line.push(part);
        }
        // (A word that fits on no line.)
        if line.is_empty() {
            line.extend(parts.next_if(|part| chars::len(part) > room));
        }
        if line.last().is_some_and(|part| is_space(part)) {
            line.pop();
        }
        if !line.is_empty() {
            out.push([&vec![b' '; start][..], &line.concat()].concat());
        }
    }
    out.join(&b'\n')
}

#[cfg(test)]
mod tests {
    use super::*;

    #[test]
    fn every_pattern_is_one_that_is_read() {
        for one in [
            &MADE, &AI, &BY, &TRAILER, &MADE_LINE, &REF, &BULLET, &FENCE, &GAPS, &BETWEEN,
        ] {
            let _ = one.is_in(b"");
        }
    }
}
