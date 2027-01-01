// harness/platform/shared/native/src/ui/conversation_list.rs
// Purpose: The sidebar's list of conversations and Projects: what each run's log says it is, the repository and folder
//   each run and conversation worked in, and the rows with their titles and relations, automatic grouping done first.
// Used by: lib.rs (harness/ui/conversation_list.py, whose header says what the list holds; harness/ui/run_naming.py).
//
// The list is made again after every turn, with a row for every conversation there is: a log is read on from where the
// last read ended, a headline again only once its file is another, and a folder is looked at once for all its rows.

use std::collections::HashMap;
use std::io::{Read, Seek, SeekFrom};
use std::path::{Path, PathBuf};
use std::sync::{Arc, Mutex, MutexGuard, PoisonError};

use indexmap::IndexMap;
use memchr::memmem;
use pyo3::exceptions::{PyException, PyOSError, PyOverflowError, PyTypeError, PyValueError};
use pyo3::intern;
use pyo3::prelude::*;
use pyo3::types::{PyDict, PyList};

use crate::data::{Any, Dict, call, dict, int, string, text_at};
use crate::haskap_agents::heads;
use crate::py::Text;
use crate::record::conversations::{self as store, request_title};
use crate::record::kept::Look;
use crate::record::{run_dirs, trash};
use crate::val::{Val, loaded, same, word};
use crate::{chars, files};

const STORE: &str = "harness.record.conversations";
// How many characters of a ticket its headline is looked for in.
const HEADLINE: usize = 400;
// The events of a run's log that say what the run is, as a line of it has them.
const WANTED: [&str; 6] = [
    "\"run_start\"",
    "\"working_copy\"",
    "\"revision_started\"",
    "\"control_reattached\"",
    "\"run_failed\"",
    "\"role_started\"",
];

// ------------------------------------------------------------------ what is kept

// What files were read as, by their path, with the bytes it takes: ``HELD`` of them at most. Where that is too little, any
// of them go and the others stay: the list goes over all of them each time, so those read longest ago are wanted as soon as
// the others.
struct Held<T> {
    files: HashMap<PathBuf, (T, usize)>,
    bytes: usize,
}

const HELD: usize = 16 << 20;

impl<T: Clone> Held<T> {
    fn of(all: &Mutex<Option<Self>>) -> MutexGuard<'_, Option<Self>> {
        all.lock().unwrap_or_else(PoisonError::into_inner)
    }

    fn get(all: &Mutex<Option<Self>>, path: &Path) -> Option<T> {
        let all = Self::of(all);
        all.as_ref()?.files.get(path).map(|(read, _)| read.clone())
    }

    // Keeps ``read``, which takes ``bytes``, of file ``path``.
    fn keep(all: &Mutex<Option<Self>>, path: PathBuf, read: T, bytes: usize) {
        let mut all = Self::of(all);
        let held = all.get_or_insert_with(|| Held {
            files: HashMap::new(),
            bytes: 0,
        });
        held.drop(&path);
        let bytes = bytes + path.as_os_str().len() + 200;
        if bytes > HELD {
            return;
        }
        while held.bytes + bytes > HELD
            && let Some(one) = held.files.keys().next().cloned()
        {
            held.drop(&one);
        }
        held.bytes += bytes;
        held.files.insert(path, (read, bytes));
    }

    fn drop(&mut self, path: &Path) {
        if let Some((_, bytes)) = self.files.remove(path) {
            self.bytes -= bytes;
        }
    }
}

// Returns: What was ``made`` of one record, None where it is damaged so that Python cannot use it: that never takes the list
//   of all away. Errors: What is no Exception (the program is to end).
fn sound<T>(py: Python<'_>, made: PyResult<T>) -> PyResult<Option<T>> {
    match made {
        Ok(made) => Ok(Some(made)),
        Err(e) if e.is_instance_of::<PyException>(py) => Ok(None),
        Err(e) => Err(e),
    }
}

// ------------------------------------------------------------------ what a run is

// What a run's log says it is (harness/ui/conversation_list.py, run_facts).
#[derive(Clone, Default)]
struct Facts {
    start: bool,
    // (Its request made concise: what names the run in every list. The request itself can be long, and is not kept.)
    title: Text,
    ticket: Text,
    resumed_from: Text,
    origin: Text,
    revision_of: Text,
    revision: Option<Val>,
    started: Text,
    copied: bool,
    reattached: bool,
    unsupported: bool,
    // (It refused to start: it failed so, and no role had started.)
    has_refused: bool,
    has_worked: bool,
}

// Where the folders are that the logs of one list name, as harness.runtime.own_data.followed says: it looks at every
// folder above one, and the runs of a project all name the same.
type Followed = HashMap<Vec<u8>, Text>;

impl Facts {
    // Takes in event ``e`` of the log. Errors: Python's own.
    fn take(
        &mut self,
        py: Python<'_>,
        e: &Val,
        schema: i64,
        followed: &mut Followed,
    ) -> PyResult<()> {
        let said = |key| word(e.get(key));
        let event = e.get("event").and_then(Val::text).unwrap_or(b"");
        match event {
            b"run_start" if !self.start => {
                self.start = true;
                self.title = request_title(said("objective")?.as_ref())?;
                let version = e.get("schema_version");
                self.unsupported = version.is_some_and(|v| !same(v, &Val::Int(schema)));
                self.ticket = said("ticket_path")?;
                self.resumed_from = said("resumed_from")?;
                self.started = said("ts")?;
            }
            b"working_copy" if !self.copied => {
                let given = e.get("origin").unwrap_or(&Val::None);
                self.origin = match given.text().and_then(|path| followed.get(path)) {
                    Some(now) => now.clone(),
                    None => {
                        let own = "harness.runtime.own_data";
                        let now: Text = call(py, own, "followed", (given,))?.extract()?;
                        if let Some(path) = given.text() {
                            followed.insert(path.to_vec(), now.clone());
                        }
                        now
                    }
                };
                self.copied = true;
            }
            b"revision_started" if self.revision_of.is("") => {
                self.revision_of = said("parent_run_id")?;
                let given = e.get("revision").unwrap_or(&Val::None);
                self.revision = match int(&given.into_pyobject(py)?, 0) {
                    Ok(n) => Some(n.extract()?),
                    Err(e)
                        if e.is_instance_of::<PyTypeError>(py)
                            || e.is_instance_of::<PyValueError>(py)
                            || e.is_instance_of::<PyOverflowError>(py) =>
                    {
                        None
                    }
                    Err(e) => return Err(e),
                };
            }
            b"control_reattached" => self.reattached = true,
            b"run_failed" => {
                self.has_refused = e.get("outcome").is_some_and(|o| o.is("refused"));
            }
            b"role_started" => self.has_worked = true,
            _ => (),
        }
        Ok(())
    }

    fn python<'py>(&self, py: Python<'py>) -> PyResult<Dict<'py>> {
        Ok(dict!(py, {
            "start" => self.start,
            "title" => &self.title,
            "ticket_path" => &self.ticket,
            "resumed_from" => &self.resumed_from,
            "origin" => &self.origin,
            "revision_of" => &self.revision_of,
            "revision" => self.revision.as_ref().unwrap_or(&Val::Int(0)),
            "started" => &self.started,
            "copied" => self.copied,
            "reattached" => self.reattached,
            "refused" => self.has_refused && !self.has_worked,
            "unsupported" => self.unsupported,
        }))
    }

    fn bytes(&self) -> usize {
        let texts = [
            &self.title,
            &self.ticket,
            &self.resumed_from,
            &self.origin,
            &self.revision_of,
            &self.started,
        ];
        texts.iter().map(|t| t.as_ref().len()).sum::<usize>() + size_of::<Self>()
    }

    // Returns: The run this one revises or goes on from, and which of the two it is.
    fn parent(&self) -> Option<(&Text, &'static str)> {
        if self.revision_of.is("") {
            Some((&self.resumed_from, "resumed")).filter(|(p, _)| !p.is(""))
        } else {
            Some((&self.revision_of, "revision"))
        }
    }
}

// How far a log was read, and what it said so far.
type Log = (u64, Arc<Facts>);
static LOGS: Mutex<Option<Held<Log>>> = Mutex::new(None);

// Returns: The bytes of file ``path`` from ``from`` to ``to``, or to its end. Errors: The file's.
fn piece(path: &Path, from: u64, to: u64) -> std::io::Result<Vec<u8>> {
    let mut file = files::regular(path)?;
    file.seek(SeekFrom::Start(from))?;
    let mut out = Vec::new();
    file.take(to - from).read_to_end(&mut out)?;
    Ok(out)
}

// Returns: The log of the run in folder ``run``, and how long it is, None where there is none.
fn log_of(run: &Path) -> (PathBuf, Option<u64>) {
    let log = run.join("audit.jsonl");
    let size = log.metadata().ok().map(|m| m.len());
    (log, size)
}

// What there is to read of a run's log.
enum New {
    // It was read, and is no longer since.
    Known(Arc<Facts>),
    // The lines of it that may say what the run is, how far it is read with them, and what is known without them (``anew``:
    // what was known is no longer so).
    Lines {
        log: PathBuf,
        lines: Vec<Vec<u8>>,
        at: u64,
        had: Arc<Facts>,
        anew: bool,
    },
}

// Returns: What is new in the log of the run in folder ``run``, None where there is no log: it is read once, then only as it
//   grows. (Without Python, so that a list reads all its logs while Python goes on once.)
fn new_of(run: &Path) -> Option<New> {
    let (log, size) = log_of(run);
    let size = size?;
    // (Another thread may have read on since ``size`` was taken: only a log that is shorter now was written anew.)
    let held = Held::get(&LOGS, &log);
    let size = match &held {
        Some((at, _)) if *at > size => log.metadata().ok()?.len(),
        _ => size,
    };
    let (from, had, anew) = match held {
        Some((at, had)) if at == size => return Some(New::Known(had)),
        Some((at, had)) if at < size => (at, had, false),
        held => (0, Arc::default(), held.is_some()),
    };
    let data = piece(&log, from, size).ok()?;
    // (Only whole lines: one still being written is read next time.)
    let end = memchr::memrchr(b'\n', &data).map_or(0, |i| i + 1);
    let wanted = |line: &&[u8]| {
        let says = |event: &&str| memmem::find(line, event.as_bytes()).is_some();
        WANTED.iter().any(says)
    };
    let lines = data[..end].split(|b| matches!(b, b'\n' | b'\r'));
    Some(New::Lines {
        lines: lines.filter(wanted).map(<[u8]>::to_vec).collect(),
        at: from + end as u64,
        log,
        had,
        anew,
    })
}

// Returns: What a run is by ``new``, what is new in its log. Errors: Python's own.
fn run_facts(
    py: Python<'_>,
    new: New,
    schema: i64,
    followed: &mut Followed,
) -> PyResult<Arc<Facts>> {
    let (log, lines, at, had, anew) = match new {
        New::Known(facts) => return Ok(facts),
        New::Lines {
            log,
            lines,
            at,
            had,
            anew,
        } => (log, lines, at, had, anew),
    };
    let mut facts = (*had).clone();
    for line in lines {
        let e = sound(py, loaded(String::from_utf8_lossy(&line).as_bytes()))?.flatten();
        if let Some(e) = e.filter(|e| e.dict().is_some()) {
            sound(py, facts.take(py, &e, schema, followed))?;
        }
    }
    let (facts, bytes) = (Arc::new(facts.clone()), facts.bytes());
    if anew || Held::get(&LOGS, &log).is_none_or(|(held, _)| held < at) {
        Held::keep(&LOGS, log, (at, facts.clone()), bytes);
    }
    Ok(facts)
}

static HEADLINES: Mutex<Option<Held<(Look, Text)>>> = Mutex::new(None);

// Returns: The title that the headline (the H1) of the ticket a record names at ``path`` gives a run, "" where it cannot be
//   read or has none, or no file can be called so.
fn headline(py: Python<'_>, path: &Text) -> PyResult<Text> {
    Ok(sound(py, headline_of(py, path))?.unwrap_or_default())
}

// Returns: headline's. Errors: harness.paths.recorded_file's.
fn headline_of(py: Python<'_>, path: &Text) -> PyResult<Text> {
    if path.is("") {
        return Ok(Text::default());
    }
    let now: PathBuf = call(py, "harness.paths", "recorded_file", (path,))?.extract()?;
    let look = py.detach(|| Look::at(&now));
    if let (Some(look), Some((was, had))) = (&look, Held::get(&HEADLINES, &now))
        && *look == was
    {
        return Ok(had);
    }
    let Ok(data) = py.detach(|| piece(&now, 0, 4 * HEADLINE as u64)) else {
        return Ok(Text::default());
    };
    let data = String::from_utf8_lossy(&data);
    let first = chars::cut(data.as_bytes(), HEADLINE);
    let first = first.split(|b| matches!(b, b'\n' | b'\r')).next();
    let head = match first.unwrap_or(b"") {
        line @ [b'#', ..] => Text::part(&chars::flat(chars::lstrip(line, chars::one_of("#")))),
        _ => Text::default(),
    };
    let head = request_title(head.as_ref())?;
    if let Some(look) = look
        && py.detach(|| Look::at(&now)).as_ref() == Some(&look)
    {
        let bytes = head.as_ref().len();
        Held::keep(&HEADLINES, now, (look, head.clone()), bytes);
    }
    Ok(head)
}

// ------------------------------------------------------------------ where each worked

// What a folder is on the disk: as it is opened, and with its links followed; None for one that is gone.
type There = Option<(PathBuf, std::io::Result<PathBuf>)>;

// The folders conversations and runs worked in, each looked at once: {folder: (its GitHub repository or "", the folder
// with its links followed, "" for one that is gone)}.
struct Places<'a, 'py> {
    // (harness.ui.server UIState._origins: {folder: {"repo", ...}}, what git said of each.)
    known: &'a Any<'py>,
    // (harness.ui.conversation_list.repo_of_path, for those not asked about yet and those that are gone.)
    ask: &'a Any<'py>,
    there: HashMap<Text, There>,
    seen: HashMap<Text, (Text, Text)>,
}

impl<'a, 'py> Places<'a, 'py> {
    fn new(known: &'a Any<'py>, ask: &'a Any<'py>) -> Self {
        let (there, seen) = Default::default();
        Places {
            known,
            ask,
            there,
            seen,
        }
    }

    // Looks at ``folders``, for ``of``. (One can be on a disk that does not answer: the rest of Haskap goes on meanwhile.)
    fn look(&mut self, folders: impl Iterator<Item = Text>) -> PyResult<()> {
        let py = self.ask.py();
        let mut new = Vec::new();
        for folder in folders {
            let is_known = self.seen.contains_key(&folder) || self.there.contains_key(&folder);
            if folder.is("") || is_known {
                continue;
            }
            let at = PathBuf::extract((&folder).into_pyobject(py)?.as_any().as_borrowed());
            self.there.insert(folder.clone(), None);
            new.extend(at.ok().map(|at| (folder, at)));
        }
        let look = |(folder, at): (Text, PathBuf)| {
            let real = at.is_dir().then(|| at.canonicalize());
            (folder, real.map(|real| (at, real)))
        };
        let found: Vec<(Text, There)> = py.detach(|| new.into_iter().map(look).collect());
        self.there.extend(found);
        Ok(())
    }

    // Returns: The repository and the folder of ``path``, which was looked at.
    fn of(&mut self, path: &Text) -> PyResult<(Text, Text)> {
        if let Some(seen) = self.seen.get(path) {
            return Ok(seen.clone());
        }
        let py = self.ask.py();
        let Some(there) = self.there.remove(path) else {
            return Ok(Default::default());
        };
        let known = match (&there, self.known.cast::<PyDict>()) {
            (Some(_), Ok(known)) => known.get_item(path)?,
            _ => None,
        };
        let repo = match known.as_ref().map(|k| k.cast::<PyDict>()) {
            Some(Ok(known)) => text_at(known, "repo")?,
            _ => {
                let asked = self.ask.call1((path,)).and_then(|repo| repo.extract());
                sound(py, asked)?.unwrap_or_default()
            }
        };
        let folder = match there {
            Some((_, Ok(real))) => files::shown(py, &real)?,
            Some((at, Err(_))) => {
                let real = files::resolve(py, &at).and_then(|real| files::shown(py, &real));
                sound(py, real)?.unwrap_or_default()
            }
            None => Text::default(),
        };
        let found = (repo, folder);
        self.seen.insert(path.clone(), found.clone());
        Ok(found)
    }
}

// Returns: Every conversation with Haskap in folder ``from`` as automatic grouping and the sidebar read them.
fn planners<'py>(
    py: Python<'py>,
    from: &Path,
    places: &mut Places<'_, 'py>,
) -> PyResult<Vec<(Text, Text, Text)>> {
    let mut all = Vec::new();
    for (file, head) in heads::of_kind(py, from, "planner")? {
        let path = heads::within(&head, "project", "path")?;
        let path = path.map_or_else(|| Ok(Text::default()), |p| string(&p))?;
        all.push((file, head, path));
    }
    places.look(all.iter().map(|(.., path)| path.clone()))?;
    let mut out = Vec::new();
    for (file, head, path) in all {
        let mut id = text_at(&head, "id")?;
        if id.is("") {
            id = files::named(file.file_stem().unwrap_or_default());
        }
        let (repo, folder) = places.of(&path)?;
        out.push((id, repo, folder));
    }
    Ok(out)
}

// ------------------------------------------------------------------ the list

// What the rows of the list are made with.
struct Rows<'py> {
    py: Python<'py>,
    titles: HashMap<Text, Text>,
    untitled: Text,
    store: Arc<store::Store>,
    // {a conversation: those that come from it}.
    incoming: HashMap<Text, Vec<Dict<'py>>>,
    // (Each with its id.)
    rows: Vec<(Text, Dict<'py>)>,
    members: HashMap<Text, usize>,
}

impl<'py> Rows<'py> {
    // Returns: The title shown for ``id``: the one its person gave or one that was stored, else its automatic one.
    fn title(&self, id: &Text) -> &Text {
        let stored = self.store.conversations.get(id).map(|c| &c.title);
        stored
            .filter(|t| !t.is(""))
            .or_else(|| self.titles.get(id).filter(|t| !t.is("")))
            .unwrap_or(&self.untitled)
    }

    // Adds the row of ``id``, a run that ``started`` then or a conversation with Haskap, whose work is in ``repo``.
    fn add(&mut self, id: &Text, started: Option<&Text>, repo: &Text) -> PyResult<()> {
        let (py, kind) = (self.py, started.map_or("planner", |_| "run"));
        let all = self.store.clone();
        let new;
        let c = match all.conversations.get(id) {
            Some(c) => c,
            None => {
                new = store::Conversation::of(id.clone(), &Val::None, kind);
                &new
            }
        };
        let row = c.python(py)?;
        row.del_item(intern!(py, "signal"))?;
        row.set_item(intern!(py, "kind"), kind)?;
        let relations = PyList::empty(py);
        let mut last = &c.last_activity;
        if let Some(started) = started {
            row.set_item(intern!(py, "title"), self.title(id))?;
            let auto = self.titles.get(id).cloned().unwrap_or_default();
            row.set_item(intern!(py, "auto_title"), auto)?;
            for r in &c.relations {
                let of = dict!(py, {"kind" => r.of_kind, "id" => &r.of_id});
                relations.append(dict!(py, {
                    "kind" => r.kind,
                    "of" => of,
                    "at" => &r.at,
                    "conversation" => &r.of_id,
                    "title" => self.title(&r.of_id),
                }))?;
                let from = dict!(py, {"kind" => kind, "id" => id, "relation" => r.kind, "title" => self.title(id)});
                self.incoming.entry(r.of_id.clone()).or_default().push(from);
            }
            last = last.max(started);
        } else {
            row.set_item(intern!(py, "title"), &c.title)?;
            row.set_item(intern!(py, "auto_title"), "")?;
        }
        row.set_item(intern!(py, "repo"), repo)?;
        row.set_item(intern!(py, "relations"), relations)?;
        row.set_item(intern!(py, "activity"), last)?;
        if !c.project_id.is("") && c.trashed_at.is("") {
            *self.members.entry(c.project_id.clone()).or_default() += 1;
        }
        self.rows.push((id.clone(), row));
        Ok(())
    }

    fn done(mut self, problem: String) -> PyResult<Dict<'py>> {
        let py = self.py;
        let rows = PyList::empty(py);
        for (id, row) in &self.rows {
            let related = self.incoming.get(id).map_or(&[][..], |all| all);
            let related = related.iter().map(|one| one.copy());
            row.set_item(
                intern!(py, "related"),
                related.collect::<PyResult<Vec<_>>>()?,
            )?;
            rows.append(row)?;
        }
        let mut named: Vec<_> = self.store.projects.iter().collect();
        named.sort_by_cached_key(|(_, p)| chars::lowered(p.name.as_ref()));
        let projects = PyList::empty(py);
        for (id, p) in named {
            let project = p.python(py)?;
            project.set_item("members", self.members.remove(id).unwrap_or(0))?;
            projects.append(project)?;
        }
        let settings = crate::val::as_dict(py, &self.store.settings)?;
        Ok(dict!(py, {
            "conversations" => rows,
            "projects" => projects,
            "settings" => settings,
            "problem" => problem,
        }))
    }
}

// What harness/ui/conversation_list.py calls.
#[pymodule(name = "conversation_list")]
pub mod part {
    use super::*;

    #[pyfunction]
    fn run_facts(py: Python<'_>, run: PathBuf, schema: i64) -> PyResult<Dict<'_>> {
        match py.detach(|| new_of(&run)) {
            Some(new) => super::run_facts(py, new, schema, &mut Followed::new())?.python(py),
            None => Ok(PyDict::new(py)),
        }
    }

    // Returns: The task title of a run that its request names ``title`` and whose ticket is at ``ticket``.
    #[pyfunction]
    fn task_title(py: Python<'_>, title: Text, ticket: Text) -> PyResult<Text> {
        if title.is("") {
            headline(py, &ticket)
        } else {
            Ok(title)
        }
    }

    // Forgets what was read of runs' logs and tickets, as a program newly started has read nothing.
    #[pyfunction]
    fn forget() {
        *Held::of(&LOGS) = None;
        *Held::of(&HEADLINES) = None;
    }

    // Returns: [{"id", "kind": "planner", "repo", "workspace"}] of the conversations with Haskap kept in ``from``.
    #[pyfunction]
    fn planners<'py>(
        py: Python<'py>,
        from: PathBuf,
        known: &Bound<'py, PyAny>,
        ask: &Bound<'py, PyAny>,
    ) -> PyResult<Vec<Dict<'py>>> {
        let found = super::planners(py, &from, &mut Places::new(known, ask))?;
        let row = |(id, repo, folder): (Text, Text, Text)| {
            Ok(dict!(py, {"id" => id, "kind" => "planner", "repo" => repo, "workspace" => folder}))
        };
        found.into_iter().map(row).collect()
    }

    // Returns: The list (harness/ui/conversation_list.py, listing): of the runs under ``roots`` and the conversations
    //   in ``from``, with the store under ``root`` and the ``journal`` of what was deleted for good.
    #[pyfunction]
    #[allow(clippy::too_many_arguments)]
    fn listing<'py>(
        py: Python<'py>,
        roots: Vec<(Text, PathBuf)>,
        root: &Bound<'py, PyAny>,
        journal: PathBuf,
        from: PathBuf,
        known: &Bound<'py, PyAny>,
        ask: &Bound<'py, PyAny>,
        schema: i64,
        untitled: Text,
    ) -> PyResult<Dict<'py>> {
        let mut runs: IndexMap<Text, Arc<Facts>> = IndexMap::new();
        let found = py.detach(|| {
            let logged = |(_, run): (Text, PathBuf)| Some((new_of(&run)?, run));
            let all = run_dirs::all(roots).into_iter();
            all.filter_map(logged).collect::<Vec<_>>()
        });
        let mut followed = Followed::new();
        for (new, run) in found {
            let facts = super::run_facts(py, new, schema, &mut followed)?;
            if facts.start {
                runs.insert(files::named(run.file_name().unwrap_or_default()), facts);
            }
        }
        // (Every run is its own entry; one deleted for good is left out, never resurrected.)
        let gone = trash::deleted(py, &journal)?;
        runs.retain(|id, _| !gone.contains(id));

        let mut places = Places::new(known, ask);
        places.look(runs.values().map(|facts| facts.origin.clone()))?;
        let at: PathBuf = root.extract()?;
        let found = PyList::empty(py);
        let mut repos = Vec::new();
        {
            // A relation recorded earlier (harness.record.conversations.relate) whose original had no project then
            // follows the original once that has one.
            let before = store::read(py, &at)?.0;
            for (id, facts) in &runs {
                let (repo, folder) = places.of(&facts.origin)?;
                let item = dict!(py, {"id" => id, "kind" => "run", "repo" => &repo, "workspace" => folder});
                repos.push(repo);
                let recorded = || {
                    let r = before.conversations.get(id)?.relations.first()?;
                    let there = r.of_kind != "run" || runs.contains_key(&r.of_id);
                    (there && r.of_id != *id).then_some((&r.of_id, r.kind, r.of_kind))
                };
                let parent = facts
                    .parent()
                    .filter(|(p, _)| runs.contains_key(*p) && *p != id);
                if let Some((of, kind, of_kind)) =
                    parent.map(|(p, kind)| (p, kind, "run")).or_else(recorded)
                {
                    item.set_item("origin", of)?;
                    item.set_item("relation", kind)?;
                    item.set_item("of", dict!(py, {"kind" => of_kind, "id" => of}))?;
                }
                found.append(item)?;
            }
        }
        // Conversations with Haskap are grouped by their project's folder too (each records the repository it was
        // started on).
        let planners = super::planners(py, &from, &mut places)?;
        for (id, repo, folder) in &planners {
            found.append(
                dict!(py, {"id" => id, "kind" => "planner", "repo" => repo, "workspace" => folder}),
            )?;
        }
        match call(py, STORE, "group", (root, found)) {
            Err(e)
                if !e.is_instance_of::<PyOSError>(py)
                    && !e.is_instance(py, &py.import(STORE)?.getattr("ConversationError")?) =>
            {
                return Err(e);
            }
            _ => (),
        }

        let mut titles = HashMap::new();
        for (id, facts) in &runs {
            let title = if facts.title.is("") {
                headline(py, &facts.ticket)?
            } else {
                facts.title.clone()
            };
            titles.insert(id.clone(), title);
        }
        let (store, problem) = store::read(py, &at)?;
        let mut rows = Rows {
            py,
            titles,
            untitled,
            store,
            incoming: HashMap::new(),
            rows: Vec::new(),
            members: HashMap::new(),
        };
        for ((id, facts), repo) in runs.iter().zip(&repos) {
            rows.add(id, Some(&facts.started), repo)?;
        }
        for (id, repo, _) in &planners {
            rows.add(id, None, repo)?;
        }
        rows.done(problem)
    }
}
