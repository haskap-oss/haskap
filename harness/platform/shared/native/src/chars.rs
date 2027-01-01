// harness/platform/shared/native/src/chars.rs
// Purpose: Text by its characters as Python counts and sorts them: which are letters, digits and spaces to
//   it, its strip, split, splitlines and lower, on text that may hold half of a surrogate pair.
//   Text is bytes here (py::Text's own: UTF-8 that may have such a half in it).
// Used by: pyre.rs, sre.rs, val.rs, the parts in record/ and host/.

use std::sync::{LazyLock, OnceLock};

use regex_syntax::hir::{Class, HirKind};

// The version of Unicode the Python that loaded this knows (told by lib.rs; the newest known otherwise).
static AGE: OnceLock<&'static str> = OnceLock::new();

// Takes note of the running Python, 3.``minor``: a character newer than its Unicode is no letter to it.
pub fn running(minor: u8) {
    let _ = AGE.set(match minor {
        0..=12 => "15.0",
        13 => "15.1",
        _ => "16.0",
    });
}

type Ranges = Vec<(u32, u32)>;

// Returns: The characters of Unicode class ``class``, but those newer than Python's Unicode.
fn ranges(class: &str) -> Ranges {
    let age = AGE.get().copied().unwrap_or("16.0");
    let known = regex_syntax::parse(&format!(r"[{class}&&\p{{Age={age}}}]"));
    match known.map(|h| h.into_kind()) {
        Ok(HirKind::Class(Class::Unicode(c))) => c
            .ranges()
            .iter()
            .map(|r| (u32::from(r.start()), u32::from(r.end())))
            .collect(),
        _ => Vec::new(),
    }
}

// Returns: Whether ``c`` is in ``ranges`` (in order, apart).
pub fn within(ranges: &[(u32, u32)], c: u32) -> bool {
    let i = ranges.partition_point(|r| r.1 < c);
    ranges.get(i).is_some_and(|r| r.0 <= c)
}

// What Python calls a letter, a letter or a number, and a decimal digit, each a list of spans in order.
pub static LETTERS: LazyLock<Ranges> = LazyLock::new(|| ranges(r"\p{L}"));
pub static ALNUM: LazyLock<Ranges> = LazyLock::new(|| ranges(r"\p{L}\p{N}"));
pub static DECIMAL: LazyLock<Ranges> = LazyLock::new(|| ranges(r"\p{Nd}"));
static MARKS: LazyLock<Ranges> = LazyLock::new(|| ranges(r"\p{M}"));

// What is not seen: control and format characters, and those of private use (unicodedata's Cc, Cf, Co).
static UNSEEN: LazyLock<Ranges> = LazyLock::new(|| ranges(r"\p{Cc}\p{Cf}\p{Co}"));

// Returns: Whether ``c`` is a character that is not seen.
pub fn is_unseen(c: u32) -> bool {
    within(&UNSEEN, c)
}

// Returns: Whether ``c`` is a mark written with a letter (an accent apart, a vowel sign: unicodedata's M).
pub fn is_mark(c: u32) -> bool {
    c >= 0x300 && within(&MARKS, c)
}

// Returns: The runs of marks from ``from`` to ``to``.
pub fn marks(from: u32, to: u32) -> Vec<(u32, u32)> {
    let all = MARKS.iter().filter(|r| r.1 >= from && r.0 <= to);
    all.map(|r| (r.0.max(from), r.1.min(to))).collect()
}

// Returns: Whether ``c`` is a letter or a number (str.isalnum).
pub fn is_alnum(c: u32) -> bool {
    if c < 128 {
        return (c as u8).is_ascii_alphanumeric();
    }
    within(&ALNUM, c)
}

// Returns: Whether ``c`` is part of a word (\w).
pub fn is_word(c: u32) -> bool {
    c == u32::from(b'_') || is_alnum(c)
}

// Returns: Whether ``c`` is a decimal digit (\d).
pub fn is_digit(c: u32) -> bool {
    if c < 128 {
        return (c as u8).is_ascii_digit();
    }
    within(&DECIMAL, c)
}

// Returns: What decimal digit ``c`` is, of any script (0 for none): Unicode has each script's ten in a row.
pub fn digit(c: u32) -> u32 {
    if c < 128 {
        return c.wrapping_sub(48) % 10;
    }
    let i = DECIMAL.partition_point(|r| r.1 < c);
    DECIMAL.get(i).map_or(0, |r| c.saturating_sub(r.0) % 10)
}

// Returns: Whether ``c`` is a space (\s, str.isspace).
pub fn is_space(c: u32) -> bool {
    char::from_u32(c).is_some_and(crate::py::is_space)
}

// Returns: ``c`` in lower case, one character (as Python's re has it).
pub fn lower(c: u32) -> u32 {
    if c < 128 {
        return u32::from((c as u8).to_ascii_lowercase());
    }
    char::from_u32(c)
        .and_then(|c| c.to_lowercase().next())
        .map_or(c, u32::from)
}

// Returns: ``c`` in upper case where that is one character, else its first (as Python's re has it).
pub fn upper(c: u32) -> u32 {
    char::from_u32(c)
        .and_then(|c| c.to_uppercase().next())
        .map_or(c, u32::from)
}

// Returns: The character ``text`` begins with, and its length in bytes. (``text`` is not empty; bytes that
//   are no text, which nothing here makes, are each one character.)
pub fn first(text: &[u8]) -> (u32, usize) {
    let b = |i: usize| text.get(i).map_or(0, |b| u32::from(b & 0x3f));
    let a = u32::from(text[0]);
    let (c, n) = match a {
        0..0xc0 => (a, 1),
        0xc0..0xe0 => ((a & 0x1f) << 6 | b(1), 2),
        0xe0..0xf0 => ((a & 0x0f) << 12 | b(1) << 6 | b(2), 3),
        _ => ((a & 0x07) << 18 | b(1) << 12 | b(2) << 6 | b(3), 4),
    };
    (c, n.min(text.len()))
}

// Yields: (where it begins, the character) for each character of ``text``.
pub fn each(text: &[u8]) -> impl Iterator<Item = (usize, u32)> {
    let mut at = 0;
    std::iter::from_fn(move || {
        let left = text.get(at..).filter(|l| !l.is_empty())?;
        let (c, n) = first(left);
        at += n;
        Some((at - n, c))
    })
}

// What an emoji begins with (digits, "#" and "*" among them).
static EMOJI: LazyLock<Ranges> = LazyLock::new(|| ranges(r"\p{Emoji}"));

// Returns: How many bytes the character at ``at`` of ``text`` is long and which one it is, where it is one nobody sees,
//   that ends a line for some programs, or that turns what stands around it; None for any other.
// (The two of zero width that letters and emoji are joined with, U+200C and U+200D, are none of them but after a plain
// ASCII character, which nothing is joined to; nor is what makes a sign the emoji of it.)
pub fn unseen(text: &[u8], at: usize) -> Option<(usize, u32)> {
    let here = &text[at..];
    if matches!(here, [b'\t' | b' '..=b'~' | 0x80..=0xbf, ..] | []) {
        return None;
    }
    let (c, long) = first(here);
    let before = || {
        let from = text[..at].iter().rposition(|b| b & 0xc0 != 0x80);
        from.map_or(0, |i| first(&text[i..]).0)
    };
    let hidden = match c {
        0xfe0e | 0xfe0f => {
            let keycap = "\u{20e3}".as_bytes();
            !within(&EMOJI, before()) || (before() < 128 && !here[long..].starts_with(keycap))
        }
        0x200c | 0x200d => before() < 128,
        0..=0x1f | 0x7f..=0x9f | 0xad | 0x34f | 0x61c | 0x115f | 0x1160 | 0x180e | 0x200b => true,
        0x200e | 0x200f | 0x2028..=0x202e | 0x2060..=0x2069 | 0x3164 | 0xfe00..=0xfe0d => true,
        0xfeff | 0xffa0 | 0xfff9..=0xfffb | 0xe0000..=0xe01ef => true,
        _ => false,
    };
    hidden.then_some((long, c))
}

// Returns: ``text`` without any character nobody sees (those letters and emoji are joined with too); None when it has none.
pub fn bare(text: &str) -> Option<String> {
    let gone = |i: usize, c: char| {
        matches!(c, '\u{200c}' | '\u{200d}' | '\u{fe0e}' | '\u{fe0f}')
            || unseen(text.as_bytes(), i).is_some()
    };
    if text.bytes().all(|b| matches!(b, b'\t' | b' '..=b'~')) {
        return None;
    }
    let kept = text.char_indices().filter(|(i, c)| !gone(*i, *c));
    let kept: String = kept.map(|(_, c)| c).collect();
    (kept.len() < text.len()).then_some(kept)
}

// Returns: How many characters ``text`` has.
pub fn len(text: &[u8]) -> usize {
    text.iter().filter(|b| **b & 0xc0 != 0x80).count()
}

// Returns: Where character ``n`` of ``text`` begins (its end when it has fewer).
pub fn at(text: &[u8], n: usize) -> usize {
    if text.len() <= n {
        return text.len();
    }
    each(text).nth(n).map_or(text.len(), |(i, _)| i)
}

// Returns: ``text[:n]``.
pub fn cut(text: &[u8], n: usize) -> &[u8] {
    &text[..at(text, n)]
}

// Returns: ``text[-n:]`` (``n`` above 0). (Counted from its end: what is before that is not looked at.)
pub fn end(text: &[u8], n: usize) -> &[u8] {
    let begins = text.iter().enumerate().rev();
    let begin = begins
        .filter(|(_, b)| **b & 0xc0 != 0x80)
        .nth(n.saturating_sub(1));
    &text[begin.map_or(0, |(i, _)| i)..]
}

// Adds ``c`` to ``text``.
pub fn push(text: &mut Vec<u8>, c: u32) {
    match char::from_u32(c) {
        Some(c) => text.extend_from_slice(c.encode_utf8(&mut [0; 4]).as_bytes()),
        None => text.extend([
            0xe0 | (c >> 12) as u8,
            0x80 | (c >> 6 & 0x3f) as u8,
            0x80 | (c & 0x3f) as u8,
        ]),
    }
}

// Returns: ``text`` without the characters ``gone`` says of at its start.
pub fn lstrip(text: &[u8], gone: impl Fn(u32) -> bool) -> &[u8] {
    let kept = each(text).find(|(_, c)| !gone(*c));
    &text[kept.map_or(text.len(), |(i, _)| i)..]
}

// Returns: ``text`` without the characters ``gone`` says of at its end.
pub fn rstrip(mut text: &[u8], gone: impl Fn(u32) -> bool) -> &[u8] {
    while !text.is_empty() {
        let last = text.iter().rposition(|b| b & 0xc0 != 0x80).unwrap_or(0);
        if !gone(first(&text[last..]).0) {
            break;
        }
        text = &text[..last];
    }
    text
}

// Returns: ``text.strip()``.
pub fn strip(text: &[u8]) -> &[u8] {
    rstrip(lstrip(text, is_space), is_space)
}

// Returns: Whether ``c`` is one of ``any`` (for strip's own list of characters, plain ones).
pub fn one_of(any: &str) -> impl Fn(u32) -> bool {
    move |c| c < 128 && any.as_bytes().contains(&(c as u8))
}

// Yields: ``text.split()``.
pub fn words(text: &[u8]) -> impl Iterator<Item = &[u8]> {
    let mut left = text;
    std::iter::from_fn(move || {
        left = lstrip(left, is_space);
        if left.is_empty() {
            return None;
        }
        let end = each(left)
            .find(|(_, c)| is_space(*c))
            .map_or(left.len(), |(i, _)| i);
        let word = &left[..end];
        left = &left[end..];
        Some(word)
    })
}

// Returns: ``" ".join(text.split())``.
pub fn flat(text: &[u8]) -> Vec<u8> {
    let mut out = Vec::with_capacity(text.len());
    for w in words(text) {
        if !out.is_empty() {
            out.push(b' ');
        }
        out.extend_from_slice(w);
    }
    out
}

// Yields: ``text.splitlines()``.
pub fn lines(text: &[u8]) -> impl Iterator<Item = &[u8]> {
    let mut left = text;
    std::iter::from_fn(move || {
        if left.is_empty() {
            return None;
        }
        // (Those that end a line: how many bytes the one that ``at`` begins with is long, 0 for none that does.)
        let end = |at: &[u8]| match at {
            [b'\r', b'\n', ..] | [0xc2, 0x85, ..] => 2,
            [0x0a..=0x0d | 0x1c..=0x1e, ..] => 1,
            [0xe2, 0x80, 0xa8 | 0xa9, ..] => 3,
            _ => 0,
        };
        let may_end = |b: &u8| matches!(b, 0x0a..=0x0d | 0x1c..=0x1e | 0xc2 | 0xe2);
        let mut from = 0;
        while let Some(at) = left[from..].iter().position(may_end) {
            let at = from + at;
            let len = end(&left[at..]);
            if len > 0 {
                let line = &left[..at];
                left = &left[at + len..];
                return Some(line);
            }
            from = at + 1;
        }
        Some(std::mem::take(&mut left))
    })
}

// Returns: ``text.lower()``.
pub fn lowered(text: &[u8]) -> Vec<u8> {
    if text.is_ascii() {
        return text.to_ascii_lowercase();
    }
    let mut out = Vec::with_capacity(text.len());
    // (A half of a pair is itself in lower case, and ends no word.)
    for piece in text.utf8_chunks() {
        out.extend_from_slice(piece.valid().to_lowercase().as_bytes());
        out.extend_from_slice(piece.invalid());
    }
    out
}

// Returns: Where ``what`` first is in ``text``.
pub fn find(text: &[u8], what: &[u8]) -> Option<usize> {
    memchr::memmem::find(text, what)
}

// Returns: Whether ``what`` is in ``text``.
pub fn has(text: &[u8], what: impl AsRef<[u8]>) -> bool {
    find(text, what.as_ref()).is_some()
}

// Returns: ``text.replace(old, new)`` (``old`` not empty).
pub fn replace(text: &[u8], old: &[u8], new: &[u8]) -> Vec<u8> {
    let mut out = Vec::with_capacity(text.len());
    let mut left = 0;
    for i in memchr::memmem::find_iter(text, old) {
        out.extend_from_slice(&text[left..i]);
        out.extend_from_slice(new);
        left = i + old.len();
    }
    out.extend_from_slice(&text[left..]);
    out
}

// Yields: ``text.split(sep)`` (``sep`` one plain ASCII character).
pub fn split(text: &[u8], sep: u8) -> impl Iterator<Item = &[u8]> {
    text.split(move |b| *b == sep)
}

#[cfg(test)]
mod tests {
    use super::*;

    #[test]
    fn text_is_cut_and_split_as_python_does() {
        let s = "a\u{1c}b\r\nc\u{2028}\u{a0}d".as_bytes();
        assert_eq!(lines(s).count(), 4);
        assert_eq!(flat(s), "a b c d".as_bytes());
        assert_eq!(strip("\u{3000} é ".as_bytes()), "é".as_bytes());
        assert_eq!(cut("héé".as_bytes(), 2), "hé".as_bytes());
        assert_eq!(end("héé".as_bytes(), 2), "éé".as_bytes());
        assert_eq!(end("héé".as_bytes(), 3), "héé".as_bytes());
        assert_eq!(end("é".as_bytes(), 6), "é".as_bytes());
        assert_eq!(end(b"", 1), b"");
        assert_eq!(rstrip(b"a.,", one_of(",.")), b"a");
        let half = [0xed, 0xa0, 0x80, b'A'];
        assert_eq!(lowered(&half), [0xed, 0xa0, 0x80, b'a']);
        assert_eq!(each(&half).next(), Some((0, 0xd800)));
        let mut back = Vec::new();
        push(&mut back, 0xd800);
        assert_eq!(back, half[..3]);
    }

    #[test]
    fn a_letter_is_what_python_says() {
        assert!(is_word(0xaa) && is_word(0x4e00) && is_word(0xbd) && !is_word(0x301));
        assert!(!is_word(0x203f) && is_digit(0x661) && !is_digit(0xb2) && !is_word(0xd800));
        assert!(is_space(0x1c) && !is_space(0x200b));
        assert_eq!((lower(0x130), lower(0x212a)), (0x69, 0x6b));
    }
}
