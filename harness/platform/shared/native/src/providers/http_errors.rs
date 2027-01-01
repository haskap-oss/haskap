// harness/platform/shared/native/src/providers/http_errors.rs
// Purpose: What a provider's HTTP error answer is, in Haskap's failure kinds, and when its headers say a limit resets.
//   Where each rule comes from, and what is never taken for a confirmed limit: harness/providers/limits.py.
// Used by: harness/providers/limits.py.

use std::sync::LazyLock;

use pyo3::exceptions::{PyTypeError, PyValueError};
use pyo3::prelude::*;
use pyo3::types::PyDict;
use regex::Regex;

use crate::data::{Any, string};
use crate::providers::zai;
use crate::py::{Text, instant, words};
use crate::subscription::classify::{
    AMBIGUOUS, AUTH, EXHAUSTED, Failure, LIMITED, OUTAGE, RATE_UNKNOWN, REFUSED, ROLE, UNSUPPORTED,
};
use crate::subscription::{float, now, soft, word as python_word};
use crate::sum::Sum;
use crate::val::{Val, word};

// (status, documented message start, kind, code recorded for it)
type Documented = (i64, &'static str, &'static str, &'static str);
#[rustfmt::skip]
const KIMI_CODE: [Documented; 13] = [
    (401, "the api key appears to be invalid", AUTH, "kimi_invalid_key"),
    (401, "invalid authentication", AUTH, "kimi_invalid_authentication"),
    (401, "your current subscription does not have access", UNSUPPORTED, "kimi_plan_access"),
    (401, "your current plan supports only", UNSUPPORTED, "kimi_plan_context"),
    (401, "your model id does not exist", UNSUPPORTED, "kimi_model_id"),
    (404, "not found the model", UNSUPPORTED, "kimi_code_model"),
    (402, "we're unable to verify your membership", AMBIGUOUS, "kimi_membership_unverified"),
    (403, "you've reached your 5-hour usage limit", EXHAUSTED, "kimi_5h_window"),
    (403, "you've reached your weekly", EXHAUSTED, "kimi_weekly_quota"),
    (403, "you've reached your monthly usage limit", EXHAUSTED, "kimi_monthly_quota"),
    (403, "you've reached your concurrent request limit", LIMITED, "kimi_concurrency"),
    (429, "we're receiving too many requests", LIMITED, "kimi_too_many_requests"),
    (429, "the engine is currently overloaded", OUTAGE, "kimi_engine_overloaded"),
];

// Kimi Platform's documented error types (platform.kimi.ai/docs/api/errors).
const KIMI_PLATFORM: [(&str, &str); 8] = [
    ("invalid_authentication_error", AUTH),
    ("incorrect_api_key_error", AUTH),
    ("permission_denied_error", REFUSED),
    ("resource_not_found_error", UNSUPPORTED),
    ("content_filter", REFUSED),
    ("engine_overloaded_error", OUTAGE),
    ("rate_limit_reached_error", LIMITED),
    // Insufficient balance: a per-token route has run out of money. Not a subscription limit, and nothing to fall back
    // from.
    ("exceeded_current_quota_error", EXHAUSTED),
];

// OpenAI's error codes (developers.openai.com/api/docs/guides/error-codes, 2026-10-10): the billing 429s, which retrying
// does not end, by ``error.code`` ("The broader error.type can still be insufficient_quota").
const OPENAI_BALANCE: [&str; 2] = ["insufficient_quota", "credit_balance_exhausted"];
const OPENAI_SPEND_LIMIT: [&str; 3] = [
    "organization_spend_limit_exceeded",
    "project_spend_limit_exceeded",
    "organization_usage_limit_exceeded",
];

// What an error answer says of itself: its message, its type and code, details.error_code, and ``kind``, which is the
// type or else the code.
#[derive(Default)]
struct Said {
    message: Text,
    kind: Text,
    types: Text,
    code: Text,
    detail: Text,
    // Whether the answer has an error object, as OpenAI and Anthropic document theirs.
    shaped: bool,
}

impl Said {
    fn of(body: &Val) -> PyResult<Self> {
        let mut said = Said::default();
        match body.get("error") {
            Some(e @ Val::Dict(_)) => {
                said.shaped = true;
                said.message = word(e.get("message"))?;
                said.types = word(e.get("type"))?;
                said.code = word(e.get("code"))?;
                said.detail = word(e.get("details").and_then(|d| d.get("error_code")))?;
                said.kind = if said.types.is_empty() {
                    said.code.clone()
                } else {
                    said.types.clone()
                };
            }
            Some(Val::Str(e)) => said.message = e.clone(),
            _ => said.message = word(body.get("message"))?,
        }
        Ok(said)
    }

    // Returns: Its message, ``other`` without one.
    fn or(&self, other: &str) -> Text {
        if self.message.is_empty() {
            other.into()
        } else {
            self.message.clone()
        }
    }
}

fn among(text: &Text, of: &[&str]) -> bool {
    of.iter().any(|one| text.is(one))
}

// What a failure is: its kind, the code recorded for it, and whether the reset the provider gave goes with it.
type Is = (&'static str, &'static str, bool);

// Returns: Which of the answers OpenAI documents this is, each of which needs an action of its own; None for another.
//   Codes that OpenAI's current error page does not list are matched where answers carry them.
fn openai(status: i64, said: &Said, low: &str) -> Option<Is> {
    let (code, kind) = (&said.code, &said.types);
    let is = |kind: &'static str, code: &'static str| Some((kind, code, false));
    if among(code, &OPENAI_SPEND_LIMIT) {
        return is(EXHAUSTED, "openai_spend_limit");
    }
    if among(code, &OPENAI_BALANCE) || among(kind, &OPENAI_BALANCE) {
        return is(EXHAUSTED, "openai_insufficient_quota");
    }
    if code.is("mismatched_project") || low.contains("openai-project header") {
        return is(AUTH, "openai_project_mismatch");
    }
    let organization = [
        "no such organization",
        "you must be a member of an organization",
        "openai-organization header",
    ];
    if among(code, &["invalid_organization", "no_organization"])
        || organization.iter().any(|start| low.starts_with(start))
    {
        return is(AUTH, "openai_organization");
    }
    if status == 401 && words(low).any(|w| w == "ip") && low.contains("not authorized") {
        return is(REFUSED, "openai_ip_not_allowed");
    }
    if status == 401 {
        return is(AUTH, "openai_invalid_key");
    }
    if code.is("unsupported_country_region_territory")
        || low.starts_with("country, region, or territory not supported")
    {
        return is(REFUSED, "openai_unsupported_region");
    }
    if low.contains("must be verified") {
        // Organization verification (developers.openai.com/api/docs/guides/image-generation, /reasoning): a model, or a
        // feature of one, that the organization may use once verified.
        return is(UNSUPPORTED, "openai_verification_required");
    }
    if code.is("model_not_found") || (matches!(status, 403 | 404) && low.contains("model")) {
        return is(UNSUPPORTED, "openai_model_not_found");
    }
    let limited = among(code, &["rate_limit_exceeded", "slow_down"])
        || among(kind, &["rate_limit_error", "requests", "tokens"]);
    // Retried by the client and kept until the reset OpenAI's headers give; as every API 429, not taken for a plan's
    // confirmed limit.
    (status == 429 && limited).then_some((RATE_UNKNOWN, "openai_rate_limit", true))
}

// Returns: Which of Anthropic's answers this is, by ``error.type`` and the documented messages
//   (platform.claude.com/docs/en/api/errors, /rate-limits, read 2026-10-10); None for another.
fn anthropic(status: i64, said: &Said, low: &str) -> Option<Is> {
    let kind = |name: &str| said.types.is(name);
    let is = |kind: &'static str, code: &'static str| Some((kind, code, false));
    if low.starts_with("anthropic-workspace-id is required") {
        return is(AUTH, "anthropic_workspace_required");
    }
    if low.starts_with("anthropic-workspace-id header must be") {
        return is(AUTH, "anthropic_workspace_invalid");
    }
    if kind("not_found_error") && low.starts_with("workspace ") {
        return is(AUTH, "anthropic_workspace_not_found");
    }
    if kind("billing_error")
        || (matches!(status, 400 | 402) && low.starts_with("your credit balance is too low"))
    {
        return is(EXHAUSTED, "anthropic_credit_balance");
    }
    if status == 400 && low.starts_with("you have reached your specified api usage limits") {
        return is(EXHAUSTED, "anthropic_usage_limit");
    }
    if kind("rate_limit_error") && said.detail.is("enforced_spend_limit_reached") {
        // The tier's monthly spend cap: no retry-after, nothing to wait for.
        return is(EXHAUSTED, "anthropic_spend_cap");
    }
    if kind("authentication_error") || status == 401 {
        return is(AUTH, "anthropic_invalid_key");
    }
    if kind("not_found_error") {
        return is(UNSUPPORTED, "anthropic_model_not_found");
    }
    if kind("permission_error") {
        return is(REFUSED, "anthropic_permission");
    }
    if kind("rate_limit_error") {
        // A rate limit, or the tier's spend cap when the answer carries no detail: kept until the provider's
        // ``retry-after`` or reset headers.
        return Some((RATE_UNKNOWN, "anthropic_rate_limit", true));
    }
    if kind("overloaded_error") {
        return is(OUTAGE, "anthropic_overloaded");
    }
    None
}

// Returns: The failure an error answer of connection ``adapter`` is (harness.providers.limits.classify_http), None for a
//   status below 400; ``reset`` goes with the kinds that end by themselves.
#[pyfunction]
fn classify<'py>(
    adapter: &str,
    status: &Any<'py>,
    body: &Any<'py>,
    reset: Option<Any<'py>>,
) -> PyResult<Option<Failure<'py>>> {
    let py = body.py();
    let http: i64 = status.extract()?;
    if http < 400 {
        return Ok(None);
    }
    if matches!(adapter, "glm" | "glm-coding") {
        return zai::classify(Some(status.clone()), body, adapter, reset, None);
    }
    // (A body that is no object, as the bytes of a page a proxy answered with, says nothing.)
    let body: Val = if body.is_instance_of::<PyDict>() {
        body.extract()?
    } else {
        Val::None
    };
    let said = Said::of(&body)?;
    let low = said.message.trimmed().lower(py)?;
    let low = soft(&low).replace('\u{2019}', "'");
    let message = || said.message.clone();
    let kind = || said.kind.clone();
    let none = Text::default;
    let (is, detail, code, with_reset) = match (adapter, http) {
        // OpenRouter's documented insufficient-credit refusal. Kept as a balance limit, so that repeated tries never
        // burn the request budget.
        ("openrouter", 402) => (
            EXHAUSTED,
            said.or("OpenRouter has insufficient credits."),
            "openrouter_insufficient_credits".into(),
            false,
        ),
        ("kimi-code", _) => {
            let mut known = KIMI_CODE.into_iter();
            let known = known.find(|(status, start, ..)| *status == http && low.starts_with(start));
            match (known, http) {
                (Some((_, _, is, code)), _) => (is, message(), code.into(), is == EXHAUSTED),
                (_, 401) => (
                    AUTH,
                    said.or("authentication refused"),
                    "kimi_401".into(),
                    false,
                ),
                (_, 500..) => (OUTAGE, message(), none(), false),
                // A 402, 403 or 429 whose message is not a documented one could be a limit, or not: recorded as
                // unknown, never as a confirmed limit.
                (_, 402 | 403 | 429) => (
                    RATE_UNKNOWN,
                    said.or(&format!("HTTP {http}")),
                    "kimi_undocumented".into(),
                    false,
                ),
                (_, 400 | 404 | 413 | 422) => (REFUSED, message(), none(), false),
                _ => (AMBIGUOUS, message(), none(), false),
            }
        }
        _ => {
            let platform = KIMI_PLATFORM.iter().find(|(name, _)| said.kind.is(name));
            let platform = platform.filter(|_| adapter == "kimi");
            // (Of an answer without an error object they know the status alone.)
            let own_low = if said.shaped { low.as_str() } else { "" };
            let own = match adapter {
                "openai" => openai(http, &said, own_low),
                "anthropic" => anthropic(http, &said, own_low),
                _ => None,
            };
            let own_message = || if said.shaped { message() } else { none() };
            match (platform, own, http) {
                (Some((_, is)), ..) => (*is, message(), kind(), *is == LIMITED),
                (_, Some((is, code @ "anthropic_rate_limit", with)), _) => {
                    (is, said.or("429 Too Many Requests"), code.into(), with)
                }
                (_, Some((is, code, with)), _) => (is, own_message(), code.into(), with),
                (_, _, 401) => (AUTH, message(), kind(), false),
                // Which limit it was is not said; a time to retry, when the provider gave one, is still the provider's.
                (_, _, 429) => (RATE_UNKNOWN, said.or("429 Too Many Requests"), kind(), true),
                (_, _, 404) => (UNSUPPORTED, message(), kind(), false),
                (_, _, 400 | 403 | 413 | 422) => (REFUSED, message(), kind(), false),
                (_, _, 500..) => (OUTAGE, message(), kind(), false),
                (_, _, 408) => (ROLE, message(), kind(), false),
                _ => (AMBIGUOUS, message(), kind(), false),
            }
        }
    };
    let mut made = Failure::new(is, detail, Some(status.clone()), code);
    made.4 = reset.filter(|_| with_reset);
    Ok(Some(made))
}

// Returns: The seconds of an OpenAI reset duration (``1s``, ``6m0s``, ``20ms``, ``1h2m3.5s``), None when the text is not
//   exactly one.
fn duration(raw: &str) -> Option<f64> {
    static PART: LazyLock<Regex> = LazyLock::new(|| {
        Regex::new(r"([0-9]+(?:\.[0-9]+)?)(ms|h|m|s)").expect("a pattern of this library")
    });
    let (mut sum, mut end) = (Sum::default(), 0);
    for part in PART.captures_iter(raw) {
        let all = part.get(0)?;
        if all.start() != end {
            return None;
        }
        end = all.end();
        let scale = match &part[2] {
            "h" => 3600.0,
            "m" => 60.0,
            "s" => 1.0,
            _ => 0.001,
        };
        sum.add(part[1].parse::<f64>().ok()? * scale);
    }
    (end > 0 && end == raw.len()).then(|| sum.total())
}

// Returns: When the provider says a limit resets, from its response ``headers``, as a Unix time, None when they say nothing
//   of use. Read in order: ``X-RateLimit-Reset`` (Kimi Platform, a Unix time); ``Retry-After`` (seconds or an HTTP date);
//   then, for a limit whose remaining count is 0, OpenAI's ``x-ratelimit-reset-requests`` and ``-tokens`` durations
//   and Anthropic's ``anthropic-ratelimit-*-reset`` times, the latest of them.
#[pyfunction]
fn reset_from_headers(headers: &Any<'_>, at: Option<f64>) -> PyResult<Option<f64>> {
    let py = headers.py();
    let at = at.unwrap_or_else(now);
    let header = |name: &str| -> PyResult<String> {
        let mut value = headers.call_method1("get", (name,))?;
        if !value.is_truthy()? {
            value = headers.call_method1("get", (name.to_ascii_lowercase(),))?;
        }
        if !value.is_truthy()? {
            return Ok(String::new());
        }
        Ok(soft(&string(&value)?.trimmed()).into_owned())
    };
    let number = |raw: &str| match float(&python_word(py, raw)) {
        Ok(n) => Ok(Some(n)),
        Err(e) if e.is_instance_of::<PyValueError>(py) => Ok(None),
        Err(e) => Err(e),
    };
    if let Some(time) = number(&header("X-RateLimit-Reset")?)?.filter(|t| *t > 1e9) {
        return Ok(Some(time));
    }
    let raw = header("Retry-After")?;
    if !raw.is_empty() {
        if let Some(seconds) = number(&raw)? {
            return Ok(Some(at + if seconds > 0.0 { seconds } else { 0.0 }));
        }
        let date = || -> PyResult<f64> {
            let read = py.import("email.utils")?;
            let date = read.call_method1("parsedate_to_datetime", (&raw,))?;
            date.call_method0("timestamp")?.extract()
        };
        match date() {
            Ok(time) => return Ok(Some(time)),
            Err(e)
                if e.is_instance_of::<PyValueError>(py) || e.is_instance_of::<PyTypeError>(py) => {}
            Err(e) => return Err(e),
        }
    }
    let mut latest: Option<f64> = None;
    let mut add = |time: f64| latest = Some(latest.map_or(time, |l| l.max(time)));
    for kind in ["requests", "tokens"] {
        if header(&format!("x-ratelimit-remaining-{kind}"))? == "0"
            && let Some(seconds) = duration(&header(&format!("x-ratelimit-reset-{kind}"))?)
        {
            add(at + seconds);
        }
    }
    for kind in ["requests", "tokens", "input-tokens", "output-tokens"] {
        if header(&format!("anthropic-ratelimit-{kind}-remaining"))? == "0"
            && let Some(time) = instant(&header(&format!("anthropic-ratelimit-{kind}-reset"))?)?
        {
            add(time);
        }
    }
    Ok(latest)
}

// What harness/providers/limits.py calls.
#[pymodule(name = "http_errors")]
pub mod part {
    #[pymodule_export]
    use super::{classify, reset_from_headers};
}
