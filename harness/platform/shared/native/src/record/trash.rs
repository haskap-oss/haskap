// harness/platform/shared/native/src/record/trash.rs
// Purpose: The journal of conversations moved to Trash, brought back and deleted for good, and which
//   conversations are hidden by it: read once and held while the file stays the same; the settings of Trash checked, and
//   what stops a conversation's deletion.
// Used by: lib.rs (harness/record/conversation_trash.py, whose header says what a line of it is).

use std::collections::HashSet;
use std::path::Path;
use std::sync::Arc;

use pyo3::exceptions::{PyOSError, PyValueError};
use pyo3::prelude::*;
use pyo3::types::{PyBool, PyDict, PyFloat, PyString};

use crate::chars;
use crate::data::{self, Any, dict};
use crate::files;
use crate::py::{Text, error_of};
use crate::record::kept::{File, Kept};
use crate::val::{self, Val};

// Returns: The journal's lines in ``data`` in order, a damaged one skipped.
fn lines(data: &[u8]) -> PyResult<Vec<Val>> {
    let text = String::from_utf8_lossy(data);
    let mut out = Vec::new();
    for line in chars::lines(text.as_bytes()) {
        if let Some(line) = val::loaded(line)?
            && line.get("id").and_then(Val::text).is_some()
        {
            out.push(line);
        }
    }
    Ok(out)
}

// Returns: What ``read`` makes of the journal at ``path``, nothing of one that cannot be read.
fn unless_absent<T: Default>(py: Python<'_>, read: PyResult<T>) -> PyResult<T> {
    match read {
        Err(e) if e.is_instance_of::<PyOSError>(py) => Ok(T::default()),
        read => read,
    }
}

// Returns: The ids of the conversations deleted permanently (a "deleted" line of the journal at ``path``).
pub fn deleted(py: Python<'_>, path: &Path) -> PyResult<Arc<HashSet<Text>>> {
    static HELD: Kept<File<HashSet<Text>>> = Kept::new(4);
    let read = HELD.file(py, path, |data| {
        let gone = |l: &Val| l.get("event").is_some_and(|e| e.is("deleted"));
        let id = |l: Val| l.get("id").and_then(Val::text).map(Text::part);
        Ok(lines(&data)?
            .into_iter()
            .filter(gone)
            .filter_map(id)
            .collect())
    });
    unless_absent(py, read)
}

// ---------------------------------------------------------------- the settings

const DAYS_MIN: i64 = 1;
const DAYS_MAX: i64 = 3650;

fn refused(why: &str) -> PyErr {
    error_of("harness.record.conversation_trash", "TrashError", why)
}

// Returns: The whole number ``value`` is (one past what counts is the last that does), or the text of digits it is; None
//   for anything else.
fn whole(value: &Any<'_>) -> PyResult<Option<i64>> {
    if let Ok(text) = value.cast::<PyString>() {
        let text: Text = text.extract()?;
        let text = chars::strip(text.as_ref());
        let (sign, digits) = match text.strip_prefix(b"-") {
            Some(digits) => (-1, digits),
            None => (1, text),
        };
        if !(1..=9).contains(&chars::len(digits)) {
            return Ok(None);
        }
        let digit = |(_, c)| chars::is_digit(c).then(|| i64::from(chars::digit(c)));
        let all: Option<Vec<i64>> = chars::each(digits).map(digit).collect();
        return Ok(all.map(|all| sign * all.iter().fold(0, |n, d| n * 10 + d)));
    }
    if value.is_instance_of::<PyFloat>() {
        let n: f64 = value.extract()?;
        return Ok((n.fract() == 0.0).then_some(n as i64));
    }
    let Some(value) = data::whole(Some(value.clone())) else {
        return Ok(None);
    };
    Ok(Some(match value.extract() {
        Ok(n) => n,
        Err(_) if value.lt(0)? => i64::MIN,
        Err(_) => i64::MAX,
    }))
}

// Returns: The number of days ``value`` says. Errors: TrashError saying why it says none that can be used.
fn days(value: &Any<'_>) -> PyResult<i64> {
    Err(refused(&match whole(value)? {
        Some(n) if (DAYS_MIN..=DAYS_MAX).contains(&n) => return Ok(n),
        None => format!("Enter a whole number of days from {DAYS_MIN} to {DAYS_MAX}."),
        Some(n) if n < DAYS_MIN => format!("The number of days must be at least {DAYS_MIN}."),
        Some(_) => format!("The number of days must be at most {DAYS_MAX} (about 10 years)."),
    }))
}

// ---------------------------------------------------------------- what stops a deletion

// The phases of a revision (harness.ui.server revision_view) in which it is still under way or waits for the person
// (budget, clarification).
const REVISION_ACTIVE: [&str; 8] = [
    "requested",
    "started",
    "planning",
    "planned",
    "revising",
    "reviewing",
    "needs_budget",
    "clarifying",
];

// Each reason a conversation is not moved to Trash or deleted: its name, what it is and what to do first.
#[derive(Clone, Copy)]
struct Reason(&'static str, &'static str, &'static str);

const TURN: Reason = Reason(
    "turn_running",
    "Haskap is answering in this conversation.",
    "Wait for the answer, or stop it.",
);
const PUBLISHING: Reason = Reason(
    "publishing",
    "A change from this conversation is being published.",
    "Wait for publishing to finish.",
);
const RUNNING: Reason = Reason(
    "running",
    "A run of this conversation is running.",
    "Stop the run, or wait for it to finish.",
);
const REVISION: Reason = Reason(
    "revision",
    "A revision of this conversation's work is under way or waits for you.",
    "Let the revision finish, or answer what it asks.",
);
const PAUSED: Reason = Reason(
    "paused",
    "A run of this conversation is paused and waits to continue.",
    "Continue the run or end it on its page.",
);
const APPROVAL: Reason = Reason(
    "approval",
    "A change from this conversation waits for your decision.",
    "Approve it or request changes on its Approve tab.",
);

impl Reason {
    fn of<'py>(self, py: Python<'py>, run: &Text) -> PyResult<data::Dict<'py>> {
        let Reason(state, words, todo) = self;
        Ok(dict!(py, {"state" => state, "run_id" => run, "words" => words, "todo" => todo}))
    }
}

// Returns: What ``row`` has for ``key`` where that is a dict, an empty one for all else.
fn inner<'py>(row: &data::Dict<'py>, key: &str) -> PyResult<data::Dict<'py>> {
    let found = row.get_item(key)?.and_then(|v| data::as_dict(&v));
    Ok(found.unwrap_or_else(|| PyDict::new(row.py())))
}

// Returns: Why the conversation of run ``row`` of the run list stays as it is, None for no reason. ``resumed``: whether
//   another run went on from run ``id``.
fn stops(
    row: &data::Dict<'_>,
    id: &Text,
    resumed: impl FnOnce(&Text) -> PyResult<bool>,
) -> PyResult<Option<Reason>> {
    let (phase, published) = (inner(row, "phase")?, inner(row, "publication")?);
    let approval = inner(&published, "approval")?;
    let is = |of: &data::Dict<'_>, key: &str, any: &[&str]| -> PyResult<bool> {
        let held = of.get_item(key)?;
        Ok(held.is_some_and(|v| any.iter().any(|name| data::is(&v, name))))
    };
    let is_out = is(&published, "state", &["published", "pushed", "prepared"])?;
    if is(&published, "state", &["in_progress"])?
        || is(&approval, "state", &["approved", "publishing"])?
    {
        return Ok(Some(PUBLISHING));
    }
    let has = |of: &data::Dict<'_>, key: &str| data::some(of, key).map(|v| v.is_some());
    if has(row, "live")? || has(row, "running")? || is(&phase, "phase", &["working"])? {
        return Ok(Some(RUNNING));
    }
    if is(&approval, "state", &["changes_requested"])? {
        let revision = data::dict_at(&approval, "revision")?;
        let now = data::some(&revision, "phase")?;
        if now.is_none_or(|v| REVISION_ACTIVE.iter().any(|name| data::is(&v, name))) {
            return Ok(Some(REVISION));
        }
    }
    if !is_out && has(&phase, "paused")? && !resumed(id)? {
        return Ok(Some(PAUSED));
    }
    let undecided =
        !approval.contains("state")? || is(&approval, "state", &["", "awaiting_approval"])?;
    let waits = is(&phase, "phase", &["awaiting"])? && is(&phase, "action", &["approve"])?;
    Ok((undecided && !is_out && waits).then_some(APPROVAL))
}

#[pymodule(name = "conversation_trash")]
pub mod part {
    use super::*;
    use std::path::PathBuf;

    #[pyfunction]
    fn journal(py: Python<'_>, path: PathBuf) -> PyResult<Vec<Val>> {
        unless_absent(py, files::whole(py, &path).and_then(|data| lines(&data)))
    }

    #[pyfunction]
    fn deleted_ids(py: Python<'_>, path: PathBuf) -> PyResult<HashSet<Text>> {
        Ok((*deleted(py, &path)?).clone())
    }

    // Returns: The ids of the conversations in Trash, as the store under ``root`` has them, and of those deleted
    //   permanently.
    #[pyfunction]
    fn hidden_ids(py: Python<'_>, root: PathBuf, path: PathBuf) -> PyResult<HashSet<Text>> {
        let mut out = crate::record::conversations::trashed(py, &root)?;
        out.extend(deleted(py, &path)?.iter().cloned());
        Ok(out)
    }

    #[pymodule_export]
    const DAYS_MIN: i64 = super::DAYS_MIN;
    #[pymodule_export]
    const DAYS_MAX: i64 = super::DAYS_MAX;

    #[pyfunction]
    fn days_of(v: Bound<'_, PyAny>) -> PyResult<i64> {
        days(&v)
    }

    // Returns: The settings in force, ``out`` being those nothing is saved of, from ``saved``, what the store has.
    #[pyfunction]
    fn settings_of<'py>(
        saved: Bound<'py, PyAny>,
        out: Bound<'py, PyDict>,
    ) -> PyResult<Bound<'py, PyDict>> {
        let py = out.py();
        let Some(saved) = data::as_dict(&saved) else {
            return Ok(out);
        };
        let is_on = |key: &str| -> PyResult<Option<bool>> {
            Ok(saved
                .get_item(key)?
                .and_then(|v| v.cast::<PyBool>().ok().map(|b| b.is_true())))
        };
        if let Some(asks) = is_on("ask_before_delete")? {
            out.set_item("ask_before_delete", asks)?;
        }
        // (A number that cannot be used also turns the cleanup off: a damaged file never deletes.)
        let said = saved.get_item("auto_cleanup_days")?.map(|v| days(&v));
        let is_bad = match said {
            None => false,
            Some(Ok(n)) => {
                out.set_item("auto_cleanup_days", n)?;
                false
            }
            Some(Err(e)) if e.is_instance_of::<PyValueError>(py) => true,
            Some(Err(e)) => return Err(e),
        };
        if let Some(cleans) = is_on("auto_cleanup")? {
            out.set_item("auto_cleanup", cleans && !is_bad)?;
        }
        Ok(out)
    }

    // Returns: The changes in ``body`` that are of these settings, each checked. Errors: TrashError.
    #[pyfunction]
    fn validate_changes<'py>(body: Bound<'py, PyDict>) -> PyResult<Bound<'py, PyDict>> {
        let out = PyDict::new(body.py());
        for key in ["ask_before_delete", "auto_cleanup"] {
            if let Some(value) = body.get_item(key)? {
                if !value.is_instance_of::<PyBool>() {
                    return Err(refused(&format!("{key} must be true or false.")));
                }
                out.set_item(key, value)?;
            }
        }
        if let Some(value) = body.get_item("auto_cleanup_days")? {
            out.set_item("auto_cleanup_days", days(&value)?)?;
        }
        Ok(out)
    }

    #[pyfunction]
    fn blockers<'py>(
        py: Python<'py>,
        rows: Vec<Bound<'py, PyDict>>,
        turn_running: bool,
        all_rows: Option<Vec<Bound<'py, PyDict>>>,
    ) -> PyResult<Vec<Bound<'py, PyDict>>> {
        let mut out = vec![];
        if turn_running {
            out.push(TURN.of(py, &Text::default())?);
        }
        let all = all_rows
            .as_ref()
            .filter(|all| !all.is_empty())
            .unwrap_or(&rows);
        for row in &rows {
            let id = data::text_at(row, "run_id")?;
            let resumed = |id: &Text| {
                for other in all {
                    if data::text_at(other, "resumed_from")? == *id {
                        return Ok(true);
                    }
                }
                Ok(false)
            };
            if let Some(reason) = stops(row, &id, resumed)? {
                out.push(reason.of(py, &id)?);
            }
        }
        Ok(out)
    }
}
