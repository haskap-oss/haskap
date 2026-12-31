// harness/platform/shared/native/src/providers/zai.rs
// Purpose: What Z.ai's business codes and answers mean, and how a refusal is classified
//   (harness/providers/zai.py names the sources).
// Used by: harness/providers/zai.py, through harness/platform/shared/native/src/lib.rs;
//   subscription/claude_runtime.rs.

use std::sync::LazyLock;

use pyo3::exceptions::PyValueError;
use pyo3::prelude::*;
use pyo3::types::{PyBytes, PyDict, PyInt, PyString};
use regex::Regex;

use crate::data::{Any, as_dict, text};
use crate::py::{Text, get, loads};
use crate::subscription::classify::{
    AMBIGUOUS, AUTH, EXHAUSTED, Failure, LIMITED, OUTAGE, RATE_UNKNOWN, REFUSED, ROLE, UNSUPPORTED,
    near, number,
};
use crate::subscription::{any_case, first, float, now, pattern, soft, word};

// Every Z.ai business code Haskap acts on: its kind, the code Haskap records, what it is. Anything else is
// classified by its HTTP status alone (``classify``: a rate limit of unknown kind, an outage or a refusal), never as
// a usage limit. No kind means "decided by the route" (see ``classify``).
type Code = (
    &'static str,
    Option<&'static str>,
    &'static str,
    &'static str,
);
#[rustfmt::skip]
const CODES: [Code; 34] = [
    ("1000", Some(AUTH), "zai_auth_failed", "Z.ai rejected the API key"),
    ("1001", Some(AUTH), "zai_auth_missing", "Z.ai received no credential"),
    ("1003", Some(AUTH), "zai_auth_expired", "Z.ai says the token expired"),
    ("1005", Some(REFUSED), "zai_two_factor", "Z.ai asks for a second verification step"),
    ("1220", Some(REFUSED), "zai_no_permission", "the account may not use this API"),
    ("1113", None, "zai_no_balance", "no balance or resource package"),
    ("1309", Some(AUTH), "zai_plan_expired", "the GLM Coding Plan package has expired"),
    ("1314", Some(AUTH), "zai_enterprise_expired", "the enterprise package has expired"),
    ("1315", Some(REFUSED), "zai_key_scope", "this key is limited to enterprise coding scenarios"),
    ("1302", Some(LIMITED), "zai_rate_limit", "Z.ai rate limit"),
    ("1305", Some(OUTAGE), "zai_overloaded", "Z.ai says its service is overloaded"),
    ("1313", Some(REFUSED), "zai_fair_usage", "the account's usage pattern breaks the Fair Usage Policy"),
    ("1308", Some(EXHAUSTED), "zai_usage_limit", "a usage limit was reached"),
    ("1310", Some(EXHAUSTED), "zai_weekly_limit", "the weekly or monthly limit is used up"),
    ("1316", Some(EXHAUSTED), "zai_5h_limit", "the 5-hour limit is used up"),
    ("1317", Some(EXHAUSTED), "zai_7d_limit", "the 7-day limit is used up"),
    ("1318", Some(EXHAUSTED), "zai_5h_limit", "the 5-hour limit is used up"),
    ("1319", Some(EXHAUSTED), "zai_7d_limit", "the 7-day limit is used up"),
    ("1320", Some(EXHAUSTED), "zai_5h_limit", "the 5-hour limit is used up"),
    ("1321", Some(EXHAUSTED), "zai_7d_limit", "the 7-day limit is used up"),
    ("1211", Some(UNSUPPORTED), "zai_unknown_model", "Z.ai does not know this model code"),
    ("1212", Some(UNSUPPORTED), "zai_call_method", "the model does not support this call method"),
    ("1221", Some(UNSUPPORTED), "zai_api_offline", "the API has been taken offline"),
    ("1222", Some(UNSUPPORTED), "zai_api_missing", "the API does not exist"),
    ("1311", Some(UNSUPPORTED), "zai_plan_model", "the current plan does not include this model"),
    ("1301", Some(REFUSED), "zai_content_filter", "Z.ai's content filter flagged the input or output"),
    ("1261", Some(ROLE), "zai_prompt_too_long", "the prompt is too long for the model"),
    ("1210", Some(REFUSED), "zai_bad_parameter", "an API parameter is invalid"),
    ("1213", Some(REFUSED), "zai_missing_parameter", "a required parameter was not received"),
    ("1214", Some(REFUSED), "zai_invalid_parameter", "a parameter value is invalid"),
    ("1215", Some(REFUSED), "zai_parameter_conflict", "two parameters cannot be set together"),
    ("1200", Some(OUTAGE), "zai_server_error", "Z.ai's API call failed on its side"),
    ("1230", Some(OUTAGE), "zai_process_error", "Z.ai's call processing failed"),
    ("1234", Some(OUTAGE), "zai_network_error", "Z.ai reported a transient network error"),
];

// How a streamed answer ends abnormally: ``finish_reason`` values the Chat Completions reference lists beside stop,
// tool_calls and length. A client library may read any of them as a normal stop, so the egress proxy ends such a
// stream with an error instead (harness.runtime.proxy).
#[rustfmt::skip]
const ABNORMAL_FINISH: [(&str, &str, &str, &str); 3] = [
    ("network_error", OUTAGE, "zai_stream_network_error",
     "Z.ai ended the stream with a network error before the answer was complete"),
    ("model_context_window_exceeded", ROLE, "zai_context_exceeded", "the model's context window was exceeded"),
    ("sensitive", REFUSED, "zai_content_filter", "Z.ai's content filter ended the answer"),
];

static CODE: LazyLock<Regex> = LazyLock::new(|| pattern(r#""code"\s*:\s*"?(\d{4})"?"#));
static STATUS: LazyLock<Regex> = LazyLock::new(|| {
    let words = any_case("API Error|HTTP|status");
    pattern(&format!(r"<{words}[: ]+(\d{{3}})>"))
});
static ISO: LazyLock<Regex> = LazyLock::new(|| {
    pattern(r"(\d{4}-\d{2}-\d{2}[T ]\d{2}:\d{2}:\d{2}(?:\.\d+)?)\s*(Z|[+-]\d{2}:?\d{2})")
});
static RESET_AT: LazyLock<Regex> = LazyLock::new(|| pattern(r"reset at\s+(\d{10}|\d{13})>"));

// Returns: The row of business code ``code``.
pub fn known(code: &Text) -> Option<&'static Code> {
    CODES.iter().find(|(known, ..)| code.is(known))
}

type Row = (
    &'static str,
    (Option<&'static str>, &'static str, &'static str),
);

// Returns: The table as harness/providers/zai.py names it.
#[pyfunction]
fn codes() -> Vec<Row> {
    CODES
        .iter()
        .map(|(code, kind, recorded, said)| (*code, (*kind, *recorded, *said)))
        .collect()
}

#[pyfunction]
fn abnormal_finish() -> Vec<(&'static str, (&'static str, &'static str, &'static str))> {
    ABNORMAL_FINISH
        .map(|(why, kind, code, said)| (why, (kind, code, said)))
        .into()
}

// Returns: ``(business code, message)`` from an error body: a decoded JSON object, or text carrying one, as Claude
//   Code prints a refusal (``API Error: 429 {"error": ...}``). Without parsable JSON the code is taken from a
//   ``"code": NNNN`` in the text and the message is the first 400 characters. Nothing is inferred from wording.
//   ("", "") when no code or message is found.
#[pyfunction]
pub fn error_of(body: &Any<'_>) -> PyResult<(Text, Text)> {
    let py = body.py();
    let said: Text = if let Ok(raw) = body.cast::<PyBytes>() {
        String::from_utf8_lossy(raw.as_bytes()).into_owned().into()
    } else if body.is_instance_of::<PyString>() {
        body.extract()?
    } else {
        return fields_of(body);
    };
    let raw: &[u8] = said.as_ref();
    let from = raw.iter().position(|b| *b == b'{');
    let to = raw.iter().rposition(|b| *b == b'}');
    if let (Some(from), Some(to)) = (from, to)
        && from < to
    {
        match loads(Text::part(&raw[from..=to]).into_pyobject(py)?.as_any()) {
            Ok(doc) => return fields_of(&doc),
            Err(e) if e.is_instance_of::<PyValueError>(py) => (),
            Err(e) => return Err(e),
        }
    }
    let read = soft(&said);
    let code = CODE.captures(&read).and_then(|m| m.get(1));
    Ok((
        code.map_or_else(Text::default, |code| code.as_str().into()),
        first(&said, 400),
    ))
}

// Returns: The code and message of a decoded error body.
fn fields_of(doc: &Any<'_>) -> PyResult<(Text, Text)> {
    let Some(doc) = as_dict(doc) else {
        return Ok(Default::default());
    };
    let error = get(&doc, "error")?;
    if error.is_instance_of::<PyDict>() {
        return Ok((
            text(&get(&error, "code")?)?,
            text(&get(&error, "message")?)?,
        ));
    }
    if error.is_instance_of::<PyString>() {
        return Ok((Text::default(), error.extract()?));
    }
    if !doc.contains("code")? {
        return Ok(Default::default());
    }
    let mut message = get(&doc, "message")?;
    if !message.is_truthy()? {
        message = get(&doc, "msg")?;
    }
    Ok((text(&get(&doc, "code")?)?, text(&message)?))
}

// Returns: The HTTP status Claude Code printed with a refusal, or None.
#[pyfunction]
pub fn status_of<'py>(py: Python<'py>, text: Option<Text>) -> PyResult<Option<Any<'py>>> {
    let text = text.unwrap_or_default();
    let read = soft(&text);
    let Some(status) = STATUS.captures(&read).and_then(|m| m.get(1)) else {
        return Ok(None);
    };
    // (Python's digits are every script's: it reads them.)
    Ok(Some(py.get_type::<PyInt>().call1((status.as_str(),))?))
}

// Returns: The reset time a limit refusal states, as a Unix time, only when unambiguous: an RFC 3339 time with its
//   offset, or a Unix timestamp after "reset at"; None when absent, invalid or not in the future. Z.ai documents the
//   text but not the time's format or zone, so a time without an offset is not guessed at.
#[pyfunction]
#[pyo3(signature = (message, at = None))]
fn reset_in(py: Python<'_>, message: Option<Text>, at: Option<f64>) -> PyResult<Option<f64>> {
    let at = at.unwrap_or_else(now);
    let message = message.unwrap_or_default();
    let read = soft(&message);
    if let Some(m) = ISO.captures(&read) {
        let zone = match &m[2] {
            "Z" => "+00:00".to_owned(),
            zone if zone.contains(':') => zone.to_owned(),
            zone => {
                let hours: String = zone.chars().take(3).collect();
                format!("{hours}:{}", zone.chars().skip(3).collect::<String>())
            }
        };
        let stamp = m[1].replace(' ', "T") + &zone;
        let read = || -> PyResult<f64> {
            let dt = py.import("datetime")?;
            dt.getattr("datetime")?
                .call_method1("fromisoformat", (stamp,))?
                .call_method1("astimezone", (dt.getattr("UTC")?,))?
                .call_method0("timestamp")?
                .extract()
        };
        return match read() {
            Ok(reset) => Ok(Some(reset).filter(|reset| *reset > at)),
            Err(e) if e.is_instance_of::<PyValueError>(py) => Ok(None),
            Err(e) => Err(e),
        };
    }
    let Some(stamp) = RESET_AT.captures(&read).and_then(|m| m.get(1)) else {
        return Ok(None);
    };
    let v = float(&word(py, stamp.as_str()))?;
    let v = if v > 1e11 { v / 1000.0 } else { v };
    Ok(Some(v).filter(|v| *v > at))
}

// Returns: The failure a Z.ai answer is, or None for a status below 400.
// Inputs: ``route`` is ``glm`` (API) or ``glm-coding`` (Coding Plan): 1113 is no balance (EXHAUSTED) on the API, and
//   on the plan no active package or balance for the region (EXHAUSTED too, with no reset time: a usage limit the
//   chain moves past, never a refused key), and a usage-window code on the API is REFUSED (only the plan has usage
//   windows). ``retry_after`` is the provider's own, as a Unix time.
//   A code of the table is a failure with status 429 when none was given; else the HTTP status alone says it (401
//   AUTH; 429 rate limit of unknown kind; 5xx OUTAGE; 404 UNSUPPORTED; 400, 403, 413, 422 REFUSED; else AMBIGUOUS).
#[pyfunction]
#[pyo3(signature = (status, body, route, retry_after = None, at = None))]
pub fn classify<'py>(
    status: Option<Any<'py>>,
    body: &Any<'py>,
    route: &str,
    retry_after: Option<Any<'py>>,
    at: Option<f64>,
) -> PyResult<Option<Failure<'py>>> {
    let py = body.py();
    let http = status.as_ref().map(near).transpose()?;
    if http.is_some_and(|http| http < 400) {
        return Ok(None);
    }
    let (code, message) = error_of(body)?;
    let detail = match &status {
        _ if !message.is("") => message.clone(),
        Some(status) if status.is_truthy()? => format!("HTTP {status}").into(),
        _ => "the request failed".into(),
    };
    if let Some((code, kind, recorded, _)) = known(&code) {
        let api = route == "glm";
        let (kind, recorded) = match kind {
            Some(kind) => (*kind, *recorded),
            None if api => (EXHAUSTED, "zai_no_balance_api"),
            None => (EXHAUSTED, "zai_no_balance_plan"),
        };
        // A usage window is the Coding Plan's; on the API the same code is not a subscription limit and nothing may
        // fall back from it.
        let shown = if kind == EXHAUSTED && api && *code != "1113" {
            REFUSED
        } else {
            kind
        };
        let status = match status {
            Some(status) if status.is_truthy()? => status,
            _ => number(py, 429),
        };
        let mut failure = Failure::new(shown, detail, Some(status), recorded);
        if kind == EXHAUSTED {
            failure = failure.until(py, reset_in(py, Some(message), at)?);
        } else if let Some(at) = retry_after
            && kind == LIMITED
            && at.is_truthy()?
        {
            failure.4 = Some(at);
        }
        return Ok(Some(failure));
    }
    let same = status.clone();
    Ok(Some(match http {
        Some(401) => Failure::new(AUTH, detail, Some(number(py, 401)), "zai_401"),
        Some(429) => {
            let status = Some(number(py, 429));
            let mut failure = Failure::new(RATE_UNKNOWN, detail, status, "zai_429_unknown");
            failure.4 = retry_after;
            failure
        }
        Some(500..) => Failure::new(OUTAGE, detail, same, "zai_5xx"),
        Some(404) => Failure::new(UNSUPPORTED, detail, same, "zai_404"),
        Some(http @ (400 | 403 | 413 | 422)) => {
            Failure::new(REFUSED, detail, same, format!("zai_{http}"))
        }
        _ => Failure::new(AMBIGUOUS, detail, same, "zai_unknown"),
    }))
}

// What harness/providers/zai.py calls.
#[pymodule(name = "zai")]
pub mod part {
    #[pymodule_export]
    use super::{abnormal_finish, classify, codes, error_of, reset_in, status_of};
}
