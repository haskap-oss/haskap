// native/exec_guard/src/pystr.rs
// Purpose: Python's str as the exec check's Python reference sees it: a list of code points
//   (lone surrogates included, as os.fsdecode's surrogateescape makes them), with the few
//   str, os.path, json.dumps, repr, float repr, round and OSError behaviours the port must
//   reproduce byte for byte.
// Used by: every other module of the exec check.

use crate::pytables;

// A Python str: its code points.
pub type S = Vec<u32>;

// Returns: The code points of a Rust string.
pub fn s(x: &str) -> S {
    x.chars().map(|c| c as u32).collect()
}

// Returns: Whether code point c is in one of the sorted inclusive ranges of table t.
pub fn in_ranges(t: &[(u32, u32)], c: u32) -> bool {
    let mut lo = 0usize;
    let mut hi = t.len();
    while lo < hi {
        let mid = (lo + hi) / 2;
        let (a, b) = t[mid];
        if c < a {
            hi = mid;
        } else if c > b {
            lo = mid + 1;
        } else {
            return true;
        }
    }
    false
}

// Returns: Whether c is a word character to Python's re (\w: str.isalnum, or _).
pub fn is_word(c: u32) -> bool {
    if c < 0x80 {
        let b = c as u8;
        return b.is_ascii_alphanumeric() || b == b'_';
    }
    in_ranges(pytables::WORD, c)
}

// Returns: Whether c is a decimal digit to Python's re (\d).
pub fn is_digit(c: u32) -> bool {
    if c < 0x80 {
        return (c as u8).is_ascii_digit();
    }
    in_ranges(pytables::DIGIT, c)
}

// Returns: Whether c is whitespace to Python (str.isspace, re's \s).
pub fn is_space(c: u32) -> bool {
    in_ranges(pytables::SPACE, c)
}

// Returns: Whether c is printable to Python (str.isprintable).
pub fn is_printable(c: u32) -> bool {
    in_ranges(pytables::PRINTABLE, c)
}

// Returns: Whether c ends a line to str.splitlines.
pub fn is_line_break(c: u32) -> bool {
    pytables::LINE_BREAKS.contains(&c)
}

// Returns: ``b`` decoded as os.fsdecode decodes it (UTF-8, surrogateescape: each byte of an
//   invalid sequence becomes U+DC80..U+DCFF).
pub fn fsdecode(b: &[u8]) -> S {
    let mut out = Vec::with_capacity(b.len());
    for chunk in b.utf8_chunks() {
        out.extend(chunk.valid().chars().map(|c| c as u32));
        out.extend(chunk.invalid().iter().map(|&x| 0xDC00 + x as u32));
    }
    out
}

// Returns: ``s`` encoded as os.fsencode encodes it, or None where it cannot be (a surrogate
//   that surrogateescape did not make).
pub fn fsencode(s: &[u32]) -> Option<Vec<u8>> {
    let mut out = Vec::with_capacity(s.len());
    for &c in s {
        if (0xDC80..=0xDCFF).contains(&c) {
            out.push((c - 0xDC00) as u8);
        } else {
            let ch = char::from_u32(c)?;
            let mut buf = [0u8; 4];
            out.extend_from_slice(ch.encode_utf8(&mut buf).as_bytes());
        }
    }
    Some(out)
}

// Returns: ``s`` encoded as str.encode("utf-8", "replace") does (a lone surrogate is "?").
pub fn utf8_replace(s: &[u32]) -> Vec<u8> {
    let mut out = Vec::with_capacity(s.len());
    push_utf8_replace(&mut out, s);
    out
}

// Appends ``s`` encoded as str.encode("utf-8", "replace") does.
pub fn push_utf8_replace(out: &mut Vec<u8>, s: &[u32]) {
    for &c in s {
        match char::from_u32(c) {
            Some(ch) if c < 0x80 => out.push(ch as u8),
            Some(ch) => {
                let mut buf = [0u8; 4];
                out.extend_from_slice(ch.encode_utf8(&mut buf).as_bytes());
            }
            None => out.push(b'?'),
        }
    }
}

// Returns: ``s`` as a Rust string (a lone surrogate becomes U+FFFD); for messages only.
pub fn lossy(s: &[u32]) -> String {
    s.iter().map(|&c| char::from_u32(c).unwrap_or('\u{FFFD}')).collect()
}

// Returns: os.path.basename(s): what follows its last "/".
pub fn basename(s: &[u32]) -> &[u32] {
    match s.iter().rposition(|&c| c == '/' as u32) {
        Some(i) => &s[i + 1..],
        None => s,
    }
}

// Returns: Whether ``s`` equals the ASCII/Unicode text ``t``.
pub fn eq(s: &[u32], t: &str) -> bool {
    let mut it = s.iter();
    for ch in t.chars() {
        match it.next() {
            Some(&c) if c == ch as u32 => {}
            _ => return false,
        }
    }
    it.next().is_none()
}

// Returns: s.startswith(t).
pub fn starts(s: &[u32], t: &str) -> bool {
    let mut it = s.iter();
    for ch in t.chars() {
        match it.next() {
            Some(&c) if c == ch as u32 => {}
            _ => return false,
        }
    }
    true
}

// Returns: s.endswith(t).
pub fn ends(s: &[u32], t: &str) -> bool {
    let t: Vec<u32> = t.chars().map(|c| c as u32).collect();
    s.len() >= t.len() && s[s.len() - t.len()..] == t[..]
}

// Returns: The index of the first occurrence of ``t`` in ``s`` (str.find), or None.
pub fn find(s: &[u32], t: &[u32]) -> Option<usize> {
    if t.is_empty() {
        return Some(0);
    }
    if t.len() > s.len() {
        return None;
    }
    (0..=s.len() - t.len()).find(|&i| s[i..i + t.len()] == t[..])
}

// Returns: t in s, for an ASCII/Unicode needle.
pub fn contains(s: &[u32], t: &str) -> bool {
    find(s, &self::s(t)).is_some()
}

// Returns: Whether every code point of s is ASCII (str.isascii).
pub fn is_ascii(s: &[u32]) -> bool {
    s.iter().all(|&c| c < 0x80)
}

// Appends ``s`` as json.dumps(..., ensure_ascii=False) writes a string, then encoded as
// .encode("utf-8", "replace") (a lone surrogate is "?").
pub fn json_str(out: &mut Vec<u8>, s: &[u32]) {
    out.push(b'"');
    for &c in s {
        match c {
            0x22 => out.extend_from_slice(b"\\\""),
            0x5C => out.extend_from_slice(b"\\\\"),
            0x0A => out.extend_from_slice(b"\\n"),
            0x0D => out.extend_from_slice(b"\\r"),
            0x09 => out.extend_from_slice(b"\\t"),
            0x08 => out.extend_from_slice(b"\\b"),
            0x0C => out.extend_from_slice(b"\\f"),
            c if c < 0x20 => out.extend_from_slice(format!("\\u{:04x}", c).as_bytes()),
            c => push_utf8_replace(out, &[c]),
        }
    }
    out.push(b'"');
}

// Appends ``s`` as json.dumps(...) writes a string by default (ensure_ascii=True).
pub fn json_str_ascii(out: &mut Vec<u8>, s: &[u32]) {
    out.push(b'"');
    for &c in s {
        match c {
            0x22 => out.extend_from_slice(b"\\\""),
            0x5C => out.extend_from_slice(b"\\\\"),
            0x0A => out.extend_from_slice(b"\\n"),
            0x0D => out.extend_from_slice(b"\\r"),
            0x09 => out.extend_from_slice(b"\\t"),
            0x08 => out.extend_from_slice(b"\\b"),
            0x0C => out.extend_from_slice(b"\\f"),
            0x20..=0x7E => out.push(c as u8),
            c if c > 0xFFFF => {
                let v = c - 0x10000;
                let hi = 0xD800 | ((v >> 10) & 0x3FF);
                let lo = 0xDC00 | (v & 0x3FF);
                out.extend_from_slice(format!("\\u{:04x}\\u{:04x}", hi, lo).as_bytes());
            }
            c => out.extend_from_slice(format!("\\u{:04x}", c).as_bytes()),
        }
    }
    out.push(b'"');
}

// Returns: repr(s), as Python writes a str.
pub fn repr(s: &[u32]) -> S {
    let has_single = s.contains(&0x27);
    let has_double = s.contains(&0x22);
    let quote = if has_single && !has_double { 0x22 } else { 0x27 };
    let mut out = vec![quote];
    for &c in s {
        if c == quote || c == 0x5C {
            out.push(0x5C);
            out.push(c);
        } else if c == 0x09 {
            out.extend(self::s("\\t"));
        } else if c == 0x0A {
            out.extend(self::s("\\n"));
        } else if c == 0x0D {
            out.extend(self::s("\\r"));
        } else if c < 0x20 || c == 0x7F {
            out.extend(self::s(&format!("\\x{:02x}", c)));
        } else if c < 0x7F {
            out.push(c);
        } else if is_printable(c) {
            out.push(c);
        } else if c <= 0xFF {
            out.extend(self::s(&format!("\\x{:02x}", c)));
        } else if c <= 0xFFFF {
            out.extend(self::s(&format!("\\u{:04x}", c)));
        } else {
            out.extend(self::s(&format!("\\U{:08x}", c)));
        }
    }
    out.push(quote);
    out
}

// Returns: repr(x) for a Python float: the shortest digits that read back as x, in fixed
//   notation unless the exponent is below -4 or above 15.
pub fn float_repr(x: f64) -> String {
    if x.is_nan() {
        return "nan".into();
    }
    if x.is_infinite() {
        return if x > 0.0 { "inf".into() } else { "-inf".into() };
    }
    if x == 0.0 {
        return if x.is_sign_negative() { "-0.0".into() } else { "0.0".into() };
    }
    let neg = x < 0.0;
    // Splits a LowerExp rendering into its digits and exponent.
    let split = |e: &str| -> (String, i32) {
        let (mant, exp) = e.split_once('e').unwrap_or((e, "0"));
        (mant.chars().filter(|c| *c != '.').collect(), exp.parse().unwrap_or(0))
    };
    let (mut digits, mut exp) = split(&format!("{:e}", x.abs()));
    // Of the strings of that length that read back as x, Python's is the nearest to x (ties
    // to even); Rust's shortest may be the other one.
    let nearest = format!("{:.*e}", digits.len() - 1, x.abs());
    if nearest.parse::<f64>() == Ok(x.abs()) {
        (digits, exp) = split(&nearest);
    }
    let n = digits.len() as i32;
    let decpt = exp + 1;
    let mut out = String::new();
    if neg {
        out.push('-');
    }
    if decpt <= -4 || decpt > 16 {
        out.push_str(&digits[..1]);
        if n > 1 {
            out.push('.');
            out.push_str(&digits[1..]);
        }
        let e = decpt - 1;
        out.push_str(&format!("e{}{:02}", if e < 0 { '-' } else { '+' }, e.abs()));
    } else if decpt <= 0 {
        out.push_str("0.");
        out.push_str(&"0".repeat((-decpt) as usize));
        out.push_str(&digits);
    } else if decpt >= n {
        out.push_str(&digits);
        out.push_str(&"0".repeat((decpt - n) as usize));
        out.push_str(".0");
    } else {
        out.push_str(&digits[..decpt as usize]);
        out.push('.');
        out.push_str(&digits[decpt as usize..]);
    }
    out
}

// Returns: round(x, nd) as Python rounds a float: the exact value correctly rounded (ties
//   to even) to nd decimals, read back as the nearest float.
pub fn round(x: f64, nd: usize) -> f64 {
    if !x.is_finite() {
        return x;
    }
    format!("{:.*}", nd, x).parse().unwrap_or(x)
}

// Returns: The name of the OSError subclass Python raises for errno ``e``.
pub fn os_error_name(e: i32) -> &'static str {
    match e {
        libc::EAGAIN | libc::EALREADY | libc::EINPROGRESS => "BlockingIOError",
        libc::ECHILD => "ChildProcessError",
        libc::EPIPE | libc::ESHUTDOWN => "BrokenPipeError",
        libc::ECONNABORTED => "ConnectionAbortedError",
        libc::ECONNREFUSED => "ConnectionRefusedError",
        libc::ECONNRESET => "ConnectionResetError",
        libc::EEXIST => "FileExistsError",
        libc::ENOENT => "FileNotFoundError",
        libc::EISDIR => "IsADirectoryError",
        libc::ENOTDIR => "NotADirectoryError",
        libc::EINTR => "InterruptedError",
        libc::EACCES | libc::EPERM => "PermissionError",
        libc::ESRCH => "ProcessLookupError",
        libc::ETIMEDOUT => "TimeoutError",
        _ => "OSError",
    }
}

// Returns: os.strerror(e): the C library's text for errno ``e``.
pub fn strerror(e: i32) -> String {
    let mut buf = [0 as libc::c_char; 256];
    // SAFETY: buf is writable and its length is passed; the XSI strerror_r NUL-terminates.
    let rc = unsafe { libc::strerror_r(e, buf.as_mut_ptr(), buf.len()) };
    if rc != 0 {
        return format!("Unknown error {}", e);
    }
    // SAFETY: strerror_r wrote a NUL-terminated string into buf.
    unsafe { std::ffi::CStr::from_ptr(buf.as_ptr()) }.to_string_lossy().into_owned()
}

// Returns: str(OSError(e, strerror(e))): "[Errno e] text".
pub fn os_error_text(e: i32) -> String {
    format!("[Errno {}] {}", e, strerror(e))
}

// Returns: The last OS error number.
pub fn errno() -> i32 {
    std::io::Error::last_os_error().raw_os_error().unwrap_or(0)
}
