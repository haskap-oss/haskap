// harness/platform/shared/native/src/val.rs
// Purpose: What JSON holds, exactly as Python has it: text that may hold half of a surrogate pair, whole numbers
//   of any size, NaN, names in the order they came. Read and written as Python's json does, to the
//   byte; what is out of the ordinary (a value nested very deep, the words of an error) is asked of
//   Python's json itself.
// Used by: the parts in record/ and host/ that read and write Haskap's JSON files.

use std::collections::HashMap;

use indexmap::{Equivalent, IndexMap};
use pyo3::IntoPyObjectExt;
use pyo3::exceptions::{PyAttributeError, PyRecursionError, PyTypeError, PyValueError};
use pyo3::prelude::*;
use pyo3::types::{PyBool, PyDict, PyFloat, PyInt, PyList, PyString, PyTuple};

use crate::chars;
use crate::py::Text;

// The digits from which on Python refuses a whole number (sys.int_info.default_max_str_digits).
const DIGITS: usize = 4300;
// How deep a value is read here; Python is asked about a deeper one.
const DEEPEST: usize = 500;
// How deep one is held at all, about as deep as Python code follows one: what goes over it follows it into itself.
const HELD: usize = 900;

// Returns: One level below ``depth``, for a function that follows data into itself. Errors: Python's RecursionError
//   once that is too deep.
pub fn below(depth: usize) -> PyResult<usize> {
    if depth > HELD {
        return Err(PyRecursionError::new_err(
            "maximum recursion depth exceeded",
        ));
    }
    Ok(depth + 1)
}

#[derive(Clone, Debug, Default, PartialEq)]
pub enum Val {
    #[default]
    None,
    Bool(bool),
    Int(i64),
    // A whole number past 64 bits, its digits.
    Big(Box<str>),
    Float(f64),
    Str(Text),
    List(Vec<Val>),
    Dict(Dict),
}

pub type Dict = IndexMap<Text, Val>;

// A name to look for in a Dict.
#[derive(Hash, PartialEq, Eq)]
pub struct Key<'a>(pub &'a [u8]);

impl Equivalent<Text> for Key<'_> {
    fn equivalent(&self, key: &Text) -> bool {
        self.0 == key.as_ref()
    }
}

// Returns: What ``of`` has under ``key``.
pub fn get<'a>(of: &'a Dict, key: &str) -> Option<&'a Val> {
    of.get(&Key(key.as_bytes()))
}

// Returns: What ``of`` has under ``key``, to be changed.
pub fn get_mut<'a>(of: &'a mut Dict, key: &str) -> Option<&'a mut Val> {
    of.get_mut(&Key(key.as_bytes()))
}

impl Val {
    pub fn str(text: impl AsRef<[u8]>) -> Self {
        Val::Str(Text::part(text.as_ref()))
    }

    // Returns: What it has under ``key``, where it is a dict.
    pub fn get(&self, key: &str) -> Option<&Val> {
        self.dict().and_then(|d| get(d, key))
    }

    pub fn dict(&self) -> Option<&Dict> {
        match self {
            Val::Dict(d) => Some(d),
            _ => None,
        }
    }

    pub fn list(&self) -> Option<&[Val]> {
        match self {
            Val::List(l) => Some(l),
            _ => None,
        }
    }

    pub fn text(&self) -> Option<&[u8]> {
        match self {
            Val::Str(s) => Some(s.as_ref()),
            _ => None,
        }
    }

    pub fn is(&self, text: &str) -> bool {
        self.text() == Some(text.as_bytes())
    }

    // Returns: Whether Python takes it for true.
    pub fn truthy(&self) -> bool {
        match self {
            Val::None => false,
            Val::Bool(b) => *b,
            Val::Int(i) => *i != 0,
            Val::Big(_) => true,
            Val::Float(f) => *f != 0.0,
            Val::Str(s) => !s.is(""),
            Val::List(l) => !l.is_empty(),
            Val::Dict(d) => !d.is_empty(),
        }
    }

    // Returns: It as a number, a bool being 0 or 1 to Python; None for what is none.
    pub fn number(&self) -> Option<f64> {
        match self {
            Val::Bool(b) => Some(f64::from(u8::from(*b))),
            Val::Int(i) => Some(*i as f64),
            Val::Big(digits) => digits.parse().ok(),
            Val::Float(f) => Some(*f),
            _ => None,
        }
    }

    // Returns: The whole number it is, a bool being one to Python.
    pub fn whole(&self) -> Option<i128> {
        match self {
            Val::Bool(b) => Some(i128::from(*b)),
            Val::Int(i) => Some(i128::from(*i)),
            _ => None,
        }
    }

    // Returns: Whether it is the whole number ``n`` to Python's ==.
    pub fn equals(&self, n: i64) -> bool {
        match self {
            Val::Bool(b) => i64::from(*b) == n,
            Val::Int(i) => *i == n,
            Val::Float(f) => *f == n as f64,
            _ => false,
        }
    }

    // Returns: ``str(self)``. Errors: Python's own.
    pub fn to_text(&self, py: Python<'_>) -> PyResult<Text> {
        Ok(match self {
            Val::Str(s) => s.clone(),
            Val::None => "None".into(),
            Val::Bool(true) => "True".into(),
            Val::Bool(false) => "False".into(),
            Val::Int(i) => i.to_string().into(),
            Val::Big(digits) => (**digits).into(),
            Val::Float(f) if f.is_finite() => repr(*f).into(),
            other => other.into_pyobject(py)?.str()?.extract()?,
        })
    }
}

// Returns: ``str(value)``. Errors: Python's own.
pub fn text_of(value: &Val) -> PyResult<Text> {
    match value {
        Val::Str(s) => Ok(s.clone()),
        other => Python::attach(|py| other.to_text(py)),
    }
}

// Returns: ``str(value or "")``. Errors: Python's own.
pub fn word(value: Option<&Val>) -> PyResult<Text> {
    match value {
        Some(v) if v.truthy() => text_of(v),
        _ => Ok(Text::default()),
    }
}

// Returns: What a loop over ``value or ()`` goes over, for a loop that passes over text: the names of a dict and
//   the letters of a text are left out. Errors: TypeError for what cannot be gone over.
pub fn each_of(value: Option<&Val>) -> PyResult<&[Val]> {
    let kind = match value {
        Some(Val::List(l)) => return Ok(l),
        Some(Val::Bool(true)) => "bool",
        Some(Val::Int(_) | Val::Big(_)) if value.is_some_and(Val::truthy) => "int",
        Some(Val::Float(f)) if *f != 0.0 => "float",
        _ => return Ok(&[]),
    };
    let said = format!("'{kind}' object is not iterable");
    Err(PyTypeError::new_err(said))
}

// Returns: What ``value`` has as a dict. Errors: Python's AttributeError for what is none.
pub fn held(value: &Val) -> PyResult<&Dict> {
    let kind = match value {
        Val::Dict(d) => return Ok(d),
        Val::None => "NoneType",
        Val::Bool(_) => "bool",
        Val::Int(_) | Val::Big(_) => "int",
        Val::Float(_) => "float",
        Val::Str(_) => "str",
        Val::List(_) => "list",
    };
    let said = format!("'{kind}' object has no attribute 'get'");
    Err(PyAttributeError::new_err(said))
}

// Returns: What a loop over ``value or ()`` goes over, each a dict. Errors: TypeError for what cannot be gone over,
//   AttributeError for one that is no dict (a text's letters and a dict's names are none).
pub fn each_held(value: Option<&Val>) -> PyResult<Vec<&Val>> {
    if let Some(Val::Str(_) | Val::Dict(_)) = value
        && value.is_some_and(Val::truthy)
    {
        held(&Val::str(""))?;
    }
    let all = each_of(value)?;
    for v in all {
        held(v)?;
    }
    Ok(all.iter().collect())
}

// Returns: ``a == b``, as Python has it: 1, 1.0 and True are the same.
pub fn same(a: &Val, b: &Val) -> bool {
    match (a, b) {
        (Val::List(a), Val::List(b)) => {
            a.len() == b.len() && a.iter().zip(b).all(|(a, b)| same(a, b))
        }
        (Val::Dict(a), Val::Dict(b)) => {
            a.len() == b.len() && a.iter().all(|(k, v)| b.get(k).is_some_and(|w| same(v, w)))
        }
        (Val::Big(_), _) | (_, Val::Big(_)) => {
            // (No fraction that JSON has is told apart from the whole number it stands for.)
            a == b
                || matches!((a, b), (Val::Float(f), Val::Big(d)) | (Val::Big(d), Val::Float(f)) if format!("{f:.0}") == **d)
        }
        (Val::Float(f), Val::Float(g)) => f == g,
        (Val::Float(f), n) | (n, Val::Float(f)) => match n {
            Val::Int(_) | Val::Bool(_) => {
                f.fract() == 0.0 && f.abs() < 1e19 && n.whole() == Some(*f as i128)
            }
            _ => false,
        },
        _ => a == b || a.whole().is_some() && a.whole() == b.whole(),
    }
}

// ------------------------------------------------------------------ to and from Python

impl<'py> FromPyObject<'_, 'py> for Val {
    type Error = PyErr;

    fn extract(any: Borrowed<'_, 'py, PyAny>) -> PyResult<Self> {
        from_python(&any, 0)
    }
}

fn from_python(any: &Bound<'_, PyAny>, deep: usize) -> PyResult<Val> {
    let deeper = below(deep)?;
    if any.is_none() {
        return Ok(Val::None);
    }
    if any.is_instance_of::<PyString>() {
        return Ok(Val::Str(any.extract()?));
    }
    if any.is_instance_of::<PyBool>() {
        return Ok(Val::Bool(any.extract()?));
    }
    if any.is_instance_of::<PyInt>() {
        return Ok(match any.extract::<i64>() {
            Ok(i) => Val::Int(i),
            Err(_) => Val::Big(int_text(any)?.into()),
        });
    }
    if any.is_instance_of::<PyFloat>() {
        return Ok(Val::Float(any.extract()?));
    }
    if let Ok(d) = any.cast::<PyDict>() {
        let mut out = Dict::with_capacity(d.len());
        for (k, v) in d.iter() {
            let key = k
                .extract()
                .map_err(|_| PyTypeError::new_err(format!("keys must be str, not {}", kind(&k))))?;
            out.insert(key, from_python(&v, deeper)?);
        }
        return Ok(Val::Dict(out));
    }
    if any.is_instance_of::<PyList>() || any.is_instance_of::<PyTuple>() {
        let mut out = Vec::with_capacity(any.len()?);
        for v in any.try_iter()? {
            out.push(from_python(&v?, deeper)?);
        }
        return Ok(Val::List(out));
    }
    Err(PyTypeError::new_err(format!(
        "Object of type {} is not JSON serializable",
        kind(any)
    )))
}

fn kind(any: &Bound<'_, PyAny>) -> String {
    any.get_type()
        .name()
        .map_or_else(|_| "object".into(), |n| n.to_string())
}

// Returns: The digits of whole number ``any``, of whatever class it is. Errors: Python's own.
pub fn int_text(any: &Bound<'_, PyAny>) -> PyResult<String> {
    any.py()
        .get_type::<PyInt>()
        .call_method1("__repr__", (any,))?
        .extract()
}

impl<'py> IntoPyObject<'py> for &Val {
    type Target = PyAny;
    type Output = Bound<'py, PyAny>;
    type Error = PyErr;

    fn into_pyobject(self, py: Python<'py>) -> PyResult<Self::Output> {
        Ok(match self {
            Val::None => py.None().into_bound(py),
            Val::Bool(b) => b.into_bound_py_any(py)?,
            Val::Int(i) => i.into_bound_py_any(py)?,
            Val::Big(digits) => py.get_type::<PyInt>().call1((&**digits,))?,
            Val::Float(f) => f.into_bound_py_any(py)?,
            Val::Str(s) => s.into_pyobject(py)?.into_any(),
            Val::List(l) => {
                let out = PyList::empty(py);
                for v in l {
                    out.append(v)?;
                }
                out.into_any()
            }
            Val::Dict(d) => as_dict(py, d)?.into_any(),
        })
    }
}

impl<'py> IntoPyObject<'py> for Val {
    type Target = PyAny;
    type Output = Bound<'py, PyAny>;
    type Error = PyErr;

    fn into_pyobject(self, py: Python<'py>) -> PyResult<Self::Output> {
        (&self).into_pyobject(py)
    }
}

// Returns: ``of`` as Python's own dict.
pub fn as_dict<'py>(py: Python<'py>, of: &Dict) -> PyResult<Bound<'py, PyDict>> {
    let out = PyDict::new(py);
    for (k, v) in of {
        out.set_item(k, v)?;
    }
    Ok(out)
}

// Values made Python's one after another, a name that many of them have being one text of Python's.
#[derive(Default)]
pub struct Names<'py>(HashMap<Text, Bound<'py, PyString>>);

impl<'py> Names<'py> {
    // Returns: ``value`` as Python's own data.
    pub fn python(&mut self, py: Python<'py>, value: &Val) -> PyResult<Bound<'py, PyAny>> {
        match value {
            Val::Dict(d) => {
                let out = PyDict::new(py);
                for (k, v) in d {
                    let name = match self.0.get(k) {
                        Some(name) => name.clone(),
                        None => {
                            let name = k.into_pyobject(py)?;
                            if self.0.len() < 1024 {
                                self.0.insert(k.clone(), name.clone());
                            }
                            name
                        }
                    };
                    out.set_item(name, self.python(py, v)?)?;
                }
                Ok(out.into_any())
            }
            Val::List(l) => {
                let out = PyList::empty(py);
                for v in l {
                    out.append(self.python(py, v)?)?;
                }
                Ok(out.into_any())
            }
            other => other.into_pyobject(py),
        }
    }
}

// ------------------------------------------------------------------ reading

// Why a text is not read here.
#[derive(Debug, PartialEq)]
pub enum Bad {
    // It is no JSON.
    NotJson,
    // It is nested deeper than is read here.
    TooDeep,
}

struct Reader<'a> {
    text: &'a [u8],
    at: usize,
}

type Got<T> = Result<T, Bad>;

impl Reader<'_> {
    fn peek(&self) -> u8 {
        self.text.get(self.at).copied().unwrap_or(0)
    }

    fn space(&mut self) {
        while matches!(self.peek(), b' ' | b'\t' | b'\n' | b'\r') {
            self.at += 1;
        }
    }

    fn take(&mut self, word: &str) -> bool {
        let left = self.text.get(self.at..).unwrap_or_default();
        let on = left.starts_with(word.as_bytes());
        if on {
            self.at += word.len();
        }
        on
    }

    fn value(&mut self, deep: usize) -> Got<Val> {
        if deep > DEEPEST {
            return Err(Bad::TooDeep);
        }
        match self.peek() {
            b'"' => Ok(Val::Str(self.string()?)),
            b'{' => self.dict(deep),
            b'[' => self.list(deep),
            b'n' if self.take("null") => Ok(Val::None),
            b't' if self.take("true") => Ok(Val::Bool(true)),
            b'f' if self.take("false") => Ok(Val::Bool(false)),
            b'N' if self.take("NaN") => Ok(Val::Float(f64::NAN)),
            b'I' if self.take("Infinity") => Ok(Val::Float(f64::INFINITY)),
            b'-' if self.take("-Infinity") => Ok(Val::Float(f64::NEG_INFINITY)),
            b'-' | b'0'..=b'9' => self.number(),
            _ => Err(Bad::NotJson),
        }
    }

    fn dict(&mut self, deep: usize) -> Got<Val> {
        self.at += 1;
        let mut out = Dict::new();
        self.space();
        if self.take("}") {
            return Ok(Val::Dict(out));
        }
        loop {
            if self.peek() != b'"' {
                return Err(Bad::NotJson);
            }
            let key = self.string()?;
            self.space();
            if !self.take(":") {
                return Err(Bad::NotJson);
            }
            self.space();
            out.insert(key, self.value(deep + 1)?);
            self.space();
            if self.take("}") {
                return Ok(Val::Dict(out));
            }
            if !self.take(",") {
                return Err(Bad::NotJson);
            }
            self.space();
        }
    }

    fn list(&mut self, deep: usize) -> Got<Val> {
        self.at += 1;
        let mut out = Vec::new();
        self.space();
        if self.take("]") {
            return Ok(Val::List(out));
        }
        loop {
            out.push(self.value(deep + 1)?);
            self.space();
            if self.take("]") {
                return Ok(Val::List(out));
            }
            if !self.take(",") {
                return Err(Bad::NotJson);
            }
            self.space();
        }
    }

    fn digits(&mut self) -> usize {
        let was = self.at;
        while self.peek().is_ascii_digit() {
            self.at += 1;
        }
        self.at - was
    }

    fn number(&mut self) -> Got<Val> {
        let start = self.at;
        self.take("-");
        if !self.take("0") && self.digits() == 0 {
            return Err(Bad::NotJson);
        }
        let whole = self.at;
        if self.take(".") && self.digits() == 0 {
            self.at = whole;
        }
        let before = self.at;
        if self.take("e") || self.take("E") {
            let _ = self.take("+") || self.take("-");
            if self.digits() == 0 {
                self.at = before;
            }
        }
        // (Digits and signs alone, so this is text.)
        let text = std::str::from_utf8(&self.text[start..self.at]).map_err(|_| Bad::NotJson)?;
        if self.at > whole {
            return text.parse().map(Val::Float).map_err(|_| Bad::NotJson);
        }
        if let Ok(i) = text.parse() {
            return Ok(Val::Int(i));
        }
        if text.trim_start_matches('-').len() > DIGITS {
            return Err(Bad::NotJson);
        }
        Ok(Val::Big(text.into()))
    }

    // Returns: The code unit of the four hexadecimal digits that are next.
    fn unit(&mut self) -> Got<u32> {
        let digits = self.text.get(self.at..self.at + 4).ok_or(Bad::NotJson)?;
        self.at += 4;
        digits.iter().try_fold(0, |n, d| {
            Ok(n * 16 + char::from(*d).to_digit(16).ok_or(Bad::NotJson)?)
        })
    }

    fn string(&mut self) -> Got<Text> {
        self.at += 1;
        let start = self.at;
        let mut out = Vec::new();
        loop {
            let from = self.at;
            let left = &self.text[from..];
            let run = &left[..memchr::memchr2(b'"', b'\\', left).ok_or(Bad::NotJson)?];
            if run.iter().fold(false, |any, b| any | (*b < 0x20)) {
                return Err(Bad::NotJson);
            }
            self.at += run.len();
            match self.peek() {
                b'"' => {
                    self.at += 1;
                    if from == start {
                        return Ok(Text::part(run));
                    }
                    out.extend_from_slice(run);
                    return Ok(Text::part(&out));
                }
                b'\\' => {
                    out.extend_from_slice(run);
                    self.at += 1;
                    let c = self.peek();
                    self.at += 1;
                    out.push(match c {
                        b'"' | b'\\' | b'/' => c,
                        b'b' => 8,
                        b'f' => 12,
                        b'n' => b'\n',
                        b'r' => b'\r',
                        b't' => b'\t',
                        b'u' => {
                            let mut c = self.unit()?;
                            let was = self.at;
                            if (0xd800..0xdc00).contains(&c) && self.take("\\u") {
                                let low = self.unit()?;
                                if (0xdc00..0xe000).contains(&low) {
                                    c = 0x10000 + ((c - 0xd800) << 10) + (low - 0xdc00);
                                } else {
                                    self.at = was;
                                }
                            }
                            chars::push(&mut out, c);
                            continue;
                        }
                        _ => return Err(Bad::NotJson),
                    });
                }
                _ => return Err(Bad::NotJson),
            }
        }
    }
}

// Returns: What JSON ``text`` holds, as json.loads has it.
pub fn parse(text: &[u8]) -> Result<Val, Bad> {
    let mut reader = Reader { text, at: 0 };
    reader.space();
    let value = reader.value(0)?;
    reader.space();
    if reader.at < text.len() {
        return Err(Bad::NotJson);
    }
    Ok(value)
}

// Returns: ``json.loads(text)``. Errors: Python's own.
pub fn loads(py: Python<'_>, text: &[u8]) -> PyResult<Val> {
    match parse(text) {
        Ok(value) => Ok(value),
        Err(_) => {
            let text = Text::part(text).into_pyobject(py)?;
            crate::py::loads(text.as_any())?.extract()
        }
    }
}

// Returns: ``json.loads(text)``, None where that is a ValueError or the text is nested too deep to be read: one such line
//   of a record is a line that cannot be read, and the others are read on. Errors: Python's own others.
pub fn loaded(text: &[u8]) -> PyResult<Option<Val>> {
    match parse(text) {
        Ok(value) => Ok(Some(value)),
        Err(Bad::NotJson) => Ok(None),
        Err(Bad::TooDeep) => Python::attach(|py| or_none(py, loads(py, text))),
    }
}

// Returns: ``read``, None where the text was no JSON or was nested too deep. Errors: ``read``'s others.
fn or_none(py: Python<'_>, read: PyResult<Val>) -> PyResult<Option<Val>> {
    match read {
        Ok(value) => Ok(Some(value)),
        Err(e) if is_no_json(py, &e) => Ok(None),
        Err(e) => Err(e),
    }
}

// Returns: Whether ``e`` says that a text is no JSON, or is nested too deep to be read.
pub fn is_no_json(py: Python<'_>, e: &PyErr) -> bool {
    e.is_instance_of::<PyValueError>(py) || e.is_instance_of::<PyRecursionError>(py)
}

// Returns: loaded's of bytes. Errors: loaded's.
pub fn loaded_bytes(data: &[u8]) -> PyResult<Option<Val>> {
    // (Python takes other encodings than UTF-8 for what they are by the first bytes.)
    let odd = data.iter().take(4).any(|b| *b == 0 || *b >= 0xef);
    if !odd && std::str::from_utf8(data).is_ok() {
        return loaded(data);
    }
    Python::attach(|py| {
        let data = pyo3::types::PyBytes::new(py, data);
        or_none(
            py,
            crate::py::loads(data.as_any()).and_then(|v| v.extract()),
        )
    })
}

// ------------------------------------------------------------------ writing

// How json.dumps is to write: its indent, whether names are sorted, whether all is plain ASCII, what stands
// between two things and after a name.
#[derive(Clone, Copy)]
pub struct Form {
    pub indent: Option<usize>,
    pub sort: bool,
    pub ascii: bool,
    pub between: &'static str,
    pub after: &'static str,
}

// json.dumps(value), as it is without being told anything.
pub const PLAIN: Form = Form {
    indent: None,
    sort: false,
    ascii: true,
    between: ", ",
    after: ": ",
};
// json.dumps(value, separators=(",", ":"))
pub const TIGHT: Form = Form {
    between: ",",
    after: ":",
    ..PLAIN
};

// (The records other parts are still to write are indented, and as they are.)
#[allow(dead_code)]
impl Form {
    // json.dumps(value, indent=n)
    pub const fn indent(n: usize) -> Self {
        Form {
            indent: Some(n),
            between: ",",
            ..PLAIN
        }
    }

    pub const fn sorted(self) -> Self {
        Form { sort: true, ..self }
    }

    // ensure_ascii=False
    pub const fn as_is(self) -> Self {
        Form {
            ascii: false,
            ..self
        }
    }
}

// Returns: ``json.dumps(value)`` in form ``form``.
pub fn dumps(value: &Val, form: Form) -> Vec<u8> {
    let mut out = Vec::new();
    write(&mut out, value, form, 0);
    out
}

fn write(out: &mut Vec<u8>, value: &Val, form: Form, deep: usize) {
    let line = |out: &mut Vec<u8>, deep: usize| {
        if let Some(n) = form.indent {
            out.push(b'\n');
            out.resize(out.len() + n * deep, b' ');
        }
    };
    match value {
        Val::None => out.extend(b"null"),
        Val::Bool(true) => out.extend(b"true"),
        Val::Bool(false) => out.extend(b"false"),
        Val::Int(i) => out.extend(i.to_string().bytes()),
        Val::Big(digits) => out.extend(digits.bytes()),
        Val::Float(f) if f.is_nan() => out.extend(b"NaN"),
        Val::Float(f) if f.is_infinite() => {
            out.extend(if *f > 0.0 { "Infinity" } else { "-Infinity" }.bytes());
        }
        Val::Float(f) => out.extend(repr(*f).bytes()),
        Val::Str(s) => quoted(out, s.as_ref(), form.ascii),
        Val::List(l) if l.is_empty() => out.extend(b"[]"),
        Val::Dict(d) if d.is_empty() => out.extend(b"{}"),
        Val::List(l) => {
            for (i, v) in l.iter().enumerate() {
                out.extend(if i == 0 { "[" } else { form.between }.bytes());
                line(out, deep + 1);
                write(out, v, form, deep + 1);
            }
            line(out, deep);
            out.push(b']');
        }
        Val::Dict(d) => {
            let mut all: Vec<_> = d.iter().collect();
            if form.sort {
                all.sort_by_key(|(k, _)| *k);
            }
            for (i, (k, v)) in all.into_iter().enumerate() {
                out.extend(if i == 0 { "{" } else { form.between }.bytes());
                line(out, deep + 1);
                quoted(out, k.as_ref(), form.ascii);
                out.extend(form.after.bytes());
                write(out, v, form, deep + 1);
            }
            line(out, deep);
            out.push(b'}');
        }
    }
}

// Adds ``text`` as JSON writes one; ``ascii``: every other character by its number.
pub fn quoted(out: &mut Vec<u8>, text: &[u8], ascii: bool) {
    out.push(b'"');
    let mut left = text;
    loop {
        let end = left
            .iter()
            .position(|b| matches!(b, 0..0x20 | b'"' | b'\\') || ascii && *b >= 0x7f)
            .unwrap_or(left.len());
        out.extend_from_slice(&left[..end]);
        left = &left[end..];
        if left.is_empty() {
            break;
        }
        let (c, n) = chars::first(left);
        left = &left[n..];
        match c {
            0x22 => out.extend(b"\\\""),
            0x5c => out.extend(b"\\\\"),
            0x0a => out.extend(b"\\n"),
            0x0d => out.extend(b"\\r"),
            0x09 => out.extend(b"\\t"),
            0x0c => out.extend(b"\\f"),
            0x08 => out.extend(b"\\b"),
            0x10000.. => {
                let c = c - 0x10000;
                let (high, low) = (0xd800 + (c >> 10), 0xdc00 + (c & 0x3ff));
                out.extend(format!("\\u{high:04x}\\u{low:04x}").bytes());
            }
            c => out.extend(format!("\\u{c:04x}").bytes()),
        }
    }
    out.push(b'"');
}

// Returns: ``repr(f)`` of a number that is finite.
pub fn repr(f: f64) -> String {
    let short = format!("{f:e}");
    let (mut digits, power) = short.split_once('e').unwrap_or((&short, "0"));
    let even;
    if digits.len() > 15 {
        // (Of two that are as short and as near, Python takes the even one, as rounding to that length does.)
        let places = digits.split_once('.').map_or(0, |(_, after)| after.len());
        even = format!("{f:.places$e}");
        if even.parse() == Ok(f)
            && let Some((d, p)) = even.split_once('e')
            && p == power
        {
            digits = d;
        }
    }
    let power: i32 = power.parse().unwrap_or(0);
    if !(-4..16).contains(&power) {
        let sign = if power < 0 { '-' } else { '+' };
        return format!("{digits}e{sign}{:02}", power.abs());
    }
    let (sign, digits) = digits
        .strip_prefix('-')
        .map_or(("", digits), |digits| ("-", digits));
    let all = digits.replace('.', "");
    let Ok(before) = usize::try_from(power + 1) else {
        return format!(
            "{sign}0.{all:0>0$}",
            all.len() + power.unsigned_abs() as usize - 1
        );
    };
    if before == 0 {
        return format!("{sign}0.{all}");
    }
    if all.len() <= before {
        return format!("{sign}{all:0<before$}.0");
    }
    format!("{sign}{}.{}", &all[..before], &all[before..])
}

#[cfg(test)]
mod tests {
    use super::*;

    #[test]
    fn a_number_is_written_as_python_writes_it() {
        for text in [
            "1798724494.0820312",
            "-1798724494.0820312",
            "0.1",
            "-0.0",
            "0.0",
            "0.0001",
            "0.00012345678901234567",
            "1e-05",
            "1e+16",
            "1234567890123456.0",
            "9007199254740993e-3",
            "5e-324",
            "1.7976931348623157e+308",
            "1.0",
            "-12.5",
            "100.0",
        ] {
            let f: f64 = text.parse().unwrap();
            assert_eq!(
                repr(f),
                if text == "9007199254740993e-3" {
                    "9007199254740.993"
                } else {
                    text
                }
            );
        }
    }

    #[test]
    fn json_is_written_as_python_writes_it() {
        let text = r#"{"b": [1, -2.5, 1e16, 1e-05, 0.0001, 123456789012345678901], "a": {}, "é\ud83d": "\ud83d\ude00\n\u007f", "c": [NaN, -Infinity, 1E400, []]}"#;
        let value = parse(text.as_bytes()).unwrap();
        let out = String::from_utf8(dumps(&value, PLAIN.sorted())).unwrap();
        assert_eq!(
            out,
            r#"{"a": {}, "b": [1, -2.5, 1e+16, 1e-05, 0.0001, 123456789012345678901], "c": [NaN, -Infinity, Infinity, []], "\u00e9\ud83d": "\ud83d\ude00\n\u007f"}"#
        );
        let two = parse(br#"{"a": [1, {}], "b": "\u00e9"}"#).unwrap();
        assert_eq!(
            dumps(&two, Form::indent(1).as_is()),
            "{\n \"a\": [\n  1,\n  {}\n ],\n \"b\": \"é\"\n}".as_bytes()
        );
        assert_eq!(dumps(&two, TIGHT), br#"{"a":[1,{}],"b":"\u00e9"}"#);
    }

    #[test]
    fn what_python_refuses_is_refused() {
        for odd in [
            "",
            "01",
            "1.",
            "+1",
            "[1,]",
            "{\"a\" 1}",
            "\"\t\"",
            "\"\\x\"",
            "\"\\ud83\"",
            "nul",
            "\u{feff}1",
            "{1: 2}",
            "\"a",
            "1 2",
            "-",
            ".5",
            "\u{a0}1",
            "\"\\u+123\"",
            "\"\\",
        ] {
            assert_eq!(parse(odd.as_bytes()), Err(Bad::NotJson), "{odd}");
        }
        assert_eq!(parse("7".repeat(4301).as_bytes()), Err(Bad::NotJson));
        assert_eq!(parse("[".repeat(4301).as_bytes()), Err(Bad::TooDeep));
        // (The last of two names wins, in the place of the first.)
        let twice = parse(br#"{"a": 1, "b": 2, "a": 3}"#).unwrap();
        assert_eq!(dumps(&twice, TIGHT), br#"{"a":3,"b":2}"#);
    }
}
