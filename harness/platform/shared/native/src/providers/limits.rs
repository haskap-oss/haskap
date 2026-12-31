// harness/platform/shared/native/src/providers/limits.rs
// Purpose: The one rule for a provider's refusal (a usage limit, a key's balance or rate, a model a plan does not
//   include): what a kept one means now, what the next one leaves, the sentence it says, the models an account's plan
//   does not include by what the provider documents, and one API key's record in api-limits.json.
// Used by: harness/providers/accounts.py, harness/providers/api_limits.py.

use pyo3::IntoPyObjectExt;
use pyo3::exceptions::{PyTypeError, PyValueError};
use pyo3::prelude::*;
use pyo3::types::{PyBool, PyDict, PyFloat, PyInt};

use crate::data::{Any, Dict, as_dict, call, dict, is, items_at, some, text_at};
use crate::providers::availability::World;
use crate::py::Text;
use crate::said::Said;

// The refused tries in a row after which Try again waits, and for how long (accounts.MAX_REFUSALS,
//   accounts.COOLDOWN_SECONDS).
const MAX_REFUSALS: i64 = 3;
const COOLDOWN: f64 = 15.0 * 60.0;
const ACCOUNTS: &str = "harness.providers.accounts";
// Who refused, as a kept refusal of an API key, and of a plan, says it.
const API_COMPANY: &[(&str, &str)] = &[
    ("anthropic", "Anthropic"),
    ("openai", "OpenAI"),
    ("kimi", "Kimi"),
    ("glm", "Z.ai"),
];
const PLAN_COMPANY: &[(&str, &str)] = &[
    ("kimi-code", "Kimi"),
    ("glm-coding", "Z.ai"),
    ("claude-code", "Anthropic"),
    ("chatgpt", "OpenAI"),
    ("copilot", "GitHub"),
    ("antigravity", "Google"),
];

// Returns: Whether ``v`` is a number (true and false are none).
fn number(v: &Any<'_>) -> bool {
    (v.is_instance_of::<PyInt>() || v.is_instance_of::<PyFloat>()) && !v.is_instance_of::<PyBool>()
}

// Returns: ``v`` as a time when it is a number above 0, else None.
fn epoch(v: Option<Any<'_>>) -> PyResult<Option<f64>> {
    match v {
        Some(v) if number(&v) && v.gt(0)? => Ok(Some(v.extract()?)),
        _ => Ok(None),
    }
}

// Returns: ``now``, or the time it is.
fn clock(py: Python<'_>, now: Option<f64>) -> PyResult<f64> {
    match now {
        Some(now) => Ok(now),
        None => py.import("time")?.call_method0("time")?.extract(),
    }
}

// What a kept refusal means now.
struct State<'py> {
    out: Dict<'py>,
    // It has no reset time, since when it stands, the tries refused so far, and whether one more is allowed.
    unknown_reset: bool,
    since: Option<f64>,
    attempts: Any<'py>,
    granted: bool,
}

impl<'py> State<'py> {
    // Returns: What ``record`` (a connection's limit, or None) means at ``now``.
    fn of(py: Python<'py>, record: Option<&Any<'py>>, now: f64) -> PyResult<Self> {
        let out = dict!(py, {
            "limited" => false,
            "reset_at" => py.None(),
            "unknown_reset" => false,
            "since" => py.None(),
            "attempts" => 0,
            "last_refused_at" => py.None(),
            "retry_granted" => false,
            "cooldown_until" => py.None(),
            "can_retry" => false,
        });
        let mut state = State {
            out,
            unknown_reset: false,
            since: None,
            attempts: 0.into_bound_py_any(py)?,
            granted: false,
        };
        let out = &state.out;
        let Some(record) = record.and_then(as_dict).filter(|r| !r.is_empty()) else {
            return Ok(state);
        };
        let persistent = some(&record, "persistent")?.is_some();
        if some(&record, "problem")?.is_some() {
            out.set_item("problem", text_at(&record, "problem")?)?;
            let scope = text_at(&record, "scope")?;
            out.set_item(
                "scope",
                if scope.is_empty() {
                    "key".into()
                } else {
                    scope
                },
            )?;
            out.set_item("persistent", persistent)?;
            for key in ["kind", "code", "model"] {
                out.set_item(key, text_at(&record, key)?)?;
            }
            // (A plan's refusal of one model: the provider's own words, and the plan it was refused under.)
            for key in ["detail", "level"] {
                if some(&record, key)?.is_some() {
                    out.set_item(key, text_at(&record, key)?)?;
                }
            }
        }
        state.since = epoch(record.get_item("at")?)?;
        out.set_item("since", state.since)?;
        if let Some(reset) = epoch(record.get_item("reset_at")?)? {
            // The provider's own time: unavailable until it passes, available after.
            if reset > now {
                out.set_item("limited", true)?;
                out.set_item("reset_at", reset)?;
                let source = record.get_item("reset_source")?;
                if let Some(source) = source.and_then(|s| as_dict(&s)) {
                    // Not said with the refusal: read from the provider's usage reading.
                    out.set_item("reset_source", source.copy()?)?;
                }
            }
            return Ok(state);
        }
        let mut attempts = 1.into_bound_py_any(py)?;
        if let Some(raw) = record.get_item("attempts")?.filter(number) {
            let raw = py.get_type::<PyInt>().call1((raw,))?;
            if raw.gt(1)? {
                attempts = raw;
            }
        }
        let last = epoch(record.get_item("last_refused_at")?)?;
        let last = last.or(state.since).unwrap_or(0.0);
        let allowed = epoch(record.get_item("retry_granted_at")?)?;
        let granted = allowed.is_some_and(|at| at >= last);
        let paced = !persistent && attempts.ge(MAX_REFUSALS)?;
        let until = Some(last + COOLDOWN).filter(|until| paced && *until > now);
        out.set_item("unknown_reset", true)?;
        out.set_item("attempts", &attempts)?;
        out.set_item("last_refused_at", Some(last).filter(|t| *t != 0.0))?;
        out.set_item("retry_granted", granted)?;
        out.set_item("cooldown_until", until)?;
        out.set_item("limited", !granted)?;
        out.set_item("can_retry", !granted && until.is_none())?;
        state.unknown_reset = true;
        state.attempts = attempts;
        state.granted = granted;
        Ok(state)
    }
}

// Returns: What a recorded usage limit means now (harness/providers/accounts.py says each field).
#[pyfunction]
#[pyo3(signature = (record, now=None))]
fn limit_state<'py>(
    py: Python<'py>,
    record: Option<Any<'py>>,
    now: Option<f64>,
) -> PyResult<Dict<'py>> {
    Ok(State::of(py, record.as_ref(), clock(py, now)?)?.out)
}

// Returns: The record a refusal leaves: ``told`` (its kind, label, reset_at, model and what more it says) at the time
//   ``now``. With a reset time nothing is counted. Without one, a refusal after an allowed Try again is one more; one
//   that comes with no try allowed only renews last_refused_at; either way the allowed attempt is used up.
#[pyfunction]
fn next_limit<'py>(
    py: Python<'py>,
    prev: Option<Any<'py>>,
    told: Dict<'py>,
    code: Any<'py>,
    now: Option<f64>,
) -> PyResult<Dict<'py>> {
    let now = clock(py, now)?;
    let out = PyDict::new(py);
    for (key, value) in &told {
        out.set_item(&key, value)?;
        if is(&key, "label") {
            out.set_item("at", now)?;
        }
    }
    if code.is_truthy()? {
        out.set_item("code", code)?;
    }
    if epoch(told.get_item("reset_at")?)?.is_some() {
        return Ok(out);
    }
    let before = State::of(py, prev.as_ref(), now)?;
    let mut attempts = 1.into_bound_py_any(py)?;
    if before.unknown_reset {
        out.set_item("at", before.since.unwrap_or(now))?;
        attempts = before.attempts;
        if before.granted {
            attempts = attempts.add(1)?;
        }
    }
    out.set_item("attempts", attempts)?;
    out.set_item("last_refused_at", now)?;
    Ok(out)
}

// A connection whose limit is said.
struct Speaker<'py> {
    py: Python<'py>,
    said: Said<'py>,
    id: Text,
    name: Any<'py>,
}

impl<'py> Speaker<'py> {
    // Returns: The time ``at`` as the person reads it.
    fn when(&self, at: &Any<'py>) -> PyResult<Any<'py>> {
        call(self.py, ACCOUNTS, "clock_text", (at,))
    }

    // Returns: Who refused, by ``companies``.
    fn who(&self, companies: &[(&str, &str)]) -> PyResult<Any<'py>> {
        match companies.iter().find(|(id, _)| self.id.is(id)) {
            Some((_, name)) => name.into_bound_py_any(self.py),
            None => Ok(self.name.clone()),
        }
    }

    // Returns: What an API key's kept refusal ``state`` says: who refused and what to do, never a balance or quota of
    //   Haskap's reckoning.
    fn api(&self, state: &Dict<'py>) -> PyResult<Any<'py>> {
        let problem = text_at(state, "problem")?;
        let values = dict!(self.py, {"who" => self.who(API_COMPANY)?});
        if problem.is("balance") {
            return self.said.kept("balance", values);
        }
        if problem.is("model") {
            return self.said.kept("no_model", values);
        }
        let model = state.get_item("scope")?.is_some_and(|s| is(&s, "model"));
        let key = if let Some(reset) = some(state, "reset_at")? {
            values.set_item("when", self.when(&reset)?)?;
            ["rate_key_until", "rate_model_until"]
        } else if let Some(until) = some(state, "cooldown_until")? {
            values.set_item("n", state.as_any().get_item("attempts")?)?;
            values.set_item("when", self.when(&until)?)?;
            if problem.is("rate") {
                ["rate_key_paused", "rate_model_paused"]
            } else {
                ["failing_key_paused", "failing_model_paused"]
            }
        } else if problem.is("rate") {
            ["rate_key", "rate_model"]
        } else {
            ["failing_key", "failing_model"]
        };
        self.said.kept(key[usize::from(model)], values)
    }

    // Returns: What a plan's kept refusal of one model says: who refused, the plan then, the provider's own first
    //   sentence, and what to do.
    fn plan(&self, state: &Dict<'py>) -> PyResult<Any<'py>> {
        let plan = text_at(state, "level")?;
        // (Its text, unlike str(): what is none and no text either is none here too.)
        let words = text_at(state, "detail")?.squeezed().before(". ");
        let words = words.cut_end('.').trimmed_end();
        let values = dict!(self.py, {"who" => self.who(PLAN_COMPANY)?});
        if !plan.is_empty() {
            values.set_item("plan", &plan)?;
        }
        if !words.is_empty() {
            values.set_item("said", &words)?;
        }
        let key = match (plan.is_empty(), words.is_empty()) {
            (false, false) => "plan_said",
            (false, true) => "plan",
            (true, false) => "said",
            (true, true) => "refused",
        };
        self.said.kept(key, values)
    }

    // Returns: What a limit with no reset time says of the usage reading its card shows beside it, a saying or "": that
    //   the reading is older than the refusal, or that a later one shows no window used up.
    fn reading(&self, state: &Dict<'py>) -> PyResult<Any<'py>> {
        let (py, quota) = (self.py, "harness.providers.quota");
        let nothing = || "".into_bound_py_any(py);
        if !py
            .import(quota)?
            .getattr("RESET_ROUTES")?
            .contains(&self.id)?
        {
            return nothing();
        }
        let seen = match call(py, quota, "reading", (&self.id,)) {
            Ok(seen) => seen.cast_into::<PyDict>()?,
            // (A damaged reading: the sentence without it.)
            Err(e) if e.is_instance_of::<PyTypeError>(py) => return nothing(),
            Err(e) if e.is_instance_of::<PyValueError>(py) => return nothing(),
            Err(e) => return Err(e),
        };
        let float = |v: &Any<'py>| py.get_type::<PyFloat>().call1((v,));
        let refused = match epoch(state.get_item("last_refused_at")?)? {
            Some(at) => Some(at.into_bound_py_any(py)?),
            None => some(state, "since")?,
        };
        let (Some(read), Some(refused)) = (some(&seen, "read_at")?, refused) else {
            return nothing();
        };
        let (read, refused) = (float(&read)?, float(&refused)?);
        let values = dict!(py, {"read" => self.when(&read)?});
        if read.lt(&refused)? {
            values.set_item("refused", self.when(&refused)?)?;
            return Ok(self.said.saying("reading_before", values)?.into_any());
        }
        for window in items_at(&seen, "windows")? {
            let Some(window) = as_dict(&window) else {
                continue;
            };
            if some(&window, "over_limit")?.is_some() {
                return nothing();
            }
            if let Some(used) = some(&window, "used_percent")?
                && float(&used)?.ge(100)?
            {
                return nothing();
            }
        }
        Ok(self.said.saying("reading_after", values)?.into_any())
    }

    // Returns: What a connection at its own usage limit says.
    fn limit(&self, state: &Dict<'py>) -> PyResult<Any<'py>> {
        let py = self.py;
        let who = if self.id.is("kimi-code") {
            self.name.clone()
        } else {
            let name = dict!(py, {"name" => &self.name});
            self.said.saying("the_name", name)?.into_any()
        };
        let values = dict!(py, {"who" => who});
        if let Some(reset) = some(state, "reset_at")? {
            values.set_item("when", self.when(&reset)?)?;
            let source = some(state, "reset_source")?.and_then(|s| as_dict(&s));
            if let Some(source) = source
                && source
                    .get_item("kind")?
                    .is_some_and(|k| is(&k, "usage_reading"))
                && let Some(read) = some(&source, "read_at")?
            {
                let reader = some(&source, "reader")?;
                values.set_item("reader", reader.unwrap_or_else(|| self.name.clone()))?;
                let read = py.get_type::<PyFloat>().call1((read,))?;
                values.set_item("read", self.when(&read)?)?;
                return self.said.kept("limit_until_read", values);
            }
            return self.said.kept("limit_until", values);
        }
        let reading = self.reading(state)?;
        if let Some(until) = some(state, "cooldown_until")? {
            values.set_item("n", state.as_any().get_item("attempts")?)?;
            values.set_item("when", self.when(&until)?)?;
            values.set_item("reading", reading)?;
            return self.said.kept("limit_paused", values);
        }
        values.set_item("reading", reading)?;
        self.said.kept("limit", values)
    }
}

// Returns: The one sentence limited connection ``adapter`` says wherever it is shown, of ``state`` (limit_state).
#[pyfunction]
fn limit_reason<'py>(adapter: &Any<'py>, state: Dict<'py>) -> PyResult<Any<'py>> {
    let py = adapter.py();
    let speaker = Speaker {
        py,
        said: Said::of(py, ACCOUNTS)?,
        id: adapter.getattr("id")?.extract()?,
        name: adapter.getattr("name")?,
    };
    match some(&state, "problem")? {
        Some(problem) if is(&problem, "plan") => speaker.plan(&state),
        Some(_) => speaker.api(&state),
        None => speaker.limit(&state),
    }
}

// Returns: {model id: limit_state with its reason} for each of ``refs`` that connection ``route``'s provider documents
//   for other plans than ``level`` ("": not known, and then for each it documents for some tiers only: never assumed
//   entitled), but for those in ``had``, those the account's list ``offered`` (None: none was read) leaves out, and those
//   the account's own client lists. ``codex``: the plans Codex's catalogue lists for each model.
#[pyfunction]
fn documented<'py>(
    route: Text,
    refs: Vec<Text>,
    level: Text,
    offered: Option<Any<'py>>,
    had: Dict<'py>,
    codex: Dict<'py>,
) -> PyResult<Dict<'py>> {
    let py = had.py();
    let (world, out) = (World::new(py, None)?, PyDict::new(py));
    let lists = crate::catalog::capabilities::lists(py)?;
    // (A plan's name as Codex's catalogue writes it.)
    let plain: Text = (&level)
        .into_pyobject(py)?
        .call_method0("strip")?
        .extract()?;
    let plain = plain.lower(py)?;
    for model in refs {
        let id = model.id();
        let outside = match &offered {
            Some(offered) => !offered.contains(&id)?,
            None => false,
        };
        if had.contains(&id)? || out.contains(&id)? || outside {
            continue;
        }
        let mut why = None;
        if !codex.is_empty() {
            why = world.codex_refusal(&model, &plain, &codex)?;
        }
        if why.is_none() {
            let listed = match &lists {
                Some(lists) => lists.get().listed(route.clone(), model.clone()),
                None => call(
                    py,
                    "harness.providers.client_models",
                    "listed",
                    (&route, &model),
                )?
                .is_truthy()?,
            };
            // (The account's own client lists it: the plan has it, whatever tier Haskap's ladders know.)
            if listed {
                continue;
            }
            why = if level.is_empty() {
                world.tier_needed(&route, &model)?
            } else {
                world.plan_refusal(&route, &model, &level)?
            };
        }
        let Some(why) = why else { continue };
        let state = State::of(py, None, 0.0)?.out;
        state.set_item("limited", true)?;
        state.set_item("problem", if level.is_empty() { "tier" } else { "plan" })?;
        state.set_item("scope", "model")?;
        state.set_item("persistent", true)?;
        state.set_item("source", "documented")?;
        if !level.is_empty() {
            state.set_item("level", &level)?;
        }
        state.set_item("model", &model)?;
        state.set_item("reason", why)?;
        out.set_item(id, state)?;
    }
    Ok(out)
}

// Returns: The record of the key with fingerprint ``fp`` in ``routes`` (api-limits.json's), an empty one when what is
//   kept for ``route`` is another key's or damaged.
#[pyfunction]
fn key_record<'py>(routes: Dict<'py>, route: &Any<'py>, fp: &Any<'py>) -> PyResult<Dict<'py>> {
    let py = routes.py();
    let models = PyDict::new(py);
    let mut limit = None;
    let kept = routes.get_item(route)?.and_then(|r| as_dict(&r));
    if let Some(kept) = kept
        && kept
            .get_item("key_fingerprint")?
            .map_or(Ok(false), |had| had.eq(fp))?
    {
        limit = kept.get_item("limit")?.and_then(|l| as_dict(&l));
        let all = kept.get_item("models")?.and_then(|m| as_dict(&m));
        for (id, one) in all
            .iter()
            .flatten()
            .filter(|(_, one)| as_dict(one).is_some())
        {
            models.set_item(crate::data::string(&id)?, one)?;
        }
    }
    Ok(dict!(py, {"key_fingerprint" => fp, "limit" => limit, "models" => models}))
}

// Changes ``routes`` (api-limits.json's) so that ``limit`` (None ends it) is kept for the key with fingerprint ``fp``,
//   or with ``model`` for that model of it. A connection left with none is taken out.
#[pyfunction]
fn keep_limit<'py>(
    routes: Dict<'py>,
    route: Any<'py>,
    fp: Any<'py>,
    limit: Option<Any<'py>>,
    model: Any<'py>,
) -> PyResult<()> {
    let record = key_record(routes.clone(), &route, &fp)?;
    let models: Dict<'py> = record.as_any().get_item("models")?.cast_into()?;
    if !model.is_truthy()? {
        record.set_item("limit", &limit)?;
    } else if let Some(limit) = &limit {
        models.set_item(model, limit)?;
    } else if models.contains(&model)? {
        models.del_item(model)?;
    }
    if record.as_any().get_item("limit")?.is_none() && models.is_empty() {
        if routes.contains(&route)? {
            routes.del_item(route)?;
        }
        return Ok(());
    }
    routes.set_item(route, record)
}

// What harness/providers/accounts.py and harness/providers/api_limits.py call.
#[pymodule(name = "limits")]
pub mod part {
    #[pymodule_export]
    use super::{documented, keep_limit, key_record, limit_reason, limit_state, next_limit};
}
