// harness/platform/shared/native/src/subscription/idle_bound.rs
// Purpose: The idle clock of one plan turn: when its runtime has sent nothing for too long
//   (harness/subscription/idle_bound.py says why and how it is used).
// Used by: harness/subscription/idle_bound.py, through harness/platform/shared/native/src/lib.rs;
//   subscription/codex_runtime.rs, kimi_runtime.rs.

use std::collections::HashSet;
use std::sync::LazyLock;
use std::time::Instant;

use pyo3::prelude::*;
use pyo3::types::PyDict;

use crate::data::{Any, Dict, dict, string};
use crate::py::Text;
use crate::subscription::float;

const SETTING: &str = "plan_stream_idle_seconds";
// The failure's code, on every runtime; Codex's own error names are camelCase, and the turn's error carries this one.
pub const CODE: &str = "haskapStreamIdle";

// Returns: ``x`` rounded to ``places`` as Python's round() does (its exact value, a tie to the even digit).
pub fn rounded(x: f64, places: usize) -> f64 {
    format!("{x:.places$}").parse().unwrap_or(x)
}

// Returns: A duration in words: whole or one-decimal minutes from 120 seconds, else seconds.
#[pyfunction]
fn duration_words(seconds: f64) -> String {
    let s = seconds.round_ties_even();
    if s < 120.0 {
        return format!("{s:.0} seconds");
    }
    let m = s / 60.0;
    if (m - m.round_ties_even()).abs() < 0.05 {
        format!("{m:.0} minutes")
    } else {
        format!("{m:.1} minutes")
    }
}

// Returns: The turn's error text: what Haskap saw and that it ended the turn. The last event heard is in
//   ``Watch.fire``'s record.
#[pyfunction]
pub fn message(seconds: f64) -> String {
    format!(
        "the provider sent nothing for {} (no streamed text, reasoning, item or tool call), so Haskap ended the \
         turn ({SETTING}: {:.0} seconds)",
        duration_words(seconds),
        seconds.trunc(),
    )
}

// The clock: ``heard`` on every event of the turn, ``tool_started`` and ``tool_ended`` around Haskap's own tool
// calls (it stands still while any runs), ``due`` asked again and again; ``fire`` records the bound once, after
// which ``due`` stays False.
#[pyclass]
pub struct Watch {
    #[pyo3(get)]
    seconds: Option<f64>,
    clock: Option<Py<PyAny>>,
    #[pyo3(get)]
    last: f64,
    #[pyo3(get)]
    last_event: Text,
    tools: HashSet<Text>,
    #[pyo3(get)]
    fired: Option<Py<PyDict>>,
}

impl Watch {
    fn now(&self, py: Python<'_>) -> PyResult<f64> {
        static START: LazyLock<Instant> = LazyLock::new(Instant::now);
        match &self.clock {
            Some(clock) => float(&clock.bind(py).call0()?),
            None => Ok(START.elapsed().as_secs_f64()),
        }
    }
}

#[pymethods]
impl Watch {
    // Inputs: ``seconds`` is the bound (None or 0: never due); ``clock`` the time source (none: this computer's).
    #[new]
    #[pyo3(signature = (seconds, clock = None))]
    pub fn new(py: Python<'_>, seconds: &Any<'_>, clock: Option<Py<PyAny>>) -> PyResult<Self> {
        let seconds = if seconds.is_truthy()? {
            Some(float(seconds)?)
        } else {
            None
        };
        let mut watch = Watch {
            seconds,
            clock,
            last: 0.0,
            last_event: "the turn's start".into(),
            tools: HashSet::new(),
            fired: None,
        };
        watch.last = watch.now(py)?;
        Ok(watch)
    }

    // Restarts the clock and keeps ``what`` as the last event.
    pub fn heard(&mut self, py: Python<'_>, what: Text) -> PyResult<()> {
        self.last = self.now(py)?;
        self.last_event = what;
        Ok(())
    }

    // Marks one of Haskap's tool calls as running; counts as an event.
    pub fn tool_started(&mut self, item_id: &Any<'_>) -> PyResult<()> {
        self.tools.insert(string(item_id)?);
        self.heard(item_id.py(), "a tool call started".into())
    }

    // Marks the tool call as finished (not an event).
    pub fn tool_ended(&mut self, item_id: &Any<'_>) -> PyResult<()> {
        self.tools.remove(&string(item_id)?);
        Ok(())
    }

    // Returns: Seconds since the last event.
    fn silent_for(&self, py: Python<'_>) -> PyResult<f64> {
        Ok(self.now(py)? - self.last)
    }

    // Returns: Whether the bound has passed: never without a bound, after ``fire``, or while a Haskap tool runs
    //   (the provider is not being waited for: the clock is reset to now).
    pub fn due(&mut self, py: Python<'_>) -> PyResult<bool> {
        let Some(seconds) = self.seconds.filter(|_| self.fired.is_none()) else {
            return Ok(false);
        };
        if !self.tools.is_empty() {
            self.last = self.now(py)?;
            return Ok(false);
        }
        Ok(self.silent_for(py)? > seconds)
    }

    // Returns: The record of the bound that fired (also kept as ``fired``): its setting's name, seconds, the
    //   silence and the last event heard.
    pub fn fire<'py>(&mut self, py: Python<'py>) -> PyResult<Dict<'py>> {
        let made = dict!(py, {
            "bound" => SETTING,
            "bound_seconds" => self.seconds.unwrap_or_default() as i64,
            "silent_seconds" => rounded(self.silent_for(py)?, 1),
            "last_event" => &self.last_event,
        });
        self.fired = Some(made.clone().unbind());
        Ok(made)
    }
}

// What harness/subscription/idle_bound.py calls.
#[pymodule(name = "idle_bound")]
pub mod part {
    #[pymodule_export]
    const CODE: &str = super::CODE;
    #[pymodule_export]
    const SETTING: &str = super::SETTING;
    #[pymodule_export]
    use super::{Watch, duration_words, message};
}

#[cfg(test)]
mod tests {
    use super::{duration_words, rounded};

    #[test]
    fn a_duration_is_said_in_minutes_from_two_on() {
        let said = [0.4, 119.4, 119.6, 122.0, 150.0, 600.0].map(duration_words);
        assert_eq!(
            said,
            [
                "0 seconds",
                "119 seconds",
                "2 minutes",
                "2 minutes",
                "2.5 minutes",
                "10 minutes"
            ]
        );
        assert_eq!((rounded(0.25, 1), rounded(2.675, 2)), (0.2, 2.67));
    }
}
