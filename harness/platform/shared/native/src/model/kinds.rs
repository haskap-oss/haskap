// harness/platform/shared/native/src/model/kinds.rs
// Purpose: What a field of a model may be: text, a number, one of a few words, a list, a mapping, another
//   model. Each reads itself from a document as pydantic does (what is of its type here; another type by
//   pydantic's own rule), and is given to Python as pydantic gives it.
// Used by: model/mod.rs, the files that declare models.

use std::marker::PhantomData;
use std::ops::Deref;
use std::sync::Arc;

use pyo3::IntoPyObjectExt;
use pyo3::prelude::*;
use pyo3::types::{PyBool, PyDict, PyFloat, PyInt, PyList, PyString, PyTuple};

use super::{Cx, Given, How, Loc, Model, More, Str, Texts, Value, ask, read};

// The limits of a field: ("ge", 0), ("max_length", 4).
pub type Limits = &'static [(&'static str, i64)];

pub trait Kind: Sized + Clone + PartialEq {
    // Returns: It as ``given`` has it, or None when it was refused (its problems are noted). Errors: an
    //   exception of Python's that is no refusal.
    fn read(cx: &mut Cx, given: &Value, limits: Limits) -> PyResult<Option<Self>>;

    // Returns: The same in memory of its own, each text the one ``texts`` holds.
    fn anew(&self, _texts: &mut Texts) -> Self {
        self.clone()
    }
    fn give(&self, py: Python<'_>) -> Given;
    fn dump(&self, py: Python<'_>, _how: How) -> Given {
        self.give(py)
    }
    // Returns: Its type as Python writes it.
    fn typing(py: Python<'_>) -> Given;
}

// What a field starts as, from the plain word or number its declaration has.
pub trait Start<From> {
    fn start(from: From) -> Self;
}

impl Start<&str> for Str {
    fn start(from: &str) -> Self {
        from.into()
    }
}

impl Start<i64> for i64 {
    fn start(from: i64) -> Self {
        from
    }
}

// Returns: ``key`` as a step to where a problem is.
pub fn loc(key: &Value) -> PyResult<Loc> {
    Ok(match key {
        Value::Text(t) => Loc::Key(t.clone()),
        Value::Int(n) => Loc::At(*n),
        Value::Bool(b) => Loc::At(i64::from(*b)),
        other => Python::attach(|py| -> PyResult<Loc> {
            let said = crate::py::str_of(other.object(py)?.repr()?.as_any())?;
            Ok(Loc::Key(said.as_str().into()))
        })?,
    })
}

// Returns: ``given`` as pydantic's rule ``rule`` makes it, or None when it refuses it (noted).
pub fn asked(
    cx: &mut Cx,
    given: &Value,
    rule: &'static str,
    of: &[&str],
) -> PyResult<Option<Value>> {
    Python::attach(|py| match ask(&given.object(py)?, rule, of)? {
        Ok(made) => Ok(Some(Value::of(&made)?)),
        Err((kind, more)) => {
            cx.wrong(&kind, given, More::Python(more));
            Ok(None)
        }
    })
}

fn limit(limits: Limits, name: &str) -> Option<i64> {
    limits.iter().find(|(n, _)| *n == name).map(|(_, v)| *v)
}

// Returns: Whether ``n`` is within ``limits``, whose least and most are called ``bounds`` and are the problems
//   ``kinds`` (the one it is not within is noted).
fn within(
    cx: &mut Cx,
    given: &Value,
    n: i64,
    limits: Limits,
    bounds: [&'static str; 2],
    kinds: [&str; 2],
) -> bool {
    let out = [
        limit(limits, bounds[0]).filter(|v| n < *v),
        limit(limits, bounds[1]).filter(|v| n > *v),
    ];
    for i in 0..2 {
        if let Some(v) = out[i] {
            cx.wrong(kinds[i], given, More::Numbers(vec![(bounds[i], v)]));
            return false;
        }
    }
    true
}

impl Kind for Str {
    fn read(cx: &mut Cx, given: &Value, limits: Limits) -> PyResult<Option<Self>> {
        let made = match given {
            Value::Text(t) => t.clone(),
            _ => match asked(cx, given, "str", &[])? {
                Some(Value::Text(t)) => t,
                Some(_) => {
                    // (Half of an emoji: no file Haskap reads has one.)
                    cx.wrong("string_unicode", given, More::None);
                    return Ok(None);
                }
                None => return Ok(None),
            },
        };
        let sound = limits.is_empty() || {
            let n = made.chars().count() as i64;
            let kinds = ["string_too_short", "string_too_long"];
            within(cx, given, n, limits, ["min_length", "max_length"], kinds)
        };
        Ok(sound.then_some(made))
    }

    fn anew(&self, texts: &mut Texts) -> Self {
        texts.one(self)
    }

    fn give(&self, py: Python<'_>) -> Given {
        Ok(PyString::new(py, self).into_any().unbind())
    }

    fn typing(py: Python<'_>) -> Given {
        Ok(py.get_type::<PyString>().into_any().unbind())
    }
}

impl Kind for bool {
    fn read(cx: &mut Cx, given: &Value, _limits: Limits) -> PyResult<Option<Self>> {
        if let Value::Bool(b) = given {
            return Ok(Some(*b));
        }
        Ok(match asked(cx, given, "bool", &[])? {
            Some(Value::Bool(b)) => Some(b),
            _ => None,
        })
    }

    fn give(&self, py: Python<'_>) -> Given {
        self.into_py_any(py)
    }

    fn typing(py: Python<'_>) -> Given {
        Ok(py.get_type::<PyBool>().into_any().unbind())
    }
}

// The problems of a number that is too small or too large.
const NUMBERS: [&str; 2] = ["greater_than_equal", "less_than_equal"];

impl Kind for i64 {
    fn read(cx: &mut Cx, given: &Value, limits: Limits) -> PyResult<Option<Self>> {
        let strict = limit(limits, "strict").is_some();
        let made = match given {
            Value::Int(n) => *n,
            _ => match asked(cx, given, if strict { "strict int" } else { "int" }, &[])? {
                Some(Value::Int(n)) => n,
                Some(past) => {
                    // (A number past 64 bits is past every limit; nothing here is one.)
                    let below = Python::attach(|py| past.object(py)?.lt(0))?;
                    let end = if below { i64::MIN } else { i64::MAX };
                    if within(cx, given, end, limits, ["ge", "le"], NUMBERS) {
                        cx.wrong("int_parsing_size", given, More::None);
                    }
                    return Ok(None);
                }
                None => return Ok(None),
            },
        };
        Ok(within(cx, given, made, limits, ["ge", "le"], NUMBERS).then_some(made))
    }

    fn give(&self, py: Python<'_>) -> Given {
        self.into_py_any(py)
    }

    fn typing(py: Python<'_>) -> Given {
        Ok(py.get_type::<PyInt>().into_any().unbind())
    }
}

impl Kind for f64 {
    fn read(cx: &mut Cx, given: &Value, _limits: Limits) -> PyResult<Option<Self>> {
        if let Value::Float(n) = given {
            return Ok(Some(*n));
        }
        Ok(match asked(cx, given, "float", &[])? {
            Some(Value::Float(n)) => Some(n),
            _ => None,
        })
    }

    fn give(&self, py: Python<'_>) -> Given {
        self.into_py_any(py)
    }

    fn typing(py: Python<'_>) -> Given {
        Ok(py.get_type::<PyFloat>().into_any().unbind())
    }
}

impl<T: Kind> Kind for Option<T> {
    fn read(cx: &mut Cx, given: &Value, limits: Limits) -> PyResult<Option<Self>> {
        if matches!(given, Value::Null) {
            return Ok(Some(None));
        }
        Ok(T::read(cx, given, limits)?.map(Some))
    }

    fn anew(&self, texts: &mut Texts) -> Self {
        self.as_ref().map(|it| it.anew(texts))
    }

    fn give(&self, py: Python<'_>) -> Given {
        self.as_ref()
            .map_or_else(|| Ok(py.None()), |it| it.give(py))
    }

    fn dump(&self, py: Python<'_>, how: How) -> Given {
        self.as_ref()
            .map_or_else(|| Ok(py.None()), |it| it.dump(py, how))
    }

    fn typing(py: Python<'_>) -> Given {
        Ok(T::typing(py)?.bind(py).bitor(py.None())?.unbind())
    }
}

impl<M: Model> Kind for Arc<M> {
    fn read(cx: &mut Cx, given: &Value, _limits: Limits) -> PyResult<Option<Self>> {
        read::<M>(cx, given, M::NAME)
    }

    fn anew(&self, texts: &mut Texts) -> Self {
        Arc::new(M::anew(self, texts))
    }

    fn give(&self, py: Python<'_>) -> Given {
        Ok(M::object(py, self.clone())?.unbind())
    }

    fn dump(&self, py: Python<'_>, how: How) -> Given {
        let all = super::Record::dump(&**self, py, how, &|_| true)?;
        Ok(all.into_any().unbind())
    }

    fn typing(py: Python<'_>) -> Given {
        Ok(M::class(py).into_any().unbind())
    }
}

// The words a field may be, each kept as its place among them.
pub trait Words: Clone + PartialEq + Send + Sync + 'static {
    const ALL: &'static [&'static str];
}

#[derive(Clone, Copy, PartialEq, Eq)]
pub struct OneOf<W>(u8, PhantomData<W>);

impl<W: Words> OneOf<W> {
    fn of(word: &str) -> Option<Self> {
        let at = W::ALL.iter().position(|w| *w == word)?;
        Some(OneOf(at as u8, PhantomData))
    }

    pub fn word(&self) -> &'static str {
        W::ALL[self.0 as usize]
    }
}

impl<W: Words> Deref for OneOf<W> {
    type Target = str;

    fn deref(&self) -> &str {
        self.word()
    }
}

impl<W: Words> Start<&str> for OneOf<W> {
    fn start(from: &str) -> Self {
        OneOf::of(from).unwrap_or(OneOf(0, PhantomData))
    }
}

impl<W: Words> Kind for OneOf<W> {
    fn read(cx: &mut Cx, given: &Value, _limits: Limits) -> PyResult<Option<Self>> {
        if let Some(made) = given.text().and_then(OneOf::of) {
            return Ok(Some(made));
        }
        Ok(match asked(cx, given, "literal", W::ALL)? {
            Some(Value::Text(t)) => OneOf::of(&t),
            _ => None,
        })
    }

    fn give(&self, py: Python<'_>) -> Given {
        Ok(PyString::intern(py, self.word()).into_any().unbind())
    }

    fn typing(py: Python<'_>) -> Given {
        let all = PyTuple::new(py, W::ALL)?;
        let literal = py.import("typing")?.getattr("Literal")?;
        Ok(literal.get_item(all)?.unbind())
    }
}

// Declares the words of fields: words!(Unpack: "zip", "deb";).
#[macro_export]
macro_rules! words {
    ($($name:ident: $($word:literal),+;)*) => { $(
        #[derive(Clone, Copy, PartialEq, Eq)]
        pub struct $name;

        impl $crate::model::kinds::Words for $name {
            const ALL: &'static [&'static str] = &[$($word),+];
        }
    )* };
}

// A list that does not change: a tuple to Python.
#[derive(Clone, PartialEq)]
pub struct List<T>(Box<[T]>);

impl<T> Default for List<T> {
    fn default() -> Self {
        List([].into())
    }
}

impl<T> Deref for List<T> {
    type Target = [T];

    fn deref(&self) -> &[T] {
        &self.0
    }
}

impl<'a, T> IntoIterator for &'a List<T> {
    type Item = &'a T;
    type IntoIter = std::slice::Iter<'a, T>;

    fn into_iter(self) -> Self::IntoIter {
        self.0.iter()
    }
}

impl<T> List<T> {
    pub fn start<F: Copy>(from: &[F]) -> Self
    where
        T: Start<F>,
    {
        List(from.iter().map(|f| T::start(*f)).collect())
    }

    pub fn only(one: T) -> Self {
        List([one].into())
    }
}

// Returns: The items of ``given``, or None when it is no list (noted).
fn items(cx: &mut Cx, given: &Value) -> PyResult<Option<Arc<[Value]>>> {
    Ok(match given {
        Value::List(l) | Value::Tuple(l) => Some(l.clone()),
        _ => match asked(cx, given, "tuple", &[])? {
            Some(Value::Tuple(l)) => Some(l),
            _ => None,
        },
    })
}

// Returns: ``all`` as a list (JSON's) or a tuple.
fn listed(py: Python<'_>, all: Vec<Py<PyAny>>, json: bool) -> Given {
    Ok(if json {
        PyList::new(py, all)?.into_any().unbind()
    } else {
        PyTuple::new(py, all)?.into_any().unbind()
    })
}

// Notes that list ``given`` of ``n`` items is ``kind`` (too short, too long) for its ``bound``.
fn sized(cx: &mut Cx, given: &Value, kind: &str, bound: (&str, i64), n: i64) -> PyResult<()> {
    let more = Python::attach(|py| -> Given {
        let more = PyDict::new(py);
        more.set_item("field_type", "Tuple")?;
        more.set_item(bound.0, bound.1)?;
        more.set_item("actual_length", n)?;
        Ok(more.into_any().unbind())
    })?;
    cx.wrong(kind, given, More::Python(more));
    Ok(())
}

impl<T: Kind> Kind for List<T> {
    fn read(cx: &mut Cx, given: &Value, limits: Limits) -> PyResult<Option<Self>> {
        let Some(items) = items(cx, given)? else {
            return Ok(None);
        };
        let (before, mut out) = (cx.problems.len(), Vec::with_capacity(items.len()));
        let most = limit(limits, "max_length");
        for (i, item) in items.iter().enumerate() {
            if let Some(made) = cx.at(Loc::At(i as i64), |cx| T::read(cx, item, &[]))? {
                out.push(made);
                if let Some(most) = most.filter(|m| out.len() as i64 > *m) {
                    cx.problems.truncate(before);
                    let n = items.len() as i64;
                    sized(cx, given, "too_long", ("max_length", most), n)?;
                    return Ok(None);
                }
            }
        }
        let n = out.len() as i64;
        if let Some(least) = limit(limits, "min_length").filter(|m| n < *m) {
            sized(cx, given, "too_short", ("min_length", least), n)?;
        }
        Ok((cx.problems.len() == before).then(|| List(out.into())))
    }

    fn anew(&self, texts: &mut Texts) -> Self {
        List(self.iter().map(|x| x.anew(texts)).collect())
    }

    fn give(&self, py: Python<'_>) -> Given {
        let all = self.iter().map(|x| x.give(py)).collect::<PyResult<_>>()?;
        listed(py, all, false)
    }

    fn dump(&self, py: Python<'_>, how: How) -> Given {
        let all = self.iter().map(|x| x.dump(py, how));
        listed(py, all.collect::<PyResult<_>>()?, how.json)
    }

    fn typing(py: Python<'_>) -> Given {
        let of = (T::typing(py)?, py.Ellipsis());
        Ok(py.get_type::<PyTuple>().get_item(of)?.unbind())
    }
}

// Two of a kind: the fewest and the most.
#[derive(Clone, PartialEq)]
pub struct Range<T>(pub T, pub T);

impl<T: Kind> Kind for Range<T> {
    fn read(cx: &mut Cx, given: &Value, _limits: Limits) -> PyResult<Option<Self>> {
        let Some(items) = items(cx, given)? else {
            return Ok(None);
        };
        if items.len() > 2 {
            sized(cx, given, "too_long", ("max_length", 2), items.len() as i64)?;
            return Ok(None);
        }
        let mut one = |i: usize| {
            cx.at(Loc::At(i as i64), |cx| match items.get(i) {
                Some(item) => T::read(cx, item, &[]),
                None => {
                    cx.wrong("missing", given, More::None);
                    Ok(None)
                }
            })
        };
        let (a, b) = (one(0)?, one(1)?);
        Ok(a.zip(b).map(|(a, b)| Range(a, b)))
    }

    fn anew(&self, texts: &mut Texts) -> Self {
        Range(self.0.anew(texts), self.1.anew(texts))
    }

    fn give(&self, py: Python<'_>) -> Given {
        listed(py, vec![self.0.give(py)?, self.1.give(py)?], false)
    }

    fn dump(&self, py: Python<'_>, how: How) -> Given {
        listed(py, vec![self.0.give(py)?, self.1.give(py)?], how.json)
    }

    fn typing(py: Python<'_>) -> Given {
        let of = (T::typing(py)?, T::typing(py)?);
        Ok(py.get_type::<PyTuple>().get_item(of)?.unbind())
    }
}

// A mapping in the order it was written, whose keys are ``K``s.
#[derive(Clone)]
pub struct Keyed<K, T>(Box<[(K, T)]>);

// A mapping of names to ``T``s.
pub type Map<T> = Keyed<Str, T>;

impl<K, T> Default for Keyed<K, T> {
    fn default() -> Self {
        Keyed([].into())
    }
}

// (In any order, as Python's.)
impl<K: PartialEq, T: PartialEq> PartialEq for Keyed<K, T> {
    fn eq(&self, other: &Self) -> bool {
        self.0.len() == other.0.len()
            && self.0.iter().enumerate().all(|(i, (k, v))| {
                let same = other.0.get(i).filter(|(o, _)| o == k);
                same.or_else(|| other.0.iter().find(|(o, _)| o == k))
                    .is_some_and(|(_, o)| o == v)
            })
    }
}

impl<K: Deref<Target = str>, T> Keyed<K, T> {
    pub fn get(&self, key: &str) -> Option<&T> {
        self.0.iter().find(|(k, _)| **k == *key).map(|(_, v)| v)
    }

    pub fn has(&self, key: &str) -> bool {
        self.get(key).is_some()
    }

    pub fn iter(&self) -> impl DoubleEndedIterator<Item = (&str, &T)> + Clone {
        self.0.iter().map(|(k, v)| (&**k, v))
    }

    pub fn keys(&self) -> impl DoubleEndedIterator<Item = &str> + Clone {
        self.0.iter().map(|(k, _)| &**k)
    }

    pub fn values(&self) -> impl DoubleEndedIterator<Item = &T> + Clone {
        self.0.iter().map(|(_, v)| v)
    }

    pub fn is_empty(&self) -> bool {
        self.0.is_empty()
    }
}

impl<K: Kind, T: Kind> Keyed<K, T> {
    fn dict(&self, py: Python<'_>, give: impl Fn(&T) -> Given) -> Given {
        let out = PyDict::new(py);
        for (k, v) in &self.0 {
            out.set_item(k.give(py)?, give(v)?)?;
        }
        Ok(out.into_any().unbind())
    }
}

impl<K: Kind, T: Kind> Kind for Keyed<K, T> {
    fn read(cx: &mut Cx, given: &Value, _limits: Limits) -> PyResult<Option<Self>> {
        let rows = match given {
            Value::Map(rows) => rows.clone(),
            _ => match asked(cx, given, "dict", &[])? {
                Some(Value::Map(rows)) => rows,
                _ => return Ok(None),
            },
        };
        let (before, mut out) = (cx.problems.len(), Vec::with_capacity(rows.len()));
        for (key, value) in rows.iter() {
            let (k, v) = cx.at(loc(key)?, |cx| -> PyResult<_> {
                let k = cx.at(Loc::Key("[key]".into()), |cx| K::read(cx, key, &[]))?;
                Ok((k, T::read(cx, value, &[])?))
            })?;
            out.extend(k.zip(v));
        }
        Ok((cx.problems.len() == before).then(|| Keyed(out.into())))
    }

    fn anew(&self, texts: &mut Texts) -> Self {
        let rows = self.0.iter();
        Keyed(rows.map(|(k, v)| (k.anew(texts), v.anew(texts))).collect())
    }

    fn give(&self, py: Python<'_>) -> Given {
        self.dict(py, |v| v.give(py))
    }

    fn dump(&self, py: Python<'_>, how: How) -> Given {
        self.dict(py, |v| v.dump(py, how))
    }

    fn typing(py: Python<'_>) -> Given {
        let of = (K::typing(py)?, T::typing(py)?);
        Ok(py.get_type::<PyDict>().get_item(of)?.unbind())
    }
}
