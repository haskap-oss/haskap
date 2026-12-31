// harness/platform/shared/native/src/raw.rs
// Purpose: JSON read one level at a time: an object's names with their values as they were written, so that what is not
//   looked at is neither built nor changed.
// Used by: runtime/browser_relay.rs, runtime/provider_keys.rs.

use std::borrow::Cow;
use std::fmt;

use indexmap::IndexMap;
use pyo3::exceptions::PyValueError;
use pyo3::prelude::*;
use pyo3::types::PyString;
use serde::de::{Deserialize, DeserializeSeed, Deserializer, IgnoredAny, MapAccess, Visitor};
use serde_json::value::RawValue;

use crate::py::{loads, str_of};

pub fn unreadable(what: &str) -> PyErr {
    PyValueError::new_err(format!("{what} cannot be read"))
}

// An object's names (as written, and as read) with their values as written: of a name given twice the last value, in
// the place of the first, as Python reads one.
#[derive(Default)]
pub struct Object<'a>(pub IndexMap<Cow<'a, str>, (&'a str, &'a str)>);

impl<'de> Deserialize<'de> for Object<'de> {
    fn deserialize<D: Deserializer<'de>>(from: D) -> Result<Self, D::Error> {
        struct Read;
        impl<'de> Visitor<'de> for Read {
            type Value = Object<'de>;

            fn expecting(&self, f: &mut fmt::Formatter<'_>) -> fmt::Result {
                f.write_str("an object")
            }

            fn visit_map<A: MapAccess<'de>>(self, mut map: A) -> Result<Self::Value, A::Error> {
                let mut out = IndexMap::new();
                while let Some((key, value)) = map.next_entry::<&RawValue, &RawValue>()? {
                    out.insert(word(key.get()), (key.get(), value.get()));
                }
                Ok(Object(out))
            }
        }
        from.deserialize_map(Read)
    }
}

impl<'a> Object<'a> {
    // Returns: The object ``raw`` holds, or None when it holds none that can be read.
    pub fn of(raw: &'a str) -> Option<Self> {
        serde_json::from_str(raw).ok()
    }

    // Returns: The object under ``name``, an empty one when there is nothing. Errors: ValueError for anything else.
    pub fn within(&self, name: &str) -> PyResult<Object<'a>> {
        match self.get(name) {
            Some(raw) if truthy(raw) => Object::of(raw).ok_or_else(|| unreadable(name)),
            _ => Ok(Object::default()),
        }
    }

    pub fn get(&self, name: &str) -> Option<&'a str> {
        self.0.get(name).map(|(_, value)| *value)
    }

    pub fn has(&self, name: &str) -> bool {
        self.get(name).is_some_and(truthy)
    }

    // Returns: ``str(x or "")`` of what is under ``name``.
    pub fn text(&self, name: &str) -> String {
        self.get(name).map(said).unwrap_or_default()
    }

    // Returns: ``int(x or 0)`` of what is under ``name``. Errors: ValueError for what is no number.
    pub fn whole(&self, name: &str) -> PyResult<i64> {
        self.get(name)
            .map_or(Some(0), whole)
            .ok_or_else(|| unreadable(name))
    }

    // Returns: The object written again without the names in ``drop``, with the values of ``more``: in their place, or
    //   after the others.
    pub fn written(&self, drop: &[&str], more: &[(&str, &str)]) -> String {
        let mut out = String::from("{");
        for (known, (name, value)) in self.0.iter().filter(|(n, _)| !drop.contains(&&***n)) {
            let new = more.iter().find(|(name, _)| name == known);
            field(&mut out, name, new.map_or(value, |(_, value)| value));
        }
        for (name, value) in more {
            if drop.contains(name) || !self.0.contains_key(*name) {
                field(&mut out, &json(name), value);
            }
        }
        out.push('}');
        out
    }
}

fn field(out: &mut String, name: &str, value: &str) {
    if out.len() > 1 {
        out.push(',');
    }
    out.push_str(name);
    out.push(':');
    out.push_str(value);
}

pub fn json(text: &str) -> String {
    serde_json::Value::from(text).to_string()
}

// Returns: The text the JSON string ``raw`` holds. (Half of an emoji in it, which Rust's text cannot hold, as Python's
//   text read by crate::py::str_of.)
pub fn word(raw: &str) -> Cow<'_, str> {
    if let Some(plain) = raw.strip_prefix('"').and_then(|r| r.strip_suffix('"'))
        && !plain.contains('\\')
    {
        return plain.into();
    }
    serde_json::from_str::<String>(raw)
        .ok()
        .or_else(|| Python::attach(|py| str_of(&loads(PyString::new(py, raw).as_any()).ok()?).ok()))
        .unwrap_or_default()
        .into()
}

// Returns: Whether Python takes the JSON value ``raw`` for true.
pub fn truthy(raw: &str) -> bool {
    match raw.as_bytes().first() {
        None | Some(b'n' | b'f') => false,
        Some(b't') => true,
        Some(b'"') => raw != "\"\"",
        Some(b'[' | b'{') => !raw[1..raw.len() - 1].trim().is_empty(),
        _ => raw.parse::<f64>() != Ok(0.0),
    }
}

pub fn said(raw: &str) -> String {
    match raw.as_bytes().first() {
        _ if !truthy(raw) => String::new(),
        Some(b'"') => word(raw).into(),
        Some(b't') => "True".into(),
        _ => raw.into(),
    }
}

pub fn whole(raw: &str) -> Option<i64> {
    if !truthy(raw) {
        return Some(0);
    }
    if raw == "true" {
        return Some(1);
    }
    if raw.starts_with('"') {
        return word(raw).trim().parse().ok();
    }
    raw.parse().ok().or_else(|| {
        let n: f64 = raw.parse().ok()?;
        (n.abs() < 9e18).then_some(n as i64)
    })
}

// Returns: What is under ``names``, one within the other, in the JSON object ``text``, read in one pass: Some(None) when
//   there is nothing. None when it cannot be told so: ``text`` is no JSON, or something on the way is no object.
pub fn under<'a>(text: &'a str, names: &[&str]) -> Option<Option<&'a str>> {
    struct Way<'n>(&'n [&'n str]);
    impl<'de> DeserializeSeed<'de> for Way<'_> {
        type Value = Option<&'de str>;

        fn deserialize<D: Deserializer<'de>>(self, from: D) -> Result<Self::Value, D::Error> {
            from.deserialize_map(self)
        }
    }
    impl<'de> Visitor<'de> for Way<'_> {
        type Value = Option<&'de str>;

        fn expecting(&self, f: &mut fmt::Formatter<'_>) -> fmt::Result {
            f.write_str("an object")
        }

        fn visit_map<A: MapAccess<'de>>(self, mut map: A) -> Result<Self::Value, A::Error> {
            let mut found = None;
            while let Some(key) = map.next_key::<&RawValue>()? {
                match self.0 {
                    [name, rest @ ..] if word(key.get()) == *name => {
                        found = match rest {
                            [] => Some(map.next_value::<&RawValue>()?.get()),
                            rest => map.next_value_seed(Way(rest))?,
                        }
                    }
                    _ => {
                        map.next_value::<IgnoredAny>()?;
                    }
                }
            }
            Ok(found)
        }
    }
    let mut from = serde_json::Deserializer::from_str(text);
    let found = Way(names).deserialize(&mut from).ok()?;
    from.end().ok()?;
    Some(found)
}
