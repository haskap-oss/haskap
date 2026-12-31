// harness/platform/shared/native/src/subscription/search_cap.rs
// Purpose: Counts the web searches each session starts, keeps a limit where one is given, and records a search
//   stopped at it (harness/subscription/search_cap.py says how each runtime is held to it).
// Used by: harness/subscription/search_cap.py, through harness/platform/shared/native/src/lib.rs;
//   subscription/claude_runtime.rs, codex_runtime.rs, copilot_runtime.rs, kimi_runtime.rs.

use std::collections::{HashMap, HashSet};

use pyo3::exceptions::{PyTypeError, PyValueError};
use pyo3::prelude::*;
use pyo3::types::{PyDict, PyInt};

use crate::data::{Any, Dict, dict, int, is, text};
use crate::py::{Text, get};
use crate::subscription::classify::near;
use crate::subscription::{dict_at, is_flag};

pub const CODE: &str = "haskapSearchLimit";
// What a runtime is told when Haskap refuses a search it asked to run.
const REFUSED_NOTE: &str = "No web search is left for this task: this search was not run. Do not search again; \
                            finish with what you already have.";

// Strict search limits: a search the runtime ran without asking Haskap's hook, which it was set to ask; the turn is
// stopped there and the session's search turned off for its later turns.
pub const GATE_MESSAGE: &str = "stopped at a web search the runtime ran without asking Haskap's search hook (the \
                                hook failed open); its results were not used, and search is off for the rest of \
                                this session";

// Returns: The failure text for a turn stopped at the allowance ``cap``.
#[pyfunction]
pub fn message(cap: &Any<'_>) -> String {
    format!(
        "stopped at the search allowance of {cap}: a search past it was started and stopped; its results were not \
         used"
    )
}

// Returns: What a runtime is told of a refused search: none left, or (a call listing more queries than are left)
//   how many queries it may still list.
#[pyfunction]
fn refused_note(left: Option<i64>) -> String {
    match left {
        None | Some(0) => REFUSED_NOTE.into(),
        Some(left) => format!(
            "This search listed more queries than this task has web searches left ({left}): it was not run. \
             Search again with at most {left} quer{}, or finish with what you already have.",
            if left == 1 { "y" } else { "ies" }
        ),
    }
}

// Returns: The record's words for one search stopped at the allowance.
// Inputs: ``refused`` (the runtime's own cap did not run it) and ``asked`` (Haskap refused when the runtime asked)
//   mean nothing was sent; otherwise Haskap's interrupt stopped it and it may have been sent. ``run``: the run's
//   shared searches were used up. ``gate``: the runtime ran it without asking the hook.
#[pyfunction]
#[pyo3(signature = (cap, *, refused = false, run = false, asked = false, gate = false))]
fn reason(cap: &Any<'_>, refused: bool, run: bool, asked: bool, gate: bool) -> PyResult<String> {
    if gate {
        return Ok(
            "run without asking Haskap's search hook, which strict search limits require: Haskap stopped the turn \
             when the search started, so it gave no results; the runtime may already have sent it"
                .into(),
        );
    }
    let over = if run {
        "over this run's search limit: ".to_owned()
    } else {
        let more = if cap.eq(1)? { "" } else { "es" };
        format!("over this call's search allowance ({cap} search{more}): ")
    };
    Ok(over
        + if asked {
            "Haskap refused it when the runtime asked to run it, so it was not sent"
        } else if refused {
            "the runtime's own search cap did not run it, so it was not sent"
        } else {
            "Haskap stopped the turn when the search started, so it gave no results; the runtime may already have \
             sent it"
        })
}

// Returns: A session's search cap as given: a positive whole number, else None (no cap). True (a grant without a
//   limit) is no cap, never one search.
#[pyfunction]
fn cap_of<'py>(value: &Any<'py>) -> PyResult<Option<Any<'py>>> {
    let py = value.py();
    if value.is_none() || is_flag(value) {
        return Ok(None);
    }
    match py.get_type::<PyInt>().call1((value,)) {
        Ok(n) => Ok(if n.gt(0)? { Some(n) } else { None }),
        Err(e) if e.is_instance_of::<PyTypeError>(py) || e.is_instance_of::<PyValueError>(py) => {
            Ok(None)
        }
        Err(e) => Err(e),
    }
}

// The searches one session may start (``cap``; None: no session cap) and how many it started and had stopped.
#[pyclass]
pub struct Allowance {
    #[pyo3(get, set)]
    cap: Option<Py<PyAny>>,
    // The run's shared searches (anything with ``take()``, ``left`` and ``token``; None: the cap alone).
    #[pyo3(get, set)]
    budget: Option<Py<PyAny>>,
    // The dispatch decision for each search (harness.runtime.dispatch_gate, set by the session): a callable
    // answering why a search may not be sent now ("" when it may), asked before every one, so a permission revoked
    // for the run stops the next search of a session that was granted it. ``refusal``: its last answer.
    #[pyo3(get, set)]
    gate: Option<Py<PyAny>>,
    #[pyo3(get, set)]
    refusal: Py<PyAny>,
    #[pyo3(get, set)]
    started: i64,
    #[pyo3(get, set)]
    stopped: i64,
    // Why the last search past it was stopped: "session" (this session's cap), "run" (the run's shared searches
    // were used up) or "gate".
    #[pyo3(get)]
    why: &'static str,
    // The searches (by the runtime's call id) taken from ``budget``.
    #[pyo3(get)]
    taken: HashSet<Text>,
    // A call that counted as more than one search (its listed queries).
    #[pyo3(get)]
    counts: HashMap<Text, i64>,
}

// Returns: ``held`` as Python's, when it is there.
fn held<'py>(py: Python<'py>, held: &Option<Py<PyAny>>) -> Option<Any<'py>> {
    held.as_ref().map(|one| one.bind(py).clone())
}

// (Python is never called while the allowance is borrowed: a budget waits for its lock, and another thread may ask
// this allowance meanwhile.)
impl Allowance {
    fn refused(this: &Bound<'_, Self>, why: &'static str) -> bool {
        let mut me = this.borrow_mut();
        me.stopped += 1;
        me.why = why;
        false
    }

    // Decides whether one search call about to start, of ``n`` searches, is within the allowance (``start``).
    pub fn allows(this: &Bound<'_, Self>, call_id: &Text, n: i64) -> PyResult<bool> {
        let py = this.py();
        let n = n.max(1);
        let gate = held(py, &this.borrow().gate);
        if let Some(gate) = gate {
            let why = gate.call0()?;
            if why.is_truthy()? {
                this.borrow_mut().refusal = why.unbind();
                return Ok(Self::refused(this, "gate"));
            }
        }
        let (cap, budget, started) = {
            let me = this.borrow();
            (held(py, &me.cap), held(py, &me.budget), me.started)
        };
        if let Some(cap) = cap
            && cap.lt(started.saturating_add(n))?
        {
            return Ok(Self::refused(this, "session"));
        }
        if let Some(budget) = &budget {
            let took = if n > 1 {
                budget.call_method1("take", (n,))?
            } else {
                budget.call_method0("take")?
            };
            if !took.is_truthy()? {
                return Ok(Self::refused(this, "run"));
            }
        }
        let mut me = this.borrow_mut();
        me.started = me.started.saturating_add(n);
        if !call_id.is("") {
            if budget.is_some() {
                me.taken.insert(call_id.clone());
            }
            if n > 1 {
                me.counts.insert(call_id.clone(), n);
            }
        }
        Ok(true)
    }

    // Returns: The run's searches left: None when it keeps none, Some(None) when they have no limit.
    fn run_left(this: &Bound<'_, Self>) -> PyResult<Option<Option<i64>>> {
        let py = this.py();
        let Some(budget) = held(py, &this.borrow().budget) else {
            return Ok(None);
        };
        let left = budget.getattr("left")?;
        if left.is_none() {
            return Ok(Some(None));
        }
        let left = py.get_type::<PyInt>().call1((left,))?;
        Ok(Some(Some(near(&left)?.max(0))))
    }
}

#[pymethods]
impl Allowance {
    // An allowance of ``cap`` searches, with an optional shared ``budget`` and ``gate``.
    #[new]
    #[pyo3(signature = (cap, budget = None, gate = None))]
    fn new(cap: &Any<'_>, budget: Option<Py<PyAny>>, gate: Option<Py<PyAny>>) -> PyResult<Self> {
        Ok(Allowance {
            cap: cap_of(cap)?.map(Bound::unbind),
            budget,
            gate,
            refusal: crate::subscription::word(cap.py(), "").unbind(),
            started: 0,
            stopped: 0,
            why: "",
            taken: HashSet::new(),
            counts: HashMap::new(),
        })
    }

    // Decides whether one search call about to start is within the allowance.
    // Inputs: ``n`` is the searches the one call sends (Codex's standalone search lists queries, each a search):
    //   all fit or none.
    // Returns: True when allowed (counted, and taken from the budget); False when the gate refuses, the session cap
    //   or the run's budget would be passed. A refusal sets ``why`` (``gate``, ``session`` or ``run``) and counts
    //   one in ``stopped``.
    // Side effects: Calls ``gate``; takes from ``budget``.
    #[pyo3(name = "start", signature = (call_id = Text::default(), n = 1))]
    fn start(this: &Bound<'_, Self>, call_id: Text, n: i64) -> PyResult<bool> {
        Self::allows(this, &call_id, n)
    }

    // Returns: What the runtime is told of a search refused here: the dispatch decision's reason, or that none (or
    //   only ``left``) is left.
    #[pyo3(signature = (left = None))]
    pub fn note(&self, py: Python<'_>, left: Option<i64>) -> PyResult<Text> {
        let refusal = self.refusal.bind(py);
        if self.why == "gate" && refusal.is_truthy()? {
            let mut out = Text::from("This search was not run: ");
            out.push(crate::data::string(refusal)?);
            out.push(" Do not search again; finish with what you already have.");
            return Ok(out);
        }
        Ok(refused_note(left).into())
    }

    // Returns: How many more searches it may start: the lower of the session's and the run's remaining; None when
    //   neither is kept here.
    pub fn left(this: &Bound<'_, Self>) -> PyResult<Option<i64>> {
        let (cap, started) = {
            let me = this.borrow();
            (held(this.py(), &me.cap), me.started)
        };
        let own = match cap {
            Some(cap) => Some(near(&cap.sub(started)?)?.max(0)),
            None => None,
        };
        Ok(match (own, Self::run_left(this)?.flatten()) {
            (Some(own), Some(run)) => Some(own.min(run)),
            (own, run) => own.or(run),
        })
    }

    // Marks ``item`` (a search this session ran) with the budget's token when it was taken from the budget, and
    // with ``searches`` when the call counted as several of the run's searches.
    // Returns: ``item``, changed in place.
    #[pyo3(signature = (item, call_id = Text::default()))]
    pub fn stamp<'py>(
        this: &Bound<'py, Self>,
        item: Dict<'py>,
        call_id: Text,
    ) -> PyResult<Dict<'py>> {
        let id = if call_id.is("") {
            text(&get(&item, "id")?)?
        } else {
            call_id
        };
        let (budget, taken, count) = {
            let me = this.borrow();
            (
                held(this.py(), &me.budget),
                !id.is("") && me.taken.contains(&id),
                me.counts.get(&id).copied(),
            )
        };
        if let Some(budget) = budget.filter(|_| taken) {
            let token = match budget.getattr_opt("token")? {
                Some(token) => text(&token)?,
                None => Text::default(),
            };
            item.set_item("budget", token)?;
        }
        if let Some(count) = count {
            item.set_item("searches", count)?;
        }
        Ok(item)
    }

    // Returns: The allowance as recorded: cap, started, stopped and, with a shared budget, ``run_left``.
    pub fn view<'py>(this: &Bound<'py, Self>) -> PyResult<Dict<'py>> {
        let out = {
            let me = this.borrow();
            dict!(this.py(), {"cap" => &me.cap, "started" => me.started, "stopped" => me.stopped})
        };
        if let Some(left) = Self::run_left(this)? {
            out.set_item("run_left", left)?;
        }
        Ok(out)
    }
}

impl Allowance {
    // Returns: Whether the last search it stopped was past the run's shared searches.
    pub fn stopped_by_run(&self) -> bool {
        self.why == "run"
    }
}

// How a search was stopped (see reason).
#[derive(Clone, Copy, Default)]
pub struct Stopped {
    pub refused: bool,
    pub run: bool,
    pub asked: bool,
    pub gate: bool,
}

// Returns: The record of a search stopped at the allowance: a failed ``webSearch`` item with its query, no results,
//   the ``reason`` text and code ``CODE``; ``sent`` is False when it was refused before it ran (``refused`` or
//   ``asked``), else "unknown".
pub fn stopped_item<'py>(
    started: &Any<'py>,
    cap: &Any<'py>,
    tool: &Any<'py>,
    how: Stopped,
) -> PyResult<Dict<'py>> {
    let py = started.py();
    let Stopped {
        refused,
        run,
        asked,
        gate,
    } = how;
    let error = dict!(py, {
        "message" => reason(cap, refused, run, asked, gate)?, "codexErrorInfo" => CODE, "code" => CODE,
    });
    let item = dict!(py, {
        "type" => "webSearch", "id" => text(&get(started, "id")?)?, "query" => text(&get(started, "query")?)?,
        "action" => py.None(), "results" => py.None(), "status" => "failed",
    });
    if refused || asked {
        item.set_item("sent", false)?;
    } else {
        item.set_item("sent", "unknown")?;
    }
    item.set_item("error", error)?;
    if tool.is_truthy()? {
        item.set_item("tool", tool)?;
    }
    if let Some(arguments) = dict_at(started, "arguments")? {
        item.set_item("arguments", arguments)?;
    }
    Ok(item)
}

#[pyfunction]
#[pyo3(signature = (started, cap, *, tool = None, refused = false, run = false, asked = false, gate = false))]
fn limit_item<'py>(
    started: &Any<'py>,
    cap: &Any<'py>,
    tool: Option<&Any<'py>>,
    refused: bool,
    run: bool,
    asked: bool,
    gate: bool,
) -> PyResult<Dict<'py>> {
    let none = started.py().None().into_bound(started.py());
    let how = Stopped {
        refused,
        run,
        asked,
        gate,
    };
    stopped_item(started, cap, tool.unwrap_or(&none), how)
}

// Returns: Whether ``item`` is a search record stopped at the allowance (carries ``CODE``).
#[pyfunction]
fn is_limit(item: &Any<'_>) -> PyResult<bool> {
    let Ok(item) = item.cast::<PyDict>() else {
        return Ok(false);
    };
    if !is(&get(item, "type")?, "webSearch") {
        return Ok(false);
    }
    let Some(error) = dict_at(item, "error")? else {
        return Ok(false);
    };
    Ok(is(&get(&error, "codexErrorInfo")?, CODE) || is(&get(&error, "code")?, CODE))
}

// Returns: ``int(cap or 0)``, the cap a stopped search's record names.
pub fn whole_cap<'py>(allowance: &Bound<'py, Allowance>) -> PyResult<Any<'py>> {
    let py = allowance.py();
    let cap = held(py, &allowance.borrow().cap);
    int(&cap.unwrap_or_else(|| py.None().into_bound(py)), 0)
}

// What harness/subscription/search_cap.py calls.
#[pymodule(name = "search_cap")]
pub mod part {
    #[pymodule_export]
    const CODE: &str = super::CODE;
    #[pymodule_export]
    const GATE_MESSAGE: &str = super::GATE_MESSAGE;
    #[pymodule_export]
    const REFUSED_NOTE: &str = super::REFUSED_NOTE;
    #[pymodule_export]
    use super::{Allowance, cap_of, is_limit, limit_item, message, reason, refused_note};
}
