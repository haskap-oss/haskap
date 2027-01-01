// harness/platform/shared/native/src/providers/kimi_usage.rs
// Purpose: The usage that the Kimi Code CLI's own server reports for the account signed in there: its documented
//   answer read field by field (what is missing or unreadable is said, nothing is filled in), the reading kept for
//   that account, and what a card shows of it.
// Used by: harness/providers/kimi_usage.py, which asks the server.

use std::path::PathBuf;

use pyo3::prelude::*;

use crate::providers::kept::{
    dict_at, finite, float, if_dict, iso, of, put, read, round, texts, time_of, write, zoned,
};
use crate::py::Text;
use crate::subscription::{first, now};
use crate::val::{Dict, Val, each_held, get, get_mut, text_of, word};

const USAGE: &str = "harness.providers.kimi_usage";
const DOCS_URL: &str = "https://www.kimi.com/code/docs/en/kimi-code-cli/reference/server-api.html";
// A reading older than this is marked stale; usage moves with every request.
const STALE_AFTER_S: i64 = 600;

// The documented windows, in the order shown. Kimi documents only the keys; what monthCode covers beyond its name is
// not stated.
const WINDOWS: [(&str, &str); 4] = [
    ("limit5h", "5-hour window"),
    ("limit7d", "Weekly window"),
    ("monthTotal", "Monthly total"),
    ("monthCode", "Monthly Kimi Code"),
];

enum Kind {
    Cents,
    Switch,
    Word,
}
// The documented wallet fields and the names Haskap reports them under.
const WALLET: [(&str, &str, Kind); 6] = [
    ("balanceCents", "balance_cents", Kind::Cents),
    ("totalCents", "total_cents", Kind::Cents),
    (
        "monthlyChargeLimitEnabled",
        "monthly_charge_limit_enabled",
        Kind::Switch,
    ),
    (
        "monthlyChargeLimitCents",
        "monthly_charge_limit_cents",
        Kind::Cents,
    ),
    ("monthlyUsedCents", "monthly_used_cents", Kind::Cents),
    ("currency", "currency", Kind::Word),
];

// Returns: The UsageError ``code`` that says ``why``.
fn wrong(py: Python<'_>, code: &str, why: &Text) -> PyErr {
    let made = py
        .import(USAGE)
        .and_then(|m| m.getattr("UsageError")?.call1((code, why)));
    made.map_or_else(|e| e, PyErr::from_value)
}

// Returns: The documented answer of ``GET /api/v1/oauth/usage`` as Haskap reports it: windows (``used_ratio``,
//   ``resets_at``, ``over_limit`` above 1), the wallet, and the names of the fields that are ``missing`` or
//   ``unreadable``.
// Errors: UsageError ``malformed`` (not the documented shape, or no windows) or ``account_error`` (Kimi's own).
#[pyfunction]
fn parse_usage(py: Python<'_>, data: Val) -> PyResult<Dict> {
    let malformed = |why: &str| wrong(py, "malformed", &why.into());
    let kind = data.get("kind");
    if kind.is_some_and(|k| k.is("error")) {
        let why = data.get("message").filter(|m| m.truthy());
        let mut said: Text = "Kimi did not return usage for this sign-in: ".into();
        match why {
            Some(why) => said.push(first(&text_of(why)?, 300)),
            None => said.push("no reason given"),
        }
        if let Some(status @ (Val::Int(_) | Val::Big(_) | Val::Bool(_))) = data.get("status") {
            said.push(" (HTTP ");
            said.push(text_of(status)?);
            said.push(")");
        }
        said.push(". If the sign-in ended, choose Continue with Kimi again.");
        return Err(wrong(py, "account_error", &said));
    }
    if !kind.is_some_and(|k| k.is("ok")) {
        return Err(malformed(
            "The usage answer is not in the documented shape.",
        ));
    }
    let quota = data.get("quota").and_then(Val::dict);
    let Some((quota, usages)) = quota.and_then(|q| Some((q, if_dict(q, "usages")?))) else {
        return Err(malformed("The usage answer has no quota windows."));
    };
    let (mut windows, mut missing, mut unreadable) = (Vec::new(), Vec::new(), Vec::new());
    for (key, name) in WINDOWS {
        let Some(entry) = get(usages, key).filter(|e| **e != Val::None) else {
            missing.push(Val::str(key));
            continue;
        };
        // The pinned CLI passes any finite number on (ratioValue, main.mjs 61387-61393): above 1 is a window used past
        // its limit (said so, ``over_limit``); below 0 or not a number is not a share used.
        let Some(ratio) = finite(entry.get("usedRatio")).filter(|r| *r >= 0.0) else {
            unreadable.push(Val::Str(format!("{key}.usedRatio").into()));
            continue;
        };
        let raw = entry.get("resetAt");
        let reset = zoned(raw)?.map(iso).transpose()?;
        if reset.is_none() && raw.is_some_and(|r| *r != Val::None && !r.is("")) {
            unreadable.push(Val::Str(format!("{key}.resetAt").into()));
        }
        windows.push(Val::Dict(of([
            ("id", Val::str(key)),
            ("name", Val::str(name)),
            ("used_ratio", Val::Float(round(ratio, 4))),
            ("resets_at", reset.map_or(Val::None, Val::str)),
            ("over_limit", Val::Bool(ratio > 1.0)),
        ])));
    }
    let wallet = match get(quota, "extraUsage") {
        None => {
            missing.push(Val::str("extraUsage"));
            Val::None
        }
        Some(Val::None) => Val::None,
        Some(Val::Dict(raw)) => {
            let mut wallet = Dict::new();
            for (theirs, ours, kind) in WALLET {
                let value = get(raw, theirs).filter(|v| match kind {
                    Kind::Cents => matches!(v, Val::Int(_) | Val::Big(_)),
                    Kind::Switch => matches!(v, Val::Bool(_)),
                    Kind::Word => matches!(v, Val::Str(s) if !s.is_empty()),
                });
                if value.is_none() {
                    unreadable.push(Val::Str(format!("extraUsage.{theirs}").into()));
                }
                put(&mut wallet, ours, value.cloned().unwrap_or_default());
            }
            Val::Dict(wallet)
        }
        Some(_) => {
            unreadable.push(Val::str("extraUsage"));
            Val::None
        }
    };
    Ok(of([
        ("windows", Val::List(windows)),
        ("wallet", wallet),
        ("missing", Val::List(missing)),
        ("unreadable", Val::List(unreadable)),
    ]))
}

// Keeps ``update`` (a refresh's outcome) in ``path`` for the account ``account`` it was read for; a reading of another
//   account goes first.
#[pyfunction]
fn record(py: Python<'_>, path: PathBuf, account: Val, update: Dict) -> PyResult<()> {
    let mut state = read(&path)?;
    let mut usage = match get_mut(&mut state, "usage") {
        Some(Val::Dict(usage)) => std::mem::take(usage),
        _ => Dict::new(),
    };
    if get(&usage, "for").unwrap_or(&Val::None) != &account {
        usage = Dict::new();
    }
    usage.extend(update);
    put(&mut usage, "for", account);
    keep(py, &path, state, usage)
}

// Forgets the reading in ``path`` (the account signed out).
#[pyfunction]
fn forget(py: Python<'_>, path: PathBuf) -> PyResult<()> {
    let state = read(&path)?;
    keep(py, &path, state, Dict::new())
}

fn keep(py: Python<'_>, path: &std::path::Path, mut state: Dict, usage: Dict) -> PyResult<()> {
    put(&mut state, "usage", Val::Dict(usage));
    put(&mut state, "version", Val::Int(1));
    write(py, path, state)
}

// Returns: What Kimi last reported for the account signed in now (``who``: its record, or None), when, and whether that is
//   stale (old, a failed refresh since, or a reset time passed): harness.providers.kimi_usage.usage_view.
#[pyfunction]
fn usage_view(path: PathBuf, who: Option<Dict>, at: Option<f64>) -> PyResult<Dict> {
    let at = at.unwrap_or_else(now);
    let none = Dict::new();
    let state = read(&path)?;
    let its = |usage: &&Dict| {
        let account = who.as_ref().map(|who| get(who, "account"));
        account.is_some_and(|a| a.unwrap_or(&Val::None) == get(usage, "for").unwrap_or(&Val::None))
    };
    let usage = dict_at(&state, "usage")?.filter(its).unwrap_or(&none);
    let attempt = dict_at(usage, "attempt")?.unwrap_or(&none);
    let error = if_dict(attempt, "error");
    let as_shown = |error: Option<&Dict>| error.map_or(Val::None, |e| Val::Dict(e.clone()));
    let mut out = of([
        ("connected", Val::Bool(who.is_some())),
        (
            "via",
            Val::str("Kimi Code CLI server, GET /api/v1/oauth/usage"),
        ),
        ("docs_url", Val::str(DOCS_URL)),
        ("experimental", Val::Bool(true)),
        ("source", Val::str("unavailable")),
        ("read_at", Val::None),
        ("stale", Val::Bool(false)),
        ("stale_reasons", texts(&[])),
        ("stale_after_s", Val::Int(STALE_AFTER_S)),
        ("windows", texts(&[])),
        ("wallet", Val::None),
        ("missing", texts(&[])),
        ("unreadable", texts(&[])),
        ("account", Val::None),
        ("server_version", Val::None),
        ("error", as_shown(error)),
        (
            "scope",
            Val::str("Reported by Kimi for the account signed in with Continue with Kimi."),
        ),
        (
            "wallet_note",
            Val::str(
                "The Extra Usage wallet. Its balance and spending cap do not say whether Extra Usage is on.",
            ),
        ),
    ]);
    let failed = error.filter(|e| !e.is_empty());
    let Some(ok) = if_dict(usage, "ok") else {
        let reason = match failed {
            Some(error) => word(get(error, "message"))?,
            None if who.is_some() => "Not read yet.".into(),
            None => "Kimi reports usage only for its own sign-in, not for a membership key. Continue with Kimi to \
                     show it here."
                .into(),
        };
        put(&mut out, "reason", Val::Str(reason));
        return Ok(out);
    };
    let read_at = float(get(ok, "read_at"))?;
    let mut reasons = Vec::new();
    if at - read_at > STALE_AFTER_S as f64 {
        reasons.push("old");
    }
    if failed.is_some() && float(get(attempt, "at"))? >= read_at {
        reasons.push("refresh_failed");
    }
    let mut windows = Vec::new();
    for w in each_held(get(ok, "windows"))? {
        let reset = w.get("resets_at").filter(|r| r.truthy());
        let passed = reset.is_some() && time_of(reset)?.is_some_and(|reset| reset <= at);
        let mut w = w.dict().cloned().unwrap_or_default();
        put(&mut w, "reset_passed", Val::Bool(passed));
        windows.push(Val::Dict(w));
        if passed && !reasons.contains(&"reset_passed") {
            reasons.push("reset_passed");
        }
    }
    let same = |key: &str| get(ok, key).cloned().unwrap_or_default();
    let all = |key: &str| match same(key) {
        v if v.truthy() => v,
        _ => texts(&[]),
    };
    if !reasons.contains(&"refresh_failed") {
        put(&mut out, "error", Val::None);
    }
    let reason = if windows.is_empty() {
        "Kimi reported no usage windows for this account."
    } else {
        ""
    };
    out.extend(of([
        ("source", Val::str("provider")),
        ("read_at", Val::Float(read_at)),
        ("stale", Val::Bool(!reasons.is_empty())),
        ("stale_reasons", texts(&reasons)),
        ("windows", Val::List(windows)),
        ("wallet", same("wallet")),
        ("missing", all("missing")),
        ("unreadable", all("unreadable")),
        ("account", same("account")),
        ("server_version", same("server_version")),
        ("reason", Val::str(reason)),
    ]));
    Ok(out)
}

// Returns: ``global`` or ``cn`` for a region as Haskap or Kimi wrote it (Kimi's account answer says ``REGION_OVERSEA`` or
//   ``REGION_CN``; the pinned CLI 2.1.1 maps them to ``oversea`` and ``cn``), or "".
#[pyfunction]
fn region_word(py: Python<'_>, value: Val) -> PyResult<&'static str> {
    let word = word(Some(&value))?.trimmed().lower(py)?;
    let raw: &[u8] = word.as_ref();
    Ok(match raw {
        b"global" | b"overseas" | b"oversea" | b"region_oversea" | b"international" | b"intl"
        | b"kimi.ai" => "global",
        b"cn" | b"region_cn" | b"mainland-cn" | b"mainland" | b"china" | b"zh-cn" | b"kimi.com" => {
            "cn"
        }
        _ => "",
    })
}

// What harness/providers/kimi_usage.py calls.
#[pymodule(name = "kimi_usage")]
pub mod part {
    #[pymodule_export]
    const STALE_AFTER_S: i64 = super::STALE_AFTER_S;
    #[pymodule_export]
    use super::{forget, parse_usage, record, region_word, usage_view};
}
