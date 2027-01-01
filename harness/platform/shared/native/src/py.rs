// harness/platform/shared/native/src/py.rs
// Purpose: What Python's own conversions give, for the parts that read what Python wrote: str(), int()
//   of any size, split(), an ISO time's seconds. What is common is done here; the rest is asked of Python itself
//   (its json, int and datetime), so an odd value is read as it always was.
// Used by: entries/broker.rs, entries/signals.rs, providers/chat_messages.rs, record/tail.rs.

use std::borrow::Cow;

use pyo3::IntoPyObjectExt;
use pyo3::exceptions::{PyOverflowError, PyValueError};
use pyo3::prelude::*;
use pyo3::sync::PyOnceLock;
use pyo3::types::{PyBytes, PyDict, PyList, PyString};
use serde_json::{Number, Value};

// The digits from which on Python refuses a whole number (sys.int_info.default_max_str_digits).
const DIGITS: usize = 4300;
// How deep a value is read: what is deeper reads as null, and never fills the stack.
const DEEPEST: usize = 250;

// Returns: Whether Python's str.split() splits at ``c``.
pub fn is_space(c: char) -> bool {
    c.is_whitespace() || ('\x1c'..='\x1f').contains(&c)
}

// Returns: ``text.split()``.
pub fn words(text: &str) -> impl Iterator<Item = &str> {
    text.split(is_space).filter(|w| !w.is_empty())
}

// Returns: ``text[:n]``.
pub fn cut(text: &str, n: usize) -> &str {
    text.char_indices().nth(n).map_or(text, |(i, _)| &text[..i])
}

// Returns: ``any`` as str() gives it, half of an emoji (which JSON may carry, and Rust's text cannot) as the
//   replacement character.
pub fn str_of(any: &Bound<'_, PyAny>) -> PyResult<String> {
    let text = any.str()?;
    if let Ok(sound) = text.to_str() {
        return Ok(sound.into());
    }
    let raw: Vec<u8> = text
        .call_method1("encode", ("utf-16-le", "surrogatepass"))?
        .extract()?;
    let units: Vec<u16> = raw
        .as_chunks::<2>()
        .0
        .iter()
        .map(|b| u16::from_le_bytes(*b))
        .collect();
    Ok(String::from_utf16_lossy(&units))
}

// Returns: An error of Haskap's own class ``class`` of Python module ``module``, saying ``why``.
pub fn error_of(module: &str, class: &str, why: &str) -> PyErr {
    Python::attach(|py| {
        let class = py.import(module).and_then(|m| m.getattr(class));
        class
            .and_then(|c| c.call1((why,)))
            .map_or_else(|e| e, PyErr::from_value)
    })
}

// Returns: ``held.get(key)``. Errors: Python's own, for what has no keys.
pub fn get<'py>(held: &Bound<'py, PyAny>, key: &str) -> PyResult<Bound<'py, PyAny>> {
    match held.cast::<PyDict>() {
        Ok(d) => Ok(d
            .get_item(key)?
            .unwrap_or_else(|| held.py().None().into_bound(held.py()))),
        Err(_) => held.call_method1("get", (key,)),
    }
}

// Returns: ``value or other``.
pub fn or<'py>(value: &Bound<'py, PyAny>, other: &str) -> PyResult<Bound<'py, PyAny>> {
    if value.is_truthy()? {
        Ok(value.clone())
    } else {
        Ok(PyString::new(value.py(), other).into_any())
    }
}

// Returns: ``json.loads(text)``. Errors: Python's own.
pub fn loads<'py>(text: &Bound<'py, PyAny>) -> PyResult<Bound<'py, PyAny>> {
    static LOADS: PyOnceLock<Py<PyAny>> = PyOnceLock::new();
    LOADS.import(text.py(), "json", "loads")?.call1((text,))
}

// Returns: ``json.dumps(value)``: plain ASCII. Errors: Python's own.
pub fn dumps<'py>(value: &Bound<'py, PyAny>) -> PyResult<Bound<'py, PyString>> {
    static DUMPS: PyOnceLock<Py<PyAny>> = PyOnceLock::new();
    let text = DUMPS.import(value.py(), "json", "dumps")?.call1((value,))?;
    Ok(text.cast_into()?)
}

// Returns: ``value`` as text, "" where it is not true to Python (str(value or "")).
pub fn said(value: Option<&Bound<'_, PyAny>>) -> PyResult<Text> {
    match value {
        Some(v) if v.is_truthy()? => v.str()?.extract(),
        _ => Ok(Text::default()),
    }
}

// Text exactly as Python holds it: its code points in order, half of a pair (a name that is not text, half an
// emoji) kept as the half it is, which Rust's own text cannot. Two are equal, and in order, as in Python.
#[derive(Clone, Debug, Default, PartialEq, Eq, PartialOrd, Ord, Hash)]
pub struct Text(Vec<u8>);

impl Text {
    pub fn push(&mut self, more: impl AsRef<[u8]>) {
        self.0.extend_from_slice(more.as_ref());
    }

    // Returns: A piece of a text, cut beside a plain ASCII character.
    pub fn part(bytes: &[u8]) -> Self {
        Text(bytes.into())
    }

    pub fn is(&self, text: &str) -> bool {
        self.0 == text.as_bytes()
    }

    pub fn is_empty(&self) -> bool {
        self.0.is_empty()
    }

    // Returns: It as Rust's own text, or None where half of a pair is in it.
    pub fn plain(&self) -> Option<&str> {
        std::str::from_utf8(&self.0).ok()
    }

    // Returns: What stands before its first "/" and after it, or None without one.
    pub fn halves(&self) -> Option<(Text, Text)> {
        self.cut_at(b'/')
    }

    // Returns: What stands before its first ``mark`` and after it, or None without one.
    pub fn cut_at(&self, mark: u8) -> Option<(Text, Text)> {
        let at = self.0.iter().position(|b| *b == mark)?;
        Some((Text::part(&self.0[..at]), Text::part(&self.0[at + 1..])))
    }

    // Returns: A model reference's own id (harness/providers split()[1]): what follows its first "/", all of
    //   it without one.
    pub fn id(&self) -> Text {
        self.halves().map_or_else(|| self.clone(), |(_, id)| id)
    }

    // Returns: ``id()``, or all of it where that is nothing.
    pub fn bare(&self) -> Text {
        let id = self.id();
        if id.is_empty() { self.clone() } else { id }
    }

    // Returns: ``" ".join(text.split())``.
    pub fn squeezed(&self) -> Text {
        // Adds ``piece``, after a space where a gap came before it.
        fn add(out: &mut Text, gap: &mut bool, piece: &[u8]) {
            if std::mem::take(gap) && !out.is_empty() {
                out.push(" ");
            }
            out.push(piece);
        }
        let (mut out, mut gap) = (Text::default(), false);
        for chunk in self.0.utf8_chunks() {
            for c in chunk.valid().chars() {
                if is_space(c) {
                    gap = true;
                } else {
                    add(&mut out, &mut gap, c.encode_utf8(&mut [0; 4]).as_bytes());
                }
            }
            if !chunk.invalid().is_empty() {
                add(&mut out, &mut gap, chunk.invalid());
            }
        }
        out
    }

    // Returns: ``text[:1].upper() + text[1:]``, or its first letter made small.
    pub fn first_letter(&self, large: bool) -> Text {
        let sound = self.0.utf8_chunks().next().map_or("", |c| c.valid());
        let Some(first) = sound.chars().next() else {
            return self.clone();
        };
        let changed: String = if large {
            first.to_uppercase().collect()
        } else {
            first.to_lowercase().collect()
        };
        joined(&[&changed, &&self.0[first.len_utf8()..]])
    }

    // Returns: What stands before the first ``mark`` in it, all of it without one.
    pub fn before(&self, mark: &str) -> Text {
        let at = self
            .0
            .windows(mark.len())
            .position(|w| w == mark.as_bytes());
        at.map_or_else(|| self.clone(), |at| Text::part(&self.0[..at]))
    }

    // Returns: ``text.replace(old, "")``.
    pub fn without(&self, old: &str) -> Text {
        let mut out = Text::default();
        let mut rest = self.0.as_slice();
        while let Some(at) = rest.windows(old.len()).position(|w| w == old.as_bytes()) {
            out.push(&rest[..at]);
            rest = &rest[at + old.len()..];
        }
        out.push(rest);
        out
    }

    // Returns: ``text.rstrip(end)``.
    pub fn cut_end(&self, end: char) -> Text {
        let kept = self.0.iter().rposition(|b| *b != end as u8);
        Text::part(&self.0[..kept.map_or(0, |i| i + 1)])
    }

    // Returns: ``text.rstrip()``.
    pub fn trimmed_end(&self) -> Text {
        let mut out = self.0.as_slice();
        while let Some(last) = out.utf8_chunks().last()
            && last.invalid().is_empty()
            && let Some(c) = last.valid().chars().next_back().filter(|c| is_space(*c))
        {
            out = &out[..out.len() - c.len_utf8()];
        }
        Text::part(out)
    }

    // Returns: ``text.strip()``.
    pub fn trimmed(&self) -> Text {
        let mut out = self.trimmed_end();
        let mut start = 0;
        if let Some(first) = out.0.utf8_chunks().next() {
            start = first.valid().len() - first.valid().trim_start_matches(is_space).len();
        }
        out.0.drain(..start);
        out
    }

    // Returns: ``text.lower()``.
    pub fn lower(&self, py: Python<'_>) -> PyResult<Text> {
        if self.0.is_ascii() {
            return Ok(Text(self.0.to_ascii_lowercase()));
        }
        self.into_pyobject(py)?.call_method0("lower")?.extract()
    }

    pub fn contains(&self, piece: &str) -> bool {
        self.0.windows(piece.len()).any(|w| w == piece.as_bytes())
    }

    pub fn starts_with(&self, start: &str) -> bool {
        self.0.starts_with(start.as_bytes())
    }

    pub fn ends_with(&self, end: &str) -> bool {
        self.0.ends_with(end.as_bytes())
    }

    // Returns: The text with U+FFFD for each half of a pair, every byte of the rest in its place: what is found in it
    //   is cut from the text itself.
    pub fn seen(&self) -> Cow<'_, str> {
        if let Ok(sound) = std::str::from_utf8(&self.0) {
            return sound.into();
        }
        let mut bytes = self.0.clone();
        for at in 0..bytes.len().saturating_sub(2) {
            if bytes[at] == 0xED && bytes[at + 1] >= 0xA0 {
                bytes[at..at + 3].copy_from_slice("\u{FFFD}".as_bytes());
            }
        }
        String::from_utf8_lossy(&bytes).into_owned().into()
    }

    #[cfg(test)]
    pub fn sound(&self) -> &str {
        std::str::from_utf8(&self.0).unwrap()
    }
}

// Returns: Text of ``parts`` one after the other.
pub fn joined(parts: &[&dyn AsRef<[u8]>]) -> Text {
    let mut out = Text::default();
    for part in parts {
        out.push(part);
    }
    out
}

// (A text is found in a set by its bytes alone.)
impl std::borrow::Borrow<[u8]> for Text {
    fn borrow(&self) -> &[u8] {
        &self.0
    }
}

impl AsRef<[u8]> for Text {
    fn as_ref(&self) -> &[u8] {
        &self.0
    }
}

impl From<String> for Text {
    fn from(text: String) -> Self {
        Text(text.into())
    }
}

impl From<&str> for Text {
    fn from(text: &str) -> Self {
        Text(text.into())
    }
}

impl<'py> FromPyObject<'_, 'py> for Text {
    type Error = PyErr;

    fn extract(any: Borrowed<'_, 'py, PyAny>) -> PyResult<Self> {
        let text = any.cast::<PyString>()?;
        if let Ok(sound) = text.to_str() {
            return Ok(sound.into());
        }
        let raw = text.call_method1("encode", ("utf-8", "surrogatepass"))?;
        Ok(Text(raw.extract()?))
    }
}

impl<'py> IntoPyObject<'py> for &Text {
    type Target = PyString;
    type Output = Bound<'py, PyString>;
    type Error = PyErr;

    fn into_pyobject(self, py: Python<'py>) -> PyResult<Self::Output> {
        if let Ok(sound) = std::str::from_utf8(&self.0) {
            return Ok(PyString::new(py, sound));
        }
        let raw = PyBytes::new(py, &self.0);
        let text = raw.call_method1("decode", ("utf-8", "surrogatepass"))?;
        Ok(text.cast_into()?)
    }
}

impl<'py> IntoPyObject<'py> for Text {
    type Target = PyString;
    type Output = Bound<'py, PyString>;
    type Error = PyErr;

    fn into_pyobject(self, py: Python<'py>) -> PyResult<Self::Output> {
        (&self).into_pyobject(py)
    }
}

// Returns: Whether Python takes ``value`` for true.
pub fn truthy(value: Option<&Value>) -> bool {
    match value {
        None | Some(Value::Null) => false,
        Some(Value::Bool(b)) => *b,
        Some(Value::Number(n)) => n.as_f64() != Some(0.0),
        Some(Value::String(s)) => !s.is_empty(),
        Some(Value::Array(a)) => !a.is_empty(),
        Some(Value::Object(o)) => !o.is_empty(),
    }
}

// Returns: Whether number ``text``, as JSON writes it, is a float to Python.
fn is_float(text: &str) -> bool {
    text.contains(['.', 'e', 'E'])
}

// Returns: ``value`` as Python's own data.
pub fn object<'py>(py: Python<'py>, value: &Value) -> PyResult<Bound<'py, PyAny>> {
    match value {
        Value::Null => Ok(py.None().into_bound(py)),
        Value::Bool(b) => b.into_bound_py_any(py),
        Value::Number(n) => {
            let text = n.to_string();
            let kind = if is_float(&text) { "float" } else { "int" };
            py.import("builtins")?.getattr(kind)?.call1((text,))
        }
        Value::String(s) => s.into_bound_py_any(py),
        Value::Array(a) => {
            let out = PyList::empty(py);
            for x in a {
                out.append(object(py, x)?)?;
            }
            Ok(out.into_any())
        }
        Value::Object(o) => {
            let out = PyDict::new(py);
            for (k, x) in o {
                out.set_item(k, object(py, x)?)?;
            }
            Ok(out.into_any())
        }
    }
}

// Returns: ``str(value)`` (an absent one is None).
pub fn string(value: Option<&Value>) -> PyResult<String> {
    match value {
        None | Some(Value::Null) => Ok("None".into()),
        Some(Value::Bool(b)) => Ok(if *b { "True" } else { "False" }.into()),
        Some(Value::String(s)) => Ok(s.clone()),
        Some(other) => Python::attach(|py| str_of(&object(py, other)?)),
    }
}

// Returns: ``str(value or "")``.
pub fn text(value: Option<&Value>) -> PyResult<String> {
    if truthy(value) {
        string(value)
    } else {
        Ok(String::new())
    }
}

// Returns: ``int(value or 0)``, of any size. Errors: Python's own, for what is no number.
pub fn int(value: Option<&Value>) -> PyResult<Number> {
    let Some(value) = value.filter(|v| truthy(Some(v))) else {
        return Ok(0.into());
    };
    if let Value::Number(n) = value
        && let Some(i) = n.as_i64()
    {
        return Ok(i.into());
    }
    Python::attach(|py| {
        let whole = py
            .import("builtins")?
            .getattr("int")?
            .call1((object(py, value)?,))?;
        number(&whole)
    })
}

// Returns: The whole numbers ``all`` added up.
pub fn sum(all: &[Number]) -> PyResult<Number> {
    let small = all
        .iter()
        .try_fold(0i64, |so_far, n| so_far.checked_add(n.as_i64()?));
    if let Some(total) = small {
        return Ok(total.into());
    }
    Python::attach(|py| {
        let mut total = 0.into_bound_py_any(py)?;
        for n in all {
            total = total.add(object(py, &Value::Number(n.clone()))?)?;
        }
        number(&total)
    })
}

// Returns: Python's whole number ``whole``, with every digit.
fn number(whole: &Bound<'_, PyAny>) -> PyResult<Number> {
    let digits: String = whole.str()?.extract()?;
    digits
        .parse()
        .map_err(|_| PyValueError::new_err(format!("no whole number: {digits}")))
}

// Returns: Whole number ``n`` as a fraction. Errors: Python's own, for one no fraction holds.
pub fn float(n: &Number) -> PyResult<f64> {
    match n.to_string().parse::<f64>() {
        Ok(f) if f.is_finite() => Ok(f),
        _ => Err(PyOverflowError::new_err(
            "int too large to convert to float",
        )),
    }
}

// Returns: Days from 1970-01-01 to the day ``d`` of month ``m`` of year ``y``.
fn days(y: i64, m: i64, d: i64) -> i64 {
    let y = if m <= 2 { y - 1 } else { y };
    let era = y.div_euclid(400);
    let yoe = y - era * 400;
    let doy = (153 * (if m > 2 { m - 3 } else { m + 9 }) + 2) / 5 + d - 1;
    era * 146_097 + yoe * 365 + yoe / 4 - yoe / 100 + doy - 719_468
}

// Returns: (year, month, day) of the day ``z`` days after 1970-01-01.
pub fn civil(z: i64) -> (i64, i64, i64) {
    let z = z + 719_468;
    let era = z.div_euclid(146_097);
    let doe = z - era * 146_097;
    let yoe = (doe - doe / 1460 + doe / 36_524 - doe / 146_096) / 365;
    let doy = doe - (365 * yoe + yoe / 4 - yoe / 100);
    let mp = (5 * doy + 2) / 153;
    let m = if mp < 10 { mp + 3 } else { mp - 9 };
    (
        yoe + era * 400 + i64::from(m <= 2),
        m,
        doy - (153 * mp + 2) / 5 + 1,
    )
}

// Returns: The second ``at`` since 1970 as an HTTP header writes it ("Thu, 01 Jan 1970 00:00:00 GMT").
pub fn http_date(at: i64) -> String {
    const DAYS: [&str; 7] = ["Thu", "Fri", "Sat", "Sun", "Mon", "Tue", "Wed"];
    const MONTHS: [&str; 12] = [
        "Jan", "Feb", "Mar", "Apr", "May", "Jun", "Jul", "Aug", "Sep", "Oct", "Nov", "Dec",
    ];
    let (day, s) = (at.div_euclid(86_400), at.rem_euclid(86_400));
    let (y, m, d) = civil(day);
    format!(
        "{}, {d:02} {} {y:04} {:02}:{:02}:{:02} GMT",
        DAYS[day.rem_euclid(7) as usize],
        MONTHS[(m - 1) as usize],
        s / 3600,
        s / 60 % 60,
        s % 60
    )
}

// Returns: The microseconds since 1970 of an ISO time in UTC as Haskap writes it (its fraction of three
//   or six digits, or none), or None for any other.
fn utc_micros(text: &str) -> Option<i64> {
    let b = text
        .strip_suffix("+00:00")
        .or_else(|| text.strip_suffix('Z'))?
        .as_bytes();
    let two = |i: usize| -> Option<i64> {
        let (a, c) = (*b.get(i)?, *b.get(i + 1)?);
        (a.is_ascii_digit() && c.is_ascii_digit()).then(|| i64::from((a - b'0') * 10 + c - b'0'))
    };
    let at = |i: usize, c: u8| b.get(i) == Some(&c);
    if !(at(4, b'-') && at(7, b'-') && at(10, b'T') && at(13, b':') && at(16, b':')) {
        return None;
    }
    let (y, m, d) = (two(0)? * 100 + two(2)?, two(5)?, two(8)?);
    let (h, min, s) = (two(11)?, two(14)?, two(17)?);
    let us = match b.len() {
        19 => 0,
        23 | 26 if at(19, b'.') && b[20..].iter().all(u8::is_ascii_digit) => {
            let n = b[20..].iter().fold(0, |n, c| n * 10 + i64::from(c - b'0'));
            if b.len() == 23 { n * 1000 } else { n }
        }
        _ => return None,
    };
    let day = days(y, m, d);
    let sound = y >= 1 && (1..=12).contains(&m) && civil(day) == (y, m, d);
    (sound && h < 24 && min < 60 && s < 60)
        .then_some((day * 86_400 + h * 3600 + min * 60 + s) * 1_000_000 + us)
}

// Returns: ``us`` microseconds in seconds, rounded once: past the year 2255 they fit no ``f64``, and
//   are read from their digits.
fn in_seconds(us: i64) -> f64 {
    if us.unsigned_abs() <= 1 << 53 {
        return us as f64 / 1e6;
    }
    format!("{us}e-6").parse().unwrap_or(us as f64 / 1e6)
}

// Returns: The seconds since 1970 of ISO time ``text``; 0 for what is none.
pub fn epoch(text: &str) -> PyResult<f64> {
    Ok(instant(text)?.unwrap_or(0.0))
}

// Returns: The seconds since 1970 of ISO time ``text``, None for what is none.
pub fn instant(text: &str) -> PyResult<Option<f64>> {
    if text.is_empty() {
        return Ok(None);
    }
    if let Some(us) = utc_micros(text) {
        return Ok(Some(in_seconds(us)));
    }
    Python::attach(|py| {
        let read = || {
            py.import("datetime")?
                .getattr("datetime")?
                .call_method1("fromisoformat", (text,))?
                .call_method0("timestamp")?
                .extract()
        };
        read().map(Some).or_else(|e: PyErr| {
            let none = e.is_instance_of::<pyo3::exceptions::PyValueError>(py)
                || e.is_instance_of::<pyo3::exceptions::PyTypeError>(py);
            if none { Ok(None) } else { Err(e) }
        })
    })
}

// When something recorded happened: its time as the record has it, or a moment in microseconds.
#[derive(Clone, Debug, PartialEq)]
pub enum Moment {
    Text(Box<str>),
    Micros(i64),
}

impl Moment {
    // Returns: The moment ``ts`` (seconds, or an ISO time) names. Errors: Python's own, for seconds no
    //   calendar has.
    pub fn of(ts: Option<&Value>) -> PyResult<Moment> {
        let seconds = match ts {
            Some(Value::Number(n)) => n.as_f64().unwrap_or(f64::NAN),
            Some(Value::Bool(b)) => f64::from(u8::from(*b)),
            other => return Ok(Moment::Text(text(other)?.into())),
        };
        Moment::seconds(seconds)
    }

    // Returns: The moment ``seconds`` after 1970, rounded to a microsecond as Python rounds.
    pub fn seconds(seconds: f64) -> PyResult<Moment> {
        if !(0.0..253_402_300_799.0).contains(&seconds) {
            return Python::attach(|py| {
                let dt = py.import("datetime")?;
                let at = dt
                    .getattr("datetime")?
                    .call_method1("fromtimestamp", (seconds, dt.getattr("UTC")?))?;
                Ok(Moment::Text(
                    at.call_method0("isoformat")?.extract::<String>()?.into(),
                ))
            });
        }
        let us = (seconds.fract() * 1e6).round_ties_even() as i64;
        Ok(Moment::Micros(seconds.trunc() as i64 * 1_000_000 + us))
    }

    // Returns: Its seconds since 1970.
    pub fn epoch(&self) -> PyResult<f64> {
        match self {
            Moment::Text(t) => epoch(t),
            Moment::Micros(us) => Ok(in_seconds(*us)),
        }
    }

    // Returns: It as an ISO time.
    pub fn iso(&self) -> String {
        match self {
            Moment::Text(t) => t.to_string(),
            Moment::Micros(all) => {
                let (secs, us) = (all.div_euclid(1_000_000), all.rem_euclid(1_000_000));
                let ((y, m, d), s) = (civil(secs.div_euclid(86_400)), secs.rem_euclid(86_400));
                let fraction = if us == 0 {
                    String::new()
                } else {
                    format!(".{us:06}")
                };
                format!(
                    "{y:04}-{m:02}-{d:02}T{:02}:{:02}:{:02}{fraction}+00:00",
                    s / 3600,
                    s / 60 % 60,
                    s % 60
                )
            }
        }
    }
}

// Returns: The JSON object line ``line`` holds, or None. Errors: Python's own (one nested too deep).
pub fn row(line: &str) -> PyResult<Option<serde_json::Map<String, Value>>> {
    // (The name serde_json itself has for a number would make one of an object that has it.)
    let odd = long_number(line) || line.contains("$serde_json::private");
    let value = match serde_json::from_str(line) {
        Ok(value) if !odd => value,
        // (What Python reads and this does not: half of an emoji, a NaN, a very deep one.)
        _ if line.contains('{') => Python::attach(|py| -> PyResult<Value> {
            let json = py.import("json")?;
            let read = match json.call_method1("loads", (line,)) {
                Ok(read) => read,
                Err(e) if e.is_instance_of::<pyo3::exceptions::PyValueError>(py) => {
                    return Ok(Value::Null);
                }
                Err(e) => return Err(e),
            };
            value_of(&read)
        })?,
        _ => Value::Null,
    };
    Ok(if let Value::Object(o) = value {
        Some(o)
    } else {
        None
    })
}

// Returns: Whether ``text`` has a number in it that may be too long for Python to read.
pub fn long_number(text: &str) -> bool {
    text.len() >= DIGITS
        && text
            .split(|c: char| !c.is_ascii_digit())
            .any(|run| run.len() >= DIGITS)
}

// Returns: Python data that came from JSON as a Value.
pub fn value_of(any: &Bound<'_, PyAny>) -> PyResult<Value> {
    value_at(any, 0)
}

fn value_at(any: &Bound<'_, PyAny>, depth: usize) -> PyResult<Value> {
    if any.is_none() || depth > DEEPEST {
        return Ok(Value::Null);
    }
    if any.is_instance_of::<PyString>() {
        return Ok(Value::String(str_of(any)?));
    }
    if let Ok(d) = any.cast::<PyDict>() {
        return d
            .iter()
            .map(|(k, v)| Ok((str_of(&k)?, value_at(&v, depth + 1)?)))
            .collect::<PyResult<_>>()
            .map(Value::Object);
    }
    if any.is_instance_of::<PyList>() || any.is_instance_of::<pyo3::types::PyTuple>() {
        return any
            .try_iter()?
            .map(|x| value_at(&x?, depth + 1))
            .collect::<PyResult<_>>()
            .map(Value::Array);
    }
    if any.is_instance_of::<pyo3::types::PyBool>() {
        return Ok(Value::Bool(any.extract()?));
    }
    // (A number reads as Python writes it; one JSON cannot write, a NaN, is no number here.)
    Ok(serde_json::from_str(&str_of(any.repr()?.as_any())?).unwrap_or(Value::Null))
}

#[cfg(test)]
mod tests {
    use super::*;

    #[test]
    fn a_day_is_counted_and_named_back() {
        for z in (-800_000..3_000_000).step_by(37) {
            let (y, m, d) = civil(z);
            assert_eq!(days(y, m, d), z);
        }
        assert_eq!(utc_micros("2026-02-29T00:00:00+00:00"), None);
        assert_eq!(utc_micros("1970-01-02T00:00:01.500Z"), Some(86_401_500_000));
        assert_eq!(utc_micros("1970-01-02 00:00:01Z"), None);
        assert_eq!(http_date(951_827_696), "Tue, 29 Feb 2000 12:34:56 GMT");
    }

    #[test]
    fn a_time_past_2255_is_rounded_once() {
        assert_eq!(in_seconds(1_500_000), 1.5);
        assert_eq!(in_seconds(-1_500_000), -1.5);
        assert_eq!(in_seconds(25_040_172_685_592_686), 25_040_172_685.592_686);
    }

    #[test]
    fn whole_numbers_add_up_and_become_fractions() {
        assert_eq!(
            sum(&[3.into(), 4.into(), (-9).into()]).unwrap(),
            (-2).into()
        );
        assert_eq!(float(&1500.into()).unwrap(), 1500.0);
    }

    #[test]
    fn words_are_split_and_cut_as_python_does() {
        assert_eq!(
            words(" a\u{1c}b\u{a0}c\u{200b} ").collect::<Vec<_>>(),
            ["a", "b", "c\u{200b}"]
        );
        assert_eq!(
            (cut("héllo", 2), cut("hé", 5), cut("", 0)),
            ("hé", "hé", "")
        );
    }
}
