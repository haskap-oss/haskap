// harness/platform/shared/native/src/model/typed.rs
// Purpose: The records Haskap declares in Python (harness/runtime/typed.py: the settings, a change's checks, the
//   events of a run, a workflow, an agent): a document read into one with every problem found in it, and one
//   written out as plain data. What a field may be comes as pydantic's core schema has it. A value that is plainly
//   right is taken here; only one that is not is asked of pydantic_core, so it is refused in pydantic's own words,
//   or taken by its rules, and a Haskap in which nothing is odd never loads it.
// Used by: harness/runtime/typed.py.

use pyo3::IntoPyObjectExt;
use pyo3::exceptions::{PyAssertionError, PyTypeError, PyValueError};
use pyo3::intern;
use pyo3::prelude::*;
use pyo3::sync::PyOnceLock;
use pyo3::types::{
    PyBool, PyDateTime, PyDict, PyFloat, PyInt, PyList, PyMapping, PyString, PyTuple, PyType,
};
use regex::Regex;
use std::sync::Arc;

use super::{Cx, Loc, More, Value};
use crate::data::below;

type Any<'py> = Bound<'py, PyAny>;
// What was read: None when it was refused (its problems are noted). Errors: Python's own, no refusal.
type Got<'py> = PyResult<Option<Any<'py>>>;

// The least and the most of a number or a length.
#[derive(Default)]
struct Bounds {
    above: Option<f64>,
    least: Option<f64>,
    below: Option<f64>,
    most: Option<f64>,
}

impl Bounds {
    fn of(from: &Bound<'_, PyDict>, names: [&str; 4]) -> PyResult<Bounds> {
        let one = |name: &str| -> PyResult<Option<f64>> {
            from.get_item(name)?.map(|v| v.extract()).transpose()
        };
        Ok(Bounds {
            above: one(names[0])?,
            least: one(names[1])?,
            below: one(names[2])?,
            most: one(names[3])?,
        })
    }

    fn numbers(from: &Bound<'_, PyDict>) -> PyResult<Bounds> {
        Bounds::of(from, ["gt", "ge", "lt", "le"])
    }

    fn lengths(from: &Bound<'_, PyDict>) -> PyResult<Bounds> {
        Bounds::of(from, ["", "min_length", "", "max_length"])
    }

    fn none(&self) -> bool {
        self.above.is_none() && self.least.is_none() && self.below.is_none() && self.most.is_none()
    }

    // (What is no number is within none.)
    fn hold(&self, n: f64) -> bool {
        self.above.is_none_or(|v| n > v)
            && self.least.is_none_or(|v| n >= v)
            && self.below.is_none_or(|v| n < v)
            && self.most.is_none_or(|v| n <= v)
    }
}

enum Is {
    Any,
    Str(Bounds, Option<Regex>),
    Int(Bounds),
    Float(Bounds),
    Bool,
    Path,
    When,
    // Its members by their values.
    Enum(Py<PyType>, Py<PyDict>),
    Literal(Vec<Py<PyAny>>),
    Dict(Box<(Tree, Tree)>),
    List(Box<Tree>, Bounds),
    Tuple(Box<Tree>, Bounds),
    Fixed(Vec<Tree>),
    Null(Box<Tree>),
    // (The bounds are of a number that may be of two types.)
    Union(Vec<Tree>, Bounds),
    Model(Py<PyType>),
    // What says which it is, and each by what is said.
    Tagged(Py<PyAny>, Vec<(String, Tree)>),
}

// What a field may be: how it is read here, and pydantic's schema of it (None for what has a model in it, which
// pydantic_core knows nothing of).
struct Tree {
    is: Is,
    strict: bool,
    schema: Option<Py<PyDict>>,
    asked: PyOnceLock<Py<PyAny>>,
}

impl Tree {
    // Returns: Whether some of it may be anything: pydantic writes a number that is none as null there, and as the
    //   number it is where a number is asked for. (A record in it has fields of its own.)
    fn loose(&self) -> bool {
        match &self.is {
            Is::Any => true,
            Is::Dict(both) => both.0.loose() || both.1.loose(),
            Is::List(one, _) | Is::Tuple(one, _) | Is::Null(one) => one.loose(),
            Is::Fixed(all) | Is::Union(all, _) => all.iter().any(Tree::loose),
            _ => false,
        }
    }

    // Errors: TypeError for a schema that is not read here: a type nothing of Haskap's has yet.
    fn of(schema: &Any<'_>) -> PyResult<Tree> {
        let d = schema.cast::<PyDict>()?;
        let need = |name: &str| -> PyResult<Any<'_>> {
            d.get_item(name)?
                .ok_or_else(|| PyTypeError::new_err(format!("a schema without {name}")))
        };
        let within = |name: &str| -> PyResult<Box<Tree>> { Ok(Box::new(Tree::of(&need(name)?)?)) };
        let all = |name: &str| -> PyResult<Vec<Tree>> {
            need(name)?.try_iter()?.map(|x| Tree::of(&x?)).collect()
        };
        let kind: String = need("type")?.extract()?;
        let is = match kind.as_str() {
            "any" => Is::Any,
            "str" => {
                let pattern: Option<String> =
                    d.get_item("pattern")?.map(|p| p.extract()).transpose()?;
                let pattern = pattern.map(|p| Regex::new(&p)).transpose();
                let pattern = pattern.map_err(|e| PyValueError::new_err(e.to_string()))?;
                Is::Str(Bounds::lengths(d)?, pattern)
            }
            "int" => Is::Int(Bounds::numbers(d)?),
            "float" => Is::Float(Bounds::numbers(d)?),
            "bool" => Is::Bool,
            "path" => Is::Path,
            "datetime" => Is::When,
            "enum" => {
                let cls = need("cls")?.cast_into::<PyType>()?;
                let by = cls
                    .getattr("_value2member_map_")?
                    .cast_into::<PyDict>()?
                    .unbind();
                Is::Enum(cls.unbind(), by)
            }
            "literal" => Is::Literal(need("expected")?.extract()?),
            "dict" => Is::Dict(Box::new((
                *within("keys_schema")?,
                *within("values_schema")?,
            ))),
            "list" => Is::List(within("items_schema")?, Bounds::lengths(d)?),
            "tuple" => {
                let mut items = all("items_schema")?;
                if d.contains("variadic_item_index")? {
                    let one = items
                        .pop()
                        .ok_or_else(|| PyTypeError::new_err("a tuple of nothing"))?;
                    Is::Tuple(Box::new(one), Bounds::lengths(d)?)
                } else {
                    Is::Fixed(items)
                }
            }
            "nullable" => Is::Null(within("schema")?),
            "union" => Is::Union(all("choices")?, Bounds::default()),
            // (Limits on a number that may be of two types: how pydantic writes them.)
            "function-after" => {
                let bounds = Bounds::numbers(need("metadata")?.cast()?)?;
                match within("schema")?.is {
                    Is::Union(all, _) => Is::Union(all, bounds),
                    _ => return Err(PyTypeError::new_err("limits on what is no union")),
                }
            }
            "model" => Is::Model(need("cls")?.cast_into::<PyType>()?.unbind()),
            "tagged-union" => {
                let mut all = Vec::new();
                for (tag, x) in need("choices")?.cast::<PyDict>()?.iter() {
                    all.push((tag.extract()?, Tree::of(&x)?));
                }
                Is::Tagged(need("discriminator")?.unbind(), all)
            }
            other => return Err(PyTypeError::new_err(format!("no field is a {other} here"))),
        };
        let strict = d
            .get_item("strict")?
            .map(|s| s.is_truthy())
            .transpose()?
            .unwrap_or(false);
        let plain = match &is {
            Is::Path | Is::Model(_) | Is::Tagged(..) => false,
            Is::Dict(kv) => kv.0.schema.is_some() && kv.1.schema.is_some(),
            Is::List(x, _) | Is::Tuple(x, _) | Is::Null(x) => x.schema.is_some(),
            Is::Fixed(all) | Is::Union(all, _) => all.iter().all(|x| x.schema.is_some()),
            _ => true,
        };
        // (Read by their own type below, each at its place: a model in a mapping, or in a fixed tuple, is none
        // Haskap has.)
        if !plain && matches!(is, Is::Dict(_) | Is::Fixed(_)) {
            return Err(PyTypeError::new_err("a model in a mapping or a pair"));
        }
        Ok(Tree {
            is,
            strict,
            schema: plain.then(|| d.clone().unbind()),
            asked: PyOnceLock::new(),
        })
    }

    // Returns: ``v`` as this has it, when it is plainly right; None for anything else, right or wrong.
    fn plainly<'py>(&self, v: &Any<'py>) -> Got<'py> {
        let py = v.py();
        let same = |sound: bool| Ok(sound.then(|| v.clone()));
        match &self.is {
            Is::Any => same(true),
            Is::Str(bounds, pattern) => {
                let Ok(text) = v.cast::<PyString>() else {
                    return Ok(None);
                };
                let exact = v.is_exact_instance_of::<PyString>();
                if exact && bounds.none() && pattern.is_none() {
                    return same(true);
                }
                let Ok(t) = text.to_str() else {
                    return Ok(None);
                };
                let sound = (bounds.none() || bounds.hold(t.chars().count() as f64))
                    && pattern.as_ref().is_none_or(|p| p.is_match(t));
                if !sound || (self.strict && !exact) {
                    return Ok(None);
                }
                // (A word of an Enum of texts is its text.)
                Ok(Some(if exact {
                    v.clone()
                } else {
                    PyString::new(py, t).into_any()
                }))
            }
            Is::Int(bounds) => same(
                v.is_exact_instance_of::<PyInt>()
                    && (bounds.none() || v.extract::<i64>().is_ok_and(|n| bounds.hold(n as f64))),
            ),
            Is::Float(bounds) => {
                if let Ok(n) = v.cast_exact::<PyFloat>() {
                    return same(bounds.hold(n.value()));
                }
                if !v.is_exact_instance_of::<PyInt>() {
                    return Ok(None);
                }
                let n = v.extract::<i32>().ok().map(f64::from);
                let n = n.filter(|n| bounds.hold(*n));
                n.map(|n| n.into_bound_py_any(py)).transpose()
            }
            Is::Bool => same(v.is_exact_instance_of::<PyBool>()),
            Is::When => {
                if v.is_exact_instance_of::<PyDateTime>() {
                    return same(true);
                }
                match v.cast_exact::<PyString>() {
                    Ok(t) if t.to_str().is_ok_and(plain_time) => {
                        let class = py.get_type::<PyDateTime>();
                        Ok(class.call_method1(intern!(py, "fromisoformat"), (v,)).ok())
                    }
                    _ => Ok(None),
                }
            }
            Is::Enum(cls, by) => {
                if v.is_instance(cls.bind(py))? {
                    return same(true);
                }
                if !v.is_exact_instance_of::<PyString>() {
                    return Ok(None);
                }
                by.bind(py).get_item(v)
            }
            Is::Literal(all) => {
                let word =
                    v.is_exact_instance_of::<PyString>() || v.is_exact_instance_of::<PyInt>();
                if !word {
                    return Ok(None);
                }
                for one in all {
                    let one = one.bind(py);
                    if one.get_type().is(v.get_type()) && one.eq(v)? {
                        return Ok(Some(one.clone()));
                    }
                }
                Ok(None)
            }
            Is::Dict(kv) => {
                let Ok(d) = v.cast::<PyDict>() else {
                    return Ok(None);
                };
                if matches!((&kv.0.is, &kv.1.is), (Is::Any, Is::Any)) {
                    return Ok(Some(d.copy()?.into_any()));
                }
                let out = PyDict::new(py);
                for (k, x) in d.iter() {
                    let (Some(k), Some(x)) = (kv.0.plainly(&k)?, kv.1.plainly(&x)?) else {
                        return Ok(None);
                    };
                    out.set_item(k, x)?;
                }
                Ok(Some(out.into_any()))
            }
            Is::List(one, bounds) | Is::Tuple(one, bounds) => {
                let Some(items) = items(v) else {
                    return Ok(None);
                };
                if !bounds.hold(items.len() as f64) {
                    return Ok(None);
                }
                let mut out = Vec::with_capacity(items.len());
                for x in &items {
                    match one.plainly(x)? {
                        Some(x) => out.push(x),
                        None => return Ok(None),
                    }
                }
                self.listed(py, out).map(Some)
            }
            Is::Fixed(each) => {
                let Some(items) = items(v).filter(|i| i.len() == each.len()) else {
                    return Ok(None);
                };
                let mut out = Vec::with_capacity(items.len());
                for (one, x) in each.iter().zip(&items) {
                    match one.plainly(x)? {
                        Some(x) => out.push(x),
                        None => return Ok(None),
                    }
                }
                Ok(Some(PyTuple::new(py, out)?.into_any()))
            }
            Is::Null(one) => {
                if v.is_none() {
                    return same(true);
                }
                one.plainly(v)
            }
            Is::Union(all, bounds) => {
                // (As pydantic picks: the one it is already of, before one it can be made into.)
                let mut other = None;
                for one in all {
                    let Some(got) = one.plainly(v)? else {
                        continue;
                    };
                    if got.get_type().is(v.get_type()) {
                        other = Some(got);
                        break;
                    }
                    other = other.or(Some(got));
                }
                let sound = bounds.none()
                    || match &other {
                        Some(n) => n.extract::<f64>().is_ok_and(|n| bounds.hold(n)),
                        None => false,
                    };
                Ok(other.filter(|_| sound))
            }
            Is::Path | Is::Model(_) | Is::Tagged(..) => Ok(None),
        }
    }

    // Returns: ``v`` read, its problems noted at where ``cx`` is.
    fn read<'py>(&self, cx: &mut Cx, v: &Any<'py>) -> Got<'py> {
        let py = v.py();
        if let Some(schema) = &self.schema {
            return match self.plainly(v)? {
                Some(got) => Ok(Some(got)),
                None => {
                    let asked = self
                        .asked
                        .get_or_try_init(py, || validator(schema.bind(py)).map(Bound::unbind))?;
                    asked_of(cx, asked.bind(py), v)
                }
            };
        }
        match &self.is {
            Is::Path => {
                let class = path_class(py)?;
                if v.is_instance(class)? {
                    return Ok(Some(v.clone()));
                }
                if v.is_instance_of::<PyString>() {
                    return class.call1((v,)).map(Some);
                }
                let why = format!("Input is not a valid path for {}", class.repr()?);
                cx.wrong("path_type", &input(v), More::Words(why));
                Ok(None)
            }
            Is::Null(one) => {
                if v.is_none() {
                    return Ok(Some(v.clone()));
                }
                one.read(cx, v)
            }
            Is::List(one, bounds) | Is::Tuple(one, bounds) => self.items_of(cx, v, one, bounds),
            Is::Model(cls) => read(cx, cls.bind(py), v),
            Is::Union(all, _) => {
                let before = cx.problems.len();
                for one in all {
                    let got = match &one.is {
                        Is::Model(cls) => {
                            let cls = cls.bind(py);
                            let name: String = cls.name()?.extract()?;
                            cx.at(Loc::Key(name.as_str().into()), |cx| read(cx, cls, v))?
                        }
                        other => {
                            let name = match other {
                                Is::Float(_) => "float",
                                Is::Int(_) => "int",
                                Is::Bool => "bool",
                                _ => "str",
                            };
                            cx.at(Loc::Key(name.into()), |cx| one.read(cx, v))?
                        }
                    };
                    if let Some(mut got) = got {
                        // (As above: a whole number stays one where it may be.)
                        for one in all.iter().filter(|o| o.schema.is_some()) {
                            if let Some(own) = one.plainly(v)?
                                && own.get_type().is(v.get_type())
                            {
                                got = own;
                            }
                        }
                        cx.problems.truncate(before);
                        return Ok(Some(got));
                    }
                }
                Ok(None)
            }
            Is::Tagged(which, all) => {
                let which = which.bind(py);
                let said = utf8(which.call1((v,))?.cast::<PyString>()?)?;
                if let Some((tag, one)) = all.iter().find(|(tag, _)| *tag == said) {
                    return cx.at(Loc::Key(tag.as_str().into()), |cx| one.read(cx, v));
                }
                let tags: Vec<String> = all.iter().map(|(t, _)| format!("'{t}'")).collect();
                let more = PyDict::new(py);
                let name: String = which.getattr("__name__")?.extract()?;
                more.set_item("discriminator", format!("{name}()"))?;
                more.set_item("tag", said)?;
                more.set_item("expected_tags", tags.join(", "))?;
                cx.wrong("union_tag_invalid", &input(v), python(more));
                Ok(None)
            }
            _ => Err(PyTypeError::new_err("no such field")),
        }
    }

    // Returns: List or tuple ``v`` read, each of its items as ``one``.
    fn items_of<'py>(&self, cx: &mut Cx, v: &Any<'py>, one: &Tree, bounds: &Bounds) -> Got<'py> {
        let py = v.py();
        let (kind, field) = match self.is {
            Is::List(..) => ("list", "List"),
            _ => ("tuple", "Tuple"),
        };
        let items = match items(v) {
            Some(items) => items,
            None => {
                let (schema, any) = (PyDict::new(py), PyDict::new(py));
                any.set_item("type", "any")?;
                schema.set_item("type", kind)?;
                if kind == "list" {
                    schema.set_item("items_schema", any)?;
                } else {
                    schema.set_item("items_schema", PyList::new(py, [any])?)?;
                    schema.set_item("variadic_item_index", 0)?;
                }
                match asked_of(cx, &validator(&schema)?, v)? {
                    Some(made) => made.extract()?,
                    None => return Ok(None),
                }
            }
        };
        let (before, mut out) = (cx.problems.len(), Vec::with_capacity(items.len()));
        let sized = |cx: &mut Cx, kind: &str, name: &str, bound: f64, n: usize| -> PyResult<()> {
            let more = PyDict::new(py);
            more.set_item("field_type", field)?;
            more.set_item(name, bound as i64)?;
            more.set_item("actual_length", n)?;
            cx.wrong(kind, &input(v), python(more));
            Ok(())
        };
        // (A list is counted with those that were refused, a tuple without them: pydantic's own ways.)
        let list = kind == "list";
        for (i, item) in items.iter().enumerate() {
            let got = cx.at(Loc::At(i as i64), |cx| one.read(cx, item))?;
            let refused = got.is_none();
            out.extend(got);
            let n = if list { i + 1 } else { out.len() };
            if let Some(most) = bounds.most.filter(|m| n as f64 > *m && (list || !refused)) {
                cx.problems.truncate(before);
                sized(cx, "too_long", "max_length", most, items.len())?;
                return Ok(None);
            }
        }
        if let Some(least) = bounds.least.filter(|m| (out.len() as f64) < *m)
            && !(list && cx.problems.len() > before)
        {
            sized(cx, "too_short", "min_length", least, out.len())?;
        }
        if cx.problems.len() > before {
            return Ok(None);
        }
        self.listed(py, out).map(Some)
    }

    fn listed<'py>(&self, py: Python<'py>, all: Vec<Any<'py>>) -> PyResult<Any<'py>> {
        Ok(match self.is {
            Is::List(..) => PyList::new(py, all)?.into_any(),
            _ => PyTuple::new(py, all)?.into_any(),
        })
    }
}

// Returns: Whether ``t`` is a time as Haskap (and Python) writes it: 2026-01-02T03:04:05, with six digits of the
//   second's parts or none, and with Z, an offset or neither. (Every other way of writing one is pydantic's to read.)
fn plain_time(t: &str) -> bool {
    let shaped = |t: &str, form: &str| {
        t.len() == form.len()
            && t.bytes().zip(form.bytes()).all(|(c, f)| match f {
                b'0' => c.is_ascii_digit(),
                _ => c == f,
            })
    };
    let Some((day, rest)) = t.split_at_checked(19) else {
        return false;
    };
    let (parts, zone) = match rest.split_at_checked(7) {
        Some((parts, zone)) if parts.starts_with('.') => (parts, zone),
        _ => ("", rest),
    };
    shaped(day, "0000-00-00T00:00:00")
        && (parts.is_empty() || shaped(parts, ".000000"))
        && (zone.is_empty()
            || zone == "Z"
            || shaped(zone, "+00:00")
            || (shaped(zone, "-00:00") && zone != "-00:00"))
}

fn path_class(py: Python<'_>) -> PyResult<&Bound<'_, PyAny>> {
    static PATH: PyOnceLock<Py<PyAny>> = PyOnceLock::new();
    let made = PATH.get_or_try_init(py, || -> PyResult<_> {
        Ok(py.import("pathlib")?.getattr("Path")?.unbind())
    })?;
    Ok(made.bind(py))
}

// Returns: The items of a list or a tuple; None for anything else.
fn items<'py>(v: &Any<'py>) -> Option<Vec<Any<'py>>> {
    if let Ok(l) = v.cast_exact::<PyList>() {
        return Some(l.iter().collect());
    }
    v.cast_exact::<PyTuple>().ok().map(|t| t.iter().collect())
}

// Returns: ``v`` as the input a problem is with.
fn input(v: &Any<'_>) -> Value {
    Value::Other(Arc::new(v.clone().unbind()))
}

fn python(more: Bound<'_, PyDict>) -> More {
    More::Python(more.into_any().unbind())
}

// Returns: pydantic_core's validator of ``schema``.
fn validator<'py>(schema: &Bound<'py, PyDict>) -> PyResult<Any<'py>> {
    let core = schema.py().import("pydantic_core")?;
    core.getattr("SchemaValidator")?.call1((schema,))
}

// Returns: What pydantic_core's ``asked`` makes of ``v``; its problems with it are noted as ours.
fn asked_of<'py>(cx: &mut Cx, asked: &Any<'py>, v: &Any<'py>) -> Got<'py> {
    let py = v.py();
    let e = match asked.call_method1("validate_python", (v,)) {
        Ok(made) => return Ok(Some(made)),
        Err(e) => e,
    };
    let refused = py.import("pydantic_core")?.getattr("ValidationError")?;
    if !e.is_instance(py, &refused) {
        return Err(e);
    }
    for row in e.value(py).call_method0("errors")?.try_iter()? {
        let row = row?;
        let mut at = Vec::new();
        for step in row.get_item("loc")?.try_iter()? {
            let step = step?;
            at.push(match step.extract::<i64>() {
                Ok(n) => Loc::At(n),
                Err(_) => Loc::Key(crate::py::str_of(&step)?.as_str().into()),
            });
        }
        let kind: String = row.get_item("type")?.extract()?;
        let more = match row.call_method1("get", ("ctx",))? {
            none if none.is_none() => More::None,
            ctx => More::Python(ctx.unbind()),
        };
        cx.under(at, |cx| {
            cx.wrong(&kind, &input(&row.get_item("input")?), more);
            PyResult::Ok(())
        })?;
    }
    Ok(None)
}

// What a field is when a document leaves it out.
enum Start {
    Needed,
    // The value itself, or (what can be changed) a copy of it each time.
    Is(Py<PyAny>),
    Copy(Py<PyAny>),
    Made(Py<PyAny>),
}

struct Field {
    name: Py<PyString>,
    // Its name in a document.
    alias: Py<PyString>,
    tree: Tree,
    loose: bool,
    start: Start,
    // Its own checks, each called with the value, and with what tells which field it is when it asks for it.
    checks: Vec<(Py<PyAny>, Option<Py<PyAny>>)>,
    // What writes it out: called with the record, the value and how it is written.
    writes: Option<Py<PyAny>>,
    // Never written out.
    kept: bool,
}

// What a class of records is: harness/runtime/typed.py makes one of each class, when it is first used.
#[pyclass(frozen)]
pub struct Shape {
    fields: Vec<Field>,
    // What a record has beside its fields: a name, and what makes it.
    private: Vec<(Py<PyString>, Py<PyAny>)>,
    // The checks of a whole record.
    checks: Vec<Py<PyAny>>,
    by_name: bool,
    // Whether a name that is no field is refused (else it is left out).
    forbid: bool,
}

#[pymethods]
impl Shape {
    // ``fields``: (name, alias, schema, start ("needed", "is", "copy" or "made"), what it starts as, its checks,
    // what writes it, whether it is never written) of each.
    #[new]
    fn new(
        py: Python<'_>,
        fields: &Bound<'_, PyList>,
        private: Vec<(Py<PyString>, Py<PyAny>)>,
        checks: Vec<Py<PyAny>>,
        by_name: bool,
        forbid: bool,
    ) -> PyResult<Shape> {
        type Row<'py> = (
            Py<PyString>,
            Py<PyString>,
            Any<'py>,
            String,
            Py<PyAny>,
            Vec<(Py<PyAny>, Option<Py<PyAny>>)>,
            Option<Py<PyAny>>,
            bool,
        );
        let mut all = Vec::with_capacity(fields.len());
        for row in fields.iter() {
            let (name, alias, schema, how, start, checks, writes, kept): Row = row.extract()?;
            let start = match how.as_str() {
                "needed" => Start::Needed,
                "is" => Start::Is(start),
                "copy" => Start::Copy(start),
                _ => Start::Made(start),
            };
            let intern = |s: Py<PyString>| -> PyResult<Py<PyString>> {
                Ok(PyString::intern(py, s.bind(py).to_str()?).unbind())
            };
            let tree = Tree::of(&schema)?;
            all.push(Field {
                name: intern(name)?,
                alias: intern(alias)?,
                loose: tree.loose(),
                tree,
                start,
                checks,
                writes,
                kept,
            });
        }
        Ok(Shape {
            fields: all,
            private,
            checks,
            by_name,
            forbid,
        })
    }

    // Makes ``made``, a new record of the class called ``title``, what ``data`` says. Errors: pydantic's
    //   ValidationError, with every problem of ``data``.
    fn fill<'py>(
        &self,
        made: &Any<'py>,
        data: &Bound<'py, PyDict>,
        title: &str,
    ) -> PyResult<Any<'py>> {
        let mut cx = Cx::default();
        match self.build(&mut cx, made, data, data.as_any())? {
            Some(made) => Ok(made),
            None => Err(cx.refusal(made.py(), title)),
        }
    }

    // Returns: The fields of ``it`` as plain data: ``json``: as JSON has it. ``include`` and ``exclude`` are the
    //   names of its own fields to keep and to leave out.
    #[pyo3(signature = (it, json, by_alias, no_none, include, exclude))]
    fn dump<'py>(
        &self,
        it: &Any<'py>,
        json: bool,
        by_alias: bool,
        no_none: bool,
        include: Option<&Any<'py>>,
        exclude: Option<&Any<'py>>,
    ) -> PyResult<Bound<'py, PyDict>> {
        let how = How {
            json,
            by_alias,
            no_none,
            loose: false,
        };
        self.written(it, how, include, exclude, 0)
    }
}

// Notes that a check refused ``v`` with exception ``e``. Errors: ``e``, when it is no refusal.
fn refused(cx: &mut Cx, v: &Any<'_>, e: PyErr) -> PyResult<()> {
    let py = v.py();
    let kind = if e.is_instance_of::<PyValueError>(py) {
        "value_error"
    } else if e.is_instance_of::<PyAssertionError>(py) {
        "assertion_error"
    } else {
        return Err(e);
    };
    let more = PyDict::new(py);
    more.set_item("error", e.value(py))?;
    cx.wrong(kind, &input(v), python(more));
    Ok(())
}

impl Shape {
    // Returns: ``made`` with what ``data`` says in it, or None when it was refused. ``whole`` is what the problem
    //   of a field that is missing is with.
    fn build<'py>(
        &self,
        cx: &mut Cx,
        made: &Any<'py>,
        data: &Bound<'py, PyDict>,
        whole: &Any<'py>,
    ) -> Got<'py> {
        let py = made.py();
        let before = cx.problems.len();
        let held = made
            .getattr(intern!(py, "__dict__"))?
            .cast_into::<PyDict>()?;
        let mut used = 0;
        for f in &self.fields {
            let (name, alias) = (f.name.bind(py), f.alias.bind(py));
            let mut at = alias;
            let mut given = data.get_item(alias)?;
            if given.is_none() && self.by_name && !name.is(alias) {
                at = name;
                given = data.get_item(name)?;
            }
            let Some(given) = given else {
                let value = match &f.start {
                    Start::Needed => {
                        cx.at(Loc::Key(alias.to_str()?.into()), |cx| {
                            cx.wrong("missing", &input(whole), More::None);
                        });
                        continue;
                    }
                    Start::Is(v) => v.bind(py).clone(),
                    Start::Copy(v) => crate::copied::copied(v.bind(py))?,
                    Start::Made(f) => f.bind(py).call0()?,
                };
                held.set_item(name, value)?;
                continue;
            };
            used += 1;
            let value = cx.at(Loc::Key(at.to_str()?.into()), |cx| -> Got<'py> {
                let Some(mut value) = f.tree.read(cx, &given)? else {
                    return Ok(None);
                };
                for (check, info) in &f.checks {
                    let check = check.bind(py);
                    let got = match info {
                        Some(info) => check.call1((&value, info)),
                        None => check.call1((&value,)),
                    };
                    match got {
                        Ok(got) => value = got,
                        Err(e) => {
                            refused(cx, &given, e)?;
                            return Ok(None);
                        }
                    }
                }
                Ok(Some(value))
            })?;
            if let Some(value) = value {
                held.set_item(name, value)?;
            }
        }
        if self.forbid && used < data.len() {
            self.extras(cx, data, before)?;
        }
        if cx.problems.len() > before {
            return Ok(None);
        }
        for (name, make) in &self.private {
            held.set_item(name.bind(py), make.bind(py).call0()?)?;
        }
        let mut made = made.clone();
        for check in &self.checks {
            match check.bind(py).call1((&made,)) {
                Ok(got) => made = got,
                Err(e) => {
                    refused(cx, whole, e)?;
                    return Ok(None);
                }
            }
        }
        Ok(Some(made))
    }

    // Notes every name of ``data`` that is no field's (of a class that forbids them).
    fn extras(&self, cx: &mut Cx, data: &Bound<'_, PyDict>, before: usize) -> PyResult<()> {
        let py = data.py();
        for (key, given) in data.iter() {
            let Ok(text) = key.cast::<PyString>() else {
                cx.at(super::kinds::loc(&Value::of(&key)?)?, |cx| {
                    cx.wrong("invalid_key", &input(&key), More::None);
                });
                continue;
            };
            let Ok(text) = text.to_str() else {
                // (Half of an emoji: nothing more is said of the rest.)
                cx.problems.truncate(before);
                cx.wrong("string_unicode", &input(&key), More::None);
                return Ok(());
            };
            let called = |s: &Py<PyString>| s.bind(py).to_str().is_ok_and(|s| s == text);
            let field = self.fields.iter().any(|f| {
                called(&f.alias)
                    || (self.by_name
                        && called(&f.name)
                        && !data.contains(f.alias.bind(py)).unwrap_or(false))
            });
            if !field {
                cx.at(Loc::Key(text.into()), |cx| {
                    cx.wrong("extra_forbidden", &input(&given), More::None);
                });
            }
        }
        Ok(())
    }

    fn written<'py>(
        &self,
        it: &Any<'py>,
        how: How,
        include: Option<&Any<'py>>,
        exclude: Option<&Any<'py>>,
        depth: usize,
    ) -> PyResult<Bound<'py, PyDict>> {
        let py = it.py();
        let held = it.getattr(intern!(py, "__dict__"))?.cast_into::<PyDict>()?;
        let out = PyDict::new(py);
        for f in &self.fields {
            let name = f.name.bind(py);
            let named = |names: Option<&Any<'py>>, other: bool| -> PyResult<bool> {
                names.map_or(Ok(other), |n| n.contains(name))
            };
            if f.kept || !named(include, true)? || named(exclude, false)? {
                continue;
            }
            let Some(value) = held.get_item(name)? else {
                continue;
            };
            if how.no_none && value.is_none() {
                continue;
            }
            let value = match &f.writes {
                Some(writes) => {
                    let mode = if how.json { "json" } else { "python" };
                    writes.bind(py).call1((it, value, name, mode))?
                }
                None => plain(
                    &value,
                    How {
                        loose: f.loose,
                        ..how
                    },
                    depth,
                )?,
            };
            out.set_item(if how.by_alias { f.alias.bind(py) } else { name }, value)?;
        }
        Ok(out)
    }
}

// Returns: ``v`` as a record of class ``cls``: one already is taken as it is, a mapping is read. None when it was
//   refused (noted).
fn read<'py>(cx: &mut Cx, cls: &Bound<'py, PyType>, v: &Any<'py>) -> Got<'py> {
    let py = v.py();
    if v.is_instance(cls)? {
        return Ok(Some(v.clone()));
    }
    let data = match v.cast::<PyDict>() {
        Ok(d) => d.clone(),
        Err(_) => match v.cast::<PyMapping>() {
            Ok(m) => {
                let d = PyDict::new(py);
                d.update(m)?;
                d
            }
            Err(_) => {
                let more = PyDict::new(py);
                more.set_item("class_name", cls.name()?)?;
                cx.wrong("model_type", &input(v), python(more));
                return Ok(None);
            }
        },
    };
    let made = cls.call_method1(intern!(py, "__new__"), (cls,))?;
    let shape = cls.call_method0(intern!(py, "_haskap_shape"))?;
    let shape = shape.cast::<Shape>()?.get();
    shape.build(cx, &made, &data, v)
}

// Returns: ``v`` as a record of class ``cls``. Errors: pydantic's ValidationError.
#[pyfunction]
fn validated<'py>(cls: &Bound<'py, PyType>, v: &Any<'py>) -> PyResult<Any<'py>> {
    let mut cx = Cx::default();
    match read(&mut cx, cls, v)? {
        Some(made) => Ok(made),
        None => Err(cx.refusal(v.py(), cls.name()?.to_str()?)),
    }
}

// Returns: The refusal of a change to ``field`` of a record that never changes, of the class called ``title``.
#[pyfunction]
fn unchanging(field: &str, value: &Any<'_>, title: &str) -> PyErr {
    let mut cx = Cx::default();
    cx.at(Loc::Key(field.into()), |cx| {
        cx.wrong("frozen_instance", &input(value), More::None);
    });
    cx.refusal(value.py(), title)
}

// Returns: ``text`` as pydantic has it where it must be UTF-8: each byte of half a pair a replacement character.
fn utf8(text: &Bound<'_, PyString>) -> PyResult<String> {
    if let Ok(sound) = text.to_str() {
        return Ok(sound.into());
    }
    let bytes: Vec<u8> = text
        .call_method1("encode", ("utf-8", "surrogatepass"))?
        .extract()?;
    Ok(String::from_utf8_lossy(&bytes).into_owned())
}

// How a record is written out.
#[derive(Clone, Copy)]
struct How {
    json: bool,
    by_alias: bool,
    no_none: bool,
    // Of a field that may be anything (Tree::loose).
    loose: bool,
}

// Returns: ``v`` as plain data, whatever is in it. Errors: pydantic's own, of what JSON cannot have.
fn plain<'py>(v: &Any<'py>, how: How, depth: usize) -> PyResult<Any<'py>> {
    let py = v.py();
    if v.is_none()
        || v.is_exact_instance_of::<PyString>()
        || v.is_exact_instance_of::<PyInt>()
        || v.is_exact_instance_of::<PyBool>()
    {
        return Ok(v.clone());
    }
    if let Ok(n) = v.cast_exact::<PyFloat>() {
        let none = how.json && how.loose && !n.value().is_finite();
        return Ok(if none {
            py.None().into_bound(py)
        } else {
            v.clone()
        });
    }
    let depth = below(depth)?;
    if let Some(all) = items(v) {
        let all = all.iter().map(|x| plain(x, how, depth));
        let all = all.collect::<PyResult<Vec<_>>>()?;
        return Ok(if how.json || v.is_exact_instance_of::<PyList>() {
            PyList::new(py, all)?.into_any()
        } else {
            PyTuple::new(py, all)?.into_any()
        });
    }
    if let Ok(d) = v.cast_exact::<PyDict>() {
        let out = PyDict::new(py);
        for (k, x) in d.iter() {
            let k = if !how.json {
                k
            } else if let Ok(name) = k.cast_exact::<PyString>() {
                if name.to_str().is_ok() {
                    out.set_item(k, plain(&x, how, depth)?)?;
                    continue;
                }
                PyString::new(py, &utf8(name)?).into_any()
            } else {
                let one = PyDict::new(py);
                one.set_item(k, py.None())?;
                jsonable(one.as_any())?
                    .try_iter()?
                    .next()
                    .ok_or_else(|| PyTypeError::new_err("a key that is none"))??
            };
            out.set_item(k, plain(&x, how, depth)?)?;
        }
        return Ok(out.into_any());
    }
    if let Some(shape) = v.get_type().getattr_opt(intern!(py, "_haskap_shape"))? {
        let shape = shape.call0()?;
        let shape = shape.cast::<Shape>()?.get();
        return Ok(shape.written(v, how, None, None, depth)?.into_any());
    }
    if !how.json {
        return Ok(v.clone());
    }
    if v.is_instance(path_class(py)?)? {
        return Ok(v.str()?.into_any());
    }
    if v.is_exact_instance_of::<PyDateTime>()
        && let Ok(said) = v.call_method0("isoformat")?.extract::<String>()
        && plain_time(&said)
    {
        let said = said
            .strip_suffix("+00:00")
            .map(|s| format!("{s}Z"))
            .unwrap_or(said);
        return Ok(PyString::new(py, &said).into_any());
    }
    // (A word of an Enum of texts.)
    if v.is_instance_of::<PyString>()
        && let Some(value) = v.getattr_opt(intern!(py, "_value_"))?
        && value.is_exact_instance_of::<PyString>()
    {
        return Ok(value);
    }
    jsonable(v)
}

fn jsonable<'py>(v: &Any<'py>) -> PyResult<Any<'py>> {
    let core = v.py().import("pydantic_core")?;
    core.call_method1("to_jsonable_python", (v,))
}

#[pymodule(submodule, name = "typed")]
pub mod part {
    #[pymodule_export]
    use super::{Shape, unchanging, validated};
}

#[cfg(test)]
mod tests {
    use super::plain_time;

    #[test]
    fn a_time_as_haskap_writes_it_is_known() {
        for t in [
            "2026-12-01T10:00:00",
            "2026-12-01T10:00:00Z",
            "2026-12-01T10:00:00.123456Z",
            "2026-12-01T10:00:00.123456+02:00",
            "2026-12-01T10:00:00-03:30",
        ] {
            assert!(plain_time(t), "{t}");
        }
        for t in [
            "",
            "2026-12-01",
            "2026-12-01 10:00:00",
            "2026-12-01T10:00:00.1Z",
            "2026-12-01T10:00:00-00:00",
            "2026-12-01T10:00:00z",
            "2026-12-01T10:00:00.123456é",
            "\u{661}026-12-01T10:00:00",
        ] {
            assert!(!plain_time(t), "{t}");
        }
    }
}
