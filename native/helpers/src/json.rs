// native/helpers/src/json.rs
// Purpose: The values json.loads gives the helpers' Python originals, and what those originals
//   then do with them, with Python's exact results:
//   * parse: json.loads of a str (its C scanner: NaN, Infinity and -Infinity, a later duplicate
//     key's value at the first one's place, lone surrogates from \u escapes, control characters
//     refused, ints of more than 4300 digits refused as ValueError, a str starting with a BOM
//     refused, and RecursionError past the depth Python's stack reaches);
//   * dumps: json.dumps with its default separators, ensure_ascii on or off, floats as repr();
//   * str()/repr(), truthiness, ==, ``in`` and .get()/[] as Python applies them to such values,
//     each failure the exception Python raises (only its type name ever reaches an output).
// Used by: risk.rs, pretooluse.rs, meter.rs.

use crate::pyerr::{PyErr, PyResult};
use crate::pyfloat;
use crate::pystr::{self, S};

// Python 3.14's limits on this PC with its default 8 MiB stack (Python's own are stack-based,
// so another stack size moves them: docs/reference/architecture.md, In-jail helpers): the
// containers json.loads enters before RecursionError, and the depths json.dumps and repr() reach.
pub const PARSE_DEPTH: usize = 57919;
pub const DUMPS_DEPTH: usize = 57921;
pub const REPR_DEPTH: usize = 47392;
// The depth all three stop at instead when the helper runs on the process's own stack (no
// thread with Python's could be made: an address-space limit), which that stack always holds.
const SHALLOW_DEPTH: usize = 1500;
static SHALLOW: std::sync::atomic::AtomicBool = std::sync::atomic::AtomicBool::new(false);

// Makes every depth limit SHALLOW_DEPTH (see above).
pub fn shallow() {
    SHALLOW.store(true, std::sync::atomic::Ordering::Relaxed);
}

// Returns: ``limit``, or SHALLOW_DEPTH on the process's own stack.
fn limit(limit: usize) -> usize {
    if SHALLOW.load(std::sync::atomic::Ordering::Relaxed) { SHALLOW_DEPTH } else { limit }
}
// int(str)'s default limit on digits (sys.get_int_max_str_digits()).
const INT_MAX_DIGITS: usize = 4300;

// A value json.loads returns.
#[derive(Clone, Debug)]
pub enum Value {
    Null,
    Bool(bool),
    // An int, as str(int) writes it.
    Int(String),
    Float(f64),
    Str(S),
    Arr(Vec<Value>),
    // A dict: its keys in insertion order, each once.
    Obj(Vec<(S, Value)>),
}

use Value::*;

// The scanner over one str.
struct Parser<'a> {
    t: &'a [u32],
    depth: usize,
}

// Returns: A JSONDecodeError.
fn bad() -> PyErr {
    PyErr::new("JSONDecodeError", "")
}

impl<'a> Parser<'a> {
    // Returns: The index after the whitespace (space, tab, newline, return) at ``i``.
    fn ws(&self, mut i: usize) -> usize {
        while i < self.t.len() && matches!(self.t[i], 0x20 | 0x09 | 0x0A | 0x0D) {
            i += 1;
        }
        i
    }

    // Returns: Whether ``word`` is at ``i``.
    fn at(&self, i: usize, word: &str) -> bool {
        let w: Vec<u32> = word.chars().map(|c| c as u32).collect();
        self.t.len() >= i + w.len() && self.t[i..i + w.len()] == w[..]
    }

    // Returns: (the value at ``i``, the index after it). Errors: JSONDecodeError (Python's
    //   StopIteration, "Expecting value", included), ValueError, RecursionError.
    fn value(&mut self, i: usize) -> PyResult<(Value, usize)> {
        if i >= self.t.len() {
            return Err(bad());
        }
        let c = self.t[i];
        match c {
            0x22 => {
                let (s, n) = self.string(i + 1)?;
                Ok((Str(s), n))
            }
            0x7B | 0x5B => {
                if self.depth >= limit(PARSE_DEPTH) {
                    return Err(PyErr::new("RecursionError", "maximum recursion depth exceeded"));
                }
                self.depth += 1;
                let r = if c == 0x7B { self.object(i + 1) } else { self.array(i + 1) };
                self.depth -= 1;
                r
            }
            0x6E if self.at(i, "null") => Ok((Null, i + 4)),
            0x74 if self.at(i, "true") => Ok((Bool(true), i + 4)),
            0x66 if self.at(i, "false") => Ok((Bool(false), i + 5)),
            0x4E if self.at(i, "NaN") => Ok((Float(f64::NAN), i + 3)),
            0x49 if self.at(i, "Infinity") => Ok((Float(f64::INFINITY), i + 8)),
            0x2D if self.at(i, "-Infinity") => Ok((Float(f64::NEG_INFINITY), i + 9)),
            _ => self.number(i),
        }
    }

    // Returns: The number at ``i`` (the C scanner's _match_number).
    fn number(&self, start: usize) -> PyResult<(Value, usize)> {
        let t = self.t;
        let n = t.len();
        let digit = |i: usize| i < n && (0x30..=0x39).contains(&t[i]);
        let mut i = start;
        if i < n && t[i] == 0x2D {
            i += 1;
            if i >= n {
                return Err(bad());
            }
        }
        if i < n && (0x31..=0x39).contains(&t[i]) {
            i += 1;
            while digit(i) {
                i += 1;
            }
        } else if i < n && t[i] == 0x30 {
            i += 1;
        } else {
            return Err(bad());
        }
        let mut is_float = false;
        if i + 1 < n && t[i] == 0x2E && digit(i + 1) {
            is_float = true;
            i += 2;
            while digit(i) {
                i += 1;
            }
        }
        if i + 1 < n && (t[i] == 0x65 || t[i] == 0x45) {
            let e_start = i;
            i += 1;
            if i + 1 < n && (t[i] == 0x2D || t[i] == 0x2B) {
                i += 1;
            }
            while digit(i) {
                i += 1;
            }
            if digit(i - 1) {
                is_float = true;
            } else {
                i = e_start;
            }
        }
        let text: String = t[start..i].iter().map(|&c| c as u8 as char).collect();
        if is_float {
            Ok((Float(text.parse::<f64>().map_err(|_| bad())?), i))
        } else {
            let digits = text.trim_start_matches('-');
            if digits.len() > INT_MAX_DIGITS {
                return Err(PyErr::new("ValueError", &format!(
                    "Exceeds the limit ({INT_MAX_DIGITS} digits) for integer string conversion: \
                     value has {} digits; use sys.set_int_max_str_digits() to increase the limit",
                    digits.len())));
            }
            Ok((Int(if digits == "0" { "0".into() } else { text }), i))
        }
    }

    // Returns: (the str whose opening quote is before ``i``, the index after its closing one).
    fn string(&self, mut i: usize) -> PyResult<(S, usize)> {
        let t = self.t;
        let mut out = Vec::new();
        loop {
            if i >= t.len() {
                return Err(bad());
            }
            let c = t[i];
            if c == 0x22 {
                return Ok((out, i + 1));
            }
            if c < 0x20 {
                return Err(bad());
            }
            if c != 0x5C {
                out.push(c);
                i += 1;
                continue;
            }
            i += 1;
            if i >= t.len() {
                return Err(bad());
            }
            let e = t[i];
            let simple = match e {
                0x22 => Some(0x22),
                0x5C => Some(0x5C),
                0x2F => Some(0x2F),
                0x62 => Some(0x08),
                0x66 => Some(0x0C),
                0x6E => Some(0x0A),
                0x72 => Some(0x0D),
                0x74 => Some(0x09),
                _ => None,
            };
            if let Some(v) = simple {
                out.push(v);
                i += 1;
                continue;
            }
            if e != 0x75 {
                return Err(bad());
            }
            let mut u = self.hex4(i + 1)?;
            i += 5;
            if (0xD800..0xDC00).contains(&u) && i + 1 < t.len() && t[i] == 0x5C
                && t[i + 1] == 0x75 && i + 6 < t.len() {
                let u2 = self.hex4(i + 2)?;
                if (0xDC00..0xE000).contains(&u2) {
                    u = 0x10000 + ((u - 0xD800) << 10) + (u2 - 0xDC00);
                    i += 6;
                }
            }
            out.push(u);
        }
    }

    // Returns: The four hex digits at ``i``.
    fn hex4(&self, i: usize) -> PyResult<u32> {
        if i + 4 > self.t.len() {
            return Err(bad());
        }
        let mut v = 0;
        for &c in &self.t[i..i + 4] {
            let d = char::from_u32(c).and_then(|ch| ch.to_digit(16)).filter(|_| c < 0x80);
            v = v * 16 + d.ok_or_else(bad)?;
        }
        Ok(v)
    }

    // Returns: The dict whose brace is before ``i``.
    fn object(&mut self, i: usize) -> PyResult<(Value, usize)> {
        let mut pairs: Vec<(S, Value)> = Vec::new();
        let mut index: std::collections::HashMap<S, usize> = std::collections::HashMap::new();
        let mut i = self.ws(i);
        if i < self.t.len() && self.t[i] == 0x7D {
            return Ok((Obj(pairs), i + 1));
        }
        loop {
            if i >= self.t.len() || self.t[i] != 0x22 {
                return Err(bad());
            }
            let (key, n) = self.string(i + 1)?;
            i = self.ws(n);
            if i >= self.t.len() || self.t[i] != 0x3A {
                return Err(bad());
            }
            i = self.ws(i + 1);
            let (v, n) = self.value(i)?;
            match index.get(&key) {
                Some(&at) => pairs[at].1 = v,
                None => {
                    index.insert(key.clone(), pairs.len());
                    pairs.push((key, v));
                }
            }
            i = self.ws(n);
            if i < self.t.len() && self.t[i] == 0x7D {
                return Ok((Obj(pairs), i + 1));
            }
            if i >= self.t.len() || self.t[i] != 0x2C {
                return Err(bad());
            }
            i = self.ws(i + 1);
        }
    }

    // Returns: The list whose bracket is before ``i``.
    fn array(&mut self, i: usize) -> PyResult<(Value, usize)> {
        let mut items = Vec::new();
        let mut i = self.ws(i);
        if i < self.t.len() && self.t[i] == 0x5D {
            return Ok((Arr(items), i + 1));
        }
        loop {
            let (v, n) = self.value(i)?;
            items.push(v);
            i = self.ws(n);
            if i < self.t.len() && self.t[i] == 0x5D {
                return Ok((Arr(items), i + 1));
            }
            if i >= self.t.len() || self.t[i] != 0x2C {
                return Err(bad());
            }
            i = self.ws(i + 1);
        }
    }
}

// Returns: json.loads(``text``) for a str.
pub fn loads(text: &[u32]) -> PyResult<Value> {
    if text.first() == Some(&0xFEFF) {
        return Err(bad());
    }
    let mut p = Parser { t: text, depth: 0 };
    let i = p.ws(0);
    let (v, n) = p.value(i)?;
    if p.ws(n) != text.len() {
        return Err(bad());
    }
    Ok(v)
}

// Returns: json.loads(``bytes``) for bytes (decoded as json.detect_encoding says, surrogatepass).
pub fn loads_bytes(bytes: &[u8]) -> PyResult<Value> {
    match pystr::decode_json_bytes(bytes) {
        // (A BOM left after decoding is not refused as a BOM, as Python's bytes path does.)
        Some(t) => {
            let mut p = Parser { t: &t, depth: 0 };
            let i = p.ws(0);
            let (v, n) = p.value(i)?;
            if p.ws(n) != t.len() {
                return Err(bad());
            }
            Ok(v)
        }
        None => Err(PyErr::new("UnicodeDecodeError", "")),
    }
}

// Appends json's quoted form of ``text`` to ``out`` (ensure_ascii: every character outside
//   space..~ escaped, astral ones as a surrogate pair; else only ", \ and controls).
fn dump_str(text: &[u32], ascii: bool, out: &mut S) {
    out.push(0x22);
    for &c in text {
        match c {
            0x22 => pystr::push(out, "\\\""),
            0x5C => pystr::push(out, "\\\\"),
            0x0A => pystr::push(out, "\\n"),
            0x0D => pystr::push(out, "\\r"),
            0x09 => pystr::push(out, "\\t"),
            0x08 => pystr::push(out, "\\b"),
            0x0C => pystr::push(out, "\\f"),
            c if c < 0x20 => pystr::push(out, &format!("\\u{:04x}", c)),
            c if !ascii || (0x20..0x7F).contains(&c) => out.push(c),
            c if c >= 0x10000 => {
                let v = c - 0x10000;
                pystr::push(out, &format!("\\u{:04x}\\u{:04x}", 0xD800 + (v >> 10),
                                          0xDC00 + (v & 0x3FF)));
            }
            c => pystr::push(out, &format!("\\u{:04x}", c)),
        }
    }
    out.push(0x22);
}

// Appends json.dumps(``v``) to ``out`` (separators ", " and ": ").
fn dump(v: &Value, ascii: bool, depth: usize, out: &mut S) -> PyResult<()> {
    match v {
        Null => pystr::push(out, "null"),
        Bool(b) => pystr::push(out, if *b { "true" } else { "false" }),
        Int(d) => pystr::push(out, d),
        Float(f) => pystr::push(out, &if f.is_nan() {
            "NaN".to_string()
        } else if f.is_infinite() {
            if *f > 0.0 { "Infinity".into() } else { "-Infinity".into() }
        } else {
            pyfloat::repr(*f)
        }),
        Str(t) => dump_str(t, ascii, out),
        Arr(_) | Obj(_) if depth >= limit(DUMPS_DEPTH) => {
            return Err(PyErr::new("RecursionError", "maximum recursion depth exceeded"));
        }
        Arr(items) => {
            out.push(0x5B);
            for (n, x) in items.iter().enumerate() {
                if n > 0 {
                    pystr::push(out, ", ");
                }
                dump(x, ascii, depth + 1, out)?;
            }
            out.push(0x5D);
        }
        Obj(pairs) => {
            out.push(0x7B);
            for (n, (k, x)) in pairs.iter().enumerate() {
                if n > 0 {
                    pystr::push(out, ", ");
                }
                dump_str(k, ascii, out);
                pystr::push(out, ": ");
                dump(x, ascii, depth + 1, out)?;
            }
            out.push(0x7D);
        }
    }
    Ok(())
}

// Returns: json.dumps(``v``, ensure_ascii=``ascii``).
pub fn dumps(v: &Value, ascii: bool) -> PyResult<S> {
    let mut out = Vec::new();
    dump(v, ascii, 0, &mut out)?;
    Ok(out)
}

// Appends repr(``v``) to ``out``.
fn repr_into(v: &Value, depth: usize, out: &mut S) -> PyResult<()> {
    match v {
        Null => pystr::push(out, "None"),
        Bool(b) => pystr::push(out, if *b { "True" } else { "False" }),
        Int(d) => pystr::push(out, d),
        Float(f) => pystr::push(out, &pyfloat::repr(*f)),
        Str(t) => pystr::repr(t, out),
        Arr(_) | Obj(_) if depth >= limit(REPR_DEPTH) => {
            return Err(PyErr::new("RecursionError", "maximum recursion depth exceeded"));
        }
        Arr(items) => {
            out.push(0x5B);
            for (n, x) in items.iter().enumerate() {
                if n > 0 {
                    pystr::push(out, ", ");
                }
                repr_into(x, depth + 1, out)?;
            }
            out.push(0x5D);
        }
        Obj(pairs) => {
            out.push(0x7B);
            for (n, (k, x)) in pairs.iter().enumerate() {
                if n > 0 {
                    pystr::push(out, ", ");
                }
                pystr::repr(k, out);
                pystr::push(out, ": ");
                repr_into(x, depth + 1, out)?;
            }
            out.push(0x7D);
        }
    }
    Ok(())
}

// Returns: repr(``v``).
pub fn repr(v: &Value) -> PyResult<S> {
    let mut out = Vec::new();
    repr_into(v, 0, &mut out)?;
    Ok(out)
}

// Returns: str(``v``).
pub fn str_of(v: &Value) -> PyResult<S> {
    match v {
        Str(t) => Ok(t.clone()),
        _ => repr(v),
    }
}

// Returns: Python's type name of ``v``.
pub fn type_name(v: &Value) -> &'static str {
    match v {
        Null => "NoneType",
        Bool(_) => "bool",
        Int(_) => "int",
        Float(_) => "float",
        Str(_) => "str",
        Arr(_) => "list",
        Obj(_) => "dict",
    }
}

// Returns: bool(``v``).
pub fn truthy(v: &Value) -> bool {
    match v {
        Null => false,
        Bool(b) => *b,
        Int(d) => d != "0",
        Float(f) => *f != 0.0,
        Str(t) => !t.is_empty(),
        Arr(x) => !x.is_empty(),
        Obj(x) => !x.is_empty(),
    }
}

// Returns: ``a`` or ``b`` (Python's ``or``).
pub fn or<'v>(a: &'v Value, b: &'v Value) -> &'v Value {
    if truthy(a) { a } else { b }
}

// Returns: The exact decimal integer a number is, when it is one (None for a float with a
//   fraction, inf or nan).
fn as_integer(v: &Value) -> Option<String> {
    match v {
        Bool(b) => Some(if *b { "1" } else { "0" }.into()),
        Int(d) => Some(d.clone()),
        Float(f) if f.is_finite() && f.fract() == 0.0 => {
            let t = format!("{:.0}", f);
            Some(if t == "-0" { "0".into() } else { t })
        }
        _ => None,
    }
}

// Returns: ``a == b`` as Python compares two such values inside ``in`` and inside containers
//   (an identical object is equal: every NaN json.loads gives is one and the same object).
pub fn eq(a: &Value, b: &Value) -> bool {
    match (a, b) {
        (Null, Null) => true,
        (Str(x), Str(y)) => x == y,
        (Arr(x), Arr(y)) => x.len() == y.len() && x.iter().zip(y).all(|(p, q)| eq(p, q)),
        (Obj(x), Obj(y)) => x.len() == y.len()
            && x.iter().all(|(k, v)| y.iter().any(|(k2, v2)| k == k2 && eq(v, v2))),
        (Float(x), Float(y)) => x == y || (x.is_nan() && y.is_nan()),
        (Bool(_) | Int(_) | Float(_), Bool(_) | Int(_) | Float(_)) => {
            match (as_integer(a), as_integer(b)) {
                (Some(p), Some(q)) => p == q,
                _ => false,
            }
        }
        _ => false,
    }
}

// Returns: ``needle in hay``. Errors: TypeError where Python raises it (a container that is not
//   iterable, a str searched for something else, an unhashable key looked up in a dict).
pub fn contains(hay: &Value, needle: &Value) -> PyResult<bool> {
    match hay {
        Obj(pairs) => match needle {
            Str(k) => Ok(pairs.iter().any(|(k2, _)| k2 == k)),
            Arr(_) | Obj(_) => Err(PyErr::new("TypeError", &format!(
                "unhashable type: '{}'", type_name(needle)))),
            _ => Ok(false),
        },
        Arr(items) => Ok(items.iter().any(|x| eq(x, needle))),
        Str(t) => match needle {
            Str(n) => Ok(pystr::contains(t, n)),
            _ => Err(PyErr::new("TypeError", &format!(
                "'in <string>' requires string as left operand, not {}", type_name(needle)))),
        },
        _ => Err(PyErr::new("TypeError", &format!(
            "argument of type '{}' is not iterable", type_name(hay)))),
    }
}

// Returns: ``obj.get(key)`` (None when missing). Errors: AttributeError for a value that is not
//   a dict, TypeError for an unhashable key.
pub fn get(obj: &Value, key: &Value) -> PyResult<Value> {
    match obj {
        Obj(pairs) => match key {
            Str(k) => Ok(pairs.iter().find(|(k2, _)| k2 == k).map(|(_, v)| v.clone())
                .unwrap_or(Null)),
            Arr(_) | Obj(_) => Err(PyErr::new("TypeError", &format!(
                "unhashable type: '{}'", type_name(key)))),
            _ => Ok(Null),
        },
        _ => Err(PyErr::new("AttributeError", &format!(
            "'{}' object has no attribute 'get'", type_name(obj)))),
    }
}

// Returns: Nothing, when ``obj`` has a .get (a dict). Errors: AttributeError otherwise.
pub fn has_get(obj: &Value) -> PyResult<()> {
    match obj {
        Obj(_) => Ok(()),
        _ => Err(PyErr::new("AttributeError", &format!(
            "'{}' object has no attribute 'get'", type_name(obj)))),
    }
}

// Returns: ``obj.get(name)`` for a str key.
pub fn get_s(obj: &Value, name: &str) -> PyResult<Value> {
    get(obj, &Str(pystr::s(name)))
}

// Returns: ``obj[key]``. Errors: KeyError, TypeError as Python raises them.
pub fn index(obj: &Value, key: &Value) -> PyResult<Value> {
    match obj {
        Obj(pairs) => match key {
            Str(k) => pairs.iter().find(|(k2, _)| k2 == k).map(|(_, v)| v.clone())
                .ok_or_else(|| PyErr::new("KeyError", "")),
            Arr(_) | Obj(_) => Err(PyErr::new("TypeError", &format!(
                "unhashable type: '{}'", type_name(key)))),
            _ => Err(PyErr::new("KeyError", "")),
        },
        Arr(_) => Err(PyErr::new("TypeError", "list indices must be integers or slices")),
        Str(_) => Err(PyErr::new("TypeError", "string indices must be integers")),
        _ => Err(PyErr::new("TypeError", &format!(
            "'{}' object is not subscriptable", type_name(obj)))),
    }
}

// Returns: ``sep.join(v)``. Errors: TypeError for what is not an iterable of str.
pub fn join(sep: &str, v: &Value) -> PyResult<S> {
    let parts: Vec<S> = match v {
        Str(t) => t.iter().map(|&c| vec![c]).collect(),
        Arr(items) => items.iter().map(|x| match x {
            Str(t) => Ok(t.clone()),
            _ => Err(PyErr::new("TypeError", "sequence item: expected str instance")),
        }).collect::<PyResult<_>>()?,
        Obj(pairs) => pairs.iter().map(|(k, _)| k.clone()).collect(),
        _ => return Err(PyErr::new("TypeError", "can only join an iterable")),
    };
    let mut out = Vec::new();
    for (n, p) in parts.iter().enumerate() {
        if n > 0 {
            pystr::push(&mut out, sep);
        }
        out.extend_from_slice(p);
    }
    Ok(out)
}
