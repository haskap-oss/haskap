// harness/platform/shared/native/src/runtime/json_text.rs
// Purpose: The text of the JSON files Haskap keeps: json.dumps(value, indent=1, sort_keys=True), to the byte. Python's own
//   writes an indented one with Python code, a piece at a time, and a long conversation is saved several
//   times for each message.
// Used by: harness/runtime/private_json.py (text).

use pyo3::prelude::*;

#[pymodule(name = "json_text")]
pub mod part {
    use pyo3::prelude::*;
    use pyo3::types::{PyBool, PyBytes, PyDict, PyFloat, PyInt, PyList, PyString, PyTuple};

    use crate::data::below;
    use crate::py::Text;
    use crate::val::{quoted, repr};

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

    // Adds ``things`` between ``ends``, each on a line of its own.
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

    // Adds ``any`` to ``out``. Returns: Whether it could: only what is exactly Python's own kinds, with names
    //   that are text, is written here.
    fn write(out: &mut Vec<u8>, any: &Bound<'_, PyAny>, deep: usize) -> PyResult<bool> {
        let deeper = below(deep)?;
        if let Ok(text) = any.cast_exact::<PyString>() {
            string(out, text)?;
        } else if any.is_none() {
            out.extend(b"null");
        } else if let Ok(is) = any.cast_exact::<PyBool>() {
            out.extend(if is.is_true() { "true" } else { "false" }.bytes());
        } else if any.is_exact_instance_of::<PyInt>() {
            let Ok(whole) = any.extract::<i64>() else {
                return Ok(false);
            };
            out.extend(whole.to_string().bytes());
        } else if let Ok(number) = any.cast_exact::<PyFloat>() {
            let number = number.extract::<f64>()?;
            if !number.is_finite() {
                return Ok(false);
            }
            out.extend(repr(number).bytes());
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

    // Returns: The bytes of ``json.dumps(doc, indent=1, sort_keys=True)``; None where Python is to be asked (a kind of its
    //   own, a value nested too deep, a number out of the ordinary), whose words an error then is.
    #[pyfunction]
    fn text<'py>(
        py: Python<'py>,
        doc: &Bound<'py, PyAny>,
    ) -> PyResult<Option<Bound<'py, PyBytes>>> {
        let mut out = Vec::with_capacity(4096);
        Ok(match write(&mut out, doc, 0) {
            Ok(true) => Some(PyBytes::new(py, &out)),
            _ => None,
        })
    }
}
