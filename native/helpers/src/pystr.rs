// native/helpers/src/pystr.rs
// Purpose: Python's str, as the helpers' Python originals see text: a sequence of code points in
//   which a lone surrogate is a character like any other (what json.loads makes of "\ud800", and
//   what surrogateescape makes of a byte that is not UTF-8). With it, the codecs those originals
//   go through (UTF-8 strict, surrogateescape, surrogatepass and replace; json's UTF-16 and
//   UTF-32 detection), and the str methods they call: repr(), isspace()/strip(), isalnum(),
//   isascii(), shlex.quote() and shlex.join(), and the backslashreplace sys.stderr writes with.
// Used by: every other module of native/helpers.

use crate::tables;

// A Python str: one u32 per code point (surrogates included).
pub type S = Vec<u32>;

// Returns: ``text`` as a Python str.
pub fn s(text: &str) -> S {
    text.chars().map(|c| c as u32).collect()
}

// Appends ``text`` to ``out``.
pub fn push(out: &mut S, text: &str) {
    out.extend(text.chars().map(|c| c as u32));
}

// Returns: The code points of a valid UTF-8 ``bytes`` (the caller checked it).
fn push_valid(out: &mut S, bytes: &[u8]) {
    // Safe: the caller passes only what from_utf8 accepted.
    out.extend(unsafe { std::str::from_utf8_unchecked(bytes) }.chars().map(|c| c as u32));
}

// Returns: ``bytes`` decoded as UTF-8 with surrogateescape (os.fsdecode, sys.argv, os.environ,
//   and sys.stdin in the C and C.UTF-8 locales): each byte of an invalid sequence becomes
//   U+DC80 + byte, exactly where Python's decoder reports its errors.
pub fn decode_surrogateescape(bytes: &[u8]) -> S {
    let mut out = Vec::with_capacity(bytes.len());
    let mut rest = bytes;
    loop {
        match std::str::from_utf8(rest) {
            Ok(_) => {
                push_valid(&mut out, rest);
                return out;
            }
            Err(e) => {
                let good = e.valid_up_to();
                push_valid(&mut out, &rest[..good]);
                let bad = e.error_len().unwrap_or(rest.len() - good);
                for &b in &rest[good..good + bad] {
                    out.push(0xDC00 + b as u32);
                }
                rest = &rest[good + bad..];
            }
        }
    }
}

// Returns: ``bytes`` decoded as UTF-8 with errors="replace" (one U+FFFD per invalid sequence,
//   where Python's decoder reports each).
pub fn decode_replace(bytes: &[u8]) -> S {
    let mut out = Vec::with_capacity(bytes.len());
    let mut rest = bytes;
    loop {
        match std::str::from_utf8(rest) {
            Ok(_) => {
                push_valid(&mut out, rest);
                return out;
            }
            Err(e) => {
                let good = e.valid_up_to();
                push_valid(&mut out, &rest[..good]);
                out.push(0xFFFD);
                let bad = e.error_len().unwrap_or(rest.len() - good);
                rest = &rest[good + bad..];
            }
        }
    }
}

// Returns: ``bytes`` decoded as strict UTF-8, or None (a UnicodeDecodeError).
pub fn decode_strict(bytes: &[u8]) -> Option<S> {
    std::str::from_utf8(bytes).ok().map(|t| t.chars().map(|c| c as u32).collect())
}

// Returns: ``bytes`` decoded as UTF-8 with surrogatepass (an encoded surrogate, ED A0..BF xx, is
//   that surrogate), or None for anything else invalid.
fn decode_utf8_surrogatepass(bytes: &[u8]) -> Option<S> {
    let mut out = Vec::with_capacity(bytes.len());
    let mut rest = bytes;
    loop {
        match std::str::from_utf8(rest) {
            Ok(_) => {
                push_valid(&mut out, rest);
                return Some(out);
            }
            Err(e) => {
                let good = e.valid_up_to();
                push_valid(&mut out, &rest[..good]);
                let r = &rest[good..];
                if r.len() >= 3 && r[0] == 0xED && (0xA0..=0xBF).contains(&r[1])
                    && (0x80..=0xBF).contains(&r[2]) {
                    out.push(0xD000 | ((r[1] as u32 & 0x3F) << 6) | (r[2] as u32 & 0x3F));
                    rest = &r[3..];
                } else {
                    return None;
                }
            }
        }
    }
}

// Returns: UTF-16 code units ``units`` as code points (a high surrogate followed by a low one
//   joined, any other surrogate kept: surrogatepass).
fn join_utf16(units: impl Iterator<Item = u32>) -> S {
    let units: Vec<u32> = units.collect();
    let mut out = Vec::with_capacity(units.len());
    let mut i = 0;
    while i < units.len() {
        let u = units[i];
        if (0xD800..0xDC00).contains(&u) && i + 1 < units.len()
            && (0xDC00..0xE000).contains(&units[i + 1]) {
            out.push(0x10000 + ((u - 0xD800) << 10) + (units[i + 1] - 0xDC00));
            i += 2;
        } else {
            out.push(u);
            i += 1;
        }
    }
    out
}

// Returns: bytes ``b`` as json.loads decodes bytes: its encoding by json.detect_encoding (UTF-32
//   or UTF-16 by BOM, UTF-8 with a BOM, UTF-16/32 by where the zero bytes are, else UTF-8), with
//   surrogatepass; None where that decoding fails (a UnicodeDecodeError).
pub fn decode_json_bytes(b: &[u8]) -> Option<S> {
    let enc = if b.starts_with(&[0, 0, 0xFE, 0xFF]) || b.starts_with(&[0xFF, 0xFE, 0, 0]) {
        "utf-32"
    } else if b.starts_with(&[0xFE, 0xFF]) || b.starts_with(&[0xFF, 0xFE]) {
        "utf-16"
    } else if b.starts_with(&[0xEF, 0xBB, 0xBF]) {
        "utf-8-sig"
    } else if b.len() >= 4 {
        if b[0] == 0 {
            if b[1] != 0 { "utf-16-be" } else { "utf-32-be" }
        } else if b[1] == 0 {
            if b[2] != 0 || b[3] != 0 { "utf-16-le" } else { "utf-32-le" }
        } else {
            "utf-8"
        }
    } else if b.len() == 2 {
        if b[0] == 0 { "utf-16-be" } else if b[1] == 0 { "utf-16-le" } else { "utf-8" }
    } else {
        "utf-8"
    };
    match enc {
        "utf-8" => decode_utf8_surrogatepass(b),
        "utf-8-sig" => decode_utf8_surrogatepass(&b[3..]),
        "utf-16" | "utf-16-le" | "utf-16-be" => {
            let (le, body) = match enc {
                "utf-16" => (b[0] == 0xFF, &b[2..]),
                "utf-16-le" => (true, b),
                _ => (false, b),
            };
            if body.len() % 2 != 0 {
                return None;
            }
            Some(join_utf16(body.chunks(2).map(|c| if le {
                c[0] as u32 | (c[1] as u32) << 8
            } else {
                (c[0] as u32) << 8 | c[1] as u32
            })))
        }
        _ => {
            let (le, body) = match enc {
                "utf-32" => (b[0] == 0xFF, &b[4..]),
                "utf-32-le" => (true, b),
                _ => (false, b),
            };
            if body.len() % 4 != 0 {
                return None;
            }
            let mut out = Vec::with_capacity(body.len() / 4);
            for c in body.chunks(4) {
                let v = if le {
                    u32::from_le_bytes([c[0], c[1], c[2], c[3]])
                } else {
                    u32::from_be_bytes([c[0], c[1], c[2], c[3]])
                };
                if v > 0x10FFFF {
                    return None;
                }
                out.push(v);
            }
            Some(out)
        }
    }
}

// Appends code point ``c`` to ``out`` as UTF-8 (a surrogate as its three bytes, surrogatepass).
fn push_utf8(out: &mut Vec<u8>, c: u32) {
    if c < 0x80 {
        out.push(c as u8);
    } else if c < 0x800 {
        out.extend([0xC0 | (c >> 6) as u8, 0x80 | (c & 0x3F) as u8]);
    } else if c < 0x10000 {
        out.extend([0xE0 | (c >> 12) as u8, 0x80 | ((c >> 6) & 0x3F) as u8,
                    0x80 | (c & 0x3F) as u8]);
    } else {
        out.extend([0xF0 | (c >> 18) as u8, 0x80 | ((c >> 12) & 0x3F) as u8,
                    0x80 | ((c >> 6) & 0x3F) as u8, 0x80 | (c & 0x3F) as u8]);
    }
}

// Returns: ``text`` encoded as UTF-8 with surrogateescape (os.fsencode: what reaches execve and a
//   socket's path), or Err((start, end)) of the first run of surrogates it cannot encode.
pub fn encode_surrogateescape(text: &[u32]) -> Result<Vec<u8>, (usize, usize)> {
    let mut out = Vec::with_capacity(text.len());
    let mut i = 0;
    while i < text.len() {
        let c = text[i];
        if (0xDC80..=0xDCFF).contains(&c) {
            out.push((c - 0xDC00) as u8);
        } else if (0xD800..0xE000).contains(&c) {
            let mut j = i + 1;
            while j < text.len() && (0xD800..0xE000).contains(&text[j])
                && !(0xDC80..=0xDCFF).contains(&text[j]) {
                j += 1;
            }
            return Err((i, j));
        } else {
            push_utf8(&mut out, c);
        }
        i += 1;
    }
    Ok(out)
}

// Returns: ``text`` encoded as strict UTF-8 (str.encode()), or Err((start, end)) of the first
//   run of surrogates (UnicodeEncodeError's position).
pub fn encode_strict(text: &[u32]) -> Result<Vec<u8>, (usize, usize)> {
    let mut out = Vec::with_capacity(text.len());
    let mut i = 0;
    while i < text.len() {
        let c = text[i];
        if (0xD800..0xE000).contains(&c) {
            let mut j = i + 1;
            while j < text.len() && (0xD800..0xE000).contains(&text[j]) {
                j += 1;
            }
            return Err((i, j));
        }
        push_utf8(&mut out, c);
        i += 1;
    }
    Ok(out)
}

// Returns: ``text`` as UTF-8 for a stream whose errors handler is ``errors``: "backslashreplace"
//   (sys.stderr: a surrogate as \udXXX), "surrogateescape" (sys.stdout in the C and C.UTF-8
//   locales) or "strict" (where a surrogate would raise; the helpers never write one there).
pub fn encode_stream(text: &[u32], errors: &str) -> Vec<u8> {
    let mut out = Vec::with_capacity(text.len());
    for &c in text {
        if (0xD800..0xE000).contains(&c) {
            if errors == "surrogateescape" && (0xDC80..=0xDCFF).contains(&c) {
                out.push((c - 0xDC00) as u8);
            } else {
                out.extend(format!("\\u{:04x}", c).bytes());
            }
        } else {
            push_utf8(&mut out, c);
        }
    }
    out
}

// Returns: Whether ``c`` is str.isspace() (Python's whitespace: bidirectional WS, B or S, or
//   category Zs).
pub fn isspace(c: u32) -> bool {
    matches!(c, 0x09..=0x0D | 0x1C..=0x20 | 0x85 | 0xA0 | 0x1680 | 0x2000..=0x200A | 0x2028
                | 0x2029 | 0x202F | 0x205F | 0x3000)
}

// Returns: ``text``.strip().
pub fn strip(text: &[u32]) -> S {
    let start = text.iter().position(|&c| !isspace(c)).unwrap_or(text.len());
    let end = text.iter().rposition(|&c| !isspace(c)).map(|i| i + 1).unwrap_or(start);
    text[start..end.max(start)].to_vec()
}

// Returns: Whether ``c`` lies in one of ``table``'s inclusive ranges.
fn in_ranges(table: &[(u32, u32)], c: u32) -> bool {
    table.binary_search_by(|&(a, b)| {
        if b < c {
            std::cmp::Ordering::Less
        } else if a > c {
            std::cmp::Ordering::Greater
        } else {
            std::cmp::Ordering::Equal
        }
    }).is_ok()
}

// Returns: Whether ``c`` is str.isalnum().
pub fn isalnum(c: u32) -> bool {
    in_ranges(&tables::ALNUM, c)
}

// Returns: Whether ``c`` is str.isprintable().
pub fn isprintable(c: u32) -> bool {
    in_ranges(&tables::PRINTABLE, c)
}

// Returns: repr(``text``): quoted as Python does (single quotes unless it holds a single quote
//   and no double quote), backslash, the quote, \t \n \r and each character that is not
//   printable escaped (\xNN, \uNNNN, \UNNNNNNNN).
pub fn repr(text: &[u32], out: &mut S) {
    let quote = if text.contains(&('\'' as u32)) && !text.contains(&('"' as u32)) {
        '"' as u32
    } else {
        '\'' as u32
    };
    out.push(quote);
    for &c in text {
        if c == quote || c == '\\' as u32 {
            out.push('\\' as u32);
            out.push(c);
        } else if c == '\t' as u32 {
            push(out, "\\t");
        } else if c == '\n' as u32 {
            push(out, "\\n");
        } else if c == '\r' as u32 {
            push(out, "\\r");
        } else if c < 0x20 || c == 0x7F {
            push(out, &format!("\\x{:02x}", c));
        } else if c < 0x7F || isprintable(c) {
            out.push(c);
        } else if c <= 0xFF {
            push(out, &format!("\\x{:02x}", c));
        } else if c <= 0xFFFF {
            push(out, &format!("\\u{:04x}", c));
        } else {
            push(out, &format!("\\U{:08x}", c));
        }
    }
    out.push(quote);
}

// Returns: shlex.quote(``text``).
pub fn shlex_quote(text: &[u32]) -> S {
    if text.is_empty() {
        return s("''");
    }
    let safe = text.iter().all(|&c| c < 0x80 && {
        let b = c as u8;
        b.is_ascii_alphanumeric() || b"%+,-./:=@_".contains(&b)
    });
    if safe {
        return text.to_vec();
    }
    let mut out = Vec::with_capacity(text.len() + 2);
    out.push('\'' as u32);
    for &c in text {
        if c == '\'' as u32 {
            push(&mut out, "'\"'\"'");
        } else {
            out.push(c);
        }
    }
    out.push('\'' as u32);
    out
}

// Returns: shlex.join(``parts``).
pub fn shlex_join(parts: &[S]) -> S {
    let mut out = Vec::new();
    for (i, p) in parts.iter().enumerate() {
        if i > 0 {
            out.push(' ' as u32);
        }
        out.extend(shlex_quote(p));
    }
    out
}

// Returns: Whether ``needle`` occurs in ``hay`` (Python's ``needle in hay`` for two str).
pub fn contains(hay: &[u32], needle: &[u32]) -> bool {
    needle.is_empty() || hay.windows(needle.len()).any(|w| w == needle)
}

// Returns: ``text`` with every ``from`` replaced by ``to`` (str.replace).
pub fn replace(text: &[u32], from: &[u32], to: &[u32]) -> S {
    if from.is_empty() {
        // str.replace("", x) puts x between every character; the helpers never ask for it.
        return text.to_vec();
    }
    let mut out = Vec::with_capacity(text.len());
    let mut i = 0;
    while i < text.len() {
        if text[i..].starts_with(from) {
            out.extend_from_slice(to);
            i += from.len();
        } else {
            out.push(text[i]);
            i += 1;
        }
    }
    out
}
