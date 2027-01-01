// harness/platform/shared/native/src/record/conversations.rs
// Purpose: What a person decides about their conversations (title, project, pin, trash) and the Projects that
//   group them: one file, read once and held while it is the same, every change of it one locked read,
//   change and whole write. Also the title a conversation gets from its first request.
// Used by: lib.rs (harness/record/conversations.py, whose header says what the file holds), ui/conversation_list.rs.

use std::collections::{BTreeSet, HashMap, HashSet, VecDeque};
use std::path::{Path, PathBuf};
use std::sync::Arc;

use indexmap::IndexMap;
use pyo3::exceptions::{PyFileNotFoundError, PyKeyError, PyOSError, PyRecursionError};
use pyo3::intern;
use pyo3::prelude::*;
use pyo3::types::{PyBool, PyDict, PyList, PyString};

use crate::py::{Text, said};
use crate::record::kept::{File, Kept};
use crate::sre::{DOTALL, IGNORECASE, Subject, pattern};
use crate::val::{self, Bad, Dict, Val, same, word};
use crate::{chars, files};

const STORE_NAME: &str = "conversations.json";
const MODULE: &str = "harness.record.conversations";
const KINDS: [&str; 2] = ["planner", "run"];
const RELATIONS: [&str; 3] = ["clarification", "revision", "resumed"];
// The longest name a person may give, and the longest automatic titles.
const NAME_MAX: usize = 80;
const TITLE_MAX: usize = 60;
const REQUEST_TITLE_MAX: usize = 64;
// A clause end before this is too early to say enough.
const CLAUSE_MIN: usize = 32;

// What is wrong with a store that is there and well, but cannot be followed.
const TOO_DEEP: &str = "conversations.json is nested too deeply to be read";
const NO_PROJECT: &str = "That project does not exist any more.";

pattern!(ID, r"^[A-Za-z0-9_-]{1,64}$");
pattern!(PID, r"^prj-[0-9a-f]{10}$");
pattern!(REPO, r"^[A-Za-z0-9_.-]+/[A-Za-z0-9_.-]+$");
pattern!(STAMP, r"^\d{4}-\d{2}-\d{2}T\d{2}:\d{2}:\d{2}Z$");

// ------------------------------------------------------------------ the store

#[derive(Clone)]
pub struct Relation {
    pub kind: &'static str,
    pub of_kind: &'static str,
    pub of_id: Text,
    pub at: Text,
}

#[derive(Clone)]
pub struct Conversation {
    id: Text,
    kind: &'static str,
    pub title: Text,
    title_source: &'static str,
    pub project_id: Text,
    project_source: &'static str,
    pinned: bool,
    pub trashed_at: Text,
    pub last_activity: Text,
    pub relations: Vec<Relation>,
    signal: Text,
    use_context: bool,
}

#[derive(Clone)]
pub struct Project {
    id: Text,
    pub name: Text,
    source: &'static str,
    repo: Text,
    workspace: Text,
    collapsed: bool,
    share_context: bool,
    created: Text,
    updated: Text,
}

#[derive(Clone)]
pub struct Store {
    pub settings: Dict,
    pub projects: IndexMap<Text, Project>,
    pub conversations: IndexMap<Text, Conversation>,
    declined: Vec<Text>,
}

impl Default for Store {
    fn default() -> Self {
        Store {
            settings: Dict::from_iter([("auto_group".into(), Val::Bool(true))]),
            projects: IndexMap::new(),
            conversations: IndexMap::new(),
            declined: Vec::new(),
        }
    }
}

// Returns: Which of ``all`` ``value`` is.
fn one_of(value: Option<&Val>, all: &[&'static str]) -> Option<&'static str> {
    let text = value?.text()?;
    all.iter().copied().find(|one| one.as_bytes() == text)
}

// Returns: The text at ``key`` of ``raw``, "" where it is none.
fn text(raw: &Val, key: &str) -> Text {
    match raw.get(key) {
        Some(Val::Str(t)) => t.clone(),
        _ => Text::default(),
    }
}

// Returns: The time at ``key`` of ``raw``, "" where it is not "YYYY-MM-DDTHH:MM:SSZ".
fn stamp(raw: &Val, key: &str) -> Text {
    let at = text(raw, key);
    if STAMP.begins(at.as_ref()) {
        at
    } else {
        Text::default()
    }
}

fn is(raw: &Val, key: &str, what: bool) -> bool {
    matches!(raw.get(key), Some(Val::Bool(b)) if *b == what)
}

// Returns: Whether text ``path`` names a place of its own (os.path.isabs).
fn is_absolute(path: &Text) -> PyResult<bool> {
    if cfg!(windows) {
        return Python::attach(|py| {
            let at = py.import("os.path")?.call_method1("isabs", (path,))?;
            at.is_truthy()
        });
    }
    Ok(path.starts_with("/"))
}

impl Conversation {
    // Returns: The record for ``id`` with every field present: ``raw``'s usable values, the defaults for the rest.
    pub fn of(id: Text, raw: &Val, kind: &'static str) -> Self {
        let mut relations = Vec::new();
        for r in raw.get("relations").and_then(Val::list).unwrap_or(&[]) {
            let Some(of) = r.get("of").filter(|of| of.dict().is_some()) else {
                continue;
            };
            let id = text(of, "id");
            if let (Some(kind), Some(of_kind)) = (
                one_of(r.get("kind"), &RELATIONS),
                one_of(of.get("kind"), &KINDS),
            ) && ID.begins(id.as_ref())
            {
                relations.push(Relation {
                    kind,
                    of_kind,
                    of_id: id,
                    at: stamp(r, "at"),
                });
            }
        }
        let title = text(raw, "title");
        let project = text(raw, "project_id");
        let of_user = raw.get("title_source").is_some_and(|s| s.is("user")) && !title.is("");
        Conversation {
            id,
            kind: one_of(raw.get("kind"), &KINDS).unwrap_or(kind),
            title: Text::part(chars::cut(title.as_ref(), NAME_MAX)),
            title_source: if of_user { "user" } else { "" },
            project_id: if PID.begins(project.as_ref()) {
                project
            } else {
                Text::default()
            },
            project_source: one_of(raw.get("project_source"), &["manual", "auto"]).unwrap_or(""),
            pinned: is(raw, "pinned", true),
            trashed_at: stamp(raw, "trashed_at"),
            last_activity: stamp(raw, "last_activity"),
            relations,
            signal: text(raw, "signal"),
            use_context: !is(raw, "use_context", false),
        }
    }

    pub fn python<'py>(&self, py: Python<'py>) -> PyResult<Bound<'py, PyDict>> {
        let out = PyDict::new(py);
        out.set_item(intern!(py, "id"), &self.id)?;
        out.set_item(intern!(py, "kind"), self.kind)?;
        out.set_item(intern!(py, "title"), &self.title)?;
        out.set_item(intern!(py, "title_source"), self.title_source)?;
        out.set_item(intern!(py, "project_id"), &self.project_id)?;
        out.set_item(intern!(py, "project_source"), self.project_source)?;
        out.set_item(intern!(py, "pinned"), self.pinned)?;
        out.set_item(intern!(py, "trashed_at"), &self.trashed_at)?;
        out.set_item(intern!(py, "last_activity"), &self.last_activity)?;
        let relations = PyList::empty(py);
        for r in &self.relations {
            let of = PyDict::new(py);
            of.set_item(intern!(py, "kind"), r.of_kind)?;
            of.set_item(intern!(py, "id"), &r.of_id)?;
            let one = PyDict::new(py);
            one.set_item(intern!(py, "kind"), r.kind)?;
            one.set_item(intern!(py, "of"), of)?;
            one.set_item(intern!(py, "at"), &r.at)?;
            relations.append(one)?;
        }
        out.set_item(intern!(py, "relations"), relations)?;
        out.set_item(intern!(py, "signal"), &self.signal)?;
        out.set_item(intern!(py, "use_context"), self.use_context)?;
        Ok(out)
    }

    fn is_about(&self, kind: &Val, id: &Val) -> bool {
        self.relations
            .iter()
            .any(|r| kind.is(r.of_kind) && id.text() == Some(r.of_id.as_ref()))
    }

    fn join(&mut self, project: &Text, source: &'static str) {
        self.project_id = project.clone();
        self.project_source = source;
    }
}

impl Project {
    // Returns: The record for project ``id`` with every field present.
    fn of(id: Text, raw: &Val) -> PyResult<Self> {
        let (name, repo, workspace) =
            (text(raw, "name"), text(raw, "repo"), text(raw, "workspace"));
        let auto = raw.get("source").is_some_and(|s| s.is("auto"));
        Ok(Project {
            id,
            name: named(&name),
            source: if auto { "auto" } else { "manual" },
            repo: if REPO.begins(repo.as_ref()) {
                Text::part(&chars::lowered(repo.as_ref()))
            } else {
                Text::default()
            },
            workspace: if is_absolute(&workspace)? {
                workspace
            } else {
                Text::default()
            },
            collapsed: is(raw, "collapsed", true),
            share_context: !is(raw, "share_context", false),
            created: stamp(raw, "created"),
            updated: stamp(raw, "updated"),
        })
    }

    pub fn python<'py>(&self, py: Python<'py>) -> PyResult<Bound<'py, PyDict>> {
        let out = PyDict::new(py);
        out.set_item(intern!(py, "id"), &self.id)?;
        out.set_item(intern!(py, "name"), &self.name)?;
        out.set_item(intern!(py, "source"), self.source)?;
        out.set_item(intern!(py, "repo"), &self.repo)?;
        out.set_item(intern!(py, "workspace"), &self.workspace)?;
        out.set_item(intern!(py, "collapsed"), self.collapsed)?;
        out.set_item(intern!(py, "share_context"), self.share_context)?;
        out.set_item(intern!(py, "created"), &self.created)?;
        out.set_item(intern!(py, "updated"), &self.updated)?;
        Ok(out)
    }

    // Returns: What it groups: its repository, or its folder.
    fn key(&mut self, of_repo: bool) -> &mut Text {
        if of_repo {
            &mut self.repo
        } else {
            &mut self.workspace
        }
    }
}

// Returns: ``name`` as a project carries it.
fn named(name: &Text) -> Text {
    match chars::cut(name.as_ref(), NAME_MAX) {
        b"" => "Project".into(),
        name => Text::part(name),
    }
}

impl Store {
    // Returns: What the file's text ``data`` holds, every record normalised; a project_id naming no project reads
    //   as Ungrouped. Err: what is wrong with it.
    fn read(data: &[u8]) -> PyResult<Result<Store, String>> {
        let not_json = || Ok(Err(format!("{STORE_NAME} is not JSON")));
        let not_ours = || Ok(Err(format!("{STORE_NAME} is not a version 1 store")));
        if std::str::from_utf8(data).is_err() {
            return not_json();
        }
        let raw = match val::parse(data) {
            Ok(raw) => raw,
            Err(Bad::NotJson) => return not_json(),
            Err(Bad::TooDeep) => match Python::attach(|py| val::loads(py, data)) {
                Ok(raw) => raw,
                Err(e) if Python::attach(|py| e.is_instance_of::<PyRecursionError>(py)) => {
                    return Ok(Err(TOO_DEEP.into()));
                }
                Err(_) => return not_json(),
            },
        };
        if raw.dict().is_none() || !raw.get("v").is_some_and(|v| same(v, &Val::Int(1))) {
            return not_ours();
        }
        let part = |key: &str| raw.get(key).filter(|v| v.truthy());
        let empty = Dict::new();
        let kept = |v: Option<&'_ Val>| v.is_none_or(|v| v.dict().is_some());
        let (projects, all, declined) = (part("projects"), part("conversations"), part("declined"));
        if !kept(projects) || !kept(all) || declined.is_some_and(|d| d.list().is_none()) {
            return not_ours();
        }
        let mut out = Store::default();
        for (k, v) in raw.get("settings").and_then(Val::dict).unwrap_or(&empty) {
            out.settings.insert(k.clone(), v.clone());
        }
        let off = matches!(
            val::get(&out.settings, "auto_group"),
            Some(Val::Bool(false))
        );
        out.settings.insert("auto_group".into(), Val::Bool(!off));
        for (id, p) in projects.and_then(Val::dict).unwrap_or(&empty) {
            if PID.begins(id.as_ref()) {
                out.projects.insert(id.clone(), Project::of(id.clone(), p)?);
            }
        }
        // Grouping keys of projects a person deleted ("repo:<owner/name>", "workspace:<path>"): automatic grouping
        // leaves their conversations Ungrouped.
        let declined = declined.and_then(Val::list).unwrap_or(&[]).iter();
        let declined: BTreeSet<Text> = declined
            .filter_map(|k| match k {
                Val::Str(t) if t.starts_with("repo:") || t.starts_with("workspace:") => {
                    Some(t.clone())
                }
                _ => None,
            })
            .collect();
        out.declined = declined.into_iter().collect();
        for (id, c) in all.and_then(Val::dict).unwrap_or(&empty) {
            if ID.begins(id.as_ref()) {
                let mut record = Conversation::of(id.clone(), c, "planner");
                if !out.projects.contains_key(&record.project_id) {
                    record.project_id = Text::default();
                }
                out.conversations.insert(id.clone(), record);
            }
        }
        Ok(Ok(out))
    }

    // Returns: Its parts as Python's own: settings, projects, conversations, declined.
    fn parts<'py>(&self, py: Python<'py>) -> PyResult<[Bound<'py, PyAny>; 4]> {
        let (projects, all) = (PyDict::new(py), PyDict::new(py));
        for (id, p) in &self.projects {
            projects.set_item(id, p.python(py)?)?;
        }
        for (id, c) in &self.conversations {
            all.set_item(id, c.python(py)?)?;
        }
        Ok([
            val::as_dict(py, &self.settings)?.into_any(),
            projects.into_any(),
            all.into_any(),
            PyList::new(py, &self.declined)?.into_any(),
        ])
    }

    fn groups(&self) -> bool {
        val::get(&self.settings, "auto_group").is_none_or(Val::truthy)
    }

    // Returns: The record for ``id``, added with the defaults when absent. Errors: ConversationError.
    fn entry(
        &mut self,
        py: Python<'_>,
        id: &Text,
        kind: &Bound<'_, PyAny>,
    ) -> PyResult<&mut Conversation> {
        let kind = kind_of(py, kind)?;
        let new = || Conversation::of(id.clone(), &Val::None, kind);
        Ok(self.conversations.entry(id.clone()).or_insert_with(new))
    }

    fn project(&mut self, py: Python<'_>, id: &Bound<'_, PyAny>) -> PyResult<&mut Project> {
        let id = project_key(id)?;
        id.and_then(|id| self.projects.get_mut(&id))
            .ok_or_else(|| wrong(py, NO_PROJECT))
    }

    // Returns: A new project (not yet written).
    fn new_project(
        &mut self,
        py: Python<'_>,
        name: &Text,
        source: &'static str,
        key: Option<(bool, &Text)>,
    ) -> PyResult<&Project> {
        let odd = py.import("os")?.call_method1("urandom", (5,))?;
        let id: Text = format!("prj-{}", odd.call_method0("hex")?.extract::<String>()?).into();
        let at = now(py)?;
        let mut one = Project::of(id.clone(), &Val::None)?;
        one.name = named(name);
        one.source = source;
        // (Its repository or folder is one signal() took: as it is in the record.)
        if let Some((of_repo, key)) = key {
            *one.key(of_repo) = key.clone();
        }
        (one.created, one.updated) = (at.clone(), at);
        Ok(self.projects.entry(id).insert_entry(one).into_mut())
    }

    // Takes out every automatic project that no conversation names any more (its conversations moved out or deleted
    //   permanently; one in the Trash still counts). Its key is not declined: a later conversation of
    //   that repository or folder may make it again. Projects a person made stay, even when empty.
    fn prune(&mut self) {
        let used: HashSet<&Text> = self.conversations.values().map(|c| &c.project_id).collect();
        self.projects
            .retain(|id, p| p.source != "auto" || used.contains(id));
    }
}

// ------------------------------------------------------------------ reading and changing it

// Returns: ConversationError(``said``).
fn wrong(py: Python<'_>, said: impl AsRef<str>) -> PyErr {
    let made = || {
        let kind = py.import(MODULE)?.getattr("ConversationError")?;
        kind.call1((said.as_ref(),))
    };
    made().map_or_else(|e| e, PyErr::from_value)
}

// Returns: The time now, as the module says it.
fn now(py: Python<'_>) -> PyResult<Text> {
    py.import(MODULE)?.call_method0("now")?.extract()
}

fn repr(any: &Bound<'_, PyAny>) -> PyResult<String> {
    Ok(any.repr()?.to_string_lossy().into_owned())
}

// Returns: ``id`` when it is a usable conversation id. Errors: ConversationError.
fn usable(id: &Bound<'_, PyAny>) -> PyResult<Text> {
    match id.extract::<Text>() {
        Ok(id) if ID.begins(id.as_ref()) => Ok(id),
        _ => {
            let said = format!("not a conversation id: {}", repr(id)?);
            Err(wrong(id.py(), said))
        }
    }
}

fn kind_of(py: Python<'_>, kind: &Bound<'_, PyAny>) -> PyResult<&'static str> {
    let known = match kind.extract::<Text>() {
        Ok(k) => KINDS.iter().copied().find(|one| k.is(one)),
        Err(_) => None,
    };
    match known {
        Some(kind) => Ok(kind),
        None => Err(wrong(
            py,
            format!("not a conversation kind: {}", repr(kind)?),
        )),
    }
}

// Returns: ``id`` as a project is looked up by it, None for what is no text. Errors: TypeError for what no dict
//   looks up.
fn project_key(id: &Bound<'_, PyAny>) -> PyResult<Option<Text>> {
    if let Ok(id) = id.extract::<Text>() {
        return Ok(Some(id));
    }
    id.hash().map(|_| None)
}

// Returns: The store under ``root``, one that cannot be read as an empty one with what is wrong with it.
pub fn read(py: Python<'_>, root: &Path) -> PyResult<(Arc<Store>, String)> {
    static HELD: Kept<File<Result<Arc<Store>, String>>> = Kept::new(4);
    let path = root.join(STORE_NAME);
    let made = HELD.file(py, &path, |data| {
        py.detach(|| Ok(Store::read(&data)?.map(Arc::new)))
    });
    match made {
        Ok(read) => Ok(match &*read {
            Ok(store) => (store.clone(), String::new()),
            Err(why) => (Arc::default(), why.clone()),
        }),
        Err(e) if e.is_instance_of::<PyFileNotFoundError>(py) => {
            Ok((Arc::default(), String::new()))
        }
        Err(e) if e.is_instance_of::<PyOSError>(py) => {
            let said = e.value(py).str()?;
            let said = format!("{STORE_NAME} cannot be read: {}", said.to_string_lossy());
            Ok((Arc::default(), said))
        }
        Err(e) => Err(e),
    }
}

// Returns: The ids of the conversations in Trash.
pub fn trashed(py: Python<'_>, root: &Path) -> PyResult<HashSet<Text>> {
    let store = read(py, root)?.0;
    let gone = store
        .conversations
        .values()
        .filter(|c| !c.trashed_at.is(""));
    Ok(gone.map(|c| c.id.clone()).collect())
}

// Runs ``f`` on the store under the lock and writes the result whole, atomically.
// Returns: ``f``'s result. Errors: ``f``'s (nothing is written); OSError from the write (the earlier file stays as
//   it was).
// Side effects: A damaged file is kept beside it as conversations.json.damaged-<time> before a new one is written,
//   so nothing a person decided is overwritten unseen.
fn change<'py, T>(
    root: &Bound<'py, PyAny>,
    f: impl FnOnce(&mut Store) -> PyResult<T>,
) -> PyResult<T> {
    let py = root.py();
    let lock = py.import(MODULE)?.call_method1("locked", (root,))?;
    lock.call_method0("__enter__")?;
    let made = || {
        let at: PathBuf = root.extract()?;
        let path = py
            .import("pathlib")?
            .getattr("Path")?
            .call1((at.join(STORE_NAME),))?;
        let (store, damaged) = read(py, &at)?;
        // (Nothing says that one nested too deep is damaged: it stays where it is, and nothing is written.)
        if damaged == TOO_DEEP {
            return Err(wrong(py, damaged));
        }
        if !damaged.is_empty() {
            let time = chars::replace(now(py)?.as_ref(), b":", b"");
            let mut name: Text = format!("{STORE_NAME}.damaged-").into();
            name.push(time);
            let beside = path.call_method1("with_name", (name,))?;
            py.import("harness.runtime.file_lock")?
                .call_method1("replace", (&path, beside))?;
        }
        let mut store = Arc::unwrap_or_clone(store);
        let out = f(&mut store)?;
        store.prune();
        let doc = PyDict::new(py);
        doc.set_item("v", 1)?;
        let [settings, projects, conversations, declined] = store.parts(py)?;
        doc.set_item("settings", settings)?;
        doc.set_item("projects", projects)?;
        doc.set_item("conversations", conversations)?;
        doc.set_item("declined", declined)?;
        py.import("harness.runtime.private_json")?
            .call_method1("write_json", (path, doc))?;
        Ok(out)
    };
    let out = made();
    lock.call_method1("__exit__", (py.None(), py.None(), py.None()))?;
    out
}

// ------------------------------------------------------------------ grouping

// Returns: The grouping key of a conversation's strong signal: "repo:<owner/name>" (lower case) for a GitHub
//   repository, else "workspace:<path>" for an explicitly chosen local folder, else "".
fn signal(repo: &Text, workspace: &Text) -> PyResult<Text> {
    let (start, key) = if REPO.begins(repo.as_ref()) {
        ("repo:", Text::part(&chars::lowered(repo.as_ref())))
    } else if !workspace.is("") && is_absolute(workspace)? {
        ("workspace:", workspace.clone())
    } else {
        return Ok(Text::default());
    };
    let mut out: Text = start.into();
    out.push(key);
    Ok(out)
}

// Returns: Whether signal ``of`` is a repository's, and what it names.
fn keyed(of: &Text) -> (bool, Text) {
    let of = of.as_ref();
    let at = chars::find(of, b":");
    let key = at.map_or(&b""[..], |i| &of[i + 1..]);
    (of.starts_with(b"repo:") || of == b"repo", Text::part(key))
}

// A conversation automatic grouping looks at (harness.record.conversations.group).
struct Found {
    id: Text,
    kind: Py<PyAny>,
    repo: Text,
    signal: Text,
    origin: Text,
    relation: Option<&'static str>,
    // What the relation is about, None where nothing is said of it.
    of: Option<(Val, Val)>,
}

impl Found {
    fn read(row: &Bound<'_, PyDict>) -> PyResult<Option<Self>> {
        let py = row.py();
        if !ID.begins(said(row.get_item("id")?.as_ref())?.as_ref()) {
            return Ok(None);
        }
        let id = row
            .get_item("id")?
            .ok_or_else(|| PyKeyError::new_err("id"))?;
        let kind = match row.get_item("kind")? {
            Some(kind) if kind.is_truthy()? => kind,
            _ => PyString::new(py, "planner").into_any(),
        };
        let relation = row.get_item("relation")?.map(|r| r.extract()).transpose()?;
        let of = match row.get_item("of")? {
            Some(of) if of.is_truthy()? => {
                let of: Val = of.extract()?;
                let part = |key| of.get(key).cloned().unwrap_or(Val::None);
                Some((part("kind"), part("id")))
            }
            _ => None,
        };
        let repo = said(row.get_item("repo")?.as_ref())?;
        Ok(Some(Found {
            id: id.extract()?,
            kind: kind.unbind(),
            signal: signal(&repo, &said(row.get_item("workspace")?.as_ref())?)?,
            repo,
            origin: said(row.get_item("origin")?.as_ref())?,
            relation: one_of(relation.as_ref(), &RELATIONS),
            of,
        }))
    }

    // Returns: Whether grouping could change something of it: never decided, with a signal not yet acted on (an
    //   origin counts when it is in a project or the relation is new).
    fn is_open(&self, store: &Store) -> bool {
        let record = store.conversations.get(&self.id);
        if record.is_some_and(|r| !r.project_source.is_empty()) {
            return false;
        }
        if !self.origin.is("") {
            let origin = store.conversations.get(&self.origin);
            return origin.is_some_and(|o| !o.project_id.is(""))
                || self
                    .of
                    .as_ref()
                    .is_some_and(|(kind, id)| !record.is_some_and(|r| r.is_about(kind, id)));
        }
        // (One never placed whose key is no longer declined is open again: a person accepted the repository back by
        // moving another of its conversations into a project.)
        !self.signal.is("")
            && record.is_none_or(|r| {
                r.signal != self.signal
                    || r.project_id.is("") && !store.declined.contains(&self.signal)
            })
    }
}

// Returns: Those of ``found`` grouping has to look at, each after the one it follows.
fn placing(store: &Store, found: IndexMap<Text, Found>) -> Vec<Found> {
    // Index the followers once. Even a known relation needs another look when its origin gains a project in this
    // pass. Never follow through a manual placement.
    let decided = |id: &Text| {
        let record = store.conversations.get(id);
        record.is_some_and(|r| !r.project_source.is_empty())
    };
    let mut followers: HashMap<Text, Vec<Text>> = HashMap::new();
    for (id, f) in &found {
        if !f.origin.is("") && !decided(id) {
            followers
                .entry(f.origin.clone())
                .or_default()
                .push(id.clone());
        }
    }
    let of = |id: &Text| followers.get(id).map_or(&[][..], |f| f);
    let mut placing: HashSet<Text> = HashSet::new();
    placing.extend(
        found
            .iter()
            .filter(|(_, f)| f.is_open(store))
            .map(|(id, _)| id.clone()),
    );
    let mut pending: Vec<Text> = placing.iter().cloned().collect();
    while let Some(id) = pending.pop() {
        for next in of(&id) {
            if placing.insert(next.clone()) {
                pending.push(next.clone());
            }
        }
    }
    // Start with the conversations that have a signal of their own, then visit each origin before its followers. A
    // cycle has no first member, so keep its input order.
    let mut todo = found;
    todo.retain(|id, _| placing.contains(id));
    let mut ready: VecDeque<Text> = VecDeque::new();
    ready.extend(
        todo.iter()
            .filter(|(_, f)| f.origin.is(""))
            .map(|(id, _)| id.clone()),
    );
    let late = |f: &Found| !f.origin.is("") && !todo.contains_key(&f.origin);
    ready.extend(
        todo.iter()
            .filter(|(_, f)| late(f))
            .map(|(id, _)| id.clone()),
    );
    let mut order = Vec::with_capacity(todo.len());
    while let Some(id) = ready.pop_front() {
        order.extend(todo.shift_remove(&id));
        ready.extend(of(&id).iter().cloned());
    }
    order.extend(todo.into_values());
    order
}

// Returns: What a new project of ``f`` is called: its repository's name, with its owner where another project has
//   that name; its folder's.
fn label(f: &Found, of_repo: bool, key: &Text, names: &HashSet<Vec<u8>>) -> PyResult<Text> {
    if !of_repo {
        let name = files::name(key)?;
        return Ok(if name.is("") { key.clone() } else { name });
    }
    let name = chars::split(f.repo.as_ref(), b'/').last().unwrap_or(b"");
    let taken = names.contains(&chars::lowered(name));
    Ok(if taken {
        f.repo.clone()
    } else {
        Text::part(name)
    })
}

// Places each of ``order`` in its project. Returns: The ids placed.
fn place(py: Python<'_>, store: &mut Store, order: &[Found]) -> PyResult<Vec<Text>> {
    let mut placed = Vec::new();
    if !store.groups() {
        return Ok(placed);
    }
    let mut by_repo: HashMap<Text, Text> = HashMap::new();
    let mut by_workspace: HashMap<Text, Text> = HashMap::new();
    let mut names = HashSet::new();
    for (id, p) in &store.projects {
        if !p.repo.is("") {
            by_repo.insert(p.repo.clone(), id.clone());
        }
        if !p.workspace.is("") {
            by_workspace.insert(p.workspace.clone(), id.clone());
        }
        names.insert(chars::lowered(p.name.as_ref()));
    }
    for f in order {
        let record = store.entry(py, &f.id, f.kind.bind(py))?;
        if !record.project_source.is_empty() {
            continue;
        }
        if !f.origin.is("") {
            if let (Some(kind), Some((of_kind, id))) = (f.relation, &f.of)
                && let Some(of_kind) = one_of(Some(of_kind), &KINDS)
                && ID.begins(word(Some(id))?.as_ref())
                && !record.is_about(&Val::str(of_kind), id)
            {
                let at = now(py)?;
                record.relations.push(Relation {
                    kind,
                    of_kind,
                    of_id: word(Some(id))?,
                    at,
                });
            }
            let origin = store.conversations.get(&f.origin);
            if let Some(project) = origin.map(|o| o.project_id.clone()).filter(|p| !p.is("")) {
                store
                    .entry(py, &f.id, f.kind.bind(py))?
                    .join(&project, "auto");
                placed.push(f.id.clone());
            }
            continue;
        }
        if f.signal.is("") {
            continue;
        }
        record.signal = f.signal.clone();
        if store.declined.contains(&f.signal) {
            continue;
        }
        let (of_repo, key) = keyed(&f.signal);
        let known = if of_repo {
            &mut by_repo
        } else {
            &mut by_workspace
        };
        let id = match known.get(&key) {
            Some(id) => id.clone(),
            None => {
                let name = label(f, of_repo, &key, &names)?;
                let p = store.new_project(py, &name, "auto", Some((of_repo, &key)))?;
                names.insert(chars::lowered(p.name.as_ref()));
                known.insert(key, p.id.clone());
                p.id.clone()
            }
        };
        store.entry(py, &f.id, f.kind.bind(py))?.join(&id, "auto");
        placed.push(f.id.clone());
    }
    Ok(placed)
}

// ------------------------------------------------------------------ titles

pattern!(TICKET, r"^[A-Za-z]+-\d+:\s*");
pattern!(SENTENCE, r"(?<=[.?!])\s");
pattern!(SENTENCES, r"(?<=[.?!])\s+");
// A sentence that only sets the scene ("The repository is empty.", "Currently ..."), a greeting or thanks: never a
// title while the request says more.
pattern!(
    BACKGROUND,
    concat!(
        r"^(?:(?:the|this|our|my) (?:repository|repo|project|code ?base|app|application|folder|",
        r"directory|checkout|site|package)\b[^.?!]*\b(?:is|are|has|have|was|contains|uses|already)\b",
        r"|there (?:is|are)\b|currently\b|right now\b|at the moment\b|for context\b|context:|",
        r"background:|note:|fyi\b|(?:hi|hello|hey|thanks|thank you)\b[\s,!.]*(?:there\b)?[\s,!.]*$)"
    ),
    IGNORECASE
);
// Words a request often opens with that a title leaves out.
pattern!(
    ASKING,
    concat!(
        r"^(?:(?:hi|hello|hey)\b[\s,!]*)?(?:please\s+|(?:can|could|would) you\s+",
        r"(?:please\s+)?|i(?:'d| would) like (?:you )?to\s+|i want (?:you )?to\s+|",
        r"help me\s+)"
    ),
    IGNORECASE
);
pattern!(FENCED, r"```.*?(?:```|$)", DOTALL);
pattern!(LINK, r"!?\[([^\]]*)\]\([^)]*\)");
pattern!(STRONG, r"(\*\*|__)(.+?)\1");
pattern!(EMPHASIS, r"(?<![\w*])\*(?!\s)(.+?)(?<!\s)\*(?![\w*])");
pattern!(MARKER, r"^\s*(?:#+|>+|[-*+]|\d+[.)])\s+");
pattern!(SMALL, r"[a-z]+(?:\s|$)");

// Returns: A concise title from ``text`` (a ticket headline or a request): its first line and sentence, whitespace
//   collapsed, a ticket id prefix ("T-001: ") and trailing full stop removed, cut at a word boundary
//   to at most TITLE_MAX characters ("..." added when cut); "" for empty text.
fn title_of(text: &[u8]) -> Text {
    let first = chars::lines(text).find(|line| !chars::strip(line).is_empty());
    let flat = chars::flat(first.unwrap_or(b""));
    let flat = TICKET.put(chars::strip(chars::lstrip(&flat, chars::one_of("# "))), "");
    let flat = SENTENCE.split(&flat, 1)[0];
    let flat = chars::strip(chars::rstrip(flat, chars::one_of(".")));
    if chars::len(flat) <= TITLE_MAX {
        return Text::part(flat);
    }
    let head = chars::cut(flat, TITLE_MAX - 3);
    let cut = chars::rstrip(before_last_space(head), chars::one_of(" ,;:-"));
    let mut out = Text::part(if cut.is_empty() { head } else { cut });
    out.push("...");
    out
}

// Returns: ``text.rsplit(" ", 1)[0]``.
fn before_last_space(text: &[u8]) -> &[u8] {
    &text[..memchr::memrchr(b' ', text).unwrap_or(text.len())]
}

// Returns: ``text`` as plain words: fenced code left out, inline code, emphasis, link targets, headings, quotes and
//   list markers removed, each line's whitespace collapsed.
fn plain_words(text: &[u8]) -> Vec<Vec<u8>> {
    let mut text = FENCED.put(text, " ");
    let within = |of: &crate::sre::Regex, group: usize, text: Vec<u8>| {
        let subject = Subject::new(&text);
        let (out, _) = of.sub(&subject, |m| m.text(group, &subject).map(<[u8]>::to_vec));
        out.unwrap_or_else(|| text.clone())
    };
    text = within(&LINK, 1, text);
    text.retain(|b| *b != b'`');
    text = within(&STRONG, 2, text);
    text = within(&EMPHASIS, 1, text);
    chars::lines(&text)
        .map(|line| chars::flat(&MARKER.put(line, "")))
        .filter(|line| !line.is_empty())
        .collect()
}

// Returns: A concise automatic title for a conversation from the person's request (or, when there is none, a ticket
//   headline), made without a model: plain words, a ticket id prefix left out, the first sentence that
//   is more than background, its opening request words left out, shortened when longer than
//   REQUEST_TITLE_MAX, without trailing punctuation; "" for text with no words or only background.
// Errors: shortened's.
pub fn request_title(text: &[u8]) -> PyResult<Text> {
    let lines = plain_words(text);
    let told = lines.iter().find_map(|line| {
        let line = TICKET.put(line, "");
        SENTENCES
            .split(&line, 0)
            .into_iter()
            .map(chars::strip)
            .find(|s| !s.is_empty() && !BACKGROUND.begins(s))
            .map(<[u8]>::to_vec)
    });
    let Some(told) = told else {
        return Ok(Text::default());
    };
    let mut flat = chars::strip(&ASKING.put(&told, "")).to_vec();
    if SMALL.begins(&flat) {
        flat[0].make_ascii_uppercase();
    }
    if chars::len(&flat) > REQUEST_TITLE_MAX {
        flat = shortened(&flat);
    }
    // An ellipsis (and the brackets closed after it) stays; other trailing punctuation goes.
    if chars::has(chars::end(&flat, 3), "…") {
        return Ok(Text::part(&flat));
    }
    let flat = chars::rstrip(&flat, chars::one_of(" .,;:!?-"));
    Ok(Text::part(chars::strip(flat)))
}

// The brackets and quotes open so far, each as what closes it.
#[derive(Default)]
struct Opened(Vec<u8>);

impl Opened {
    fn take(&mut self, c: u32) {
        let closes = match c {
            0x28 => b')',
            0x5b => b']',
            0x7b => b'}',
            _ if self.0.last().is_some_and(|b| u32::from(*b) == c) => {
                self.0.pop();
                return;
            }
            0x22 => b'"',
            _ => return,
        };
        self.0.push(closes);
    }
}

// Returns: ``flat`` (longer than REQUEST_TITLE_MAX) shortened: to its last clause end (a comma, semicolon or colon
//   followed by a space, or " - ") at or after CLAUSE_MIN within REQUEST_TITLE_MAX characters, outside
//   brackets and quotes; else to its last whole word that fits, with an ellipsis and the brackets and
//   quotes still open closed after it.
fn shortened(flat: &[u8]) -> Vec<u8> {
    let mut opened = Opened::default();
    let mut end = None;
    for (i, (at, c)) in chars::each(flat).take(REQUEST_TITLE_MAX).enumerate() {
        opened.take(c);
        if !opened.0.is_empty() || i < CLAUSE_MIN {
            continue;
        }
        let left = &flat[at..];
        if matches!(left, [b',' | b';' | b':', b' ', ..]) || left.starts_with(b" - ") {
            end = Some(at);
        }
    }
    if let Some(end) = end {
        return chars::rstrip(&flat[..end], chars::is_space).into();
    }
    let head = chars::cut(flat, REQUEST_TITLE_MAX - 1);
    let cut = match before_last_space(head) {
        b"" => head,
        cut => cut,
    };
    let cut = chars::rstrip(cut, chars::one_of(" .,;:!?-("));
    let mut still = Opened::default();
    chars::each(cut).for_each(|(_, c)| still.take(c));
    still.0.reverse();
    [cut, "…".as_bytes(), &still.0].concat()
}

#[pymodule(name = "conversations")]
pub mod part {
    use super::*;

    // Returns: The store's settings, projects, conversations, declined keys, and what is wrong with its file.
    #[pyfunction]
    fn read_all(py: Python<'_>, root: PathBuf) -> PyResult<Bound<'_, PyDict>> {
        let (store, problem) = read(py, &root)?;
        let out = PyDict::new(py);
        let [settings, projects, conversations, declined] = store.parts(py)?;
        out.set_item("settings", settings)?;
        out.set_item("projects", projects)?;
        out.set_item("conversations", conversations)?;
        out.set_item("declined", declined)?;
        out.set_item("problem", problem)?;
        Ok(out)
    }

    #[pyfunction]
    fn settings(py: Python<'_>, root: PathBuf) -> PyResult<Bound<'_, PyDict>> {
        val::as_dict(py, &read(py, &root)?.0.settings)
    }

    #[pyfunction]
    fn get<'py>(root: &Bound<'py, PyAny>, cid: &Bound<'py, PyAny>) -> PyResult<Bound<'py, PyDict>> {
        let py = root.py();
        let store = read(py, &root.extract::<PathBuf>()?)?.0;
        let id = usable(cid)?;
        match store.conversations.get(&id) {
            Some(c) => c.python(py),
            None => Conversation::of(id, &Val::None, "planner").python(py),
        }
    }

    // Returns: The record for cid with every field present: raw's usable values, the defaults for the rest.
    #[pyfunction]
    fn conversation(
        py: Python<'_>,
        cid: Text,
        raw: Val,
        kind: Text,
    ) -> PyResult<Bound<'_, PyDict>> {
        let known = KINDS.iter().copied().find(|k| kind.is(k));
        let out = Conversation::of(cid, &raw, known.unwrap_or("")).python(py)?;
        if known.is_none()
            && out
                .get_item("kind")?
                .is_some_and(|k| !k.is_truthy().unwrap_or(true))
        {
            out.set_item("kind", kind)?;
        }
        Ok(out)
    }

    #[pyfunction]
    fn update<'py>(
        root: &Bound<'py, PyAny>,
        cid: &Bound<'py, PyAny>,
        kind: &Bound<'py, PyAny>,
        fields: &Bound<'py, PyDict>,
    ) -> PyResult<Bound<'py, PyDict>> {
        let py = root.py();
        let id = usable(cid)?;
        let mut new = Vec::new();
        for (key, value) in fields {
            let key: String = key.extract()?;
            let text = value.extract::<Text>().ok();
            let bad = match &*key {
                "pinned" => {
                    (!value.is_instance_of::<PyBool>()).then(|| "pinned is true or false".into())
                }
                "trashed_at" | "last_activity" => {
                    let fits = text.is_some_and(|t| t.is("") || STAMP.begins(t.as_ref()));
                    (!fits).then(|| format!("{key} is a UTC time YYYY-MM-DDTHH:MM:SSZ or empty"))
                }
                "title" => text.is_none().then(|| "title is text".into()),
                "title_source" => {
                    let fits = text.is_some_and(|t| t.is("") || t.is("user"));
                    (!fits).then(|| "title_source is '' or 'user'".into())
                }
                _ => Some(format!("not a field this store sets: {key}")),
            };
            if let Some(bad) = bad {
                return Err(wrong(py, bad));
            }
            new.push((key, value.extract::<Val>()?));
        }
        change(root, |store| {
            let record = store.entry(py, &id, kind)?;
            let mut titled = None;
            for (key, value) in new {
                let text = match &value {
                    Val::Str(t) => t.clone(),
                    _ => Text::default(),
                };
                match &*key {
                    "pinned" => record.pinned = value.truthy(),
                    "trashed_at" => record.trashed_at = text,
                    "last_activity" => record.last_activity = text,
                    "title" => record.title = Text::part(chars::cut(text.as_ref(), NAME_MAX)),
                    _ => titled = Some(text.is("user")),
                }
            }
            let of_user = titled.unwrap_or(record.title_source == "user");
            let has = of_user && !record.title.is("");
            record.title_source = if has { "user" } else { "" };
            record.python(py)
        })
    }

    #[pyfunction]
    fn forget(root: &Bound<'_, PyAny>, cid: &Bound<'_, PyAny>) -> PyResult<bool> {
        let id = usable(cid)?;
        change(root, |store| {
            Ok(store.conversations.shift_remove(&id).is_some())
        })
    }

    #[pyfunction]
    fn set_title<'py>(
        root: &Bound<'py, PyAny>,
        cid: &Bound<'py, PyAny>,
        title: Option<&Bound<'py, PyAny>>,
        kind: &Bound<'py, PyAny>,
    ) -> PyResult<Bound<'py, PyDict>> {
        let py = root.py();
        let id = usable(cid)?;
        let flat = chars::flat(said(title)?.as_ref());
        if chars::len(&flat) > NAME_MAX {
            return Err(wrong(py, format!("Use at most {NAME_MAX} characters.")));
        }
        change(root, |store| {
            let record = store.entry(py, &id, kind)?;
            // Manual changes restart the inactivity period, just as pinning does.
            let source = if flat.is_empty() { "" } else { "user" };
            if record.title.as_ref() != flat || record.title_source != source {
                record.title = Text::part(&flat);
                record.title_source = source;
                record.last_activity = now(py)?;
            }
            record.python(py)
        })
    }

    #[pyfunction]
    fn set_project<'py>(
        root: &Bound<'py, PyAny>,
        cid: &Bound<'py, PyAny>,
        project_id: &Bound<'py, PyAny>,
        kind: &Bound<'py, PyAny>,
    ) -> PyResult<Bound<'py, PyDict>> {
        let py = root.py();
        let id = usable(cid)?;
        change(root, |store| {
            let mut to = Text::default();
            if project_id.is_truthy()? {
                to = store.project(py, project_id)?.id.clone();
            }
            let record = store.entry(py, &id, kind)?;
            if record.project_id != to || record.project_source != "manual" {
                record.join(&to, "manual");
                record.last_activity = now(py)?;
            }
            let record = record.clone();
            if let Some(p) = store.projects.get_mut(&to) {
                p.updated = now(py)?;
                // A conversation of a repository or folder moved into a project with no key of its own: that project
                // takes the key when no other project a person made holds it (an automatic one gives it up and, once
                // empty, is removed), so later conversations of it are grouped there; a declined key is accepted again.
                let free = p.repo.is("") && p.workspace.is("");
                let (of_repo, key) = keyed(&record.signal);
                let held = |p: &mut Project| p.key(of_repo) == &key;
                if !key.is("")
                    && free
                    && store
                        .projects
                        .values_mut()
                        .all(|p| !held(p) || p.source == "auto")
                {
                    for p in store
                        .projects
                        .values_mut()
                        .filter_map(|p| held(p).then_some(p))
                    {
                        *p.key(of_repo) = Text::default();
                    }
                    if let Some(p) = store.projects.get_mut(&to) {
                        *p.key(of_repo) = key;
                    }
                    if let Some(i) = store.declined.iter().position(|k| *k == record.signal) {
                        store.declined.remove(i);
                    }
                }
            }
            record.python(py)
        })
    }

    // Returns: The new project a person named (name as harness.record.conversations._name gives it).
    #[pyfunction]
    fn create_project<'py>(root: &Bound<'py, PyAny>, name: Text) -> PyResult<Bound<'py, PyDict>> {
        let py = root.py();
        change(root, |store| {
            store.new_project(py, &name, "manual", None)?.python(py)
        })
    }

    #[pyfunction]
    fn rename_project<'py>(
        root: &Bound<'py, PyAny>,
        project_id: &Bound<'py, PyAny>,
        name: Text,
    ) -> PyResult<Bound<'py, PyDict>> {
        let py = root.py();
        change(root, |store| {
            let p = store.project(py, project_id)?;
            p.name = name;
            p.updated = now(py)?;
            p.python(py)
        })
    }

    #[pyfunction]
    fn delete_project<'py>(
        root: &Bound<'py, PyAny>,
        project_id: &Bound<'py, PyAny>,
    ) -> PyResult<Bound<'py, PyDict>> {
        let py = root.py();
        change(root, |store| {
            if store.projects.is_empty() {
                // (Python looks at no key of a dict with nothing in it, whatever the key is.)
                return Err(wrong(py, NO_PROJECT));
            }
            let id = store.project(py, project_id)?.id.clone();
            let gone = store.projects.shift_remove(&id);
            let moved = PyList::empty(py);
            for (cid, record) in &mut store.conversations {
                if record.project_id == id {
                    record.join(&Text::default(), "manual");
                    moved.append(cid)?;
                }
            }
            let out = PyDict::new(py);
            if let Some(p) = gone {
                // The person's decision: no project is made again for its repository or folder.
                let key = signal(&p.repo, &p.workspace)?;
                if !key.is("") && !store.declined.contains(&key) {
                    store.declined.push(key);
                }
                out.set_item("deleted", p.python(py)?)?;
            }
            out.set_item("moved", moved)?;
            Ok(out)
        })
    }

    #[pyfunction]
    fn set_collapsed<'py>(
        root: &Bound<'py, PyAny>,
        project_id: &Bound<'py, PyAny>,
        collapsed: &Bound<'py, PyAny>,
    ) -> PyResult<Bound<'py, PyDict>> {
        let py = root.py();
        change(root, |store| {
            let p = store.project(py, project_id)?;
            p.collapsed = collapsed.is_truthy()?;
            p.python(py)
        })
    }

    #[pyfunction]
    fn set_sharing<'py>(
        root: &Bound<'py, PyAny>,
        project_id: &Bound<'py, PyAny>,
        on: bool,
    ) -> PyResult<Bound<'py, PyDict>> {
        let py = root.py();
        change(root, |store| {
            let p = store.project(py, project_id)?;
            p.share_context = on;
            p.updated = now(py)?;
            p.python(py)
        })
    }

    #[pyfunction]
    fn set_use_context<'py>(
        root: &Bound<'py, PyAny>,
        cid: &Bound<'py, PyAny>,
        on: &Bound<'py, PyAny>,
        kind: &Bound<'py, PyAny>,
    ) -> PyResult<Bound<'py, PyDict>> {
        let py = root.py();
        let id = usable(cid)?;
        let Ok(on) = on.cast::<PyBool>() else {
            return Err(wrong(py, "use_context is true or false"));
        };
        change(root, |store| {
            let record = store.entry(py, &id, kind)?;
            if record.use_context != on.is_true() {
                record.use_context = on.is_true();
                record.last_activity = now(py)?;
            }
            record.python(py)
        })
    }

    #[pyfunction]
    #[expect(clippy::too_many_arguments, reason = "the function's own in Python")]
    fn relate<'py>(
        root: &Bound<'py, PyAny>,
        cid: &Bound<'py, PyAny>,
        kind: &Bound<'py, PyAny>,
        relation: &Bound<'py, PyAny>,
        of_kind: &Bound<'py, PyAny>,
        of_id: &Bound<'py, PyAny>,
        origin: &Bound<'py, PyAny>,
        title: Text,
    ) -> PyResult<Bound<'py, PyDict>> {
        let py = root.py();
        let (id, of) = (usable(cid)?, usable(of_id)?);
        let known = |v: &Bound<'py, PyAny>, all: &[&'static str]| {
            one_of(v.extract::<Text>().ok().map(Val::Str).as_ref(), all)
        };
        let (Some(relation), Some(of_kind)) = (known(relation, &RELATIONS), known(of_kind, &KINDS))
        else {
            let said = format!("not a relation: {} of {}", repr(relation)?, repr(of_kind)?);
            return Err(wrong(py, said));
        };
        let origin = if origin.is_truthy()? {
            usable(origin)?
        } else {
            of.clone()
        };
        change(root, |store| {
            store.entry(py, &id, kind)?;
            let at = now(py)?;
            let (source, groups) = (store.conversations.get(&origin).cloned(), store.groups());
            let record = store.entry(py, &id, kind)?;
            let link = Relation {
                kind: relation,
                of_kind,
                of_id: of,
                at,
            };
            let has = |r: &Relation| {
                (r.kind, r.of_kind, &r.of_id) == (link.kind, link.of_kind, &link.of_id)
            };
            if !record.relations.iter().any(has) {
                record.relations.push(link);
                // A new relation: the record follows its origin's "Use project context" choice.
                if let Some(source) = &source {
                    record.use_context = source.use_context;
                }
            }
            if !title.is("") && record.title_source != "user" {
                record.title = Text::part(chars::cut(&chars::flat(title.as_ref()), NAME_MAX));
            }
            if let Some(source) = source
                && record.project_source != "manual"
                && !source.project_id.is("")
                && groups
            {
                record.join(&source.project_id, "auto");
            }
            record.python(py)
        })
    }

    // Returns: The settings as written (changes checked by harness.record.conversations.save_settings).
    #[pyfunction]
    fn save_settings<'py>(root: &Bound<'py, PyAny>, changes: Val) -> PyResult<Bound<'py, PyDict>> {
        change(root, |store| {
            for (k, v) in changes.dict().unwrap_or(&Dict::new()) {
                store.settings.insert(k.clone(), v.clone());
            }
            val::as_dict(root.py(), &store.settings)
        })
    }

    #[pyfunction]
    fn signal_of(
        repo: Option<&Bound<'_, PyAny>>,
        workspace: Option<&Bound<'_, PyAny>>,
    ) -> PyResult<Text> {
        signal(&said(repo)?, &said(workspace)?)
    }

    #[pyfunction]
    fn group<'py>(root: &Bound<'py, PyAny>, found: Vec<Bound<'py, PyDict>>) -> PyResult<Vec<Text>> {
        let py = root.py();
        let store = read(py, &root.extract::<PathBuf>()?)?.0;
        if !store.groups() {
            return Ok(Vec::new());
        }
        let mut usable = IndexMap::new();
        for row in &found {
            if let Some(f) = Found::read(row)? {
                usable.insert(f.id.clone(), f);
            }
        }
        if !usable.values().any(|f| f.is_open(&store)) {
            return Ok(Vec::new());
        }
        let order = placing(&store, usable);
        drop(store);
        change(root, |store| place(py, store, &order))
    }

    #[pyfunction]
    fn title_of(text: Option<&Bound<'_, PyAny>>) -> PyResult<Text> {
        Ok(super::title_of(said(text)?.as_ref()))
    }

    #[pyfunction]
    fn request_title(text: Option<&Bound<'_, PyAny>>) -> PyResult<Text> {
        super::request_title(said(text)?.as_ref())
    }
}

#[cfg(test)]
mod tests {
    use super::*;

    #[test]
    fn every_pattern_is_one_that_is_read() {
        for one in [
            &ID,
            &PID,
            &REPO,
            &STAMP,
            &TICKET,
            &SENTENCE,
            &SENTENCES,
            &BACKGROUND,
            &ASKING,
            &FENCED,
            &LINK,
            &STRONG,
            &EMPHASIS,
            &MARKER,
            &SMALL,
        ] {
            assert!(one.needs().is_none_or(|n| !n.is_empty()));
        }
        let title = request_title(
            "Hi there! **Please** fix the [login](x) page, then `ship` it.".as_bytes(),
        )
        .unwrap();
        assert_eq!(title.sound(), "Fix the login page, then ship it");
    }
}
