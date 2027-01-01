// harness/platform/shared/native/src/context/project_sources.rs
// Purpose: What a host run's records say, as project context items (module description of
//   harness/context/project_sources.py), and which conversation a run belongs to. The files are read here,
//   without holding Python; a secret is taken out by Python's own redactor, asked for each text.
// Used by: harness/context/project_sources.py; context/project_index.rs.

use std::collections::{HashMap, HashSet};
use std::fs;
use std::io::{BufRead, BufReader};
use std::path::{Path, PathBuf};

use indexmap::IndexMap;
use pyo3::exceptions::{PyTypeError, PyValueError};
use pyo3::prelude::*;
use serde_json::{Map, Value};

use crate::py::{self, cut, string, truthy};
use crate::pyre::{Lazy, Re, is_space, len, one_line};
use crate::runtime::text_words;

pub type Record = Map<String, Value>;

const TITLE_MAX: usize = 120;
const TEXT_MAX: usize = 1600;
const SPEC_TEXT: usize = 600;
const ACCOUNT_TEXT: usize = 400;
const RUN_CAP: usize = 40;
const LINE_BYTES: u64 = 2 * 1024 * 1024;
// A conversation's own record is read whole up to this size (its messages make it long).
const PLANNER_BYTES: u64 = 64 * 1024 * 1024;
// The fewest words of an agent's own account that make it an item; any item needs MIN_ITEM_WORDS.
const MIN_ACCOUNT_WORDS: usize = 6;
const MIN_ITEM_WORDS: usize = 2;
// A chatter-led reply longer than this is kept (it says more than the courtesy).
const CHATTER_WORDS: usize = 25;
// The most outputs of one step an item names.
const STEP_OUTPUTS: usize = 8;
// The lines of an audit log read for its run_start (the first record a host run writes).
const START_LINES: usize = 50;

// The audit events a run's items are made from.
const RUN_EVENTS: [&str; 12] = [
    "run_start",
    "host_step",
    "host_paused",
    "host_ended",
    "host_result_check",
    "host_step_moved",
    "host_applied",
    "host_published",
    "adapter_finished",
    "adapter_question",
    "adapter_steering",
    "verdict",
];

// An agent's reply that opens with an acknowledgement or a stated intention ("Noted.", "I will use ...") and
// says little else is conversation, not project knowledge.
static CHATTER: Lazy = Lazy::new(|| {
    Re::new(
        r"^\W*(?:ok(?:ay)?|sure|thanks?(?: you)?|got it|understood|noted|great|done|alright|measured|right|i will|i'll|i am going to|i'm going to|let me|i can|i would|i'd|we will|we'll|will do)\b",
        "i",
    )
});
// The same in the other languages Haskap answers in: openings in Latin letters end at a word's end; Chinese,
// Japanese, Korean and Hindi ones are matched as they are written.
static CHATTER_OTHER: Lazy = Lazy::new(|| {
    Re::new(
        concat!(
            r"^\W*(?:(?:ok(?:ay)?|klar|alles klar|danke|verstanden|notiert|erledigt|ich werde|ich kann|",
            r"lass mich|wir werden|mach ich|d'accord|d’accord|merci|compris|noté|très bien|parfait|",
            r"je vais|je peux|laissez-moi|nous allons|vale|de acuerdo|gracias|entendido|anotado|perfecto|",
            r"hecho|voy a|puedo|déjame|vamos a|certo|obrigad[oa]|perfeito|feito|vou|posso|deixe-me|",
            r"vamos)(?=\W|$)|はい|了解|わかりました|分かりました|承知しました|かしこまりました|",
            r"ありがとう|好的|明白|收到|了解|谢谢|没问题|我会|我将|我来|让我|네|알겠습니다|좋습니다|좋아요|",
            r"감사합니다|확인했습니다|ठीक है|ज़रूर|धन्यवाद|समझ गया|समझ गई|मैं करूँगा|मैं करूंगा)"
        ),
        "i",
    )
});
// The words a plan's step task gives the plan's "done when" (harness.haskap_agents.planner
// plan_to_workflow).
static DONE: Lazy =
    Lazy::new(|| Re::new(r"(?:^|\n\n)A finished result shows: (.+?)(?:\n\n|$)", "s"));

// ------------------------------------------------------------------ files

// Returns: The JSON object in ``raw`` (a whole file, or a line), None when it is no JSON or no object.
// Errors: Python's own that is no ValueError (a value nested too deep).
pub fn object(raw: &[u8]) -> PyResult<Option<Record>> {
    let sound = std::str::from_utf8(raw).ok().filter(|t| {
        // (The name serde_json itself has for a number would make one of an object that has it.)
        !py::long_number(t) && !t.contains("$serde_json::private")
    });
    if let Some(Ok(read)) = sound.map(serde_json::from_str::<Value>) {
        return Ok(if let Value::Object(o) = read {
            Some(o)
        } else {
            None
        });
    }
    // (What Python reads and this does not: half of an emoji, a NaN, another encoding.)
    let read = Python::attach(|py| -> PyResult<Value> {
        let read = py.import("json")?.call_method1("loads", (raw,));
        match read {
            Ok(read) => py::value_of(&read),
            Err(e) if e.is_instance_of::<PyValueError>(py) => Ok(Value::Null),
            Err(e) => Err(e),
        }
    })?;
    Ok(if let Value::Object(o) = read {
        Some(o)
    } else {
        None
    })
}

// Returns: The bytes of the file at ``path``, None when it is missing, over ``limit`` bytes or a link.
fn plain_file(path: &Path, limit: u64) -> Option<Vec<u8>> {
    let found = fs::symlink_metadata(path).ok()?;
    if !found.is_file() || found.len() > limit {
        return None;
    }
    fs::read(path).ok()
}

// Returns: The JSON object at ``path``, an empty one when it is missing, too large, a link or no object.
fn json_file(path: &Path) -> PyResult<Record> {
    let Some(raw) = plain_file(path, LINE_BYTES) else {
        return Ok(Record::new());
    };
    // (A file is text in UTF-8, whatever else json.loads would read.)
    if std::str::from_utf8(&raw).is_err() || raw.starts_with(b"\xef\xbb\xbf") {
        return Ok(Record::new());
    }
    Ok(object(&raw)?.unwrap_or_default())
}

// Runs ``each`` with every line of the file at ``path`` that is not too long, and its number, until it answers
// false. A file that cannot be read has none.
fn lines(path: &Path, mut each: impl FnMut(usize, &[u8]) -> PyResult<bool>) -> PyResult<()> {
    let Ok(file) = crate::files::regular(path) else {
        return Ok(());
    };
    let (mut file, mut line) = (BufReader::with_capacity(1 << 16, file), vec![]);
    for n in 0.. {
        line.clear();
        match file.read_until(b'\n', &mut line) {
            Ok(0) | Err(_) => break,
            Ok(_) => {}
        }
        if !each(n, &line)? {
            break;
        }
    }
    Ok(())
}

// Returns: Whether a line may be a record of one of the events ``names``.
fn names(line: &[u8], names: &[&str]) -> bool {
    // (Each is found by its quotes: a line has few, and fewer that open a name wanted.)
    let mut rest = line;
    while let Some(at) = rest.iter().position(|b| *b == b'"') {
        rest = &rest[at + 1..];
        let named = |name: &&str| {
            rest.strip_prefix(name.as_bytes())
                .is_some_and(|r| r.first() == Some(&b'"'))
        };
        if names.iter().any(named) {
            return true;
        }
    }
    false
}

// Returns: The JSON objects of the lines of ``path`` that name one of ``wanted`` (every line's, for None).
fn records(path: &Path, wanted: Option<&[&str]>) -> PyResult<Vec<Record>> {
    let mut out = vec![];
    lines(path, |_, line| {
        let long = line.len() as u64 > LINE_BYTES;
        if !long && wanted.is_none_or(|w| names(line, w)) {
            out.extend(object(line)?);
        }
        Ok(true)
    })?;
    Ok(out)
}

// Returns: The run_start record among the first lines of an audit log, or None.
fn first_start(audit: &Path) -> PyResult<Option<Record>> {
    let mut found = None;
    lines(audit, |n, line| {
        if n >= START_LINES {
            return Ok(false);
        }
        if line.len() as u64 <= LINE_BYTES && names(line, &["run_start"]) {
            found = object(line)?.filter(|e| is(e, "event", "run_start"));
        }
        Ok(found.is_none())
    })?;
    Ok(found)
}

// ------------------------------------------------------------------ values

fn is(record: &Record, key: &str, text: &str) -> bool {
    record.get(key).and_then(Value::as_str) == Some(text)
}

// Returns: The first of ``values`` that Python takes for true.
fn first<'v>(values: impl IntoIterator<Item = Option<&'v Value>>) -> Option<&'v Value> {
    values.into_iter().flatten().find(|v| truthy(Some(v)))
}

// Returns: ``str(record.get(key) or "")``.
fn text(record: &Record, key: &str) -> PyResult<String> {
    py::text(record.get(key))
}

// Returns: ``str(value or other)``.
fn or(value: Option<&Value>, other: &str) -> PyResult<String> {
    match first([value]) {
        Some(value) => string(Some(value)),
        None => Ok(other.into()),
    }
}

// Returns: Whether ``value`` equals the whole number ``number`` to Python.
fn is_number(value: &Value, number: i64) -> bool {
    match value {
        Value::Number(n) => n.as_f64() == Some(number as f64),
        Value::Bool(b) => i64::from(*b) == number,
        _ => false,
    }
}

// Returns: What Python goes through in ``value or []``. Errors: TypeError for what it cannot go through.
fn each(value: Option<&Value>) -> PyResult<Vec<Value>> {
    let Some(value) = first([value]) else {
        return Ok(vec![]);
    };
    Ok(match value {
        Value::Array(all) => all.clone(),
        Value::String(text) => text.chars().map(|c| String::from(c).into()).collect(),
        Value::Object(o) => o.keys().map(|k| k.clone().into()).collect(),
        Value::Bool(_) => return Err(PyTypeError::new_err("'bool' object is not iterable")),
        Value::Number(n) => {
            let kind = if n.is_f64() { "float" } else { "int" };
            return Err(PyTypeError::new_err(format!(
                "'{kind}' object is not iterable"
            )));
        }
        Value::Null => vec![],
    })
}

// Returns: The objects among ``value or []``.
fn objects(value: Option<&Value>) -> PyResult<Vec<Record>> {
    let all = each(value)?.into_iter().filter_map(|v| {
        if let Value::Object(o) = v {
            Some(o)
        } else {
            None
        }
    });
    Ok(all.collect())
}

// Returns: ``text[:n]`` with no white space at its end.
fn cut_clean(text: &str, n: usize) -> &str {
    cut(text, n).trim_end_matches(is_space)
}

// ------------------------------------------------------------------ words

// Returns: How many words ``text`` has, in any language: a word of ASCII letters by its letters and digits
//   ("don't", "a.py" one each); one with letters of another script as text_words counts it.
fn word_count(text: &str) -> usize {
    let ascii = |word: &str| {
        let (mut count, mut inside, mut rest) = (0, false, word.as_bytes());
        while let [c, tail @ ..] = rest {
            let joined = inside
                && b"'./-".contains(c)
                && tail.first().is_some_and(u8::is_ascii_alphanumeric);
            if c.is_ascii_alphanumeric() {
                count += usize::from(!inside);
                inside = true;
            } else if !joined {
                inside = false;
            }
            rest = tail;
        }
        count
    };
    let each = py::words(text).map(|w| {
        if w.is_ascii() {
            ascii(w)
        } else {
            text_words::word_count(w)
        }
    });
    each.sum()
}

// Returns: Whether an agent's own words carry substance: enough words, and not a short acknowledgement or
//   stated intention, in any of the languages Haskap answers in.
fn substantive(text: &str) -> bool {
    let n = word_count(text);
    n >= MIN_ACCOUNT_WORDS
        && (n >= CHATTER_WORDS || !(CHATTER.is_in(text) || CHATTER_OTHER.is_in(text)))
}

// ------------------------------------------------------------------ host runs

// Returns: The folder where this window keeps ``run``'s start and the person's decisions.
fn ui_dir(run: &Path) -> PathBuf {
    let parent = run.parent().unwrap_or(run);
    parent.join(".ui").join(run.file_name().unwrap_or_default())
}

fn is_host_run(run: &Path) -> bool {
    let host = run.join("host");
    host.join("run.json").is_file() || host.join("workflow.json").is_file()
}

// What a host run's records say it is.
#[derive(Clone, Debug, Default, PartialEq)]
pub struct Facts {
    pub goal: String,
    pub started: String,
    // The conversation with Haskap whose plan started it, as started.json names it.
    pub conversation: String,
    // What Haskap started it for in the background, "" for a run the person started.
    pub purpose: String,
    // Whether its run_start records another version of the records.
    pub unsupported: bool,
}

// What a folder is: no host run, one with no start recorded, or one with these facts.
pub enum Told {
    Other,
    NoStart,
    Run(Facts),
}

// Returns: What the records of folder ``run`` say it is, ``schema`` being this version of the records.
pub fn run_facts(run: &Path, schema: i64) -> PyResult<Told> {
    if !is_host_run(run) {
        return Ok(Told::Other);
    }
    let Some(start) = first_start(&run.join("audit.jsonl"))? else {
        return Ok(Told::NoStart);
    };
    let settings = json_file(&run.join("host").join("run.json"))?;
    let started = json_file(&ui_dir(run).join("started.json"))?;
    let conversation = match started.get("plan") {
        Some(Value::Object(plan)) => text(plan, "conversation")?,
        _ => String::new(),
    };
    Ok(Told::Run(Facts {
        goal: py::text(first([settings.get("goal"), start.get("objective")]))?,
        started: py::text(first([settings.get("started"), start.get("ts")]))?,
        conversation,
        purpose: text(&started, "purpose")?,
        unsupported: start
            .get("schema_version")
            .is_some_and(|v| !is_number(v, schema)),
    }))
}

// The facts of a run as Python's json.dumps writes them, and back.
impl Facts {
    // Returns: The facts the index keeps as ``text``; none of them for text that does not read.
    pub fn kept(text: &str) -> PyResult<Facts> {
        let kept = object(text.as_bytes())?.unwrap_or_default();
        let said = |key| crate::context::project_sources::text(&kept, key);
        Ok(Facts {
            goal: said("goal")?,
            started: said("started")?,
            conversation: said("conversation")?,
            purpose: said("purpose")?,
            unsupported: truthy(kept.get("unsupported")),
        })
    }

    // Returns: The facts as Python's dict.
    pub fn told<'py>(&self, py: Python<'py>) -> PyResult<Bound<'py, PyAny>> {
        let out = pyo3::types::PyDict::new(py);
        out.set_item("start", true)?;
        out.set_item("goal", &self.goal)?;
        out.set_item("started", &self.started)?;
        out.set_item("conversation", &self.conversation)?;
        out.set_item("purpose", &self.purpose)?;
        out.set_item("unsupported", self.unsupported)?;
        Ok(out.into_any())
    }
}

// What a conversation with Haskap's record holds of its runs: its id, and the runs its plan started.
type Planner = (String, Vec<String>);

// Returns: The runs the conversation's record at ``path`` names (harness.haskap_agents.planner record_run).
fn planner(path: &Path) -> PyResult<Planner> {
    // The parts of the record read: its messages, which make it long, are gone over.
    struct Part;
    impl<'de> serde::de::Visitor<'de> for Part {
        type Value = Record;
        fn expecting(&self, f: &mut std::fmt::Formatter<'_>) -> std::fmt::Result {
            f.write_str("a conversation's record")
        }
        fn visit_map<A: serde::de::MapAccess<'de>>(self, mut map: A) -> Result<Record, A::Error> {
            let mut out = Record::new();
            while let Some(key) = map.next_key::<String>()? {
                if matches!(key.as_str(), "kind" | "id" | "runs") {
                    out.insert(key, map.next_value()?);
                } else {
                    map.next_value::<serde::de::IgnoredAny>()?;
                }
            }
            Ok(out)
        }
    }
    let raw = plain_file(path, PLANNER_BYTES).unwrap_or_default();
    let text = std::str::from_utf8(&raw).unwrap_or_default();
    let mut read = serde_json::Deserializer::from_str(text);
    let part = serde::Deserializer::deserialize_map(&mut read, Part);
    let doc = match part.and_then(|part| read.end().map(|()| part)) {
        Ok(part) => part,
        Err(_) if text.trim_start().starts_with('{') => {
            object(text.as_bytes())?.unwrap_or_default()
        }
        Err(_) => Record::new(),
    };
    let mut runs = vec![];
    if is(&doc, "kind", "planner") {
        for run in objects(doc.get("runs"))? {
            if let Some(id) = first([run.get("run_id")]) {
                runs.push(string(Some(id))?);
            }
        }
    }
    let stem = path.file_stem().unwrap_or_default().to_string_lossy();
    Ok((or(doc.get("id"), &stem)?, runs))
}

// Returns: The signature of the file at ``path`` ("ino:size:mtime_ns", as os.stat gives them), None when it
//   is missing.
#[derive(Clone, Copy, Debug, PartialEq, Eq)]
pub struct Sig(pub Option<(u64, u64, i128)>);

impl Sig {
    pub fn of(path: &Path) -> (Sig, bool) {
        let Ok(found) = fs::metadata(path) else {
            return (Sig(None), false);
        };
        #[cfg(unix)]
        let (ino, at) = {
            use std::os::unix::fs::MetadataExt;
            let at = i128::from(found.mtime()) * 1_000_000_000 + i128::from(found.mtime_nsec());
            (found.ino(), at)
        };
        #[cfg(not(unix))]
        let (ino, at) = {
            let since = |at: std::time::SystemTime| at.duration_since(std::time::UNIX_EPOCH);
            let at = found.modified().ok().and_then(|at| since(at).ok());
            (0, at.map_or(0, |at| at.as_nanos() as i128))
        };
        (Sig(Some((ino, found.len(), at))), found.is_file())
    }

    // Returns: When the file last changed, in seconds; 0 for none.
    pub fn changed(&self) -> f64 {
        self.0.map_or(0.0, |s| s.2 as f64 / 1e9)
    }

    pub fn said(&self) -> String {
        match self.0 {
            Some((ino, size, at)) => format!("{ino}:{size}:{at}"),
            None => "-".into(),
        }
    }
}

// The conversations' own records, each read again only when its file changed.
#[derive(Default)]
pub struct Planners(HashMap<PathBuf, (Sig, Planner)>);

impl Planners {
    // Returns: {run id: conversation id} of the runs each conversation in ``folder`` records as started from
    //   its plan, and whether any record changed since the last time.
    pub fn runs(&mut self, folder: &Path) -> PyResult<(HashMap<String, String>, bool)> {
        let mut files: Vec<PathBuf> = vec![];
        if let Ok(all) = fs::read_dir(folder) {
            files.extend(all.flatten().map(|e| e.path()).filter(|p| {
                let name = p.file_name().unwrap_or_default().to_string_lossy();
                name.starts_with("planner-") && name.ends_with(".json") && name.len() >= 13
            }));
        }
        files.sort();
        let mut changed = files.len() != self.0.len();
        let mut had = std::mem::take(&mut self.0);
        let mut out = HashMap::new();
        for file in files {
            let sig = Sig::of(&file).0;
            let held = had.remove(&file).filter(|h| h.0 == sig);
            changed |= held.is_none();
            let held = match held {
                Some(held) => held,
                None => (sig, planner(&file)?),
            };
            for run in &held.1.1 {
                out.entry(run.clone()).or_insert_with(|| held.1.0.clone());
            }
            self.0.insert(file, held);
        }
        Ok((out, changed))
    }
}

// Returns: The conversation a run belongs to: the one whose plan started it (``planners``, else the one its
//   started.json names). None for a run of no conversation (started in the background, or by Haskap's own
//   agents), a run an unsupported version made, and one whose conversation was deleted permanently (``gone``).
pub fn owner<'a>(
    run: &str,
    facts: &'a Facts,
    planners: &'a HashMap<String, String>,
    gone: &HashSet<String>,
) -> Option<&'a str> {
    let named = planners.get(run).filter(|c| !c.is_empty());
    let cid = named.unwrap_or(&facts.conversation);
    let mine = !cid.is_empty() && !facts.unsupported && facts.purpose.is_empty();
    (mine && !gone.contains(cid) && !gone.contains(run)).then_some(cid)
}

// ------------------------------------------------------------------ items

// One fact of a run's records with its provenance (harness.context.project_sources.Item).
#[derive(Default, IntoPyObject)]
pub struct Item(
    pub String, // key
    String,     // conversation_id
    String,     // source
    &'static str,
    &'static str,
    String,      // title
    pub String,  // text
    String,      // ts
    String,      // run_id
    String,      // candidate_id
    String,      // message_id
    String,      // ticket
    String,      // artifact
    String,      // repo
    String,      // conditions
    Vec<String>, // supersedes
);

// What the items of one run are made with.
struct Run<'a, 'py> {
    id: &'a str,
    owner: &'a str,
    // The task as an item names it.
    task: String,
    repo: String,
    nodes: IndexMap<String, Record>,
    redact: &'a Bound<'py, PyAny>,
}

type Events<'a> = &'a [&'a Record];

impl Run<'_, '_> {
    // Returns: ``text`` as one line with no secret in it.
    fn clean(&self, text: &str) -> PyResult<String> {
        if text.is_empty() {
            return Ok(String::new());
        }
        Ok(one_line(&py::str_of(&self.redact.call1((text,))?)?))
    }

    // Returns: ``text`` as one paragraph with no secret in it, of at most ``n`` characters.
    fn paragraph(&self, text: &str, n: usize) -> PyResult<String> {
        let flat = self.clean(text)?;
        Ok(if len(&flat) <= n {
            flat
        } else {
            format!("{} [shortened]", cut_clean(&flat, n - 13))
        })
    }

    // Returns: One item of the run, ``at`` its place in it.
    #[allow(clippy::too_many_arguments)]
    fn item(
        &self,
        at: &str,
        kind: &'static str,
        status: &'static str,
        title: &str,
        text: &str,
        ts: Option<&Value>,
        n: usize,
    ) -> PyResult<Item> {
        let flat = self.clean(title)?;
        let title = if len(&flat) <= TITLE_MAX {
            flat
        } else {
            format!("{}...", cut_clean(&flat, TITLE_MAX - 3))
        };
        Ok(Item(
            format!("r:{}:{at}", self.id),
            self.owner.into(),
            format!("run:{}", self.id),
            kind,
            status,
            title,
            self.paragraph(text, n)?,
            py::text(ts)?,
            self.id.into(),
            String::new(),
            String::new(),
            String::new(),
            String::new(),
            self.repo.clone(),
            String::new(),
            vec![],
        ))
    }

    // Returns: The words step ``id`` is called by: its label, else its id.
    fn label(&self, id: &str) -> PyResult<String> {
        or(self.nodes.get(id).and_then(|n| n.get("label")), id)
    }

    // Returns: What check step ``id`` checks, in words.
    fn checked(&self, id: &str) -> PyResult<String> {
        let of = self.nodes.get(id).and_then(|n| n.get("of"));
        let mut all = vec![];
        for step in each(of)? {
            all.push(self.label(&string(Some(&step))?)?);
        }
        let all = all.join(", ");
        Ok(if all.is_empty() {
            "the result".into()
        } else {
            all
        })
    }

    // Returns: The item of the run's result as the person decided it: completed work when approved or
    //   published, a failed attempt when rejected or still not accepted when the run ended, an unapproved
    //   candidate while it waits for them; none for a run with no decision of the person's.
    fn result(
        &self,
        person: Events<'_>,
        applied: Events<'_>,
        published: Events<'_>,
        status: &Record,
        checks: &Record,
    ) -> PyResult<Option<Item>> {
        let (last, none) = (person.last().copied(), Record::new());
        let node = self.nodes.get(&text(status, "node")?);
        let waiting =
            is(status, "status", "waiting") && node.is_some_and(|n| is(n, "type", "person"));
        let mut open = published.iter().rev().copied();
        let open = open.find(|p| is(p, "action", "open_pr") && truthy(p.get("url")));
        let pr = open.map_or(Ok(String::new()), |p| text(p, "url"))?;
        let mut merged = published.iter().rev().copied();
        let merged = merged.find(|p| is(p, "action", "merge"));
        let branch = applied.last().copied().unwrap_or(&none);
        let chose = last.and_then(|l| l.get("outcome")).and_then(Value::as_str);
        let detail = last.map_or(Ok(String::new()), |l| text(l, "detail"))?;
        let (kind, state, words) = if !published.is_empty() {
            let merged = if merged.is_some() { " (merged)" } else { "" };
            (
                "completed_work",
                "published",
                format!("approved and published{merged}"),
            )
        } else if waiting {
            (
                "unapproved_candidate",
                "not_approved",
                "waiting for your decision".into(),
            )
        } else if chose == Some("accept") {
            let words = if detail.starts_with("the person chose") {
                "approved by you".into()
            } else if detail.is_empty() {
                "approved (by your approval mode)".into()
            } else {
                format!("approved ({detail})")
            };
            ("completed_work", "approved", words)
        } else if chose == Some("reject") {
            let why = if detail.is_empty() {
                "rejected"
            } else {
                &detail
            };
            (
                "failed_attempt",
                "not_approved",
                format!("not approved: {why}"),
            )
        } else if chose == Some("revise") {
            let words = "changes asked for, not approved";
            ("failed_attempt", "not_approved", words.into())
        } else {
            return Ok(None);
        };
        let commit = text(branch, "commit")?;
        let files = each(checks.get("files_changed"))?;
        let files: Vec<&str> = files.iter().filter_map(Value::as_str).take(8).collect();
        let short = cut(&commit, 12);
        let mut said = format!("The result of {} (run {}): {words}", self.task, self.id);
        if !commit.is_empty() {
            let name = string(branch.get("branch"))?;
            said += &format!("; branch {name} at commit {short}");
        }
        if !pr.is_empty() {
            said += &format!("; pull request {pr}");
        }
        if let Some(how) = merged.and_then(|m| first([m.get("method")])) {
            said += &format!("; merged ({})", string(Some(how))?);
        }
        if !files.is_empty() {
            said += &format!("; files changed: {}", files.join(", "));
        }
        let at = published.last().copied().or(last);
        let ts = first([at.and_then(|e| e.get("ts")), status.get("ts")]);
        let title = format!("Result of {}", self.task);
        let mut item = self.item("result", kind, state, &title, &said, ts, TEXT_MAX)?;
        if !pr.is_empty() {
            item.12 = format!("pr:{pr}");
        } else if !commit.is_empty() {
            item.12 = format!("commit:{commit}");
        }
        if !commit.is_empty() {
            let tree = text(branch, "tree")?;
            let words = format!("commit {short} tree {}", cut(&tree, 12));
            item.14 = self.paragraph(&words, 200)?;
        }
        Ok(Some(item))
    }

    // Returns: The person's own words in the run: each decision on its result with the reason they typed
    //   (``typed``: this window's decisions.jsonl, paired with the host's record of the decision as
    //   harness.memory.harvest pairs them), each answer to a question a step asked them and each note they
    //   gave a running step. A decision of the approval mode is not theirs.
    fn person(
        &self,
        person: Events<'_>,
        rows: Events<'_>,
        typed: &[Record],
    ) -> PyResult<Vec<Item>> {
        let mut out = vec![];
        for e in person {
            let detail = text(e, "detail")?;
            if !detail.starts_with("the person chose ") {
                continue;
            }
            let chose = py::words(&detail).nth(3).unwrap_or_default();
            let chose = chose.trim_end_matches([';', ',', '.']);
            if !matches!(chose, "approve" | "revise" | "reject") {
                continue;
            }
            let (ts, node, mut note) = (text(e, "ts")?, e.get("node"), String::new());
            for t in typed {
                let at = t.get("node").filter(|n| !n.is_null());
                let here = at.is_none_or(|at| at.as_str() == Some("") || Some(at) == node);
                if is(t, "decision", chose) && text(t, "ts")? <= ts && here {
                    note = text(t, "note")?.trim_matches(is_space).into();
                }
            }
            let at = format!("decision:{}:{}", string(node)?, or(e.get("visit"), "1")?);
            let note = if note.is_empty() {
                note
            } else {
                format!(": {note}")
            };
            let (task, id) = (&self.task, self.id);
            let (kind, title, said) = match chose {
                "revise" => (
                    "user_feedback",
                    format!("Your change request on {task}"),
                    format!("You asked for changes to the result of {task} (run {id}){note}"),
                ),
                _ => {
                    let word = if chose == "approve" {
                        "approved"
                    } else {
                        "rejected"
                    };
                    (
                        "user_decision",
                        format!("Your decision on {task}"),
                        format!("You {word} the result of {task} (run {id}){note}"),
                    )
                }
            };
            let ts = e.get("ts");
            out.push(self.item(&at, kind, "user_said", &title, &said, ts, TEXT_MAX)?);
        }
        let said = |e: &Record, key: &str| -> PyResult<bool> {
            Ok(!text(e, key)?.trim_matches(is_space).is_empty())
        };
        for e in rows {
            if is(e, "event", "adapter_question")
                && is(e, "status", "answered")
                && said(e, "answer")?
            {
                let step = self.label(&text(e, "state")?)?;
                let (asked, answer) = (text(e, "question")?, string(e.get("answer"))?);
                out.push(self.item(
                    &format!("answer:{}", string(e.get("question_id"))?),
                    "user_decision",
                    "user_said",
                    &format!("Your answer to step {step}"),
                    &format!("Step {step} asked: {asked} You answered: {answer}"),
                    e.get("ts"),
                    SPEC_TEXT,
                )?);
            }
        }
        for e in rows {
            if is(e, "event", "adapter_steering") && is(e, "by", "person") && said(e, "text")? {
                let step = self.label(&text(e, "state")?)?;
                let title = format!("Your note to step {step}");
                out.push(self.item(
                    &format!("note:{}", string(e.get("note_id"))?),
                    "user_instruction",
                    "user_said",
                    &title,
                    &format!("{title}: {}", string(e.get("text"))?),
                    e.get("ts"),
                    SPEC_TEXT,
                )?);
            }
        }
        Ok(out)
    }

    // Returns: Haskap's checks of the run: each check step's verdict (its latest), each general check of a
    //   result (the latest of each; a review by another model family is a reviewer's account, never a verified
    //   result), and for a code change its latest candidate's tests and gate (``checks``) and the reviews of
    //   that candidate.
    fn checks(&self, rows: Events<'_>, steps: Events<'_>, checks: &Record) -> PyResult<Vec<Item>> {
        let (mut out, task) = (vec![], &self.task);
        let mut verdicts: IndexMap<String, &Record> = IndexMap::new();
        for e in steps.iter().filter(|e| is(e, "node_type", "check")) {
            verdicts.insert(text(e, "node")?, e);
        }
        let after = |lead: &str, value: Option<&Value>| -> PyResult<String> {
            match first([value]) {
                Some(value) => Ok(format!("{lead}{}", string(Some(value))?)),
                None => Ok(String::new()),
            }
        };
        for (id, e) in &verdicts {
            let ok = is(e, "outcome", "passed");
            let (kind, short, long) = if ok {
                ("test_passed", "passed", "passed")
            } else {
                ("known_issue", "not passed", "did not pass")
            };
            let (of, why) = (self.checked(id)?, after(": ", e.get("detail"))?);
            out.push(self.item(
                &format!("check:{id}"),
                kind,
                "haskap_verified",
                &format!("Haskap's checks of {task}: {short}"),
                &format!("Haskap's checks of {of} {long}{why}"),
                e.get("ts"),
                SPEC_TEXT,
            )?);
        }
        let mut latest: IndexMap<(String, String), &Record> = IndexMap::new();
        for e in rows.iter().filter(|e| is(e, "event", "host_result_check")) {
            latest.insert((text(e, "node")?, text(e, "check")?), e);
        }
        for ((id, check), e) in latest {
            let state = text(e, "status")?;
            let passed = state == "passed";
            let (kind, status) = match (check.as_str(), state.as_str()) {
                ("review", "passed") => ("test_passed", "reviewer_claim"),
                ("review", "failed" | "blocked") => ("known_issue", "reviewer_claim"),
                ("review", _) => ("known_issue", "unverified"),
                ("measure", "passed") => ("measured_result", "haskap_measured"),
                (_, "passed") => ("test_passed", "haskap_verified"),
                _ => ("test_failed", "failed"),
            };
            let of = self.checked(&id)?;
            let words = match check.as_str() {
                "review" => "Review by another model family",
                "quotes" => "Quotation check",
                "findings" => "Scanner findings",
                "measure" => "Measured again",
                other => other,
            };
            let how = match state.as_str() {
                "failed" => "did not pass",
                "blocked" => "blocked by the reviewer",
                "not_reviewed" => "not reviewed (no model of another family was connected)",
                other => other,
            };
            let mut found = vec![];
            if !passed || check == "measure" {
                for item in each(e.get("items"))? {
                    found.push(finding(&item)?);
                }
                found.truncate(5);
            }
            let mut said = format!("{words} of {of}: {how}{}", after(": ", e.get("detail"))?);
            if !found.is_empty() {
                said += &format!("; found: {}", found.join("; "));
            }
            let (at, title) = (format!("rcheck:{id}:{check}"), format!("{words} of {task}"));
            let mut item = self.item(&at, kind, status, &title, &said, e.get("ts"), SPEC_TEXT)?;
            if let Some(model) = first([e.get("model")]) {
                item.14 = self.paragraph(&format!("reviewer {}", string(Some(model))?), 200)?;
            }
            out.push(item);
        }
        if checks.is_empty() {
            return Ok(out);
        }
        let step = verdicts.get(&text(checks, "node")?);
        let ts = first([step.and_then(|s| s.get("ts"))]);
        let (id, commit, tree) = (
            text(checks, "id")?,
            text(checks, "commit")?,
            text(checks, "tree")?,
        );
        let none = Record::new();
        let tests = checks.get("tests").and_then(Value::as_object);
        let tests = tests.unwrap_or(&none);
        let mut on = vec![];
        if let Some(command) = first([tests.get("command")]) {
            on.push(format!("command {}", string(Some(command))?));
        }
        for (name, value) in [("commit", &commit), ("tree", &tree)] {
            if !value.is_empty() {
                on.push(format!("{name} {}", cut(value, 12)));
            }
        }
        let on = on.join("; ");
        let mut push = |mut item: Item, on: Option<&str>| -> PyResult<()> {
            item.9 = id.clone();
            if let Some(on) = on {
                item.14 = self.paragraph(on, 400)?;
            }
            out.push(item);
            Ok(())
        };
        let (at, title) = (
            format!("tests:{id}"),
            format!("Tests of the change of {task}"),
        );
        if truthy(tests.get("collected_nothing")) {
            let said = "The tests ran on the change and collected nothing";
            let item = self.item(&at, "known_issue", "unverified", &title, said, ts, TEXT_MAX)?;
            push(item, Some(&on))?;
        } else if !tests.is_empty() {
            let ok = tests.get("passed") == Some(&Value::Bool(true));
            let mut fails = vec![];
            for test in each(tests.get("failing_tests"))? {
                fails.push(string(Some(&test))?);
            }
            fails.truncate(10);
            let how = if ok { "passed" } else { "did not pass" };
            let short = cut(&commit, 12);
            let mut said = format!("The tests {how} on the change (commit {short})");
            if !fails.is_empty() {
                said += &format!("; failing: {}", fails.join(", "));
            }
            if !ok {
                said += &after(": ", tests.get("summary"))?;
            }
            let (kind, status) = if ok {
                ("test_passed", "haskap_verified")
            } else {
                ("test_failed", "failed")
            };
            let item = self.item(&at, kind, status, &title, &said, ts, TEXT_MAX)?;
            push(item, Some(&on))?;
        }
        let mut bad = vec![];
        for f in objects(checks.get("findings"))? {
            if f.get("passed") == Some(&Value::Bool(false)) && !is(&f, "check", "human_approval") {
                let (check, detail) = (string(f.get("check"))?, text(&f, "detail")?);
                bad.push(format!("{check} ({})", cut(&detail, 240)));
            }
        }
        if !bad.is_empty() {
            let item = self.item(
                &format!("gate:{id}"),
                "known_issue",
                "haskap_verified",
                &format!("Haskap's checks of the change of {task}"),
                &format!(
                    "Haskap's checks of the change did not pass: {}",
                    bad.join("; ")
                ),
                ts,
                TEXT_MAX,
            )?;
            push(item, Some(&on))?;
        }
        let mut reviews = vec![];
        for e in rows.iter().filter(|e| is(e, "event", "verdict")) {
            if text(e, "candidate_id")? == id {
                reviews.push(e);
            }
        }
        for v in reviews.iter().skip(reviews.len().saturating_sub(4)) {
            let mut findings = vec![];
            for finding in each(v.get("findings"))? {
                findings.push(string(Some(&finding))?);
            }
            findings.truncate(6);
            let (role, verdict) = (string(v.get("role"))?, string(v.get("verdict"))?);
            let mut said = format!("{role} {verdict}: {}", text(v, "reasoning")?);
            if !findings.is_empty() {
                said += &format!(" Findings: {}", findings.join("; "));
            }
            let blocks = is(v, "verdict", "block");
            let item = self.item(
                &format!("verdict:{role}:{}", string(v.get("round"))?),
                if blocks { "known_issue" } else { "plan" },
                "reviewer_claim",
                &format!("Review by {role}: {verdict}"),
                &said,
                v.get("ts"),
                SPEC_TEXT,
            )?;
            push(item, None)?;
        }
        Ok(out)
    }

    // Returns: What each step that makes things did, from its latest run: what it made (its outputs, kind and
    //   path, never their content; not verified by Haskap) or why it failed or stopped, and the step's own
    //   closing words when they say something (an agent's account).
    fn steps(
        &self,
        steps: Events<'_>,
        finished: Events<'_>,
        makers: &[String],
    ) -> PyResult<Vec<Item>> {
        let (mut out, task) = (vec![], &self.task);
        let mut latest: IndexMap<String, &Record> = IndexMap::new();
        for e in steps {
            let kind = e.get("node_type").and_then(Value::as_str);
            if matches!(kind, Some("entry" | "agent" | "extracted")) {
                latest.insert(text(e, "node")?, e);
            }
        }
        let mut closing: HashMap<String, &Record> = HashMap::new();
        for e in finished {
            closing.insert(text(e, "state")?, e);
        }
        let others = latest.keys().filter(|n| !makers.contains(n));
        for id in makers.iter().chain(others) {
            let Some(e) = latest.get(id) else { continue };
            let node = self.nodes.get(id);
            let who = node.and_then(|n| first([n.get("entry"), n.get("agent")]));
            let who = py::text(who)?;
            let mut step = format!("Step {}", self.label(id)?);
            if !who.is_empty() {
                step += &format!(" ({who})");
            }
            let outs = objects(e.get("outputs"))?;
            let outs: Vec<_> = outs.iter().filter(|o| truthy(o.get("path"))).collect();
            let (at, title) = (format!("step:{id}"), format!("{step} of {task}"));
            if !is(e, "status", "completed") {
                let how = or(e.get("status"), "did not finish")?;
                let mut said = format!("{step} of {task} {how}");
                if let Some(why) = first([e.get("detail")]) {
                    said += &format!(": {}", string(Some(why))?);
                }
                let ts = e.get("ts");
                out.push(self.item(
                    &at,
                    "failed_attempt",
                    "failed",
                    &title,
                    &said,
                    ts,
                    SPEC_TEXT,
                )?);
                continue;
            }
            let mut made = vec![];
            for o in outs.iter().take(STEP_OUTPUTS) {
                let (path, kind) = (string(o.get("path"))?, or(o.get("kind"), "file")?);
                made.push(format!("{} ({kind})", file_name(&path)));
            }
            let mut said = format!("{step} of {task} finished");
            if !made.is_empty() {
                said += &format!(" and made {}", made.join(", "));
            }
            if outs.len() > STEP_OUTPUTS {
                said += &format!(" and {} more", outs.len() - STEP_OUTPUTS);
            }
            let ts = e.get("ts");
            let mut item = self.item(
                &at,
                "artifact_ref",
                "unverified",
                &title,
                &said,
                ts,
                TEXT_MAX,
            )?;
            if let Some(first) = outs.first() {
                item.12 = format!("host:{}/{}", self.id, string(first.get("path"))?);
            }
            out.push(item);
            let close = closing.get(id).copied();
            let said = close.map_or(Ok(String::new()), |c| text(c, "detail"))?;
            if substantive(&said) {
                out.push(self.item(
                    &format!("account:{id}"),
                    "model_suggestion",
                    "model_claim",
                    &format!("{step}'s own account"),
                    &format!("{step}'s own account: {said}"),
                    close.and_then(|c| c.get("ts")),
                    ACCOUNT_TEXT,
                )?);
            }
        }
        Ok(out)
    }
}

// Returns: The last name in ``path`` (Python's Path(path).name).
fn file_name(path: &str) -> &str {
    let parts = path.split(|c| c == '/' || (cfg!(windows) && c == '\\'));
    let mut parts = parts.filter(|p| !p.is_empty() && *p != ".");
    parts.next_back().unwrap_or_default()
}

// Returns: One finding of a result check as a short line ("rule: x, file: y").
fn finding(found: &Value) -> PyResult<String> {
    let Value::Object(found) = found else {
        return Ok(cut(&string(Some(found))?, 200).into());
    };
    let mut said = vec![];
    for (key, value) in found.iter().filter(|(_, v)| truthy(Some(v))) {
        said.push(format!("{key} {}", string(Some(value))?));
    }
    Ok(cut(&said.join(", "), 200).into())
}

// Returns: The text of a step's task after "A finished result shows:", split into the plan's "done when"
//   (planner.plan_to_workflow joins them with "; ").
fn done_when(task: &str) -> Vec<String> {
    let found = DONE.search(task);
    let parts = found.iter().flat_map(|m| m.text(1).split("; "));
    let parts = parts.map(|p| p.trim_matches(is_space));
    parts.filter(|p| !p.is_empty()).map(String::from).collect()
}

// Returns: The latest checked change of a host run: its checks.json (host/candidates/<id>/), an empty one when
//   it has none.
fn latest_checks(host: &Path) -> PyResult<Record> {
    let mut found: Vec<PathBuf> = vec![];
    if let Ok(all) = fs::read_dir(host.join("candidates")) {
        found.extend(all.flatten().map(|e| e.path()).filter(|p| p.is_dir()));
    }
    found.sort();
    let mut best: Option<(f64, Record)> = None;
    for folder in found {
        let file = folder.join("checks.json");
        let doc = json_file(&file)?;
        let changed = Sig::of(&file).0;
        if doc.is_empty() || changed.0.is_none() {
            continue;
        }
        let at = match doc.get("checked_at") {
            at if !truthy(at) => 0.0,
            Some(Value::Bool(_)) => 1.0,
            Some(Value::Number(n)) => match n.as_f64() {
                Some(at) => at,
                None => continue,
            },
            Some(Value::String(at)) => {
                let read = Python::attach(|py| -> PyResult<f64> {
                    py.import("builtins")?
                        .call_method1("float", (at,))?
                        .extract()
                });
                let Ok(at) = read else { continue };
                at
            }
            _ => continue,
        };
        let key = at + changed.changed() / 1e12;
        if best.as_ref().is_none_or(|b| key >= b.0) {
            best = Some((key, doc));
        }
    }
    Ok(best.map(|b| b.1).unwrap_or_default())
}

// What Python answers for a run while it is read: its redactor (text -> text), the label of the repository in
// the folder the run worked on ("" for none), and the steps of a workflow that make things, in order.
#[derive(FromPyObject)]
pub struct Ask<'py>(Bound<'py, PyAny>, Bound<'py, PyAny>, Bound<'py, PyAny>);

// Extracts a host run's items (harness.context.project_sources): its outcome; the task its plan gave it (goal,
// what a finished result shows, when to stop, the steps), confirmed by the person who started it; the person's
// decisions with the reason they typed, their answers to a step's questions and their notes to a running step;
// the result's approval and publication; Haskap's checks (of each result, of a code change: its tests and the
// gate), the reviews of a change; what each step made, a step that failed, a step moved to another model, and a
// step's own closing words.
// Returns: (items, state).
pub fn extract_run(
    py: Python<'_>,
    run: &Path,
    owner: &str,
    earlier: &[String],
    schema: i64,
    ask: &Ask<'_>,
) -> PyResult<(Vec<Item>, &'static str)> {
    let audit = run.join("audit.jsonl");
    if !audit.is_file() {
        return Ok((vec![], "missing"));
    }
    if !is_host_run(run) {
        return Ok((vec![], "unsupported"));
    }
    let host = run.join("host");
    let ui = ui_dir(run);
    let (rows, settings, wf, status, started, checks, typed) = py.detach(|| -> PyResult<_> {
        let rows = records(&audit, Some(&RUN_EVENTS))?;
        Ok((
            rows,
            json_file(&host.join("run.json"))?,
            json_file(&host.join("workflow.json"))?,
            json_file(&host.join("status.json"))?,
            json_file(&ui.join("started.json"))?,
            latest_checks(&host)?,
            records(&ui.join("decisions.jsonl"), None)?,
        ))
    })?;
    let Some(start) = rows.iter().find(|e| is(e, "event", "run_start")) else {
        let state = if rows.is_empty() {
            "missing"
        } else {
            "unsupported"
        };
        return Ok((vec![], state));
    };
    if start
        .get("schema_version")
        .is_some_and(|v| !is_number(v, schema))
    {
        return Ok((vec![], "unsupported"));
    }
    let id = run.file_name().unwrap_or_default().to_string_lossy();
    let goal = py::text(first([
        settings.get("goal"),
        start.get("objective"),
        wf.get("name"),
    ]))?;
    let name = one_line(&or(wf.get("name"), &goal)?);
    let task = if len(&name) > 80 {
        format!("\"{}...\"", cut_clean(&name, 77))
    } else if name.is_empty() {
        "the task".into()
    } else {
        format!("\"{name}\"")
    };
    let place = text(&settings, "repo")?;
    let on = started.get("works_on");
    let on = on.is_none_or(|on| matches!(on.as_str(), Some("project" | "empty")));
    let repo = if on && !place.is_empty() {
        py::str_of(&ask.1.call1((place,))?)?
    } else {
        String::new()
    };
    let mut nodes = IndexMap::new();
    for node in objects(wf.get("nodes"))? {
        nodes.insert(string(node.get("id"))?, node);
    }
    let run = Run {
        id: &id,
        owner,
        task,
        repo,
        nodes,
        redact: &ask.0,
    };
    let task = &run.task;
    let all: Vec<&Record> = rows.iter().collect();
    let of =
        |event: &str| -> Vec<&Record> { rows.iter().filter(|e| is(e, "event", event)).collect() };
    let steps = of("host_step");
    let person = steps.iter().filter(|e| is(e, "node_type", "person"));
    let person: Vec<&Record> = person.copied().collect();
    let ended = of("host_ended").last().copied();
    let mut items = vec![];

    // The outcome.
    let bare = goal.trim_end_matches(['.', ' ']);
    let mut words = format!("Run {id} of {task}: {bare}");
    if let Some(ended) = ended {
        let kind = text(ended, "kind")?;
        let how = match kind.as_str() {
            "completed" => "finished",
            "negative_result" => "ended with a negative result",
            "target_unmet" => "ended without what was asked for",
            "resources_exhausted" => "stopped at its spending limit",
            "external_blocker" => "could not go on",
            "storage_limit_reached" => "stopped at the storage limit",
            other => other,
        };
        words += &format!(". Outcome: {how}");
        if kind != "completed" && truthy(ended.get("detail")) {
            words += &format!(": {}", string(ended.get("detail"))?);
        }
    } else if is(&status, "status", "waiting") {
        let at = run.label(&text(&status, "node")?)?;
        words += &format!(". Waiting for your decision at {at}");
    } else if is(&status, "status", "paused") {
        words += &format!(". Paused ({})", or(status.get("reason"), "by you")?);
    } else {
        words += ". Not finished when recorded";
    }
    let last = ended.or_else(|| of("host_paused").last().copied());
    items.push(run.item(
        "summary",
        "run_summary",
        "haskap_verified",
        &format!("Run outcome of {task}"),
        &words,
        last.unwrap_or(start).get("ts"),
        TEXT_MAX,
    )?);

    let (applied, published) = (of("host_applied"), of("host_published"));
    items.extend(run.result(&person, &applied, &published, &status, &checks)?);
    items.extend(run.person(&person, &all, &typed)?);

    // The task its plan gave it, confirmed by the person who started it; it replaces the task items of the
    // conversation's earlier runs.
    let ts = start.get("ts");
    let confirmed = |at: &str, kind: &'static str, title: &str, text: &str| -> PyResult<Item> {
        let mut item = run.item(at, kind, "user_confirmed", title, text, ts, TEXT_MAX)?;
        let others = earlier.iter().filter(|e| !e.is_empty() && *e != run.id);
        item.15 = others.map(|e| format!("r:{e}:{at}")).collect();
        Ok(item)
    };
    let about = or(wf.get("description"), &goal)?;
    items.push(confirmed(
        "tk:goal",
        "goal",
        &format!("Goal of {task}"),
        &about,
    )?);
    let order = ask
        .2
        .call1((py::object(py, &Value::Object(wf.clone()))?,))?;
    let mut makers = vec![];
    for step in order.try_iter()? {
        let step = step?;
        if step.is_instance_of::<pyo3::types::PyString>() {
            let step = py::str_of(&step)?;
            if run.nodes.contains_key(&step) {
                makers.push(step);
            }
        }
    }
    for step in &makers {
        let done = done_when(&text(&run.nodes[step], "task")?);
        for (i, shows) in done.iter().enumerate() {
            let title = format!("What a finished result of {task} shows ({})", i + 1);
            let at = format!("tk:ac{}", i + 1);
            items.push(confirmed(&at, "acceptance_criterion", &title, shows)?);
        }
        if !done.is_empty() {
            break;
        }
    }
    let mut kills: Vec<String> = vec![];
    for node in run.nodes.values().filter(|n| is(n, "type", "check")) {
        for kill in each(node.get("kill_criteria"))? {
            let kill = string(Some(&kill))?;
            if !kill.trim_matches(is_space).is_empty() && !kills.contains(&kill) {
                kills.push(kill);
            }
        }
    }
    for (i, kill) in kills.iter().enumerate() {
        items.push(confirmed(
            &format!("tk:c{}", i + 1),
            "constraint",
            &format!("When {task} stops ({})", i + 1),
            &format!("Stop if: {kill}"),
        )?);
    }
    if !makers.is_empty() {
        let mut plan = vec![];
        for (k, step) in makers.iter().enumerate() {
            let node = &run.nodes[step];
            let mut said = format!("{}. {}", k + 1, run.label(step)?);
            if let Some(who) = first([node.get("entry"), node.get("agent")]) {
                said += &format!(" ({})", string(Some(who))?);
            }
            plan.push(said);
        }
        let title = format!("Steps of {task}");
        let said = format!("{title}: {}", plan.join("; "));
        items.push(confirmed("tk:plan", "plan", &title, &said)?);
    }

    items.extend(run.checks(&all, &steps, &checks)?);
    items.extend(run.steps(&steps, &of("adapter_finished"), &makers)?);
    // (A model the person picked says nothing of the one before it.)
    let moved = of("host_step_moved");
    let moved = moved.iter().filter(|e| !is(e, "act", "picked"));
    for (n, e) in moved.enumerate() {
        // (Why is in what Haskap said then: a usage limit is no refusal, and only some are for safety.)
        let (to, step) = (text(e, "to_model")?, run.label(&text(e, "node")?)?);
        let mut said: String = text(e, "words")?.trim_matches(is_space).into();
        if said.is_empty() {
            said = format!("{} did not do it", string(e.get("from_model"))?);
            said += &if to.is_empty() {
                ".".into()
            } else {
                format!("; it was moved to {to}.")
            };
        }
        if let Some(why) = first([e.get("reason")]) {
            said += &format!(" ({})", string(Some(why))?);
        }
        let from = e.get("from_model").and_then(Value::as_str);
        let title = if to.is_empty() || from == Some(&to) {
            format!("Step {step} needed your answer")
        } else {
            format!("Step {step} moved to another model")
        };
        items.push(run.item(
            &format!("moved:{}", n + 1),
            "known_issue",
            "haskap_verified",
            &title,
            &format!("Step {step}: {said}"),
            e.get("ts"),
            TEXT_MAX,
        )?);
    }

    // (Each once, with a text of some words, at most RUN_CAP.)
    let mut seen = HashSet::new();
    items.retain(|it| {
        seen.len() < RUN_CAP
            && !seen.contains(&it.0)
            && word_count(&it.6) >= MIN_ITEM_WORDS
            && seen.insert(it.0.clone())
    });
    Ok((items, "ok"))
}

// What harness/context/project_sources.py calls.
#[pymodule(name = "project_sources")]
pub mod part {
    use super::*;

    #[pyfunction]
    fn extract_run(
        py: Python<'_>,
        run: PathBuf,
        owner: &str,
        earlier: Vec<String>,
        schema: i64,
        ask: Ask<'_>,
    ) -> PyResult<(Vec<Item>, &'static str)> {
        super::extract_run(py, &run, owner, &earlier, schema, &ask)
    }

    // Returns: What run_facts of harness/context/project_sources.py says.
    #[pyfunction]
    fn run_facts(py: Python<'_>, run: PathBuf, schema: i64) -> PyResult<Bound<'_, PyAny>> {
        match py.detach(|| super::run_facts(&run, schema))? {
            Told::Run(facts) => facts.told(py),
            told => {
                let out = pyo3::types::PyDict::new(py);
                if matches!(told, Told::NoStart) {
                    out.set_item("start", false)?;
                }
                Ok(out.into_any())
            }
        }
    }

    #[pyfunction]
    fn planner_runs(py: Python<'_>, folder: PathBuf) -> PyResult<HashMap<String, String>> {
        Ok(py.detach(|| Planners::default().runs(&folder))?.0)
    }

    // Returns: {run id: conversation id} of ``facts`` ({run id: run_facts}).
    #[pyfunction]
    fn owners_of(
        facts: IndexMap<String, IndexMap<String, Bound<'_, PyAny>>>,
        gone: HashSet<String>,
        planners: Option<HashMap<String, String>>,
    ) -> PyResult<IndexMap<String, String>> {
        let (planners, mut out) = (planners.unwrap_or_default(), IndexMap::new());
        for (run, told) in facts {
            let said = |key| told.get(key).map_or(Ok(String::new()), text_words::said);
            let facts = Facts {
                conversation: said("conversation")?,
                purpose: said("purpose")?,
                unsupported: told
                    .get("unsupported")
                    .map_or(Ok(false), |v| v.is_truthy())?,
                ..Facts::default()
            };
            if let Some(cid) = owner(&run, &facts, &planners, &gone) {
                out.insert(run, cid.to_string());
            }
        }
        Ok(out)
    }
}
