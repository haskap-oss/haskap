// harness/platform/shared/native/src/providers/kept.rs
// Purpose: The small private JSON files a connection's facts are kept in, and the numbers, shares and times in them,
//   read and written as Python does (harness.runtime.provider_keys' _read_json and _write_private).
// Used by: providers/usage_windows.rs, quota.rs, kimi_usage.rs, record/schedules.rs, before_merge.rs, filled.rs.

use std::io::Write;
use std::path::Path;
use std::sync::atomic::{AtomicU32, Ordering};

use pyo3::prelude::*;
use pyo3::types::{PyFloat, PyInt};

use crate::files::{json_dict, raised};
use crate::py::{Moment, instant};
use crate::val::{Dict, Form, Val, dumps, get, held};

// Returns: A dict of ``items``, in their order.
pub fn of<const N: usize>(items: [(&str, Val); N]) -> Dict {
    items.into_iter().map(|(k, v)| (k.into(), v)).collect()
}

// Returns: ``n``, or None where there is none.
pub fn maybe(n: Option<f64>) -> Val {
    n.map_or(Val::None, Val::Float)
}

pub fn texts(all: &[&str]) -> Val {
    Val::List(all.iter().map(Val::str).collect())
}

// Puts ``value`` in ``out`` under ``key``: in its place when the key is there.
pub fn put(out: &mut Dict, key: &str, value: Val) {
    out.insert(key.into(), value);
}

// Returns: The dict under ``key`` of ``of``, None where that is nothing to Python. Errors: AttributeError for
//   what is something else.
pub fn dict_at<'a>(of: &'a Dict, key: &str) -> PyResult<Option<&'a Dict>> {
    get(of, key).filter(|v| v.truthy()).map(held).transpose()
}

// Returns: The same when it is a dict, None for all else.
pub fn if_dict<'a>(of: &'a Dict, key: &str) -> Option<&'a Dict> {
    get(of, key).and_then(Val::dict)
}

// Returns: ``float(value or 0)``. Errors: Python's own.
pub fn float(value: Option<&Val>) -> PyResult<f64> {
    match value.filter(|v| v.truthy()) {
        None => Ok(0.0),
        Some(Val::Float(f)) => Ok(*f),
        Some(Val::Int(i)) => Ok(*i as f64),
        Some(other) => Python::attach(|py| {
            let made = py.get_type::<PyFloat>().call1((other,))?;
            made.extract()
        }),
    }
}

// Returns: ``int(value or 0)``. Errors: Python's own.
pub fn int(value: Option<&Val>) -> PyResult<i64> {
    match value.filter(|v| v.truthy()) {
        None => Ok(0),
        Some(Val::Int(i)) => Ok(*i),
        Some(other) => Python::attach(|py| {
            let made = py.get_type::<PyInt>().call1((other,))?;
            made.extract()
        }),
    }
}

// Returns: ``value`` as a number, None for what is none, for True and False, and for a NaN or an endless one.
pub fn finite(value: Option<&Val>) -> Option<f64> {
    match value? {
        Val::Bool(_) => None,
        other => other.number().filter(|n| n.is_finite()),
    }
}

// Returns: ``round(n, places)``.
pub fn round(n: f64, places: usize) -> f64 {
    format!("{n:.places$}").parse().unwrap_or(n)
}

// Returns: ``100 - used`` rounded to 0.1, None where the share used is not known.
pub fn left(used: Option<f64>) -> Val {
    maybe(used.map(|used| round(100.0 - used, 1)))
}

// Returns: The Unix time ``seconds`` as an ISO time in UTC, ending in Z. Errors: Python's own, for one no calendar has.
pub fn iso(seconds: f64) -> PyResult<String> {
    Ok(Moment::seconds(seconds)?.iso().replace("+00:00", "Z"))
}

// Returns: The Unix time of ISO time ``value``, None for what is no text or no time.
pub fn time_of(value: Option<&Val>) -> PyResult<Option<f64>> {
    let text = value.and_then(Val::text);
    text.and_then(|t| std::str::from_utf8(t).ok())
        .map_or(Ok(None), instant)
}

// Returns: The same, None also for a time without its zone.
pub fn zoned(value: Option<&Val>) -> PyResult<Option<f64>> {
    Ok(time_of(value)?.filter(|_| value.and_then(Val::text).is_some_and(has_zone)))
}

// Returns: Whether ISO time ``text`` names its zone: a Z at its end, or a sign in its time of day.
fn has_zone(text: &[u8]) -> bool {
    // (After the date, which has hyphens of its own: 2026-10-11, 20261011, 2026-W41-7, 2026W417.)
    let date = if text.get(4) == Some(&b'-') { 8 } else { 7 };
    text.get(date..)
        .is_some_and(|rest| rest.iter().any(|b| matches!(b, b'+' | b'-' | b'Z')))
        && text.len() > 10
}

pub fn read(path: &Path) -> PyResult<Dict> {
    json_dict(path)
}

// Writes ``data`` as private JSON to ``path``, all of it or nothing. Errors: save's.
pub fn write(py: Python<'_>, path: &Path, data: Dict) -> PyResult<()> {
    let text = dumps(&Val::Dict(data), Form::indent(1).sorted());
    save(py, path, &text)
}

// Writes ``text`` to ``path``, all of it or nothing: a file beside it that only this account may read from before the
//   first byte on, kept on the disk, then put in its place.
// Errors: OSError; harness.paths.RealDataRefused under a test, for a path outside the test's own folder.
pub fn save(py: Python<'_>, path: &Path, text: &[u8]) -> PyResult<()> {
    static COUNT: AtomicU32 = AtomicU32::new(0);
    py.import("harness.paths")?
        .call_method1("guard_write", (path,))?;
    let folder = path.parent().unwrap_or(Path::new(""));
    let n = COUNT.fetch_add(1, Ordering::Relaxed);
    let now = std::time::SystemTime::now().duration_since(std::time::UNIX_EPOCH);
    let nanos = now.map_or(0, |d| d.subsec_nanos());
    let beside = folder.join(format!(".tmp-{}-{n}-{nanos}", std::process::id()));
    let made = py.detach(|| {
        std::fs::create_dir_all(folder)?;
        let mut how = std::fs::OpenOptions::new();
        how.write(true).create_new(true);
        #[cfg(unix)]
        {
            use std::os::unix::fs::{OpenOptionsExt, PermissionsExt};
            std::fs::set_permissions(folder, std::fs::Permissions::from_mode(0o700))?;
            how.mode(0o600);
        }
        let mut file = how.open(&beside)?;
        file.write_all(text)?;
        file.sync_all()
    });
    let moved = made.map_err(|e| raised(py, &e, path)).and_then(|()| {
        if cfg!(windows) {
            // (There a file that another program reads at that moment is waited for.)
            let lock = py.import("harness.runtime.file_lock")?;
            return lock.call_method1("replace", (&beside, path)).map(drop);
        }
        std::fs::rename(&beside, path).map_err(|e| raised(py, &e, path))
    });
    if moved.is_err() {
        let _ = std::fs::remove_file(&beside);
    }
    moved
}

#[cfg(test)]
mod tests {
    use super::*;

    #[test]
    fn a_share_is_rounded_as_python_rounds() {
        let all = [(0.25, 0.2), (0.35, 0.3), (2.675, 2.7), (99.95, 100.0)];
        for (n, want) in all {
            assert_eq!(round(n, 1), want, "{n}");
        }
    }

    #[test]
    fn a_time_without_its_zone_is_known_for_one() {
        for with in [
            "2026-10-11T10:00:00Z",
            "20261011T100000-0130",
            "2026-10-11T10+02",
        ] {
            assert!(has_zone(with.as_bytes()), "{with}");
        }
        for without in [
            "2026-10-11",
            "2026-10-11T10:00:00",
            "20261011T10",
            "2026-W41-7",
        ] {
            assert!(!has_zone(without.as_bytes()), "{without}");
        }
    }
}
