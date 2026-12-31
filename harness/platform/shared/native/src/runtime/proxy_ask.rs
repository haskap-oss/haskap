// harness/platform/shared/native/src/runtime/proxy_ask.rs
// Purpose: One request at Haskap's model proxy, from its arrival to its record, as every kind of request goes
//   through it: whose grant it is, whether that may send now, how it is refused (recorded first, then answered),
//   what it takes of the run's limits and gives back when it is not sent, and what a paid one is held at, charged
//   and answered with. What was taken is given back however the request ends (Ask::finish).
// Used by: runtime/proxy_answer.rs, runtime/proxy_media.rs, runtime/proxy_request.rs, providers/key_search.rs.

use std::cell::RefCell;
use std::time::{Duration, Instant};

use pyo3::IntoPyObjectExt;
use pyo3::exceptions::{PyException, PyOSError};
use pyo3::prelude::*;
use pyo3::types::{PyBytes, PyDict, PyList, PyString};

use crate::data::{Any, Dict, call, dict, int, is, items_at, quiet, string};
use crate::py::{Text, get, joined};
use crate::runtime::proxy::{Body, Raw, written};
use crate::runtime::proxy_state::{counted, monotonic, token_hex};

pub const PROXY: &str = "harness.runtime.proxy";
pub const GATE: &str = "harness.runtime.dispatch_gate";
pub const LIMIT: &str = "harness.subscription.request_limit";
pub const DAY: &str = "harness.runtime.key_spend_cap";
pub const SEARCHES: &str = "harness.entries.search_service";

// Error statuses the providers document as refusing a request before any work (proxy.NOT_PROCESSED): free.
const NOT_PROCESSED: [i64; 8] = [400, 401, 403, 404, 413, 422, 429, 529];

pub fn unprocessed(status: i64) -> bool {
    NOT_PROCESSED.contains(&status)
}

// Why a request goes no further: refused with a status and a reason, or an error of Python's.
pub enum Stop {
    Refused(u16, Text),
    Raised(PyErr),
}

pub type Flow<T> = Result<T, Stop>;

impl From<PyErr> for Stop {
    fn from(e: PyErr) -> Self {
        Stop::Raised(e)
    }
}

pub fn refuse<T>(status: u16, why: impl Into<Text>) -> Flow<T> {
    Err(Stop::Refused(status, why.into()))
}

// Refuses with ``why`` unless it is nothing.
pub fn unless(status: u16, why: Text) -> Flow<()> {
    if why.is_empty() {
        Ok(())
    } else {
        Err(Stop::Refused(status, why))
    }
}

// Text of the parts given, one after the other.
macro_rules! say {
    ($($part:expr),+ $(,)?) => {
        crate::py::joined(&[$(&$part),+])
    };
}
pub(crate) use say;

// How a request that was to be sent failed.
pub enum Lost {
    // Refused by the connection's switch as its bytes were to go: not sent. The switch could not be read, or not.
    NotSent { unknown: bool },
    // No answer came: it may have been processed.
    Unanswered,
}

// Returns: What ``e`` says of a request that was to be sent. Errors: ``e`` itself, for any other error.
pub fn lost(py: Python<'_>, e: &PyErr) -> PyResult<Lost> {
    let of = |module: &str, class: &str| {
        let class = py.import(module)?.getattr(class)?;
        PyResult::Ok(e.matches(py, class)?)
    };
    let gate = "harness.runtime.switchgate";
    if of(gate, "Unknown")? {
        Ok(Lost::NotSent { unknown: true })
    } else if of(gate, "Refused")? {
        Ok(Lost::NotSent { unknown: false })
    } else if e.is_instance_of::<PyOSError>(py) || of("http.client", "HTTPException")? {
        // (urllib's URLError is an OSError.)
        Ok(Lost::Unanswered)
    } else {
        Err(e.clone_ref(py))
    }
}

// Returns: ``str(e)``.
pub fn words_of(py: Python<'_>, e: &PyErr) -> PyResult<Text> {
    string(e.value(py).as_any())
}

// Returns: What ``got`` holds, None when it is an error of class ``class`` of ``module``. Errors: Any other.
pub fn unless_raised<T>(
    py: Python<'_>,
    got: PyResult<T>,
    module: &str,
    class: &str,
) -> PyResult<Result<T, PyErr>> {
    match got {
        Ok(v) => Ok(Ok(v)),
        Err(e) if e.matches(py, py.import(module)?.getattr(class)?)? => Ok(Err(e)),
        Err(e) => Err(e),
    }
}

pub fn flag(of: &Any<'_>, name: &str) -> PyResult<bool> {
    of.getattr(name)?.is_truthy()
}

pub fn text_of(of: &Any<'_>, name: &str) -> PyResult<Text> {
    let value = of.getattr(name)?;
    crate::data::text(&value)
}

// Returns: ``round(usd, places)``, None for None.
pub fn rounded<'py>(usd: &Any<'py>, places: i32) -> PyResult<Any<'py>> {
    if usd.is_none() {
        Ok(usd.clone())
    } else {
        usd.call_method1("__round__", (places,))
    }
}

// Returns: Whether a cost is more than what was reserved for it.
pub fn past(spent: &Any<'_>, reserved: &Any<'_>) -> PyResult<bool> {
    Ok(!reserved.is_none() && spent.gt(reserved.add(1e-9)?)?)
}

pub fn dollars<'py>(py: Python<'py>, usd: f64) -> PyResult<Any<'py>> {
    Ok(usd.into_pyobject(py)?.into_any())
}

pub fn none(py: Python<'_>) -> Any<'_> {
    py.None().into_bound(py)
}

// Returns: ``int(held.get(key) or 0)``.
pub fn number<'py>(held: &Any<'py>, key: &str) -> PyResult<Any<'py>> {
    int(&get(held, key)?, 0)
}

// Returns: {"error": {"message": why}} as it is sent.
pub fn error_body<'py>(py: Python<'py>, why: &Text) -> PyResult<Raw<'py>> {
    written(dict!(py, {"error" => dict!(py, {"message" => why})}).as_any())
}

// Returns: The request's Content-Length as a byte count: 0 when it is missing, no number or negative.
#[pyfunction]
pub fn content_length<'py>(headers: &Any<'py>) -> PyResult<Any<'py>> {
    let py = headers.py();
    let zero = || PyResult::Ok(0i64.into_pyobject(py)?.into_any());
    match int(&get(headers, "Content-Length")?, 0) {
        Ok(n) if n.lt(0)? => zero(),
        Err(e) if e.is_instance_of::<pyo3::exceptions::PyValueError>(py) => zero(),
        got => got,
    }
}

// Lets an error of the connection to a client that has gone pass.
pub fn if_there(py: Python<'_>, told: PyResult<()>) -> PyResult<()> {
    match told {
        Err(e) if e.is_instance_of::<PyOSError>(py) => Ok(()),
        told => told,
    }
}

// Writes the head of an answer: its status, and ``headers`` in their order (one that is None is left out).
pub fn head(handler: &Any<'_>, status: &Any<'_>, headers: &[(&str, Any<'_>)]) -> PyResult<()> {
    handler.call_method1("send_response", (status,))?;
    for (name, value) in headers {
        if !value.is_none() {
            handler.call_method1("send_header", (*name, value))?;
        }
    }
    handler.call_method0("end_headers")?;
    Ok(())
}

// Answers with ``body``, under ``headers`` and its length.
pub fn answer_with<'py>(
    handler: &Any<'py>,
    status: impl IntoPyObject<'py>,
    headers: &[(&str, Any<'py>)],
    body: &Raw<'py>,
) -> PyResult<()> {
    let py = handler.py();
    let length = body.as_bytes().len().to_string().into_pyobject(py)?;
    let mut headers = headers.to_vec();
    headers.push(("Content-Length", length.into_any()));
    head(handler, &status.into_bound_py_any(py)?, &headers)?;
    handler.getattr("wfile")?.call_method1("write", (body,))?;
    Ok(())
}

// Answers with ``body`` of type ``kind``.
pub fn answer<'py>(
    handler: &Any<'py>,
    status: impl IntoPyObject<'py>,
    kind: Any<'py>,
    body: &Raw<'py>,
) -> PyResult<()> {
    answer_with(handler, status, &[("Content-Type", kind)], body)
}

pub fn json_kind(py: Python<'_>) -> Any<'_> {
    PyString::new(py, "application/json").into_any()
}

// Records ``call`` as refused, then answers the client with why. The record is written first: a client that has gone is
// told nothing.
#[pyfunction]
pub fn reject(handler: &Any<'_>, status: u16, why: Text, call: &Any<'_>) -> PyResult<()> {
    call.setattr("status", status)?;
    call.setattr("reason", &why)?;
    let state = handler.getattr("state")?;
    state.call_method1("record", (call,))?;
    let py = handler.py();
    let body = error_body(py, &why)?;
    if_there(py, answer(handler, status, json_kind(py), &body))
}

// Waits while ``grant`` is held (its entry paused).
// Returns: Why the request is refused after all, "" when it may go on.
#[pyfunction]
pub fn wait_while_held<'py>(state: &Any<'py>, grant: &Any<'py>) -> PyResult<Text> {
    let py = state.py();
    let refusal = || {
        state
            .call_method1("refusal_of", (grant,))?
            .extract::<Text>()
    };
    let module = py.import(PROXY)?;
    let longest: f64 = module.getattr("HOLD_MAX_S")?.extract()?;
    let pause: f64 = module.getattr("HOLD_POLL_S")?.extract()?;
    let deadline = monotonic(py)? + longest;
    while flag(grant, "held")? {
        let why = refusal()?;
        if !why.is_empty() {
            return Ok(why);
        }
        if monotonic(py)? >= deadline {
            return Ok("the entry stayed paused too long".into());
        }
        let pause = Duration::try_from_secs_f64(pause).unwrap_or_default();
        py.detach(|| std::thread::sleep(pause));
    }
    refusal()
}

// Returns: The hx- token a client presents, as its key in any of the headers its provider's clients use or as a key=
//   query (Gemini's), or None. (It is never sent on.)
#[pyfunction]
pub fn presented_token<'py>(handler: &Any<'py>) -> PyResult<Option<Any<'py>>> {
    let headers = handler.getattr("headers")?;
    for name in ["authorization", "x-api-key", "x-goog-api-key"] {
        let raw: Option<Text> = get(&headers, name)?.extract()?;
        let Some(raw) = raw else {
            continue;
        };
        let bytes = raw.as_ref();
        let bearer = b"bearer ";
        let value = match bytes.split_at_checked(bearer.len()) {
            Some((before, rest))
                if name == "authorization" && before.eq_ignore_ascii_case(bearer) =>
            {
                Text::part(rest)
            }
            _ => raw,
        };
        if value.starts_with("hx-") {
            return Ok(Some(value.into_pyobject(handler.py())?.into_any()));
        }
    }
    let path: Text = handler.getattr("path")?.extract()?;
    if let Some((_, query)) = path.cut_at(b'?') {
        let fields = call(handler.py(), "urllib.parse", "parse_qs", (query,))?;
        let keys = items_at(fields.cast::<PyDict>()?, "key")?;
        if let Some(key) = keys.into_iter().next()
            && key.extract::<Text>()?.starts_with("hx-")
        {
            return Ok(Some(key));
        }
    }
    Ok(None)
}

// Returns: ``held.get(key)`` of a dict.
pub fn get_from<'py>(held: &Any<'py>, key: &Any<'py>) -> PyResult<Any<'py>> {
    let found = held.cast::<PyDict>()?.get_item(key)?;
    Ok(found.unwrap_or_else(|| none(held.py())))
}

// Notes on ``call`` which of its entry's own steps the request (``said``: read, or its body) is of.
#[pyfunction]
pub fn follow<'py>(
    state: &Any<'py>,
    grant: &Any<'py>,
    call: &Any<'py>,
    protocol: &str,
    said: &Any<'py>,
) -> PyResult<()> {
    let py = state.py();
    let asks = get_from(&state.getattr("step_asks")?, &grant.getattr("grant_id")?)?;
    if !asks.is_truthy()? {
        return Ok(());
    }
    let text = crate::data::call(
        py,
        "harness.entries.steering",
        "instructions",
        (protocol, said),
    )?;
    let steps = PyList::empty(py);
    for ask in asks.try_iter()? {
        let (step, pattern) = ask?.extract::<(Any<'py>, Any<'py>)>()?;
        if pattern.call_method1("search", (&text,))?.is_truthy()? {
            steps.append(step)?;
            break;
        }
    }
    call.setattr("own_steps", steps)
}

// What a paid request is held at until its cost is known, and in what it is reserved.
pub struct Hold<'py> {
    // The most it may cost: what the day's cap on keys is asked for.
    pub worst: Any<'py>,
    // The same as the ledger reserves it: a sum, and an output limit it may lower at a rate for each token.
    pub input_usd: Any<'py>,
    pub output_rate: Any<'py>,
    pub requested: Any<'py>,
    pub minimum: Any<'py>,
    // Whether that is what it is expected to cost, as the day's cap says it (key_spend_cap.refusal).
    pub estimate: bool,
    // Whether its row names only what the ledger reserved (None without one), not its worst case.
    pub reserved_only: bool,
    // How many places its amounts are recorded to.
    pub places: i32,
}

impl<'py> Hold<'py> {
    // A request held at ``worst``, whatever it answers.
    pub fn at(worst: Any<'py>) -> PyResult<Self> {
        let py = worst.py();
        let one = 1i64.into_pyobject(py)?.into_any();
        Ok(Hold {
            input_usd: worst.clone(),
            worst,
            output_rate: dollars(py, 0.0)?,
            requested: one.clone(),
            minimum: one,
            estimate: false,
            reserved_only: false,
            places: 6,
        })
    }

    // The same to nine places: one that costs often less than a millionth of a dollar.
    pub fn small(worst: Any<'py>) -> PyResult<Self> {
        Ok(Hold {
            estimate: true,
            places: 9,
            ..Hold::at(worst)?
        })
    }
}

// What was held for a request.
pub struct Held<'py> {
    pub worst: Any<'py>,
    // The output limit its reservation covers.
    pub limit: Any<'py>,
    // What the ledger reserved (None without a ledger).
    pub reserved: Any<'py>,
    places: i32,
}

// A request being handled.
pub struct Ask<'py> {
    pub py: Python<'py>,
    pub handler: Any<'py>,
    pub state: Any<'py>,
    // The path it came on, and that without its query.
    pub path: Text,
    pub route: Text,
    pub given: Option<Any<'py>>,
    record: Option<Any<'py>>,
    // The steering notes it takes with it: the mailbox they are from, and the notes.
    notes: Option<(Any<'py>, Any<'py>)>,
    // The run's searches a web search its provider runs itself took (search_service.admit_hosted).
    pub searches: Option<Any<'py>>,
    // Whether its input is held against the task's token limit.
    pub holds_tokens: bool,
    pub admitted: bool,
    // Its hold under the day's cap on keys, until it is settled (key_spend_cap.hold).
    day: RefCell<Option<Py<PyAny>>>,
}

impl<'py> Ask<'py> {
    pub fn new(handler: &Any<'py>) -> PyResult<Self> {
        let state = handler.getattr("state")?;
        let path: Text = handler.getattr("path")?.extract()?;
        Ok(Ask {
            py: handler.py(),
            handler: handler.clone(),
            state,
            route: path.before("?"),
            path,
            given: None,
            record: None,
            notes: None,
            searches: None,
            holds_tokens: false,
            admitted: false,
            day: RefCell::default(),
        })
    }

    // One whose grant and record were made elsewhere (the Realtime API's).
    pub fn of(handler: &Any<'py>, grant: Any<'py>, call: Any<'py>) -> PyResult<Self> {
        let mut ask = Ask::new(handler)?;
        ask.given = Some(grant);
        ask.record = Some(call);
        Ok(ask)
    }

    // Reads whose grant it is on.
    pub fn whose(&mut self) -> PyResult<()> {
        if let Some(token) = presented_token(&self.handler)? {
            let grant = self.state.call_method1("grant_for", (token,))?;
            self.given = Some(grant).filter(|g| !g.is_none());
        }
        Ok(())
    }

    // Returns: Its grant (one that has none is refused before this is asked: admit).
    pub fn grant(&self) -> &Any<'py> {
        self.given
            .as_ref()
            .expect("an admitted request has a grant")
    }

    // Returns: Its record.
    pub fn call(&self) -> &Any<'py> {
        self.record
            .as_ref()
            .expect("a request is recorded from its start")
    }

    pub fn set(&self, name: &str, value: impl IntoPyObject<'py>) -> PyResult<()> {
        self.call().setattr(name, value)
    }

    // Starts its record, as a request to ``provider``.
    pub fn start(&mut self, provider: impl IntoPyObject<'py>) -> PyResult<()> {
        let py = self.py;
        let fields = dict!(py, {"provider" => provider, "route" => &self.route, "status" => 0});
        for (name, unknown) in [
            ("grant_id", Some("<none>")),
            ("role", Some("<unknown>")),
            ("builder_id", None),
        ] {
            match &self.given {
                Some(grant) => fields.set_item(name, grant.getattr(name)?)?,
                None => fields.set_item(name, unknown)?,
            }
        }
        let call = py
            .import(PROXY)?
            .getattr("CallRecord")?
            .call((), Some(&fields))?;
        call.setattr("_t0", monotonic(py)?)?;
        self.record = Some(call);
        Ok(())
    }

    // Refuses it without a grant that may send now, waiting while its entry is paused.
    pub fn check_grant(&self) -> Flow<()> {
        let Some(grant) = &self.given else {
            return refuse(403, "no valid grant presented");
        };
        let mut why: Text = self.state.call_method1("refusal_of", (grant,))?.extract()?;
        if why.is_empty() && flag(grant, "held")? {
            why = wait_while_held(&self.state, grant)?;
        }
        unless(403, why)
    }

    // Refuses it past its step's spending cap; admitted, it counts there until it is recorded.
    pub fn check_cap(&mut self) -> Flow<()> {
        let why = self
            .state
            .call_method1("cap_admit", (self.grant(), self.call()))?;
        unless(400, why.extract()?)?;
        self.admitted = true;
        Ok(())
    }

    // Starts the record of a request ``provider`` is paid for, and refuses it without a grant that may send now or past
    // its step's cap.
    pub fn admit(&mut self, provider: impl IntoPyObject<'py>) -> Flow<()> {
        self.start(provider)?;
        self.check_grant()?;
        self.check_cap()
    }

    pub fn header(&self, name: &str) -> PyResult<Any<'py>> {
        get(&self.handler.getattr("headers")?, name)
    }

    // Reads what follows its head.
    pub fn read(&self) -> PyResult<Raw<'py>> {
        let length = content_length(&self.handler.getattr("headers")?)?;
        if !length.is_truthy()? {
            return Ok(PyBytes::new(self.py, b""));
        }
        let file = self.handler.getattr("rfile")?;
        Ok(file.call_method1("read", (length,))?.cast_into()?)
    }

    // Returns: The dispatch decision (harness.runtime.dispatch_gate) for its grant on ``route`` now. Errors:
    //   switchgate.Unknown when the connection's switch cannot be read.
    pub fn decide(
        &self,
        route: impl IntoPyObject<'py>,
        purpose: &Any<'py>,
        mode: &str,
    ) -> PyResult<Any<'py>> {
        let py = self.py;
        let named = dict!(py, {
            "purpose" => purpose, "auth" => self.grant().getattr("auth")?, "mode" => mode,
        });
        py.import(GATE)?
            .getattr("decide")?
            .call((route,), Some(&named))
    }

    // The same for a model's request, where a switch that cannot be read is its own answer.
    pub fn decision(&self, route: impl IntoPyObject<'py>) -> PyResult<Result<Any<'py>, PyErr>> {
        let model = PyString::new(self.py, "model").into_any();
        let got = self.decide(route, &model, "client");
        unless_raised(self.py, got, "harness.runtime.switchgate", "Unknown")
    }

    pub fn dropped(&self, route: &Any<'py>) -> PyResult<bool> {
        self.state.getattr("dropped")?.contains(route)
    }

    pub fn key(&self, route: &Any<'py>) -> PyResult<Any<'py>> {
        self.state.call_method1("upstream_key", (route,))
    }

    // Refuses it for a dispatch decision that is no: as turned off or disconnected, or with the decision's reason,
    // each noted as the call's failure.
    pub fn turned_down<T>(&self, adapter: &Any<'py>, decision: &Any<'py>) -> Flow<T> {
        let state: Text = decision.getattr("state")?.extract()?;
        if !state.is("on") {
            return self.turned_off(adapter, state.is("disconnected"));
        }
        let py = self.py;
        let reason: Text = decision.getattr("reason")?.extract()?;
        let kinds = py.import("harness.subscription.classify")?;
        let failure = kinds.getattr("Failure")?.call1((
            kinds.getattr("REFUSED")?,
            &reason,
            403,
            decision.getattr("code")?,
        ))?;
        self.note_failure(failure)?;
        refuse(403, say![reason.cut_end('.'), ". Not sent."])
    }

    // Refuses it on a connection turned off, or disconnected: this proxy's key for that one is dropped, where it was not
    // told (started from an older copy of the keys).
    pub fn turned_off<T>(&self, adapter: &Any<'py>, gone: bool) -> Flow<T> {
        let id = adapter.getattr("id")?;
        if gone {
            self.state.call_method1("drop_route", (&id,))?;
        }
        let chain = self.py.import("harness.providers.chain")?;
        let named = dict!(self.py, {"disconnected" => gone});
        let failure = chain
            .getattr("turned_off_failure")?
            .call((id,), Some(&named))?;
        self.note_failure(failure)?;
        let how = if gone { "disconnected" } else { "turned off" };
        refuse(
            403,
            say![
                text_of(adapter, "name")?,
                " was ",
                how,
                " in Model providers; not sent"
            ],
        )
    }

    pub fn note_failure(&self, failure: Any<'py>) -> PyResult<()> {
        let call_id = self.grant().getattr("call_id")?;
        self.state
            .call_method1("note_failure", (call_id, failure))?;
        Ok(())
    }

    // Returns: The run's ledger, None when its requests are only recorded.
    pub fn ledger(&self) -> PyResult<Option<Any<'py>>> {
        Ok(Some(self.state.getattr("ledger")?).filter(|l| !l.is_none()))
    }

    // ---- what it takes of the run's limits

    // Gives it its number, and counts it against the run's request limit.
    pub fn take_one(&self) -> Flow<()> {
        self.number()?;
        self.count_one()
    }

    pub fn number(&self) -> PyResult<()> {
        self.set("call_id", self.grant().getattr("call_id")?)?;
        self.set("request_id", format!("req-{}", token_hex(self.py, 6)?))
    }

    pub fn count_one(&self) -> Flow<()> {
        unless(400, self.count(&self.call().getattr("request_id")?)?)
    }

    // Counts request ``id`` against the run's request limit. Returns: Why it may not be sent, or "".
    pub fn count(&self, id: &Any<'py>) -> PyResult<Text> {
        let py = self.py;
        let note = dict!(py, {"note" => self.grant().getattr("note")?});
        let take = py.import(LIMIT)?.getattr("take_one")?;
        take.call((id,), Some(&note))?.extract()
    }

    pub fn uncount(&self) -> PyResult<()> {
        call(
            self.py,
            LIMIT,
            "untake",
            (self.call().getattr("request_id")?,),
        )?;
        Ok(())
    }

    // Tells the ledger what it cost: nothing where it was not sent, None where that is not known.
    pub fn tell_ledger(&self, cost: &Any<'py>) -> PyResult<()> {
        let (grant, call) = (self.grant(), self.call());
        let Some(ledger) = self.ledger()? else {
            return Ok(());
        };
        let ids = (grant.getattr("call_id")?, call.getattr("request_id")?);
        ledger.call_method1("request_done", (ids.0, ids.1, cost))?;
        Ok(())
    }

    // The same for a request that was answered, whose cost is one of its role's and its model's.
    pub fn charge_ledger(&self, cost: &Any<'py>) -> PyResult<()> {
        let (grant, call) = (self.grant(), self.call());
        let Some(ledger) = self.ledger()? else {
            return Ok(());
        };
        let of = (grant.getattr("role")?, call.getattr("model")?);
        let ids = (grant.getattr("call_id")?, call.getattr("request_id")?);
        ledger.call_method1("request_done", (ids.0, ids.1, cost, of.0, of.1))?;
        Ok(())
    }

    // Writes it to requests.jsonl, before it is sent: who asks, then ``what`` it is, what it is held at and why it is
    // refused.
    pub fn note_sent(&self, what: &Dict<'py>, bound: &Any<'py>, refused: &Text) -> PyResult<()> {
        let (grant, call) = (self.grant(), self.call());
        let row = dict!(self.py, {
            "request_id" => call.getattr("request_id")?, "call_id" => grant.getattr("call_id")?,
            "grant_id" => grant.getattr("grant_id")?, "role" => grant.getattr("role")?,
            "provider" => call.getattr("provider")?, "model" => call.getattr("model")?,
        });
        row.update(what.as_mapping())?;
        row.set_item("bound_usd", bound)?;
        row.set_item("refused", refused)?;
        self.state.call_method1("record_sent", (row,))?;
        Ok(())
    }

    // Holds it at ``worst``, the most it can cost (None: not known), under its step's cap and then the day's cap on keys,
    // each its check and its hold together; ``estimate`` as Hold's. Where only what other requests are held at is in the
    // way it waits for them, holding none of this file's or the proxy's locks. What it is held at is let go of as it is
    // settled or recorded, and whichever way it ends (finish).
    // Returns: Why it may not be sent, or "", and how many seconds this took.
    pub fn hold_caps(&self, worst: &Any<'py>, estimate: bool) -> PyResult<(Text, f64)> {
        let (py, from) = (self.py, Instant::now());
        let given_up = self.handler.getattr("_given_up")?;
        let usd = if worst.is_none() {
            0.0
        } else {
            worst.extract()?
        };
        let refused = loop {
            let got = self
                .state
                .call_method1("cap_hold", (self.call(), usd))?
                .extract::<Option<Text>>()?;
            if let Some(why) = got {
                break why;
            }
            let pause = py.import(PROXY)?.getattr("HOLD_POLL_S")?;
            self.state.call_method1("cap_wait", (pause,))?;
            let why: Text = given_up.call1((self.grant(),))?.extract()?;
            if !why.is_empty() {
                break why;
            }
        };
        if !refused.is_empty() {
            return Ok((refused, from.elapsed().as_secs_f64()));
        }
        let stop = call(py, "functools", "partial", (given_up, self.grant()))?;
        let got = call(py, DAY, "hold", (worst, estimate, stop))?;
        let (held, why) = got.extract::<(Any<'py>, Text)>()?;
        if held.is_truthy()? {
            self.day.replace(Some(held.unbind()));
        }
        Ok((why, from.elapsed().as_secs_f64()))
    }

    // Holds its worst case inside its caps and the run's spending limit, and writes it down as about to be
    // sent; refused when either has no room.
    // Inputs: what gives the fields its row has of its own, from the output limit it is given (None: refused);
    //   ``give_back`` gives back what it took of the run's request limit.
    pub fn hold(
        &self,
        hold: Hold<'py>,
        what: impl FnOnce(Option<&Any<'py>>) -> PyResult<Dict<'py>>,
        give_back: impl FnOnce() -> PyResult<()>,
    ) -> Flow<Held<'py>> {
        let py = self.py;
        let ledger = self.ledger()?;
        let (mut why, _) = self.hold_caps(&hold.worst, hold.estimate)?;
        let (mut limit, mut reserved) = (hold.requested.clone(), none(py));
        if let Some(ledger) = ledger.as_ref().filter(|_| why.is_empty()) {
            (limit, reserved, why, _) = self.reserve(ledger, &hold)?;
        }
        let bound = if reserved.is_none() && !hold.reserved_only {
            &hold.worst
        } else {
            &reserved
        };
        let limited = why.is_empty().then_some(&limit);
        self.note_sent(&what(limited)?, &rounded(bound, hold.places)?, &why)?;
        self.set("reserved_usd", rounded(&reserved, hold.places)?)?;
        let held = Held {
            worst: hold.worst,
            limit,
            reserved,
            places: hold.places,
        };
        if !why.is_empty() {
            self.settle_day(None)?;
            give_back()?;
            if let Some(ledger) = ledger {
                ledger.call_method1("refuse", (self.grant().getattr("call_id")?, &why))?;
            }
            return Err(Stop::Refused(400, why));
        }
        Ok(held)
    }

    // Reserves ``hold`` with the ledger. Returns: The output limit it covers, what was reserved, why it was not, and how
    //   long it waited.
    pub fn reserve(
        &self,
        ledger: &Any<'py>,
        hold: &Hold<'py>,
    ) -> PyResult<(Any<'py>, Any<'py>, Text, Any<'py>)> {
        let asked = dict!(self.py, {
            "call_id" => self.grant().getattr("call_id")?, "request_id" => self.call().getattr("request_id")?,
            "input_usd" => &hold.input_usd, "output_rate" => &hold.output_rate, "requested" => &hold.requested,
            "minimum" => &hold.minimum,
        });
        ledger
            .call_method("reserve_request", (), Some(&asked))?
            .extract()
    }

    // Counts ``spent`` in the day's spending on keys, in place of its hold where it has one; None: it was not sent.
    pub fn settle_day(&self, spent: Option<&Any<'py>>) -> PyResult<()> {
        match (self.day.take(), spent) {
            (Some(held), Some(spent)) => call(self.py, DAY, "settle", (held, spent))?,
            (Some(held), None) => call(self.py, DAY, "settle", (held, 0.0))?,
            (None, Some(spent)) => call(self.py, DAY, "add", (spent,))?,
            (None, None) => return Ok(()),
        };
        Ok(())
    }

    // ---- sending it

    // Sends ``body`` to ``provider`` through the handler's own _forward, on ``path`` when that is another than its own.
    // Returns: The answer's status, body (or the stream it is) and headers.
    pub fn forward(
        &self,
        path: Option<&Text>,
        provider: &Any<'py>,
        key: &Any<'py>,
        body: &Raw<'py>,
        named: &Dict<'py>,
    ) -> PyResult<(Any<'py>, Any<'py>, Any<'py>)> {
        let saved = self.handler.getattr("path")?;
        if let Some(path) = path {
            self.handler.setattr("path", path)?;
        }
        named.set_item("auth", self.grant().getattr("auth")?)?;
        let got = self
            .handler
            .call_method("_forward", (provider, key, body), Some(named));
        if path.is_some() {
            self.handler.setattr("path", saved)?;
        }
        got?.extract()
    }

    // The same for a held request, whose answer is read whole; what was held for one that was not sent is given back,
    // and one that was not answered is counted at ``worst``.
    pub fn send(
        &self,
        worst: &Any<'py>,
        path: Option<&Text>,
        provider: &Any<'py>,
        body: &Raw<'py>,
        named: &Dict<'py>,
    ) -> Flow<(Any<'py>, Raw<'py>, Any<'py>)> {
        let mut key = self.key(provider)?;
        if !key.is_truthy()? {
            key = PyString::new(self.py, "").into_any();
        }
        let got = self.forward(path, provider, &key, body, named);
        let (status, out, headers) = self.sent(worst, got)?;
        Ok((status, whole(&out)?, headers))
    }

    // Returns: What ``got`` holds; a held request that failed is refused as send says.
    pub fn sent<T>(&self, worst: &Any<'py>, got: PyResult<T>) -> Flow<T> {
        let py = self.py;
        let e = match got {
            Ok(got) => return Ok(got),
            Err(e) => e,
        };
        match lost(py, &e)? {
            Lost::NotSent { unknown } => {
                self.settle_day(None)?;
                self.uncount()?;
                self.tell_ledger(&dollars(py, 0.0)?)?;
                refuse(
                    if unknown { 503 } else { 403 },
                    say![words_of(py, &e)?, "; not sent"],
                )
            }
            Lost::Unanswered => {
                self.tell_ledger(&none(py))?;
                self.settle_day(Some(worst))?;
                refuse(502, say!["upstream unreachable: ", words_of(py, &e)?])
            }
        }
    }

    // Charges a held request ``spent``, records it and answers with ``out``.
    pub fn charge(&self, held: &Held<'py>, status: &Any<'py>, spent: &Any<'py>) -> PyResult<()> {
        self.set("status", status)?;
        self.set("calculated_usd", rounded(spent, held.places)?)?;
        self.set("exceeded", past(spent, &held.reserved)?)?;
        self.charge_ledger(spent)?;
        self.settle_day(Some(spent))?;
        self.record()
    }

    pub fn record(&self) -> PyResult<()> {
        self.state.call_method1("record", (self.call(),))?;
        Ok(())
    }

    pub fn answer(&self, status: &Any<'py>, kind: Any<'py>, out: &Raw<'py>) -> PyResult<()> {
        answer(&self.handler, status, kind, out)
    }

    // ---- its step's steering notes

    fn takes_notes(
        &mut self,
        mailbox: Any<'py>,
        taken: Any<'py>,
        again: &Any<'py>,
    ) -> PyResult<()> {
        let py = self.py;
        let rows = PyList::empty(py);
        for note in taken.try_iter()? {
            let note = note?;
            let (id, by) = (note.get_item("id")?, note.get_item("by")?);
            rows.append(dict!(py, {"note_id" => id, "by" => by, "again" => false}))?;
        }
        for id in again.try_iter()? {
            rows.append(dict!(py, {"note_id" => id?, "by" => "", "again" => true}))?;
        }
        self.set("steering", rows)?;
        self.notes = Some((mailbox, taken)).filter(|(_, taken)| taken.is_truthy().unwrap_or(false));
        Ok(())
    }

    // Records the notes it took as given: it was sent.
    pub fn gave_notes(&mut self) -> PyResult<()> {
        let Some((mailbox, taken)) = self.notes.take() else {
            return Ok(());
        };
        let how = dict!(self.py, {
            "via" => "proxy", "request_id" => self.call().getattr("request_id")?,
            "grant_id" => self.grant().getattr("grant_id")?,
        });
        mailbox.call_method("delivered", (taken,), Some(&how))?;
        Ok(())
    }

    // Notes which of its entry's own steps the request ``doc`` is of, and puts the notes of its step's mailbox into it.
    // The notes taken are its own until it is sent (gave_notes) or refused.
    // Returns: Whether ``doc`` was changed.
    pub fn steer_doc(&mut self, protocol: &str, doc: &Dict<'py>) -> PyResult<bool> {
        match self.mailbox(protocol, doc.as_any())? {
            Some(mailbox) => {
                let got = mailbox.call_method1("apply_doc", (protocol, doc))?;
                self.noted(mailbox, &got)
            }
            None => Ok(false),
        }
    }

    // The same for a body, which may be no JSON.
    pub fn steer(&mut self, protocol: &str, body: &mut Body<'py>) -> PyResult<()> {
        if let Some(doc) = body.object()? {
            // (An input that is one text is made a list to put a note after it, wherever one is.)
            let plain = ["openai_chat", "anthropic_messages"].contains(&protocol)
                || (protocol == "openai_responses"
                    && !get(&doc, "input")?.is_instance_of::<PyString>());
            if plain {
                return body.edit(|doc| self.steer_doc(protocol, doc));
            }
        }
        let raw = body.bytes()?;
        if let Some(mailbox) = self.mailbox(protocol, raw.as_any())? {
            let got = mailbox.call_method1("apply", (protocol, raw))?;
            if self.noted(mailbox, &got)? {
                *body = Body::new(got.get_item(0)?.cast_into().map_err(PyErr::from)?);
            }
        }
        Ok(())
    }

    // Notes which step ``said`` is of. Returns: The mailbox of its entry's step, where it has one.
    fn mailbox(&self, protocol: &str, said: &Any<'py>) -> PyResult<Option<Any<'py>>> {
        follow(&self.state, self.grant(), self.call(), protocol, said)?;
        let id = self.grant().getattr("grant_id")?;
        let mailbox = get_from(&self.state.getattr("steering")?, &id)?;
        Ok(Some(mailbox).filter(|m| !m.is_none()))
    }

    // Keeps what ``got`` (what the mailbox answered) took. Returns: Whether it changed the request.
    fn noted(&mut self, mailbox: Any<'py>, got: &Any<'py>) -> PyResult<bool> {
        let (taken, again) = (got.get_item(1)?, got.get_item(2)?);
        let changed = taken.is_truthy()? || again.is_truthy()?;
        self.takes_notes(mailbox, taken, &again)?;
        Ok(changed)
    }

    // ---- its end

    // Refuses it: its notes wait for the next request, the searches it took are given back unless it was sent, and it is
    // recorded and answered with why.
    pub fn reject(&mut self, status: u16, why: Text) -> PyResult<()> {
        let py = self.py;
        let call = self.call().clone();
        if let Some((mailbox, taken)) = self.notes.take() {
            mailbox.call_method1("give_back", (taken,))?;
            let kept = PyList::empty(py);
            for note in call.getattr("steering")?.try_iter()? {
                let note = note?;
                if get(&note, "again")?.is_truthy()? {
                    kept.append(note)?;
                }
            }
            call.setattr("steering", kept)?;
        }
        if let Some(searches) = &self.searches {
            call.setattr("status", status)?;
            call.setattr("reason", &why)?;
            let given = (&self.state, searches, &call, none(py));
            crate::data::call(py, SEARCHES, "settle_hosted", given)?;
        }
        reject(&self.handler, status, why, &call)
    }

    // Ends it however it went: a refusal is recorded and answered, and what it still holds is given back.
    pub fn finish(mut self, ended: Flow<()>) -> PyResult<()> {
        let py = self.py;
        quiet(py, self.settle_day(None))?;
        let ended = match ended {
            Ok(()) => Ok(()),
            Err(Stop::Raised(e)) => Err(e),
            Err(Stop::Refused(status, why)) => self.reject(status, why),
        };
        if let Some(call) = &self.record {
            if self.holds_tokens {
                // (Refused, unanswered, or answered with no tokens on record: nothing settled them.)
                let id = call.getattr("request_id")?;
                quiet(py, crate::data::call(py, LIMIT, "release_tokens", (id,)))?;
            }
            if let Some((mailbox, taken)) = self.notes.take() {
                // Ended before it was sent or refused: its notes wait for the next request.
                quiet(py, mailbox.call_method1("give_back", (taken,)))?;
            }
            if self.admitted {
                self.state.call_method1("cap_release", (call,))?;
            }
        }
        ended
    }
}

// Returns: An answer's body, a stream's read whole and closed.
pub fn whole<'py>(out: &Any<'py>) -> PyResult<Raw<'py>> {
    if let Ok(out) = out.cast::<PyBytes>() {
        return Ok(out.clone());
    }
    let read = out.call_method0("read");
    match out.call_method0("close") {
        Err(e) if !e.is_instance_of::<PyException>(out.py()) => return Err(e),
        _ => {}
    }
    Ok(read?.cast_into()?)
}

// Returns: The type an answer's headers name, or ``other``.
pub fn kind_in<'py>(headers: &Any<'py>, other: &str) -> PyResult<Any<'py>> {
    let named = if headers.is_none() {
        headers.clone()
    } else {
        get(headers, "Content-Type")?
    };
    crate::py::or(&named, other)
}

// Returns: A record's counts of ``prompt`` and ``output`` tokens.
pub fn tokens<'py>(prompt: &Any<'py>, output: &Any<'py>) -> PyResult<Dict<'py>> {
    counted(prompt.py(), prompt, 0, output)
}

// Returns: ``path`` without the key= a client put in its query (its grant), which is never sent on.
pub fn without_key(py: Python<'_>, path: &Text, blanks: bool) -> PyResult<Text> {
    let Some((bare, query)) = path.cut_at(b'?') else {
        return Ok(path.clone());
    };
    let urls = py.import("urllib.parse")?;
    let blanks = dict!(py, {"keep_blank_values" => blanks});
    let kept = PyList::empty(py);
    for field in urls
        .getattr("parse_qsl")?
        .call((query,), Some(&blanks))?
        .try_iter()?
    {
        let field = field?;
        if !is(&field.get_item(0)?, "key") {
            kept.append(field)?;
        }
    }
    let kept: Text = urls.getattr("urlencode")?.call1((kept,))?.extract()?;
    Ok(if kept.is_empty() {
        bare
    } else {
        joined(&[&bare, &"?", &kept])
    })
}
