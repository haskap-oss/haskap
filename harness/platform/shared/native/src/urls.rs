// harness/platform/shared/native/src/urls.rs
// Purpose: The pieces of an address as Python's urllib.parse writes and reads them: percent-encoding, a query's names
//   and values, a form's.
// Used by: harness/platform/shared/native/src/entries (key_sign).

use std::borrow::Cow;

// Returns: ``text`` percent-encoded (urllib.parse.quote): letters, digits, "_.-~" and ``safe`` as they are.
pub fn quote(text: &[u8], safe: &str) -> String {
    let mut out = String::with_capacity(text.len());
    for b in text {
        if b.is_ascii_alphanumeric() || b"_.-~".contains(b) || safe.as_bytes().contains(b) {
            out.push(char::from(*b));
        } else {
            out.push_str(&format!("%{b:02X}"));
        }
    }
    out
}

// Returns: The bytes ``text`` stands for (urllib.parse.unquote_to_bytes): "%" and two hex digits one byte.
pub fn unquoted_bytes(text: &[u8]) -> Vec<u8> {
    let hex = |b: Option<&u8>| b.and_then(|b| char::from(*b).to_digit(16));
    let mut out = Vec::with_capacity(text.len());
    let mut at = 0;
    while let Some(b) = text.get(at) {
        match (b, hex(text.get(at + 1)), hex(text.get(at + 2))) {
            (b'%', Some(high), Some(low)) => {
                out.push((high * 16 + low) as u8);
                at += 3;
            }
            _ => {
                out.push(*b);
                at += 1;
            }
        }
    }
    out
}

// Returns: ``text`` with what is percent-encoded in it read as UTF-8 (urllib.parse.unquote), what is none as the
//   replacement character.
pub fn unquote(text: &str) -> Cow<'_, str> {
    if !text.contains('%') {
        return text.into();
    }
    // (Each run of ASCII is read by itself, as Python does.)
    let mut out = String::with_capacity(text.len());
    for run in text
        .as_bytes()
        .chunk_by(|a, b| a.is_ascii() == b.is_ascii())
    {
        if run[0].is_ascii() {
            out.push_str(&String::from_utf8_lossy(&unquoted_bytes(run)));
        } else {
            out.push_str(&String::from_utf8_lossy(run));
        }
    }
    out.into()
}

// Returns: As unquote, "+" a space (urllib.parse.unquote_plus).
pub fn unquote_plus(text: &str) -> String {
    unquote(&text.replace('+', " ")).into_owned()
}

// Returns: The (name, value) pairs of ``query`` in order, blank ones kept (urllib.parse.parse_qsl).
pub fn pairs(query: &str) -> Vec<(String, String)> {
    let all = query.split('&').filter(|pair| !pair.is_empty());
    all.map(|pair| {
        let (name, value) = pair.split_once('=').unwrap_or((pair, ""));
        (unquote_plus(name), unquote_plus(value))
    })
    .collect()
}

// Returns: The value of ``name`` in ``pairs``, the last one given.
pub fn last<'a>(pairs: &'a [(String, String)], name: &str) -> Option<&'a str> {
    let found = pairs.iter().rev().find(|(n, _)| n == name);
    found.map(|(_, value)| value.as_str())
}
