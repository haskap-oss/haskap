// harness/platform/shared/native/src/providers/client_models.rs
// Purpose: The models each connection's own client or provider lists: what a client's answer reads as, what
//   the lists kept say of a model (whether it is listed, its efforts, the limits reported for this account),
//   what they add to Haskap's own catalogue, and a list as the pages show it. The kept lists are held here
//   from one change of their file to the next.
// Used by: harness/providers/client_models.py, which asks the clients and keeps the file.

use std::collections::HashMap;

use pyo3::IntoPyObjectExt;
use pyo3::prelude::*;
use pyo3::types::{PyDict, PyInt, PyList, PyString};

use crate::data::{
    Any, Dict, as_dict, call, dict, dict_at, is, items, items_at, quiet, some, string, text_at,
    whole,
};
use crate::py::{Text, joined};

// The figures of a model a client may report.
const FIGURES: [&str; 2] = ["context", "max_output"];
// Who reports a route's limits, as the picker says it ("as Kimi reported"); an API key's is its
// provider's name.
const REPORTER: &[(&str, &str)] = &[
    ("claude-code", "Claude Code"),
    ("chatgpt", "Codex"),
    ("copilot", "GitHub Copilot"),
    ("kimi-code", "Kimi"),
];
// Routes whose list is read by asking the official client itself.
const ASKED: &[(&str, &str)] = &[
    ("claude-code", "Claude Code"),
    ("chatgpt", "Codex"),
    ("copilot", "the GitHub Copilot CLI"),
    ("antigravity", "the Antigravity CLI"),
];
// Claude Code's name for the 1M window (code.claude.com/docs/en/model-config: "[1m]").
const ONE_M: (&str, i64) = ("[1m]", 1_000_000);
// What every model the Antigravity CLI runs can take is the CLI's own, the same for each: tool calls (it
// calls a session's MCP tools: antigravity_runtime, tests/subscriptions/test_antigravity_runtime.py) and
// pictures (its ACP ``initialize`` answers ``promptCapabilities.image: true``; pinned 1.6.1).
const ANTIGRAVITY_CAPS: [&str; 2] = ["tool_calls", "vision"];

// Returns: What ``table`` has for ``route``.
fn named(table: &[(&'static str, &'static str)], route: &Text) -> Option<&'static str> {
    let row = table.iter().find(|(id, _)| route.is(id))?;
    Some(row.1)
}

// Returns: The name of the connection ``route``, or None for one that does not exist.
fn route_name<'py>(py: Python<'py>, route: &Text) -> PyResult<Option<Any<'py>>> {
    let adapter = call(py, "harness.providers", "adapter", (route,))?;
    if adapter.is_none() {
        return Ok(None);
    }
    adapter.getattr("name").map(Some)
}

// Returns: Who reports ``route``'s limits, else its name, else ``other``.
#[pyfunction]
pub fn reporter<'py>(py: Python<'py>, route: Text, other: Any<'py>) -> PyResult<Any<'py>> {
    if let Some(who) = named(REPORTER, &route) {
        return who.into_bound_py_any(py);
    }
    Ok(route_name(py, &route)?.unwrap_or(other))
}

// Returns: ``value`` when it is a whole number above 0.
fn above_nothing<'py>(value: Option<Any<'py>>) -> PyResult<Option<Any<'py>>> {
    match whole(value) {
        Some(n) if n.gt(0)? => Ok(Some(n)),
        _ => Ok(None),
    }
}

// ---- the lists kept

// One connection's kept list.
struct List {
    entry: Py<PyDict>,
    rows: Vec<Py<PyDict>>,
    // The rows a model is, by its reference or the client's own id, and by the bare id of either.
    full: HashMap<Text, Vec<usize>>,
    bare: HashMap<Text, Vec<usize>>,
    // Whether the entries are Haskap's own, where the client lists none: they are not its answer.
    catalogue: bool,
}

impl List {
    fn of(entry: &Dict<'_>) -> PyResult<Self> {
        let mut out = List {
            entry: entry.clone().unbind(),
            rows: Vec::new(),
            full: HashMap::new(),
            bare: HashMap::new(),
            catalogue: some(entry, "catalogue")?.is_some(),
        };
        for row in items_at(entry, "models")? {
            let Some(row) = as_dict(&row) else { continue };
            let i = out.rows.len();
            let own = text_at(&row, "model")?.id();
            out.bare.entry(own).or_default().push(i);
            for key in ["model", "id"] {
                let Some(name) = row.get_item(key)?.and_then(|n| n.extract::<Text>().ok()) else {
                    continue;
                };
                if key == "id" {
                    out.bare.entry(name.clone()).or_default().push(i);
                }
                out.full.entry(name).or_default().push(i);
            }
            out.rows.push(row.unbind());
        }
        Ok(out)
    }

    // Returns: The rows that are ``model`` (a reference, or the client's own id), in their order.
    fn of_model(&self, model: &Text) -> Vec<usize> {
        let found = [self.full.get(model), self.bare.get(&model.bare())];
        let mut out: Vec<usize> = found.into_iter().flatten().flatten().copied().collect();
        out.sort_unstable();
        out.dedup();
        out
    }
}

// The last list of each connection's client, as the file has them.
#[pyclass(frozen)]
pub struct Lists(HashMap<Text, List>);

#[pymethods]
impl Lists {
    // Inputs: routes is the file's "routes".
    #[new]
    fn new(routes: &Bound<'_, PyDict>) -> PyResult<Self> {
        let mut out = HashMap::new();
        for (route, entry) in routes {
            if let Some(entry) = as_dict(&entry) {
                out.insert(string(&route)?, List::of(&entry)?);
            }
        }
        Ok(Lists(out))
    }

    // Returns: Whether the last list ``route``'s client gave names ``model``.
    pub fn listed(&self, route: Text, model: Text) -> bool {
        let list = self.0.get(&route).filter(|l| !l.catalogue);
        list.is_some_and(|l| !l.of_model(&model).is_empty())
    }

    // Returns: The reasoning efforts the client listed for ``model``, or None when it listed none.
    fn efforts(&self, py: Python<'_>, route: Text, model: Text) -> PyResult<Option<Vec<Text>>> {
        let Some(list) = self.0.get(&route).filter(|l| !l.catalogue) else {
            return Ok(None);
        };
        let Some(first) = list.of_model(&model).first().copied() else {
            return Ok(None);
        };
        let all = items_at(list.rows[first].bind(py), "efforts")?;
        let said = all.iter().filter(|e| e.is_instance_of::<PyString>());
        let said = said.map(string).collect::<PyResult<Vec<Text>>>()?;
        Ok(Some(said).filter(|s| !s.is_empty()))
    }

    // Returns: The limits the client reported for ``model`` for this account ({"context"?, "max_output"?}):
    //   its last list's, else what its sessions reported.
    pub fn limits<'py>(&self, py: Python<'py>, route: Text, model: Text) -> PyResult<Dict<'py>> {
        let out = PyDict::new(py);
        let Some(list) = self.0.get(&route) else {
            return Ok(out);
        };
        let rows = if list.catalogue {
            Vec::new()
        } else {
            list.of_model(&model)
        };
        for i in rows {
            let row = list.rows[i].bind(py);
            for figure in FIGURES {
                if !out.contains(figure)?
                    && let Some(n) = above_nothing(row.get_item(format!("client_{figure}"))?)?
                {
                    out.set_item(figure, n)?;
                }
            }
        }
        let sessions = list.entry.bind(py).get_item("sessions")?;
        let Some(sessions) = sessions.and_then(|s| as_dict(&s)) else {
            return Ok(out);
        };
        let mut told = some(&sessions, &model)?;
        if told.is_none() {
            let bare = model.bare();
            for (name, said) in &sessions {
                if string(&name)?.bare() == bare {
                    told = Some(said);
                    break;
                }
            }
        }
        if let Some(told) = told.and_then(|t| as_dict(&t)) {
            for figure in FIGURES {
                if !out.contains(figure)?
                    && let Some(n) = above_nothing(told.get_item(figure)?)?
                {
                    out.set_item(figure, n)?;
                }
            }
        }
        Ok(out)
    }
}

// Returns: What the lists (``routes``, the file's) add to ``known`` (models.yaml's models), as
//   client_models.additions says. ``priced`` answers whether a connection's own list prices a model.
#[pyfunction]
fn additions<'py>(
    routes: &Bound<'py, PyDict>,
    known: &Bound<'py, PyDict>,
    priced: &Bound<'py, PyAny>,
) -> PyResult<Dict<'py>> {
    let py = routes.py();
    let out = PyDict::new(py);
    for (route, entry) in routes {
        let adapter = call(py, "harness.providers", "adapter", (&route,))?;
        let Some(entry) = as_dict(&entry).filter(|_| !adapter.is_none()) else {
            continue;
        };
        // Billed per token: a model is added only with a price (the snapshot's), which the spending limit
        // is enforced with; one without stays "no record" (never unpriced).
        let paid = !is(&adapter.getattr("route")?, "subscription");
        for row in items_at(&entry, "models")? {
            if !row.is_truthy()? {
                continue;
            }
            let row = row.cast_into::<PyDict>()?;
            let name = text_at(&row, "model")?;
            if name.halves().is_none() {
                continue;
            }
            if let Some(had) = known.get_item(&name)?.and_then(|k| as_dict(&k)) {
                if !dict_at(&had, "served_on")?.contains(&route)? {
                    let on = dict!(py, {"served_on" => PyDict::new(py)});
                    let record = out.call_method1("setdefault", (&name, on))?;
                    record
                        .get_item("served_on")?
                        .set_item(&route, PyDict::new(py))?;
                }
                continue;
            }
            let facts = call(py, "harness.providers.models_dev", "facts", (&name,))?;
            let facts = facts.cast_into::<PyDict>()?;
            if paid
                && some(&facts, "price")?.is_none()
                && !priced.call1((&route, &name))?.is_truthy()?
            {
                continue;
            }
            // What the client itself said of the model (the GitHub Copilot CLI's capabilities) wins over
            // the snapshot's.
            let caps = match some(&row, "client_caps")? {
                Some(caps) => items(&caps)?,
                None => items_at(&facts, "caps")?,
            };
            let fresh = dict!(py, {
                "name" => text_or(&row, "name", &name)?,
                "caps" => caps,
                "source" => "client-list",
                "listed" => true,
                "served_on" => PyDict::new(py),
            });
            let record = out.call_method1("setdefault", (&name, fresh))?;
            for figure in FIGURES {
                if let Some(n) = some(&row, format!("client_{figure}"))? {
                    record.set_item(figure, py.get_type::<PyInt>().call1((n,))?)?;
                } else if let Some(n) = some(&facts, figure)? {
                    record.set_item(figure, n)?;
                }
            }
            record
                .get_item("served_on")?
                .set_item(&route, PyDict::new(py))?;
        }
    }
    Ok(out)
}

// ---- what each client answers, as rows

// A row of a list: what the client calls a model, Haskap's reference, and what it says of it.
struct Row<'py> {
    id: Text,
    model: Text,
    name: Text,
    about: Text,
    default: bool,
    efforts: Vec<Any<'py>>,
    effort: Text,
}

impl<'py> Row<'py> {
    // Returns: The row of a model nothing more is said of.
    fn plain(id: Text, model: Text, name: Text) -> Self {
        Row {
            id,
            model,
            name,
            about: Text::default(),
            default: false,
            efforts: Vec::new(),
            effort: Text::default(),
        }
    }

    fn data(self, py: Python<'py>) -> PyResult<Dict<'py>> {
        Ok(dict!(py, {
            "id" => self.id,
            "model" => self.model,
            "name" => self.name,
            "description" => self.about,
            "default" => self.default,
            "efforts" => self.efforts,
            "default_effort" => self.effort,
        }))
    }
}

// Returns: ``str(held.get(key) or other)``.
fn text_or(held: &Dict<'_>, key: &str, other: &Text) -> PyResult<Text> {
    some(held, key)?.map_or_else(|| Ok(other.clone()), |v| string(&v))
}

// Returns: Claude Code's initialize models as rows. The "default" row stands for the model it resolves to
//   (``resolvedModel``), so choosing it picks that model.
#[pyfunction]
fn claude_rows<'py>(py: Python<'py>, models: Vec<Bound<'py, PyDict>>) -> PyResult<Vec<Dict<'py>>> {
    let mut out = Vec::new();
    for m in models {
        let id = string(&m.as_any().get_item("value")?)?;
        let bare = text_or(&m, "resolvedModel", &id)?;
        let mut efforts = Vec::new();
        if some(&m, "supportsEffort")?.is_some() {
            for e in items_at(&m, "supportedEffortLevels")? {
                efforts.push(string(&e)?.into_bound_py_any(py)?);
            }
        }
        let model = joined(&[&"anthropic/", &bare]);
        let row = Row {
            about: text_at(&m, "description")?,
            default: id.is("default"),
            efforts,
            ..Row::plain(id.clone(), model, text_or(&m, "displayName", &id)?)
        };
        let row = row.data(py)?;
        if bare.ends_with(ONE_M.0) {
            // The id Haskap runs asks Claude Code for the 1M window by name. (A row whose ``value`` alone
            // has it resolves to the bare id, which is what Haskap runs: no window is reported for it until a
            // session says one.)
            row.set_item("client_context", ONE_M.1)?;
        }
        out.push(row);
    }
    Ok(out)
}

// Returns: Codex's model/list as rows (models it marks hidden left out).
#[pyfunction]
fn codex_rows<'py>(py: Python<'py>, models: Vec<Bound<'py, PyDict>>) -> PyResult<Vec<Dict<'py>>> {
    let mut out = Vec::new();
    for m in models {
        let slug = text_or(&m, "model", &text_at(&m, "id")?)?;
        if slug.is_empty() || some(&m, "hidden")?.is_some() {
            continue;
        }
        let mut efforts = Vec::new();
        for e in items_at(&m, "supportedReasoningEfforts")? {
            if let Some(e) = as_dict(&e)
                && let Some(level) = some(&e, "reasoningEffort")?
            {
                efforts.push(string(&level)?.into_bound_py_any(py)?);
            }
        }
        let row = Row {
            id: text_or(&m, "id", &slug)?,
            model: joined(&[&"openai/", &slug]),
            name: text_or(&m, "displayName", &slug)?,
            about: text_at(&m, "description")?,
            default: some(&m, "isDefault")?.is_some(),
            efforts,
            effort: text_at(&m, "defaultReasoningEffort")?,
        };
        out.push(row.data(py)?);
    }
    Ok(out)
}

// Returns: The items of ``rows or []`` that are dicts with an "id", each with it.
fn with_id<'py>(rows: &Any<'py>) -> PyResult<Vec<(Dict<'py>, Text)>> {
    let mut out = Vec::new();
    for row in items(rows)?.iter().filter_map(as_dict) {
        if let Some(id) = some(&row, "id")? {
            out.push((row, string(&id)?));
        }
    }
    Ok(out)
}

// Returns: The GitHub Copilot CLI's models.list rows (harness.subscription.copilot_cli.model_rows) as
//   listing rows, references ``copilot/<id>``, with what the client said of each model: its window, output
//   limit, pictures and tool calls (``context``, ``max_output``, ``caps``), its reasoning levels and its
//   premium-request multiplier.
#[pyfunction]
fn copilot_rows<'py>(rows: &Bound<'py, PyAny>) -> PyResult<Vec<Dict<'py>>> {
    let py = rows.py();
    let mut out = Vec::new();
    for (r, id) in with_id(rows)? {
        let caps = PyList::empty(py);
        for (cap, key) in [("tool_calls", "tools"), ("vision", "vision")] {
            if some(&r, key)?.is_some() {
                caps.append(cap)?;
            }
        }
        let model = joined(&[&"copilot/", &id]);
        let row = Row {
            about: text_at(&r, "vendor")?,
            efforts: items_at(&r, "efforts")?,
            effort: text_at(&r, "default_effort")?,
            ..Row::plain(id.clone(), model, text_or(&r, "name", &id)?)
        };
        let row = row.data(py)?;
        row.set_item("client_caps", caps)?;
        for figure in FIGURES {
            if let Some(n) = some(&r, figure)? {
                let n = py.get_type::<PyInt>().call1((n,))?;
                row.set_item(format!("client_{figure}"), n)?;
            }
        }
        if let Some(times) = r.get_item("multiplier")?.filter(|t| !t.is_none()) {
            row.set_item("multiplier", times)?;
        }
        out.push(row);
    }
    Ok(out)
}

// Returns: The Antigravity CLI's models (harness.subscription.antigravity_cli.model_rows) as listing rows,
//   references ``antigravity/<id>``: each id names a model at one thinking level, as the CLI lists it
//   ("gemini-3.8-flash-low"), so each is offered as listed. The CLI says no window or output limit.
#[pyfunction]
fn antigravity_rows<'py>(rows: &Bound<'py, PyAny>) -> PyResult<Vec<Dict<'py>>> {
    let py = rows.py();
    let mut out = Vec::new();
    for (r, id) in with_id(rows)? {
        let (model, name) = (joined(&[&"antigravity/", &id]), text_or(&r, "name", &id)?);
        let row = Row::plain(id, model, name).data(py)?;
        row.set_item("client_caps", PyList::new(py, ANTIGRAVITY_CAPS)?)?;
        out.push(row);
    }
    Ok(out)
}

// Returns: The list a provider gave for an API key, OpenRouter or Kimi Code as rows.
// Inputs: offered are the ids it lists, sorted; serves the family its references begin with; limits what it
//   gave for this account ({id: {"context"?, "max_output"?}}); known models.yaml's models.
#[pyfunction]
fn offered_rows<'py>(
    route: Text,
    serves: Text,
    offered: Vec<Text>,
    limits: &Bound<'py, PyDict>,
    known: &Bound<'py, PyDict>,
) -> PyResult<Vec<Dict<'py>>> {
    let py = limits.py();
    let mut out = Vec::new();
    for id in offered {
        let model = if route.is("kimi-code") && id.starts_with("kimi-code/") {
            id.clone()
        } else {
            joined(&[&serves, &"/", &id])
        };
        let noted = dict_at(known, &model)?;
        let record = call(py, "harness.providers.models_dev", "record", (&model,))?;
        let record = as_dict(&record).unwrap_or_else(|| PyDict::new(py));
        let name = text_or(&noted, "name", &text_or(&record, "name", &id)?)?;
        let told = dict_at(limits, &id)?;
        let row = Row {
            about: text_at(&record, "description")?,
            ..Row::plain(id, model, name)
        };
        let row = row.data(py)?;
        for (figure, n) in told {
            let known = FIGURES.iter().any(|f| is(&figure, f));
            if known && n.is_instance_of::<PyInt>() && n.gt(0)? {
                row.set_item(joined(&[&"client_", &string(&figure)?]), n)?;
            }
        }
        out.push(row);
    }
    Ok(out)
}

// Returns: Rows for ``models`` ([(reference, name)]) that Haskap itself knows, where a client lists none.
#[pyfunction]
fn own_rows<'py>(py: Python<'py>, models: Vec<(Text, Text)>) -> PyResult<Vec<Dict<'py>>> {
    let rows = models.into_iter();
    rows.map(|(model, name)| Row::plain(model.bare(), model, name).data(py))
        .collect()
}

// ---- a list as the pages show it

// Where a figure came from, and the words for it, beside the figure.
const FACTS: [(&str, &str, &str); 2] = [
    ("context", "context_source", "context_words"),
    ("max_output", "output_source", "output_words"),
];

// Returns: The facts shown beside ``row`` on ``route``: its window and output limit as Haskap uses them
//   (harness.catalog.capabilities.limits: the client's report, Haskap's notes, models.dev) with where each
//   came from (``context_source``, ``output_source``) and the words for it; the snapshot's prices and release
//   day; and whether models.yaml (``known``) has Haskap's own notes on it. A model the catalogue does not
//   serve there: the client's figures, else the snapshot's.
fn facts<'py>(row: &Dict<'py>, route: &Text, known: &Dict<'py>) -> PyResult<Dict<'py>> {
    let py = row.py();
    let model = row.as_any().get_item("model")?;
    let all = call(py, "harness.providers.models_dev", "facts", (&model,))?;
    let all = all.cast_into::<PyDict>()?;
    let limits = if route.is_empty() {
        None
    } else {
        let got = call(
            py,
            "harness.catalog.capabilities",
            "limits",
            (route, &model),
        );
        quiet(py, got)?.and_then(|l| as_dict(&l))
    };
    if let Some(limits) = limits {
        let limits = limits.as_any();
        for (figure, source, words) in FACTS {
            all.call_method1("pop", (figure, py.None()))?;
            let n = limits.call_method1("get", (figure,))?;
            if n.is_truthy()? {
                all.set_item(figure, n)?;
                all.set_item(source, limits.get_item(source)?)?;
                all.set_item(words, limits.get_item(words)?)?;
            }
        }
    } else {
        // The client's own figures (the GitHub Copilot CLI's) before the snapshot's.
        let by = string(&reporter(
            py,
            route.clone(),
            "the client".into_bound_py_any(py)?,
        )?)?;
        for (figure, source, words) in FACTS {
            if let Some(n) = some(row, format!("client_{figure}"))? {
                all.set_item(figure, n)?;
                all.set_item(source, "client")?;
                all.set_item(words, joined(&[&"as ", &by, &" reported"]))?;
            } else if some(&all, figure)?.is_some() {
                all.set_item(source, "models.dev")?;
                all.set_item(words, "models.dev")?;
            }
        }
    }
    let out = PyDict::new(py);
    for key in [
        "context",
        "max_output",
        "released",
        "price",
        "source",
        "context_source",
        "context_words",
        "output_source",
        "output_words",
    ] {
        if let Some(v) = some(&all, key)? {
            out.set_item(key, v)?;
        }
    }
    out.set_item("known", known.contains(&model)?)?;
    Ok(out)
}

// Returns: A listing as callers see it (client_models.listing). Inputs: entry is the kept list, or None.
#[pyfunction]
fn view<'py>(
    route: Text,
    entry: Option<Bound<'py, PyDict>>,
    fresh: bool,
    error: Bound<'py, PyAny>,
    known: &Bound<'py, PyDict>,
) -> PyResult<Dict<'py>> {
    let py = known.py();
    let entry = entry.unwrap_or_else(|| PyDict::new(py));
    let name = match route_name(py, &route)? {
        Some(name) => name,
        None => (&route).into_bound_py_any(py)?,
    };
    let (mut first, mut rest, mut effort) = (Vec::new(), Vec::new(), false);
    for row in items_at(&entry, "models")? {
        let row = row.cast_into::<PyDict>()?.copy()?;
        row.update(facts(&row, &route, known)?.as_mapping())?;
        effort |= some(&row, "efforts")?.is_some();
        if some(&row, "default")?.is_some() {
            first.push(row);
        } else {
            rest.push(row);
        }
    }
    first.append(&mut rest);
    let client = match named(ASKED, &route) {
        Some(client) => client.into_bound_py_any(py)?,
        None => name.clone(),
    };
    let out = dict!(py, {
        "route" => &route,
        "route_name" => name,
        "client" => client,
        "models" => first,
        "at" => entry.get_item("at")?,
        "fresh" => fresh,
        "error" => error,
        "effort" => effort,
    });
    for key in ["subscription", "plan_tier"] {
        if let Some(v) = some(&entry, key)? {
            out.set_item(key, v)?;
        }
    }
    if some(&entry, "catalogue")?.is_some() {
        out.set_item("catalogue", true)?;
    }
    Ok(out)
}

// Keeps in ``entry`` (a route's kept list) what a session reported of ``model``'s limits (``got``), at
//   ``now``. Returns: Whether that is anything new.
#[pyfunction]
fn session_noted(
    entry: &Bound<'_, PyDict>,
    model: Text,
    got: &Bound<'_, PyDict>,
    now: f64,
) -> PyResult<bool> {
    let py = entry.py();
    let sessions = match entry.get_item("sessions")?.and_then(|s| as_dict(&s)) {
        Some(sessions) => sessions,
        None => {
            let none = PyDict::new(py);
            entry.set_item("sessions", &none)?;
            none
        }
    };
    let before = sessions.get_item(&model)?.and_then(|b| as_dict(&b));
    let new = before.map_or_else(|| Ok(PyDict::new(py)), |b| b.copy())?;
    let mut same = true;
    for (figure, n) in got {
        let had = new.get_item(figure)?;
        same &= had.map_or(Ok(false), |had| had.eq(n))?;
    }
    if same {
        return Ok(false);
    }
    new.update(got.as_mapping())?;
    new.set_item("at", now)?;
    sessions.set_item(model, new)?;
    Ok(true)
}

// What harness/providers/client_models.py calls.
#[pymodule(name = "client_models")]
pub mod part {
    #[pymodule_export]
    use super::{
        Lists, additions, antigravity_rows, claude_rows, codex_rows, copilot_rows, offered_rows,
        own_rows, reporter, session_noted, view,
    };
}
