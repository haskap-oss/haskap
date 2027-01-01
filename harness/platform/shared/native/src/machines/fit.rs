// harness/platform/shared/native/src/machines/fit.rs
// Purpose: Whether a step fits on a machine, and why not in plain sentences; what a plan says its step needs, checked;
//   and a machine's sizes as Incus writes them. Asked for each step of a plan and each machine, when a plan is shown.
// Used by: lib.rs (harness/machines/fit.py, harness/machines/inventory.py).

use pyo3::prelude::*;

use crate::chars;
use crate::providers::kept::{float, int, of, put};
use crate::py::Text;
use crate::sre::{IGNORECASE, Subject, pattern};
use crate::val::{Dict, Val, get, held, word};

// What a plan's inferred needs may name (the plan step's "needs").
const INFERRED: [&str; 4] = ["gpu", "gpu_memory_gb", "disk_gb", "why"];
const MIB: f64 = 1024.0 * 1024.0;

// Returns: ``mb`` MiB in plain words ("8 GB", "7.5 GB").
fn gb(mb: f64) -> String {
    let v = mb / 1024.0;
    let places = usize::from((v - v.round_ties_even()).abs() >= 0.05);
    format!("{v:.places$} GB")
}

// Returns: What ``of`` has under ``key`` where that is something to Python.
fn some<'a>(of: &'a Dict, key: &str) -> Option<&'a Val> {
    get(of, key).filter(|v| v.truthy())
}

// Returns: ``int(of[key])`` where it has something there; None where that is nothing to Python.
fn mb(of: &Dict, key: &str) -> PyResult<Option<i64>> {
    some(of, key).map(|v| int(Some(v))).transpose()
}

fn text(of: &Dict, key: &str) -> PyResult<String> {
    Ok(word(get(of, key))?.seen().into_owned())
}

// Returns: The dict ``of`` has under ``key``, an empty one for all else.
fn inner<'a>(of: &'a Dict, key: &str) -> &'a Dict {
    static NONE: std::sync::LazyLock<Dict> = std::sync::LazyLock::new(Dict::new);
    get(of, key).and_then(Val::dict).unwrap_or(&NONE)
}

// What a step finds on a machine (harness.machines.fit.Fit): its label, the reasons it does not fit, each with what it
// is about, what is not known of it yet, and the limits that would have to be higher (their name, MiB).
#[derive(Default, IntoPyObject)]
struct Fit {
    label: String,
    reasons: Vec<String>,
    lacks: Vec<&'static str>,
    unknown: Vec<String>,
    raise_limit: Vec<(&'static str, i64)>,
}

impl Fit {
    fn no(&mut self, lacks: &'static str, why: String) {
        self.reasons.push(why);
        self.lacks.push(lacks);
    }
}

// Returns: How step needs ``needs`` (step_needs) fit on ``machine``; ``memory``: what a step without a number of its own is
//   given, and what an instance takes besides, in MiB. Errors: Python's own, for a number that is none.
fn measured(needs: &Dict, machine: &Dict, memory: (i64, i64)) -> PyResult<Fit> {
    let kind = |k: &str| get(machine, "kind").is_some_and(|v| v.is(k));
    let (local, facts) = (kind("local"), inner(machine, "facts"));
    let label = match some(machine, "label").or(some(machine, "id")) {
        Some(name) => word(Some(name))?.seen().into_owned(),
        None => "the machine".into(),
    };
    let label = label.as_str();
    let mut out = Fit {
        label: label.into(),
        ..Fit::default()
    };
    if !local && !get(machine, "state").is_some_and(|s| s.is("ready")) {
        let why = "did not answer its last check (Settings, Machines: Check now)";
        out.no("offline", format!("{label} {why}"));
    }
    if !local && some(needs, "exception").is_some() {
        out.no("entry", text(needs, "exception")?);
    }
    platform(&mut out, needs, facts, label)?;
    graphics(&mut out, needs, facts, label)?;
    let (share, used) = (inner(facts, "share"), inner(facts, "used"));

    // The memory of its instance (its own and the instance's overhead), against Haskap's share (the project's limit, and
    // what its other instances use now), else the machine's. A machine reached by SSH alone runs a step in no instance.
    let bare = local || kind("ssh");
    let own = mb(needs, "memory_mb")?.unwrap_or(memory.0);
    let inst = own + if bare { 0 } else { memory.1 };
    let mut said = format!("needs {} of memory", gb(own as f64));
    if !bare {
        said += &format!(" ({} with its instance)", gb(inst as f64));
    }
    let (limit, total) = (mb(share, "memory_mb")?, mb(facts, "memory_mb")?);
    let taken = get(used, "memory_mb").filter(|v| **v != Val::None);
    let free = match (limit, taken) {
        (Some(limit), Some(taken)) => Some(limit - int(Some(taken))?),
        _ => None,
    };
    if let Some(limit) = limit.filter(|limit| inst > *limit) {
        let limit = gb(limit as f64);
        out.no(
            "memory",
            format!("{said}; {label}'s limit for Haskap is {limit}"),
        );
        out.raise_limit.push(("memory", inst));
    } else if let Some(total) = total.filter(|total| inst > *total) {
        out.no(
            "memory",
            format!("{said}; {label} has {}", gb(total as f64)),
        );
    } else if let Some(free) = free.filter(|free| inst > *free) {
        let free = gb(free.max(0) as f64);
        let rest = "share for Haskap is free now (its other steps use the rest)";
        out.no("busy", format!("{said}; only {free} of {label}'s {rest}"));
    } else if total.is_none() && limit.is_none() {
        out.unknown.push(format!("{label}'s memory"));
    }

    // One more instance, within the project's limit.
    let now = get(used, "instances").filter(|v| **v != Val::None);
    if let (Some(most), Some(now)) = (some(share, "instances"), now)
        && int(Some(now))? >= int(Some(most))?
    {
        let most = word(Some(most))?;
        let why = format!(
            "already runs {} instances, its limit for Haskap",
            most.seen()
        );
        out.no("busy", format!("{label} {why}"));
    }

    let Some(disk) = mb(needs, "disk_mb")? else {
        return Ok(out);
    };
    let (limit, taken) = (mb(share, "disk_mb")?, mb(used, "disk_mb")?.unwrap_or(0));
    let free = match limit {
        Some(limit) => Some(limit - taken),
        None => {
            let free = get(facts, "disk_free_mb").filter(|v| **v != Val::None);
            free.map(|v| int(Some(v))).transpose()?
        }
    };
    match free {
        None => out.unknown.push(format!("how much disk {label} has free")),
        Some(free) if disk > free => {
            let (disk_words, free) = (gb(disk as f64), gb(free.max(0) as f64));
            let whose = if limit.is_some() {
                " in its share for Haskap"
            } else {
                ""
            };
            out.no(
                "disk",
                format!("needs {disk_words} of disk; {label} has {free} free{whose}"),
            );
            if limit.is_some() {
                out.raise_limit.push(("disk", disk + taken));
            }
        }
        Some(_) => {}
    }
    Ok(out)
}

fn platform(out: &mut Fit, needs: &Dict, facts: &Dict, label: &str) -> PyResult<()> {
    let want = match get(needs, "platforms") {
        Some(Val::List(want)) if !want.is_empty() => want,
        _ => return Ok(()),
    };
    let here = text(facts, "platform")?;
    if here.is_empty() {
        out.unknown.push(format!("{label}'s architecture"));
    } else if !want.iter().any(|p| p.is(&here)) {
        let mut names = vec![];
        for p in want {
            names.push(word(Some(p))?.seen().into_owned());
        }
        let arch = text(facts, "arch")?;
        let is = if arch.is_empty() { here } else { arch };
        out.no(
            "platform",
            format!("needs {}; {label} is {is}", names.join(" or ")),
        );
    }
    Ok(())
}

fn graphics(out: &mut Fit, needs: &Dict, facts: &Dict, label: &str) -> PyResult<()> {
    let gpu = inner(facts, "gpu");
    if !get(needs, "gpu").is_some_and(|g| g.is("required")) {
        return Ok(());
    }
    if gpu.is_empty() {
        out.unknown.push(format!("whether {label} has a GPU"));
    } else if some(gpu, "present").is_none() {
        out.no("gpu", format!("needs a GPU; {label} has none"));
    } else if let Some(need) = mb(needs, "gpu_memory_mb")? {
        match mb(gpu, "memory_mb")? {
            None => out
                .unknown
                .push(format!("how much memory {label}'s GPU has")),
            Some(have) if have < need => {
                let name = text(gpu, "name")?;
                let name = if name.is_empty() { "GPU" } else { &name };
                let (need, have) = (gb(need as f64), gb(have as f64));
                let why = format!("needs a GPU with at least {need} of memory");
                out.no("gpu", format!("{why}; {label}'s GPU ({name}) has {have}"));
            }
            Some(_) => {}
        }
    }
    Ok(())
}

// Returns: A plan's inferred needs ``raw`` checked (only what is given), and the problems found.
fn inferred(raw: &Val) -> PyResult<(Dict, Vec<String>)> {
    let (mut out, mut problems) = (Dict::new(), vec![]);
    let given = match raw {
        Val::None => return Ok((out, problems)),
        Val::Str(s) if s.is_empty() => return Ok((out, problems)),
        Val::Dict(d) => d,
        _ => {
            problems.push("'needs' is an object: gpu, gpu_memory_gb, disk_gb and why".into());
            return Ok((out, problems));
        }
    };
    let mut extra: Vec<&Text> = given
        .keys()
        .filter(|k| !INFERRED.iter().any(|i| k.is(i)))
        .collect();
    if !extra.is_empty() {
        extra.sort_unstable();
        let extra: Vec<_> = extra.into_iter().map(Text::seen).collect();
        let takes = INFERRED.join(", ");
        problems.push(format!(
            "'needs' has no {} (it takes {takes})",
            extra.join(", ")
        ));
    }
    match get(given, "gpu") {
        None => {}
        Some(Val::Bool(on)) => put(&mut out, "gpu", Val::Bool(*on)),
        Some(_) => problems.push("needs.gpu is true or false".into()),
    }
    for (key, most) in [("gpu_memory_gb", 512.0), ("disk_gb", 100_000.0)] {
        let Some(value) = get(given, key).filter(|v| !matches!(v, Val::None) && !v.is("")) else {
            continue;
        };
        let number = match value {
            Val::Bool(_) => None,
            value => value.number(),
        };
        match number.filter(|n| *n > 0.0 && *n <= most) {
            Some(n) => put(&mut out, key, Val::Float(n)),
            None => problems.push(format!("needs.{key} is a number of GB above 0")),
        }
    }
    if get(&out, "gpu_memory_gb").is_some() {
        match get(&out, "gpu") {
            Some(Val::Bool(false)) => {
                problems.push("needs.gpu_memory_gb is for a step that needs a GPU".into());
            }
            _ => put(&mut out, "gpu", Val::Bool(true)),
        }
    }
    let why = word(get(given, "why"))?.trimmed();
    if !out.is_empty() && why.is_empty() {
        let why = "say why the step needs it (needs.why), in a few plain words";
        problems.push(why.into());
    }
    if !why.is_empty() {
        put(&mut out, "why", Val::str(chars::cut(why.as_ref(), 300)));
    }
    Ok((out, problems))
}

// An Incus size, and its units.
pattern!(
    SIZE,
    r"^\s*([0-9]+(?:\.[0-9]+)?)\s*([KMGTPE]i?B|B)?\s*$",
    IGNORECASE
);

// Returns: An Incus size ("8GiB", "500MB", a number of bytes) in MiB, or None.
fn size(value: &Val) -> PyResult<Option<i64>> {
    let bytes = match value {
        Val::None | Val::Bool(_) => return Ok(None),
        Val::Int(_) | Val::Float(_) => value.number().filter(|n| *n >= 0.0),
        other => {
            let text = word(Some(other))?;
            let subject = Subject::new(text.as_ref());
            let Some(m) = SIZE.at_start(&subject) else {
                return Ok(None);
            };
            let group = |i: usize| m.text(i, &subject).unwrap_or_default();
            let number = std::str::from_utf8(group(1))
                .ok()
                .and_then(|n| n.parse::<f64>().ok());
            let unit = group(2).to_ascii_uppercase();
            let power = match unit.first() {
                None | Some(b'B') => 0,
                Some(first) => 1 + b"KMGTPE".iter().position(|u| u == first).unwrap_or(0),
            };
            let base: f64 = if unit.get(1) == Some(&b'I') {
                1024.0
            } else {
                1000.0
            };
            number.map(|n| n * base.powi(power as i32))
        }
    };
    Ok(bytes
        .map(|n| (n / MIB).floor())
        .filter(|n| n.is_finite())
        .map(|n| n as i64))
}

// Returns: ``facts`` (a machine record's) with ``read`` (what Incus gave) and ``ssh`` (what the machine gave over SSH) put
//   together: Incus's reading first for what it gave, SSH's for the rest; the GPU from both (Incus names the cards,
//   SSH gives their memory).
fn merged(facts: Dict, read: Option<Dict>, ssh: Dict) -> PyResult<Dict> {
    let (mut out, was_read) = (
        facts,
        read.as_ref().is_some_and(|r| get(r, "gpus").is_some()),
    );
    for (key, value) in &ssh {
        if !matches!(value, Val::None) && !value.is("") && !key.is("gpu") {
            out.insert(key.clone(), value.clone());
        }
    }
    let mut gpus = vec![];
    for (key, value) in read.unwrap_or_default() {
        match value {
            Val::List(all) if key.is("gpus") => gpus = all,
            value if value != Val::None && !key.is("gpus") => {
                out.insert(key, value);
            }
            _ => {}
        }
    }
    let told = inner(&ssh, "gpu");
    let memory = some(told, "memory_mb");
    if gpus.is_empty() && some(told, "present").is_some() {
        let name = some(told, "name").cloned().unwrap_or(Val::str("GPU"));
        let memory = get(told, "memory_mb").cloned().unwrap_or_default();
        gpus = vec![Val::Dict(of([("name", name), ("memory_mb", memory)]))];
    } else if let Some(memory) = memory {
        for gpu in &mut gpus {
            if let Val::Dict(gpu) = gpu
                && some(gpu, "memory_mb").is_none()
            {
                put(gpu, "memory_mb", memory.clone());
            }
        }
    }
    if was_read || !told.is_empty() {
        let mut most = (0.0, Val::None);
        for gpu in &gpus {
            let memory = get(held(gpu)?, "memory_mb");
            let n = float(memory)?;
            if n > most.0 {
                most = (n, memory.cloned().unwrap_or_default());
            }
        }
        let name = gpus
            .first()
            .map_or(Some(Val::str("none")), |g| g.get("name").cloned());
        let gpu = of([
            ("present", Val::Bool(!gpus.is_empty())),
            ("count", Val::Int(gpus.len() as i64)),
            ("name", name.unwrap_or_default()),
            ("memory_mb", most.1),
        ]);
        put(&mut out, "gpu", Val::Dict(gpu));
        put(&mut out, "gpus", Val::List(gpus));
    }
    Ok(out)
}

#[pymodule(name = "machine_fit")]
pub mod part {
    use super::*;

    #[pymodule_export]
    const INFERRED: [&str; 4] = super::INFERRED;

    #[pyfunction]
    #[pyo3(name = "gb")]
    fn words(mb: Option<Val>) -> PyResult<String> {
        Ok(gb(float(mb.as_ref())?))
    }

    #[pyfunction]
    #[pyo3(name = "inferred")]
    fn checked(raw: Val) -> PyResult<(Val, Vec<String>)> {
        let (needs, problems) = inferred(&raw)?;
        Ok((Val::Dict(needs), problems))
    }

    // Returns: {"label", "reasons", "lacks", "unknown", "raise_limit"}.
    #[pyfunction]
    fn fit(needs: Val, machine: Val, own: i64, overhead: i64) -> PyResult<Fit> {
        measured(held(&needs)?, held(&machine)?, (own, overhead))
    }

    #[pyfunction]
    fn mib(value: Val) -> PyResult<Option<i64>> {
        size(&value)
    }

    #[pyfunction]
    fn merge(facts: Option<Val>, read: Option<Val>, ssh: Option<Val>) -> PyResult<Val> {
        let dict = |v: Option<Val>| match v {
            Some(Val::Dict(d)) => Some(d),
            _ => None,
        };
        let (facts, ssh) = (dict(facts), dict(ssh));
        merged(
            facts.unwrap_or_default(),
            dict(read),
            ssh.unwrap_or_default(),
        )
        .map(Val::Dict)
    }
}

#[cfg(test)]
mod tests {
    use super::*;

    #[test]
    fn a_size_is_told_in_plain_words() {
        let all = [
            (8192.0, "8 GB"),
            (7680.0, "7.5 GB"),
            (8190.0, "8 GB"),
            (100.0, "0.1 GB"),
        ];
        for (mb, words) in all {
            assert_eq!(gb(mb), words);
        }
    }

    #[test]
    fn a_size_of_incus_is_read_in_its_unit() {
        let all = [
            ("8GiB", 8192),
            ("500MB", 476),
            (" 1.5 gib ", 1536),
            ("1048576", 1),
            ("2097152B", 2),
        ];
        for (text, mib) in all {
            assert_eq!(size(&Val::str(text)).unwrap(), Some(mib), "{text}");
        }
        assert_eq!(size(&Val::str("x")).unwrap(), None);
        assert_eq!(size(&Val::Int(-1)).unwrap(), None);
    }
}
