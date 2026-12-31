// harness/platform/shared/native/src/memory/meaning.rs
// Purpose: How near kept texts are to a request in meaning: each text's vector as signed bytes, and the texts
//   ranked by the cosine of theirs and the request's.
// Used by: harness/memory/meaning.py.

use pyo3::exceptions::PyValueError;
use pyo3::prelude::*;
use pyo3::types::PyBytes;

// Returns: The product of two vectors of signed bytes.
fn product(a: &[u8], b: &[u8]) -> i64 {
    let each = a.iter().zip(b);
    each.map(|(a, b)| i64::from(a.cast_signed()) * i64::from(b.cast_signed()))
        .sum()
}

// Returns: The cosine of two vectors (0 when either is nothing but zeros).
fn cosine(a: &[u8], b: &[u8]) -> f64 {
    let size = ((product(a, a) * product(b, b)) as f64).sqrt();
    if size == 0.0 {
        return 0.0;
    }
    product(a, b) as f64 / size
}

// What harness/memory/meaning.py calls.
#[pymodule(name = "meaning")]
pub mod part {
    use super::*;

    // Returns: Unit vector ``v`` as signed bytes, its largest value at 127. Errors: ValueError for no number.
    #[pyfunction]
    fn packed<'py>(py: Python<'py>, v: Vec<f64>) -> PyResult<Bound<'py, PyBytes>> {
        if v.iter().any(|x| !x.is_finite()) {
            return Err(PyValueError::new_err(
                "a vector holds a value that is no number",
            ));
        }
        let top = v.iter().fold(0.0f64, |top, x| top.max(x.abs()));
        let top = if top == 0.0 { 1.0 } else { top };
        let each = v.iter().map(|x| (127.0 * x / top).round_ties_even() as i8);
        let made: Vec<u8> = each.map(i8::cast_unsigned).collect();
        Ok(PyBytes::new(py, &made))
    }

    // Returns: The items of ``kept`` ((item, its vector)), the nearest to ``query`` first.
    #[pyfunction]
    fn nearest(py: Python<'_>, query: &[u8], kept: Vec<(i64, Bound<'_, PyBytes>)>) -> Vec<i64> {
        let kept: Vec<(i64, &[u8])> = kept.iter().map(|(at, v)| (*at, v.as_bytes())).collect();
        py.detach(|| {
            let mut near: Vec<(f64, i64)> =
                kept.iter().map(|(at, v)| (cosine(query, v), *at)).collect();
            near.sort_by(|a, b| b.0.total_cmp(&a.0));
            near.into_iter().map(|n| n.1).collect()
        })
    }
}
