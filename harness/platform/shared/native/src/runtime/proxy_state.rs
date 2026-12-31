// harness/platform/shared/native/src/runtime/proxy_state.rs
// Purpose: What Haskap's model proxy keeps while it runs: the grants it minted and what each may do, the spending
//   caps of a run's steps with the requests on their way under them, each call's failures and plan requests, the
//   connections its requests wait on, and its two logs. harness/runtime/proxy.py says what each is for.
//   Everything read and then written on it is done while the proxy's one lock is held (Held): two requests at once
//   cannot both take the last of a cap. The locks of this file are held for a moment only, never while Python runs.
// Used by: harness/runtime/proxy.py (class ProxyState), through harness/platform/shared/native/src/lib.rs.

use std::collections::{BTreeMap, HashMap, HashSet};
use std::io;
use std::path::PathBuf;
use std::sync::atomic::{AtomicU64, Ordering};
use std::sync::{Arc, Condvar, Mutex, MutexGuard, PoisonError};
use std::thread::ThreadId;
use std::time::{Duration, Instant};

use indexmap::IndexMap;
use pyo3::exceptions::{PyKeyError, PyOSError, PyTypeError, PyValueError};
use pyo3::prelude::*;
use pyo3::types::{PyDict, PyList, PyString, PyTuple};

use crate::data::{Any, Dict, call, dict, int, is, items, quiet, some, string, text};
use crate::files;
use crate::py::{Text, dumps, get};
use crate::record::added::Added;
use crate::runtime::flushed::Flushed;
use crate::sum::Sum;

const PROXY: &str = "harness.runtime.proxy";
// The rows that are no request of a grant's: a plan turn's tokens told at its end, and a search asked of Haskap.
const TURN_END: &str = "/rehost/turn-end";
const OWN_SEARCH: &str = "haskap-search";

// A step's spending cap, held by all its grants together.
#[derive(Clone)]
struct Cap {
    max_usd: Option<f64>,
    max_requests: Option<i64>,
    what: Text,
    place: Text,
    grants: HashSet<Text>,
}

#[derive(Default)]
struct Caps {
    of: HashMap<Text, Arc<Cap>>,
    // What a paid search's grant is held at until its request is on record.
    searches: IndexMap<Text, f64>,
    // The requests admitted and not on record yet, by the number of their admission: the grant, and the most it can
    // cost, once that is known (cap_hold).
    flying: BTreeMap<u64, (Text, f64)>,
}

// The requests in progress, by the thread that handles each, and the connection each waits on.
#[derive(Default)]
struct Waiting {
    busy: HashSet<ThreadId>,
    upstream: HashMap<ThreadId, Py<PyAny>>,
    stopping: bool,
}

// A log's open file.
#[derive(Clone, Copy)]
enum Log {
    Calls,
    Requests,
}

#[pyclass(subclass, frozen)]
pub struct State {
    caps: Mutex<Caps>,
    admissions: AtomicU64,
    // Each call's requests on a plan: how many were tried, and how many were sent.
    on_plan: Mutex<HashMap<Text, (i64, i64)>>,
    waiting: Mutex<Waiting>,
    settled: Condvar,
    // Told when a hold of ``caps`` is let go of.
    freed: Condvar,
    logs: Mutex<[Option<Arc<Added>>; 2]>,
    // How far requests.jsonl is flushed. (Its turn is never waited for while the proxy's lock is held.)
    sent: Flushed,
}

fn locked<T>(held: &Mutex<T>) -> MutexGuard<'_, T> {
    held.lock().unwrap_or_else(PoisonError::into_inner)
}

// The proxy's one lock (ProxyState._lock), held until this is dropped.
struct Held<'py>(Any<'py>);

impl<'py> Held<'py> {
    fn new(state: &Bound<'py, State>) -> PyResult<Self> {
        let lock = state.getattr("_lock")?;
        lock.call_method0("acquire")?;
        Ok(Held(lock))
    }
}

impl Drop for Held<'_> {
    fn drop(&mut self) {
        // (Releasing a lock that is held cannot fail.)
        let _ = self.0.call_method0("release");
    }
}

// Returns: ``time.time()``.
fn now(py: Python<'_>) -> PyResult<f64> {
    call(py, "time", "time", ())?.extract()
}

// Returns: ``datetime.now(UTC).isoformat()``.
fn utc_now(py: Python<'_>) -> PyResult<Any<'_>> {
    let module = py.import("datetime")?;
    let now = module.getattr("datetime")?;
    now.call_method1("now", (module.getattr("UTC")?,))?
        .call_method0("isoformat")
}

// Returns: ``n`` random bytes in hexadecimal.
pub fn token_hex(py: Python<'_>, n: usize) -> PyResult<String> {
    call(py, "secrets", "token_hex", (n,))?.extract()
}

fn grant_id(grant: &Any<'_>) -> PyResult<Text> {
    if grant.is_instance_of::<PyString>() {
        grant.extract()
    } else {
        grant.getattr("grant_id")?.extract()
    }
}

// Returns: The grants minted, as they stand.
fn grants<'py>(state: &Bound<'py, State>) -> PyResult<Vec<Any<'py>>> {
    let all = state.getattr("_grants")?.cast_into::<PyDict>()?;
    Ok(all.values().iter().collect())
}

// Returns: The grant named ``id`` that is not revoked, or None; with ``entry``, only an entry's.
fn live<'py>(state: &Bound<'py, State>, id: &Any<'py>, entry: bool) -> PyResult<Option<Any<'py>>> {
    for grant in grants(state)? {
        if grant.getattr("grant_id")?.eq(id)?
            && !grant.getattr("revoked")?.is_truthy()?
            && (!entry || grant.getattr("entry_id")?.is_truthy()?)
        {
            return Ok(Some(grant));
        }
    }
    Ok(None)
}

// Sets ``values`` on the live grant named ``id``. Returns: Whether there is one.
fn given<'py>(
    state: &Bound<'py, State>,
    id: &Any<'py>,
    entry: bool,
    values: &[(&str, Any<'py>)],
) -> PyResult<bool> {
    let _held = Held::new(state)?;
    let Some(grant) = live(state, id, entry)? else {
        return Ok(false);
    };
    for (name, value) in values {
        grant.setattr(*name, value)?;
    }
    Ok(true)
}

// Returns: The names in ``names`` for which ``bad`` holds, sorted, as Python lists them.
fn wrong<'py>(
    names: &Dict<'py>,
    bad: impl Fn(&Any<'py>, &Any<'py>) -> PyResult<bool>,
) -> PyResult<Option<Text>> {
    let out = PyList::empty(names.py());
    for (name, model) in names {
        if bad(&name, &model)? {
            out.append(name)?;
        }
    }
    out.sort()?;
    if out.is_empty() {
        return Ok(None);
    }
    Ok(Some(out.repr()?.extract()?))
}

fn error(parts: &[&dyn AsRef<[u8]>]) -> PyErr {
    PyValueError::new_err(crate::py::joined(parts))
}

fn status_of(row: &Any<'_>) -> PyResult<i64> {
    let status = row.getattr("status")?;
    Ok(if status.is_none() {
        0
    } else {
        status.extract()?
    })
}

// Returns: ``value or 0.0``.
fn usd(value: &Any<'_>) -> PyResult<f64> {
    if value.is_truthy()? {
        value.extract()
    } else {
        Ok(0.0)
    }
}

// Returns: What a recorded request counts for: its cost, else what was reserved for it.
fn cost(row: &Any<'_>) -> PyResult<f64> {
    let known = usd(&row.getattr("calculated_usd")?)?;
    if known == 0.0 {
        usd(&row.getattr("reserved_usd")?)
    } else {
        Ok(known)
    }
}

fn costs(rows: &[Any<'_>]) -> PyResult<f64> {
    let costs = rows.iter().map(cost).collect::<PyResult<Sum>>()?;
    Ok(costs.total())
}

fn calls<'py>(state: &Bound<'py, State>) -> PyResult<Vec<Any<'py>>> {
    state.getattr("calls")?.try_iter()?.collect()
}

// Returns: Why nothing more is sent under a step's cap of ``most`` dollars.
fn usd_reached(py: Python<'_>, most: f64) -> PyResult<Text> {
    let mut why = Text::from("this step's spending cap of $");
    why.push(in_dollars(py, most)?);
    why.push(" is reached; not sent");
    Ok(why)
}

fn in_dollars(py: Python<'_>, usd: f64) -> PyResult<Text> {
    usd.into_pyobject(py)?
        .call_method1("__format__", ("g",))?
        .extract()
}

impl State {
    // Returns: The requests sent under ``cap``: not those refused unsent, nor the searches asked of Haskap, whose own
    //   requests are counted; a paid search that was not answered is.
    fn sent<'py>(state: &Bound<'py, Self>, cap: &Cap) -> PyResult<Vec<Any<'py>>> {
        let mut out = Vec::new();
        for row in calls(state)? {
            let id: Text = row.getattr("grant_id")?.extract()?;
            if !cap.grants.contains(&id) {
                continue;
            }
            let status = status_of(&row)?;
            let counts = status != 0
                && (status < 400
                    || (row.getattr("usage_unknown")?.is_truthy()?
                        && locked(&state.get().caps).searches.contains_key(&id)));
            if counts
                && !is(&row.getattr("route")?, TURN_END)
                && !is(&row.getattr("provider")?, OWN_SEARCH)
            {
                out.push(row);
            }
        }
        Ok(out)
    }

    // Returns: What the paid searches under ``cap`` with no request on record are held at, but for grant ``but``'s.
    fn searches_held(state: &Bound<'_, Self>, cap: &Cap, but: Option<&Text>) -> PyResult<f64> {
        let searches = locked(&state.get().caps).searches.clone();
        if searches.is_empty() {
            return Ok(0.0);
        }
        let mut done: HashSet<Text> = calls(state)?
            .iter()
            .map(|row| row.getattr("grant_id")?.extract())
            .collect::<PyResult<_>>()?;
        done.extend(but.cloned());
        let open = searches
            .iter()
            .filter(|(id, _)| cap.grants.contains(*id) && !done.contains(*id));
        Ok(open.map(|(_, usd)| *usd).collect::<Sum>().total())
    }

    fn cap_of(&self, id: &Text) -> Option<Arc<Cap>> {
        locked(&self.caps).of.get(id).cloned()
    }

    // Returns: What the requests under ``cap`` that are not on record are held at, but for grant ``but``'s search and
    //   admission ``own``. (A paid search's request is held at its search's estimate alone.)
    fn held(
        state: &Bound<'_, Self>,
        cap: &Cap,
        but: Option<&Text>,
        own: Option<u64>,
    ) -> PyResult<f64> {
        let mut held: Sum = {
            let caps = locked(&state.get().caps);
            let others = caps.flying.iter().filter(|(n, (id, _))| {
                Some(**n) != own && cap.grants.contains(id) && !caps.searches.contains_key(id)
            });
            others.map(|(_, (_, usd))| *usd).collect()
        };
        held.add(Self::searches_held(state, cap, but)?);
        Ok(held.total())
    }

    // Returns: What the requests on record under ``cap`` cost.
    fn spent(state: &Bound<'_, Self>, cap: &Cap) -> PyResult<f64> {
        costs(&Self::sent(state, cap)?)
    }

    // Returns: Why a new request on grant ``id`` would pass its cap, or "": what requests on their way are held at is
    //   not spent, and a request waits for them where its cost is known (cap_hold). (The proxy's lock is held.)
    fn past_cap(state: &Bound<'_, Self>, id: &Text) -> PyResult<Text> {
        let py = state.py();
        let Some(cap) = state.get().cap_of(id) else {
            return Ok(Text::default());
        };
        let flying = locked(&state.get().caps)
            .flying
            .values()
            .filter(|(of, _)| cap.grants.contains(of))
            .count();
        let sent = Self::sent(state, &cap)?;
        let count = (sent.len() + flying) as i64;
        if let Some(most) = cap.max_requests.filter(|most| count >= *most) {
            let mut why = cap.what.clone();
            why.push(format!(" of {most} model requests is reached; not sent"));
            if !cap.place.is_empty() {
                why.push(". ");
                why.push(&cap.place);
            }
            return Ok(why);
        }
        match cap.max_usd {
            Some(most) if costs(&sent)? >= most => usd_reached(py, most),
            _ => Ok(Text::default()),
        }
    }

    // Lets go of what a paid search on grant ``id`` was held at when it ended with no request on its way or on record.
    // (The proxy's lock is held.)
    fn search_ended(state: &Bound<'_, Self>, id: &Text) -> PyResult<()> {
        let held = {
            let caps = locked(&state.get().caps);
            caps.searches.contains_key(id) && !caps.flying.values().any(|(of, _)| of == id)
        };
        if !held {
            return Ok(());
        }
        for row in calls(state)? {
            if row.getattr("grant_id")?.extract::<Text>()? == *id {
                return Ok(());
            }
        }
        locked(&state.get().caps).searches.shift_remove(id);
        state.get().freed.notify_all();
        Ok(())
    }

    // Lets go of what a request was held at: it is on record, or was not sent.
    fn landed(&self, call: &Any<'_>) -> PyResult<()> {
        let Some(admission) = call.getattr_opt("_admit")? else {
            return Ok(());
        };
        let Some(admission) = admission.extract::<Option<u64>>()? else {
            return Ok(());
        };
        locked(&self.caps).flying.remove(&admission);
        self.freed.notify_all();
        Ok(())
    }

    // Returns: Log ``log``, its file opened once and held open: a mode changed after the first line does not stop the
    //   record. Errors: Python's own OSError.
    fn log(state: &Bound<'_, Self>, log: Log) -> PyResult<Arc<Added>> {
        let py = state.py();
        let which = log as usize;
        if let Some(open) = &locked(&state.get().logs)[which] {
            return Ok(open.clone());
        }
        let path = state.getattr("log_path")?;
        let folders = dict!(py, {"parents" => true, "exist_ok" => true});
        path.getattr("parent")?
            .call_method("mkdir", (), Some(&folders))?;
        let file = match log {
            Log::Calls => path,
            Log::Requests => {
                let name = py.import(PROXY)?.getattr("REQUESTS_FILE")?;
                path.call_method1("with_name", (name,))?
            }
        };
        let place: PathBuf = file.extract()?;
        let open = || py.detach(|| Added::open(&place, 0o644));
        let refused = |e: &io::Error| e.kind() == io::ErrorKind::PermissionDenied;
        let mut record = open();
        if record.as_ref().is_err_and(refused)
            && call(py, "harness.record.reclaim", "after_denied", (&file,))?.is_truthy()?
        {
            record = open();
        }
        let record = Arc::new(record.map_err(|e| files::raised(py, &e, &place))?);
        locked(&state.get().logs)[which] = Some(record.clone());
        Ok(record)
    }

    // Appends ``row`` as one JSON line to a log: all of it or nothing. A write that fails is let pass. (The proxy's
    // lock is held.) Returns: Whether it was written.
    fn append(state: &Bound<'_, Self>, log: Log, row: &Dict<'_>) -> PyResult<bool> {
        let py = state.py();
        let write = || {
            let record = Self::log(state, log)?;
            let mut line = dumps(row)?.to_str()?.to_owned();
            line.push('\n');
            py.detach(|| record.add(line.as_bytes()))
                .map_err(|e| files::unnamed(py, &e))
        };
        Ok(unless_refused(py, write())?.is_some())
    }

    // Flushes requests.jsonl to the disk, if it is open.
    fn flush(&self, py: Python<'_>) -> PyResult<()> {
        let open = locked(&self.logs)[Log::Requests as usize].clone();
        let Some(record) = open else {
            return Ok(());
        };
        #[cfg(unix)]
        {
            use std::os::fd::AsRawFd;
            call(py, "os", "fsync", (record.file.as_raw_fd(),))?;
        }
        #[cfg(not(unix))]
        py.detach(|| record.file.sync_all())
            .map_err(|e| files::unnamed(py, &e))?;
        Ok(())
    }

    // Records the tokens a re-hosted conversation reports as it ends: its client never saw the answer with them.
    fn end_conversation(state: &Bound<'_, Self>, grant: &Any<'_>, held: &Any<'_>) -> PyResult<()> {
        let py = state.py();
        let wait = py.import(PROXY)?.getattr("REHOST_SETTLE_SECONDS")?;
        let usage = held.call_method("close", (), Some(&dict!(py, {"wait" => wait})))?;
        if !usage.is_truthy()? {
            return Ok(());
        }
        let plans = py.import("harness.entries.rehost")?.getattr("PLANS")?;
        let plan = get(&plans, &string(&held.getattr("connection")?)?.seen())?;
        let route = if plan.is_none() {
            PyString::new(py, "").into_any()
        } else {
            plan.get_item(0)?
        };
        let adapter = call(py, "harness.providers", "adapter", (&route,))?;
        let model = held.getattr("model")?;
        let mut named = Text::default();
        if !adapter.is_none() && model.is_truthy()? {
            named = string(&adapter.getattr("serves")?)?;
            named.push("/");
            named.push(string(&model)?);
        }
        let (prompt, output) = (usage.get_item("prompt")?, usage.get_item("output")?);
        let row = dict!(py, {
            "grant_id" => grant.getattr("grant_id")?, "role" => grant.getattr("role")?,
            "builder_id" => grant.getattr("builder_id")?, "provider" => route, "route" => TURN_END,
            "status" => 200, "call_id" => grant.getattr("call_id")?,
            "request_id" => format!("req-{}", token_hex(py, 6)?), "model" => named,
            "usage" => counted(py, &prompt, 0, &output)?,
            "tokens" => prompt.add(&output)?, "billing" => "subscription",
            "reason" => "the plan turn's tokens, reported when the entry ended",
        });
        let call = py.import(PROXY)?.getattr("CallRecord")?;
        state.call_method1("record", (call.call((), Some(&row))?,))?;
        Ok(())
    }
}

// Returns: A record's token counts, nothing of them written to a cache.
pub fn counted<'py>(
    py: Python<'py>,
    prompt: impl IntoPyObject<'py>,
    cached: impl IntoPyObject<'py>,
    output: impl IntoPyObject<'py>,
) -> PyResult<Dict<'py>> {
    Ok(dict!(py, {
        "prompt" => prompt, "cache_read" => cached, "cache_write" => 0, "output" => output,
    }))
}

// Returns: The model family a recorded request went to, "" when it is not known.
fn family_of<'py>(row: &Any<'py>) -> PyResult<Any<'py>> {
    let py = row.py();
    let read = || {
        let model = row.getattr("model")?;
        if text(&model)?.contains("/") {
            return call(py, "harness.providers", "family_of", (model,));
        }
        let provider = row.getattr("provider")?;
        let adapter = call(py, "harness.providers", "adapter", (provider,))?;
        if adapter.is_none() {
            return Ok(PyString::new(py, "").into_any());
        }
        adapter.getattr("family")
    };
    match read() {
        Err(e)
            if e.is_instance_of::<PyValueError>(py)
                || e.is_instance_of::<PyKeyError>(py)
                || e.is_instance_of::<PyTypeError>(py) =>
        {
            Ok(PyString::new(py, "").into_any())
        }
        done => done,
    }
}

// Returns: The proxy.jsonl row of the record ``row``: when, which run, then its other fields in their order.
#[pyfunction]
fn call_line<'py>(row: &Any<'py>, run_id: &Any<'py>) -> PyResult<Dict<'py>> {
    let py = row.py();
    let out = dict!(py, {"ts" => row.getattr("ts")?, "run_id" => run_id});
    for field in call(py, "dataclasses", "fields", (row,))?.try_iter()? {
        let name = field?.getattr("name")?.cast_into::<PyString>()?;
        if name.to_str()? != "ts" {
            out.set_item(&name, row.getattr(&name)?)?;
        }
    }
    Ok(out)
}

#[pymethods]
impl State {
    #[new]
    #[pyo3(signature = (*_given, **_named))]
    fn new(_given: &Bound<'_, PyTuple>, _named: Option<&Dict<'_>>) -> Self {
        State {
            caps: Mutex::default(),
            admissions: AtomicU64::new(0),
            on_plan: Mutex::default(),
            waiting: Mutex::default(),
            settled: Condvar::new(),
            freed: Condvar::new(),
            logs: Mutex::default(),
            sent: Flushed::default(),
        }
    }

    // ---- what a step gives its grants

    fn steer(slf: &Bound<'_, Self>, grant_ids: &Any<'_>, mailbox: &Any<'_>) -> PyResult<()> {
        let _held = Held::new(slf)?;
        let boxes = slf.getattr("steering")?.cast_into::<PyDict>()?;
        for id in named(grant_ids)? {
            if !mailbox.is_none() {
                boxes.set_item(id, mailbox)?;
            } else if boxes.contains(&id)? {
                boxes.del_item(id)?;
            }
        }
        Ok(())
    }

    fn follow(slf: &Bound<'_, Self>, grant_ids: &Any<'_>, asks: &Any<'_>) -> PyResult<()> {
        let _held = Held::new(slf)?;
        let all = slf.getattr("step_asks")?.cast_into::<PyDict>()?;
        for id in named(grant_ids)? {
            if asks.is_truthy()? {
                all.set_item(id, PyList::new(slf.py(), items(asks)?)?)?;
            } else if all.contains(&id)? {
                all.del_item(id)?;
            }
        }
        Ok(())
    }

    #[pyo3(signature = (grant_ids, *, max_usd=None, max_requests=None, what=None, r#where=None))]
    fn cap(
        slf: &Bound<'_, Self>,
        grant_ids: &Any<'_>,
        max_usd: Option<f64>,
        max_requests: Option<i64>,
        what: Option<Text>,
        r#where: Option<Text>,
    ) -> PyResult<()> {
        let ids: Vec<Text> = named(grant_ids)?
            .iter()
            .map(|id| id.extract())
            .collect::<PyResult<_>>()?;
        let cap = Arc::new(Cap {
            max_usd,
            max_requests,
            what: what.unwrap_or_else(|| "this step's spending cap".into()),
            place: r#where.unwrap_or_default(),
            grants: ids.iter().cloned().collect(),
        });
        let _held = Held::new(slf)?;
        let mut caps = locked(&slf.get().caps);
        for id in ids {
            if max_usd.is_none() && max_requests.is_none() {
                caps.of.remove(&id);
            } else {
                caps.of.insert(id, Arc::clone(&cap));
            }
        }
        Ok(())
    }

    fn requests_on(slf: &Bound<'_, Self>, grant_ids: &Any<'_>) -> PyResult<usize> {
        let ids: HashSet<Text> = grant_ids
            .try_iter()?
            .map(|id| id?.extract())
            .collect::<PyResult<_>>()?;
        let _held = Held::new(slf)?;
        let mut n = 0;
        for row in calls(slf)? {
            if ids.contains(&row.getattr("grant_id")?.extract::<Text>()?)
                && (1..400).contains(&status_of(&row)?)
                && !is(&row.getattr("route")?, TURN_END)
            {
                n += 1;
            }
        }
        Ok(n)
    }

    // ---- a step's spending cap

    fn cap_refusal(slf: &Bound<'_, Self>, grant: &Any<'_>) -> PyResult<Text> {
        let id = grant_id(grant)?;
        let _held = Held::new(slf)?;
        Self::past_cap(slf, &id)
    }

    fn cap_admit(slf: &Bound<'_, Self>, grant: &Any<'_>, call: &Any<'_>) -> PyResult<Text> {
        let id = grant_id(grant)?;
        let _held = Held::new(slf)?;
        let why = Self::past_cap(slf, &id)?;
        let state = slf.get();
        if !why.is_empty() || state.cap_of(&id).is_none() {
            return Ok(why);
        }
        let admission = state.admissions.fetch_add(1, Ordering::Relaxed) + 1;
        call.setattr("_admit", admission)?;
        locked(&state.caps).flying.insert(admission, (id, 0.0));
        Ok(why)
    }

    // Holds an admitted request at ``usd``, the most it can cost, under its step's cap until it is recorded or released:
    // the check and the hold are made together. It may itself end past the cap, as a request alone may.
    // Returns: "" when it may be sent, why it may not, or None: only what others are held at is in the way
    //   (cap_wait).
    fn cap_hold(slf: &Bound<'_, Self>, call: &Any<'_>, usd: f64) -> PyResult<Option<Text>> {
        let _held = Held::new(slf)?;
        let state = slf.get();
        let own: Option<u64> = match call.getattr_opt("_admit")? {
            Some(own) => own.extract()?,
            None => None,
        };
        let id = own.and_then(|n| locked(&state.caps).flying.get(&n).map(|(id, _)| id.clone()));
        let Some((own, id)) = own.zip(id) else {
            return Ok(Some(Text::default()));
        };
        // (A paid search was held as it joined: cap_join.)
        let cap = state
            .cap_of(&id)
            .filter(|_| !locked(&state.caps).searches.contains_key(&id));
        if let Some((cap, most)) = cap.and_then(|cap| cap.max_usd.map(|most| (cap, most))) {
            // (One asked again holds nothing until it has room.)
            if let Some(flying) = locked(&state.caps).flying.get_mut(&own) {
                flying.1 = 0.0;
            }
            let spent = Self::spent(slf, &cap)?;
            if spent >= most {
                return Ok(Some(usd_reached(slf.py(), most)?));
            }
            if spent + Self::held(slf, &cap, None, Some(own))? >= most {
                return Ok(None);
            }
            if let Some(flying) = locked(&state.caps).flying.get_mut(&own) {
                flying.1 = usd;
            }
        }
        Ok(Some(Text::default()))
    }

    // Waits until a request under a cap is on record or was not sent, at most ``seconds``.
    fn cap_wait(&self, py: Python<'_>, seconds: f64) {
        let limit = Duration::try_from_secs_f64(seconds).unwrap_or_default();
        py.detach(|| drop(self.freed.wait_timeout(locked(&self.caps), limit)));
    }

    fn cap_release(slf: &Bound<'_, Self>, call: &Any<'_>) -> PyResult<()> {
        let _held = Held::new(slf)?;
        slf.get().landed(call)
    }

    // (None: as cap_hold's.)
    #[pyo3(signature = (like, gid, usd=0.0))]
    fn cap_join(slf: &Bound<'_, Self>, like: Text, gid: Text, usd: f64) -> PyResult<Option<Text>> {
        let _held = Held::new(slf)?;
        let state = slf.get();
        let Some(cap) = state.cap_of(&like) else {
            return Ok(Some(Text::default()));
        };
        if usd != 0.0
            && let Some(most) = cap.max_usd
        {
            let used = Self::spent(slf, &cap)? + usd;
            if used > most + 1e-9 {
                let mut why = Text::from("this step's spending cap of $");
                why.push(in_dollars(slf.py(), most)?);
                why.push(" leaves no room for this search; not sent");
                return Ok(Some(why));
            }
            if used + Self::held(slf, &cap, None, None)? > most + 1e-9 {
                return Ok(None);
            }
        }
        let mut grown = Cap::clone(&cap);
        grown.grants.insert(gid.clone());
        let grown = Arc::new(grown);
        let mut caps = locked(&state.caps);
        for id in &grown.grants {
            caps.of.insert(id.clone(), Arc::clone(&grown));
        }
        if usd != 0.0 {
            caps.searches.insert(gid, usd);
        }
        Ok(Some(Text::default()))
    }

    // ---- the grants

    fn drop_route(slf: &Bound<'_, Self>, route: &Any<'_>) -> PyResult<()> {
        let py = slf.py();
        let names = py
            .import(PROXY)?
            .getattr("KEY_ENV")?
            .cast_into::<PyDict>()?;
        let name = some(&names, route)?;
        {
            let _held = Held::new(slf)?;
            let dropped = slf.getattr("dropped")?;
            dropped.call_method1("setdefault", (route, now(py)?))?;
            if let Some(name) = name {
                slf.getattr("_secrets")?
                    .call_method1("pop", (name, py.None()))?;
            }
        }
        let gate = "harness.runtime.switchgate";
        call(py, gate, "drop_process_credentials", (route,))?;
        Ok(())
    }

    #[pyo3(signature = (*, role, builder_id=None, call_id=None, adapter=None, auth=None, note=None, entry_id=None,
        ttl=None, hosted_tools=None, rehost=None, images=false, gemini=false, speech=false, embeddings=false,
        purpose=None, client=None, transcription=false))]
    #[allow(clippy::too_many_arguments)]
    fn mint<'py>(
        slf: &Bound<'py, Self>,
        role: Any<'py>,
        builder_id: Option<Any<'py>>,
        call_id: Option<Any<'py>>,
        adapter: Option<Any<'py>>,
        auth: Option<Any<'py>>,
        note: Option<Any<'py>>,
        entry_id: Option<Text>,
        ttl: Option<f64>,
        hosted_tools: Option<Any<'py>>,
        rehost: Option<Any<'py>>,
        images: bool,
        gemini: bool,
        speech: bool,
        embeddings: bool,
        purpose: Option<Any<'py>>,
        client: Option<Any<'py>>,
        transcription: bool,
    ) -> PyResult<(Text, String)> {
        let py = slf.py();
        let mut token = Text::from("hx-");
        token.push(call(py, "secrets", "token_urlsafe", (24,))?.extract::<Text>()?);
        let id = format!("grant-{}", token_hex(py, 6)?);
        let entry_id = entry_id.unwrap_or_default();
        // What only an entry's grant may be given.
        let entry = !entry_id.is_empty();
        let hosted = match hosted_tools {
            None if entry => Some(call(py, "builtins", "frozenset", ())?),
            given => given,
        };
        let fields = dict!(py, {
            "grant_id" => &id, "role" => role, "builder_id" => builder_id, "auth" => auth, "note" => note,
            "entry_id" => entry_id, "hosted_tools" => hosted,
            "images" => images && entry, "gemini" => gemini && entry, "speech" => speech && entry,
            "transcription" => transcription && entry, "embeddings" => embeddings && entry,
        });
        let texts = [
            ("call_id", call_id),
            ("adapter", adapter),
            ("purpose", purpose),
            ("rehost", rehost.filter(|_| entry)),
            ("client", client.filter(|_| entry)),
        ];
        for (name, value) in texts {
            if let Some(value) = value {
                fields.set_item(name, value)?;
            }
        }
        let grant = py.import(PROXY)?.getattr("Grant")?;
        let _held = Held::new(slf)?;
        if let Some(ttl) = ttl {
            fields.set_item("expires_at", now(py)? + ttl)?;
        }
        slf.getattr("_grants")?
            .set_item(&token, grant.call((), Some(&fields))?)?;
        Ok((token, id))
    }

    fn set_model<'py>(
        slf: &Bound<'py, Self>,
        grant_id: Any<'py>,
        model: Any<'py>,
    ) -> PyResult<bool> {
        let model = model.str()?.into_any();
        given(slf, &grant_id, false, &[("model", model)])
    }

    fn name_models<'py>(
        slf: &Bound<'py, Self>,
        grant_id: Any<'py>,
        names: Dict<'py>,
        model: Any<'py>,
    ) -> PyResult<bool> {
        let bad = wrong(&names, |name, stands_for| {
            Ok(stands_for.ne(&model)? || !name.is_truthy()? || name.eq(&model)?)
        })?;
        if let Some(bad) = bad {
            let model: Text = model.repr()?.extract()?;
            let why = "a name for the run's model must stand for ";
            return Err(error(&[&why, &model, &": ", &bad]));
        }
        let names = names.copy()?.into_any();
        given(slf, &grant_id, false, &[("model_names", names)])
    }

    fn name_role_models<'py>(
        slf: &Bound<'py, Self>,
        grant_id: Any<'py>,
        roles: Dict<'py>,
    ) -> PyResult<bool> {
        let py = slf.py();
        let grant = {
            let _held = Held::new(slf)?;
            live(slf, &grant_id, false)?
        };
        // (A reference names its connection first, openai/gpt-5.4; a request does not.)
        let bare = |all: Any<'py>| -> PyResult<HashSet<Text>> {
            all.try_iter()?
                .map(|model| Ok(string(&model?)?.id()))
                .collect()
        };
        let registry = || {
            let Some(grant) = &grant else {
                return Ok(Default::default());
            };
            let mut route = grant.getattr("rehost")?;
            if !route.is_truthy()? {
                route = grant.getattr("adapter")?;
            }
            if !route.is_truthy()? {
                return Ok(Default::default());
            }
            let module = "harness.catalog.capabilities";
            let served = bare(call(py, module, "models_on", (route,))?)?;
            if served.is_empty() {
                return Ok(Default::default());
            }
            PyResult::Ok((served, bare(call(py, module, "models", ())?)?))
        };
        // (A registry that cannot be read leaves the check to the connection itself.)
        let (served, known) = quiet(py, registry())?.unwrap_or_default();
        let bad = wrong(&roles, |name, model| {
            if !name.is_truthy()? || !model.is_truthy()? {
                return Ok(true);
            }
            let model: Text = model.extract()?;
            Ok(known.contains(&model) && !served.contains(&model))
        })?;
        if let Some(bad) = bad {
            let why = "these are not models the connection serves: ";
            return Err(error(&[&why, &bad]));
        }
        let Some(grant) = grant else {
            return Ok(false);
        };
        let _held = Held::new(slf)?;
        grant.setattr("role_models", roles.copy()?)?;
        Ok(true)
    }

    fn set_rehost<'py>(
        slf: &Bound<'py, Self>,
        grant_id: Any<'py>,
        connection: Any<'py>,
    ) -> PyResult<bool> {
        given(slf, &grant_id, true, &[("rehost", connection)])
    }

    #[pyo3(signature = (grant_id, path, places=None))]
    fn set_workdir<'py>(
        slf: &Bound<'py, Self>,
        grant_id: Any<'py>,
        path: Any<'py>,
        places: Option<Any<'py>>,
    ) -> PyResult<bool> {
        let places: Vec<Any<'py>> = match places {
            Some(places) => places
                .try_iter()?
                .map(|place| Ok(place?.str()?.into_any()))
                .collect::<PyResult<_>>()?,
            None => Vec::new(),
        };
        let places = PyTuple::new(slf.py(), places)?.into_any();
        let path = path.str()?.into_any();
        let values = [("workdir", path), ("workplaces", places)];
        given(slf, &grant_id, true, &values)
    }

    fn set_relay(slf: &Bound<'_, Self>, grant_id: &Any<'_>) -> PyResult<bool> {
        let marked = slf.py().import(PROXY)?.getattr("MARKED_RELAY")?;
        let _held = Held::new(slf)?;
        let Some(grant) = live(slf, grant_id, true)? else {
            return Ok(false);
        };
        if !marked.contains(grant.getattr("adapter")?)? || grant.getattr("rehost")?.is_truthy()? {
            return Ok(false);
        }
        grant.setattr("relay", true)?;
        Ok(true)
    }

    fn set_client<'py>(
        slf: &Bound<'py, Self>,
        grant_id: Any<'py>,
        client: Any<'py>,
    ) -> PyResult<bool> {
        given(slf, &grant_id, true, &[("client", client)])
    }

    fn extend(slf: &Bound<'_, Self>, grant_id: &Any<'_>, ttl: f64) -> PyResult<bool> {
        let _held = Held::new(slf)?;
        let Some(grant) = live(slf, grant_id, false)? else {
            return Ok(false);
        };
        grant.setattr("expires_at", now(slf.py())? + ttl)?;
        Ok(true)
    }

    fn hold(slf: &Bound<'_, Self>, grant_ids: &Any<'_>, on: bool) -> PyResult<usize> {
        let wanted: HashSet<Text> = named(grant_ids)?
            .iter()
            .map(|id| id.extract())
            .collect::<PyResult<_>>()?;
        let _held = Held::new(slf)?;
        let mut n = 0;
        for grant in grants(slf)? {
            if wanted.contains(&grant.getattr("grant_id")?.extract::<Text>()?)
                && !grant.getattr("revoked")?.is_truthy()?
                && grant.getattr("held")?.is_truthy()? != on
            {
                grant.setattr("held", on)?;
                n += 1;
            }
        }
        Ok(n)
    }

    #[pyo3(signature = (*, grant_id=None, entry_id=None))]
    fn revoke(
        slf: &Bound<'_, Self>,
        grant_id: Option<Text>,
        entry_id: Option<Text>,
    ) -> PyResult<usize> {
        let is_its = |name: &Option<Text>, grant: &Any<'_>, field: &str| match name {
            Some(name) if !name.is_empty() => Ok(grant.getattr(field)?.extract::<Text>()? == *name),
            _ => PyResult::Ok(false),
        };
        let (mut n, mut ended) = (0, Vec::new());
        {
            let _held = Held::new(slf)?;
            let hosted = slf.getattr("rehosted")?.cast_into::<PyDict>()?;
            for grant in grants(slf)? {
                if grant.getattr("revoked")?.is_truthy()?
                    || !(is_its(&grant_id, &grant, "grant_id")?
                        || is_its(&entry_id, &grant, "entry_id")?)
                {
                    continue;
                }
                grant.setattr("revoked", true)?;
                n += 1;
                let id = grant.getattr("grant_id")?;
                if let Some(all) = hosted.get_item(&id)? {
                    hosted.del_item(&id)?;
                    for held in all.call_method0("values")?.try_iter()? {
                        ended.push((grant.clone(), held?));
                    }
                }
            }
        }
        for (grant, held) in ended {
            Self::end_conversation(slf, &grant, &held)?;
        }
        Ok(n)
    }

    fn revoke_grant<'py>(
        slf: &Bound<'py, Self>,
        grant_id: Any<'py>,
    ) -> PyResult<Option<Dict<'py>>> {
        let py = slf.py();
        let (grant, expired) = {
            let _held = Held::new(slf)?;
            // (No two grants have one name.)
            let Some(grant) = live(slf, &grant_id, false)? else {
                return Ok(None);
            };
            let expired = Self::refusal_of(&grant, None)? == "grant expired";
            (grant, expired)
        };
        let which = dict!(py, {"grant_id" => &grant_id});
        if !slf.call_method("revoke", (), Some(&which))?.is_truthy()? {
            return Ok(None);
        }
        let ended = py.import(PROXY)?.getattr("ENDED_REFUSALS")?;
        let mut n = 0;
        {
            let _held = Held::new(slf)?;
            Self::search_ended(slf, &grant_id.extract()?)?;
            for row in calls(slf)? {
                if row.getattr("grant_id")?.eq(&grant_id)?
                    && !is(&row.getattr("route")?, TURN_END)
                    && !ended.contains(row.getattr("reason")?)?
                {
                    n += 1;
                }
            }
        }
        Ok(Some(dict!(py, {
            "grant_id" => grant.getattr("grant_id")?, "role" => grant.getattr("role")?,
            "entry_id" => grant.getattr("entry_id")?, "requests" => n, "expired" => expired,
        })))
    }

    #[staticmethod]
    #[pyo3(signature = (grant, now=None))]
    fn refusal_of(grant: &Any<'_>, now: Option<f64>) -> PyResult<&'static str> {
        if grant.getattr("revoked")?.is_truthy()? {
            return Ok("grant revoked");
        }
        let ends: Option<f64> = grant.getattr("expires_at")?.extract()?;
        let Some(ends) = ends else {
            return Ok("");
        };
        let at = match now.filter(|at| *at != 0.0) {
            Some(at) => at,
            None => self::now(grant.py())?,
        };
        Ok(if at >= ends { "grant expired" } else { "" })
    }

    fn grant_for<'py>(slf: &Bound<'py, Self>, token: &Any<'py>) -> PyResult<Option<Any<'py>>> {
        let _held = Held::new(slf)?;
        slf.getattr("_grants")?.cast::<PyDict>()?.get_item(token)
    }

    // ---- how a call's requests ended

    fn failure_for<'py>(slf: &Bound<'py, Self>, call_id: &Any<'py>) -> PyResult<Option<Any<'py>>> {
        let _held = Held::new(slf)?;
        slf.getattr("failures")?.cast::<PyDict>()?.get_item(call_id)
    }

    fn ended_failure<'py>(
        slf: &Bound<'py, Self>,
        call_id: &Any<'py>,
    ) -> PyResult<Option<Any<'py>>> {
        let _held = Held::new(slf)?;
        let last = slf.getattr("last_failed")?;
        last.cast::<PyDict>()?.get_item(call_id)
    }

    fn note_failure(slf: &Bound<'_, Self>, call_id: &Any<'_>, failure: &Any<'_>) -> PyResult<()> {
        if !call_id.is_truthy()? || failure.is_none() {
            return Ok(());
        }
        Self::answered(slf, call_id, Some(failure.clone()), true)
    }

    // Notes how the call's latest request was answered: ``failure`` as its last one (None: the one it has stays),
    // and with ``failed`` that this request ended on it; without, that it ended on none.
    fn answered(
        slf: &Bound<'_, Self>,
        call_id: &Any<'_>,
        failure: Option<Any<'_>>,
        failed: bool,
    ) -> PyResult<()> {
        let _held = Held::new(slf)?;
        let all = slf.getattr("failures")?.cast_into::<PyDict>()?;
        let last = slf.getattr("last_failed")?.cast_into::<PyDict>()?;
        if let Some(failure) = failure {
            all.set_item(call_id, failure)?;
        }
        if failed {
            last.set_item(call_id, all.get_item(call_id)?)?;
        } else if last.contains(call_id)? {
            last.del_item(call_id)?;
        }
        Ok(())
    }

    fn subscription_requests(&self, call_id: Text) -> i64 {
        locked(&self.on_plan).get(&call_id).map_or(0, |n| n.1)
    }

    fn count_subscription_request<'py>(
        &self,
        py: Python<'py>,
        call_id: Text,
    ) -> PyResult<(i64, Option<Any<'py>>)> {
        let raw = call(py, "harness.paths", "env", ("PLAN_MAX_REQUESTS", ""))?;
        let mut bound = None;
        if raw.is_truthy()? && raw.call_method0("isdigit")?.is_truthy()? {
            bound = Some(int(&raw, 0)?).filter(|n| n.gt(0).unwrap_or(false));
        }
        let mut all = locked(&self.on_plan);
        let count = all.entry(call_id).or_default();
        count.0 += 1;
        Ok((count.0, bound))
    }

    // Counts a request of the call as sent on its plan, or takes the count of one that was not back.
    fn sent_on_plan(&self, call_id: Text, sent: bool) {
        let mut all = locked(&self.on_plan);
        let count = all.entry(call_id).or_default();
        count.1 = (count.1 + if sent { 1 } else { -1 }).max(0);
    }

    // ---- requests waiting upstream

    #[getter]
    fn stopping(&self) -> bool {
        locked(&self.waiting).stopping
    }

    #[setter]
    fn set_stopping(&self, on: bool) {
        locked(&self.waiting).stopping = on;
    }

    fn busy(&self, on: bool) {
        let me = std::thread::current().id();
        let mut waiting = locked(&self.waiting);
        if on {
            waiting.busy.insert(me);
            return;
        }
        waiting.busy.remove(&me);
        let gone = waiting.upstream.remove(&me);
        drop(waiting);
        self.settled.notify_all();
        drop(gone);
    }

    fn opened(&self, sock: Any<'_>) -> PyResult<()> {
        let me = std::thread::current().id();
        let mut waiting = locked(&self.waiting);
        let before = waiting.upstream.insert(me, sock.clone().unbind());
        let cut = waiting.stopping;
        drop(waiting);
        drop(before);
        if cut {
            call(sock.py(), PROXY, "_cut", (sock,))?;
        }
        Ok(())
    }

    fn cut_upstream(&self, py: Python<'_>, wait: f64) -> PyResult<usize> {
        let open: Vec<Py<PyAny>> = {
            let mut waiting = locked(&self.waiting);
            waiting.stopping = true;
            waiting.upstream.values().map(|s| s.clone_ref(py)).collect()
        };
        for sock in open {
            call(py, PROXY, "_cut", (sock,))?;
        }
        let wait = Duration::try_from_secs_f64(wait).unwrap_or_default();
        Ok(py.detach(|| {
            let deadline = Instant::now() + wait;
            let mut waiting = locked(&self.waiting);
            while !waiting.busy.is_empty() {
                let left = deadline.saturating_duration_since(Instant::now());
                if left.is_zero() {
                    break;
                }
                let woken = self.settled.wait_timeout(waiting, left);
                waiting = woken.unwrap_or_else(PoisonError::into_inner).0;
            }
            waiting.busy.len()
        }))
    }

    // ---- the logs

    fn record(slf: &Bound<'_, Self>, call: &Any<'_>) -> PyResult<()> {
        let py = slf.py();
        if !call.getattr("family")?.is_truthy()? {
            call.setattr("family", family_of(call)?)?;
        }
        if let Some(from) = call.getattr_opt("_t0")?
            && !from.is_none()
            && !call.getattr("elapsed_ms")?.is_truthy()?
        {
            let ms = (monotonic(py)? - from.extract::<f64>()?) * 1000.0;
            call.setattr("elapsed_ms", (ms as i64).max(0))?;
        }
        let _held = Held::new(slf)?;
        slf.getattr("calls")?.call_method1("append", (call,))?;
        // Counted as sent from here on.
        slf.get().landed(call)?;
        if slf.getattr("log_path")?.is_none() {
            return Ok(());
        }
        Self::append(slf, Log::Calls, &call_line(call, &slf.getattr("run_id")?)?)?;
        Ok(())
    }

    fn record_sent(slf: &Bound<'_, Self>, row: &Dict<'_>) -> PyResult<()> {
        if slf.getattr("log_path")?.is_none() {
            return Ok(());
        }
        let py = slf.py();
        let state = slf.get();
        let line = {
            let _held = Held::new(slf)?;
            let line = dict!(py, {
                "ts" => utc_now(py)?, "run_id" => slf.getattr("run_id")?,
            });
            line.update(row.as_mapping())?;
            if !Self::append(slf, Log::Requests, &line)? {
                return Ok(());
            }
            state.sent.wrote()
        };
        // It is not sent before its line is safe; meanwhile the others go on.
        unless_refused(py, state.sent.wait(py, line, || state.flush(py)))?;
        Ok(())
    }

    fn close_logs(slf: &Bound<'_, Self>) -> PyResult<()> {
        let (py, state) = (slf.py(), slf.get());
        let turn = state.sent.alone(py);
        let _held = Held::new(slf)?;
        // (For the lines whose threads wait for the turn this has.)
        unless_refused(py, state.flush(py))?;
        if let Some(turn) = &turn {
            turn.all_safe();
        }
        *locked(&state.logs) = Default::default();
        Ok(())
    }
}

// Returns: What ``got`` holds; None where the system refused it (an OSError). Errors: ``got``'s others.
fn unless_refused<T>(py: Python<'_>, got: PyResult<T>) -> PyResult<Option<T>> {
    match got {
        Ok(got) => Ok(Some(got)),
        Err(e) if e.is_instance_of::<PyOSError>(py) => Ok(None),
        Err(e) => Err(e),
    }
}

// Returns: ``time.monotonic()``.
pub fn monotonic(py: Python<'_>) -> PyResult<f64> {
    call(py, "time", "monotonic", ())?.extract()
}

// Returns: The names in ``ids`` that are none of them empty.
fn named<'py>(ids: &Any<'py>) -> PyResult<Vec<Any<'py>>> {
    let mut out = Vec::new();
    for id in ids.try_iter()? {
        let id = id?;
        if id.is_truthy()? {
            out.push(id);
        }
    }
    Ok(out)
}

// What harness/runtime/proxy.py calls.
#[pymodule(name = "proxy_state")]
pub mod part {
    #[pymodule_export]
    use super::{State, call_line};
}
