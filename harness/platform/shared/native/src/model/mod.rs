// harness/platform/shared/native/src/model/mod.rs
// Purpose: Checked records held in Rust: what a model's fields are and may be (models!), a document read into
//   one with every problem found in it, and the Python class that stands for it. A record is held once, small;
//   Python's objects are made only of what is looked at, each time it is. What a document is refused for is
//   said as pydantic says it (its own ValidationError, made of the problems found here), since people who
//   write entries read it, and a value of another type than the field's is asked of pydantic's own rules.
// Used by: entries/manifest.rs, entries/entry_graph.rs, entries/injection.rs, entries/signal_rules.rs, model/typed.rs
//   (the records declared in Python).

pub mod kinds;
pub mod typed;
pub mod value;
pub mod yaml;

use std::any::Any;
use std::sync::Arc;

use pyo3::exceptions::{PyAttributeError, PyTypeError, PyValueError};
use pyo3::prelude::*;
use pyo3::sync::PyOnceLock;
use pyo3::types::{PyDict, PyList, PyString, PyTuple, PyType};

pub use kinds::{Keyed, Kind, Limits, List, Map, OneOf, Range, Start};
pub use value::{Str, Texts, Value};

// Why a check refuses a value: a rule of the model's, in words, or an exception of Python's that goes on as it is.
pub enum Bad {
    Value(String),
    Raised(PyErr),
}

impl From<PyErr> for Bad {
    fn from(e: PyErr) -> Self {
        Bad::Raised(e)
    }
}

pub type Sound = Result<(), Bad>;

// ``bad!("...")``: refuses with those words.
#[macro_export]
macro_rules! bad {
    ($($words:tt)*) => {
        return Err($crate::model::Bad::Value(format!($($words)*)))
    };
}

// One step to where a problem is: a field's or a mapping's name, or a place in a list.
#[derive(Clone)]
pub enum Loc {
    Key(Str),
    At(i64),
}

// Returns: A field's name as Python has it (Rust writes "ref" as "r#ref").
pub const fn plain_name(name: &'static str) -> &'static str {
    match name.as_bytes() {
        [b'r', b'#', ..] => name.split_at(2).1,
        _ => name,
    }
}

// What a problem's words are made with.
pub enum More {
    None,
    Error(String),
    // Its words themselves, of a problem pydantic_core has no name for.
    Words(String),
    Numbers(Vec<(&'static str, i64)>),
    Python(Py<PyAny>),
}

pub struct Problem {
    kind: String,
    at: Vec<Loc>,
    input: Value,
    more: More,
}

// A document being read: where the reader is, and the problems so far.
#[derive(Default)]
pub struct Cx {
    at: Vec<Loc>,
    pub problems: Vec<Problem>,
    // Whether a model that is already made is taken as it is, its check not made again (model_copy).
    kept: bool,
}

// How a field is read: its name in Python and in a document, whether a document may use the first too, what it
// starts as when it is left out, its limits and its own check.
pub struct Rule<T: 'static> {
    pub name: &'static str,
    pub alias: &'static str,
    pub by_name: bool,
    pub start: Option<fn() -> T>,
    pub limits: Limits,
    pub check: Option<fn(&T) -> Sound>,
}

impl Cx {
    pub fn keeping() -> Self {
        Cx {
            kept: true,
            ..Cx::default()
        }
    }

    pub fn wrong(&mut self, kind: &str, input: &Value, more: More) {
        self.problems.push(Problem {
            kind: kind.into(),
            at: self.at.clone(),
            input: input.clone(),
            more,
        });
    }

    // Returns: What ``read`` makes of what is at ``loc`` of where the reader is.
    pub fn at<T>(&mut self, loc: Loc, read: impl FnOnce(&mut Cx) -> T) -> T {
        self.at.push(loc);
        let made = read(self);
        self.at.pop();
        made
    }

    // Returns: What ``read`` makes of what is ``steps`` below where the reader is.
    pub fn under<T>(&mut self, steps: Vec<Loc>, read: impl FnOnce(&mut Cx) -> T) -> T {
        let here = self.at.len();
        self.at.extend(steps);
        let made = read(self);
        self.at.truncate(here);
        made
    }

    // Returns: Whether ``checked`` passed; a refusal is noted for ``input``. Errors: an exception of Python's.
    pub fn sound(&mut self, input: &Value, checked: Sound) -> PyResult<bool> {
        match checked {
            Ok(()) => Ok(true),
            Err(Bad::Value(why)) => {
                self.wrong("value_error", input, More::Error(why));
                Ok(false)
            }
            Err(Bad::Raised(e)) => Err(e),
        }
    }

    // Returns: The field ``rule`` is of, from mapping ``whole`` (its rows ``map``; the one it was in goes into
    //   ``used``), or None when it was refused or is missing (noted).
    pub fn field<T: Kind>(
        &mut self,
        map: &[(Value, Value)],
        used: &mut Vec<usize>,
        whole: &Value,
        rule: &Rule<T>,
    ) -> PyResult<Option<T>> {
        let called = |key: &str| map.iter().position(|(k, _)| k.text() == Some(key));
        let other = || rule.by_name.then(|| called(rule.name)).flatten();
        let Some(i) = called(rule.alias).or_else(other) else {
            if rule.start.is_none() {
                self.at(Loc::Key(rule.alias.into()), |cx| {
                    cx.wrong("missing", whole, More::None);
                });
            }
            return Ok(rule.start.map(|s| s()));
        };
        used.push(i);
        let given = &map[i].1;
        let loc = map[i].0.text().unwrap_or(rule.alias);
        self.at(Loc::Key(loc.into()), |cx| {
            let Some(made) = T::read(cx, given, rule.limits)? else {
                return Ok(None);
            };
            let sound = match rule.check {
                Some(check) => cx.sound(given, check(&made))?,
                None => true,
            };
            Ok(sound.then_some(made))
        })
    }

    // Notes every key of ``map`` that is no field.
    pub fn extras(&mut self, map: &[(Value, Value)], used: &[usize]) -> PyResult<()> {
        for (i, (key, given)) in map.iter().enumerate() {
            if used.contains(&i) {
                continue;
            }
            let text = key.text().is_some();
            self.at(kinds::loc(key)?, |cx| {
                if text {
                    cx.wrong("extra_forbidden", given, More::None);
                } else {
                    cx.wrong("invalid_key", key, More::None);
                }
            });
        }
        Ok(())
    }

    // Returns: Pydantic's ValidationError of the problems found while ``title`` was read.
    fn refusal(self, py: Python<'_>, title: &str) -> PyErr {
        self.error(py, title).unwrap_or_else(|e| e)
    }

    fn error(self, py: Python<'_>, title: &str) -> PyResult<PyErr> {
        let rows = PyList::empty(py);
        for p in self.problems {
            let row = PyDict::new(py);
            row.set_item("type", &p.kind)?;
            let mut at = Vec::with_capacity(p.at.len());
            for l in &p.at {
                at.push(match l {
                    Loc::Key(k) => PyString::new(py, k).into_any(),
                    Loc::At(n) => n.into_pyobject(py)?.into_any(),
                });
            }
            row.set_item("loc", PyTuple::new(py, at)?)?;
            row.set_item("input", p.input.object(py)?)?;
            let ctx = PyDict::new(py);
            match p.more {
                More::None => {}
                More::Words(why) => {
                    let own = py.import("pydantic_core")?.getattr("PydanticCustomError")?;
                    row.set_item("type", own.call1((&p.kind, why))?)?;
                }
                More::Error(why) => {
                    ctx.set_item("error", PyValueError::new_err(why).into_value(py))?
                }
                More::Numbers(all) => {
                    for (k, n) in all {
                        ctx.set_item(k, n)?;
                    }
                }
                More::Python(held) => ctx.update(held.bind(py).cast()?)?,
            }
            if !ctx.is_empty() {
                row.set_item("ctx", ctx)?;
            }
            rows.append(row)?;
        }
        let error = py.import("pydantic_core")?.getattr("ValidationError")?;
        Ok(PyErr::from_value(
            error.call_method1("from_exception_data", (title, rows))?,
        ))
    }
}

type Refused = (String, Py<PyAny>);

// Returns: ``any`` as pydantic's own rule ``rule`` ("int", "strict int", "tuple"; ``of`` the words a "literal"
//   may be) takes it, or the kind of problem it has with it and what its words are made with. Errors: Python's own.
pub fn ask<'py>(
    any: &Bound<'py, PyAny>,
    rule: &'static str,
    of: &[&str],
) -> PyResult<Result<Bound<'py, PyAny>, Refused>> {
    static RULES: PyOnceLock<Py<PyDict>> = PyOnceLock::new();
    let py = any.py();
    let core = py.import("pydantic_core")?;
    let rules = RULES.get_or_init(py, || PyDict::new(py).unbind()).bind(py);
    let key = (rule, PyTuple::new(py, of)?).into_pyobject(py)?;
    let asked = match rules.get_item(&key)? {
        Some(had) => had,
        None => {
            let schema = PyDict::new(py);
            let numbers = rule == "one or two";
            let what = if numbers { "literal" } else { rule };
            schema.set_item("type", what.trim_start_matches("strict "))?;
            if numbers {
                schema.set_item("expected", PyList::new(py, [1, 2])?)?;
            } else if rule == "literal" {
                schema.set_item("expected", PyList::new(py, of)?)?;
            } else if rule == "tuple" {
                let each = PyDict::new(py);
                each.set_item("type", "any")?;
                schema.set_item("items_schema", PyList::new(py, [each])?)?;
                schema.set_item("variadic_item_index", 0)?;
            } else if rule.starts_with("strict ") {
                schema.set_item("strict", true)?;
            }
            let made = core.getattr("SchemaValidator")?.call1((schema,))?;
            rules.set_item(&key, &made)?;
            made
        }
    };
    match asked.call_method1("validate_python", (any,)) {
        Ok(made) => Ok(Ok(made)),
        Err(e) if e.is_instance(py, &core.getattr("ValidationError")?) => {
            let first = e.value(py).call_method0("errors")?.get_item(0)?;
            let more = first.call_method1("get", ("ctx", PyDict::new(py)))?;
            Ok(Err((first.get_item("type")?.extract()?, more.unbind())))
        }
        Err(e) => Err(e),
    }
}

// How a record is written out as plain data.
#[derive(Clone, Copy, Default)]
pub struct How {
    alias: bool,
    no_defaults: bool,
    no_none: bool,
    // As JSON has it: lists for tuples.
    pub json: bool,
}

type Given = PyResult<Py<PyAny>>;

// One field of model ``M``, as Python sees it.
pub struct Row<M: 'static> {
    pub name: &'static str,
    // Its name in a document.
    pub alias: &'static str,
    pub give: fn(&M, Python<'_>) -> Given,
    pub dump: fn(&M, Python<'_>, How) -> Given,
    pub put: fn(&mut M, &Value) -> PyResult<bool>,
    pub typing: fn(Python<'_>) -> Given,
    // What it starts as when it is left out, and whether it is that; None for one that must be given.
    pub start: Option<fn(Python<'_>) -> Given>,
    pub started: Option<fn(&M) -> bool>,
    // Whether that is made anew each time (a mapping).
    pub made: bool,
    pub limits: Limits,
}

// What models! makes of a model's fields.
pub trait Fields: Any + Send + Sync + Clone + PartialEq {
    const NAME: &'static str;
    fn rows() -> &'static [Row<Self>];
    // Returns: It from mapping ``whole`` (its rows ``map``), or None when it was refused (noted).
    fn build(cx: &mut Cx, map: &[(Value, Value)], whole: &Value) -> PyResult<Option<Self>>;
    // Returns: The same in memory of its own (see Kind::anew).
    fn anew(&self, texts: &mut Texts) -> Self;
    fn object<'py>(py: Python<'py>, it: Arc<Self>) -> PyResult<Bound<'py, PyAny>>;
    fn class(py: Python<'_>) -> Bound<'_, PyType>;
}

// What its own file adds: its checks.
pub trait Model: Fields {
    // Returns: What is read in the place of ``given``, or None to read it as it is.
    fn before(_given: &Value) -> Result<Option<Value>, Bad> {
        Ok(None)
    }

    // Returns: Ok when its fields, each sound, go together.
    fn check(&self) -> Sound {
        Ok(())
    }
}

// Returns: Model ``M`` with nothing given, for one whose every field has a start.
pub fn plain<M: Model>() -> Arc<M> {
    match M::build(&mut Cx::default(), &[], &Value::Null) {
        Ok(Some(made)) => Arc::new(made),
        _ => unreachable!("{} has a field that must be given", M::NAME),
    }
}

// Returns: Model ``M`` read from ``given``, None when it was refused (its problems are noted). ``title`` is
//   what the problem of one that is no mapping calls it.
pub fn read<M: Model>(cx: &mut Cx, given: &Value, title: &str) -> PyResult<Option<Arc<M>>> {
    if let Value::Other(any) = given
        && let Some(had) = Python::attach(|py| of::<M>(any.bind(py)))
    {
        return Ok((cx.kept || cx.sound(given, had.check())?).then_some(had));
    }
    let instead = match M::before(given) {
        Ok(instead) => instead,
        Err(bad) => return cx.sound(given, Err(bad)).map(|_| None),
    };
    let whole = instead.as_ref().unwrap_or(given);
    let Some(map) = whole.map() else {
        let more = Python::attach(|py| -> Given {
            let d = PyDict::new(py);
            d.set_item("class_name", title)?;
            Ok(d.into_any().unbind())
        })?;
        cx.wrong("model_type", whole, More::Python(more));
        return Ok(None);
    };
    let Some(made) = M::build(cx, map, whole)? else {
        return Ok(None);
    };
    Ok(cx.sound(given, made.check())?.then(|| Arc::new(made)))
}

// Returns: Model ``M`` as ``given`` has it. Errors: pydantic's ValidationError, for ``title``.
pub fn validated<M: Model>(given: &Value, title: &str) -> PyResult<Arc<M>> {
    let mut cx = Cx::default();
    match read::<M>(&mut cx, given, title)? {
        Some(made) if cx.problems.is_empty() => Ok(made),
        _ => Err(Python::attach(|py| cx.refusal(py, title))),
    }
}

// Returns: What Python object ``any`` holds, when it is a model ``M``.
pub fn of<M: Model>(any: &Bound<'_, PyAny>) -> Option<Arc<M>> {
    let it = any.cast::<Held>().ok()?.get().it.clone();
    it.as_any().downcast().ok()
}

// Returns: What ``slf``, the Python object of a model ``M``, holds.
pub fn data<M: Model>(slf: &Bound<'_, impl pyo3::PyClass>) -> PyResult<Arc<M>> {
    of(slf.as_any()).ok_or_else(|| PyTypeError::new_err(format!("no {}", M::NAME)))
}

// A record, whatever its model.
pub trait Record: Send + Sync {
    fn as_any(self: Arc<Self>) -> Arc<dyn Any + Send + Sync>;
    fn fields(&self) -> usize;
    fn field(&self, i: usize) -> &'static str;
    fn give(&self, i: usize, py: Python<'_>) -> Given;
    fn dump<'py>(
        &self,
        py: Python<'py>,
        how: How,
        only: &dyn Fn(&str) -> bool,
    ) -> PyResult<Bound<'py, PyDict>>;
    fn same(&self, other: &Arc<dyn Record>) -> bool;
    fn changed(&self, update: &Bound<'_, PyDict>) -> PyResult<Arc<dyn Record>>;
    fn object<'py>(self: Arc<Self>, py: Python<'py>) -> PyResult<Bound<'py, PyAny>>;
}

impl<M: Model> Record for M {
    fn as_any(self: Arc<Self>) -> Arc<dyn Any + Send + Sync> {
        self
    }

    fn fields(&self) -> usize {
        M::rows().len()
    }

    fn field(&self, i: usize) -> &'static str {
        M::rows()[i].name
    }

    fn give(&self, i: usize, py: Python<'_>) -> Given {
        (M::rows()[i].give)(self, py)
    }

    fn dump<'py>(
        &self,
        py: Python<'py>,
        how: How,
        only: &dyn Fn(&str) -> bool,
    ) -> PyResult<Bound<'py, PyDict>> {
        let out = PyDict::new(py);
        for row in M::rows() {
            let started = || row.started.is_some_and(|is| is(self));
            if !only(row.name) || (how.no_defaults && started()) {
                continue;
            }
            let value = (row.dump)(self, py, how)?;
            if !(how.no_none && value.is_none(py)) {
                out.set_item(if how.alias { row.alias } else { row.name }, value)?;
            }
        }
        Ok(out)
    }

    fn same(&self, other: &Arc<dyn Record>) -> bool {
        let other = other.clone().as_any().downcast::<M>();
        other.is_ok_and(|o| std::ptr::eq(self, &raw const *o) || *self == *o)
    }

    fn changed(&self, update: &Bound<'_, PyDict>) -> PyResult<Arc<dyn Record>> {
        let mut made = self.clone();
        for (key, value) in update.iter() {
            let key: String = key.extract()?;
            let Some(row) = M::rows().iter().find(|r| r.name == key) else {
                return Err(PyAttributeError::new_err(format!(
                    "{} has no field {key:?}",
                    M::NAME
                )));
            };
            if !(row.put)(&mut made, &Value::of(&value)?)? {
                return Err(PyTypeError::new_err(format!(
                    "{}.{key} cannot be {}",
                    M::NAME,
                    value.repr()?
                )));
            }
        }
        Ok(Arc::new(made))
    }

    fn object<'py>(self: Arc<Self>, py: Python<'py>) -> PyResult<Bound<'py, PyAny>> {
        M::object(py, self)
    }
}

// What every model's Python class is: a record, whose fields are read from it one at a time.
#[pyclass(subclass, frozen, name = "Model", module = "harness.entries.manifest")]
pub struct Held {
    pub it: Arc<dyn Record>,
}

// A record on its way to the Python class it is made as.
#[pyclass(frozen)]
struct Carried(Arc<dyn Record>);

// Returns: The record for a new object of class ``cls``: ``data`` checked as model ``M``. Errors: pydantic's
//   ValidationError.
pub fn made<M: Model>(
    cls: &Bound<'_, PyType>,
    args: &Bound<'_, PyTuple>,
    data: Option<&Bound<'_, PyDict>>,
) -> PyResult<Arc<dyn Record>> {
    if let Ok(first) = args.get_item(0) {
        if let Ok(carried) = first.cast::<Carried>() {
            return Ok(carried.get().0.clone());
        }
        return Err(PyTypeError::new_err(format!(
            "{} takes its fields by name",
            M::NAME
        )));
    }
    let given = match data {
        Some(data) => Value::of(data)?,
        None => Value::Map([].into()),
    };
    let title: String = cls.name()?.extract()?;
    Ok(validated::<M>(&given, &title)?)
}

// Returns: Record ``it`` as an object of class ``cls`` (its model's own, or one made from it in Python).
pub fn as_class<'py>(cls: &Bound<'py, PyType>, it: Arc<dyn Record>) -> PyResult<Bound<'py, PyAny>> {
    let own = it.clone().object(cls.py())?;
    if own.get_type().is(cls) {
        return Ok(own);
    }
    cls.call1((Carried(it),))
}

type Names = std::collections::HashSet<String>;

#[pymethods]
impl Held {
    #[pyo3(signature = (*, update=None, deep=false))]
    fn model_copy<'py>(
        slf: &Bound<'py, Self>,
        update: Option<&Bound<'py, PyDict>>,
        deep: bool,
    ) -> PyResult<Bound<'py, PyAny>> {
        // (Nothing in it changes, so a deep copy is a copy.)
        let _ = deep;
        let it = &slf.get().it;
        let it = match update {
            Some(update) => it.changed(update)?,
            None => it.clone(),
        };
        as_class(&slf.get_type(), it)
    }

    #[pyo3(signature = (*, mode="python", include=None, exclude=None, by_alias=None, exclude_defaults=false, exclude_none=false))]
    #[allow(clippy::too_many_arguments)]
    fn model_dump<'py>(
        &self,
        py: Python<'py>,
        mode: &str,
        include: Option<Names>,
        exclude: Option<Names>,
        by_alias: Option<bool>,
        exclude_defaults: bool,
        exclude_none: bool,
    ) -> PyResult<Bound<'py, PyDict>> {
        let how = How {
            alias: by_alias.unwrap_or(false),
            no_defaults: exclude_defaults,
            no_none: exclude_none,
            json: mode == "json",
        };
        self.it.dump(py, how, &|name| {
            include.as_ref().is_none_or(|i| i.contains(name))
                && !exclude.as_ref().is_some_and(|e| e.contains(name))
        })
    }

    fn __eq__(slf: &Bound<'_, Self>, other: &Bound<'_, PyAny>) -> Given {
        let py = slf.py();
        let Ok(theirs) = other.cast::<Held>() else {
            return Ok(py.NotImplemented());
        };
        let same = slf.get_type().is(other.get_type()) && slf.get().it.same(&theirs.get().it);
        pyo3::IntoPyObjectExt::into_py_any(same, py)
    }

    // As pydantic's frozen models: by the values of its fields, so one with a mapping in it has none.
    fn __hash__(&self, py: Python<'_>) -> PyResult<isize> {
        let all = (0..self.it.fields()).map(|i| self.it.give(i, py));
        PyTuple::new(py, all.collect::<PyResult<Vec<_>>>()?)?.hash()
    }

    // (dict(it): its fields by name.)
    fn __iter__<'py>(&self, py: Python<'py>) -> PyResult<Bound<'py, PyAny>> {
        let all = (0..self.it.fields()).map(|i| Ok((self.it.field(i), self.it.give(i, py)?)));
        let all = PyList::new(py, all.collect::<PyResult<Vec<_>>>()?)?;
        Ok(all.try_iter()?.into_any())
    }

    fn __str__(&self, py: Python<'_>) -> PyResult<String> {
        Ok(self.said(py)?.join(" "))
    }

    fn __repr__(slf: &Bound<'_, Self>) -> PyResult<String> {
        let all = slf.get().said(slf.py())?.join(", ");
        Ok(format!("{}({all})", slf.get_type().name()?))
    }

    fn __copy__(slf: Py<Self>) -> Py<Self> {
        slf
    }

    fn __deepcopy__(slf: Py<Self>, _memo: &Bound<'_, PyAny>) -> Py<Self> {
        slf
    }
}

impl Held {
    // Returns: Each field as "name=value".
    fn said(&self, py: Python<'_>) -> PyResult<Vec<String>> {
        (0..self.it.fields())
            .map(|i| {
                let value = self.it.give(i, py)?;
                Ok(format!("{}={}", self.it.field(i), value.bind(py).repr()?))
            })
            .collect()
    }
}

// One field of a model on its Python class: reads it from the record it is asked of.
#[pyclass(frozen)]
struct Slot(usize);

#[pymethods]
impl Slot {
    fn __get__(
        slf: &Bound<'_, Self>,
        obj: Option<&Bound<'_, PyAny>>,
        _owner: Option<&Bound<'_, PyAny>>,
    ) -> Given {
        match obj {
            None => Ok(slf.clone().into_any().unbind()),
            Some(obj) => obj.cast::<Held>()?.get().it.give(slf.get().0, slf.py()),
        }
    }

    // Errors: always, as pydantic refuses to change a frozen model.
    fn __set__(&self, obj: &Bound<'_, PyAny>, value: &Bound<'_, PyAny>) -> PyResult<()> {
        let mut cx = Cx::default();
        let name = obj.cast::<Held>()?.get().it.field(self.0);
        let given = Value::Other(Arc::new(value.clone().unbind()));
        cx.at(Loc::Key(name.into()), |cx| {
            cx.wrong("frozen_instance", &given, More::None);
        });
        let title: String = obj.get_type().name()?.extract()?;
        Err(cx.refusal(obj.py(), &title))
    }
}

// ``model_fields`` of a model's Python class: pydantic's own FieldInfo of each field, made when it is asked for.
#[pyclass(frozen)]
struct Described(fn(Python<'_>) -> PyResult<Bound<'_, PyDict>>);

#[pymethods]
impl Described {
    fn __get__<'py>(
        &self,
        py: Python<'py>,
        _obj: Option<&Bound<'py, PyAny>>,
        _owner: Option<&Bound<'py, PyAny>>,
    ) -> PyResult<Bound<'py, PyDict>> {
        (self.0)(py)
    }
}

fn described<M: Model>(py: Python<'_>) -> PyResult<Bound<'_, PyDict>> {
    let field = py.import("pydantic")?.getattr("Field")?;
    let out = PyDict::new(py);
    for row in M::rows() {
        let how = PyDict::new(py);
        for (name, n) in row.limits {
            if *name == "strict" {
                how.set_item(name, true)?;
            } else {
                how.set_item(name, n)?;
            }
        }
        if row.alias != row.name {
            how.set_item("alias", row.alias)?;
        }
        if row.made {
            how.set_item("default_factory", py.get_type::<PyDict>())?;
        } else if let Some(start) = row.start {
            how.set_item("default", start(py)?)?;
        }
        let made = field.call((), Some(&how))?;
        made.setattr("annotation", (row.typing)(py)?)?;
        out.set_item(row.name, made)?;
    }
    Ok(out)
}

// Gives model ``M``'s Python class its fields.
pub fn dress<M: Model>(py: Python<'_>) -> PyResult<()> {
    let class = M::class(py);
    for (i, row) in M::rows().iter().enumerate() {
        class.setattr(row.name, Slot(i))?;
    }
    class.setattr("model_fields", Described(described::<M>))
}

// Declares the models of one file, each a Rust struct and the Python class that stands for it:
//   Name { field as "its name in a document": Type = what it starts as, ge 0, max_length 3 => its_check; ... }
//   + { #[pymethods] of the class }
// A field without "=" must be given. ``= {}`` starts as a new mapping, ``= ()`` as an empty one of its type,
// ``= [Name]`` as model Name with nothing given.
#[macro_export]
macro_rules! models {
    (in $module:literal, by_name $by_name:literal;
     $( $name:ident {
        $( $f:ident $(as $alias:literal)? : $t:ty $(= $d:tt)? $(, $limit:ident $n:literal)* $(=> $check:path)? ; )*
     } $(+ { $($methods:tt)* })? )*) => {
        $(
            #[derive(Clone, PartialEq)]
            pub struct $name { $( pub $f: $t, )* }

            impl $crate::model::Fields for $name {
                const NAME: &'static str = stringify!($name);

                fn rows() -> &'static [$crate::model::Row<Self>] {
                    static ROWS: &[$crate::model::Row<$name>] = &[ $( $crate::model::Row {
                        name: $crate::model::plain_name(stringify!($f)),
                        alias: $crate::models!(@first $($alias)? [$crate::model::plain_name(stringify!($f))]),
                        give: |it, py| <$t as $crate::model::Kind>::give(&it.$f, py),
                        dump: |it, py, how| <$t as $crate::model::Kind>::dump(&it.$f, py, how),
                        put: |it, value| {
                            let mut cx = $crate::model::Cx::keeping();
                            Ok(match <$t as $crate::model::Kind>::read(&mut cx, value, &[])? {
                                Some(made) if cx.problems.is_empty() => { it.$f = made; true }
                                _ => false,
                            })
                        },
                        typing: <$t as $crate::model::Kind>::typing,
                        start: $crate::models!(@if $($d)? => |py| {
                            let start: $t = $crate::models!(@start $($d)?);
                            $crate::model::Kind::give(&start, py)
                        }),
                        started: $crate::models!(@if $($d)? => |it| {
                            let start: $t = $crate::models!(@start $($d)?);
                            it.$f == start
                        }),
                        made: $crate::models!(@made $($d)?),
                        limits: &[$((stringify!($limit), $n)),*],
                    }, )* ];
                    ROWS
                }

                fn build(
                    cx: &mut $crate::model::Cx,
                    map: &[($crate::model::Value, $crate::model::Value)],
                    whole: &$crate::model::Value,
                ) -> pyo3::PyResult<Option<Self>> {
                    let (before, mut used) = (cx.problems.len(), Vec::with_capacity(map.len()));
                    $( let $f = cx.field::<$t>(map, &mut used, whole, &$crate::model::Rule {
                        name: $crate::model::plain_name(stringify!($f)),
                        alias: $crate::models!(@first $($alias)? [$crate::model::plain_name(stringify!($f))]),
                        by_name: $by_name,
                        start: $crate::models!(@if $($d)? => || $crate::models!(@start $($d)?)),
                        limits: &[$((stringify!($limit), $n)),*],
                        check: $crate::models!(@check $($check)?),
                    })?; )*
                    cx.extras(map, &used)?;
                    if cx.problems.len() > before {
                        return Ok(None);
                    }
                    Ok(Some($name { $( $f: match $f { Some(made) => made, None => return Ok(None) }, )* }))
                }

                fn anew(&self, texts: &mut $crate::model::value::Texts) -> Self {
                    $name { $( $f: <$t as $crate::model::Kind>::anew(&self.$f, texts), )* }
                }

                fn object<'py>(
                    py: pyo3::Python<'py>,
                    it: std::sync::Arc<Self>,
                ) -> pyo3::PyResult<pyo3::Bound<'py, pyo3::PyAny>> {
                    let held = pyo3::PyClassInitializer::from($crate::model::Held { it });
                    Ok(pyo3::Bound::new(py, held.add_subclass(classes::$name))?.into_any())
                }

                fn class(py: pyo3::Python<'_>) -> pyo3::Bound<'_, pyo3::types::PyType> {
                    py.get_type::<classes::$name>()
                }
            }
        )*

        // The Python classes.
        pub mod classes {
            #[allow(unused_imports)]
            use pyo3::prelude::*;
            use pyo3::types::{PyDict, PyTuple, PyType};

            #[allow(unused_imports)]
            use $crate::model::{Held, Kind, Value, as_class, data, dress, made, validated};

            $(
                #[pyclass(extends = Held, subclass, frozen, module = $module)]
                pub struct $name;

                #[pymethods]
                impl $name {
                    #[new]
                    #[classmethod]
                    #[pyo3(signature = (*args, **data))]
                    fn new(
                        cls: &Bound<'_, PyType>,
                        args: &Bound<'_, PyTuple>,
                        data: Option<&Bound<'_, PyDict>>,
                    ) -> PyResult<PyClassInitializer<Self>> {
                        let it = made::<super::$name>(cls, args, data)?;
                        Ok(PyClassInitializer::from(Held { it }).add_subclass($name))
                    }

                    #[classmethod]
                    fn model_validate<'py>(
                        cls: &Bound<'py, PyType>,
                        obj: &Bound<'py, PyAny>,
                    ) -> PyResult<Bound<'py, PyAny>> {
                        let title: String = cls.name()?.extract()?;
                        as_class(cls, validated::<super::$name>(&Value::of(obj)?, &title)?)
                    }

                    $($($methods)*)?
                }
            )*

            pub fn add(module: &Bound<'_, PyModule>) -> PyResult<()> {
                $(
                    module.add_class::<$name>()?;
                    dress::<super::$name>(module.py())?;
                )*
                Ok(())
            }
        }
    };
    (@first $alias:literal [$name:expr]) => { $alias };
    (@first [$name:expr]) => { $name };
    (@if => $($made:tt)*) => { None };
    (@if $d:tt => $($made:tt)*) => { Some($($made)*) };
    (@check) => { None };
    (@check $check:path) => { Some($check) };
    (@made {}) => { true };
    (@made $($d:tt)?) => { false };
    (@start None) => { None };
    (@start true) => { true };
    (@start false) => { false };
    (@start {}) => { Default::default() };
    (@start ()) => { Default::default() };
    (@start [$name:ident]) => { $crate::model::plain::<$name>() };
    (@start $d:literal) => { $crate::model::kinds::Start::start($d) };
    (@start ($($d:literal),+)) => { $crate::model::List::start(&[$($d),+]) };
    (@start) => { unreachable!() };
}
