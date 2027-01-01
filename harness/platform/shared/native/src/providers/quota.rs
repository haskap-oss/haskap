// harness/platform/shared/native/src/providers/quota.rs
// Purpose: A plan's usage as the person reads it on a connection's card: what Claude Code, Kimi Code, Z.ai and GitHub
//   Copilot answer when they are asked, read into one form, and the one reading kept for each connection, with the plan
//   the person chose where the provider names none.
// Used by: harness/providers/quota.py and its readers (quota_claude.py, quota_kimi.py, quota_zai.py, quota_copilot.py),
//   which ask the providers.

use std::path::PathBuf;

use pyo3::prelude::*;

use crate::data::{Any, call, dict};
use crate::providers::kept::{
    dict_at, finite, float, if_dict, left, maybe, of, put, read, round, texts, time_of, write,
    zoned,
};
use crate::providers::usage_windows::{name_of, shown};
use crate::py::{Text, joined};
use crate::said::Said;
use crate::subscription::first;
use crate::val::{Dict, Val, each_held, each_of, get, text_of, word};

const QUOTA: &str = "harness.providers.quota";
// A reading older than this is marked stale (usage moves with every request).
const STALE_AFTER_S: f64 = 15.0 * 60.0;

// Returns: The QuotaError ``code`` that says ``words`` (a saying, or plain text).
fn refusal<'py>(code: &str, words: Any<'py>) -> PyErr {
    let made = words
        .py()
        .import(QUOTA)
        .and_then(|m| m.getattr("QuotaError")?.call1((code, &words)));
    made.map_or_else(|e| e, PyErr::from_value)
}

// Returns: ``{"name": name, "raw": raw}``, None without a tier.
fn tier(raw: &Text, name: Text) -> Val {
    if raw.is_empty() {
        return Val::None;
    }
    let both = [("name", Val::Str(name)), ("raw", Val::Str(raw.clone()))];
    Val::Dict(of(both))
}

fn list(of: Vec<Dict>) -> Val {
    Val::List(of.into_iter().map(Val::Dict).collect())
}

// Returns: ``value``, None for nothing.
fn given(value: Option<&Val>) -> Val {
    value.cloned().unwrap_or_default()
}

// ------------------------------------------------------------------ Z.ai

const ZAI: &str = "harness.providers.quota_zai";

// Returns: One of Z.ai's ``limits`` as a window: its id and name by its type, unit and number, the share used and left
//   (one outside 0 to 100 percent is not known), the amounts, its reset in seconds, and ``remaining`` of the monthly
//   tool calls; None for a type Haskap does not know.
fn zai_window(item: &Dict) -> PyResult<Option<Dict>> {
    let kind = word(get(item, "type"))?;
    let (unit, number) = (get(item, "unit"), get(item, "number"));
    let is = |value: Option<&Val>, n: i64| value.is_some_and(|v| v.equals(n));
    let monthly = kind.is("TIME_LIMIT");
    let (id, name): (Text, Text) = if monthly {
        ("tools_month".into(), "Monthly tool calls".into())
    } else if !kind.is("TOKENS_LIMIT") && !kind.is("CREDIT_LIMIT") {
        return Ok(None);
    } else if is(unit, 3) && is(number, 5) {
        ("five_hour".into(), "5-hour window".into())
    } else if is(unit, 6) {
        ("weekly".into(), "Weekly window".into())
    } else {
        let written = |v: Option<&Val>| text_of(v.unwrap_or(&Val::None));
        let (unit_said, number_said) = (written(unit)?, written(number)?);
        let whole = |v: Option<&Val>| matches!(v, Some(Val::Int(_) | Val::Big(_) | Val::Bool(_)));
        let span = match unit {
            Some(u) if whole(unit) && u.equals(3) => "hour",
            Some(u) if whole(unit) && u.equals(5) => "month",
            _ => "",
        };
        let counted = whole(number) && number.is_some_and(Val::truthy) && !span.is_empty();
        let kind = if kind.is("CREDIT_LIMIT") {
            "credit_limit"
        } else {
            "tokens_limit"
        };
        (
            joined(&[&kind, &"_", &unit_said, &"_", &number_said]),
            if counted {
                joined(&[&number_said, &"-", &span, &" window"])
            } else {
                "Plan window".into()
            },
        )
    };
    let used = finite(get(item, "percentage")).filter(|p| (0.0..=100.0).contains(p));
    let reset = finite(get(item, "nextResetTime"));
    let what = match () {
        () if monthly => "calls",
        () if kind.is("CREDIT_LIMIT") => "credits",
        () => "tokens",
    };
    let mut out = of([
        ("id", Val::Str(id)),
        ("name", Val::Str(name)),
        ("kind", Val::Str(kind)),
        ("used_percent", maybe(used)),
        ("remaining_percent", left(used)),
        ("used", maybe(finite(get(item, "currentValue")))),
        ("limit", maybe(finite(get(item, "usage")))),
        ("unit", Val::str(what)),
        (
            "resets_at",
            maybe(reset.map(|r| if r > 1e11 { r / 1000.0 } else { r })),
        ),
    ]);
    if let Some(remaining) = finite(get(item, "remaining")).filter(|_| monthly) {
        put(&mut out, "remaining", Val::Float(remaining));
    }
    Ok(Some(out))
}

// Returns: Z.ai's quota answer as a reading, {tier, windows}.
// Errors: QuotaError ``no_plan`` (it says the account has no Coding Plan), ``refused`` (any other answer that is no
//   success), ``malformed`` (no object, or no data in it).
#[pyfunction]
fn zai_reading(py: Python<'_>, data: Val) -> PyResult<Dict> {
    let said = Said::of(py, ZAI)?;
    let plain = |code: &str, key: &str| -> PyErr {
        said.saying(key, dict!(py, {}))
            .map_or_else(|e| e, |words| refusal(code, words.into_any()))
    };
    let Some(data) = data.dict() else {
        return Err(plain("malformed", "shape"));
    };
    let code = get(data, "code").unwrap_or(&Val::None);
    let fine = *code == Val::None || code.equals(0) || code.equals(200);
    if get(data, "success") == Some(&Val::Bool(false)) || !fine {
        let message = ["msg", "message"].map(|key| get(data, key));
        let message = message.into_iter().flatten().find(|m| m.truthy());
        let message = first(&word(message)?, 200);
        if message.lower(py)?.contains("coding plan") {
            return Err(plain("no_plan", "no_plan"));
        }
        let values = dict!(py, {});
        let mut english: Text = "Z.ai did not return the plan's quota".into();
        let mut key = String::from("refused");
        if !message.is_empty() {
            values.set_item("msg", &message)?;
            english.push(": ");
            english.push(&message);
            key.push_str("_msg");
        }
        if code.truthy() {
            values.set_item("code", code)?;
            english.push(" (code ");
            english.push(text_of(code)?);
            english.push(")");
            key.push_str("_code");
        }
        english.push(".");
        let words = call(py, QUOTA, "said_or", (english, said.saying(&key, values)?))?;
        return Err(refusal("refused", words));
    }
    let Some(body) = if_dict(data, "data") else {
        return Err(plain("malformed", "no_data"));
    };
    let mut windows = Vec::new();
    for item in each_of(get(body, "limits"))? {
        if let Some(item) = item.dict() {
            windows.extend(zai_window(item)?);
        }
    }
    let level = word(get(body, "level"))?.trimmed();
    Ok(of([
        ("tier", tier(&level, level.first_letter(true))),
        ("windows", list(windows)),
    ]))
}

// ------------------------------------------------------------------ Claude Code

// Claude Code's names of its windows (``/usage``: "Current session", "Current week (all models)", "Current week (Sonnet
// only)").
const CLAUDE_WINDOWS: [(&str, &str); 5] = [
    ("five_hour", "5-hour window"),
    ("seven_day", "Weekly window"),
    ("seven_day_opus", "Weekly window (Opus)"),
    ("seven_day_sonnet", "Weekly window (Sonnet)"),
    ("seven_day_oauth_apps", "Weekly window (apps)"),
];

// Returns: A share from 0 to 100 rounded to 0.1, None for anything else.
fn percent(value: Option<&Val>) -> Option<f64> {
    let v = finite(value).filter(|v| (0.0..=100.0).contains(v));
    v.map(|v| round(v, 1))
}

// Returns: The answer of Claude Code's ``get_usage`` as a reading: its windows, usage credits as a balance and, where it
//   says whether they are on, a verified setting (shown at ``url``), the subscription's type as the tier, and a note
//   with ``earlier`` when the answer has windows and no ``limits`` (Claude Code's own saved reading, up to an hour
//   old: seen in Claude Code 2.1.285, it carries no date).
// Errors: QuotaError ``no_reading`` without ``rate_limits``.
#[pyfunction]
fn claude_reading(py: Python<'_>, body: Val, url: Text) -> PyResult<Dict> {
    let Some(limits) = body.get("rate_limits").and_then(Val::dict) else {
        let said = Said::of(py, "harness.providers.quota_claude")?;
        let words = said.saying("no_reading", dict!(py, {}))?;
        return Err(refusal("no_reading", words.into_any()));
    };
    let mut windows = Vec::new();
    for (key, name) in CLAUDE_WINDOWS {
        let Some(w) = if_dict(limits, key) else {
            continue;
        };
        let used = percent(get(w, "utilization"));
        windows.push(of([
            ("id", Val::str(key)),
            ("name", Val::str(name)),
            ("used_percent", maybe(used)),
            ("remaining_percent", left(used)),
            ("resets_at", maybe(zoned(get(w, "resets_at"))?)),
        ]));
    }
    let (mut balances, mut settings) = (Vec::new(), Vec::new());
    if let Some(extra) = if_dict(limits, "extra_usage") {
        let cents = |key: &str| match get(extra, key) {
            Some(n @ (Val::Int(_) | Val::Big(_) | Val::Float(_))) => n.clone(),
            _ => Val::None,
        };
        let cap = get(extra, "monthly_limit").is_none_or(|v| *v == Val::None);
        let currency = word(get(extra, "currency"))?;
        balances.push(of([
            ("id", Val::str("usage_credits")),
            ("kind", Val::str("credits")),
            ("name", Val::str("Usage credits")),
            ("used_cents", cents("used_credits")),
            ("monthly_limit_cents", cents("monthly_limit")),
            ("no_cap_of_its_own", Val::Bool(cap)),
            ("used_percent", maybe(percent(get(extra, "utilization")))),
            (
                "currency",
                if currency.is_empty() {
                    Val::None
                } else {
                    Val::Str(currency)
                },
            ),
        ]));
        if let Some(Val::Bool(on)) = get(extra, "is_enabled") {
            settings.push(of([
                ("id", Val::str("usage_credits")),
                ("name", Val::str("Usage credits can pay for requests")),
                ("state", Val::str(if *on { "on" } else { "off" })),
                ("verified", Val::Bool(true)),
                ("url", Val::Str(url)),
            ]));
        }
    }
    let subscription = word(body.get("subscription_type"))?;
    let earlier = !windows.is_empty() && get(limits, "limits").and_then(Val::list).is_none();
    let note: &[&str] =
        &["Claude Code may have answered from its own earlier reading (up to an hour old)."];
    Ok(of([
        ("tier", tier(&subscription, subscription.clone())),
        ("windows", list(windows)),
        ("balances", list(balances)),
        ("settings", list(settings)),
        ("notes", texts(if earlier { note } else { &[] })),
        // (The card marks such a reading as possibly out of date.)
        ("earlier", Val::Bool(earlier)),
    ]))
}

// ------------------------------------------------------------------ Kimi Code

// Returns: What harness.providers.kimi_usage shows (``usage``) as a reading of an account of ``level``, its settings
//   at ``url``.
#[pyfunction]
fn kimi_reading(usage: Val, level: Text, url: Text) -> PyResult<Dict> {
    let mut windows = Vec::new();
    for w in each_held(usage.get("windows"))? {
        // A share above 1 (passed on by the CLI) is a window used past its limit: shown as 100 % used, none left, and
        // said (``over_limit``). One that is no number is not known.
        let ratio = finite(w.get("used_ratio"));
        let over = ratio.is_some_and(|ratio| ratio > 1.0);
        let used = ratio.map(|ratio| round(ratio * 100.0, 1).min(100.0));
        let reset = match w.get("resets_at").filter(|r| r.truthy()) {
            None => None,
            at => Some(time_of(at)?.unwrap_or(f64::INFINITY)),
        };
        windows.push(of([
            ("id", given(w.get("id"))),
            ("name", given(w.get("name"))),
            ("used_percent", maybe(used)),
            (
                "remaining_percent",
                if over { Val::Float(0.0) } else { left(used) },
            ),
            ("over_limit", Val::Bool(over)),
            ("resets_at", maybe(reset)),
        ]));
    }
    let mut balances = Vec::new();
    if let Some(wallet) = usage.get("wallet").and_then(Val::dict) {
        let capped = get(wallet, "monthly_charge_limit_enabled");
        let cap = if capped.is_some_and(Val::truthy) {
            given(get(wallet, "monthly_charge_limit_cents"))
        } else {
            Val::None
        };
        let currency = get(wallet, "currency").filter(|c| c.truthy());
        balances.push(of([
            ("id", Val::str("extra_usage_wallet")),
            ("kind", Val::str("wallet")),
            ("name", Val::str("Extra Usage wallet")),
            ("balance_cents", given(get(wallet, "balance_cents"))),
            ("total_cents", given(get(wallet, "total_cents"))),
            (
                "monthly_used_cents",
                given(get(wallet, "monthly_used_cents")),
            ),
            ("monthly_cap_cents", cap),
            ("monthly_cap_enabled", given(capped)),
            ("currency", currency.cloned().unwrap_or(Val::str(""))),
        ]));
    }
    let missing: Vec<Text> = each_of(usage.get("missing"))?
        .iter()
        .map(text_of)
        .collect::<PyResult<_>>()?;
    let mut notes = Vec::new();
    if !missing.is_empty() {
        let mut note: Text = "Not reported: ".into();
        for (n, one) in missing.iter().enumerate() {
            note.push(if n > 0 { ", " } else { "" });
            note.push(one);
        }
        note.push(".");
        notes.push(Val::Str(note));
    }
    let setting = of([
        ("id", Val::str("extra_usage")),
        ("name", Val::str("Extra Usage")),
        ("state", Val::None),
        ("verified", Val::Bool(false)),
        ("url", Val::Str(url)),
        (
            "note",
            Val::str("Kimi documents no way to read this setting."),
        ),
    ]);
    Ok(of([
        ("tier", tier(&level, level.clone())),
        ("windows", list(windows)),
        ("balances", list(balances)),
        ("settings", list(vec![setting])),
        (
            "via",
            Val::str("Kimi Code CLI server: GET /api/v1/oauth/usage"),
        ),
        ("notes", Val::List(notes)),
    ]))
}

// ------------------------------------------------------------------ GitHub Copilot

// Returns: The Copilot sign-in's record ``rec`` as a reading of plan ``plan``, its settings at ``url``.
#[pyfunction]
fn copilot_reading(rec: Val, plan: Text, url: Text) -> PyResult<Dict> {
    let none = Dict::new();
    let rec = rec.dict().unwrap_or(&none);
    let credits = get(rec, "billing").is_some_and(|b| b.is("ai_credits"));
    let (mut windows, mut balances) = (Vec::new(), Vec::new());
    let (mut settings, mut notes) = (Vec::new(), Vec::new());
    let mut quotas: Vec<_> = dict_at(rec, "quota")?.unwrap_or(&none).iter().collect();
    quotas.sort_by_key(|(id, _)| *id);
    for (id, q) in quotas {
        let q = crate::val::held(q)?;
        let raw: &[u8] = id.as_ref();
        let name: Text = match raw {
            b"premium_interactions" if credits => "AI credits".into(),
            b"premium_interactions" => "Premium requests".into(),
            b"chat" => "Chat".into(),
            b"completions" => "Code completions".into(),
            _ => id.clone(),
        };
        if get(q, "unlimited").is_some_and(Val::truthy) {
            balances.push(of([
                ("id", Val::Str(id.clone())),
                ("kind", Val::str("unlimited")),
                ("name", Val::Str(name)),
                ("unlimited", Val::Bool(true)),
            ]));
            continue;
        }
        let Some(share) = get(q, "remaining_percent").filter(|p| **p != Val::None) else {
            notes.push(Val::Str(joined(&[&name, &": no share reported."])));
            continue;
        };
        // (A share that is no number is not known.)
        let share = finite(Some(share));
        let reset = [get(q, "reset"), get(rec, "quota_reset")];
        let reset = reset.into_iter().flatten().find(|r| r.truthy());
        let reset = reset.map(text_of).transpose()?.map(Val::Str);
        windows.push(of([
            ("id", Val::Str(id.clone())),
            ("name", Val::Str(name)),
            (
                "used_percent",
                maybe(share.map(|share| round(100.0 - share, 1).clamp(0.0, 100.0))),
            ),
            (
                "remaining_percent",
                maybe(share.map(|share| round(share, 1).max(0.0))),
            ),
            (
                "over_limit",
                Val::Bool(share.is_some_and(|share| share <= 0.0)),
            ),
            ("used", given(get(q, "used"))),
            ("limit", given(get(q, "entitlement"))),
            ("overage", given(get(q, "overage"))),
            ("resets_at", maybe(time_of(reset.as_ref())?)),
        ]));
        if raw == b"premium_interactions" {
            let on = get(q, "overage_allowed").is_some_and(Val::truthy);
            settings.push(of([
                ("id", Val::str("paid_usage")),
                ("name", Val::str("Paid usage past the plan")),
                ("state", Val::Bool(on)),
                ("verified", Val::Bool(true)),
                ("url", Val::Str(url.clone())),
                ("note", Val::str("As GitHub reports it for this account.")),
            ]));
        }
    }
    Ok(of([
        ("tier", tier(&plan, plan.clone())),
        ("windows", list(windows)),
        ("balances", list(balances)),
        ("settings", list(settings)),
        ("via", Val::str("GitHub Copilot CLI: account.getQuota")),
        ("notes", Val::List(notes)),
    ]))
}

// ------------------------------------------------------------------ the reading kept

// Returns: The snapshot kept in ``path``, where it is of the account ``who`` ("": none is known).
fn of_account(path: Option<&PathBuf>, who: &str) -> PyResult<Dict> {
    let Some(path) = path.filter(|_| !who.is_empty()) else {
        return Ok(Dict::new());
    };
    let snap = read(path)?;
    let its = get(&snap, "for").is_some_and(|f| f.is(who));
    Ok(if its { snap } else { Dict::new() })
}

// Returns: The kept reading of ``path`` (None: a connection without one) for the account ``who`` at ``at``: when it was
//   read, whether it is stale and why, its windows, balances, settings and tier, and the last attempt's error
//   (harness.providers.quota.reading).
// Errors: ValueError or TypeError for a kept reading whose times are not numbers.
#[pyfunction]
fn reading(path: Option<PathBuf>, who: &str, at: f64) -> PyResult<Dict> {
    let snap = of_account(path.as_ref(), who)?;
    let none = Dict::new();
    let attempt = dict_at(&snap, "attempt")?.unwrap_or(&none);
    let error = if_dict(attempt, "error");
    let error_shown = error.map_or(Val::None, |e| Val::Dict(e.clone()));
    let attempted = given(get(attempt, "at"));
    let Some(ok) = if_dict(&snap, "ok") else {
        return Ok(of([
            ("read_at", Val::None),
            ("stale", Val::Bool(false)),
            ("stale_reasons", texts(&[])),
            ("windows", texts(&[])),
            ("balances", texts(&[])),
            ("settings", texts(&[])),
            ("tier", Val::None),
            ("via", Val::str("")),
            ("attempted_at", attempted),
            ("error", error_shown),
        ]));
    };
    let read_at = float(get(ok, "read_at"))?;
    let mut reasons = Vec::new();
    if at - read_at > STALE_AFTER_S {
        reasons.push("old");
    }
    if error.is_some_and(|e| !e.is_empty()) && float(get(attempt, "at"))? >= read_at {
        reasons.push("refresh_failed");
    }
    if get(ok, "earlier").is_some_and(Val::truthy) {
        // The runtime answered from its own earlier copy (Claude Code's, up to an hour old, with no date of its own).
        reasons.push("earlier_reading");
    }
    let windows = shown(get(ok, "windows"), at, &mut reasons, false)?;
    let all = |key: &str| Ok::<_, PyErr>(Val::List(each_of(get(ok, key))?.to_vec()));
    Ok(of([
        ("read_at", Val::Float(read_at)),
        ("stale", Val::Bool(!reasons.is_empty())),
        ("stale_reasons", texts(&reasons)),
        ("windows", windows),
        ("balances", all("balances")?),
        ("settings", all("settings")?),
        ("tier", given(get(ok, "tier"))),
        ("via", Val::Str(word(get(ok, "via"))?)),
        ("attempted_at", attempted),
        ("error", error_shown),
        ("notes", all("notes")?),
    ]))
}

// Returns: When the plan windows that the reading kept for ``who`` shows used up reset: {"reset_at" (the latest), "read_at",
//   "windows"}, or None: a reading older than STALE_AFTER_S that was not made after ``since`` (the refusal), or no
//   window at or over 100 % whose reset is ahead (Z.ai's monthly tool calls do not count).
#[pyfunction]
fn used_up_reset(path: PathBuf, who: &str, at: f64, since: Option<f64>) -> PyResult<Option<Dict>> {
    let snap = of_account(Some(&path), who)?;
    let Some(ok) = if_dict(&snap, "ok") else {
        return Ok(None);
    };
    let read_at = float(get(ok, "read_at"))?;
    if at - read_at > STALE_AFTER_S && since.is_none_or(|since| read_at < since) {
        return Ok(None);
    }
    let (mut latest, mut names) = (None::<f64>, Vec::new());
    for w in each_of(get(ok, "windows"))?.iter().filter_map(Val::dict) {
        if get(w, "kind").is_some_and(|k| k.is("TIME_LIMIT"))
            || !(get(w, "over_limit").is_some_and(Val::truthy)
                || float(get(w, "used_percent"))? >= 100.0)
        {
            continue;
        }
        let reset = float(get(w, "resets_at"))?;
        if reset != 0.0 && reset > at {
            latest = Some(latest.map_or(reset, |l| l.max(reset)));
            names.push(Val::Str(name_of(w)?));
        }
    }
    Ok(latest.map(|latest| {
        of([
            ("reset_at", Val::Float(latest)),
            ("read_at", Val::Float(read_at)),
            ("windows", Val::List(names)),
        ])
    }))
}

// Returns: The tier the provider named in the last valid reading for the account ``who``, "" without one.
#[pyfunction]
fn reported_tier(path: PathBuf, who: &str) -> PyResult<Text> {
    let snap = of_account(Some(&path), who)?;
    let Some(ok) = dict_at(&snap, "ok")? else {
        return Ok(Text::default());
    };
    dict_at(ok, "tier")?.map_or_else(|| Ok(Text::default()), |tier| word(get(tier, "name")))
}

// Returns: What the person chose in ``path`` for the account ``who`` of ``route``: {"tier", "at"}, or None.
#[pyfunction]
fn chosen_tier(path: PathBuf, route: &str, who: &str) -> PyResult<Option<Dict>> {
    let all = read(&path)?;
    let rec = dict_at(&all, route)?.and_then(|mine| if_dict(mine, who));
    Ok(rec
        .filter(|rec| get(rec, "tier").is_some_and(Val::truthy))
        .cloned())
}

// Keeps ``tier`` in ``path`` as what the person chose for the account ``who`` of ``route`` at ``at`` ("": nothing any more).
#[pyfunction]
fn choose_tier(
    py: Python<'_>,
    path: PathBuf,
    route: &str,
    who: &str,
    tier: Text,
    at: f64,
) -> PyResult<()> {
    let mut all = read(&path)?;
    let mut mine = dict_at(&all, route)?.cloned().unwrap_or_default();
    if tier.is_empty() {
        mine.shift_remove(&crate::val::Key(who.as_bytes()));
    } else {
        let chosen = of([("tier", Val::Str(tier)), ("at", Val::Float(at))]);
        put(&mut mine, who, Val::Dict(chosen));
    }
    put(&mut all, route, Val::Dict(mine));
    write(py, &path, all)
}

// What harness/providers/quota.py and its readers call.
#[pymodule(name = "quota")]
pub mod part {
    #[pymodule_export]
    const STALE_AFTER_S: f64 = super::STALE_AFTER_S;
    #[pymodule_export]
    use super::{
        choose_tier, chosen_tier, claude_reading, copilot_reading, kimi_reading, reading,
        reported_tier, used_up_reset, zai_reading,
    };
}
