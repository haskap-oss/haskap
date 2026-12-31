// harness/platform/shared/native/src/record/library.rs
// Purpose: The Library's files: what each host run's steps left in its folder and what was uploaded, one row a
//   file (its sha256) with every use of it. A run's record is read a line at a time, and only what
//   says how its steps ended is kept of it; what was read is held for the next listing (Held), which
//   reads again only the files that are others since.
// Used by: lib.rs (harness/record/library.py, whose header says which files are the Library's).

use std::collections::{HashMap, HashSet};
use std::fs::File;
use std::io::{BufRead, BufReader, Read};
use std::path::{Path, PathBuf};
use std::sync::{Arc, LazyLock, Mutex};

use aho_corasick::AhoCorasick;
use indexmap::IndexMap;
use pyo3::exceptions::{PyAttributeError, PyOSError, PyValueError};
use pyo3::prelude::*;
use pyo3::sync::MutexExt;
use pyo3::types::{PyBytes, PyDict, PyList};

use crate::py::{Moment, Text};
use crate::val::{self, Dict, Val, each_of, same, text_of, word};
use crate::{chars, files};

use super::inputs::What;
use super::kept::Look;

// How much of a file says what it is.
const HEAD: u64 = 65536;

// What was read of the files at the last listing: of a run's record how its steps ended, of an item's file what it is.
//   Only what that listing used is held, so it is never more than the Library has.
#[derive(Default)]
struct Held {
    records: HashMap<PathBuf, (Look, Arc<Left>)>,
    items: HashMap<PathBuf, (Look, Arc<Known>)>,
}

static HELD: Mutex<Option<Held>> = Mutex::new(None);

// The most files whose reading is held.
const MOST_HELD: usize = 50_000;

// Returns: What is held in ``from`` for file ``path`` as it is now (``look``), or what ``make`` reads, held in ``to``.
fn once<T>(
    from: &mut HashMap<PathBuf, (Look, Arc<T>)>,
    to: &mut HashMap<PathBuf, (Look, Arc<T>)>,
    path: &Path,
    good: impl Fn(&T) -> bool,
    make: impl FnOnce() -> PyResult<Option<T>>,
) -> PyResult<Option<Arc<T>>> {
    let look = Look::at(path);
    let had = to.get(path).or_else(|| from.get(path));
    let had = had.filter(|(was, had)| Some(was) == look.as_ref() && good(had));
    let had = had.map(|(_, had)| had.clone());
    let got = match had {
        Some(had) => had,
        None => match make()? {
            Some(made) => Arc::new(made),
            None => return Ok(None),
        },
    };
    // (Held only where the file is still what it was before it was read.)
    if let Some(look) = look
        && to.len() < MOST_HELD
        && Some(&look) == Look::at(path).as_ref()
    {
        to.insert(path.into(), (look, got.clone()));
    }
    Ok(Some(got))
}

// What an item's file is, by its name and first bytes (harness.documents.attachments.file_type), and its sha256 where
//   no record gave it.
struct Known {
    name: Text,
    sha: Option<Text>,
    looks: Py<PyDict>,
}

struct Row {
    id: Text,
    name: Text,
    kind: Text,
    size: u64,
    date: Text,
    path: PathBuf,
    uses: Vec<Dict>,
    known: Arc<Known>,
}

// Returns: Whether ``path`` itself is a regular file.
fn regular(path: &Path) -> bool {
    path.symlink_metadata().is_ok_and(|m| m.is_file())
}

// Returns: When file ``path`` last changed, as a time to the second.
fn changed(py: Python<'_>, path: &Path) -> PyResult<Text> {
    let about = path.metadata().map_err(|e| files::raised(py, &e, path))?;
    let when = about.modified().map_err(|e| files::raised(py, &e, path))?;
    let seconds = match when.duration_since(std::time::UNIX_EPOCH) {
        Ok(d) => d.as_secs() as f64 + 1e-9 * f64::from(d.subsec_nanos()),
        Err(e) => {
            // (Before 1970 the whole seconds go down, and the rest is added.)
            let d = e.duration();
            let nanos = (1_000_000_000 - d.subsec_nanos()) % 1_000_000_000;
            let whole = d.as_secs() as f64 + f64::from(u8::from(nanos > 0));
            -whole + 1e-9 * f64::from(nanos)
        }
    };
    let iso = Moment::seconds(seconds)?.iso();
    Ok(format!("{}+00:00", iso.get(..19).unwrap_or(&iso)).into())
}

struct Given {
    name: Text,
    kind: Text,
    sha: Text,
    date: Text,
    used: Dict,
}

// Returns: What file ``path``, called ``name``, is. Errors: The file's.
fn known(py: Python<'_>, path: &Path, name: &Text, sha: bool) -> PyResult<Known> {
    let mut head = Vec::new();
    File::open(path)
        .and_then(|f| f.take(HEAD).read_to_end(&mut head))
        .map_err(|e| files::raised(py, &e, path))?;
    let sha = if sha {
        Some(files::sha(py, path)?)
    } else {
        None
    };
    let looks = py
        .import("harness.documents.attachments")?
        .call_method1("file_type", (name, PyBytes::new(py, &head)))?
        .cast_into::<PyDict>()?
        .unbind();
    Ok(Known {
        name: name.clone(),
        sha,
        looks,
    })
}

// Returns: The row of file ``path``, None where it is no regular file. Errors: The file's.
fn item(
    py: Python<'_>,
    (was, now): (&mut Held, &mut Held),
    path: &Path,
    given: Given,
) -> PyResult<Option<Row>> {
    if !regular(path) {
        return Ok(None);
    }
    let bare = given.sha.is("");
    let good = |had: &Known| had.name == given.name && (had.sha.is_some() || !bare);
    let make = || known(py, path, &given.name, bare).map(Some);
    let Some(known) = once(&mut was.items, &mut now.items, path, good, make)? else {
        return Ok(None);
    };
    let id = match &known.sha {
        Some(sha) if bare => sha.clone(),
        _ => given.sha,
    };
    let about = path.metadata().map_err(|e| files::raised(py, &e, path))?;
    let date = if given.date.is("") {
        changed(py, path)?
    } else {
        given.date
    };
    Ok(Some(Row {
        id,
        name: given.name,
        kind: given.kind,
        size: about.len(),
        date,
        path: path.into(),
        uses: vec![given.used],
        known,
    }))
}

impl Row {
    // Returns: It as the page has it.
    fn python<'py>(&self, py: Python<'py>) -> PyResult<Bound<'py, PyDict>> {
        let out = PyDict::new(py);
        out.set_item("id", &self.id)?;
        out.set_item("sha256", &self.id)?;
        out.set_item("name", &self.name)?;
        out.set_item("kind", &self.kind)?;
        out.set_item("size", self.size)?;
        out.set_item("date", &self.date)?;
        out.set_item("path", files::shown(py, &self.path)?)?;
        let uses = PyList::empty(py);
        for used in &self.uses {
            uses.append(val::as_dict(py, used)?)?;
        }
        out.set_item("uses", uses)?;
        out.update(self.known.looks.bind(py).as_mapping())?;
        Ok(out)
    }
}

fn dict(all: Vec<(&str, Text)>) -> Dict {
    all.into_iter()
        .map(|(k, v)| (k.into(), Val::Str(v)))
        .collect()
}

fn joined(parts: &[&[u8]]) -> Text {
    Text::part(&parts.concat())
}

// An output a step ended with: which record named it last, and what is said of it.
struct Output {
    record: usize,
    ts: Text,
    kind: Text,
    sha: Text,
}

// A step, its output's name, and the output's file.
type Which = (Text, Text, Text);

// What a run's record says of its outputs: the files of each step, the last record of each (step, name), and
// how the run ended ("" while it has not, or it went on after).
#[derive(Default)]
struct Left {
    latest: IndexMap<Which, Output>,
    newest: HashMap<(Text, Text), usize>,
    ended: Text,
}

impl Left {
    // Takes note of record ``e``, the ``n``th. Errors: Python's own, for one of an odd shape.
    fn take(&mut self, e: &Val, n: usize) -> PyResult<()> {
        let event = e.get("event");
        let is = |name: &str| event.is_some_and(|v| v.is(name));
        if is("host_ended") {
            self.ended = match word(e.get("kind"))? {
                t if t.is("") => "ended".into(),
                t => t,
            };
        } else if is("host_race") {
            // (Two agents tried this step: what the one whose work did not go on made is the run's.)
            let won = e.get("winner").unwrap_or(&Val::None);
            let mut lost = HashSet::new();
            for a in each_of(e.get("attempts"))? {
                if a.dict().is_some() && !same(a.get("id").unwrap_or(&Val::None), won) {
                    lost.insert(text_of(a.get("node").unwrap_or(&Val::None))?);
                }
            }
            self.latest.retain(|which, _| !lost.contains(&which.0));
        } else if is("adapter_finished") {
            self.ended = Text::default();
            for o in each_of(e.get("outputs"))? {
                let Some(path) = o.get("path").filter(|p| p.truthy()) else {
                    continue;
                };
                let (step, name) = (word(e.get("state"))?, word(o.get("name"))?);
                self.newest.insert((step.clone(), name.clone()), n);
                let which = (step, name, text_of(path)?);
                self.latest.shift_remove(&which);
                let output = Output {
                    record: n,
                    ts: word(e.get("ts"))?,
                    kind: word(o.get("kind"))?,
                    sha: word(o.get("sha256"))?,
                };
                self.latest.insert(which, output);
            }
        }
        Ok(())
    }

    // Reads record ``path``. Returns: None where it cannot be read.
    fn read(path: &Path) -> PyResult<Option<Self>> {
        static TELLING: LazyLock<Option<AhoCorasick>> = LazyLock::new(|| {
            AhoCorasick::new([r#""adapter_finished""#, r#""host_ended""#, r#""host_race""#]).ok()
        });
        let Ok(file) = File::open(path) else {
            return Ok(None);
        };
        let (mut left, mut line) = (Left::default(), Vec::new());
        let mut from = BufReader::with_capacity(1 << 16, file);
        for n in 0.. {
            line.clear();
            match from.read_until(b'\n', &mut line) {
                Ok(0) => break,
                Ok(_) => {}
                Err(_) => return Ok(None),
            }
            if TELLING.as_ref().is_some_and(|t| !t.is_match(&line)) {
                continue;
            }
            if let Some(e @ Val::Dict(_)) = val::loaded_bytes(&line)? {
                left.take(&e, n)?;
            }
        }
        Ok(Some(left))
    }
}

// Returns: The rows of host run ``run``'s outputs: the latest version of each output of each step (its last
//   adapter_finished naming it), each a regular file inside the run folder; none for a folder that is
//   not a host run, and none for a run that ended without its result.
fn run_outputs(
    py: Python<'_>,
    (was, now): (&mut Held, &mut Held),
    run: &Path,
) -> PyResult<Vec<Row>> {
    let host = run.join("host");
    if !(host.join("run.json").is_file() || host.join("workflow.json").is_file()) {
        return Ok(Vec::new());
    }
    let record = run.join("audit.jsonl");
    let read = || py.detach(|| Left::read(&record));
    let Some(left) = once(&mut was.records, &mut now.records, &record, |_| true, read)? else {
        return Ok(Vec::new());
    };
    if !(left.ended.is("") || left.ended.is("completed")) {
        // It ended without its result (its checks did not pass, it was rejected, a step failed): its page says
        // nothing was kept, so nothing of it is in the Library.
        return Ok(Vec::new());
    }
    let settings = files::json_dict(&host.join("run.json"))?;
    let rid = run.file_name().unwrap_or_default();
    let folder = run.parent().unwrap_or(Path::new("")).join(".ui").join(rid);
    let started = Val::Dict(files::json_dict(&folder.join("started.json"))?);
    let title = started.get("plan").and_then(|p| p.get("title"));
    let goal = match word(title)? {
        t if t.is("") => word(val::get(&settings, "goal"))?,
        t => t,
    };
    let goal = chars::flat(goal.as_ref());
    let rid = files::shown(py, Path::new(rid))?;
    let title = if goal.is_empty() {
        joined(&[b"Run ", rid.as_ref()])
    } else {
        Text::part(chars::cut(&goal, 120))
    };
    let root = files::resolve(py, run)?;
    let mut rows = Vec::new();
    for ((step, name, path), o) in &left.latest {
        if left.newest.get(&(step.clone(), name.clone())) != Some(&o.record) {
            continue;
        }
        let path: PathBuf = path.into_pyobject(py)?.extract()?;
        let file = files::resolve(py, &run.join(path))?;
        if !file.starts_with(&root) {
            continue;
        }
        let used = dict(vec![
            ("kind", "run".into()),
            ("run_id", rid.clone()),
            ("title", title.clone()),
            ("path", joined(&[b"#entryrun/", rid.as_ref()])),
            ("step", step.clone()),
            ("output", name.clone()),
        ]);
        let given = Given {
            name: files::shown(py, Path::new(file.file_name().unwrap_or_default()))?,
            kind: o.kind.clone(),
            sha: o.sha.clone(),
            date: o.ts.clone(),
            used,
        };
        rows.extend(item(py, (&mut *was, &mut *now), &file, given)?);
    }
    Ok(rows)
}

// Adds ``row`` to the rows so far: another use of a file that is there already.
fn merge(all: &mut IndexMap<Text, Row>, row: Row) {
    let Some(old) = all.get_mut(&row.id) else {
        all.insert(row.id.clone(), row);
        return;
    };
    for used in row.uses {
        if !old.uses.contains(&used) {
            old.uses.push(used);
        }
    }
    old.date = old.date.clone().max(row.date);
}

// Returns: The use of the upload whose record is ``record``.
fn uploaded(record: &Val) -> PyResult<Dict> {
    let session = word(record.get("session_id"))?;
    let has = !session.is("");
    let link = |to: &[u8]| {
        if has {
            joined(&[to, session.as_ref()])
        } else {
            Text::default()
        }
    };
    let origin = record.get("origin").filter(|o| o.dict().is_some());
    let mine = origin
        .and_then(|o| o.get("from"))
        .is_some_and(|f| f.is("workspace"));
    let mut used = dict(vec![
        ("kind", "conversation".into()),
        ("conversation_id", session.clone()),
    ]);
    if mine {
        // A file of Haskap's workspace handed to a run (attachments.index_file).
        let place = word(origin.and_then(|o| o.get("path")))?;
        let title = joined(&["From Haskap's workspace · ".as_bytes(), place.as_ref()]);
        let title = chars::rstrip(title.as_ref(), |c| c == 0x20 || c == 0xb7);
        used.insert("title".into(), Val::str(title));
        used.insert("path".into(), Val::Str(link(b"#planner/")));
        used.insert("origin".into(), Val::str("workspace"));
    } else {
        let title = match link(b"Uploaded to ") {
            t if t.is("") => "Uploaded".into(),
            t => t,
        };
        used.insert("title".into(), Val::Str(title));
        used.insert("path".into(), Val::Str(link(b"#conversation/")));
    }
    Ok(used)
}

// Returns: Every Library row: the outputs of the host runs under ``roots``, the uploads under ``tickets``, one
//   row per sha256 with every use, newest first; those in ``gone`` left out.
fn index(
    py: Python<'_>,
    roots: Vec<PathBuf>,
    tickets: &Path,
    gone: &HashSet<Text>,
) -> PyResult<Vec<Row>> {
    let hold = |held| {
        let mut all = HELD.lock_py_attached(py).unwrap_or_else(|e| e.into_inner());
        std::mem::replace(&mut *all, held)
    };
    // (Two listings at once: the second reads for itself.)
    let (mut was, mut now) = (hold(None).unwrap_or_default(), Held::default());
    let rows = listed(py, (&mut was, &mut now), roots, tickets, gone);
    hold(Some(if rows.is_ok() { now } else { was }));
    rows
}

fn listed(
    py: Python<'_>,
    (was, now): (&mut Held, &mut Held),
    roots: Vec<PathBuf>,
    tickets: &Path,
    gone: &HashSet<Text>,
) -> PyResult<Vec<Row>> {
    let mut all = IndexMap::new();
    let folders = |root: &Path, wanted: &(dyn Fn(&std::fs::DirEntry) -> bool + Sync)| {
        files::listed(root, wanted).map_err(|e| files::raised(py, &e, root))
    };
    for root in roots.iter().filter(|r| r.is_dir()) {
        let run = |e: &std::fs::DirEntry| {
            e.file_type().is_ok_and(|t| t.is_dir())
                && !e.file_name().as_encoded_bytes().starts_with(b".")
        };
        for run in folders(root, &run)? {
            match run_outputs(py, (&mut *was, &mut *now), &run) {
                Ok(rows) => rows.into_iter().for_each(|row| merge(&mut all, row)),
                Err(e)
                    if e.is_instance_of::<PyOSError>(py)
                        || e.is_instance_of::<PyValueError>(py) => {}
                Err(e) => return Err(e),
            }
        }
    }
    let uploads = tickets.join("attachments");
    if uploads.is_dir() {
        for folder in folders(&uploads, &|e| e.path().is_dir())? {
            let Some(record) = files::json(&folder.join("record.json"))? else {
                continue;
            };
            if record.dict().is_none() {
                let kind = record.into_pyobject(py)?.get_type().name()?.to_string();
                return Err(PyAttributeError::new_err(format!(
                    "'{kind}' object has no attribute 'get'"
                )));
            }
            let name = match word(record.get("name"))? {
                t if t.is("") => {
                    files::shown(py, Path::new(folder.file_name().unwrap_or_default()))?
                }
                t => t,
            };
            let given = Given {
                name,
                kind: "upload".into(),
                sha: word(record.get("sha256"))?,
                date: word(record.get("uploaded"))?,
                used: uploaded(&record)?,
            };
            let file = folder.join("original");
            if let Some(row) = item(py, (&mut *was, &mut *now), &file, given)? {
                merge(&mut all, row);
            }
        }
    }
    let mut rows: Vec<Row> = all
        .into_values()
        .filter(|row| !gone.contains(&row.id))
        .collect();
    for row in &mut rows {
        let by = |used: &Dict| {
            ["kind", "run_id", "conversation_id"].map(|k| {
                val::get(used, k)
                    .and_then(Val::text)
                    .unwrap_or_default()
                    .to_vec()
            })
        };
        row.uses.sort_by_cached_key(by);
    }
    rows.sort_by(|a, b| (&b.date, &b.id).cmp(&(&a.date, &a.id)));
    Ok(rows)
}

// Returns: Whether ``row`` has the words ``needle`` (small letters, one space between two) in its name, its kind or what
//   uses it.
fn has(row: &Row, needle: &Text) -> bool {
    let mut all = Text::default();
    all.push(&row.name);
    all.push(" ");
    all.push(&row.kind);
    // (The project was a word of a use once, and is none any more.)
    for key in ["title", "run_id", "conversation_id", "project"] {
        for used in &row.uses {
            all.push(" ");
            all.push(val::get(used, key).and_then(Val::text).unwrap_or_default());
        }
    }
    chars::has(&chars::lowered(all.as_ref()), needle)
}

// Returns: The rows ``rows`` as the Library's page shows them: those that have the words ``search``, sorted by ``sort``,
//   each with its runs that go on (``going`` says it of a run's id; each run is asked for once), whether it was deleted
//   (``deleted`` gives the sha256 of all that were), and what its file is for a run (the picker's kind filter, and the
//   matching of a plan's steps): its kind id ("" for none) and its short name.
// Errors: ValueError for another order; those of ``going`` and ``deleted``.
fn page<'py>(
    py: Python<'py>,
    mut rows: Vec<Row>,
    search: &Text,
    sort: &str,
    going: &Bound<'py, PyAny>,
    deleted: &Bound<'py, PyAny>,
) -> PyResult<Vec<Bound<'py, PyDict>>> {
    let needle = Text::part(&chars::flat(&chars::lowered(search.as_ref())));
    if !needle.is_empty() {
        rows.retain(|row| has(row, &needle));
    }
    if sort == "biggest" {
        rows.sort_by(|a, b| (b.size, &b.date, &b.id).cmp(&(a.size, &a.date, &a.id)));
    } else if sort != "recent" {
        return Err(PyValueError::new_err("Sort must be Recent or Biggest"));
    }
    let deleted: HashSet<Text> = if rows.is_empty() {
        HashSet::new()
    } else {
        deleted.call0()?.extract()?
    };
    let mut asked: HashMap<Text, bool> = HashMap::new();
    let shown = |row: &Row| {
        let mut active: Vec<Text> = Vec::new();
        for used in &row.uses {
            let run = word(val::get(used, "run_id"))?;
            if run.is_empty() || active.contains(&run) {
                continue;
            }
            let goes = match asked.get(&run) {
                Some(had) => *had,
                None => going.call1((&run,))?.is_truthy()?,
            };
            asked.insert(run.clone(), goes);
            if goes {
                active.push(run);
            }
        }
        active.sort();
        let out = row.python(py)?;
        out.set_item("active_run", active)?;
        out.set_item("deleted", deleted.contains(&row.id))?;
        let what = What::of(out.as_any())?;
        out.set_item("input_kind", what.id())?;
        out.set_item("input_kind_name", what.name(py)?)?;
        Ok(out)
    };
    rows.iter().map(shown).collect()
}

// Returns: How many bytes the plain files in folder ``top`` and below have, links not followed; a folder that cannot be
//   listed counts nothing.
// Errors: Which file could not be looked at, and why (a folder that can be listed and not entered).
fn bytes_below(top: &Path) -> Result<u64, (std::io::Error, PathBuf)> {
    use std::io::ErrorKind::{NotADirectory, NotFound};
    let (mut left, mut total) = (vec![top.to_path_buf()], 0);
    while let Some(folder) = left.pop() {
        let Ok(Ok(all)) = std::fs::read_dir(&folder).map(Iterator::collect::<Result<Vec<_>, _>>)
        else {
            continue;
        };
        let from = left.len();
        let mut refused: Option<(bool, std::io::Error, PathBuf)> = None;
        for entry in all {
            // (``metadata`` is the entry's own: of a link, the link's.)
            match entry.metadata() {
                Ok(about) if about.is_file() => total += about.len(),
                Ok(about) if about.is_dir() => left.push(entry.path()),
                Ok(_) => {}
                Err(e) if matches!(e.kind(), NotFound | NotADirectory) => {}
                Err(e) => {
                    // (Python looked at a folder's folders first.)
                    let folder = entry.file_type().is_ok_and(|t| t.is_dir());
                    let first = refused.as_ref().is_none_or(|(was, ..)| !was && folder);
                    if first {
                        refused = Some((folder, e, entry.path()));
                    }
                }
            }
        }
        if let Some((_, e, path)) = refused {
            return Err((e, path));
        }
        left[from..].reverse();
    }
    Ok(total)
}

#[pymodule(name = "library")]
pub mod part {
    use std::collections::HashSet;
    use std::path::PathBuf;

    use pyo3::prelude::*;
    use pyo3::types::PyDict;

    use crate::py::Text;

    #[pyfunction]
    fn run_outputs(py: Python<'_>, run_dir: PathBuf) -> PyResult<Vec<Bound<'_, PyDict>>> {
        let (mut was, mut now) = (super::Held::default(), super::Held::default());
        let rows = super::run_outputs(py, (&mut was, &mut now), &run_dir)?;
        rows.iter().map(|row| row.python(py)).collect()
    }

    #[pyfunction]
    fn index(
        py: Python<'_>,
        runs_roots: Vec<PathBuf>,
        tickets_root: PathBuf,
        gone: HashSet<Text>,
    ) -> PyResult<Vec<Bound<'_, PyDict>>> {
        let rows = super::index(py, runs_roots, &tickets_root, &gone)?;
        rows.iter().map(|row| row.python(py)).collect()
    }

    // Returns: The Library's page (super::page) and how many bytes all the Library's files have.
    #[pyfunction]
    #[expect(clippy::too_many_arguments, reason = "what the page asks for")]
    fn page<'py>(
        py: Python<'py>,
        runs_roots: Vec<PathBuf>,
        tickets_root: PathBuf,
        gone: HashSet<Text>,
        search: Text,
        sort: &str,
        going: &Bound<'py, PyAny>,
        deleted: &Bound<'py, PyAny>,
    ) -> PyResult<(Vec<Bound<'py, PyDict>>, u64)> {
        let rows = super::index(py, runs_roots, &tickets_root, &gone)?;
        let used = rows.iter().map(|row| row.size).sum();
        Ok((super::page(py, rows, &search, sort, going, deleted)?, used))
    }

    // Returns: How many bytes all the Library's files have.
    #[pyfunction]
    fn used(
        py: Python<'_>,
        runs_roots: Vec<PathBuf>,
        tickets_root: PathBuf,
        gone: HashSet<Text>,
    ) -> PyResult<u64> {
        let rows = super::index(py, runs_roots, &tickets_root, &gone)?;
        Ok(rows.iter().map(|row| row.size).sum())
    }

    #[pyfunction]
    fn bytes_below(py: Python<'_>, top: PathBuf) -> PyResult<u64> {
        py.detach(|| super::bytes_below(&top))
            .map_err(|(e, path)| crate::files::raised(py, &e, &path))
    }
}
