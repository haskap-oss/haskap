// harness/platform/shared/native/src/subscription/classify.rs
// Purpose: Classifies a failed plan turn into Haskap's failure kinds, from structured signals first
//   (harness/subscription/classify.py says what each kind means and what may follow it).
// Used by: harness/subscription/classify.py, through harness/platform/shared/native/src/lib.rs; providers/zai.rs,
//   subscription/claude_runtime.rs.

use std::sync::LazyLock;

use memchr::memmem;
use pyo3::exceptions::PyValueError;
use pyo3::prelude::*;
use pyo3::types::{PyDict, PyFloat, PyInt, PyString};
use regex::Regex;

use crate::data::{Any, as_dict, text};
use crate::py::{Text, get, loads};
use crate::subscription::{any_case, dict_at, float, is_number, now, or_empty, pattern, soft};

pub const EXHAUSTED: &str = "allowance_exhausted";
pub const LIMITED: &str = "rate_limited";
pub const RATE_UNKNOWN: &str = "rate_limit_unknown";
pub const AUTH: &str = "auth_expired";
pub const UNSUPPORTED: &str = "model_unsupported";
pub const REFUSED: &str = "permission_refused";
pub const OUTAGE: &str = "provider_outage";
pub const AMBIGUOUS: &str = "connection_ambiguous";
pub const ROLE: &str = "role_failed";
pub const BOUND: &str = "request_bound";

// The codes a provider gives when its model declined the request under its own safety rules (Codex's for OpenAI's
// cyber and misalignment policies; OpenAI's content policy): REFUSED here, and a step moved to another model family
// by harness.host.refusals.
const SAFETY_CODES: [&str; 3] = [
    "cyberPolicy",
    "misalignmentPolicyViolation",
    "content_policy_violation",
];
const SHARING_LIMIT: &str = "subscription_sharing_usage_limit_exceeded";
// The documented Sign in with ChatGPT codes.
const SIWC_CODES: [(&str, &str); 6] = [
    (SHARING_LIMIT, EXHAUSTED),
    ("subscription_sharing_usage_unavailable", OUTAGE),
    ("subscription_sharing_user_unavailable", OUTAGE),
    ("subscription_sharing_user_not_eligible", REFUSED),
    ("subscription_sharing_invalid_user", AUTH),
    ("subscription_sharing_unsupported_capability", UNSUPPORTED),
];

// What the provider said in words where the runtime passed on no code. Codex turns a response stream that ends in
// ``response.failed`` into "stream disconnected before completion: <the provider's message>" (codexErrorInfo
// ``other``). For the ChatGPT plan's allowance for apps, OpenAI's message was observed through the pinned Codex
// 0.160.0 as "The ChatGPT user has reached their Subscription Sharing usage limit..."; and Codex's own words for a
// plan at its limit are "You've hit your usage limit. ...", where its ``usageLimitExceeded`` did not reach Haskap.
// A disconnect that says none of this stays ambiguous.
static LIMIT_WORDS: LazyLock<[(Regex, &str); 2]> = LazyLock::new(|| {
    [
        (
            "reached (?:their|your) Subscription Sharing usage limit",
            SHARING_LIMIT,
        ),
        (
            "You(?:'|\u{2019})ve hit your usage limit",
            "usageLimitExceeded",
        ),
    ]
    .map(|(words, code)| (pattern(&format!("<{}>", any_case(words))), code))
});

// One classified failure as harness/subscription/classify.py's Failure takes it: its kind, the detail shown to
// people, the provider's HTTP status, its code, its reset time, and the idle bound that ended the turn.
#[derive(IntoPyObject)]
pub struct Failure<'py>(
    pub &'static str,
    pub Text,
    pub Option<Any<'py>>,
    pub Text,
    pub Option<Any<'py>>,
    pub Option<f64>,
);

impl<'py> Failure<'py> {
    pub fn new(
        kind: &'static str,
        detail: impl Into<Text>,
        status: Option<Any<'py>>,
        code: impl Into<Text>,
    ) -> Self {
        Failure(kind, detail.into(), status, code.into(), None, None)
    }

    // Returns: It with its reset time (seconds since 1970).
    pub fn until(mut self, py: Python<'py>, reset: Option<f64>) -> Self {
        self.4 = reset.map(|reset| PyFloat::new(py, reset).into_any());
        self
    }
}

pub fn number<'py>(py: Python<'py>, n: i64) -> Any<'py> {
    PyInt::new(py, n).into_any()
}

// Returns: ``status or n``.
fn status_or<'py>(py: Python<'py>, status: Option<&Any<'py>>, n: i64) -> PyResult<Any<'py>> {
    match status {
        Some(status) if status.is_truthy()? => Ok(status.clone()),
        _ => Ok(number(py, n)),
    }
}

// Returns: ``value`` as a whole number to compare: the nearest one that fits.
pub fn near(value: &Any<'_>) -> PyResult<i64> {
    match value.extract() {
        Ok(n) => Ok(n),
        Err(_) => Ok(if value.gt(0)? { i64::MAX } else { i64::MIN }),
    }
}

// Returns: A turn Haskap ended at the idle bound: an AMBIGUOUS failure with the bound that fired
//   (``error["haskapIdle"]``).
#[pyfunction]
pub fn idle_failure<'py>(error: &Any<'py>) -> PyResult<Failure<'py>> {
    let fired = or_empty(get(error, "haskapIdle")?)?;
    let seconds = get(&fired, "bound_seconds")?;
    let message = get(error, "message")?;
    let detail = if message.is_truthy()? {
        crate::data::string(&message)?
    } else {
        "the provider stopped responding".into()
    };
    let mut made = Failure::new(AMBIGUOUS, detail, None, "haskapStreamIdle");
    if is_number(&seconds) {
        made.5 = Some(float(&seconds)?);
    }
    Ok(made)
}

// Returns: The turn error's ``codexErrorInfo`` name and the HTTP status it carries (None when absent).
fn info<'py>(error: &Any<'py>) -> PyResult<(Text, Option<Any<'py>>)> {
    let info = get(error, "codexErrorInfo")?;
    if info.is_instance_of::<PyString>() {
        return Ok((info.extract()?, None));
    }
    let Some((name, body)) = as_dict(&info).and_then(|info| info.iter().next()) else {
        return Ok((Text::default(), None));
    };
    let status = match body.cast::<PyDict>() {
        Ok(body) => get(body, "httpStatusCode")?,
        Err(_) => return Ok((name.extract()?, None)),
    };
    let status = if status.is_none() {
        None
    } else {
        Some(status.py().get_type::<PyInt>().call1((status,))?)
    };
    Ok((name.extract()?, status))
}

// Returns: When the plan's exhausted windows reset, from the provider's snapshot: the latest future ``resetsAt``
//   among the ``primary`` and ``secondary`` windows at 100%, or None.
#[pyfunction]
#[pyo3(signature = (rate_limits, at = None))]
fn exhausted_reset(rate_limits: &Any<'_>, at: Option<f64>) -> PyResult<Option<f64>> {
    let at = at.filter(|at| *at != 0.0).unwrap_or_else(now);
    let limits = or_empty(rate_limits.clone())?;
    let mut latest: Option<f64> = None;
    for key in ["primary", "secondary"] {
        let window = or_empty(get(&limits, key)?)?;
        let used = get(&window, "usedPercent")?;
        let used = if used.is_truthy()? {
            float(&used)?
        } else {
            0.0
        };
        if used < 100.0 || used.is_nan() {
            continue;
        }
        let reset = get(&window, "resetsAt")?;
        if !reset.is_truthy()? {
            continue;
        }
        let reset = float(&reset)?;
        if reset > at && latest.is_none_or(|l| reset > l) {
            latest = Some(reset);
        }
    }
    Ok(latest)
}

// Returns: ``error.code`` from a JSON error body the runtime passed on verbatim, or "".
fn body_code(py: Python<'_>, detail: &Text) -> PyResult<Text> {
    let body = match loads(detail.into_pyobject(py)?.as_any()) {
        Ok(body) => body,
        Err(e) if e.is_instance_of::<PyValueError>(py) => return Ok(Text::default()),
        Err(e) => return Err(e),
    };
    let Some(error) = as_dict(&body)
        .map(|body| dict_at(&body, "error"))
        .transpose()?
        .flatten()
    else {
        return Ok(Text::default());
    };
    text(&get(&error, "code")?)
}

// Returns: Whether ``code`` stands in ``detail`` as a word of its own.
fn names(detail: &[u8], code: &str) -> bool {
    let part = |b: Option<&u8>| b.is_some_and(|b| b.is_ascii_alphanumeric() || *b == b'_');
    memmem::find_iter(detail, code.as_bytes()).any(|at| {
        let before = at.checked_sub(1).and_then(|before| detail.get(before));
        !part(before) && !part(detail.get(at + code.len()))
    })
}

// Returns: A documented Sign in with ChatGPT code named in the error text (also in a JSON body after the runtime's
//   own prefix), else a known limit wording's code; "" otherwise.
fn words_code(detail: &Text) -> &'static str {
    let named = SIWC_CODES
        .iter()
        .find(|(code, _)| names(detail.as_ref(), code));
    if let Some((code, _)) = named {
        return code;
    }
    let read = soft(detail);
    LIMIT_WORDS
        .iter()
        .find(|(words, _)| words.is_match(&read))
        .map_or("", |(_, code)| code)
}

// Returns: A Codex turn's failure from its ``TurnError`` (``codexErrorInfo``, HTTP status, a JSON body passed
//   through, the known wordings) and the rate-limit snapshot, in this order: idle bound; Sign in with ChatGPT codes;
//   usage limit (code, a window at 100%, or a reached type) as EXHAUSTED; rate limit; other 429 as RATE_UNKNOWN; 401
//   AUTH; 403 and policy codes REFUSED; 404 UNSUPPORTED; 400 REFUSED; server errors OUTAGE; Haskap's own codes
//   (request bound, search limit, tool boundary, time limit) and session errors; otherwise AMBIGUOUS.
#[pyfunction]
fn classify<'py>(error: Any<'py>, rate_limits: Any<'py>) -> PyResult<Failure<'py>> {
    let py = error.py();
    let (error, limits) = (or_empty(error)?, or_empty(rate_limits)?);
    let (mut code, status) = info(&error)?;
    if code.is("haskapStreamIdle") {
        return idle_failure(&error);
    }
    let detail = text(&get(&error, "message")?)?;
    let reset = exhausted_reset(&limits, None)?;
    let mut body = body_code(py, &detail)?;
    if body.is("") {
        body = words_code(&detail).into();
    }
    if let Some((_, kind)) = SIWC_CODES.iter().find(|(known, _)| body.is(known)) {
        let reset = reset.filter(|_| *kind == EXHAUSTED);
        return Ok(Failure::new(kind, detail, status, body).until(py, reset));
    }
    let reached = get(&limits, "rateLimitReachedType")?;
    if body.is("usageLimitExceeded") {
        code = body;
    }
    if code.is("usageLimitExceeded") || reset.is_some() || reached.is_truthy()? {
        let status = status_or(py, status.as_ref(), 429)?;
        let code = if code.is("") { text(&reached)? } else { code };
        return Ok(Failure::new(EXHAUSTED, detail, Some(status), code).until(py, reset));
    }
    if code.is("rateLimitExceeded") {
        let status = status_or(py, status.as_ref(), 429)?;
        return Ok(Failure::new(LIMITED, detail, Some(status), code));
    }
    let http = status.as_ref().map(near).transpose()?;
    if http == Some(429) {
        let detail = if detail.is("") {
            "429 Too Many Requests".into()
        } else {
            detail
        };
        return Ok(Failure::new(
            RATE_UNKNOWN,
            detail,
            Some(number(py, 429)),
            code,
        ));
    }
    if code.is("unauthorized") || http == Some(401) {
        let status = status_or(py, status.as_ref(), 401)?;
        return Ok(Failure::new(AUTH, detail, Some(status), code));
    }
    let one_of = |names: &[&str]| names.iter().any(|name| code.is(name));
    let outage = ["serverOverloaded", "internalServerError", "flexUnavailable"];
    let kind = if http == Some(403) || one_of(&SAFETY_CODES) {
        REFUSED
    } else if http == Some(404) {
        UNSUPPORTED
    } else if http == Some(400) {
        REFUSED
    } else if one_of(&outage) || http.is_some_and(|http| http >= 500) {
        OUTAGE
    } else if code.is("haskapRequestBound") {
        BOUND
    } else if code.is("haskapToolBoundary") {
        // The runtime ran a tool its session was not granted (a web search without the grant): refused, never
        // retried as a transport error.
        REFUSED
    } else if one_of(&[
        // Stopped by Haskap at a search past the session's allowance (search_cap): the role's, never the account's.
        "haskapSearchLimit",
        "contextWindowExceeded",
        "sessionBudgetExceeded",
        "tooManyDenials",
        "sandboxError",
        "threadRollbackFailed",
        // The turn's own time limit: the role's, as on Claude Code and the Kimi Code CLI (Codex makes no retries it
        // could have been in).
        "haskapTimeout",
    ]) {
        ROLE
    } else {
        let detail = if detail.is("") {
            "the turn failed without a reason".into()
        } else {
            detail
        };
        return Ok(Failure::new(AMBIGUOUS, detail, status, code));
    };
    Ok(Failure::new(kind, detail, status, code))
}

// What harness/subscription/classify.py calls.
#[pymodule(name = "classify")]
pub mod part {
    #[pymodule_export]
    use super::{classify, exhausted_reset, idle_failure};
}

#[cfg(test)]
mod tests {
    use super::*;

    #[test]
    fn a_limit_is_read_only_from_its_own_words() {
        for (said, code) in [
            (
                "x: The user has REACHED their Subscription Sharing usage limit.",
                SHARING_LIMIT,
            ),
            ("You\u{2019}ve hit your usage limit", "usageLimitExceeded"),
            ("overreached their Subscription Sharing usage limit", ""),
            ("You've hit your usage limits", ""),
            (
                "{\"code\":\"subscription_sharing_invalid_user\"}",
                "subscription_sharing_invalid_user",
            ),
            ("a_subscription_sharing_invalid_user", ""),
        ] {
            assert_eq!(words_code(&said.into()), code, "{said}");
        }
    }
}
