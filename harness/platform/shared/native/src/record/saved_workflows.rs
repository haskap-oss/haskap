// harness/platform/shared/native/src/record/saved_workflows.rs
// Purpose: The person's saved and imported workflows and those in Trash, as their files hold them: listed, found by
//   name, asked who uses an agent; and the checks of what one is saved with.
// Used by: lib.rs (harness/record/saved_workflows.py, which writes them and whose header says what one is).

use std::cmp::Ordering;
use std::collections::{HashMap, HashSet};
use std::path::{Path, PathBuf};
use std::sync::Arc;

use pyo3::exceptions::{PyKeyError, PyOSError};
use pyo3::prelude::*;
use pyo3::types::{PyDict, PyFloat, PyList};

use crate::chars;
use crate::data::dict;
use crate::files;
use crate::py::Text;
use crate::record::kept::{File, Kept};
use crate::val::{self, Dict, Names, Val, each_of, text_of, word};

const NAME: std::ops::RangeInclusive<usize> = 2..=60;
const DESCRIPTION_MAX: usize = 300;
const MAX_INPUTS: usize = 8;
const INPUT_NAME_MAX: usize = 40;
const HINT_MAX: usize = 160;
const DEFAULT_MAX: usize = 200;
// A saved workflow's checks and what it delivers: as many lines, as long, as a plan's "done when" may have
// (harness.haskap_agents.planner.propose_task checks it), so any plan can be saved.
const MAX_LINES: usize = 12;
const LINE_MAX: usize = 400;
// A workflow's node fields that a run sets (harness.host.modifiers: the model and the machine of a step, tests that
// must pass, the reviewers' models), that hold a project's own memory (notes), or that name the person's Library items
// for one run (library). A saved or exported workflow never holds them: they are left out, and said.
const RUN_ONLY: [(&str, &str); 7] = [
    ("model", "its model"),
    ("machine", "its machine"),
    ("notes", "its project notes"),
    ("reviewers", "its reviewers' models"),
    ("tests", "its test command"),
    ("fail_to_pass", "the tests that must pass"),
    ("library", "its Library items"),
];

// The times a record has.
const TIMES: [&str; 3] = ["saved_at", "imported_at", "trashed_at"];

// The lists a record has, and whether each is one of objects.
const PARTS: [(&str, bool); 5] = [
    ("used_in", false),
    ("inputs", true),
    ("steps", true),
    ("checks", false),
    ("delivers", false),
];

const SAVED: &str = "saved";
const IMPORTED: &str = "imported";

// Where the workflows are kept (the saved, the imported, those in Trash), and the entries that were replaced: each old
// id's new one.
#[derive(FromPyObject)]
struct Store(PathBuf, PathBuf, PathBuf, HashMap<Text, Text>);

// Returns: ``value or ""`` as one line of text (whitespace runs made one space).
fn line(value: Option<&Val>) -> PyResult<Text> {
    Ok(word(value)?.squeezed())
}

// Returns: ``name`` as names are told apart by: whatever its case and spacing.
fn folded(name: Option<&Val>) -> PyResult<Vec<u8>> {
    Ok(chars::lowered(line(name)?.as_ref()))
}

// Returns: Which kind workflow id ``id`` is of; None for no id of one.
fn kind_of(id: &[u8]) -> Option<&'static str> {
    let (kind, end) = match id.split_at_checked(3)? {
        (b"ws-", end) => (SAVED, end),
        (b"wi-", end) => (IMPORTED, end),
        _ => return None,
    };
    let is_hex = |b: &u8| matches!(b, b'0'..=b'9' | b'a'..=b'f');
    (end.len() == 10 && end.iter().all(is_hex)).then_some(kind)
}

// Makes each of ``rec``'s times what harness.runtime.private_json.number has it as (0 for what is none): a damaged date
//   sorts like a missing one, so the rest of the list and its export remain available. One that is a text is left for
//   ``read_times``.
fn set_times(rec: &mut Dict) {
    for field in TIMES {
        if let Some(at) = val::get_mut(rec, field)
            && at.text().is_none()
        {
            let is_number = !matches!(at, Val::Bool(_));
            let read = at.number().filter(|f| is_number && f.is_finite());
            *at = Val::Float(read.unwrap_or(0.0));
        }
    }
}

// Makes each of ``rec``'s times that is a text the number Python reads in it, 0 for none.
fn read_times(py: Python<'_>, rec: &mut Dict) {
    for field in TIMES {
        if let Some(at) = val::get_mut(rec, field)
            && let Val::Str(text) = &*at
        {
            let float = py.get_type::<PyFloat>().call1((text,));
            let read = float.and_then(|f| f.extract::<f64>()).ok();
            *at = Val::Float(read.filter(|f| f.is_finite()).unwrap_or(0.0));
        }
    }
}

// Returns: Whether one of ``steps`` (a plan's, or a workflow's nodes) names an entry that was replaced.
fn is_old(steps: Option<&Val>, old: &HashMap<Text, Text>) -> bool {
    let names = |of: Option<&Val>| match of.and_then(|of| of.get("entry")) {
        Some(Val::Str(entry)) => old.contains_key(entry),
        _ => false,
    };
    let steps = steps.and_then(Val::list).unwrap_or(&[]);
    steps.iter().any(|s| names(Some(s)) || names(s.get("race")))
}

// Has each of ``steps`` (a plan's, or a workflow's nodes) that names an entry that was replaced, itself or as the second
//   agent that tries it, name the one that replaced it (harness.entries.registry.renamed).
fn rename(steps: Option<&mut Val>, old: &HashMap<Text, Text>) {
    let Some(Val::List(steps)) = steps else {
        return;
    };
    let now = |of: &mut Dict| {
        if let Some(Val::Str(entry)) = val::get_mut(of, "entry")
            && let Some(new) = old.get(entry)
        {
            *entry = new.clone();
        }
    };
    for step in steps {
        if let Val::Dict(step) = step {
            if let Some(Val::Dict(race)) = val::get_mut(step, "race") {
                now(race);
            }
            now(step);
        }
    }
}

// Makes each part of ``rec`` that is not what Haskap writes there hold nothing (a list, of objects for the inputs and the
//   steps; an object for where it is from), and gives a saved one the parts it lacks, as its name (its document's): a
//   damaged one leaves the other workflows, and the rest of this one, listed.
fn mend(rec: &mut Dict) {
    let is_saved = val::get(rec, "id")
        .and_then(Val::text)
        .is_some_and(|id| kind_of(id) == Some(SAVED));
    if is_saved {
        let named = |v: Option<&Val>| match v {
            Some(Val::Str(name)) if !name.is_empty() => Some(name.clone()),
            _ => None,
        };
        let its = || named(val::get(rec, "workflow").and_then(|w| w.get("name")));
        if named(val::get(rec, "name")).is_none() {
            let name = its().unwrap_or_else(|| "A workflow".into());
            rec.insert("name".into(), Val::Str(name));
        }
        if val::get(rec, "description").and_then(Val::text).is_none() {
            rec.insert("description".into(), Val::str(""));
        }
        for (field, _) in PARTS {
            if val::get(rec, field).is_none() {
                rec.insert(field.into(), Val::List(Vec::new()));
            }
        }
    }
    for (field, of_objects) in PARTS {
        let Some(part) = val::get_mut(rec, field) else {
            continue;
        };
        match part {
            Val::List(all) if of_objects => all.retain(|one| one.dict().is_some()),
            Val::List(_) => {}
            _ => *part = Val::List(Vec::new()),
        }
    }
    if let Some(source) = val::get_mut(rec, "source")
        && source.dict().is_none()
    {
        *source = Val::Dict(Dict::default());
    }
}

// Returns: The workflow record that a file's bytes ``data`` hold, just as they do; None where they hold none.
fn held_in(data: &[u8]) -> PyResult<Option<Dict>> {
    let text = std::str::from_utf8(data).ok();
    let rec = text.map_or(Ok(None), |text| val::loaded(text.as_bytes()))?;
    let Some(Val::Dict(rec)) = rec else {
        return Ok(None);
    };
    let has_workflow = val::get(&rec, "workflow").and_then(Val::dict).is_some();
    Ok(has_workflow.then_some(rec))
}

// Returns: held_in's, made whole (set_times, mend).
fn record_of(data: &[u8]) -> PyResult<Option<Arc<Dict>>> {
    let Some(mut rec) = held_in(data)? else {
        return Ok(None);
    };
    set_times(&mut rec);
    mend(&mut rec);
    Ok(Some(Arc::new(rec)))
}

// Returns: The workflow record in file ``path``, None where it cannot be read, read again only once the file is another;
//   one saved when an entry went by an id since replaced uses its replacement.
fn read(py: Python<'_>, path: &Path, old: &HashMap<Text, Text>) -> PyResult<Option<Arc<Dict>>> {
    static HELD: Kept<File<(Option<Arc<Dict>>, usize)>> = Kept::within(300, 1 << 20);
    let got = HELD.file(py, path, |data| Ok((record_of(&data)?, data.len())));
    let got = match got {
        Err(e) if e.is_instance_of::<PyOSError>(py) => return Ok(None),
        got => got?,
    };
    HELD.weighs(py, path, got.1);
    let Some(rec) = &got.0 else {
        return Ok(None);
    };
    let nodes = val::get(rec, "workflow").and_then(|w| w.get("nodes"));
    let is_text = |field| val::get(rec, field).is_some_and(|at| at.text().is_some());
    let has_old = is_old(nodes, old) || is_old(val::get(rec, "steps"), old);
    if !has_old && !TIMES.into_iter().any(is_text) {
        return Ok(Some(rec.clone()));
    }
    let mut rec = (**rec).clone();
    if let Some(Val::Dict(workflow)) = val::get_mut(&mut rec, "workflow") {
        rename(val::get_mut(workflow, "nodes"), old);
    }
    rename(val::get_mut(&mut rec, "steps"), old);
    read_times(py, &mut rec);
    Ok(Some(Arc::new(rec)))
}

// Returns: The records of the files in ``folder`` whose names begin with one of ``starts``, in the order of their names;
//   one that cannot be read is left out, and a folder that is not there has none. Errors: Python's OSError.
fn all_of(
    py: Python<'_>,
    folder: &Path,
    starts: &[&str],
    old: &HashMap<Text, Text>,
) -> PyResult<Vec<Arc<Dict>>> {
    let wanted = |entry: &std::fs::DirEntry| {
        let name = entry.file_name();
        let name = name.as_encoded_bytes();
        name.ends_with(b".json") && starts.iter().any(|s| name.starts_with(s.as_bytes()))
    };
    if !folder.is_dir() {
        return Ok(Vec::new());
    }
    let paths = files::listed(folder, wanted).map_err(|e| files::raised(py, &e, folder))?;
    let read = paths.iter().map(|path| read(py, path, old));
    read.filter_map(Result::transpose).collect()
}

// Puts ``all`` in the order of their time ``field`` (0 for one without), the newest first for ``is_newest``; those of the
//   same time stay as they are.
fn by_time(all: &mut [Arc<Dict>], field: &str, is_newest: bool) {
    let when = |rec: &Arc<Dict>| val::get(rec, field).and_then(Val::number).unwrap_or(0.0);
    all.sort_by(|a, b| {
        let (a, b) = if is_newest { (b, a) } else { (a, b) };
        when(a).partial_cmp(&when(b)).unwrap_or(Ordering::Equal)
    });
}

// A workflow the Workflows tab lists: its record, which kind it is, and how often it was used.
struct Row {
    rec: Arc<Dict>,
    kind: &'static str,
    used: usize,
}

impl Row {
    // Errors: Python's TypeError for a record whose uses or inputs cannot be gone over.
    fn new(rec: Arc<Dict>, kind: &'static str) -> PyResult<Row> {
        let used = count(val::get(&rec, "used_in"))?;
        if kind == IMPORTED {
            count(val::get(&rec, "inputs"))?;
        }
        Ok(Row { rec, kind, used })
    }

    fn id(&self) -> PyResult<Text> {
        val::get(&self.rec, "id").map_or(Ok("None".into()), text_of)
    }

    // Returns: What the workflow's own document has under ``key``.
    fn doc(&self, key: &str) -> Option<&Val> {
        val::get(&self.rec, "workflow").and_then(|w| w.get(key))
    }

    // Returns: Its name: a saved one's own, an imported one's document's. Errors: Python's KeyError for a saved one
    //   without.
    fn name(&self) -> PyResult<Val> {
        if self.kind == SAVED {
            let name = val::get(&self.rec, "name");
            return name.cloned().ok_or_else(|| PyKeyError::new_err("name"));
        }
        let name = word(self.doc("name"))?;
        let has = !name.is_empty();
        Ok(Val::Str(if has { name } else { "A workflow".into() }))
    }

    // Returns: Whether the person's saved agent ``agent`` does a step of it.
    fn uses(&self, agent: &Text) -> PyResult<bool> {
        let steps = val::get(&self.rec, "steps").filter(|_| self.kind == SAVED);
        uses(val::get(&self.rec, "workflow"), steps, agent)
    }

    // Returns: It as harness/record/saved_workflows.py every() gives it.
    fn python<'py>(&self, py: Python<'py>, names: &mut Names<'py>) -> PyResult<Bound<'py, PyDict>> {
        let mut all = |of: &Val| names.python(py, of);
        if self.kind == SAVED {
            let out = PyDict::new(py);
            for (k, v) in self.rec.iter() {
                out.set_item(k, all(v)?)?;
            }
            out.set_item("kind", SAVED)?;
            out.set_item("used", self.used)?;
            return Ok(out);
        }
        let none = || PyList::empty(py);
        Ok(dict!(py, {
            "id" => self.id()?,
            "name" => self.name()?,
            "description" => word(self.doc("description"))?,
            "workflow" => all(val::get(&self.rec, "workflow").unwrap_or(&Val::None))?,
            "steps" => none(),
            "shape" => "own",
            "inputs" => listed(val::get(&self.rec, "inputs"))?,
            "checks" => none(),
            "delivers" => none(),
            "source" => dict!(py, {"from" => "import"}),
            "used" => self.used,
            "used_in" => listed(val::get(&self.rec, "used_in"))?,
            "kind" => IMPORTED,
        }))
    }
}

impl Store {
    // Returns: Every saved workflow record, newest first; a file that cannot be read is left out.
    fn listing(&self, py: Python<'_>) -> PyResult<Vec<Arc<Dict>>> {
        let mut out = Vec::new();
        for rec in all_of(py, &self.0, &["ws-"], &self.3)? {
            if kind_of(word(val::get(&rec, "id"))?.as_ref()) == Some(SAVED) {
                out.push(rec);
            }
        }
        by_time(&mut out, "saved_at", true);
        Ok(out)
    }

    // Returns: Every imported workflow record, oldest first; a file that cannot be read is left out.
    fn imported(&self, py: Python<'_>) -> PyResult<Vec<Arc<Dict>>> {
        let mut out = all_of(py, &self.1, &["wi-"], &self.3)?;
        by_time(&mut out, "imported_at", false);
        Ok(out)
    }

    // Returns: Every workflow the Workflows tab lists: the saved ones newest first, then the imported ones oldest first.
    fn every(&self, py: Python<'_>) -> PyResult<Vec<Row>> {
        let saved = self.listing(py)?.into_iter().map(|r| Row::new(r, SAVED));
        let imported = self.imported(py)?.into_iter();
        let imported = imported.map(|r| Row::new(r, IMPORTED));
        saved.chain(imported).collect()
    }

    // Returns: Trash's items, newest first; a file that cannot be read is left out.
    fn trashed(&self, py: Python<'_>) -> PyResult<Vec<Dict>> {
        let mut out = Vec::new();
        for rec in all_of(py, &self.2, &["ws-", "wi-"], &self.3)? {
            if kind_of(word(val::get(&rec, "id"))?.as_ref()).is_some() {
                out.push(rec);
            }
        }
        by_time(&mut out, "trashed_at", true);
        out.iter().map(|rec| item(rec)).collect()
    }
}

// Returns: ``len(value or [])``. Errors: Python's TypeError for what has no length.
fn count(value: Option<&Val>) -> PyResult<usize> {
    Ok(match value {
        Some(Val::Dict(d)) => d.len(),
        Some(Val::Str(s)) => chars::len(s.as_ref()),
        other => each_of(other)?.len(),
    })
}

// Returns: ``list(value or [])``. Errors: Python's TypeError for what cannot be gone over.
fn listed(value: Option<&Val>) -> PyResult<Vec<Val>> {
    Ok(match value {
        Some(Val::Dict(d)) => d.keys().cloned().map(Val::Str).collect(),
        Some(Val::Str(s)) => {
            let s = s.as_ref();
            let one = |(at, _)| Val::str(chars::cut(&s[at..], 1));
            chars::each(s).map(one).collect()
        }
        other => each_of(other)?.to_vec(),
    })
}

// Returns: Record ``rec``'s name: a saved workflow's own, an imported one's document's.
fn name_of(rec: &Dict) -> PyResult<Text> {
    let own = val::get(rec, "name").filter(|v| v.truthy());
    let its = || val::get(rec, "workflow").and_then(|w| w.get("name"));
    match own.or_else(its).filter(|v| v.truthy()) {
        Some(name) => line(Some(name)),
        None => Ok("A workflow".into()),
    }
}

// Returns: Trash's item for deleted record ``rec``.
fn item(rec: &Dict) -> PyResult<Dict> {
    let id = word(val::get(rec, "id"))?;
    let kind = match kind_of(id.as_ref()) {
        Some(SAVED) => SAVED,
        _ => IMPORTED,
    };
    let at = val::get(rec, "trashed_at").cloned().unwrap_or_default();
    Ok(Dict::from_iter([
        ("id".into(), Val::Str(id)),
        ("kind".into(), Val::str(kind)),
        ("name".into(), Val::Str(name_of(rec)?)),
        ("trashed_at".into(), at),
    ]))
}

// Returns: Which of ``all`` has the id ``key``, else the first whose name it is (case and spacing ignored); each has the id
//   and the name that ``id`` and ``name`` say.
fn found<T>(
    all: &[T],
    key: &Val,
    id: impl Fn(&T) -> PyResult<Text>,
    name: impl Fn(&T) -> PyResult<Val>,
) -> PyResult<Option<usize>> {
    let key = word(Some(key))?.trimmed();
    for (at, one) in all.iter().enumerate() {
        if id(one)? == key {
            return Ok(Some(at));
        }
    }
    let want = folded(Some(&Val::Str(key)))?;
    for (at, one) in all.iter().enumerate() {
        if folded(Some(&name(one)?))? == want {
            return Ok(Some(at));
        }
    }
    Ok(None)
}

// Returns: Whether the person's saved agent ``agent`` does a step of ``workflow``, or of a plan's ``steps``: one of the
//   steps names it (or as the second agent that tries it), or an agent node of the workflow does.
fn uses(workflow: Option<&Val>, steps: Option<&Val>, agent: &Text) -> PyResult<bool> {
    if agent.is_empty() {
        return Ok(false);
    }
    let is_it = |of: &Val| {
        let id = of.get("saved_agent").and_then(|a| a.get("id"));
        id.and_then(Val::text) == Some(agent.as_ref())
    };
    let nodes = match workflow {
        Some(w) if w.truthy() => val::get(val::held(w)?, "nodes"),
        _ => None,
    };
    let nodes = each_of(nodes)?;
    let steps = each_of(steps)?;
    let second = |of: &Val| of.get("race").is_some_and(is_it);
    let is_agent = |n: &Val| n.get("type").is_some_and(|t| t.is("agent"));
    Ok(steps.iter().any(|s| is_it(s) || second(s))
        || nodes.iter().any(|n| second(n) || is_agent(n) && is_it(n)))
}

// Returns: Workflow ``doc`` without RUN_ONLY's fields, and what was left out in words.
fn stripped(mut doc: Dict) -> PyResult<(Dict, Vec<Text>)> {
    let mut said = Vec::new();
    let nodes = match val::get(&doc, "nodes") {
        Some(nodes) => listed(Some(nodes))?,
        None => Vec::new(),
    };
    let is_kept = |k: &Text, _: &mut Val| !RUN_ONLY.iter().any(|(name, _)| k.is(name));
    let mut out = Vec::with_capacity(nodes.len());
    for mut node in nodes {
        if let Val::Dict(n) = &mut node {
            let called = ["label", "id"].map(|k| val::get(n, k));
            let called = called[0].filter(|v| v.truthy()).or(called[1]);
            let called = called.map_or(Ok("None".into()), text_of)?;
            let mut say = |start: &str, gone: Vec<&str>, between: &str| {
                if !gone.is_empty() {
                    let gone = gone.join(between);
                    said.push(crate::py::joined(&[&called, &": ", &start, &gone]));
                }
            };
            let is_set = |v: &Val| match v {
                Val::None => false,
                Val::Str(s) => !s.is_empty(),
                Val::List(l) => !l.is_empty(),
                _ => true,
            };
            let gone = RUN_ONLY
                .iter()
                .filter(|(k, _)| val::get(n, k).is_some_and(is_set));
            say("", gone.map(|(_, what)| *what).collect(), ", ");
            // (The step stays one two agents try; the second one's model is picked when it runs.)
            if let Some(Val::Dict(race)) = val::get_mut(n, "race") {
                let its = ["model", "machine"].into_iter();
                let its = its.filter(|k| val::get(race, k).is_some_and(Val::truthy));
                say("its second agent's ", its.collect(), " and ");
                race.retain(is_kept);
            }
            n.retain(is_kept);
        }
        out.push(node);
    }
    doc.insert("nodes".into(), Val::List(out));
    Ok((doc, said))
}

// Returns: The input ``one``, the ``k``th, checked, or what is wrong with it.
fn input(k: usize, one: &Val, seen: &mut HashSet<Vec<u8>>) -> PyResult<Result<Val, Text>> {
    let Val::Dict(one) = one else {
        return Ok(Err(format!("input {k} is not an object").into()));
    };
    let [name, hint, default] = ["name", "hint", "default"].map(|key| line(val::get(one, key)));
    let (name, hint, default) = (name?, hint?, default?);
    let len = |text: &Text| chars::len(text.as_ref());
    if name.is_empty() || len(&name) > INPUT_NAME_MAX {
        let why = format!("input {k} needs a name of 1 to {INPUT_NAME_MAX} characters");
        return Ok(Err(why.into()));
    }
    let folded = chars::lowered(name.as_ref());
    if seen.contains(&folded) {
        let quoted = Python::attach(|py| -> PyResult<String> {
            crate::py::str_of(name.into_pyobject(py)?.repr()?.as_any())
        })?;
        return Ok(Err(format!("input {k}: {quoted} is named twice").into()));
    }
    for (text, what, most) in [
        (&hint, "hint", HINT_MAX),
        (&default, "default", DEFAULT_MAX),
    ] {
        if len(text) > most {
            let name: &[u8] = name.as_ref();
            let start = format!("input {k} (");
            let end = format!("): the {what} is at most {most} characters");
            return Ok(Err(crate::py::joined(&[&start, &name, &end])));
        }
    }
    seen.insert(folded);
    Ok(Ok(Val::Dict(Dict::from_iter([
        ("name".into(), Val::Str(name)),
        ("hint".into(), Val::Str(hint)),
        ("default".into(), Val::Str(default)),
    ]))))
}

#[pymodule(name = "saved_workflows")]
pub mod part {
    use super::*;

    #[pymodule_init]
    fn init(m: &Bound<'_, PyModule>) -> PyResult<()> {
        let (name_min, name_max) = NAME.into_inner();
        for (name, most) in [
            ("NAME_MIN", name_min),
            ("NAME_MAX", name_max),
            ("DESCRIPTION_MAX", DESCRIPTION_MAX),
            ("MAX_INPUTS", MAX_INPUTS),
            ("INPUT_NAME_MAX", INPUT_NAME_MAX),
            ("HINT_MAX", HINT_MAX),
            ("DEFAULT_MAX", DEFAULT_MAX),
            ("MAX_LINES", MAX_LINES),
            ("LINE_MAX", LINE_MAX),
        ] {
            m.add(name, most)?;
        }
        m.add(
            "RUN_ONLY",
            Dict::from_iter(RUN_ONLY.map(|(k, what)| (k.into(), Val::str(what)))),
        )
    }

    // Returns: Whether ``raw`` is nothing: None or "".
    fn is_nothing(raw: &Val) -> bool {
        matches!(raw, Val::None) || raw.is("")
    }

    #[pyfunction]
    fn strip_run_only(doc: Val) -> PyResult<(Val, Vec<Text>)> {
        let (doc, said) = stripped(val::held(&doc)?.clone())?;
        Ok((Val::Dict(doc), said))
    }

    // Returns: ``v`` as one line of text (whitespace runs made one space).
    #[pyfunction(name = "line")]
    fn one_line(v: Val) -> PyResult<Text> {
        line(Some(&v))
    }

    #[pyfunction]
    fn check_inputs(raw: Val) -> PyResult<(Vec<Val>, Vec<Text>)> {
        if is_nothing(&raw) {
            return Ok(Default::default());
        }
        let Val::List(raw) = raw else {
            let why = "inputs is a list of {name, hint, default}";
            return Ok((Vec::new(), vec![why.into()]));
        };
        let (mut out, mut problems) = (Vec::new(), Vec::new());
        let mut seen = HashSet::new();
        for (k, one) in raw.iter().enumerate() {
            match input(k + 1, one, &mut seen)? {
                Ok(one) => out.push(one),
                Err(why) => problems.push(why),
            }
        }
        if out.len() > MAX_INPUTS {
            problems.push(format!("a workflow asks for at most {MAX_INPUTS} inputs").into());
        }
        Ok((out, problems))
    }

    #[pyfunction]
    fn check_meta(name: Val, description: Val) -> PyResult<Vec<String>> {
        // Returns: How many characters ``of`` has as one line; None for one of more lines.
        let len = |of: &Val| -> PyResult<Option<usize>> {
            let text = word(Some(of))?;
            let is_one = !chars::has(chars::strip(text.as_ref()), "\n");
            Ok(is_one.then(|| chars::len(text.squeezed().as_ref())))
        };
        let mut problems = Vec::new();
        if !len(&name)?.is_some_and(|n| NAME.contains(&n)) {
            let (least, most) = NAME.into_inner();
            problems.push(format!(
                "the name is one line of {least} to {most} characters"
            ));
        }
        if !len(&description)?.is_some_and(|n| n <= DESCRIPTION_MAX) {
            let why =
                format!("the description is one line of at most {DESCRIPTION_MAX} characters");
            problems.push(why);
        }
        Ok(problems)
    }

    #[pyfunction]
    fn check_lines(raw: Val, what: &str) -> PyResult<(Vec<Text>, Vec<String>)> {
        if is_nothing(&raw) {
            return Ok(Default::default());
        }
        let Some(raw) = raw
            .list()
            .filter(|all| all.iter().all(|x| x.text().is_some()))
        else {
            return Ok((
                Vec::new(),
                vec![format!("{what} is a list of short sentences")],
            ));
        };
        let mut out = Vec::new();
        for one in raw {
            out.push(line(Some(one))?);
        }
        out.retain(|x| !x.is_empty());
        if out.len() > MAX_LINES || out.iter().any(|x| chars::len(x.as_ref()) > LINE_MAX) {
            let why = format!("{what}: at most {MAX_LINES} lines of at most {LINE_MAX} characters");
            return Ok((Vec::new(), vec![why]));
        }
        Ok((out, Vec::new()))
    }

    #[pyfunction]
    fn fit_lines(lines: Val) -> PyResult<Vec<Text>> {
        let mut out = Vec::new();
        for one in listed(Some(&lines))? {
            let mut one = text_of(&one)?.squeezed();
            if one.is_empty() {
                continue;
            }
            if chars::len(one.as_ref()) > LINE_MAX {
                let cut = chars::cut(one.as_ref(), LINE_MAX - 1);
                let cut = &cut[..cut.iter().rposition(|b| *b == b' ').unwrap_or(cut.len())];
                one = Text::part(chars::rstrip(cut, chars::one_of(" ,;:")));
                one.push("…");
            }
            out.push(one);
            if out.len() == MAX_LINES {
                break;
            }
        }
        Ok(out)
    }

    // Returns: "saved" or "imported" for the id of a workflow, None for what is none.
    #[pyfunction]
    fn kind(wid: Text) -> Option<&'static str> {
        kind_of(wid.as_ref())
    }

    // Returns: The workflow record in file ``path``, None where it cannot be read, with the entries that were replaced
    //   (``old``: each old id's new one) by what replaced them.
    #[pyfunction]
    fn record<'py>(
        py: Python<'py>,
        path: PathBuf,
        old: HashMap<Text, Text>,
    ) -> PyResult<Option<Bound<'py, PyDict>>> {
        let read = read(py, &path, &old)?;
        read.map(|rec| val::as_dict(py, &rec)).transpose()
    }

    // Returns: The workflow record in file ``path`` just as the file holds it, also what is damaged in it or of a newer
    //   Haskap; None where it cannot be read.
    #[pyfunction]
    fn as_kept(py: Python<'_>, path: PathBuf) -> PyResult<Option<Bound<'_, PyDict>>> {
        let data = match files::whole(py, &path) {
            Err(e) if e.is_instance_of::<PyOSError>(py) => return Ok(None),
            data => data?,
        };
        let rec = held_in(&data)?;
        rec.map(|rec| val::as_dict(py, &rec)).transpose()
    }

    #[pyfunction]
    fn listing(py: Python<'_>, store: Store) -> PyResult<Vec<Bound<'_, PyDict>>> {
        let all = store.listing(py)?;
        all.iter().map(|rec| val::as_dict(py, rec)).collect()
    }

    #[pyfunction]
    fn imported(py: Python<'_>, store: Store) -> PyResult<Vec<Bound<'_, PyDict>>> {
        let all = store.imported(py)?;
        all.iter().map(|rec| val::as_dict(py, rec)).collect()
    }

    #[pyfunction]
    fn every(py: Python<'_>, store: Store) -> PyResult<Vec<Bound<'_, PyDict>>> {
        let (all, mut names) = (store.every(py)?, Names::default());
        all.iter().map(|row| row.python(py, &mut names)).collect()
    }

    #[pyfunction]
    fn trashed(py: Python<'_>, store: Store) -> PyResult<Vec<Val>> {
        Ok(store.trashed(py)?.into_iter().map(Val::Dict).collect())
    }

    #[pyfunction]
    fn find<'py>(py: Python<'py>, store: Store, key: Val) -> PyResult<Option<Bound<'py, PyDict>>> {
        let all = store.every(py)?;
        let at = found(&all, &key, Row::id, Row::name)?;
        at.map(|at| all[at].python(py, &mut Names::default()))
            .transpose()
    }

    #[pyfunction]
    fn in_trash(py: Python<'_>, store: Store, key: Val) -> PyResult<Option<Val>> {
        let mut all = store.trashed(py)?;
        let id = |r: &Dict| word(val::get(r, "id"));
        let name = |r: &Dict| Ok(val::get(r, "name").cloned().unwrap_or_default());
        let at = found(&all, &key, id, name)?;
        Ok(at.map(|at| Val::Dict(all.swap_remove(at))))
    }

    #[pyfunction]
    fn uses_agent(r: Val, aid: Val) -> PyResult<bool> {
        let r = val::held(&r)?;
        let aid = word(Some(&aid))?;
        uses(val::get(r, "workflow"), val::get(r, "steps"), &aid)
    }

    #[pyfunction]
    fn users_of(py: Python<'_>, store: Store, aid: Val) -> PyResult<Vec<Val>> {
        let aid = word(Some(&aid))?;
        let mut out = Vec::new();
        for row in store.every(py)? {
            if row.uses(&aid)? {
                out.push(row.name()?);
            }
        }
        Ok(out)
    }

    // Returns: The id of the workflow listed whose name is ``name`` (case and spacing ignored), other than ``wid``; ""
    //   when none is.
    #[pyfunction]
    fn named(py: Python<'_>, store: Store, name: Text, wid: Text) -> PyResult<Text> {
        let want = folded(Some(&Val::Str(name)))?;
        for row in store.every(py)? {
            let id = row.id()?;
            if id != wid && folded(Some(&row.name()?))? == want {
                return Ok(id);
            }
        }
        Ok(Text::default())
    }

    #[pyfunction(name = "name_of")]
    fn its_name(rec: Val) -> PyResult<Text> {
        name_of(val::held(&rec)?)
    }

    #[pyfunction(name = "item")]
    fn trash_item(rec: Val) -> PyResult<Val> {
        Ok(Val::Dict(item(val::held(&rec)?)?))
    }
}
