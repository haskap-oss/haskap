// harness/platform/shared/native/src/crews/wire.rs
// Purpose: The fields of a message from another Haskap, checked: nothing that came over the wire is trusted.
// Used by: lib.rs (harness/crews/wire.py), crews/mirror.rs.

use pyo3::prelude::*;
use pyo3::types::{PyBool, PyFloat, PyInt, PyList, PyString};

use crate::chars;
use crate::data::{Any, Dict, whole as is_whole};
use crate::py::{Text, error_of};

// Returns: Python's BadMessage saying ``why``.
pub fn bad(why: &str) -> PyErr {
    error_of("harness.crews.wire", "BadMessage", why)
}

fn at<'py>(msg: &Dict<'py>, key: &str, default: Option<Any<'py>>) -> PyResult<Option<Any<'py>>> {
    Ok(msg.get_item(key)?.or(default))
}

// Returns: ``text`` without control characters other than new lines and tabs.
fn tidied(text: Text) -> Text {
    let is_gone = |b: &u8| matches!(b, 0..=8 | 11..=31 | 127);
    if !text.as_ref().iter().any(is_gone) {
        return text;
    }
    let kept: Vec<u8> = text
        .as_ref()
        .iter()
        .copied()
        .filter(|b| !is_gone(b))
        .collect();
    Text::part(&kept)
}

// Returns: ``msg[key]`` as text, tidied, of at most ``most`` characters. Errors: BadMessage.
pub fn text(msg: &Dict<'_>, key: &str, most: usize, default: Option<Any<'_>>) -> PyResult<Text> {
    let value = at(msg, key, default)?;
    let Some(text) = value.as_ref().and_then(|v| v.cast::<PyString>().ok()) else {
        return Err(bad(&format!("{key} must be text")));
    };
    let text = tidied(text.extract()?);
    if chars::len(text.as_ref()) > most {
        return Err(bad(&format!("{key} is longer than {most} characters")));
    }
    Ok(text)
}

// Returns: ``msg[key]`` where it is text ``is_one`` takes. Errors: BadMessage.
pub fn token(msg: &Dict<'_>, key: &str, is_one: impl Fn(&[u8]) -> bool) -> PyResult<Text> {
    let text = msg
        .get_item(key)?
        .filter(|v| v.is_instance_of::<PyString>());
    let text: Option<Text> = text.map(|t| t.extract()).transpose()?;
    text.filter(|t| is_one(t.as_ref()))
        .ok_or_else(|| bad(&format!("{key} is not one Haskap accepts")))
}

// Returns: ``msg[key]`` as a finite number, ``default`` when it is missing. Errors: BadMessage.
pub fn number(msg: &Dict<'_>, key: &str, default: Option<Any<'_>>) -> PyResult<f64> {
    let value = at(msg, key, default)?.filter(|v| {
        !v.is_instance_of::<PyBool>()
            && (v.is_instance_of::<PyInt>() || v.is_instance_of::<PyFloat>())
    });
    let number: Option<f64> = value.and_then(|v| v.extract().ok());
    number
        .filter(|n| n.is_finite())
        .ok_or_else(|| bad(&format!("{key} must be a number")))
}

// Returns: ``msg[key]`` as a list of at most ``most`` things. Errors: BadMessage.
pub fn items<'py>(
    msg: &Dict<'py>,
    key: &str,
    most: usize,
    default: Option<Any<'py>>,
) -> PyResult<Bound<'py, PyList>> {
    let list = at(msg, key, default)?.and_then(|v| v.cast_into::<PyList>().ok());
    list.filter(|l| l.len() <= most)
        .ok_or_else(|| bad(&format!("{key} must be a list of at most {most}")))
}

#[pymodule(name = "crew_wire")]
pub mod part {
    use super::*;

    #[pyfunction]
    #[pyo3(name = "text")]
    fn a_text<'py>(
        msg: Dict<'py>,
        key: &str,
        most: usize,
        default: Option<Any<'py>>,
    ) -> PyResult<Text> {
        text(&msg, key, most, default)
    }

    #[pyfunction]
    #[pyo3(name = "number")]
    fn a_number<'py>(msg: Dict<'py>, key: &str, default: Option<Any<'py>>) -> PyResult<f64> {
        number(&msg, key, default)
    }

    #[pyfunction]
    #[pyo3(name = "items")]
    fn a_list<'py>(
        msg: Dict<'py>,
        key: &str,
        most: usize,
        default: Option<Any<'py>>,
    ) -> PyResult<Bound<'py, PyList>> {
        items(&msg, key, most, default)
    }

    // Returns: ``msg[key]`` as a whole number from ``lo`` to ``hi`` (True and False are none). Errors: BadMessage.
    #[pyfunction]
    fn whole<'py>(
        msg: Dict<'py>,
        key: &str,
        lo: i64,
        hi: i64,
        default: Option<Any<'py>>,
    ) -> PyResult<i64> {
        let value = is_whole(at(&msg, key, default)?).and_then(|v| v.extract::<i64>().ok());
        value
            .filter(|n| (lo..=hi).contains(n))
            .ok_or_else(|| bad(&format!("{key} must be a whole number from {lo} to {hi}")))
    }
}
