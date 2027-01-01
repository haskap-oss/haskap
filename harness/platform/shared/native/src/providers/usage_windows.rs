// harness/platform/shared/native/src/providers/usage_windows.rs
// Purpose: The usage windows a runtime reported with its answers, and Haskap's own count of requests, as they are kept in
//   usage-windows.json, and what a card shows of both. The count is added to after each answer of a plan, and has up to
//   4,000 entries for a connection.
// Used by: harness/providers/usage_windows.py (where each number comes from, and what is never inferred).

use std::collections::BTreeMap;
use std::path::{Path, PathBuf};

use pyo3::prelude::*;
use serde_json::value::RawValue;

use crate::data::Any;
use crate::providers::kept::{
    finite, float, if_dict, int, iso, maybe, of, put, round, save, texts,
};
use crate::py::Text;
use crate::raw::{Object, under};
use crate::subscription::now;
use crate::val::{Dict, Form, PLAIN, Val, dumps, each_held, get, loaded, text_of, word};

// A reading older than this is marked stale: usage moves with every request.
const STALE_AFTER_S: f64 = 600.0;
// Haskap's own count, by window.
const LOCAL_WINDOWS: [(&str, &str, f64); 2] = [
    ("5h", "Last 5 hours", 5.0 * 3600.0),
    ("7d", "Last 7 days", 7.0 * 86_400.0),
];
const MAX_ENTRIES: usize = 4000;
const WHAT: &str = "Requests Haskap sent on this connection from this computer. Not remaining quota: the provider \
                    counts every device, tool and key on the account.";

// Returns: The name of Claude Code's window ``key`` (``rateLimitType`` and the keys of ``unifiedWindows``).
fn claude_name(key: &Text) -> Text {
    let raw: &[u8] = key.as_ref();
    match raw {
        b"five_hour" => "5-hour window".into(),
        b"seven_day" => "Weekly window".into(),
        b"seven_day_opus" => "Weekly window (Opus)".into(),
        b"seven_day_sonnet" => "Weekly window (Sonnet)".into(),
        b"overage" => "Usage credits".into(),
        _ => Text::part(&crate::chars::replace(raw, b"_", b" ")),
    }
}

// Returns: A reset time as Unix seconds (milliseconds are converted), None when it is no plausible time.
fn epoch(value: Option<&Val>) -> Val {
    let v = finite(value).map(|v| if v > 1e11 { v / 1000.0 } else { v });
    maybe(v.filter(|v| *v > 1e9))
}

// Returns: ``value * scale`` as a share in percent, None outside 0 to 100.
fn share(value: Option<&Val>, scale: f64) -> Val {
    let v = finite(value).map(|v| v * scale);
    maybe(v.filter(|v| (0.0..=100.0).contains(v)).map(|v| round(v, 1)))
}

// Returns: Claude Code's ``rate_limit_info`` as windows: each of its ``unifiedWindows`` with its share used and reset
//   (the one ``rateLimitType`` names also has ``status``); without them the one window the request counted against.
#[pyfunction]
fn windows_of_claude(info: Val) -> PyResult<Vec<Dict>> {
    let none = Dict::new();
    let info = info.dict().unwrap_or(&none);
    let kind = word(get(info, "rateLimitType"))?;
    let status = word(get(info, "status"))?;
    let mut out = Vec::new();
    for (key, w) in if_dict(info, "unifiedWindows").unwrap_or(&none) {
        let Some(w) = w.dict() else { continue };
        let mut one = of([
            ("id", Val::Str(key.clone())),
            ("name", Val::Str(claude_name(key))),
            ("used_percent", share(get(w, "utilization"), 100.0)),
            ("resets_at", epoch(get(w, "resetsAt"))),
        ]);
        if *key == kind && !status.is_empty() {
            put(&mut one, "status", Val::Str(status.clone()));
        }
        out.push(one);
    }
    if out.is_empty() && !kind.is_empty() {
        let mut one = of([
            ("id", Val::Str(kind.clone())),
            ("name", Val::Str(claude_name(&kind))),
            ("used_percent", Val::None),
            ("resets_at", epoch(get(info, "resetsAt"))),
        ]);
        if !status.is_empty() {
            put(&mut one, "status", Val::Str(status));
        }
        out.push(one);
    }
    Ok(out)
}

// Returns: The name of a Codex window by its length in minutes, None where that is no number above 0.
fn codex_name(minutes: Option<&Val>) -> Option<String> {
    let m = match minutes? {
        v @ (Val::Bool(_) | Val::Int(_)) => i64::try_from(v.whole()?).ok()?,
        Val::Float(f) if f.is_finite() => f.trunc() as i64,
        v @ Val::Str(_) => int(Some(v)).ok()?,
        _ => return None,
    };
    if m <= 0 {
        return None;
    }
    Some(match m {
        300 => "5-hour window".into(),
        10_080 => "Weekly window".into(),
        _ if m % 1440 == 0 => format!("{}-day window", m / 1440),
        _ if m % 60 == 0 => format!("{}-hour window", m / 60),
        _ => format!("{m}-minute window"),
    })
}

// Returns: Codex's ``rateLimits``, its ``primary`` and ``secondary``, as windows.
#[pyfunction]
fn windows_of_codex(limits: Val) -> Vec<Dict> {
    let both = [("primary", "Main window"), ("secondary", "Second window")];
    let window = |(key, name): (&str, &str)| {
        let w = limits.get(key)?.dict()?;
        let named = codex_name(get(w, "windowDurationMins"));
        Some(of([
            ("id", Val::str(key)),
            ("name", Val::str(named.as_deref().unwrap_or(name))),
            ("used_percent", share(get(w, "usedPercent"), 1.0)),
            ("resets_at", epoch(get(w, "resetsAt"))),
        ]))
    };
    both.into_iter().filter_map(window).collect()
}

// What is kept, read as far as it is asked for: a connection's count is long, and every other one's stays as it is
// written. (A file that is damaged reads as one that keeps nothing.)
fn kept(path: &Path) -> String {
    let read = std::fs::read(path).ok();
    read.and_then(|b| String::from_utf8(b).ok())
        .unwrap_or_default()
}

// One of Haskap's own requests, or several of one turn: when, how many, and their tokens where they were reported.
#[derive(serde::Deserialize, Default)]
#[serde(default)]
struct Sent {
    at: f64,
    requests: i64,
    input: Option<i64>,
    output: i64,
}

// Returns: The entries of ``list``, each as it is written.
fn entries(list: Option<&str>) -> Vec<&str> {
    let all: Option<Vec<&RawValue>> = list.and_then(|raw| serde_json::from_str(raw).ok());
    let all = all.unwrap_or_default().into_iter();
    all.map(RawValue::get).collect()
}

// Returns: ``parts`` between ``ends``, each on a line of its own ``deep`` within others, as json.dumps(indent=1) has them.
fn block(ends: [char; 2], deep: usize, parts: &[impl AsRef<str>]) -> String {
    let mut out = String::from(ends[0]);
    for (n, part) in parts.iter().enumerate() {
        out.push_str(if n > 0 { ",\n" } else { "\n" });
        out.extend(std::iter::repeat_n(' ', deep));
        out.push_str(part.as_ref());
    }
    if !parts.is_empty() {
        out.push('\n');
        out.extend(std::iter::repeat_n(' ', deep - 1));
    }
    out.push(ends[1]);
    out
}

// Returns: ``of`` with ``name`` as ``value`` (None: without it), its names in order.
fn with(of: &Object<'_>, name: &str, value: Option<&str>, deep: usize) -> String {
    let mut all: BTreeMap<&str, &str> = of.0.iter().map(|(n, (_, v))| (&**n, *v)).collect();
    match value {
        Some(value) => all.insert(name, value),
        None => all.remove(name),
    };
    let parts: Vec<String> = all
        .into_iter()
        .map(|(n, v)| {
            format!(
                "{}: {v}",
                String::from_utf8_lossy(&dumps(&Val::str(n), PLAIN))
            )
        })
        .collect();
    block(['{', '}'], deep, &parts)
}

// Returns: ``value`` as it is written ``deep`` within others.
fn written(value: &Val, deep: usize) -> String {
    let text = dumps(value, Form::indent(1).sorted());
    let line = format!("\n{}", " ".repeat(deep));
    String::from_utf8_lossy(&text).replace('\n', &line)
}

// Returns: The file ``had`` with ``rec`` as what is kept of ``route``.
fn whole(had: &Object<'_>, route: &str, rec: &str) -> String {
    let routes = had.get("routes").and_then(Object::of).unwrap_or_default();
    let routes = with(&routes, route, Some(rec), 2);
    let had = with(had, "routes", Some(&routes), 1);
    let had = Object::of(&had).unwrap_or_default();
    with(&had, "version", Some("1"), 1)
}

// Returns: What is kept of ``route`` in ``had``.
fn of_route<'a>(had: &Object<'a>, route: &str) -> Object<'a> {
    let routes = had.get("routes").and_then(Object::of).unwrap_or_default();
    routes.get(route).and_then(Object::of).unwrap_or_default()
}

// Keeps the ``windows`` a runtime reported for the account ``account`` at ``at``, and ``requests`` with their ``tokens``
//   in and out (None: not reported, and kept as such, never 0), in ``path``. Entries older than 7 days are dropped,
//   and at most MAX_ENTRIES kept.
#[pyfunction]
fn note(
    py: Python<'_>,
    path: PathBuf,
    route: &str,
    windows: Option<(Text, Vec<Dict>)>,
    requests: i64,
    tokens: Option<(i64, i64)>,
    at: f64,
) -> PyResult<()> {
    let text = kept(&path);
    let had = Object::of(&text).unwrap_or_default();
    let rec = of_route(&had, route);
    let (mut local, mut reported) = (None, None);
    if let Some((account, windows)) = windows {
        let windows = windows.into_iter().map(Val::Dict).collect();
        let now = of([
            ("for", Val::Str(account)),
            ("read_at", Val::Float(at)),
            ("windows", Val::List(windows)),
        ]);
        reported = Some(written(&Val::Dict(now), 3));
    }
    if requests > 0 {
        let horizon = at - LOCAL_WINDOWS[1].2;
        let fresh =
            |raw: &&str| serde_json::from_str::<Sent>(raw).is_ok_and(|sent| sent.at >= horizon);
        let mut all = entries(rec.get("local"));
        all.retain(fresh);
        let mut one = of([("at", Val::Float(at)), ("requests", Val::Int(requests))]);
        if let Some((input, output)) = tokens {
            put(&mut one, "input", Val::Int(input.max(0)));
            put(&mut one, "output", Val::Int(output.max(0)));
        }
        let one = written(&Val::Dict(one), 4);
        all.push(&one);
        let old = all.len().saturating_sub(MAX_ENTRIES);
        local = Some(block(['[', ']'], 4, &all[old..]));
    }
    let mut new = rec;
    for (name, value) in [("local", &local), ("reported", &reported)] {
        if let Some(value) = value {
            new.0.insert(name.into(), ("", value.as_str()));
        }
    }
    let new = with(&new, "", None, 3);
    save(py, &path, whole(&had, route, &new).as_bytes())
}

// Drops what the provider reported on ``route`` (its account signed out); Haskap's own count stays.
#[pyfunction]
fn forget(py: Python<'_>, path: PathBuf, route: &str) -> PyResult<()> {
    let text = kept(&path);
    let had = Object::of(&text).unwrap_or_default();
    let rec = of_route(&had, route);
    if rec.get("reported").is_none() {
        return Ok(());
    }
    let new = with(&rec, "reported", None, 3);
    save(py, &path, whole(&had, route, &new).as_bytes())
}

// Returns: Haskap's own requests on ``route`` from this computer in the last 5 hours and 7 days at ``at``, with their
//   tokens and ``without_usage`` (requests whose tokens were not reported).
#[pyfunction]
fn local_count(path: PathBuf, route: &str, at: Option<f64>) -> Dict {
    let at = at.unwrap_or_else(now);
    let text = kept(&path);
    let list = under(&text, &["routes", route, "local"]).flatten();
    let all = list.and_then(|raw| serde_json::from_str(raw).ok());
    let sent: Vec<Sent> = all.unwrap_or_else(|| {
        // (One that cannot be read is left out of the count, the others are not.)
        let each = entries(list).into_iter();
        each.filter_map(|raw| serde_json::from_str(raw).ok())
            .collect()
    });
    let windows = LOCAL_WINDOWS.map(|(id, name, span)| {
        let (mut requests, mut input, mut output, mut without) = (0i64, 0i64, 0i64, 0i64);
        for one in sent.iter().filter(|s| (0.0..=span).contains(&(at - s.at))) {
            requests = requests.saturating_add(one.requests);
            if let Some(tokens) = one.input {
                input = input.saturating_add(tokens);
                output = output.saturating_add(one.output);
            } else {
                without = without.saturating_add(one.requests);
            }
        }
        Val::Dict(of([
            ("id", Val::str(id)),
            ("name", Val::str(name)),
            ("requests", Val::Int(requests)),
            ("input_tokens", Val::Int(input)),
            ("output_tokens", Val::Int(output)),
            ("without_usage", Val::Int(without)),
        ]))
    });
    of([
        ("label", Val::str("Haskap's own requests")),
        ("provider_quota", Val::Bool(false)),
        ("windows", Val::List(windows.into())),
        ("scope", Val::str(WHAT)),
    ])
}

// Returns: What the provider of ``route`` last reported, for the account ``account`` gives when it is asked, as
//   harness.providers.usage_windows.reported says it; None without a reading, or for one of another account.
#[pyfunction]
fn reported(
    path: PathBuf,
    route: &str,
    by: Text,
    account: &Any<'_>,
    at: Option<f64>,
) -> PyResult<Option<Dict>> {
    let at = at.unwrap_or_else(now);
    let text = kept(&path);
    let rec = under(&text, &["routes", route, "reported"]).flatten();
    let rec = rec.map_or(Ok(None), |raw| loaded(raw.as_bytes()))?;
    let Some(Val::Dict(rec)) = rec.filter(Val::truthy) else {
        return Ok(None);
    };
    let account: Val = account.call0()?.extract()?;
    if !account.truthy() || get(&rec, "for") != Some(&account) {
        return Ok(None);
    }
    let read_at = float(get(&rec, "read_at"))?;
    let mut reasons = Vec::new();
    if at - read_at > STALE_AFTER_S {
        reasons.push("old");
    }
    let windows = shown(get(&rec, "windows"), at, &mut reasons, true)?;
    Ok(Some(of([
        ("source", Val::str("provider")),
        ("by", Val::Str(by)),
        ("read_at", Val::Float(read_at)),
        ("stale", Val::Bool(!reasons.is_empty())),
        ("stale_reasons", texts(&reasons)),
        ("windows", windows),
        ("unknown", Val::str("")),
    ])))
}

// Returns: The kept ``windows`` as they are shown at ``at``: each with its reset as an ISO time and whether that has
//   passed, which is a reason to call the reading stale. ``strict``: a time no calendar has is an error of Python's,
//   else none.
pub fn shown(
    windows: Option<&Val>,
    at: f64,
    reasons: &mut Vec<&'static str>,
    strict: bool,
) -> PyResult<Val> {
    let mut out = Vec::new();
    for w in each_held(windows)? {
        let mut w = w.dict().cloned().unwrap_or_default();
        let reset = get(&w, "resets_at").filter(|r| r.truthy());
        let reset = reset.map(|r| float(Some(r))).transpose()?;
        let passed = reset.is_some_and(|reset| reset <= at);
        if passed && !reasons.contains(&"reset_passed") {
            reasons.push("reset_passed");
        }
        let reset = match reset.map(iso) {
            None => Val::None,
            Some(Err(_)) if !strict => Val::None,
            Some(text) => Val::str(text?),
        };
        put(&mut w, "resets_at", reset);
        put(&mut w, "reset_passed", Val::Bool(passed));
        out.push(Val::Dict(w));
    }
    Ok(Val::List(out))
}

// Returns: ``str(w.get("name") or w.get("id") or "")``.
pub fn name_of(w: &Dict) -> PyResult<Text> {
    let named = ["name", "id"].map(|key| get(w, key));
    let named = named.into_iter().flatten().find(|v| v.truthy());
    named.map_or_else(|| Ok(Text::default()), text_of)
}

// What harness/providers/usage_windows.py calls.
#[pymodule(name = "usage_windows")]
pub mod part {
    #[pymodule_export]
    use super::{forget, local_count, note, reported, windows_of_claude, windows_of_codex};
}
