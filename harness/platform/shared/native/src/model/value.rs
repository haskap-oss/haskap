// harness/platform/shared/native/src/model/value.rs
// Purpose: A document as it was read (a YAML file, or the plain data Python hands over), before it is checked
//   against a model: texts, numbers, lists and mappings in Rust, a part that stands in several places held
//   once. What is none of those (a date, an object of Python's) is kept as Python's own.
// Used by: model/yaml.rs, model/mod.rs, entries/manifest.rs.

use std::collections::{HashMap, HashSet};
use std::ops::Deref;
use std::sync::Arc;

use pyo3::IntoPyObjectExt;
use pyo3::prelude::*;
use pyo3::types::{PyBool, PyDict, PyFloat, PyInt, PyList, PyString, PyTuple};

// How deep a document is read: what is deeper stays Python's own.
pub const DEEPEST: usize = 150;

// A text that is held once however many places have it; the empty one takes no memory.
#[derive(Clone, Debug, Default, PartialEq, Eq, Hash, PartialOrd, Ord)]
pub struct Str(Option<Arc<str>>);

impl Deref for Str {
    type Target = str;

    fn deref(&self) -> &str {
        self.0.as_deref().unwrap_or("")
    }
}

impl From<&str> for Str {
    fn from(text: &str) -> Self {
        Str((!text.is_empty()).then(|| text.into()))
    }
}

impl std::fmt::Display for Str {
    fn fmt(&self, f: &mut std::fmt::Formatter<'_>) -> std::fmt::Result {
        f.write_str(self)
    }
}

// The texts read so far, so the same one is held once.
#[derive(Default)]
pub struct Texts(HashSet<Arc<str>>);

impl Texts {
    pub fn one(&mut self, text: &str) -> Str {
        if text.is_empty() {
            return Str(None);
        }
        if let Some(had) = self.0.get(text) {
            return Str(Some(had.clone()));
        }
        let made: Arc<str> = text.into();
        self.0.insert(made.clone());
        Str(Some(made))
    }
}

#[derive(Clone, Debug)]
pub enum Value {
    Null,
    Bool(bool),
    Int(i64),
    Float(f64),
    Text(Str),
    List(Arc<[Value]>),
    Tuple(Arc<[Value]>),
    Map(Arc<[(Value, Value)]>),
    // Python's own object.
    Other(Arc<Py<PyAny>>),
}

// What reads Python's data: the texts it has met, the lists and mappings it has read (by address, while they
// are alive) and those it is inside of.
#[derive(Default)]
struct Reader {
    texts: Texts,
    read: HashMap<usize, Value>,
    inside: HashSet<usize>,
}

impl Value {
    // Returns: Python data ``any``. Errors: Python's own (one that cannot be walked).
    pub fn of(any: &Bound<'_, PyAny>) -> PyResult<Value> {
        Reader::default().value(any)
    }

    pub fn text(&self) -> Option<&str> {
        match self {
            Value::Text(t) => Some(t),
            _ => None,
        }
    }

    pub fn map(&self) -> Option<&[(Value, Value)]> {
        match self {
            Value::Map(m) => Some(m),
            _ => None,
        }
    }

    pub fn items(&self) -> Option<&[Value]> {
        match self {
            Value::List(l) | Value::Tuple(l) => Some(l),
            _ => None,
        }
    }

    // Returns: ``self.get(key)`` of a mapping; None for one without it, and for what is no mapping.
    pub fn get(&self, key: &str) -> Option<&Value> {
        self.map()?
            .iter()
            .find(|(k, _)| k.text() == Some(key))
            .map(|(_, v)| v)
    }

    // Returns: Whether Python takes it for true. Errors: Python's own, of an object of its own.
    pub fn truthy(&self) -> PyResult<bool> {
        Ok(match self {
            Value::Null => false,
            Value::Bool(b) => *b,
            Value::Int(n) => *n != 0,
            Value::Float(n) => *n != 0.0,
            Value::Text(t) => !t.is_empty(),
            Value::List(l) | Value::Tuple(l) => !l.is_empty(),
            Value::Map(m) => !m.is_empty(),
            Value::Other(any) => return Python::attach(|py| any.bind(py).is_truthy()),
        })
    }

    // Returns: The mapping ``self`` with ``key`` as ``value`` (in its place, or at the end).
    pub fn with(&self, key: &str, value: Value) -> Value {
        let mut rows = self.map().unwrap_or_default().to_vec();
        match rows.iter_mut().find(|(k, _)| k.text() == Some(key)) {
            Some(row) => row.1 = value,
            None => rows.push((Value::Text(key.into()), value)),
        }
        Value::Map(rows.into())
    }

    // Returns: The mapping ``self`` without ``key``.
    pub fn without(&self, key: &str) -> Value {
        let rows = self.map().unwrap_or_default().iter();
        Value::Map(
            rows.filter(|(k, _)| k.text() != Some(key))
                .cloned()
                .collect(),
        )
    }

    // Returns: It as Python's own data; a list or mapping that stands in several places is one object there too.
    pub fn object<'py>(&self, py: Python<'py>) -> PyResult<Bound<'py, PyAny>> {
        self.shared(py, &mut HashMap::new())
    }

    // Returns: ``object``, of what ``made`` has already for its address. (Not deeper than DEEPEST: what reads one
    //   sees to that.)
    fn shared<'py>(
        &self,
        py: Python<'py>,
        made: &mut HashMap<usize, Bound<'py, PyAny>>,
    ) -> PyResult<Bound<'py, PyAny>> {
        let at = match self {
            Value::List(l) | Value::Tuple(l) if Arc::strong_count(l) > 1 => l.as_ptr() as usize,
            Value::Map(m) if Arc::strong_count(m) > 1 => m.as_ptr() as usize,
            _ => 0,
        };
        // (An empty one has no address of its own.)
        let empty =
            self.items().is_some_and(<[_]>::is_empty) || self.map().is_some_and(<[_]>::is_empty);
        let at = Some(at).filter(|at| *at != 0 && !empty);
        if let Some(had) = at.and_then(|at| made.get(&at)) {
            return Ok(had.clone());
        }
        let out = match self {
            Value::Null => py.None().into_bound(py),
            Value::Bool(b) => b.into_bound_py_any(py)?,
            Value::Int(n) => n.into_bound_py_any(py)?,
            Value::Float(n) => n.into_bound_py_any(py)?,
            Value::Text(t) => PyString::new(py, t).into_any(),
            Value::List(l) => {
                let out = PyList::empty(py);
                for x in l.iter() {
                    out.append(x.shared(py, made)?)?;
                }
                out.into_any()
            }
            Value::Tuple(l) => {
                let all = l.iter().map(|x| x.shared(py, made));
                PyTuple::new(py, all.collect::<PyResult<Vec<_>>>()?)?.into_any()
            }
            Value::Map(m) => {
                let out = PyDict::new(py);
                for (k, v) in m.iter() {
                    out.set_item(k.shared(py, made)?, v.shared(py, made)?)?;
                }
                out.into_any()
            }
            Value::Other(any) => any.bind(py).clone(),
        };
        if let Some(at) = at {
            made.insert(at, out.clone());
        }
        Ok(out)
    }
}

impl Reader {
    fn value(&mut self, any: &Bound<'_, PyAny>) -> PyResult<Value> {
        let other = || Value::Other(Arc::new(any.clone().unbind()));
        if any.is_none() {
            return Ok(Value::Null);
        }
        if let Ok(text) = any.cast_exact::<PyString>() {
            // (One with half of an emoji in it stays Python's.)
            return Ok(match text.to_str() {
                Ok(t) => Value::Text(self.texts.one(t)),
                Err(_) => other(),
            });
        }
        if let Ok(b) = any.cast_exact::<PyBool>() {
            return Ok(Value::Bool(b.is_true()));
        }
        if any.is_exact_instance_of::<PyInt>() {
            return Ok(any.extract().map_or_else(|_| other(), Value::Int));
        }
        if let Ok(n) = any.cast_exact::<PyFloat>() {
            return Ok(Value::Float(n.value()));
        }
        let (dict, list, tuple) = (
            any.cast::<PyDict>(),
            any.cast::<PyList>(),
            any.cast_exact::<PyTuple>(),
        );
        if dict.is_err() && list.is_err() && tuple.is_err() {
            return Ok(other());
        }
        let at = any.as_ptr() as usize;
        if let Some(had) = self.read.get(&at) {
            return Ok(had.clone());
        }
        if self.inside.len() >= DEEPEST || !self.inside.insert(at) {
            return Ok(other());
        }
        let made = if let Ok(d) = dict {
            let mut rows = Vec::with_capacity(d.len());
            for (k, v) in d.iter() {
                rows.push((self.value(&k)?, self.value(&v)?));
            }
            Value::Map(rows.into())
        } else {
            let mut all = Vec::new();
            for x in any.try_iter()? {
                all.push(self.value(&x?)?);
            }
            if tuple.is_ok() {
                Value::Tuple(all.into())
            } else {
                Value::List(all.into())
            }
        };
        self.inside.remove(&at);
        self.read.insert(at, made.clone());
        Ok(made)
    }
}
