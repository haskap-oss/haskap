// harness/platform/shared/native/src/custom_entries/manifest.rs
// Purpose: The manifest of a custom entry, which another person wrote: its text read as plain data, what it may
//   not say refused, the full manifest it stands for completed (the facts Haskap writes itself, and what its
//   author left out), the packages its locks name, what it can access and whether that grew, and whether its
//   name could be taken for another's.
// Used by: harness/custom_entries/manifest.py, through harness/platform/shared/native/src/lib.rs. The sentences a
//   refusal is said in, the fields Haskap writes itself and the accounts of its own are Python's.

use std::collections::{BTreeSet, HashSet};
use std::path::{Path, PathBuf};
use std::sync::Arc;

use indexmap::IndexSet;
use pyo3::exceptions::{PyAttributeError, PyKeyError, PyRecursionError, PyTypeError, PyValueError};
use pyo3::prelude::*;
use pyo3::types::{PyDict, PyList, PyString, PyTuple, PyType};

use super::folder;
use crate::data::{Any, Dict, dict};
use crate::entries::areas;
use crate::entries::manifest::{DataFile, Download, EntryManifest, EntryPoint};
use crate::entries::manifest_checks::CONNECTIONS;
use crate::model::value::Texts;
use crate::model::{Str, Value, as_class, of, validated, yaml};
use crate::py::Text;
use crate::val::{self, Val};
use crate::{chars, pyre};

// The Python module whose sentences these are.
const FRONT: &str = "harness.custom_entries.manifest";
const LONGEST: usize = 256 << 10;
// How deep its data may be nested.
const DEEPEST: usize = 24;
// The lines a person reads on its card: the longest each may be.
const LINES: [(&str, usize); 5] = [
    ("name", 60),
    ("summary", 1200),
    ("outcome", 120),
    ("made_by", 60),
    ("licence", 80),
];
const TIERS: [&str; 4] = ["R0", "R1", "R2", "R3"];
// The way of working Haskap gives every entry with MCP servers (manifest.py's CALL).
const CALL: &str = "call";
const PREFIX: &str = "custom-";

// Why a manifest cannot be used.
enum No {
    // In plain words.
    Cannot(String),
    // It says a field that Haskap writes itself: which, and why ("" for one of FORBIDDEN).
    Written(String, &'static str),
    // It holds only instructions: its name.
    Instructions(Str),
    // Lock ``.0`` holds line ``.1``, which is no pinned package.
    Lock(String, Text),
    Raised(PyErr),
}

type Read<T> = Result<T, No>;

impl From<PyErr> for No {
    fn from(e: PyErr) -> Self {
        No::Raised(e)
    }
}

impl From<No> for PyErr {
    fn from(no: No) -> PyErr {
        let (kind, a, b) = match no {
            No::Cannot(why) => ("cannot", why.into(), Text::default()),
            No::Written(field, why) => ("written", field.into(), Text::from(why)),
            No::Instructions(name) => ("instructions", Text::from(&*name), Text::default()),
            No::Lock(file, line) => ("lock", file.into(), line),
            No::Raised(e) => return e,
        };
        Python::attach(|py| {
            let made = py
                .import(FRONT)
                .and_then(|front| front.call_method1("_refused", (kind, a, b)));
            made.map_or_else(|e| e, PyErr::from_value)
        })
    }
}

fn cannot<T>(why: impl Into<String>) -> Read<T> {
    Err(No::Cannot(why.into()))
}

// Returns: ``str(value)``.
fn said(value: &Value) -> PyResult<String> {
    match value {
        Value::Text(t) => Ok(t.to_string()),
        other => Python::attach(|py| Ok(other.object(py)?.str()?.extract::<Text>()?.seen().into())),
    }
}

fn is(value: Option<&Value>, text: &str) -> bool {
    value.and_then(Value::text) == Some(text)
}

fn text(value: &str) -> Value {
    Value::Text(value.into())
}

fn map(rows: Vec<(&str, Value)>) -> Value {
    Value::Map(rows.into_iter().map(|(k, v)| (text(k), v)).collect())
}

// Returns: ``{**map(rows), **given}``.
fn over(rows: Vec<(&str, Value)>, given: &Value) -> Value {
    let given = given.map().unwrap_or_default();
    given.iter().fold(map(rows), |made, (k, v)| match k.text() {
        Some(k) => made.with(k, v.clone()),
        None => made,
    })
}

fn truthy(value: Option<&Value>) -> PyResult<bool> {
    value.map_or(Ok(false), Value::truthy)
}

// ------------------------------------------------------------------ what it may say

// Returns: Whether a text of its may hold ``c``: neither a control character nor one that is not seen (a bidi mark
//   can make a line read as another).
fn is_plain(c: char) -> bool {
    if c.is_ascii() {
        return !c.is_ascii_control() || matches!(c, '\n' | '\t');
    }
    !chars::is_unseen(c.into())
}

// Refuses a text with such a character anywhere in ``v``. ``at`` says where it is.
fn plain_texts(v: &Value, at: &str, depth: usize) -> Read<()> {
    if depth > DEEPEST {
        return cannot(format!("{at}: nested too deep"));
    }
    let unseen = || {
        cannot(format!(
            "{at}: a text may not hold control or invisible characters"
        ))
    };
    match v {
        Value::Text(t) if !t.chars().all(is_plain) => unseen(),
        // (Half of an emoji: a text Rust cannot hold.)
        Value::Other(any) if Python::attach(|py| any.bind(py).is_instance_of::<PyString>()) => {
            unseen()
        }
        Value::Map(rows) => {
            for (k, x) in rows.iter() {
                let Some(name) = k.text() else {
                    let half = Python::attach(|py| match k {
                        Value::Other(any) => any.bind(py).is_instance_of::<PyString>(),
                        _ => false,
                    });
                    return if half {
                        unseen()
                    } else {
                        cannot(format!("{at}: a name that is not text"))
                    };
                };
                plain_texts(k, at, depth + 1)?;
                let below = match depth {
                    0 => name.to_owned(),
                    _ => format!("{at}.{name}"),
                };
                plain_texts(x, &below, depth + 1)?;
            }
            Ok(())
        }
        Value::List(all) => {
            for (n, x) in all.iter().enumerate() {
                plain_texts(x, &format!("{at}.{n}"), depth + 1)?;
            }
            Ok(())
        }
        _ => Ok(()),
    }
}

// Refuses ``data`` when it says what Haskap writes itself: a fact about the entry (manifest.py's FORBIDDEN), or
//   one of the controls every entry has.
fn written(py: Python<'_>, data: &Value) -> Read<()> {
    let forbidden = py.import(FRONT)?.getattr("FORBIDDEN")?;
    for key in forbidden.try_iter()? {
        let key: String = key?.extract()?;
        let says = match key.split_once('.') {
            None => data.get(&key).is_some(),
            Some((top, sub)) => truthy(data.get(top).and_then(|held| held.get(sub)))?,
        };
        if says {
            return Err(No::Written(key, ""));
        }
    }
    let same = "every entry has the same controls";
    let points = data.get("entry_points");
    if let Some(Value::List(points)) = points
        && points.iter().any(|p| p.get("controls").is_some())
    {
        return Err(No::Written("entry_points.controls".into(), same));
    }
    if is(data.get("kind"), "host-agent") {
        return cannot("kind: a coding agent that runs by itself is own-client");
    }
    let pack = data.get("pack").and_then(|p| p.get("controls"));
    for (at, held) in [("controls", data.get("controls")), ("pack.controls", pack)] {
        let Some(held) = held.filter(|h| !matches!(h, Value::Null)) else {
            continue;
        };
        let Some(rows) = held.map() else {
            return Err(No::Written(at.into(), same));
        };
        // (Whether a stopped run goes on in its own session is its own to say.)
        let stray = rows
            .iter()
            .filter_map(|(k, _)| k.text())
            .find(|k| *k != "resume");
        if let Some(stray) = stray {
            return Err(No::Written(format!("{at}.{stray}"), same));
        }
    }
    Ok(())
}

// Refuses a signal rule's pattern (signals.*.log and the like, matched against a run's lines in Haskap itself)
//   that one line could keep busy for hours (manifest.py's _slow).
fn quick_patterns(front: &Any<'_>, v: &Value) -> Read<()> {
    match v {
        Value::Map(rows) => {
            for (k, x) in rows.iter() {
                if let Some(pattern) = x.text()
                    && matches!(k.text(), Some("log" | "command" | "text"))
                    && front.call_method1("_slow", (pattern,))?.is_truthy()?
                {
                    let shown = crate::py::cut(pattern, 60);
                    return cannot(format!(
                        "signals: the pattern “{shown}” is not one that is quick to look for"
                    ));
                }
                quick_patterns(front, x)?;
            }
            Ok(())
        }
        Value::List(all) => all.iter().try_for_each(|x| quick_patterns(front, x)),
        _ => Ok(()),
    }
}

// ------------------------------------------------------------------ the full manifest

// What its author wrote, checked, to complete it from.
#[pyclass(frozen)]
struct Written {
    data: Value,
}

// The accounts of its own it declares ({short name: Own}, harness.custom_entries.accounts).
struct Accounts<'py> {
    own: Dict<'py>,
    names: HashSet<String>,
}

impl<'py> Accounts<'py> {
    fn of(own: Dict<'py>) -> PyResult<Self> {
        let names = own.keys().extract::<Vec<String>>()?.into_iter().collect();
        Ok(Accounts { own, names })
    }

    // Returns: What ``check`` makes while entry ``slug``'s own accounts are known by their ids.
    fn known<T>(&self, slug: &str, check: impl FnOnce() -> Read<T>) -> Read<T> {
        if self.names.is_empty() {
            return check();
        }
        let py = self.own.py();
        let accounts = py.import("harness.custom_entries.accounts")?;
        let block = accounts.call_method1("declaring", (slug, &self.own))?;
        block.call_method0("__enter__")?;
        let made = check();
        block.call_method1("__exit__", (py.None(), py.None(), py.None()))?;
        made
    }

    // Returns: ``data`` with every place that names one of them naming it by its id for entry ``slug``.
    fn renamed(&self, data: &Value, slug: &str) -> Value {
        if self.names.is_empty() {
            return data.clone();
        }
        let one = |v: &Value| match v.text() {
            Some(name) if self.names.contains(name) => text(&format!("{PREFIX}{slug}.{name}")),
            _ => v.clone(),
        };
        // (The names in a list, the keys of a mapping, or the one name it is.)
        let all = |got: &Value| match got {
            Value::List(names) => Value::List(names.iter().map(one).collect()),
            Value::Map(rows) => {
                let mut out: Vec<(Value, Value)> = Vec::with_capacity(rows.len());
                for (k, v) in rows.iter() {
                    let k = one(k);
                    match out
                        .iter_mut()
                        .find(|(had, _)| k.text().is_some() && had.text() == k.text())
                    {
                        Some(row) => row.1 = v.clone(),
                        None => out.push((k, v.clone())),
                    }
                }
                Value::Map(out.into())
            }
            other => one(other),
        };
        let within = |at: &Value, key: &str| at_key(at, key, &all);
        let mut out = within(data, "accounts");
        out = within(&out, "account_use");
        out = at_key(&out, "network", &|net| {
            let net = within(net, "on_request");
            at_key(&net, "inbound", &|rows| {
                each(rows, &|row| within(row, "account"))
            })
        });
        out = at_key(&out, "entry_points", &|points| {
            each(points, &|p| within(p, "service_accounts"))
        });
        out = at_key(&out, "install", &|install| {
            at_key(install, "optional_data", &|sets| {
                each_of(sets, &|row| within(row, "account"))
            })
        });
        at_key(&out, "pack", &|pack| {
            let mut pack = at_key(pack, "mcp", &|rows| {
                each_of(rows, &|row| within(row, "by_account"))
            });
            pack = at_key(&pack, "remote_mcp", &|rows| {
                each_of(rows, &|row| within(row, "account"))
            });
            at_key(&pack, "own_programs", &|rows| {
                each(rows, &|row| within(row, "account"))
            })
        })
    }
}

// Returns: Mapping ``at`` with what ``change`` makes of its ``key``; ``at`` itself when it has none.
fn at_key(at: &Value, key: &str, change: &dyn Fn(&Value) -> Value) -> Value {
    match at.get(key) {
        Some(got) => at.with(key, change(got)),
        None => at.clone(),
    }
}

// Returns: List ``rows`` with ``change`` made to each, any other value as it is.
fn each(rows: &Value, change: &dyn Fn(&Value) -> Value) -> Value {
    match rows {
        Value::List(all) => Value::List(all.iter().map(change).collect()),
        other => other.clone(),
    }
}

// Returns: Mapping ``rows`` with ``change`` made to each of its values, any other value as it is.
fn each_of(rows: &Value, change: &dyn Fn(&Value) -> Value) -> Value {
    match rows {
        Value::Map(all) => Value::Map(all.iter().map(|(k, v)| (k.clone(), change(v))).collect()),
        other => other.clone(),
    }
}

// Returns: ``data``'s mapping ``key`` ({} when it is left out). Errors: when it is something else.
fn mapping(data: &Value, key: &str) -> Read<Value> {
    match data.get(key) {
        None | Some(Value::Null) => Ok(map(vec![])),
        Some(got) if got.map().is_some() => Ok(got.clone()),
        Some(_) => cannot(format!("{key}: not a mapping")),
    }
}

// Returns: How it is installed, with what its author left out: Python packages from requirements.lock beside its
//   own source, Node packages from package-lock.json, and nothing for a skill pack that brings no programs.
fn install(data: &Value, skills: bool, pack: Option<&Value>) -> Read<Value> {
    let mut got = mapping(data, "install")?;
    let mut brings = false;
    for key in [
        "tools",
        "platform_tools",
        "mcp",
        "python",
        "container_tools",
    ] {
        brings |= truthy(pack.and_then(|p| p.get(key)))?;
    }
    if got.get("method").is_none() {
        let method = if skills && !brings {
            "none"
        } else {
            "pip-venv"
        };
        got = got.with("method", text(method));
    }
    let python = || vec![("python", text("3.12")), ("source_use", text("path"))];
    Ok(match got.get("method").and_then(Value::text) {
        Some("pip-venv") => {
            let mut start = python();
            start.insert(0, ("lockfile", text("requirements.lock")));
            let made = over(start, &got);
            let version = made
                .get("python")
                .map(said)
                .transpose()?
                .unwrap_or_default();
            made.with("python", text(&version))
        }
        Some("npm-ci") => over(vec![("lockfile", text("package-lock.json"))], &got),
        Some("release") if truthy(got.get("lockfile"))? => over(python(), &got),
        _ => got,
    })
}

// Returns: Its models section ``got``, with every connection it does not name: through Haskap's proxy for an entry
//   that calls a model, none for one that does not.
fn models(got: &Value) -> Read<Value> {
    let got = match got.get("protocol") {
        Some(_) => got.clone(),
        None => got.with("protocol", text("none")),
    };
    for (_, name) in got.get("env").and_then(Value::map).unwrap_or_default() {
        if !name.truthy()? {
            continue;
        }
        let name = said(name)?;
        let mut all = name.bytes().enumerate();
        let sound = name.len() <= 64
            && all.all(|(i, b)| {
                b == b'_' || b.is_ascii_alphabetic() || (i > 0 && b.is_ascii_digit())
            });
        if !sound {
            let shown = crate::py::cut(&name, 40);
            return cannot(format!("models.env: “{shown}” is not a variable's name"));
        }
    }
    let none = is(got.get("protocol"), "none");
    let plain = CONNECTIONS.map(|c| {
        let how = match c {
            _ if none => "unsupported",
            "api_key" | "openrouter" | "local" => "proxy",
            _ => "rehost",
        };
        (c, text(how))
    });
    let given = got.get("connections").filter(|c| c.map().is_some());
    let all = over(plain.to_vec(), given.unwrap_or(&Value::Null));
    Ok(got.with("connections", all))
}

// Who an entry is: the name its folder gives it and that folder's hash, who made it and its licence.
struct Who<'a> {
    slug: &'a str,
    digest: &'a str,
    made_by: &'a str,
    licence: &'a str,
}

// Returns: ``data`` completed: the facts Haskap writes, and what its author left out.
// Errors: a value the built-in manifest refuses.
fn full(
    front: &Any<'_>,
    data: &Value,
    own: &Accounts<'_>,
    who: &Who<'_>,
) -> Read<Arc<EntryManifest>> {
    let mut out = own.renamed(data, who.slug);
    let mut points: Vec<Value> = match out.get("entry_points") {
        Some(Value::List(all)) => all.iter().filter(|p| p.map().is_some()).cloned().collect(),
        _ => vec![],
    };
    let given_pack = out.get("pack").cloned();
    let pack = given_pack.as_ref().filter(|p| p.map().is_some());
    if truthy(pack.and_then(|p| p.get("mcp")))?
        && !truthy(mapping(&out, "sandbox")?.get("stack"))?
        && !points.iter().any(|p| is(p.get("id"), CALL))
    {
        points.push(Value::of(&front.getattr("_CALL_POINT")?)?);
        out = out.with("entry_points", Value::List(points.clone().into()));
        // (With a way of its own to run it is no longer only for the agents that use it.)
        if is(out.get("kind"), "skill-pack") {
            out = out.with("kind", text("own-client"));
        }
    }
    let mut on_host = 0;
    for p in &points {
        on_host += usize::from(truthy(p.get("uses"))?);
    }
    let kind = match out.get("kind") {
        Some(kind) if kind.truthy()? => kind.clone(),
        _ if truthy(given_pack.as_ref())? && on_host == points.len() => text("skill-pack"),
        _ => text("own-client"),
    };
    let (skills, client) = (is(Some(&kind), "skill-pack"), is(Some(&kind), "own-client"));
    let licence = match who.licence {
        "" => front.getattr("NO_LICENCE")?.extract()?,
        given => given.to_owned(),
    };
    let area = if areas::is_free(&licence) {
        "catalog_upstream"
    } else {
        "nonfree_upstream"
    };
    let id = format!("{PREFIX}{}", who.slug);
    let digest = who.digest;
    let upstream = map(vec![
        // (Its repository does not exist: this names the folder's hash as the pin.)
        (
            "repo",
            text(&format!("https://custom.invalid/{}", who.slug)),
        ),
        ("commit", text(crate::py::cut(digest, 40))),
        ("tag", text(crate::py::cut(digest, 8))),
        ("licence", text(&licence)),
        ("licence_files", Value::List([].into())),
        ("authors", text(who.made_by)),
    ]);
    let installs = install(&out, skills, pack)?;
    let network = over(
        vec![("models", text("proxy-only"))],
        &mapping(&out, "network")?,
    );
    let searches = network
        .get("search")
        .is_some_and(|s| s.text() != Some("none"))
        || matches!(network.get("hosted_search"), Some(Value::Bool(true)));
    for (key, value) in [
        ("schema", Value::Int(1)),
        ("source", map(vec![("path", text(&format!("{area}/{id}")))])),
        ("id", text(&id)),
        ("kind", kind),
        ("upstream", upstream),
        ("install", installs),
        ("network", network),
        (
            "sandbox",
            over(vec![("workspace", text("ro"))], &mapping(&out, "sandbox")?),
        ),
        (
            "compute",
            over(
                vec![("machine", Value::Bool(true))],
                &mapping(&out, "compute")?,
            ),
        ),
    ] {
        out = out.with(key, value);
    }
    let given = mapping(&out, "models")?;
    if !skills {
        out = out.with("models", models(&given)?);
    } else if given
        .get("protocol")
        .is_none_or(|p| p.text() == Some("none"))
    {
        // (The agents that use it have the model.)
        out = out.without("models");
    }
    let restart = || text("restart");
    let says = mapping(&out, "controls")?.get("resume").cloned();
    let base = map(vec![
        ("pause", text("proxy-hold-and-stop")),
        ("resume", says.unwrap_or_else(restart)),
        (
            "search",
            text(if searches || skills {
                "recorded"
            } else {
                "blocked"
            }),
        ),
        (
            "risky_commands",
            text(if skills { "hooks" } else { "execve-audit" }),
        ),
        ("result_checks", text("by-output-kind")),
        ("approval", text("settings-mode")),
        ("credit", text("graph-node")),
    ]);
    out = out.with("controls", base.clone());
    if skills {
        // (Its own entry points, with no agent and no model: checked as any program of its own is.)
        let own = base
            .with("resume", restart())
            .with("search", text("blocked"));
        let own = own.with("risky_commands", text("execve-audit"));
        for p in &mut points {
            if !truthy(p.get("uses"))? && matches!(p.get("model"), Some(Value::Bool(false))) {
                *p = p.with("controls", own.clone());
            }
        }
        out = out.with("entry_points", Value::List(points.into()));
    }
    if let Some(pack) = pack {
        let resume = mapping(pack, "controls")?.get("resume").cloned();
        let mut pack = pack.without("controls");
        if client {
            let own = base.with("resume", resume.unwrap_or_else(restart));
            let own = own.with("search", text("recorded"));
            pack = pack.with("controls", own.with("risky_commands", text("hooks")));
        }
        out = out.with("pack", pack);
    }
    if let Some(choose) = out.get("choose").filter(|c| c.map().is_some()) {
        let sources = Value::List([text("manifest.yaml")].into());
        out = out.with("choose", over(vec![("sources", sources)], choose));
    }
    let risk = mapping(&out, "risk")?;
    let tier = match risk.get("tier") {
        None | Some(Value::Null) => "R0",
        Some(said) => match TIERS.into_iter().find(|t| said.text() == Some(t)) {
            Some(tier) => tier,
            None => return cannot(format!("risk.tier: one of {}", TIERS.join(", "))),
        },
    };
    let checked = || -> Read<Arc<EntryManifest>> {
        // (Checked first with the highest, then given the tier the rules come to.)
        let read = |tier: &str| {
            let data = out.with("risk", risk.without("tier").with("tier", text(tier)));
            validated::<EntryManifest>(&data, "CustomManifest")
        };
        let highest = read("R3")?;
        match tier.max(floor(front.py(), &highest)?) {
            "R3" => Ok(highest),
            tier => Ok(read(tier)?),
        }
    };
    own.known(who.slug, checked).map_err(|no| match no {
        No::Raised(e) => refusal(front, e),
        no => no,
    })
}

// Returns: Why the built-in manifest refused it, of its error ``e``, in the words of manifest.py's _said.
fn refusal(front: &Any<'_>, e: PyErr) -> No {
    let py = front.py();
    let its = e.is_instance_of::<PyValueError>(py)
        || e.is_instance_of::<PyTypeError>(py)
        || e.is_instance_of::<PyKeyError>(py)
        || e.is_instance_of::<PyAttributeError>(py)
        || e.is_instance_of::<PyRecursionError>(py);
    if !its {
        return No::Raised(e);
    }
    let words = front.call_method1("_said", (e.value(py),));
    match words.and_then(|w| w.extract::<Text>()) {
        Ok(why) => No::Cannot(why.seen().into()),
        Err(e) => No::Raised(e),
    }
}

// Returns: The least risk tier manifest ``m`` may have (manifest.py's tier_floor).
fn floor(py: Python<'_>, m: &EntryManifest) -> PyResult<&'static str> {
    let mut floor = m.pack.as_ref().map_or("R0", |p| p.tier());
    if m.sandbox.stack.is_some() {
        floor = floor.max("R1");
    }
    for (id, _) in m.account_use.iter().filter(|(_, u)| u.required) {
        if floor >= "R2" {
            break;
        }
        let known = py.import("harness.entries.accounts")?.getattr("ACCOUNTS")?;
        let account = known.call_method1("get", (id,))?;
        if account.is_none() {
            continue;
        }
        for field in account.getattr("fields")?.try_iter()? {
            if field?.getattr("secret")?.is_truthy()? {
                floor = floor.max("R2");
            }
        }
    }
    Ok(floor)
}

impl EntryManifest {
    // Returns: Whether entry point ``p`` is the one Haskap gave it (manifest.py's is_call).
    fn gave(&self, p: &EntryPoint) -> bool {
        *p.id == *CALL
            && p.argv.len() == 1
            && *p.argv[0] == *CALL
            && self.pack.as_ref().is_some_and(|pack| !pack.mcp.is_empty())
    }

    // Returns: Its own entry points: all but the one Haskap gave it, which reaches nothing the others do not.
    fn its_own(&self) -> impl Iterator<Item = &Arc<EntryPoint>> + Clone {
        self.entry_points.iter().filter(|p| !self.gave(p))
    }

    // Returns: Whether something of it runs without a model (manifest.py's runs).
    fn runs(&self) -> bool {
        let Some(pack) = &self.pack else { return true };
        self.its_own().any(|p| p.uses.is_empty())
            || !(pack.tools.is_empty()
                && pack.platform_tools.is_empty()
                && pack.mcp.is_empty()
                && pack.remote_mcp.is_empty()
                && pack.adapter_tools.is_empty()
                && pack.platform_adapter_tools.is_empty()
                && pack.container_tools.is_empty()
                && pack.own_programs.is_empty())
            || self.sandbox.stack.is_some()
    }
}

// Returns: The manifest Python object ``m`` holds. Errors: TypeError for anything else.
fn held(m: &Any<'_>) -> PyResult<Arc<EntryManifest>> {
    of::<EntryManifest>(m).ok_or_else(|| PyTypeError::new_err("not an entry's manifest"))
}

// ------------------------------------------------------------------ reading one

// Returns: What manifest text ``raw`` holds, by PyYAML where it has what is rare in YAML, or is none.
fn document(front: &Any<'_>, raw: &[u8]) -> Read<Value> {
    if raw.len() > LONGEST {
        return cannot("it is too long");
    }
    let read = |text| yaml::read_told(text, &mut Texts::default());
    match std::str::from_utf8(raw).ok().and_then(read) {
        // (An alias repeats what it names: a small file could stand for a huge one.)
        Some((_, true)) => cannot("it has a YAML alias (*name)"),
        Some((data, false)) => Ok(data),
        None => Ok(Value::of(&front.call_method1("_rare", (raw,))?)?),
    }
}

// What a manifest was read as: the fields of manifest.py's Authored, in their order.
type Authored<'py> = (Written, Dict<'py>, Any<'py>, String, String, Any<'py>);

// Returns: ``data`` as an authored manifest. Errors: why it cannot be one.
fn checked<'py>(front: &Any<'py>, given: &Value) -> Read<Authored<'py>> {
    let py = front.py();
    if given.map().is_none() {
        return cannot("it is not a mapping");
    }
    plain_texts(given, "the manifest", 0)?;
    written(py, given)?;
    let mut data = given.clone();
    for (what, longest) in LINES {
        let line = match data.get(what) {
            None => continue,
            Some(Value::Null) => String::new(),
            Some(line) => pyre::one_line(&said(line)?),
        };
        if pyre::len(&line) > longest {
            return cannot(format!("{what}: longer than {longest} characters"));
        }
        data = data.with(what, text(&line));
    }
    let line = |what: &str| {
        data.get(what)
            .and_then(Value::text)
            .unwrap_or_default()
            .to_owned()
    };
    let (made_by, licence) = (line("made_by"), line("licence"));
    if made_by.contains('@') {
        return cannot("made_by is a name, not an e-mail address");
    }
    let one = match data.get("schema") {
        Some(Value::Int(n)) => *n == 1,
        Some(Value::Bool(b)) => *b,
        Some(Value::Float(n)) => *n == 1.0,
        _ => false,
    };
    if !one {
        return cannot("schema: must be 1");
    }
    let tests = data.get("tests").cloned().unwrap_or(Value::Null);
    let commands = match &tests {
        Value::List(all) if all.len() <= 20 => Some(&**all),
        other if !other.truthy()? => Some(&[][..]),
        _ => None,
    };
    let words = |c: &Value| match c {
        Value::List(all) if !all.is_empty() => all
            .iter()
            .map(|a| a.text().map(str::to_owned))
            .collect::<Option<Vec<_>>>(),
        _ => None,
    };
    let commands = commands.and_then(|all| all.iter().map(words).collect::<Option<Vec<_>>>());
    let Some(commands) = commands else {
        return cannot("tests: a list of commands, each a list of its arguments");
    };
    let mut accounts = (Value::List([].into()), PyDict::new(py));
    let declared = data.get("accounts").cloned().unwrap_or(Value::Null);
    if declared.truthy()? {
        let own = py.import("harness.custom_entries.accounts")?;
        let got = own.call_method1("declared", (declared.object(py)?,))?;
        accounts = (
            Value::of(&got.get_item(0)?)?,
            got.get_item(1)?.cast_into().map_err(PyErr::from)?,
        );
    }
    for key in ["made_by", "licence", "schema", "tests", "accounts"] {
        data = data.without(key);
    }
    data = data.with("accounts", accounts.0);
    if let Some(signals) = data.get("signals") {
        quick_patterns(front, signals)?;
    }
    let own = Accounts::of(accounts.1)?;
    // (Under a stand-in id: ``completed`` gives it its own.)
    let zeros = "0".repeat(64);
    let who = Who {
        slug: "entry",
        digest: &zeros,
        made_by: &made_by,
        licence: &licence,
    };
    let full = full(front, &data, &own, &who)?;
    if pyre::len(&full.name) < 2 {
        return cannot("name: too short");
    }
    if !full.runs() {
        return Err(No::Instructions(full.name.clone()));
    }
    let commands = commands.into_iter().map(|c| PyTuple::new(py, c));
    let commands = PyTuple::new(py, commands.collect::<PyResult<Vec<_>>>()?)?;
    Ok((
        Written { data },
        own.own,
        custom(front, full)?,
        made_by,
        licence,
        commands.into_any(),
    ))
}

// Returns: Manifest ``m`` as a CustomManifest.
fn custom<'py>(front: &Any<'py>, m: Arc<EntryManifest>) -> PyResult<Any<'py>> {
    let class = front.getattr("CustomManifest")?;
    as_class(class.cast::<PyType>()?, m)
}

// Returns: The manifest of the entry in folder ``root``, as checked has it.
#[pyfunction]
fn authored(py: Python<'_>, root: PathBuf) -> PyResult<Authored<'_>> {
    let front = py.import(FRONT)?.into_any();
    let raw = folder::whole(py, &root, "adapter/manifest.yaml")?;
    Ok(checked(&front, &document(&front, &raw)?)?)
}

#[pyfunction]
fn parsed<'py>(data: &Any<'py>) -> PyResult<Authored<'py>> {
    let front = data.py().import(FRONT)?.into_any();
    Ok(checked(&front, &Value::of(data)?)?)
}

#[pyfunction]
fn completed<'py>(
    py: Python<'py>,
    written: &Bound<'py, Written>,
    own: Dict<'py>,
    made_by: &str,
    licence: &str,
    slug: &str,
    digest: &str,
) -> PyResult<Any<'py>> {
    let front = py.import(FRONT)?.into_any();
    let who = Who {
        slug,
        digest,
        made_by,
        licence,
    };
    let made = full(&front, &written.get().data, &Accounts::of(own)?, &who)?;
    custom(&front, made)
}

#[pyfunction]
fn is_call(m: &Any<'_>, p: &Any<'_>) -> PyResult<bool> {
    let p = of::<EntryPoint>(p).ok_or_else(|| PyTypeError::new_err("not an entry point"))?;
    Ok(held(m)?.gave(&p))
}

#[pyfunction]
fn runs(m: &Any<'_>) -> PyResult<bool> {
    Ok(held(m)?.runs())
}

#[pyfunction]
fn tier_floor(m: &Any<'_>) -> PyResult<&'static str> {
    floor(m.py(), &*held(m)?)
}

// ------------------------------------------------------------------ what it installs

type Packages = IndexSet<(Text, Text)>;

// Returns: What the entry in folder ``root`` with manifest ``m`` installs (manifest.py's locked).
#[pyfunction]
fn locked(py: Python<'_>, root: PathBuf, m: &Any<'_>) -> PyResult<Vec<(Text, Text)>> {
    let m = held(m)?;
    let i = &m.install;
    let mut pythons = vec![&*i.source_builds, &*i.source_build_requirements];
    let mut nodes = vec![&*i.node_packages];
    nodes.extend(i.node_builds.iter().map(|b| &*b.lockfile));
    let uses =
        |method: &str| *i.method == *method || i.platform_method.values().any(|m| **m == *method);
    if uses("pip-venv") || (uses("release") && !i.lockfile.is_empty()) {
        pythons.push(&i.lockfile);
    }
    if uses("npm-ci") {
        nodes.push(&i.lockfile);
    }
    for env in i.environments.values() {
        pythons.extend([&*env.lockfile, &*env.builds, &*env.build_requirements]);
    }
    let unique = |all: Vec<&str>| -> Vec<String> {
        let all: IndexSet<&str> = all.into_iter().filter(|rel| !rel.is_empty()).collect();
        all.into_iter()
            .map(|rel| format!("adapter/{rel}"))
            .collect()
    };
    let mut out = Packages::new();
    for rel in unique(pythons) {
        python_lock(py, &root, &rel, &mut out)?;
    }
    let mut nodes = unique(nodes);
    if !i.node_lockfile.is_empty() {
        nodes.push(format!("tool/{}", i.node_lockfile));
    }
    for rel in nodes {
        node_lock(py, &root, &rel, &mut out)?;
    }
    let mut add = |url: &str, pin: &str| {
        out.insert((Text::from(url), Text::from(crate::py::cut(pin, 12))));
    };
    let file = |d: &Arc<Download>| (d.url.clone(), d.sha256.clone());
    let plain = i
        .release
        .values()
        .chain(i.extra.values().flat_map(|ds| ds.iter()))
        .chain(i.data.iter());
    for (url, pin) in plain.map(file) {
        add(&url, &pin);
    }
    for d in i.optional_data.values().flat_map(|o| o.files.iter()) {
        match d {
            DataFile::Plain(d) => add(&d.url, &d.sha256),
            DataFile::Hub(d) => add(&d.url, &d.oid),
        }
    }
    Ok(out.into_iter().collect())
}

// Returns: The refusal of ``line`` in lock ``rel``.
fn not_pinned(rel: &str, line: &Text) -> No {
    let name = rel.rsplit('/').next().unwrap_or(rel).to_owned();
    No::Lock(name, Text::part(chars::cut(line.as_ref(), 80)))
}

// Returns: ``text`` as its longest start of characters that are ``sound``, and what comes after that.
fn split(text: &str, sound: impl Fn(char) -> bool) -> (&str, &str) {
    text.split_at(text.find(|c| !sound(c)).unwrap_or(text.len()))
}

// Returns: The name and the version ``line`` of a lock pins, None when it is anything but one package with its
//   hashes: "name[extras]==version ; marker --hash=sha256:... --hash=sha256:...". Read once from start to end,
//   so a long line takes no longer than its length.
fn pinned(line: &str) -> Option<(&str, &str)> {
    const HASH: &str = "--hash=sha256:";
    let known = |more: &'static str| move |c: char| c.is_ascii_alphanumeric() || more.contains(c);
    let named = |text: &str, longest: usize| {
        text.starts_with(|c: char| c.is_ascii_alphanumeric()) && text.len() <= longest
    };
    let blank = |text: &str| text.chars().all(pyre::is_space);
    let (name, mut rest) = split(line, known("._-"));
    if let Some(extras) = rest.strip_prefix('[') {
        let (extras, after) = split(extras, known(",._ -"));
        rest = after
            .strip_prefix(']')
            .filter(|_| (1..=100).contains(&extras.len()))?;
    }
    let (version, rest) = split(rest.strip_prefix("==")?, known(".!+_-"));
    if !named(name, 100) || !named(version, 61) {
        return None;
    }
    let (before, mut hashes) = rest.split_at(rest.find(HASH)?);
    loop {
        let (sum, after) = split(
            hashes.strip_prefix(HASH)?,
            |c| matches!(c, '0'..='9' | 'a'..='f'),
        );
        if sum.len() != 64 {
            return None;
        }
        if after.is_empty() {
            break;
        }
        hashes = after.trim_start_matches(pyre::is_space);
        if hashes.len() == after.len() {
            return None;
        }
    }
    let sound = match before.split_once(';') {
        None => !before.is_empty() && blank(before),
        Some((gap, marker)) => {
            let from = marker.trim_start_matches(pyre::is_space);
            let its = from.trim_end_matches(pyre::is_space);
            blank(gap)
                && if its.is_empty() {
                    // (A space can be the marker, with another behind it.)
                    let mut most = marker.chars();
                    most.next_back();
                    most.any(|c| c == ' ')
                } else {
                    its.len() <= 300
                        && its.len() < from.len()
                        && its.chars().all(known("_.\"'<>=!() ,-"))
                }
        }
    };
    sound.then_some((name, version))
}

// Adds the packages of the requirements-style lock ``rel`` of the entry in ``root`` to ``out``.
// Errors: a line that names anything but a pinned package with its hashes.
fn python_lock(py: Python<'_>, root: &Path, rel: &str, out: &mut Packages) -> Read<()> {
    let raw = folder::whole(py, root, rel)?;
    py.detach(|| {
        let text = String::from_utf8_lossy(&raw);
        let text = text.replace("\\\r\n", " ").replace("\\\n", " ");
        for line in pyre::lines(&text) {
            // (A comment starts the line, or stands behind a space.)
            let starts = |(at, _): &(usize, &str)| {
                line[..*at].chars().next_back().is_none_or(pyre::is_space)
            };
            let end = line
                .match_indices('#')
                .find(starts)
                .map_or(line.len(), |(at, _)| at);
            let line = pyre::strip(&line[..end]);
            if line.is_empty() {
                continue;
            }
            let Some((name, version)) = pinned(line) else {
                return Err(not_pinned(rel, &Text::from(line)));
            };
            out.insert((name.to_ascii_lowercase().into(), version.into()));
        }
        Ok(())
    })
}

// Adds the packages of the package-lock.json ``rel`` of the entry in ``root`` to ``out``: each fetched over https
//   and checked against its own hash, or part of the project itself. Errors: one that is neither.
fn node_lock(py: Python<'_>, root: &Path, rel: &str, out: &mut Packages) -> Read<()> {
    let raw = folder::whole(py, root, rel)?;
    py.detach(|| node_rows(&raw, rel, out))
}

// Adds the packages of the package-lock.json ``raw``, whose file is ``rel``, to ``out``. Errors: node_lock's.
fn node_rows(raw: &[u8], rel: &str, out: &mut Packages) -> Read<()> {
    let doc = val::loaded_bytes(raw)?;
    let Some(rows) = doc
        .as_ref()
        .and_then(|d| d.get("packages"))
        .and_then(Val::dict)
    else {
        return Err(not_pinned(
            rel,
            &Text::from("(not a package-lock.json of npm 7 or later)"),
        ));
    };
    let word = |row: &Val, key: &str| val::word(row.get(key));
    for (at, row) in rows {
        if row.dict().is_none() {
            return Err(not_pinned(rel, at));
        }
        const FOLDER: &[u8] = b"node_modules/";
        let bytes: &[u8] = at.as_ref();
        let Some(i) = memchr::memmem::rfind(bytes, FOLDER) else {
            continue; // (The project itself.)
        };
        if row.get("inBundle").is_some_and(Val::truthy) {
            continue; // (Comes inside the package that bundles it, under that one's hash.)
        }
        let name = Text::part(&bytes[i + FOLDER.len()..]);
        let sums = word(row, "integrity")?;
        let hashed = ["sha512-", "sha256-", "sha384-", "sha1-"]
            .iter()
            .any(|s| sums.starts_with(s));
        let linked = row.get("link").is_some_and(Val::truthy);
        if linked || !word(row, "resolved")?.starts_with("https://") || !hashed {
            return Err(not_pinned(rel, &name));
        }
        let version = word(row, "version")?;
        out.insert((name, Text::part(chars::cut(version.as_ref(), 60))));
    }
    Ok(())
}

// ------------------------------------------------------------------ its name

// Returns: ``name`` as names are compared: its letters and digits, whatever their form or case.
#[pyfunction]
fn plain_name(name: Text) -> String {
    plain(&name.seen())
}

// Returns: plain_name's of a text that is whole. (Half of an emoji is neither a letter nor a digit.)
fn plain(name: &str) -> String {
    let folded = pyre::casefold(&pyre::normal("NFKC", name));
    let folded = pyre::normal("NFKD", &folded).into_owned();
    folded
        .chars()
        .filter(|c| chars::is_alnum((*c).into()))
        .collect()
}

// Returns: The alphabets ``name`` is written in, each by the first word of its letters' names in Unicode.
fn alphabets(py: Python<'_>, name: &str) -> PyResult<BTreeSet<String>> {
    let mut out = BTreeSet::new();
    for c in name.chars() {
        if c.is_ascii_alphabetic() {
            out.insert("LATIN".into());
        } else if pyre::is_alpha(c) {
            let known = py.import("unicodedata")?.call_method1("name", (c, "?"))?;
            let known: String = known.extract()?;
            out.extend(known.split_whitespace().next().map(str::to_owned));
        }
    }
    Ok(out)
}

// Returns: Why ``name`` cannot be a custom entry's, or "" (manifest.py's name_refusal).
#[pyfunction]
fn name_refusal(name: Text, others: &Bound<'_, PyDict>) -> PyResult<String> {
    let name = &*name.seen();
    let of = alphabets(others.py(), name)?;
    let alike = [
        "LATIN",
        "CYRILLIC",
        "GREEK",
        "ARMENIAN",
        "CHEROKEE",
        "FULLWIDTH",
        "MATHEMATICAL",
    ];
    let mixed = alike.iter().filter(|a| of.contains(**a)).count() > 1;
    let its = plain(name);
    let own = [
        "",
        "haskap",
        "claude",
        "claudecode",
        "codex",
        "openai",
        "anthropic",
    ];
    if mixed || of.contains("MATHEMATICAL") || of.contains("FULLWIDTH") || own.contains(&&*its) {
        return Ok(name.into());
    }
    for other in others.values() {
        let other: Text = other.extract()?;
        if plain(&other.seen()) == its {
            return Ok(other.seen().into_owned());
        }
    }
    Ok(String::new())
}

// ------------------------------------------------------------------ what it can access

// Returns: What an entry with manifest ``m``, ``accounts`` and ``packages`` can access (manifest.py's access).
#[pyfunction]
fn access<'py>(
    m: &Any<'py>,
    accounts: &Bound<'py, PyList>,
    packages: Vec<(Text, Text)>,
) -> PyResult<Dict<'py>> {
    let py = m.py();
    let m = held(m)?;
    let (net, sandbox, pack) = (&m.network, &m.sandbox, m.pack.as_deref());
    let spaces: HashSet<&str> = m
        .its_own()
        .map(|p| {
            if p.workspace.is_empty() {
                &*sandbox.workspace
            } else {
                &*p.workspace
            }
        })
        .collect();
    let mut ways: Vec<(&str, BTreeSet<String>)> = vec![];
    let ports = |all: &[i64]| all.iter().map(i64::to_string).collect::<BTreeSet<_>>();
    ways.push(("local_ports", ports(&net.local_ports)));
    ways.push((
        "on_request",
        net.on_request
            .values()
            .flat_map(|v| v.iter())
            .map(|s| s.to_string())
            .collect(),
    ));
    let mut by_account = BTreeSet::new();
    for (id, all) in net.account_ports.iter() {
        by_account.insert(id.to_owned());
        by_account.extend(ports(all));
    }
    ways.push(("account_ports", by_account));
    let given = [
        !net.local_ports.is_empty(),
        !net.on_request.is_empty(),
        !net.account_ports.is_empty(),
    ];
    let mut each = given.into_iter();
    ways.retain(|_| each.next() == Some(true));
    if *net.target != *"none" {
        ways.push(("target", BTreeSet::new()));
    }
    if !net.inbound.is_empty() {
        ways.push((
            "inbound",
            net.inbound.iter().map(|i| i.port.to_string()).collect(),
        ));
    }
    for (what, on) in [
        ("input_hosts", net.input_hosts),
        ("whois", net.whois),
        ("mail", net.mail),
        ("images", net.images),
        ("gemini", net.gemini),
        ("speech", net.speech),
        ("transcription", net.transcription),
        ("embeddings", net.embeddings),
        ("hosted_search", net.hosted_search),
    ] {
        if on {
            ways.push((what, BTreeSet::new()));
        }
    }
    let network = PyList::empty(py);
    for (what, value) in ways {
        network.append(dict!(py, {"what" => what, "value" => Vec::from_iter(value)}))?;
    }
    let mut needs: IndexSet<&str> = sandbox.needs.iter().map(|n| &**n).collect();
    needs.extend(sandbox.optional_needs.iter().map(|n| &**n));
    for (what, on) in [
        ("gpu", *m.compute.gpu != *"none"),
        ("home", sandbox.home),
        (
            "preview",
            sandbox.preview || m.entry_points.iter().any(|p| p.terminal),
        ),
        ("cache", m.cache.is_some()),
    ] {
        if on {
            needs.insert(what);
        }
    }
    let words = |all: &[Str]| all.iter().map(|s| s.to_string()).collect::<Vec<_>>();
    let points = PyList::empty(py);
    for p in m.its_own() {
        points.append(dict!(py, {
            "id" => &*p.id,
            "summary" => &*p.summary,
            "inputs" => p.inputs.iter().map(|i| &*i.name).collect::<Vec<_>>(),
            "outputs" => p.outputs.iter().map(|o| &*o.name).collect::<Vec<_>>(),
        }))?;
    }
    let programs: BTreeSet<&str> = pack
        .into_iter()
        .flat_map(|p| {
            let tables = p
                .tools
                .keys()
                .chain(p.mcp.keys())
                .chain(p.remote_mcp.keys());
            let tables = tables
                .chain(p.adapter_tools.keys())
                .chain(p.container_tools.keys());
            tables.chain(p.own_programs.iter().map(|o| &*o.name))
        })
        .collect();
    let calls = m.models.as_ref().is_none_or(|x| *x.protocol != *"none")
        || (pack.is_some() && m.entry_points.iter().any(|p| !p.uses.is_empty()));
    let held = m.compute.max_tasks.is_some_and(|n| n != 0)
        || sandbox.needs.iter().any(|n| **n == *"container");
    let listed = |(name, version): (Text, Text)| crate::py::joined(&[&name, &" ", &version]);
    Ok(dict!(py, {
        "files" => ["rw", "ro"].into_iter().find(|w| spaces.contains(w)).unwrap_or("none"),
        "hosts" => words(&net.hosts),
        "web" => *net.web == *"public" || m.its_own().any(|p| *p.web == *"public"),
        "search" => *net.search == *"haskap",
        "fetch" => *net.fetch == *"haskap",
        "network" => network,
        "model" => calls,
        "requests" => m.limits.as_ref().map_or(0, |l| l.requests),
        "packages" => packages.into_iter().map(listed).collect::<Vec<_>>(),
        "accounts" => accounts,
        "needs" => Vec::from_iter(needs),
        "agents" => words(&m.agents),
        // (What of its home every project's runs share: with no account of the person's, all of it.)
        "shared_home" => if !sandbox.home {
            vec![]
        } else if m.accounts.is_empty() {
            vec![".".to_owned()]
        } else {
            words(&sandbox.shared_home)
        },
        "hosts_of_pack" => pack.map_or_else(Vec::new, |p| words(&p.hosts)),
        "skills" => pack.map_or_else(Vec::new, |p| p.skills.iter().map(|s| s.name.to_string()).collect()),
        "programs" => Vec::from_iter(programs),
        "machine" => m.compute.machine,
        // (Held to it only with max_tasks, as harness.entries.broker does; 0: no limit.)
        "memory_mb" => if held { m.compute.memory_mb } else { 0 },
        "minutes" => m.its_own().map(|p| p.timeout_s).max().unwrap_or(0) / 60,
        "risk" => &*m.risk.tier,
        "reasons" => words(&m.risk.reasons),
        "confirm" => &*m.risk.confirm,
        "points" => points,
    }))
}

// Returns: What of ``now`` (access) goes beyond ``was``, as the names of its fields (manifest.py's grew).
#[pyfunction]
fn grew(was: &Any<'_>, now: &Any<'_>) -> PyResult<Vec<&'static str>> {
    let (was, now) = (Value::of(was)?, Value::of(now)?);
    let at = |of: &Value, key: &'static str| -> PyResult<Value> {
        of.get(key).cloned().ok_or_else(|| PyKeyError::new_err(key))
    };
    let mut out = vec![];
    let files = |of: &Value| -> PyResult<usize> {
        let held = at(of, "files")?;
        let place = ["none", "ro", "rw"]
            .iter()
            .position(|f| held.text() == Some(f));
        place.ok_or_else(|| PyValueError::new_err("no such access to files"))
    };
    if files(&now)? > files(&was)? {
        out.push("files");
    }
    for key in ["web", "search", "fetch", "model", "machine"] {
        if at(&now, key)?.truthy()? && !at(&was, key)?.truthy()? {
            out.push(key);
        }
    }
    let names = |of: &Value| -> HashSet<String> {
        of.items()
            .unwrap_or_default()
            .iter()
            .filter_map(Value::text)
            .map(str::to_owned)
            .collect()
    };
    for key in [
        "hosts",
        "needs",
        "agents",
        "hosts_of_pack",
        "skills",
        "programs",
    ] {
        if !names(&at(&now, key)?).is_subset(&names(&at(&was, key)?)) {
            out.push(key);
        }
    }
    let ways = |of: &Value| -> PyResult<HashSet<(String, String)>> {
        let mut all = HashSet::new();
        for way in at(of, "network")?.items().unwrap_or_default() {
            let what = at(way, "what")?.text().unwrap_or_default().to_owned();
            let value = names(&at(way, "value")?);
            if value.is_empty() {
                all.insert((what, String::new()));
            } else {
                all.extend(value.into_iter().map(|v| (what.clone(), v)));
            }
        }
        Ok(all)
    };
    if !ways(&now)?.is_subset(&ways(&was)?) {
        out.push("network");
    }
    let (had, has) = (
        names(&at(&was, "shared_home")?),
        names(&at(&now, "shared_home")?),
    );
    if !had.contains(".")
        && names(&at(&was, "needs")?).contains("home")
        && !has.is_subset(&had)
    {
        out.push("shared_home");
    }
    // (An account by its id, whether it is its own, the fields it has and the hosts its key is sent to.)
    type Use = (String, bool, Vec<String>, Vec<String>);
    let uses = |of: &Value| -> PyResult<HashSet<Use>> {
        let mut all = HashSet::new();
        for row in at(of, "accounts")?.items().unwrap_or_default() {
            let list = |key| -> PyResult<Vec<String>> {
                let held = at(row, key)?;
                let held = held.items().unwrap_or_default().iter();
                Ok(held.filter_map(Value::text).map(str::to_owned).collect())
            };
            let id = at(row, "id")?.text().unwrap_or_default().to_owned();
            all.insert((
                id,
                at(row, "own")?.truthy()?,
                list("fields")?,
                list("hosts")?,
            ));
        }
        Ok(all)
    };
    if !uses(&now)?.is_subset(&uses(&was)?) {
        out.push("accounts");
    }
    if at(&now, "risk")?.text() > at(&was, "risk")?.text() {
        out.push("risk");
    }
    Ok(out)
}

// What harness/custom_entries/manifest.py calls.
#[pymodule(name = "custom_entry_manifest")]
pub mod part {
    #[pymodule_export]
    const DEEPEST: usize = super::DEEPEST;
    #[pymodule_export]
    use super::{
        access, authored, completed, grew, is_call, locked, name_refusal, parsed, plain_name, runs,
        tier_floor,
    };
}
