// harness/platform/shared/native/src/runtime/saved_json.rs
// Purpose: The text of Haskap's JSON files that a person may read (settings, a conversation, a run's state): sorted and
//   indented, to the byte as Python's json writes it, in half the time or less (Python indents in Python code, and a
//   long conversation is saved several times for each message). It is written straight from Python's values: no
//   second copy of them is made.
// Used by: harness/runtime/private_json.py, harness/host/run_files.py.

use pyo3::prelude::*;
use pyo3::types::{
    PyBool, PyBytes, PyDict, PyDictMethods, PyFloat, PyInt, PyList, PyString, PyTuple,
};

use crate::data::below;
use crate::py::Text;
use crate::val::{int_text, quoted, repr};

fn line(out: &mut Vec<u8>, deep: usize) {
    out.push(b'\n');
    out.resize(out.len() + deep, b' ');
}

fn string(out: &mut Vec<u8>, text: &Bound<'_, PyString>) -> PyResult<()> {
    match text.to_str() {
        Ok(sound) => quoted(out, sound.as_bytes(), true),
        // (Half an emoji.)
        Err(_) => quoted(out, text.extract::<Text>()?.as_ref(), true),
    }
    Ok(())
}

// Adds ``things`` between ``ends``, each on a line of its own. Returns: Whether ``one`` could add each.
fn each<T>(
    out: &mut Vec<u8>,
    ends: [u8; 2],
    things: impl ExactSizeIterator<Item = T>,
    deep: usize,
    mut one: impl FnMut(&mut Vec<u8>, T) -> PyResult<bool>,
) -> PyResult<bool> {
    let any = things.len() > 0;
    out.push(ends[0]);
    for (i, thing) in things.enumerate() {
        if i > 0 {
            out.push(b',');
        }
        line(out, deep);
        if !one(out, thing)? {
            return Ok(false);
        }
    }
    if any {
        line(out, deep - 1);
    }
    out.push(ends[1]);
    Ok(true)
}

// Adds ``any`` to ``out``. Returns: Whether it could: a list or an object of a class of its own, and a name that is
//   not text, are left to Python.
fn write(out: &mut Vec<u8>, any: &Bound<'_, PyAny>, deep: usize) -> PyResult<bool> {
    let deeper = below(deep)?;
    if let Ok(text) = any.cast::<PyString>() {
        string(out, text)?;
    } else if any.is_none() {
        out.extend(b"null");
    } else if let Ok(is) = any.cast::<PyBool>() {
        out.extend(if is.is_true() { "true" } else { "false" }.bytes());
    } else if any.is_instance_of::<PyInt>() {
        match any.extract::<i64>() {
            Ok(whole) => out.extend(whole.to_string().bytes()),
            Err(_) => out.extend(int_text(any)?.bytes()),
        }
    } else if let Ok(number) = any.cast::<PyFloat>() {
        match number.value() {
            f if f.is_nan() => out.extend(b"NaN"),
            f64::INFINITY => out.extend(b"Infinity"),
            f64::NEG_INFINITY => out.extend(b"-Infinity"),
            f => out.extend(repr(f).bytes()),
        }
    } else if let Ok(d) = any.cast_exact::<PyDict>() {
        let mut all = Vec::with_capacity(d.len());
        for (k, v) in d.iter() {
            let Ok(k) = k.cast_into_exact::<PyString>() else {
                return Ok(false);
            };
            all.push((k.extract::<Text>()?, k, v));
        }
        // (By their characters, as Python sorts them: UTF-8 is in the same order.)
        all.sort_unstable_by(|a, b| a.0.cmp(&b.0));
        return each(out, *b"{}", all.into_iter(), deeper, |out, (_, k, v)| {
            string(out, &k)?;
            out.extend(b": ");
            write(out, &v, deeper)
        });
    } else if let Ok(l) = any.cast_exact::<PyList>() {
        return each(out, *b"[]", l.iter(), deeper, |out, v| {
            write(out, &v, deeper)
        });
    } else if let Ok(t) = any.cast_exact::<PyTuple>() {
        return each(out, *b"[]", t.iter(), deeper, |out, v| {
            write(out, &v, deeper)
        });
    } else {
        return Ok(false);
    }
    Ok(true)
}

// What harness/runtime/private_json.py calls.
#[pymodule(name = "saved_json")]
pub mod part {
    use super::*;

    // Returns: The bytes of ``json.dumps(doc, indent=1, sort_keys=True)``. What is out of the ordinary (a name that is no
    //   text, a thing JSON does not have, one that holds itself) is asked of Python's json itself.
    // Errors: Python's own: TypeError, ValueError, RecursionError.
    #[pyfunction]
    fn text<'py>(doc: &Bound<'py, PyAny>) -> PyResult<Bound<'py, PyBytes>> {
        let py = doc.py();
        let mut out = Vec::with_capacity(4096);
        if matches!(write(&mut out, doc, 0), Ok(true)) {
            return Ok(PyBytes::new(py, &out));
        }
        let how = PyDict::new(py);
        how.set_item("indent", 1)?;
        how.set_item("sort_keys", true)?;
        let whole = py
            .import("json")?
            .call_method("dumps", (doc,), Some(&how))?;
        Ok(PyBytes::new(py, whole.extract::<&str>()?.as_bytes()))
    }
}
