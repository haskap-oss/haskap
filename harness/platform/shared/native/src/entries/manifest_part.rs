// harness/platform/shared/native/src/entries/manifest_part.rs
// Purpose: What Python calls of the manifests: their classes and names, a manifest's text read and checked, and
//   many files read at once, each processor its share.
// Used by: harness/entries/manifest.py, entry_graph.py, injection.py and signals.py, through
//   harness/platform/shared/native/src/lib.rs.

use std::path::PathBuf;
use std::sync::Arc;
use std::sync::atomic::{AtomicUsize, Ordering};

use pyo3::exceptions::PyValueError;
use pyo3::prelude::*;

use super::manifest::EntryManifest;
use crate::model::value::Texts;
use crate::model::{Bad, Sound, Value, validated, yaml};

// The most files read at the same time.
const AT_ONCE: usize = 4;

// Returns: The document ``text``, by PyYAML where it has what this reader leaves to it. Errors: PyYAML's.
pub fn document(py: Python<'_>, text: &str, texts: &mut Texts) -> PyResult<Value> {
    if let Some(made) = yaml::read(text, texts) {
        return Ok(made);
    }
    let yaml = py.import("yaml")?;
    let loader = match yaml.getattr("CSafeLoader") {
        Ok(fast) => fast,
        Err(_) => yaml.getattr("SafeLoader")?,
    };
    Value::of(&yaml.call_method1("load", (text, loader))?)
}

fn same(a: Option<&Value>, b: Option<&Value>) -> bool {
    match (a, b) {
        (None | Some(Value::Null), None | Some(Value::Null)) => true,
        (Some(a), Some(b)) => a.text().is_some() && a.text() == b.text(),
        _ => false,
    }
}

// Returns: Manifest document ``data`` without its entry points that are used from another device
//   (EntryPoint.from_afar), their graphs and signals, and the accounts only they use.
fn near(data: &Value) -> Value {
    let items = |v: Option<&Value>| v.and_then(Value::items).unwrap_or_default().to_vec();
    let points = items(data.get("entry_points"));
    let points = points.into_iter().filter(|p| p.map().is_some());
    let afar = |p: &Value| matches!(p.get("from_afar"), Some(Value::Bool(true)));
    let (gone, others): (Vec<Value>, Vec<Value>) = points.partition(afar);
    if gone.is_empty() {
        return data.clone();
    }
    let is_gone = |id: Option<&Value>| gone.iter().any(|g| same(g.get("id"), id));
    let left: Vec<Value> = others
        .into_iter()
        .filter(|p| !is_gone(p.get("id")))
        .collect();
    let uses = |points: &[Value], account: &Value| {
        points
            .iter()
            .flat_map(|p| items(p.get("service_accounts")))
            .any(|a| same(Some(&a), Some(account)))
    };
    let accounts = items(data.get("accounts")).into_iter();
    let accounts = accounts
        .filter(|a| !uses(&gone, a) || uses(&left, a))
        .collect();
    let mut out = data.with("entry_points", Value::List(left.clone().into()));
    out = out.with("accounts", Value::List(accounts));
    for key in ["graph", "signals"] {
        let Some(part) = data.get(key) else { continue };
        if let Some(own) = part.get("entry_points").and_then(Value::map) {
            let own = own.iter().filter(|(id, _)| !is_gone(Some(id)));
            let own = Value::Map(own.cloned().collect());
            out = out.with(key, part.with("entry_points", own));
        }
    }
    out
}

// Returns: The manifest whose document is ``data`` (``afar``: with what is used from another device). Errors:
//   ValueError naming ``path`` and every problem, or for what is no YAML mapping.
fn checked(data: &Value, path: &str, afar: bool) -> PyResult<Arc<EntryManifest>> {
    if data.map().is_none() {
        let why = format!("{path}: not a manifest (a YAML mapping)");
        return Err(PyValueError::new_err(why));
    }
    let near = (!afar).then(|| near(data));
    let made = validated::<EntryManifest>(near.as_ref().unwrap_or(data), "EntryManifest");
    made.map_err(|e| {
        Python::attach(|py| {
            if !e.is_instance_of::<PyValueError>(py) {
                return e;
            }
            let raised = PyValueError::new_err(format!("{path}: {}", e.value(py)));
            raised.set_cause(py, Some(e));
            raised
        })
    })
}

// Returns: The manifest in file ``path``, None when it is not there, not sound or PyYAML's to read.
fn from_file(path: &PathBuf, afar: bool, texts: &mut Texts) -> Option<Arc<EntryManifest>> {
    let text = String::from_utf8(std::fs::read(path).ok()?).ok()?;
    let data = yaml::read(&text, texts)?;
    checked(&data, "", afar).ok()
}

// Returns: The manifests in the files ``paths``, in that order, None for each from_file has none for.
fn from_files(paths: &[PathBuf], afar: bool) -> Vec<Option<Arc<EntryManifest>>> {
    let next = AtomicUsize::new(0);
    let share = || {
        let (mut mine, mut texts) = (Vec::new(), Texts::default());
        loop {
            let i = next.fetch_add(1, Ordering::Relaxed);
            let Some(path) = paths.get(i) else {
                return mine;
            };
            mine.push((i, from_file(path, afar, &mut texts)));
        }
    };
    let cores = std::thread::available_parallelism().map_or(1, usize::from);
    let mut out = vec![None; paths.len()];
    std::thread::scope(|scope| {
        let some: Vec<_> = (1..cores.min(AT_ONCE))
            .map(|_| scope.spawn(share))
            .collect();
        let others = some.into_iter().filter_map(|t| t.join().ok()).flatten();
        for (i, made) in share().into_iter().chain(others) {
            out[i] = made;
        }
    });
    out
}

// Returns: Nothing, when ``checked`` passed. Errors: ValueError with its words.
fn raised(checked: Sound) -> PyResult<()> {
    checked.map_err(|bad| match bad {
        Bad::Value(why) => PyValueError::new_err(why),
        Bad::Raised(e) => e,
    })
}

#[pymodule(submodule, name = "manifest")]
pub mod part {
    use std::path::PathBuf;
    use std::sync::Arc;

    use pyo3::prelude::*;
    use pyo3::types::{PyDict, PyList};
    use std::collections::HashMap;

    use super::super::entry_graph::{Flow, Graph};
    use super::super::manifest::{EntryManifest, ToolRoute};
    use super::super::manifest_checks as checks;
    use super::super::{entry_graph, flow_order, injection, manifest, signal_rules};
    use super::{checked, document, from_files, raised};
    use crate::model::value::Texts;
    use crate::model::{Cx, Fields, Held, Kind, List, Map, Str, Value, data, of};

    #[pymodule_init]
    fn init(module: &Bound<'_, PyModule>) -> PyResult<()> {
        module.add_class::<Held>()?;
        entry_graph::classes::add(module)?;
        injection::classes::add(module)?;
        signal_rules::classes::add(module)?;
        manifest::classes::add(module)?;
        module.add("PLATFORMS", checks::PLATFORMS)?;
        module.add("DELIVERY", checks::DELIVERY)?;
        module.add("CONNECTIONS", checks::CONNECTIONS)?;
        module.add("WINDOWS_PACKED", checks::WINDOWS_PACKED)?;
        module.add("MAC_PACKED", checks::MAC_PACKED)?;
        module.add("LIBRARY_INPUT", checks::LIBRARY_INPUT)?;
        module.add("TOOL_PROVIDERS", checks::TOOL_PROVIDERS)?;
        module.add("INTERCEPT_HOSTS", checks::INTERCEPT_HOSTS)?;
        module.add("PLAN_FAMILY", checks::PLAN_FAMILY)?;
        module.add("MODEL_HOSTS", checks::MODEL_HOSTS)?;
        module.add("MAX_HOSTS", checks::MAX_HOSTS)?;
        module.add("TOOL_ENV_REFUSED", checks::TOOL_ENV_REFUSED)?;
        module.add("PROPRIETARY", checks::PROPRIETARY)?;
        module.add("PACK_HOSTS", checks::PACK_HOSTS)?;
        module.add("ORCHESTRATOR_AGENTS", checks::ORCHESTRATOR_AGENTS)?;
        module.add("PACK_PERSON", checks::PACK_PERSON)?;
        module.add("CACHE_ENV", checks::CACHE_ENV)?;
        module.add("CACHE_SOURCES", checks::CACHE_SOURCES)?;
        module.add("REPEAT_WORDS", entry_graph::REPEAT_WORDS)?;
        module.add("HOOK_EVENTS", injection::HOOK_EVENTS)?;
        // The schema as it is written, with what each field means.
        module.add("SOURCE", include_str!("manifest.rs"))
    }

    fn object(py: Python<'_>, it: Arc<EntryManifest>) -> PyResult<Bound<'_, PyAny>> {
        EntryManifest::object(py, it)
    }

    // Returns: The manifest ``text`` is, checked. Errors: ValueError naming ``path`` (see checked).
    #[pyfunction]
    fn read<'py>(
        py: Python<'py>,
        text: &str,
        path: &str,
        afar: bool,
    ) -> PyResult<Bound<'py, PyAny>> {
        let data = document(py, text, &mut Texts::default())?;
        object(py, checked(&data, path, afar)?)
    }

    // Returns: The manifests in the files ``paths``, None for each that harness.entries.manifest.load has to
    //   read itself (to say what is wrong with it, or by PyYAML).
    #[pyfunction]
    fn read_all<'py>(
        py: Python<'py>,
        paths: Vec<PathBuf>,
        afar: bool,
    ) -> PyResult<Vec<Option<Bound<'py, PyAny>>>> {
        let made = py.detach(|| from_files(&paths, afar));
        made.into_iter()
            .map(|m| m.map(|m| object(py, m)).transpose())
            .collect()
    }

    // Returns: YAML document ``text`` as Python data. Errors: PyYAML's.
    #[pyfunction]
    fn yaml<'py>(py: Python<'py>, text: &str) -> PyResult<Bound<'py, PyAny>> {
        document(py, text, &mut Texts::default())?.object(py)
    }

    #[pyfunction]
    fn near<'py>(py: Python<'py>, data: &Bound<'py, PyDict>) -> PyResult<Bound<'py, PyAny>> {
        super::near(&Value::of(data)?).object(py)
    }

    // Returns: ``value`` as a model's field of kind ``T``. Errors: TypeError when it is none.
    fn kept<T: Kind>(value: &Bound<'_, PyAny>) -> PyResult<T> {
        let mut cx = Cx::default();
        let made = T::read(&mut cx, &Value::of(value)?, &[])?;
        made.ok_or_else(|| pyo3::exceptions::PyTypeError::new_err("not what a manifest has here"))
    }

    #[pyfunction]
    fn controls_checked(v: &Bound<'_, PyAny>) -> PyResult<()> {
        raised(checks::controls(&kept::<Map<Str>>(v)?))
    }

    #[pyfunction]
    fn model_tools(routes: &Bound<'_, PyAny>, hosts: &Bound<'_, PyAny>) -> PyResult<()> {
        let routes = kept::<List<Arc<ToolRoute>>>(routes)?;
        raised(checks::model_tools(&routes, &kept(hosts)?))
    }

    // Returns: The steps of ``flow`` (a graph, or an entry point's own) in the order they stand (see
    //   flow_order::arranged).
    #[pyfunction]
    fn arranged<'py>(
        py: Python<'py>,
        flow: &Bound<'py, PyAny>,
        titles: HashMap<String, String>,
        why: HashMap<String, Vec<String>>,
    ) -> PyResult<Bound<'py, PyList>> {
        let own = match of::<Graph>(flow) {
            Some(g) => Arc::new(Flow {
                rows: g.rows.clone(),
                loops: g.loops.clone(),
                edges: g.edges.clone(),
            }),
            None => kept::<Arc<Flow>>(flow)?,
        };
        flow_order::arranged(py, &own, &titles, &why)
    }

    #[pyfunction]
    fn injection_problems(
        m: &Bound<'_, manifest::classes::EntryManifest>,
    ) -> PyResult<Vec<String>> {
        Ok(injection::problems(&*data::<EntryManifest>(m)?))
    }

    #[pyfunction]
    fn signal_problems(m: &Bound<'_, manifest::classes::EntryManifest>) -> PyResult<Vec<String>> {
        Ok(signal_rules::problems(&*data::<EntryManifest>(m)?))
    }
}
