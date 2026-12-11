// native/exec_guard/src/pyjson.rs
// Purpose: JSON as Python's json module reads it (json.loads of bytes: its encoding
//   detection, surrogatepass decoding, strict strings, NaN and Infinity, big integers and
//   their digit limit, duplicate keys, nesting limit), and str() and truthiness of what it
//   read, so the exec check reads the risk service's answer exactly as
//   adapters/_shared/injail/risk_client.py does. Also reads ExecGuard's own messages.
// Used by: risk.rs (answers), main.rs (ExecGuard's configuration and the test mode).

use crate::pystr::{self, S};

// A value json.loads returns.
#[derive(Clone, Debug, PartialEq)]
pub enum V {
    Null,
    Bool(bool),
    // An int, as its decimal digits (with a "-" for a negative one).
    Int(String),
    Float(f64),
    Str(S),
    List(Vec<V>),
    // A dict: keys in first-seen order, the last value of a repeated key.
    Dict(Vec<(S, V)>),
}

// Why json.loads failed: the Python exception's class name.
#[derive(Debug, PartialEq)]
pub enum Fail {
    // json.JSONDecodeError (a ValueError).
    Decode,
    // UnicodeDecodeError (a ValueError).
    Unicode,
    // ValueError (an integer past the 4300-digit limit).
    Value,
    // RecursionError (nesting deeper than Python's C recursion limit allows).
    Recursion,
}

impl Fail {
    // Returns: type(exc).__name__ of the exception Python raises.
    pub fn name(&self) -> &'static str {
        match self {
            Fail::Decode => "JSONDecodeError",
            Fail::Unicode => "UnicodeDecodeError",
            Fail::Value => "ValueError",
            Fail::Recursion => "RecursionError",
        }
    }
}

// How deep arrays and objects may nest before json.loads raises RecursionError (measured on
// Python 3.12 in a fresh thread: 9997 levels read, 9998 do not).
const MAX_DEPTH: usize = 9997;
// sys.int_info.default_max_str_digits.
const MAX_INT_DIGITS: usize = 4300;

impl V {
    // Returns: bool(value).
    pub fn truthy(&self) -> bool {
        match self {
            V::Null => false,
            V::Bool(b) => *b,
            V::Int(s) => s.trim_start_matches('-').trim_start_matches('0') != "",
            V::Float(f) => *f != 0.0,
            V::Str(s) => !s.is_empty(),
            V::List(l) => !l.is_empty(),
            V::Dict(d) => !d.is_empty(),
        }
    }

    // Returns: str(value).
    pub fn py_str(&self) -> S {
        match self {
            V::Str(s) => s.clone(),
            other => other.py_repr(),
        }
    }

    // Returns: repr(value).
    pub fn py_repr(&self) -> S {
        match self {
            V::Null => pystr::s("None"),
            V::Bool(true) => pystr::s("True"),
            V::Bool(false) => pystr::s("False"),
            V::Int(s) => pystr::s(s),
            V::Float(f) => pystr::s(&pystr::float_repr(*f)),
            V::Str(s) => pystr::repr(s),
            V::List(l) => {
                let mut out = pystr::s("[");
                for (i, v) in l.iter().enumerate() {
                    if i > 0 {
                        out.extend(pystr::s(", "));
                    }
                    out.extend(v.py_repr());
                }
                out.push(0x5D);
                out
            }
            V::Dict(d) => {
                let mut out = pystr::s("{");
                for (i, (k, v)) in d.iter().enumerate() {
                    if i > 0 {
                        out.extend(pystr::s(", "));
                    }
                    out.extend(pystr::repr(k));
                    out.extend(pystr::s(": "));
                    out.extend(v.py_repr());
                }
                out.push(0x7D);
                out
            }
        }
    }

    // Returns: dict.get(key) for a dict; None otherwise or when it is missing.
    pub fn get(&self, key: &str) -> Option<&V> {
        match self {
            V::Dict(d) => d.iter().find(|(k, _)| pystr::eq(k, key)).map(|(_, v)| v),
            _ => None,
        }
    }

    // Returns: The value as a str, if it is one.
    pub fn as_str(&self) -> Option<&S> {
        match self {
            V::Str(s) => Some(s),
            _ => None,
        }
    }
}

// Returns: The code points of ``b`` as json.loads(bytes) decodes them (detect_encoding,
//   then the codec with surrogatepass). Errors: Fail::Unicode.
fn decode(b: &[u8]) -> Result<S, Fail> {
    let bom32 = b.starts_with(&[0, 0, 0xFE, 0xFF]) || b.starts_with(&[0xFF, 0xFE, 0, 0]);
    let bom16 = b.starts_with(&[0xFE, 0xFF]) || b.starts_with(&[0xFF, 0xFE]);
    if bom32 {
        return utf32(&b[4..], b[0] == 0);
    }
    if bom16 {
        return utf16(&b[2..], b[0] == 0xFE);
    }
    if b.starts_with(&[0xEF, 0xBB, 0xBF]) {
        return utf8(&b[3..]);
    }
    if b.len() >= 4 {
        if b[0] == 0 {
            return if b[1] != 0 { utf16(b, true) } else { utf32(b, true) };
        }
        if b[1] == 0 {
            return if b[2] != 0 || b[3] != 0 { utf16(b, false) } else { utf32(b, false) };
        }
    } else if b.len() == 2 {
        if b[0] == 0 {
            return utf16(b, true);
        }
        if b[1] == 0 {
            return utf16(b, false);
        }
    }
    utf8(b)
}

// Returns: UTF-8 decoded with surrogatepass (an encoded surrogate is let through).
fn utf8(b: &[u8]) -> Result<S, Fail> {
    let mut out = S::with_capacity(b.len());
    let mut rest = b;
    while !rest.is_empty() {
        match std::str::from_utf8(rest) {
            Ok(s) => {
                out.extend(s.chars().map(|c| c as u32));
                break;
            }
            Err(e) => {
                let good = e.valid_up_to();
                // SAFETY: from_utf8 reported these bytes valid.
                out.extend(unsafe { std::str::from_utf8_unchecked(&rest[..good]) }.chars().map(|c| c as u32));
                let bad = &rest[good..];
                if bad.len() >= 3 && bad[0] == 0xED && (0xA0..=0xBF).contains(&bad[1]) && (0x80..=0xBF).contains(&bad[2]) {
                    out.push(0xD000 | ((bad[1] as u32 & 0x3F) << 6) | (bad[2] as u32 & 0x3F));
                    rest = &bad[3..];
                } else {
                    return Err(Fail::Unicode);
                }
            }
        }
    }
    Ok(out)
}

// Returns: UTF-16 (big-endian when ``be``) decoded with surrogatepass.
fn utf16(b: &[u8], be: bool) -> Result<S, Fail> {
    if b.len() % 2 != 0 {
        return Err(Fail::Unicode);
    }
    let units: Vec<u32> = b
        .chunks(2)
        .map(|p| if be { (p[0] as u32) << 8 | p[1] as u32 } else { (p[1] as u32) << 8 | p[0] as u32 })
        .collect();
    let mut out = S::with_capacity(units.len());
    let mut i = 0;
    while i < units.len() {
        let u = units[i];
        if (0xD800..0xDC00).contains(&u) && i + 1 < units.len() && (0xDC00..0xE000).contains(&units[i + 1]) {
            out.push(0x10000 + ((u - 0xD800) << 10) + (units[i + 1] - 0xDC00));
            i += 2;
        } else {
            out.push(u);
            i += 1;
        }
    }
    Ok(out)
}

// Returns: UTF-32 (big-endian when ``be``) decoded with surrogatepass.
fn utf32(b: &[u8], be: bool) -> Result<S, Fail> {
    if b.len() % 4 != 0 {
        return Err(Fail::Unicode);
    }
    let mut out = S::with_capacity(b.len() / 4);
    for p in b.chunks(4) {
        let u = if be {
            u32::from_be_bytes([p[0], p[1], p[2], p[3]])
        } else {
            u32::from_le_bytes([p[0], p[1], p[2], p[3]])
        };
        if u > 0x10FFFF {
            return Err(Fail::Unicode);
        }
        out.push(u);
    }
    Ok(out)
}

// The scanner over decoded text.
struct P<'a> {
    s: &'a [u32],
    i: usize,
    depth: usize,
}

impl P<'_> {
    // Skips JSON whitespace (space, tab, newline, carriage return).
    fn ws(&mut self) {
        while self.i < self.s.len() && matches!(self.s[self.i], 0x20 | 0x09 | 0x0A | 0x0D) {
            self.i += 1;
        }
    }

    // Returns: Whether the text at the cursor is ``t`` (consumed when it is).
    fn lit(&mut self, t: &str) -> bool {
        let t = pystr::s(t);
        if self.s.len() >= self.i + t.len() && self.s[self.i..self.i + t.len()] == t[..] {
            self.i += t.len();
            return true;
        }
        false
    }

    // Returns: The value at the cursor.
    fn value(&mut self) -> Result<V, Fail> {
        let c = *self.s.get(self.i).ok_or(Fail::Decode)?;
        match c {
            0x22 => {
                self.i += 1;
                Ok(V::Str(self.string()?))
            }
            0x7B => self.object(),
            0x5B => self.array(),
            0x6E if self.lit("null") => Ok(V::Null),
            0x74 if self.lit("true") => Ok(V::Bool(true)),
            0x66 if self.lit("false") => Ok(V::Bool(false)),
            0x4E if self.lit("NaN") => Ok(V::Float(f64::NAN)),
            0x49 if self.lit("Infinity") => Ok(V::Float(f64::INFINITY)),
            0x2D if self.lit("-Infinity") => Ok(V::Float(f64::NEG_INFINITY)),
            _ => self.number(),
        }
    }

    // Returns: The number at the cursor (int or float, as Python reads it).
    fn number(&mut self) -> Result<V, Fail> {
        let s = self.s;
        let start = self.i;
        let mut j = start;
        let digit = |k: usize| k < s.len() && (0x30..=0x39).contains(&s[k]);
        if j < s.len() && s[j] == 0x2D {
            j += 1;
        }
        if j < s.len() && s[j] == 0x30 {
            j += 1;
        } else if j < s.len() && (0x31..=0x39).contains(&s[j]) {
            while digit(j) {
                j += 1;
            }
        } else {
            return Err(Fail::Decode);
        }
        let int_end = j;
        let mut is_float = false;
        if j < s.len() && s[j] == 0x2E && digit(j + 1) {
            j += 1;
            while digit(j) {
                j += 1;
            }
            is_float = true;
        }
        if j < s.len() && (s[j] == 0x65 || s[j] == 0x45) {
            let mut k = j + 1;
            if k < s.len() && (s[k] == 0x2B || s[k] == 0x2D) {
                k += 1;
            }
            if digit(k) {
                while digit(k) {
                    k += 1;
                }
                j = k;
                is_float = true;
            }
        }
        self.i = j;
        let text: String = s[start..j].iter().map(|&c| c as u8 as char).collect();
        if is_float {
            return Ok(V::Float(text.parse().unwrap_or(f64::NAN)));
        }
        let digits = &text[if text.starts_with('-') { 1 } else { 0 }..int_end - start];
        if digits.len() > MAX_INT_DIGITS {
            return Err(Fail::Value);
        }
        if digits == "0" {
            return Ok(V::Int("0".into()));
        }
        Ok(V::Int(text))
    }

    // Returns: The string after an opening quote (strict: no control characters).
    fn string(&mut self) -> Result<S, Fail> {
        let s = self.s;
        let mut out = S::new();
        loop {
            let c = *s.get(self.i).ok_or(Fail::Decode)?;
            self.i += 1;
            match c {
                0x22 => return Ok(out),
                0x5C => {
                    let e = *s.get(self.i).ok_or(Fail::Decode)?;
                    self.i += 1;
                    match e {
                        0x22 | 0x5C | 0x2F => out.push(e),
                        0x62 => out.push(0x08),
                        0x66 => out.push(0x0C),
                        0x6E => out.push(0x0A),
                        0x72 => out.push(0x0D),
                        0x74 => out.push(0x09),
                        0x75 => {
                            let mut u = self.hex4(self.i)?;
                            self.i += 4;
                            if (0xD800..0xDC00).contains(&u) && self.i + 6 < s.len()
                                && s[self.i] == 0x5C && s[self.i + 1] == 0x75
                            {
                                let u2 = self.hex4(self.i + 2)?;
                                if (0xDC00..0xE000).contains(&u2) {
                                    u = 0x10000 + ((u - 0xD800) << 10) + (u2 - 0xDC00);
                                    self.i += 6;
                                }
                            }
                            out.push(u);
                        }
                        _ => return Err(Fail::Decode),
                    }
                }
                c if c < 0x20 => return Err(Fail::Decode),
                c => out.push(c),
            }
        }
    }

    // Returns: The four hex digits at ``at`` as a number. Errors: Decode.
    fn hex4(&self, at: usize) -> Result<u32, Fail> {
        if at + 4 > self.s.len() {
            return Err(Fail::Decode);
        }
        let mut v = 0u32;
        for &c in &self.s[at..at + 4] {
            let d = char::from_u32(c).and_then(|ch| ch.to_digit(16)).filter(|_| c < 0x80).ok_or(Fail::Decode)?;
            v = v * 16 + d;
        }
        Ok(v)
    }

    // Returns: The object at the cursor.
    fn object(&mut self) -> Result<V, Fail> {
        self.depth += 1;
        if self.depth > MAX_DEPTH {
            return Err(Fail::Recursion);
        }
        self.i += 1;
        let mut out: Vec<(S, V)> = Vec::new();
        self.ws();
        if self.s.get(self.i) == Some(&0x7D) {
            self.i += 1;
            self.depth -= 1;
            return Ok(V::Dict(out));
        }
        loop {
            if self.s.get(self.i) != Some(&0x22) {
                return Err(Fail::Decode);
            }
            self.i += 1;
            let key = self.string()?;
            self.ws();
            if self.s.get(self.i) != Some(&0x3A) {
                return Err(Fail::Decode);
            }
            self.i += 1;
            self.ws();
            let v = self.value()?;
            match out.iter_mut().find(|(k, _)| *k == key) {
                Some(slot) => slot.1 = v,
                None => out.push((key, v)),
            }
            self.ws();
            match self.s.get(self.i) {
                Some(&0x7D) => {
                    self.i += 1;
                    self.depth -= 1;
                    return Ok(V::Dict(out));
                }
                Some(&0x2C) => {
                    self.i += 1;
                    self.ws();
                }
                _ => return Err(Fail::Decode),
            }
        }
    }

    // Returns: The array at the cursor.
    fn array(&mut self) -> Result<V, Fail> {
        self.depth += 1;
        if self.depth > MAX_DEPTH {
            return Err(Fail::Recursion);
        }
        self.i += 1;
        let mut out = Vec::new();
        self.ws();
        if self.s.get(self.i) == Some(&0x5D) {
            self.i += 1;
            self.depth -= 1;
            return Ok(V::List(out));
        }
        loop {
            out.push(self.value()?);
            self.ws();
            match self.s.get(self.i) {
                Some(&0x5D) => {
                    self.i += 1;
                    self.depth -= 1;
                    return Ok(V::List(out));
                }
                Some(&0x2C) => {
                    self.i += 1;
                    self.ws();
                }
                _ => return Err(Fail::Decode),
            }
        }
    }
}

// Returns: json.loads(b) for bytes ``b``. Errors: the exception Python raises.
pub fn loads(b: &[u8]) -> Result<V, Fail> {
    let text = decode(b)?;
    loads_text(&text)
}

// Returns: json.loads(s) for decoded text (no BOM check: only bytes come here).
pub fn loads_text(s: &[u32]) -> Result<V, Fail> {
    let mut p = P { s, i: 0, depth: 0 };
    p.ws();
    let v = p.value()?;
    p.ws();
    if p.i != s.len() {
        return Err(Fail::Decode);
    }
    Ok(v)
}

// Appends ``v`` as json.dumps(v) writes it (ensure_ascii, ", " and ": " separators).
pub fn dumps(out: &mut Vec<u8>, v: &V) {
    match v {
        V::Null => out.extend_from_slice(b"null"),
        V::Bool(b) => out.extend_from_slice(if *b { b"true" } else { b"false" }),
        V::Int(s) => out.extend_from_slice(s.as_bytes()),
        V::Float(f) => out.extend_from_slice(match pystr::float_repr(*f).as_str() {
            "nan" => b"NaN".to_vec(),
            "inf" => b"Infinity".to_vec(),
            "-inf" => b"-Infinity".to_vec(),
            r => r.as_bytes().to_vec(),
        }.as_slice()),
        V::Str(s) => pystr::json_str_ascii(out, s),
        V::List(l) => {
            out.push(b'[');
            for (i, x) in l.iter().enumerate() {
                if i > 0 {
                    out.extend_from_slice(b", ");
                }
                dumps(out, x);
            }
            out.push(b']');
        }
        V::Dict(d) => {
            out.push(b'{');
            for (i, (k, x)) in d.iter().enumerate() {
                if i > 0 {
                    out.extend_from_slice(b", ");
                }
                pystr::json_str_ascii(out, k);
                out.extend_from_slice(b": ");
                dumps(out, x);
            }
            out.push(b'}');
        }
    }
}
