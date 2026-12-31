// harness/platform/shared/native/src/voice/audio.rs
// Purpose: What Haskap does itself with a recording's samples: two channels made one, how loud each moment is,
//   where a long clip is cut, and another rate.
// Used by: harness/voice/transcribe.py, harness/voice/speech.py.

use std::hint::black_box;

use pyo3::buffer::PyBuffer;
use pyo3::exceptions::{PyMemoryError, PyValueError};
use pyo3::prelude::*;
use pyo3::types::PyBytes;

// Returns: How many samples a frame of ``seconds`` has.
fn frame(rate: u32, seconds: f64) -> usize {
    ((f64::from(rate) * seconds) as usize).max(1)
}

// Returns: The RMS of each frame of ``size`` samples.
fn levels(samples: &[i16], size: usize) -> Vec<f64> {
    let each = samples.chunks(size).map(|frame| {
        let sum: i64 = frame.iter().map(|x| i64::from(*x) * i64::from(*x)).sum();
        // (As Python's ** has it, which is not always sqrt's last bit.)
        (sum as f64 / frame.len() as f64).powf(black_box(0.5))
    });
    each.collect()
}

// Returns: [start, end) sample ranges covering the clip, each at most ``longest`` seconds, cut at the quietest
//   frame between ``shortest`` and ``longest`` seconds into the range; ranges with no frame at or above
//   ``silence`` are left out (so a silent clip gives none).
fn chunks(
    samples: &[i16],
    rate: u32,
    seconds: f64,
    (shortest, longest): (f64, f64),
    silence: f64,
) -> Vec<[usize; 2]> {
    let (size, total) = (frame(rate, seconds), samples.len());
    let levels = levels(samples, size);
    let span = |seconds: f64| (seconds * f64::from(rate)) as usize;
    let (mut out, mut start) = (vec![], 0);
    while start < total {
        let mut end = total;
        if (total - start) as f64 > longest * f64::from(rate) {
            let from = (start + span(shortest)) / size;
            let to = (start + span(longest)) / size;
            let within = levels.get(from..to).unwrap_or_default();
            let quietest = within.iter().enumerate().min_by(|a, b| a.1.total_cmp(b.1));
            let at = quietest.map_or(to, |(i, _)| from + i);
            // (A cut always moves on.)
            end = total.min(at * size + size / 2).max(start + 1);
        }
        let first = start / size;
        let last = (end / size).max(first + 1).min(levels.len());
        if levels[first..last].iter().any(|l| *l >= silence) {
            out.push([start, end]);
        }
        start = end;
    }
    out
}

// Returns: ``samples`` at ``rate`` as samples at ``to``, each one the mean of its span.
// Errors: ValueError for a rate that is none; MemoryError for more samples than there is room for.
fn resampled(samples: &[i16], rate: f64, to: f64) -> PyResult<Vec<i16>> {
    let ratio = rate / to;
    if !(ratio.is_finite() && ratio > 0.0) {
        return Err(PyValueError::new_err("not a sample rate"));
    }
    let count = (samples.len() as f64 / ratio) as usize;
    let mut out = vec![];
    out.try_reserve_exact(count)
        .map_err(|_| PyMemoryError::new_err(()))?;
    let each = (0..count).map(|i| {
        let from = (i as f64 * ratio) as usize;
        let end = (((i + 1) as f64 * ratio) as usize).max(from + 1);
        let span = samples
            .get(from..end.min(samples.len()))
            .unwrap_or_default();
        if span.is_empty() {
            return 0;
        }
        let sum: i64 = span.iter().map(|x| i64::from(*x)).sum();
        (sum as f64 / span.len() as f64) as i16
    });
    out.extend(each);
    Ok(out)
}

// Returns: The samples in ``raw`` (16-bit little-endian; a last half one left out).
fn samples_of(raw: &[u8]) -> Vec<i16> {
    let each = raw.as_chunks::<2>().0.iter();
    each.map(|b| i16::from_le_bytes(*b)).collect()
}

fn bytes_of(samples: &[i16]) -> Vec<u8> {
    samples.iter().flat_map(|s| s.to_le_bytes()).collect()
}

// What harness/voice/transcribe.py and harness/voice/speech.py call.
#[pymodule(name = "voice_audio")]
pub mod part {
    use super::*;

    // Returns: Two channels' samples (native byte order, one after the other) as one's, each the mean of both.
    #[pyfunction]
    fn one_channel<'py>(py: Python<'py>, samples: PyBuffer<i16>) -> PyResult<Bound<'py, PyBytes>> {
        let samples = samples.to_vec(py)?;
        let made: Vec<u8> = py.detach(|| {
            let pairs = samples.as_chunks::<2>().0.iter();
            let mean = pairs.map(|[a, b]| (i32::from(*a) + i32::from(*b)).div_euclid(2) as i16);
            mean.flat_map(i16::to_ne_bytes).collect()
        });
        Ok(PyBytes::new(py, &made))
    }

    #[pyfunction]
    fn levels(
        py: Python<'_>,
        samples: PyBuffer<i16>,
        rate: u32,
        seconds: f64,
    ) -> PyResult<Vec<f64>> {
        let samples = samples.to_vec(py)?;
        Ok(py.detach(|| super::levels(&samples, frame(rate, seconds))))
    }

    #[pyfunction]
    fn chunks(
        py: Python<'_>,
        samples: PyBuffer<i16>,
        rate: u32,
        seconds: f64,
        bounds: (f64, f64),
        silence: f64,
    ) -> PyResult<Vec<[usize; 2]>> {
        let samples = samples.to_vec(py)?;
        Ok(py.detach(|| super::chunks(&samples, rate, seconds, bounds, silence)))
    }

    #[pyfunction]
    fn resample<'py>(
        py: Python<'py>,
        pcm: &[u8],
        rate: f64,
        to: f64,
    ) -> PyResult<Bound<'py, PyBytes>> {
        let made = py.detach(|| {
            let samples = samples_of(pcm);
            if rate == to {
                return Ok(bytes_of(&samples));
            }
            resampled(&samples, rate, to).map(|made| bytes_of(&made))
        });
        Ok(PyBytes::new(py, &made?))
    }
}
